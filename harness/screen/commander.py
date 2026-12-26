"""Select the opening commander through the Commander.Pick pipeline."""

import re
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from maa.tasker import Tasker
from PIL import Image, ImageDraw

from ..core.errors import CommanderMissing
from ..paths import STATIC
from .capture import OCR_RESOURCE, PC_RESOURCE
from .session import run as run_task

CARD_SLOTS = 6
# Grid portraits differ by client: (bundle, portrait diameter, size of the corner badge to mask).
CARD_BUNDLES = ((OCR_RESOURCE, 80, 30), (PC_RESOURCE, 72, 27))


def portrait_file(name: str) -> str:
    return f"{sha256(name.encode()).hexdigest()}.png"


def card_template(name: str) -> str:
    return "commander-card/" + portrait_file(name)


def available_portraits(names):
    return {name for name in names if (STATIC / "commander" / portrait_file(name)).is_file()}


def build_card_templates() -> None:
    """Write green-masked grid templates for each client bundle before the bundles load."""
    for source in sorted((STATIC / "commander").glob("*.png")):
        for bundle, size, badge in CARD_BUNDLES:
            target = bundle / "image" / "commander-card" / source.name
            if target.is_file() and target.stat().st_mtime_ns >= source.stat().st_mtime_ns:
                continue
            with Image.open(source) as original:
                card = original.convert("RGB").resize((size, size), Image.Resampling.LANCZOS)
            ImageDraw.Draw(card).rectangle((size - badge, 0, size - 1, badge - 1), fill=(0, 255, 0))
            target.parent.mkdir(parents=True, exist_ok=True)
            with TemporaryDirectory(dir=target.parent) as directory:
                pending = Path(directory) / target.name
                card.save(pending)
                pending.replace(target)


def preview_key(name: str) -> str:
    # Only the OCR text may omit quotes. Portraits and band lookup use the exact catalogue name.
    return re.sub(r"\s+", "", name).strip("“”\"'「」")


def shown_name(job, candidates: dict[str, str]) -> str:
    node = next(node for node in job.nodes if node.name == "Commander.PickCurrent")
    texts = [result.get("detail", {}).get("best", {}).get("text", "")
             for result in node.recognition.raw_detail if result.get("name") == "Commander.ExpectedName"]
    observed = texts[0] if texts else ""
    chosen = candidates.get(preview_key(observed))
    if not chosen:
        raise RuntimeError(f"Commander preview shows {observed}, outside {list(candidates.values())}")
    return chosen


def slot_of(node_name: str) -> int:
    return int(node_name.rsplit(".", 1)[1])


def select(tasker: Tasker, name: str, *, fallback_names: tuple[str, ...] = (),
           multiplayer: bool = False, resume: bool = False) -> dict:
    """Pick by priority: the requested name first, fallbacks in order, never a commander outside the list.
    Raises CommanderMissing when the grid ends without any of them.

    Each pass scans the grid for up to CARD_SLOTS candidates. A pass that starts at the top and
    reaches the list end proves those candidates absent; the list is rewound for the next batch.
    Joint matches drop a commander already taken and keep scanning from the current page.
    """
    if not name:
        raise ValueError("select requires the exact displayed commander name")
    remaining = list(dict.fromkeys((name, *fallback_names)))
    # On reconnect the scrollbar can be anywhere. A partial scan proves no absence.
    from_top = not resume
    while remaining:
        # A fallback on page one must not preempt the requested commander on a later page.
        pool = remaining[:1] if name in remaining else remaining
        cards = [candidate for candidate in pool if available_portraits((candidate,))][:CARD_SLOTS]
        preview = {preview_key(candidate): candidate for candidate in (pool[:1] if multiplayer else pool)}
        pattern = "|".join(map(re.escape, preview))
        override = {"Commander.ExpectedName": {"expected": f"^[“\"]?(?:{pattern})[”\"]?$"}}
        if multiplayer:
            # Other players can still be choosing when we reconnect at the grid.
            override["Commander.Pick"] = {"timeout": 45000, "rate_limit": 300}
            # The turn banner arrives before the dim overlay clears over the grid.
            override["Commander.GridEntry"] = {"all_of": ["Multi.StrategyTurn"], "timeout": 2500, "rate_limit": 200}
        for slot, candidate in enumerate(cards):
            override[f"Commander.Portrait.{slot}"] = {"template": card_template(candidate)}
            override[f"Commander.Card.{slot}"] = {"enabled": True}
            override[f"Commander.Taken.{slot}"] = {"enabled": multiplayer}
        job = run_task(tasker, "Commander.Pick", override)
        if job.finished("Commander.Submit"):
            card = next((node.name for node in job.nodes if node.name.startswith("Commander.Card.")), None)
            chosen = cards[slot_of(card)] if card else shown_name(job, preview)
            return {"commander": chosen, "submitted": True}
        if job.succeeded and job.last.startswith("Commander.Taken."):
            remaining.remove(cards[slot_of(job.last)])
            from_top = False
            continue
        if not job.finished("Commander.ListEnd"):
            raise RuntimeError(f"Commander grid stopped at {job.last or 'timeout'} while looking for {remaining}")
        if from_top:
            # Names without a portrait can only be taken from the preview checked at the first page.
            remaining = [candidate for candidate in remaining if candidate not in cards
                         and (candidate not in preview.values() or available_portraits((candidate,)))]
        if remaining and not run_task(tasker, "Commander.Rewind").succeeded:
            raise RuntimeError("Could not scroll the commander list back to the top")
        from_top = True
    raise CommanderMissing(f"No commander from {tuple(dict.fromkeys((name, *fallback_names)))} is available")
