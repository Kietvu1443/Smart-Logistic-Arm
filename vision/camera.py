"""Nguồn ảnh: thư mục ảnh (sim) hoặc webcam."""
import glob
import os

import cv2


class ImageFolderCamera:
    def __init__(self, folder):
        exts = ("*.jpg", "*.jpeg", "*.png")
        self.files = sorted(f for e in exts for f in glob.glob(os.path.join(folder, e)))
        self.i = 0

    def read(self):
        """Trả về ảnh kế tiếp (lặp vòng), None nếu thư mục rỗng."""
        if not self.files:
            return None
        frame = cv2.imread(self.files[self.i % len(self.files)])
        self.i += 1
        return frame


class WebcamCamera:
    def __init__(self, index=0):
        self.cap = cv2.VideoCapture(index)

    def read(self):
        ok, frame = self.cap.read()
        return frame if ok else None

    def close(self):
        self.cap.release()
