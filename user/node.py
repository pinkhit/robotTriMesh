"""User ROS node with passive monitoring and explicit one-command demonstration."""

import argparse
import time
from typing import get_args

import rclpy
from pydantic import ValidationError
from rclpy.context import Context
from rclpy.duration import Duration
from rclpy.executors import ExternalShutdownException
from rclpy.node import Node
from std_msgs.msg import String

from shared.messages import (
    Command,
    CommandMessage,
    ProcessedMessage,
    SensorMessage,
    StatusMessage,
)
from shared.qos import RELIABLE_QOS, TELEMETRY_QOS
from shared.serialization import decode_message, encode_message
from shared.topics import (
    COMMAND_TOPIC,
    PROCESSED_TOPIC,
    SENSOR_TOPIC,
    STATUS_TOPIC,
    robot_namespace,
)


class UserNode(Node):
    """Monitor a robot and publish commands only when explicitly requested."""

    def __init__(
        self, robot_id: str, user_id: str = "user_001", *,
        context: Context | None = None,
    ) -> None:
        """Create monitoring subscriptions and command/status publishers.

        Args:
            robot_id: Identifier accepted by robot_namespace().
            user_id: ROS node name and status source; robot/player are reserved.
            context: Initialized ROS context, or the process default.

        Raises:
            ValueError: If user_id uses a reserved participant source.
        """
        if user_id in ("robot", "player"):
            raise ValueError("user_id cannot be robot or player")
        super().__init__(user_id, namespace=robot_namespace(robot_id), context=context)
        self.user_id = user_id
        try:
            self.command_pub = self.create_publisher(String, COMMAND_TOPIC, RELIABLE_QOS)
            self.status_pub = self.create_publisher(String, STATUS_TOPIC, RELIABLE_QOS)
            self.sensor_sub = self.create_subscription(
                String, SENSOR_TOPIC, self.on_sensor, TELEMETRY_QOS
            )
            self.processed_sub = self.create_subscription(
                String, PROCESSED_TOPIC, self.on_processed, TELEMETRY_QOS
            )
            self.status_sub = self.create_subscription(
                String, STATUS_TOPIC, self.on_status, RELIABLE_QOS
            )
            self.get_logger().info("User monitoring; no automatic movement commands")
        except BaseException:
            # The caller never receives a failed constructor's node, and Context
            # shutdown alone does not destroy its already-created endpoints.
            self.destroy_node()
            raise

    def publish_command(self, command: str) -> None:
        """Publish a validated command and its notification.

        Args:
            command: 'forward' or 'stop'.

        Raises:
            pydantic.ValidationError: If a payload is invalid; nothing is sent.
        """
        payload = CommandMessage.model_validate({"command": command})
        notification = StatusMessage(
            source=self.user_id, status="command_sent", command=payload.command
        )
        self.command_pub.publish(encode_message(payload))
        self.get_logger().info(
            f"[COMMAND SENT] {payload.model_dump_json()} — awaiting [ROBOT ACK]"
        )
        self.status_pub.publish(encode_message(notification))
        self.get_logger().info(
            f"[USER DATA SENT] {notification.model_dump_json(exclude_none=True)}"
        )

    def on_sensor(self, message: String) -> None:
        """Validate and log raw telemetry."""
        try:
            payload = decode_message(message, SensorMessage)
        except ValidationError as exc:
            self.get_logger().warning(f"Invalid sensor: {exc}")
            return
        self.get_logger().info(f"[SENSOR] {payload.model_dump_json()}")

    def on_processed(self, message: String) -> None:
        """Validate and log Player analysis."""
        try:
            payload = decode_message(message, ProcessedMessage)
        except ValidationError as exc:
            self.get_logger().warning(f"Invalid processed: {exc}")
            return
        self.get_logger().info(f"[PLAYER] {payload.model_dump_json()}")

    def on_status(self, message: String) -> None:
        """Validate and log a participant's status notification."""
        try:
            payload = decode_message(message, StatusMessage)
        except ValidationError as exc:
            self.get_logger().warning(f"Invalid status: {exc}")
            return
        if payload.source == "robot":
            label = f"[ROBOT ACK] {payload.movement}".upper()
        elif payload.source == "player":
            label = "[PLAYER STATUS]"
        else:
            label = "[USER STATUS]"
        self.get_logger().info(f"{label} {payload.model_dump_json(exclude_none=True)}")


def main() -> None:
    """Monitor continuously, or explicitly send one command and exit."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--robot-id", default="robot_001")
    parser.add_argument("--user-id", default="user_001")
    parser.add_argument("--command", choices=get_args(Command))
    args = parser.parse_args()
    rclpy.init(args=[])
    node = None
    try:
        node = UserNode(args.robot_id, args.user_id)
        if args.command is not None:
            deadline = time.monotonic() + 10.0
            while node.command_pub.get_subscription_count() == 0:
                if time.monotonic() >= deadline:
                    raise TimeoutError(
                        "No command subscriber discovered within 10 seconds"
                    )
                rclpy.spin_once(node, timeout_sec=0.1)
            node.publish_command(args.command)
            # Keep the one-shot process alive until DDS delivery is acknowledged.
            # Execution is confirmed separately by the Robot's status message.
            for publisher in (node.command_pub, node.status_pub):
                if not publisher.wait_for_all_acked(Duration(seconds=5)):
                    raise TimeoutError(
                        "DDS delivery was not acknowledged within 5 seconds"
                    )
        else:
            rclpy.spin(node)
    except (KeyboardInterrupt, ExternalShutdownException):
        pass
    finally:
        try:
            if node is not None:
                node.destroy_node()
        finally:
            rclpy.try_shutdown()


if __name__ == "__main__":
    main()
