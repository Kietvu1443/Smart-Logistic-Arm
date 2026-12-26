/* Khu vực trái: camera QR, cân và hai cảm biến IR. Hình lấy từ camera_worker.py qua /api/frame.jpg. */
import { store, post, live, flowing } from './api.js';
import { make, text, show, button, label, rebuild, box, enter } from './dom.js';
import { shortCode } from './stages.js';

const PLACES = ['HN', 'HCM', 'DN'];
/** Vẽ hình camera lên canvas chừng nào wanted() còn đúng. Backend tự tắt camera khi 5 giây không ai xin hình.
    drawn(ctx): vẽ thêm lên mỗi hình; có drawn thì hình cuối được giữ lại, nơi gọi tự ẩn canvas. */
export function film(canvas, wanted, url = '/api/frame.jpg', drawn = null) {
  let on = false;
  return async () => {
    if (on || !wanted()) return;
    on = true;
    const img = new Image();
    while (wanted()) {
      const ok = await new Promise(done => { img.onload = () => done(true); img.onerror = () => done(false); img.src = url + '?' + Date.now(); });
      if (ok) { canvas.width = img.naturalWidth; canvas.height = img.naturalHeight; const ctx = canvas.getContext('2d'); ctx.drawImage(img, 0, 0); if (drawn) drawn(ctx); }
      if (!drawn) canvas.hidden = !ok;
      await new Promise(done => setTimeout(done, ok ? 30 : 200));
    }
    if (!drawn) canvas.hidden = true;
    on = false;
  };
}

const WIRES = 'VCC vào 3V3, GND vào GND, DT vào chân 15, SCK vào chân 16.';
export const SCALE = {
  offline: ['Chưa kết nối', 'Cân nối chung bo mạch với tay máy.'], starting: ['Đang đọc cân…', ''],
  timeout: ['Chưa kết nối cân', 'Bo mạch không thấy cân. Kiểm tra dây HX711: ' + WIRES], stuck: ['Cân chưa đọc được', 'Dây DT có thể bị chập. Kiểm tra dây HX711: ' + WIRES],
  saturated: ['Quá tải hoặc lỏng dây', 'Lấy đồ ra khỏi cân. Nếu vẫn báo, kiểm tra dây cảm biến.'], empty: ['Chưa đặt về 0', 'Lấy hết đồ ra khỏi cân rồi bấm Đặt về 0.'],
  zeroing: ['Đang đặt về 0…', 'Đừng chạm vào cân.'], moving: ['Chờ số đứng yên…', ''], negative: ['Số đang âm', 'Lấy hết đồ ra rồi đặt lại về 0.'], ready: ['Cân đang trống', ''], done: ['Đã cân xong', ''],
};
export function scaleStep() {
  const s = store.state && store.state.scale;
  if (!live()) return 'offline';
  if (!s) return 'starting';
  if (s.health !== 'ok') return s.health;
  if (s.zeroing) return 'zeroing';
  if (!s.zero) return 'empty';
  return !s.stable ? 'moving' : s.g <= -5 ? 'negative' : s.g < 5 ? 'ready' : 'done';
}
export async function zeroScale() {
  if (await box('Cân đã trống chưa?', 'Lấy hết đồ ra trước. Nếu còn đồ trên cân, các số sau sẽ sai.', [['Đã trống, đặt về 0', true], ['Hủy', null]])) return post('scale_zero');
}

export function mountCamera(parent) {
  let since = 0;
  const start = () => { since = Date.now(); return post('scan_start'); };
  const canvas = make('canvas', { width: 960, height: 540, hidden: true, role: 'img', 'aria-label': 'Hình trực tiếp từ camera quét QR' });
  const wait = make('span'), camChip = make('span', { class: 'kc-chip' }), seenChip = make('span', { class: 'kc-chip over' });
  const go = button('Mở camera', () => { const s = store.state.scan; return s.on && !s.preview && !store.state.order ? post('scan_stop') : start(); }, { ic: 'camera' });
  const typed = button('Nhập mã', async () => {
    const field = enter(make('input', { type: 'text', class: 'kc-in', maxLength: 200, autocomplete: 'off', placeholder: 'P001|HN hoặc PKG-0123456789AB', 'aria-label': 'Mã trên nhãn' }));
    if (await box('Nhập mã bằng tay', 'Gõ đúng mã in trên nhãn kiện hàng.', [['Tra mã', true], ['Hủy', null]], field)) post('order_lookup', { code: field.value });
  }, { ic: 'edit' });
  const order = make('div', { class: 'kc-order', hidden: true });
  const play = film(canvas, () => store.visible && !store.offline && !!store.state && store.state.scan.on && !store.state.scan.preview);

  async function login(code) {
    const name = enter(make('input', { type: 'text', class: 'kc-in', autocomplete: 'username' })), pass = enter(make('input', { type: 'password', class: 'kc-in', autocomplete: 'current-password' }));
    const body = make('div', { class: 'kc-fields' }, make('label', {}, make('span', { textContent: 'Tên đăng nhập' }), name), make('label', {}, make('span', { textContent: 'Mật khẩu' }), pass));
    if (await box('Đăng nhập cơ sở dữ liệu', 'Phiên đăng nhập mất khi đóng chương trình.', [['Đăng nhập', true], ['Hủy', null]], body))
      post('order_login', { code, username: name.value.trim().toLowerCase(), password: pass.value });
    pass.value = '';
  }

  const grams = make('b', { class: 'kc-grams' }), scaleText = make('span', { class: 'kc-mut' }), zero = button('Đặt về 0', zeroScale, { kind: 'small', ic: 'scale' }), eyes = [1, 2].map(() => make('span', { class: 'kc-chip', title: 'Đứt dây cảm biến cũng có thể báo là có vật' }));
  parent.append(
    make('div', { class: 'kc-card grow' }, make('div', { class: 'kc-head' }, make('h3', { textContent: 'Camera quét QR' }), camChip), make('div', { class: 'kc-view' }, wait, canvas, seenChip), order, make('div', { class: 'kc-row two' }, go, typed)),
    make('div', { class: 'kc-card' }, make('div', { class: 'kc-head' }, make('h3', { textContent: 'Cân' })), make('div', { class: 'kc-weigh' }, make('div', {}, grams, scaleText), zero), make('div', { class: 'kc-row' }, ...eyes)));

  return function render() {
    const s = store.state;
    if (!s) return;
    const { on, ready, error, seen, preview } = s.scan, mine = on && !preview, o = s.order;
    play();
    camChip.dataset.kind = error ? 'bad' : mine && ready ? 'ok' : mine ? 'run' : 'off';
    text(camChip, error ? 'Lỗi camera' : mine && ready ? 'Đang chạy' : mine ? 'Đang mở…' : preview ? 'Đang xem thử camera khác' : 'Đang tắt');
    text(wait, error || (mine ? (ready ? '' : 'Đang mở camera…') : 'Camera đang tắt'));
    show(seenChip, mine && ready);
    const slow = Date.now() - since > 8000;
    const [kind, words] = o ? ['ok', 'Đã nhận diện'] : seen === 'valid' || seen === 'foreign' ? ['run', 'Đã đọc, đang tra…'] : seen === 'dark' ? ['wait', 'Hình quá tối'] : seen === 'repeat' ? ['wait', 'Trùng mã vừa đọc'] : slow ? ['wait', 'Chưa nhận diện được, đưa nhãn gần hơn'] : ['run', 'Đang quét…'];
    seenChip.dataset.kind = kind; text(seenChip, words);
    label(go, mine ? (o ? 'Quét mã khác' : 'Tắt camera') : error ? 'Thử lại' : 'Mở camera');
    go.disabled = typed.disabled = store.offline || !!store.busy || flowing();
    show(order, !!o);
    if (o) {
      order.dataset.kind = o.kind;
      const info = s.flow.info || {}, area = info.code === o.code ? info.area : '';
      const rows = [...o.rows.filter(([k]) => k !== 'Nội dung'), ['Bãi', area || 'Chọn theo khối lượng khi chạy']]; // toàn bộ chữ trên nhãn chỉ nằm trong bảng chi tiết
      rebuild(order, [o, area, !!store.busy], () => {
        const extra = [];
        if (o.assign !== undefined) extra.push(make('div', { class: 'kc-assign' }, make('span', { class: 'kc-mut', textContent: o.assign ? 'Đổi nơi đến' : 'Gán nơi đến' }), ...PLACES.map(p => { const b = button(p, () => post('order_assign', { code: o.code, place: p }), { kind: 'small' }); b.disabled = !!store.busy || p === o.assign; return b; })));
        if (o.action === 'login') extra.push(button('Đăng nhập', () => login(o.code), { kind: 'small' }));
        if (o.action === 'retry') extra.push(button('Thử lại', () => post('order_lookup', { code: o.code }), { kind: 'small' }));
        return [make('div', { class: 'kc-order-top' }, make('b', { textContent: o.title }), button('', () => post('order_clear'), { ic: 'minus', kind: 'mini', title: 'Ẩn kết quả' })),
          rows.length ? make('dl', { class: 'kc-kv' }, ...rows.flatMap(([k, v]) => [make('dt', { textContent: k }), make('dd', { textContent: v })])) : make('span', { class: 'kc-code', textContent: shortCode(o.code) }),
          o.note ? make('p', { class: o.kind === 'warn' ? 'kc-warn' : 'kc-mut', textContent: o.note }) : '', ...extra];
      });
    }
    const step = scaleStep(), weighed = ['moving', 'negative', 'ready', 'done'].includes(step);
    text(grams, weighed ? `${Math.round(s.scale.g) || 0} g` : '—');
    grams.dataset.kind = step === 'done' || step === 'ready' ? 'ok' : 'wait';
    text(scaleText, SCALE[step][0] + (step === 'done' && !s.scale.cal ? ' · chưa hiệu chỉnh' : ''));
    scaleText.title = SCALE[step][1];
    zero.disabled = !live() || !!store.busy || flowing() || !(weighed || step === 'empty');
    const ir = live() && s.status.ir;
    eyes.forEach((el, n) => { el.dataset.kind = !ir ? 'off' : ir[n] ? 'run' : 'ok'; text(el, `IR ${n + 1}: ` + (!ir ? 'chưa có dữ liệu' : ir[n] ? 'có vật' : 'trống')); });
  };
}
