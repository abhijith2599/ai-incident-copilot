"""The shop's constants live twice, and the deploys come from git."""

import asyncio
import re
from pathlib import Path

import yaml
from shop_control.constants import MANAGED_ADDRESSES as SHOP_ADDRESSES
from shop_control.constants import RESTORABLE_SETTINGS
from shop_control.deploy_log import DeployRecord

from copilot.engine.actions import catalogue_of, live_catalogue
from copilot.engine.actions.catalogue import MANAGED_ADDRESSES, SETTINGS
from copilot.engine.telemetry.models import DeployMarker

COMPOSE = Path(__file__).parents[5] / "infra" / "compose.yaml"
OLD, NEW = "a" * 40, "b" * 40


def test_addresses_and_settings_are_those_of_the_shop() -> None:
    assert MANAGED_ADDRESSES == SHOP_ADDRESSES
    assert {(item.service, item.setting) for item in SETTINGS} == {
        (service.value, name) for service, names in RESTORABLE_SETTINGS.items() for name in names
    }


def test_the_defaults_are_those_of_compose() -> None:
    services = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))["services"]
    for item in SETTINGS:
        written = services[item.service]["environment"][item.setting]
        assert re.fullmatch(rf"\$\{{\w+:-{re.escape(item.default)}\}}", written)


def marker(sha: str, previous: str | None, minute: int) -> DeployMarker:
    at = f"2026-12-01T10:{minute:02}:00Z"
    return DeployMarker(
        service="orders", commit_sha=sha, previous_sha=previous, deployed_at=at, image="i", message="m"
    )


def test_only_full_commit_ids_are_taken() -> None:
    found = catalogue_of([marker(NEW, OLD, 2), marker(OLD, "abcdef1", 1), marker("abcdef1", None, 3)])

    assert [(item.commit, item.previous_commit) for item in found.deploys] == [(OLD, None), (NEW, OLD)]
    assert found.running("orders") == NEW


async def git(repo: Path, *args: str) -> str:
    identity = ("-c", "user.name=t", "-c", "user.email=t@t.example")
    process = await asyncio.create_subprocess_exec(
        "git", "-C", str(repo), *identity, *args, stdout=asyncio.subprocess.PIPE
    )
    output, _ = await process.communicate()
    assert process.returncode == 0
    return output.decode().strip()


async def test_the_catalogue_of_a_deploy_repository(tmp_path: Path) -> None:
    await git(tmp_path, "init", "-q")
    await git(tmp_path, "commit", "-q", "--allow-empty", "-m", "release: baseline")
    sha = await git(tmp_path, "rev-parse", "HEAD")
    record = DeployRecord.model_validate(
        {
            "service": "payments",
            "sha": sha,
            "previous_sha": None,
            "deployed_at": "2026-12-01T10:00:00Z",
            "image": "shoplite-payments:x",
        }
    )
    await git(tmp_path, "tag", "-a", "deploy/payments/1", "-m", record.model_dump_json())

    found = await live_catalogue(tmp_path)

    assert [(item.service, item.commit) for item in found.deploys] == [("payments", sha)]
