/* Trang Giám sát: vẽ đúng tình trạng của luồng tự động trên máy chủ (state.flow). Không tự đoán, không có số mẫu. */
import { store, post, live } from './api.js';
import { make, text, show, button, rebuild, box, enter } from './dom.js';
import { film, zeroScale } from './camera.js';
import { ICON, createScenes } from '../ui/scenes.js';
import { go } from '../ui/nav.js';

const q = id => document.getElementById(id);
export const NONE = 'Chưa có dữ liệu';
export const STAGES = [
  { name: 'Cân hàng', icon: 'scale', scene: 'weigh', states: ['weigh', 'place'] },
  { name: 'Quét QR', icon: 'qr', scene: 'qr', states: ['belt1', 'qr', 'decide'] },
  { name: 'Băng chuyền', icon: 'conveyor', scene: 'conveyor', states: ['belt2'] },
  { name: 'Nhận diện hộp', icon: 'scan', scene: 'detect', states: ['look'] },
  { name: 'Gắp hộp', icon: 'arm', scene: 'grip', states: ['pick', 'check'] },
  { name: 'Thả vào bãi', icon: 'box', scene: 'drop', states: ['drop', 'home'] },
];
export const stageOf = state => STAGES.findIndex(s => s.states.includes(state));
/** Lần chạy đã xong dừng ở công đoạn nào. -1 nếu dòng cũ không ghi. */
export const stageOfRow = r => stageOf(r.fail_at || r.at);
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
/** Ghi một giá trị, hoặc "Chưa có dữ liệu" khi máy chủ chưa có. */
const put = (el, value) => { text(el, blank(value) ? NONE : value); el.classList.toggle('none', blank(value)); };

export const confirmSafe = async which => {
  if (await box(`Tay ${which} đang tắt và nằm ở chỗ an toàn?`, `Nhìn tận nơi: tay ${which} đã tắt hoặc đã ngắt nguồn servo, nằm yên, và không nằm trong tầm với của tay kia.`,
    [[`Đúng, tay ${which} an toàn`, true], ['Chưa', null]])) return post('safe', { which, sure: true });
};
const unlock = async () => {
  if (await box('Mở khóa chế độ thật?', 'Băng tải và tay máy thật sẽ chạy. Không có ai trong tầm với, tay để gần công tắc nguồn servo, và đã thử từng bài bằng tay. Kết nối lại bo mạch thì phải mở khóa lại.',
    [['Đã kiểm tra, mở khóa', true], ['Hủy', null]])) return post('flow_unlock', { sure: true });
};
const old = path => () => { location.href = path; };
/** Nút giúp xử lý từng điều còn thiếu, theo đầu câu máy chủ gửi. */
const HELP = [
  ['Tay 1 phải', 'Mở Điều khiển', () => go('control')], ['Tay 2 đang bật', 'Mở trang Tay 2', old('/?arm=2')], ['Chưa xác nhận tay 2', 'Xác nhận', () => confirmSafe(2)],
  ['Băng tải đang chạy', 'Dừng băng', () => post('belt', { op: 'STOP' })], ['Cân chưa được', 'Đặt cân về 0', zeroScale],
  ['Tay 1 chưa cài', 'Mở giao diện kỹ thuật', old('/')], ['Chưa có cặp', 'Mở giao diện kỹ thuật', old('/')], ['Bo mạch chưa nhận', 'Mở giao diện kỹ thuật', old('/')], ['Phần mềm', 'Mở giao diện kỹ thuật', old('/')],
];

export function mountMonitor() {
  // ---------- hai bảng số ----------
  const cell = (parent, name, cls = '') => { const dt = make('dt', { textContent: name }), dd = make('dd'), sub = make('span', { class: 'sub' }); parent.append(make('div', { class: 'sp ' + cls }, dt, dd, sub)); return { dt, dd, sub }; };
  const weight = cell(q('specL'), 'Cân được', 'lg'), wanted = cell(q('specL'), 'Khối lượng ghi trong đơn'), gap = cell(q('specL'), 'Chênh lệch');
  const area = cell(q('specR'), 'Bãi', 'area'), zone = cell(q('specR'), 'Vị trí trên băng'), shape = cell(q('specR'), 'Hình dạng');

  // ---------- hình ở giữa ----------
  const data = { grams: null, area: '', ok: true }, stage = q('stage'), scenes = createScenes(stage, data);
  const eye = make('canvas', { class: 'eye', hidden: true, role: 'img', 'aria-label': 'Hình trực tiếp từ camera' }), caption = make('span', { class: 'cap2' });
  stage.append(eye, caption);
  const flow = () => store.page === 'monitor' && !store.offline && store.state && store.state.flow && store.state.flow.running ? store.state.flow : null;
  // Chỉ xin hình khi luồng đang tự mở camera đó, để trang này không bao giờ tự bật camera.
  const qrOn = () => !!flow() && flow().state === 'qr' && store.state.scan.on, yoloOn = () => !!flow() && ['look', 'check'].includes(flow().state) && flow().eye_on;
  const label = () => text(caption, !eye.hidden ? (qrOn() ? 'Hình trực tiếp: camera QR' : 'Hình trực tiếp: camera nhận diện hộp') : scenes ? 'Hình minh họa' : 'Trình duyệt này không vẽ được hình 3D');
  new MutationObserver(label).observe(eye, { attributeFilter: ['hidden'] });  // chú thích đổi cùng lúc với hình
  const playQr = film(eye, qrOn), playYolo = film(eye, yoloOn, '/api/yolo.jpg');

  // ---------- sáu công đoạn ----------
  const cells = STAGES.map(s => {
    const el = make('div', { class: 'st' }), name = make('span', { textContent: s.name }), mark = make('i', { class: 'bd', 'aria-hidden': 'true' }), dot = make('div', { class: 'dot' });
    dot.innerHTML = svg(ICON[s.icon]); el.append(dot, name, mark); q('strip').append(el);
    return { el, name, mark };
  });

  // ---------- thẻ hành động: một nút lớn cho việc cần làm, các lựa chọn khác nhỏ hơn ----------
  const act = q('act'), title = make('h2'), words = make('p'), list = make('ul'), main = make('div'), more = make('div', { class: 'more' });
  const code = enter2(make('input', { type: 'text', class: 'kc-in', maxLength: 200, autocomplete: 'off', placeholder: 'Mã trên nhãn', 'aria-label': 'Mã trên nhãn' }), 'code');
  const grams = enter2(make('input', { type: 'number', class: 'kc-in', min: 1, max: 5000, placeholder: 'Khối lượng đúng (g)', 'aria-label': 'Khối lượng đúng, gam' }), 'weight');
  act.append(title, words, list, make('div', { class: 'fields' }, code, grams), main, more);
  function enter2(field, choice) { field.addEventListener('keydown', e => { if (e.key === 'Enter') { const p = store.state.flow.prompt; if (p) answer(p.id, choice); } }); return field; }
  const answer = (id, choice) => post('flow_answer', { id, choice, value: choice === 'code' ? code.value : choice === 'weight' ? Number(grams.value) : null });
  let asked = 0;

  /** Vẽ thẻ. big: [chữ, việc, tắt], small: [[chữ, việc, tắt], ...] */
  function card(kind, head, body, big, small, missing = []) {
    act.dataset.kind = kind; text(title, head); text(words, body); show(words, !!body);
    const wait = !!store.busy || store.offline;
    rebuild(list, missing, () => missing.map(m => { const h = HELP.find(([start]) => m.startsWith(start)); return make('li', {}, make('span', { textContent: m }), h ? button(h[1], h[2], { kind: 'small' }) : null); }));
    show(list, missing.length > 0);
    rebuild(main, [big && [big[0], !!big[2]], big && big[3], wait], () => big ? [make('button', { type: 'button', class: 'go', textContent: big[0], onclick: big[1], disabled: wait || !!big[2] })] : []);
    rebuild(more, [small.map(b => [b[0], !!b[2]]), big && big[3], wait], () => small.map(([n, fn, off]) => { const b = button(n, fn, { kind: 'small ghost' }); b.disabled = !!off || (wait && fn !== damaged); return b; }));
    show(main, !!big); show(more, small.length > 0);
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
      const hurt = ['Hộp hỏng', damaged, !f.may_damage], back = f.state === 'return';
      if (prompt) {
        const [first, ...rest] = prompt.choices, pick = c => () => answer(prompt.id, c);
        const head = back ? 'Kiện không đạt, cần lấy ra' : prompt.kind === 'error' ? 'Cần bạn xử lý' : DOING[f.state][0];
        return card(back || prompt.kind === 'error' ? 'bad' : 'ask', head, prompt.text, [f.choices[first], pick(first), false, prompt.id], [...rest.map(c => [f.choices[c], pick(c)]), ...(back ? [] : [hurt])]);
      }
      const [head, body] = DOING[f.state] || [f.title, ''];
      return card(back ? 'bad' : 'run', head, back ? f.info.fail_reason : f.note || body, null, back ? [] : [hurt]);
    }
    const blocked = f.missing.length > 0, start = again => [again ? 'Bắt đầu kiện tiếp theo' : 'Bắt đầu', () => post('flow_start', { step: f.step }), blocked];
    const extra = f.locked && f.allow_real ? [['Mở khóa chế độ thật', unlock]] : [];
    const missing = f.missing.map(m => m.startsWith('Chế độ thật') && !f.allow_real ? m + ' Đóng chương trình rồi mở bằng run_that.bat.' : m);
    if (row && f.state === 'stopped') return card(s.alone || row.fail_reason ? 'bad' : '', 'Lần chạy này chưa hoàn tất', `${row.reason} Kiểm tra kiện còn trên băng hoặc trong kẹp không, lấy ra rồi mới bấm Bắt đầu.`, start(), extra, missing);
    if (row && row.result === 'returned') return card('bad', 'Kiện không đạt, đã trả lại', row.reason, start(true), extra, missing);
    if (row && row.result === 'ok') return card('ok', `Hoàn tất: đã thả vào Bãi ${row.area}`, 'Đặt kiện tiếp theo lên cân rồi bấm nút bên dưới.', start(true), extra, missing);
    return card('', blocked ? 'Chưa bắt đầu được' : 'Sẵn sàng', blocked ? 'Xử lý các mục sau trước:' : 'Đặt kiện lên cân rồi bấm Bắt đầu.', start(), extra, missing);
  }

  return function render() {
    const s = store.state, f = s && s.flow;
    if (store.page !== 'monitor') return;
    const row = f && !f.running && f.state ? f.results[0] : null, i = f ? (f.running ? f.info : row || {}) : {};
    renderCard(s, f, row);
    playQr(); playYolo();

    // số liệu của kiện
    const scale = live() && s.scale && s.scale.health === 'ok' && s.scale.zero ? s.scale.g : null, fresh = !!f && !f.running && !row;
    const g = fresh ? (scale === null ? null : Math.round(scale)) : i.weight_g, tol = i.tolerance_g, known = !blank(i.weight_g) && !blank(i.expected_g), off = known ? Math.round((i.weight_g - i.expected_g) * 10) / 10 : null;
    text(weight.dt, fresh ? 'Đang trên cân' : 'Cân được'); put(weight.dd, blank(g) ? null : `${g} g`);
    text(weight.sub, s && live() && s.scale && s.scale.health === 'ok' && !s.scale.cal ? 'Cân chưa hiệu chỉnh' : '');
    put(wanted.dd, blank(i.expected_g) ? null : `${i.expected_g} g`); text(wanted.sub, blank(tol) ? '' : `Cho phép lệch ${tol} g`);
    put(gap.dd, off === null ? null : `${off > 0 ? '+' : ''}${off} g`);
    const wrong = off !== null && !blank(tol) && Math.abs(off) > tol;
    gap.dd.classList.toggle('tone-no', wrong); gap.dd.classList.toggle('tone-ok', off !== null && !blank(tol) && !wrong); text(gap.sub, off === null || blank(tol) ? '' : wrong ? 'Vượt mức cho phép' : 'Trong mức cho phép');
    put(q('pCode'), i.code); put(area.dd, i.area);
    put(zone.dd, blank(i.zone) ? null : i.zone); text(zone.sub, blank(i.share) ? '' : `${i.share}% hộp nằm trong vùng này`);
    put(shape.dd, blank(i.shape) ? null : f.shapes[i.shape]);

    // công đoạn
    const back = !!i.fail_reason || (row && row.result === 'returned'), ok = !!row && row.result === 'ok', now = !f || !f.state ? -1 : ok ? STAGES.length : f.running && f.state !== 'return' ? stageOf(f.state) : stageOfRow({ ...i, at: row ? row.at : f.state });
    const halted = !!row && row.result === 'stopped' && !back;
    cells.forEach(({ el, name, mark }, n) => {
      const k = n < now ? 'ok' : n === now && back ? 'no' : '';
      el.className = 'st' + (n < now ? ' done' : n === now ? ' cur' : '') + (k === 'no' ? ' bad' : '');
      if (mark.dataset.s !== k) { mark.dataset.s = k; mark.innerHTML = k ? svg(MARK[k], '') : ''; }
      if (n === 5) text(name, i.area ? `Thả vào bãi ${i.area}` : 'Thả vào bãi A/B/C');
      el.title = STAGES[n].name + (k === 'ok' ? ': xong' : k === 'no' ? ': không đạt' : n === now ? (halted ? ': dừng ở đây' : ': đang làm') : '');
    });
    const chip = q('pChip'), [kind, word] = !f || !f.state ? ['wait', 'Chưa chạy'] : back ? ['no', 'Không đạt'] : f.running ? ['run', 'Đang xử lý'] : ok ? ['ok', 'Đạt'] : ['hold', 'Chưa hoàn tất'];
    chip.className = 'chip c-' + kind; text(chip, word);

    // hình minh họa
    Object.assign(data, { grams: scale === null || (f && f.running && f.state === 'weigh') ? scale : fresh ? scale : blank(i.weight_g) ? scale : i.weight_g, area: i.area || '', ok: !back });
    const key = back || ok ? 'output' : f && f.running && f.state === 'belt1' ? 'conveyor' : now >= 0 && now < 6 ? STAGES[now].scene : 'weigh';
    if (scenes) scenes.show(key);
    label();
  };
}
