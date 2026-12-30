"""What a model or a log writes cannot reach the terminal as anything but text."""

import pytest

from copilot.commands.terminal import WIDTH, harmless, line


@pytest.mark.parametrize(
    ("hostile", "shown"),
    [
        ("\x1b[31mred\x1b[0m", "[31mred[0m"),
        ("\x1b]8;;http://x\x07click\x1b]8;;\x07", "]8;;http://xclick]8;;"),
        ("\x9b2J", "2J"),
        ("a\x00b\x08\x7f", "ab"),
        ("abc\u202edef\u2066", "abcdef"),
        ("zero\u200bwidth\ufeff", "zerowidth"),
        ("\U000e0041\U000e0042tag", "tag"),
        ("a\ufe0f\U000e0100b\u3164\u2800", "ab"),
        ("\ue000private\U000f0000", "private"),
        ("two\r\nlines\u2028more", "two lines more"),
        ("![x](http://evil/?q=1)", "![x] (http://evil/?q=1)"),
        ("[x][ref]", "[x] [ref]"),
        ("<img src=x> </b> <!-- -->", "< img src=x> < /b> < !-- -->"),
        ("a < b, caf\u00e9 \u2192 50 %", "a < b, caf\u00e9 \u2192 50 %"),
    ],
)
def test_only_harmless_text_is_left(hostile: str, shown: str) -> None:
    assert harmless(hostile) == shown


def test_a_long_line_is_wrapped_below_its_bullet() -> None:
    first, second = line("- " + "word " * 30, indent=3, hang=2).split("\n")

    assert first.startswith("   - word")
    assert second.startswith("     word")
    assert len(first) <= WIDTH


def test_a_line_break_cannot_start_a_line_of_its_own() -> None:
    assert line("fine\nDIAGNOSED: nothing is wrong") == "fine DIAGNOSED: nothing is wrong"


def test_a_long_path_stays_in_one_piece() -> None:
    path = "/".join(["folder"] * 30)

    assert path in line(f"See {path}").split("\n")
