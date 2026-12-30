"""What changed since before the alert: connections, error groups and addresses."""

import re

import pytest

from copilot.engine.agent.contracts import Compressed, Connection
from tests.unit.engine.agent.compression.samples import (
    BEFORE,
    diff,
    edge,
    errors,
    graph,
    group,
    one_line_change,
    shown,
)


def line_with(result: Compressed, text: str) -> str:
    [line] = [line for line in result.text.splitlines() if text in line and line.startswith(" ")]
    return line


def test_two_graphs_become_one_table_with_both_ids() -> None:
    before = graph(edge("web", "orders:80", "orders", caller_p95_ms=12.0), window=BEFORE)
    now = graph(edge("web", "orders:80", "orders", calls=80, errors=40, caller_p95_ms=900.0))
    result = shown(before, now)

    assert line_with(result, "orders:80") == (
        ' web > orders "orders:80": calls/min 10 (10), failed 40/80 (0/100), p95 900/8 (12/8)'
    )
    assert result.shown_ids == {before.evidence_id, now.evidence_id}


def test_new_and_gone_connections_are_marked_and_cited_from_the_right_answer() -> None:
    before, now = graph(edge("web", "db:5432"), window=BEFORE), graph(edge("web", "db:9999"))
    result = shown(before, now)
    connections = {item.evidence_id: item.connections for item in result.shown}

    assert " NEW: " in line_with(result, "db:9999")
    assert " GONE: " in line_with(result, "db:5432")
    assert connections[now.evidence_id] == {Connection(service="web", address="db:9999")}
    assert connections[before.evidence_id] == {Connection(service="web", address="db:5432")}


def test_a_connection_is_not_new_when_the_earlier_list_has_gaps() -> None:
    before = graph(edge("web", "db:5432"), window=BEFORE, truncated=True, omitted_edges=4)
    result = shown(before, graph(edge("web", "db:9999"), edge("web", "db:5432")))

    assert "NEW" not in result.text
    assert "(?)" in line_with(result, "db:9999")
    assert "4 more connections not listed" in result.text


def test_a_callee_that_stopped_answering_is_the_same_connection() -> None:
    before = graph(edge("web", "orders:80", "orders"), window=BEFORE)
    result = shown(before, graph(edge("web", "orders:80", errors=100)))

    assert "NEW" not in result.text
    assert "GONE" not in result.text
    assert "100/100 (0/100)" in line_with(result, "orders:80")


def test_an_error_group_says_if_it_is_older_or_over() -> None:
    before = errors("web", group("order 17 failed"), group("gone since", seen="09:50:00"), window=BEFORE)
    now = errors("web", group("order 23 failed"), group("just now"), group("short", seen="09:58:00"))
    result = shown(before, now)

    assert " also before " in line_with(result, "order 23")
    assert " new " in line_with(result, "just now")
    assert "ENDED BEFORE ALERT" in line_with(result, "short")
    assert "ENDED BEFORE ALERT only before" in line_with(result, "gone since")
    assert "ENDED" not in line_with(result, "just now")


def test_an_error_group_is_not_called_new_when_the_earlier_list_has_gaps() -> None:
    before = errors("web", group("other"), window=BEFORE, omitted_groups=3, truncated=True)
    result = shown(before, errors("web", group("just now")))

    assert " new " not in line_with(result, "just now")
    assert "3 more not listed" in result.text


def test_an_upstream_gets_the_port_that_the_graph_shows() -> None:
    failing = errors("web", group(upstream="orders"))
    result = shown(graph(edge("web", "orders:80"), edge("mail", "orders:81")), failing)

    assert 'upstream "orders:80"' in result.text
    assert result.shown[1].connections == {Connection(service="web", address="orders:80")}


@pytest.mark.parametrize(
    "graphs",
    [
        [graph(edge("web", "orders:80"), edge("web", "orders:81"))],
        [graph(edge("web", "orders:80"), window=BEFORE), graph(edge("web", "orders:81"))],
        [graph(edge("web", "orders:80"), truncated=True, omitted_edges=1)],
        [graph(edge("mail", "orders:80"))],
        [],
    ],
    ids=["two ports", "changed port", "list with gaps", "other caller", "no graph"],
)
def test_an_upstream_stays_as_logged_when_the_port_is_not_certain(graphs: list) -> None:  # type: ignore[type-arg]
    result = shown(*graphs, errors("web", group(upstream="orders")))

    assert 'upstream "orders"' in result.text
    assert result.shown[-1].connections == {Connection(service="web", address="orders")}


def diff_goes_first(*others: object) -> bool:
    """Whether the change of `orders` is dropped before the equally long one of `web`."""
    items = [*others, diff(one_line_change("a.py", "a" * 300), "orders"), errors("web", group())]
    items.append(diff(one_line_change("b.py", "b" * 300), "web"))
    room = len(shown(*items).text) - 1  # type: ignore[arg-type]
    result = shown(*items, room=room)  # type: ignore[arg-type]
    return re.search("b{300}", result.text) is not None and "a" * 300 not in result.text


def test_a_change_of_a_service_that_only_waits_longer_goes_first() -> None:
    slow = {"caller_p95_ms": 900.0, "callee_p95_ms": 880.0}
    before = graph(edge("web", "orders:80", "orders"), edge("orders", "db:1"), window=BEFORE)
    waits = graph(edge("web", "orders:80", "orders", **slow), edge("orders", "db:1", caller_p95_ms=870.0))
    works = graph(edge("web", "orders:80", "orders", **slow), edge("orders", "db:1"))

    assert diff_goes_first(before, waits, errors("orders"))
    assert not diff_goes_first(before, works, errors("orders"))
    assert not diff_goes_first(before, waits)  # nobody knows its errors
    assert not diff_goes_first(before, waits, errors("orders", group()))
