"""Cloud service registration and session HTTP endpoints."""

import asyncio
import logging
import os
from contextlib import asynccontextmanager
from typing import Annotated
from uuid import UUID

from fastapi import FastAPI, HTTPException
from pydantic import AfterValidator, BaseModel, ConfigDict

from cloud_service.player_manager import PlayerManager
from cloud_service.registry import RobotRegistry
from cloud_service.session_registry import SessionRecord, SessionRegistry
from shared.topics import robot_namespace

# Reuse the server's configured handler so cleanup reasons appear in Compose logs.
LOGGER = logging.getLogger("uvicorn.error")
# Seconds between reconciliation passes. This bounds detection delay when idle;
# subprocess shutdown and queued lifecycle operations can extend cleanup time.
CLEANUP_INTERVAL = 1.0
registry = RobotRegistry()


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Own session state and reap managed Players when the server shuts down."""
    app.state.sessions = SessionRegistry()
    app.state.player_manager = PlayerManager()
    cleanup = asyncio.create_task(_cleanup_loop())
    try:
        yield
    finally:
        cleanup.cancel()
        try:
            await cleanup
        except asyncio.CancelledError:
            pass
        finally:
            await app.state.player_manager.close()


app = FastAPI(lifespan=lifespan)


def _validate_robot_id(value: str) -> str:
    """Apply the shared naming rules without changing the identifier."""
    robot_namespace(value)
    return value


RobotId = Annotated[str, AfterValidator(_validate_robot_id)]


class RegistrationRequest(BaseModel):
    """Robot identifier and instance UUID supplied by a registration client."""

    model_config = ConfigDict(extra="forbid")

    robot_id: RobotId
    instance_id: UUID


class HeartbeatRequest(BaseModel):
    """Process instance UUID supplied by a control-plane client."""

    model_config = ConfigDict(extra="forbid")

    instance_id: UUID


@app.get("/health")
async def health() -> dict[str, str]:
    """Return the cloud service's liveness status."""
    return {"status": "ok"}


@app.post("/robots/register")
async def register_robot(request: RegistrationRequest) -> dict[str, str | bool]:
    """Register or refresh an instance, returning HTTP 409 for an ownership conflict."""
    try:
        registry.register(request.robot_id, request.instance_id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"robot_id": request.robot_id, "online": True}


@app.get("/robots")
async def list_robots() -> list[dict[str, str | bool]]:
    """List robot IDs and online status without exposing internal registration data."""
    return registry.list_robots()


@app.post("/robots/{robot_id}/heartbeat")
async def heartbeat_robot(
    robot_id: RobotId, request: HeartbeatRequest
) -> dict[str, object]:
    """Renew an active instance; return 404 if missing or 409 for another owner."""
    try:
        robot = registry.heartbeat(robot_id, request.instance_id)
    except KeyError as exc:
        raise HTTPException(
            status_code=404, detail="Robot registration not found or expired"
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    session = app.state.sessions.for_robot(robot_id)
    configuration = None
    if (
        session is not None
        and session.matches_registration(robot)
        and session.is_active()
        and app.state.player_manager.is_running(robot_id)
    ):
        configuration = _session_configuration(session)
    return {"robot_id": robot_id, "online": True, "session": configuration}


def _session_configuration(session: SessionRecord) -> dict[str, str | int]:
    """Return the existing ROS settings shared by a session's participants."""
    return {
        "session_id": str(session.session_id),
        "robot_id": session.robot_id,
        "ros_domain_id": int(os.environ.get("ROS_DOMAIN_ID", "0")),
        "namespace": robot_namespace(session.robot_id),
    }


async def _release_session(session: SessionRecord) -> None:
    """Hide the assignment and retain its reservation until the Player is reaped."""
    session.ready = False
    session.busy = True

    # Even repeated request cancellation must not detach cleanup and race a
    # later connect or lifespan shutdown. Propagate it after the stop attempt.
    cleanup = asyncio.create_task(app.state.player_manager.stop(session.robot_id))
    cancelled = False
    try:
        while not cleanup.done():
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError:
                cancelled = True
        cleanup.result()
        # Release here so a reclaiming connect can reserve again without yielding.
        # A failed stop retains the slot, preventing reuse of a running Player.
        app.state.sessions.remove(session)
    finally:
        session.busy = False
        if cancelled:
            # Shutdown must still observe cancellation if the stop also failed.
            raise asyncio.CancelledError


async def cleanup_sessions() -> None:
    """Reap invalid sessions, leaving failed stops reserved for the next pass."""
    registry.list_robots()
    sessions = app.state.sessions
    for session in sessions.records():
        # Earlier stops yield: a request may already have removed/replaced a
        # later snapshot entry. Never stop its replacement Player or an in-flight start.
        if sessions.get(session.session_id) is not session or session.busy:
            continue
        if not session.is_active():
            reason = "User lease expired or cleanup incomplete"
        elif not session.matches_registration(registry.get_active(session.robot_id)):
            reason = "Robot registration expired or changed"
        elif not app.state.player_manager.is_running(session.robot_id):
            reason = "Player exited"
        else:
            continue
        LOGGER.info(
            "Cleaning session %s for %s: %s", session.session_id, session.robot_id, reason
        )
        try:
            await _release_session(session)
        except Exception:
            LOGGER.exception("Session %s cleanup failed; will retry", session.session_id)


async def _cleanup_loop() -> None:
    """Reconcile on the server event loop, without threads or network requests."""
    while True:
        await asyncio.sleep(CLEANUP_INTERVAL)
        await cleanup_sessions()


@app.post("/robots/{robot_id}/connect")
async def connect_robot(
    robot_id: RobotId, request: HeartbeatRequest
) -> dict[str, str | int]:
    """Reserve a robot, initialize its Player, then publish the session settings."""
    robot = registry.get_active(robot_id)
    if robot is None:
        raise HTTPException(status_code=404, detail="Robot unavailable")

    sessions = app.state.sessions
    existing = sessions.for_robot(robot_id)
    if existing is not None:
        if not existing.ready:
            raise HTTPException(status_code=409, detail="Session is starting or stopping")
        if (
            existing.is_active() and existing.matches_registration(robot)
            and app.state.player_manager.is_running(robot_id)
        ):
            if existing.user_instance_id != request.instance_id:
                raise HTTPException(status_code=409, detail="Session belongs to another User")
            sessions.activate(existing)
            return _session_configuration(existing)
        # Explicit reconnect can reclaim an obsolete session before the periodic
        # sweep. Its reservation remains occupied until the old Player is reaped.
        await _release_session(existing)
        robot = registry.get_active(robot_id)
        if robot is None:
            raise HTTPException(status_code=404, detail="Robot unavailable")

    # Startup yields to other requests. Reserving first prevents two Users from
    # both seeing an empty slot and claiming the same robot while startup awaits.
    session = sessions.reserve(robot, request.instance_id)
    try:
        await app.state.player_manager.start(robot_id)
        current = registry.get_active(robot_id)
        # Heartbeats and registrations can run during startup: local Player
        # initialization says nothing about whether the original owner survived.
        if not session.matches_registration(current):
            raise HTTPException(
                status_code=404, detail="Robot registration changed during Player startup"
            )
        sessions.activate(session)
    except BaseException as exc:
        # Cancellation must also roll back; PlayerManager handles its own partial
        # startup, and stop() also covers a child that initialized successfully.
        await _release_session(session)
        if isinstance(exc, (RuntimeError, OSError, TimeoutError)):
            LOGGER.exception("Player startup failed for %s", robot_id)
            raise HTTPException(status_code=503, detail="Player initialization failed") from exc
        raise
    return _session_configuration(session)


@app.post("/sessions/{session_id}/heartbeat")
async def heartbeat_session(
    session_id: UUID, request: HeartbeatRequest
) -> dict[str, str | int]:
    """Renew the owning User's eight-second lease without reviving expired sessions."""
    session = app.state.sessions.get(session_id)
    if session is None or not session.matches_registration(
        registry.get_active(session.robot_id)
    ) or not app.state.player_manager.is_running(session.robot_id):
        raise HTTPException(
            status_code=404, detail="Session not found or no longer available"
        )
    try:
        session = app.state.sessions.heartbeat(session_id, request.instance_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Session not found or expired") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return _session_configuration(session)


@app.delete("/sessions/{session_id}", status_code=204)
async def disconnect_session(session_id: UUID, request: HeartbeatRequest) -> None:
    """Stop a session's Player before releasing its reservation, even after expiry."""
    session = app.state.sessions.get(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="Session not found")
    if session.user_instance_id != request.instance_id:
        raise HTTPException(status_code=409, detail="Session belongs to another User")
    if session.busy:
        raise HTTPException(status_code=409, detail="Session is starting or stopping")
    await _release_session(session)
