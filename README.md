# Robot Triangle Mesh

A Python 3.12 application connecting a simulated Robot, a cloud-side Player, and
a User through a ROS 2 publish/subscribe mesh using Fast DDS. Docker provides the
development and runtime environment.

## Simulated SDK

`RobotHardware` is a `typing.Protocol` defining `forward`, `stop`, and
`read_sensor`. Applications accept that interface so a simulator or physical
adapter can be supplied without changing communication code.

```python
from robot.simulator import SimulatedJetBot

robot = SimulatedJetBot(sensor_value=25.5)
try:
    robot.forward(speed=0.5)
    print(robot.read_sensor())
finally:
    robot.stop()
```

The simulator starts stopped. Forward speed is normalized to `[0.0, 1.0]`, defaults
to `1.0`, and zero stops both motors. `stop()` is idempotent. Read-only
`motor_speed` and `movement` expose state; movement is derived from speed.
Sensor readings are fixed per instance, defaulting to `25.5` for reproducibility.

Inputs accept finite Python integers and floats, excluding booleans. Unsupported
types raise `TypeError`; out-of-range or non-finite values, including integers too
large for a float, raise `ValueError`. Failed commands leave state unchanged.
The SDK uses only the standard library. Callers must serialize access and call
`stop()` on shutdown or communication loss; there are no background tasks,
external resources, or automatic loss detection.

## Communication contracts

`shared/messages.py` defines four Pydantic v2 models without ROS imports:

| Model | Example JSON |
| --- | --- |
| `SensorMessage` | `{"state": 25.5}` |
| `CommandMessage` | `{"command": "forward"}` or `{"command": "stop"}` |
| `ProcessedMessage` | `{"state": 25.5, "status": "normal"}` |
| `StatusMessage` (Robot) | `{"source": "robot", "movement": "stopped"}` |
| `StatusMessage` (Player) | `{"source": "player", "status": "ready"}` |
| `StatusMessage` (User) | `{"source": "user_001", "status": "command_sent", "command": "stop"}` |

Models reject missing required fields, unknown fields, invalid types, numeric
strings, boolean sensor readings, and non-finite readings. Processed status is
`normal` or `warning`; classification belongs to the Player. Models are frozen.

Status fields must match one of the three producer forms above. `source` is
required; names `robot` and `player` are reserved, and other nonempty sources name
Users. Robot `movement` is `forward` or `stopped`. Unused fields default to `None`
and are omitted by the encoder. These source fields are not authenticated identities.

`shared/topics.py` provides `SENSOR_TOPIC`, `COMMAND_TOPIC`, `PROCESSED_TOPIC`, and
`STATUS_TOPIC` as relative names for nodes using `robot_namespace("robot_001")`.
`topic_path("robot_001", SENSOR_TOPIC)` returns `/robot/robot_001/sensor` when an
absolute path is needed. Do not prepend the namespace twice. Robot IDs are 1–64
lowercase ASCII letters, digits, or underscores, start with a letter, and contain
no consecutive or trailing underscores. Namespaces are not a security boundary.

`shared/serialization.py` converts models with `encode_message(model)` and
`decode_message(ros_string, ExpectedModel)`. It uses Pydantic JSON methods and ROS
`std_msgs.msg.String`. Subscribers catch `pydantic.ValidationError` for malformed
JSON or invalid payloads. The result has the requested model type.

`shared/qos.py` supplies matching publisher/subscriber profiles:

| Profile | Channels | Reliability | History | Depth | Durability |
| --- | --- | --- | --- | --- | --- |
| `TELEMETRY_QOS` | sensor, processed | Best effort | Keep last | 1 | Volatile |
| `RELIABLE_QOS` | command, status | Reliable | Keep last | 10 | Volatile |

Treat profiles as constants. Telemetry favors recent readings. Reliable DDS
delivery does not confirm hardware execution; volatile durability does not
eliminate every stale command.

## Application nodes and manual demonstration

- `robot/node.py`: injects `RobotHardware`, publishes a reading every second,
  validates commands, calls hardware, and publishes movement acknowledgments.
- `cloud_service/player.py`: classifies readings below 50 as `normal` and readings
  at or above 50 as `warning`, then publishes the result and announces readiness.
- `user/node.py`: logs raw telemetry, processed telemetry, and status. Its
  `publish_command("forward")` / `publish_command("stop")` method sends a validated
  command and status notification. It sends no movement commands by default.

Each node accepts an initialized ROS context without initializing or shutting it
down itself. The runnable entry points own that context and use the default
single-threaded ROS executor. Robot destruction stops hardware before releasing
ROS resources. Acknowledgments report successful method calls, not measured
physical motion. Malformed incoming payloads are logged and ignored. Hardware
exceptions propagate to the entry point, whose cleanup still attempts to stop it.
Communication-loss detection is not implemented. Player startup readiness is a
single volatile notification; `publish_ready()` can reannounce it after discovery.

Build and start the development services:

```sh
docker compose build dev
docker compose up -d robot cloud user dev
```

Run each line in a separate terminal (all default to `robot_001`):

```sh
docker compose exec robot bash -c 'source /opt/ros/jazzy/setup.bash && exec python3 -m robot.node'
docker compose exec cloud bash -c 'source /opt/ros/jazzy/setup.bash && exec python3 -m cloud_service.player'
docker compose exec user bash -c 'source /opt/ros/jazzy/setup.bash && exec python3 -m user.node'
```

In a fourth terminal, explicitly send each command once:

```sh
docker compose exec dev bash -c 'source /opt/ros/jazzy/setup.bash && python3 -m user.node --user-id operator --command forward'
docker compose exec dev bash -c 'source /opt/ros/jazzy/setup.bash && python3 -m user.node --user-id operator --command stop'
```

The one-command mode waits up to 10 seconds for a command subscriber and up to
5 seconds per publisher for DDS acknowledgment, then exits. Check the Robot and
monitor logs for `movement="forward"` and `movement="stopped"` acknowledgments;
Player logs also show the User notifications. Sensor/processed values are `25.5`
and `normal` by default. `--robot-id` selects a robot on all three entry points;
the Robot also accepts `--sensor-value` (for example, `60` demonstrates `warning`).
Stop the foreground nodes with Ctrl-C, then `docker compose stop robot cloud user dev`.

## Development and tests

The Dockerfile installs pinned dependencies from `requirements.txt` into
`/opt/robot-mesh-venv`, using `--system-site-packages` to access ROS and pytest.
The Dev Container selects this interpreter. Rebuild after dependency changes.

```sh
docker compose build dev
docker compose run --rm --no-deps dev python3 -m pytest
```

Inside the Dev Container, run `python3 -m pytest` for unit tests, or
`python3 -m pytest tests -s` to include the actual-node integration demonstration:

```sh
docker compose exec dev bash -c 'source /opt/ros/jazzy/setup.bash && python3 -m pytest tests -q'
```

The integration scenario uses real nodes and DDS on an isolated ROS domain with a
single-threaded executor. It checks telemetry, threshold classification, readiness,
forward/stop acknowledgments, malformed-message rejection, passive User behavior,
and hardware stopping on destruction. The injected test hardware exposes only the
protocol's three methods. Unit transport tests require ROS Python packages but
create no context or nodes. Simulator, message, and topic tests also run without
ROS when pytest and Pydantic are installed.
No repository lint or formatter command is configured.
