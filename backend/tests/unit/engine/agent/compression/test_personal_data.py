"""E-mail addresses and public IP addresses in the rendered evidence."""

import pytest

from copilot.engine.agent.compression.personal_data import masked
from tests.unit.engine.agent.compression.samples import errors, group, shown


def test_the_same_value_gets_the_same_placeholder() -> None:
    text = masked("jo@mail.example asked, Jo@Mail.example again, al@mail.example once")

    first, again, other = (word for word in text.split() if word.startswith("<email-"))
    assert first == again != other
    assert "@" not in text


@pytest.mark.parametrize("value", ["8.8.8.8", "2a00:1450:4001:80b::200e"])
def test_public_addresses_are_replaced(value: str) -> None:
    found = masked(f"refused {value}.")

    assert value not in found
    assert found.startswith("refused <ip-")
    assert found.endswith(">.")


def test_an_address_before_a_colon_is_replaced() -> None:
    found = masked("connect to 2a00:1450:4001:80b::200e: refused")

    assert found.startswith("connect to <ip-")
    assert found.endswith(">: refused")


@pytest.mark.parametrize(
    "text",
    [
        "10.1.2.3 127.0.0.1 192.168.0.9 172.18.0.4 ::1 fe80::1",
        "8.8.8.8:443 [2a00:1450:4001:80b::200e]:443",
        "redis-upstream:16379 redis://user:secret@cache.example.com:6379/0",
        "redis://user:secret@cache.example.com/0",
        "at 10:02:00 on 2026-12-01T10:02:00Z, version 2.48.0 and v1.2.3.4",
        "+@router.get -@pytest.mark.asyncio image@sha256:abc shoplite@1.2.3",
        "value 0.000000104 ratio 1.5.2 app/a.py:12",
    ],
)
def test_what_a_diagnosis_needs_stays(text: str) -> None:
    assert masked(text) == text


def test_the_model_never_sees_them() -> None:
    item = errors("web", group("login of jo@mail.example from 8.8.8.8 failed"))

    found = shown(item)

    assert "jo@mail.example" not in found.text
    assert "8.8.8.8" not in found.text
    assert not any("jo@mail.example" in line for entry in found.shown for line in entry.excerpts)


def test_no_half_address_is_left_where_a_long_text_is_cut() -> None:
    found = shown(errors("web", group("x" * 385 + " jo@mail.example")))

    assert "jo@" not in found.text
