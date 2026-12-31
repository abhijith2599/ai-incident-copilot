"""The webhook that Alertmanager calls: from a notification to an incident and a job for the worker."""

from copilot.features.alerts.router import router as alerts_router
from copilot.features.alerts.service import EventLogFactory

__all__ = ["EventLogFactory", "alerts_router"]
