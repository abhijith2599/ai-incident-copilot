"""Which actions a diagnosis leads to."""

from collections.abc import Sequence
from datetime import timedelta
from typing import Any

import pytest

from copilot.engine.actions import KnownDeploy, Option, ShopCatalogue, build_options
from copilot.engine.actions.catalogue import MANAGED_ADDRESSES, SETTINGS
from copilot.engine.agent.contracts import Evidence, Hypothesis, RunReport, RunStatus
from tests.unit.engine.agent.compression.samples import ALERT, BEFORE, NOW, diff, edge, graph
from tests.unit.engine.agent.parts import hypothesis as raw_hypothesis
from tests.unit.engine.agent.run_store_contract import report as empty_report

BASE, ONE, TWO, THREE = (char * 40 for char in "0123")
BLAMED = "abcdef000000" + "a" * 28  # its first 12 characters are what `diff` names
STARTS = ALERT.starts_at


def deploy(commit: str, previous: str | None, minutes: float = -5, service: str = "payments") -> KnownDeploy:
    at = STARTS + timedelta(minutes=minutes)
    return KnownDeploy(service=service, commit=commit, previous_commit=previous, deployed_at=at)


def catalogue(*deploys: KnownDeploy) -> ShopCatalogue:
    return ShopCatalogue(deploys=deploys, settings=SETTINGS, addresses=MANAGED_ADDRESSES)


def shop(*more: KnownDeploy) -> ShopCatalogue:
    first = [deploy(BASE, None, -60 * 24, name) for name in ("gateway", "orders", "payments", "inventory")]
    return catalogue(*sorted([*first, *more], key=lambda item: item.deployed_at))


def hypothesis(component: str, category: str = "code_change", *ids: str, **changes: Any) -> Hypothesis:
    cited = ids or ("ev_0000000000000000",)
    return Hypothesis.model_validate(raw_hypothesis(component, *cited, category=category, **changes))


def report(*hypotheses: Hypothesis) -> RunReport:
    status = RunStatus.DIAGNOSED if hypotheses else RunStatus.NOT_ENOUGH_EVIDENCE
    return empty_report().model_copy(update={"status": status, "alert": ALERT, "hypotheses": hypotheses})


def options(first: Hypothesis, shop_: ShopCatalogue, results: Sequence[Evidence] = ()) -> tuple[Option, ...]:
    return build_options(report(first), results, shop_)


def kinds(found: Sequence[Option]) -> list[str]:
    return [f"{item.action.type.value}{'*' if item.recommended else ''}" for item in found]


def test_a_deploy_before_the_alert_can_be_rolled_back() -> None:
    found = options(hypothesis("payments"), shop(deploy(ONE, BASE)))

    assert kinds(found) == ["rollback_service*", "restart_service", "no_action"]
    action = found[0].action
    assert (action.service, action.from_commit, action.to_commit) == ("payments", ONE, BASE)
    assert found[0].later_releases == ()


def test_after_a_newer_harmless_release_it_goes_to_the_version_before_the_blamed_one() -> None:
    cited = diff("", service="payments")
    history = shop(deploy(BLAMED, BASE, -5), deploy(TWO, BLAMED, 1))

    found = options(hypothesis("payments", "code_change", cited.evidence_id), history, [cited])

    assert kinds(found) == ["rollback_service*", "restart_service", "no_action"]
    assert (found[0].action.from_commit, found[0].action.to_commit) == (TWO, BASE)
    assert [item.commit for item in found[0].later_releases] == [TWO]


def test_of_several_deploys_the_cited_one_is_recommended() -> None:
    cited = diff("", service="payments")
    history = shop(deploy(ONE, BASE, -30), deploy(BLAMED, ONE, -20), deploy(THREE, BLAMED, -10))

    found = options(hypothesis("payments", "code_change", cited.evidence_id), history, [cited])

    assert kinds(found)[0] == "rollback_service*"
    assert found[0].action.to_commit == ONE
    assert [item.commit for item in found[0].later_releases] == [THREE]
    assert kinds(found).count("rollback_service") == 2


def test_of_several_deploys_without_a_cited_one_none_is_recommended() -> None:
    found = options(hypothesis("payments"), shop(deploy(ONE, BASE, -30), deploy(TWO, ONE, -10)))

    assert kinds(found) == ["rollback_service", "rollback_service", "restart_service", "no_action"]
    assert [item.action.to_commit for item in found[:2]] == [ONE, BASE]


def test_a_version_that_contains_the_cited_change_is_not_recommended() -> None:
    cited = diff("", service="payments")
    history = shop(deploy(BLAMED, BASE, -90), deploy(TWO, BLAMED, -5))

    found = options(hypothesis("payments", "code_change", cited.evidence_id), history, [cited])

    assert kinds(found) == ["rollback_service", "restart_service", "no_action"]
    assert found[0].action.to_commit == BLAMED


@pytest.mark.parametrize("is_cited", [True, False])
def test_a_rollback_is_not_recommended_to_be_undone(is_cited: bool) -> None:
    cited = diff("", service="payments")
    history = shop(deploy(BLAMED, BASE, -30), deploy(BASE, BLAMED, -20))
    first = hypothesis("payments", "code_change", *([cited.evidence_id] if is_cited else []))

    found = options(first, history, [cited])

    assert kinds(found) == ["rollback_service", "restart_service", "no_action"]


def test_a_bad_release_after_a_rollback_can_be_rolled_back() -> None:
    history = shop(deploy(ONE, BASE, -40), deploy(BASE, ONE, -30), deploy(TWO, BASE, -10))

    found = options(hypothesis("payments"), history)

    assert kinds(found) == ["rollback_service*", "rollback_service", "restart_service", "no_action"]
    assert found[0].action.to_commit == BASE


def test_a_prefix_of_two_commits_names_none() -> None:
    cited = diff("", service="payments")
    twin = "abcdef000000" + "b" * 28
    history = shop(deploy(twin, BASE, -90), deploy(ONE, twin, -30), deploy(BLAMED, ONE, -10))

    found = options(hypothesis("payments", "code_change", cited.evidence_id), history, [cited])

    assert kinds(found).count("rollback_service") == 2
    assert not any(item.recommended for item in found)


def test_a_cited_diff_of_another_service_counts_for_nothing() -> None:
    cited = diff("", service="orders")
    history = shop(deploy(BLAMED, BASE, -30), deploy(TWO, BLAMED, -10))

    found = options(hypothesis("payments", "code_change", cited.evidence_id), history, [cited])

    assert not any(item.recommended for item in found)


def test_old_later_and_undone_deploys_are_not_offered() -> None:
    old = shop(deploy(ONE, BASE, -61))
    late = shop(deploy(ONE, BASE, 1))
    undone = shop(deploy(ONE, BASE, -30), deploy(BASE, ONE, -20))

    assert kinds(options(hypothesis("payments"), old)) == ["restart_service", "no_action"]
    assert kinds(options(hypothesis("payments"), late)) == ["restart_service", "no_action"]
    found = options(hypothesis("payments"), undone)
    assert [item.action.to_commit for item in found if item.action.to_commit] == [ONE]


def test_two_deploys_of_the_same_earlier_version_are_one_action() -> None:
    history = shop(deploy(ONE, BASE, -30), deploy(TWO, BASE, -10))

    assert kinds(options(hypothesis("payments"), history)) == [
        "rollback_service*",
        "restart_service",
        "no_action",
    ]


def moved(old: str, new: str, caller: str = "inventory") -> list[Evidence]:
    return [graph(edge(caller, old), window=BEFORE), graph(edge(caller, new), window=NOW)]


def test_a_changed_address_offers_to_restore_the_setting() -> None:
    results = moved("redis-upstream:16379", "redis-upstream:16380")
    for category in ("configuration", "network", "failing_dependency"):
        first = hypothesis("inventory", category, target="redis-upstream:16380")

        found = options(first, shop(), results)

        assert kinds(found) == ["restore_setting*", "restart_service", "no_action"], category
        assert found[0].action.setting == "REDIS_URL"
        assert found[0].restored_value == "redis://redis-upstream:16379/0"


def test_an_address_that_is_only_gone_is_no_reason_to_restore() -> None:
    results = [graph(edge("inventory", "redis-upstream:16379"), window=BEFORE), graph(window=NOW)]

    found = options(hypothesis("inventory", "network"), shop(), results)

    assert kinds(found) == ["restart_service", "no_action"]


def test_a_new_address_that_replaces_another_one_is_no_reason_to_restore() -> None:
    results = moved("users-db:5432", "users-db:5433")

    found = options(hypothesis("inventory", "network"), shop(), results)

    assert kinds(found) == ["restart_service", "no_action"]


def test_the_same_address_with_a_wrong_database_is_restored_by_its_category() -> None:
    results = moved("redis-upstream:16379", "redis-upstream:16379")

    found = options(hypothesis("inventory", "configuration"), shop(), results)

    assert kinds(found) == ["restore_setting*", "restart_service", "no_action"]


def test_configuration_of_a_service_without_a_setting_offers_nothing_to_restore() -> None:
    found = options(hypothesis("payments", "configuration"), shop())

    assert kinds(found) == ["restart_service", "no_action"]


def test_a_managed_address_can_be_reset() -> None:
    for category in ("network", "failing_dependency"):
        first = hypothesis("payments", category, target="inventory-upstream:18204")

        found = options(first, shop())

        assert kinds(found) == ["reset_connection*", "restart_service", "no_action"]
        assert found[0].action.address == "inventory-upstream:18204"


def test_two_fixes_that_fit_recommend_neither() -> None:
    results = moved("redis-upstream:16379", "redis-upstream:16380")
    history = shop(deploy(ONE, BASE, service="inventory"))

    found = options(hypothesis("inventory", "code_change"), history, results)

    assert kinds(found) == ["rollback_service", "restore_setting", "restart_service", "no_action"]


def test_a_database_cannot_be_restarted_or_rolled_back() -> None:
    for name in ("shoplite-redis", "shoplite-postgres"):
        found = options(hypothesis(name, "failing_dependency"), shop())

        assert kinds(found) == ["no_action"]


def test_an_unknown_category_recommends_nothing() -> None:
    results = moved("redis-upstream:16379", "redis-upstream:16380")
    first = hypothesis("inventory", "unknown", target="redis-upstream:16379")

    found = options(first, shop(deploy(ONE, BASE, service="inventory")), results)

    assert kinds(found) == [
        "rollback_service",
        "restore_setting",
        "reset_connection",
        "restart_service",
        "no_action",
    ]


def test_only_the_first_hypothesis_counts() -> None:
    second = hypothesis("payments", "network", target="inventory-upstream:18204", independent_of_first=True)
    both = report(hypothesis("orders", "memory"), second)

    assert kinds(build_options(both, (), shop())) == ["restart_service", "no_action"]


def test_without_a_hypothesis_there_is_only_no_action() -> None:
    assert kinds(build_options(report(), (), shop())) == ["no_action"]


def test_hostile_text_cannot_put_a_value_into_an_option() -> None:
    hostile = "; rm -rf / #"
    deployed = shop(deploy(ONE, BASE))
    results = [diff(hostile, service="payments"), *moved(hostile, hostile, caller="payments")]
    firsts = [
        hypothesis(hostile, "code_change", target=hostile),
        hypothesis("payments", "configuration", target=hostile, claim=f"restore {hostile} {TWO}"),
    ]

    for first in firsts:
        for item in build_options(report(first), results, deployed):
            assert hostile not in item.model_dump_json()
            assert item.action.to_commit in (None, BASE)


def test_the_same_input_gives_the_same_options() -> None:
    history = shop(deploy(ONE, BASE, -30), deploy(TWO, ONE, -10))
    first = hypothesis("payments")

    assert options(first, history) == options(first, history)
