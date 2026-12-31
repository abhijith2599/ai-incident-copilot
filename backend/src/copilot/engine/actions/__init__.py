"""Actions: the fixed list, the offer to a person, the decision and what became of it.

Who calls what (the part about alerts, jobs and events is in `copilot.engine.incidents`):

| Contract | Written by | Called by | Login |
|---|---|---|---|
| `OptionBuilder` = `build_options` | 2c | worker 2a, the evaluation in P6 | none, it is pure |
| `ShopCatalogue` | 2c fills it | worker 2a | none |
| `ProposalStore.propose` | 2c | worker 2a, after `JobQueue.finish` | `copilot_worker` |
| `proposal_status` | here | 2b (list, decide), 2d (claim), the web app P8a through the api | none |
| `DecisionStore.decide` | 2b | api `POST /actions/{id}/decision` | `copilot_api` |
| `ExecutionStore` | 2d | executor | `copilot_executor` |
| `ShopControl` | 2d, on `demo/shoplite/shop_control` | executor | none |
| `Health` | `PrometheusHealth` | worker 2a (is it over? numbers of a proposal), executor 2d | none |

A proposal is stored and never changed. Its status is worked out by `proposal_status`:

    open -> approved -> claimed (an execution exists)
    open -> rejected | not_chosen | expired | withdrawn
    approved -> expired | withdrawn, if nobody claimed it before

An execution begins with the claim, without an outcome, and gets one `Outcome` once. A refusal is an execution
that has its outcome from the start.

The newest run of an incident is what `newest_run_id` in `incidents.models` selects; use it in every query.
Every new attempt of a job is a new run, so the options of an earlier run are withdrawn as soon as a later one
starts. A skipped job does not count: no model was asked, and the options of the run before it are valid
again.

The tables are in `actions.models`. Import everything else from here.
"""

from copilot.engine.actions.action import (
    FULL_COMMIT_PATTERN,
    SHA256_PATTERN,
    Action,
    ActionType,
    Address,
    FullCommit,
    Option,
    Proposal,
    ProposalContent,
    Release,
    Scan,
    ScanState,
    SettingName,
    Sha256,
    action_sha256,
    seal,
)
from copilot.engine.actions.build_options import build_options
from copilot.engine.actions.catalogue import catalogue_of, live_catalogue
from copilot.engine.actions.errors import (
    ActionFailedError,
    ActionImpossibleError,
    ActionNotFoundError,
    ActionNotOpenError,
    ActionOutdatedError,
)
from copilot.engine.actions.options import KnownDeploy, KnownSetting, OptionBuilder, ShopCatalogue
from copilot.engine.actions.shop import IMAGE_ID_PATTERN, ImageId, ShopControl, ShopState
from copilot.engine.actions.status import (
    REFUSALS,
    Outcome,
    ProposalFacts,
    ProposalStatus,
    proposal_status,
)
from copilot.engine.actions.stores import (
    AFTER_ACTION,
    EXECUTOR_IS_OFF_AFTER,
    HEARTBEAT_EVERY,
    PERSON_PATTERN,
    PROPOSAL_LIFETIME,
    ActionStore,
    Decision,
    DecisionRequest,
    DecisionStore,
    Execution,
    ExecutionStore,
    NewProposals,
    Person,
    ProposalStore,
)

__all__ = [
    "AFTER_ACTION",
    "EXECUTOR_IS_OFF_AFTER",
    "FULL_COMMIT_PATTERN",
    "HEARTBEAT_EVERY",
    "IMAGE_ID_PATTERN",
    "PERSON_PATTERN",
    "PROPOSAL_LIFETIME",
    "REFUSALS",
    "SHA256_PATTERN",
    "Action",
    "ActionFailedError",
    "ActionImpossibleError",
    "ActionNotFoundError",
    "ActionNotOpenError",
    "ActionOutdatedError",
    "ActionStore",
    "ActionType",
    "Address",
    "Decision",
    "DecisionRequest",
    "DecisionStore",
    "Execution",
    "ExecutionStore",
    "FullCommit",
    "ImageId",
    "KnownDeploy",
    "KnownSetting",
    "NewProposals",
    "Option",
    "OptionBuilder",
    "Outcome",
    "Person",
    "Proposal",
    "ProposalContent",
    "ProposalFacts",
    "ProposalStatus",
    "ProposalStore",
    "Release",
    "Scan",
    "ScanState",
    "SettingName",
    "Sha256",
    "ShopCatalogue",
    "ShopControl",
    "ShopState",
    "action_sha256",
    "build_options",
    "catalogue_of",
    "live_catalogue",
    "proposal_status",
    "seal",
]
