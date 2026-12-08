# Gán nhãn bằng Roboflow và huấn luyện YOLO

## 1. Chụp ảnh
- Chụp ≥ 100 ảnh mỗi lớp bằng đúng camera và góc đặt thật của dây chuyền, ánh sáng giống lúc chạy.
- Có cả ảnh bưu kiện nhiều kiểu: hộp, túi, kiện hỏng, kiện không có mã QR.

## 2. Gán nhãn
1. Tạo project **Object Detection** trên roboflow.com, upload ảnh.
2. Vẽ khung (bounding box) quanh từng bưu kiện, chọn đúng 1 trong 4 lớp:
   - `box` – hộp carton bình thường
   - `bag` – túi / gói mềm
   - `damaged` – móp, rách, ướt (sẽ bị loại ngay)
   - `no_code` – không thấy mã QR
3. Tên lớp phải **giống hệt** `dataset/data.yaml`.

## 3. Xuất dữ liệu
- Generate version (resize 640×640), thêm augmentation nhẹ (xoay, độ sáng).
- Export định dạng **YOLOv8**, tải zip, giải nén vào `dataset/` sao cho có `dataset/images/train`, `dataset/images/val`, `dataset/labels/...`.
- Nếu file `data.yaml` của Roboflow khác, giữ lại file trong repo (đã đúng 4 lớp).

## 4. Huấn luyện
```
python train.py --epochs 50
```
Kết quả được chép vào `models/best.pt` (đường dẫn trong `config.yaml` → `yolo.weights`). Sau đó chạy `python main.py --sim`.
