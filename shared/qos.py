"""QoS profiles for telemetry, movement commands, and participant status.

Depth-one best-effort telemetry favors current readings over queued history.
Reliable commands and status trade retransmission overhead for delivery, but
DDS delivery does not guarantee hardware execution. Volatile durability avoids
retained history for late joiners; it does not prevent every stale command.

Treat these shared profiles as configuration constants; do not mutate them.
"""

from rclpy.qos import (
    DurabilityPolicy,
    HistoryPolicy,
    QoSProfile,
    ReliabilityPolicy,
)

TELEMETRY_QOS = QoSProfile(
    history=HistoryPolicy.KEEP_LAST,
    depth=1,
    reliability=ReliabilityPolicy.BEST_EFFORT,
    durability=DurabilityPolicy.VOLATILE,
)

RELIABLE_QOS = QoSProfile(
    history=HistoryPolicy.KEEP_LAST,
    depth=10,
    reliability=ReliabilityPolicy.RELIABLE,
    durability=DurabilityPolicy.VOLATILE,
)
