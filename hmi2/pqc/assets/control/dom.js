/* Công cụ dựng giao diện dùng chung: tạo phần tử, biểu tượng, hộp hỏi, nút giữ. */
import { store, changed, post } from './api.js';

export const make = (tag, props = {}, ...children) => {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k === 'class') el.className = v; else if (k === 'data') Object.assign(el.dataset, v);
    else if (k in el && k !== 'list') el[k] = v; else el.setAttribute(k, v);
  }
  el.append(...children.filter(c => c !== null && c !== undefined));
  return el;
};
export const text = (el, value) => { value = String(value); if (el.textContent !== value) el.textContent = value; };
export const show = (el, on) => { if (el.hidden !== !on) el.hidden = !on; };
/** Chỉ dựng lại phần tử con khi key đổi, để không mất tiêu điểm và không nháy. */
export const rebuild = (el, key, build) => { key = JSON.stringify(key); if (el.dataset.key === key) return false; el.dataset.key = key; el.replaceChildren(...build()); return true; };

const PATHS = {
  plug: '<path d="M9 3v5M15 3v5M6 8h12v3a6 6 0 01-12 0zM12 17v4"/>', power: '<path d="M12 3v9"/><path d="M6.5 7a8 8 0 1011 0"/>',
  home: '<path d="M4 11l8-7 8 7M6 10v10h12V10"/>', stop: '<rect x="6" y="6" width="12" height="12" rx="2" fill="currentColor"/>',
  cut: '<path d="M13 3L5 14h6l-1 7 8-11h-6z" fill="currentColor"/>', play: '<path d="M7 4l13 8-13 8z" fill="currentColor"/>',
  plus: '<path d="M12 5v14M5 12h14"/>', minus: '<path d="M5 12h14"/>', up: '<path d="M6 15l6-6 6 6"/>', down: '<path d="M6 9l6 6 6-6"/>',
  edit: '<path d="M4 20l1-4L16 5l3 3L8 19z"/>', copy: '<rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15V5h10"/>',
  trash: '<path d="M5 7h14M10 7V4h4v3M7 7l1 13h8l1-13"/>', goto: '<path d="M4 12h15M13 6l6 6-6 6"/>', insert: '<path d="M4 6h16M4 18h16M12 9v6M9 12h6"/>',
  open: '<path d="M4 18V8l4-3h5l2 3h5v10z"/>', fit: '<path d="M4 9V4h5M15 4h5v5M20 15v5h-5M9 20H4v-5"/>',
  info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v6M12 7.5v.01"/>',
  camera: '<path d="M3 8h4l2-3h6l2 3h4v11H3z"/><circle cx="12" cy="13" r="3.5"/>', box: '<path d="M21 8l-9-5-9 5v8l9 5 9-5zM3 8l9 5 9-5M12 13v8"/>',
  wrench: '<path d="M14 7a4 4 0 015-4l-3 3 2 2 3-3a4 4 0 01-5 5l-8 8-3-3z"/>', scale: '<rect x="3" y="4" width="18" height="17" rx="2.5"/><path d="M8 11a4 4 0 018 0M12 11l2-2"/>',
};
export function icon(name) {
  const holder = document.createElement('span');
  holder.innerHTML = `<svg class="kc-ic" viewBox="0 0 24 24" aria-hidden="true">${PATHS[name]}</svg>`;
  return holder.firstChild;
}
/** kind: '' | primary | ghost | danger | warn */
export const button = (label, onclick, { kind = '', ic = '', title = '' } = {}) =>
  make('button', { type: 'button', class: 'kc-btn ' + kind, onclick, title, ...(!label && title ? { ariaLabel: title } : {}) }, ic ? icon(ic) : null, label || !ic ? make('span', { textContent: label }) : null);
export const label = (b, value) => text(b.querySelector('span'), value);

// ---------- hộp hỏi: chỉ phủ vùng dưới thanh an toàn, nên DỪNG và CẮT XUNG luôn bấm được ----------
let answer = null, layer = null, covered = [];
export function mountDialog(parent, behind) {
  layer = make('div', { class: 'kc-dialog', hidden: true });
  parent.append(layer); covered = behind;
  document.addEventListener('keydown', e => { if (e.key === 'Escape' && answer) answer(null); });
}
export const closeDialog = value => { if (answer) answer(value === undefined ? null : value); };
/** Nút dừng: gửi lệnh trước, rồi đóng hộp hỏi đang mở. Bấm nhầm hộp cũ sau khi dừng sẽ làm tay máy chạy lại. */
export const halt = action => () => { post(action); closeDialog(); };
/** buttons: [[chữ, giá trị], ...], nút đầu là nút chính. Trả về giá trị, hoặc null nếu đóng. */
export function box(title, message, buttons, body) {
  closeDialog();
  const from = document.activeElement;
  const made = buttons.map(([name, value], i) => button(name, () => answer && answer(value), { kind: i ? 'ghost' : 'primary' }));
  layer.replaceChildren(make('div', { class: 'kc-box', role: 'alertdialog', 'aria-modal': 'true', 'aria-label': title },
    make('h3', { textContent: title }), make('p', { textContent: message }), body || null, make('div', { class: 'kc-row end' }, ...made.slice().reverse())));
  layer.hidden = false;
  covered.forEach(el => { el.inert = true; });
  ((body && body.querySelector('input:not([type=checkbox])')) || made[0]).focus();
  return new Promise(resolve => {
    answer = value => { answer = null; layer.hidden = true; covered.forEach(el => { el.inert = false; }); if (from && from.isConnected) from.focus({ preventScroll: true }); resolve(value); };
  });
}
export const support = what => box('Hãy đỡ tay máy', `${what} Tay máy sẽ thả lỏng ngay khi bạn bấm.`, [['Đang đỡ, làm đi', true], ['Hủy', null]]);
export const enter = field => { field.addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); closeDialog(true); } }); return field; };

// ---------- giữ nút để nhích liên tục: mỗi lần nhích chờ tay máy tới nơi rồi mới nhích tiếp ----------
export function holdable(b, step) {
  let pressed = false;
  const release = () => { pressed = false; };
  b.addEventListener('pointerdown', async e => {
    if (e.button || store.holding || b.disabled) return;
    try { b.setPointerCapture(e.pointerId); } catch { /* con trỏ đã nhả */ }
    pressed = store.holding = true;
    while (pressed && await step());
    store.holding = false;
    changed();
  });
  for (const name of ['pointerup', 'pointercancel', 'lostpointercapture']) b.addEventListener(name, release);
  b.addEventListener('contextmenu', e => e.preventDefault());
  window.addEventListener('blur', release);
  document.addEventListener('visibilitychange', release);
  b.addEventListener('click', e => { if (e.detail === 0 && !store.holding) step(); }); // bàn phím: nhích một lần
  return b;
}
