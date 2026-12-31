from datetime import UTC, datetime, timedelta, timezone

from fault_injector.constants import FaultId
from fault_injector.incident import INCIDENT_ID_PATTERN, new_incident_id
from shop_control.constants import Service
from shop_control.times import format_utc

NOW = datetime(2026, 12, 25, 16, 42, 7, tzinfo=UTC)


def test_incident_id_format() -> None:
    assert INCIDENT_ID_PATTERN.match(new_incident_id(NOW))


def test_stamp_is_the_utc_hour_rounded_down() -> None:
    assert new_incident_id(NOW, lambda: "0a1b2c") == "inc-20261225T160000Z-0a1b2c"
    india = timezone(timedelta(hours=5, minutes=30))
    assert new_incident_id(NOW.astimezone(india), lambda: "0a1b2c") == "inc-20261225T160000Z-0a1b2c"


def test_incident_id_never_contains_fault_or_service() -> None:
    incident_id = new_incident_id(NOW)
    assert not [name for name in (*FaultId, *Service) if name in incident_id]


def test_times_are_utc_with_milliseconds_and_z() -> None:
    assert format_utc(NOW.replace(microsecond=79474)) == "2026-12-25T16:42:07.079Z"
