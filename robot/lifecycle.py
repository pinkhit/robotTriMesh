"""Local ROS session resources, used serially by the Robot Agent's owner thread."""

import math

from rclpy.context import Context
from rclpy.executors import SingleThreadedExecutor

from robot.hardware import RobotHardware
from robot.node import RobotNode


class RobotLifecycle:
    """Own one session's ROS resources while borrowing process-lifetime hardware.

    Call every method and access hardware on the same thread. The caller creates
    hardware once, so session changes stop motion without replacing the device.
    This class owns its context, executor, and node; it never uses global ROS init.
    """

    def __init__(self, robot_id: str, hardware: RobotHardware) -> None:
        """Retain the robot identity and hardware without initializing ROS."""
        self._robot_id = robot_id
        self._hardware = hardware
        self._context: Context | None = None
        self._executor: SingleThreadedExecutor | None = None
        self._node: RobotNode | None = None

    def activate(self) -> None:
        """Construct and attach a RobotNode, cleaning up if initialization fails.

        Raises:
            RuntimeError: If a session is already active.
        """
        if self._context is not None:
            raise RuntimeError("Robot lifecycle is already active")
        try:
            # ROS contexts cannot be reinitialized after shutdown. Recreate only
            # session resources, keeping the hardware for subsequent activations.
            self._context = Context()
            self._context.init(args=[])
            self._executor = SingleThreadedExecutor(context=self._context)
            self._node = RobotNode(
                self._robot_id, self._hardware, context=self._context
            )
            self._executor.add_node(self._node)
        except BaseException:
            self.deactivate()
            raise

    def spin_once(self, timeout_sec: float = 0.05) -> None:
        """Process at most one callback, or do nothing while inactive.

        Args:
            timeout_sec: Finite, nonnegative maximum wait for ready work. It does
                not limit a callback's execution time or a blocking hardware call.
        """
        if not math.isfinite(timeout_sec) or timeout_sec < 0:
            raise ValueError("spin timeout must be finite and nonnegative")
        if self._executor is not None:
            self._executor.spin_once(timeout_sec=timeout_sec)

    def deactivate(self) -> None:
        """Stop hardware and release session resources; safe to call repeatedly."""
        executor, node, context = self._executor, self._node, self._context
        self._executor = self._node = self._context = None
        try:
            # No callbacks are running between spin_once calls on the owner
            # thread. Stop scheduling before the node stops and releases hardware.
            if executor is not None:
                executor.shutdown(timeout_sec=0)
        finally:
            try:
                if node is not None:
                    node.destroy_node()  # RobotNode already stops its hardware.
                else:
                    # Construction may fail before a node exists; motion must
                    # still stop, including when deactivating an inactive session.
                    self._hardware.stop()
            finally:
                # Nodes need a valid context for destruction; release it last,
                # even if stopping the device or destroying the node raises.
                if context is not None:
                    try:
                        context.try_shutdown()
                    finally:
                        context.destroy()
