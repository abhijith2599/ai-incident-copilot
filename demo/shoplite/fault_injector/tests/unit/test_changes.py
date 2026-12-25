import pytest

from fault_injector.changes import CHANGES
from fault_injector.constants import Service
from fault_injector.errors import InjectorError
from tests.unit.conftest import SHOPLITE


@pytest.mark.parametrize("service", Service)
def test_versions_rotate_on_the_current_source(service: Service) -> None:
    change = CHANGES[service]
    text = original = (SHOPLITE / change.file).read_text("utf-8")
    seen = set()
    for _ in change.versions:
        text = change.next_version(text)
        seen.add(text)
    assert text == original
    assert len(seen) == len(change.versions)


def test_missing_line_is_an_error() -> None:
    with pytest.raises(InjectorError, match="no longer has"):
        CHANGES[Service.GATEWAY].next_version("something else")
