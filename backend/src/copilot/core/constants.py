"""Global constants. Feature-specific values belong in the feature's own constants.py."""

import re
from typing import Literal

API_PREFIX = "/api/v1"
PROBLEM_JSON_MEDIA_TYPE = "application/problem+json"
PROBLEM_TYPE_PREFIX = "urn:copilot:problem:"
REQUEST_ID_HEADER = "X-Request-ID"
MAX_REQUEST_ID_LENGTH = 64
REQUEST_ID_PATTERN = re.compile(r"[A-Za-z0-9._\-]+")

REDACTED = "[REDACTED]"
# A log field is masked when a word of its name (split on "_" and "-") or its suffix is listed.
# "token" alone is not a word here, so token counts and budgets (input_tokens, token_count) stay visible.
SENSITIVE_KEY_WORDS = frozenset(
    {"password", "passwd", "secret", "authorization", "cookie", "credential", "credentials", "apikey"}
    | {"email", "phone"}
)
SENSITIVE_KEY_SUFFIXES = (
    "api_key",
    "private_key",
    "access_token",
    "refresh_token",
    "id_token",
    "bearer_token",
    "auth_token",
    "session_token",
    "ip_address",
    "client_ip",
)
SENSITIVE_KEY_EXACT = frozenset({"token"})
# Secret shapes, so a secret inside free text (an error, a DSN) is still masked, even with a word glued to its
# front ("my_gsk_..."). Every prefix is distinctive enough for that but "AQ.", which also ends "FAQ.".
# The first part of a login token (eyJ...) is bounded, or text full of such starts would take quadratic time.
SECRET_VALUE_PATTERN = re.compile(
    r"copilot_api_[0-9A-Za-z_\-]{43}"  # a token of this api
    r"|AIza[0-9A-Za-z_\-]{35}"
    r"|(?<![A-Z0-9])AQ\.[0-9A-Za-z_\-]{20,}"
    r"|gsk_[0-9A-Za-z]{20,}"
    r"|nvapi-[0-9A-Za-z_\-]{20,}"
    r"|sk-or-v1-[0-9a-f]{64}"
    r"|eyJ[0-9A-Za-z_\-]{10,1000}\.[0-9A-Za-z_\-]+\.[0-9A-Za-z_\-]*"
    r"|(?i:bearer)\s+[A-Za-z0-9._~+/=\-]{16,}"
    r"|(?<=://)[^/\s:@]+:[^@\s/]+(?=@)"
)

# Postgres puts row values in the DETAIL of an error ("Failing row contains (...)"), which tracebacks print.
# The value may span lines, so it is cut up to the next part of the message that is known not to be data.
ERROR_DETAIL_PATTERN = re.compile(
    r"DETAIL:.*?(?=\nHINT:|\n\[SQL:|\n\(Background on|\n\nThe above exception|\n\nDuring handling|\Z)",
    re.DOTALL,
)

LOG_CONTEXT_KEYS = frozenset({"request_id", "run_id", "incident_id"})
DEFAULT_LOG_RETENTION_DAYS = 14
DEFAULT_DB_TIMEOUT_SECONDS = 30.0
LogLevelName = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]
# At DEBUG they log response headers, where a server may repeat a key of a shape that nothing here knows.
HEADER_LOGGERS = ("httpcore", "httpcore2")
DEFAULT_NOISY_LOGGERS: dict[str, LogLevelName] = {
    "httpx": "WARNING",
    "httpcore": "WARNING",
    "httpx2": "WARNING",  # the MCP client
    "httpcore2": "WARNING",
    "asyncio": "WARNING",
    "sqlalchemy.engine": "WARNING",
    "uvicorn.access": "WARNING",
}
