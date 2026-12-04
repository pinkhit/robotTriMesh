"""User HTTP contracts, retry identity, and configuration validation."""

import json
from uuid import UUID

import httpx
import pytest

from shared.session import SessionConfiguration
from user.connection import UserConnection

SESSION_ID = UUID("141795d2-a1cc-40e7-a28a-92be95c0d854")
CONFIGURATION = {
    "session_id": str(SESSION_ID), "robot_id": "robot_001",
    "ros_domain_id": 42, "namespace": "/robot/robot_001",
}


@pytest.fixture(autouse=True)
def ros_environment(monkeypatch):
    monkeypatch.setenv("ROS_DOMAIN_ID", "42")


def test_connection_retry_renewal_and_disconnect_keep_one_identity():
    requests = []

    def respond(request):
        requests.append(request)
        if len(requests) == 1:
            raise httpx.ReadTimeout("Player startup response lost")
        return httpx.Response(204) if request.method == "DELETE" else httpx.Response(
            200, json=CONFIGURATION
        )

    with httpx.Client(base_url="http://cloud", transport=httpx.MockTransport(respond)) as client:
        connection = UserConnection("robot_001", client)
        with pytest.raises(httpx.ReadTimeout):
            connection.connect()
        configuration = connection.connect()
        assert isinstance(configuration, SessionConfiguration)
        assert connection.connect() == connection.heartbeat() == configuration
        connection.disconnect()
        connection.disconnect()
        assert connection.session_id is None
        assert not client.is_closed
    assert client.is_closed
    assert [request.method for request in requests] == ["POST"] * 4 + ["DELETE"]
    assert [request.url.path for request in requests] == [
        "/robots/robot_001/connect",
    ] * 3 + [f"/sessions/{SESSION_ID}/heartbeat", f"/sessions/{SESSION_ID}"]
    assert all(json.loads(request.content) == {"instance_id": str(connection.instance_id)}
               for request in requests)
    assert [request.extensions["timeout"]["read"] for request in requests] == [15, 15, 15, 2, 10]


@pytest.mark.parametrize("status,message", [
    (404, "unavailable"), (409, "ownership conflict"), (503, "initialization failed"),
])
def test_rejected_connection_has_a_clear_error(status, message):
    with httpx.Client(base_url="http://cloud", transport=httpx.MockTransport(
        lambda request: httpx.Response(status)
    )) as client:
        connection = UserConnection("robot_001", client)
        with pytest.raises(httpx.HTTPStatusError, match=message):
            connection.connect()
        assert connection.session_id is None


@pytest.mark.parametrize("patch", [
    {"robot_id": "robot_002"}, {"namespace": "/robot/robot_002"}, {"ros_domain_id": 43},
])
def test_incompatible_configuration_is_rejected_but_can_be_disconnected(patch):
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(204) if request.method == "DELETE" else httpx.Response(
            200, json=CONFIGURATION | patch
        )

    with httpx.Client(base_url="http://cloud", transport=httpx.MockTransport(respond)) as client:
        connection = UserConnection("robot_001", client)
        with pytest.raises(ValueError, match="local robot/ROS"):
            connection.connect()
        assert connection.session_id == SESSION_ID
        connection.disconnect()
    assert requests[-1].url.path == f"/sessions/{SESSION_ID}"
    assert json.loads(requests[-1].content) == {"instance_id": str(connection.instance_id)}


def test_failed_session_operations_retain_identity_for_cleanup():
    responses = iter([
        httpx.Response(200, json=CONFIGURATION),
        httpx.Response(200, json=CONFIGURATION | {"session_id": str(UUID(int=1))}),
        httpx.Response(503), httpx.Response(204),
    ])
    with httpx.Client(base_url="http://cloud", transport=httpx.MockTransport(
        lambda request: next(responses)
    )) as client:
        connection = UserConnection("robot_001", client)
        connection.connect()
        with pytest.raises(ValueError, match="different session"):
            connection.heartbeat()
        with pytest.raises(httpx.HTTPStatusError):
            connection.disconnect()
        assert connection.session_id == SESSION_ID
        connection.disconnect()
        assert connection.session_id is None
