# HMI 2.0: hướng dẫn nhanh

**An toàn:** nút đỏ CẮT XUNG luôn ở góc trên bên phải. Nút này tắt tín hiệu, không ngắt điện, và tay máy sẽ thả lỏng nên có thể sụp. Luôn để công tắc nguồn servo trong tầm tay.

## Làm thử trong 1 phút (tay máy đã cài đặt)
1. Cắm cáp USB, bật công tắc nguồn servo, mở `run.bat`.
2. Bấm **BẮT ĐẦU**.
3. Nhìn tay máy: gần giống hình và không có ai trong tầm với thì bấm **Đúng, bật tay máy**. Chờ dòng trên cùng thành chấm xanh "Sẵn sàng".
4. Bấm **Dạy tay máy**, rồi **Lưu bước này**. Đó là bước 1.
5. Giữ nút ▶ ở hàng **Đế** khoảng hai giây, rồi bấm **Lưu bước này**. Đó là bước 2.
6. Bấm **Chạy thử**. Muốn dừng thì bấm **DỪNG**.
7. Bấm **Xong**. Từ giờ chỉ cần chọn bài rồi bấm **CHẠY**.
8. Xong việc: bấm **Tắt tay máy**, chờ tay máy về tư thế nghỉ, đỡ tay máy, bấm **Đang đỡ, tắt đi**. Rồi mới tắt công tắc nguồn và đóng cửa sổ.

Không có tay máy vẫn tập được: chạy `.venv\Scripts\python.exe tests\hmi2_fake_board.py` từ thư mục gốc. Thêm `GIA-MOI` ở cuối để tập cài đặt lần đầu.

## Nạp và xóa kịch bản
Ở màn **Dạy tay máy**, bấm **Nạp kịch bản** rồi chọn file `.json` có `steps` (mỗi bước 6 góc). File được thêm thành bài mới, tay máy chưa chạy. Bước nào vượt giới hạn khớp thì bài không chạy và máy báo rõ. Muốn xóa, chọn bài rồi bấm **Xóa bài**.

## Sửa các bước của bài
Mỗi bước hiện 6 góc theo thứ tự Đế, Vai, Khuỷu, Cổ tay, Xoay, Kẹp.
- **Đi tới**: đưa tay máy tới bước đó. **Tay máy sẽ chạy.**
- **Sửa**: gõ lại từng góc, hoặc bấm **Lấy vị trí tay máy** để điền góc hiện tại, rồi **Lưu**.
- **Nhân đôi**: chép bước đó xuống ngay dưới.
- **Chèn**: thêm vị trí hiện tại của tay máy vào ngay sau bước đó. **Lưu bước này** thì thêm vào cuối bài.

## Home
Ở màn **Dạy tay máy**, đưa tay máy tới tư thế muốn dùng rồi bấm **Đặt làm Home**. Tay máy về đây khi bấm **Về Home**, khi tắt và khi bật lại, nên chọn tư thế tự đứng vững khi mất điện.

## Chạy mượt từng khớp
Ở màn **Dạy tay máy**, ô **Mượt** của mỗi khớp:
- Bật: khớp tăng và giảm tốc từ từ, theo **Tốc độ** trong Nâng cao.
- Tắt: khớp chạy thẳng tới góc ngay, không theo **Tốc độ**. Nút DỪNG không dừng kịp khớp này.

Ban đầu mọi khớp đều bật, kể cả Kẹp. Cài đặt lần đầu và **Tắt tay máy** luôn chạy mượt. Cần phần mềm bo mạch 2.4.0.

## Góc tới 270
Trong **Nâng cao**, bảng **Từng khớp**, mọi khớp nhận **Lớn nhất** tới 270. Cần phần mềm bo mạch 2.6.0. Servo loại 180 độ có thể chạm cữ trong trước 270, nên dừng tăng khi nó kêu hoặc không quay thêm. **Xung min** và **Xung max** luôn ứng với góc 0 và 180, góc trên 180 đi tiếp cùng tỉ lệ. Với xung 1000 và 2000, góc 270 là xung 2500 µs. Tăng từng ít một và để ý dây.

## Chỉnh góc kẹp
Ở màn **Dạy tay máy**, gõ **Góc mở** và **Góc đóng** rồi bấm **Lưu góc kẹp**. Nút **Mở kẹp**, **Đóng kẹp** và thanh trượt dùng hai góc này. Nới mỗi lần vài độ, dừng khi kẹp kêu hoặc gồng.

## Hai tay máy
- Bấm **Tay 1** hoặc **Tay 2** ở trên cùng để đổi trang. Mỗi tay có cài đặt, Home và bài riêng.
- Tay 2 là tay 6 trục giống tay 1, kênh CH0 đến CH5 (CH5 là kẹp). Cần phần mềm bo mạch 2.8 và cài đặt từng khớp, không bỏ qua được.
- Dây tay 2: SDA vào GPIO10, SCL vào GPIO11, VCC vào 3V3, GND chung. Không thấy tay 2 thì tay 1 vẫn dùng bình thường.
- Mỗi lúc chỉ một tay chạy, và tay kia phải nằm ở tư thế nghỉ đã bấm **Đặt làm Home**, hoặc đã tắt và được bạn xác nhận an toàn.
- **DỪNG** dừng băng tải và giữ cả hai tay. **CẮT XUNG CẢ 2 TAY** làm cả hai tay rơi. **Tắt tay máy** chỉ tắt tay đang chọn.
- Trước khi bật, hãy đỡ tay máy và đưa nó về gần tư thế nghỉ: bo mạch không biết góc thật của khớp.
- Lỡ ngắt nguồn servo khi tay đang bật thì bấm **CẮT XUNG** trước khi cấp nguồn lại, nếu không khớp sẽ giật về góc cũ.

## Cài đặt lần đầu
Sau khi bấm **BẮT ĐẦU**, trang tự dẫn qua 6 khớp. Với mỗi khớp: bật, đi về một phía, đi về phía kia, rồi đưa về giống trong hình.
- Dừng ngay khi khớp **vừa chạm hoặc bắt đầu gồng**. Đừng đẩy tới cùng. Phần mềm không cảm nhận được lực, chỉ bạn thấy được.
- Giới hạn được lưu lùi vào 3° so với chỗ bạn dừng.
- Khớp đứng lâu ở gần cuối hành trình sẽ tự lùi lại 5°.
- Khớp khác động: bấm **Sai khớp**. Không khớp nào động: bấm **Không có gì chuyển động**.
- Mệt thì bấm **Để sau**. Khớp đã xong được lưu trên bo mạch, lần sau làm tiếp.
- Cần chạy ngay: bấm **Bỏ qua cài đặt**. Khớp chưa cài dùng giới hạn chưa kiểm chứng nên có thể đâm vào cữ chặn. Cài lại từng khớp trong **Nâng cao**, nút **Cài đặt lại**.

## Chạy tự động (một kiện mỗi lần, chỉ tay 1)
Tập không cần phần cứng: mở `run_mo_phong.bat`. Lần đầu chạy thật: làm theo `CHECKLIST_NGAY_MAI.md`. Cần phần mềm bo mạch 2.7.2.

1. Bấm **Chạy tự động**. Trang liệt kê những gì còn thiếu. Đủ rồi thì bấm **Chạy 1 kiện**.
2. Đặt kiện lên cân, chờ cân xong, chuyển sang đầu băng rồi bấm **Đã đặt lên băng**.
3. Băng dừng ở IR 1 để quét QR, rồi dừng ở IR 2 để YOLO chọn bài gắp. Tay 1 gắp, thả rồi về nghỉ.

- **Trả hàng** khi lệch quá 20 g so với đơn, không thuộc Bãi nào, hoặc bạn bấm **Hộp hỏng**. Nút này dùng được tới trước khi tay gắp.
- Nhãn chưa có khối lượng thì trang hỏi một lần rồi nhớ trong `khoi_luong.json`. Nhãn `PKG-...` lấy từ cơ sở dữ liệu.
- **Zone băng** là chỗ kiện nằm khi được gắp, vẽ trên hình YOLO. **Bãi** là chỗ thả, chọn theo khối lượng cân được. Cả hai nằm trong **Cài đặt luồng**.
- Bài gắp cần đủ: đứng trên kiện, hạ xuống, đóng kẹp, nhấc lên và đưa kiện ra khỏi hình camera. Bài thả cũng cần nhấc lên sau khi mở kẹp. Bài thiếu bước hoặc vượt giới hạn khớp bị từ chối và được liệt kê, không tự sửa.
- YOLO chỉ thấy khung đứng, nên hộp đặt chéo có thể bị nhận sai hình dạng. Đặt hộp thẳng theo băng.
- Băng tải và tay máy không bao giờ chạy cùng lúc. Bo mạch cũng tự chặn, kể cả khi bấm tay.
- Chế độ thật bị khóa. Mở bằng `run_that.bat`, rồi bấm **Mở khóa chế độ thật** sau mỗi lần kết nối. `run.bat` không mở khóa được.
- Kết quả từng kiện nằm trong `ket_qua.jsonl`, cài đặt trong `luong.json`, đều chỉ trên máy này.

Dây cảm biến: IR 1 vào chân 20, IR 2 vào chân 19, VCC vào 3V3, GND chung, tín hiệu không quá 3,3 V. Đây là hai chân của cổng USB riêng trên chip, nên không cắm cáp vào cổng đó; chỉ dùng cổng UART.

## Giao diện dễ xem ở `/pqc`
Mở `http://127.0.0.1:8020/pqc` khi HMI đang chạy. Trang này dùng chung máy chủ với HMI hiện tại: mở cả hai cùng lúc được, trả lời ở trang nào thì câu hỏi ở trang kia mất.

- **Giám sát:** sáu công đoạn, hình camera có khung YOLO, robot 3D theo góc bo mạch báo, khối lượng, mã QR, Bãi, kết quả gần đây và một nút lớn cho việc cần làm tiếp. Còn thiếu gì thì nút lớn làm luôn việc đó.
- Góc trên hình là góc lệnh, vì tay máy không có cảm biến góc. Hình 3D chưa khớp tay thật: đo và chụp theo `pqc/CAN_CHINH_3D.md`, số đo nằm trong `pqc/assets/control/arm-config.js`.
- **Hàng đạt**, **Hàng không đạt:** 500 lần chạy gần nhất trong `ket_qua.jsonl`, kèm lý do trả hàng. Lần chạy bị dừng giữa chừng nằm riêng ở **Chưa hoàn tất**.
- **Điều khiển:** tay 1 có hình 3D, tay 2 chỉ xem góc. Dạy tay 2, giới hạn khớp, cài đặt luồng và phần mềm bo mạch vẫn ở giao diện hiện tại, bấm **Giao diện kỹ thuật**.
- **DỪNG** và **CẮT XUNG** luôn ở trên cùng, dùng được cả khi đang mở hộp thoại.

Tập với bo mạch giả: `.venv\Scripts\python.exe tests\hmi2_demo_flow.py`. Thêm `--hai-tay` để có cả tay 2. Trang `/pqc` có dải **MÔ PHỎNG** ở mọi trang và ô **Kiện ảo** để đặt kiện; chạy thật thì hai thứ này không hiện.

Tập với bài và cài đặt thật trên bo mạch ảo: `tests\hmi2_real_set_sim.py --chuan-bi` một lần, rồi `--mo`. Đặt biến `HMI2_SIM` (thư mục riêng) và `HMI2_PORT` nếu đang có một bản khác chạy.

## Quét QR và tra đơn
Dùng được cả khi chưa cắm tay máy.
1. Bấm **Quét QR**, đưa nhãn vào khung hình, cách camera khoảng 15 đến 30 cm.
2. Trang tự hiện đơn. Bấm **Quét mã khác** để quét tiếp. Nhãn hỏng thì bấm **Nhập mã bằng tay**.

- Nhãn `P001|HN`: vùng thả lấy từ `config.yaml`, không cần cơ sở dữ liệu.
- Nhãn có sẵn trên hộp: trang hiện nội dung, bạn chọn HN, HCM hoặc DN một lần, lần sau tự nhớ. Nhãn ghi "chưa gán nơi đến" thì không có vùng thả, đừng cho tay máy gắp. Bảng này nằm trong `hmi2\nhan.json` trên máy này, không đưa lên git.
- Nhãn `PKG-...`: cần cơ sở dữ liệu đang chạy (xem `backend/README.md`) và đăng nhập một lần. Phiên đăng nhập mất khi đóng chương trình.
- Trang chỉ dùng đúng một webcam, nhận theo mã USB lưu trong `hmi2\camera.json` (hiện là `VID_1BCF PID_0D1A`, nhìn thẳng xuống băng tải). Thiếu camera này thì trang báo lỗi, không tự chuyển sang webcam khác.
- Đổi camera: Nâng cao, **Đổi camera**, bấm **Xem** từng webcam rồi bấm **Dùng ... để quét QR**. Đừng xem webcam mà chương trình khác đang dùng.
- Camera tự tắt sau 5 giây khi rời màn quét.
- Khung hình được đọc ở 2560x1440 nếu camera cho phép. Một mã chỉ được nhận khi đọc giống nhau ở 2 khung hình.
- In nhãn mới: chọn mức sửa lỗi Q. Bề rộng mã nên từ 1/15 bề rộng vùng camera nhìn thấy, ví dụ nhìn thấy 40 cm thì in mã khoảng 27 mm.
- Thử với hộp thật: chạy `.venv\Scripts\python.exe tests\hmi2_qr_boxes.py`, đặt hộp, bấm phím cách. Khung hình nằm trong `dist\qr-hop` trên máy này.
- Đo tỉ lệ đọc: chạy `.venv\Scripts\python.exe tests\hmi2_qr_webcam.py`. Lệnh này lưu khung hình gốc vào `dist\qr-test\khung-hinh` trên máy này; xóa thư mục đó khi không cần nữa.

## Cân
Cân HX711 nối chung bo mạch với tay máy: DT vào chân 15, SCK vào chân 16, GND vào GND, **VCC vào 3V3, không cắm 5V**. Không cần bật tay máy.
1. Bấm **Cân**. Nếu báo "Chưa kết nối cân" thì cắm cáp USB rồi bấm **Kết nối**.
2. Lấy hết đồ ra, bấm **Cân đang trống**. Làm lại bước này mỗi khi bo mạch khởi động lại.
3. Đặt kiện lên và chờ khoảng 5 giây. Số màu vàng là chưa đứng yên, số màu xanh là đã cân xong.

- Cân trống mà không về 0 thì bấm **Đặt lại về 0**.
- Hiệu chỉnh một lần trước khi dùng: Nâng cao, **Hiệu chỉnh cân**, với một vật đã biết khối lượng (nên từ 500 g). Kết quả được lưu trên bo mạch.
- Khi tập không có tay máy, trang dùng cân giả và luôn ghi "Cân giả để tập". `run.bat` không bao giờ dùng cân giả.

## Cần biết
- **DỪNG** giữ tay máy tại chỗ. **CẮT XUNG** làm tay máy thả lỏng và dừng băng tải.
- Đóng cửa sổ khi chưa **Tắt tay máy**: chuyển động và băng tải tự dừng sau khoảng 2 giây, nhưng servo vẫn giữ.
- Đóng hết các trang HMI (hoặc mất kết nối tới trang) khi máy đang chạy: sau khoảng 3 giây băng tải và tay máy tự dừng, servo vẫn giữ. Chuyển sang tab khác thì không dừng. Mở lại trang thì máy không tự chạy tiếp: kiểm tra kiện trên băng và trong kẹp trước.
- Bài đã dạy nằm trong `bai.json` trên máy tính này. Cài đặt khớp nằm trên bo mạch.
- Tốc độ, kênh, xung, nhật ký và cài phần mềm bo mạch nằm trong **Nâng cao**.

## Cài phần mềm bo mạch (chọn một cách)
Đóng HMI, mở `cai_dat_luu.bat` trước khi cài để lưu cài đặt hai tay và cân. Cài xong thì mở `cai_dat_so.bat` để so lại. Hai lệnh này chỉ đọc.

**Luôn tắt công tắc nguồn servo trước:** trong lúc cài, mạch servo vẫn có thể phát xung cũ.
- **Trên trang:** Nâng cao, bấm **Cài phần mềm bo mạch**.
- **flash.bat:** bấm **Ngắt kết nối** trong Nâng cao, mở `flash.bat`, gõ `C`.
- **VS Code:** bấm **Ngắt kết nối**, mở thư mục `hmi2\firmware`, bấm Upload (mũi tên) của PlatformIO.

## Khi có lỗi
Trang luôn nói một câu và đưa một nút để sửa. Nếu vẫn chưa được:

| Lỗi | Cách xử lý |
|---|---|
| Chưa thấy bo mạch | Đổi cáp USB (cáp phải truyền dữ liệu), cắm đúng cổng UART của bo mạch. |
| Chương trình khác đang dùng bo mạch | Đóng Serial Monitor, HMI cũ, Arduino IDE. |
| Cài phần mềm đứng ở `Connecting...` | Giữ BOOT, bấm rồi thả RESET, thả BOOT, cài lại. |
| Không thấy mạch servo (PCA9685) | Kiểm tra SDA 10, SCL 11, GND chung và nguồn mạch. |
| Chưa tắt được servo | Ngắt công tắc nguồn servo ngay. |
| Không tìm thấy hoặc không mở được camera | Cắm lại camera, đóng Zoom, Teams, OBS, và cho phép ứng dụng dùng camera trong Cài đặt Windows. |
| Chưa kết nối cân, hoặc cân chưa đọc được | Kiểm tra dây HX711: VCC 3V3, GND, DT 15, SCK 16. |
| Kẹp không chạy dù đã thử ổ khác | Kiểm tra servo, giắc cắm và dây. Phần mềm không sửa được lỗi này. |
| IR luôn báo có vật | Kiểm tra dây tín hiệu (đứt dây cũng báo có vật), rồi đổi LOW/HIGH trong Cài đặt luồng. |
| Băng tải bị kẹt nhưng vẫn quay | Kiểm tra dây encoder ở chân 5 và 6. |
