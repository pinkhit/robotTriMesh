"""Robot registration behavior and its public HTTP representation."""

from collections.abc import Iterator
from unittest.mock import Mock, patch
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from cloud_service import main
from cloud_service.registry import RobotRegistry

INSTANCE_ID = "0f47f126-4d14-4ab2-a05e-98dbbfbb87bc"
OTHER_INSTANCE_ID = "64da3d41-6df6-45b6-b232-3c38dffb1c3e"


@pytest.fixture
def clock() -> Iterator[Mock]:
    with patch("cloud_service.registry.monotonic", return_value=10.0) as clock:
        yield clock


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch, clock: Mock) -> Iterator[TestClient]:
    monkeypatch.setattr(main, "registry", RobotRegistry())
    with TestClient(main.app) as test_client:
        yield test_client


def test_registration_and_listing(client: TestClient) -> None:
    assert client.get("/robots").json() == []
    expected = []
    for robot_id in ("robot_001", "robot_002"):
        response = client.post("/robots/register", json={
            "robot_id": robot_id, "instance_id": INSTANCE_ID
        })
        status = {"robot_id": robot_id, "online": True}
        assert response.status_code == 200
        assert response.json() == status
        expected.append(status)

    response = client.get("/robots")
    assert response.status_code == 200
    assert response.json() == expected


def test_registration_is_idempotent(client: TestClient) -> None:
    payload = {"robot_id": "robot_001", "instance_id": INSTANCE_ID}
    first = client.post("/robots/register", json=payload)
    repeated = client.post("/robots/register", json=payload)

    assert first.status_code == repeated.status_code == 200
    assert first.json() == repeated.json()
    assert client.get("/robots").json() == [{"robot_id": "robot_001", "online": True}]


def test_conflict_preserves_original_instance(client: TestClient) -> None:
    original = {"robot_id": "robot_001", "instance_id": INSTANCE_ID}
    assert client.post("/robots/register", json=original).status_code == 200

    conflict = client.post("/robots/register", json={
        "robot_id": "robot_001", "instance_id": OTHER_INSTANCE_ID
    })

    assert conflict.status_code == 409
    assert client.post("/robots/register", json=original).status_code == 200
    assert client.get("/robots").json() == [{"robot_id": "robot_001", "online": True}]


@pytest.mark.parametrize("payload", [
    {"robot_id": "bad/id", "instance_id": INSTANCE_ID},
    {"robot_id": "robot_001", "instance_id": "not-a-uuid"},
    {"robot_id": "robot_001", "instance_id": INSTANCE_ID, "last_seen": 0},
])
def test_invalid_registration_is_not_stored(
    client: TestClient, payload: dict[str, object]
) -> None:
    assert client.post("/robots/register", json=payload).status_code == 422
    assert client.get("/robots").json() == []


def test_registry_uses_server_monotonic_time(clock: Mock) -> None:
    registry = RobotRegistry()
    instance_id = UUID(INSTANCE_ID)
    first = registry.register("robot_001", instance_id)
    clock.return_value = 15.0
    refreshed = registry.register("robot_001", instance_id)
    clock.return_value = 16.0
    heartbeat = registry.heartbeat("robot_001", instance_id)

    assert first.robot_id == refreshed.robot_id == "robot_001"
    assert first.instance_id == refreshed.instance_id == heartbeat.instance_id
    assert heartbeat.instance_id == instance_id
    assert first.registration_id == refreshed.registration_id == heartbeat.registration_id
    assert (first.last_seen, refreshed.last_seen, heartbeat.last_seen) == (
        10.0, 15.0, 16.0
    )
    assert registry.list_robots() == [{"robot_id": "robot_001", "online": True}]


def test_heartbeat_renews_registration_until_timeout(
    client: TestClient, clock: Mock
) -> None:
    client.post("/robots/register", json={
        "robot_id": "robot_001", "instance_id": INSTANCE_ID
    })
    clock.return_value = 17.0
    renewed = client.post(
        "/robots/robot_001/heartbeat", json={"instance_id": INSTANCE_ID}
    )
    assert renewed.status_code == 200
    assert renewed.json() == {"robot_id": "robot_001", "online": True, "session": None}

    clock.return_value = 18.0
    assert client.get("/robots").json() == [{"robot_id": "robot_001", "online": True}]
    clock.return_value = 25.0
    assert client.post(
        "/robots/robot_001/heartbeat", json={"instance_id": INSTANCE_ID}
    ).status_code == 404
    assert client.get("/robots").json() == []


def test_unknown_heartbeat_returns_404(client: TestClient) -> None:
    assert client.post(
        "/robots/missing/heartbeat", json={"instance_id": INSTANCE_ID}
    ).status_code == 404
    assert client.get("/robots").json() == []


def test_mismatched_heartbeat_does_not_renew_registration(
    client: TestClient, clock: Mock
) -> None:
    client.post("/robots/register", json={
        "robot_id": "robot_001", "instance_id": INSTANCE_ID
    })
    clock.return_value = 17.0
    assert client.post(
        "/robots/robot_001/heartbeat", json={"instance_id": OTHER_INSTANCE_ID}
    ).status_code == 409

    clock.return_value = 18.0
    assert client.post(
        "/robots/robot_001/heartbeat", json={"instance_id": OTHER_INSTANCE_ID}
    ).status_code == 404
    assert client.get("/robots").json() == []


def test_listing_removes_only_expired_robots(client: TestClient, clock: Mock) -> None:
    client.post("/robots/register", json={
        "robot_id": "robot_001", "instance_id": INSTANCE_ID
    })
    clock.return_value = 12.0
    client.post("/robots/register", json={
        "robot_id": "robot_002", "instance_id": OTHER_INSTANCE_ID
    })

    clock.return_value = 18.0
    assert client.get("/robots").json() == [{"robot_id": "robot_002", "online": True}]
    clock.return_value = 20.0
    assert client.get("/robots").json() == []


def test_registration_after_expiration_rejects_stale_heartbeats(
    client: TestClient, clock: Mock
) -> None:
    client.post("/robots/register", json={
        "robot_id": "robot_001", "instance_id": INSTANCE_ID
    })
    clock.return_value = 18.0
    assert client.post("/robots/register", json={
        "robot_id": "robot_001", "instance_id": OTHER_INSTANCE_ID
    }).status_code == 200

    clock.return_value = 19.0
    assert client.post(
        "/robots/robot_001/heartbeat", json={"instance_id": INSTANCE_ID}
    ).status_code == 409
    clock.return_value = 20.0
    assert client.post(
        "/robots/robot_001/heartbeat", json={"instance_id": OTHER_INSTANCE_ID}
    ).status_code == 200

    clock.return_value = 27.0
    assert client.post(
        "/robots/robot_001/heartbeat", json={"instance_id": INSTANCE_ID}
    ).status_code == 409
    clock.return_value = 28.0
    assert client.post(
        "/robots/robot_001/heartbeat", json={"instance_id": OTHER_INSTANCE_ID}
    ).status_code == 404
    assert client.get("/robots").json() == []


@pytest.mark.parametrize("path,payload", [
    ("/robots/Robot/heartbeat", {"instance_id": INSTANCE_ID}),
    ("/robots/robot_001/heartbeat", {"instance_id": "not-a-uuid"}),
    ("/robots/robot_001/heartbeat", {"instance_id": INSTANCE_ID, "last_seen": 999}),
])
def test_invalid_heartbeat_does_not_renew(
    client: TestClient, clock: Mock, path: str, payload: dict[str, object]
) -> None:
    client.post("/robots/register", json={
        "robot_id": "robot_001", "instance_id": INSTANCE_ID
    })
    clock.return_value = 17.0
    assert client.post(path, json=payload).status_code == 422
    clock.return_value = 18.0
    assert client.get("/robots").json() == []
