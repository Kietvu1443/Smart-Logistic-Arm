"""PlatformIO chạy file này trước khi build. Khi nạp, chọn đúng một cổng CH343, đọc bộ nhớ thật của bo mạch, hoặc dừng lại."""
import re

CH343 = "1A86:55D3"
MB = 1024 * 1024


def pick_port(ports, wanted=""):
    """ports: danh sách (tên cổng, hwid). Trả về (cổng, "") hoặc (None, lý do)."""
    found = [name for name, hwid in ports if CH343 in hwid.upper()]
    if wanted:
        return (wanted, "") if wanted in found else (None, f"{wanted} không phải mạch CH343 ({CH343}).")
    if not found:
        return None, "Không thấy mạch CH343. Cắm cáp USB vào cổng UART của board rồi thử lại."
    if len(found) > 1:
        return None, f"Có nhiều mạch CH343: {', '.join(found)}. Rút bớt, chỉ để lại board tay máy."
    return found[0], ""


def flash_size(text):
    """Bộ nhớ (MB) mà esptool đọc được từ chip, hoặc 0."""
    found = re.search(r"Detected flash size: (\d+)MB", text)
    return int(found[1]) if found else 0


def build_size(bootloader, partitions):
    """Bộ nhớ (MB) mà bản đã build cần: số ghi trong bootloader và chỗ kết thúc của phân vùng cuối, lấy số lớn hơn."""
    if len(bootloader) < 4 or bootloader[0] != 0xE9 or partitions[:2] != b"\xaa\x50":
        raise ValueError("Bản đã build bị hỏng.")
    rows = (partitions[i:i + 32] for i in range(0, len(partitions) - 31, 32))
    end = max(int.from_bytes(r[4:8], "little") + int.from_bytes(r[8:12], "little") for r in rows if r[:2] == b"\xaa\x50")
    return max(1 << (bootloader[3] >> 4), -(-end // MB))


def misfit(board, build):
    """Lý do không được nạp, hoặc ""."""
    if not board:
        return "Không đọc được bộ nhớ của bo mạch nên chưa nạp gì. Giữ BOOT, bấm RESET, thả BOOT rồi thử lại."
    if build > board:
        return f"Bản này cần bo {build} MB, bo đang cắm là Bo {board} MB. Chưa nạp gì."
    return ""


def check_board(source, target, env):
    """Chạy sau khi build, ngay trước khi ghi. Chỉ đọc chip."""
    import os
    import subprocess
    from pathlib import Path
    tool = os.path.join(env.PioPlatform().get_package_dir("tool-esptoolpy"), "esptool.py")
    read = subprocess.run([env.subst("$PYTHONEXE"), tool, "--chip", "esp32s3", "--port", env.subst("$UPLOAD_PORT"), "flash_id"],
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace", timeout=60)
    board = flash_size(read.stdout) if read.returncode == 0 else 0
    if not board:
        print(read.stdout)
    folder = Path(env.subst("$BUILD_DIR"))
    build = build_size((folder / "bootloader.bin").read_bytes(), (folder / "partitions.bin").read_bytes())
    why = misfit(board, build)
    if why:
        print("LỖI: " + why)
        return 1
    print(f"Bo {board} MB, nạp bản {build} MB.")


def main(env, targets):
    import sys
    if "upload" not in targets:
        return
    from serial.tools.list_ports import comports
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    port, why = pick_port([(p.device, p.hwid or "") for p in comports()], env.subst("$UPLOAD_PORT"))
    if port is None:
        print("LỖI: " + why)
        env.Exit(1)
    print(f"Nạp vào {port}. TẮT CÔNG TẮC V+ CỦA SERVO TRƯỚC KHI NẠP.")
    env.Replace(UPLOAD_PORT=port)
    env.AddPreAction("upload", check_board)


if "Import" in globals():
    Import("env")  # noqa: F821
    from SCons.Script import COMMAND_LINE_TARGETS
    main(env, COMMAND_LINE_TARGETS)  # noqa: F821
