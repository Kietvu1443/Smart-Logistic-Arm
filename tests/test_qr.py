import cv2
import numpy as np
from qr.decoder import decode_qr, parse_payload, zone_for_origin

MAP = {"HN": "A", "HCM": "B", "DN": "C"}


def make_qr(text):
    img = cv2.QRCodeEncoder.create().encode(text)
    return cv2.copyMakeBorder(cv2.resize(img, None, fx=4, fy=4, interpolation=cv2.INTER_NEAREST),
                              20, 20, 20, 20, cv2.BORDER_CONSTANT, value=255)


def test_decode_roundtrip():
    assert decode_qr(make_qr("P001|HN")) == "P001|HN"


def test_decode_blank_fails():
    assert decode_qr(np.full((200, 200), 255, np.uint8)) == ""


def test_parse():
    assert parse_payload("P001|HN") == ("P001", "HN")
    for bad in ("", "P001", "a|b|c", "|HN"):
        assert parse_payload(bad) is None


def test_zone():
    assert zone_for_origin("HCM", MAP) == "B"
    assert zone_for_origin("XX", MAP) is None
