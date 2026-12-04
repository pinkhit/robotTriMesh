"""Exercise application callbacks and the DDS triangle with real ROS nodes."""

import time
from collections.abc import Callable
from unittest.mock import Mock

import pytest
from pydantic import ValidationError
from rclpy.context import Context
from rclpy.executors import SingleThreadedExecutor
from rclpy.node import Node
from std_msgs.msg import String

from cloud_service.player import PlayerNode
from robot.hardware import RobotHardware
from robot.node import RobotNode
from shared.messages import ProcessedMessage, SensorMessage, StatusMessage
from shared.qos import RELIABLE_QOS, TELEMETRY_QOS
from shared.serialization import encode_message
from shared.topics import (
    COMMAND_TOPIC,
    PROCESSED_TOPIC,
    SENSOR_TOPIC,
    STATUS_TOPIC,
    robot_namespace,
)
from user.node import UserNode


def spin_until(
    executor: SingleThreadedExecutor,
    predicate: Callable[[], bool],
    timeout: float = 10.0,
) -> None:
    """Spin until an observable result arrives, with a bounded discovery wait."""
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, "Timed out waiting for ROS communication"
        executor.spin_once(timeout_sec=0.05)


def test_application_triangle_and_shutdown(capfd) -> None:
    context = Context()
    context.init(args=[], domain_id=177)
    executor = SingleThreadedExecutor(context=context)
    # The injected object exposes only the hardware protocol, not simulator state.
    hardware = Mock(spec=RobotHardware)
    hardware.read_sensor.return_value = 25.5
    nodes = []
    captured_logs = []

    def logged(*messages):
        output = capfd.readouterr()
        captured_logs.append(output.out + output.err)
        return all(message in "".join(captured_logs) for message in messages)

    try:
        robot = RobotNode("robot_001", hardware, context=context)
        nodes.append(robot)
        player = PlayerNode("robot_001", context=context)
        nodes.append(player)
        user = UserNode("robot_001", context=context)
        nodes.append(user)
        probe = Node("probe", namespace=robot_namespace("robot_001"), context=context)
        nodes.append(probe)
        received: dict[str, list[str]] = {}
        publishers = {}
        for topic, qos in (
            (SENSOR_TOPIC, TELEMETRY_QOS), (COMMAND_TOPIC, RELIABLE_QOS),
            (PROCESSED_TOPIC, TELEMETRY_QOS), (STATUS_TOPIC, RELIABLE_QOS),
        ):
            received[topic] = []
            probe.create_subscription(
                String, topic,
                lambda message, topic=topic: received[topic].append(message.data), qos,
            )
            publishers[topic] = probe.create_publisher(String, topic, qos)
        for node in nodes:
            executor.add_node(node)

        spin_until(executor, lambda: (
            robot.sensor_pub.get_subscription_count() == 3
            and player.processed_pub.get_subscription_count() == 2
            and user.command_pub.get_subscription_count() == 2
            and player.status_pub.get_subscription_count() == 4
        ))
        spin_until(executor, lambda: (
            encode_message(SensorMessage(state=25.5)).data in received[SENSOR_TOPIC]
            and encode_message(ProcessedMessage(state=25.5, status="normal")).data
            in received[PROCESSED_TOPIC]
        ))
        assert robot.sensor_timer.timer_period_ns == 1_000_000_000
        assert received[COMMAND_TOPIC] == []
        hardware.forward.assert_not_called()

        # Reannounce after discovery so volatile startup readiness is observable.
        player.publish_ready()
        spin_until(executor, lambda: encode_message(
            StatusMessage(source="player", status="ready")
        ).data in received[STATUS_TOPIC])

        for publisher in publishers.values():
            publisher.publish(String(data="not JSON"))
        publishers[COMMAND_TOPIC].publish(String(data='{"command":"left"}'))
        publishers[SENSOR_TOPIC].publish(String(data='{"state":NaN}'))
        spin_until(executor, lambda: '{"command":"left"}' in received[COMMAND_TOPIC])
        with pytest.raises(ValidationError):
            user.publish_command("left")

        for state, status in ((49.9, "normal"), (50.0, "warning")):
            publishers[SENSOR_TOPIC].publish(encode_message(SensorMessage(state=state)))
            expected = encode_message(ProcessedMessage.model_validate(
                {"state": state, "status": status}
            )).data
            spin_until(executor, lambda: expected in received[PROCESSED_TOPIC])

        hardware.forward.assert_not_called()
        hardware.stop.assert_not_called()
        for command, movement in (("forward", "forward"), ("stop", "stopped")):
            user.publish_command(command)
            acknowledgment = encode_message(
                StatusMessage.model_validate({"source": "robot", "movement": movement})
            ).data
            notification = encode_message(StatusMessage.model_validate({
                "source": "user_001", "status": "command_sent", "command": command
            })).data
            spin_until(executor, lambda: (
                acknowledgment in received[STATUS_TOPIC]
                and notification in received[STATUS_TOPIC]
                and logged(
                    f"[ROBOT ACK] {movement.upper()} {acknowledgment}",
                    f"[USER DATA RECEIVED] {notification}",
                )
            ))
        hardware.forward.assert_called_once_with()
        hardware.stop.assert_called_once_with()
    finally:
        executor.shutdown()
        try:
            for node in reversed(nodes):
                node.destroy_node()
            assert context.ok(), "Nodes must not shut down their caller's context"
        finally:
            context.try_shutdown()
    assert hardware.stop.call_count == 2  # Command stop plus node destruction.
    output = capfd.readouterr()
    logs = "".join(captured_logs) + output.out + output.err
    assert '[SENSOR] {"state":25.5}' in logs
    assert '[PLAYER] {"state":25.5,"status":"normal"}' in logs
    for command, movement in (("forward", "FORWARD"), ("stop", "STOPPED")):
        assert f'[COMMAND SENT] {{"command":"{command}"}}' in logs
        assert f'[ROBOT ACK] {movement} {{"source":"robot","movement":"{movement.lower()}"}}' in logs
        assert f'[USER DATA SENT] {{"source":"user_001","status":"command_sent","command":"{command}"}}' in logs
