"""Cloud service HTTP endpoints."""

from typing import Annotated
from uuid import UUID

from fastapi import FastAPI, HTTPException
from pydantic import AfterValidator, BaseModel, ConfigDict

from cloud_service.registry import RobotRegistry
from shared.topics import robot_namespace

app = FastAPI()
registry = RobotRegistry()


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
    """Instance UUID supplied by a heartbeat client."""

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
) -> dict[str, str | bool]:
    """Renew an active instance; return 404 if missing or 409 for another owner."""
    try:
        registry.heartbeat(robot_id, request.instance_id)
    except KeyError as exc:
        raise HTTPException(
            status_code=404, detail="Robot registration not found or expired"
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"robot_id": robot_id, "online": True}
