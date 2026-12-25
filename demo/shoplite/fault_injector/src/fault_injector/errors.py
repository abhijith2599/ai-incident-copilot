"""Failures the command line reports without a traceback."""


class InjectorError(Exception):
    """The command could not be completed."""


class OpenIncidentError(InjectorError):
    """An earlier incident has not been cleared yet."""
