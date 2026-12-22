"""Kết nối UART tới ESP32-S3. Rút gọn từ serial_utils.py của mentor (arm_belt_2)."""
import threading

import serial
import serial.tools.list_ports


def list_serial_ports():
    """Các cổng COM đang có, bỏ qua cổng Bluetooth."""
    return [
        {"device": p.device, "description": p.description or p.device,
         "arm": "1A86:55D3" in (p.hwid or "").upper()}  # mạch CH343 trên bo mạch tay máy
        for p in serial.tools.list_ports.comports()
        if "BTHENUM" not in (p.hwid or "").upper()
    ]


def open_serial(port):
    # DTR/RTS nối với EN/BOOT: đặt mức trước khi mở để không reset board.
    ser = serial.Serial(port=None, baudrate=115200, timeout=0.1, write_timeout=1.0)
    ser.dtr = False
    ser.rts = False
    ser.port = port
    ser.open()
    return ser


class SerialLink:
    """Gửi từng dòng và gọi on_line cho mỗi dòng nhận. Lỗi đọc/ghi làm is_open = False."""

    def __init__(self, port, on_line, opener=open_serial):
        self.port = port
        self._on_line = on_line
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._serial = opener(port)  # ném lỗi nếu cổng bận hoặc không tồn tại
        self.is_open = True
        self._thread = threading.Thread(target=self._rx_loop, daemon=True)
        self._thread.start()

    def send(self, line):
        if not self.is_open:
            return False
        try:
            with self._lock:
                self._serial.write((line + "\n").encode("utf-8"))
                self._serial.flush()
            return True
        except Exception:
            self.is_open = False
            return False

    def close(self):
        self._stop.set()
        self.is_open = False
        if self._thread is not threading.current_thread():
            self._thread.join(timeout=1.0)
        try:
            self._serial.close()
        except Exception:
            pass

    def _rx_loop(self):
        buffer = b""
        while not self._stop.is_set():
            try:
                buffer += self._serial.read(256)
            except Exception:
                self.is_open = False
                return
            *lines, buffer = buffer.split(b"\n")
            buffer = buffer[-4096:]
            for raw in lines:
                line = raw.decode("utf-8", errors="replace").strip()
                if line:
                    self._on_line(line)
