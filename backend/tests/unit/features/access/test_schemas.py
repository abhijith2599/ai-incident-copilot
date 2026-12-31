"""What a token opens."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from copilot.features.access import ApiRole, ApiToken

NOW = datetime(2026, 12, 1, 10, tzinfo=UTC)


def token(**changes: Any) -> ApiToken:
    values = {"sha256": "0" * 64, "name": "laptop", "role": "viewer", "created_at": NOW}
    return ApiToken.model_validate(values | {"expires_at": NOW + timedelta(days=1)} | changes)


def test_a_token_is_valid_until_it_expires_or_is_revoked() -> None:
    assert token().is_valid(NOW)
    assert not token().is_valid(NOW + timedelta(days=1))
    assert not token(revoked_at=NOW).is_valid(NOW)


def test_a_viewer_may_only_look() -> None:
    assert token().allows(ApiRole.VIEWER)
    assert not token().allows(ApiRole.RESPONDER)
    assert all(token(role="responder").allows(role) for role in ApiRole)


@pytest.mark.parametrize("change", [{"expires_at": NOW}, {"name": "a b"}, {"role": "agent"}, {"sha256": "x"}])
def test_a_record_that_makes_no_sense_is_refused(change: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="validation error"):
        token(**change)
