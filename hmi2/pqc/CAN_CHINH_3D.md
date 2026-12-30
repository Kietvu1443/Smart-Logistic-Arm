# Cân chỉnh hình 3D theo tay thật

Chỉ đổi hình vẽ, không đổi lệnh hay bài đã dạy. Số đo ghi vào `assets/control/arm-config.js`.
Ảnh để vào `C:\Work\anh_pqc\tay_that\`.

**An toàn:** cho tay chạy bằng HMI như mọi ngày, một người giữ công tắc nguồn servo. Chỉ lại gần đo khi tay đứng yên. Không đưa tay vào giữa kẹp. Tư thế nào chưa từng chạy thật thì bỏ qua và báo lại.

## 1. Chụp 7 ảnh

Đặt điện thoại ngang, cao bằng trục Vai, cách tay khoảng 1 m, không zoom. Nhìn thẳng vào mặt bên sao cho thấy cả bệ lẫn đầu kẹp. Dựng một cây thước thẳng đứng cạnh bệ.

| File | Tư thế | Góc lệnh |
|---|---|---|
| `home.jpg` | Home | 103, 41, 81, 54, 94, 0 |
| `gap1.jpg` | Gắp bước 1 | 104, 41, 37, 180, 94, 0 |
| `gap2.jpg` | Gắp bước 2, có hộp trên băng | 104, 68, 37, 148, 94, 0 |
| `tha2.jpg` | Thả bước 2 | 43, 100, 0, 98, 94, 50 |
| `tren_gap2.jpg` | Gắp bước 2, chụp thẳng từ trên xuống | như trên |
| `tren_tha2.jpg` | Thả bước 2, chụp thẳng từ trên xuống | như trên |
| `kep.jpg` | Chụp gần kẹp, đang mở | góc 0 |

`tha2.jpg`: Đế đã quay, nên đi vòng để vẫn nhìn thẳng vào mặt bên của tay.

## 2. Đo 14 số (mm)

| Ghi vào | Đo gì |
|---|---|
| `SIZE.shoulder` | Mặt bàn tới tâm trục Vai |
| `SIZE.upper` | Tâm trục Vai tới tâm trục Khuỷu |
| `SIZE.fore` | Tâm trục Khuỷu tới tâm trục Cổ tay |
| `SIZE.wrist + hand + finger` | Tâm trục Cổ tay tới giữa miếng kẹp |
| `SIZE.base` | Cạnh tấm bệ |
| `GRIP.open.gap` | Khoảng hở hai ngón ở góc 0 |
| `GRIP.shut.gap` | Khoảng hở hai ngón ở góc 50, không có hộp |
| `SCENE.belt.top` | Mặt bàn tới mặt băng |
| `SCENE.belt.width` | Bề rộng mặt băng |
| `SCENE.belt.x` | Tâm trục Đế tới đường giữa băng |
| `SCENE.belt.to` | Tâm trục Đế tới đầu băng gần chỗ gắp, đo dọc theo băng |
| `SCENE.ir` | Khoảng cách IR 1 tới IR 2 |
| `SCENE.area.x`, `z` | Tâm trục Đế tới tâm Bãi A: ngang ra phía băng, và dọc theo băng |

## 3. Trả lời 2 câu

1. Đứng sau tay nhìn ra băng, Bãi A nằm bên phải hay bên trái?
2. Ở gắp bước 2, hai ngón kẹp vào cạnh 3 cm hay cạnh 6 cm của hộp?

## 4. Sau đó

Từ ảnh tính lại `zero`, `sign`, `k` của từng khớp, ghép ảnh thật cạnh hình 3D cho Home, gắp 1, gắp 2, thả 2, rồi chạy phép kiểm xuyên nhau. Khớp hết mới đổi `CALIBRATED` thành `true`.
