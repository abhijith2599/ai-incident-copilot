"""Estimates how many tokens a request has, before anyone who could count them has seen it.

Too high costs a little room; too low lets a request through that the provider refuses.
"""

import json
from math import ceil
from typing import Final, NamedTuple

from copilot.engine.llm_gateway.contracts import ChatRequest
from copilot.engine.llm_gateway.registry import Provider


class _BytesPerToken(NamedTuple):
    data: float
    prose: float


# Measured with the tokenizer of gpt-oss: 2.5 to 2.7 characters per token for evidence, 4.6 for the prompt
# and 4.3 for the schema. Gemini counted 1.6 for a request with all three. Each figure here is lower.
_CAUTIOUS: Final = _BytesPerToken(data=1.5, prose=3.0)
_MEASURED: Final = {Provider.GROQ: _BytesPerToken(data=2.3, prose=3.5)}
_TOKENS_PER_MESSAGE: Final = 10  # role and separators


def estimate_input_tokens(provider: Provider, request: ChatRequest) -> int:
    """An upper estimate for the whole request: messages, a repair's text and the schema.

    System messages and the schema are our own prose. Everything else can hold evidence.
    """
    rates = _MEASURED.get(provider, _CAUTIOUS)
    prose = _size(json.dumps(request.json_schema, separators=(",", ":")))
    prose += sum(_size(message.content) for message in request.messages if message.role == "system")
    data = sum(_size(message.content) for message in request.messages if message.role != "system")
    return ceil(prose / rates.prose + data / rates.data) + _TOKENS_PER_MESSAGE * len(request.messages)


def _size(text: str) -> int:
    # Bytes, not characters: an emoji or a Chinese character can take several tokens.
    return len(text.encode("utf-8", errors="surrogatepass"))
