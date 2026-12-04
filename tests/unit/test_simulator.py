"""SDK behavior tests that require neither ROS nor physical hardware."""

import pytest

from robot.simulator import SimulatedJetBot


def test_initializes_stopped_with_default_sensor() -> None:
    robot = SimulatedJetBot()

    assert robot.movement == "stopped"
    assert robot.motor_speed == 0.0
    assert robot.read_sensor() == 25.5


@pytest.mark.parametrize("sensor_value", [0, -12.5, 1e100])
def test_custom_sensor_is_deterministic(sensor_value: float) -> None:
    robot = SimulatedJetBot(sensor_value=sensor_value)

    reading = robot.read_sensor()
    assert reading == sensor_value
    assert isinstance(reading, float)
    robot.forward()
    assert robot.read_sensor() == sensor_value
    robot.stop()
    assert robot.read_sensor() == sensor_value


def test_forward_uses_default_speed() -> None:
    robot = SimulatedJetBot()

    robot.forward()

    assert robot.motor_speed == 1.0
    assert robot.movement == "forward"


@pytest.mark.parametrize("speed", [0.25, 1, 1.0])
def test_forward_accepts_custom_speed(speed: float) -> None:
    robot = SimulatedJetBot()

    robot.forward(speed=speed)

    assert robot.motor_speed == speed
    assert isinstance(robot.motor_speed, float)
    assert robot.movement == "forward"


def test_forward_updates_speed_and_resumes_after_stop() -> None:
    robot = SimulatedJetBot()

    for speed in (0.8, 0.2, 0.2):
        robot.forward(speed)
        assert robot.motor_speed == speed
        assert robot.movement == "forward"

    robot.stop()
    robot.forward(0.4)
    assert robot.motor_speed == 0.4
    assert robot.movement == "forward"


def test_stop_is_safe_at_startup_and_idempotent_after_motion() -> None:
    robot = SimulatedJetBot()

    robot.stop()
    assert (robot.motor_speed, robot.movement) == (0.0, "stopped")

    robot.forward(0.6)
    for _ in range(2):
        robot.stop()
        assert (robot.motor_speed, robot.movement) == (0.0, "stopped")


@pytest.mark.parametrize("zero", [0, 0.0, -0.0])
def test_zero_forward_speed_stops(zero: float) -> None:
    robot = SimulatedJetBot()
    robot.forward(0.5)

    robot.forward(zero)

    assert robot.motor_speed == 0.0
    assert robot.movement == "stopped"


INVALID_VALUES = [
    pytest.param(float("nan"), ValueError, id="nan"),
    pytest.param(float("inf"), ValueError, id="positive-infinity"),
    pytest.param(float("-inf"), ValueError, id="negative-infinity"),
    pytest.param(10**400, ValueError, id="float-overflow"),
    pytest.param("0.5", TypeError, id="numeric-string"),
    pytest.param(None, TypeError, id="none"),
    pytest.param(True, TypeError, id="true"),
    pytest.param(False, TypeError, id="false"),
    pytest.param(1j, TypeError, id="complex"),
    pytest.param([], TypeError, id="list"),
]


@pytest.mark.parametrize(
    "invalid_speed,error",
    INVALID_VALUES
    + [
        pytest.param(-0.1, ValueError, id="negative"),
        pytest.param(1.01, ValueError, id="above-maximum"),
    ],
)
def test_invalid_speed_preserves_state(
    invalid_speed: object, error: type[Exception]
) -> None:
    robot = SimulatedJetBot(sensor_value=42.0)
    robot.forward(0.6)
    before = (robot.motor_speed, robot.movement, robot.read_sensor())

    with pytest.raises(error, match="speed"):
        robot.forward(invalid_speed)  # type: ignore[arg-type]

    assert (robot.motor_speed, robot.movement, robot.read_sensor()) == before


@pytest.mark.parametrize("invalid_sensor,error", INVALID_VALUES)
def test_rejects_invalid_sensor(
    invalid_sensor: object, error: type[Exception]
) -> None:
    with pytest.raises(error, match="sensor_value"):
        SimulatedJetBot(sensor_value=invalid_sensor)  # type: ignore[arg-type]


def test_instances_are_independent() -> None:
    first = SimulatedJetBot(sensor_value=25.5)
    second = SimulatedJetBot(sensor_value=60.0)

    first.forward(0.3)
    assert (second.motor_speed, second.movement) == (0.0, "stopped")

    second.forward(0.9)
    first.stop()
    assert (first.motor_speed, first.movement) == (0.0, "stopped")
    assert (second.motor_speed, second.movement) == (0.9, "forward")
    assert first.read_sensor() == 25.5
    assert second.read_sensor() == 60.0


def test_state_properties_are_read_only() -> None:
    robot = SimulatedJetBot()
    robot.forward(0.5)

    for attribute in ("motor_speed", "movement"):
        with pytest.raises(AttributeError):
            setattr(robot, attribute, 0.0)

    assert (robot.motor_speed, robot.movement) == (0.5, "forward")
