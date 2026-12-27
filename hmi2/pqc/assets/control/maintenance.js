/* Nâng cao: cài đặt hay dùng của tay 1, băng tải, cân và camera QR. Thu gọn chỉ còn một thanh; mở ra thì nổi lên trên, không chiếm chỗ của robot 3D.
   Lăn chuột hoặc kéo trên thanh tiêu đề: đổi chiều cao. Lăn chuột trong nội dung: chỉ cuộn nội dung. */
import { NAMES, GRIP, store, post, live, flowing, changed } from './api.js';
import { make, text, show, button, label, rebuild, box, support } from './dom.js';
import { film, SCALE, scaleStep, zeroScale } from './camera.js';
import { mountTeach } from './teach.js';

const BAR = 48;
const num = props => make('input', { type: 'number', class: 'kc-in num', ...props });
const usb = id => id.toUpperCase().replace('&', ' ');
const mut = words => make('p', { class: 'kc-mut', textContent: words });

export async function disconnect() {
  if (!live() || !store.state.status.on || await support('Ngắt kết nối sẽ tắt tay máy.')) return post('disconnect');
}

function motionSection(el) {
  let held = false;
  const speed = make('input', { type: 'range', min: 25, max: 100, step: 5 }), pct = make('b'), pause = num({ min: 0, max: 3000, step: 100 });
  speed.oninput = pause.oninput = () => { held = true; changed(); };
  const save = button('Lưu', async () => { if (await post('prefs', { speed: Number(speed.value), pause: pause.value === '' ? null : Number(pause.value) })) { held = false; changed(); } }, { kind: 'primary' });
  const smooth = NAMES.map((name, j) => {
    const b = make('input', { type: 'checkbox' });
    b.onchange = async () => {
      const on = b.checked; b.dataset.held = 1;
      if (on || j === GRIP || await box(`Tắt chạy mượt của ${name}?`, 'Khớp sẽ giật thẳng tới góc mới với tốc độ tối đa, kể cả khi chạy bài. DỪNG không dừng kịp khớp này, chỉ CẮT XUNG mới thả nó. Đứng ngoài tầm với và nhích góc nhỏ trước.', [['Tắt chạy mượt', true], ['Hủy', null]])) await post('smooth', { joint: j, on });
      delete b.dataset.held; changed();
    };
    return b;
  });
  el.append(make('div', { class: 'kc-form' }, make('label', { class: 'wide' }, make('span', {}, 'Tốc độ ', pct), speed), make('label', {}, make('span', { textContent: 'Nghỉ giữa các bước (ms)' }), pause), save),
    make('h4', { textContent: 'Chạy mượt từng khớp' }), make('div', { class: 'kc-checks' }, ...smooth.map((b, j) => make('label', {}, b, NAMES[j]))),
    mut('Bật: khớp tăng và giảm tốc từ từ theo Tốc độ. Tắt: khớp chạy thẳng tới góc, không theo Tốc độ, và DỪNG không dừng kịp.'));
  return () => {
    const s = store.state;
    if (!held) { speed.value = s.speed; pause.value = s.pause; }
    speed.style.setProperty('--p', (speed.value - 25) / 75); text(pct, speed.value + '%');
    save.disabled = !held || !!store.busy || store.offline || flowing();
    smooth.forEach((b, j) => { if (!b.dataset.held) b.checked = !!s.smooth[j]; b.disabled = !!store.busy || store.offline || flowing() || (live() && !!s.status.busy); });
  };
}

function scaleSection(el) {
  const now = make('b', { class: 'kc-grams' }), state = make('p'), hint = mut(''), grams = num({ min: 1, max: 9999 });
  const zero = button('Đặt về 0', zeroScale, { ic: 'scale' }), cal = button('Hiệu chỉnh', () => post('scale_cal', { grams: grams.value === '' ? null : Number(grams.value) }), { kind: 'primary' });
  el.append(now, state, hint, make('div', { class: 'kc-row' }, zero), make('h4', { textContent: 'Hiệu chỉnh bằng vật chuẩn' }),
    mut('Đặt cân về 0, đặt lên một vật đã biết khối lượng (nên từ 500 g), chờ số đứng yên rồi nhập số gam. Kết quả lưu trên bo mạch.'),
    make('div', { class: 'kc-form' }, make('label', {}, make('span', { textContent: 'Khối lượng thật (g)' }), grams), cal));
  return () => {
    const w = live() && store.state.scale, step = scaleStep();
    text(now, w && w.g !== null ? `${w.g} g` : '—'); now.dataset.kind = w && w.stable ? 'ok' : 'wait';
    text(state, SCALE[step][0] + (w ? ` · hệ số ${w.factor} (${w.cal ? 'đã hiệu chỉnh' : 'mặc định, chưa hiệu chỉnh'})` : '')); text(hint, SCALE[step][1]);
    zero.disabled = !live() || !!store.busy || flowing() || !w || w.health !== 'ok'; cal.disabled = zero.disabled || !w.zero || !grams.value;
  };
}

function beltSection(el) {
  let held = false;
  const speed = make('input', { type: 'range', min: 0, max: 100, step: 5 }), pct = make('b'), go = button('', () => store.state.status.belt.run ? post('belt', { op: 'STOP' }) : post('belt', { op: 'START' }));
  const dir = make('div', { class: 'kc-seg', role: 'group', 'aria-label': 'Chiều băng tải' }, ...[['FWD', 'Tới'], ['REV', 'Lùi']].map(([d, n]) => make('button', { type: 'button', textContent: n, data: { d }, onclick: () => post('belt', { op: 'DIR:' + d }) })));
  speed.oninput = () => { held = true; changed(); };
  speed.onchange = async () => { await post('belt', { op: 'speed', value: Number(speed.value) }); held = false; changed(); };
  const cells = {}, cell = (k, name) => make('div', { class: 'kc-stat' }, make('small', { textContent: name }), cells[k] = make('b'));
  el.append(make('div', { class: 'kc-form' }, go, make('label', { class: 'wide' }, make('span', {}, 'Tốc độ đặt ', pct), speed), make('div', {}, make('span', { class: 'kc-mut', textContent: 'Chiều' }), dir)),
    make('div', { class: 'kc-stats' }, cell('rpm', 'Tốc độ đo được (encoder)'), cell('duty', 'Công suất motor'), cell('ir1', 'Cảm biến IR 1 (trước camera QR)'), cell('ir2', 'Cảm biến IR 2 (chỗ gắp)')),
    mut('Băng tải và tay máy không bao giờ chạy cùng lúc: một bên đang chạy thì bo mạch từ chối bên kia.'));
  return () => {
    const s = live() && store.state.status, b = s && s.belt, can = !!b && !store.busy && !flowing();
    label(go, b && b.run ? 'Dừng băng tải' : 'Chạy băng tải'); go.className = 'kc-btn ' + (b && b.run ? 'warn' : 'primary');
    go.disabled = !can; speed.disabled = !can && !held;
    if (b && !held) speed.value = b.spd;
    speed.style.setProperty('--p', speed.value / 100); text(pct, b || held ? speed.value + '%' : '');
    for (const d of dir.children) { d.setAttribute('aria-pressed', !!b && b.dir === d.dataset.d); d.disabled = !can || !!b.run; d.title = b && b.run ? 'Dừng băng tải trước khi đổi chiều' : ''; }
    text(cells.rpm, b ? `${b.rpm} vòng/phút` : '—'); text(cells.duty, b ? `${Math.round(b.duty / 2.55)}%` : '—'); for (const n of [0, 1]) text(cells['ir' + (n + 1)], s && s.ir ? (s.ir[n] ? 'Có vật' : 'Trống') : 'Chưa có dữ liệu');
  };
}

function cameraSection(el, isOpen) {
  const now = make('p'), pick = make('div', { class: 'kc-row' }), canvas = make('canvas', { width: 960, height: 540, hidden: true, role: 'img', 'aria-label': 'Hình xem thử' }), wait = make('span');
  const save = button('', () => post('camera_save', { camera: store.state.scan.preview }), { kind: 'primary' }), stop = button('Đóng hình', () => post('scan_stop'), { kind: 'ghost' });
  const view = make('div', { class: 'kc-preview' }, make('div', { class: 'kc-view' }, wait, canvas), make('div', { class: 'kc-row' }, save, stop));
  el.append(now, pick, view);
  const play = film(canvas, () => store.visible && isOpen() && !store.offline && store.state.scan.on && !!store.state.scan.preview);
  return () => {
    const { on, ready, error, preview, camera, cameras } = store.state.scan;
    text(now, `Camera quét QR đang chọn: ${camera ? usb(camera) : 'chưa chọn'}. Bấm Tìm camera, xem thử rồi chọn đúng cái. Xem thử sẽ tạm thay hình của khung quét QR.`);
    rebuild(pick, [cameras, camera, preview, on, !!store.busy, flowing()], () => [button(cameras.length ? 'Tìm lại' : 'Tìm camera', () => post('camera_list'), { ic: 'camera' }),
      ...cameras.map(id => { const b = button('Xem ' + usb(id) + (id === camera ? ' (đang dùng)' : ''), () => post('camera_preview', { camera: id })); b.disabled = !!store.busy || flowing() || (on && preview === id); return b; })]);
    show(view, !!preview && (on || !!error)); text(wait, error || (ready ? '' : 'Đang mở camera…'));
    label(save, `Dùng ${usb(preview || '')} để quét QR`); save.disabled = !ready || preview === camera || !!store.busy || flowing();
    play();
  };
}

function logSection(el) {
  const raw = make('code', { class: 'kc-raw' }), log = make('pre', { class: 'kc-log', tabIndex: 0, 'aria-label': 'Nhật ký' });
  el.append(make('h4', { textContent: 'Trạng thái thô từ bo mạch' }), raw, make('h4', { textContent: 'Nhật ký lệnh và lỗi' }), log);
  return () => {
    text(raw, live() ? JSON.stringify(store.state.status) : 'Chưa có');
    const lines = (store.state.log || []).join('\n');
    if (log.textContent === lines) return;
    const end = log.scrollHeight - log.scrollTop - log.clientHeight < 30;
    log.textContent = lines || 'Chưa có dòng nào.';
    if (end) log.scrollTop = log.scrollHeight;
  };
}

function moreSection(el) {
  const to = (href, words) => make('a', { class: 'kc-btn', href, textContent: words });
  el.append(mut('Giới hạn khớp, kênh servo, cài đặt lần đầu, phần mềm bo mạch, Xuất tay 2, Nhập tay 2 và cài đặt luồng tự động nằm ở giao diện kỹ thuật.'), make('div', { class: 'kc-links' }, to('/', 'Mở giao diện kỹ thuật (tay 1)'), to('/?arm=2', 'Mở giao diện kỹ thuật (tay 2)')));
  return () => {};
}

export function mountMaintenance(parent) {
  let height = 0, current = 'teach'; // 0 là thu gọn
  const drawer = make('section', { class: 'kc-drawer', 'aria-label': 'Nâng cao' });
  const top = () => parent.clientHeight - 8, isOpen = () => height > 0;
  function resize(h, snap) {
    height = h < 130 ? (snap === 'open' ? 200 : 0) : Math.min(h, top());
    drawer.style.height = (height || BAR) + 'px'; drawer.classList.toggle('open', height > 0);
    body.inert = !height; toggle.setAttribute('aria-expanded', !!height); toggle.title = height ? 'Thu gọn' : 'Mở phần Nâng cao';
    changed();
  }
  const half = () => Math.max(300, Math.round(top() * .55));
  const toggle = button('Nâng cao', () => resize(height ? 0 : half()), { ic: 'wrench', kind: 'plain' }), brief = make('span', { class: 'kc-mut brief' });
  const sizes = make('div', { class: 'kc-seg', role: 'group', 'aria-label': 'Cỡ bảng' }, ...[['Gọn', () => 0], ['Nửa', half], ['Lớn', top]].map(([n, f]) => make('button', { type: 'button', textContent: n, onclick: () => resize(f()) })));
  const bar = make('div', { class: 'kc-bar', title: 'Kéo hoặc lăn chuột ở đây để đổi chiều cao' }, toggle, brief, sizes);
  const nav = make('nav', { class: 'kc-nav', 'aria-label': 'Mục nâng cao' }), pane = make('div', { class: 'kc-pane', tabIndex: -1 }), body = make('div', { class: 'kc-drawer-body', inert: true }, nav, pane);
  drawer.append(bar, body); parent.append(drawer);

  bar.addEventListener('wheel', e => { e.preventDefault(); const h = height || BAR; resize(h - e.deltaY * .8, !height && e.deltaY < 0 ? 'open' : ''); }, { passive: false });
  bar.addEventListener('pointerdown', e => {
    if (e.button || e.target.closest('.kc-seg')) return;
    const y = e.clientY, h = height || BAR; let far = false;
    const move = ev => { if (!far && Math.abs(ev.clientY - y) < 6) return; far = true; drawer.classList.add('drag'); resize(h + y - ev.clientY); };
    const swallow = ev => { ev.stopPropagation(); ev.preventDefault(); }; // kéo xong thì không tính là bấm nút
    const up = () => {
      for (const [name, fn] of [['pointermove', move], ['pointerup', up], ['pointercancel', up]]) window.removeEventListener(name, fn);
      drawer.classList.remove('drag');
      if (far) { window.addEventListener('click', swallow, true); setTimeout(() => window.removeEventListener('click', swallow, true)); }
    };
    for (const [name, fn] of [['pointermove', move], ['pointerup', up], ['pointercancel', up]]) window.addEventListener(name, fn);
  });
  new ResizeObserver(() => { if (height > top()) resize(top()); }).observe(parent);

  const open = id => { current = id; if (!height) resize(half()); pane.scrollTop = 0; changed(); };
  const list = [['teach', 'Dạy bài (tay 1)', mountTeach], ['motion', 'Tốc độ', motionSection], ['belt', 'Băng tải', beltSection], ['scale', 'Cân', scaleSection],
    ['camera', 'Camera QR', cameraSection], ['log', 'Nhật ký', logSection], ['more', 'Cài đặt khác', moreSection]].map(([id, name, mount]) => {
    const el = make('div', { class: 'kc-section' }), tab = make('button', { type: 'button', textContent: name, onclick: () => open(id) });
    el.append(make('h3', { textContent: name }));
    nav.append(tab); pane.append(el);
    return { id, el, tab, render: mount(el, id === 'camera' ? () => isOpen() && current === 'camera' : open) };
  });

  return { el: drawer, open, render() {
    if (!store.state) return;
    store.want = isOpen() && current === 'log' ? 'log' : '';
    const b = live() && store.state.status.belt, todo = live() && store.state.cal ? store.state.cal.done.filter(d => !d).length : 0;
    text(brief, store.state.flash.running ? `Đang cài phần mềm ${store.state.flash.pct}%` : !live() ? 'Chưa kết nối' : todo ? `Còn ${todo} khớp chưa cài đặt` : b.run ? `Băng tải đang chạy ${b.rpm} vòng/phút` : `${store.state.fw.endsWith("-gia") ? "Bo mạch ảo" : "Bo mạch"} ${store.state.fw.replace("-gia", "")}`);
    [...sizes.children].forEach((s, i) => s.setAttribute('aria-pressed', i === (!height ? 0 : height >= top() - 4 ? 2 : 1)));
    for (const s of list) { const on = s.id === current; show(s.el, on); s.tab.setAttribute('aria-current', on ? 'true' : 'false'); if (on && isOpen()) s.render(); }
  } };
}
