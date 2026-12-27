from collections.abc import Callable
from dataclasses import replace

from fault_injector.constants import Service
from fault_injector.recording.rehearsal import build_ahead
from fault_injector.recording.schedule import Case
from tests.unit.recording.conftest import Studio


def test_the_recording_commits_exactly_what_was_built_ahead(studio: Studio) -> None:
    case = Case.parse("bad_deploy:1:3")
    trees: list[str] = []

    def note(deployer_build: Callable[..., None]) -> Callable[..., None]:
        def build(deployer: object, service: Service, sha: str, image: str) -> None:
            trees.append(f"{service} {deployer.repo.git('rev-parse', sha + '^{tree}').strip()}")  # type: ignore[attr-defined]  # the patched class
            deployer_build(deployer, service, sha, image)

        return build

    deployer = studio.ctx.deployer
    before = deployer.repo.head()
    original = type(deployer).build
    try:
        type(deployer).build = note(original)  # type: ignore[method-assign]
        build_ahead(case, replace(deployer, rng=case.rng()))
        assert deployer.repo.head() == before
        assert studio.ctx.breaking.active() == {}
        ahead = list(trees)
        trees.clear()
        assert studio.recorder.record(case, attempts=1)
    finally:
        type(deployer).build = original  # type: ignore[method-assign]
    # The recorder rehearses first, then builds for real; `clear` adds the release that undoes the change.
    assert len(ahead) == 2
    assert trees[: 2 * len(ahead)] == ahead * 2
