"""Failures the command line reports without a traceback."""


class InjectorError(Exception):
    """The command could not be completed."""


class RefusedError(InjectorError):
    """The command did not start, and nothing was changed."""


class OpenIncidentError(RefusedError):
    """An earlier incident has not been cleared yet."""


class BusyError(RefusedError):
    """Another run is in progress."""
