"""Player ROS node for classifying robot telemetry."""

import argparse
import os
import sys

import rclpy
from pydantic import ValidationError
from rclpy.context import Context
from rclpy.executors import ExternalShutdownException
from rclpy.node import Node
from std_msgs.msg import String

from cloud_service.player_manager import READY_MARKER
from shared.messages import ProcessedMessage, SensorMessage, StatusMessage
from shared.qos import RELIABLE_QOS, TELEMETRY_QOS
from shared.serialization import decode_message, encode_message
from shared.topics import PROCESSED_TOPIC, SENSOR_TOPIC, STATUS_TOPIC, robot_namespace


class PlayerNode(Node):
    """Classify sensor samples without owning the caller's ROS context."""

    def __init__(self, robot_id: str, *, context: Context | None = None) -> None:
        """Create communication endpoints for the specified robot.

        Args:
            robot_id: Identifier accepted by robot_namespace().
            context: Initialized ROS context, or the process default.
        """
        super().__init__("player", namespace=robot_namespace(robot_id), context=context)
        self.processed_pub = self.create_publisher(
            String, PROCESSED_TOPIC, TELEMETRY_QOS
        )
        self.status_pub = self.create_publisher(String, STATUS_TOPIC, RELIABLE_QOS)
        self.sensor_sub = self.create_subscription(
            String, SENSOR_TOPIC, self.on_sensor, TELEMETRY_QOS
        )
        self.status_sub = self.create_subscription(
            String, STATUS_TOPIC, self.on_status, RELIABLE_QOS
        )
        self.publish_ready()

    def publish_ready(self) -> None:
        """Announce readiness; volatile QoS does not retain it for late joiners."""
        self.status_pub.publish(
            encode_message(StatusMessage(source="player", status="ready"))
        )
        self.get_logger().info("Player ready")

    def on_sensor(self, message: String) -> None:
        """Validate a reading and publish its normal or warning classification."""
        try:
            payload = decode_message(message, SensorMessage)
        except ValidationError as exc:
            self.get_logger().warning(f"Invalid sensor: {exc}")
            return
        self.get_logger().info(f"Sensor received: {payload.model_dump_json()}")
        processed = ProcessedMessage(
            state=payload.state,
            status="normal" if payload.state < 50.0 else "warning",
        )
        self.processed_pub.publish(encode_message(processed))
        self.get_logger().info(f"Processed published: {processed.model_dump_json()}")

    def on_status(self, message: String) -> None:
        """Validate and log a participant's status notification."""
        try:
            payload = decode_message(message, StatusMessage)
        except ValidationError as exc:
            self.get_logger().warning(f"Invalid status: {exc}")
            return
        label = "[USER DATA RECEIVED]" if payload.source not in ("robot", "player") else "[STATUS]"
        self.get_logger().info(f"{label} {payload.model_dump_json(exclude_none=True)}")


def main() -> None:
    """Run a Player until interrupted."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--robot-id", default="robot_001")
    parser.add_argument(
        "--notify-ready", action="store_true",
        help="Emit a one-time initialization marker for a parent PlayerManager",
    )
    args = parser.parse_args()
    if args.notify_ready:
        os.environ["RCUTILS_LOGGING_USE_STDOUT"] = "0"
    rclpy.init(args=[])
    node = None
    try:
        node = PlayerNode(args.robot_id)
        if args.notify_ready:
            # This channel confirms endpoint construction, not DDS discovery.
            # Close it after the marker; all continuing ROS logging uses stderr.
            print(READY_MARKER, flush=True)
            sys.stdout.close()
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
