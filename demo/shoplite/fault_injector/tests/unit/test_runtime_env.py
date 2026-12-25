from pathlib import Path

import pytest

from fault_injector.errors import InjectorError
from fault_injector.runtime_env import RuntimeEnv

REDIS = "SHOPLITE_INVENTORY_REDIS_URL"
IMAGE = "SHOPLITE_PAYMENTS_IMAGE"


def test_unset_keeps_the_other_overrides(tmp_path: Path) -> None:
    env = RuntimeEnv(tmp_path / "state" / "demo.env")
    env.set(REDIS, "redis://somewhere:6379/0")
    env.set(IMAGE, "shoplite-payments:abc123")
    env.unset(REDIS)
    assert env.path.read_text("utf-8") == f"{IMAGE}=shoplite-payments:abc123\n"


def test_missing_file_means_defaults_and_ensure_creates_it(tmp_path: Path) -> None:
    env = RuntimeEnv(tmp_path / "demo.env")
    env.unset(REDIS)
    assert env.values() == {}
    assert not env.path.exists()
    assert env.ensure().read_text("utf-8") == ""


@pytest.mark.parametrize(
    ("key", "value"), [("INCIDENT", "x"), (REDIS, "a b"), (REDIS, "$HOME"), (REDIS, "x\n")]
)
def test_rejects_unknown_keys_and_values_compose_would_change(tmp_path: Path, key: str, value: str) -> None:
    env = RuntimeEnv(tmp_path / "demo.env")
    with pytest.raises(InjectorError):
        env.set(key, value)
    assert not env.path.exists()
