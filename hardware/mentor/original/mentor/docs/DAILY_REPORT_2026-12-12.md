# Báo cáo Kỹ thuật Hàng ngày — 12/12/2026

**Dự án:** `arm_belt_2` (Hệ thống Robot Arm 6 DOF + Băng tải BTS7960 + YOLOv8 — Standalone Mentor System)  
**Thư mục làm việc:** `C:\Work\ArmTest\arm_belt_2`  
**Ngày báo cáo:** 2026-12-12 (Múi giờ: `+07:00`)  
**Phạm vi:** Thiết lập baseline phần cứng cho hệ thống gốc của mentor trước khi tích hợp vào Kilo-Arm; tuyệt đối không thay đổi thuật toán điều khiển, không tích hợp Kilo-Arm.

---

## 1. Session Objectives (Mục tiêu phiên làm việc)

| Hạng mục | Mục tiêu | Trạng thái |
| :--- | :--- | :--- |
| Chuẩn bị môi trường | Tạo Python `.venv`, cài dependencies từ `requirements.txt` + `esptool`, cài đặt `arduino-cli` + ESP32 core | **PASS** |
| Backup & Firmware | Sao lưu toàn bộ 16MB flash hiện có trên ESP32-S3 (`COM12`), biên dịch và nạp `robot_teaching_web.ino` gốc | **PASS** |
| Giao diện Web HMI | Chạy `server-detection-2.py`, nâng cấp UI `templates/robot_control.html` sang Application Shell chuẩn công nghiệp | **PASS** |
| Kiểm tra truyền thông UART | Kết nối `COM12 @ 115200`, xác minh `PING`, `GETMAP`, `GETHOME`, `GETPOS`, `BELT:STATUS` ở chế độ `MANUAL` | **PASS** |
| Kiểm tra từng khớp vật lý | Xác minh 6 servo (Base, Shoulder, Elbow, Wrist, Tool Rotate, Gripper) từng khớp một | **PARTIAL** (5/6 PASS; Gripper **FAIL** vật lý) |
| Xử lý sự cố Gripper & Nút Home | Chẩn đoán PCA9685 `CH7` qua `PCA:READ` / direct UART; sửa lỗi UI/backend nút `Về Home` | **PARTIAL** (UART/PCA9685 xác minh **PASS**; Gripper & `HOME` vật lý còn **PENDING**) |

---

## 2. Initial System State (Trạng thái hệ thống ban đầu)

- **Workspace:** `C:\Work\ArmTest\arm_belt_2` (không phải git repository).
- **Cổng nối tiếp phát hiện ban đầu:**
  - `COM12`: `USB-Enhanced-SERIAL CH343 (COM12)`, `USB VID:PID=1A86:55D3`, `SER=5565057148` (ESP32-S3).
  - `COM4`, `COM5`: Standard Serial over Bluetooth link (không dùng).
- **Thông số chip ESP32-S3 đọc qua `esptool v5.7.0 flash-id`:**
  - Chip: `ESP32-S3 (QFN56) (revision v0.1)`, 240 MHz, crystal `40MHz`, MAC `f4:12:fa:96:9e:44`.
  - Flash: `16MB` (`0x1000000`), `quad (4 data lines)`, `3.3V` (Manufacturer `c8`, Device `4018`).
- **Toolchain ban đầu:** `arduino-cli`, `esptool`, `pio` chưa có sẵn trong `PATH`; `_build/` cũ có timestamp `2026-11-04 15:58:30`, cũ hơn source `robot_teaching_web.ino` (`2026-11-05 12:13:03`).
- **Cấu hình ban đầu trên đĩa:**
  - `pca_map.json`: `[0, 1, 8, 3, 4, 5]` (trùng với `pcaChannel[6]` trong `robot_teaching_web.ino`).
  - `home.json`: `angles = [95, 90, 180, 54, 82, 50]`, `delay_ms = 0`.
  - `servo_limits.json`: Servo `0..4` `[0, 180]`, Servo `5` (Gripper) `[50, 150]`.

---

## 3. Firmware Backup, Compilation and Deployment (Sao lưu, biên dịch và nạp Firmware)

### 3.1. Tạo môi trường Python cô lập (`.venv`)
- Tạo bằng `uv venv .venv --python 3.12` (CPython `3.12.10`) và cài đặt `requirements.txt` + `esptool==5.7.0`.
- Xác minh import thành công: `ALL_IMPORTS_OK 2.15.0+cpu` (`flask`, `ultralytics`, `cv2`, `numpy`, `torch`, `serial`, `pandas`, `sklearn`, `joblib`, `esptool`).

### 3.2. Backup toàn bộ 16MB Flash ESP32-S3 (Verified)
- **Lệnh thực thi:**
  ```powershell
  .venv\Scripts\python.exe -m esptool --port COM12 --baud 460800 read-flash 0x0 0x1000000 C:\Work\ArmTest\arm_belt_2\backups\esp32s3_com12_backup.bin
  ```
- **Kết quả:** `Read 16777216 bytes from 0x00000000 in 398.0 seconds (337.2 kbit/s)`.
- **Lệnh khôi phục (Restoration Procedure):**
  ```powershell
  .venv\Scripts\python.exe -m esptool --port COM12 --baud 460800 write-flash 0x0 C:\Work\ArmTest\arm_belt_2\backups\esp32s3_com12_backup.bin
  ```

### 3.3. Biên dịch & Nạp Firmware gốc (Verified)
- Cài đặt `arduino-cli` (`v1.6.0`).
- Thử biên dịch trên `esp32:esp32@4.0.0` gặp lỗi tương thích do ESP-IDF 6/core 4.0 bỏ header cũ:
  `robot_teaching_web.ino:165:10: fatal error: driver/pcnt.h: No such file or directory`.
- Hạ cấp xuống **`esp32:esp32@3.3.13`** + `Adafruit PWM Servo Driver Library@3.0.3` (`Adafruit BusIO@1.17.4`) và biên dịch vào thư mục riêng `_build_verified\` (giữ nguyên `_build\` gốc):
  ```powershell
  arduino-cli compile --fqbn esp32:esp32:esp32s3 --output-dir C:\Work\ArmTest\arm_belt_2\_build_verified C:\Work\ArmTest\arm_belt_2\robot_teaching_web
  ```
- **Kết quả biên dịch:** Exit code `0` — `Sketch uses 378473 bytes (28%) of program storage space (max 1310720). Global variables use 24504 bytes (7%) of dynamic memory (leaving 303176 bytes).`
- **Nạp Firmware lên `COM12` (sau khi người dùng xác nhận đã ngắt nguồn động lực, cố định khớp mang tải và xác nhận sơ đồ chân):**
  ```powershell
  arduino-cli upload --fqbn esp32:esp32:esp32s3 --port COM12 --input-dir C:\Work\ArmTest\arm_belt_2\_build_verified
  ```
- **Kết quả nạp:** `Wrote 378624 bytes (221449 compressed) at 0x00010000 in 3.0 seconds (1006.5 kbit/s). Hash of data verified. Hard resetting via RTS pin.`

---

## 4. Web HMI Redesign (Thiết kế lại giao diện Web HMI)

- **Nguyên nhân cần tái cấu trúc:** Bản sửa đầu tiên không hiển thị ngay do Flask (`debug=False`) cache template cũ trong bộ nhớ; sau khi restart server, giao diện 3 cột cũ quá chật và nhiều card lồng nhau.
- **Kiến trúc mới trong `templates/robot_control.html` (Application Shell):**
  - **Top Bar cố định (`56px`):** Logo `ARM-6`, breadcrumb view hiện tại (`#activeViewTitle`), cụm kết nối UART (`#portSelect`, `#baudrate`, `Refresh`, `Connect`, `Disconnect`, `#connStatus`, `#connInfo`) và nút **`STOP khẩn cấp`** luôn hiển thị.
  - **Sidebar điều hướng (`224px`):** 7 view chuyên biệt với SVG icon tối giản (loại bỏ emoji và gradient cũ): `Overview`, `Robot Control`, `Vision`, `Scenarios`, `Conveyor`, `Settings`, `Logs`.
  - **Bảo toàn 100% logic:** Toàn bộ khối `<script>` gốc, DOM IDs, event handlers, API endpoints và nhãn tiếng Việt được giữ nguyên; các view không active vẫn mount trong DOM để polling không bị gián đoạn.
- **Xác minh trình duyệt (Playwright, `1920×1080` và `1366×768`):**
  - **PASS:** `0` lỗi JavaScript console; toàn bộ 7 view chuyển tab không lỗi; `0` lệnh motion vô ý được gửi khi tải trang.
  - **Screenshots:** `redesigned_dashboard_1920x1080.png` (trước — bản cache cũ), `after_overview_1920x1080.png`, `after_robot_control_1920x1080.png`, `after_robot_control_1366x768.png`.

---

## 5. Hardware Configuration and Wiring (Cấu hình phần cứng và sơ đồ đấu dây)

Thông số đối chiếu từ `robot_teaching_web.ino` (lines 175–276) và `robot_config.json`:

| Thành phần | Chân / Địa chỉ ESP32-S3 | Thông số kỹ thuật |
| :--- | :--- | :--- |
| **PCA9685 (I2C)** | `SDA = GPIO 10`, `SCL = GPIO 11`, Addr `0x40` | I2C `400 kHz`, PWM `50 Hz`, xung `1000–2000 µs` |
| **BTS7960 (Conveyor)** | `RPWM = GPIO 2`, `LPWM = GPIO 4`, `R_EN/L_EN = 5V` | PWM `5 kHz`, 8-bit (`0..255`), `BTS_PWM_FWD_FULL = 240` |
| **Encoder JGB37-545** | `ENC_A = GPIO 5`, `ENC_B = GPIO 6` | PCNT `PCNT_UNIT_0`, `330 PPR` output shaft (`11 PPR * 30:1`) |
| **Cảm biến LM393** | `GPIO 19` | `SENSOR_ACTIVE_LEVEL = LOW` (LOW = có vật cản) |
| **Serial UART** | USB-Serial CH343 (`COM12`) | `115200 baud`, RX buffer `1024 bytes` |

**Thứ tự 3 chân trên header PCA9685:** `PWM` (Vàng/Cam) — `V+` (Đỏ, nguồn servo 5–6V ngoài) — `GND` (Nâu/Đen, nối chung GND với ESP32).

---

## 6. PCA9685 Channel Mapping History (Lịch sử ánh xạ kênh PCA9685)

Cần phân biệt rõ giữa **cấu hình mặc định trong Flash (Persistent Firmware Default)** và **ánh xạ runtime trên RAM ESP32 + file `pca_map.json` (Runtime / Disk)**:

| Thời điểm | Mapping `[S0, S1, S2, S3, S4, S5]` | Cơ chế áp dụng | Trạng thái lưu trữ |
| :--- | :--- | :--- | :--- |
| **Ban đầu (Firmware gốc)** | `[0, 1, 8, 3, 4, 5]` | `pcaChannel[6]` trong `robot_teaching_web.ino:310` & `pca_map.json` | Persistent trong Flash & Disk |
| **Cập nhật lần 1 (người dùng thử)** | `[0, 1, 2, 3, 4, 6]` | Chuyển Elbow từ `CH8 → CH2`, thử Gripper ở `CH6` | Runtime RAM + `pca_map.json` |
| **09:19:10** | `[0, 1, 2, 3, 4, 5]` | `POST /api/pca-map` → `SETMAP:0,1,2,3,4,5` + `GETMAP` xác nhận | Runtime RAM + `pca_map.json` |
| **09:23:30 (Hiện tại)** | **`[0, 1, 2, 3, 4, 7]`** | `POST /api/pca-map` → `SETMAP:0,1,2,3,4,7` + `GETMAP` xác nhận | **Runtime RAM + `pca_map.json` (sẽ mất trên ESP32 nếu reboot nếu không sync lại từ Python!)** |

> [!IMPORTANT]
> Firmware `robot_teaching_web.ino` **chưa được sửa hay nạp lại** với mapping mới (`pcaChannel[6]` trong flash vẫn là `{0, 1, 8, 3, 4, 5}`). Nếu ESP32-S3 mất điện hoặc reboot mà server Python chưa gửi `SETMAP`, ESP32 sẽ quay về `{0, 1, 8, 3, 4, 5}`.

---

## 7. Individual Servo Testing Results (Kết quả kiểm tra từng servo)

| Logical ID | Khớp | Model (Firmware) | Kênh PCA9685 | Giới hạn (`servo_limits.json`) | Kết quả test vật lý |
| :--- | :--- | :--- | :--- | :--- | :--- |
| Servo 0 | Base | MG995 | `CH0` | `0° – 180°` | **PASS** (hoạt động bình thường) |
| Servo 1 | Shoulder | MG996R | `CH1` | `0° – 180°` | **PASS** (hoạt động bình thường) |
| Servo 2 | Elbow | MG996R | `CH2` *(sau khi sửa từ CH8)* | `0° – 180°` | **PASS** (hoạt động bình thường sau khi map về CH2) |
| Servo 3 | Wrist | MG996R | `CH3` | `0° – 180°` | **PASS** (hoạt động bình thường) |
| Servo 4 | Tool Rotate | MG996R | `CH4` | `0° – 180°` | **PASS** (hoạt động bình thường) |
| Servo 5 | Gripper | MG995 | `CH7` *(đã thử CH5, CH6, CH7)* | `50° – 150°` | **FAIL** (không phản hồi vật lý trên cả CH5, CH6, CH7) |

---

## 8. Gripper Troubleshooting (Xử lý sự cố Gripper — Servo 5)

### 8.1. Truy vết Web UI, HTTP API, UART và Firmware (Verified)
- **Web UI (`templates/robot_control.html` lines 909, 1764–1786):** Slider `#servo5` gọi `updateServo(5, value)` → `POST /api/servos/move` với payload `{"servo":5,"angle":<int>}`.
- **Backend (`server-detection-2.py` lines 2583–2601):** `clamp_servo_angle(5, requested)` kẹp góc vào `[50, 150]` và gửi `SERVO:5:<clamped>\n`.
- **Log UART thực tế:** `TX: SERVO:5:103` → `RX: LOG:Servo 5 -> 103°`, `TX: SERVO:5:145` → `RX: LOG:Servo 5 -> 145°`.
- **Firmware (`robot_teaching_web.ino` lines 270–276, 767–776, 818–824, 876–954, 1810–1850):**
  - Đường xử lý của `Servo 5` (`SERVO_TYPE_MG995`, `1000–2000 µs`, `JOINT_MAX_SPEED_DPS[5] = 55.0f`) **giống hệt `Servo 0` (Base, đang hoạt động)**. Không có cờ vô hiệu hóa hay early return bất thường.

### 8.2. Đọc thanh ghi PCA9685 (`SERVOS:INFO` & `PCA:READ` lúc `09:32:33–09:32:35`) (Verified)
- **Trạng thái chip (`PCA_RAW`):** `prescale=131`, `freq=49.94 Hz`, `mode1=0x20` (Auto-Increment ON, `sleep=0`), `mode2=0x04` (totem-pole), `osc_declared=27000000`. **Không có lỗi I2C.**
- **So sánh kênh `CH7` với các kênh hoạt động (`CH0–CH4`) và kênh cũ (`CH5, CH6, CH8`):**

| Kênh | Trạng thái ánh xạ | `on` | `off` | `ticks` | Độ rộng xung thực (~`4.889 µs/tick`) | Cờ `FULL_ON` / `FULL_OFF` |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `CH0` | Base (Active) | `0` | `300` | `300` | `~1467 µs` | `0 / 0` |
| `CH1` | Shoulder (Active) | `0` | `226` | `226` | `~1105 µs` | `0 / 0` |
| `CH2` | Elbow (Active) | `0` | `293` | `293` | `~1432 µs` | `0 / 0` |
| `CH3` | Wrist (Active) | `0` | `341` | `341` | `~1667 µs` | `0 / 0` |
| `CH4` | Tool Rotate (Active) | `0` | `331` | `331` | `~1618 µs` | `0 / 0` |
| **`CH7`** | **Gripper (Active)** | **`0`** | **`301`** | **`301`** | **`~1471.5 µs`** | **`0 / 0`** |
| `CH5, CH6, CH8` | Stale (kênh cũ) | `0` | `335, 365, 263` | `335, 365, 263` | `~1638, ~1784, ~1286 µs` | `0 / 0` (chưa clear sau `SETMAP`) |
| `CH9–CH15` | Không dùng | `0` | `4096` | `4096` | — | `FULL_OFF = 1` (`bit 12 = 1`) |

### 8.3. Test Direct UART `SERVO:5:88` (lúc `09:36+`) (Verified)
- Bỏ qua Web UI/HTTP, mở trực tiếp `COM12 @ 115200` (`DTR=False, RTS=False`):
  - Trước lệnh: `GETPOS` → `POS:84,19,78,120,111,85` | `CH7`: `on=0, off=301, ticks=301`.
  - Gửi `SERVO:5:88` → `RX: LOG:Servo 5 -> 88°`.
  - Sau lệnh: `GETPOS` → `POS:84,19,78,120,111,88` | `CH7`: `on=0, off=305, ticks=305` (**tăng đúng `+4 ticks`**); `CH0–CH6` và `CH8–CH15` không đổi.

### 8.4. Giả thuyết phần cứng chưa kiểm chứng (Unverified / Pending)
Vì phần mềm, UART, I2C và thanh ghi PWM trên `CH7` đều hoạt động chuẩn xác, lỗi Gripper nằm ở phần cứng với các giả thuyết chưa kiểm chứng:
1. Servo Gripper (MG995) bị hỏng mạch/motor hoặc kẹt cơ khí ngàm kẹp.
2. Đứt dây tín hiệu/nguồn hoặc lỏng jack cắm/dây nối dài của Gripper.
3. Cắm ngược chiều jack 3 chân (đảo `PWM` ↔ `GND`) trên `CH5`/`CH6`/`CH7`.

---

## 9. Home Button Bug Investigation and Fix (Điều tra và sửa lỗi nút "Về Home")

- **Bằng chứng log server (`task-270.log`):**
  - `POST /api/home/move` hoạt động bình thường lúc `08:46:27` và `08:47:18` (gửi `TX: SETHOME:95,90,180,54,82,50|0` và `TX: HOME`, nhận `RX: HOME_SET:...`).
  - Từ `08:47:18` đến `10:03:11`, **không có request `POST /api/home/move` nào tới Flask** (nhiều khả năng do tab trình duyệt cũ/stale hoặc mất kết nối serial mà UI không báo lỗi).
- **Lỗi tìm thấy trong code:**
  1. `templates/robot_control.html` (và cả bản gốc `.bak`) gọi `showHomeMsg(...)` nhắm vào `#homeMsg`, nhưng **phần tử `#homeMsg` không tồn tại trong DOM**.
  2. `goHome()` không kiểm tra `r1.ok` / `d1.success` của `POST /api/home/move`, nên vẫn kéo 6 slider trên UI về Home dù UART gửi thất bại.
  3. `server-detection-2.py` (`api_home_move()`, lines 2766–2773) gửi `SETHOME` và `HOME` liên tiếp với độ trễ `0 ms`.
- **Bản vá tối giản đã áp dụng:**
  - `templates/robot_control.html`: thêm `<span id="homeMsg">` cạnh nút `Về Home` trong `#view-robot` và kiểm tra `r1.ok && d1.success` trong `goHome()` trước khi cập nhật slider.
  - `server-detection-2.py`: thêm `time.sleep(0.05)` giữa `sync_home_to_esp32()` và `send_to_esp32("HOME")`.
- **Xác minh:**
  - `py_compile server-detection-2.py`: **PASS** (exit code `0`).
  - Playwright trên `#view-robot`: `btnFound: true`, `msgFound: true`, `disabled: false`, `hitMatchesBtn: true`, `goHomeHasErrorCheck: true`, `0` lỗi console.
  - **Lưu ý:** Chuyển động vật lý của `Về Home` sau bản vá **chưa được test** (**PENDING** — chờ người dùng refresh `Ctrl+F5` và bấm thử với E-stop sẵn sàng).

---

## 10. Modified Files and Backup Locations (Danh sách file đã sửa và vị trí backup)

| Loại | Đường dẫn tuyệt đối | Kích thước / Ghi chú |
| :--- | :--- | :--- |
| **Backup Flash ESP32-S3** | `C:\Work\ArmTest\arm_belt_2\backups\esp32s3_com12_backup.bin` | `16,777,216` bytes (`2026-12-12 08:01:22`) |
| **Backup UI gốc** | `C:\Work\ArmTest\arm_belt_2\backups\robot_control.html.bak` | `188,775` bytes (HTML gốc của mentor) |
| **Backup Server gốc** | `C:\Work\ArmTest\arm_belt_2\backups\server-detection-2.py.bak` | `195,655` bytes (Python server gốc) |
| **Backup `pca_map` (lần 1)** | `C:\Work\ArmTest\arm_belt_2\backups\pca_map_before_ch5_20261212.json` | `135` bytes (`2026-12-12 09:10:54`) |
| **Backup `pca_map` (lần 2)** | `C:\Work\ArmTest\arm_belt_2\backups\pca_map_before_ch7_20261212.json` | `135` bytes (`2026-12-12 09:19:10`) |
| **Firmware đã biên dịch** | `C:\Work\ArmTest\arm_belt_2\_build_verified\` | `robot_teaching_web.ino.bin` (`378,624` bytes), `.bootloader.bin` (`20,000`), `.partitions.bin` (`3,072`) |
| **File đã sửa — Web UI** | `C:\Work\ArmTest\arm_belt_2\templates\robot_control.html` | Application Shell HMI + `#homeMsg` & `goHome()` check |
| **File đã sửa — Backend** | `C:\Work\ArmTest\arm_belt_2\server-detection-2.py` | Thêm `time.sleep(0.05)` trong `api_home_move()` |
| **File đã sửa — Config** | `C:\Work\ArmTest\arm_belt_2\pca_map.json` | `channels: [0, 1, 2, 3, 4, 7]` (`2026-12-12 09:23:30`) |
| **Môi trường Python** | `C:\Work\ArmTest\arm_belt_2\.venv\` | Python `3.12.10` + `requirements.txt` + `esptool==5.7.0` |

*Lưu ý: `robot_teaching_web\robot_teaching_web.ino`, `home.json`, `servo_limits.json`, `robot_config.json` và `_build\` gốc được giữ nguyên 100%.*

---

## 11. Current System Configuration (Cấu hình hệ thống hiện tại)

- **Web Server (`server-detection-2.py`, task `task-451`):** Đang chạy tại `http://localhost:5000/robot`.
- **Serial UART:** `COM12 @ 115200` (`connected: true`).
- **Chế độ vận hành:** `MANUAL` (`scenario_state: IDLE`).
- **Băng tải:** `state=STOPPED`, `duty=0`, `target_duty=0`, `rpm=0.0`, `stalled=0`.
- **PCA9685 Mapping (Runtime RAM & `pca_map.json`):** `[0, 1, 2, 3, 4, 7]`.
  *(Lưu ý: Trên ESP32-S3, `pcaChannel[]` mới chỉ nằm trên RAM qua `SETMAP`; nếu ESP32 reboot, mặc định trong flash vẫn là `[0, 1, 8, 3, 4, 5]`.)*
- **Home Position (`home.json` & Firmware):** `[95, 90, 180, 54, 82, 50]`, `delay_ms: 0`.
- **Servo Limits (`servo_limits.json`):** Servos `0..4`: `[0, 180]`; Servo `5` (Gripper): `[50, 150]`.

---

## 12. Known Bugs and Remaining Blockers (Lỗi đã biết và các Blocker còn lại)

1. **[BLOCKER] Gripper (Servo 5) không phản hồi vật lý:** Phần mềm & PCA9685 `CH7` đã xác minh xuất xung bình thường (`ticks=301 → 305`), nhưng ngàm kẹp không chạy — cần kiểm tra phần cứng servo/dây/nguồn.
2. **[BLOCKER] Chuyển động `Về Home` chưa xác minh vật lý sau bản vá:** Đã sửa UI/backend nhưng chưa bấm test thực tế trên tay máy.
3. **[BUG Firmware] Hiển thị sai `tick_us` / `us` trong `PCA:READ` (`robot_teaching_web.ino:2658`):** Công thức chia thêm `/ 4096.0f` nên log in `tick_us=0.001, us=0.4` thay vì `~4.889 µs/tick` (~`1471.5 µs`). Giá trị thanh ghi `on`/`off`/`ticks` thực tế vẫn chính xác.
4. **[BUG Firmware] `SETMAP` không xóa PWM cũ trên kênh cũ (`robot_teaching_web.ino:2082-2086`):** Các kênh `CH5`, `CH6`, `CH8` giữ nguyên xung PWM cũ thay vì đặt `FULL_OFF` (`4096`) cho đến khi mất nguồn.
5. **[Cảnh báo Server] OpenCV Camera loop (`task-270.log`):** Log liên tục báo `obsensor_uvc_stream_channel.cpp:163 getStreamChannelGroup Camera index out of range` khi chưa cắm/mở đúng camera index.
6. **[Trạng thái đồng bộ UI]:** `GET /api/pca-map` trả `esp32_synchronized: false` sau khi restart Python server (biến cờ phía Python reset về `False` cho tới khi gọi `SETMAP`, dù ESP32 đang giữ `[0,1,2,3,4,7]` trên RAM).

---

## 13. Safety Concerns (Cảnh báo an toàn)

1. **Tự động nhảy về HOME khi khởi động (`robot_teaching_web.ino:3444-3446`):** Trong `setup()`, firmware gốc ghi ngay lập tức PWM cho `homeAngles = [95, 90, 180, 54, 82, 50]` lên cả 6 kênh **không qua ramp/S-curve**. Nếu cấp nguồn servo trước khi kê đỡ tay máy, arm sẽ giật mạnh.
2. **Tự động chạy băng tải khi khởi động (`robot_teaching_web.ino:3467-3475`):** `setup()` đặt sẵn `belt.state = BELT_RUN_FWD`, `usePID = true`, `targetRPM = 60.0`, `conveyorRunning = true`. Mỗi lần ESP32 khởi động lại, băng tải sẽ tự quay nếu nguồn 12V đang bật.
3. **E-stop vật lý:** Nút `STOP khẩn cấp` trên Web UI chỉ gửi lệnh UART `STOP` (dừng sequence/băng tải qua phần mềm) — **tuyệt đối không thay thế công tắc ngắt nguồn động lực vật lý (Physical E-stop)**.

---

## 14. Recommended Next Steps (Các bước tiếp theo đề xuất)

1. **Cô lập lỗi phần cứng Gripper (tắt nguồn servo trước khi tháo lắp):**
   - Cắm jack Gripper vào kênh **`CH4`** (kênh Tool Rotate đã xác nhận chạy tốt) và thử nhích slider **Servo 4** `±5°`.
     - Nếu Gripper vẫn không quay trên `CH4` → thay servo MG995 hoặc kiểm tra đứt dây/kẹt cơ khí.
     - Nếu Gripper quay trên `CH4` → đo điện áp `V+` (`5–6V`) và kiểm tra chân header `CH7` trên board PCA9685.
2. **Kiểm tra nút `Về Home` sau bản vá:**
   - Nhấn `Ctrl+F5` trên `http://localhost:5000/robot` để tải HTML mới, giữ E-stop sẵn sàng, đỡ tay máy gần tư thế Home và bấm `Về Home`. Xác nhận `#homeMsg` hiển thị thông báo và 6 khớp di chuyển êm về `[95, 90, 180, 54, 82, 50]`.
3. **Đồng bộ Persistent Firmware (khi đã chốt phần cứng):**
   - Sau khi xác định chính xác kênh cuối cùng của Gripper (ví dụ `CH5` hoặc `CH7`), cập nhật `pcaChannel[SERVO_COUNT]` mặc định trong `robot_teaching_web.ino` (tạo bản backup trước khi sửa) và cân nhắc tắt auto-start băng tải trong `setup()` trước khi tích hợp sang Kilo-Arm.

---

## 15. Final Status Summary (Tổng kết trạng thái cuối phiên)

| Hạng mục | Trạng thái | Ghi chú |
| :--- | :--- | :--- |
| Python `.venv` & `arduino-cli` (`esp32@3.3.13`) | **PASS** | Đã cài và biên dịch sạch |
| Backup Flash 16MB ESP32-S3 (`COM12`) | **PASS** | `backups/esp32s3_com12_backup.bin` (`16,777,216` bytes) |
| Nạp Firmware gốc lên `COM12` | **PASS** | Đã nạp & verify hash |
| Tái thiết kế Web HMI Application Shell | **PASS** | 7 views, `0` lỗi JS console |
| Kiểm tra Servo 0–4 vật lý | **PASS** | Base, Shoulder, Elbow (`CH2`), Wrist, Tool Rotate hoạt động |
| Kiểm tra Servo 5 (Gripper) vật lý | **FAIL** | Không phản hồi trên `CH5`, `CH6`, `CH7` |
| Chẩn đoán UART & thanh ghi PCA9685 `CH7` | **PASS** | `CH7` xuất xung chuẩn (`ticks=301 → 305` khi gửi `SERVO:5:88`) |
| Bản vá nút `Về Home` (Code & DOM) | **PARTIAL** | Đã vá & kiểm tra DOM/compile; test chuyển động vật lý **PENDING** |
| Sẵn sàng bàn giao tích hợp Kilo-Arm | **PENDING** | Chờ xử lý xong lỗi phần cứng Gripper & xác nhận `HOME` vật lý |
