"""Hard caps on every telemetry query, shared by providers and tool argument validation."""

from datetime import timedelta

MAX_WINDOW = timedelta(hours=2)
MIN_STEP_S = 15
MAX_POINTS = 720
MAX_LOGS = 500
MAX_TRACES = 50
MAX_SPANS_PER_TRACE = 200
MAX_MESSAGE_CHARS = 2000
MAX_DIFF_BYTES = 65536
TRUNCATION_MARK = "…"
SERVICE_NAME_PATTERN = r"^[a-z][a-z0-9-]{0,40}$"
INCIDENT_ID_PATTERN = r"^inc-\d{8}T\d{6}Z-[0-9a-f]{6}$"
