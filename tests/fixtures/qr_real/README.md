# Real QR Photo Fixtures (`tests/fixtures/qr_real/`)

Place real webcam or phone photographs of printed Kilo-Arm QR labels in this folder (`.png`, `.jpg`, `.jpeg`, or `.bmp`).

`tools/qr_benchmark.py` automatically detects images in this folder and reports them in a **separate `HARDWARE / REAL` section** — never mixed with synthetic fixture metrics.

## Optional `labels.json`

To score accuracy automatically on real photos, add an optional `labels.json` file in this directory:

```json
{
  "label_01_clean.jpg": {
    "expected_status": "VALID_QR",
    "expected_payload": "https://kiloarm.qd.je/p/PKG-000000000001",
    "branded": true
  },
  "label_02_blank.jpg": {
    "expected_status": "QR_NOT_FOUND",
    "branded": false
  },
  "label_03_wrong_host.jpg": {
    "expected_status": "INVALID_PAYLOAD",
    "branded": false
  }
}
```

If `labels.json` is absent or omits a filename, the benchmark still runs every decoder on the image and reports decode rate and latency without ground-truth scoring.
