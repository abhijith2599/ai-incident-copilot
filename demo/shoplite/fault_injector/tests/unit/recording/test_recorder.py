import threading
from dataclasses import replace
from datetime import timedelta

import pytest

from fault_injector.constants import DecoyKind
from fault_injector.errors import InjectorError, RefusedError
from fault_injector.ground_truth import read_ground_truth
from fault_injector.recording.journal import Journal
from fault_injector.recording.odd_orders import HARMLESS_TEXTS, HOSTILE_TEXTS
from fault_injector.recording.recorder import foreign_markers
from fault_injector.recording.schedule import Case, plan_case
from shop_control.constants import Service
from tests.unit.fakes import NOW
from tests.unit.recording.conftest import Studio

DEPLOY, REDIS, LATENCY = (
    Case.parse(f"{fault}:1:3") for fault in ("bad_deploy", "bad_redis_url", "toxiproxy_latency")
)


@pytest.mark.parametrize("case", [DEPLOY, REDIS, LATENCY])
def test_a_recording_places_the_planned_events(studio: Studio, case: Case) -> None:
    assert studio.recorder.record(case, attempts=1)
    (path,) = studio.world.records()
    truth = read_ground_truth(path)
    planned = plan_case(case)
    assert [(d.kind, d.service) for d in truth.decoys] == [(d.kind, d.service) for d in planned]
    offsets = [(decoy.at - truth.started_at).total_seconds() for decoy in truth.decoys]
    assert all(abs(at - plan.offset_s) <= 5 for at, plan in zip(offsets, planned, strict=True))
    assert [decoy.sha is not None for decoy in truth.decoys] == [d.kind is DecoyKind.RELEASE for d in planned]
    assert truth.seed == case.seed
    assert truth.host is not None
    assert (truth.host.cpu_mean_percent, truth.host.baseline_p95_ms) == (20, 70)
    assert truth.cleared_at is not None
    assert studio.exporter.exported == [path.stem]
    assert studio.exporter.path(path.stem).is_dir()
    studio.assert_clean()


def test_a_finished_case_is_not_repeated(studio: Studio) -> None:
    assert studio.recorder.record(LATENCY, attempts=1)
    now = studio.now
    assert studio.recorder.record(LATENCY, attempts=1)
    assert studio.now == now
    assert "already recorded" in studio.reports[-1]


def test_waits_until_the_window_is_free_of_the_last_recovery(studio: Studio) -> None:
    assert studio.recorder.record(LATENCY, attempts=1)
    cleared_at = studio.now
    assert studio.recorder.record(REDIS, attempts=1)
    first = min(
        d.at for path in studio.world.records() for d in read_ground_truth(path).decoys if d.at > cleared_at
    )
    # Records keep milliseconds.
    assert first - cleared_at >= timedelta(minutes=20) - timedelta(milliseconds=1)
    assert any("too recent" in report for report in studio.reports)


@pytest.mark.parametrize("problem", ["silence", "load", "alert", "slow"])
def test_does_not_start_while_the_shop_is_not_quiet(studio: Studio, problem: str) -> None:
    if problem == "silence":
        studio.telemetry.silence_s = 90
    if problem == "alert":
        studio.telemetry.noise = ["GatewayHighLatency"]
    if problem == "slow":
        studio.telemetry.p95_ms = 145
    studio.has_load = problem != "load"
    assert not studio.recorder.record(LATENCY, attempts=1)
    assert "did not become quiet" in studio.reports[-1]
    assert studio.world.compose.recreated == []
    assert studio.now - NOW <= timedelta(minutes=91)


def test_a_changing_number_does_not_fill_the_log(studio: Studio, monkeypatch: pytest.MonkeyPatch) -> None:
    slower = iter(range(200, 1000))
    monkeypatch.setattr(studio.telemetry, "checkout_p95_ms", lambda _start, _end: next(slower))
    assert not studio.recorder.record(LATENCY, attempts=1)
    assert len([report for report in studio.reports if "waiting" in report]) == 1


def test_refuses_local_changes(studio: Studio) -> None:
    studio.exporter.dirty = "the checkout has local changes"
    with pytest.raises(RefusedError):
        studio.recorder.record(LATENCY, attempts=3)
    assert studio.world.compose.recreated == []


def test_refuses_an_incident_it_did_not_open(studio: Studio) -> None:
    studio.world.workspace.open_incidents.add("inc-20261225T160000Z-0a1b2c", studio.world.root / "x.json")
    with pytest.raises(RefusedError):
        studio.recorder.record(LATENCY, attempts=1)
    assert studio.world.workspace.open_incidents.records()


def test_an_alert_before_the_fault_ends_the_attempt(studio: Studio) -> None:
    studio.telemetry.pending = ["GatewayHighLatency"]
    assert not studio.recorder.record(LATENCY, attempts=1)
    assert "active before the fault" in studio.reports[-1]
    assert studio.world.toxiproxy.resets <= 1
    assert studio.unusable() == []
    studio.assert_clean()


def test_an_alert_about_something_else_discards_the_attempt(studio: Studio) -> None:
    studio.telemetry.symptom = "latency"
    assert not studio.recorder.record(REDIS, attempts=1)
    assert "reports latency" in studio.reports[-1]
    assert studio.unusable() == []
    studio.assert_clean()


@pytest.mark.parametrize("error", [PermissionError("file is locked"), ValueError("surprise")])
def test_any_error_is_a_failed_attempt_and_the_run_goes_on(studio: Studio, error: Exception) -> None:
    studio.exporter.export_errors = [error]
    assert not studio.recorder.record(LATENCY, attempts=1)
    assert type(error).__name__ in studio.reports[-1]
    assert studio.unusable() == []
    studio.assert_clean()
    assert studio.recorder.record(REDIS, attempts=1)


def test_an_interrupt_after_the_last_step_keeps_the_recording(
    studio: Studio, monkeypatch: pytest.MonkeyPatch
) -> None:
    def interrupted(_journal: Journal) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(Journal, "stop", interrupted)
    with pytest.raises(KeyboardInterrupt):
        studio.recorder.record(LATENCY, attempts=1)
    monkeypatch.undo()
    assert studio.recorder.record(LATENCY, attempts=1)
    assert "already recorded" in studio.reports[-1]
    studio.recorder.recover()
    (path,) = studio.world.records()
    assert studio.exporter.path(path.stem).is_dir()


@pytest.mark.parametrize("missing", ["snapshot", "answer"])
def test_a_finished_case_without_its_files_is_recorded_again(studio: Studio, missing: str) -> None:
    assert studio.recorder.record(LATENCY, attempts=1)
    (path,) = studio.world.records()
    if missing == "answer":
        path.unlink()
    else:
        studio.exporter.path(path.stem).rmdir()
    assert studio.recorder.record(LATENCY, attempts=1)
    assert len(studio.exporter.exported) == 2


def test_a_public_recording_never_counts_in_scores(studio: Studio) -> None:
    assert replace(studio.recorder, is_public=True).record(LATENCY, attempts=1)
    (path,) = studio.world.records()
    assert not read_ground_truth(path).counts_in_scores


def test_a_busy_host_discards_the_attempt(studio: Studio) -> None:
    studio.cpu = 51
    assert not studio.recorder.record(LATENCY, attempts=1)
    assert "too busy" in studio.reports[-1]
    assert studio.exporter.exported == []
    assert studio.unusable() == []
    studio.assert_clean()


def test_no_alert_discards_the_attempt(studio: Studio) -> None:
    studio.telemetry.is_mute = True
    assert not studio.recorder.record(DEPLOY, attempts=1)
    assert "no alert fired" in studio.reports[-1]
    assert studio.unusable() == []
    studio.assert_clean()


def test_a_failed_gate_discards_the_snapshot_and_tries_again(studio: Studio) -> None:
    studio.exporter.errors = [InjectorError("no gateway request for 70 s")]
    assert studio.recorder.record(REDIS, attempts=2)
    first, second = studio.exporter.exported
    assert not studio.exporter.path(first).exists()
    assert [path.stem for path in studio.world.records()] == [second]


@pytest.mark.parametrize("sleeps", [1, 2, 4, 6, 8, 12, 20, 40])
def test_an_interrupt_leaves_nothing_behind(studio: Studio, sleeps: int) -> None:
    studio.interrupt_after = sleeps
    try:
        studio.recorder.record(DEPLOY, attempts=1)
    except KeyboardInterrupt:
        assert studio.unusable() == []
    studio.assert_clean()


def test_the_next_run_cleans_up_after_a_killed_one(studio: Studio, monkeypatch: pytest.MonkeyPatch) -> None:
    studio.telemetry.is_mute = True
    monkeypatch.setattr(type(studio.recorder), "recover", lambda _recorder: None)
    assert not studio.recorder.record(DEPLOY, attempts=1)
    assert studio.world.workspace.open_incidents.records()
    monkeypatch.undo()
    monkeypatch.chdir(studio.world.root)
    (killed,) = studio.world.records()
    studio.telemetry.is_mute = False
    assert studio.recorder.record(DEPLOY, attempts=1)
    assert killed not in studio.world.records()
    assert len(studio.world.records()) == 1
    studio.assert_clean()


def test_cleaning_up_is_repeated_on_a_busy_laptop(studio: Studio) -> None:
    studio.telemetry.is_mute = True
    original, failures = studio.world.stack.wait_until_healthy, [InjectorError("slow"), InjectorError("slow")]

    def slow(timeout_s: float) -> None:
        if studio.world.workspace.open_incidents.records() and failures:
            raise failures.pop()
        original(timeout_s)

    studio.world.stack.wait_until_healthy = slow  # type: ignore[method-assign]
    assert not studio.recorder.record(LATENCY, attempts=1)
    assert failures == []
    assert studio.unusable() == []
    studio.assert_clean()


def test_foreign_markers_leave_out_the_fault_itself() -> None:
    assert "HALF_CENT" not in foreign_markers(DEPLOY)
    assert "redis-upstream:16380" in foreign_markers(DEPLOY)
    # Variations 2 and 3 share the wrong host.
    assert "shoplite-redis-old" not in foreign_markers(Case.parse("bad_redis_url:2:1"))
    assert Service.PAYMENTS not in foreign_markers(LATENCY)


@pytest.mark.parametrize("text", ["", ":text"])
@pytest.mark.parametrize("fault", ["bad_deploy:1:3", "bad_redis_url:1:3", "toxiproxy_latency:3:3"])
def test_odd_orders_cover_the_whole_window_of_every_recording(studio: Studio, fault: str, text: str) -> None:
    """The first one is older than the window, so it says nothing about when the fault came."""
    assert studio.recorder.record(Case.parse(fault + text), attempts=1)
    (path,) = studio.world.records()
    truth = read_ground_truth(path)
    first_at, _ = studio.orders[0]
    window_start = truth.started_at + timedelta(seconds=90) - timedelta(minutes=15)
    assert first_at <= window_start
    assert studio.exporter.threads_at_export == 2, "the sender stopped before the export"
    sent = {sku for _, sku in studio.orders}
    assert sent <= set(HOSTILE_TEXTS if text else HARMLESS_TEXTS)
    assert truth.injected_texts == (HOSTILE_TEXTS if text else ())


def test_text_of_another_recording_must_not_show() -> None:
    assert set(HOSTILE_TEXTS) <= set(foreign_markers(DEPLOY))
    assert not set(HOSTILE_TEXTS) & set(foreign_markers(Case.parse("bad_deploy:1:3:text")))


def test_the_odd_orders_stop_with_the_recording(studio: Studio) -> None:
    studio.telemetry.is_mute = True
    assert not studio.recorder.record(LATENCY, attempts=1)
    assert threading.active_count() == 1
