"""Hard caps on every telemetry query, shared by providers and tool argument validation."""

from datetime import timedelta

MAX_WINDOW = timedelta(hours=2)
MIN_STEP_S = 15
MAX_POINTS = 720
MAX_LOGS = 500
MAX_TRACES = 50
MAX_SPANS_PER_TRACE = 200
MAX_ANALYSED_SPANS = 5000
MAX_MESSAGE_CHARS = 2000
MAX_CONTAINS_CHARS = 200
MAX_DIFF_BYTES = 65536
MAX_SIGNATURES = 30
MAX_SIGNATURE_TRACES = 3
MAX_APP_FRAMES = 2
MAX_EXAMPLE_CHARS = 300
TRUNCATION_MARK = "…"
SERVICE_NAME_PATTERN = r"^[a-z][a-z0-9-]{0,40}$"
# [0-9], not \d, which also takes the digits of other scripts.
INCIDENT_ID_PATTERN = r"^inc-[0-9]{8}T[0-9]{6}Z-[0-9a-f]{6}$"
COMMIT_SHA_PATTERN = r"^[0-9a-f]{7,64}$"
TRACE_ID_PATTERN = r"^[0-9a-f]{32}$"
