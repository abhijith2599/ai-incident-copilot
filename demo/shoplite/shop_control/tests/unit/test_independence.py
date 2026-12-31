"""The executor imports this package, so it must not reach what knows the answers."""

import ast
import tomllib
from pathlib import Path

import pytest

import shop_control

FORBIDDEN = frozenset({"fault_injector", "faults", "changes", "breaking", "ground_truth", "recording"})
MODULES = sorted(Path(shop_control.__file__).parent.rglob("*.py"))


def _imported(source: str) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            names.add(node.module or "")
            names.update(f"{node.module}.{alias.name}" for alias in node.names)
    return names


def _forbidden(source: str) -> set[str]:
    return {name for name in _imported(source) if FORBIDDEN.intersection(name.split("."))}


@pytest.mark.parametrize("module", MODULES, ids=lambda path: path.name)
def test_no_module_imports_what_knows_the_answers(module: Path) -> None:
    assert _forbidden(module.read_text(encoding="utf-8")) == set()


@pytest.mark.parametrize(
    "source",
    ["import fault_injector.compose", "from fault_injector import faults", "from x.ground_truth import y"],
)
def test_the_check_sees_every_way_to_import(source: str) -> None:
    assert _forbidden(source)


def test_the_package_has_no_dependency_on_the_injector() -> None:
    project = Path(__file__).resolve().parents[2] / "pyproject.toml"
    declared = tomllib.loads(project.read_text(encoding="utf-8"))["project"]["dependencies"]
    assert not [name for name in declared if "fault" in name]
    assert len(MODULES) > 10
