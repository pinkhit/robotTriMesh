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


class RobotNode(Node):

    def __init__(self, robot_id: str, sensor_value: float):
        super().__init__(
            "robot",
            namespace=f"/robot/{robot_id}",
        )

        self.sensor_value = sensor_value
        self.movement = "stopped"

        self.sensor_pub = self.create_publisher(
            String,
            "sensor",
            TELEMETRY_QOS,
        )

        self.status_pub = self.create_publisher(
            String,
            "status",
            RELIABLE_QOS,
        )

        self.command_sub = self.create_subscription(
            String,
            "command",
            self.on_command,
            RELIABLE_QOS,
        )

        self.status_sub = self.create_subscription(
            String,
            "status",
            self.on_status,
            RELIABLE_QOS,
        )

        self.sensor_timer = self.create_timer(
            1.0,
            self.publish_sensor,
        )

        self.get_logger().info("Robot initialized")

    def publish_sensor(self):
        payload = {"state": self.sensor_value}

        self.sensor_pub.publish(
            encode_message(payload)
        )

        self.get_logger().info(
            f"Sensor published: {payload}"
        )

    def on_command(self, message: String):
        payload = decode_message(message)

        self.get_logger().info(
            f"Command received: {payload}"
        )

        command = payload.get("command")

        if command == "forward":
            self.movement = "forward"

        elif command == "stop":
            self.movement = "stopped"

        else:
            self.get_logger().warning(
                f"Unknown command: {command}"
            )
            return

        self.status_pub.publish(
            encode_message({
                "source": "robot",
                "movement": self.movement,
            })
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

    parser.add_argument(
        "--sensor-value",
        type=float,
        default=25.5,
    )

    args = parser.parse_args()

    rclpy.init(args=[])

    node = RobotNode(
        args.robot_id,
        args.sensor_value,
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