from copilot.engine.telemetry import MetricPoint
from copilot.engine.telemetry.analysis.series import resample
from tests.unit.engine.telemetry.analysis.builders import START, at


def test_samples_are_averaged_per_bucket_from_the_origin() -> None:
    points = [MetricPoint(ts=at(n * 15), value=n) for n in range(5)]
    assert [(p.ts, p.value) for p in resample(points, START, 30)] == [
        (at(0), 0.5),
        (at(30), 2.5),
        (at(60), 4),
    ]


def test_step_has_a_floor_and_gaps_stay_gaps() -> None:
    points = [MetricPoint(ts=at(-0.0005), value=1), MetricPoint(ts=at(45), value=2)]
    assert [p.ts for p in resample(points, START, 1)] == [at(0), at(45)]
