"""One way to hash JSON values, so that equal content always gets the same digest."""

import hashlib
import json

from pydantic import JsonValue


def canonical_sha256(value: JsonValue) -> str:
    """SHA-256 of `value` as compact JSON with sorted keys.

    Escaped to ASCII, because a lone surrogate, which a model can produce, has no UTF-8 form.
    """
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
    return hashlib.sha256(text.encode("ascii")).hexdigest()
