# Checklist chạy thật lần đầu: 1 hộp vuông khoảng 100 g, 1 Zone băng, Bãi A

Làm đúng thứ tự trong `C:\Work\Kilo-Arm-pqc-ui\hmi2`. Bước nào sai thì dừng ở đó. Tay luôn gần **công tắc nguồn servo**. Mọi thứ mới chỉ chạy đúng trong mô phỏng.

> ## ⚠ MỖI LẦN trước khi bật nguồn servo
> Hai tay chung **MỘT** nguồn: bật cho tay 1 là tay 2 cũng có điện.
> - [ ] Bấm **CẮT XUNG CẢ 2 TAY**. Nút chỉ ghi "CẮT XUNG", không có "CẢ 2 TAY", nghĩa là chưa thấy tay 2: **không bật nguồn**.
> - [ ] Xác nhận mọi kênh đã tắt: trang Tay 1 và Tay 2 đều ghi "Đã cắt xung", không có báo lỗi đỏ. Bo mạch đọc lại từng kênh, còn kênh nào chưa tắt thì báo lỗi.
> - [ ] Cả hai tay nằm chắc ở chỗ an toàn, không ai trong tầm với.
> - [ ] Bật nguồn, **nhìn cả hai tay 10 giây**. Tay nào động, kêu hoặc nóng thì ngắt nguồn ngay.

**A. Chưa bật nguồn servo**
- [ ] 1. Đóng HMI cũ và Serial Monitor.
- [ ] 2. Rút hết nguồn. Không cắm cáp vào cổng USB riêng của chip (dùng chung GPIO19, GPIO20 với cảm biến), chỉ cắm cổng UART.
- [ ] 3. Nối IR 1 (chỗ quét QR) OUT vào **GPIO20**, IR 2 (chỗ gắp) OUT vào **GPIO19**, VCC vào 3V3, GND chung. Đo OUT: **không được quá 3,3 V**.
- [ ] 4. (Bo mạch 320 đã nạp 2.7.2 ngày 27/12: bỏ qua bước 4 đến 6.) **Lưu cài đặt trước khi nạp:** cắm USB, mở `cai_dat_luu.bat`. Phải thấy "ĐÃ LƯU" và đủ số của **cả hai tay**. Báo "THẤT BẠI" thì chưa nạp. Chép file `cai_dat_....json` ra USB hoặc điện thoại.
- [ ] 5. Nạp firmware **2.7.2** bằng `flash.bat`. Servo vẫn tắt.
- [ ] 6. **So lại sau khi nạp:** mở `cai_dat_so.bat`. Phải ghi 2.7.2 và "GIỐNG HẾT". Ghi "KHÁC NHAU" hoặc "THẤT BẠI" thì **không bật nguồn servo**, dừng ở đây.
- [ ] 7. Mở `run.bat`, vào Chạy tự động, **Cài đặt luồng**. Che từng cảm biến: đèn phải đổi "trống" và "CÓ VẬT" đúng cái. Mặc định là LOW; ngược thì đổi sang HIGH rồi Lưu. Rút dây OUT: phải báo "CÓ VẬT".
- [ ] 8. **Cân (làm lại: bo mạch mới chưa hiệu chỉnh, số 99,713 chỉ là mặc định):** màn Cân, đặt về 0. Hiệu chỉnh (Nâng cao, Hiệu chỉnh cân) bằng vật đã biết khối lượng **khoảng 200 g**. Lấy ra, đặt lại, số phải đúng. Rồi **cân lại hộp demo**: phải trong **70-130 g**. Ghi số: ______ g. Đây là khối lượng đúng của nhãn, nhập ở bước 22.
- [ ] 9. **Gắn chắc camera YOLO** ngay trên chỗ gắp, nhìn thẳng xuống. Sau này camera xê dịch thì phải **vẽ lại zone**.
- [ ] 10. **Camera QR:** Quét QR ra đúng hình. Đọc 5 nhãn thật và so chữ với nhãn (lần đo mới nhất 23/12 đọc được 4/5). Nhãn không đọc được thì gõ mã tay.
- [ ] 11. **YOLO với hộp thật trên băng:** mở Cài đặt luồng, đặt hộp ở chỗ gắp, xem 30 giây ở vài vị trí. Hộp xanh lá trên băng xanh lá nên dễ mất khung. Khung chập chờn, mất hoặc sai cỡ thì dán giấy **trắng hoặc nâu** lên mặt trên (không che nhãn QR) rồi thử lại. Lấy hộp ra: không được còn khung nào.
  - [ ] Làm sau: đặt **hai kiện thật chạm nhau** trên băng, màn hình phải báo 2 kiện (mới thử bằng ảnh ghép).

**B. Chỉ băng tải (servo vẫn tắt)**
- [ ] 12. Màn Băng tải: chạy tới, **DỪNG**. Dừng phải ăn ngay. Encoder có số.
- [ ] 13. Chạy lùi: chỉ thử nếu muốn trả hàng tự động. Mặc định người lấy kiện ra.

**C. Tay 1 (không ai trong tầm với, tay 2 nằm yên và đã cắt xung)**
- [ ] 14. **Cài đặt từng khớp của tay đen** (bo mạch mới chưa có cài đặt, tay bị khóa tới khi xong cả 6). Làm khung ⚠, rồi Cài đặt lần đầu. Mỗi khớp:
  - [ ] Đỡ tay, đưa khớp về gần tư thế nghỉ. Kiểm tra số bắt đầu (gợi ý từ tay trắng, chưa kiểm tra), bấm bật. Giật mạnh thì **CẮT XUNG**, sửa số, bật lại.
  - [ ] Nhích ▶ vài bước nhỏ, xem đúng chiều hay ngược chiều.
  - [ ] Đi chậm về hai phía tới khi vừa chạm, đặt làm giới hạn. Đặt Home giống tư thế nghỉ của tay trắng.
  - [ ] **Đế và Vai** (servo chưa rõ loại): vạch bút chì ở hai chỗ chạm, đo góc thật giữa hai vạch bằng thước đo góc rồi nhập. Lưu xong mọi khớp tắt, vẫn phải đỡ tay.
  - [ ] Xong cả 6: chạy `cai_dat_luu.bat` (đóng HMI trước) để có bản lưu của tay đen.
- [ ] 15. **Dán băng keo đánh dấu Bãi A** trên bàn.
- [ ] 16. Làm hết khung ⚠ ở trên, bật nguồn servo, rồi bật tay 1.
- [ ] 17. **Bài nháp** "Tay đen: gắp (nháp)", "Tay đen: thả (nháp)" lấy từ tay trắng: không có hộp, bấm **Đi tới** từng bước một, sửa bước sai, đi thử lại, rồi mới Bỏ nhãn nháp. Hoặc dạy lại **1 bài gắp**: đứng trên kiện, hạ xuống, đóng kẹp, nhấc lên, rồi **xoay Đế tới khi kiện ra khỏi hình camera YOLO**.
- [ ] 18. Dạy lại **1 bài thả** vào ô băng keo Bãi A, bắt đầu từ tư thế cuối của bài gắp: đứng trên bãi, hạ xuống, mở kẹp, nhấc lên. Chạy thử từng bài, không có kiện.
- [ ] 19. **Băng đứng yên, hộp thật:** đặt hộp ở chỗ gắp, chạy bài gắp rồi bài thả, về Home. Phải đúng **3 lần liền**: không trượt, không rơi, hộp nằm trong ô Bãi A. Sai một lần thì sửa bài và đếm lại từ đầu.

**D. Cài đặt luồng**
- [ ] 20. Lắp thanh dẫn để hộp nằm thẳng theo băng. Đặt hộp ở chỗ gắp. Vẽ 1 Zone băng trùm chỗ đó, chọn chiều băng. Gán bài gắp cho hộp vuông, bài thả cho hộp vuông, Bãi A. Lưu. Trang phải ghi "hộp vuông", zone từ 60%, đúng tên bài. "Bài bị từ chối" phải trống (trang kiểm tra theo giới hạn đọc từ bo mạch).

**E. Chạy luồng**
- [ ] 21. Bấm **Tắt tay máy**, đóng `run.bat`, mở **`run_that.bat`**, Kết nối. Nếu đã ngắt nguồn servo thì làm lại khung ⚠. Bật tay 1, xác nhận tay 2 đã tắt, đặt cân về 0, bấm **Mở khóa chế độ thật**.
- [ ] 22. Tích **Chạy từng bước**. Quét xong nhãn, trang hỏi khối lượng đúng: nhập số đã ghi ở **bước 8**. Chạy tới trước bước gắp rồi bấm **Hộp hỏng**. Băng phải đứng, tay không động.
- [ ] 23. Chạy lại từng bước tới hết với 1 hộp. Thử **DỪNG** một lần khi băng chạy và một lần khi tay chạy chậm.
- [ ] 24. Đúng 3 lần liền thì mới bỏ tích từng bước.

**Dừng giữa lúc gắp hoặc thả:** tay giữ nguyên và không tự chạy tiếp. Đỡ kiện, tự đưa tay về Home, rồi chạy lại từ đầu.
