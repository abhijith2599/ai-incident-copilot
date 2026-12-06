"""Features import another feature only through its package (`copilot.features.<name>`), never its modules."""

import ast
from pathlib import Path

SRC_ROOT = Path(__file__).resolve().parents[2] / "src"
FEATURES_PACKAGE = "copilot.features"


def module_name(path: Path, src_root: Path) -> str:
    parts = path.relative_to(src_root).with_suffix("").parts
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def owning_feature(module: str) -> str | None:
    parts = module.split(".")
    is_feature_module = module.startswith(f"{FEATURES_PACKAGE}.") and len(parts) > 2
    return parts[2] if is_feature_module else None


def is_feature_submodule(name: str) -> bool:
    return name.startswith(f"{FEATURES_PACKAGE}.") and len(name.split(".")) > 3


def imported_names(tree: ast.AST, src_root: Path) -> list[tuple[int, str]]:
    names: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend((node.lineno, alias.name) for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.append((node.lineno, node.module))
            package_dir = src_root.joinpath(*node.module.split("."))
            for alias in node.names:
                if (package_dir / f"{alias.name}.py").exists() or (package_dir / alias.name).is_dir():
                    names.append((node.lineno, f"{node.module}.{alias.name}"))
    return names


def find_boundary_violations(src_root: Path) -> list[str]:
    violations = []
    for path in sorted(src_root.rglob("*.py")):
        importer = module_name(path, src_root)
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for lineno, name in imported_names(tree, src_root):
            target_feature = owning_feature(name)
            crosses = target_feature is not None and target_feature != owning_feature(importer)
            if crosses and is_feature_submodule(name):
                violations.append(f"{path}:{lineno}: import {name} (use {FEATURES_PACKAGE}.{target_feature})")
    return violations


def make_feature(src_root: Path, name: str, files: dict[str, str]) -> None:
    feature_dir = src_root / "copilot" / "features" / name
    feature_dir.mkdir(parents=True)
    (feature_dir / "__init__.py").write_text("", encoding="utf-8")
    for filename, source in files.items():
        (feature_dir / filename).write_text(source, encoding="utf-8")


def test_codebase_respects_feature_boundaries() -> None:
    assert find_boundary_violations(SRC_ROOT) == []


def test_import_of_another_features_module_is_reported(tmp_path: Path) -> None:
    make_feature(tmp_path, "runs", {"service.py": ""})
    make_feature(tmp_path, "approvals", {"service.py": "import copilot.features.runs.service\n"})
    violations = find_boundary_violations(tmp_path)
    assert len(violations) == 1
    assert "copilot.features.runs.service" in violations[0]


def test_from_import_of_another_features_module_is_reported(tmp_path: Path) -> None:
    make_feature(tmp_path, "runs", {"service.py": ""})
    make_feature(tmp_path, "approvals", {"service.py": "from copilot.features.runs import service\n"})
    assert len(find_boundary_violations(tmp_path)) == 1


def test_import_through_package_and_within_feature_are_allowed(tmp_path: Path) -> None:
    make_feature(
        tmp_path, "runs", {"service.py": "", "router.py": "from copilot.features.runs import service\n"}
    )
    make_feature(tmp_path, "approvals", {"service.py": "from copilot.features.runs import approve_run\n"})
    assert find_boundary_violations(tmp_path) == []
