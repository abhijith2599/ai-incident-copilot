import random

import pytest

from copilot.engine.telemetry.analysis.masking import mask_code, mask_line, short_line
from copilot.engine.telemetry.limits import MAX_MESSAGE_CHARS, TRUNCATION_MARK

TOKEN = "gsk_" + "Ab3" * 10
DSN = "postgresql://shop:correct-horse-battery@db:5432/shop"
TERMINAL = [
    "\x1b[31m",
    "\x1b(B",
    "\x1b]0;title\x07",
    "\x1b]8;;x\x1b\\",
    "\x9b31m",
    "\x1b[38:5:1m",
    "\x1bc",
    "\x1b",
    "\x1bP1$r\x9c",
]


def leaks(shown: str) -> bool:
    return "Ab3Ab3" in shown or "correct" in shown


@pytest.mark.parametrize("sequence", TERMINAL)
@pytest.mark.parametrize("secret", [TOKEN, DSN])
def test_terminal_sequences_do_not_hide_a_secret(sequence: str, secret: str) -> None:
    for text in (
        f"key {sequence}{secret} end",
        f"key{sequence}{secret}",
        f"{secret[:3]}{sequence}{secret[3:]}",
    ):
        assert not leaks(mask_line(text)), repr(text)
        assert not leaks(mask_code(text)), repr(text)
        assert not leaks(short_line(text, 300)), repr(text)


@pytest.mark.parametrize("pad", [" ", "\u200b", "x", "x ", "\x1c"])
@pytest.mark.parametrize("kept", [22, 30, 38])
def test_no_cut_anywhere_shows_half_a_secret(pad: str, kept: int) -> None:
    capped = (pad * MAX_MESSAGE_CHARS)[: MAX_MESSAGE_CHARS - kept - 2] + " " + DSN[:kept] + TRUNCATION_MARK
    assert not leaks(mask_line(capped))
    for limit in (100, 300):
        assert not leaks(short_line(capped, limit))
        read = limit * 8
        assert not leaks(short_line((pad * read)[: read - kept - 1] + " " + DSN + " " + "y" * read, limit))
    assert not leaks(mask_code(f"+a = 1\n+url = {DSN[:kept]}{TRUNCATION_MARK}"))


def test_ordinary_text_stays_as_it_is() -> None:
    assert (
        mask_line("Error 111 connecting to redis-upstream:16380.")
        == "Error 111 connecting to redis-upstream:16380."
    )
    assert mask_line("connecting\u2026") == "connecting\u2026"
    assert short_line("x" * 5000, 10) == "x" * 9 + TRUNCATION_MARK
    assert mask_code("a\tb\r\nc") == "a\tb\nc"


def test_random_padding_sequences_and_cuts_never_show_a_secret() -> None:
    rng = random.Random(7)  # noqa: S311 - reproducible, not security
    for _ in range(600):
        secret, hidden = rng.choice([TOKEN, DSN]), rng.choice([*TERMINAL[:-2], "\u200b", "\u202e", "\0", ""])
        at = rng.randrange(len(secret))
        body = rng.choice([hidden + secret, secret[:at] + hidden + secret[at:], "url=" + hidden + secret])
        padding = rng.choice([" ", "x", "x ", "\u200b", "\n", "-"]) * rng.choice([0, 7, 60, 290, 790, 1980])
        text = padding + body + rng.choice(["", " end", "\n" + "y" * 2500])
        capped = text if len(text) <= MAX_MESSAGE_CHARS else text[: MAX_MESSAGE_CHARS - 1] + TRUNCATION_MARK
        shown = [mask_line(capped), mask_code(capped), short_line(text, 100), short_line(capped, 300)]
        assert not any(map(leaks, shown)), repr(text)
