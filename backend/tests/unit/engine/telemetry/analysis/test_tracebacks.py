import time

import pytest

from copilot.engine.telemetry.analysis.tracebacks import parse_traceback
from copilot.engine.telemetry.limits import MAX_MESSAGE_CHARS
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
    parsed = parse_traceback(cause + DIRECT_CAUSE + outer)
    assert parsed is not None
    assert parsed.line == "AppError: no"
    assert parsed.app_frames[0] == "shoplite/payments/service.py:23 round_amount"


def test_text_without_an_exception_is_none() -> None:
    assert parse_traceback("") is None
    assert parse_traceback("   indented only") is None
    assert parse_traceback("something went wrong here") is None


DIRECT_CAUSE = "\n\nThe above exception was the direct cause of the following exception:\n\n"
CHAINED = "\n\nDuring handling of the above exception, another exception occurred:\n\n"
HEADER = "Traceback (most recent call last):"
FAKE = f'{HEADER}\n  File "/app/shoplite/orders/fake.py", line 1, in deploy\nOSError: fake'


@pytest.mark.parametrize(
    "message",
    [
        "quoted Traceback (most recent call last): here",
        "quoted\nTraceback (most recent call last):\nmore",
        'line\n  File "/app/shoplite/orders/fake.py", line 1, in deploy',
        f"whole one\n{FAKE}",
        f"whole one\n\n{FAKE}",
        "During handling of the above exception, another exception occurred:\n" + HEADER,
        "x" * 100_000,
        "x\n" * 50_000,
        f"no traceback after the separator{CHAINED}Traceback (most recent call last):\n",
    ],
)
def test_exception_text_cannot_hide_or_forge_evidence(message: str) -> None:
    parsed = parse_traceback(traceback_text(f"ValueError: {message}"))
    assert parsed is not None
    assert parsed.type == "ValueError"
    assert parsed.app_frames[0] == "shoplite/payments/service.py:23 round_amount"
    assert "fake" not in "".join(parsed.app_frames)
    assert len(parsed.line) <= MAX_MESSAGE_CHARS


def test_exception_group_and_local_class() -> None:
    group = (
        "  + Exception Group Traceback (most recent call last):\n"
        '  |   File "/srv/app/jobs.py", line 8, in run\n'
        "  |     work()\n"
        "  | ExceptionGroup: many (2 sub-exceptions)\n"
        "  +-+---------------- 1 ----------------\n"
        "    | ValueError: a\n"
        "    +------------------------------------\n"
    )
    for text in (group, traceback_text("KeyError: 1") + CHAINED + group):
        parsed = parse_traceback(text)
        assert parsed is not None
        assert (parsed.type, parsed.app_frames) == ("ExceptionGroup", ("/srv/app/jobs.py:8 run",))
    local = parse_traceback(traceback_text("app.jobs.run.<locals>.Halt: x"))
    assert local is not None
    assert local.type == "app.jobs.run.<locals>.Halt"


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
        parse_traceback(unit * (200_000 // len(unit)))
    assert time.perf_counter() - started < 2
