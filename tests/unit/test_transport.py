"""ROS String conversion and QoS values; no ROS context or nodes are created."""

import json

import pytest
from pydantic import ValidationError
from rclpy.qos import DurabilityPolicy, HistoryPolicy, ReliabilityPolicy
from std_msgs.msg import String

from shared.messages import CommandMessage, SensorMessage, StatusMessage
from shared.qos import RELIABLE_QOS, TELEMETRY_QOS
from shared.serialization import decode_message, encode_message


def test_ros_string_round_trip_omits_unused_status_fields() -> None:
    model = StatusMessage(source="user_001", status="command_sent", command="stop")
    encoded = encode_message(model)
    assert isinstance(encoded, String)
    assert json.loads(encoded.data) == {
        "source": "user_001", "status": "command_sent", "command": "stop"
    }
    assert decode_message(encoded, StatusMessage) == model


def test_decode_external_payload_into_expected_type() -> None:
    decoded = decode_message(String(data='{"command":"forward"}'), CommandMessage)
    assert isinstance(decoded, CommandMessage)
    assert decoded.command == "forward"


@pytest.mark.parametrize("payload", ['not JSON', '{"command":"stop"}'])
def test_decode_propagates_validation_errors(payload: str) -> None:
    with pytest.raises(ValidationError):
        decode_message(String(data=payload), SensorMessage)


def test_qos_matches_communication_policy() -> None:
    assert TELEMETRY_QOS.reliability == ReliabilityPolicy.BEST_EFFORT
    assert TELEMETRY_QOS.depth == 1
    assert RELIABLE_QOS.reliability == ReliabilityPolicy.RELIABLE
    assert RELIABLE_QOS.depth == 10
    for profile in (TELEMETRY_QOS, RELIABLE_QOS):
        assert profile.history == HistoryPolicy.KEEP_LAST
        assert profile.durability == DurabilityPolicy.VOLATILE
