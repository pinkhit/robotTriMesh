"""Discover registered robots through the Cloud Service."""

import argparse
import sys

import httpx

# Seconds per HTTP phase (connect/read/write/pool) to keep discovery responsive.
REQUEST_TIMEOUT = 2.0


def main() -> None:
    """List robots using one bounded HTTP request, without starting a ROS node."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cloud-url", required=True)
    parser.add_subparsers(required=True).add_parser("list", help="List available robots")
    args = parser.parse_args()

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
