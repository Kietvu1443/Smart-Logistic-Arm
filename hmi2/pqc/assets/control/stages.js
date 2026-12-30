/* Sáu công đoạn và cách đọc một lần chạy: đang ở đâu, xong tới đâu, hỏng ở đâu. Dùng chung cho Giám sát và trang kết quả. */
export const STAGES = [
  { name: 'Cân hàng', icon: 'scale', states: ['weigh'] },
  { name: 'Quét QR', icon: 'qr', states: ['belt1', 'qr', 'decide'] },
  { name: 'Băng chuyền', icon: 'conveyor', states: ['place', 'belt2'] },
  { name: 'Nhận diện hộp', icon: 'scan', states: ['look'] },
  { name: 'Gắp hộp', icon: 'arm', states: ['pick', 'check'] },
  { name: 'Thả vào bãi', icon: 'box', states: ['drop', 'home'] },
];
export const stageOf = state => STAGES.findIndex(s => s.states.includes(state));
/** Lần chạy đã xong dừng ở công đoạn nào. -1 nếu dòng cũ không ghi. */
export const stageOfRow = r => badWeight(r) ? 0 : stageOf(r.fail_at || r.at);
/** Bị trả vì khối lượng: lỗi nằm ở Cân hàng, dù chỉ biết sau khi quét QR có đơn để so. */
const badWeight = r => r.fail_at === 'decide';
/** Công đoạn n đã xong chưa, khi lần chạy đang ở công đoạn now. Chờ đặt lên băng (place) là việc của Băng chuyền nhưng chưa quét QR. */
export const passed = (n, now, r) => n === 1 && badWeight(r) || n < now && !(n === 1 && r.at === 'place');
export const failWord = r => !badWeight(r) ? 'Không đạt' : Math.abs(r.weight_g - r.expected_g) > r.tolerance_g ? 'Sai cân' : 'Không có Bãi';
/** Nhãn là đường dẫn thì chỉ lấy phần mã ở cuối. */
export const shortCode = code => String(code || '').split('/').pop();
