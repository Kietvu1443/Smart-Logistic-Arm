# HX711 bench test

Standalone test for a 20 kg load cell + HX711: checks wiring, prints raw counts and grams, finds the calibration factor. Two PlatformIO envs:

| Env | Board | HX711 DT | HX711 SCK | Status |
|-----|-------|----------|-----------|--------|
| `esp32dev` (default) | ESP32 DevKit V1 | GPIO18 | GPIO19 | Bench-tested, calibrated (factor 102.3) |
| `esp32-s3-devkitc-1` | ESP32-S3 DevKit | GPIO15 | GPIO16 | Calibrated (factor 99.7130, 230 g reference) |

Pins are set per env via `build_flags` in `platformio.ini`; `src/main.cpp` falls back to 18/19.

## Wiring

HX711 runs on **3.3 V logic**: VCC to 3V3 (never 5 V), GND to the common GND of the ESP32.

| HX711 | ESP32 DevKit V1 | ESP32-S3 |
|-------|-----------------|----------|
| VCC   | 3V3    | 3V3    |
| GND   | GND    | GND (common) |
| DT    | GPIO18 | GPIO15 |
| SCK   | GPIO19 | GPIO16 |

| Load cell wire | HX711 |
|----------------|-------|
| Red            | E+    |
| Black          | E-    |
| White          | A-    |
| Green          | A+    |

### ESP32-S3 pin check

Against `docs/So_do_chan_dau_noi_ARM.docx`: robot uses GPIO8/9 (black gripper I2C), GPIO10/11 (white gripper I2C), GPIO2/4 (BTS7960), GPIO5/6 (encoder), GPIO19 (LM393). GPIO15/16 are not used there, and are not strapping (0, 3, 45, 46), native USB (19, 20), flash/PSRAM (26-37), UART0 (43, 44) or JTAG (39-42) pins.

## Build / upload / monitor

```
pio run                               # esp32dev (default)
pio run -e esp32-s3-devkitc-1         # ESP32-S3
pio run -e esp32-s3-devkitc-1 -t upload --upload-port COMx
pio device monitor -b 115200 -p COMx
```

If `pio` is not on PATH, use `C:\Users\tuank\.platformio\penv\Scripts\pio.exe` instead.

## ESP32-S3: check before the first upload

Not verified yet, confirm on the real board:

1. **Board variant**: read the module marking (e.g. `ESP32-S3-WROOM-1-N8` / `-N16R8`). The env uses the generic `esp32-s3-devkitc-1` (8 MB flash, no PSRAM), which is enough for this test on either.
2. **USB port**: `Serial` is UART0 by default in this env, which only shows up on a USB-to-UART bridge port (CP210x/CH340 in Device Manager). If the board is connected through the native USB port (shows as "USB JTAG/serial debug unit" / USB CDC), add `-DARDUINO_USB_CDC_ON_BOOT=1` to the S3 `build_flags`, otherwise nothing prints.

## ESP32-S3 test procedure

1. Power everything off. Servo, conveyor (BTS7960) and relay power stay off; this firmware only touches GPIO15/16.
2. Check wiring: VCC 3V3, GND common, DT GPIO15, SCK GPIO16.
3. Do the checks in the section above, then upload and open the monitor at 115200.
4. Boot should print `HX711 DT=GPIO15 SCK=GPIO16`, the recalibration warning, `Tared`, then the help.
5. Empty scale: values should hover near `grams: 0`. Send `r` and note the raw value.
6. Calibrate (see below) with a known weight, then check the reading with 2-3 different weights and after removing them (back to ~0).

## Calibration

Required after moving to the ESP32-S3; the 102.3 factor from the DevKit V1 setup is only a starting value.

1. Empty scale, send `t` (tare).
2. Place a known weight, e.g. 1000 g.
3. Send `c 1000`.
4. Copy the printed factor into `-DCALIBRATION_FACTOR=...f` under that board's env in `platformio.ini` (each env has its own value; DevKit V1 stays 102.3). On the S3 also remove `-DNEEDS_RECALIBRATION=1`, then rebuild and upload.

`c` is guarded. It is rejected, and the previous factor kept, when there was no tare since boot, the load signal is under `MIN_CAL_DELTA_COUNTS` (default 2000 counts), or two consecutive averages differ by more than max(`STABLE_TOL_COUNTS` = 200, 1% of the signal). On rejection it prints `Calibration rejected: <reason>. Factor unchanged: <f>`. Both limits can be overridden with `build_flags`.

The active factor is reported as `Factor: <f> provisional|validated`: at boot, after an accepted `c`, and on `f`. It is provisional when the build has `NEEDS_RECALIBRATION`, and validated otherwise or after an accepted `c`. A `c` result lives in RAM only until it is copied into `platformio.ini`.

Send `r` for one raw averaged reading and `f` for the active factor; any other input prints help. `python tools/scale_monitor_gui.py` gives a GUI that walks through these steps.

## Calibration results

| Env | Factor (counts/g) | Reference weight | Date | Notes |
|-----|-------------------|------------------|------|-------|
| `esp32dev` | 102.3 | 223 g (measured 222–226 g) | before 2026-12-11 | DevKit V1 bench calibration, unchanged |
| `esp32-s3-devkitc-1` | 99.7130 | 230 g (phone) | 2026-12-11 | Accepted by the firmware guard (`c 230`, via the Scale Monitor GUI) |

ESP32-S3 measurements (2026-12-11, 10 samples per reading, 10 SPS):

| Check | Expected | Measured |
|-------|----------|----------|
| Calibration load signal (GUI live delta) | ≥ 2000 counts (guard) | +22,997 counts |
| Reference 230 g (phone), after calibration | 230 g | 229.7–230.5 g |
| Empty scale | 0 g | −0.5 to +0.6 g |
| Apple Watch 33 g | 33 g | 35.0–35.4 g (+2.0 to +2.4 g) |

- The firmware's own delta is 99.7130 × 230 ≈ 22,934 counts. That's 63 counts (0.3%) under the GUI figure, because the GUI averages the last 3 streamed readings while `c` takes 2 fresh averages.
- The light-load error on the 33 g watch (about +2 g) isn't explained yet. It could be noise, drift since the tare, or an inexact reference mass.
- Baseline drift of about 1,000 counts (~10 g) over several minutes was seen earlier in the session. Tare before weighing.
- Still pending: repeatability (load/unload cycles) and accuracy at higher loads.

An earlier 223 g attempt, before the guard and with the old unguarded firmware, gave a meaningless factor of 0.6233 because the load cell wasn't taking the load (signal of only 78 counts). The guard now rejects that case.

## Troubleshooting

- **"HX711 not found, check wiring"**: DT/SCK swapped or loose, or no power on VCC.
- **Negative grams when loaded**: A+/A- swapped. Calibrating with `c` gives a negative factor that fixes the sign, or swap White/Green.
- **Updates ~1x/s, not every 200 ms**: HX711 defaults to 10 SPS, so 10 samples take ~1 s. Tie RATE high for 80 SPS (~125 ms per reading).
- **ESP32-S3 prints nothing**: wrong USB port for `Serial`, see "check before the first upload".
