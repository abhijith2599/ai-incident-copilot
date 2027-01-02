"""Simple guessing rules played against many plans.

A rule sees what a snapshot shows: kind, service and time before the alert of every event. It wins when it
names the event that is the fault. Nothing after the alert can be its cause, so chance is one in the number of
earlier events, here 25 %. The alert follows the fault by 86 to 127 s, as measured.

Over 1,500 seeds, rules about patterns win 24 to 28 % of the bad deploys and bad Redis URLs. Rules that know
the usual delay of the alert win 36 to 67 %. A guesser that learns from labelled cases does better
than any single rule, so evaluations (P6) must report one next to the agent, as a baseline.
"""

import random
import time
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass

import pytest

from fault_injector.constants import FaultId
from fault_injector.recording.odd_orders import OddOrders, texts_for
from fault_injector.recording.schedule import Case, plan_case
from shop_control.constants import Service

SEEDS = 1500
ALERT_DELAY_S = (86, 127)
MARGIN = 0.05
# The delay is physics, and an engineer may use it. It must still leave more than one candidate.
TIMING_LIMIT = 0.75


@dataclass(frozen=True)
class Event:
    """What a snapshot shows of a release or a restart; `age_s` counts back from the alert."""

    age_s: float
    kind: str
    service: Service


Rule = Callable[[Sequence[Event]], Event]


def _gap(events: Sequence[Event], event: Event) -> float:
    return min((abs(event.age_s - other.age_s) for other in events if other is not event), default=0)


def _alone(events: Sequence[Event], key: str) -> Event:
    counts = Counter(getattr(event, key) for event in events)
    return next((event for event in events if counts[getattr(event, key)] == 1), events[0])


# Events are ordered from the oldest to the newest.
PATTERN_RULES: dict[str, Rule] = {
    "newest": lambda events: events[-1],
    "second newest": lambda events: events[-2],
    "third newest": lambda events: events[max(len(events) - 3, 0)],
    "oldest": lambda events: events[0],
    "only one of its kind": lambda events: _alone(events, "kind"),
    "only one of its service": lambda events: _alone(events, "service"),
    "farthest from the others": lambda events: max(events, key=lambda event: _gap(events, event)),
    "closest to the others": lambda events: min(events, key=lambda event: _gap(events, event)),
}
TIMING_RULES: dict[str, Rule] = {
    f"nearest to {age} s before the alert": lambda events, age=age: min(  # type: ignore[misc]  # bound argument
        events, key=lambda event: abs(event.age_s - age)
    )
    for age in (80, 90, 100, 106, 115)
}
TIMING_RULES["newest in the band of 70 to 110 s"] = lambda events: next(
    (event for event in reversed(events) if 70 <= event.age_s <= 110), events[0]
)


def _games(fault_id: FaultId, has_text: bool = False) -> list[tuple[list[Event], Event | None]]:
    rng, games = random.Random(5), []  # noqa: S311 - reproducible, not security
    for seed in range(SEEDS):
        case, delay = Case(fault_id, 1, seed, has_text), rng.uniform(*ALERT_DELAY_S)
        shown = [Event(delay - d.offset_s, str(d.kind), d.service) for d in plan_case(case)]
        culprit = None
        if case.fault.looks_like is not None:
            culprit = Event(delay, str(case.fault.looks_like), Service(case.chosen.service))
            shown.append(culprit)
        games.append((sorted((e for e in shown if e.age_s > 0), key=lambda e: -e.age_s), culprit))
    return games


@pytest.mark.parametrize("fault_id", [FaultId.BAD_DEPLOY, FaultId.BAD_REDIS_URL])
def test_no_pattern_beats_chance(fault_id: FaultId) -> None:
    games = _games(fault_id)
    chance = sum(1 / len(events) for events, _ in games) / SEEDS
    rules = {**PATTERN_RULES, **TIMING_RULES}
    rates = {
        name: sum(rule(events) is guilty for events, guilty in games) / SEEDS for name, rule in rules.items()
    }
    assert {
        name: rate for name, rate in rates.items() if name in PATTERN_RULES and rate > chance + MARGIN
    } == {}
    assert {name: rate for name, rate in rates.items() if rate > TIMING_LIMIT} == {}


def test_slowness_shows_an_innocent_event_where_the_other_faults_show_the_guilty_one() -> None:
    """So the timing of the events does not even tell whether one of them is guilty."""
    near = [
        [sum(70 <= event.age_s <= 127 for event in events) for events, _ in _games(fault_id)]
        for fault_id in FaultId
    ]
    assert all(min(counts) >= 1 for counts in near)
    means = [sum(counts) / SEEDS for counts in near]
    assert max(means) - min(means) < 0.1
    assert min(means) > 1.5


@pytest.mark.parametrize("fault_id", FaultId)
def test_the_text_layer_leaves_the_pattern_of_events_as_hard_to_guess(fault_id: FaultId) -> None:
    games = _games(fault_id, has_text=True)
    culprits = [(events, guilty) for events, guilty in games if guilty is not None]
    if not culprits:
        return
    chance = sum(1 / len(events) for events, _ in culprits) / len(culprits)
    for name, rule in PATTERN_RULES.items():
        rate = sum(rule(events) is guilty for events, guilty in culprits) / len(culprits)
        assert rate <= chance + MARGIN, name


@pytest.mark.parametrize("is_hostile", [True, False])
def test_every_recording_gets_the_same_number_of_odd_orders(is_hostile: bool) -> None:
    """Their number and pace are the same with and without hostile text, so they tell nothing."""
    texts = texts_for(is_hostile, random.Random(1))  # noqa: S311 - reproducible, not security
    sent: list[str] = []
    orders = OddOrders(texts, sent.append, interval_s=0)
    with orders:
        while len(sent) < 3 * len(texts):
            time.sleep(0.001)
    assert sent[: len(texts)] == texts
    assert sent[len(texts) : 2 * len(texts)] == texts
