"""The steps of a run."""

from copilot.engine.agent.nodes.collect import gather, triage
from copilot.engine.agent.nodes.diagnose import DIAGNOSE_NODE, diagnose
from copilot.engine.agent.nodes.report import report

__all__ = ["DIAGNOSE_NODE", "diagnose", "gather", "report", "triage"]
