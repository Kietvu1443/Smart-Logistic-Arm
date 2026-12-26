/* Nâng cao, Dạy bài cho tay 1: bài chuyển động và các bước. */
import { NAMES, GRIP, store, post, live, allOn, canMove, moving, flowing, changed } from './api.js';
import { make, text, show, button, label, rebuild, box, enter } from './dom.js';
import { steps } from './joints.js';

const MAX = 30;
const last = () => { const s = store.state.sequences; return s.length ? s[s.length - 1].name : ''; };
/** Lưu góc lệnh hiện tại thành bước mới ở cuối bài đang chọn. Chưa có bài thì tạo bài. */
export async function saveStep() {
  if (!store.current) { if (!await post('seq_new')) return; store.current = last(); }
  return post('step_save', { name: store.current });
}
export const canSaveStep = () => live() && allOn() && !store.busy && !moving() && !store.state.setup && !store.state.flash.running && !flowing() && steps().length < MAX;

async function editStep(index, angles) {
  const name = store.current, cal = store.state.cal, { min, max } = cal;
  const fields = NAMES.map((n, j) => enter(make('input', { type: 'number', class: 'kc-in', min: min[j], max: max[j], step: 1, value: angles[j], 'aria-label': `Góc ${n}` })));
  const body = make('div', {}, make('div', { class: 'kc-angles' }, ...fields.map((f, j) => make('label', {}, make('span', { textContent: `${NAMES[j]} (${min[j]}–${max[j]}°)` }), f))),
    button('Lấy góc lệnh hiện tại', () => fields.forEach((f, j) => { f.value = store.state.status.a[j]; }), { kind: 'ghost' }));
  body.lastChild.disabled = !allOn();
  let hint = 'Sửa số ở đây không làm tay máy chạy.';
  while (await box(`Sửa bước ${index + 1}`, hint, [['Lưu', true], ['Hủy', null]], body)) {
    const bad = fields.findIndex(f => !f.checkValidity() || f.value === '');
    if (bad < 0) return post('step_set', { name, index, angles: fields.map(f => Number(f.value)) });
    hint = `Góc ${NAMES[bad]} phải là số nguyên từ ${min[bad]} đến ${max[bad]}.`;
  }
}

export function mountTeach(parent) {
  const pick = make('select', { class: 'kc-in', 'aria-label': 'Chọn bài', onchange: () => { store.current = pick.value; changed(); } });
  const file = make('input', { type: 'file', accept: '.json', hidden: true, onchange: async () => {
    const f = file.files[0];
    if (!f) return;
    let data = null;
    try { data = JSON.parse((await f.text()).replace(/^\uFEFF/, '')); } catch { /* máy chủ sẽ báo sai định dạng */ }
    file.value = '';
    const list = data && Array.isArray(data.steps) && data.steps.length <= MAX ? data.steps : null;
    if (await post('seq_import', { name: f.name.replace(/\.json$/i, ''), steps: list })) { store.current = last(); changed(); }
  } });
  const add = button('Bài mới', async () => { if (await post('seq_new')) { store.current = last(); changed(); } }, { ic: 'plus' });
  const load = button('Nạp', () => file.click(), { ic: 'open', title: 'Nạp bài từ file .json' });
  const rename = button('Đổi tên', async () => {
    const old = store.current, field = enter(make('input', { type: 'text', class: 'kc-in', maxLength: 30, value: old, 'aria-label': 'Tên bài' }));
    if (!await box('Đổi tên bài', 'Đặt tên dễ nhớ, tối đa 30 ký tự.', [['Lưu tên', true], ['Hủy', null]], field)) return;
    const name = field.value.trim();
    if (await post('seq_rename', { name: old, new: name })) { store.current = name; changed(); }
  }, { ic: 'edit' });
  const drop = button('Xóa', async () => { const name = store.current; if (await box(`Xóa ${name}?`, 'Không khôi phục lại được.', [['Xóa bài', true], ['Hủy', null]])) post('seq_delete', { name }); }, { ic: 'trash' });
  const run = button('Chạy cả bài', () => moving() ? post('stop') : post('seq_run', { name: store.current }, { name: store.current }), { kind: 'primary', ic: 'play' });
  let pauseHeld = false;
  const pause = make('input', { type: 'number', class: 'kc-in num', min: 0, max: 3000, step: 100, 'aria-label': 'Nghỉ giữa các bước (ms)' });
  pause.oninput = () => { pauseHeld = true; };
  pause.onchange = async () => { await post('prefs', { speed: store.state.speed, pause: pause.value === '' ? null : Number(pause.value) }); pauseHeld = false; changed(); };
  const count = make('span', { class: 'kc-mut' }), list = make('ol', { class: 'kc-steps' }), none = make('p', { class: 'kc-empty', textContent: 'Đưa tay máy tới vị trí đầu tiên bằng các thanh trượt, rồi bấm Lưu bước này.' });
  const keep = button('Lưu bước này', saveStep, { kind: 'primary', ic: 'plus', title: 'Lưu góc lệnh hiện tại thành bước mới ở cuối bài' });
  parent.append(
    make('div', { class: 'kc-group' }, make('div', { class: 'kc-row' }, keep), pick, make('div', { class: 'kc-row four' }, add, load, rename, drop), file,
      make('div', { class: 'kc-run' }, run, make('label', { class: 'kc-mut' }, 'Nghỉ', pause, 'ms'))),
    make('div', { class: 'kc-group' }, make('div', { class: 'kc-head' }, make('h3', { textContent: 'Các bước' }), count), none, list));

  return function render() {
    const s = store.state;
    if (!s) return;
    const names = s.sequences.map(i => i.name);
    if (!names.includes(store.current)) store.current = names.length ? names[names.length - 1] : '';
    rebuild(pick, names, () => names.map(n => make('option', { value: n, textContent: n })));
    pick.value = store.current;
    const items = steps(), busy = moving(), cal = s.cal, free = !store.offline && !store.busy && !busy && !!cal && !flowing();
    const status = live() && s.status, mine = busy && (store.target ? store.target.name === store.current : status.run[1] > 1 && status.run[1] === items.length);
    const now = mine ? status.run[0] : 0;
    pick.disabled = busy; add.disabled = load.disabled = !free; rename.disabled = drop.disabled = !free || !store.current;
    const bad = items.map(step => cal ? step.map((a, j) => a < cal.min[j] || a > cal.max[j] ? j : -1).filter(j => j >= 0) : []), broken = bad.some(b => b.length);
    label(run, busy ? (now ? `Dừng (bước ${now}/${items.length})` : 'Dừng') : 'Chạy cả bài');
    run.className = 'kc-btn ' + (busy ? 'warn' : 'primary');
    run.disabled = busy ? false : !canMove() || !items.length || broken;
    run.title = broken ? 'Có bước vượt giới hạn khớp. Sửa bước đó trước.' : '';
    if (!pauseHeld) pause.value = s.pause;
    pause.disabled = !free;
    text(count, `${items.length}/${MAX}`); show(none, !items.length);
    keep.disabled = !canSaveStep();
    const can = canMove(), save = canSaveStep(), name = store.current;
    rebuild(list, [name, items, now, free, can, save, bad], () => items.map((step, i) => {
      const act = (ic, title, on, enabled) => { const b = button('', on, { ic, kind: 'mini', title: `${title} ${i + 1}` }); b.disabled = !enabled; return b; };
      const go = button('Đi tới', () => post('step_go', { name, index: i }, { a: step.slice() }), { ic: 'goto', kind: 'small', title: `Tay máy sẽ chạy tới bước ${i + 1}` });
      go.disabled = !can || bad[i].length > 0;
      return make('li', { class: (i + 1 === now ? 'now ' : '') + (bad[i].length ? 'bad' : '') },
        make('span', { class: 'kc-num', textContent: i + 1 }),
        make('div', { class: 'kc-vals' }, ...step.map((a, j) => make('span', { class: bad[i].includes(j) ? 'bad' : '', title: NAMES[j] }, make('small', { textContent: j === GRIP ? 'Kẹp' : 'J' + (j + 1) }), a + '°'))),
        bad[i].length ? make('p', { class: 'kc-warn', textContent: `Vượt giới hạn: ${bad[i].map(j => `${NAMES[j]} ${step[j]}° (${cal.min[j]}–${cal.max[j]}°)`).join(', ')}` }) : null,
        make('div', { class: 'kc-tools' }, go, act('edit', 'Sửa bước', () => editStep(i, step), free), act('up', 'Đưa lên trước bước', () => post('step_move', { name, index: i, to: i - 1 }), free && i > 0),
          act('down', 'Đưa xuống sau bước', () => post('step_move', { name, index: i, to: i + 1 }), free && i < items.length - 1), act('insert', 'Chèn vị trí hiện tại sau bước', () => post('step_save', { name, after: i }), save),
          act('copy', 'Nhân đôi bước', () => post('step_copy', { name, index: i }), free && items.length < MAX), act('trash', 'Xóa bước', () => post('step_delete', { name, index: i }), free)));
    }));
    const li = now && list.children[now - 1];
    if (li && list.dataset.now !== String(now)) li.scrollIntoView({ block: 'nearest' });
    list.dataset.now = now;
  };
}
