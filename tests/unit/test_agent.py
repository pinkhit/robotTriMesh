"""Agent retries and ownership handling using HTTPX's in-memory transport."""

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

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        outcome = next(outcomes)
        if isinstance(outcome, Exception):
            raise outcome
        return httpx.Response(outcome)

    sleep = Mock(side_effect=[None] * 6 + [KeyboardInterrupt])
    monkeypatch.setattr(agent.time, "sleep", sleep)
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
    assert sleep.call_count == 7
    assert all(call.args == (2.0,) for call in sleep.call_args_list)
    assert logger.info.call_args_list.count(call("Cloud connection recovered")) == 2
    assert not any(
        "heartbeat" in entry.args[0].lower() for entry in logger.info.call_args_list
    )


@pytest.mark.parametrize("responses", [[409], [200, 409]])
def test_conflict_is_fatal_during_registration_or_heartbeat(
    monkeypatch: pytest.MonkeyPatch, responses: list[int]
) -> None:
    outcomes = iter(responses)
    sleep = Mock()
    monkeypatch.setattr(agent.time, "sleep", sleep)
    with httpx.Client(
        base_url="http://cloud:8000",
        transport=httpx.MockTransport(lambda request: httpx.Response(next(outcomes))),
    ) as client:
        with pytest.raises(httpx.HTTPStatusError) as error:
            agent.run_agent("robot_001", INSTANCE_ID, client)
    assert error.value.response.status_code == 409
    assert sleep.call_count == len(responses) - 1


def test_registration_404_is_not_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    sleep = Mock()
    monkeypatch.setattr(agent.time, "sleep", sleep)
    with httpx.Client(
        base_url="http://cloud:8000",
        transport=httpx.MockTransport(lambda request: httpx.Response(404)),
    ) as client:
        with pytest.raises(httpx.HTTPStatusError):
            agent.run_agent("robot_001", INSTANCE_ID, client)
    sleep.assert_not_called()


@pytest.mark.parametrize("shutdown", ["interrupt", "sigterm", "conflict"])
def test_main_closes_client_on_shutdown(
    monkeypatch: pytest.MonkeyPatch, shutdown: str,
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
    monkeypatch.setattr(sys, "argv", [
        "robot.main", "--robot-id", "robot_001", "--cloud-url", "http://cloud:8000"
    ])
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
    identity.assert_called_once_with()
    assert constructor.call_args.kwargs["timeout"] == httpx.Timeout(2.0)
