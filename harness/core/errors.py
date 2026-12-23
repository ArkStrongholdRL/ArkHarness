"""Shared exceptions for model commands and live execution."""


class Stop(RuntimeError):
    """The current request cannot run with the available configuration or state."""


class Unsupported(Stop):
    """A decision whose executor is not wired yet."""


class Retry(RuntimeError):
    """Resume dispatch from a fresh screen observation."""


class HoldingsFundsChanged(Retry):
    """An uncommitted holdings scan spans two balances in the same round."""
