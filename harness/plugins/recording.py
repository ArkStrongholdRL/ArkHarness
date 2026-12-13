"""Save boss clips independently of model inference and OBS."""
import json
import logging
import time

LOG = logging.getLogger(__name__)


class BossClips:
    def __init__(self, log_dir, start_clip):
        self.log_dir = log_dir
        self.start_clip = start_clip
        self.key = self.finish = None

    def on_event(self, event):
        data = event.data()
        phase = data.get("phase")
        if event.kind == "match_result" or data.get("battleEnded"):
            self.close()
        elif event.kind == "boss_timing" and phase == "end":
            self.close()
        elif (event.kind == "boss_timing" and phase == "start"
              or phase == "battle" and data.get("acting") and data.get("observed") and data.get("leader")):
            key = event.game, event.round
            if self.key == key:
                return
            self.close()
            self.key = key
            directory = self.log_dir / f"game{event.game:02d}"
            directory.mkdir(parents=True, exist_ok=True)
            self.path = directory / f"boss-r{event.round}-{time.time_ns()}.mp4"
            try:
                self.finish = self.start_clip(self.path)
            except Exception as error:
                self.report("failed", error)
                return
            self.report("started")

    def close(self):
        finish, self.finish = self.finish, None
        if finish is not None:
            try:
                finish()
            except Exception as error:
                self.report("failed", error)
                return
            self.report("saved")

    def report(self, status, error=None):
        game, rnd = self.key
        row = dict(t=time.time(), game=game, round=rnd, file=self.path.name, status=status)
        if error is not None:
            row["error"] = str(error)
            LOG.error("Boss clip %s: %s", self.path, error)
        with (self.path.parent / "recordings.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")
