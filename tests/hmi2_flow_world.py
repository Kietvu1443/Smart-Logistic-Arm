"""Thế giới giả cho luồng tự động: bài mẫu, cài đặt mẫu, và nối kiện giả của bo mạch với hai camera giả."""
import json
import os
import threading
import time
from pathlib import Path

from tests.hmi2_fake_board import FakeBoard

HOME = [95, 90, 180, 54, 82, 90]
CAL_HOME = [95, 90, 120, 90, 90, 70]
AREA_BASE = {"A": 30, "B": 15, "C": 1}


def pick(base=90, down=125):
    """Đứng trên kiện, hạ xuống, đóng kẹp, nhấc lên, xoay kiện ra khỏi hình camera."""
    return [[base, 95, 120, 90, 90, 70], [base, down, 120, 90, 90, 70], [base, down, 120, 90, 90, 100], [base, 95, 120, 90, 90, 100], [base - 40, 95, 120, 90, 90, 100]]


def drop(area):
    base = AREA_BASE[area]
    return [[base, 95, 120, 90, 90, 100], [base, 125, 120, 90, 90, 100], [base, 125, 120, 90, 90, 70], [base, 95, 120, 90, 90, 70]]


SEQUENCES = [{"name": f"gắp {s}", "steps": pick(down=d)} for s, d in (("vuong", 125), ("doc", 124), ("ngang", 123))] + \
            [{"name": f"thả {a}", "steps": drop(a)} for a in "ABC"]
ZONE = {"name": "Zone 1", "points": [[0.3, 0.1], [0.7, 0.1], [0.7, 0.9], [0.3, 0.9]]}
CONFIG = {"zones": [ZONE], "pick": {"Zone 1": {s: f"gắp {s}" for s in FakeBoard.SIDES}},
          "drop": {s: {a: f"thả {a}" for a in "ABC"} for s in FakeBoard.SIDES}}


def write_files(folder, config=CONFIG):
    folder = Path(folder)
    (folder / "bai.json").write_text(json.dumps({"speed": 100, "pause": 0, "items": SEQUENCES}), encoding="utf-8")
    (folder / "luong.json").write_text(json.dumps(config), encoding="utf-8")


def ready_board(board):
    """Tay đã bật và nằm ở Home, cân đã về 0."""
    board.cal["home"], board.angles = list(CAL_HOME), [float(a) for a in CAL_HOME]
    board.on, board.live = True, [True] * 6
    board.had_zero, board.zero_at, board.booted = 1, board.clock() - 5, board.clock() - 10
    return board


class World:
    """Ghi file cho hai tiến trình camera giả, theo vị trí kiện trên băng giả."""

    def __init__(self, board, path):
        self.board, self.path = board, Path(path)
        self.label, self.shape = "P001|HN", "vuong"
        self.closed = threading.Event()
        self.write()
        threading.Thread(target=self._loop, daemon=True).start()

    def write(self):
        box = self.board.box
        shown = self.label if box and box["at"] == "belt" and self.board.ir[0] else ""
        temp = self.path.with_suffix(".tmp")
        temp.write_text(json.dumps({"boxes": self.board.view(self.shape), "label": shown}), encoding="utf-8")
        try:
            os.replace(temp, self.path)
        except PermissionError:
            pass  # Windows: camera giả đang đọc file, lần sau ghi lại

    def _loop(self):
        while not self.closed.wait(0.04):
            self.write()

    def close(self):
        self.closed.set()
        time.sleep(0.1)
