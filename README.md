# Smart-Logistic-Arm – "bộ não" phân loại bưu kiện

YOLO tìm bưu kiện → QR chọn vùng → logic mờ đánh giá rủi ro/lực kẹp → FSM chạy chu trình → gửi lệnh cho ESP32-S3 và báo trạng thái lên backend.

> **Chưa kiểm chứng:** chưa chạy với phần cứng thật hay model YOLO đã huấn luyện. Phần YOLO chỉ được test bằng detector giả; phần còn lại có test tự động (`pytest -q`).

## Phase 5A — Backend kiểm tra và QR động

Xem [hướng dẫn backend](backend/README.md) để chạy PostgreSQL và API trên loopback, tái hiện lượt kiểm tra mô phỏng, sao lưu, khôi phục và đối soát. Phase 5A đã kiểm tra các hợp đồng API, QR động và lưu bằng chứng ngoại tuyến. Các mục chạy Brain, QR `P001|HN` và REST bên dưới mô tả luồng cũ. Tích hợp Brain đầy đủ thuộc Phase 5B. Kiểm chứng phần cứng thuộc Phase 4.

## Cài đặt
Cài PyTorch CUDA trước (GPU NVIDIA), rồi mới cài phần còn lại:
```
pip install torch torchvision --index-url https://download.pytorch.org/whl/cu121
pip install -r requirements.txt
```
`yolo.device` trong `config.yaml`: `auto` (cuda:0 nếu có, không thì cpu), `cpu` hoặc `cuda:0`; `yolo.half` bật fp16 trên cuda.

## Chạy
1. Gán nhãn + huấn luyện: xem `docs/roboflow_labeling.md` → có `models/best.pt`.
2. Giả lập (camera = ảnh trong thư mục `samples/`, cân/ESP32 giả, không cần backend):
   ```
   python main.py --sim
   ```
   Thiếu `models/best.pt` thì chương trình thoát kèm thông báo "run train.py".
3. Thật: `python main.py` (webcam, cổng serial, backend theo `config.yaml`).

Test: `pytest -q`.

## Cấu hình (`config.yaml`)
- `zones`: vùng thả A/B/C/REJECT (mm).
- `origin_to_zone`: nơi gửi trong QR → vùng, vd `HN: A`.
- `thresholds.max_weight_kg`: **giá trị tạm 2 kg – hãy đặt tải trọng thật**. `reject_risk: 60`, `qr_max_failures: 3`.
- `coords`: đổi pixel → mm tuyến tính (`mm_per_px`, `origin_x`, `origin_y`). Camera nghiêng thì cần homography.
- `serial`, `backend`, `yolo.weights`, `camera.source`.

QR có dạng `P001|HN` (mã kiện | nơi gửi). Nơi gửi lạ, sai định dạng hoặc không đọc được = lỗi QR; 3 lần lỗi → ERROR → vùng REJECT.

## Logic mờ
Đầu vào: cân nặng 0–5 kg, độ tin cậy YOLO 0–1. Đầu ra: risk 0–100 (> 60 thì REJECT), lực kẹp %, tốc độ %. Lớp `bag` kẹp nhẹ hơn `box` (×0.7); `damaged` đi thẳng REJECT. Dùng scikit-fuzzy, lỗi thì tự chuyển sang luật viết tay; biến `fuzzy.controller.engine` cho biết bộ nào đang chạy (`skfuzzy` hoặc `fallback`).

## FSM
```
IDLE -> DETECT -> SCAN -> WEIGH -> DECIDE -> PICK -> PLACE -> IDLE
          |         |                          |
      damaged   3 lỗi QR                  ESP32 lỗi
          v         v                          v
        PICK(REJECT) ERROR -> PICK(REJECT)   ERROR -> IDLE
Bất kỳ lúc nào: manual_on / estop -> MANUAL;  manual_off -> IDLE
```

## Giao thức serial của client Brain cũ (USB-CDC, 115200)
Brain gửi 1 dòng JSON kết thúc `\n`:
```
{"x": 50.0, "y": 100.0, "zone": "B", "grip": 60, "speed": 80}
```
`x,y` là vị trí lấy tính bằng mm, `zone` là A/B/C/REJECT, `grip` và `speed` tính theo phần trăm. ESP32 trả một dòng `DONE` hoặc `ERR:<lý do>`. Quá hạn `esp32_timeout_s` là lỗi. Giao thức an toàn hai tay của Phase 3 được bàn giao riêng trong [kế hoạch Phase 3](.codex/plans/2026-12-15-phase3-dual-arm-firmware-safety.md).

## REST backend của Brain hiện tại
- `POST {url}/api/state` mỗi lần đổi trạng thái: `{"state": "PICK", "parcel": "P001", "zone": "A", ...}`.
- `GET {url}/api/manual` (hỏi ~1 giây/lần) trả `{}` hoặc một lệnh:
  `{"cmd":"manual_on"}`, `{"cmd":"manual_off"}`, `{"cmd":"pick","x":..,"y":..,"zone":"A"}`, `{"cmd":"estop"}`.
  Sau `estop` phải `manual_off` mới chạy lại; trong lúc estop lệnh `pick` bị bỏ qua.
- Client trạng thái cũ chỉ ghi log khi gửi báo cáo thất bại. Theo hợp đồng kiểm tra Phase 5A, Brain giữ HOLD khi thiếu xác nhận lưu phép cân hoặc khi kết quả thao tác chưa rõ.

## Xem live / test model (GUI)

```
python tools/live_detect_gui.py
```

Chạy `models/best.pt` trực tiếp trên webcam / video / thư mục ảnh, không cần FSM/ESP32. Video bên trái, điều khiển bên phải:
chọn camera (dò 0-5, nút "Làm mới"), độ phân giải (hiện độ phân giải thực tế), model, ngưỡng conf, bật/tắt QR / FPS / lật gương.
Box tô màu theo conf (xanh = cao, vàng = vừa, cam = thấp); thống kê FPS, ms suy luận, số box, QR cuối (+ vùng nếu đúng `P001|HN`).
Phím: `SPACE` chụp (ảnh gốc -> `dataset/raw/box/live_<ms>.jpg`) | `P` tạm dừng | `Q`/`Esc` thoát.
Cài đặt nhớ trong `tools/live_detect_settings.json` (bị gitignore). Logic ở `tools/live_core.py`.

## Chụp ảnh dataset (GUI)
Công cụ chụp ảnh huấn luyện YOLO bằng webcam:
```
pip install -r requirements.txt
python tools/capture_gui.py
```
![Ảnh chụp màn hình giao diện chụp ảnh](docs/capture_gui.png)
<!-- TODO: chụp màn hình app và lưu vào docs/capture_gui.png -->

- Chọn camera (0–3) + độ phân giải → **Kết nối**. Chọn nhãn `box / bag / damaged / no_code`, ảnh lưu vào `dataset/raw/<nhãn>/`.
- **Chụp** hoặc phím **SPACE**. Mặc định lưu **cả khung hình**. Bật **Cắt vuông giữa** để lưu ô vuông 640×640 ở giữa (nếu camera nhỏ hơn thì lấy cạnh ngắn); khung xanh trên preview luôn hiển thị làm hướng dẫn.
- **Tự động**: chụp mỗi 0.5–5 giây; tuỳ chọn *Chỉ chụp khi có chuyển động*.
- **Số ảnh mục tiêu** (mặc định 50, 0 = không giới hạn): chế độ tự động tự tắt và kêu bíp khi nhãn hiện tại đủ ảnh; thanh tiến trình hiện "x / mục tiêu". Chụp tay vẫn chụp được quá mục tiêu.
- **Bỏ ảnh mờ**: bỏ ảnh có điểm Laplacian thấp hơn ngưỡng (tính trên vùng sẽ lưu; tick **Bỏ qua lọc mờ khi chụp tay** để SPACE/nút Chụp luôn lưu, chế độ tự động vẫn lọc); điểm nét hiển thị trực tiếp.
- **Xoá ảnh vừa chụp** hoàn tác ảnh gần nhất trong phiên; **Mở thư mục** mở `dataset/raw`.
- Tên file có dấu thời gian, không bao giờ ghi đè. Cài đặt lần trước lưu ở `tools/capture_settings.json`.

## Gán nhãn dữ liệu
Công cụ gán nhãn YOLO offline (thay Roboflow):
```
python -m tools.label_gui
```
- Mở ảnh trong `dataset/raw/<lớp>/`; nhãn ghi vào `dataset/labeled/<lớp>/<tên>.txt` (định dạng YOLO). File `.txt` **rỗng** = đã xác nhận ảnh nền (phím **E**); không có file = chưa gán. Chỉ xem ảnh không tạo nhãn.
- Lớp đọc từ `dataset/data.yaml` (`names`). Chuột trái kéo để vẽ, kéo box để di chuyển, kéo 4 góc để đổi cỡ; lăn chuột zoom, chuột phải (hoặc Space + kéo) để pan, **Vừa khung** để về toàn ảnh.
- Phím: **A/D** hoặc **←/→** đổi ảnh, **1–9** chọn lớp (đổi lớp box đang chọn), **Del** xoá, **Ctrl+Z/Y** hoàn tác, **Ctrl+C/V** chép box sang ảnh khác, **Enter** nhận gợi ý AI. Tự lưu khi đổi ảnh/đóng.
- **Gợi ý nhãn (AI)** cần `ultralytics` import được và `models/best.pt`; gợi ý vẽ nét đứt, chỉ được lưu khi nhấn Enter.
- **Kiểm tra trùng lặp** gắn ⚠ cho ảnh gần giống nhau (dHash, khoảng cách Hamming ≤ 5). Khi xuất, ảnh trùng trong cùng thư mục lớp luôn nằm cùng một tập (tránh rò rỉ train/val).
- **Xuất dataset** chia train/val/test theo từng thư mục lớp, ghi `dataset/images|labels/{train,val,test}` (tên file có tiền tố thư mục lớp) và **ghi đè** `dataset/data.yaml` (giữ thứ tự `names`). Bỏ qua ảnh chưa gán; ảnh nền (nhãn rỗng) được xuất. Thư mục đích cũ bị xoá sau khi xác nhận.
- Số box mỗi lớp hiển thị bên phải, đỏ nếu dưới 50.
