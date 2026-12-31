"""Failures of an operation on the shop."""


class ShopError(Exception):
    """The operation could not be completed."""


class RefusedError(ShopError):
    """The operation did not start, and nothing was changed."""


class BusyError(RefusedError):
    """Another run is in progress."""


class SettingsMismatchError(ShopError):
    """The container has settings this checkout would not give it, so it was not replaced."""
