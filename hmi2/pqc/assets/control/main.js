/* Ghép các trang: thanh an toàn dùng chung, Giám sát, kết quả, Điều khiển và vòng vẽ lại. */
import { NAMES, store, watch, post, poll, live, allOn, setUp, moving, flowing } from './api.js';
import { make, text, show, button, label, box, mountDialog, halt } from './dom.js';
import { mountArmView } from './armview.js';
import { mountJoints } from './joints.js';
import { mountCamera } from './camera.js';
import { mountMaintenance, disconnect } from './maintenance.js';
import { mountArm2 } from './arm2.js';
import { mountMonitor, confirmSafe, turnOn } from './monitor.js';
import { mountResults } from './results.js';
import { onPage } from '../ui/nav.js';

new Worker('/nhip.js'); // báo còn trang đang mở, kể cả khi trang bị ẩn hoặc đang hiện hộp thoại
const root = document.getElementById('kc'), body = document.getElementById('body');
mountDialog(body, [body.querySelector('.scroll')]);

// ---------- thanh an toàn: có ở mọi trang, nằm ngoài vùng hộp hỏi phủ lên ----------
const mode = make('span', { class: 'mode' }), dot = make('i', { class: 'kc-dot' }), title = make('b'), sub = make('small');
const stop = button('DỪNG', halt('stop'), { kind: 'warn kc-big', ic: 'stop', title: 'Dừng băng tải và cả hai tay tại chỗ. Servo vẫn giữ.' });
const cut = button('CẮT XUNG', halt('off'), { kind: 'danger kc-big', ic: 'cut', title: 'Cắt xung mọi servo và dừng băng tải. Tay máy thả lỏng và sẽ rơi.' });
const alertText = make('span'), alertFix = button('Đóng', () => fixError(), { kind: 'small' }), alert = make('div', { class: 'kc-alert', role: 'alert', hidden: true }, alertText, alertFix);
document.getElementById('safe').append(make('div', { class: 'safe-row' }, mode, make('div', { class: 'kc-status', role: 'status' }, dot, make('div', {}, title, sub)), make('div', { class: 'kc-safe' }, stop, cut)), alert);
const FIX = { start: 'Kết nối lại', flash: 'Mở giao diện kỹ thuật', off: 'Cắt lại', safe: 'Tay 2 đã tắt và an toàn' };
function fixError() {
  const s = store.state;
  if (!s.error) return post('clear', { alone: true });
  if (s.fix === 'flash') { location.href = '/'; return; }
  return s.fix === 'safe' ? confirmSafe(2) : post({ start: 'start', off: 'off' }[s.fix] || 'clear');
}

// ---------- trang Điều khiển ----------
const link = button('Ngắt kết nối', disconnect, { kind: 'ghost', ic: 'plug' });
/** Về nghỉ đưa cả kẹp về góc Home: kẹp đang khác góc đó thì có thể đang giữ kiện. */
const parkArm = async () => {
  const { status, cal } = store.state;
  if (status.a.at(-1) !== cal.home.at(-1) && !await box('Kẹp sẽ đổi góc', 'Tay máy về nghỉ thì kẹp cũng quay về góc Home và có thể mở ra. Nếu kẹp đang giữ kiện, đỡ hoặc lấy kiện ra trước, kẻo rơi.', [['Đã kiểm tra, làm đi', true], ['Hủy', null]])) return;
  post('park');
};
/** Nút chính đổi theo tình trạng: kết nối → cài đặt → bật tay 1 → về nghỉ và tắt. */
const next = () => {
  if (!live()) return ['Kết nối', 'plug', () => post('start')];
  if (store.state.setup || !setUp()) return ['Cài đặt ở giao diện kỹ thuật', 'wrench', () => { location.href = '/'; }];
  if (!allOn()) return [store.state.status.on ? 'Bật tiếp tay 1' : 'Bật tay 1', 'power', turnOn];
  return ['Về nghỉ và tắt tay 1', 'home', parkArm];
};
const main = button(' ', () => next()[2](), { ic: 'plug', kind: 'primary' });
const arms = make('div', { class: 'kc-seg', role: 'group', 'aria-label': 'Chọn tay máy' }, ...[1, 2].map(n => make('button', { type: 'button', textContent: 'Tay ' + n, data: { n }, onclick: () => { store.arm = n; render(); } })));
const topBar = make('div', { class: 'kc-top' }, arms, make('div', { class: 'kc-status' }), make('div', { class: 'kc-acts' }, main, link));

const stage = make('div', { class: 'kc-stage' }), view = mountArmView(stage);
const noticeTitle = make('b'), noticeText = make('p'), noticeGo = button('', () => post(store.state.status.busy ? 'stop' : store.state.at_home ? 'park_off' : 'park_cancel'), { kind: 'primary' }), noticeNo = button('Chưa tắt', () => post('park_cancel'), { kind: 'ghost' });
const notice = make('div', { class: 'kc-notice', role: 'alert', hidden: true }, noticeTitle, noticeText, make('div', { class: 'kc-row' }, noticeGo, noticeNo));
stage.append(notice);

const joints = make('div', { class: 'kc-scroll' }), left = make('div', { class: 'kc-left' }), arm2 = make('div', { class: 'kc-arm2', hidden: true });
const grid = make('div', { class: 'kc-main' }, left, make('div', { class: 'kc-card kc-center' }, stage), make('div', { class: 'kc-card kc-panel' }, joints)), area = make('div', { class: 'kc-area' }, grid);
root.append(topBar, area, arm2);
const drawer = mountMaintenance(area), one = [mountCamera(left), mountJoints(joints), drawer.render], two = mountArm2(arm2);
const monitor = mountMonitor(), results = mountResults();

function statusLine() {
  const s = store.state, st = s && s.status;
  if (store.offline) return ['bad', 'Mất liên lạc với chương trình trên máy tính', 'Mở lại run.bat'];
  if (!s) return ['wait', 'Đang mở…', ''];
  if (s.flash.running) return ['run', `Đang cài phần mềm ${s.flash.pct}%`, 'Đừng rút cáp USB'];
  if (s.step) return ['run', s.step === 'find' ? 'Đang tìm bo mạch…' : 'Đang kết nối…', ''];
  if (!live()) return [s.error ? 'bad' : 'off', 'Chưa kết nối', 'Cắm cáp USB rồi bấm Kết nối'];
  const on = st.j.filter(Boolean).length, where = `${s.flow.simulated ? 'Bo mạch ảo' : s.port} · phần mềm ${s.fw.replace('-gia', '')}`;
  if (flowing()) return ['run', `Luồng tự động: ${s.flow.title}`, st.busy ? 'Tay 1 đang chạy' : st.belt.run ? 'Băng tải đang chạy' : ''];
  if (s.other_busy) return ['run', 'Tay 2 đang chạy', where];
  if (s.setup) return ['run', 'Tay 1 đang cài đặt lần đầu', NAMES[s.setup.joint]];
  if (!setUp()) return ['wait', 'Tay 1 chưa cài đặt xong', where];
  if (store.busy === 'power') return ['run', `Đang bật khớp ${on}/${NAMES.length}…`, 'Bấm DỪNG để ngưng bật'];
  if (st.belt.run) return ['run', 'Băng tải đang chạy', `${st.belt.rpm} vòng/phút`];
  if (!on) return ['off', s.cut === 'parked' ? 'Tay 1 đã tắt ở tư thế nghỉ' : s.cut === 'cut' ? 'Đã cắt xung, tay 1 đang thả lỏng' : 'Đã kết nối, tay 1 đang tắt', where];
  if (on < NAMES.length) return ['wait', `Tay 1 mới bật ${on}/${NAMES.length} khớp`, where];
  if (st.busy) return ['run', st.run[1] > 1 ? `Tay 1 đang chạy bước ${st.run[0]}/${st.run[1]}` : 'Tay 1 đang di chuyển', where];
  if (s.parking) return ['wait', 'Chờ bạn đỡ tay 1', where];
  if (s.flow.state === 'stopped') return ['wait', 'Đã dừng, máy đang đứng yên', where];
  return ['ok', 'Sẵn sàng', where];
}

function renderSafe() {
  const s = store.state, [kind, name, note] = statusLine(), f = live() && s.flow;
  dot.dataset.kind = kind; text(title, name); text(sub, note);
  mode.dataset.kind = !f ? '' : f.simulated ? 'sim' : f.locked ? 'locked' : 'real';
  show(mode, !(f && f.simulated)); text(mode, !f ? 'Chưa kết nối' : f.simulated ? 'Mô phỏng' : f.locked ? 'Chế độ thật đang khóa' : 'Chế độ thật');
  mode.title = f && f.simulated ? 'Không có gì thật chuyển động' : '';
  label(cut, s && s.two ? 'CẮT XUNG CẢ 2 TAY' : 'CẮT XUNG');
  stop.disabled = cut.disabled = !store.offline && !(s && s.connected); // mất liên lạc vẫn cho bấm thử
  const problem = store.danger || (store.offline ? 'Mất liên lạc với chương trình trên máy tính. Số trên màn hình là số cũ. Nếu máy còn chạy, ngắt công tắc nguồn servo.' : s ? s.error || s.alone : '');
  show(alert, !!problem); text(alertText, problem); show(alertFix, !store.offline && !store.danger);
  label(alertFix, !s || s.error || !s.alone ? (s && FIX[s.fix]) || 'Đóng' : 'Đã kiểm tra băng và kẹp');
  return [kind, name];
}

const band = document.getElementById('simBand');
function render() {
  const s = store.state, ok = live(), st = ok && s.status, [kind, name] = renderSafe(), here = store.visible && store.arm === 1;
  monitor(kind, name); results.render();
  show(band, !!s && !!s.flow && (s.flow.simulated || s.flow.sim)); view(here, kind, name);
  if (!store.visible) return;
  for (const b of arms.children) b.setAttribute('aria-pressed', Number(b.dataset.n) === store.arm);
  show(area, store.arm === 1); show(arm2, store.arm === 2); show(main, store.arm === 1 || !ok);
  const [words, picture] = next();
  if (main.dataset.mode !== words) { main.dataset.mode = words; main.replaceChildren(...button(words, null, { ic: picture }).childNodes); }
  main.disabled = store.offline || !s || !!store.busy || s.flash.running || flowing() || (ok && (!!st.busy || s.parking));
  main.className = 'kc-btn ' + (ok && allOn() ? '' : 'primary');
  show(link, !!s && s.connected); link.disabled = !!store.busy || store.offline || flowing();
  if (store.arm === 2) return two();

  const parking = ok && s.parking;
  show(notice, parking);
  if (parking) {
    text(noticeTitle, st.busy ? 'Đang về tư thế nghỉ…' : s.at_home ? 'Hãy đỡ chắc tay máy' : 'Tay máy đã dừng giữa chừng');
    text(noticeText, st.busy ? 'Tay máy đi chậm. Tránh xa vùng chuyển động.' : s.at_home ? 'Servo sẽ tắt và tay máy thả lỏng ngay khi bạn bấm.' : 'Bấm Quay lại, rồi Về nghỉ và tắt lần nữa.');
    label(noticeGo, st.busy ? 'Dừng' : s.at_home ? 'Đang đỡ, tắt đi' : 'Quay lại'); noticeGo.disabled = !!store.busy; show(noticeNo, !st.busy && s.at_home);
  }
  for (const fn of one) fn();
}
watch(render);
onPage(name => { store.page = name; store.visible = name === 'control'; if (name === 'pass' || name === 'fail') results.load(); render(); });
window.addEventListener('beforeunload', e => { if (flowing() || moving() || (live() && (store.state.status.belt.run || store.state.other_busy))) e.preventDefault(); });
poll();
