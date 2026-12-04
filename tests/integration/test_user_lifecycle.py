"""User lifecycle ownership and failed construction using real ROS resources."""

from uuid import uuid4

import pytest

from shared.topics import STATUS_TOPIC
from user.lifecycle import UserLifecycle
from user.node import UserNode


def test_user_lifecycles_have_unique_names_and_independent_cleanup(monkeypatch):
    monkeypatch.setenv("ROS_DOMAIN_ID", "179")
    first = UserLifecycle("robot_001", uuid4())
    second = UserLifecycle("robot_001", uuid4())
    try:
        node = first.activate()
        other = second.activate()
        assert node.get_name() != other.get_name()
        first.spin_once(timeout_sec=0.0)
        first.deactivate()
        first.deactivate()
        assert list(node.publishers) == list(node.subscriptions) == []
        assert other.context.ok()
        first.activate()
        first.spin_once(timeout_sec=0.0)
    finally:
        first.deactivate()
        second.deactivate()


def test_user_initialization_failure_releases_endpoints_and_allows_retry(monkeypatch):
    monkeypatch.setenv("ROS_DOMAIN_ID", "179")
    lifecycle = UserLifecycle("robot_001", uuid4())
    create_subscription = UserNode.create_subscription
    failed_nodes = []

    def fail_status(node, message_type, topic, *args, **kwargs):
        if topic == STATUS_TOPIC:
            failed_nodes.append(node)
            raise RuntimeError("Subscription failed")
        return create_subscription(node, message_type, topic, *args, **kwargs)

    try:
        with monkeypatch.context() as patch:
            patch.setattr(UserNode, "create_subscription", fail_status)
            with pytest.raises(RuntimeError, match="Subscription failed"):
                lifecycle.activate()
        assert list(failed_nodes[0].publishers) == []
        assert list(failed_nodes[0].subscriptions) == []
        lifecycle.deactivate()
        lifecycle.activate()
        lifecycle.spin_once(timeout_sec=0.0)
    finally:
        lifecycle.deactivate()
