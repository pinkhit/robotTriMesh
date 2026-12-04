"""Interactive scheduling, input isolation, and cleanup boundaries."""

import io
import signal
import sys
from queue import Queue
from unittest.mock import ANY, Mock, call
from uuid import uuid4

import httpx
import pytest

from user import main as cli
from user import lifecycle as ros


@pytest.fixture
def execution(monkeypatch):
    now = [0.0]
    lifecycle = Mock()

    def spin(timeout_sec):
        now[0] += timeout_sec

    lifecycle.spin_once.side_effect = spin
    monkeypatch.setattr(cli.time, "monotonic", lambda: now[0])
    return lifecycle, now


def test_input_reader_enqueues_commands_and_eof(monkeypatch):
    monkeypatch.setattr(sys, "stdin", io.StringIO(" forward \nNope\n"))
    commands = Queue()
    cli._read_commands(commands)
    assert [commands.get_nowait() for _ in range(3)] == ["forward", "nope", None]


@pytest.mark.parametrize("exit_command", ["disconnect", None])
def test_discovery_and_idle_input_do_not_starve_heartbeats(execution, capsys, exit_command):
    lifecycle, now = execution
    connection, node, commands = Mock(), Mock(), Queue()
    commands.put("forward")  # Rejected before discovery, never replayed later.
    for endpoint, method in (
        (node.command_pub, "get_subscription_count"),
        (node.sensor_sub, "get_publisher_count"),
        (node.processed_sub, "get_publisher_count"),
    ):
        getattr(endpoint, method).side_effect = lambda: int(now[0] >= 3.0)
    advance = lifecycle.spin_once.side_effect

    def spin(timeout_sec):
        advance(timeout_sec)
        if now[0] >= 12.0 and commands.empty():
            for command in ("forward", "stop", "invalid", exit_command):
                commands.put(command)

    lifecycle.spin_once.side_effect = spin
    cli._session_loop(connection, lifecycle, node, commands)
    assert connection.heartbeat.call_count >= 6
    assert node.publish_command.call_args_list == [call("forward"), call("stop")]
    assert all(0 <= entry.kwargs["timeout_sec"] <= 0.05
               for entry in lifecycle.spin_once.call_args_list)
    output = capsys.readouterr().out
    assert "movement commands are disabled" in output
    assert "Connected. Commands" in output
    assert "Invalid command" in output


@pytest.mark.parametrize("missing", ["command_pub", "sensor_sub", "processed_sub"])
def test_each_dds_direction_is_required_with_bounded_discovery(execution, missing):
    lifecycle, _ = execution
    connection, node = Mock(), Mock()
    node.command_pub.get_subscription_count.return_value = 1
    node.sensor_sub.get_publisher_count.return_value = 1
    node.processed_sub.get_publisher_count.return_value = 1
    endpoint = getattr(node, missing)
    method = "get_subscription_count" if missing == "command_pub" else "get_publisher_count"
    getattr(endpoint, method).return_value = 0
    with pytest.raises(TimeoutError, match="DDS discovery"):
        cli._session_loop(connection, lifecycle, node, Queue())
    assert connection.heartbeat.call_count >= 4
    node.publish_command.assert_not_called()


def test_failed_renewal_exits_before_queued_movement(execution):
    lifecycle, now = execution
    connection, node, commands = Mock(), Mock(), Queue()
    node.command_pub.get_subscription_count.return_value = 1
    node.sensor_sub.get_publisher_count.return_value = 1
    node.processed_sub.get_publisher_count.return_value = 1
    connection.heartbeat.side_effect = httpx.ConnectError("offline")
    advance = lifecycle.spin_once.side_effect

    def spin(timeout_sec):
        advance(timeout_sec)
        if now[0] >= 2.0:
            commands.put("forward")

    lifecycle.spin_once.side_effect = spin
    with pytest.raises(httpx.ConnectError):
        cli._session_loop(connection, lifecycle, node, commands)
    node.publish_command.assert_not_called()


@pytest.mark.parametrize("scenario", ["interrupt", "network", "timeout", "conflict"])
def test_bounded_connection_retry_and_cleanup_even_if_delete_fails(monkeypatch, capsys, scenario):
    trace = Mock()
    connection, lifecycle, node = trace.connection, trace.lifecycle, trace.node
    connection.instance_id = uuid4()
    lifecycle.activate.return_value = node
    replies = {
        "interrupt": [httpx.ReadTimeout("ambiguous"), Mock()],
        "network": [Mock()],
        "timeout": [httpx.ReadTimeout("ambiguous"), httpx.ReadTimeout("ambiguous")],
        "conflict": [httpx.HTTPStatusError(
            "ownership conflict", request=Mock(), response=Mock(status_code=409)
        )],
    }[scenario]
    connection.connect.side_effect = replies
    connection.disconnect.side_effect = httpx.ConnectError("teardown failed")
    monkeypatch.setattr(cli, "UserConnection", Mock(return_value=connection))
    monkeypatch.setattr(ros, "UserLifecycle", Mock(return_value=lifecycle))
    monkeypatch.setattr(cli, "Thread", Mock())
    monkeypatch.setattr(cli, "_session_loop", Mock(side_effect=(
        lambda *args: signal.raise_signal(signal.SIGTERM)
    ) if scenario == "interrupt" else httpx.ConnectError("lost session")))
    client = httpx.Client()
    monkeypatch.setattr(cli.httpx, "Client", Mock(return_value=client))
    monkeypatch.setattr(sys, "argv", ["user.main", "connect", "robot_001"])
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 1
    assert client.is_closed
    cli.UserConnection.assert_called_once_with("robot_001", client)
    ros.UserLifecycle.assert_called_once_with("robot_001", connection.instance_id)
    assert connection.connect.call_count == len(replies)
    assert ("Sending safety stop before disconnect." in capsys.readouterr().out) == (scenario == "interrupt")
    if scenario == "interrupt":
        assert trace.method_calls[-4:] == [
            call.node.publish_command("stop"),
            call.node.command_pub.wait_for_all_acked(ANY),
            call.lifecycle.deactivate(), call.connection.disconnect(),
        ]
    else:
        node.publish_command.assert_not_called()
        assert trace.method_calls[-2:] == [call.lifecycle.deactivate(), call.connection.disconnect()]
