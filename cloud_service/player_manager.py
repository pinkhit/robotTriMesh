"""Own Player child processes on one asyncio event loop."""

import asyncio
import sys
from pathlib import Path

from shared.topics import robot_namespace

READY_MARKER = "PLAYER_INITIALIZED"


class PlayerManager:
    """Start at most one Player per robot and explicitly stop owned children.

    The caller must await close() before its event loop shuts down. A single lock
    serializes lifecycle operations, including startup, so concurrent requests
    cannot create duplicate processes. This does not monitor or restart Players.
    """

    def __init__(
        self, startup_timeout: float = 5.0, shutdown_timeout: float = 3.0
    ) -> None:
        """Initialize an empty process owner.

        Args:
            startup_timeout: Seconds to wait for the child's initialization marker.
            shutdown_timeout: Seconds allowed for each termination/reaping wait.
        """
        self._startup_timeout = startup_timeout
        self._shutdown_timeout = shutdown_timeout
        self._processes: dict[str, asyncio.subprocess.Process] = {}
        self._lock = asyncio.Lock()
        self._closed = False

    async def start(self, robot_id: str) -> asyncio.subprocess.Process:
        """Return the initialized Player, reusing an existing live child.

        Initialization means ROS endpoints exist, not that DDS peers were found.
        Failed or cancelled initialization terminates and reaps the child.

        Args:
            robot_id: Identifier accepted by robot_namespace().

        Raises:
            ValueError: If the robot identifier is invalid.
            RuntimeError: If closed, or the child fails its initialization handshake.
            TimeoutError: If initialization or forced termination exceeds its wait.
            OSError: If the child cannot be launched.
        """
        robot_namespace(robot_id)
        async with self._lock:
            if self._closed:
                raise RuntimeError("PlayerManager is closed")
            existing = self._processes.get(robot_id)
            if existing is not None:
                if existing.returncode is None:
                    return existing
                await existing.wait()
                del self._processes[robot_id]

            process = await asyncio.create_subprocess_exec(
                sys.executable, "-m", "cloud_service.player",
                "--robot-id", robot_id, "--notify-ready",
                cwd=Path(__file__).resolve().parent.parent,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                # Inherit stderr so normal ROS logs never fill a captured pipe.
                stderr=None,
            )
            self._processes[robot_id] = process
            try:
                assert process.stdout is not None
                notification = await asyncio.wait_for(
                    process.stdout.readline(), timeout=self._startup_timeout
                )
                if notification != f"{READY_MARKER}\n".encode():
                    raise RuntimeError(
                        f"Player {robot_id} failed initialization: {notification!r}"
                    )
                if process.returncode is not None:
                    raise RuntimeError(
                        f"Player {robot_id} exited during initialization "
                        f"with code {process.returncode}"
                    )
            except BaseException:
                # CancelledError is also a startup failure that must not orphan a child.
                await self._terminate(process)
                del self._processes[robot_id]
                raise
            return process

    async def stop(self, robot_id: str) -> None:
        """Terminate and reap a Player; absent IDs are safe to stop.

        Failure or cancellation retains its handle for a later stop() or close().
        Callers must retain their session reservation until stop() succeeds.
        """
        async with self._lock:
            process = self._processes.get(robot_id)
            if process is not None:
                await self._terminate(process)
                del self._processes[robot_id]

    def is_running(self, robot_id: str) -> bool:
        """Report child liveness without restarting it or releasing its handle."""
        process = self._processes.get(robot_id)
        return process is not None and process.returncode is None

    async def close(self) -> None:
        """Reject new starts and terminate/reap all owned Players."""
        async with self._lock:
            self._closed = True
            failure = None
            for robot_id, process in list(self._processes.items()):
                try:
                    await self._terminate(process)
                except Exception as exc:
                    # One failed stop must not prevent attempts for other children.
                    if failure is None:
                        failure = exc
                else:
                    del self._processes[robot_id]
            if failure is not None:
                raise failure

    async def _terminate(self, process: asyncio.subprocess.Process) -> None:
        """Allow graceful SIGTERM cleanup, then escalate to SIGKILL if needed."""
        if process.returncode is None:
            try:
                process.terminate()
            except ProcessLookupError:
                pass  # The process may exit between checking and signalling it.
        try:
            await asyncio.wait_for(process.wait(), timeout=self._shutdown_timeout)
        except TimeoutError:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            # Keep the handle tracked if even forced termination cannot be reaped.
            await asyncio.wait_for(process.wait(), timeout=self._shutdown_timeout)
