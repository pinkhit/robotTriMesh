"""Relative topics and absolute paths; namespaces are not a security boundary."""

import re

SENSOR_TOPIC = "sensor"
COMMAND_TOPIC = "command"
PROCESSED_TOPIC = "processed"
STATUS_TOPIC = "status"

_TOPICS = frozenset((SENSOR_TOPIC, COMMAND_TOPIC, PROCESSED_TOPIC, STATUS_TOPIC))
_ROBOT_ID = re.compile(r"[a-z][a-z0-9]*(?:_[a-z0-9]+)*")


def robot_namespace(robot_id: str) -> str:
    """Return /robot/{robot_id} for a valid identifier.

    Args:
        robot_id: 1–64 lowercase ASCII letters, digits, or underscores, beginning
            with a letter. Consecutive and trailing underscores are disallowed.
            The length cap keeps generated paths below the DDS topic-name limit.

    Raises:
        TypeError: If robot_id is not a string.
        ValueError: If robot_id violates the naming convention.
    """
    if not isinstance(robot_id, str):
        raise TypeError("robot_id must be a string")
    if len(robot_id) > 64 or _ROBOT_ID.fullmatch(robot_id) is None:
        raise ValueError(
            "robot_id must be 1–64 lowercase ASCII letters, digits, or underscores, "
            "start with a letter, and have no consecutive or trailing underscores"
        )
    return f"/robot/{robot_id}"


def topic_path(robot_id: str, topic: str) -> str:
    """Return /robot/{robot_id}/{topic}; use relative constants in namespaced nodes.

    Args:
        robot_id: Identifier accepted by robot_namespace().
        topic: SENSOR_TOPIC, COMMAND_TOPIC, PROCESSED_TOPIC, or STATUS_TOPIC.

    Raises:
        TypeError: If either argument is not a string.
        ValueError: If the robot identifier or relative topic is invalid.
    """
    namespace = robot_namespace(robot_id)
    if not isinstance(topic, str):
        raise TypeError("topic must be a string")
    if topic not in _TOPICS:
        raise ValueError("topic must be sensor, command, processed, or status")
    return f"{namespace}/{topic}"
