# Scalability Study

Evaluates command latency, resource consumption and session establishment overhead across 1, 2, 4 and 8 concurrently active Robot–Player–User sessions.

## Test Environment

Measured on 5 December 2026, application commit `0c3e93e`.

| Component | Configuration |
| --- | --- |
| Host | Intel Mac, Docker Desktop |
| Docker VM | x86_64 Linux, 16 logical CPUs, 7.75 GiB RAM |
| Runtime | Python 3.12.3 |
| Middleware | ROS 2 Jazzy, Fast DDS/UDPv4, domain 42 |
| Cloud | Single FastAPI/Uvicorn worker |
| Logging | INFO enabled |

One run per concurrency level, in ascending order. Production code, message contracts and QoS settings were unchanged.

## Reproduction

From the repository root, with Docker running and host Python 3.9+:

```bash
make build
python3 benchmarks/scalability.py --sessions 1 2 4 8 --samples 300 \
  --output benchmarks/scalability-repeat
make test
```

Use a new output directory for each run.

The runner manages an isolated Compose project (`robotmesh-scale`, overridable with `--project`). Each scenario starts one Cloud container, N Robot containers and N User containers. Players are spawned dynamically through the existing session flow.

Containers and sessions are cleaned up afterward. A failed scenario prevents further increases in concurrency.

## Methodology

- **Workload:** Each User completes DDS discovery and 10 excluded warm-up commands before a synchronized start. Users execute 300 alternating forward/stop commands, with one outstanding command and a 100 ms pause after each ACK. Faster Users continue issuing unrecorded commands until all Users finish, maintaining concurrent load.
- **Latency:** `perf_counter_ns()` measures elapsed time from immediately before `publish_command()` to receipt of the corresponding Robot movement acknowledgment after the simulated SDK call returns. A three-second ACK timeout is recorded and aborts further samples.
- **Statistics:** RTT samples are pooled across all sessions. p50 uses the median; p95 and p99 use nearest rank, `ceil(p × n)`. Success rate is acknowledged commands divided by attempted measured commands.
- **Connection readiness:** Measures HTTP connection request to DDS command readiness, including Player startup, ROS initialization and heartbeat-driven Robot activation. Excludes container startup and warm-up.
- **Resources:** Each scenario collects 17 Docker statistics snapshots during the overlapping workload, plus three Cloud-only idle snapshots with registered Robots but no Players. Resource figures are equal-weight snapshot averages.

CPU uses [Docker's convention](https://github.com/docker/cli/blob/master/cli/command/container/stats_helpers.go), where 100% represents one logical CPU. Memory uses [Docker CLI cache-subtracted usage](https://docs.docker.com/reference/cli/docker/container/stats/) in MiB.

Observed workload start skew was 0–37 ms. Resource sampling calls took approximately 2.02–2.10 seconds.

## Results

**All 4,500 measured commands were acknowledged successfully, with no timeouts or cleanup errors.**

### Command Latency

| Sessions | Attempts / ACKs | Success | Mean (ms) | p50 (ms) | p95 (ms) | p99 (ms) |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 300 / 300 | 100% | 6.678 | 6.613 | 7.972 | 9.032 |
| 2 | 600 / 600 | 100% | 6.691 | 6.655 | 8.449 | 10.812 |
| 4 | 1,200 / 1,200 | 100% | 7.095 | 6.846 | 9.855 | 11.981 |
| 8 | 2,400 / 2,400 | 100% | 7.022 | 6.256 | 11.992 | 17.070 |

### Resource Consumption

| Sessions | Cloud CPU (%) | Total CPU (%) | Cloud RAM (MiB) | Total RAM (MiB) |
| ---: | ---: | ---: | ---: | ---: |
| 1 | 3.73 | 17.27 | 80.5 | 186.8 |
| 2 | 6.90 | 34.40 | 125.0 | 337.9 |
| 4 | 14.44 | 69.67 | 216.3 | 644.6 |
| 8 | 27.06 | 130.71 | 402.0 | 1,262.8 |

Cloud figures include all Player subprocesses. Total figures include the Cloud and all Robot and User containers.

### Session Establishment

| Sessions | Mean (s) | Min (s) | Max (s) |
| ---: | ---: | ---: | ---: |
| 1 | 1.875 | 1.875 | 1.875 |
| 2 | 2.412 | 1.599 | 3.224 |
| 4 | 4.517 | 1.516 | 6.164 |
| 8 | 5.689 | 2.021 | 9.126 |

## Engineering Findings

- **Responsiveness:** From one to eight sessions, mean RTT increased by 5.2%, while p95 increased by 50.4% and p99 by 89.0%. Higher concurrency primarily affected tail latency rather than average responsiveness.
- **Resource scaling:** CPU and memory consumption grew approximately linearly. Eight sessions averaged 1.31 logical CPUs and 1.23 GiB of container memory.
- **Memory overhead:** Each additional active session added approximately 154 MiB across all containers. Above the idle Cloud baseline of 36.3–36.5 MiB, the Cloud incurred approximately 44–46 MiB per active session, including Player subprocesses and DDS/HTTP state. This is not isolated Player RSS.
- **Session establishment:** Mean readiness time increased from 1.88 to 5.69 seconds. Serialized Player startup and two-second heartbeat-driven Robot activation are plausible contributors, although their individual costs were not independently measured.

## Limitations

- Single-host simulation with one run per concurrency level and uncontrolled external host load.
- RTT measures application acknowledgment, not physical actuation, one-way telemetry latency or WAN performance.
- The closed-loop workload slows as latency increases; maximum throughput and capacity were not measured.
- ACK matching uses Robot source and movement state rather than correlation IDs, requiring exclusive sessions without uniquely identifying delayed acknowledgments.
- Logging, synchronous HTTP, callback scheduling and benchmark instrumentation affect measurements.
- Resource averages hide peaks, exclude host and VM overhead, and are not perfectly simultaneous across containers.

The results demonstrate operation at eight concurrent sessions under the tested workload, not a maximum supported robot count.

## Raw Data and Verification

[Matrix summary](scalability-results/summary.json) is the only benchmark data file retained in Git. It contains aggregate and per-container metrics for the four experiments.

Re-running the study generates local `N-sessions/` directories containing:

| File | Contents |
| --- | --- |
| `study_NNN.json` | Per-User samples, timings, ACK counts and cleanup outcome |
| `active-resources.jsonl` | Active workload Docker resource snapshots |
| `idle-resources.jsonl` | Idle Cloud resource snapshots |
| `cloud-processes.txt` | Observed Player subprocesses |
| `summary.json` | Aggregated scenario results |

Per-User samples, Docker snapshots, process lists, per-scenario summaries and logs remain local and are ignored by Git. The reproduction command above writes a new run without overwriting the recorded summary.

Two initial runner setup failures occurred before measurements: a Cloud readiness race and a Docker process inspection requirement. Both runner checks were corrected before the successful study; their detailed records remain local and are excluded from Git.

Following implementation, all 149 automated tests passed with one existing dependency deprecation warning. The standalone benchmark also passed with 100/100 acknowledgments.
