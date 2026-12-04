"""In-memory robot registrations owned by one server event loop."""

from dataclasses import dataclass
from time import monotonic
from uuid import UUID


@dataclass(frozen=True)
class RobotRecord:
    """Internal registration data; last_seen is server monotonic time in seconds."""

    robot_id: str
    instance_id: UUID
    last_seen: float


class RobotRegistry:
    """Store one instance per robot ID for the lifetime of the server process.

    Call methods directly from async handlers on a single event loop. They do
    not yield, so checking ownership and updating a record cannot interleave
    with another request. Access from multiple threads is not supported.
    """

    def __init__(self) -> None:
        """Start with an empty registry."""
        self._robots: dict[str, RobotRecord] = {}

    def register(self, robot_id: str, instance_id: UUID) -> RobotRecord:
        """Register validated identifiers or refresh the same instance's last_seen.

        Args:
            robot_id: Validated robot identifier.
            instance_id: UUID identifying this robot process.

        Returns:
            The stored registration, including its server-generated timestamp.

        Raises:
            ValueError: If the robot ID belongs to a different instance.
        """
        existing = self._robots.get(robot_id)
        if existing is not None and existing.instance_id != instance_id:
            raise ValueError("Robot ID is already registered to a different instance")
        record = RobotRecord(robot_id, instance_id, monotonic())
        self._robots[robot_id] = record
        return record

    def list_robots(self) -> list[dict[str, str | bool]]:
        """Return public robot status; entries stay online without expiration."""
        return [{"robot_id": robot_id, "online": True} for robot_id in self._robots]
