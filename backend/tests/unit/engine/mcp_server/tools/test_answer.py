from copilot.engine.mcp_server.tools.answer import MAX_CHARS, Answer, fit


class _List(Answer):
    items: list[str]


def _build(items: list[str]) -> _List:
    return fit(lambda shown: _List(items=items[:shown]), len(items), target=500)


def test_everything_is_kept_when_it_fits() -> None:
    assert _build(["x"] * 5).items == ["x"] * 5
    assert _build([]).items == []


def test_as_many_whole_items_as_fit_are_kept() -> None:
    answer = _build(["x" * 97] * 50)
    assert answer.items == ["x" * 97] * 4
    assert len(answer.to_json()) <= 500


def test_one_large_item_may_pass_the_target_but_never_the_limit() -> None:
    assert len(_build(["x" * 2000, "y"]).items) == 1
    assert _build(["x" * MAX_CHARS]).items == []
