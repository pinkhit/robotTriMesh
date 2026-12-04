"""Agent sessions, retries, and shutdown using HTTPX's in-memory transport."""

import json
import logging
import signal
import sys
from unittest.mock import Mock, call
from uuid import UUID

import httpx
import pytest

from robot import main as agent

INSTANCE_ID = UUID("0f47f126-4d14-4ab2-a05e-98dbbfbb87bc")
SESSION_ID = UUID("141795d2-a1cc-40e7-a28a-92be95c0d854")
OTHER_SESSION_ID = UUID("a2e168f9-5a35-4bc4-b7bd-fb81d962e175")
SESSION = {
    "session_id": str(SESSION_ID), "robot_id": "robot_001",
    "ros_domain_id": 42, "namespace": "/robot/robot_001",
}


@pytest.fixture(autouse=True)
def lifecycle(monkeypatch):
    """Advance deterministic time through idle sleeps and mocked ROS waits."""
    now = [0.0]

    def advance(seconds):
        now[0] += seconds

    lifecycle = Mock(spec=agent.RobotLifecycle)
    lifecycle.spin_once.side_effect = lambda timeout_sec: advance(timeout_sec)
    monkeypatch.setattr(agent.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(agent.time, "sleep", Mock(side_effect=advance))
    monkeypatch.setattr(agent, "RobotLifecycle", Mock(return_value=lifecycle))
    monkeypatch.setattr(agent, "SimulatedJetBot", Mock())
    monkeypatch.setenv("ROS_DOMAIN_ID", "42")
    return lifecycle


def session_response(assignment):
    return httpx.Response(200, json={"session": assignment})


@pytest.mark.parametrize("outcome", [
    session_response(None), httpx.Response(404), httpx.Response(503),
    httpx.ConnectError("offline"), httpx.Response(200, content="invalid JSON"),
] + [session_response(SESSION | patch) for patch in [
    {"robot_id": "robot_002"}, {"namespace": "/robot/robot_002"},
    {"ros_domain_id": 43}, {"ros_domain_id": "42"}, {"session_id": "invalid"},
]])
def test_session_transitions_and_rejection(monkeypatch, lifecycle, outcome):
    logger = Mock(spec=logging.Logger)
    monkeypatch.setattr(agent, "LOGGER", logger)
    outcomes = iter([
        httpx.Response(200), session_response(SESSION), session_response(SESSION),
        session_response(SESSION | {"session_id": str(OTHER_SESSION_ID)}),
        outcome, session_response(SESSION), session_response(SESSION),
    ])

    def respond(request):
        result = next(outcomes, KeyboardInterrupt())
        if isinstance(result, BaseException):
            raise result
        return result

    with httpx.Client(
        base_url="http://cloud:8000", transport=httpx.MockTransport(respond)
    ) as client:
        with pytest.raises(KeyboardInterrupt):
            agent.run_agent("robot_001", INSTANCE_ID, client)

    transitions = [entry for entry in logger.info.call_args_list
                   if entry.args[0].startswith("Session ")]
    expected = [
        call("Session assigned: %s", SESSION_ID),
        call("Session replaced: %s -> %s", SESSION_ID, OTHER_SESSION_ID),
        call("Session removed: %s", OTHER_SESSION_ID),
        call("Session assigned: %s", SESSION_ID),
    ]
    assert transitions == expected
    assert [entry for entry in lifecycle.method_calls if entry[0] != "spin_once"] == [
        call.activate(), call.deactivate(), call.activate(), call.deactivate(),
        call.activate(), call.deactivate(),
    ]
    assert lifecycle.spin_once.call_count > 0
    assert all(0 < entry.kwargs["timeout_sec"] <= 0.05
               for entry in lifecycle.spin_once.call_args_list)


def test_retry_and_reregistration_keep_instance_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    logger = Mock(spec=logging.Logger)
    monkeypatch.setattr(agent, "LOGGER", logger)
    outcomes = iter([
        httpx.ConnectError("offline"), 503, 200, 200,
        httpx.ReadTimeout("cloud restart"), 404, 200, 200,
    ])
    requests = []
    request_times = []

    def respond(request: httpx.Request) -> httpx.Response:
        outcome = next(outcomes, KeyboardInterrupt())
        if isinstance(outcome, KeyboardInterrupt):
            raise outcome
        requests.append(request)
        request_times.append(agent.time.monotonic())
        if isinstance(outcome, Exception):
            raise outcome
        return httpx.Response(outcome, json={"session": None})

    with httpx.Client(
        base_url="http://cloud:8000", transport=httpx.MockTransport(respond)
    ) as client:
        with pytest.raises(KeyboardInterrupt):
            agent.run_agent("robot_001", INSTANCE_ID, client)

    assert [request.url.path for request in requests] == [
        "/robots/register", "/robots/register", "/robots/register",
        "/robots/robot_001/heartbeat", "/robots/robot_001/heartbeat",
        "/robots/robot_001/heartbeat", "/robots/register",
        "/robots/robot_001/heartbeat",
    ]
    for request in requests:
        expected = {"instance_id": str(INSTANCE_ID)}
        if request.url.path == "/robots/register":
            expected["robot_id"] = "robot_001"
        assert json.loads(request.content) == expected
    assert request_times == [0, 2, 4, 6, 8, 10, 10, 12]
    assert agent.time.sleep.call_args_list == [call(2.0)] * 7
    agent.RobotLifecycle.return_value.spin_once.assert_not_called()
    assert logger.info.call_args_list.count(call("Cloud connection recovered")) == 2


@pytest.mark.parametrize("responses", [[409], [200, 409], [404]])
def test_permanent_http_errors_are_not_retried(
    monkeypatch: pytest.MonkeyPatch, responses: list[int]
) -> None:
    outcomes = iter(responses)
    with httpx.Client(
        base_url="http://cloud:8000",
        transport=httpx.MockTransport(lambda request: httpx.Response(next(outcomes))),
    ) as client:
        with pytest.raises(httpx.HTTPStatusError) as error:
            agent.run_agent("robot_001", INSTANCE_ID, client)
    assert error.value.response.status_code == responses[-1]
    assert agent.time.sleep.call_count == len(responses) - 1


@pytest.mark.parametrize("method", ["activate", "spin_once", "deactivate"])
def test_ros_errors_propagate_instead_of_retrying(lifecycle, method):
    getattr(lifecycle, method).side_effect = ValueError("ROS failure")
    responses = iter([httpx.Response(200), session_response(SESSION), session_response(None)])
    requests = []

    def respond(request):
        requests.append(request)
        return next(responses)

    with httpx.Client(
        base_url="http://cloud:8000", transport=httpx.MockTransport(respond)
    ) as client:
        with pytest.raises(ValueError, match="ROS failure"):
            agent.run_agent("robot_001", INSTANCE_ID, client)
    assert len(requests) == (3 if method == "deactivate" else 2)
    assert lifecycle.deactivate.call_count == (2 if method == "deactivate" else 1)


@pytest.mark.parametrize("shutdown,url_source", [
    ("interrupt", "explicit"), ("sigterm", "environment"), ("conflict", "default"),
])
def test_main_closes_client_on_shutdown(
    monkeypatch: pytest.MonkeyPatch, lifecycle, shutdown: str, url_source: str,
) -> None:
    logger = Mock(spec=logging.Logger)
    monkeypatch.setattr(agent, "LOGGER", logger)
    client = httpx.Client(
        base_url="http://cloud:8000",
        transport=httpx.MockTransport(
            lambda request: httpx.Response(409 if shutdown == "conflict" else 200)
        ),
    )
    constructor = Mock(return_value=client)
    identity = Mock(return_value=INSTANCE_ID)
    monkeypatch.setattr(agent.httpx, "Client", constructor)
    monkeypatch.setattr(agent, "uuid4", identity)
    monkeypatch.setenv("CLOUD_URL", "http://environment:8000")
    arguments = ["robot.main", "--robot-id", "robot_001"]
    if url_source == "explicit":
        arguments += ["--cloud-url", "http://explicit:8000"]
    elif url_source == "default":
        monkeypatch.delenv("CLOUD_URL")
    monkeypatch.setattr(sys, "argv", arguments)
    if shutdown == "sigterm":
        monkeypatch.setattr(
            agent.time, "sleep", lambda seconds: signal.raise_signal(signal.SIGTERM)
        )
    else:
        monkeypatch.setattr(agent.time, "sleep", Mock(side_effect=KeyboardInterrupt))

    if shutdown == "conflict":
        with pytest.raises(SystemExit) as error:
            agent.main()
        assert error.value.code == 1
        assert "another active instance" in logger.error.call_args.args[0]
    else:
        agent.main()

    assert client.is_closed
    lifecycle.deactivate.assert_called_once_with()
    agent.SimulatedJetBot.assert_called_once_with()
    agent.RobotLifecycle.assert_called_once_with("robot_001", agent.SimulatedJetBot.return_value)
    identity.assert_called_once_with()
    assert constructor.call_args.kwargs["timeout"] == httpx.Timeout(2.0)
    assert constructor.call_args.kwargs["base_url"] == {
        "explicit": "http://explicit:8000", "environment": "http://environment:8000",
        "default": "http://cloud:8000",
    }[url_source]
