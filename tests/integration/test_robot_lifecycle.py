"""Local lifecycle ownership and recovery using real ROS resources."""

import time

import pytest
from rclpy.context import Context
from rclpy.executors import SingleThreadedExecutor
from rclpy.node import Node
from std_msgs.msg import String

from robot.lifecycle import RobotLifecycle
from robot.node import RobotNode
from robot.simulator import SimulatedJetBot
from shared.messages import CommandMessage, SensorMessage
from shared.qos import RELIABLE_QOS, TELEMETRY_QOS
from shared.serialization import encode_message
from shared.topics import COMMAND_TOPIC, SENSOR_TOPIC, robot_namespace


def test_activation_callbacks_deactivation_and_reactivation(monkeypatch):
    monkeypatch.setenv("ROS_DOMAIN_ID", "178")
    hardware = SimulatedJetBot(sensor_value=37.5)
    lifecycle = RobotLifecycle("lifecycle_001", hardware)
    context = Context()
    context.init(args=[])
    executor = SingleThreadedExecutor(context=context)
    probe = Node("probe", namespace=robot_namespace("lifecycle_001"), context=context)
    executor.add_node(probe)
    readings = []
    probe.create_subscription(
        String, SENSOR_TOPIC, lambda message: readings.append(message.data), TELEMETRY_QOS
    )
    commands = probe.create_publisher(String, COMMAND_TOPIC, RELIABLE_QOS)

    def spin_until(predicate):
        deadline = time.monotonic() + 10.0
        while not predicate():
            assert time.monotonic() < deadline, "Timed out waiting for Robot callbacks"
            lifecycle.spin_once(timeout_sec=0.02)
            executor.spin_once(timeout_sec=0.02)

    try:
        for _ in range(2):
            lifecycle.activate()
            readings.clear()
            spin_until(lambda: readings and commands.get_subscription_count() == 1)
            assert encode_message(SensorMessage(state=37.5)).data in readings
            commands.publish(encode_message(CommandMessage(command="forward")))
            spin_until(lambda: hardware.movement == "forward")
            lifecycle.deactivate()
            assert hardware.movement == "stopped"
            lifecycle.deactivate()
            lifecycle.spin_once(timeout_sec=0.0)
            assert hardware.movement == "stopped"
    finally:
        lifecycle.deactivate()
        executor.shutdown()
        probe.destroy_node()
        context.try_shutdown()
        context.destroy()


@pytest.mark.parametrize("failure_at", ["timer", "attach"])
def test_failed_activation_stops_hardware_releases_nodes_and_allows_retry(
    monkeypatch, failure_at
):
    monkeypatch.setenv("ROS_DOMAIN_ID", "178")
    hardware = SimulatedJetBot()
    lifecycle = RobotLifecycle("lifecycle_001", hardware)
    failed_nodes = []

    def fail(owner, *args, **kwargs):
        failed_nodes.append(owner if failure_at == "timer" else args[0])
        raise RuntimeError("Activation failed")

    try:
        hardware.forward()
        # Fail after real ROS endpoints exist, either during node construction
        # or while transferring the completed node to its executor.
        with monkeypatch.context() as patch:
            if failure_at == "timer":
                patch.setattr(RobotNode, "create_timer", fail)
            else:
                patch.setattr(SingleThreadedExecutor, "add_node", fail)
            with pytest.raises(RuntimeError, match="Activation failed"):
                lifecycle.activate()
        assert hardware.movement == "stopped"
        assert list(failed_nodes[0].publishers) == []
        assert list(failed_nodes[0].subscriptions) == []
        lifecycle.deactivate()
        lifecycle.activate()
        lifecycle.spin_once(timeout_sec=0.0)
    finally:
        lifecycle.deactivate()
