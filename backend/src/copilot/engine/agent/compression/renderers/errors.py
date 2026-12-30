"""Error groups, with what is known about the time before the alert."""

import re
from collections.abc import Hashable
from typing import Final

from copilot.engine.agent.compression.answers import ErrorGroup, ErrorsView
from copilot.engine.agent.compression.blocks import Answer, Block, Facts, Rank, Unit
from copilot.engine.agent.compression.compare import Pair
from copilot.engine.agent.compression.scene import Scene, is_active
from copilot.engine.agent.compression.text import clock, code_word, label, name, quoted
from copilot.engine.agent.compression.titles import title, title_of_earlier

# A flood of different messages in one service must not push out what other services say.
_CORE_GROUPS: Final = 3
_COMPARED_CHARS: Final = 300
_VALUE_RE = re.compile(r"[0-9a-fA-F]*[0-9][0-9a-fA-F]*")


def error_signatures(pair: Pair[ErrorsView], scene: Scene) -> Block:
    """One line per group, those of the earlier window last."""
    now, before = pair.now, pair.before
    head = f"{title(now, scene.start)}: {_amount(now.view)}"
    units = [
        _unit(group, now, scene, index, _history(group, before))
        for index, group in enumerate(now.view.groups)
    ]
    if before is not None:
        head += f"; {title_of_earlier(before, scene.start)}: {_amount(before.view)}"
        known = {_cause(group) for group in now.view.groups}
        over = [group for group in before.view.groups if _cause(group) not in known]
        units += [_unit(group, before, scene, index, "only before") for index, group in enumerate(over)]
    return Block(
        title=head,
        ids=(now.id,) if before is None else (now.id, before.id),
        about=Facts.of(now.service),
        units=tuple(units) or (Unit(text="", rank=Rank.STRONG, kind="error groups"),),
        asked_by_model=any(answer.item.request.asked_by_model for answer in (now, before) if answer),
    )


def _amount(view: ErrorsView) -> str:
    listed = len(view.groups)
    missing = view.omitted_groups or view.omitted_groups_at_least
    if missing:
        at_least = "at least " if view.omitted_groups_at_least else ""
        return f"{listed} error groups and {at_least}{missing} more not listed"
    if not listed:
        return f"none in {sum(view.lines_by_level.values())} log lines"
    return f"{listed} error groups" + (", list incomplete" if view.truncated else "")


def _unit(group: ErrorGroup, answer: Answer[ErrorsView], scene: Scene, index: int, history: str) -> Unit:
    service = answer.service or ""
    active = is_active(group, scene.start)
    address = scene.full_address(service, group.upstream) if group.upstream else None
    rank = (Rank.CORE if index < _CORE_GROUPS else Rank.USEFUL) if active else Rank.ENDED
    state = "active error groups" if active else "error groups that ended before the alert"
    return Unit(
        text=_line(group, scene, address, history),
        rank=rank,
        kind=f"{state} of {name(service)}",
        facts={answer.id: Facts.of(service, calls=address)},
        label=f"{code_word(group.level)} {label(group.exception or group.example)}" if active else None,
    )


def _line(group: ErrorGroup, scene: Scene, address: str | None, history: str) -> str:
    seen = f"{clock(group.first_seen, scene.start)}-{clock(group.last_seen, scene.start)}"
    words = [code_word(group.level), f"x{group.occurrences}", seen]
    if not is_active(group, scene.start):
        words.append("ENDED BEFORE ALERT")
    if history:
        words.append(history)
    if group.exception and not group.example.startswith(group.exception):
        words.append(quoted(group.exception))
    words.append(quoted(group.example))
    if address:
        words.append(f"upstream {quoted(address)}")
    if group.http_status is not None:
        words.append(f"status {group.http_status}")
    if group.app_frames:
        words.append(f"at {' < '.join(quoted(frame) for frame in group.app_frames)}")
    return f" {' '.join(words)}"


def _history(group: ErrorGroup, before: Answer[ErrorsView] | None) -> str:
    """Whether the group is older than the window, unless the title says it or the earlier list has gaps."""
    if before is None or not before.view.groups:
        return ""
    if any(_cause(group) == _cause(old) for old in before.view.groups):
        return "also before"
    view = before.view
    is_partial = view.truncated or view.omitted_groups or view.omitted_groups_at_least
    return "" if is_partial else "new"


def _cause(group: ErrorGroup) -> Hashable:
    """The same for one cause in two windows. The example can hold another value each time."""
    place = group.app_frames[0] if group.app_frames else _VALUE_RE.sub("#", group.example[:_COMPARED_CHARS])
    return group.level, group.exception, group.upstream, group.http_status, place
