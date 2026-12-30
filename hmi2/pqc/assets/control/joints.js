/* Điều khiển tay 1: J1–J5, kẹp, Home, tốc độ. */
import { NAMES, GRIP, store, post, live, canMove, moving } from './api.js';
import { make, text, show, button, label, holdable, box } from './dom.js';

export const steps = () => { const s = store.state, item = s && s.sequences.find(i => i.name === store.current); return item ? item.steps : []; };
/** Góc đích đã gửi của một khớp khi tay máy đang chạy, hoặc null nếu không biết. */
function target(j) {
  const t = store.target;
  if (!t || !(moving() || store.busy)) return null;
  if (t.a) return t.a[j];
  const step = steps()[(live() ? store.state.status.run[0] : 0) - 1];
  return store.current === t.name && step ? step[j] : null;
}
export const grip = cal => { const flip = cal.done[GRIP] === 2; return { open: cal[flip ? 'max' : 'min'][GRIP], close: cal[flip ? 'min' : 'max'][GRIP] }; };
const only = (j, angle) => ({ a: NAMES.map((_, i) => i === j ? angle : null) });

function slider(j, onDrag) {
  const input = make('input', { type: 'range', step: 1, 'aria-label': `Góc yêu cầu ${NAMES[j]}` }), tick = make('i', { class: 'kc-tick', hidden: true });
  const el = make('div', { class: 'kc-slide' }, input, tick);
  let held = false;
  input.oninput = () => { held = true; onDrag(Number(input.value)); };
  input.onchange = async () => { const angle = Number(input.value); await post('servo', { joint: j, angle }, only(j, angle)); held = false; onDrag(null); };
  return { el, held: () => held, render(angle, low, high, goal, enabled) {
    input.min = low; input.max = high;
    if (!enabled && !store.busy) held = false;
    if (!held) input.value = angle;
    input.disabled = !enabled && !held;
    input.style.setProperty('--p', (input.value - low) / Math.max(1, high - low));
    show(tick, goal !== null);
    if (goal !== null) tick.style.setProperty('--t', Math.max(0, Math.min(1, (goal - low) / Math.max(1, high - low))));
  } };
}

export function mountJoints(parent) {
  let by = 1;
  const pick = make('div', { class: 'kc-seg', role: 'group', 'aria-label': 'Bước nhích' }, ...[1, 5].map(n => make('button', { type: 'button', textContent: n + '°', onclick: () => { by = n; render(); }, data: { n } })));
  const nudge = (j, sign) => holdable(button('', null, { ic: sign > 0 ? 'plus' : 'minus', kind: 'round', title: `${NAMES[j]} ${sign > 0 ? 'tăng' : 'giảm'} góc` }), () => {
    const { a } = store.state.status, { min, max } = store.state.cal;
    return post('nudge', { joint: j, delta: sign * by }, only(j, Math.min(max[j], Math.max(min[j], a[j] + sign * by))));
  });
  const row = j => {
    let asked = null;
    const now = make('b', { class: 'kc-angle' }), chip = make('span', { class: 'kc-chip' }), note = make('span'), low = make('span'), high = make('span');
    const slide = slider(j, v => { asked = v; render(); }), less = nudge(j, -1), more = nudge(j, 1);
    const el = make('div', { class: 'kc-joint' },
      make('div', { class: 'kc-joint-top' }, make('span', { class: 'kc-badge', textContent: j === GRIP ? 'KẸP' : 'J' + (j + 1) }), make('b', { textContent: j === GRIP ? 'Tay kẹp' : NAMES[j] }), chip, now, less, more),
      slide.el, make('div', { class: 'kc-limits' }, low, note, high));
    return { el, render() {
      const ok = live() && store.state.cal, s = ok && store.state.status, cal = ok && store.state.cal, can = canMove(), goal = ok ? target(j) : null;
      text(now, ok ? s.a[j] + '°' : '—');
      const light = ok ? s.j[j] : 0, kind = !ok || !light ? 'off' : light === 2 ? 'run' : 'ok';
      chip.dataset.kind = kind;
      text(chip, !ok ? '—' : { off: 'Tắt', run: 'Đang quay', ok: store.state.smooth[j] ? 'Giữ' : 'Giữ · thẳng' }[kind]);
      chip.title = ok && !store.state.smooth[j] ? 'Khớp này chạy thẳng tới góc, DỪNG không dừng kịp' : '';
      el.classList.toggle('dim', kind === 'off');
      slide.render(ok ? s.a[j] : 0, ok ? cal.min[j] : 0, ok ? cal.max[j] : 1, goal, can);
      text(low, ok ? cal.min[j] + '°' : ''); text(high, ok ? cal.max[j] + '°' : '');
      text(note, asked !== null ? `Yêu cầu ${asked}°` : goal !== null ? `Đích đã gửi ${goal}°` : '');
      less.disabled = !can || (ok && s.a[j] <= cal.min[j]); more.disabled = !can || (ok && s.a[j] >= cal.max[j]);
    } };
  };
  const rows = NAMES.map((_, j) => row(j));
  const gripTo = open => () => post('gripper', { open }, only(GRIP, grip(store.state.cal)[open ? 'open' : 'close']));
  const opens = button('Mở kẹp', gripTo(true)), closes = button('Đóng kẹp', gripTo(false));
  rows[GRIP].el.append(make('div', { class: 'kc-row two' }, opens, closes));

  const homeGo = button('Về Home', async () => {
    const { a } = store.state.status, home = store.state.cal.home.slice();
    if (a[GRIP] !== home[GRIP] && !await box('Kẹp sẽ đổi góc', 'Về Home thì kẹp cũng quay về góc Home và có thể mở ra. Nếu kẹp đang giữ kiện, đỡ hoặc lấy kiện ra trước, kẻo rơi.', [['Đã kiểm tra, về Home', true], ['Hủy', null]])) return;
    post('home', {}, { a: home });
  }, { ic: 'home' });
  let speedHeld = false;
  const speed = make('input', { type: 'range', min: 25, max: 100, step: 5, 'aria-label': 'Tốc độ chuyển động' }), speedText = make('b');
  speed.oninput = () => { speedHeld = true; render(); };
  speed.onchange = async () => { await post('prefs', { speed: Number(speed.value), pause: store.state.pause }); speedHeld = false; render(); };

  parent.append(
    make('div', { class: 'kc-group' }, make('div', { class: 'kc-head' }, make('h3', { textContent: 'Toàn tay máy' }), homeGo),
      make('div', { class: 'kc-speed' }, make('span', { textContent: 'Tốc độ' }), speed, speedText)),
    make('div', { class: 'kc-group' }, make('div', { class: 'kc-head' }, make('h3', { textContent: 'Các khớp' }), make('span', { class: 'kc-mut', textContent: 'Mỗi lần nhích' }), pick), ...rows.slice(0, GRIP).map(r => r.el)),
    make('div', { class: 'kc-group' }, rows[GRIP].el),
    make('p', { class: 'kc-mut small', textContent: 'Số góc là góc lệnh bo mạch đang phát, chỉ là ước lượng. Tay máy không có cảm biến đo góc thật.' }));

  function render() {
    rows.forEach(r => r.render());
    const ok = live() && store.state.cal;
    for (const b of pick.children) b.setAttribute('aria-pressed', Number(b.dataset.n) === by);
    if (ok) { const g = grip(store.state.cal); label(opens, `Mở kẹp ${g.open}°`); label(closes, `Đóng kẹp ${g.close}°`); }
    opens.disabled = closes.disabled = homeGo.disabled = !canMove();
    if (store.state && !speedHeld) speed.value = store.state.speed;
    speed.disabled = store.offline || !store.state || (!!store.busy && !speedHeld);
    speed.style.setProperty('--p', (speed.value - 25) / 75);
    text(speedText, speed.value + '%');
  }
  return render;
}
