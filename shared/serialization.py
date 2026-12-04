"""Convert validated application models to and from ROS String payloads."""

from typing import TypeVar

from pydantic import BaseModel
from std_msgs.msg import String

ModelT = TypeVar("ModelT", bound=BaseModel)


def encode_message(model: BaseModel) -> String:
    """Return a ROS String containing model JSON, omitting unused optional fields."""
    return String(data=model.model_dump_json(exclude_none=True))


def decode_message(message: String, schema: type[ModelT]) -> ModelT:
    """Validate a received payload against the schema chosen by its subscriber.

    Raises:
        pydantic.ValidationError: If JSON is malformed or violates the schema.
    """
    return schema.model_validate_json(message.data)
