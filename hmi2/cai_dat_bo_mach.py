"""Lưu cài đặt của cả hai tay từ bo mạch trước khi nạp phần mềm, rồi so lại sau khi nạp. Chỉ đọc, không gửi lệnh nào làm tay hay băng chạy.

  cai_dat_bo_mach.py luu   lưu vào cai_dat_<ngày giờ>.json và liệt kê bước nào trong bài đã dạy vượt giới hạn đã lưu
  cai_dat_bo_mach.py so    so bo mạch với file lưu gần nhất
"""
import json
import sys
import threading
import time
from pathlib import Path

from serial_link import SerialLink, list_serial_ports, open_serial

HERE = Path(__file__).resolve().parent
ARMS = {"arm1": ("Tay 1", ("Đế", "Vai", "Khuỷu", "Cổ tay", "Xoay", "Kẹp")), "arm2": ("Tay 2", ("Đế", "Vai", "Khuỷu", "Cổ tay", "Xoay", "Kẹp"))}
FIELDS = {"map": "Kênh", "min": "Nhỏ nhất", "max": "Lớn nhất", "home": "Home", "pmin": "Xung min", "pmax": "Xung max", "inv": "Đảo chiều", "done": "Đã cài"}
READ = {"arm1": ("GETCAL", "CAL:"), "arm2": ("A2:GETCAL", "A2:CAL:"), "scale": ("SCALE", "SCALE:")}


class Failed(Exception):
    pass


def read_board(port, opener=open_serial):
    """{fw, arm1, arm2, scale}. Thiếu bất kỳ phần nào thì báo lỗi, không lưu bản thiếu."""
    lines, came = [], threading.Condition()

    def on_line(line):
        with came:
            lines.append(line)
            came.notify_all()
    link = SerialLink(port, on_line, opener)

    def ask(number, command, start, tries=4):
        for _ in range(tries):  # bo mạch có thể đang khởi động
            link.send(f"@{number} {command}")
            end, head = time.monotonic() + 1, f"@{number} "
            with came:
                while time.monotonic() < end:
                    reply = next((l[len(head):] for l in lines if l.startswith(head)), None)
                    if reply is not None:
                        if reply.startswith(start):
                            return reply[len(start):]
                        raise Failed(f"Bo mạch trả lời {command}: {reply}")
                    came.wait(0.05)
        raise Failed(f"Bo mạch không trả lời {command}.")
    try:
        found = {"fw": ask(1, "HELLO", "HELLO:HMI2:")}
        for number, (key, (command, start)) in enumerate(READ.items(), 2):
            found[key] = json.loads(ask(number, command, start))
        found["scale"] = {k: found["scale"][k] for k in ("cal", "factor")}  # số cân thay đổi liên tục, không phải cài đặt
        return found
    finally:
        link.close()


def differences(old, new):
    found = []
    for key, (title, names) in ARMS.items():
        if len(old[key]["map"]) != len(new[key]["map"]):  # tay đã đổi loại: cài đặt cũ không còn dùng
            continue
        for field in sorted(set(old[key]) | set(new[key])):
            one, two = old[key].get(field), new[key].get(field)
            if one is None or two is None:
                found.append(f"{title}, {FIELDS.get(field, field)}: trước {one}, sau {two}")
            else:
                found += [f"{title}, {names[j]}, {FIELDS.get(field, field)}: trước {a}, sau {b}" for j, (a, b) in enumerate(zip(one, two)) if a != b]
    return found + [f"Cân, {k}: trước {old['scale'][k]}, sau {new['scale'][k]}" for k in old["scale"] if old["scale"][k] != new["scale"][k]]


def outside(path, cal, names):
    """Các bước trong file bài vượt giới hạn đã lưu trên bo mạch. Không sửa file."""
    if not path.exists():
        return []
    return [f"{item['name']}, bước {n}, {names[j]}: {step[j]}° ngoài {cal['min'][j]}-{cal['max'][j]}"
            for item in json.loads(path.read_text(encoding="utf-8"))["items"] for n, step in enumerate(item["steps"], 1)
            for j in range(min(len(step), len(cal["min"]))) if not cal["min"][j] <= step[j] <= cal["max"][j]]


def show(board):
    for key, (title, names) in ARMS.items():
        print(f"\n{title}")
        for j, name in enumerate(names[:len(board[key]["map"])]):
            print(f"  {name:7}" + "  ".join(f"{FIELDS[f]} {board[key][f][j]}" for f in FIELDS))
    print(f"\nCân: hệ số {board['scale']['factor']}, {'đã' if board['scale']['cal'] else 'CHƯA'} hiệu chỉnh")


def run(mode, folder=HERE, opener=open_serial, ports=list_serial_ports):
    found = [p["device"] for p in ports() if p["arm"]]
    if len(found) != 1:
        raise Failed("Không thấy đúng một bo mạch. Cắm cáp USB và đóng HMI.")
    saved = sorted(folder.glob("cai_dat_2*.json"))
    if mode == "so" and not saved:
        raise Failed("Chưa có file lưu trước khi nạp nên không so được.")
    board = read_board(found[0], opener)
    print(f"Phần mềm bo mạch: {board['fw']}")
    if mode == "luu":
        path = folder / time.strftime("cai_dat_%Y%m%d_%H%M%S.json")
        path.write_text(json.dumps(board, ensure_ascii=False, indent=1), encoding="utf-8")
        show(board)
        for name, key in (("bai.json", "arm1"), ("bai2.json", "arm2")):
            bad = outside(folder / name, board[key], ARMS[key][1])
            print(f"\n{name}: " + ("mọi bước nằm trong giới hạn." if not bad else "vượt giới hạn, cần dạy lại:\n  " + "\n  ".join(bad)))
        print(f"\nĐÃ LƯU: {path}")
        return True
    old = json.loads(saved[-1].read_text(encoding="utf-8"))
    print(f"So với {saved[-1].name} (phần mềm {old['fw']})")
    if old["fw"] == board["fw"]:
        print("CHÚ Ý: hai lần đọc cùng một bản phần mềm, có thể chưa nạp bản mới.")
    changed = differences(old, board)
    print("GIỐNG HẾT: cài đặt hai tay và cân không đổi." if not changed else "KHÁC NHAU, KHÔNG BẬT NGUỒN SERVO:\n  " + "\n  ".join(changed))
    return not changed


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        if sys.argv[1:] not in (["luu"], ["so"]):
            raise Failed("Dùng: cai_dat_bo_mach.py luu | so")
        sys.exit(0 if run(sys.argv[1]) else 1)
    except (Failed, OSError, ValueError, KeyError) as exc:
        print(f"THẤT BẠI: {exc}")
        sys.exit(2)
