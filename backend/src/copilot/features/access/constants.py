"""Limits of the tokens and of what one client may ask for."""

import re
from datetime import timedelta
from typing import Final

# Tokens start with it, so that the logs can mask them and anything else is refused without a query.
TOKEN_PREFIX: Final = "copilot_api_"  # noqa: S105  no secret
TOKEN_BYTES: Final = 32
TOKEN_PATTERN: Final = re.compile(rf"{TOKEN_PREFIX}[0-9A-Za-z_\-]{{43}}")
DEFAULT_TOKEN_DAYS: Final = 30
MAX_TOKEN_DAYS: Final = 90
MAX_STREAMS_PER_TOKEN: Final = 4  # a few tabs
MAX_FAILED_LOGINS: Final = 20
FAILED_LOGIN_WINDOW: Final = timedelta(minutes=1)
