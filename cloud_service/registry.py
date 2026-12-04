"""In-memory robot registrations owned by one server event loop."""

from dataclasses import dataclass
from time import monotonic
from uuid import UUID, uuid4

# Seconds without a successful registration or heartbeat before ownership expires.
# The window allows missed 2 s heartbeats; expiration does not stop robot hardware.
EXPIRATION_TIMEOUT = 8.0


@dataclass(frozen=True)
class RobotRecord:
    """Internal registration data; last_seen is server monotonic time in seconds."""

    robot_id: str
    instance_id: UUID
    last_seen: float
    registration_id: UUID


class RobotRegistry:
    """Store one active instance per robot ID, expiring after eight seconds.

    Call methods directly from async handlers on a single event loop. They do
    not yield, so checking ownership and updating a record cannot interleave
    with another request. Access from multiple threads is not supported.
    """

    def __init__(self) -> None:
        """Start with an empty registry."""
        self._robots: dict[str, RobotRecord] = {}

    def _get_active(self, robot_id: str, now: float) -> RobotRecord | None:
        """Return an active record, removing it if its last update has expired."""
        record = self._robots.get(robot_id)
        # Expiry is checked on access, with an inclusive cutoff at exactly 8 s.
        # Monotonic elapsed time is unaffected by wall-clock corrections.
        if record is not None and now - record.last_seen >= EXPIRATION_TIMEOUT:
            del self._robots[robot_id]
            return None
        return record

    def register(self, robot_id: str, instance_id: UUID) -> RobotRecord:
        """Register validated identifiers or refresh the same instance's last_seen.

        Args:
            robot_id: Validated robot identifier.
            instance_id: UUID identifying this robot process.

        Returns:
            The stored registration, including its server-generated timestamp.

        Raises:
            ValueError: If the active robot ID belongs to a different instance.
        """
        now = monotonic()
        # Discard expired ownership first so a new process can reclaim the ID.
        existing = self._get_active(robot_id, now)
        if existing is not None and existing.instance_id != instance_id:
            raise ValueError("Robot ID is already registered to a different instance")
        # A process UUID survives reconnects, but its expired registration does
        # not. Sessions bind to this identity so re-registration cannot revive one.
        registration_id = existing.registration_id if existing is not None else uuid4()
        record = RobotRecord(robot_id, instance_id, now, registration_id)
        self._robots[robot_id] = record
        return record

    def get_active(self, robot_id: str) -> RobotRecord | None:
        """Return the current owner without renewing its registration."""
        return self._get_active(robot_id, monotonic())

    def heartbeat(self, robot_id: str, instance_id: UUID) -> RobotRecord:
        """Refresh an active registration belonging to the supplied instance.

        Args:
            robot_id: Validated robot identifier.
            instance_id: UUID of the registered robot process.

        Returns:
            The record with its refreshed server monotonic timestamp.

        Raises:
            KeyError: If the registration is unknown or expired.
            ValueError: If an active registration belongs to another instance.
        """
        now = monotonic()
        existing = self._get_active(robot_id, now)
        # A heartbeat can renew only an active owner; it never creates a record.
        if existing is None:
            raise KeyError(robot_id)
        if existing.instance_id != instance_id:
            raise ValueError("Robot ID is registered to a different instance")
        record = RobotRecord(robot_id, instance_id, now, existing.registration_id)
        self._robots[robot_id] = record
        return record

    def list_robots(self) -> list[dict[str, str | bool]]:
        """Remove expired entries and return public status for active robots."""
        now = monotonic()
        # Expiration deletes records, so iterate over a snapshot of the keys.
        for robot_id in list(self._robots):
            self._get_active(robot_id, now)
        return [{"robot_id": robot_id, "online": True} for robot_id in self._robots]
