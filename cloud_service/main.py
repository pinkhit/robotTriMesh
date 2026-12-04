"""Cloud service HTTP endpoints."""

from uuid import UUID

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, field_validator

from cloud_service.registry import RobotRegistry
from shared.topics import robot_namespace

app = FastAPI()
registry = RobotRegistry()


class RegistrationRequest(BaseModel):
    """Robot identifier and instance UUID supplied by a registration client."""

    model_config = ConfigDict(extra="forbid")

    robot_id: str
    instance_id: UUID

    @field_validator("robot_id")
    @classmethod
    def validate_robot_id(cls, value: str) -> str:
        """Apply the shared robot naming rules without changing the identifier."""
        robot_namespace(value)
        return value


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
