from pathlib import Path
from shutil import which
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]


def test_hx711_window_and_confirmed_empty_tare(tmp_path):
    compiler = which("g++") or which("clang++")
    command = [compiler] if compiler else [sys.executable, "-m", "ziglang", "c++"]
    binary = tmp_path / "hx711_weight_window.exe"
    build = subprocess.run(
        command + [
            "-std=c++11", "-O1", "-UNDEBUG",
            "-I", str(ROOT / "firmware" / "old" / "hx711_test" / "src"),
            str(ROOT / "tests" / "hx711_weight_window.cpp"), "-o", str(binary),
        ],
        capture_output=True, text=True, timeout=60,
    )
    assert build.returncode == 0, build.stderr
    run = subprocess.run([str(binary)], capture_output=True, text=True, timeout=10)
    assert run.returncode == 0, run.stderr
