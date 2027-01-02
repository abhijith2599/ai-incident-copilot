"""`build_options`: what could fix the first hypothesis of a report.

The hypothesis and the evidence only choose among things of the `ShopCatalogue`; no value is copied from them.
"""

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import Final
from urllib.parse import urlsplit

from copilot.engine.actions.action import Action, ActionType, Option, Release
from copilot.engine.actions.options import KnownDeploy, KnownSetting, ShopCatalogue
from copilot.engine.agent.call_plan import DEPLOYS
from copilot.engine.agent.compression.compare import EdgeState
from copilot.engine.agent.contracts import Category, Evidence, Hypothesis, RunReport, ToolFailure
from copilot.engine.agent.overview import Overview, caller_of
from copilot.engine.mcp_server.contracts import ToolName
from copilot.engine.telemetry.service_names import APP_SERVICES

_ROLLBACK_FIXES: Final = frozenset({Category.CODE_CHANGE, Category.CONNECTION_POOL})
_RESET_FIXES: Final = frozenset({Category.NETWORK, Category.FAILING_DEPENDENCY})

type Results = Sequence[Evidence | ToolFailure]


@dataclass(frozen=True, slots=True)
class _Candidate:
    option: Option
    fits: bool  # whether its kind of action is a fix for what the hypothesis says


def build_options(report: RunReport, results: Results, catalogue: ShopCatalogue) -> tuple[Option, ...]:
    """See `OptionBuilder`. Recommended is the only candidate that fits, if there is exactly one."""
    first = report.hypotheses[0] if report.hypotheses else None
    candidates = tuple(_candidates(first, report, results, catalogue)) if first else ()
    fitting = [item for item in candidates if item.fits]
    best = fitting[0].option if len(fitting) == 1 else None
    offered = [item.option.model_copy(update={"recommended": item.option is best}) for item in candidates]
    offered.sort(key=lambda option: not option.recommended)
    return (*offered, Option(action=Action(type=ActionType.NO_ACTION)))


def _candidates(
    first: Hypothesis, report: RunReport, results: Results, catalogue: ShopCatalogue
) -> Iterator[_Candidate]:
    component, category = first.component, first.category
    running = catalogue.running(component) if component in APP_SERVICES else None
    if running is not None:
        yield from _rollbacks(first, report, results, catalogue)
        yield from _restores(first, report, results, catalogue)
    if first.target in catalogue.addresses:
        action = Action(type=ActionType.RESET_CONNECTION, address=first.target)
        yield _Candidate(Option(action=action), category in _RESET_FIXES)
    if running is not None:
        action = Action(type=ActionType.RESTART_SERVICE, service=component, from_commit=running)
        yield _Candidate(Option(action=action), fits=False)


def _rollbacks(
    first: Hypothesis, report: RunReport, results: Results, catalogue: ShopCatalogue
) -> Iterator[_Candidate]:
    """One per earlier version that a deploy shortly before the alert replaced, the newest deploy first."""
    service, running = first.component, catalogue.running(first.component)
    history = [deploy for deploy in catalogue.deploys if deploy.service == service]
    cites_a_diff, cited = _cited_commits(first, results, history)
    began = report.alert.starts_at
    earliest = began + timedelta(minutes=DEPLOYS.start)
    # By the version they go back to: two deploys that replaced the same one are one action.
    blamed: dict[str, int] = {}
    returns = {i for i, item in enumerate(history) if item.commit in {old.commit for old in history[:i]}}
    for index, deploy in reversed(tuple(enumerate(history))):
        target = deploy.previous_commit
        if target is None or target == running or not earliest <= deploy.deployed_at <= began:
            continue
        known = blamed.get(target)
        if known is None or (history[known].commit not in cited and index not in returns):
            blamed[target] = index
    preferred = {target for target, index in blamed.items() if history[index].commit in cited}
    for target, index in sorted(blamed.items(), key=lambda item: -item[1]):
        action = Action(
            type=ActionType.ROLLBACK_SERVICE, service=service, from_commit=running, to_commit=target
        )
        later = tuple(
            Release(commit=item.commit, deployed_at=item.deployed_at) for item in history[index + 1 :]
        )
        # To undo a return to an old version would bring back what was left then. And when the diff that is
        # blamed belongs to no deploy of this list, the version to go back to may contain it.
        is_sound = target in preferred if cites_a_diff else index not in returns
        fits = first.category in _ROLLBACK_FIXES and is_sound
        yield _Candidate(Option(action=action, later_releases=later), fits)


def _cited_commits(
    first: Hypothesis, results: Results, history: Sequence[KnownDeploy]
) -> tuple[bool, set[str]]:
    """Whether the hypothesis cites a diff of its component, and the deployed commits of such diffs.

    The tools name a commit by a prefix, which may fit none or several.
    """
    cites_a_diff, found = False, set()
    for item in results:
        if not isinstance(item, Evidence) or item.evidence_id not in first.evidence_ids:
            continue
        if item.request.tool is not ToolName.DIFF or item.request.arguments["service"] != first.component:
            continue
        cites_a_diff = True
        prefix = item.request.arguments["commit"]
        full = {deploy.commit for deploy in history if deploy.commit.startswith(prefix)}
        if len(full) == 1:
            found |= full
    return cites_a_diff, found


def _restores(
    first: Hypothesis, report: RunReport, results: Results, catalogue: ShopCatalogue
) -> Iterator[_Candidate]:
    running = catalogue.running(first.component)
    for setting in catalogue.settings:
        if setting.service != first.component:
            continue
        has_moved = _has_new_address(setting, report, results)
        if first.category is not Category.CONFIGURATION and not has_moved:
            continue
        action = Action(
            type=ActionType.RESTORE_SETTING,
            service=setting.service,
            from_commit=running,
            setting=setting.setting,
        )
        yield _Candidate(
            Option(action=action, restored_value=setting.default), fits=first.category is not Category.UNKNOWN
        )


def _has_new_address(setting: KnownSetting, report: RunReport, results: Results) -> bool:
    """Whether the service stopped calling the address of the default and calls a new one instead."""
    edges = [edge for edge in Overview.of(report.alert, results).edges if caller_of(edge) == setting.service]
    default = urlsplit(setting.default).netloc
    is_gone = any(
        edge.state is EdgeState.GONE and edge.before and edge.before.target == default for edge in edges
    )
    return is_gone and any(edge.state is EdgeState.NEW for edge in edges)
