"""What the executor would do with the oldest approval, for `--dry-run`."""

from copilot.engine.actions import Proposal
from copilot.executor.journal import Journal
from copilot.executor.messages import DESCRIPTIONS, REASONS, ExecutorMessages
from copilot.executor.runner import ActionRunner, LockedShop


async def preview(journal: Journal, shop: LockedShop, runner: ActionRunner) -> str:
    """One sentence. Only reads, and holds the lock meanwhile, so that it sees a shop at rest."""
    proposal = await journal.next_approved()
    if proposal is None:
        return ExecutorMessages.NOTHING_APPROVED
    with shop.lock():
        finding = await runner.look(proposal)
    action = _describe(proposal)
    if finding.refusal is None:
        return ExecutorMessages.WOULD_DO.format(action=action)
    return ExecutorMessages.WOULD_REFUSE.format(action=action, reason=REASONS[finding.refusal])


def _describe(proposal: Proposal) -> str:
    shown = proposal.action.model_dump() | {"restored_value": proposal.restored_value}
    return DESCRIPTIONS[proposal.action.type].format(**shown)
