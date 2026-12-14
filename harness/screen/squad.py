"""Read a solo squad entrance once, then submit the chosen positions as one sequence."""
from maa.custom_recognition import CustomRecognition

from ..core.errors import Stop
from .native import Frame, MIN_NAME_SCORE, completed_data
from .read import clean
from .session import run, task_recognition


def center(row):
    x, y, w, h = row.box
    return [x + w // 2, y + h // 2]


class SquadEntrance(CustomRecognition):
    def __init__(self, eligible):
        super().__init__()
        self.names = {clean(name): name for name in eligible}

    def analyze(self, context, argv):
        frame = Frame(context, argv.image)
        if not frame.hit("Lifecycle.Squad"):
            return None
        ready = frame.rows("Entry.ReadyButton")
        if len(ready) != 1:
            return None
        positions = {}
        for row in frame.rows("Entry.SquadName1", expected=[".+"]):
            name = self.names.get(clean(row.text))
            if name and row.score >= MIN_NAME_SCORE:
                positions[name] = center(row) if name not in positions else None
        return self.AnalyzeResult(tuple(ready[0].box), {
            "confirm": center(ready[0]), "positions": {n: p for n, p in positions.items() if p},
        })


def read_candidates(tasker, eligible):
    with task_recognition(tasker, "ArkSquad", SquadEntrance(eligible)):
        result = run(tasker, "Entry.DraftSquad")
    if result.finished("Screen.PrepHud"):
        return None
    page = completed_data(result.nodes, "Entry.DraftCandidates")
    if not result.finished("Entry.DraftCandidates") or not page:
        raise Stop(f"Squad entrance unavailable at {result.last}")
    page["positions"] = dict(sorted(page["positions"].items(), key=lambda item: item[1]))
    return page


def submit_squad(tasker, page, picks):
    targets = [page["positions"][name] for name in picks] + [page["confirm"]]
    nodes = [f"Entry.DraftPick{i}" for i in range(len(picks))] + ["Entry.DraftConfirm"]
    override = {
        node: dict(action="Click", target=point, pre_delay=0, post_delay=350 if node == nodes[-1] else 250,
                   max_hit=1, next=nodes[i + 1:i + 2])
        for i, (node, point) in enumerate(zip(nodes, targets))
    }
    result = run(tasker, nodes[0], override)
    if not result.finished(nodes[-1]):
        raise Stop(f"Squad selection stopped at {result.last}")
