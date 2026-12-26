/* Kiểm tra hình 3D: các phần của tay có xuyên qua nhau, hoặc chui xuống bàn, ở những góc lệnh cho trước không.
   node tests/pqc_arm_check.mjs '[[tên, [6 góc]], ...]' [thư mục control]  →  in JSON {tên: [các cặp chạm nhau]}
   Mỗi phần (tấm, trục, servo) là một hộp bao. Bỏ qua dây điện mềm, và chỗ hai đoạn liền nhau chạm nhau quanh trục khớp vì được lắp như vậy. */
import { createRequire } from 'node:module';
import { pathToFileURL } from 'node:url';
import path from 'node:path';
const T = createRequire(import.meta.url)(path.resolve(import.meta.dirname, '../hmi2/pqc/assets/vendor/three.min.js'));
const { buildArm, poseArm, toModel } = await import(pathToFileURL(path.resolve(process.argv[3] || path.join(import.meta.dirname, '../hmi2/pqc/assets/control'), 'arm3d.js')));
const NAMES = ['bệ', 'đế', 'bắp tay', 'cẳng tay', 'cổ tay', 'kẹp'], NEAR = 48, DEEP = 1.5; // mm
const scene = new T.Scene(), rig = buildArm(T, scene), parts = [];
scene.traverse(o => {
  if (!o.isMesh || o.userData.cable) return;
  let link = 0; for (let p = o; p; p = p.parent) { const j = rig.J.indexOf(p); if (j >= 0) { link = Math.min(j, 4) + 1; break; } }
  o.geometry.computeBoundingBox(); const b = o.geometry.boundingBox;
  parts.push({ o, link, mid: b.getCenter(new T.Vector3()), half: b.getSize(new T.Vector3()).multiplyScalar(.5) });
});
function place(p) {
  const e = p.o.matrixWorld.elements; p.c = p.mid.clone().applyMatrix4(p.o.matrixWorld);
  p.ax = [0, 1, 2].map(i => new T.Vector3(e[4 * i], e[4 * i + 1], e[4 * i + 2])); p.r = p.ax.map((v, i) => { const n = v.length(); v.divideScalar(n); return n * p.half.getComponent(i); });
}
/** Độ sâu hai hộp lấn vào nhau (mm), 0 nếu tách rời. */
function depth(a, b) {
  const d = b.c.clone().sub(a.c); let least = Infinity;
  const axes = [...a.ax, ...b.ax]; for (const u of a.ax) for (const v of b.ax) { const n = u.clone().cross(v); if (n.lengthSq() > 1e-6) axes.push(n.normalize()); }
  for (const n of axes) {
    const over = a.ax.reduce((s, u, i) => s + a.r[i] * Math.abs(u.dot(n)), 0) + b.ax.reduce((s, u, i) => s + b.r[i] * Math.abs(u.dot(n)), 0) - Math.abs(d.dot(n));
    if (over <= 0) return 0; least = Math.min(least, over);
  }
  return least;
}
const out = {};
for (const [name, a] of JSON.parse(process.argv[2])) {
  poseArm(rig, toModel(a)); scene.updateMatrixWorld(true); parts.forEach(place);
  const pivots = rig.J.map(j => j.getWorldPosition(new T.Vector3())), hits = new Map(), hit = (key, mm) => hits.set(key, Math.max(hits.get(key) || 0, mm));
  for (let i = 0; i < parts.length; i++) {
    const p = parts[i], low = p.c.y - p.ax.reduce((s, u, k) => s + p.r[k] * Math.abs(u.y), 0);
    if (p.link && low < -DEEP) hit(`${NAMES[p.link]} xuyên mặt bàn`, -low);
    for (let k = i + 1; k < parts.length; k++) {
      const q = parts[k], [lo, hi] = p.link < q.link ? [p, q] : [q, p];
      if (lo.link === hi.link) continue;
      if (hi.link - lo.link === 1 && Math.min(lo.c.distanceTo(pivots[lo.link]), hi.c.distanceTo(pivots[lo.link])) < NEAR) continue;
      const mm = depth(p, q); if (mm > DEEP) hit(`${NAMES[lo.link]} xuyên ${NAMES[hi.link]}`, mm);
    }
  }
  out[name] = [...hits].map(([key, mm]) => `${key} ${mm.toFixed(0)} mm`);
}
console.log(JSON.stringify(out, null, 1));
