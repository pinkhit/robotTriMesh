"""Deterministic JetBot-style simulation with no external resources."""

import math
from typing import Literal


def _finite_float(value: object, name: str) -> float:
    """Validate a numeric input before use.

    Args:
        value: Input to validate.
        name: Parameter name used in validation errors.

    Returns:
        The input converted to a finite float.

    Raises:
        TypeError: If the input is a boolean, or is neither an int nor a float.
        ValueError: If the input cannot be represented as a finite float.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} must be an int or float, excluding bool")
    try:
        result = float(value)
    except OverflowError as exc:
        raise ValueError(
            f"{name} must be representable as a finite float"
        ) from exc
    if not math.isfinite(result):
        raise ValueError(f"{name} must be finite")
    return result


class SimulatedJetBot:
    """Simulate equal motor speeds and a fixed, configurable sensor reading.

    Callers must serialize access and stop the robot on shutdown or
    communication loss.
    """

    def __init__(self, sensor_value: float = 25.5) -> None:
        """Initialize the robot at rest.

        Args:
            sensor_value: Fixed reading returned by this robot's sensor.

        Raises:
            TypeError: If sensor_value is a boolean or has an unsupported type.
            ValueError: If the reading cannot be represented as a finite float.
        """
        self._sensor_value = _finite_float(sensor_value, "sensor_value")
        self._motor_speed = 0.0

    @property
    def motor_speed(self) -> float:
        """Shared motor speed, normalized to [0.0, 1.0]."""
        return self._motor_speed

    @property
    def movement(self) -> Literal["stopped", "forward"]:
        """Movement derived from motor speed."""
        return "stopped" if self._motor_speed == 0.0 else "forward"

    def forward(self, speed: float = 1.0) -> None:
        """Set the forward motor speed.

        Rejected commands leave the simulator state unchanged.

        Args:
            speed: Normalized speed in [0.0, 1.0]. Zero stops the robot.

        Raises:
            TypeError: If speed is a boolean or has an unsupported type.
            ValueError: If speed cannot be represented as a finite float or is
                outside the allowed range.
        """
        validated_speed = _finite_float(speed, "speed")
        if not 0.0 <= validated_speed <= 1.0:
            raise ValueError("speed must be in [0.0, 1.0]")
        self._motor_speed = validated_speed

    def stop(self) -> None:
        """Stop both motors, including on repeated calls."""
        self._motor_speed = 0.0

    def read_sensor(self) -> float:
        """Return the fixed sensor reading for this robot."""
        return self._sensor_value
