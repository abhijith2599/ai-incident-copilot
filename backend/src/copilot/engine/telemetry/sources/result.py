"""Result of a capped fetch."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Fetched[T]:
    """Rows a source returned; `truncated` means the source holds more than `items`."""

    items: list[T]
    truncated: bool = False
