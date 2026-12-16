# arm_control - Phase 2: điều khiển an toàn TỪNG servo

Firmware PlatformIO (Arduino) cho ESP32-S3 (CH343, COM12, 115200) + PCA9685 @0x40 (SDA GPIO10, SCL GPIO11, 100 kHz, 50 Hz).
Khớp -> kênh: `[0, 1, 8, 3, 4, 5]` (Base, Vai, Khuỷu, Cổ tay, Xoay cổ tay, Kẹp). GPIO15/16 (HX711) và chân băng tải / feeder KHÔNG bị dùng.
GUI: `python tools/arm_control_gui.py [--port COM12] [--mock]`.

**Chưa chạy trên phần cứng.** Đã build. Logic đã test qua bản mô phỏng Python (`tools/arm_sim.py`); bản C++ thật chạy cùng các kịch bản khi máy có trình biên dịch C++ cho host (xem Test).

## CẢNH BÁO
- **Ngắt PWM = mất lực giữ.** STOP, DISARM, REL, mất heartbeat, lỗi I2C đều tắt PWM: servo thả lỏng, tay có thể **RƠI** theo trọng lực. Đỡ tay / để tay ở tư thế không thể rơi trước khi thử.
- **STOP phần mềm KHÔNG thay cho công tắc ngắt nguồn khẩn cấp vật lý.** Nguồn servo phải có công tắc cắt trong tầm tay.
  Watchdog 1 s chạy trong vòng lặp ESP32: nếu chính ESP32 treo, PCA9685 vẫn xuất xung cuối cùng mãi mãi - chỉ công tắc vật lý xử lý được.
- **INIT là chuyển động vật lý ngay lập tức.** Servo đang ở vị trí không biết sẽ nhảy nhanh tới xung INIT. 1500 µs hay bất kỳ góc "home" nào trong tài liệu **không** được coi là an toàn: chỉ dùng xung đã đo được là an toàn cho khớp đó.
- Ánh xạ góc 1000-2000 µs = 0-180° lấy từ firmware gốc tay kẹp trắng (tham chiếu). Home tham chiếu [95, 90, 180, 54, 82, 50]° = [1527, 1500, 2000, 1300, 1455, 1277] µs chỉ hiển thị trong GUI, CHƯA kiểm chứng, không bao giờ tự áp dụng; dao động nội PCA9685 sai lệch vài % nên xung thực có thể khác vài %. Góc trong GUI là **góc LỆNH**, không phải vị trí đo.
- Lỗi I2C: firmware cố tắt đầu ra rồi đọc lại. Chỉ báo `out=OFF` khi đọc lại xác nhận; nếu không thì `out=UNCONFIRMED` -> **cắt nguồn servo bằng tay**.

## Hành vi an toàn
- Khởi động: MODE1 = sleep + AI, mọi kênh FULL_OFF, PRE_SCALE = 0x79 (50 Hz), MODE2 = 0x04, tất cả kiểm tra bằng đọc lại. Bộ dao động vẫn tắt. Không về home, không xung mặc định. PWM còn chạy từ trước khi ESP32 reset cũng bị tắt.
- Trạng thái: `DISARMED` | `STOPPED` (STOP, chốt) | `ARMED` | `FAULT` (I2C, chốt, chỉ `CLEAR` mới thoát, `CLEAR` cấu hình + kiểm tra lại PCA9685).
- `ARM` cần heartbeat còn mới (≤ 1 s). ARM đánh thức dao động với mọi kênh vẫn FULL_OFF (kiểm tra đọc lại).
- Watchdog 1 s khi ARMED: **chỉ** dòng đúng `HB` làm mới; lệnh sai hay lệnh hợp lệ khác không làm mới.
- Chỉ 1 kênh PWM bật cùng lúc. Đổi khớp khi đang có kênh bật bị từ chối (`BUSY`): phải `REL` trước.
- Khớp phải có giới hạn đã xác nhận (`LIM`, chỉ khi không ARMED) và xung ban đầu (`INIT ... CONFIRM`) trước khi `STEP`.
- Lệnh vượt giới hạn µs hoặc ° bị **từ chối**, không kẹp.
- **Chuyển động chậm:** STEP chỉ dời đích; firmware nội suy không chặn (mỗi 20 ms) theo tốc độ `SPD`, báo `POS j= us= deg= tgt= done=`. STOP/DISARM/watchdog/lỗi I2C vẫn phản hồi ngay giữa chuyển động.
- **Lệnh PWM đầu tiên (INIT) KHÔNG giới hạn tốc độ được:** không có phản hồi vị trí nên không biết servo đang ở đâu; servo sẽ nhảy với tốc độ tối đa của nó.
- STOP, DISARM, watchdog, lỗi I2C, REL (khớp đó), reset ESP32: **hủy khởi tạo** khớp. Reset ESP32 còn quên cả giới hạn. Không bao giờ tự ARM / tự chạy lại sau khi kết nối lại.
- Kiểm tra sức khỏe mỗi 500 ms: đọc MODE1/MODE2/PRE_SCALE; sai (vd PCA9685 mất nguồn) -> `FAULT op=HEALTH`.

## Giao thức (dòng ASCII, ≤ 64 ký tự, kết thúc `\n`)
| Lệnh | Điều kiện | Ý nghĩa |
|---|---|---|
| `HB` | | heartbeat (không trả lời) |
| `ARM` | DISARMED/STOPPED, HB ≤ 1 s | bật dao động, mọi kênh vẫn tắt |
| `DISARM` / `STOP` | mọi lúc | tắt hết PWM (thừa tham số vẫn thực hiện); STOP chốt `STOPPED` |
| `SEL j` | không FAULT, không có kênh khác đang bật | chọn khớp 0-5 |
| `LIM j min_us max_us min_deg max_deg` | không ARMED | xác nhận giới hạn (1000 ≤ µs ≤ 2000, 0 ≤ ° ≤ 180) |
| `INIT j us CONFIRM` | ARMED, j đã chọn, có LIM, chưa có kênh bật | **xuất xung ngay** |
| `STEP j d` | ARMED, j đã chọn và đã INIT | d ∈ {±1, ±2, ±5} độ |
| `SPD n` | mọi lúc | tốc độ nội suy 5-30 °/s (mặc định 5 sau mỗi lần khởi động) |
| `REL` | | tắt kênh đang bật, hủy khởi tạo khớp đó |
| `CLEAR` | FAULT | cấu hình + kiểm tra lại PCA9685 |
| `STATUS` / `LIMITS` / `HELP` | | |

Trả lời: `OK <CMD> ...`, `ERR <CMD> <MÃ> ...` (NOT_ARMED, NOT_SELECTED, LIM_UNCONFIRMED, NOT_INIT, OUT_OF_RANGE, BUSY, NO_CONFIRM, NO_HEARTBEAT, BAD_STEP, BAD_ARGS, FAULT, ...), `EVT SAFE ...`, `EVT FAULT op=.. out=OFF|UNCONFIRMED`, `ST ...` (mỗi 1 s và sau mỗi lần đổi trạng thái), `J j ...`.

## Quy trình 1 khớp (trong GUI)
1. Đỡ tay, nguồn servo có công tắc ngắt trong tầm tay. Đóng Scale Monitor (giữ COM12).
2. Kết nối (chỉ gửi `STATUS`). Chọn khớp. Nhập giới hạn đã đo trên cơ khí -> Xác nhận.
3. ARM. Nhập xung ban đầu đã biết là an toàn -> INIT -> xác nhận hộp thoại.
4. Bước ±1/2/5°. Xong: REL (khớp có thể rơi) hoặc DISARM.

## Lệnh
```
pio run -d firmware/arm_control                  # build
pio run -d firmware/arm_control -t upload        # nap COM12 - CHI khi duoc duyet
```
`pio` = `%USERPROFILE%\.platformio\penv\Scripts\pio.exe`. Nạp lại HX711: `pio run -d firmware/hx711_test -e esp32-s3-devkitc-1 -t upload`.

## Test
`pytest tests/test_arm_firmware_logic.py tests/test_arm_core.py tests/test_arm_control_gui.py -q`.
Bản C++ (`src/arm_logic.cpp` + `test/host_sim.cpp`) chỉ chạy khi có `g++`, `clang++` hoặc gói `ziglang`; khi đó `test_backends_identical` còn so từng dòng giữa C++ và `tools/arm_sim.py`. Sửa logic thì sửa cả hai file.
