"""The options of a live run come from the deploy repository, and the mark from the detector."""

from pathlib import Path
from typing import cast
from uuid import UUID, uuid4

import pytest

from copilot.engine.actions import Scan, ScanState, ShopCatalogue
from copilot.engine.guardrails.detector import InjectionDetector
from copilot.engine.telemetry.sources import TelemetrySourceError
from copilot.worker import offering
from copilot.worker.offering import offer_maker
from copilot.worker.parts import Results
from tests.unit.engine.actions.test_build_options import BASE, ONE, deploy, hypothesis, report, shop

MARK = Scan(state=ScanState.CLEAN)


class Detector:
    def __init__(self) -> None:
        self.asked: list[UUID] = []

    async def scan(self, run_id: UUID, _: Results) -> Scan:
        self.asked.append(run_id)
        return MARK


async def test_an_offer_has_the_options_of_the_shop_and_the_mark(monkeypatch: pytest.MonkeyPatch) -> None:
    async def catalogue(_: Path) -> ShopCatalogue:
        return shop(deploy(ONE, BASE))

    monkeypatch.setattr(offering, "live_catalogue", catalogue)
    detector, run_id = Detector(), uuid4()

    offer = await offer_maker(Path("repo"), cast(InjectionDetector, detector))(
        run_id, report(hypothesis("payments")), ()
    )

    assert [option.action.to_commit for option in offer.options if option.recommended] == [BASE]
    assert (offer.scan, detector.asked) == (MARK, [run_id])


async def test_without_the_deploy_repository_nothing_is_asked(tmp_path: Path) -> None:
    detector = Detector()

    with pytest.raises(TelemetrySourceError):
        await offer_maker(tmp_path / "none", cast(InjectionDetector, detector))(uuid4(), report(), ())

    assert not detector.asked
