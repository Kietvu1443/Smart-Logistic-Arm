"""Mở và tắt tiến trình camera YOLO, giữ khung hình mới nhất. Không quyết định gì: việc đó ở zones.py và flow.py."""
import json
import subprocess
import sys
import threading
import time
from pathlib import Path

import camera_setting

WORKER = [sys.executable, str(Path(__file__).with_name("yolo_worker.py"))]
UNWATCHED_S = 5   # không ai cần hình nữa thì tắt camera
OPENING_S = 60    # nạp mô hình YOLO lần đầu có thể lâu
FROZEN_S = 5
CLOSE_S = 3
ERRORS = {
    "none": "Không tìm thấy camera YOLO (USB {}). Cắm lại đúng camera đó rồi thử lại. Webcam khác không được dùng thay.",
    "model": "Thiếu file models/best_v2.pt nên chưa nhận dạng được kiện.",
    "busy": "Không mở được camera YOLO. Đóng ứng dụng khác đang dùng camera (Zoom, Teams, OBS) rồi thử lại.",
    "lost": "Mất hình từ camera YOLO. Kiểm tra cáp rồi thử lại.",
    "frozen": "Camera YOLO không phản hồi. Rút camera ra, cắm lại rồi thử lại.",
    "crash": "Phần nhận dạng YOLO dừng đột ngột. Thử lại.",
}


class Eye:
    def __init__(self, worker=WORKER, setting=camera_setting.FILE):
        self.worker, self.setting = worker, setting
        self.lock = threading.RLock()
        self.process = None
        self.jpeg, self.shot, self.error = b"", None, ""
        self.asked = self.heard = 0.0
        self.hold = False  # luồng đang quét QR: camera YOLO phải nhả ra, hai webcam chung hub USB

    def start(self):
        with self.lock:
            self.asked = time.monotonic()
            if self.process or self.hold:
                return
            self.error, self.jpeg, self.shot, self.heard = "", b"", None, time.monotonic()
            self.process = subprocess.Popen(self.worker, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            for job in (self._read, self._watch):
                threading.Thread(target=job, args=(self.process,), daemon=True).start()

    def stop(self, error="", process=None):
        with self.lock:
            if not self.process or process not in (None, self.process):
                return
            process, self.process = self.process, None
            self.jpeg, self.shot = b"", None
            camera = camera_setting.label(camera_setting.load(self.setting, "yolo_camera")) or "chưa chọn"
            self.error = error and ERRORS[error].format(camera)
        process.stdin.close()
        try:
            process.wait(CLOSE_S)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()

    def _watch(self, process):
        while self.process is process:
            now = time.monotonic()
            if now - self.asked > UNWATCHED_S:
                self.stop(process=process)
            elif now - self.heard > (FROZEN_S if self.shot else OPENING_S):
                self.stop("frozen", process)
            time.sleep(0.2)

    def _read(self, process):
        with process.stdout as pipe:
            while line := pipe.readline():
                info = json.loads(line)
                if "error" in info:
                    return self.stop(info["error"], process)
                jpeg = pipe.read(info["jpeg"])
                if len(jpeg) < info["jpeg"]:
                    break
                with self.lock:
                    if self.process is not process:
                        return
                    self.heard = time.monotonic()
                    # began: lúc bắt đầu xử lý khung hình, để không dùng hình chụp trước khi tay máy dừng
                    self.jpeg = jpeg
                    self.shot = {"boxes": info["boxes"], "size": info["size"], "ms": info["ms"],
                                 "number": self.shot["number"] + 1 if self.shot else 1, "began": self.heard - info["ms"] / 1000}
        self.stop("crash", process)

    def latest(self):
        """Khung hình mới nhất, hoặc None. Hỏi đều đặn thì camera mới tiếp tục chạy."""
        self.asked = time.monotonic()
        return self.shot
