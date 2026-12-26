"""Read the useful parts out of a Python traceback."""

import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from functools import lru_cache
from typing import Final

from copilot.engine.telemetry.limits import MAX_APP_FRAMES, MAX_MESSAGE_CHARS
from copilot.engine.telemetry.models import LogRecord

EXCEPTION_ATTRIBUTE: Final = "exception"
APP_PACKAGES: Final = frozenset({"shoplite"})  # installed next to the libraries, so the path alone can't tell
_HEADER_RE = re.compile(r"(?: *\+ Exception Group )?Traceback \(most recent call last\):")
_GROUP_MARGIN_RE = re.compile(r" {2,40}\| ")
# Python writes one of these, between empty lines, before the traceback of a chained exception.
_CHAIN_LINES: Final = frozenset(
    {
        "During handling of the above exception, another exception occurred:",
        "The above exception was the direct cause of the following exception:",
    }
)
# Every pattern is matched against one line and has bounded repeats, so hostile text cannot blow it up.
_FRAME_RE = re.compile(r'  File "([^"]{1,400})", line (\d{1,7}), in (\S{1,200})')
_TYPE_RE = re.compile(r"[A-Za-z_][\w.<>]{0,200}")  # "<" and ">" for "<locals>"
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

    An exception's own text is untrusted. It follows the raised line, and nothing in it is read, unless it
    imitates a whole chained traceback, separator included: no reader could tell that from a real one.
    """
    lines = text.split("\n")
    starts = [0, *(index for index in range(3, len(lines)) if _is_chained_header(lines, index))]
    blocks = [lines[start:end] for start, end in zip(starts, [*starts[1:], None], strict=True)]
    parsed = [found for block in blocks if (found := _parse_block(block))]
    if not parsed:
        return None
    # The last exception is the one that escaped; an earlier one is its cause and may hold our only frames.
    frames = next((found.app_frames for found in reversed(parsed) if found.app_frames), ())
    return replace(parsed[-1], app_frames=frames)


def _is_chained_header(lines: Sequence[str], index: int) -> bool:
    if _HEADER_RE.fullmatch(lines[index]) is None:
        return False
    return lines[index - 1] == lines[index - 3] == "" and lines[index - 2] in _CHAIN_LINES


def _parse_block(lines: Sequence[str]) -> Traceback | None:
    """One exception: an optional header, the frames, then the raised line, which ends what is read."""
    body = lines[1:] if _HEADER_RE.fullmatch(lines[0]) else lines
    ours: list[str] = []
    for raw in body:
        line = _GROUP_MARGIN_RE.sub("", raw, count=1).rstrip("\r")
        if line and not line[0].isspace():
            return _raised(line, ours)
        frame = _FRAME_RE.match(line)
        if frame and (path := _app_path(frame[1])):
            ours.append(f"{path}:{frame[2]} {frame[3]}")
    return None


def _raised(line: str, app_frames: Sequence[str]) -> Traceback | None:
    match = _TYPE_RE.match(line)
    if match is None or line[match.end() : match.end() + 1] not in ("", ":"):
        return None
    return Traceback(match[0], line[:MAX_MESSAGE_CHARS], tuple(app_frames[: -MAX_APP_FRAMES - 1 : -1]))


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
