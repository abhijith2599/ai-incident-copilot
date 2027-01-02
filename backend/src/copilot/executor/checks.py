"""When an approved action must not be done any more, and how one that was tried has ended."""

from copilot.engine.actions import Action, ActionType, Outcome, Proposal, ShopState


def refusal(proposal: Proposal, state: ShopState, *, is_healthy: bool) -> Outcome | None:
    """Why the action must not be done now; None if it may be.

    Args:
        proposal: What was approved.
        state: What runs now.
        is_healthy: The shop works already.
    """
    if _is_outdated(proposal, state):
        return Outcome.REFUSED_STALE
    if is_healthy:
        return Outcome.REFUSED_RECOVERED
    # The person was shown a value. If the files of the shop say another one by now, nobody approved that.
    if state.restored_value != proposal.restored_value or state.is_altered is False:
        return Outcome.REFUSED_IMPOSSIBLE
    return None


def _is_outdated(proposal: Proposal, state: ShopState) -> bool:
    action = proposal.action
    if action.service is None:
        return False
    started = state.container_started_at
    # Somebody replaced, restarted or stopped the container after the data that the diagnosis is based on.
    return (
        state.commit != action.from_commit
        or not state.is_running
        or started is None
        or started > proposal.as_of
    )


def outcome_of(action: Action, before: ShopState, after: ShopState) -> Outcome:
    """How an action that was tried has ended, by what runs now and never by what the command said."""
    if _is_done(action, before, after):
        return Outcome.SUCCEEDED
    return Outcome.FAILED if after == before else Outcome.UNKNOWN


def _is_done(action: Action, before: ShopState, after: ShopState) -> bool:
    if action.type is ActionType.RESET_CONNECTION:
        return after.is_altered is False
    is_new = (
        before.container_started_at is not None
        and after.container_started_at is not None
        and after.container_started_at > before.container_started_at
    )
    commit = action.to_commit if action.type is ActionType.ROLLBACK_SERVICE else action.from_commit
    return is_new and after.is_running is True and after.commit == commit and not after.is_altered
