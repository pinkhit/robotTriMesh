"""Synchronous cloud session operations; execution and retry policy belong to callers."""

import os
from uuid import UUID, uuid4

import httpx

from shared.session import SessionConfiguration
from shared.topics import robot_namespace

# Seconds per HTTP phase. Connect can clean up an old Player (up to 6 s) and
# initialize its replacement (5 s); disconnect can need both 3 s termination waits.
CONNECT_TIMEOUT = 15.0
DISCONNECT_TIMEOUT = 10.0
HEARTBEAT_TIMEOUT = 2.0


def _check_response(response: httpx.Response) -> None:
    """Raise HTTPX errors with useful session-operation failure messages."""
    messages = {
        404: "Robot or session unavailable or expired",
        409: "Session ownership conflict or connection already in progress",
        503: "Player initialization failed or Cloud Service unavailable",
    }
    if response.status_code in messages:
        raise httpx.HTTPStatusError(
            messages[response.status_code], request=response.request, response=response
        )
    response.raise_for_status()


class UserConnection:
    """Retain one User identity across retries and session operations.

    The caller owns and closes the HTTP client. Reuse this object for retries;
    constructing a new one creates a different User instance, which can conflict.
    A timed-out connect may have succeeded remotely; retry with this identity to
    recover the session ID before disconnecting.
    This class does not start ROS or schedule heartbeats.
    """

    def __init__(self, robot_id: str, client: httpx.Client) -> None:
        """Create one connection-attempt UUID without making an HTTP request."""
        robot_namespace(robot_id)
        self.robot_id = robot_id
        self.instance_id = uuid4()
        self.session_id: UUID | None = None
        self._client = client
        self._domain_id = int(os.environ.get("ROS_DOMAIN_ID", "0"))

    def connect(self) -> SessionConfiguration:
        """Request and validate a session; retries keep this User's UUID."""
        response = self._client.post(
            f"/robots/{self.robot_id}/connect",
            json={"instance_id": str(self.instance_id)}, timeout=CONNECT_TIMEOUT,
        )
        _check_response(response)
        payload = response.json()
        # Retain the remote ID before validation so callers can still disconnect
        # in finally if a successful cloud response has incompatible ROS settings.
        self.session_id = UUID(payload["session_id"])
        configuration = SessionConfiguration.model_validate(payload)
        configuration.validate_for(self.robot_id, self._domain_id)
        return configuration

    def heartbeat(self) -> SessionConfiguration:
        """Renew the current session and reject changed or incompatible settings."""
        if self.session_id is None:
            raise RuntimeError("No session to renew")
        response = self._client.post(
            f"/sessions/{self.session_id}/heartbeat",
            json={"instance_id": str(self.instance_id)}, timeout=HEARTBEAT_TIMEOUT,
        )
        _check_response(response)
        configuration = SessionConfiguration.model_validate(response.json())
        configuration.validate_for(self.robot_id, self._domain_id)
        if configuration.session_id != self.session_id:
            raise ValueError("Heartbeat returned a different session")
        return configuration

    def disconnect(self) -> None:
        """Release the owned session; retain its ID if cleanup fails for retry."""
        if self.session_id is None:
            return
        response = self._client.request(
            "DELETE", f"/sessions/{self.session_id}",
            json={"instance_id": str(self.instance_id)}, timeout=DISCONNECT_TIMEOUT,
        )
        if response.status_code != 404:  # Missing sessions are already disconnected.
            _check_response(response)
        self.session_id = None
