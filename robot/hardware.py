"""Hardware interface for the robot application."""

from typing import Protocol


class RobotHardware(Protocol):
    """Movement and sensor operations for simulated or physical hardware."""

    def forward(self, speed: float = 1.0) -> None:
        """Set the forward motor speed.

        Rejected commands leave the hardware state unchanged.

        Args:
            speed: Normalized speed in [0.0, 1.0]. Zero stops the robot.

        Raises:
            TypeError: If speed is a boolean or has an unsupported type.
            ValueError: If speed cannot be represented as a finite float or is
                outside the allowed range.
        """
        ...

    def stop(self) -> None:
        """Set motor speed to zero, including on repeated calls."""
        ...

    def read_sensor(self) -> float:
        """Return a finite sensor reading in adapter-defined units."""
        ...
