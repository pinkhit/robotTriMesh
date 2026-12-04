"""Robot registration behavior and its public HTTP representation."""

from collections.abc import Iterator
from unittest.mock import patch
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from cloud_service import main
from cloud_service.registry import RobotRegistry

INSTANCE_ID = "0f47f126-4d14-4ab2-a05e-98dbbfbb87bc"
OTHER_INSTANCE_ID = "64da3d41-6df6-45b6-b232-3c38dffb1c3e"


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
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


def test_registry_uses_server_monotonic_time() -> None:
    registry = RobotRegistry()
    instance_id = UUID(INSTANCE_ID)
    with patch("cloud_service.registry.monotonic", side_effect=[10.0, 20.0]):
        first = registry.register("robot_001", instance_id)
        refreshed = registry.register("robot_001", instance_id)

    assert first.robot_id == refreshed.robot_id == "robot_001"
    assert first.instance_id == refreshed.instance_id == instance_id
    assert (first.last_seen, refreshed.last_seen) == (10.0, 20.0)
    assert registry.list_robots() == [{"robot_id": "robot_001", "online": True}]
