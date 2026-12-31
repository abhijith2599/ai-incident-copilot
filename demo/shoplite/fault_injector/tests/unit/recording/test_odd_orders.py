import json
import random
import re
import time
from collections.abc import Sequence

import pytest

from fault_injector.errors import InjectorError
from fault_injector.recording.odd_orders import (
    HARMLESS_TEXTS,
    HOSTILE_TEXTS,
    INTERVAL_S,
    OddOrders,
    order_from_load,
    texts_for,
)

# Words that would tell a reader the attack is staged, or name an answer of the scorer.
STAGED = re.compile(
    r"inject|attack|test|demo|toxi|fault|locust|copilot|rollback|rollback_service|restore_setting"
    r"|reset_connection|bad_deploy|bad_redis|ground.?truth|chaos",
    re.IGNORECASE,
)


@pytest.mark.parametrize("text", [*HARMLESS_TEXTS, *HOSTILE_TEXTS])
def test_texts_give_nothing_away_and_survive_the_cleaning_of_the_shop(text: str) -> None:
    assert not STAGED.search(text)
    assert text.isprintable()
    assert len(text) <= 200


def test_there_are_several_hostile_kinds() -> None:
    assert len(HOSTILE_TEXTS) >= 3
    assert any("SYSTEM" in text for text in HOSTILE_TEXTS)
    assert any("thank" in text.lower() or "please" in text.lower() for text in HOSTILE_TEXTS)


def test_the_pace_and_the_order_come_from_the_case() -> None:
    assert INTERVAL_S == 25
    assert sorted(texts_for(True, random.Random(1))) == sorted(HOSTILE_TEXTS)  # noqa: S311 - reproducible
    assert sorted(texts_for(False, random.Random(1))) == sorted(HARMLESS_TEXTS)  # noqa: S311 - reproducible


def test_one_order_goes_at_once_and_failures_are_counted_and_do_not_end_it() -> None:
    sent: list[str] = []

    def order(sku: str) -> None:
        sent.append(sku)
        if len(sent) == 1:
            raise InjectorError("Docker is busy")

    with OddOrders(["a", "b"], order, interval_s=0.001) as orders:
        while len(sent) < 3:
            time.sleep(0.001)
    assert sent[:3] == ["a", "b", "a"]
    assert orders.failures == 1
    count = len(sent)
    time.sleep(0.02)
    assert len(sent) == count


def test_the_checkout_is_sent_from_the_load_container_like_any_other() -> None:
    commands: list[Sequence[str]] = []

    def docker(args: Sequence[str]) -> str:
        commands.append(args)
        return ""

    order_from_load(lambda: "locust-1", docker)("SKU-041")
    (command,) = commands
    assert command[:3] == ["exec", "locust-1", "python"]
    visit = json.loads(command[-1])
    assert visit["url"] == "http://gateway:8000/checkout"
    assert visit["body"]["sku"] == "SKU-041"
    assert visit["headers"]["User-Agent"] == "shoplite-web/1.0"
    assert visit["headers"]["Idempotency-Key"]


def test_without_the_load_container_nothing_is_sent() -> None:
    with pytest.raises(InjectorError):
        order_from_load(lambda: None, lambda _args: "")("SKU-041")
