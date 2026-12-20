"""Global constants. Feature-specific values belong in the feature's own constants.py."""

import re

API_PREFIX = "/api/v1"
PROBLEM_JSON_MEDIA_TYPE = "application/problem+json"
PROBLEM_TYPE_PREFIX = "urn:copilot:problem:"
REQUEST_ID_HEADER = "X-Request-ID"

REDACTED = "[REDACTED]"
# A log field is masked when one of its words (split on "_" and "-") is listed or it ends with a suffix.
# Whole words, so "access_token" is masked while "input_tokens" (a count) is kept.
SENSITIVE_KEY_WORDS = frozenset(
    {
        "password",
        "passwd",
        "secret",
        "token",
        "authorization",
        "cookie",
        "credential",
        "credentials",
        "apikey",
    }
)
SENSITIVE_KEY_SUFFIXES = ("api_key", "private_key")
# Provider key shapes, so a key pasted into an error message is still masked.
SECRET_VALUE_PATTERN = re.compile(
    r"AIza[0-9A-Za-z_\-]{35}"
    r"|gsk_[0-9A-Za-z]{20,}"
    r"|nvapi-[0-9A-Za-z_\-]{20,}"
    r"|sk-[0-9A-Za-z_\-]{20,}"
)

LOG_CONTEXT_KEYS = frozenset({"request_id", "run_id", "incident_id"})
DEFAULT_LOG_RETENTION_DAYS = 14
DEFAULT_NOISY_LOGGERS = {
    "httpx": "WARNING",
    "httpcore": "WARNING",
    "asyncio": "WARNING",
    "sqlalchemy.engine": "WARNING",
    "uvicorn.access": "WARNING",
}
