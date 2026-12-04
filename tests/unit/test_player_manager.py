"""Verify Player ownership and cleanup with real, short-lived child processes."""

import asyncio
import signal
import sys

import pytest

from cloud_service import player_manager
from cloud_service.player_manager import PlayerManager, READY_MARKER


def stub_player(monkeypatch, source):
    """Replace only the child program, preserving real asyncio process handling."""
    create_process = asyncio.create_subprocess_exec
    children = []
    spawned = asyncio.Event()

    async def spawn(*args, **kwargs):
        process = await create_process(sys.executable, "-u", "-c", source, **kwargs)
        children.append(process)
        spawned.set()
        return process

    monkeypatch.setattr(player_manager.asyncio, "create_subprocess_exec", spawn)
    return children, spawned


READY_CHILD = (
    f"import signal; print({READY_MARKER!r}, flush=True); signal.pause()"
)


def test_concurrent_start_reuses_child_and_stop_reaps_it(monkeypatch):
    async def scenario():
        children, _ = stub_player(monkeypatch, READY_CHILD)
        manager = PlayerManager()
        try:
            first, second = await asyncio.gather(
                manager.start("robot_001"), manager.start("robot_001")
            )
            assert first is second
            assert children == [first]
            assert first.returncode is None
            assert manager.is_running("robot_001")
            await manager.stop("robot_001")
            assert first.returncode is not None
            assert not manager.is_running("robot_001")
            await manager.stop("robot_001")
            replacement = await manager.start("robot_001")
            assert replacement is not first
            replacement.terminate()
            await replacement.wait()
            assert not manager.is_running("robot_001")
        finally:
            await manager.close()
        assert all(child.returncode is not None for child in children)

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("source", "error"),
    [
        ("raise SystemExit(7)", RuntimeError),
        ("import signal; print('invalid', flush=True); signal.pause()", RuntimeError),
        ("import signal; signal.pause()", TimeoutError),
    ],
)
def test_failed_start_reaps_child_and_allows_retry(monkeypatch, source, error):
    async def scenario():
        manager = PlayerManager(startup_timeout=0.5)
        try:
            with monkeypatch.context() as patch:
                children, _ = stub_player(patch, source)
                with pytest.raises(error):
                    await manager.start("robot_001")
                assert len(children) == 1
                assert children[0].returncode is not None
            replacements, _ = stub_player(monkeypatch, READY_CHILD)
            assert await manager.start("robot_001") is replacements[0]
        finally:
            await manager.close()
        assert replacements[0].returncode is not None

    asyncio.run(scenario())


def test_cancelled_start_reaps_child(monkeypatch):
    async def scenario():
        children, spawned = stub_player(monkeypatch, "import signal; signal.pause()")
        manager = PlayerManager()
        startup = asyncio.create_task(manager.start("robot_001"))
        try:
            await asyncio.wait_for(spawned.wait(), timeout=5.0)
            startup.cancel()
            with pytest.raises(asyncio.CancelledError):
                await startup
            assert children[0].returncode is not None
        finally:
            startup.cancel()
            await asyncio.gather(startup, return_exceptions=True)
            await manager.close()

    asyncio.run(scenario())


def test_stop_kills_and_reaps_child_that_ignores_sigterm(monkeypatch):
    async def scenario():
        source = (
            "import signal; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
            f"print({READY_MARKER!r}, flush=True); signal.pause()"
        )
        children, _ = stub_player(monkeypatch, source)
        manager = PlayerManager(shutdown_timeout=0.2)
        try:
            await manager.start("robot_001")
            await manager.stop("robot_001")
            assert children[0].returncode == -signal.SIGKILL
        finally:
            await manager.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("cancel", [False, True])
def test_interrupted_stop_keeps_child_owned_for_retry(monkeypatch, cancel):
    async def scenario():
        children, _ = stub_player(monkeypatch, READY_CHILD)
        manager = PlayerManager()
        entered = asyncio.Event()

        async def interrupt(process):
            if not cancel:
                raise TimeoutError("exit was not confirmed")
            entered.set()
            await asyncio.Event().wait()

        try:
            child = await manager.start("robot_001")
            with monkeypatch.context() as patch:
                patch.setattr(manager, "_terminate", interrupt)
                if cancel:
                    stopping = asyncio.create_task(manager.stop("robot_001"))
                    try:
                        await asyncio.wait_for(entered.wait(), timeout=2.0)
                    finally:
                        stopping.cancel()
                        await asyncio.gather(stopping, return_exceptions=True)
                    assert stopping.cancelled()
                else:
                    with pytest.raises(TimeoutError):
                        await manager.stop("robot_001")
                assert child.returncode is None
            await manager.stop("robot_001")
            assert child.returncode is not None
            assert len(children) == 1
        finally:
            await manager.close()

    asyncio.run(scenario())


def test_close_reaps_all_children_and_rejects_new_starts(monkeypatch):
    async def scenario():
        children, _ = stub_player(monkeypatch, READY_CHILD)
        manager = PlayerManager()
        try:
            await manager.start("robot_001")
            await manager.start("robot_002")
        finally:
            await manager.close()
        assert len(children) == 2
        assert all(child.returncode is not None for child in children)
        await manager.close()
        with pytest.raises(RuntimeError, match="closed"):
            await manager.start("robot_001")

    asyncio.run(scenario())


def test_close_attempts_other_children_after_one_stop_fails(monkeypatch):
    async def scenario():
        children, _ = stub_player(monkeypatch, READY_CHILD)
        manager = PlayerManager()
        try:
            await manager.start("robot_001")
            await manager.start("robot_002")
            with monkeypatch.context() as patch:
                def fail():
                    raise OSError("cannot signal child")

                patch.setattr(children[0], "terminate", fail)
                with pytest.raises(OSError):
                    await manager.close()
                assert children[0].returncode is None
                assert children[1].returncode is not None
            await manager.close()
            assert children[0].returncode is not None
        finally:
            await manager.close()

    asyncio.run(scenario())
