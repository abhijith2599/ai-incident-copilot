import time

from copilot.engine.telemetry.analysis.tracebacks import parse_traceback
from copilot.engine.telemetry.limits import MAX_TRACEBACK_CHARS
from tests.unit.engine.telemetry.analysis.builders import SITE, traceback_text


def test_type_line_and_deepest_own_frames_first() -> None:
    library = f"{SITE}/redis/asyncio/connection.py"
    parsed = parse_traceback(
        traceback_text("redis.exceptions.ConnectionError: Error 111\nmore text", library)
    )
    assert parsed is not None
    assert parsed.type == "redis.exceptions.ConnectionError"
    assert parsed.line == "redis.exceptions.ConnectionError: Error 111"
    assert parsed.app_frames == (
        "shoplite/payments/service.py:23 round_amount",
        "shoplite/payments/router.py:37 create_payment",
    )


def test_libraries_builtins_and_compiled_files_are_not_own_frames() -> None:
    text = 'Traceback (most recent call last):\n  File "{}", line 1, in f\nKeyError'
    for file in ("uvloop/loop.pyx", "<frozen importlib>", "/usr/local/lib/python3.12/asyncio/streams.py"):
        parsed = parse_traceback(text.format(file))
        assert parsed is not None
        assert (parsed.type, parsed.app_frames) == ("KeyError", ())
    own = parse_traceback(text.format(r"C:\srv\app\main.py"))
    assert own is not None
    assert own.app_frames == ("C:/srv/app/main.py:1 f",)


def test_chained_exception_reports_the_one_that_escaped() -> None:
    cause = traceback_text("OSError: refused")
    outer = (
        'Traceback (most recent call last):\n  File "/usr/lib/python3.12/x.py", line 1, in f\nAppError: no'
    )
    parsed = parse_traceback(f"{cause}\n\nThe above exception was the direct cause of ...:\n\n{outer}")
    assert parsed is not None
    assert parsed.line == "AppError: no"
    assert parsed.app_frames[0] == "shoplite/payments/service.py:23 round_amount"


def test_text_without_an_exception_is_none() -> None:
    assert parse_traceback("") is None
    assert parse_traceback("   indented only") is None
    assert parse_traceback("something went wrong here") is None


def test_hostile_tracebacks_are_parsed_quickly() -> None:
    started = time.perf_counter()
    for unit in (
        '  File "',
        "a.",
        " ",
        '  File "x", line 1, in y\n',
        "Traceback (most recent call last):",
        "/",
    ):
        parse_traceback(unit * (2 * MAX_TRACEBACK_CHARS // len(unit)))
    assert time.perf_counter() - started < 2
