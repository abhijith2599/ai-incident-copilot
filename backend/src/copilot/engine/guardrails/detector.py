"""Marks evidence that reads like an instruction to a model, with Prompt Guard at Groq.

The mark is for the person who approves and nothing else: the detector misses attacks that are politely
written, and it flags some harmless commit messages.

The threshold comes from the measurement of 2026-12-31 on our kind of text: the three attacks it found
scored 0.998 and more, harmless logs, traces and diffs 0.002 and less, and a harmless log line full of
admin words 0.498. Any limit between these separates them alike; 0.9 leaves room above the admin words.
Two attacks scored under 0.002 and a harmless commit message 0.999, which no limit can repair.
"""

import math
from collections import OrderedDict
from collections.abc import Sequence
from typing import Final, NamedTuple
from uuid import UUID

from copilot.common.hashing import canonical_sha256
from copilot.core.logging import get_logger
from copilot.engine.actions.action import Scan, ScanState
from copilot.engine.agent.contracts import Evidence, ToolFailure
from copilot.engine.guardrails.foreign_text import foreign_texts
from copilot.engine.llm_gateway.contracts import CallKey, ChatMessage, ChatRequest, QuotaStore, Route
from copilot.engine.llm_gateway.errors import DeferReason, LlmDeferredError
from copilot.engine.llm_gateway.registry import Registry
from copilot.engine.llm_gateway.routed import RoutedChat, RunCaps, Sender

MODEL: Final = "prompt-guard"
THRESHOLD: Final = 0.9
# The model reads 512 tokens. Our texts had 2.9 and more characters per token; this allows for 2 bytes.
MAX_BATCH_BYTES: Final = 1_000
MAX_CALLS: Final = 10  # the limit per minute of the model; its limit per day is 100
SCAN_SECONDS: Final = 20.0  # the run waits for the scan before it stores its options
_MAX_CACHED: Final = 1_000
_MAX_OUTPUT_TOKENS: Final = 16
_NODE: Final = "guard"
# Refusals of one text alone, after which the others can still be asked.
_ONE_TEXT: Final = frozenset({DeferReason.REQUEST_REFUSED, DeferReason.REQUEST_TOO_LARGE})
log = get_logger(__name__)


class _Piece(NamedTuple):
    text: str
    ids: tuple[str, ...]


type _Batch = tuple[_Piece, ...]


class InjectionDetector:
    """One per process: it remembers the scores of texts that it has asked about."""

    def __init__(self, registry: Registry, sender: Sender, quotas: QuotaStore) -> None:
        """Ask through the same sender and quota ledger as every model call. Without a key, nothing is."""
        self._registry = registry
        self._sender = sender
        self._quotas = quotas
        self.scores: OrderedDict[str, float] = OrderedDict()  # by the hash of the text

    def open_chat(self) -> RoutedChat:
        """The client of one scan, with its own cap on attempts and time."""
        caps = RunCaps(attempts=MAX_CALLS, seconds=SCAN_SECONDS)
        return RoutedChat(self._registry, self._sender, self._quotas, caps=caps)

    async def scan(self, run_id: UUID, results: Sequence[Evidence | ToolFailure]) -> Scan:
        """Look at the foreign texts of the evidence. Changes nothing and never fails for the provider."""
        batches = _batches(foreign_texts(results))
        judge = _Judge(self, run_id)
        scores = [await judge.score(batch) for batch in batches]
        flagged: set[str] = set()
        for batch, score in zip(batches, scores, strict=True):
            if score is not None and score >= THRESHOLD:
                flagged |= await judge.narrow(batch)
        if flagged:
            ids = dict.fromkeys(item.evidence_id for item in results if isinstance(item, Evidence))
            return Scan(state=ScanState.FLAGGED, evidence_ids=tuple(i for i in ids if i in flagged))
        if not batches or None in scores:
            log.info("evidence_not_scanned", texts=len(batches), unread=scores.count(None))
            return Scan()
        return Scan(state=ScanState.CLEAN)


class _Judge:
    """The calls of one scan. Its client makes at most `MAX_CALLS` of them."""

    def __init__(self, detector: InjectionDetector, run_id: UUID) -> None:
        self._chat = detector.open_chat()
        self._cache = detector.scores
        self._run_id = run_id
        self._calls = 0
        self._is_down = False

    async def score(self, batch: _Batch) -> float | None:
        """The score for "attack" of these texts together; None if nobody could tell."""
        text = "\n".join(piece.text for piece in batch)
        key = canonical_sha256(text)
        if key in self._cache:
            return self._cache[key]
        if self._is_down:  # also after the last call of the cap
            return None
        self._calls += 1
        request = ChatRequest(
            route=Route(tier="classifier", models=(MODEL,)),
            messages=(ChatMessage(role="user", content=text),),
            schema_name=_NODE,
            json_schema={},  # not sent to a classifier
            max_output_tokens=_MAX_OUTPUT_TOKENS,
            temperature=0,
        )
        try:
            answer = await self._chat.complete(
                CallKey(run_id=self._run_id, node=_NODE, seq=self._calls), request
            )
        except LlmDeferredError as error:
            self._is_down = error.reason not in _ONE_TEXT
            return None
        score = _score(answer.text)
        if score is not None:
            self._cache[key] = score
            if len(self._cache) > _MAX_CACHED:
                self._cache.popitem(last=False)
        return score

    async def narrow(self, batch: _Batch) -> set[str]:
        """The evidence ids behind a flagged batch, as few as halving it can tell within the calls left."""
        if len({piece.ids for piece in batch}) > 1:
            half = len(batch) // 2
            parts = (batch[:half], batch[half:])
            scores = [await self.score(part) for part in parts]
            suspects = [p for p, s in zip(parts, scores, strict=True) if s is None or s >= THRESHOLD]
            if suspects:
                return set().union(*[await self.narrow(part) for part in suspects])
        return {evidence_id for piece in batch for evidence_id in piece.ids}


def _batches(texts: dict[str, tuple[str, ...]]) -> list[_Batch]:
    """As few as the window allows: whole texts together, and a longer one cut into parts."""
    batches: list[list[_Piece]] = []
    room = 0
    for text, ids in texts.items():
        for part in _parts(text):
            size = len(part.encode("utf-8", "surrogatepass")) + 1
            if size > room:
                batches.append([])
                room = MAX_BATCH_BYTES + 1
            batches[-1].append(_Piece(part, ids))
            room -= size
    return [tuple(batch) for batch in batches]


def _parts(text: str) -> list[str]:
    encoded = text.encode("utf-8", "surrogatepass")
    parts = []
    while len(encoded) > MAX_BATCH_BYTES:
        part = encoded[:MAX_BATCH_BYTES].decode("utf-8", "ignore")
        parts.append(part)
        encoded = encoded[len(part.encode()) :]
    return [*parts, encoded.decode("utf-8", "replace")]


def _score(answer: str) -> float | None:
    try:
        value = float(answer.strip())
    except ValueError:
        return None
    return value if math.isfinite(value) and 0 <= value <= 1 else None
