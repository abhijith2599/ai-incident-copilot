"""Run the service named by SHOPLITE_SERVICE: `python -m shoplite`."""

import uvicorn

from shoplite.common.constants import APP_HOST, APP_PORT
from shoplite.common.logging import configure_logging
from shoplite.common.settings import ShopLiteSettings, get_settings
from shoplite.common.telemetry import init_telemetry


def app_path(settings: ShopLiteSettings) -> str:
    """Return the uvicorn factory path of the selected service."""
    return f"shoplite.{settings.service}.app:create_app"


def main() -> None:
    """Start logging and telemetry, then serve the selected service."""
    settings = get_settings()
    configure_logging(settings.service)
    init_telemetry()
    uvicorn.run(
        app_path(settings),
        factory=True,
        host=APP_HOST,
        port=APP_PORT,
        log_config=None,
        access_log=False,  # the app's request log covers it, without the health probes
    )


if __name__ == "__main__":
    main()
