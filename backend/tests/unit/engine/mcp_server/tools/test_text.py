import pytest

from copilot.engine.mcp_server.tools.text import MAX_NAME_CHARS, clean_code, clean_line, clean_name


@pytest.mark.parametrize(
    ("raw", "clean"),
    [
        ("a\x00b\x07c\x7f", "abc"),
        ("\x1b[31mred\x1b[0m", "red"),
        ("abc\u202egnp.exe\u202c", "abcgnp.exe"),
        ("zero\u200bwidth\ufeff\u2060", "zerowidth"),
        ("tag\U000e0041\U000e0042", "tag"),
        ("select\ufe0f\U000e0101or", "selector"),
        ("fill\u3164er\u2800", "filler"),
        ("lone\ud800surrogate", "lonesurrogate"),
        ("one\ntwo\r\n\tthree", "one two three"),
        ("Größe 漢字 \U0001f600", "Größe 漢字 \U0001f600"),
    ],
)
def test_invisible_characters_are_removed(raw: str, clean: str) -> None:
    assert clean_line(raw) == clean


def test_long_text_is_cut_with_a_mark() -> None:
    assert clean_line("x" * 1000, 10) == "x" * 9 + "…"
    assert len(clean_name("x" * 1000)) == MAX_NAME_CHARS


def test_code_keeps_its_layout_but_nothing_invisible() -> None:
    assert clean_code("if x:\n\treturn\u202e 1\r\n") == "if x:\n\treturn 1\n"


@pytest.mark.parametrize("line_break", ["\r", "\u2028", "\u2029", "\x85", "\x0c"])
def test_a_disputed_line_break_stays_visible_in_code(line_break: str) -> None:
    assert clean_code(f"# safe{line_break}drop()\n") == "# safe\u23cedrop()\n"
    assert clean_line(f"one{line_break}two") == "one two"


def test_secrets_are_masked() -> None:
    key = "gsk_" + "a1" * 15
    assert key not in clean_line(f"key={key}")
    assert key not in clean_code(f"key={key}")


def test_a_secret_cut_by_the_reading_limit_is_not_shown() -> None:
    hidden, secret = "\u200b" * 2390, "gsk_" + "a1" * 15
    assert "a1" not in clean_line(f"{hidden} {secret}")
