"""Huấn luyện YOLOv8n (4 lớp) rồi chép trọng số sang models/best.pt."""
import argparse
import shutil


def main():
    ap = argparse.ArgumentParser(description="Train YOLOv8n for parcels (4 classes)")
    ap.add_argument("--data", default="dataset/data.yaml")
    ap.add_argument("--epochs", type=int, default=50)
    ap.add_argument("--imgsz", type=int, default=640)
    args = ap.parse_args()

    from ultralytics import YOLO
    r = YOLO("yolov8n.pt").train(data=args.data, epochs=args.epochs, imgsz=args.imgsz)
    shutil.copy(r.save_dir / "weights" / "best.pt", "models/best.pt")
    print("Saved models/best.pt")


if __name__ == "__main__":
    main()
