/* Cảnh 3D minh họa từng công đoạn (Three.js, mô hình dựng bằng code). Chỉ là hình minh họa: số và bãi lấy từ data do monitor.js đặt. */
export const ICON={
 conveyor:'<rect x="2" y="14" width="20" height="5" rx="2.5"/><rect x="8" y="6" width="8" height="8" rx="1"/><path d="M6 16.5h.01M12 16.5h.01M18 16.5h.01"/>',
 qr:'<rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/><path d="M14 14h3v3M21 14v.01M14 21h3M21 17v4h-1"/>',
 arm:'<path d="M3 21h9M7.5 21v-6"/><circle cx="7.5" cy="13" r="2"/><path d="M9 11.5L15 6"/><circle cx="16" cy="5" r="1.7"/><path d="M15.3 6.8L13.5 10M17.4 6.4L19.5 9.5"/>',
 scale:'<rect x="3" y="4" width="18" height="17" rx="2.5"/><path d="M8 11a4 4 0 018 0"/><path d="M12 11l2-2.2M8 17h8"/>',
 scan:'<circle cx="10.5" cy="10.5" r="6.5"/><path d="M21 21l-5-5M7.5 10.5h6"/>',
 check:'<rect x="5" y="4" width="14" height="17" rx="2"/><path d="M9 4h6v3H9zM9.5 14l2 2 3.5-4"/>',
 box:'<path d="M21 8l-9-5-9 5v8l9 5 9-5z"/><path d="M3 8l9 5 9-5M12 13v8"/>'};

/** data: {grams: số trên cân hoặc null, area: 'A'|'B'|'C'|'', ok: kết quả}. Trả về null nếu trình duyệt không có WebGL. */
export function createScenes(host,data){
 const T=window.THREE;if(!T)return null;
 let R;try{R=new T.WebGLRenderer({antialias:true,alpha:true})}catch(e){return null}
 R.setClearColor(0x000000,0);R.shadowMap.enabled=true;R.shadowMap.type=T.PCFSoftShadowMap;R.outputEncoding=T.sRGBEncoding;R.toneMapping=T.ACESFilmicToneMapping;R.toneMappingExposure=1.0;
 const C=R.domElement,sc=new T.Scene(),cam=new T.PerspectiveCamera(32,1.16,.1,60);
 cam.position.set(4.9,4.0,5.8);cam.lookAt(0,.95,0);
 sc.add(new T.HemisphereLight(0xffffff,0x9aa6b6,.62));
 const key=new T.DirectionalLight(0xfff0dc,2.1);key.position.set(-3.5,7.5,5);key.castShadow=true;key.shadow.mapSize.set(1024,1024);key.shadow.radius=5;key.shadow.bias=-.0005;
 Object.assign(key.shadow.camera,{left:-5,right:5,top:5,bottom:-5,near:1,far:22});key.shadow.camera.updateProjectionMatrix();sc.add(key);
 const rim=new T.DirectionalLight(0xd5e4ff,.8);rim.position.set(6,3,-5);sc.add(rim);
 const flr=new T.Mesh(new T.PlaneGeometry(40,40),new T.ShadowMaterial({opacity:.22}));flr.rotation.x=-Math.PI/2;flr.receiveShadow=true;sc.add(flr);
 const PI=Math.PI,ss=x=>x<=0?0:x>=1?1:x*x*(3-2*x),sg=(t,a,b)=>ss((t-a)/(b-a));
 const M=(c,r=.55,m=.1,o={})=>new T.MeshStandardMaterial(Object.assign({color:c,roughness:r,metalness:m},o));
 const MW=M(0xdde3ea,.4,.05),MG=M(0x9aa4b0,.55,.1),MS=M(0xc5ccd5,.25,.35),MD=M(0x2b3038,.45,.25),MA=M(0xe8890c,.45,.1),MR=M(0xff3b30,.4,0,{emissive:0xff2a20,emissiveIntensity:1.2});
 function mesh(p,g,m,x,y,z){const o=new T.Mesh(g,m);o.position.set(x||0,y||0,z||0);o.castShadow=o.receiveShadow=true;p.add(o);return o}
 const bx=(p,w,h,d,m,x,y,z)=>mesh(p,new T.BoxGeometry(w,h,d),m,x,y,z);
 function cy(p,r,h,m,x,y,z,ax){const o=mesh(p,new T.CylinderGeometry(r,r,h,32),m,x,y,z);if(ax==='z')o.rotation.x=PI/2;if(ax==='x')o.rotation.z=PI/2;return o}
 const cv=(w,h,f)=>{const c=document.createElement('canvas');c.width=w;c.height=h;const g=c.getContext('2d');f(g,w,h);const t=new T.CanvasTexture(c);t.encoding=T.sRGBEncoding;t.anisotropy=4;t.userData={g};return t};
 const AO=cv(64,64,g=>{const r=g.createRadialGradient(32,32,2,32,32,32);r.addColorStop(0,'rgba(0,0,0,.6)');r.addColorStop(1,'rgba(0,0,0,0)');g.fillStyle=r;g.fillRect(0,0,64,64)});
 function ao(p,x,z,w,d,o=.45){const a=new T.Mesh(new T.PlaneGeometry(w,d),new T.MeshBasicMaterial({map:AO,transparent:true,opacity:o,depthWrite:false}));a.rotation.x=-PI/2;a.position.set(x,.008,z);p.add(a)}
 function qr(g,x,y,s){g.fillStyle='#fff';g.fillRect(x,y,s,s);g.fillStyle='#1b1d22';const n=9,u=s/(n+1);for(let i=0;i<n;i++)for(let j=0;j<n;j++){const f=(i<3&&j<3)||(i>5&&j<3)||(i<3&&j>5);const on=f?!((i==1||i==7)&&(j==1||j==7)):(i*7+j*13+i*j)%3==0;if(on)g.fillRect(x+u*(i+.5),y+u*(j+.5),u,u)}}
 const TOP=cv(128,128,g=>{g.fillStyle='#c9985f';g.fillRect(0,0,128,128);g.fillStyle='rgba(120,80,40,.08)';for(let i=0;i<128;i+=4)g.fillRect(0,i,128,1);qr(g,70,16,44)});
 const MCB=M(0xc9985f,.88,0),MTOP=M(0xffffff,.88,0,{map:TOP}),MTAPE=M(0xeadcc0,.5,0);
 function mkBox(p){const g=new T.Group();p.add(g);mesh(g,new T.BoxGeometry(.85,.7,.85),[MCB,MCB,MTOP,MCB,MCB,MCB],0,.35,0);bx(g,.12,.006,.87,MTAPE,-.12,.703,0);bx(g,.12,.62,.006,MTAPE,-.12,.35,.428);return g}
 const B={};
 /* 1. CÂN HÀNG: cân điện tử, bàn cân inox, màn hình số */
 B.weigh=g=>{
  bx(g,3.2,.3,2.3,MG,0,.15,0);bx(g,3.26,.06,2.36,M(0x98a2ad,.5),0,.03,0);ao(g,0,0,4.2,3.2,.35);
  const pf=bx(g,2.5,.12,1.7,MS,-.15,.36,-.1);bx(g,2.56,.03,1.76,M(0xb7bec7,.3,.3),-.15,.31,-.1);
  const dsp=new T.Group();dsp.position.set(1.05,.3,.98);dsp.rotation.x=-.5;g.add(dsp);bx(dsp,1.3,.6,.3,MD,0,.3,0);
  const scr=cv(256,104,()=>{});const sm=new T.Mesh(new T.PlaneGeometry(1.08,.44),new T.MeshBasicMaterial({map:scr}));sm.position.set(0,.31,.153);dsp.add(sm);
  const b=mkBox(g);let last='',up=1;
  const show=v=>{if(v===last)return;last=v;const x=scr.userData.g;x.fillStyle='#07140e';x.fillRect(0,0,256,104);x.fillStyle='#5df2a0';x.font=(v.length>8?'600 25px':'700 54px')+' sans-serif';x.textAlign='center';x.textBaseline='middle';x.fillText(v,128,54);scr.needsUpdate=true};
  return ()=>{const g0=data.grams,on=g0!==null&&g0>=5;show(g0===null?'Chưa có dữ liệu':Math.round(g0)+' g');
   up+=((on?0:1)-up)*.08;b.position.set(-.15,.42+1.1*up,-.1)}};
 /* 2. GẮP HÀNG: robot công nghiệp 6 trục, IK 2 khớp, đầu gắp kẹp kiện hàng */
 B.grip=g=>{
  const RX=-.9,L1=1.5,L2=1.35,LT=.55,SY=1,R0=1.87,aA=-Math.atan2(1.05,1.55),aB=-aA;
  const rb=new T.Group();rb.position.x=RX;g.add(rb);ao(g,RX,0,2.4,2.4,.5);
  cy(rb,.66,.2,MD,0,.1,0);const tur=new T.Group();tur.position.y=.2;rb.add(tur);
  cy(tur,.44,.5,MW,0,.25,0);cy(tur,.47,.06,MA,0,.52,0);bx(tur,.56,.5,.64,MW,0,.72,0);
  const ug=new T.Group();ug.position.y=.8;tur.add(ug);cy(ug,.3,.66,MA,0,0,0,'z');bx(ug,L1,.28,.34,MW,L1/2,0,0);
  const eg=new T.Group();eg.position.x=L1;ug.add(eg);cy(eg,.24,.52,MD,0,0,0,'z');bx(eg,L2,.22,.26,MW,L2/2,0,0);cy(eg,.2,.1,MA,L2/2,.14,0,'x');
  const wg=new T.Group();wg.position.x=L2;eg.add(wg);cy(wg,.17,.42,MD,0,0,0,'z');cy(wg,.15,.1,MA,.12,0,0,'x');bx(wg,.1,.2,.8,MD,.2,0,0);
  const fl=bx(wg,.44,.12,.08,MG,.34,0,0),fr=bx(wg,.44,.12,.08,MG,.34,0,0);
  for(const a of[aA,aB])bx(g,1.3,.12,1.3,MS,RX+R0*Math.cos(a),.06,-R0*Math.sin(a));
  const b=mkBox(g);
  const KF=[[0,aA,1.8],[1.2,aA,.82],[1.7,aA,.82],[2.5,aA,1.8],[4.2,aB,1.8],[5,aB,.82],[5.4,aB,.82],[6.2,aB,1.8],[8,aA,1.8]];
  return t=>{const c=t%8;let i=0;while(KF[i+1][0]<=c)i++;const A=KF[i],Z=KF[i+1],k=ss((c-A[0])/(Z[0]-A[0])),a=A[1]+(Z[1]-A[1])*k,y=A[2]+(Z[2]-A[2])*k;
   const wy=y+LT-SY,d=Math.min(Math.hypot(R0,wy),L1+L2-.02),al=Math.acos((L1*L1+d*d-L2*L2)/(2*L1*d)),be=Math.acos((L1*L1+L2*L2-d*d)/(2*L1*L2)),t1=Math.atan2(wy,R0)+al,t2=-(PI-be);
   tur.rotation.y=a;ug.rotation.z=t1;eg.rotation.z=t2;wg.rotation.z=-PI/2-t1-t2;
   const gr=c<5?ss((c-1.2)/.5):1-ss((c-5)/.4),gz=.66-.19*gr;fl.position.z=gz;fr.position.z=-gz;
   const carry=c>=1.7&&c<5,aa=carry?a:c<1.7||c>=7?aA:aB;
   b.position.set(RX+R0*Math.cos(aa),carry?y-.7:.12,-R0*Math.sin(aa));b.rotation.y=aa;b.scale.setScalar(c>=6.4&&c<7?1-ss((c-6.4)/.4):c>=7?ss((c-7)/.4):1)}};
 /* 3. QUÉT QR: cổng quét, đầu quét laser đỏ quét nhãn QR trên nắp hộp */
 B.qr=g=>{
  bx(g,2.8,.22,2.2,MG,0,.11,0);bx(g,2.2,.04,1.6,MS,0,.24,0);ao(g,0,0,3.8,3.1,.35);mkBox(g).position.set(0,.26,0);
  const X=.17;for(const z of[-1.05,1.05])bx(g,.2,2.2,.2,MW,X,1.1,z);bx(g,.24,.22,2.3,MW,X,2.22,0);bx(g,.26,.06,2.3,MA,X,2.1,0);
  const h=new T.Group();h.position.set(X,1.86,0);g.add(h);bx(h,.5,.3,.5,MD,0,0,0);bx(h,.2,.3,.3,MD,0,.28,0);cy(h,.13,.05,MR,0,-.16,0);
  const cone=new T.Mesh(new T.ConeGeometry(.5,.74,24,1,true),new T.MeshBasicMaterial({color:0xff3b30,transparent:true,opacity:.2,side:T.DoubleSide,depthWrite:false,blending:T.AdditiveBlending}));cone.position.set(X,1.33,0);g.add(cone);
  const ln=bx(g,.8,.012,.02,MR,X,.968,0);ln.castShadow=false;
  return t=>{const z=Math.sin(t*2.2)*.34;h.position.z=z;cone.position.z=z;ln.position.z=z}};
 /* 4. BĂNG CHUYỀN: khung đỡ, con lăn, mặt băng chuyển động */
 B.conveyor=g=>{
  const BT=cv(64,64,x=>{x.fillStyle='#454c56';x.fillRect(0,0,64,64);x.fillStyle='#5a626d';for(let i=0;i<64;i+=16)x.fillRect(i,0,5,64)});BT.wrapS=BT.wrapT=T.RepeatWrapping;BT.repeat.set(10,1);
  const mb=M(0xffffff,.8,0,{map:BT}),mk=M(0x454c56,.8,0);
  ao(g,0,0,7.6,2.6,.4);mesh(g,new T.BoxGeometry(6.2,.1,1.5),[mk,mk,mb,mk,mk,mk],0,.7,0);
  for(const z of[-.85,.85]){bx(g,6.5,.3,.12,MG,0,.58,z);for(const x of[-2.8,0,2.8])bx(g,.14,.5,.12,MG,x,.25,z)}
  const ro=[],rl=(r,l,x,y)=>{const o=mesh(g,new T.CylinderGeometry(r,r,l,24).rotateX(PI/2),MS,x,y,0);ro.push(o)};for(const x of[-3.1,3.1])rl(.22,1.6,x,.62);for(let i=0;i<7;i++)rl(.09,1.5,-2.6+i*.87,.5);
  const b=mkBox(g);
  return t=>{BT.offset.x=-t*.18;for(const r of ro)r.rotation.z=-t*2.2;const c=t%6.4,x=-3.4+c*1.06;b.position.set(x,.75,0);b.scale.setScalar(.2+.8*Math.min(sg(c,0,.7),1-sg(c,5.7,6.4)))}};
 /* 5. KIỂM TRA LỖI: cổng quét, mặt phẳng quét xanh, 4 điểm góc nhấp nháy */
 B.detect=g=>{
  bx(g,2.4,.16,2.4,MG,0,.08,0);bx(g,2.2,.04,2.2,MS,0,.18,0);ao(g,0,0,3.4,3.4,.35);const b=mkBox(g);b.position.y=.2;
  for(const x of[-1.45,1.45])bx(g,.2,2.1,.2,MW,x,1.05,0);bx(g,3.1,.22,.3,MW,0,2.12,0);bx(g,3.1,.05,.32,MA,0,2,0);
  const bar=bx(g,.3,.4,.9,MD,0,1.8,0);cy(bar,.1,.04,MR,0,-.22,0);
  const pl=new T.Mesh(new T.PlaneGeometry(.98,.86),new T.MeshBasicMaterial({color:0x2fe08a,transparent:true,opacity:.32,side:T.DoubleSide,depthWrite:false,blending:T.AdditiveBlending}));pl.rotation.y=PI/2;pl.position.y=.63;g.add(pl);
  const dots=[];for(const[x,z]of[[-.46,-.46],[.46,-.46],[.46,.46],[-.46,.46]]){const d=new T.Mesh(new T.SphereGeometry(.09,16,16),new T.MeshBasicMaterial({color:0xffb020}));d.position.set(x,.94,z);g.add(d);dots.push(d)}
  return t=>{const x=Math.sin(t*1.8)*.5;pl.position.x=x;bar.position.x=x;dots.forEach((d,i)=>{const p=Math.max(0,Math.sin(t*3.2-i*1.2));d.scale.setScalar(.7+.9*p);d.material.color.setHex(p>.5?0xffd23f:0xffa020)})}};
 /* 6. THẢ VÀO BÃI: ba bãi A, B, C; bãi đang chọn sáng lên */
 B.drop=g=>{
  const at={A:-1.55,B:0,C:1.55},x0=at[data.area];
  for(const n in at){const on=n===data.area,t=cv(128,128,x=>{x.fillStyle=on?'#17a05d':'#c5ccd5';x.fillRect(0,0,128,128);x.fillStyle=on?'#fff':'#5d6672';x.font='700 84px sans-serif';x.textAlign='center';x.textBaseline='middle';x.fillText(n,64,70)});
   const m=on?M(0x17a05d,.5,.05):MS;mesh(g,new T.BoxGeometry(1.35,.14,2.1),m,at[n],.07,.15);const p=new T.Mesh(new T.PlaneGeometry(.6,.6),new T.MeshBasicMaterial({map:t}));p.rotation.x=-PI/2;p.position.set(at[n],.146,.85);g.add(p);ao(g,at[n],.15,2,2.8,.3)}
  if(x0===undefined)return()=>{};
  const b=mkBox(g),h=new T.Group();g.add(h);cy(h,.12,1.2,MW,0,1.5,0);bx(h,.3,.24,1.15,MD,0,.84,0);cy(h,.16,.1,MA,0,1.02,0);
  const l=bx(h,.44,.5,.08,MG,0,.52,0),r=bx(h,.44,.5,.08,MG,0,.52,0);
  return t=>{const c=t%5,d=1-sg(c,.3,1.7),op=sg(c,1.8,2.2),y=.14+1.3*d;b.position.set(x0,y,-.15);h.position.set(x0,c<2.2?y:.14+1.5*sg(c,2.3,3.4),-.15);const z=.47+.16*op;l.position.z=z;r.position.z=-z}};
 /* Kết quả: huy hiệu đạt / cần kiểm tra lại */
 B.output=g=>{
  const ok=data.ok,col=ok?0x17a05d:0xd93a3a;
  bx(g,1.8,.16,1.8,MS,0,.08,0);ao(g,0,0,3.2,3.2,.4);const b=mkBox(g);b.position.y=.16;
  const tx=cv(128,128,x=>{x.fillStyle=ok?'#17a05d':'#d93a3a';x.fillRect(0,0,128,128);x.strokeStyle='#fff';x.lineWidth=14;x.lineCap='round';x.lineJoin='round';x.beginPath();if(ok){x.moveTo(34,66);x.lineTo(56,88);x.lineTo(94,42)}else{x.moveTo(40,40);x.lineTo(88,88);x.moveTo(88,40);x.lineTo(40,88)}x.stroke()});
  tx.center.set(.5,.5);tx.rotation=Math.PI/2; /* nắp hình trụ xoay UV 90° → xoay lại để dấu ✓/✕ đứng thẳng */
  const dc=new T.Group();dc.position.y=1.9;dc.rotation.y=Math.atan2(cam.position.x,cam.position.z); /* mặt biểu tượng hướng trực diện về camera, vẫn thẳng đứng */g.add(dc);const d=mesh(dc,new T.CylinderGeometry(.62,.62,.14,48),[M(col,.35,.1,{emissive:col,emissiveIntensity:.15}),M(0xffffff,.4,0,{map:tx}),M(col,.35,.1)],0,0,0);d.rotation.x=PI/2;
  const ring=mesh(dc,new T.TorusGeometry(.78,.03,12,64),M(col,.4,.1,{emissive:col,emissiveIntensity:.4}),0,0,0);
  return t=>{dc.position.y=1.9+Math.sin(t*1.6)*.07;ring.scale.setScalar(1+.06*Math.sin(t*3));b.rotation.y=t*.4}};
 /* Chuyển cảnh mượt (mờ + thu nhẹ), vòng lặp vẽ */
 let cur=null,upd=null,grp=null,t0=0,busy=0;
 host.prepend(C);
 function fit(){if(!host.clientWidth)return;R.setPixelRatio(Math.min(window.devicePixelRatio||1,2));R.setSize(host.clientWidth,host.clientHeight,false);cam.aspect=host.clientWidth/host.clientHeight;cam.updateProjectionMatrix()}
 function build(k){if(grp)sc.remove(grp);grp=new T.Group();grp.scale.setScalar(k==='conveyor'||k==='drop'?.8:1);sc.add(grp);upd=B[k](grp);t0=performance.now();fit()}
 function show(k){const key=k==='output'?k+data.ok:k==='drop'?k+data.area:k;if(key===cur)return;const first=cur===null;cur=key;clearTimeout(busy);
  if(first){build(k);return}C.classList.add('out');busy=setTimeout(()=>{build(k);C.classList.remove('out')},260)}
 const still=matchMedia('(prefers-reduced-motion:reduce)').matches;
 (function loop(){requestAnimationFrame(loop);if(!upd||!host.offsetParent)return;upd(still?1.7:(performance.now()-t0)/1000);R.render(sc,cam)})();
 new ResizeObserver(fit).observe(host);
 return{show};
}
