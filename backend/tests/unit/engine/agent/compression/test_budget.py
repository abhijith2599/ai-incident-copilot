"""What stays when there is no room for everything."""

import pytest

from copilot.engine.agent.contracts import Evidence, ToolFailure, ToolFailureCode
from tests.unit.engine.agent.compression.samples import (
    BEFORE,
    NOW,
    SERVICES,
    deploys,
    diff,
    edge,
    errors,
    graph,
    group,
    one_line_change,
    shown,
)
from tests.unit.engine.agent.parts import tool_request

ROOM = 8_500


def noisy_incident() -> list[Evidence]:
    """Hundreds of error groups and connections, in the amounts that no server answer has."""
    many = [group(f"{word} failed " + "x" * 150) for word in map(str, range(40))]
    over = [group(f"{word} was over " + "y" * 150, seen="09:57:00") for word in map(str, range(40))]
    usual = [edge(name, f"host-{index}:80") for name in SERVICES for index in range(40)]
    return [
        graph(*usual, window=BEFORE),
        graph(edge("mail", "new-host:81", errors=100), *usual),
        deploys("first", "second"),
        *(errors(name, *(many + over), window=NOW) for name in SERVICES),
        diff("".join(one_line_change(f"{index}.py", "z" * 250) for index in range(20)), "mail"),
    ]


def test_a_noisy_incident_keeps_what_matters() -> None:
    result = shown(*noisy_incident(), room=ROOM)

    assert ROOM * 0.9 < len(result.text) <= ROOM
    assert '"new-host:81" NEW' in result.text
    assert '"first"' in result.text
    assert '"second"' in result.text
    assert all(f"error_signatures {name}" in result.text for name in SERVICES)
    assert "was over" not in result.text


def test_everything_that_is_left_out_is_named() -> None:
    result = shown(*noisy_incident(), room=ROOM)
    reported = [item.what for item in result.dropped]

    assert any(what.startswith("40 error groups that ended before the alert of web") for what in reported)
    assert any("unchanged connections" in what for what in reported)
    assert sum("active error groups of" in what for what in reported) == len(SERVICES)
    assert all(f"active error groups of {name}" in result.text for name in SERVICES)


def test_a_few_left_out_things_are_named_one_by_one() -> None:
    groups = [group(f"{word} " + "x" * 350) for word in ("first", "second", "third")]
    result = shown(errors("web", *groups), room=1200)

    assert '- left out for lack of room: 1 active error groups of web: ERROR "third xxx' in result.text


def test_the_order_in_which_things_go() -> None:
    before = graph(edge("web", "db:1"), window=BEFORE)
    items = [
        before,
        graph(edge("web", "db:1"), edge("web", "db:2")),
        deploys("a deploy"),
        errors("web", group("still there"), group("over", seen="09:57:00")),
    ]
    marks = {'"over"': 0, '"db:1"': 1, "still there": 2, "a deploy": 2, "db:2": 2}
    gone: dict[str, int] = {}
    for room in range(len(shown(*items).text), 300, -1):
        text = shown(*items, room=room).text.partition("- left out")[0]
        for mark in marks:
            if mark not in text:
                gone.setdefault(mark, room)

    assert gone['"over"'] > gone['"db:1"'] > max(gone["still there"], gone["a deploy"], gone["db:2"])


def test_an_answer_the_model_asked_for_is_kept_first_and_the_order_stays() -> None:
    planned = [errors("web", group("w" * 200)), errors("orders", group("o" * 200))]
    wish = errors("stock", group("s" * 200, seen="09:57:00"), by_model=True)
    whole = shown(*planned, wish)
    result = shown(*planned, wish, room=len(whole.text) - 1)

    assert [item.evidence_id for item in result.shown] == [planned[0].evidence_id, wish.evidence_id]
    assert [item.evidence_id for item in result.dropped] == [planned[1].evidence_id]


def test_a_wish_that_does_not_fit_is_reported() -> None:
    wish = diff(one_line_change("a.py", "\n+".join(["z" * 300] * 7)), by_model=True)
    result = shown(errors("web", group()), wish, room=1000)

    assert "1 hunks of the change abcdef000000 of web" in result.text
    assert wish.evidence_id not in result.shown_ids
    assert [item.evidence_id for item in result.dropped] == [wish.evidence_id]


def test_only_what_is_shown_can_be_cited() -> None:
    items = [graph(edge("web", "db:1")), errors("orders", group("x" * 400, upstream="cache:1"))]
    result = shown(*items, room=500)

    assert result.shown_ids == {items[0].evidence_id}
    assert not any("orders" in item.services for item in result.shown)


@pytest.mark.parametrize("room", [54, 60, 100, 200, 400, 700, 2_000, ROOM])
def test_the_text_never_exceeds_the_budget(room: int) -> None:
    failures = [
        ToolFailure(request=tool_request(service=name, **NOW), code=code)
        for name in SERVICES
        for code in ToolFailureCode
    ]
    result = shown(*noisy_incident(), *failures, room=room)

    assert len(result.text) <= room
    assert result.text.endswith("\nEND EVIDENCE")


def test_missing_answers_are_named_but_cannot_be_cited() -> None:
    failure = ToolFailure(request=tool_request(service="db", **NOW), code=ToolFailureCode.TIMED_OUT)
    silent = errors("mail").model_copy(
        update={"status": "unavailable", "text": '{"status": "unavailable", "reason": "no_such_series"}'}
    )
    result = shown(failure, silent)

    assert "- no answer, timed_out: error_rate db 09:55:00-10:03:00" in result.text
    assert "- no data, no_such_series: error_signatures mail" in result.text
    assert result.shown == ()


def test_a_repeated_answer_is_shown_once() -> None:
    assert len(shown(errors("web"), errors("web")).shown) == 1


def test_no_room_for_the_frame_is_an_error() -> None:
    with pytest.raises(ValueError, match="no room"):
        shown(room=10)


def test_a_connection_that_was_left_out_cannot_be_cited() -> None:
    before = graph(edge("web", "db:1"), window=BEFORE)
    now = graph(edge("web", "db:1"), edge("web", "db:2"))
    result = shown(before, now, room=len(shown(before, now).text) - 1)
    connections = {connection.address for item in result.shown for connection in item.connections}

    assert connections == {"db:2"}


def test_no_room_in_between_is_exceeded_when_notes_change_their_form() -> None:
    items = [errors(name, *(group(f"{index} {name}") for index in range(5))) for name in SERVICES[:3]]
    whole = len(shown(*items).text)

    assert all(len(shown(*items, room=room).text) <= room for room in range(54, whole))
