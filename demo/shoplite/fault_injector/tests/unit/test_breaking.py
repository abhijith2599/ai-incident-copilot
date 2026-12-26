from pathlib import Path

from fault_injector.breaking import BreakingChanges


def test_a_commit_is_active_until_it_is_removed(tmp_path: Path) -> None:
    changes = BreakingChanges(tmp_path / "changes")
    assert changes.active() == {}
    changes.add("ab12")
    assert changes.active() == {"ab12": None}
    changes.mark_undone("ab12", "cd34")
    assert BreakingChanges(tmp_path / "changes").active() == {"ab12": "cd34"}
    changes.remove("ab12")
    changes.remove("ab12")
    assert changes.active() == {}
