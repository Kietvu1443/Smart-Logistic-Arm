/* Tay 2 (6 trục): trang này chỉ xem số. Điều khiển và dạy bài nằm ở giao diện kỹ thuật. */
import { NAMES2, store, live } from './api.js';
import { make, text, show } from './dom.js';

export function mountArm2(parent) {
  const title = make('h3', { textContent: 'Tay 2' }), chip = make('span', { class: 'kc-chip' }), note = make('p', { class: 'kc-mut' }), grid = make('div', { class: 'kc-two' });
  const cards = NAMES2.map((name, j) => {
    const state = make('span', { class: 'kc-chip' }), angle = make('b'), bar = make('i'), range = make('span', { class: 'kc-mut' });
    grid.append(make('div', { class: 'kc-card' }, make('div', { class: 'kc-head' }, make('h3', { textContent: `${j === NAMES2.length - 1 ? '' : `J${j + 1} `}${name}` }), state), angle, make('div', { class: 'kc-track' }, bar), range));
    return { state, angle, bar, range };
  });
  parent.append(make('div', { class: 'kc-head' }, title, chip), note, grid,
    make('p', { class: 'kc-mut', textContent: 'Số góc là góc lệnh bo mạch đang phát. Tay máy không có cảm biến đo góc thật.' }),
    make('div', { class: 'kc-links' }, make('a', { class: 'kc-btn primary', href: '/?arm=2', textContent: 'Điều khiển và dạy tay 2 ở giao diện kỹ thuật' })));
  return () => {
    const s = store.two, old = !!(s && s.flash2), st = live() && store.state.two && !old && s && s.status, cal = st && s.cal;
    const [kind, words] = !live() ? ['off', 'Chưa kết nối'] : !store.state.two ? ['off', 'Không thấy tay 2'] : old ? ['off', 'Cần cài phần mềm'] : !st ? ['off', 'Đang đọc…'] : st.busy ? ['run', 'Đang di chuyển'] : !st.on ? ['off', 'Đang tắt'] : !st.j.every(Boolean) ? ['wait', 'Chưa bật đủ 6 khớp'] : s.at_home ? ['ok', 'Ở tư thế nghỉ'] : ['ok', 'Đang giữ'];
    chip.dataset.kind = kind; text(chip, words);
    text(note, live() && old ? 'Bo mạch còn phần mềm cho tay 2 loại 4 khớp. Cài bản 2.8 ở giao diện kỹ thuật.' : live() && !store.state.two ? 'Bo mạch không thấy mạch servo của tay 2. Kiểm tra nguồn và dây, rồi bấm Tìm lại ở giao diện kỹ thuật.' : st && !st.on ? 'Tay 2 đang tắt nên số dưới đây là góc lệnh cuối cùng, không chắc là vị trí thật.' : '');
    show(note, !!note.textContent);
    cards.forEach((c, j) => {
      text(c.angle, st ? st.a[j] + '°' : 'Chưa có dữ liệu'); c.angle.classList.toggle('none', !st);
      const on = st ? st.j[j] : 0; c.state.dataset.kind = ['off', 'ok', 'run'][on]; text(c.state, st ? ['Tắt', 'Giữ', 'Đang quay'][on] : '—');
      const low = cal ? cal.min[j] : 0, high = cal ? cal.max[j] : 0;
      c.bar.style.width = st && high > low ? Math.max(0, Math.min(100, (st.a[j] - low) / (high - low) * 100)) + '%' : '0';
      text(c.range, cal ? `Giới hạn ${low}° đến ${high}°${cal.done[j] ? '' : ' · chưa cài đặt'}` : '');
    });
  };
}
