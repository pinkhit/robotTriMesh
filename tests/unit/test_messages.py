"""Message contracts exercised at the JSON boundary, without ROS."""

import pytest
from pydantic import BaseModel, ValidationError

from shared.messages import (
    CommandMessage,
    ProcessedMessage,
    SensorMessage,
    StatusMessage,
)


@pytest.mark.parametrize(
    "schema,payload",
    [
        (SensorMessage, {"state": 25.5}),
        (CommandMessage, {"command": "stop"}),
        (ProcessedMessage, {"state": 25.5, "status": "normal"}),
        (ProcessedMessage, {"state": 60, "status": "warning"}),
        (StatusMessage, {"source": "robot", "movement": "forward"}),
        (StatusMessage, {"source": "player", "status": "ready"}),
        (
            StatusMessage,
            {"source": "user_001", "status": "command_sent", "command": "forward"},
        ),
    ],
)
def test_valid_payloads_and_json_round_trip(
    schema: type[BaseModel], payload: dict[str, object]
) -> None:
    model = schema.model_validate(payload)
    decoded = schema.model_validate_json(model.model_dump_json(exclude_none=True))
    assert decoded.model_dump(exclude_none=True) == payload


@pytest.mark.parametrize(
    "schema,payload",
    [
        (SensorMessage, '{'),
        (SensorMessage, '{}'),
        (SensorMessage, '{"state":"25.5"}'),
        (SensorMessage, '{"state":true}'),
        (SensorMessage, '{"state":NaN}'),
        (ProcessedMessage, '{"state":Infinity,"status":"normal"}'),
        (CommandMessage, '{"command":"left"}'),
        (CommandMessage, '{"command":"forward","speed":0.5}'),
        (ProcessedMessage, '{"state":25.5,"status":"unknown"}'),
        (StatusMessage, '{"movement":"stopped"}'),
        (StatusMessage, '{"source":"robot","movement":"stopped","command":"stop"}'),
        (StatusMessage, '{"source":"user_001","status":"command_sent"}'),
        (StatusMessage, '{"source":"player","status":"ready","movement":"stopped"}'),
    ],
)
def test_rejects_invalid_network_payloads(
    schema: type[BaseModel], payload: str
) -> None:
    with pytest.raises(ValidationError):
        schema.model_validate_json(payload)
