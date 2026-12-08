"""Giao tiếp ESP32-S3 qua USB-CDC. Gửi 1 dòng JSON, chờ 'DONE' hoặc 'ERR:<lý do>'."""
import json
import logging

log = logging.getLogger(__name__)


class SerialESP32:
    def __init__(self, port, baud=115200, timeout_s=10):
        import serial
        self.ser = serial.Serial(port, baud, timeout=timeout_s)

    def send(self, cmd):
        """cmd = {"x","y","zone","grip","speed"}. Trả về (ok, lý do)."""
        self.ser.write((json.dumps(cmd) + "\n").encode())
        reply = self.ser.readline().decode(errors="replace").strip()
        log.info("esp32 -> %s", reply or "<timeout>")
        if reply == "DONE":
            return True, ""
        if reply.startswith("ERR:"):
            return False, reply[4:]
        return False, "timeout" if not reply else "bad reply: " + reply
