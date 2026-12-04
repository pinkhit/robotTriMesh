"""Session ownership, leases, and asynchronous lifecycle reservations."""

import asyncio
from contextlib import asynccontextmanager
from unittest.mock import Mock
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from cloud_service import main
from cloud_service.player_manager import PlayerManager
from cloud_service.registry import RobotRegistry

ROBOT_ID = "robot_001"
ROBOT_INSTANCE, USER_INSTANCE, OTHER_INSTANCE = (str(uuid4()) for _ in range(3))
ROBOT = {"robot_id": ROBOT_ID, "instance_id": ROBOT_INSTANCE}
ROBOT_OWNER = {"instance_id": ROBOT_INSTANCE}
USER = {"instance_id": USER_INSTANCE}
OTHER_USER = {"instance_id": OTHER_INSTANCE}
CONNECT = f"/robots/{ROBOT_ID}/connect"
ROBOT_HEARTBEAT = f"/robots/{ROBOT_ID}/heartbeat"


@pytest.fixture
def clock(monkeypatch):
    clock = Mock(return_value=10.0)
    monkeypatch.setattr("cloud_service.registry.monotonic", clock)
    monkeypatch.setattr("cloud_service.session_registry.monotonic", clock)
    return clock


@pytest.fixture
def players(monkeypatch, clock):
    players = Mock(spec=PlayerManager)
    monkeypatch.setattr(main, "PlayerManager", lambda: players)
    monkeypatch.setattr(main, "registry", RobotRegistry())
    monkeypatch.setenv("ROS_DOMAIN_ID", "42")
    return players


@pytest.fixture
def client(players):
    with TestClient(main.app) as client:
        yield client


@pytest.fixture
def session(client):
    client.post("/robots/register", json=ROBOT)
    response = client.post(CONNECT, json=USER)
    assert response.status_code == 200
    return response.json()


@asynccontextmanager
async def async_client():
    """Run concurrent requests and lifespan on the same asyncio event loop."""
    async with main.app.router.lifespan_context(main.app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=main.app), base_url="http://test"
        ) as client:
            await client.post("/robots/register", json=ROBOT)
            yield client


def test_session_connection_ownership_and_disconnection(client, players, session):
    session_id = UUID(session["session_id"])
    path = f"/sessions/{session_id}"
    assert session == {
        "session_id": str(session_id), "robot_id": ROBOT_ID,
        "ros_domain_id": 42, "namespace": "/robot/robot_001",
    }
    record = main.app.state.sessions.get(session_id)
    assert record.robot_instance_id == UUID(ROBOT_INSTANCE)
    assert record.user_instance_id == UUID(USER_INSTANCE)
    assert record.last_seen == 10.0
    assert client.post(CONNECT, json=USER).json() == session
    assert client.post(CONNECT, json=OTHER_USER).status_code == 409
    players.start.assert_awaited_once_with(ROBOT_ID)
    assert client.post(ROBOT_HEARTBEAT, json=ROBOT_OWNER).json()["session"] == session
    assert client.request("DELETE", path).status_code == 422
    assert client.request("DELETE", path, json=OTHER_USER).status_code == 409
    players.stop.assert_not_awaited()
    response = client.request("DELETE", path, json=USER)
    assert response.status_code == 204 and response.content == b""
    players.stop.assert_awaited_once_with(ROBOT_ID)
    assert client.post(ROBOT_HEARTBEAT, json=ROBOT_OWNER).json()["session"] is None
    assert client.request("DELETE", path, json=USER).status_code == 404
    assert client.post(f"{path}/heartbeat", json=USER).status_code == 404
    assert client.post(CONNECT, json=OTHER_USER).status_code == 200


@pytest.mark.parametrize("expired", [False, True])
def test_unavailable_robot_does_not_spawn(client, players, clock, expired):
    if expired:
        client.post("/robots/register", json=ROBOT)
        clock.return_value = 18.0
    assert client.post(CONNECT, json=USER).status_code == 404
    players.start.assert_not_awaited()


@pytest.mark.parametrize("failure", [RuntimeError("child exited"), TimeoutError()])
def test_startup_failure_rolls_back_and_allows_retry(client, players, failure):
    client.post("/robots/register", json=ROBOT)
    players.start.side_effect = failure
    assert client.post(CONNECT, json=USER).status_code == 503
    assert main.app.state.sessions.for_robot(ROBOT_ID) is None
    players.stop.assert_awaited_once_with(ROBOT_ID)
    assert client.post(ROBOT_HEARTBEAT, json=ROBOT_OWNER).json()["session"] is None
    players.start.side_effect = None
    assert client.post(CONNECT, json=USER).status_code == 200


@pytest.mark.parametrize("replacement", [None, OTHER_INSTANCE, ROBOT_INSTANCE])
def test_registration_is_rechecked_after_startup(client, players, clock, replacement):
    client.post("/robots/register", json=ROBOT)

    async def change_registration(robot_id):
        clock.return_value = 18.0
        if replacement is not None:
            main.registry.register(robot_id, UUID(replacement))

    players.start.side_effect = change_registration
    assert client.post(CONNECT, json=USER).status_code == 404
    assert main.app.state.sessions.for_robot(ROBOT_ID) is None
    players.stop.assert_awaited_once_with(ROBOT_ID)


def test_user_lease_renewal_ownership_and_expiry(client, session, clock):
    path = f"/sessions/{session['session_id']}"
    record = main.app.state.sessions.get(UUID(session["session_id"]))
    clock.return_value = 17.0
    assert client.post(f"{path}/heartbeat", json=USER).json() == session
    client.post(ROBOT_HEARTBEAT, json=ROBOT_OWNER)
    assert record.last_seen == 17.0
    clock.return_value = 24.0
    client.post(ROBOT_HEARTBEAT, json=ROBOT_OWNER)
    assert client.post(f"{path}/heartbeat", json=OTHER_USER).status_code == 409
    assert record.last_seen == 17.0
    clock.return_value = 25.0
    assert client.post(f"{path}/heartbeat", json=USER).status_code == 404
    assert client.post(ROBOT_HEARTBEAT, json=ROBOT_OWNER).json()["session"] is None
    assert client.post(f"/sessions/{uuid4()}/heartbeat", json=USER).status_code == 404
    assert client.request("DELETE", path, json=OTHER_USER).status_code == 409
    assert client.request("DELETE", path, json=USER).status_code == 204


def test_failed_stop_retains_a_hidden_reservation(client, players, session):
    players.stop.side_effect = TimeoutError("Player was not reaped")
    with pytest.raises(TimeoutError):
        client.request("DELETE", f"/sessions/{session['session_id']}", json=USER)
    record = main.app.state.sessions.get(UUID(session["session_id"]))
    assert record is main.app.state.sessions.for_robot(ROBOT_ID)
    assert not record.ready
    assert client.post(CONNECT, json=USER).status_code == 409
    assert client.post(ROBOT_HEARTBEAT, json=ROBOT_OWNER).json()["session"] is None


@pytest.mark.parametrize("expire_by_listing", [False, True])
def test_same_process_cannot_revive_an_expired_registration_session(
    client, players, session, clock, expire_by_listing
):
    original = main.registry.get_active(ROBOT_ID).registration_id
    path = f"/sessions/{session['session_id']}/heartbeat"
    # Keep the User lease active beyond the Robot registration's expiration.
    clock.return_value = 17.0
    assert client.post(path, json=USER).status_code == 200
    clock.return_value = 18.0
    if expire_by_listing:
        assert client.get("/robots").json() == []
    assert client.post("/robots/register", json=ROBOT).status_code == 200
    assert main.registry.get_active(ROBOT_ID).registration_id != original
    assert client.post(ROBOT_HEARTBEAT, json=ROBOT_OWNER).json()["session"] is None
    assert client.post(path, json=USER).status_code == 404
    replacement = client.post(CONNECT, json=USER)
    assert replacement.status_code == 200
    assert replacement.json()["session_id"] != session["session_id"]
    players.stop.assert_awaited_once_with(ROBOT_ID)
    assert players.start.await_count == 2


def test_expired_user_lease_can_be_reclaimed(client, players, session, clock):
    clock.return_value = 17.0
    client.post(ROBOT_HEARTBEAT, json=ROBOT_OWNER)
    clock.return_value = 18.0
    replacement = client.post(CONNECT, json=OTHER_USER)
    assert replacement.status_code == 200
    assert replacement.json()["session_id"] != session["session_id"]
    players.stop.assert_awaited_once_with(ROBOT_ID)
    assert players.start.await_count == 2


@pytest.mark.parametrize("cancel", [False, True])
def test_startup_reservation_and_cancellation(players, cancel):
    async def scenario():
        entered, finish = asyncio.Event(), asyncio.Event()

        async def start(robot_id):
            entered.set()
            await finish.wait()

        players.start.side_effect = start
        async with async_client() as client:
            pending = asyncio.create_task(client.post(CONNECT, json=USER))
            try:
                await asyncio.wait_for(entered.wait(), timeout=2.0)
                for user in (USER, OTHER_USER):
                    assert (await client.post(CONNECT, json=user)).status_code == 409
                heartbeat = await client.post(ROBOT_HEARTBEAT, json=ROBOT_OWNER)
                assert heartbeat.json()["session"] is None
            finally:
                if cancel:
                    pending.cancel()
                finish.set()
                await asyncio.gather(pending, return_exceptions=True)
            players.start.assert_awaited_once_with(ROBOT_ID)
            if cancel:
                assert pending.cancelled()
                assert main.app.state.sessions.for_robot(ROBOT_ID) is None
                players.stop.assert_awaited_once_with(ROBOT_ID)
            else:
                assert pending.result().status_code == 200

    asyncio.run(scenario())


@pytest.mark.parametrize("cancel", [False, True])
def test_disconnect_reservation_and_cancellation(players, cancel):
    async def scenario():
        entered, finish = asyncio.Event(), asyncio.Event()

        async def stop(robot_id):
            entered.set()
            await finish.wait()

        players.stop.side_effect = stop
        async with async_client() as client:
            session = (await client.post(CONNECT, json=USER)).json()
            path = f"/sessions/{session['session_id']}"
            pending = asyncio.create_task(client.request("DELETE", path, json=USER))
            try:
                await asyncio.wait_for(entered.wait(), timeout=2.0)
                if cancel:
                    for _ in range(2):
                        pending.cancel()
                        await asyncio.sleep(0)  # Deliver each cancellation to shield().
                    assert not pending.done()
                assert (await client.post(CONNECT, json=USER)).status_code == 409
                assert (await client.request("DELETE", path, json=USER)).status_code == 409
                heartbeat = await client.post(ROBOT_HEARTBEAT, json=ROBOT_OWNER)
                assert heartbeat.json()["session"] is None
            finally:
                finish.set()
                await asyncio.gather(pending, return_exceptions=True)
            assert pending.cancelled() if cancel else pending.result().status_code == 204
            players.stop.assert_awaited_once_with(ROBOT_ID)
            assert main.app.state.sessions.for_robot(ROBOT_ID) is None

    asyncio.run(scenario())


def test_lifespan_closes_players(players):
    with TestClient(main.app) as client:
        client.post("/robots/register", json=ROBOT)
        assert client.post(CONNECT, json=USER).status_code == 200
    players.close.assert_awaited_once()
