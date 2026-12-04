"""Check latency statistics and failure denominators without running a session."""

import pytest

from benchmarks.latency import summarize
from benchmarks.scalability import average_resources, memory_mib


def test_summary_counts_failures_and_uses_nearest_rank_percentiles():
    result = summarize(list(range(100, 0, -1)), attempted=101, timed_out=1)
    assert result == {
        "attempted_commands": 101, "successful_acknowledgments": 100,
        "failed_commands": 1, "timed_out_commands": 1,
        "success_rate_percent": pytest.approx(10000 / 101),
        "minimum_ms": 1, "mean_ms": 50.5, "p50_ms": 50.5,
        "p95_ms": 95, "p99_ms": 99, "maximum_ms": 100,
    }
    small = summarize([1, 2, 3], attempted=3, timed_out=0)
    assert small["p95_ms"] == small["p99_ms"] == 3


@pytest.mark.parametrize("attempted, timed_out, rate", [(0, 0, None), (1, 1, 0.0)])
def test_summary_without_successes_has_no_latency_values(attempted, timed_out, rate):
    result = summarize([], attempted, timed_out)
    assert result["successful_acknowledgments"] == 0
    assert result["failed_commands"] == attempted
    assert result["timed_out_commands"] == timed_out
    assert result["success_rate_percent"] == rate
    for metric in ("minimum_ms", "mean_ms", "p50_ms", "p95_ms", "p99_ms", "maximum_ms"):
        assert result[metric] is None


def test_docker_memory_units_exclude_the_container_limit():
    assert memory_mib("1.5GiB / 8GiB") == 1536
    assert memory_mib("64MiB / 8GiB") == 64
    assert memory_mib("100MB / 8GB") == pytest.approx(100_000_000 / 1024**2)


def test_resource_averages_sum_containers_without_capping_cpu_at_one_core():
    samples = [
        {"cloud": {"cpu_percent": 100, "memory_mib": 128},
         "robot": {"cpu_percent": 50, "memory_mib": 32}},
        {"cloud": {"cpu_percent": 200, "memory_mib": 160},
         "robot": {"cpu_percent": 0, "memory_mib": 48}},
    ]
    assert average_resources(samples, ["cloud"]) == {"cpu_percent": 150, "memory_mib": 144}
    assert average_resources(samples, ["cloud", "robot"]) == {"cpu_percent": 175, "memory_mib": 184}
    assert average_resources([], ["cloud"]) is None
