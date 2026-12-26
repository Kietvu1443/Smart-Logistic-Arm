/* Khung nhìn robot 3D dùng chung cho Giám sát và Điều khiển: mô hình, tình trạng, sáu góc. Góc lấy từ status.a của bo mạch, không có góc nào tự đặt. */
import { NAMES, GRIP, store, live, allOn } from './api.js';
import { make, text, button } from './dom.js';
import { createArm3d } from './arm3d.js';
import { CALIBRATED } from './arm-config.js';

const ABOUT = 'Hình vẽ theo góc lệnh bo mạch báo. Tay máy không có cảm biến góc nên hình không chứng minh tay đã tới nơi. Kiện trong hình chỉ để minh họa, suy từ cảm biến IR và góc kẹp, không chứng minh đã gắp được.'
  + (CALIBRATED ? '' : ' Góc gốc, tỉ lệ, kích thước tay và vị trí băng, Bãi A đang là số tạm, chờ đo trên tay thật.');

export function mountArmView(stage) {
  const arm = createArm3d(stage), badge = make('span', { class: 'kc-chip' }), sure = make('p', { class: 'kc-sure' }), state = make('p', { class: 'kc-sure' }), about = make('p', { class: 'kc-about', textContent: ABOUT, hidden: true }), strip = make('div', { class: 'kc-strip', 'aria-label': 'Góc lệnh hiện tại' });
  const cells = NAMES.map((n, j) => { const v = make('b'), el = make('div', { title: n }, make('small', { textContent: j === GRIP ? 'Kẹp' : 'J' + (j + 1) }), v); strip.append(el); return { el, v }; });
  const info = button('', () => { about.hidden = !about.hidden; info.setAttribute('aria-expanded', !about.hidden); }, { ic: 'info', kind: 'round', title: 'Hình này là gì?' });
  info.setAttribute('aria-expanded', false); text(sure, CALIBRATED ? '' : 'Hình minh họa, chưa khớp tay thật'); sure.hidden = CALIBRATED;
  const zoom = make('div', { class: 'kc-zoom' }, button('', () => arm && arm.zoom(.85), { ic: 'plus', kind: 'round', title: 'Phóng to' }), button('', () => arm && arm.zoom(1.17), { ic: 'minus', kind: 'round', title: 'Thu nhỏ' }), button('', () => arm && arm.home(), { ic: 'fit', kind: 'round', title: 'Về góc nhìn ban đầu' }), info);
  stage.append(make('div', { class: 'kc-over' }, badge, sure, state, about), zoom, strip);
  if (arm) new MutationObserver(() => arm.theme()).observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
  else stage.append(make('p', { class: 'kc-empty', textContent: 'Trình duyệt này không vẽ được 3D (WebGL). Các nút điều khiển vẫn dùng được.' }));
  let connected = false, drawn = false;
  /** here: khung này đang hiện trên màn hình. */
  return function render(here, kind, name) {
    const s = store.state, ok = live(), st = ok && s.status, known = ok && allOn();
    // Mất kết nối thì model đứng yên ở góc cuối (chuyển xám). Lần đầu hoặc vừa kết nối lại thì đặt thẳng.
    if (arm) { arm.run(here); if (ok) arm.sync(st, s.flow, !drawn, !connected); connected = ok; drawn = here && ok; }
    if (!here) return;
    stage.classList.toggle('unknown', !known);
    badge.dataset.kind = kind; text(badge, name);
    const lost = !ok ? 'Chưa kết nối: không rõ vị trí thật' : known ? '' : (st.on ? `Chưa bật đủ ${NAMES.length} khớp` : 'Servo tắt') + ': không rõ vị trí thật';
    text(state, lost); state.hidden = !lost;
    cells.forEach(({ el, v }, j) => { text(v, ok ? st.a[j] + '°' : '—'); el.dataset.kind = ok ? ['off', 'ok', 'run'][st.j[j]] : 'off'; });
  };
}
