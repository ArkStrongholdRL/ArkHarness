"""Shared exceptions for model commands and live execution."""


class Stop(RuntimeError):
    """The current request cannot run with the available configuration or state."""


class Unsupported(Stop):
    """A decision whose executor is not wired yet."""


class CardNotConfirmed(RuntimeError):
    """A joint draft card was clicked but never confirmed, so nothing was chosen."""


class CommanderMissing(RuntimeError):
    """The commander grid ended without any accepted commander, so nothing was chosen."""


class Retry(RuntimeError):
    """Resume dispatch from a fresh screen observation."""


class HoldingsFundsChanged(Retry):
    """An uncommitted holdings scan spans two balances in the same round."""
