from datetime import timedelta

import pytest
from pydantic import ValidationError

from copilot.core.config import Settings
from copilot.core.durations import parse_retention


@pytest.mark.parametrize(
    ("text", "hours"), [("2h", 2), ("24h", 24), ("7d", 168), ("1w", 168), ("1d12h", 36), ("90m", 1.5)]
)
def test_retention_uses_the_notation_of_the_stack(text: str, hours: float) -> None:
    assert parse_retention(text) == timedelta(hours=hours)


@pytest.mark.parametrize("value", ["0", "0h", "", "24", "-2h", "2 h", "PT2H", "2h\n", 24, None])
def test_other_values_are_refused(value: object) -> None:
    with pytest.raises(ValueError, match="positive duration"):
        parse_retention(value)


def test_retention_is_read_per_source(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOKI_RETENTION", "2h")
    settings = Settings()
    assert settings.loki_retention == timedelta(hours=2)
    monkeypatch.setenv("PROM_RETENTION", "forever")
    with pytest.raises(ValidationError, match="prom_retention"):
        Settings()
