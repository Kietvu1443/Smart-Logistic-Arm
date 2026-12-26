/* Nói chuyện với máy chủ hmi2 (tay 1, băng tải, cân, luồng tự động; tay 2 chỉ xem). Mọi trạng thái trên màn hình đều từ đây, giao diện không tự đoán. */
export const NAMES = ['Đế', 'Vai', 'Khuỷu', 'Cổ tay', 'Xoay', 'Kẹp'], GRIP = 5; // tay 1
export const NAMES2 = ['Đế', 'Vai', 'Khuỷu', 'Kẹp']; // tay 2
export const store = {
  state: null,      // bản chụp mới nhất của tay 1 và phần dùng chung
  two: null,        // bản chụp của tay 2, chỉ hỏi khi đang xem
  arm: 1,           // tay đang xem ở trang Điều khiển
  page: 'monitor',
  offline: false,   // không liên lạc được với máy chủ
  busy: '',         // tên lệnh thường đang chờ trả lời
  holding: false,   // đang giữ nút nhích
  visible: false,   // trang Điều khiển đang hiện
  want: '',         // 'log' khi đang mở nhật ký
  danger: '',       // lệnh dừng không gửi được
  target: null,     // góc đích đã gửi: {a: [6 góc hoặc null]} hoặc {name} của bài đang chạy
};
const watchers = [];
export const watch = fn => watchers.push(fn);
/** Vẽ lại. Lỗi vẽ không được làm kẹt việc gửi lệnh, nhất là lệnh dừng. */
export const changed = () => { for (const fn of watchers) try { fn(); } catch (error) { console.error(error); } };

const URGENT = ['stop', 'off', 'clear', 'flow_damaged'];

function accept(next) {
  // Phiên bản lùi lại sau khi mất liên lạc nghĩa là máy chủ vừa mở lại, nên phải nhận.
  if (!store.offline && store.state && next.version < store.state.version) return;
  store.offline = false;
  store.state = { ...next, log: next.log || (store.state && store.state.log) || [] };
  const s = next.status;
  if (store.danger && !(s && (s.busy || s.belt.run))) store.danger = ''; // đã liên lạc lại và không có gì đang chạy
  if (store.target && !store.busy && !(s && s.busy)) store.target = null;
}

async function ask(url, options, ms) {
  const stop = new AbortController(), timer = setTimeout(() => stop.abort(), ms);
  try {
    const res = await fetch(url, { cache: 'no-store', ...options, signal: stop.signal });
    if (!res.ok) throw Error(res.status);
    return await res.json();
  } finally { clearTimeout(timer); }
}

/** Gửi một lệnh. Lệnh thường chạy từng cái một; lệnh dừng gửi ngay, không chờ. Trả về true nếu thành công. */
export async function post(action, body = {}, target = null) {
  const urgent = URGENT.includes(action);
  if (store.busy && !urgent) return false;
  if (!urgent) { store.busy = action; if (target) store.target = target; }
  changed();
  let ok = false;
  try {
    const data = await ask('/api/' + action, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }, urgent ? 6000 : 75000);
    ok = data.ok;
    if (ok && (action === 'stop' || action === 'off')) store.danger = '';
    if (!urgent) store.busy = '';
    accept(data.state);
    if (!ok && target) store.target = null;
  } catch {
    store.offline = true;
    if (action === 'stop' || action === 'off') store.danger = 'Chưa gửi được lệnh dừng. Ngắt công tắc nguồn servo ngay.';
  }
  if (!urgent) store.busy = '';
  changed();
  return ok;
}

export async function poll() {
  try {
    accept(await ask('/api/state' + (store.want === 'log' ? '?log=1' : '?scale=1'), {}, 4000));
    if (store.visible && store.arm === 2 && store.state.two) store.two = await ask('/api/state?arm=2', {}, 4000);
  } catch { store.offline = true; }
  changed();
  setTimeout(poll, 250); // máy chủ biết còn trang đang mở nhờ /nhip.js, không dựa vào vòng này
}

// ---------- các câu hỏi hay dùng về trạng thái ----------
export const live = () => !store.offline && !!(store.state && store.state.fw && store.state.status);
export const allOn = () => live() && store.state.status.j.every(Boolean);
export const setUp = () => live() && !!store.state.cal && store.state.cal.done.every(Boolean);
export const flowing = () => !!(store.state && store.state.flow && store.state.flow.running);
export const moving = () => live() && !!store.state.status.busy;
/** Được phép ra lệnh chuyển động mới. Khi đang giữ nút nhích thì vẫn tính là được. */
export const canMove = () => allOn() && setUp() && !store.state.setup && !store.state.parking && !store.state.flash.running && !flowing() && !store.state.status.belt.run && !store.state.other_busy
  && (store.holding || (!store.busy && !store.state.status.busy));
/** Được phép đổi cài đặt (không cần bật tay máy). */
export const canEdit = () => live() && !store.busy && !store.state.status.busy && !store.state.flash.running && !flowing();
