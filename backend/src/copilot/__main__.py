"""Run the API: `python -m copilot`. Uvicorn's own logging is off so `core.logging` owns every line."""

import uvicorn

from copilot.core.config import get_settings


def main() -> None:
    """Start uvicorn on the configured host and port."""
    settings = get_settings()
    uvicorn.run(
        "copilot.main:create_app",
        factory=True,
        host=settings.api_host,
        port=settings.api_port,
        log_config=None,
    )


if __name__ == "__main__":
    main()
