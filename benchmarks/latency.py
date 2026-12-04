"""Measure movement-command round trips through a cloud-managed ROS session."""

import argparse
import json
import math
import os
import platform
import signal
import statistics
import sys
import time
from datetime import datetime, timezone
from itertools import count
from pathlib import Path

import httpx
from std_msgs.msg import String

from shared.messages import StatusMessage
from shared.qos import RELIABLE_QOS
from shared.serialization import decode_message
from shared.topics import STATUS_TOPIC
from user.connection import UserConnection
from user.lifecycle import UserLifecycle

WARMUP = 10
COMMAND_PAUSE = 0.1
ACK_TIMEOUT = 3.0


def summarize(values: list[float], attempted: int, timed_out: int) -> dict:
    """Summarize successful milliseconds with nearest-rank p95 and p99."""
    ordered = sorted(values)
    return {
        "attempted_commands": attempted,
        "successful_acknowledgments": len(values),
        "failed_commands": attempted - len(values),
        "timed_out_commands": timed_out,
        "success_rate_percent": 100 * len(values) / attempted if attempted else None,
        "minimum_ms": min(values) if values else None,
        "mean_ms": statistics.mean(values) if values else None,
        "p50_ms": statistics.median(values) if values else None,
        "p95_ms": ordered[math.ceil(0.95 * len(values)) - 1] if values else None,
        "p99_ms": ordered[math.ceil(0.99 * len(values)) - 1] if values else None,
        "maximum_ms": max(values) if values else None,
    }


def measure(
    client: httpx.Client, robot_id: str, samples: int, sync_dir: Path | None = None
) -> dict:
    """Return results even on failure, attempting stop, local cleanup and DELETE."""
    connection = UserConnection(robot_id, client)
    lifecycle = UserLifecycle(robot_id, connection.instance_id)
    node = None
    expected, sent, acknowledgment = None, 0, None
    next_heartbeat = time.monotonic()
    latencies = []
    attempted = timed_out = warmup_completed = 0
    phase, command, error = "setup", None, None
    cleanup_errors = []
    connection_ready_ms = started_at = finished_at = None
    sustained_commands = 0
    study_deadline = time.monotonic() + 180.0

    def on_status(message: String) -> None:
        nonlocal acknowledgment
        received = time.perf_counter_ns()
        payload = decode_message(message, StatusMessage)
        if (
            payload.source == "robot" and payload.movement == expected
            and acknowledgment is None
            and received - sent <= ACK_TIMEOUT * 1_000_000_000
        ):
            acknowledgment = (received - sent) / 1_000_000

    def spin_until(predicate, timeout: float) -> None:
        nonlocal next_heartbeat
        deadline = time.monotonic() + timeout
        while not predicate():
            now = time.monotonic()
            if sync_dir and ((sync_dir / "abort").exists() or now >= study_deadline):
                raise RuntimeError("Scalability run aborted or exceeded 180 seconds")
            if now >= deadline:
                raise TimeoutError("ROS acknowledgment/discovery deadline exceeded")
            if now >= next_heartbeat:
                connection.heartbeat()
                next_heartbeat = time.monotonic() + 2.0
            lifecycle.spin_once(timeout_sec=min(0.05, max(0.0, deadline - time.monotonic())))

    try:
        connecting = time.perf_counter_ns()
        connection.connect()
        node = lifecycle.activate()
        # Observe ACKs without replacing UserNode's normal validation and logs.
        observer = node.create_subscription(String, STATUS_TOPIC, on_status, RELIABLE_QOS)
        spin_until(lambda: (
            node.command_pub.get_subscription_count() > 0
            and node.sensor_sub.get_publisher_count() > 0
            and node.processed_sub.get_publisher_count() > 0
            and observer.get_publisher_count() >= 3
        ), timeout=10.0)
        connection_ready_ms = (time.perf_counter_ns() - connecting) / 1_000_000

        for index in count():
            if index == WARMUP:
                if sync_dir:
                    phase = "waiting for peers"
                    (sync_dir / f"{robot_id}.ready").touch()
                    spin_until(lambda: (sync_dir / "start").exists(), timeout=60.0)
                started_at = datetime.now(timezone.utc).isoformat()
            if index == WARMUP + samples:
                finished_at = datetime.now(timezone.utc).isoformat()
                if sync_dir:
                    (sync_dir / f"{robot_id}.done").touch()
            if index >= WARMUP + samples and (
                sync_dir is None or (sync_dir / "finish").exists()
            ):
                break
            # Faster clients keep issuing unrecorded commands until every peer
            # finishes, preserving N active workloads for all 300-sample windows.
            phase = (
                "warmup" if index < WARMUP else
                "measurement" if index < WARMUP + samples else "sustain"
            )
            command = "forward" if index % 2 == 0 else "stop"
            expected = "forward" if command == "forward" else "stopped"
            acknowledgment = None
            if phase == "measurement":
                attempted += 1
            # One outstanding, alternating command permits matching the existing
            # ACK schema without adding correlation IDs to application messages.
            sent = time.perf_counter_ns()
            node.publish_command(command)
            try:
                spin_until(lambda: acknowledgment is not None, timeout=max(
                    0.0, ACK_TIMEOUT - (time.perf_counter_ns() - sent) / 1_000_000_000
                ))
            except TimeoutError:
                if phase == "measurement":
                    timed_out += 1
                # Abort: a delayed ACK must never become a later sample.
                raise
            if phase == "warmup":
                warmup_completed += 1
                if warmup_completed == WARMUP:
                    message = "waiting for study peers" if sync_dir else "starting measured commands"
                    print(f"Warm-up complete; {message}.", file=sys.stderr, flush=True)
            elif phase == "measurement":
                latencies.append(acknowledgment)
            else:
                sustained_commands += 1
            phase = "between commands"
            pause_until = time.monotonic() + COMMAND_PAUSE
            spin_until(lambda: time.monotonic() >= pause_until, timeout=1.0)
    except (Exception, KeyboardInterrupt) as exc:
        error = {"phase": phase, "command": command, "reason": f"{type(exc).__name__}: {exc}"}
    finally:
        # Each cleanup step is independent so a stop timeout cannot prevent
        # resource release. Cleanup ACKs never contribute latency samples.
        try:
            if node is not None:
                expected, acknowledgment = "stopped", None
                sent = time.perf_counter_ns()
                node.publish_command("stop")
                spin_until(lambda: acknowledgment is not None, timeout=ACK_TIMEOUT)
        except Exception as exc:
            cleanup_errors.append(f"Safety stop: {exc}")
        finally:
            try:
                lifecycle.deactivate()
            except Exception as exc:
                cleanup_errors.append(f"Local ROS cleanup: {exc}")
            finally:
                try:
                    connection.disconnect()
                except Exception as exc:
                    cleanup_errors.append(f"Session disconnect: {exc}")

    return {
        "requested_commands": samples, "warmup_completed": warmup_completed,
        "connection_ready_ms": connection_ready_ms,
        "measurement_started_at_utc": started_at,
        "measurement_finished_at_utc": finished_at,
        "sustained_commands": sustained_commands,
        **summarize(latencies, attempted, timed_out), "samples_ms": latencies,
        "error": error, "cleanup_errors": cleanup_errors,
    }


def _handle_sigterm(_signum, _frame) -> None:
    """Route container termination through the same cleanup as Ctrl-C."""
    raise KeyboardInterrupt


def main() -> None:
    """Print JSON results to stdout; normal received ROS data stays on stderr."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--robot-id", default="robot_001")
    parser.add_argument("--cloud-url", default=os.environ.get("CLOUD_URL", "http://cloud:8000"))
    parser.add_argument("--samples", type=int, default=100)
    parser.add_argument(
        "--sync-dir", type=Path,
        help="Shared start/finish files for the optional scalability study",
    )
    args = parser.parse_args()
    if args.samples <= 0:
        parser.error("--samples must be positive")
    os.environ["RCUTILS_LOGGING_USE_STDOUT"] = "0"
    signal.signal(signal.SIGTERM, _handle_sigterm)
    with httpx.Client(base_url=args.cloud_url, timeout=2.0) as client:
        results = measure(client, args.robot_id, args.samples, args.sync_dir)
    print(json.dumps({
        "measured_at_utc": datetime.now(timezone.utc).isoformat(),
        "environment": {
            "python": platform.python_version(), "platform": platform.platform(),
            "ros_distro": os.environ.get("ROS_DISTRO"),
            "rmw_implementation": os.environ.get("RMW_IMPLEMENTATION"),
            "ros_domain_id": os.environ.get("ROS_DOMAIN_ID"),
        },
        "robot_id": args.robot_id, "warmup_commands": WARMUP,
        "pause_after_each_command_seconds": COMMAND_PAUSE,
        "acknowledgment_timeout_seconds": ACK_TIMEOUT,
        **results,
    }, indent=2))
    if results["error"] or results["cleanup_errors"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
