import time

import pytest

from copilot.engine.telemetry.analysis.normalise import normalise
from copilot.engine.telemetry.limits import MAX_MESSAGE_CHARS


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("order 17 failed after 250ms", "order 4 failed after 3ms"),
        ("took 1.5 s", "took 2 s"),
        ("trace 0af7651916cd43dd8448eb211c80319c", "trace b7ad6b71692033318448eb211c80319c"),
        ("id 6f1c2d3e-aaaa-bbbb-cccc-0123456789ab", "id 00000000-dddd-eeee-ffff-abcdefabcdef"),
        ("at 2026-12-01T10:00:00.123Z", "at 2026-12-02 11:30:59+05:30"),
        ("GET http://a.test/x?q=1 failed", "GET https://b.test:80/y failed"),
        ("bad key 'alpha'", "bad key 'beta gamma'"),
        ('bad key "alpha"', 'bad key ""'),
        ("peer 10.0.0.1:5432 gone", "peer 10.0.0.22:80 gone"),
        ("weight 1e-05", "weight 2.5E+3"),
        ("SKU-016 is out", "SKU-2 is out"),
        ("two\nlines 1", "two lines 2"),
    ],
)
def test_lines_that_differ_only_in_values_are_equal(first: str, second: str) -> None:
    assert normalise(first) == normalise(second)


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("connection refused", "connection reset"),
        ("can't reach user's cart", "can't reach user's bill"),
        ("table payments2 locked", "table orders2 locked"),
    ],
)
def test_lines_that_say_something_else_stay_apart(first: str, second: str) -> None:
    assert normalise(first) != normalise(second)


@pytest.mark.parametrize(
    "unit",
    ["'", '"', "`", "9", "a", "1.", "<n>:", "a://", "9e", "a1", "2026-12-01T", " ", "é", "0-", "'a", "٣"],
)
def test_hostile_messages_are_masked_quickly(unit: str) -> None:
    message = (unit * MAX_MESSAGE_CHARS)[:MAX_MESSAGE_CHARS]
    started = time.perf_counter()
    for _ in range(20):
        normalise(message)
    assert time.perf_counter() - started < 1
