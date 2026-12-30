# HX711 bench test

Standalone test for a 20 kg load cell + HX711: checks wiring, prints raw counts and grams, finds the calibration factor. Two PlatformIO envs:

| Env | Board | HX711 DT | HX711 SCK | Status |
|-----|-------|----------|-----------|--------|
| `esp32dev` (default) | ESP32 DevKit V1 | GPIO18 | GPIO19 | 101.5964 counts/g measured in the December 16 retest |
| `esp32-s3-devkitc-1` | ESP32-S3 DevKit | GPIO15 | GPIO16 | Calibrated (factor 99.7130, 230 g reference) |

The classic target uses `src/classic.cpp`. The S3 target uses `src/main.cpp` and its GPIO build flags.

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
pio run -e esp32dev
pio run -e esp32dev -t upload --upload-port COMx
pio device monitor -b 115200 -p COMx
```

If `pio` is not on PATH, use `C:\Users\tuank\.platformio\penv\Scripts\pio.exe` instead.

## Classic ESP32 serial protocol

Use 115200 baud and terminate commands with a newline. The board reports raw readings at boot. With the platform visibly empty, send `t` to enable weight reporting. Tare is session-local, so repeat it after a reset. The firmware loads the calibration factor from the `hx711-bench` Preferences namespace and seeds a missing or invalid value with **101.5964 counts/g**. A successful `c <grams>` saves its replacement to NVS before using it. `f` reports the active factor and its source.

| Command | Result |
|---|---|
| `t` | Manual tare. Confirm the platform is empty before sending. |
| `c <grams>` | Calibrate after tare with a known mass up to 20,000 g. Rejects a weak or unstable signal. |
| `r` | Print a fresh average of ten raw conversions. |
| `f` | Print the active factor and whether it came from NVS or the build fallback. |
| `e` | Confirm the platform is empty and request one automatic tare correction. Leave the platform untouched until the result prints. |
| `j` | Print one JSON status line. |

Each rolling-window entry is a ten-conversion average. Configure the window length with `HX711_STABILITY_SAMPLES` (default 5, range 2–60) and its peak-to-peak limit with `HX711_STABILITY_SPAN_G` (default 2.0 g) under `esp32dev`. At the bench sample rate, the default window fills in about five seconds.

`e` requires a prior manual tare and a full, stable window within ±3 g of both the current zero and the last manual zero. The firmware then checks a fresh window before applying one correction. Motion outside the stability limit, leaving the zero band, or a sensor fault cancels the request. The last manual zero bounds cumulative adjustment. A steady reading alone supplies no evidence that the platform is empty.

For a serial client, read newline-delimited output and parse the JSON line following `j`. Human-readable readings and messages also arrive on the same port.

```json
{"version":1,"sensor_health":"ok","tared":true,"stable":true,"auto_tare_pending":false,"raw_counts":-241894,"weight_g":0.42,"calibration_factor":101.5964,"calibration_source":"nvs","window_samples":5,"window_size":5}
```

The example illustrates the format. `sensor_health` can be `starting`, `ok`, `timeout`, `data_stuck_low`, or `saturated`. Raw counts and weight are `null` when the sensor is unhealthy or starting. Weight is also `null` until manual tare, and `stable` requires a healthy sensor, a tare, and a full window inside the span limit. A client should require all three conditions before acting on a settled weight. Sensor health covers the conversion path and cannot establish the mechanical condition of the mount.

## Classic ESP32 bench retest — 2026-12-16

Physical retest of the repaired 20 kg load cell and HX711 on COM6 (ESP32-D0WD-V3 rev 3.1, GPIO18/19), using the pre-finalization bench firmware. Target ±5 g for settled measurements.

| Check | Measured | Verdict |
|---|---|---|
| Connectivity | `r` returned −241,882 counts | PASS |
| Zero stability and tare | Offset −241,937 counts. First eight empty readings spanned 107 counts, or −0.6 to +0.5 g at the original factor. | PASS |
| Calibration, 223 g | 101.5964 counts/g, 22,656-count delta, 45 counts between the two calibration averages. Eight verification readings ranged from 222.9 to 223.4 g. | PASS |
| Accuracy, 500 g | 10 settled readings averaged 504.05 g, absolute error **4.05 g**. Range 503.5–504.5 g. | PASS |
| Repeatability, five 500 g cycles | Loaded means 502.72, 502.74, 503.06, 503.18, and 503.00 g. Absolute errors 2.72–3.18 g, 0.46 g span between means. Unloaded range −2.9 to −1.4 g. | PASS |
| Zero drift | 66 readings over 60.66 s. Range −2.6 to −1.2 g, +0.1 g net drift, 1.2 g maximum excursion from the first reading. | PASS |

Cycle statistics use five readings starting six seconds after each load or unload transition. The earlier accuracy trace reached 506.9 g before the settled window. The masses were supplied by the operator. Accuracy at other loads, full 20 kg capacity, and long-term drift remain unverified.

Raw serial log, local and Git-ignored: [`.pio/retest-20261216-182920/serial.log`](.pio/retest-20261216-182920/serial.log).

## Finalized firmware verification — 2026-12-16

PlatformIO built and flashed `esp32dev` on COM6 and verified the flash hashes. The first observed boot printed `NVS calibration seeded`. After a second reset, the board printed `NVS calibration loaded`, and `j` confirmed a factor of 101.5964 counts/g from NVS, sensor health `ok`, raw counts −242,159, `tared:false`, `stable:false`, and `weight_g:null`.

The platform could not be confirmed empty for this follow-up. Manual and automatic tare were deferred on the board. The native rolling-window regression covered one-shot auto-tare, rejection of a stable load outside the zero band, cancellation on movement, and cancellation on reset of the sampling window. The desktop suite passed 217 tests.

Reboot serial log, local and Git-ignored: [`.pio/final-verification-20261216/serial.log`](.pio/final-verification-20261216/serial.log).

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

For the ESP32-S3 bench build, calibrate after moving the sensor to that board. Use the `esp32-s3-devkitc-1` environment for its build and upload.

1. Empty scale, send `t` (tare).
2. Place a known weight, e.g. 1000 g.
3. Send `c 1000`.
4. Copy the printed factor into `-DCALIBRATION_FACTOR=...f` under the S3 environment in `platformio.ini`. If `-DNEEDS_RECALIBRATION=1` is present in that environment, remove it, then rebuild and upload.

`c` is guarded. It is rejected, and the previous factor kept, when there was no tare since boot, the load signal is under `MIN_CAL_DELTA_COUNTS` (default 2000 counts), or two consecutive averages differ by more than max(`STABLE_TOL_COUNTS` = 200, 1% of the signal). On rejection it prints `Calibration rejected: <reason>. Factor unchanged: <f>`. Both limits can be overridden with `build_flags`.

The active factor is reported as `Factor: <f> provisional|validated`: at boot, after an accepted `c`, and on `f`. It is provisional when the build has `NEEDS_RECALIBRATION`, and validated otherwise or after an accepted `c`. A `c` result lives in RAM only until it is copied into `platformio.ini`.

Send `r` for one raw averaged reading and `f` for the active factor; any other input prints help. `python tools/scale_monitor_gui.py` gives a GUI that walks through these steps.

## Calibration results

| Env | Factor (counts/g) | Reference weight | Date | Notes |
|-----|-------------------|------------------|------|-------|
| `esp32dev` (historical) | 102.3 | 223 g (measured 222–226 g) | before 2026-12-11 | Superseded by the December 16 retest above |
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
