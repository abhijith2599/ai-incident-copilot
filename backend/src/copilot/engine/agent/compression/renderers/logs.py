"""Single log lines."""

from copilot.engine.agent.compression.answers import LogLine, LogsView
from copilot.engine.agent.compression.blocks import Answer, Block, Facts, Rank, Unit
from copilot.engine.agent.compression.scene import Scene
from copilot.engine.agent.compression.text import clock, code_word, name, quoted
from copilot.engine.agent.compression.titles import title


def log_errors(answer: Answer[LogsView], scene: Scene) -> Block:
    """The lines in order of time."""
    view, service = answer.view, answer.service or ""
    units = []
    for line in view.lines:
        address = scene.full_address(service, line.upstream) if line.upstream else None
        units.append(
            Unit(
                text=_line(line, address, scene),
                rank=Rank.USEFUL,
                kind=f"log lines of {name(service)}",
                facts={answer.id: Facts.of(service, calls=address)},
            )
        )
    return Block(
        title=f"{title(answer, scene.start)}: {_amount(view)}",
        ids=(answer.id,),
        about=Facts.of(service),
        units=tuple(units) or (Unit(text="", rank=Rank.USEFUL, kind="log lines"),),
        asked_by_model=answer.item.request.asked_by_model,
    )


def _amount(view: LogsView) -> str:
    if view.matched is not None:
        return f"{len(view.lines)} of {view.matched} matching lines"
    if view.matched_at_least is not None:
        return f"{len(view.lines)} of at least {view.matched_at_least} matching lines"
    return f"{len(view.lines)} lines"


def _line(line: LogLine, address: str | None, scene: Scene) -> str:
    words = [clock(line.at, scene.start), code_word(line.level), quoted(line.message)]
    named = {
        "error": line.error,
        "exception": line.exception,
        "detail": line.detail,
        "at": line.app_frame,
        "upstream": address,
        "status": line.http_status,
    }
    words += [f"{key} {quoted(value)}" for key, value in named.items() if value]
    return f" {' '.join(words)}"
