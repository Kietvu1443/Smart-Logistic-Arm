/* Nhịp báo "còn trang đang mở", dùng chung cho hai giao diện. Chạy trong Web Worker nên trang bị ẩn hay đang hiện hộp thoại vẫn báo đều. */
const beat = () => fetch("/api/state", { cache: "no-store" }).catch(() => {});  // máy chủ tắt thì lần sau thử lại
beat();
setInterval(beat, 1000);
