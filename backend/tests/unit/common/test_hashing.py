import pytest

from copilot.common.hashing import canonical_sha256


def test_order_of_keys_does_not_matter_and_order_of_items_does() -> None:
    assert canonical_sha256({"a": 1, "b": [1, 2]}) == canonical_sha256({"b": [1, 2], "a": 1})
    assert canonical_sha256([1, 2]) != canonical_sha256([2, 1])


def test_digest_is_the_same_on_every_machine() -> None:
    # Committed recordings depend on it: if this changes, all of them are stale.
    digest = "e6c4b5a4ef3160db671efc22b28ef9a7ee2f4ab7d83a9c32c7755231373309a3"
    assert canonical_sha256({"text": "é\n", "n": 0.5, "none": None}) == digest


def test_half_a_surrogate_pair_can_be_hashed() -> None:
    assert canonical_sha256("\ud800") != canonical_sha256("\ud801")


def test_numbers_without_a_json_form_are_refused() -> None:
    with pytest.raises(ValueError, match="JSON compliant"):
        canonical_sha256(float("nan"))
