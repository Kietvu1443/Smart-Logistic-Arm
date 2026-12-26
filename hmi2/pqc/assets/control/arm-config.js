/* Số đo của HÌNH 3D tay 1. CHỈ đổi hình vẽ: không đổi lệnh, giới hạn hay bài đã dạy.
   Cách đo và chụp ảnh: hmi2/pqc/CAN_CHINH_3D.md. Độ dài: mm. Góc: độ. */

/** Đổi thành true khi hình đã khớp ảnh chụp tay thật ở Home, gắp 1, gắp 2, thả 2. Khi đó dòng "chưa khớp tay thật" mới mất. */
export const CALIBRATED = false;

/* góc trên hình = zero + sign × k × (góc lệnh − at)
   at:   góc lệnh ở Home đang cài trên bo mạch.
   zero: góc trên hình ở Home. Vai: 0 là thẳng đứng, dương là ngả về trước. Khuỷu, Cổ tay: 0 là thẳng hàng với đoạn trước, dương là gập xuống.
   sign: 1 hoặc -1, góc lệnh tăng thì hình quay chiều nào.
   k:    số độ tay quay thật khi góc lệnh tăng 1. Bo mạch phát 1000 đến 2000 µs cho 0 đến 180; servo cỡ MG996R quay khoảng 0,09° mỗi µs, nên k khoảng 0,5.
   TẠM = chưa đo trên tay thật. */
export const JOINTS = [
  { name: 'Đế',     at: 103, zero: .5,  sign: -1, k: .5 }, // sign: suy từ ảnh camera (thả ở phía đầu băng). zero, k: TẠM
  { name: 'Vai',    at: 41,  zero: -17, sign: 1,  k: .5 }, // sign: suy từ bài đã dạy (lệnh tăng thì tay hạ xuống). zero, k: TẠM
  { name: 'Khuỷu',  at: 81,  zero: 80,  sign: -1, k: .5 }, // sign: suy từ bài đã dạy. zero, k: TẠM
  { name: 'Cổ tay', at: 54,  zero: 33,  sign: 1,  k: .5 }, // sign: suy từ bài đã dạy (kẹp luôn chúc xuống lúc gắp). zero, k: TẠM
  { name: 'Xoay',   at: 94,  zero: 90,  sign: 1,  k: .5 }, // TẠM: ở 94 hai ngón mở dọc theo băng, để kẹp cạnh 3 cm của hộp nằm ngang băng
];
/** Khoảng hở giữa hai ngón ở hai góc lệnh. 50 là góc đã dạy để kẹp cạnh 3 cm. TẠM. */
export const GRIP = { open: { at: 0, gap: 47 }, shut: { at: 50, gap: 30 } };

/** Kích thước tay, đo từ tâm trục tới tâm trục. TẠM: ước lượng từ ảnh. */
export const SIZE = { base: 140, deck: 30, shoulder: 110, upper: 150, fore: 125, wrist: 63, hand: 47, finger: 47, width: 54, pad: 18 };

/** Đồ vật quanh tay. Gốc là tâm trục Đế, mặt bàn cao 0. x: từ tay ra phía băng. z: dọc băng, dương về phía đầu băng gần chỗ gắp. TẠM hết. */
export const SCENE = {
  belt: { x: 118, width: 66, top: 69, from: -330, to: 34 },
  ir: [-220, 0],               // z của kiện khi IR 1, IR 2 thấy
  box: { along: 30, height: 30, across: 60 }, // hộp 6×3×3 cm nằm ngang băng
  area: { name: 'Bãi A', x: 95, z: 76, size: 80 },
};
