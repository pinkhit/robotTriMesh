"""Discover robots or interact with one cloud-managed ROS session."""

import argparse
import os
import signal
import sys
import time
from queue import Empty, Queue
from threading import Thread

import httpx

from user.connection import UserConnection

# Seconds per HTTP phase (connect/read/write/pool) to keep discovery responsive.
REQUEST_TIMEOUT = 2.0
HEARTBEAT_INTERVAL = 2.0
SPIN_INTERVAL = 0.05
DISCOVERY_TIMEOUT = 10.0
STOP_TIMEOUT = 1.0


def _read_commands(commands: Queue) -> None:
    """Read input only; HTTP and ROS remain on the main thread."""
    try:
        for line in sys.stdin:
            commands.put(line.strip().lower())
    except (OSError, ValueError):
        pass  # A closed input stream is handled the same way as EOF.
    finally:
        commands.put(None)


def _session_loop(connection, lifecycle, node, commands: Queue) -> None:
    """Interleave session renewal, DDS callbacks, and queued terminal commands."""
    next_heartbeat = time.monotonic() + HEARTBEAT_INTERVAL
    discovery_deadline = time.monotonic() + DISCOVERY_TIMEOUT
    ready = False
    while True:
        # Monotonic deadlines keep input waits from starving the lease or ROS.
        # Renew before handling queued movement so a failed renewal exits first.
        if time.monotonic() >= next_heartbeat:
            connection.heartbeat()
            next_heartbeat = time.monotonic() + HEARTBEAT_INTERVAL
        if not ready:
            # Player initialization only creates its endpoints. DDS still has to
            # match all three directions; our own status subscriber proves nothing.
            ready = (
                node.command_pub.get_subscription_count() > 0
                and node.sensor_sub.get_publisher_count() > 0
                and node.processed_sub.get_publisher_count() > 0
            )
            if ready:
                print("Connected. Commands: forward, stop, disconnect", flush=True)
                print("Movement confirmations: [ROBOT ACK]. Sensor state is separate telemetry.", flush=True)
            elif time.monotonic() >= discovery_deadline:
                raise TimeoutError("DDS discovery timed out before robot and Player matched")
        try:
            command = commands.get_nowait()
        except Empty:
            command = ""
        if command is None or command == "disconnect":
            return
        if command in ("forward", "stop"):
            if ready:
                node.publish_command(command)
            else:
                print("Waiting for DDS discovery; movement commands are disabled.", flush=True)
        elif command:
            print("Invalid command. Use forward, stop, or disconnect.", flush=True)
        lifecycle.spin_once(timeout_sec=min(
            SPIN_INTERVAL, max(0.0, next_heartbeat - time.monotonic())
        ))


def run_session(robot_id: str, client: httpx.Client) -> None:
    """Own one interactive session, leaving HTTP client ownership to the caller."""
    # Keep the discovery-only CLI usable without importing ROS packages.
    from rclpy.duration import Duration
    from user.lifecycle import UserLifecycle

    connection = UserConnection(robot_id, client)
    lifecycle = UserLifecycle(robot_id, connection.instance_id)
    node = None
    graceful = False
    try:
        for attempt in range(2):
            try:
                connection.connect()
                break
            except httpx.TimeoutException:
                if attempt:
                    raise
                print("Connection timed out; retrying once with the same User identity.", flush=True)
        print(f"Session {connection.session_id}: waiting for DDS discovery...", flush=True)
        node = lifecycle.activate()
        commands = Queue()
        # Blocking input must not hold up heartbeats. The reader only enqueues;
        # the owner thread alone touches ROS. A daemon avoids joining a blocked
        # terminal read when this one-session process exits after Ctrl-C/failure.
        Thread(target=_read_commands, args=(commands,), daemon=True).start()
        _session_loop(connection, lifecycle, node, commands)
        graceful = True
    except KeyboardInterrupt:
        graceful = True
    finally:
        try:
            if graceful and node is not None:
                print("Sending safety stop before disconnect.", flush=True)
                node.publish_command("stop")
                # DDS acknowledgment confirms delivery, not hardware execution.
                if not node.command_pub.wait_for_all_acked(Duration(seconds=STOP_TIMEOUT)):
                    print("Stop delivery was not acknowledged before teardown.", file=sys.stderr)
        finally:
            # Remote teardown can fail or block: release local ROS first, and
            # still attempt remote cleanup if local destruction itself raises.
            try:
                lifecycle.deactivate()
            finally:
                connection.disconnect()


def _handle_sigterm(_signum, _frame) -> None:
    """Route SIGTERM through the same graceful cleanup as Ctrl-C."""
    raise KeyboardInterrupt


def main() -> None:
    """Run discovery or one interactive connection using a bounded HTTP client."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cloud-url", default=os.environ.get("CLOUD_URL", "http://cloud:8000"))
    subparsers = parser.add_subparsers(dest="action", required=True)
    subparsers.add_parser("list", help="List available robots")
    connect = subparsers.add_parser("connect", help="Control one robot session")
    connect.add_argument("robot_id")
    args = parser.parse_args()

    if args.action == "connect":
        # Full payloads remain visible; omit ROS's long timestamp/node prefix in
        # this interactive process so acknowledgments stand out among telemetry.
        previous_format = os.environ.get("RCUTILS_CONSOLE_OUTPUT_FORMAT")
        os.environ.setdefault("RCUTILS_CONSOLE_OUTPUT_FORMAT", "{message}")
        previous_handler = signal.signal(signal.SIGTERM, _handle_sigterm)
        try:
            with httpx.Client(
                base_url=args.cloud_url, timeout=httpx.Timeout(REQUEST_TIMEOUT)
            ) as client:
                run_session(args.robot_id, client)
        except KeyboardInterrupt:
            print("Connection cancelled.")
        except Exception as exc:
            print(f"Session failed: {exc}", file=sys.stderr)
            raise SystemExit(1) from exc
        finally:
            signal.signal(signal.SIGTERM, previous_handler)
            if previous_format is None:
                os.environ.pop("RCUTILS_CONSOLE_OUTPUT_FORMAT", None)
        return

    try:
        with httpx.Client(
            base_url=args.cloud_url, timeout=httpx.Timeout(REQUEST_TIMEOUT)
        ) as client:
            response = client.get("/robots")
            response.raise_for_status()
            robots = response.json()
            if not isinstance(robots, list) or any(
                not isinstance(robot, dict)
                or not isinstance(robot.get("robot_id"), str)
                or not isinstance(robot.get("online"), bool)
                for robot in robots
            ):
                raise ValueError("Invalid robot list")
    except httpx.HTTPStatusError as exc:
        print(f"Cloud Service returned HTTP {exc.response.status_code}.", file=sys.stderr)
        raise SystemExit(1) from exc
    except (httpx.RequestError, httpx.InvalidURL) as exc:
        print(f"Cloud Service unavailable at {args.cloud_url}: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except ValueError as exc:
        print("Cloud Service returned an invalid robot list.", file=sys.stderr)
        raise SystemExit(1) from exc

    if not robots:
        print("No robots are currently available.")
        return
    print("ROBOT ID\tSTATUS")
    for robot in robots:
        status = "online" if robot["online"] else "offline"
        print(f"{robot['robot_id']}\t{status}")


if __name__ == "__main__":
    main()
