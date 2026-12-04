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


class UserNode(Node):

    def __init__(
        self,
        robot_id: str,
        user_id: str,
        observe_only: bool,
    ):
        super().__init__(
            user_id,
            namespace=f"/robot/{robot_id}",
        )

        self.user_id = user_id
        self.next_command = "forward"

        self.sensor_sub = self.create_subscription(
            String,
            "sensor",
            self.on_sensor,
            TELEMETRY_QOS,
        )

        self.processed_sub = self.create_subscription(
            String,
            "processed",
            self.on_processed,
            TELEMETRY_QOS,
        )

        self.status_sub = self.create_subscription(
            String,
            "status",
            self.on_status,
            RELIABLE_QOS,
        )

        self.status_pub = self.create_publisher(
            String,
            "status",
            RELIABLE_QOS,
        )

        if not observe_only:
            self.command_pub = self.create_publisher(
                String,
                "command",
                RELIABLE_QOS,
            )

            self.command_timer = self.create_timer(
                5.0,
                self.publish_command,
            )

        self.get_logger().info("User initialized")

    def on_sensor(self, message: String):
        payload = decode_message(message)

        self.get_logger().info(
            f"Raw sensor: {payload}"
        )

    def on_processed(self, message: String):
        payload = decode_message(message)

        self.get_logger().info(
            f"Processed sensor: {payload}"
        )

    def on_status(self, message: String):
        payload = decode_message(message)

        self.get_logger().info(
            f"Status received: {payload}"
        )

    def publish_command(self):
        if self.command_pub.get_subscription_count() == 0:
            return

        command = self.next_command

        self.command_pub.publish(
            encode_message({
                "command": command,
            })
        )

        self.status_pub.publish(
            encode_message({
                "source": self.user_id,
                "status": "command_sent",
                "command": command,
            })
        )

        self.get_logger().info(
            f"Command published: {command}"
        )

        self.next_command = (
            "stop" if command == "forward"
            else "forward"
        )


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--robot-id",
        default="robot_001",
    )

    parser.add_argument(
        "--user-id",
        default="user_001",
    )

    parser.add_argument(
        "--observe-only",
        action="store_true",
    )

    args = parser.parse_args()

    rclpy.init(args=[])

    node = UserNode(
        args.robot_id,
        args.user_id,
        args.observe_only,
    )

    try:
        rclpy.spin(node)

    except (KeyboardInterrupt, ExternalShutdownException):
        pass

    finally:
        node.destroy_node()
        rclpy.try_shutdown()


if __name__ == "__main__":
    main()