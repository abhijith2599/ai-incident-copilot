"""Who goes first when room is short, seen from the order in which things disappear."""

from collections.abc import Sequence

from copilot.engine.agent.contracts import Evidence
from tests.unit.engine.agent.compression.samples import (
    BEFORE,
    DAY,
    NOW,
    Json,
    deploys,
    edge,
    errors,
    evidence,
    graph,
    group,
    shown,
)

LONG = "x" * 200


def starts(service: str, *times: str) -> Evidence:
    answer: Json = {"window": NOW, "process_starts": [f"{DAY}T{time}Z" for time in times]}
    return evidence("container_restarts", answer, service=service, **NOW)


def steps() -> Evidence:
    span = {"depth": 0, "service": "web", "op": f"the steps {LONG}", "at_ms": 0, "ms": 9}
    return evidence(
        "get_trace", {"start": NOW["start"], "duration_ms": 9, "spans": [span]}, trace_id="3" * 32
    )


def logs(service: str, count: int = 10) -> Evidence:
    """An answer that the model asked for, with long lines."""
    lines = [
        {"at": NOW["start"], "level": "ERROR", "message": f"{service} line {index} {LONG}"}
        for index in range(count)
    ]
    answer = {"window": NOW, "matched": count, "lines": lines}
    return evidence("log_errors", answer, by_model=True, service=service, **NOW)


def last_room(items: Sequence[Evidence], *marks: str) -> list[int]:
    """For each mark the largest room in which it is already missing."""
    gone = dict.fromkeys(marks, 0)
    for room in range(len(shown(*items).text), 100, -10):
        text = shown(*items, room=room).text.partition("- left out")[0]
        for mark in marks:
            if mark not in text:
                gone[mark] = gone[mark] or room
    return list(gone.values())


def test_a_flood_of_groups_in_one_service_goes_before_a_changed_connection() -> None:
    changed = [graph(edge("web", "db:1"), window=BEFORE), graph(edge("web", "db:1", errors=9))]
    flood = errors("mail", *(group(f"flood {index} {LONG}") for index in range(6)))
    third, fourth, connection = last_room([*changed, flood], "flood 2", "flood 3", "db:1")

    assert fourth > connection
    assert fourth > third


def test_a_flood_of_new_addresses_goes_before_a_changed_connection() -> None:
    usual, slow = edge("web", "db:1"), edge("web", "db:1", errors=9)
    fresh = [edge("web", f"{'n' * 50}-{index}:80") for index in range(12)]
    ninth, connection = last_room([graph(usual, window=BEFORE), graph(slow, *fresh)], "-8:80", '"db:1"')

    assert ninth > connection


def test_every_service_shows_its_first_group_before_any_shows_a_second() -> None:
    items = [
        errors(name, *(group(f"{name} {index} {LONG}") for index in range(3))) for name in ("web", "mail")
    ]
    second, other = last_room(items, "web 1", "mail 0")

    assert second > other


def test_a_start_just_before_the_alert_outlives_one_from_long_ago() -> None:
    changed = [graph(edge("web", "db:1"), window=BEFORE), graph(edge("web", "db:1", errors=9))]
    items = [starts("orders", "09:50:00"), *changed, starts("web", "09:58:00")]
    old, connection, recent = last_room(items, "09:50:00", "db:1", "09:58:00")

    assert old > recent
    assert connection > recent


def test_asked_answers_leave_room_for_what_the_first_round_found() -> None:
    first_round = [
        graph(edge("web", "gone:1"), edge("web", "db:1"), window=BEFORE),
        graph(edge("web", "db:1", errors=9)),
        deploys("a deploy"),
        starts("web", "09:58:00"),
        *(errors(name, *(group(f"{name} {index} {LONG}") for index in range(3))) for name in ("web", "mail")),
        steps(),
    ]
    wishes = [logs(name) for name in ("web", "orders", "mail", "stock")]
    result = shown(*first_round, *wishes, room=6_000)

    assert {item.evidence_id for item in [*first_round, *wishes]} <= result.shown_ids
    assert all(mark in result.text for mark in ("GONE", "9/100", "a deploy", "09:58:00", "the steps"))


def test_one_long_answer_is_shown_although_it_takes_more_than_its_part() -> None:
    wish = errors("web", group("wish " + "x" * 390), by_model=True)
    planned = [errors(name, group(LONG)) for name in ("orders", "mail", "stock")]
    result = shown(*planned, wish, room=900)

    assert wish.evidence_id in result.shown_ids


def test_what_is_the_only_one_of_its_kind_is_named_and_not_counted() -> None:
    items = [steps(), errors("web", group(LONG))]
    dropped = shown(*items, room=len(shown(items[1]).text) + 120).dropped

    assert [item.what for item in dropped] == [f"the steps of get_trace {'3' * 32}"]
