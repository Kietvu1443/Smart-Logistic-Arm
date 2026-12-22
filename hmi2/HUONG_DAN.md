# HMI 2.0: hướng dẫn nhanh

**An toàn:** nút CẮT XUNG SERVO chỉ tắt tín hiệu, không ngắt điện servo. Khi cắt, tay máy có thể sụp, hãy đỡ trước. Luôn để công tắc V+ trong tầm tay.

## Chạy
1. Cắm cáp USB vào cổng UART của board.
2. Mở `run.bat`. Trang tự mở tại `http://127.0.0.1:8020`.
3. Chọn cổng có tên CH343, bấm **Kết nối**, rồi **BẬT SERVO**. Lúc này chưa khớp nào nhận xung.
4. Bật từng khớp bằng thanh trượt hoặc nút **Thử**. Servo có thể giật khi bật, vì board không biết vị trí thật.
5. Đủ 6 khớp mới dùng được Về Home và Tư thế.

**Dừng tay** dừng tay máy tại chỗ và vẫn giữ. **Dừng băng tải** chỉ dừng băng tải. **CẮT XUNG SERVO** tắt cả hai.
Đóng cửa sổ HMI không cắt xung và không dừng băng tải. Hãy bấm **Ngắt** trước khi đóng.

## Cân chỉnh lần đầu
Giới hạn và Home ban đầu chỉ là giá trị khởi điểm, chưa đo trên tay máy này.
1. Đỡ tay máy, bật từng khớp một, bấm **Thử**. Khớp khác chạy thì đổi **Kênh**.
2. Dùng -1, +1 tìm góc an toàn ở hai đầu, rồi nhập vào **Cài đặt khớp** và bấm **Lưu**.
3. Nút Mở kẹp đi tới góc nhỏ nhất của J5, Đóng kẹp tới góc lớn nhất. Nếu ngược, tích **Đảo chiều** của J5.

Cài đặt nằm trong board, còn nguyên sau khi tắt điện hoặc nạp lại firmware. Tư thế nằm trong `poses.json`.

## Nạp firmware (chọn một cách)
**Luôn tắt V+ trước:** trong lúc nạp, mạch PCA9685 vẫn có thể phát xung cũ.
- **HMI:** mở Nạp firmware, tích "Tôi đã tắt V+", bấm Nạp firmware.
- **flash.bat:** bấm Ngắt trong HMI, mở `flash.bat`, gõ `C`.
- **VS Code:** bấm Ngắt trong HMI, mở thư mục `hmi2\firmware`, bấm Upload (mũi tên) của PlatformIO.

## Khi có lỗi
| Lỗi | Cách xử lý |
|---|---|
| Cổng đang bận | Đóng Serial Monitor, HMI cũ, Arduino IDE. Khi nạp bằng flash.bat hoặc VS Code, bấm Ngắt trong HMI. |
| Đứng ở `Connecting...` | Giữ BOOT, bấm rồi thả RESET, thả BOOT, nạp lại. |
| Không thấy mạch CH343 | Đổi cáp USB (cáp phải truyền dữ liệu), cắm đúng cổng UART. |
| Không thấy mạch PCA9685 | Kiểm tra SDA 10, SCL 11, GND chung và nguồn mạch. |
| Board KHÔNG xác nhận đã cắt xung | Ngắt công tắc V+ ngay. |
| Kẹp không chạy dù đã đổi kênh | Kiểm tra servo, giắc cắm và dây. Phần mềm không sửa được lỗi này. |
| Băng tải bị kẹt nhưng vẫn quay | Kiểm tra dây encoder ở chân 5 và 6. |
