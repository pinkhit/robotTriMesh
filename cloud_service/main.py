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

LOGGER = logging.getLogger(__name__)
registry = RobotRegistry()


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Own session state and reap managed Players when the server shuts down."""
    app.state.sessions = SessionRegistry()
    app.state.player_manager = PlayerManager()
    try:
        yield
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

    # Even repeated request cancellation must not detach cleanup and race a
    # later connect or lifespan shutdown. Propagate it after the stop attempt.
    cleanup = asyncio.create_task(app.state.player_manager.stop(session.robot_id))
    cancelled = False
    while not cleanup.done():
        try:
            await asyncio.shield(cleanup)
        except asyncio.CancelledError:
            cancelled = True
    cleanup.result()
    # Release here so a reclaiming connect can reserve again without yielding.
    # A failed stop retains the slot, preventing reuse of a running Player.
    app.state.sessions.remove(session)
    if cancelled:
        raise asyncio.CancelledError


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
        if existing.is_active() and existing.matches_registration(robot):
            if existing.user_instance_id != request.instance_id:
                raise HTTPException(status_code=409, detail="Session belongs to another User")
            sessions.activate(existing)
            return _session_configuration(existing)
        # Reclaim expired or replaced registrations on explicit connection only.
        # The reservation remains occupied while the old Player is being stopped.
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
    ):
        raise HTTPException(
            status_code=404, detail="Session not found or robot registration expired"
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
    if not session.ready:
        raise HTTPException(status_code=409, detail="Session is starting or stopping")
    await _release_session(session)
