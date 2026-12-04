"""In-memory session reservations owned by the cloud's single event loop."""

from dataclasses import dataclass
from time import monotonic
from uuid import UUID, uuid4

from cloud_service.registry import RobotRecord

# Seconds since connection or a successful User heartbeat before its lease ends.
# Expiration immediately hides the assignment; the cloud cleanup task reaps Player.
USER_LEASE_TIMEOUT = 8.0


@dataclass
class SessionRecord:
    """Session identities and server monotonic last_seen time in seconds."""

    session_id: UUID
    robot_id: str
    robot_instance_id: UUID
    robot_registration_id: UUID
    user_instance_id: UUID
    last_seen: float
    # True only after local Player initialization and the registration recheck.
    # It does not assert DDS discovery or ongoing Player health; cleanup clears it.
    ready: bool = False
    # An in-flight start/stop exclusively owns this session's Player.
    # Failed cleanup clears busy but leaves ready false, allowing a later retry.
    busy: bool = True

    def is_active(self) -> bool:
        """Return whether initialization finished and the User lease is current."""
        # Lease age must not change when the system's wall clock is corrected.
        return self.ready and monotonic() - self.last_seen < USER_LEASE_TIMEOUT

    def matches_registration(self, robot: RobotRecord | None) -> bool:
        """Check uninterrupted registration, including same-process re-registration."""
        return robot is not None and self.robot_registration_id == robot.registration_id


class SessionRegistry:
    """Reserve one session per robot without yielding to concurrent requests.

    Methods do not yield, so checks and updates need no locks on that event loop.
    Thread access is unsupported. Retain reservations until Player cleanup finishes.
    """

    def __init__(self) -> None:
        """Initialize empty session and robot indexes."""
        # HTTP session endpoints look up UUIDs; robot endpoints need the occupied
        # slot by robot ID. Each entry must exist in both indexes, so reserve and
        # remove update them together without yielding.
        self._sessions: dict[UUID, SessionRecord] = {}
        self._robots: dict[str, UUID] = {}

    def get(self, session_id: UUID) -> SessionRecord | None:
        """Find a reservation, including pending or expired sessions."""
        return self._sessions.get(session_id)

    def for_robot(self, robot_id: str) -> SessionRecord | None:
        """Find the reservation currently occupying a robot's slot."""
        session_id = self._robots.get(robot_id)
        return self._sessions[session_id] if session_id is not None else None

    def records(self) -> list[SessionRecord]:
        """Return a snapshot for cleanup, which may yield while stopping children."""
        return list(self._sessions.values())

    def reserve(self, robot: RobotRecord, user_instance_id: UUID) -> SessionRecord:
        """Reserve a robot before startup; reject any existing reservation."""
        if robot.robot_id in self._robots:
            raise ValueError("Robot already has a session reservation")
        session = SessionRecord(
            uuid4(), robot.robot_id, robot.instance_id, robot.registration_id,
            user_instance_id, monotonic(),
        )
        self._sessions[session.session_id] = session
        self._robots[robot.robot_id] = session.session_id
        return session

    def activate(self, session: SessionRecord) -> None:
        """Start the User lease only after Player and registration checks succeed."""
        session.last_seen = monotonic()
        session.ready = True
        session.busy = False

    def heartbeat(self, session_id: UUID, user_instance_id: UUID) -> SessionRecord:
        """Renew a ready, unexpired session only for its owning User instance.

        Raises:
            KeyError: If the session is absent, not ready, or expired.
            ValueError: If another User instance owns the active session.
        """
        session = self.get(session_id)
        if session is None or not session.is_active():
            raise KeyError(session_id)
        if session.user_instance_id != user_instance_id:
            raise ValueError("Session belongs to a different User instance")
        session.last_seen = monotonic()
        return session

    def remove(self, session: SessionRecord) -> None:
        """Release a reservation after its Player has been stopped and reaped."""
        del self._sessions[session.session_id]
        del self._robots[session.robot_id]
