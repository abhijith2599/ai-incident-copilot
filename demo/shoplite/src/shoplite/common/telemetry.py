"""Start OpenTelemetry from the standard OTEL_* environment variables."""

from opentelemetry.instrumentation.auto_instrumentation import initialize


def init_telemetry() -> None:
    """Create the SDK providers and patch fastapi, httpx, asyncpg and redis; call before building the app.

    Does nothing when OTEL_SDK_DISABLED=true.
    """
    initialize(swallow_exceptions=False)
