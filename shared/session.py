"""Cloud session configuration shared by Robot and User clients."""

from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from shared.topics import robot_namespace


class SessionConfiguration(BaseModel):
    """Cloud assignment validated before local ROS session activation."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    session_id: UUID
    robot_id: str
    ros_domain_id: int = Field(strict=True, ge=0)
    namespace: str

    def validate_for(self, robot_id: str, domain_id: int) -> None:
        """Reject assignments inconsistent with the selected robot or local ROS."""
        if (
            self.robot_id != robot_id
            or self.namespace != robot_namespace(robot_id)
            or self.ros_domain_id != domain_id
        ):
            raise ValueError("Session does not match local robot/ROS settings")
