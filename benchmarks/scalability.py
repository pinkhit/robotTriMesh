"""Run a small Docker Compose scalability study using only the standard library."""

import argparse
import hashlib
import json
import math
import re
import statistics
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def command(args, timeout=60):
    """Run Docker/Git with bounded waiting and keep failures visible."""
    try:
        return subprocess.run(
            args, cwd=ROOT, text=True, capture_output=True, check=True, timeout=timeout
        ).stdout.strip()
    except subprocess.CalledProcessError as exc:
        raise RuntimeError(f"{exc}\n{exc.stderr.strip()}") from exc


def memory_mib(usage):
    """Convert Docker's human-readable memory usage, excluding its limit."""
    amount, unit = re.fullmatch(r"([\d.]+)\s*([a-zA-Z]+)", usage.split("/")[0].strip()).groups()
    units = {"B": 1, "KB": 1000, "MB": 1000**2, "GB": 1000**3,
             "KIB": 1024, "MIB": 1024**2, "GIB": 1024**3}
    return float(amount) * units[unit.upper()] / 1024**2


def snapshot(names, path):
    """Retain raw Docker stats and the actual sampling interval timestamps."""
    began = datetime.now(timezone.utc).isoformat()
    output = command(["docker", "stats", "--no-stream", "--format", "{{json .}}", *names], timeout=15)
    rows = [json.loads(line) for line in output.splitlines()]
    with path.open("a") as output_file:
        output_file.write(json.dumps({"started_at_utc": began,
                                     "finished_at_utc": datetime.now(timezone.utc).isoformat(),
                                     "containers": rows}) + "\n")
    if {row["Name"] for row in rows} != set(names):
        raise RuntimeError("Docker stats omitted a participating container")
    return {row["Name"]: {"cpu_percent": float(row["CPUPerc"].rstrip("%")),
                          "memory_mib": memory_mib(row["MemUsage"])} for row in rows}


def average_resources(snapshots, names):
    """Average snapshots equally; sum simultaneous containers before averaging."""
    return {metric: statistics.mean(sum(sample[name][metric] for name in names)
                                    for sample in snapshots)
            for metric in ("cpu_percent", "memory_mib")} if snapshots else None


def run_case(compose, project, count, samples, directory):
    """Own only this case's containers and shared start/finish files."""
    directory.mkdir()
    sync = directory / "sync"
    sync.mkdir()
    shared_sync = "/workspace/" + str(sync.relative_to(ROOT))
    robots = [f"study_{index:03}" for index in range(1, count + 1)]
    clients, streams, active_stats, idle_stats, errors = [], [], [], [], []
    cloud = None
    player_count = None
    measurement_start = measurement_finish = None
    try:
        command([*compose, "up", "-d", "cloud"])
        cloud_id = command([*compose, "ps", "-q", "cloud"])
        cloud = command(["docker", "inspect", "--format", "{{.Name}}", cloud_id]).lstrip("/")
        for index, robot in enumerate(robots, 1):
            command([*compose, "run", "-d", "--no-deps", "--name", f"{project}-r{index}",
                     "robot", "python3", "-m", "robot.main", "--robot-id", robot])
        # Registration is observed through the real HTTP endpoint, not a sleep.
        command([*compose, "exec", "-T", "cloud", "python3", "-c", f"""
import time, httpx
with httpx.Client(base_url='http://localhost:8000', timeout=2) as client:
    deadline = time.monotonic() + 20
    while True:
        try:
            response = client.get('/robots')
            response.raise_for_status()
            if len(response.json()) == {count}:
                break
        except httpx.TransportError:
            pass
        if time.monotonic() >= deadline:
            raise TimeoutError('Robot registration did not complete')
        time.sleep(0.2)
"""])
        for _ in range(3):
            idle_stats.append(snapshot([cloud], directory / "idle-resources.jsonl"))
        for index, robot in enumerate(robots, 1):
            stdout = (directory / f"{robot}.json").open("w")
            stderr = (directory / f"{robot}.log").open("w")
            streams.extend((stdout, stderr))
            clients.append(subprocess.Popen(
                [*compose, "run", "-T", "--no-deps", "--name", f"{project}-u{index}",
                 "user", "python3", "-m", "benchmarks.latency", "--robot-id", robot,
                 "--samples", str(samples), "--sync-dir", shared_sync],
                cwd=ROOT, stdout=stdout, stderr=stderr,
            ))
        deadline = time.monotonic() + 60
        while not all((sync / f"{robot}.ready").exists() for robot in robots):
            if any(client.poll() is not None for client in clients):
                raise RuntimeError("A benchmark exited before all sessions were ready")
            if time.monotonic() >= deadline:
                raise TimeoutError("Sessions did not finish discovery and warm-up")
            time.sleep(0.1)
        processes = command(["docker", "top", cloud, "-eo", "pid,args"])
        (directory / "cloud-processes.txt").write_text(processes + "\n")
        player_count = len(re.findall(r"\s-m cloud_service\.player(?:\s|$)", processes))
        if player_count != count:
            raise RuntimeError(f"Expected {count} Players, observed {player_count}")
        names = [cloud, *[f"{project}-r{i}" for i in range(1, count + 1)],
                 *[f"{project}-u{i}" for i in range(1, count + 1)]]
        measurement_start = datetime.now(timezone.utc).isoformat()
        (sync / "start").touch()
        deadline = time.monotonic() + 120
        while not all((sync / f"{robot}.done").exists() for robot in robots):
            if any(client.poll() is not None for client in clients):
                raise RuntimeError("A benchmark exited during the concurrent workload")
            if time.monotonic() >= deadline:
                raise TimeoutError("Concurrent measurement exceeded 120 seconds")
            active_stats.append(snapshot(names, directory / "active-resources.jsonl"))
        measurement_finish = datetime.now(timezone.utc).isoformat()
    except Exception as exc:
        errors.append(f"{type(exc).__name__}: {exc}")
        (sync / "abort").touch()
    finally:
        (sync / "finish").touch()
        for client in clients:
            try:
                client.wait(timeout=20)
            except subprocess.TimeoutExpired:
                errors.append("Benchmark did not exit after finish/abort")
                client.terminate()
                client.wait(timeout=5)
        for stream in streams:
            stream.close()
        try:
            (directory / "cloud.log").write_text(command([*compose, "logs", "--no-color", "cloud"]))
        except Exception as exc:
            errors.append(f"Cloud log collection: {exc}")
        try:
            command([*compose, "down", "--remove-orphans"], timeout=60)
        except Exception as exc:
            errors.append(f"Container cleanup: {exc}")
        else:
            for marker in sync.iterdir():
                marker.unlink()
            sync.rmdir()

    results = []
    for robot, client in zip(robots, clients):
        path = directory / f"{robot}.json"
        try:
            result = json.loads(path.read_text())
            results.append(result)
            if client.returncode != 0 or result["error"] or result["cleanup_errors"]:
                errors.append(f"{robot}: exit={client.returncode}, error={result['error']}, cleanup={result['cleanup_errors']}")
        except (ValueError, OSError) as exc:
            errors.append(f"{robot}: missing/invalid JSON: {exc}")
    values = sorted(value for result in results for value in result["samples_ms"])
    attempted = sum(result["attempted_commands"] for result in results)
    ready = [result["connection_ready_ms"] for result in results if result["connection_ready_ms"] is not None]
    summary = {
        "sessions": count, "samples_per_session": samples, "errors": errors,
        "observed_player_processes": player_count,
        "measurement_start_utc": measurement_start, "measurement_finish_utc": measurement_finish,
        "attempted_commands": attempted, "successful_acknowledgments": len(values),
        "failed_commands": attempted - len(values),
        "timed_out_commands": sum(result["timed_out_commands"] for result in results),
        "success_rate_percent": 100 * len(values) / attempted if attempted else None,
        "mean_ms": statistics.mean(values) if values else None,
        "p50_ms": statistics.median(values) if values else None,
        "p95_ms": values[math.ceil(0.95 * len(values)) - 1] if values else None,
        "p99_ms": values[math.ceil(0.99 * len(values)) - 1] if values else None,
        "connection_ready_ms": {"mean": statistics.mean(ready), "min": min(ready), "max": max(ready)} if ready else None,
        "resource_snapshots": len(active_stats),
        "cloud_idle": average_resources(idle_stats, [cloud]),
        "cloud_active": average_resources(active_stats, [cloud]),
        "all_active": average_resources(active_stats, names) if active_stats else None,
        "per_container": {name: average_resources(active_stats, [name]) for name in names} if active_stats else {},
    }
    (directory / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    return summary


def main():
    """Run fresh cases in an isolated Compose project; retain every raw result."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sessions", nargs="+", type=int, choices=(1, 2, 4, 8), default=[1, 2, 4, 8])
    parser.add_argument("--samples", type=int, default=300)
    parser.add_argument("--output", type=Path, default=ROOT / "benchmarks/scalability-results")
    parser.add_argument("--project", default="robotmesh-scale")
    args = parser.parse_args()
    output = args.output.resolve()
    if not output.is_relative_to(ROOT) or args.samples <= 0:
        parser.error("Output must be inside the repository and samples must be positive")
    compose = ["docker", "compose", "-p", args.project, "-f", str(ROOT / "compose.yaml")]
    if command([*compose, "ps", "-a", "-q"]):
        parser.error("Study project already has containers; choose another --project")
    output.mkdir(parents=True)
    metadata = {
        "started_at_utc": datetime.now(timezone.utc).isoformat(),
        "application_commit": command(["git", "rev-parse", "HEAD"]),
        "latency_script_sha256": hashlib.sha256((ROOT / "benchmarks/latency.py").read_bytes()).hexdigest(),
        "study_script_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "docker": json.loads(command(["docker", "info", "--format",
                                     '{"os":"{{.OperatingSystem}}","arch":"{{.Architecture}}","cpus":{{.NCPU}},"memory_bytes":{{.MemTotal}}}'])),
        "cases": [],
    }
    for count in args.sessions:
        print(f"Starting {count} active session(s)", flush=True)
        result = run_case(compose, args.project, count, args.samples, output / f"{count}-sessions")
        metadata["cases"].append(result)
        (output / "summary.json").write_text(json.dumps(metadata, indent=2) + "\n")
        print(json.dumps(result), flush=True)
        if result["errors"]:
            print("Stopping before larger cases after a failed experiment", flush=True)
            raise SystemExit(1)


if __name__ == "__main__":
    main()
