"""The command that makes the token of the webhook."""

from pathlib import Path

import pytest
import yaml

from copilot.core.config import get_settings
from copilot.core.paths import WEBHOOK_TOKEN_DIR
from copilot.features.alerts.constants import MIN_TOKEN_CHARS
from scripts.check_infra_configs import REPO_ROOT
from scripts.create_webhook_token import main


def test_a_token_is_made_once_and_replaced_on_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    file = tmp_path / "webhook" / "token"
    monkeypatch.setenv("WEBHOOK_TOKEN_FILE", str(file))
    get_settings.cache_clear()

    assert main([]) == 0
    first = file.read_text(encoding="utf-8").strip()
    assert main([]) == 0
    assert file.read_text(encoding="utf-8").strip() == first
    assert main(["--replace"]) == 0
    second = file.read_text(encoding="utf-8").strip()

    assert second != first
    assert min(len(first), len(second)) >= MIN_TOKEN_CHARS
    shown = capsys.readouterr()
    assert not {first, second} & set((shown.out + shown.err).split())


def test_alertmanager_and_the_api_read_the_same_file() -> None:
    infra = REPO_ROOT / "infra"
    services = yaml.safe_load((infra / "compose.yaml").read_text(encoding="utf-8"))["services"]
    routes = yaml.safe_load((infra / "alertmanager" / "alertmanager.yml").read_text(encoding="utf-8"))
    (webhook,) = routes["receivers"][0]["webhook_configs"]

    mount = f"${{WEBHOOK_TOKEN_DIR:-../{WEBHOOK_TOKEN_DIR}}}:/run/webhook:ro"
    assert all(mount in services[name]["volumes"] for name in ("api", "alertmanager"))
    file = webhook["http_config"]["authorization"]["credentials_file"]
    assert file == services["api"]["environment"]["WEBHOOK_TOKEN_FILE"] == "/run/webhook/token"
