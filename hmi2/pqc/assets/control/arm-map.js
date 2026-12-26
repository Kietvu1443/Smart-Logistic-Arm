/* Đổi góc lệnh KILO của tay 1 (giới hạn từng khớp lấy từ bo mạch, có thể tới 270°) sang góc khớp của model 3D. CHỈ ảnh hưởng hình vẽ, không ảnh hưởng robot thật.
   góc model = zero + sign × k × (góc KILO − ref)

   GIÁ TRỊ TẠM, CHƯA ĐO TRÊN ROBOT THẬT:
   - ref, zero: lấy từ tư thế nghỉ trong hình của HMI 2.0 (vai thẳng đứng, kẹp chúc xuống).
   - sign của Vai, Khuỷu, Cổ tay: suy từ các bài đã dạy (kẹp luôn chúc xuống). Đế và Xoay: chưa biết.
   - k: chưa đo, nên tạm để 0.5. Hình vẽ có thể quay ít hoặc nhiều hơn tay thật.
   Cách đo: đưa khớp tới góc A rồi góc B, đo góc quay thật bằng thước → k = góc quay thật / (B − A).
   Model quay ngược chiều robot thì đổi dấu sign của khớp đó. */
export const MEASURED = false; // đo xong cả 5 khớp thì đổi thành true để bỏ dòng nhắc trên màn hình
export const MAP = [
  { name: 'Đế',     ref: 95,  zero: 0,   sign: 1,  k: .5 },
  { name: 'Vai',    ref: 90,  zero: 0,   sign: -1, k: .5 },
  { name: 'Khuỷu',  ref: 180, zero: 75,  sign: -1, k: .5 },
  { name: 'Cổ tay', ref: 54,  zero: 105, sign: -1, k: .5 },
  { name: 'Xoay',   ref: 82,  zero: 0,   sign: 1,  k: .5 },
];
export const REST = [95, 90, 180, 54, 82, 90]; // Home mặc định của firmware, dùng khi chưa kết nối

/** [5 góc khớp (độ), độ mở kẹp 0..1] */
export function toModel(a, cal) {
  const q = MAP.map((m, j) => m.zero + m.sign * m.k * (a[j] - m.ref));
  const low = cal ? cal.min[5] : 70, high = cal ? cal.max[5] : 105;
  const f = Math.max(0, Math.min(1, (a[5] - low) / Math.max(1, high - low)));
  return [...q, cal && cal.done[5] === 2 ? f : 1 - f];
}
