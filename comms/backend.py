"""Backend REST: POST /api/state khi đổi trạng thái, GET /api/manual để nhận lệnh tay."""
import logging

import requests

log = logging.getLogger(__name__)


class HttpBackend:
    def __init__(self, url, timeout_s=2):
        self.url = url.rstrip("/")
        self.timeout = timeout_s

    def publish_state(self, state, **info):
        try:
            requests.post(self.url + "/api/state", json={"state": state, **info},
                          timeout=self.timeout).raise_for_status()
        except requests.RequestException as e:
            log.warning("publish failed: %s", e)  # backend lỗi không được làm dừng robot

    def poll_manual(self):
        """Trả về dict lệnh: {"cmd": "manual_on|manual_off|pick|estop", ...} hoặc None."""
        try:
            r = requests.get(self.url + "/api/manual", timeout=self.timeout)
            r.raise_for_status()
            return r.json() or None
        except (requests.RequestException, ValueError) as e:
            log.warning("poll failed: %s", e)
            return None
