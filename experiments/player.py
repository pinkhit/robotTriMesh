import argparse

import rclpy
from rclpy.executors import ExternalShutdownException
from rclpy.node import Node
from std_msgs.msg import String

from experiments.common import (
    TELEMETRY_QOS,
    RELIABLE_QOS,
    encode_message,
    decode_message,
)


class PlayerNode(Node):

    def __init__(self, robot_id: str):
        super().__init__(
            "player",
            namespace=f"/robot/{robot_id}",
        )

        self.processed_pub = self.create_publisher(
            String,
            "processed",
            TELEMETRY_QOS,
        )

        self.status_pub = self.create_publisher(
            String,
            "status",
            RELIABLE_QOS,
        )

        self.sensor_sub = self.create_subscription(
            String,
            "sensor",
            self.on_sensor,
            TELEMETRY_QOS,
        )

        self.status_sub = self.create_subscription(
            String,
            "status",
            self.on_status,
            RELIABLE_QOS,
        )

        self.get_logger().info("Player initialized")

    def on_sensor(self, message: String):
        payload = decode_message(message)

        self.get_logger().info(
            f"Sensor received: {payload}"
        )

        state = payload["state"]

        processed = {
            "state": state,
            "status": (
                "normal" if state < 50.0 else "warning"
            ),
        }

        self.processed_pub.publish(
            encode_message(processed)
        )

        self.get_logger().info(
            f"Processed: {processed}"
        )

    def on_status(self, message: String):
        payload = decode_message(message)

        self.get_logger().info(
            f"Status received: {payload}"
        )


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--robot-id",
        default="robot_001",
    )

    args = parser.parse_args()

    rclpy.init(args=[])

    node = PlayerNode(args.robot_id)

    try:
        rclpy.spin(node)

    except (KeyboardInterrupt, ExternalShutdownException):
        pass

    finally:
        node.destroy_node()
        rclpy.try_shutdown()


if __name__ == "__main__":
    main()