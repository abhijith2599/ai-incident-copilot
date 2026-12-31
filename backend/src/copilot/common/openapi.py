"""Errors in the OpenAPI document, as they are really sent."""

from http import HTTPStatus
from typing import Any

from fastapi import FastAPI

from copilot.core.constants import PROBLEM_JSON_MEDIA_TYPE
from copilot.core.errors import ProblemDetail


# Any: the shape that FastAPI takes for `responses`.
def problems(*statuses: HTTPStatus) -> dict[int | str, dict[str, Any]]:
    """The `responses` of a route that answers these statuses with a problem."""
    return {status.value: {"model": ProblemDetail, "description": status.phrase} for status in statuses}


def use_problem_media_type(app: FastAPI) -> None:
    """Make the document say `application/problem+json`; FastAPI only knows the media type of a success."""
    build = app.openapi

    # Any: the OpenAPI document.
    def document() -> dict[str, Any]:
        found = build()
        for operations in found["paths"].values():
            for operation in operations.values():
                for status, response in operation["responses"].items():
                    content = response.get("content", {})
                    if int(status) >= HTTPStatus.BAD_REQUEST and content:
                        response["content"] = {PROBLEM_JSON_MEDIA_TYPE: next(iter(content.values()))}
        return found

    app.openapi = document  # type: ignore[method-assign]  # the documented way to extend it
