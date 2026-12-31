from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

from shop_control import compose
from shop_control.constants import (
    MANAGED_ADDRESSES,
    REDIS_URL,
    RESTORABLE_SETTINGS,
    TOKEN_VARIABLE,
    Service,
)
from shop_control.deploy_log import DeployRecord
from shop_control.errors import RefusedError, ShopError
from shop_control.shop import Shop
from tests.unit.fakes import DEFAULT_REDIS, STARTED, FakeDocker

AT = datetime(2026, 12, 25, 16, 0, tzinfo=UTC)
ROOT = Path(__file__).resolve().parents[5]


def _image(sha: str) -> str:
    return f"shoplite-payments:{sha[:12]}"


def test_rollback_runs_the_image_that_exists_and_records_it(
    shop: Shop, docker: FakeDocker, commits: tuple[str, str]
) -> None:
    old, bad = commits
    docker.images.add(_image(old))
    shop.log.tag_deploy(
        DeployRecord(service=Service.PAYMENTS, sha=bad, previous_sha=old, deployed_at=AT, image=_image(bad))
    )
    record = shop.rollback(Service.PAYMENTS, old)
    assert (record.sha, record.previous_sha, record.image) == (old, bad, _image(old))
    assert shop.control.runtime_env.values()["SHOPLITE_PAYMENTS_IMAGE"] == _image(old)
    state = shop.state(Service.PAYMENTS)
    assert state is not None
    assert (state.commit, state.deployed_commit, state.image) == (old, old, _image(old))
    assert state.image_id == "sha256:payments"
    assert not [call for call in docker.calls if call[0] == "build"]
    (up,) = docker.ups()
    assert up[-1] == "payments"


def test_a_missing_image_is_refused_and_nothing_changes(
    shop: Shop, docker: FakeDocker, commits: tuple[str, str]
) -> None:
    with pytest.raises(RefusedError, match="no image"):
        shop.rollback(Service.PAYMENTS, commits[0])
    assert shop.control.runtime_env.values() == {}
    assert not [call for call in docker.calls if call[0] == "build" or "up" in call]


@pytest.mark.parametrize("commit", ["f" * 40, "main", "HEAD~1", "", "--all"])
def test_anything_but_a_known_commit_id_is_refused(shop: Shop, docker: FakeDocker, commit: str) -> None:
    docker.images.add(f"shoplite-payments:{commit[:12]}")
    with pytest.raises(RefusedError, match="unknown"):
        shop.rollback(Service.PAYMENTS, commit)
    assert not docker.ups()


def test_a_changed_setting_is_seen_and_restored(shop: Shop, docker: FakeDocker) -> None:
    key = "SHOPLITE_ORDERS_REDIS_URL"
    shop.control.runtime_env.set(key, "redis://wrong:1/0")
    shop.compose.recreate(Service.ORDERS, changing={REDIS_URL})
    state = shop.state(Service.ORDERS)
    assert state is not None
    assert state.changed_settings == {REDIS_URL}
    assert shop.known_good(Service.ORDERS, REDIS_URL) == DEFAULT_REDIS
    shop.restore_setting(Service.ORDERS, REDIS_URL)
    state = shop.state(Service.ORDERS)
    assert state is not None
    assert not state.changed_settings
    assert key not in shop.control.runtime_env.values()


@pytest.mark.parametrize(
    ("service", "setting"), [(Service.PAYMENTS, REDIS_URL), (Service.ORDERS, "DATABASE_URL")]
)
def test_only_settings_of_the_allow_list_are_restored(
    shop: Shop, docker: FakeDocker, service: Service, setting: str
) -> None:
    for call in (shop.restore_setting, shop.known_good):
        with pytest.raises(RefusedError):
            call(service, setting)
    assert not docker.ups()


def test_a_recreate_that_never_started_leaves_the_settings_file_as_it_was(
    shop: Shop, docker: FakeDocker
) -> None:
    shop.control.runtime_env.set("SHOPLITE_ORDERS_REDIS_URL", "redis://wrong:1/0")
    docker.live["orders"]["environment"] = {"REDIS_URL": DEFAULT_REDIS, "SHOPLITE_RELEASE_SHA": "other"}
    before = shop.control.runtime_env.values()
    with pytest.raises(RefusedError, match="SHOPLITE_RELEASE_SHA"):
        shop.restore_setting(Service.ORDERS, REDIS_URL)
    assert shop.control.runtime_env.values() == before
    assert not docker.ups()


def test_restart_replaces_an_unchanged_container(shop: Shop, docker: FakeDocker) -> None:
    shop.restart(Service.PAYMENTS)
    (up,) = docker.ups()
    assert "--force-recreate" in up
    assert up[-1] == "payments"


def test_toxiproxy_is_replaced_only_when_its_token_changed(shop: Shop, docker: FakeDocker) -> None:
    shop.compose.apply_proxy_token()
    assert not docker.ups()
    shop.control.ensure_proxy_token()
    shop.compose.apply_proxy_token()
    shop.compose.apply_proxy_token()
    (up,) = docker.ups()
    assert up[-1] == "toxiproxy"
    assert "--no-deps" in up
    token = shop.control.proxy_token()
    assert token
    assert token not in " ".join(up)


def test_state_reports_the_container_not_the_settings_file(shop: Shop, docker: FakeDocker) -> None:
    shop.control.runtime_env.set("SHOPLITE_PAYMENTS_RELEASE_SHA", "a" * 40)
    docker.is_running = False
    state = shop.state(Service.PAYMENTS)
    assert state is not None
    assert state.commit == "baseline"
    assert not state.is_running
    assert state.started_at == datetime.fromisoformat(STARTED)


def test_a_recreate_waits_until_the_container_is_healthy(shop: Shop, docker: FakeDocker) -> None:
    shop.restart(Service.PAYMENTS)
    (up,) = docker.ups()
    assert up[up.index("--wait") : up.index("--wait") + 3] == ["--wait", "--wait-timeout", "90"]


def test_toxiproxy_is_not_replaced_from_a_linked_worktree(
    shop: Shop, docker: FakeDocker, tmp_path: Path
) -> None:
    (tmp_path / ".git").write_text("gitdir: elsewhere\n", encoding="utf-8")
    shop.compose.apply_proxy_token()
    shop.control.ensure_proxy_token()
    with pytest.raises(ShopError, match="main checkout"):
        shop.compose.apply_proxy_token()
    assert not docker.ups()


@pytest.mark.parametrize(("shell", "sent"), [(" abc \n", "abc"), ("  ", None), ("", None)])
def test_compose_gets_the_token_our_clients_send(
    shop: Shop, docker: FakeDocker, monkeypatch: pytest.MonkeyPatch, shell: str, sent: str | None
) -> None:
    monkeypatch.setenv(TOKEN_VARIABLE, shell)
    assert compose._child_env().get(TOKEN_VARIABLE) == sent
    assert shop.control.proxy_token() == sent


def _compose_file() -> dict[str, dict[str, dict[str, object]]]:
    text = (ROOT / "infra/compose.yaml").read_text(encoding="utf-8")
    document: dict[str, dict[str, dict[str, object]]] = yaml.safe_load(text)
    return document


def test_the_allow_lists_match_the_compose_file() -> None:
    services = _compose_file()["services"]
    managed, restorable = set(), {}
    for service in Service:
        environment = services[service]["environment"]
        assert isinstance(environment, dict)
        managed |= {
            value.partition("://")[2].partition("/")[0]
            for value in map(str, environment.values())
            if "-upstream:" in value
        }
        settings = {
            key
            for key, value in environment.items()
            if f"${{SHOPLITE_{service.upper()}_{key}:-" in str(value)
        }
        if settings - {"SHOPLITE_RELEASE_SHA"}:
            restorable[service] = settings - {"SHOPLITE_RELEASE_SHA"}
    assert managed == MANAGED_ADDRESSES
    assert restorable == RESTORABLE_SETTINGS


def test_toxiproxy_reads_the_token_that_the_clients_send() -> None:
    environment = _compose_file()["services"]["toxiproxy"]["environment"]
    assert isinstance(environment, dict)
    assert environment[TOKEN_VARIABLE] == f"${{{TOKEN_VARIABLE}:-}}"
