/* Robot 3D. Phần dựng hình lấy từ assets/armature/Armature-v3.html (chỉ build và pose), chuyển sang three.js r128 của PQC.
   Không tự chạy: tay chỉ đổi tư thế khi bo mạch (thật hoặc ảo) báo góc mới, kiện chỉ đổi chỗ theo hai cảm biến IR và góc kẹp. Số đo nằm trong arm-config.js. */
import { JOINTS, GRIP, SIZE, SCENE as PLACE } from './arm-config.js';

const SCENE = { light: { bg: 0xe8edf3, grid: [0xa0b3cb, 0xbecde0], opacity: .52, shadow: 0x263953, strength: .19, sky: 1 },
  dark: { bg: 0x0b1424, grid: [0x3a5a8c, 0x1f3150], opacity: .6, shadow: 0x000000, strength: .55, sky: 1.25 } };

const D = Math.PI / 180, REST = [...JOINTS.map(j => j.at), GRIP.open.at];
/** 6 góc lệnh → [5 góc khớp trên hình (độ), khoảng hở hai ngón (mm)]. */
export function toModel(a) {
  const { open, shut } = GRIP, t = Math.max(0, Math.min(1, (a[5] - open.at) / (shut.at - open.at)));
  return [...JOINTS.map((m, j) => m.zero + m.sign * m.k * (a[j] - m.at)), open.gap + (shut.gap - open.gap) * t];
}
export const isShut = a => (a[5] - GRIP.open.at) / (GRIP.shut.at - GRIP.open.at) > .5;

/** Kiện đang ở đâu, chỉ suy từ điều bo mạch báo. was: kết quả lần trước. Hình minh họa, KHÔNG dùng để kết luận gắp được hay không.
    at: ir1, ir2 (cảm biến đang thấy), belt (băng đang chở, không cảm biến nào thấy), held (trong kẹp), out (đã nhả). */
export function followBox(was, st, flow) {
  const at = was && was.at, shut = isShut(st.a), ir = st.ir || [0, 0]; // phần mềm bo mạch cũ không có IR
  if (['held', 'ir2'].includes(at) && flow && flow.running && flow.state === 'check' && flow.prompt) return { at: 'ir2', base: NaN }; // luồng báo gắp trượt
  if (at === 'held' && !ir[1]) return !st.j[5] ? null : shut ? was : { at: 'out' }; // cắt xung thì không biết kiện ở đâu nên không vẽ
  if (ir[1]) return { at: 'ir2', base: shut && at === 'ir2' ? was.base : st.a[0] }; // base: góc Đế lúc kẹp đóng
  if (ir[0]) return { at: 'ir1' };
  // IR 2 hết thấy kiện lúc kẹp đã đóng và đế chưa quay đi: kiện đã theo kẹp. Gắp trượt thì IR 2 vẫn thấy nên kiện nằm lại.
  if (at === 'ir2') return shut && Math.abs(st.a[0] - was.base) < 5 ? { at: 'held' } : st.belt.run ? { at: 'belt' } : null;
  if (at === 'ir1') return st.belt.run ? { at: 'belt' } : null;
  if (!was && flow && flow.running && ['check', 'drop'].includes(flow.state) && shut) return { at: 'held' }; // mở trang giữa chừng
  if (flow && flow.running && ['weigh', 'place'].includes(flow.state)) return null;
  return was;
}

/** Dựng cánh tay. Trả về các nhóm khớp để đặt tư thế. */
export function buildArm(T, scene) {
const V=T.Vector3;
const mat=(color,metalness=.18,roughness=.46)=>new T.MeshStandardMaterial({color:new T.Color(color).convertSRGBToLinear(),metalness,roughness}),black=mat(0x232731,.48),shell=mat(0x15181f,.18),alloy=mat(0xb2bcc7,.56,.25),steel=mat(0x5b6470,.55),red=mat(0xc62d24),gold=mat(0xf39831),white=mat(0xf6f7fc),rubber=mat(0x0d1016);
const {base:W0,deck,shoulder:H,upper:A,fore:B,wrist:C0,hand:D0,finger:E0,width:W1,pad:P0}=SIZE,F=[W0,deck,H,A,B,C0,D0,E0,0,W1,2,P0]; // mm
const spec=()=>[11,.15,180,55,41,20,40]; // kích thước servo cỡ MG996R
const J=[],servoGroups=[],fingers=[];let tip;
const arm=new T.Group();scene.add(arm);
function add(p,m,x=0,y=0,z=0){p.add(m);m.position.set(x,y,z);return m}
function group(p,...a){return add(p,new T.Group(),...a)}
function mesh(p,g,m,...a){let o=add(p,new T.Mesh(g,m),...a);o.castShadow=true;return o}
function box(p,m,x,y,z,w,h,d){return mesh(p,new T.BoxGeometry(w,h,d),m,x,y,z)}
function cyl(p,m,x,y,z,a,b,axis='z',n=24){let o=mesh(p,new T.CylinderGeometry(a,a,b,n),m,x,y,z);if(axis==='z')o.rotation.x=Math.PI/2;if(axis==='x')o.rotation.z=Math.PI/2;return o}
function bolt(p,x,y,z,s=1){cyl(p,steel,x,y,z,2.7,1);cyl(p,alloy,x,y,z+s,2,1.8,'z',6);cyl(p,shell,x,y,z+2*s,.95,.25,'z',6)}
function plate(p,w,h,t,x,y,z,holes=[],rad=4,m=black){
let a=w/2,b=h/2,k=Math.min(rad,a,b),s=new T.Shape();s.moveTo(-a+k,-b);s.lineTo(a-k,-b);s.quadraticCurveTo(a,-b,a,-b+k);s.lineTo(a,b-k);s.quadraticCurveTo(a,b,a-k,b);s.lineTo(-a+k,b);s.quadraticCurveTo(-a,b,-a,b-k);s.lineTo(-a,-b+k);s.quadraticCurveTo(-a,-b,-a+k,-b);
for(let [u,v,r] of holes){let q=new T.Path();q.absarc(u,v,r,0,2*Math.PI);s.holes.push(q)}
return mesh(p,new T.ExtrudeGeometry(s,{depth:t,bevelSegments:1,bevelSize:.28,bevelThickness:.28,curveSegments:8}),m,x,y,z-t/2)}
function cable(p,m,pts,d){const o=mesh(p,new T.TubeGeometry(new T.CatmullRomCurve3(pts.map(a=>new V(...a))),24,d,7,false),m);o.userData.cable=true;return o}
function motor(p,i){let u=servoGroups[i]=group(p),[,,,,w,d,h]=spec(i);u.scale.set(w/41,h/40,d/20);
box(u,shell,-9,0,0,40,34,20);plate(u,41,35,3,-9,0,10,[],3,shell);box(u,black,-9,-13,0,41,2,21);box(u,shell,-9,8,0,52,3,20);
for(let a of [-1,1]){box(u,black,-9,0,a*11,51,12,2);for(let x of [-32,14])for(let y of [-4,4])bolt(u,x,y,a*12,a);
box(u,gold,-21,0,a*12.2,7,10,.6);box(u,shell,-21,0,a*12.6,6,9,.5);for(let j=-2;j<=2;j+=2)box(u,gold,-21,j,a*13,4,.55,.3)}
return u}
function hinge(p,z){for(let s of [-1,1]){cyl(p,steel,0,0,s*z/2,8,z);cyl(p,black,0,0,s*z,13,3);bolt(p,0,0,s*(z+2),s);for(let j=0;j<4;j++)bolt(p,8*Math.sin(j*1.57),8*Math.cos(j*1.57),s*(z+2),s)}}
let [w,h,,a,b,c,d,e,g,f,t,pad]=F,z=f/2;
for(let y of [t,h]){let holes=[];for(let s of [-1,1])for(let v of [-1,1]){holes.push([s*w*.39,v*w*.39,w*.032]);for(let j=0;j<4;j++)holes.push([s*w*.44,v*w*(.08+j*.073),1.6])}
let u=group(arm,0,y,0);u.rotation.x=-Math.PI/2;plate(u,w,w,t,0,0,0,holes,6)}
for(let s of [-1,1])box(arm,black,0,h/2,s*w*.26,w*.94,h,t);
motor(group(arm,0,h/2,0),0).rotation.x=-Math.PI/2;
for(let j=0;j<3;j++)cable(arm,[red,rubber,white][j],[[-42,10+j*3,30],[-36,11+j*3,49],[17,14+j*3,48],[32,17+j*3,29]],1.35);
let base=J[0]=group(arm,0,h,0);cyl(base,shell,0,5,0,31,10,'y');box(base,black,0,11,0,64,t,63);
for(let s of [-1,1])for(let v of [-1,1]){cyl(base,red,25*s,13,v*25,5,2,'y');cyl(base,alloy,25*s,15,v*25,3,2,'y',6)}
let rise=H-h;
for(let s of [-1,1])plate(base,48,rise-12,t,0,(rise+12)/2,s*(z-5),[[0,3,6],[-15,-8,2],[15,-8,2]]);
box(base,black,0,rise*.4,0,48,rise*.43,f-10);motor(group(base,0,rise,0),1);
let u=J[1]=group(base,0,rise,0);hinge(u,z+2);
for(let s of [-1,1]){for(let j of [0,1])plate(u,28,a/2+8,t,0,a*(.25+j*.5),s*(z+j*t),[[0,0,2],[0,12,1.7],[0,-12,1.7]],7);box(u,black,0,a/2,s*z,30,5,5)}
for(let y of [a*.32,a*.58])box(u,black,0,y,0,28,t,f);
motor(group(u,0,a,0),2);let v=J[2]=group(u,0,a,0);hinge(v,z+4);
cyl(v,alloy,0,b/2,0,7,b-30,'y');
for(let s of [1,-1]){let y=s===1?0:b;box(v,black,0,y+s*23,0,26,t,f);cyl(v,alloy,0,y+s*27,0,13,5,'y');for(let k of [-1,1])plate(v,26,30,t,0,y+s*11,k*z)}
motor(group(v,0,b,0),3).rotation.z=Math.PI/2;let wrist=J[3]=group(v,0,b,0);hinge(wrist,z+2);
for(let s of [-1,1])plate(wrist,27,c,t,0,c/2,s*z,[[0,0,2]],7);
box(wrist,black,0,c-6,0,36,t,f);motor(group(wrist,0,c*.62,0),4).rotation.x=-Math.PI/2;cyl(wrist,alloy,0,c,0,9,15,'y');
let hand=J[4]=group(wrist,0,c,0);cyl(hand,steel,0,7,0,14,3,'y');plate(hand,44,d,t,0,d/2,0,[],7,alloy);motor(group(hand,7,d*.6,-14),5);
J[5]=group(hand,0,d,0);tip=group(hand,0,d+e,0);
for(let s of [-1,1]){
let cog=group(hand,s*10,d*.75,4);cyl(cog,alloy,0,0,0,9,4);for(let j=0;j<14;j++){let h=group(cog);h.rotation.z=j*Math.PI/7;box(h,alloy,0,9,0,2,2.4,4)}
bolt(cog,0,0,3);let finger=group(J[5]);plate(finger,9,e*.73,t,0,e*.35,0,[[0,5,1.4]],4,alloy);plate(finger,8,e*.51,t+1,-s*2,e*.82,0,[],3,alloy);
box(finger,rubber,-s*5,e,0,5,pad,11);for(let y of [0,e*.57,e])bolt(finger,y===e?-s*2:0,y,2);
let bars=[0,1].map(j=>{let o=group(hand,s*10,d*.75+j*10,7);plate(o,5,30,t,0,15,0,[],4,alloy);return o});fingers.push({s,cog,finger,bars})}
for(let [p,len,k] of [[u,a,1],[v,b,-1],[wrist,c,1]]){
for(let j=-1;j<=1;j++)cable(p,[gold,red,rubber][j+1],[[-19,0,-11+j*3],[-24,19,-z-5+j*3],[-19,len*.54,-z-5+j*3],[-22,len-7,-z-5+j*3],[-18,len,-8+j*3]],1.55);
for(let n of [.32,.7])box(p,n>.5?white:shell,-21,len*n,-z-5,9,3,12)}
cable(base,rubber,[[-39,-12,20],[-48,10,8],[-39,rise*.7,-20],[-24,rise,-17]],4);
cable(hand,red,[[-18,-20,-15],[-29,5,-24],[-27,d*.6,-23],[-15,d*.7,-19]],1.7);
return { J, fingers, tip, F, H, A, B };
}
/** Đặt tư thế. q: kết quả của toModel. */
export function poseArm({ J, fingers, F }, q) {
  J[0].rotation.y = -q[0] * D;
  for (let i = 1; i < 4; i++) J[i].rotation.z = -q[i] * D;
  J[4].rotation.y = q[4] * D;
  for (const { s, cog, finger, bars } of fingers) {
    const x = s * (q[5] / 2 + 7.5);
    finger.position.x = x; cog.rotation.z = -s * q[5] / 47;
    bars.forEach(o => { const dx = x - o.position.x, dy = F[6] * .25 + 4; o.rotation.z = -Math.atan2(dx, dy); o.scale.y = Math.hypot(dx, dy) / 30; });
  }
}

/** Băng tải, Bãi A và kiện. Trả về hàm đặt kiện. */
function buildPlace(T, scene, tip) {
  const { belt, ir, box, area } = PLACE, mat = (c, metalness = .1, roughness = .7) => new T.MeshStandardMaterial({ color: new T.Color(c).convertSRGBToLinear(), metalness, roughness });
  const block = (m, x, y, z, w, h, d) => { const o = new T.Mesh(new T.BoxGeometry(w, h, d), m); o.position.set(x, y, z); o.castShadow = o.receiveShadow = true; scene.add(o); return o; };
  const long = belt.to - belt.from, mid = (belt.to + belt.from) / 2, rail = mat(0xc4ccd4, .5, .35), cap = mat(0x6b7280), r = 11;
  block(mat(0x1f6b4a), belt.x, belt.top - r, mid, belt.width, 2 * r, long - 2 * r);
  for (const s of [-1, 1]) {
    block(rail, belt.x + s * (belt.width / 2 + 3), belt.top - r - 2, mid, 5, 2 * r - 4, long - 40);
    const z = s > 0 ? belt.to - r : belt.from + r, roll = new T.Mesh(new T.CylinderGeometry(r, r, belt.width, 24), mat(0x1f6b4a)); roll.rotation.z = Math.PI / 2; roll.position.set(belt.x, belt.top - r, z); roll.castShadow = true; scene.add(roll);
    for (const e of [-1, 1]) block(cap, belt.x + e * (belt.width / 2 + 3.5), belt.top - r - 1, z - s * 14, 7, 2 * r, 46);
    for (const e of [-1, 1]) block(cap, belt.x + e * (belt.width / 2 - 6), (belt.top - 2 * r) / 2, mid + s * long * .36, 9, belt.top - 2 * r, 9);
  }
  const paint = document.createElement('canvas'); paint.width = paint.height = 256;
  const c = paint.getContext('2d'); c.fillStyle = '#17a05d'; c.fillRect(0, 0, 256, 256); c.strokeStyle = '#fff'; c.lineWidth = 8; c.strokeRect(12, 12, 232, 232);
  c.fillStyle = '#fff'; c.font = '700 60px "Be Vietnam Pro", sans-serif'; c.textAlign = 'center'; c.fillText(area.name, 128, 224);
  const skin = new T.CanvasTexture(paint); skin.encoding = T.sRGBEncoding;
  const spot = new T.Mesh(new T.PlaneGeometry(area.size, area.size), new T.MeshStandardMaterial({ map: skin, roughness: .9 })); spot.rotation.x = -Math.PI / 2; spot.position.set(area.x, .6, area.z); spot.receiveShadow = true; scene.add(spot);
  const parcel = new T.Group(), body = new T.Mesh(new T.BoxGeometry(box.along, box.height, box.across), mat(0xc49a6c, 0, .85)), label = new T.Mesh(new T.PlaneGeometry(box.along * .8, box.along), mat(0xf5f3ec, 0, .9));
  body.castShadow = body.receiveShadow = true; label.rotation.x = -Math.PI / 2; label.position.y = box.height / 2 + .3; parcel.add(body, label); parcel.visible = false; scene.add(parcel);
  let at = null;
  return state => {
    const next = state ? state.at : null;
    if (next === at) return;
    parcel.visible = !!next;
    if (next === 'held') { tip.add(parcel); parcel.position.set(0, 0, 0); parcel.rotation.set(Math.PI, 0, 0); }
    else if (next === 'out') { // nhả ở đâu thì nằm ngay dưới chỗ đó
      const p = tip.getWorldPosition(new T.Vector3()), side = new T.Vector3(0, 0, 1).transformDirection(tip.matrixWorld), over = Math.abs(p.x - belt.x) < belt.width / 2 && p.z < belt.to && p.z > belt.from;
      scene.add(parcel); parcel.position.set(p.x, (over ? belt.top : 0) + box.height / 2, p.z); parcel.rotation.set(0, Math.atan2(side.x, side.z), 0);
    } else if (next) { scene.add(parcel); parcel.position.set(belt.x, belt.top + box.height / 2, next === 'ir1' ? ir[0] : next === 'ir2' ? ir[1] : (ir[0] + ir[1]) / 2); parcel.rotation.set(0, Math.PI / 2, 0); }
    at = next;
  };
}

export function createArm3d(host) {
  const T = window.THREE;
  let renderer;
  try { renderer = new T.WebGLRenderer({ antialias: true }); } catch { return null; }
  const canvas = renderer.domElement, scene = new T.Scene(), camera = new T.PerspectiveCamera(36, 1, 10, 6000);
  host.prepend(canvas);
  canvas.setAttribute('role', 'img'); canvas.setAttribute('aria-label', 'Mô hình 3D tay máy KILO ARM theo góc lệnh');
  renderer.setPixelRatio(Math.min(devicePixelRatio || 1, 1.8));
  renderer.outputEncoding = T.sRGBEncoding;
  renderer.shadowMap.enabled = true; renderer.shadowMap.type = T.PCFSoftShadowMap;
  scene.background = new T.Color(); scene.fog = new T.Fog(0, 920, 2200);
  const sky = new T.HemisphereLight(0xffffff, 0xb4c1d4, .62); scene.add(sky);
  const lamp = (x, y, z, n) => { const l = new T.DirectionalLight(0xffffff, n); l.position.set(x, y, z); scene.add(l); return l; };
  const sun = lamp(300, 700, 380, .74); lamp(-350, 400, -500, .7);
  sun.castShadow = true; sun.shadow.mapSize.set(2048, 2048); sun.shadow.normalBias = .45;
  Object.assign(sun.shadow.camera, { left: -540, right: 540, top: 540, bottom: -540, near: 10, far: 1900 });
  const ground = new T.Mesh(new T.PlaneGeometry(6000, 6000), new T.ShadowMaterial({ opacity: .19 }));
  ground.rotation.x = -Math.PI / 2; ground.receiveShadow = true; scene.add(ground);
  const grid = new T.GridHelper(4000, 160); grid.material.transparent = true; grid.position.y = .12; scene.add(grid);

  const rig = buildArm(T, scene), { H, A, B } = rig, put = buildPlace(T, scene, rig.tip);
  let dirty = true, active = false;

  function pose(q) { poseArm(rig, q); dirty = true; }

  // ---------- đồng bộ góc: chỉ nối giữa hai mẫu ĐÃ nhận, không đoán trước ----------
  let shown = REST.slice(), from = shown, to = shown, t0 = 0, span = 250, last = 0, parcel = null;
  /** st: STATUS của bo mạch. jump: đặt thẳng, không nối (khung vừa hiện). fresh: vừa kết nối, quên kiện cũ. */
  function sync(st, flow, jump, fresh) {
    const a = st.a;
    if (fresh) put(parcel = null);
    if (jump) { shown = from = to = a.slice(); pose(toModel(shown)); }
    else if (a.some((v, j) => v !== to[j])) {
      const now = performance.now();
      span = Math.max(120, Math.min(320, now - last)); last = now;
      from = shown.slice(); to = a.slice(); t0 = now;
    }
    const next = followBox(parcel, st, flow);
    if (JSON.stringify(next) !== JSON.stringify(parcel)) { parcel = next; scene.updateMatrixWorld(true); put(parcel); dirty = true; }
  }

  // ---------- góc nhìn ----------
  let az = .48, el = .38, dist = 900, reach = 1;
  const center = new T.Vector3(A * .42, H * 1.2, 0);
  function look() {
    camera.position.copy(center).add(new T.Vector3(Math.sin(az) * Math.cos(el), Math.sin(el), Math.cos(az) * Math.cos(el)).multiplyScalar(dist));
    camera.lookAt(center); dirty = true;
  }
  const zoom = n => { dist = Math.max(200, Math.min(2600, dist * n)); reach = 0; look(); };
  function home() { az = .48; el = .38; reach = 1; size(); }
  function size() {
    const w = canvas.clientWidth, h = canvas.clientHeight;
    if (!w || !h) return;
    renderer.setSize(w, h, false); camera.aspect = w / h; camera.updateProjectionMatrix();
    if (reach) dist = Math.max(620, (H + A + B * .45) * 2.45, 640 / camera.aspect);
    look();
  }
  new ResizeObserver(size).observe(host);
  canvas.addEventListener('wheel', e => { e.preventDefault(); zoom(Math.exp(e.deltaY * .001)); }, { passive: false });
  const touches = new Map(); let pinch = 0;
  const spread = () => { const [p, q] = [...touches.values()]; return Math.hypot(p.x - q.x, p.y - q.y); };
  canvas.addEventListener('pointerdown', e => { canvas.setPointerCapture(e.pointerId); touches.set(e.pointerId, { x: e.clientX, y: e.clientY }); if (touches.size === 2) pinch = spread(); });
  canvas.addEventListener('pointermove', e => {
    const p = touches.get(e.pointerId);
    if (!p) return;
    if (touches.size === 1) { az -= (e.clientX - p.x) * .008; el = Math.max(.045, Math.min(1.53, el + (e.clientY - p.y) * .007)); look(); }
    p.x = e.clientX; p.y = e.clientY;
    if (touches.size === 2) { const d = spread(); zoom(pinch / d); pinch = d; }
  });
  for (const name of ['pointerup', 'pointercancel', 'lostpointercapture']) canvas.addEventListener(name, e => touches.delete(e.pointerId));

  function theme() {
    const p = SCENE[document.documentElement.dataset.theme === 'dark' ? 'dark' : 'light'];
    scene.background.setHex(p.bg); scene.fog.color.setHex(p.bg); sky.intensity = .62 * p.sky;
    const c = grid.geometry.attributes.color, mid = new T.Color(p.grid[0]).convertSRGBToLinear(), line = new T.Color(p.grid[1]).convertSRGBToLinear();
    for (let i = 0; i < c.count; i++) { const v = i < 4 ? mid : line; c.setXYZ(i, v.r, v.g, v.b); }
    c.needsUpdate = true; grid.material.opacity = p.opacity;
    ground.material.color.setHex(p.shadow); ground.material.opacity = p.strength; dirty = true;
  }
  theme(); pose(toModel(shown)); size();

  // Chỉ vẽ khi có gì đổi. Trang ẩn thì vòng lặp dừng hẳn.
  function frame(now) {
    if (!active) return;
    if (shown !== to) {
      const t = Math.min(1, (now - t0) / span);
      shown = t >= 1 ? to : from.map((v, j) => v + (to[j] - v) * t);
      pose(toModel(shown));
    }
    if (dirty) { dirty = false; renderer.render(scene, camera); }
    requestAnimationFrame(frame);
  }
  return { sync, zoom, home, theme, parcel: () => parcel && parcel.at,
    run(on) { if (on === active) return; active = on; if (on) { size(); requestAnimationFrame(frame); } } };
}
