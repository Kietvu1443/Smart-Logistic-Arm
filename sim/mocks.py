"""Đồ giả cho chế độ --sim (cùng giao thức với ESP32 thật)."""
import logging

log = logging.getLogger(__name__)


class MockESP32:
    def __init__(self, fail_with=None):
        self.fail_with = fail_with   # vd "stall" -> trả ERR:stall
        self.sent = []

    def send(self, cmd):
        self.sent.append(cmd)
        log.info("mock esp32 got %s", cmd)
        if self.fail_with:
            return False, self.fail_with
        return True, ""
