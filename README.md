# Robot Triangle Mesh

A simulated Robot, a cloud-side Player and a User CLI communicate directly through a ROS 2 publish/subscribe mesh. A separate HTTP control plane handles robot discovery, session orchestration and participant lifecycles.

**Stack:** Python 3.12 · ROS 2 Jazzy · Fast DDS · FastAPI · Docker Compose

## Quick Start

**Prerequisites:** Git, a running Docker Engine or Docker Desktop with Docker Compose v2, and optionally Make. No local Python, ROS, VS Code or physical robot is required.

From the host terminal:

```bash
git clone https://github.com/pinkhit/robotTriMesh.git
cd robotTriMesh
make build
make up
```

Start the Robot Agent in a separate terminal from the repository root:

```bash
make robot
```

Once the Robot has registered, open another terminal in the repository root:

```bash
make list
make connect
```

Wait for `Connected. Commands: forward, stop, disconnect`, then enter `forward`, `stop` or `disconnect`, one command at a time.

- `[SENSOR]` and `[PLAYER]` show raw and processed telemetry.
- `[ROBOT ACK] FORWARD` and `[ROBOT ACK] STOPPED` confirm the corresponding simulated SDK calls returned successfully.
- Run `make logs` in another terminal to see Player telemetry and `[USER DATA RECEIVED]` notifications, demonstrating the User-to-Player link.

Disconnect the User, stop the Robot Agent with Ctrl-C, then run `make down`.

### Without Make

Run these equivalent Docker Compose commands from the repository root. Keep the Robot and User commands in separate terminals as above.

| Task | Command |
| --- | --- |
| Build | `docker compose build dev` |
| Start Cloud | `docker compose up -d cloud` |
| Start Robot | `docker compose run --rm --no-deps robot python3 -m robot.main --robot-id robot_001` |
| Discover | `docker compose run --rm --no-deps user python3 -m user.main list` |
| Connect | `docker compose run --rm --no-deps user python3 -m user.main connect robot_001` |
| Cloud / Player logs | `docker compose logs -f cloud` |
| Run tests | `docker compose run --rm --no-deps dev python3 -m pytest -q` |
| Shut down | `docker compose down` |

## Architecture

### Data plane: peer-to-peer triangle

```mermaid
flowchart TD
    P["Player (Cloud)"]
    R["Robot"]
    U["User CLI"]
    R -->|Sensor| P
    R -->|Sensor| U
    P -->|Processed| U
    U -->|Command| R
    R <-->|Status| P
    P <-->|Status| U
    R <-->|Status| U
```

ROS 2 uses Fast DDS for discovery and direct publish/subscribe communication. The Cloud HTTP service does not relay sensor data, processed messages or movement commands.

### Control plane and session establishment

```mermaid
sequenceDiagram
    participant R as Robot Agent
    participant C as Cloud Service (HTTP)
    participant P as Player (ROS 2)
    participant U as User CLI
    R->>C: Register robot
    loop Every 2 seconds
        R->>C: Robot heartbeat
        C-->>R: Status / session assignment
    end
    U->>C: List robots / connect to robot
    C->>C: Reserve session
    C->>P: Spawn subprocess
    P-->>C: Initialization marker
    C-->>U: Session ID, domain and namespace
    U->>U: Activate ROS node
    R->>C: Next heartbeat
    C-->>R: Session configuration
    R->>R: Activate ROS node
    Note over R,U: DDS discovery establishes direct communication
    R-->>P: Raw sensor data
    R-->>U: Raw sensor data
    P-->>U: Processed data
    U-->>R: Movement command
    U-->>P: Command status notification
    R-->>U: Movement acknowledgment
    Note over R,U: Robot and User continue HTTP heartbeats
    U->>C: Disconnect session
    C->>P: Terminate and reap Player
    C-->>U: HTTP 204
    R->>C: Next heartbeat
    C-->>R: No session
    R->>R: Stop hardware and deactivate ROS
```

The Cloud runs a single FastAPI/Uvicorn worker. Player initialization confirms that its local ROS endpoints exist; the User additionally waits for DDS endpoint matches before allowing movement. Robot and User own their ROS contexts and executors independently of their HTTP clients.

## Communication contracts

Topics are scoped to `/robot/{robot_id}/`. Payloads are validated using Pydantic and serialized as JSON in ROS `std_msgs/msg/String` messages.

| Topic suffix | Publisher | Subscribers | Example payload |
| --- | --- | --- | --- |
| `sensor` | Robot | Player, User | `{"state":25.5}` |
| `command` | User | Robot | `{"command":"forward"}` or `{"command":"stop"}` |
| `processed` | Player | User | `{"state":25.5,"status":"normal"}` |
| `status` | Any participant | All participants | `{"source":"robot","movement":"stopped"}` |

The Robot publishes every second. The Player classifies readings below 50 as `normal`, otherwise `warning`. Each movement command also publishes a User status notification, for example `{"source":"user_001","status":"command_sent","command":"forward"}`; actual interactive User IDs are UUID-derived. Player readiness is reported as `{"source":"player","status":"ready"}`.

Telemetry uses best-effort QoS with keep-last depth 1 to favor fresh readings. Commands and status use reliable QoS with depth 10. All topics use volatile durability. DDS delivery acknowledgment is distinct from successful SDK execution; neither proves physical motion.

## Engineering decisions

| Decision | Rationale |
| --- | --- |
| Separate HTTP and DDS planes | Centralize orchestration without routing application messages through a central server. |
| Dynamic Player subprocesses | Start resources on demand and manage their lifecycle without additional infrastructure. |
| In-memory registries and UUID ownership | Keep session management simple; reject duplicate active registrations and competing controllers. |
| Registration identity and monotonic leases | Prevent expired registrations from reviving old sessions; avoid wall-clock changes affecting timeouts. |
| Explicit ROS resource ownership | Create fresh contexts and executors per activation and release them during teardown. |
| Single-threaded ROS execution | Keep hardware and ROS access on the owning thread; a separate User input thread only queues commands. |
| Simulated hardware interface | `RobotHardware` defines `forward`, `stop` and `read_sensor`, allowing a physical adapter to replace `SimulatedJetBot` without changing communication code. |
| Docker Compose | Provide a consistent Linux runtime and an internal network for the three participants. |

### Failure handling

Robot and User heartbeats run every two seconds, with eight-second server-side leases. A Cloud cleanup task checks nominally every second for expired leases, expired or replaced Robot registrations, and exited Players.

- Unknown or unavailable robots return HTTP 404; duplicate active registrations and conflicting session requests return HTTP 409.
- Player startup failure rolls back the session reservation and normally returns HTTP 503.
- Sessions remain reserved until the Player is stopped and reaped. Failed cleanup retains the reservation for retry; startup and teardown are protected against competing cleanup operations.
- On session removal or detected communication loss, the Robot deactivates ROS and stops the simulated hardware. The User exits on session failure instead of automatically reconnecting or replaying movement commands.
- Graceful User shutdown attempts a stop before disconnection. The Cloud terminates Players with SIGTERM, escalating to SIGKILL if necessary, and attempts cleanup of all managed children at shutdown.

### HTTP API

| Method and endpoint | Purpose |
| --- | --- |
| `GET /health` | Cloud liveness |
| `POST /robots/register` | Register or refresh a Robot instance |
| `POST /robots/{robot_id}/heartbeat` | Renew registration and receive session assignment |
| `GET /robots` | List online Robots |
| `POST /robots/{robot_id}/connect` | Reserve session and start Player |
| `POST /sessions/{session_id}/heartbeat` | Renew User lease |
| `DELETE /sessions/{session_id}` | Disconnect and reap Player |

Clients send an instance UUID for registration and session operations; registration also includes the Robot ID. Session configuration contains `session_id`, `robot_id`, `ros_domain_id` and `namespace`. The Cloud URL defaults to `http://cloud:8000` and can be overridden using `CLOUD_URL` or `--cloud-url` (explicit argument takes precedence).

## Testing and verification

```bash
make test              # All tests
make test-unit         # Unit tests
make test-integration  # ROS integration tests
```

**Verified on an Intel Mac using Docker:** a fresh clone of commit `8aee630`, rebuilt with `docker compose build --no-cache --pull dev`, completed successfully. All **149 tests passed** in 6.23 seconds, with one non-fatal Starlette/HTTPX deprecation warning. The build took approximately 85 seconds on the test machine.

Tests cover message validation, hardware simulation, Robot registration and expiry, session ownership, Player startup/termination, cancellation races, automatic cleanup and real ROS 2 communication between nodes. Cross-container development checks also exercised interactive movement, reconnection and participant failure.

### Additional demonstration scenarios

To run a second Robot, open another terminal with `make robot ID=robot_002`. Use `make list` to discover both and `make connect ID=robot_002` to connect to the second Robot independently.

To reproduce abrupt User loss, start a named User container instead of `make connect`:

```bash
docker compose run --name mesh-user-check --rm --no-deps user python3 -m user.main connect robot_001
```

After connection, run `docker kill --signal KILL mesh-user-check` from another terminal. The Cloud should reclaim the session after the User lease expires and cleanup runs, and the Robot should stop. Use `make logs` to observe cleanup and `make connect` to reconnect without restarting the Robot.

## Repository layout

```text
cloud_service/  HTTP API, registries, Player and process management
robot/          Robot Agent, ROS node, hardware interface and simulator
user/           Discovery and interactive CLI, session connection, ROS node
shared/         Message schemas, topics, QoS and session configuration
tests/          Unit and ROS integration tests
benchmarks/     Standalone latency benchmark and recorded results
Dockerfile      ROS 2 and Python runtime
compose.yaml    Container configuration and networking
Makefile        Optional build, demo and test shortcuts
.devcontainer/  Optional VS Code development environment
```

## Performance Benchmark

Measures application-level command acknowledgment round-trip latency: **User → DDS → Robot → simulated SDK → DDS → User**, using `perf_counter_ns()` within the User process.

With the Cloud (`make up`) and target Robot Agent (`make robot`) running, without another controlling User:

```bash
make benchmark
make benchmark ID=robot_002 SAMPLES=300  # Requires make robot ID=robot_002

# Without Make:
docker compose run --rm -T --no-deps user python3 -m benchmarks.latency --robot-id robot_001 --samples 300
```

The benchmark automatically establishes a session, spawns a Player, maintains heartbeats and attempts resource cleanup on exit. It excludes 10 warm-up commands and aborts on a three-second acknowledgment timeout.

### Scalability Results

Tested on an Intel Mac with Docker Desktop (16 logical CPUs, 7.75 GiB RAM), using 300 measured commands per session with synchronized, overlapping workloads.

**All 4,500 measured commands were acknowledged successfully, with zero timeouts.**

| Sessions | Mean RTT (ms) | p95 (ms) | p99 (ms) | Total CPU (%) | Cloud RAM (MiB) | Total RAM (MiB) | Setup (s) |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 6.68 | 7.97 | 9.03 | 17.27 | 80.5 | 186.8 | 1.88 |
| 2 | 6.69 | 8.45 | 10.81 | 34.40 | 125.0 | 337.9 | 2.41 |
| 4 | 7.10 | 9.86 | 11.98 | 69.67 | 216.3 | 644.6 | 4.52 |
| 8 | 7.02 | 11.99 | 17.07 | 130.71 | 402.0 | 1,262.8 | 5.69 |

Resource figures are workload averages. 100% CPU represents one logical CPU. Setup measures mean connection-to-DDS-readiness time.

**Key findings:**

- **Latency:** Mean RTT remained approximately 7 ms, while p99 increased from 9.0 to 17.1 ms.
- **Resource consumption:** CPU and memory grew approximately linearly. Each additional active session added roughly 154 MiB across all containers, of which approximately 46 MiB was attributable to the Cloud container.
- **Session establishment:** Mean readiness time increased from 1.88 to 5.69 seconds. Serialized Player startup and heartbeat-driven Robot activation are plausible contributors.

These experiments used simulated hardware, shared-host networking and one run per concurrency level. They demonstrate concurrent operation under the tested workload, not maximum system capacity or physical actuation performance.

See the [Scalability Study](benchmarks/SCALABILITY.md) for methodology, reproduction instructions, the recorded summary and limitations.

## Assumptions and limitations

- The detailed functional requirement takes precedence over the overview: Player is spawned when a User connects to a registered Robot, rather than immediately on Robot registration.
- The requested pub/sub servers are interpreted as ROS 2 DDS participants; discovery uses a shared domain and robot-specific topic namespaces rather than explicit broker addresses.
- The demonstration targets a single computer with separate Linux containers. Other host platforms and multi-machine networking have not been independently verified.
- Multiple robot IDs are supported, with one controlling User and one Player per active Robot session. Registry state is in memory; running multiple Cloud workers or replicas is not supported.
- HTTP and DDS are unauthenticated and unencrypted. Instance UUIDs and namespaces are not security boundaries, and DDS topics do not isolate successive sessions. Use only in a trusted demonstration environment.
- Synchronous HTTP and blocking callbacks can delay ROS processing and failure detection. Cleanup intervals are nominal; a hung but running Player is not detected. This is not a hard real-time or safety-certified system.
- Best-effort telemetry may be dropped; command acknowledgment confirms the simulated SDK call, not measured physical movement.
- The latency benchmark covers a small same-host simulation, not physical hardware, WAN conditions or production-scale load.
