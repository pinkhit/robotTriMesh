"""Robot ROS node and a simulated-hardware demonstration entry point."""

import argparse

import rclpy
from pydantic import ValidationError
from rclpy.context import Context
from rclpy.executors import ExternalShutdownException
from rclpy.node import Node
from std_msgs.msg import String

from robot.hardware import RobotHardware
from shared.messages import CommandMessage, SensorMessage, StatusMessage
from shared.qos import RELIABLE_QOS, TELEMETRY_QOS
from shared.serialization import decode_message, encode_message
from shared.topics import COMMAND_TOPIC, SENSOR_TOPIC, STATUS_TOPIC, robot_namespace


class RobotNode(Node):
    """Bridge ROS commands and telemetry to hardware accessed serially.

    The caller initializes ROS and owns the node's lifetime. Destroying this node
    stops its hardware; acknowledgments mean the hardware method returned, not
    that physical motion has been independently measured.
    """

    def __init__(
        self, robot_id: str, hardware: RobotHardware, *, context: Context | None = None
    ) -> None:
        """Create publishers, subscriptions, and the one-second sensor timer.

        Args:
            robot_id: Identifier accepted by robot_namespace().
            hardware: Borrowed movement and sensor implementation; caller owns it.
            context: Initialized ROS context, or the process default.
        """
        super().__init__("robot", namespace=robot_namespace(robot_id), context=context)
        self._hardware = hardware
        try:
            self.sensor_pub = self.create_publisher(String, SENSOR_TOPIC, TELEMETRY_QOS)
            self.status_pub = self.create_publisher(String, STATUS_TOPIC, RELIABLE_QOS)
            self.command_sub = self.create_subscription(
                String, COMMAND_TOPIC, self.on_command, RELIABLE_QOS
            )
            self.status_sub = self.create_subscription(
                String, STATUS_TOPIC, self.on_status, RELIABLE_QOS
            )
            self.sensor_timer = self.create_timer(1.0, self.publish_sensor)
            self.get_logger().info("Robot initialized")
        except BaseException:
            # A failed constructor returns no node to its caller. Release any
            # endpoints already created here; shutting down Context is insufficient.
            self.destroy_node()
            raise

    def publish_sensor(self) -> None:
        """Read hardware and publish validated telemetry."""
        try:
            payload = SensorMessage(state=self._hardware.read_sensor())
        except ValidationError as exc:
            self.get_logger().warning(f"Invalid sensor reading: {exc}")
            return
        self.sensor_pub.publish(encode_message(payload))
        self.get_logger().info(f"Sensor published: {payload.model_dump_json()}")

    def on_command(self, message: String) -> None:
        """Validate and execute a command, then acknowledge a successful call."""
        try:
            payload = decode_message(message, CommandMessage)
        except ValidationError as exc:
            self.get_logger().warning(f"Invalid command: {exc}")
            return
        self.get_logger().info(f"Command received: {payload.model_dump_json()}")
        if payload.command == "forward":
            self._hardware.forward()
        else:
            self._hardware.stop()
        acknowledgment = StatusMessage(
            source="robot",
            movement="forward" if payload.command == "forward" else "stopped",
        )
        self.status_pub.publish(encode_message(acknowledgment))

    def on_status(self, message: String) -> None:
        """Validate and log a participant's status notification."""
        try:
            payload = decode_message(message, StatusMessage)
        except ValidationError as exc:
            self.get_logger().warning(f"Invalid status: {exc}")
            return
        self.get_logger().info(
            f"Status received: {payload.model_dump_json(exclude_none=True)}"
        )

    def destroy_node(self) -> None:
        """Stop hardware and release ROS resources, even if stopping raises."""
        try:
            self._hardware.stop()
            # ROS's signal handler may have already invalidated rosout.
            if self.context.ok():
                self.get_logger().info("Hardware stopped during shutdown")
        finally:
            super().destroy_node()


def main() -> None:
    """Run a Robot with simulated hardware until interrupted."""
    from robot.simulator import SimulatedJetBot

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--robot-id", default="robot_001")
    parser.add_argument("--sensor-value", type=float, default=25.5)
    args = parser.parse_args()
    hardware = SimulatedJetBot(sensor_value=args.sensor_value)
    rclpy.init(args=[])
    node = None
    try:
        node = RobotNode(args.robot_id, hardware)
        rclpy.spin(node)
    except (KeyboardInterrupt, ExternalShutdownException):
        pass
    finally:
        try:
            if node is not None:
                node.destroy_node()
            else:
                hardware.stop()
        finally:
            rclpy.try_shutdown()


if __name__ == "__main__":
    main()
