# Kilo-Arm C4 Physical Teaching (Arduino IDE 2.3.11 Sketch)

Self-contained Arduino IDE 2.3.11 export of the frozen Kilo-Arm C4 physical teaching firmware (`firmware/mentor_physical_teaching/`).

- All 11 `.ino`, `.h`, and `.cpp` files in this folder are byte-for-byte copies from `firmware/mentor_physical_teaching/` and `firmware/old/mentor_control/`.
- **No custom compiler include flags (`-I...`) are required.**
- `phase3_primitives.cpp`, `controller.cpp`, `scale.cpp`, and `mentor_control.ino` are intentionally omitted so Arduino IDE compiles and links the exact same symbols as the frozen build.
- `firmware/mentor_physical_teaching/` remains untouched as the frozen reference.

## Required Software & Libraries

1. **Arduino IDE**: `2.3.11`
2. **Additional Boards Manager URL**:
   `https://espressif.github.io/arduino-esp32/package_esp32_index.json`
3. **Board Package**: **esp32 by Espressif Systems** version **`3.3.13`**
   *(Enforced at compile time by `static_assert(ESP_ARDUINO_VERSION == ESP_ARDUINO_VERSION_VAL(3, 3, 13))` in `kilo_arm_c4_physical_teaching.ino`.)*
4. **Library Manager**: **Adafruit PWM Servo Driver Library** (`3.0.3`, with dependency **Adafruit BusIO** `1.17.4`)

## Exact Arduino IDE Tools Menu Settings

Target FQBN: `esp32:esp32:esp32s3`

| Setting | Value | Notes |
| --- | --- | --- |
| **Board** | `ESP32S3 Dev Module` | Espressif `esp32` `3.3.13` |
| **Upload Speed** | `921600` | Drop to `460800` or `115200` if serial upload is unstable |
| **USB Mode** | `Hardware CDC and JTAG` | Default |
| **USB CDC On Boot** | `Disabled` | **Critical:** CH343 USB-UART bridge uses UART0 (`Serial`), not native USB CDC |
| **USB Firmware MSC On Boot** | `Disabled` | Default |
| **USB DFU On Boot** | `Disabled` | Default |
| **Upload Mode** | `UART0 / Hardware CDC` | Default |
| **CPU Frequency** | `240MHz (WiFi)` | Default |
| **Flash Mode** | `QIO 80MHz` | Default |
| **Flash Size** | `4MB (32Mb)` | Matches default `esp32:esp32:esp32s3` build |
| **Partition Scheme** | `Default 4MB with spiffs (1.2MB APP/1.5MB SPIFFS)` | Default |
| **Core Debug Level** | `None` | Default |
| **PSRAM** | `Disabled` | Default |
| **Arduino Runs On** | `Core 1` | Default |
| **Events Run On** | `Core 1` | Default |
| **Erase All Flash Before Sketch Upload** | `Disabled` | Default |
| **JTAG Adapter** | `Disabled` | Default |
| **Zigbee Mode** | `Disabled` | Default |
| **Port** | CH343 COM port (e.g. `COM12`) | Close any HMI / Serial Monitor before uploading |

## Preserved Hardware & Runtime Behavior

- **Serial**: `115200` baud on UART0 (`Serial`).
- **I2C / PCA9685**: Default `SDA = GPIO10`, `SCL = GPIO11`, address `0x40`, 50 Hz (`27000000` oscillator), 400 kHz I2C.
- **Boot safety**: Boots `C4:BOOT:INHIBITED` (never moves to Home or writes PWM on startup).
- **Joints & J5 Safety**:
  - `J0–J4`: `0–180°`, `1000–2000 µs`
  - `J5` (MG996R gripper): provisional `70–105°`, `500–2500 µs`, explicit `C4:J5VERIFY:0:0` verification gates (`COMMVERIFYJ5LIMITS` / `COMMVERIFYJ5POSE`) and `CalibrateJ5` (`1–2°` diagnostic jogs)
  - 1000 ms watchdog and `STOP` latch preserved identically.

## Manual Verify & Upload Procedure

1. Open `firmware/kilo_arm_c4_physical_teaching/kilo_arm_c4_physical_teaching.ino` in **Arduino IDE 2.3.11**.
2. Select all settings in the **Tools** menu table above.
3. Click **Verify** (checkmark) to confirm clean compilation with zero custom flags.
4. Before clicking **Upload**:
   - Disconnect/isolate external PCA9685 servo `V+` power.
   - Close any Web HMI or Serial Monitor currently holding the COM port.
   - If upload stalls at `Connecting...`, hold **BOOT**, tap **RST**, release **BOOT**, and retry.
5. After upload, open **Serial Monitor** at `115200` baud (Newline) and press **RST**. Verify boot output shows:
   - `C4:BOOT:PULSE:CH0` through `CH5`
   - `C4:J5VERIFY:0:0`
   - `C4:BOOT:INHIBITED`
