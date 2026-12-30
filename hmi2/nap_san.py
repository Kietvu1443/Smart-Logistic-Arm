"""Nạp bản phần mềm dựng sẵn trong firmware/nap_san, không build lại. Nút "Cài phần mềm bo mạch" gọi file này.

Kiểm tra SHA-256 và cỡ bộ nhớ trước khi ghi. Không ghi vùng 0x9000-0xDFFF nên cài đặt hai tay trên bo mạch còn nguyên.
"""
import hashlib
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "firmware"))
from detect_port import build_size, flash_size, misfit, pick_port

FOLDER = HERE / "firmware" / "nap_san"
PARTS = (("0x0", "bootloader.bin"), ("0x8000", "partitions.bin"), ("0xe000", "boot_app0.bin"), ("0x10000", "firmware.bin"))


def problem(folder):
    """Lý do không được dùng bộ file này, hoặc ""."""
    wanted = dict(reversed(line.split()) for line in (folder / "SHA256.txt").read_text(encoding="utf-8").splitlines() if line.strip())
    for _, name in PARTS:
        if hashlib.sha256((folder / name).read_bytes()).hexdigest() != wanted.get(name):
            return f"File {name} bị hỏng hoặc đã bị thay. Giải nén lại gói."
    return ""


def main(wanted, run=subprocess.run, ports=None):
    if ports is None:
        from serial.tools.list_ports import comports
        ports = [(p.device, p.hwid or "") for p in comports()]
    port, why = pick_port(ports, wanted)
    why = why or problem(FOLDER)
    if not why:
        tool = [sys.executable, "-u", "-m", "esptool", "--chip", "esp32s3", "--port", port]
        read = run(tool + ["flash_id"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace", timeout=60)
        if read.returncode:
            print(read.stdout)
        board = flash_size(read.stdout) if read.returncode == 0 else 0
        build = build_size(*((FOLDER / name).read_bytes() for name in ("bootloader.bin", "partitions.bin")))
        why = misfit(board, build)
    if why:
        print("LỖI: " + why)
        return 1
    print(f"Bo {board} MB, nạp bản {build} MB.", flush=True)
    files = [part for address, name in PARTS for part in (address, str(FOLDER / name))]
    return run(tool + ["--baud", "460800", "write_flash", "-z", "--flash_mode", "keep", "--flash_freq", "keep", "--flash_size", "keep", *files]).returncode


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main(*sys.argv[1:2] or [""]))
