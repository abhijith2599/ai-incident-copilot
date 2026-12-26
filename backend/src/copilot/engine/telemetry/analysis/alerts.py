"""Which alerts belong to a window."""

from collections.abc import Iterable

from copilot.engine.telemetry.models import Alert, TimeWindow


def select_alerts(alerts: Iterable[Alert], window: TimeWindow) -> list[Alert]:
    """The alerts whose firing interval overlaps `window`; one without an end is still firing."""
    return [
        alert
        for alert in alerts
        if alert.starts_at < window.end and (alert.ends_at is None or alert.ends_at > window.start)
    ]
