"""Failures of an operation on the shop."""


class ShopError(Exception):
    """The operation could not be completed."""


class RefusedError(ShopError):
    """The operation did not start, and nothing was changed."""


class BusyError(RefusedError):
    """Another run is in progress."""


class UnknownStateError(ShopError):
    """It failed once the change had begun: the container may or may not be replaced, so read it again."""


class SettingsMismatchError(ShopError):
    """The container has settings this checkout would not give it, so it was not replaced."""
