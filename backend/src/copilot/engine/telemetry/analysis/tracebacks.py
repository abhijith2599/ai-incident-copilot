"""Read the useful parts out of a Python traceback."""

import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Final

from copilot.engine.telemetry.limits import MAX_APP_FRAMES, MAX_TRACEBACK_CHARS
from copilot.engine.telemetry.models import LogRecord

EXCEPTION_ATTRIBUTE: Final = "exception"
APP_PACKAGES: Final = frozenset({"shoplite"})  # installed next to the libraries, so the path alone can't tell
_HEADER: Final = "Traceback (most recent call last):"
# Both patterns are matched against one line and have bounded repeats, so hostile text cannot blow them up.
_FRAME_RE = re.compile(r' {2,8}File "([^"]{1,400})", line (\d{1,7}), in (\S{1,200})')
_TYPE_RE = re.compile(r"[A-Za-z_][\w.]{0,200}")
_PACKAGES_RE = re.compile(r"(?:site|dist)-packages/")
_STDLIB_RE = re.compile(r"/lib/python\d")
_ABSOLUTE_RE = re.compile(r"/|[A-Za-z]:[\\/]")


@dataclass(frozen=True, slots=True)
class Traceback:
    """The raised exception: its class, its first line of text and the deepest frames of our own code."""

    type: str
    line: str
    app_frames: tuple[str, ...]


def exception_text(record: LogRecord) -> str:
    """The traceback logged with a line, or an empty string."""
    text = record.attributes.get(EXCEPTION_ATTRIBUTE)
    return text if isinstance(text, str) else ""


@lru_cache(maxsize=64)  # a fault repeats the same few tracebacks thousands of times
def parse_traceback(text: str) -> Traceback | None:
    """Parse the last exception of a (chained) traceback; None when `text` is not one.

    `app_frames` runs from the deepest frame outwards, each as `file:line function`.
    """
    blocks = text[-MAX_TRACEBACK_CHARS:].split(_HEADER)
    raised = _raised_line(blocks[-1])
    match = _TYPE_RE.match(raised)
    if match is None or raised[match.end() : match.end() + 1] not in ("", ":"):
        return None
    # The last block is the exception that escaped; an earlier one is its cause and may hold our only frames.
    frames = next((found for block in reversed(blocks) if (found := _app_frames(block))), ())
    return Traceback(match[0], raised, frames)


def _raised_line(block: str) -> str:
    """The first line after the frames; an exception's text can continue on the lines below it."""
    return next((line.strip() for line in block.splitlines() if line and not line[0].isspace()), "")


def _app_frames(block: str) -> tuple[str, ...]:
    frames = [match.groups() for line in block.splitlines() if (match := _FRAME_RE.match(line))]
    ours = [f"{path}:{number} {name}" for file, number, name in frames if (path := _app_path(file))]
    return tuple(ours[: -MAX_APP_FRAMES - 1 : -1])


def _app_path(file: str) -> str | None:
    """The path of one of our own files, without its install folder; None for a library or built-in."""
    path = file.replace("\\", "/")
    packages = list(_PACKAGES_RE.finditer(path))
    if packages:
        inner = path[packages[-1].end() :]
        return inner if inner.partition("/")[0] in APP_PACKAGES else None
    if _STDLIB_RE.search(path) or not _ABSOLUTE_RE.match(path):
        return None
    return path
