# Checklist ngày 28/12: tay đen, 1 hộp đi hết luồng vào Bãi A

Thư mục: `C:\Work\Kilo-Arm-pqc-ui\hmi2`. Bước nào sai thì dừng ở đó. **Một người luôn giữ tay gần công tắc nguồn servo.** Sự cố: CẮT XUNG (tay rơi) hoặc ngắt công tắc. Nếu tay còn đứng được thì bấm DỪNG.

## Mang theo
Hộp 31 g có nhãn · vật biết chính xác khối lượng 100 g trở lên (200 g càng tốt) · thước đo góc · bút chì, băng keo · giấy trắng hoặc nâu · đồng hồ đo điện · cáp USB cắm cổng **UART** · vài nhãn QR in sẵn.

> ## ⚠ MỖI LẦN trước khi bật nguồn servo
> - [ ] Bấm **CẮT XUNG**. Trang phải ghi "Đã cắt xung" và không có lỗi đỏ. Chưa thấy vậy thì **không bật nguồn**.
> - [ ] Tay nằm chắc ở chỗ an toàn, không ai trong tầm với.
> - [ ] Bật nguồn, **nhìn tay 10 giây**. Tự động đậy, kêu hoặc nóng: ngắt ngay.

## A. Servo TẮT nguồn
1. Tay 2 không dùng: rút dây V+ của tay 2 khỏi nguồn chung.
2. Đóng mọi cửa sổ HMI cũ, Serial Monitor, app camera. Bo mạch đã nạp 2.7.2 nên **không nạp lại**.
3. Mở `cai_dat_luu.bat`. Phải ghi 2.7.2 và "ĐÃ LƯU".
   - "Tay 1 ... Đã cài 0": bình thường, làm mục C.
   - "Đã cài 1" mà không ai nhớ đã dò tay đen: coi như số sai, ở mục C bấm **Cài đặt lại** từng khớp (trong Nâng cao).
   - "Không thấy đúng một bo mạch": kiểm tra cáp, đóng HMI.
4. Mở `run_that.bat`, trình duyệt tự mở. Bấm **Kết nối**. (Báo không thấy .venv: gọi người làm phần mềm.)
5. IR: đo OUT không quá 3,3 V. IR 1 (chỗ quét QR) vào GPIO20, IR 2 (chỗ gắp) vào GPIO19. Vào Chạy tự động, **Cài đặt luồng**, che từng cái: đúng đèn đó phải đổi sang "CÓ VẬT". Ngược thì đổi LOW/HIGH rồi Lưu.
6. Cân: màn Cân, **Đặt lại về 0**. Vào Nâng cao, **Hiệu chỉnh cân** bằng vật đã biết khối lượng. Đặt hộp lên: phải ra 26-36 g. Không ổn định thì kiểm tra dây và chân cân.
7. Băng: màn Băng tải, chạy, bấm **DỪNG**. Phải đứng ngay.

## B. Camera
8. Gắn chặt camera YOLO nhìn thẳng xuống chỗ gắp. Trong Cài đặt luồng: kéo lại **4 góc mặt băng** và **Ô 1** quanh chỗ gắp. Xem mục **Bãi theo khối lượng**: Bãi A phải là **15 đến 50 g**. Lưu.
9. Đặt hộp ở chỗ gắp, nhìn 30 giây: phải thấy 1 khung, trong Ô 1 từ 85%. Chập chờn thì dán giấy trắng lên mặt hộp.
10. Chọn hướng đặt hộp mà kẹp gắp được. Đặt **"Hôm nay chỉ có một loại kiện"** đúng hướng đó (dọc băng hoặc ngang băng), Lưu.
11. Quét QR thử. Không đọc được thì gõ mã tay, vẫn chạy được.

## C. Cài đặt tay đen (lúc này mới bật nguồn servo, làm khung ⚠ trước)
**KHÔNG bấm "Bỏ qua cài đặt"**: nó lấy số của tay trắng, khớp có thể giật mạnh và đâm vào cữ.
12. Bấm **Bắt đầu cài đặt**. Làm **Đế, Vai trước**, rồi các khớp còn lại, từng khớp:
    - Đỡ tay, đưa khớp gần tư thế nghỉ, bật. Giật hoặc kêu: CẮT XUNG, sửa số bắt đầu.
    - Nhích ▶ vài bước nhỏ, chọn đúng chiều hay ngược chiều.
    - Đi chậm tới khi vừa chạm ở hai phía, đặt giới hạn. Đặt Home.
    - Đế, Vai: vạch bút chì hai đầu, đo góc thật bằng thước rồi nhập.
13. Xong 6 khớp: đóng HMI, mở `cai_dat_luu.bat` để lưu số tay đen, rồi mở lại `run_that.bat`.

## D. Dạy bài (không dùng bài nháp của tay trắng)
14. Dán băng keo đánh dấu **Bãi A**.
15. **Bài mới**, **Đổi tên** thành "den-gap", lưu từng bước: đứng trên hộp (kẹp mở) → hạ xuống → đóng kẹp → nhấc lên → xoay Đế cho hộp ra khỏi hình camera.
    **Không lưu thêm bước mở kẹp sau đó.**
16. Thêm bài "den-tha": (kẹp đóng) trên Bãi A → hạ xuống → mở kẹp → nhấc lên.
17. **Chạy thử** không hộp. Rồi có hộp, băng đứng yên: gắp, thả, Về Home. Đúng **3 lần liền** mới đi tiếp.
    Gắp trượt: sửa bước hạ hoặc góc đóng kẹp.
18. Cài đặt luồng: gán "den-gap" cho Ô 1 (đúng hướng ở bước 10), "den-tha" cho hướng đó, Bãi A. Lưu. "Bài bị từ chối" phải trống.

## E. Chạy cả luồng
19. Tay ở Home, cân về 0, **Mở khóa chế độ thật**. Nếu hỏi tay 2: bấm "Tay 2 đã tắt và an toàn".
20. Tích **Chạy từng bước**, bấm **Chạy 1 kiện**: đặt hộp lên cân → "Đã đặt lên băng" (đặt **trước IR 1**) → quét QR → băng tới IR 2 → gắp → thả → Home.
21. Đúng 3 lần liền thì bỏ tích.

## Khi bị chặn
| Trang báo | Làm |
|---|---|
| Còn thiếu trước khi chạy | Làm đúng từng dòng được liệt kê |
| Chưa đọc được QR | Xoay nhãn, tránh lóa, hoặc **Dùng mã này** (gõ tay) |
| Chưa có khối lượng đúng của nhãn này | Nhập số cân được ở bước 6 |
| Nhãn trùng kiện vừa quét | **Vẫn dùng nhãn này** |
| Lệch quá 8 g / không thuộc Bãi nào | Cân lại (đặt về 0). Bãi A là 15-50 g |
| Băng chạy quá 18 giây | Xem IR và chỗ kẹt; nếu băng chậm thật thì tăng thời hạn |
| Thấy 2 kiện / chưa chắc vuông hay chữ nhật | Dọn mặt băng, đặt thẳng, kéo lại 4 góc băng |
| Camera vẫn thấy kiện (gắp trượt) | Kết thúc, đỡ tay, về Home, sửa bài gắp |
| Đã DỪNG giữa lúc gắp hoặc thả | **Đỡ hộp trước**, rồi mới Về Home (kẹp sẽ mở). Chạy lại từ đầu |
| Mất kết nối bo mạch | Ngắt nguồn servo, cắm lại USB, Kết nối |
