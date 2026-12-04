"""User ROS resources owned and operated by one caller thread."""

import math
from uuid import UUID

from rclpy.context import Context
from rclpy.executors import SingleThreadedExecutor

from user.node import UserNode


class UserLifecycle:
    """Own a context, executor, and passive UserNode independently of HTTP.

    All methods and returned-node operations must run on the same thread. The
    caller owns cloud disconnection and must deactivate this lifecycle in finally.
    """

    def __init__(self, robot_id: str, instance_id: UUID) -> None:
        """Use the connection UUID for a unique, valid ROS name and status source."""
        self._robot_id = robot_id
        self._user_id = f"user_{instance_id.hex}"
        self._context: Context | None = None
        self._executor: SingleThreadedExecutor | None = None
        self._node: UserNode | None = None

    def activate(self) -> UserNode:
        """Create session resources, returning the node for explicit commands."""
        if self._context is not None:
            raise RuntimeError("User lifecycle is already active")
        try:
            # A shut-down ROS context cannot be reused on a later activation.
            self._context = Context()
            self._context.init(args=[])
            self._executor = SingleThreadedExecutor(context=self._context)
            self._node = UserNode(
                self._robot_id, self._user_id, context=self._context
            )
            self._executor.add_node(self._node)
            return self._node
        except BaseException:
            self.deactivate()
            raise

    def spin_once(self, timeout_sec: float = 0.05) -> None:
        """Wait a bounded time for one callback; callback execution can take longer."""
        if not math.isfinite(timeout_sec) or timeout_sec < 0:
            raise ValueError("spin timeout must be finite and nonnegative")
        if self._executor is not None:
            self._executor.spin_once(timeout_sec=timeout_sec)

    def deactivate(self) -> None:
        """Release local resources; repeated calls are safe without an active node."""
        executor, node, context = self._executor, self._node, self._context
        self._executor = self._node = self._context = None
        try:
            # Stop scheduling before destroying endpoints, keeping the context
            # alive until node cleanup finishes. No callbacks run concurrently.
            if executor is not None:
                executor.shutdown(timeout_sec=0)
        finally:
            try:
                if node is not None:
                    node.destroy_node()
            finally:
                if context is not None:
                    try:
                        context.try_shutdown()
                    finally:
                        context.destroy()
