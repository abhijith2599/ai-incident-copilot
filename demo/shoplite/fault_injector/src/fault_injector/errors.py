"""Failures the command line reports without a traceback."""

from shop_control.errors import BusyError, RefusedError, ShopError

# The injector's failures and those of the shop it acts on are reported the same way.
InjectorError = ShopError


class OpenIncidentError(RefusedError):
    """An earlier incident has not been cleared yet."""


__all__ = ["BusyError", "InjectorError", "OpenIncidentError", "RefusedError"]
