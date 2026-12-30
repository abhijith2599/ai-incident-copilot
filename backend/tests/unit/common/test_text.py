import pytest

from copilot.common.text import plain_text


@pytest.mark.parametrize(
    ("hostile", "harmless"),
    [
        ("a\x00b", "ab"),
        ("\x1b[31mred\x1b[0m", "[31mred[0m"),
        ("safe\u202egnp.exe", "safegnp.exe"),
        ("two\r\nlines\tand a tab", "two lines and a tab"),
        ("half \ud800 pair", "half pair"),
        ("  Größe ≤ 5 µs, 日本  ", "Größe ≤ 5 µs, 日本"),
    ],
)
def test_text_keeps_only_what_can_be_shown(hostile: str, harmless: str) -> None:
    assert plain_text(hostile) == harmless
