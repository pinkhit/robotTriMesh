"""Synchronous Robot Agent for cloud registration and heartbeats."""

import argparse
import logging
import os
import signal
import time
from types import FrameType
from typing import NoReturn
from uuid import UUID, uuid4

import httpx
from pydantic import BaseModel, ConfigDict, Field

from shared.topics import robot_namespace

# Pause after each successful request. Two seconds leaves room within the cloud's
# 8 s expiry window; request duration also adds to the interval.
HEARTBEAT_INTERVAL = 2.0
# Pause after transient failures to avoid a tight retry loop during an outage.
RETRY_INTERVAL = 2.0
# Seconds per connect/read/write/pool phase, not a total request deadline.
REQUEST_TIMEOUT = 2.0
LOGGER = logging.getLogger(__name__)


class SessionConfiguration(BaseModel):
    """Cloud assignment validated before any future ROS session activation."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    session_id: UUID
    robot_id: str
    ros_domain_id: int = Field(strict=True, ge=0)
    namespace: str


def _update_session(current: UUID | None, assigned: UUID | None) -> UUID | None:
    """Log assignment transitions, leaving unchanged heartbeats quiet."""
    if current != assigned:
        if assigned is None:
            LOGGER.info("Session removed: %s", current)
        elif current is None:
            LOGGER.info("Session assigned: %s", assigned)
        else:
            LOGGER.info("Session replaced: %s -> %s", current, assigned)
    return assigned


def run_agent(robot_id: str, instance_id: UUID, client: httpx.Client) -> None:
    """Register and renew one instance until interrupted or permanently rejected.

    Args:
        robot_id: Validated robot identifier.
        instance_id: Process identity, unchanged across every retry.
        client: HTTP client with a cloud base URL and bounded timeouts. The caller
            owns the client and must close it.

    Raises:
        httpx.HTTPStatusError: For conflicts or other non-retryable HTTP responses.
        httpx.RequestError: For non-transient request errors, such as a bad scheme.
        ValueError: If the local robot ID or ROS_DOMAIN_ID is invalid.
    """
    namespace = robot_namespace(robot_id)
    domain_id = int(os.environ.get("ROS_DOMAIN_ID", "0"))
    session_id: UUID | None = None
    registered = False
    unavailable = False
    while True:
        path = f"/robots/{robot_id}/heartbeat" if registered else "/robots/register"
        payload = {"instance_id": str(instance_id)}
        if not registered:
            payload["robot_id"] = robot_id
        try:
            response = client.post(path, json=payload)
            if registered and response.status_code == 404:
                # Restart or expiry may remove our record. Re-register with the
                # same UUID; a heartbeat alone cannot recreate the registration.
                LOGGER.warning("Registration missing or expired; registering again")
                session_id = _update_session(session_id, None)
                registered = False
                continue
            response.raise_for_status()
            if registered:
                # Missing/invalid configuration is not a null assignment. Reject
                # it without changing the local ROS environment to match the cloud.
                assignment = response.json()["session"]
                assigned_id = None
                if assignment is not None:
                    configuration = SessionConfiguration.model_validate(assignment)
                    if (
                        configuration.robot_id != robot_id
                        or configuration.namespace != namespace
                        or configuration.ros_domain_id != domain_id
                    ):
                        raise ValueError("Session does not match the local robot/ROS settings")
                    assigned_id = configuration.session_id
                session_id = _update_session(session_id, assigned_id)
        except httpx.HTTPStatusError as exc:
            if not exc.response.is_server_error:
                session_id = _update_session(session_id, None)
                raise
            failure = f"HTTP {exc.response.status_code}"
        except (
            httpx.NetworkError, httpx.TimeoutException, httpx.RemoteProtocolError
        ) as exc:
            failure = str(exc)
        except httpx.RequestError:
            session_id = _update_session(session_id, None)
            raise
        except (ValueError, KeyError, TypeError) as exc:
            failure = f"Invalid session configuration: {exc}"
        else:
            if unavailable:
                LOGGER.info("Cloud connection recovered")
                unavailable = False
            if not registered:
                LOGGER.info("Registered robot %s (instance %s)", robot_id, instance_id)
                registered = True
            time.sleep(HEARTBEAT_INTERVAL)
            continue

        # An assignment is no longer trusted after losing contact with the cloud.
        session_id = _update_session(session_id, None)
        # Log the outage transition once, rather than every failed heartbeat.
        if not unavailable:
            LOGGER.warning(
                "Cloud connection lost or unavailable (%s); retrying every %.0f s",
                failure, RETRY_INTERVAL,
            )
        unavailable = True
        time.sleep(RETRY_INTERVAL)


def _handle_sigterm(_signum: int, _frame: FrameType | None) -> NoReturn:
    """Use the normal interruption cleanup path when Docker sends SIGTERM."""
    raise KeyboardInterrupt


def main() -> None:
    """Run the cloud-facing agent without constructing or starting a ROS node."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--robot-id", required=True)
    parser.add_argument("--cloud-url", required=True)
    args = parser.parse_args()
    try:
        robot_namespace(args.robot_id)
    except ValueError as exc:
        parser.error(str(exc))

    logging.basicConfig(
        level=logging.INFO, format="%(levelname)s %(name)s: %(message)s"
    )
    # HTTPX otherwise logs every successful heartbeat request at INFO.
    httpx_logger = logging.getLogger("httpx")
    previous_level = httpx_logger.level
    httpx_logger.setLevel(logging.WARNING)
    previous_handler = signal.signal(signal.SIGTERM, _handle_sigterm)
    # Reconnects keep this identity; only a new agent process gets a new UUID.
    instance_id = uuid4()
    LOGGER.info("Robot agent starting: %s (instance %s)", args.robot_id, instance_id)
    try:
        with httpx.Client(
            base_url=args.cloud_url, timeout=httpx.Timeout(REQUEST_TIMEOUT)
        ) as client:
            run_agent(args.robot_id, instance_id, client)
    except KeyboardInterrupt:
        LOGGER.info("Robot agent stopped")
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 409:
            # Treat ownership conflicts as fatal to protect the active instance.
            LOGGER.error(
                "Robot ID %s belongs to another active instance; stopping",
                args.robot_id,
            )
        else:
            LOGGER.error("Cloud rejected the request: %s", exc)
        raise SystemExit(1) from exc
    except (httpx.RequestError, httpx.InvalidURL) as exc:
        LOGGER.error("Cannot use cloud URL %s: %s", args.cloud_url, exc)
        raise SystemExit(1) from exc
    except ValueError as exc:
        LOGGER.error("Invalid Robot Agent configuration: %s", exc)
        raise SystemExit(1) from exc
    finally:
        signal.signal(signal.SIGTERM, previous_handler)
        httpx_logger.setLevel(previous_level)


if __name__ == "__main__":
    main()
