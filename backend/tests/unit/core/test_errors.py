from http import HTTPStatus

from copilot.core.constants import PROBLEM_TYPE_PREFIX
from copilot.core.errors import AppError, problem_for, problem_for_unexpected
from copilot.core.messages import CoreMessages, Message

WIDGET_MISSING = Message(code="widget_not_found", text="Widget not found.")


class WidgetNotFoundError(AppError):
    status = HTTPStatus.NOT_FOUND
    message = WIDGET_MISSING


def test_app_error_defaults_to_internal_error() -> None:
    error = AppError()
    assert error.status == HTTPStatus.INTERNAL_SERVER_ERROR
    assert error.code == CoreMessages.INTERNAL_ERROR.code
    assert str(error) == CoreMessages.INTERNAL_ERROR.text


def test_problem_has_rfc9457_fields_and_code() -> None:
    problem = problem_for(WidgetNotFoundError(), instance="/api/v1/widgets/7")
    assert problem.model_dump() == {
        "type": f"{PROBLEM_TYPE_PREFIX}widget_not_found",
        "title": "Not Found",
        "status": 404,
        "code": "widget_not_found",
        "detail": "Widget not found.",
        "instance": "/api/v1/widgets/7",
    }


def test_specific_detail_overrides_message_text() -> None:
    problem = problem_for(WidgetNotFoundError("Widget 7 does not exist."), instance=None)
    assert problem.detail == "Widget 7 does not exist."
    assert problem.instance is None


def test_unexpected_error_hides_internal_details() -> None:
    problem = problem_for_unexpected(instance="/api/v1/runs")
    assert problem.status == HTTPStatus.INTERNAL_SERVER_ERROR
    assert problem.code == CoreMessages.INTERNAL_ERROR.code
    assert problem.detail == CoreMessages.INTERNAL_ERROR.text
