"""What a person should look at first to confirm or refute the diagnosis. Never a command and never a fix."""

from collections.abc import Sequence
from typing import Final

from copilot.engine.agent.compression.answers import Deploy
from copilot.engine.agent.contracts import AlertFacts, Category, Diagnosis, Hypothesis

_BY_CATEGORY: Final = {
    Category.CONFIGURATION: "Compare the settings of {place} with the last ones that worked.",
    Category.NETWORK: "Measure the connection of {place} from both ends.",
    Category.FAILING_DEPENDENCY: "Look at the state and the logs of {place} itself.",
    Category.CONNECTION_POOL: "Compare the open connections of {place} with their limit.",
    Category.MEMORY: "Compare the memory of {place} with its limit, and look for a kill by the system.",
    Category.CPU: "Look at what uses the CPU of {place}, and at its limit.",
    Category.TRAFFIC: "Compare the traffic to {place} with the same time on other days.",
    Category.UNKNOWN: "Read the logs of {place} around the first failure.",
}
_CHANGE: Final = "Read the whole change {commit} of {service}, and check whether it is what fails."
_NO_DEPLOY: Final = "Ask who works on {service} what changed: no deploy of it was found."
_DEPLOYS_UNKNOWN: Final = "Look up the last deploy of {service}: the list of deploys was not available."
_NO_DIAGNOSIS: Final = (
    "Start with the logs of {service} from the time before the alert: there is no diagnosis."
)


def next_check(alert: AlertFacts, diagnosis: Diagnosis | None, deploys: Sequence[Deploy] | None) -> str:
    """One sentence. `deploys` is None when nobody can tell what was deployed."""
    if diagnosis is None or not diagnosis.hypotheses:
        return _NO_DIAGNOSIS.format(service=alert.service)
    first = diagnosis.hypotheses[0]
    if first.category is Category.CODE_CHANGE:
        return _about_change(first, alert, deploys)
    connection = f"{first.component} to {first.target}"
    return _BY_CATEGORY[first.category].format(place=connection if first.target else first.component)


def _about_change(first: Hypothesis, alert: AlertFacts, deploys: Sequence[Deploy] | None) -> str:
    if deploys is None:
        return _DEPLOYS_UNKNOWN.format(service=first.component)
    own = [d for d in deploys if d.service == first.component and d.deployed_at <= alert.starts_at]
    if not own:
        return _NO_DEPLOY.format(service=first.component)
    last = max(own, key=lambda deploy: deploy.deployed_at)
    return _CHANGE.format(commit=last.commit, service=last.service)
