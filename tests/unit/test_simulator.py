"""Movement, validation, and per-robot state without ROS or hardware."""

import pytest

from robot.simulator import SimulatedJetBot


def test_initialization_and_stopping() -> None:
    robot = SimulatedJetBot()
    assert (robot.movement, robot.motor_speed, robot.read_sensor()) == (
        "stopped", 0.0, 25.5
    )
    robot.stop()
    robot.forward()
    assert (robot.movement, robot.motor_speed) == ("forward", 1.0)
    robot.stop()
    robot.stop()
    assert (robot.movement, robot.motor_speed) == ("stopped", 0.0)


def test_speed_updates_and_zero_stops() -> None:
    robot = SimulatedJetBot()
    robot.forward(0.4)
    assert (robot.movement, robot.motor_speed) == ("forward", 0.4)
    robot.forward(0.8)
    assert robot.motor_speed == 0.8
    robot.forward(0.0)
    assert (robot.movement, robot.motor_speed) == ("stopped", 0.0)


def test_instances_have_independent_movement_and_fixed_sensors() -> None:
    first = SimulatedJetBot(sensor_value=25.5)
    second = SimulatedJetBot(sensor_value=60.0)
    first.forward(0.3)
    assert (second.movement, second.motor_speed) == ("stopped", 0.0)
    second.forward(0.9)
    first.stop()
    assert (first.movement, first.motor_speed) == ("stopped", 0.0)
    assert (second.movement, second.motor_speed) == ("forward", 0.9)
    assert (first.read_sensor(), second.read_sensor()) == (25.5, 60.0)


@pytest.mark.parametrize(
    "speed,error",
    [
        (-0.1, ValueError),
        (1.1, ValueError),
        (float("nan"), ValueError),
        ("0.5", TypeError),
        (True, TypeError),
    ],
)
def test_invalid_speed_preserves_state(
    speed: object, error: type[Exception]
) -> None:
    robot = SimulatedJetBot()
    robot.forward(0.6)
    with pytest.raises(error):
        robot.forward(speed)  # type: ignore[arg-type]
    assert (robot.movement, robot.motor_speed, robot.read_sensor()) == (
        "forward", 0.6, 25.5
    )


@pytest.mark.parametrize("value,error", [(float("inf"), ValueError), (True, TypeError)])
def test_rejects_invalid_sensor(value: object, error: type[Exception]) -> None:
    with pytest.raises(error):
        SimulatedJetBot(sensor_value=value)  # type: ignore[arg-type]
