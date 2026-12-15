# Snapshot mentor — Phase 1

Chỉ đóng băng tài liệu/mã nguồn để kiểm tra offline. Không chạy sketch, serial helper,
server hoặc HMI trong `original/`: chúng còn các lỗi an toàn nêu trong
[kế hoạch gốc](../../.codex/plans/mentor-hardware-integration.md).

- `provenance.json`: đường dẫn gốc, SHA-256, kích thước, thời gian nguồn,
  chủ sở hữu, giấy phép và phiên bản kế thừa. Snapshot giữ nguyên từng byte.
- `original/mentor/`: motion/belt/teaching firmware, serial helper, server và
  workspace để tham chiếu kiến trúc, map/home/limits, calibration/config,
  báo cáo baseline và tám scenario riêng. Không đưa YOLO/fuzzy/server mentor
  vào runtime Kilo. Không chọn legacy `scenarios.json` có góc gripper không hợp lệ.
- `original/kilo/hx711_test/`: bản tham chiếu bench, không thay đổi bench gốc.
- `original/third_party/HX711/`: bogde HX711 0.7.5 và MIT LICENSE, tách khỏi
  code mentor/Kilo. Chưa viết code tích hợp hoặc safety mới ở Phase 1.
- `profiles/phase1-staging.json`: cấu hình triển khai riêng, **disabled** và
  **chưa commissioning**. Chỉ chọn zone5 (band trung tâm) làm ứng viên pickup
  offline. White/yellow chỉ là tham chiếu, chưa gán A/B/C/REJECT.

HX711 đã chốt: cùng ESP32-S3, DT15/SCK16, factor99.7130, gain128/channelA,
giá trị gram đổi sang kg bằng 0.001. Chỉ tare khi cân trống bằng thao tác chủ
động; không sao chép vòng đọc/tare blocking của bench vào firmware tích hợp.

Firmware map `[0,1,8,3,4,5]` khác disk `[0,1,2,3,4,7]`. Cả hai chỉ là ứng viên
được lưu, không có map vật lý được chọn. `home.json.channels` là metadata cũ,
không thay thế map đã commissioning. Home, giới hạn, gripper, tải nâng, footprint
và mọi route vẫn chưa được xác nhận cho deployment. Chưa sửa lỗi boot motion,
STOP, watchdog, playback, stall hoặc Brain; xem toàn bộ blockers trong kế hoạch.

Baseline toolchain theo báo cáo lịch sử: ESP32 Arduino3.3.13,
Adafruit PWM Servo Driver3.0.3, BusIO1.17.4. Chưa build lại; không nâng cấp core.
HX7110.7.5 xác minh từ `library.properties` đã snapshot. Không tìm thấy giấy phép
mentor tại thư mục nguồn/ArmTest: cần xác nhận quyền trước khi phân phối.

Kiểm tra không mở serial và không import controller:

```powershell
python -m pytest tests/test_mentor_assets.py -q
```

Kiểm tra shape sáu góc nguyên, limits theo logical joint, tối đa30 bước,
độ dài ASCII `RUN:`/`RUNHOLD:` tối đa600 byte trước newline, map ứng viên hợp lệ
và hash snapshot. Kết quả chỉ chứng minh nhất quán số liệu, không xác nhận
an toàn vật lý. Kết thúc Phase 1; chờ duyệt trước Phase 2.

Kết quả và độ dài từng script: `phase1-validation.json`. Asset tests: 11 passed.
Desktop suite: 137 passed, 1 failed do thiếu SciPy, 4 errors do thiếu fixture
`requests_mock`. Lệnh pytest tại repo root còn collect script MicroPython
`firmware/arm_test/arm_test.py` cần module `machine`; chưa sửa ngoài phạm vi.
