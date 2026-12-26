/* Trang Hàng đạt và Hàng không đạt: đọc các lần chạy thật máy chủ đã lưu (GET /api/results). */
import { store } from './api.js';
import { make, text, button } from './dom.js';
import { ICON } from '../ui/icons.js';
import { NONE, svg } from './monitor.js';
import { STAGES, stageOfRow, passed, failWord, shortCode } from './stages.js';

const q = id => document.getElementById(id);
const norm = t => String(t || '').toLowerCase().normalize('NFD').replace(/[\u0300-\u036f]/g, '').replace(/đ/g, 'd');
const when = r => new Date(r.time.replace(' ', 'T'));
const day = r => when(r).toLocaleString('vi-VN', { hour: '2-digit', minute: '2-digit', day: '2-digit', month: '2-digit', year: 'numeric' });
const or = (v, unit = '') => v === null || v === undefined || v === '' ? NONE : v + unit;
const within = (r, range) => range === 'all' || (range === 'today' ? when(r).toDateString() === new Date().toDateString() : when(r) >= Date.now() - Number(range) * 864e5);
const LOOK = { pass: ['ok', 'c-ok', 'Đạt'], fail: ['no', 'c-no', 'Không đạt'], stopped: ['wait', 'c-hold', 'Chưa hoàn tất'] };
const why = r => r.fail_reason || r.reason;
const tag = r => r.mode === 'gia' ? make('span', { class: 'tag', textContent: 'Mô phỏng' }) : '';
const drawn = (d, cls) => { const el = make('span', { class: cls }); el.innerHTML = svg(d); return el; };

export function mountResults() {
  let rows = [], count = null, broken = false, group = 'fail', was = false, opener = null;
  const range = { pass: 'all', fail: 'all' };

  async function load() {
    try {
      const res = await fetch('/api/results', { cache: 'no-store' });
      if (!res.ok) throw Error(res.status);
      ({ rows, count } = await res.json()); broken = false;
    } catch { broken = true; }
    draw();
  }

  function item(r) {
    const [kind, chip, words] = LOOK[r.group], n = stageOfRow(r), title = make('b', {}, shortCode(r.code) || 'Chưa có mã', tag(r)), open = () => detail(r);
    if (r.group === 'pass') return make('button', { type: 'button', class: 'item pi', onclick: open }, drawn(ICON.box, 'ico ok'), make('span', { class: 'main' }, title, make('small', { textContent: r.area ? `Bãi ${r.area}` : NONE })),
      make('span', { class: 'cell w' }, make('small', { textContent: 'Cân được' }), make('b', { textContent: or(r.weight_g, ' g') })), make('span', { class: 'cell t' }, make('small', { textContent: 'Lúc' }), make('b', { textContent: day(r) })),
      make('span', { class: 'meta', textContent: `${or(r.weight_g, ' g')} · ${day(r)}` }), make('span', { class: 'chip ' + chip, textContent: words }));
    return make('button', { type: 'button', class: `item fi ${r.group}`, onclick: open }, drawn(n < 0 ? ICON.box : ICON[STAGES[n].icon], 'ico ' + kind),
      make('span', { class: 'main' }, title, make('small', { textContent: `${or(r.weight_g, ' g')} · ${day(r)}` }), make('em', { class: 'cause', textContent: or(why(r)) })),
      make('span', { class: 'foot' }, make('span', { class: 'chip ' + chip, textContent: words }), make('span', { class: 'stagetag', textContent: n < 0 ? 'Công đoạn: ' + NONE.toLowerCase() : `${STAGES[n].name}: ${r.group === 'fail' ? failWord(r) : 'Dừng ở đây'}` })));
  }

  function draw() {
    const stat = (view, key, n) => text(document.querySelector(`#v-${view} [data-ov=${key}]`), n);
    text(q('nPass'), count ? count.pass : '–'); text(q('nFail'), count ? count.fail : '–');
    for (const view of ['pass', 'fail']) {
      const want = view === 'pass' ? 'pass' : group, find = norm(q('q-' + view).value.trim()), all = rows.filter(r => r.group === want);
      const shown = all.filter(r => (!find || norm(r.code).includes(find)) && within(r, range[view]));
      for (const b of q('v-' + view).querySelectorAll('.seg button')) b.setAttribute('aria-pressed', b.dataset.r === range[view]);
      const total = count ? count[want] : 0, lines = shown.map(item);
      if (!lines.length) lines.push(make('div', { class: 'empty', textContent: broken ? 'Không đọc được kết quả từ máy chủ.' : all.length ? 'Không có kiện nào khớp bộ lọc.' : NONE }));
      else if (total > all.length) lines.push(make('div', { class: 'empty', textContent: `Chỉ hiện các lần chạy gần nhất. Toàn bộ nằm trong file ket_qua.jsonl.` }));
      q('l-' + view).replaceChildren(...lines);
      if (view === 'pass') { stat(view, 'total', count ? count.pass : '–'); stat(view, 'today', count ? all.filter(r => within(r, 'today')).length : '–'); stat(view, 'shown', count ? shown.length : '–'); }
    }
    stat('fail', 'fail', count ? count.fail : '–'); stat('fail', 'stopped', count ? count.stopped : '–');
    for (const b of document.querySelectorAll('.ovt')) b.setAttribute('aria-pressed', b.dataset.p === group);
  }

  function close() {
    q('modal').classList.remove('on'); q('modal').setAttribute('aria-hidden', 'true');
    if (opener && opener.isConnected) opener.focus({ preventScroll: true });
  }
  function detail(r) {
    const [kind, , words] = LOOK[r.group], n = stageOfRow(r), shapes = store.state && store.state.flow ? store.state.flow.shapes : {};
    const facts = [['Lúc', day(r)], ['Mã kiện', shortCode(r.code) || NONE], ['Toàn bộ chữ trên nhãn', or(r.code)], ['Cân được', or(r.weight_g, ' g')], ['Đơn ghi', or(r.expected_g, ' g')], ['Cho phép lệch', or(r.tolerance_g, ' g')], ['Bãi', or(r.area)], ['Vị trí trên băng', or(r.zone)],
      ['Hình dạng', r.shape ? shapes[r.shape] || r.shape : NONE], ['Chế độ', r.mode === 'gia' ? 'Mô phỏng' : 'Chạy thật']];
    const steps = STAGES.map((s, i) => {
      const state = r.group === 'pass' || passed(i, n, r) ? 'ok' : i !== n ? 'skip' : r.group === 'fail' ? 'no' : 'wait';
      const dot = drawn(state === 'no' ? '<path d="M6 6l12 12M18 6L6 18"/>' : state === 'ok' ? '<path d="M5 12l5 5 10-11"/>' : '', 'nd');
      return make('li', { class: state }, dot, make('b', { textContent: s.name }), make('span', { class: 't', textContent: { ok: 'Xong', no: failWord(r), wait: 'Dừng ở đây', skip: n < 0 ? NONE : 'Chưa làm' }[state] }));
    });
    const x = make('button', { type: 'button', class: 'dx', 'aria-label': 'Đóng', textContent: '×', onclick: close });
    opener = document.activeElement;
    q('sheet').replaceChildren(x, make('div', { class: 'big ' + kind }, make('div', {}, make('b', { textContent: words }), make('span', { textContent: r.group === 'pass' && r.area ? `Đã thả vào Bãi ${r.area}` : r.group === 'fail' ? 'Kiện bị trả lại' : r.group === 'stopped' ? 'Lần chạy bị dừng, không tính là hàng lỗi' : NONE }))),
      ...(why(r) ? [make('div', { class: 'why' }, make('b', { textContent: 'Lý do: ' }), why(r), r.fail_reason && r.result === 'stopped' ? make('span', { class: 'sub', textContent: `Lúc trả hàng: ${r.reason}` }) : '')] : []),
      make('dl', { class: 'kv' }, ...facts.flatMap(([k, v]) => [make('dt', { textContent: k }), make('dd', { textContent: v })])), make('div', { class: 'dh', textContent: 'Các công đoạn' }), make('ol', { class: 'tl' }, ...steps), make('div', { class: 'acts' }, button('Đóng', close)));
    q('modal').classList.add('on'); q('modal').setAttribute('aria-hidden', 'false'); x.focus({ preventScroll: true });
  }

  for (const view of ['pass', 'fail']) {
    q('q-' + view).oninput = draw;
    q('v-' + view).querySelector('.seg').onclick = e => { const b = e.target.closest('button'); if (b) { range[view] = b.dataset.r; draw(); } };
  }
  document.querySelector('.ov4').onclick = e => { const b = e.target.closest('.ovt'); if (b) { group = b.dataset.p; draw(); } };
  q('modal').onclick = e => { if (e.target === q('modal')) close(); };
  document.addEventListener('keydown', e => { if (e.key === 'Escape') close(); });
  draw(); load();

  /** Đọc lại khi một lần chạy vừa xong. */
  return { load, render() {
    const f = store.state && store.state.flow, on = !!f && f.running;
    if (was && !on && !store.offline) load();
    if (!store.offline) was = on;
  } };
}
