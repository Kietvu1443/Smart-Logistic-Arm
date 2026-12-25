# Checklist chạy thật lần đầu: 1 hộp vuông khoảng 100 g, 1 Zone băng, Bãi A

Làm đúng thứ tự. Bước nào sai thì dừng ở đó. Tay luôn gần **công tắc nguồn servo**. Mọi thứ mới chỉ chạy đúng trong mô phỏng.

**A. Chưa bật nguồn servo**
- [ ] 1. Đưa bản mới vào `C:\Work\Kilo-Arm`. Đóng HMI cũ và Serial Monitor.
- [ ] 2. Rút hết nguồn. Tháo dây cảm biến cũ ở GPIO19. Kiểm tra GPIO17 không còn dây rơ-le băng tải cũ.
- [ ] 3. Nối IR 1 (chỗ quét QR) OUT vào **GPIO17**, IR 2 (chỗ gắp) OUT vào **GPIO18**, VCC vào 3V3, GND chung. Đo OUT: **không được quá 3,3 V**.
- [ ] 4. **Lưu cài đặt trước khi nạp:** cắm USB, mở `cai_dat_luu.bat`. Phải thấy "ĐÃ LƯU" và đủ số của **cả hai tay**. Báo "THẤT BẠI" thì chưa nạp. Chép file `cai_dat_....json` ra USB hoặc điện thoại.
- [ ] 5. Nạp firmware **2.7.0** bằng `flash.bat`. Servo vẫn tắt.
- [ ] 6. **So lại sau khi nạp:** mở `cai_dat_so.bat`. Phải ghi 2.7.0 và "GIỐNG HẾT". Ghi "KHÁC NHAU" hoặc "THẤT BẠI" thì **không bật nguồn servo**, dừng ở đây.
- [ ] 7. Mở `run.bat`, vào Chạy tự động, **Cài đặt luồng**. Che từng cảm biến: đèn phải đổi "trống" và "CÓ VẬT" đúng cái. Mặc định là LOW; ngược thì đổi sang HIGH rồi Lưu. Rút dây OUT: phải báo "CÓ VẬT".
- [ ] 8. Cân: đặt về 0, thử một vật đã biết khối lượng.
- [ ] 9. Camera: Quét QR ra đúng hình camera QR; Cài đặt luồng ra đúng hình camera YOLO. Thử đọc 5 nhãn thật và so chữ với nhãn (lần đo mới nhất 23/12 đọc được 4/5). Nhãn không đọc được thì gõ mã tay.

**B. Chỉ băng tải (servo vẫn tắt)**
- [ ] 10. Màn Băng tải: chạy tới, **DỪNG**. Dừng phải ăn ngay. Encoder có số.
- [ ] 11. Chạy lùi: chỉ thử nếu muốn trả hàng tự động. Mặc định người lấy kiện ra.

**C. Tay 1 (không ai trong tầm với, tay 2 tắt)**
- [ ] 12. Xem giới hạn tay 1 **đã lưu trên bo mạch** ở bước 4, nhất là Kẹp. Dạy trong giới hạn này, không theo 70-105 mặc định. Rồi bật nguồn servo, bật tay 1.
- [ ] 13. Dạy lại **1 bài gắp**: đứng trên kiện, hạ xuống, đóng kẹp, nhấc lên, rồi **xoay Đế tới khi kiện ra khỏi hình camera YOLO**.
- [ ] 14. Dạy lại **1 bài thả** cho Bãi A, bắt đầu từ tư thế cuối của bài gắp: đứng trên bãi, hạ xuống, mở kẹp, nhấc lên. Chạy thử từng bài, không có kiện.

**D. Cài đặt luồng**
- [ ] 15. Lắp thanh dẫn để hộp nằm thẳng theo băng. Đặt hộp ở chỗ gắp. Vẽ 1 Zone băng trùm chỗ đó, chọn chiều băng. Gán bài gắp cho hộp vuông, bài thả cho hộp vuông, Bãi A. Lưu.
- [ ] 16. Trang phải ghi "hộp vuông", zone từ 60%, đúng tên bài. "Bài bị từ chối" phải trống (trang kiểm tra theo giới hạn đọc từ bo mạch).

**E. Chạy luồng**
- [ ] 17. Đóng `run.bat`, mở **`run_that.bat`**, Kết nối, đặt cân về 0, bấm **Mở khóa chế độ thật**.
- [ ] 18. Tích **Chạy từng bước**. Chạy tới trước bước gắp rồi bấm **Hộp hỏng**. Băng phải đứng, tay không động.
- [ ] 19. Chạy lại từng bước tới hết với 1 hộp. Thử **DỪNG** một lần khi băng chạy và một lần khi tay chạy chậm.
- [ ] 20. Đúng 3 lần liền thì mới bỏ tích từng bước.

**Dừng giữa lúc gắp hoặc thả:** tay giữ nguyên và không tự chạy tiếp. Đỡ kiện, tự đưa tay về Home, rồi chạy lại từ đầu.
