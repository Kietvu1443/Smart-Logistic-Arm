"""Tập luồng tự động không cần phần cứng: bo mạch giả, kiện giả, hai tiến trình camera thật với hình vẽ sẵn.

Mở trang thử:  hmi2\\run_mo_phong.bat   hoặc   .venv\\Scripts\\python.exe tests\\hmi2_demo_flow.py [cổng] [--hai-tay]
Không mở cổng COM và không mở camera nào. Bài và cài đặt nằm trong thư mục tạm, mất khi đóng chương trình.
"""
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "hmi2")]

import scan
from eye import Eye
from server import Hmi, Refused, integer, serve
from tests import hmi2_flow_world as sim
from tests.hmi2_fake_board import FakeBoard


def main(port=8020, scenario="GIA-TOT"):
    with tempfile.TemporaryDirectory() as name:
        folder = Path(name)
        board = sim.ready_board(FakeBoard(scenario))
        sim.write_files(folder)
        world = sim.World(board, folder / "world.json")
        python, tests, file = sys.executable, ROOT / "tests", str(folder / "world.json")
        scanner = scan.Scanner([python, str(tests / "hmi2_fake_camera.py"), "--theo", file], labels=folder / "nhan.json")
        scanner.set_weight("P001|HN", 100)
        eye = Eye([python, str(tests / "hmi2_fake_yolo.py"), file])
        app = Hmi(folder, lambda _: board.open(), lambda: [{"device": "GIA", "description": "Bo mạch giả", "arm": True}], scanner=scanner, eye=eye)

        def play(body):
            if body.get("op") == "put":
                if body.get("shape") not in board.SIDES:
                    raise Refused("Hình dạng không hợp lệ.")
                world.shape = body["shape"]
                board.put_box(float(integer(body.get("grams"), 1, 5000, "Khối lượng")), body.get("slip") is True)
            elif body.get("op") == "move":
                if not board.box or board.box["at"] != "scale":
                    raise Refused("Đặt kiện giả lên cân trước.")
                board.move_to_belt()
            elif body.get("op") == "take":
                board.take_box()
        app.flow.sim = play
        app.flow.sim_boxes = [{"name": name, "grams": grams, "shape": "vuong", "slip": slip}
                              for name, grams, slip in (("Kiện đúng cân", 100, False), ("Kiện sai cân", 150, False), ("Kiện sẽ gắp trượt", 100, True))]
        app.act("start", {})
        try:
            serve(app, port)
        finally:
            world.close()


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main(*(int(a) for a in sys.argv[1:] if a.isdigit()), scenario="GIA-HAI-TAY" if "--hai-tay" in sys.argv else "GIA-TOT")
