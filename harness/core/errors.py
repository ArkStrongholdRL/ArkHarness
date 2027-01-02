"""Shared exceptions for model commands and live execution."""


class Stop(RuntimeError):
    """The current request cannot run with the available configuration or state."""


class Unsupported(Stop):
    """A decision whose executor is not wired yet."""


class CardNotConfirmed(RuntimeError):
    """A joint draft card was clicked but never confirmed, so nothing was chosen."""


class BoardReadMissed(RuntimeError):
    """A read-only look at the board did not finish. Reading it again is safe."""


class CommanderMissing(RuntimeError):
    """The commander grid ended without any accepted commander, so nothing was chosen."""


class SubmittedMoveRejected(Exception):
    """The device submitted a move that Core did not apply. Abandon the remaining inputs."""

    def __init__(self, message: str, source: str, destination: str):
        super().__init__(message)
        self.areas = sorted({source, destination})


class Retry(RuntimeError):
    """Resume dispatch from a fresh screen observation."""


class HoldingsFundsChanged(Retry):
    """An uncommitted holdings scan spans two balances in the same round."""
