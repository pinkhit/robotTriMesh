"""Validated application payloads, independent of ROS and DDS."""

from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

Command = Literal["forward", "stop"]
Movement = Literal["forward", "stopped"]


class _Message(BaseModel):
    """Common boundary rules for the four communication channels."""

    model_config = ConfigDict(
        strict=True, extra="forbid", allow_inf_nan=False, frozen=True
    )


class SensorMessage(_Message):
    """Robot telemetry: a finite reading in the hardware adapter's units."""

    state: float


class CommandMessage(_Message):
    """User movement request; speed remains an application default."""

    command: Command


class ProcessedMessage(_Message):
    """Player analysis; classification is supplied by the caller, not computed here."""

    state: float
    status: Literal["normal", "warning"]


class StatusMessage(_Message):
    """Robot acknowledgments, Player readiness, and User command notifications.

    Attributes:
        source: Producer: reserved names 'robot' and 'player', or a nonempty
            User identifier such as 'user_001'. This is a claim, not identity proof.
        movement: Robot's movement acknowledgment; omitted by other producers.
        status: 'ready' from the Player or 'command_sent' from a User.
        command: Command sent by the User; omitted by the Robot and Player.
    """

    source: str = Field(min_length=1)
    movement: Movement | None = None
    status: Literal["ready", "command_sent"] | None = None
    command: Command | None = None

    @model_validator(mode="after")
    def validate_status_fields(self) -> Self:
        """Raise ValueError for incomplete or contradictory producer fields."""
        if self.source == "robot":
            if (
                self.movement is None
                or self.status is not None
                or self.command is not None
            ):
                raise ValueError("robot status requires movement only")
        elif self.source == "player":
            if (
                self.status != "ready"
                or self.movement is not None
                or self.command is not None
            ):
                raise ValueError("player status requires status='ready' only")
        elif (
            self.status != "command_sent"
            or self.command is None
            or self.movement is not None
        ):
            raise ValueError(
                "user status requires status='command_sent' and command only"
            )
        return self
