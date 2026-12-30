/* Chuyển trang và giao diện sáng / tối. */
const q = id => document.getElementById(id), root = document.documentElement;
const listeners = [];
export let page = 'monitor';
export const onPage = fn => listeners.push(fn);

function ind() {
  const on = document.querySelector('.tab.on'), i = q('tInd');
  if (on && on.offsetWidth) { i.style.width = on.offsetWidth + 'px'; i.style.transform = `translateX(${on.offsetLeft}px)`; }
}
export function go(name) {
  page = name;
  document.querySelectorAll('.tab').forEach(b => { b.classList.toggle('on', b.dataset.v === name); b.setAttribute('aria-selected', b.dataset.v === name); });
  document.querySelectorAll('.view').forEach(v => v.classList.toggle('on', v.id === 'v-' + name));
  const scroll = document.querySelector('.scroll');
  scroll.classList.toggle('ctl', name === 'control'); scroll.scrollTop = 0;
  ind();
  for (const fn of listeners) fn(name);
}
q('tabs').onclick = e => { const b = e.target.closest('.tab'); if (b) go(b.dataset.v); };
new ResizeObserver(ind).observe(q('tabs'));
document.fonts.ready.then(() => { ind(); requestAnimationFrame(() => q('tInd').classList.add('ready')); });

function theme(name) {
  root.dataset.theme = name;
  try { localStorage.setItem('pqc-theme', name); } catch { /* trình duyệt chặn lưu: chỉ mất lựa chọn khi tải lại */ }
  q('mTheme').content = name === 'dark' ? '#0b1220' : '#eceff2';
  q('bTheme').setAttribute('aria-pressed', name === 'dark');
}
theme(root.dataset.theme === 'dark' ? 'dark' : 'light');
q('bTheme').onclick = () => theme(root.dataset.theme === 'dark' ? 'light' : 'dark');
