import os
from pathlib import Path

import pytest

from shop_control.constants import TOKEN_VARIABLE
from shop_control.errors import BusyError
from shop_control.locking import exclusive_lock
from shop_control.workspace import ControlDir

IMAGE = "SHOPLITE_PAYMENTS_IMAGE=shoplite-payments:abc\n"
REDIS = "SHOPLITE_INVENTORY_REDIS_URL=redis://wrong:1/0\n"


@pytest.fixture
def control(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ControlDir:
    monkeypatch.delenv(TOKEN_VARIABLE, raising=False)
    return ControlDir(tmp_path / "control", tmp_path / "runtime")


def _write(path: Path, text: str, age_s: int = 0) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    moment = path.stat().st_mtime - age_s
    os.utime(path, (moment, moment))


def test_the_settings_file_of_an_older_checkout_is_moved_under_the_lock(control: ControlDir) -> None:
    _write(control.legacy / "demo.env", IMAGE + REDIS)
    _write(control.legacy / "open" / "inc-1", "record")
    with control.lock():
        assert control.runtime_env.path.read_text("utf-8") == IMAGE + REDIS
    assert not (control.legacy / "demo.env").exists()
    assert (control.legacy / "open" / "inc-1").read_text("utf-8") == "record"


@pytest.mark.parametrize(("old_age", "winner", "count"), [(100, "new", 3), (0, "old", 2)])
def test_when_both_files_exist_the_later_writer_wins_and_no_redis_url_comes_back(
    control: ControlDir, old_age: int, winner: str, count: int
) -> None:
    key = "SHOPLITE_ORDERS_RELEASE_SHA"
    _write(control.legacy / "demo.env", f"{key}=old\n{IMAGE}", old_age)
    _write(control.path / "demo.env", f"{key}=new\n{REDIS}", 50)
    with control.lock():
        values = control.runtime_env.values()
    assert values[key] == winner
    assert len(values) == count
    assert values["SHOPLITE_PAYMENTS_IMAGE"] == "shoplite-payments:abc"
    assert not (control.legacy / "demo.env").exists()


def test_nothing_is_moved_while_an_older_checkout_holds_its_lock(control: ControlDir) -> None:
    _write(control.legacy / "demo.env", IMAGE)
    with exclusive_lock(control.legacy / "lock"), pytest.raises(BusyError), control.lock():
        pass
    assert (control.legacy / "demo.env").exists()


def test_an_older_checkout_waits_while_the_new_lock_is_held(control: ControlDir) -> None:
    with control.lock(), pytest.raises(BusyError), exclusive_lock(control.legacy / "lock"):
        pass


def test_two_runs_take_turns(control: ControlDir) -> None:
    with control.lock(), pytest.raises(BusyError), control.lock():
        pass


def test_a_token_is_made_once_and_the_environment_wins(
    control: ControlDir, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert control.proxy_token() is None
    control.ensure_proxy_token()
    token = control.proxy_token()
    assert token is not None
    assert len(token) == 64
    control.ensure_proxy_token()
    assert control.proxy_token() == token
    monkeypatch.setenv(TOKEN_VARIABLE, "from-the-shell")
    assert control.proxy_token() == "from-the-shell"


def test_no_token_is_made_when_the_environment_has_one(
    control: ControlDir, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(TOKEN_VARIABLE, "from-the-shell")
    control.ensure_proxy_token()
    assert not control.runtime_env.path.exists()
