"""Robot-specific namespaces and relative topic names."""

import pytest

from shared.topics import (
    COMMAND_TOPIC,
    PROCESSED_TOPIC,
    SENSOR_TOPIC,
    STATUS_TOPIC,
    robot_namespace,
    topic_path,
)


@pytest.mark.parametrize(
    "topic,name",
    [
        (SENSOR_TOPIC, "sensor"),
        (COMMAND_TOPIC, "command"),
        (PROCESSED_TOPIC, "processed"),
        (STATUS_TOPIC, "status"),
    ],
)
def test_topic_paths_and_robot_separation(topic: str, name: str) -> None:
    namespace = robot_namespace("robot_001")
    assert namespace == "/robot/robot_001"
    assert topic == name
    assert topic_path("robot_001", topic) == f"{namespace}/{name}"
    assert topic_path("robot_002", topic) == f"/robot/robot_002/{name}"


@pytest.mark.parametrize("robot_id", ["", "1robot", "robot/one", "robot one", "robot__one"])
def test_rejects_invalid_robot_identifiers(robot_id: str) -> None:
    with pytest.raises(ValueError, match="robot_id"):
        robot_namespace(robot_id)


def test_rejects_invalid_path_arguments() -> None:
    with pytest.raises(TypeError, match="robot_id"):
        topic_path(1, SENSOR_TOPIC)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="robot_id"):
        topic_path("a" * 65, SENSOR_TOPIC)
    with pytest.raises(ValueError, match="topic"):
        topic_path("robot_001", "/robot/robot_001/sensor")
