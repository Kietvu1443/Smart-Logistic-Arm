/* Trang Giám sát: vẽ đúng tình trạng của luồng tự động trên máy chủ (state.flow). Không tự đoán, không có số mẫu. */
import { store, post, live, allOn, moving } from './api.js';
import { make, text, show, button, rebuild, box } from './dom.js';
import { film, zeroScale } from './camera.js';
import { mountArmView } from './armview.js';
import { STAGES, stageOfRow, passed, failWord, shortCode } from './stages.js';
import { ICON } from '../ui/icons.js';
import { go } from '../ui/nav.js';

const q = id => document.getElementById(id);
export const NONE = 'Chưa có dữ liệu';
export const svg = (d, cls = 'ic') => `<svg class="${cls}" viewBox="0 0 24 24" aria-hidden="true">${d}</svg>`;
const MARK = { ok: '<path d="M5 12l5 5 10-11"/>', no: '<path d="M6 6l12 12M18 6L6 18"/>' };
const DOING = {
  weigh: ['Đang cân kiện', 'Đặt kiện lên cân và chờ số đứng yên.'],
  place: ['Chờ đặt kiện lên băng', 'Chuyển kiện từ cân sang băng, trước cảm biến IR 1.'],
  belt1: ['Băng đang đưa kiện tới camera QR', 'Băng tự dừng khi cảm biến IR 1 thấy kiện.'],
  qr: ['Đang quét mã QR', 'Camera đang đọc mã trên nhãn.'],
  decide: ['Đang so khối lượng với đơn', 'Lệch quá mức cho phép thì kiện được trả lại.'],
  belt2: ['Băng đang đưa kiện tới chỗ gắp', 'Băng tự dừng khi cảm biến IR 2 thấy kiện.'],
  look: ['Đang nhận diện hộp', 'Camera xem hình dạng và vị trí hộp để chọn cách gắp.'],
  pick: ['Tay máy đang gắp hộp', 'Không đưa tay vào vùng chuyển động.'],
  check: ['Đang kiểm tra đã gắp được chưa', 'Camera và cảm biến IR 2 xem chỗ gắp còn hộp không.'],
  drop: ['Tay máy đang thả hộp vào bãi', 'Không đưa tay vào vùng chuyển động.'],
  home: ['Tay máy đang về tư thế nghỉ', 'Sắp xong kiện này.'],
  return: ['Đang trả kiện lại', 'Chờ băng dừng hẳn.'],
};
const blank = v => v === null || v === undefined || v === '';
/** Ghi một giá trị, hoặc gạch ngang khi máy chủ chưa có. */
const put = (el, value) => { text(el, blank(value) ? '—' : value); el.classList.toggle('none', blank(value)); };

export const confirmSafe = async which => {
  if (await box(`Tay ${which} đang tắt và nằm ở chỗ an toàn?`, `Nhìn tận nơi: tay ${which} đã tắt hoặc đã ngắt nguồn servo, nằm yên, và không nằm trong tầm với của tay kia.`,
    [[`Đúng, tay ${which} an toàn`, true], ['Chưa', null]])) return post('safe', { which, sure: true });
};
const unlock = async () => {
  if (await box('Mở khóa chế độ thật?', 'Băng tải và tay máy thật sẽ chạy. Không có ai trong tầm với, tay để gần công tắc nguồn servo, và đã thử từng bài bằng tay. Kết nối lại bo mạch thì phải mở khóa lại.',
    [['Đã kiểm tra, mở khóa', true], ['Hủy', null]])) return post('flow_unlock', { sure: true });
};
export async function turnOn() {
  const jump = store.state.may_jump && !store.state.status.on;
  if (await box('Tay 1 gần giống tư thế nghỉ, và không có ai trong tầm với?', (jump ? 'Lần trước tay máy không được tắt ở tư thế nghỉ nên có thể giật khi bật. Hãy đỡ và đưa tay máy về gần tư thế nghỉ trước. ' : '')
    + 'Công tắc nguồn servo phải đang bật. Các khớp sẽ được bật lần lượt và về góc Home.', [['Đúng, bật tay 1', true], ['Chưa', null]])) post('power');
}
const goHome = async () => {
  if (await box('Đưa tay 1 về Home?', 'Tay máy sẽ di chuyển. Lấy kiện ra khỏi kẹp trước, vì kẹp có thể mở và làm rơi kiện. Không có ai trong tầm với.', [['Đã kiểm tra, về Home', true], ['Chưa', null]])) post('home');
};
const takeAway = () => post('flow_sim', { op: 'take' });
const old = path => () => { location.href = path; };
const simulated = () => !!store.state.flow.sim;
/** Nút giúp xử lý từng điều còn thiếu, theo đầu câu máy chủ gửi: [đầu câu, () => [chữ, việc, tắt]]. */
const HELP = [
  ['Tay 1 phải', () => allOn() ? ['Đưa tay 1 về Home', goHome, moving()] : ['Bật tay 1', turnOn]], ['Tay 2 đang bật', () => ['Mở trang Tay 2', old('/?arm=2')]], ['Chưa xác nhận tay 2', () => ['Xác nhận tay 2 an toàn', () => confirmSafe(2)]],
  ['Băng tải đang chạy', () => ['Dừng băng', () => post('belt', { op: 'STOP' })]], ['Cân chưa được', () => ['Đặt cân về 0', zeroScale]], ['IR ', () => simulated() ? ['Lấy kiện ảo ra', takeAway] : null],
  ...['Tay 1 chưa cài', 'Chưa có cặp', 'Bo mạch chưa nhận', 'Phần mềm'].map(start => [start, () => ['Mở giao diện kỹ thuật', old('/')]]),
];
const help = m => { const h = HELP.find(([start]) => m.startsWith(start)); return h ? h[1]() : null; };
const BOX = { ok: '#22c55e', wait: '#f5a524' };

export function mountMonitor() {
  // ---------- số liệu của kiện ----------
  const cell = (name, cls = '') => { const dt = make('dt', { textContent: name }), dd = make('dd'), sub = make('dd', { class: 'sub' }); q('mFacts').append(make('div', { class: cls }, dt, dd, sub)); return { dt, dd, sub }; };
  const weight = cell('Cân được'), wanted = cell('Đơn ghi'), gap = cell('Chênh lệch'), code1 = cell('Mã QR', 'wide'), shape = cell('Hình dạng', 'word'), area = cell('Thả vào Bãi', 'area');

  // ---------- hình camera: chỉ xin hình khi luồng đang tự mở camera đó, để trang này không bao giờ tự bật camera ----------
  const eye = make('canvas', { hidden: true, role: 'img', 'aria-label': 'Hình từ camera' }), waiting = make('p'), tag = make('span', { class: 'm-tag' });
  q('mView').append(waiting, eye, tag);
  let from = '', taken = '', source = ''; // lúc chụp hình cuối
  // Giữ hình cuối qua lần mở trang sau, riêng cho mô phỏng và chạy thật, để hình ảo không bao giờ hiện như hình thật.
  const keep = f => 'kilo-anh-cuoi-' + (f.simulated ? 'ao' : 'that');
  let live0 = false, kept = '';
  function lastPicture(f, direct) {
    if (live0 && !direct && from) try { localStorage.setItem(kept = source, JSON.stringify({ from, taken, src: eye.toDataURL('image/jpeg', .75) })); } catch { /* hết chỗ thì chỉ mất hình cuối */ }
    live0 = direct;
    if (from && source !== keep(f)) from = ''; // vừa đổi giữa mô phỏng và chạy thật
    if (direct || kept === keep(f)) return;
    kept = keep(f); from = '';
    let old = null; try { old = JSON.parse(localStorage.getItem(kept)); } catch { /* chưa có hình */ }
    if (!old) return;
    const img = new Image();
    img.onload = () => { if (from || kept !== keep(store.state.flow)) return; eye.width = img.naturalWidth; eye.height = img.naturalHeight; eye.getContext('2d').drawImage(img, 0, 0); ({ from, taken } = old); source = kept; renderCamera(store.state.flow); };
    img.src = old.src;
  }
  const stamp = () => { source = keep(store.state.flow); taken = new Date().toLocaleTimeString('vi-VN', { hour: '2-digit', minute: '2-digit' }); };
  // hình đang nằm trên canvas là của camera nào
  const flow = () => store.page === 'monitor' && !store.offline && store.state && store.state.flow && store.state.flow.running ? store.state.flow : null;
  const qrOn = () => !!flow() && flow().state === 'qr' && store.state.scan.on, yoloOn = () => !!flow() && ['look', 'pick', 'check'].includes(flow().state) && flow().eye_on;
  const playQr = film(eye, qrOn, '/api/frame.jpg', () => { from = 'qr'; stamp(); }), playYolo = film(eye, yoloOn, '/api/yolo.jpg?xem', ctx => { from = 'yolo'; stamp(); outline(ctx); });

  /** Khung YOLO và vùng gắp, đúng như máy chủ đã kết luận từ hình của camera. */
  function outline(ctx) {
    const f = store.state.flow, seen = f.view, { width: W, height: H } = ctx.canvas, size = Math.round(W / 34);
    ctx.lineWidth = W / 320; ctx.font = `600 ${size}px "Be Vietnam Pro", sans-serif`; ctx.textBaseline = 'middle';
    const words = (t, x, y, color) => { ctx.fillStyle = color; ctx.fillRect(x, y, ctx.measureText(t).width + size, size * 1.6); ctx.fillStyle = '#0b1220'; ctx.fillText(t, x + size / 2, y + size * .85); };
    ctx.setLineDash([W / 80, W / 110]);
    for (const z of f.config.zones) {
      ctx.strokeStyle = '#fff'; ctx.beginPath(); z.points.forEach(([x, y], n) => ctx[n ? 'lineTo' : 'moveTo'](x * W, y * H)); ctx.closePath(); ctx.stroke();
      words(z.name, z.points[0][0] * W, z.points[0][1] * H, '#fff');
    }
    ctx.setLineDash([]);
    if (seen) for (const [cx, cy, w, h, sure] of seen.boxes) {
      const kx = W / seen.size[0], ky = H / seen.size[1], x = (cx - w / 2) * kx, y = (cy - h / 2) * ky, color = seen.why ? BOX.wait : BOX.ok;
      ctx.strokeStyle = color; ctx.lineWidth = W / 200; ctx.strokeRect(x, y, w * kx, h * ky);
      // Độ tin của bộ dò giả là số đặt sẵn nên không hiện khi mô phỏng.
      words([seen.shape ? f.shapes[seen.shape] : 'hộp', f.simulated ? '' : `${Math.round(sure * 100)}%`].filter(Boolean).join(' '), x, y + h * ky - size * 1.6, color);
    }
  }
  function renderCamera(f) {
    const on = qrOn() ? 'qr' : yoloOn() ? 'yolo' : '', name = { qr: 'camera quét QR', yolo: 'camera nhận diện hộp' }, direct = !!on && on === from, seen = f && f.view;
    if (f && live()) lastPicture(f, direct);
    q('mView').dataset.empty = !from && !on ? 1 : '';
    show(eye, on ? direct : !!from); show(tag, !eye.hidden); tag.dataset.kind = direct ? 'live' : ''; text(tag, direct ? 'Trực tiếp' : 'Ảnh cuối');
    text(waiting, on ? `Đang mở ${name[on]}…` : 'Camera tự bật khi quét QR và khi nhận diện hộp.');
    text(q('mCap'), !from ? 'Camera' : (f && f.simulated ? 'Hình ảo, ' : 'Hình từ ') + name[from] + (direct ? '' : `, lúc ${taken}`) + (direct && on === 'yolo' && seen ? '. ' + (seen.why || `Hộp nằm ${seen.shares[seen.zone]}% trong ${seen.zone}.`) : ''));
  }
  const arm = mountArmView(q('mArm'));

  // ---------- sáu công đoạn ----------
  const cells = STAGES.map(s => {
    const el = make('li'), name = make('b', { textContent: s.name }), sub = make('small'), dot = make('span', { class: 'dot' });
    el.append(dot, make('span', {}, name, sub)); q('mSteps').append(el);
    return { el, name, sub, dot };
  });

  // ---------- kiện ảo: chỉ có khi chương trình mô phỏng mở máy chủ ----------
  function renderSim(f) {
    const on = !!f && f.sim && f.sim_boxes.length > 0; show(q('mSim'), on);
    if (!on) return;
    const free = live() && (!f.running || f.state === 'weigh') && !store.busy;
    rebuild(q('mSim'), [f.sim_boxes, free, !!store.busy], () => [make('h3', { textContent: 'Kiện ảo' }), make('p', { textContent: free ? 'Chọn một kiện để đặt lên cân ảo.' : 'Chọn kiện khác khi máy đang chờ cân.' }),
      ...f.sim_boxes.map(b => { const el = button(`${b.name}, ${b.grams} g`, () => post('flow_sim', { op: 'put', ...b }), { ic: 'box' }); el.disabled = !free; return el; }),
      (() => { const el = button('Lấy kiện ảo ra khỏi máy', takeAway, { kind: 'ghost' }); el.disabled = !live() || !!store.busy; return el; })()]);
  }

  // ---------- kết quả gần đây ----------
  function renderLast(f) {
    const rows = f ? f.results.slice(0, 5) : [];
    rebuild(q('mLast'), rows, () => rows.length ? rows.map(r => {
      const [kind, word, page] = r.result === 'ok' ? ['ok', 'Đạt', 'pass'] : r.result === 'returned' || r.fail_reason ? ['no', 'Không đạt', 'fail'] : ['hold', 'Chưa hoàn tất', 'fail'];
      return make('button', { type: 'button', onclick: () => go(page) }, make('span', { class: 'chip c-' + kind, textContent: word }), make('time', { textContent: r.time.slice(11, 16) }), make('b', { textContent: shortCode(r.code) || 'Chưa có mã' }),
        make('span', { textContent: blank(r.weight_g) ? 'chưa cân' : `${r.weight_g} g` }), make('span', { class: 'why2', textContent: r.result === 'ok' ? `Bãi ${r.area}` : r.fail_reason || r.reason }), r.mode === 'gia' ? make('span', { class: 'tag', textContent: 'Mô phỏng' }) : null);
    }) : [make('p', { textContent: 'Chưa có lần chạy nào.' })]);
  }

  // ---------- thẻ hành động: một nút lớn cho việc cần làm, các lựa chọn khác nhỏ hơn ----------
  const act = q('act'), title = make('h2'), words = make('p'), list = make('ul'), main = make('div'), more = make('div', { class: 'more' });
  const code = enter2(make('input', { type: 'text', class: 'kc-in', maxLength: 200, autocomplete: 'off', placeholder: 'Mã trên nhãn', 'aria-label': 'Mã trên nhãn' }), 'code');
  const grams = enter2(make('input', { type: 'number', class: 'kc-in', min: 1, max: 5000, placeholder: 'Khối lượng đúng (g)', 'aria-label': 'Khối lượng đúng, gam' }), 'weight');
  act.append(title, words, list, make('div', { class: 'fields' }, code, grams), main, more);
  function enter2(field, choice) { field.addEventListener('keydown', e => { if (e.key === 'Enter') { const p = store.state.flow.prompt; if (p) answer(p.id, choice); } }); return field; }
  const answer = (id, choice) => post('flow_answer', { id, choice, value: choice === 'code' ? code.value : choice === 'weight' ? Number(grams.value) : null });
  /** Người vận hành vừa chuyển kiện xong. Khi mô phỏng thì chính nút này chuyển kiện ảo. */
  const handOver = async (id, choice) => {
    const s = store.state, now = s.flow.prompt;
    if (!now || now.id !== id) return; // câu hỏi đã qua thì không đụng tới kiện ảo
    const onScale = s.scale && s.scale.g >= 5;
    if (simulated() && (choice === 'removed' || onScale) && !await post('flow_sim', { op: choice === 'removed' ? 'take' : 'move' })) return;
    return answer(id, choice);
  };
  let asked = 0;

  /** Vẽ thẻ. big: [chữ, việc, tắt], small: [[chữ, việc, tắt], ...] */
  function card(kind, head, body, big, small, missing = []) {
    act.dataset.kind = kind; text(title, head); text(words, body); show(words, !!body);
    const wait = !!store.busy || store.offline;
    rebuild(list, missing, () => missing.map(m => make('li', { textContent: m })));
    show(list, missing.length > 0);
    show(more, small.length > 0); show(main, !!big);
    rebuild(main, [big && [big[0], !!big[2]], big && big[3], wait], () => big ? [make('button', { type: 'button', class: 'go', textContent: big[0], onclick: big[1], disabled: wait || !!big[2] })] : []);
    rebuild(more, [small.map(b => [b[0], !!b[2]]), big && big[3], wait], () => small.map(([n, fn, off]) => { const b = button(n, fn, { kind: 'small ghost' }); b.disabled = !!off || (wait && fn !== damaged); return b; }));
  }
  const damaged = () => post('flow_damaged');

  function renderCard(s, f, row) {
    const prompt = f && f.running ? f.prompt : null, has = c => !!prompt && prompt.choices.includes(c);
    if (prompt && prompt.id !== asked) { asked = prompt.id; code.value = grams.value = ''; }
    show(code, has('code')); show(grams, has('weight')); show(code.parentElement, has('code') || has('weight'));
    if (store.offline) return card('bad', 'Mất liên lạc với chương trình trên máy tính', 'Số trên màn hình là số cũ. Mở lại run.bat.', null, []);
    if (!s) return card('', 'Đang mở…', '', null, []);
    if (s.flash.running) return card('', `Đang cài phần mềm bo mạch ${s.flash.pct}%`, 'Đừng rút cáp USB.', null, []);
    if (!live()) return card('', s.step ? 'Đang kết nối…' : 'Chưa kết nối với bo mạch', 'Cắm cáp USB của bo mạch rồi bấm Kết nối.', ['Kết nối', () => post('start'), !!s.step], []);
    if (f.running) {
      const hurt = f.may_damage ? [['Hộp hỏng', damaged]] : [], back = f.state === 'return';
      if (prompt) {
        const [first, ...rest] = prompt.choices, pick = c => () => c === 'placed' || c === 'removed' ? handOver(prompt.id, c) : answer(prompt.id, c);
        const head = back ? 'Kiện không đạt, cần lấy ra' : prompt.kind === 'error' ? 'Cần bạn xử lý' : DOING[f.state][0];
        return card(back || prompt.kind === 'error' ? 'bad' : 'ask', head, prompt.text, [f.choices[first], pick(first), false, prompt.id], [...rest.map(c => [f.choices[c], pick(c)]), ...(back ? [] : hurt)]);
      }
      const [head, body] = DOING[f.state] || [f.title, ''];
      return card(back ? 'bad' : 'run', head, back ? f.info.fail_reason : f.note || body, null, back ? [] : hurt);
    }
    // Còn thiếu gì thì nút lớn làm luôn việc đầu tiên giúp được.
    const blocked = f.missing.length > 0, fix = f.missing.map(help).find(Boolean), start = again => blocked && fix ? fix : [again ? 'Bắt đầu kiện tiếp theo' : 'Bắt đầu', () => post('flow_start', { step: f.step }), blocked];
    const extra = f.locked && f.allow_real ? [['Mở khóa chế độ thật', unlock]] : [];
    const missing = f.missing.map(m => m.startsWith('Chế độ thật') && !f.allow_real ? m + ' Đóng chương trình rồi mở bằng run_that.bat.' : m);
    if (row && f.state === 'stopped') return card(s.alone || row.fail_reason ? 'bad' : '', 'Lần chạy này chưa hoàn tất', `${row.reason} Kiểm tra kiện còn trên băng hoặc trong kẹp không, lấy ra rồi mới bấm Bắt đầu.`, start(), extra, missing);
    if (row && row.result === 'returned') return card('bad', 'Kiện không đạt, đã trả lại', row.reason, start(true), extra, missing);
    if (row && row.result === 'ok') return card('ok', `Hoàn tất: đã thả vào Bãi ${row.area}`, 'Đặt kiện tiếp theo lên cân rồi bấm nút bên dưới.', start(true), extra, missing);
    return card('', blocked ? 'Chưa bắt đầu được' : 'Sẵn sàng', blocked ? 'Xử lý các mục sau trước:' : 'Đặt kiện lên cân rồi bấm Bắt đầu.', start(), extra, missing);
  }

  return function render(kind, name) {
    const s = store.state, f = s && s.flow, here = store.page === 'monitor';
    arm(here, kind, name);
    if (!here) return;
    const row = f && !f.running && f.state ? f.results[0] : null, i = f ? (f.running ? f.info : row || {}) : {};
    renderCard(s, f, row); renderSim(f); renderLast(f);
    playQr(); playYolo(); renderCamera(f);

    // số liệu của kiện
    const scale = live() && s.scale && s.scale.health === 'ok' && s.scale.zero && s.scale.g !== null ? Math.max(0, Math.round(s.scale.g)) : null, waitScale = !!f && (f.running ? f.state === 'weigh' : !row);
    const tol = i.tolerance_g, known = !blank(i.weight_g) && !blank(i.expected_g), off = known ? Math.round((i.weight_g - i.expected_g) * 10) / 10 : null, g = waitScale ? scale : i.weight_g;
    text(weight.dt, waitScale ? 'Đang trên cân' : 'Cân được'); put(weight.dd, blank(g) ? null : `${g} g`);
    text(weight.sub, [waitScale || !scale ? '' : `Trên cân lúc này: ${scale} g`, live() && s.scale && s.scale.health === 'ok' && !s.scale.cal ? 'Cân chưa hiệu chỉnh' : ''].filter(Boolean).join('. '));
    put(wanted.dd, blank(i.expected_g) ? null : `${i.expected_g} g`); text(wanted.sub, blank(tol) ? '' : `Cho phép lệch ${tol} g`);
    const wrong = off !== null && !blank(tol) && Math.abs(off) > tol;
    put(gap.dd, off === null ? null : `${off > 0 ? '+' : ''}${off} g`); gap.dd.dataset.kind = off === null || blank(tol) ? '' : wrong ? 'no' : 'ok'; text(gap.sub, off === null || blank(tol) ? '' : wrong ? 'Vượt mức cho phép' : 'Trong mức cho phép');
    put(code1.dd, shortCode(i.code));
    put(shape.dd, blank(i.shape) ? null : f.shapes[i.shape]); text(shape.sub, blank(i.zone) ? '' : `${i.share}% nằm trong ${i.zone}`);
    put(area.dd, i.area); text(area.sub, blank(i.area) ? '' : 'Chọn theo khối lượng');

    // công đoạn
    const back = !!i.fail_reason || (row && row.result === 'returned'), ok = !!row && row.result === 'ok', spot = f ? { ...i, at: row ? row.at : f.state } : {}, now = !f || !f.state ? -1 : ok ? STAGES.length : stageOfRow(spot);
    cells.forEach(({ el, name: title, sub, dot }, n) => {
      const k = passed(n, now, spot) ? 'ok' : n !== now ? '' : back ? 'no' : row ? 'halt' : f.prompt ? 'ask' : 'now';
      if (el.dataset.kind !== k || !dot.firstChild) { el.dataset.kind = k; dot.innerHTML = k === 'ok' || k === 'no' ? svg(MARK[k]) : svg(ICON[STAGES[n].icon]); }
      if (k === 'now' || k === 'ask') el.setAttribute('aria-current', 'step'); else el.removeAttribute('aria-current');
      if (n === 5) text(title, i.area ? `Thả vào Bãi ${i.area}` : 'Thả vào bãi');
      text(sub, { ok: 'Xong', no: failWord(spot), halt: 'Dừng ở đây', ask: 'Chờ bạn', now: 'Đang làm', '': 'Chưa tới' }[k]);
    });
  };
}
