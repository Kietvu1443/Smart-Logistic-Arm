import {applyLanguage, t} from '/i18n.js';

const byId = id => document.getElementById(id);
const token = document.querySelector('meta[name="hmi-token"]').content;
const client = crypto.randomUUID();
const sliders = Array.from({length: 6}, (_, i) => byId(`servo${i}`));
const jogLimits = [[0, 180], [0, 180], [0, 180], [0, 180], [0, 180], [70, 105]];
const LAYOUT_KEY = 'kilo-arm.unified-hmi.layout.v1';

let armStatus = {};
let scaleStatus = {};
let visionStatus = {};
let opsStatus = {};
let scenarioEntries = [];
let activeFilename = '';
let script = {version: '2.0', name: 'New_Scenario', steps: [], step_labels: [], commissioning_waypoints: []};
let dirty = false;
let busy = false;
let syncedOnce = false;
let home = null;
let homeEdit = null;
let transition = null;
let transitionEdit = null;
let previewTimer = null;
let previewIdx = -1;
let serialLogs = [];
let lastLogId = 0;
let lastArbiterId = 0;
let logPaused = false;
let lastErrCount = 0;
let ackErrCount = 0;
let unreadErr = false;
let heartbeatWorker = null;
let activeWorkspace = 'operations';
let discoveredPorts = [];
let simulatorAvailable = false;
let profileState = null;
let profileHydrated = false;
let wasArmPending = false;
let lastApplyJobState = 'idle';

function note(msg) {
    byId('globalMessage').textContent = msg || '';
}

async function post(path, data = {}, timeout = 1500) {
    const resp = await fetch(path, {
        method: 'POST',
        headers: {'Content-Type': 'application/json', 'X-HMI-Token': token, 'X-HMI-Client': client},
        body: JSON.stringify(data),
        signal: AbortSignal.timeout(timeout),
    });
    const res = await resp.json();
    if (!resp.ok) throw new Error(res.error || `HTTP ${resp.status}`);
    return res;
}

function badgeClass(prov) {
    if (prov === 'REAL') return 'badge badge-real';
    if (prov === 'SIMULATED') return 'badge badge-sim';
    return 'badge badge-disconnected';
}

function setBadge(id, text, cls) {
    const el = byId(id);
    if (!el) return;
    el.textContent = text;
    el.className = cls;
}

// ---- Layout, Theme, Language Persistence ----
function applyDisclosure(toggleId, drawerId, caretId, open) {
    const btn = byId(toggleId);
    const drawer = byId(drawerId);
    const caret = byId(caretId);
    if (drawer) drawer.hidden = !open;
    if (btn) btn.setAttribute('aria-expanded', String(Boolean(open)));
    if (caret) caret.textContent = open ? '▾' : '▸';
}

function updateDockToggleLabel() {
    const btn = byId('dockCollapseBtn');
    const dock = byId('monitorDock');
    if (btn && dock) btn.textContent = dock.classList.contains('collapsed') ? '▲' : '▼';
}

function loadLayout() {
    const defaults = {
        schemaVersion: 2,
        theme: 'dark',
        lang: 'en',
        leftW: 270,
        rightW: 360,
        dockH: 190,
        leftCollapsed: false,
        rightCollapsed: false,
        dockCollapsed: true,
        dockUserSet: false,
        visionCapOpen: false,
        cam1AdvOpen: false,
        cam2AdvOpen: false,
        trackLossGraceMs: 1000,
    };
    let cfg = {...defaults};
    let migrated = false;
    try {
        const raw = localStorage.getItem(LAYOUT_KEY);
        if (raw) {
            const parsed = JSON.parse(raw);
            if (!parsed.schemaVersion || Number(parsed.schemaVersion) < 2) {
                cfg = {
                    ...defaults,
                    ...parsed,
                    schemaVersion: 2,
                    dockCollapsed: true,
                    dockUserSet: false,
                };
                migrated = true;
            } else {
                cfg = {...defaults, ...parsed};
            }
        }
    } catch (_) {}
    document.documentElement.dataset.theme = cfg.theme;
    document.documentElement.lang = cfg.lang;
    applyLanguage(cfg.lang);
    byId('paneLeft').style.flexBasis = `${cfg.leftW}px`;
    byId('paneRight').style.flexBasis = `${cfg.rightW}px`;
    document.documentElement.style.setProperty('--dock-h', `${cfg.dockH}px`);
    byId('paneLeft').classList.toggle('collapsed', Boolean(cfg.leftCollapsed));
    byId('paneRight').classList.toggle('collapsed', Boolean(cfg.rightCollapsed));
    byId('monitorDock').classList.toggle('collapsed', Boolean(cfg.dockCollapsed));
    updateDockToggleLabel();
    applyDisclosure('visionCapToggle', 'visionCapDrawer', 'visionCapCaret', Boolean(cfg.visionCapOpen));
    applyDisclosure('cam1AdvToggle', 'cam1AdvDrawer', 'cam1AdvCaret', Boolean(cfg.cam1AdvOpen));
    applyDisclosure('cam2AdvToggle', 'cam2AdvDrawer', 'cam2AdvCaret', Boolean(cfg.cam2AdvOpen));
    const graceIn = byId('cam1TrackLossGraceMs');
    if (graceIn) graceIn.value = String(cfg.trackLossGraceMs ?? 1000);
    if (migrated) {
        try { localStorage.setItem(LAYOUT_KEY, JSON.stringify(cfg)); } catch (_) {}
    }
    return cfg;
}

let layoutCfg = loadLayout();
function saveLayout() {
    try { localStorage.setItem(LAYOUT_KEY, JSON.stringify(layoutCfg)); } catch (_) {}
}

byId('themeToggle').addEventListener('click', () => {
    layoutCfg.theme = layoutCfg.theme === 'dark' ? 'light' : 'dark';
    document.documentElement.dataset.theme = layoutCfg.theme;
    saveLayout();
    savePreferences({ui: {theme: layoutCfg.theme}});
});

byId('langToggle').addEventListener('click', () => {
    layoutCfg.lang = layoutCfg.lang === 'en' ? 'vi' : 'en';
    document.documentElement.lang = layoutCfg.lang;
    applyLanguage(layoutCfg.lang);
    saveLayout();
    savePreferences({ui: {lang: layoutCfg.lang}});
    if (typeof renderVision === 'function') renderVision();
});

for (const btn of document.querySelectorAll('.collapse-btn')) {
    btn.addEventListener('click', () => {
        const id = btn.dataset.pane;
        const pane = byId(id);
        const collapsed = pane.classList.toggle('collapsed');
        if (id === 'paneLeft') layoutCfg.leftCollapsed = collapsed;
        if (id === 'paneRight') layoutCfg.rightCollapsed = collapsed;
        saveLayout();
    });
}

byId('dockCollapseBtn').addEventListener('click', () => {
    const collapsed = byId('monitorDock').classList.toggle('collapsed');
    layoutCfg.dockCollapsed = collapsed;
    layoutCfg.dockUserSet = true;
    updateDockToggleLabel();
    if (!collapsed) {
        unreadErr = false;
        ackErrCount = lastErrCount;
        renderLogs();
    }
    saveLayout();
});

const visionCapToggle = byId('visionCapToggle');
if (visionCapToggle) {
    visionCapToggle.addEventListener('click', () => {
        layoutCfg.visionCapOpen = !layoutCfg.visionCapOpen;
        applyDisclosure('visionCapToggle', 'visionCapDrawer', 'visionCapCaret', layoutCfg.visionCapOpen);
        saveLayout();
    });
}
for (const [key, toggleId, drawerId, caretId] of [
    ['cam1AdvOpen', 'cam1AdvToggle', 'cam1AdvDrawer', 'cam1AdvCaret'],
    ['cam2AdvOpen', 'cam2AdvToggle', 'cam2AdvDrawer', 'cam2AdvCaret'],
]) {
    const btn = byId(toggleId);
    if (btn) {
        btn.addEventListener('click', () => {
            layoutCfg[key] = !layoutCfg[key];
            applyDisclosure(toggleId, drawerId, caretId, layoutCfg[key]);
            saveLayout();
        });
    }
}
const cam1GraceInput = byId('cam1TrackLossGraceMs');
if (cam1GraceInput) {
    cam1GraceInput.addEventListener('change', () => {
        const val = Math.max(0, Math.min(10000, Math.round(Number(cam1GraceInput.value) || 0)));
        cam1GraceInput.value = String(val);
        layoutCfg.trackLossGraceMs = val;
        saveLayout();
        if (typeof renderVision === 'function') renderVision();
    });
}

function setupResizer(handleId, onDrag) {
    const el = byId(handleId);
    el.addEventListener('mousedown', e => {
        e.preventDefault();
        const move = ev => onDrag(ev);
        const up = () => {
            window.removeEventListener('mousemove', move);
            window.removeEventListener('mouseup', up);
            saveLayout();
        };
        window.addEventListener('mousemove', move);
        window.addEventListener('mouseup', up);
    });
}

setupResizer('resizeLeft', ev => {
    const rect = byId('teachingIde').getBoundingClientRect();
    const w = Math.max(180, Math.min(440, ev.clientX - rect.left));
    layoutCfg.leftW = w;
    layoutCfg.leftCollapsed = false;
    byId('paneLeft').classList.remove('collapsed');
    byId('paneLeft').style.flexBasis = `${w}px`;
});

setupResizer('resizeRight', ev => {
    const rect = byId('teachingIde').getBoundingClientRect();
    const w = Math.max(240, Math.min(540, rect.right - ev.clientX));
    layoutCfg.rightW = w;
    layoutCfg.rightCollapsed = false;
    byId('paneRight').classList.remove('collapsed');
    byId('paneRight').style.flexBasis = `${w}px`;
});

setupResizer('monitorResizeHandle', ev => {
    const h = Math.max(80, Math.min(420, window.innerHeight - ev.clientY));
    layoutCfg.dockH = h;
    layoutCfg.dockCollapsed = false;
    layoutCfg.dockUserSet = true;
    byId('monitorDock').classList.remove('collapsed');
    updateDockToggleLabel();
    unreadErr = false;
    ackErrCount = lastErrCount;
    renderLogs();
    document.documentElement.style.setProperty('--dock-h', `${h}px`);
});

// ---- Workspace Navigation ----
function switchWorkspace(ws, persist = true) {
    activeWorkspace = ws;
    for (const pill of document.querySelectorAll('.ws-pill')) {
        pill.classList.toggle('active', pill.dataset.workspace === ws);
    }
    for (const sec of document.querySelectorAll('.workspace')) {
        sec.classList.toggle('active', sec.id === `ws-${ws}`);
    }
    if (persist && profileHydrated) {
        savePreferences({ui: {active_workspace: ws}});
    }
    if (typeof syncVisionStreams === 'function') syncVisionStreams();
    if (ws === 'vision') {
        if (!cameraRegistry.discovered && typeof refreshCameraRegistry === 'function') {
            refreshCameraRegistry(true);
        } else if (typeof refreshVision === 'function') {
            refreshVision(true);
        }
    }
}

for (const pill of document.querySelectorAll('.ws-pill')) {
    pill.addEventListener('click', () => switchWorkspace(pill.dataset.workspace));
}

// ---- Global Software STOP ----
byId('globalStop').addEventListener('click', async () => {
    try {
        armStatus = await post('/api/control/stop', {}, 650);
        await refreshOperations();
        renderAll();
        note('Software STOP issued.');
    } catch (err) {
        note(`Software STOP: ${err.message}`);
    }
});

// ---- Arm / Teaching / Hardware ----
function targets() { return sliders.map(s => Number(s.value)); }
function setTargets(angles) {
    if (!Array.isArray(angles) || angles.length !== 6) return;
    angles.forEach((a, i) => {
        sliders[i].value = a;
        byId(`value${i}`).textContent = `${a}°`;
    });
}

function activeSingleJoint() {
    if (typeof armStatus.outputs === 'string' && armStatus.outputs.startsWith('PHYSICAL_SINGLE_')) {
        const j = Number(armStatus.outputs.slice(-1));
        return Number.isInteger(j) && j >= 0 && j <= 5 ? j : null;
    }
    return null;
}

function isCalibrateJ5() {
    return armStatus.outputs === 'PHYSICAL_CALIBRATE_5';
}

async function controlAction(op, data = {}) {
    if (busy && op !== 'stop') return;
    busy = true;
    try {
        note('');
        armStatus = await post(`/api/control/${op}`, data, 1500);
        if (armStatus.error) note(armStatus.error);
    } catch (err) {
        note(err.message);
    } finally {
        busy = false;
        renderArm();
        refreshProfile();
    }
}

let calJ5Angle = null;

function renderArm() {
    if (!armStatus.fresh) syncedOnce = false;
    else if (!syncedOnce && Array.isArray(armStatus.angles)) {
        setTargets(armStatus.angles);
        syncedOnce = true;
    }

    const connected = Boolean(armStatus.owns && armStatus.fresh);
    const ready = connected && !armStatus.pending && !busy && armStatus.state === 'READY';
    const disarmed = connected && !armStatus.pending && !busy && armStatus.state === 'DISARMED';
    const stationary = !armStatus.motion || armStatus.motion.phase === 'IDLE';
    const inhibited = !armStatus.outputs || armStatus.outputs === 'INHIBITED';
    const phys = Boolean(armStatus.allow_physical);
    const singleJ = activeSingleJoint();
    const calJ5 = isCalibrateJ5();
    if (!calJ5) calJ5Angle = null;

    const owner = armStatus.arbiter?.owner || 'OFFLINE';
    setBadge('topOwnerBadge', `OWNER: ${owner}`, owner === 'FAULT_STOP' ? 'badge badge-danger' : owner === 'OFFLINE' ? 'badge badge-disconnected' : 'badge badge-sim');
    const armProv = armStatus.provenance || 'DISCONNECTED';
    setBadge('topArmBadge', `ARM: ${armProv}`, badgeClass(armProv));
    byId('topArmState').textContent = armStatus.state || 'Disconnected';
    byId('topOutputs').textContent = armStatus.outputs || 'Unconfirmed';
    byId('topFault').textContent = armStatus.fault || 'NONE';
    byId('topHb').textContent = armStatus.heartbeat_age_ms != null ? `${armStatus.heartbeat_age_ms} ms` : '—';

    const selectedPort = byId('portSelect').value;
    const isSerialSel = Boolean(selectedPort && selectedPort !== 'simulator');
    byId('portSelect').disabled = busy || connected;
    byId('baudrate').disabled = busy || connected;
    byId('refreshPorts').disabled = busy || connected;
    byId('chkConfirmSerialConnect').disabled = busy || connected || !isSerialSel;
    byId('connectBtn').disabled = busy || connected || !selectedPort || (isSerialSel && !armStatus.serial_mode && !byId('chkConfirmSerialConnect').checked);
    byId('disconnectBtn').disabled = busy || !connected;
    byId('armVirtualBtn').disabled = busy || !disarmed;
    byId('resetFaultBtn').disabled = busy || !connected || armStatus.pending || armStatus.state !== 'FAULT';
    byId('syncSlidersBtn').disabled = !armStatus.fresh || !Array.isArray(armStatus.angles);
    byId('applyTargetBtn').disabled = !ready;
    byId('captureWaypoint').disabled = !ready;
    byId('runControllerBtn').disabled = !ready || calJ5 || !script.steps.length;

    if (Array.isArray(armStatus.limits) && armStatus.limits.length === 6) {
        jogLimits[5] = [...armStatus.limits[5]];
        byId('servo5').min = jogLimits[5][0];
        byId('servo5').max = jogLimits[5][1];
        byId('initPose5').min = jogLimits[5][0];
        byId('initPose5').max = jogLimits[5][1];
    }

    sliders.forEach((sl, idx) => {
        const locked = (singleJ !== null && idx !== singleJ) || (calJ5 && idx !== 5) || (calJ5 && idx === 5);
        sl.disabled = locked && !(calJ5 && idx === 5);
        // Calibrating J5: resync its target only when the commanded angle changes,
        // otherwise each 250 ms poll erases the nudge before Apply Target.
        const keepTarget = calJ5 && idx === 5 && calJ5Angle === armStatus.angles?.[5];
        if (locked && !keepTarget && Array.isArray(armStatus.angles)) {
            if (calJ5 && idx === 5) calJ5Angle = armStatus.angles[5];
            sl.value = armStatus.angles[idx];
            byId(`value${idx}`).textContent = `${armStatus.angles[idx]}°`;
        }
        byId(`commanded${idx}`).textContent = armStatus.angles ? `${armStatus.angles[idx]}°` : '—';
    });

    for (const btn of document.querySelectorAll('.nudge-btn')) {
        const idx = Number(btn.dataset.nudgeJoint);
        btn.disabled = (singleJ !== null && idx !== singleJ) || (calJ5 && idx !== 5);
    }

    const canJ5Mode = phys && disarmed && inhibited && stationary;
    const j5Select = byId('j5MotionMode');
    j5Select.disabled = !canJ5Mode;
    j5Select.title = canJ5Mode
        ? 'Switch J5 only between S-Curve (default) and Direct PWM (immediate, non-actuating)'
        : 'Requires disarmed, inhibited, and stationary state with --allow-physical';
    if (!busy && !armStatus.pending) j5Select.value = armStatus.direct_gripper ? 'direct' : 'scurve';
    setBadge(
        'j5MotionModeBadge',
        armStatus.direct_gripper ? 'Direct PWM' : 'S-Curve',
        armStatus.direct_gripper ? 'badge badge-warn' : 'badge badge-sim',
    );
    byId('j5MotionModeHint').textContent = !phys
        ? 'Requires --allow-physical (J5 only; J0–J4 stay S-Curve).'
        : !connected
            ? 'Connect controller to switch J5 mode (non-actuating).'
            : !canJ5Mode
                ? 'Disarm, inhibit & stop motion to switch J5 mode (non-actuating).'
                : 'J5 only (J0–J4 stay S-Curve). Switching sends COMMDIRECTGRIPPER without moving J5.';
    if (armStatus.j5_pulse) {
        byId('j5PulseRange').textContent = `${armStatus.j5_pulse.min_us}–${armStatus.j5_pulse.max_us} µs`;
    }

    const probeOk = Boolean(armStatus.probe?.ok);
    const mapReady = Array.isArray(armStatus.channel_map) && armStatus.channel_map.length === 6;
    const poseReady = Array.isArray(armStatus.pose_seeded) && armStatus.pose_seeded.length === 6;
    const j5LimOk = Boolean(armStatus.j5_limits_verified);
    const j5PoseOk = Boolean(armStatus.j5_pose_verified);
    const checksOk = byId('chkPhysicalReady').checked;
    const selJ = Number(byId('singleJointSelect').value);

    setBadge('probeStatus', armStatus.probe ? (probeOk ? `I2C OK (${armStatus.probe.address})` : 'I2C FAIL') : 'I2C unverified', probeOk ? 'badge badge-real' : 'badge badge-disconnected');
    setBadge('savedMapStatus', mapReady ? `Map: [${armStatus.channel_map.join(',')}]` : 'Map unset', mapReady ? 'badge badge-real' : 'badge badge-disconnected');
    setBadge('seedPoseStatus', poseReady ? `Pose: [${armStatus.pose_seeded.join(',')}]` : 'Pose not seeded', poseReady ? 'badge badge-real' : 'badge badge-disconnected');
    setBadge('j5LimitsStatus', j5LimOk ? 'J5 Limits: Physically verified' : 'J5 Limits: Accepted (unverified)', j5LimOk ? 'badge badge-real' : 'badge badge-warn');
    setBadge('j5PoseStatus', j5PoseOk ? 'J5 Position: Physically verified' : 'J5 Position: Unverified', j5PoseOk ? 'badge badge-real' : 'badge badge-warn');

    byId('probeI2c').disabled = !phys || !disarmed;
    byId('readPwmBtn').disabled = !phys || !connected;
    byId('applyMap').disabled = !phys || !disarmed || !byId('chkConfirmWiring').checked;
    byId('applyGripperLimits').disabled = !phys || !disarmed || !inhibited || !stationary;
    byId('applyJ5Pulse').disabled = !phys || !disarmed || !inhibited || !stationary;
    byId('verifyJ5Limits').disabled = !phys || !disarmed || !inhibited || !stationary || !probeOk || !mapReady || !byId('chkJ5LimitsVerified').checked;
    byId('seedPose').disabled = !phys || !disarmed || !inhibited || !stationary;
    byId('verifyJ5Pose').disabled = !phys || !disarmed || !inhibited || !stationary || !poseReady || !byId('chkJ5PoseVerified').checked;
    byId('authSingle').disabled = !phys || !disarmed || !probeOk || !mapReady || !poseReady || !checksOk || (selJ === 5 && !(j5LimOk && j5PoseOk));
    byId('authFull').disabled = !phys || !disarmed || !probeOk || !mapReady || !poseReady || !checksOk || !(j5LimOk && j5PoseOk);
    byId('authCalibrateJ5').disabled = !phys || !disarmed || !probeOk || !mapReady || !poseReady || !checksOk || !byId('chkCalibrateJ5Ready').checked;
    byId('inhibitOutputs').disabled = !phys || !connected || armStatus.pending || busy;

    if (armStatus.last_pwm) {
        const p = armStatus.last_pwm;
        byId('lastPwmReadout').textContent = `CH${p.channel}: on=${p.on} off=${p.off} prescale=${p.prescale}`;
    }

    const homeReady = ready && !calJ5 && armStatus.guarded && home !== null;
    byId('setHomeBtn').disabled = byId('returnHomeBtn').disabled = !homeReady;
    byId('homeConfirmBox').hidden = homeEdit === null;
    byId('homePoseReadout').textContent = home?.saved ? `[${home.angles.join(', ')}]` : 'Unset';
    byId('insertTransitionBtn').disabled = !transition?.saved || script.steps.length >= 30;
    byId('transitionConfirmBox').hidden = transitionEdit === null;
    byId('transitionPoseReadout').textContent = transition?.saved ? `[${transition.angles.join(', ')}]` : 'Unset';

    byId('teachingGateHint').textContent = armStatus.state === 'READY'
        ? `READY · ${armStatus.outputs}`
        : connected ? `State: ${armStatus.state}` : 'Connect controller in Hardware Setup.';

    if (armStatus.arbiter) {
        setBadge('hwArbiterOwner', armStatus.arbiter.owner, armStatus.arbiter.owner === 'FAULT_STOP' ? 'badge badge-danger' : 'badge badge-sim');
        const foundNames = discoveredPorts.map(p => p.device).join(', ');
        byId('arbiterDiag').textContent = `Discovered COM: [${foundNames}] | Locked: ${JSON.stringify(armStatus.arbiter.com_ports)} | Provenance: ${JSON.stringify(armStatus.arbiter.provenance)}`;
    }
    const canApplyProfile = phys && disarmed && inhibited && stationary && profileState?.apply_job?.state !== 'running';
    byId('applySavedProfileBtn').disabled = !canApplyProfile;
    byId('applySavedProfileBtn').title = canApplyProfile
        ? 'Read back firmware settings, skip matching values, and apply only differing non-actuating settings'
        : 'Requires --allow-physical while disarmed, inhibited, and stationary';
    renderProfile();
    renderSteps();
}

sliders.forEach((sl, idx) => {
    sl.addEventListener('input', () => { byId(`value${idx}`).textContent = `${sl.value}°`; });
});

for (const btn of document.querySelectorAll('.nudge-btn')) {
    btn.addEventListener('click', () => {
        const idx = Number(btn.dataset.nudgeJoint);
        const delta = Number(btn.dataset.nudgeDelta);
        const [lo, hi] = jogLimits[idx];
        const next = Math.max(lo, Math.min(hi, Number(sliders[idx].value) + delta));
        sliders[idx].value = next;
        byId(`value${idx}`).textContent = `${next}°`;
    });
}

byId('syncSlidersBtn').addEventListener('click', () => { if (armStatus.angles) setTargets(armStatus.angles); });
// J5 open/close presets: move only J5, and only while the controller accepts a target.
for (const btn of document.querySelectorAll('.j5-preset')) {
    btn.addEventListener('click', () => {
        if (byId('applyTargetBtn').disabled || !Array.isArray(armStatus.angles)) {
            note('Arm J5 first (state must be READY).');
            return;
        }
        setTargets(armStatus.angles.map((a, i) => (i === 5 ? Number(btn.dataset.j5Angle) : a)));
        byId('applyTargetBtn').click();
    });
}
byId('armVirtualBtn').addEventListener('click', () => controlAction('arm'));
byId('resetFaultBtn').addEventListener('click', () => controlAction('reset'));
byId('inhibitOutputs').addEventListener('click', () => controlAction('inhibit'));
byId('probeI2c').addEventListener('click', () => controlAction('probe'));
byId('readPwmBtn').addEventListener('click', () => controlAction('read-pwm', {channel: Number(byId('pwmChannel').value)}));
byId('loadDefaultMap').addEventListener('click', () => {
    [0, 1, 2, 3, 4, 5].forEach((ch, i) => { byId(`mapCh${i}`).value = String(ch); });
    byId('chkConfirmWiring').checked = false;
    renderArm();
});
byId('chkConfirmWiring').addEventListener('change', renderArm);
byId('chkPhysicalReady').addEventListener('change', renderArm);
byId('chkJ5LimitsVerified').addEventListener('change', renderArm);
byId('chkJ5PoseVerified').addEventListener('change', renderArm);
byId('chkCalibrateJ5Ready').addEventListener('change', renderArm);
byId('singleJointSelect').addEventListener('change', renderArm);

byId('applyMap').addEventListener('click', () => {
    const channels = [0, 1, 2, 3, 4, 5].map(i => byId(`mapCh${i}`).valueAsNumber);
    controlAction('set-map', {channels, confirmed_wiring: byId('chkConfirmWiring').checked});
});
byId('applyGripperLimits').addEventListener('click', () => {
    const lo = byId('limitMin5').valueAsNumber;
    const hi = byId('limitMax5').valueAsNumber;
    controlAction('set-limits', {limits: [[0, 180], [0, 180], [0, 180], [0, 180], [0, 180], [lo, hi]]});
});
byId('applyJ5Pulse').addEventListener('click', () => {
    controlAction('set-pulse', {joint: 5, min_us: byId('pulseMin5').valueAsNumber, max_us: byId('pulseMax5').valueAsNumber});
});
byId('verifyJ5Limits').addEventListener('click', () => {
    const p = armStatus.j5_pulse || {min_us: 500, max_us: 2500};
    controlAction('verify-j5-limits', {
        min_angle: jogLimits[5][0], max_angle: jogLimits[5][1], min_us: p.min_us, max_us: p.max_us,
        confirmed_mechanical_limits: byId('chkJ5LimitsVerified').checked,
    });
});
byId('seedPose').addEventListener('click', () => {
    const angles = [0, 1, 2, 3, 4, 5].map(i => byId(`initPose${i}`).valueAsNumber);
    controlAction('set-pose', {angles});
});
byId('verifyJ5Pose').addEventListener('click', () => {
    controlAction('verify-j5-pose', {angle: armStatus.pose_seeded?.[5], confirmed_physical_j5_pose: byId('chkJ5PoseVerified').checked});
});
byId('j5MotionMode').addEventListener('change', async () => {
    const sel = byId('j5MotionMode');
    const mode = sel.value;
    if (busy) {
        sel.value = armStatus.direct_gripper ? 'direct' : 'scurve';
        return;
    }
    await controlAction('set-direct-gripper', {mode});
    if (!armStatus.pending) {
        sel.value = armStatus.direct_gripper ? 'direct' : 'scurve';
    }
});

function physicalChecks() {
    const ok = byId('chkPhysicalReady').checked;
    return {
        power_isolation_verified: ok,
        power_loss_protection_verified: ok,
        no_estop_acknowledged: ok,
        arm1_conveyor_isolated: ok,
        unloaded_clear_workspace: ok,
    };
}
byId('authSingle').addEventListener('click', async () => {
    await controlAction('authorize-physical', {mode: 'single', joint: Number(byId('singleJointSelect').value), checks: physicalChecks()});
    if (armStatus.state === 'DISARMED' && !armStatus.pending) await controlAction('arm');
});
byId('authFull').addEventListener('click', async () => {
    await controlAction('authorize-physical', {mode: 'full', checks: physicalChecks()});
    if (armStatus.state === 'DISARMED' && !armStatus.pending) await controlAction('arm');
});
byId('authCalibrateJ5').addEventListener('click', async () => {
    await controlAction('authorize-physical', {mode: 'calibrate_j5', checks: physicalChecks(), calibration_acknowledged: byId('chkCalibrateJ5Ready').checked});
    if (armStatus.state === 'DISARMED' && !armStatus.pending) await controlAction('arm');
});

byId('applyTargetBtn').addEventListener('click', () => {
    const step = targets();
    if (isCalibrateJ5() && step[5] === armStatus.angles?.[5]) return; // already there: 0 deg jog is rejected
    const dur = byId('jogDuration').valueAsNumber || 1000;
    const doc = {version: '2.0', steps: [step], commissioning_waypoints: [{duration_ms: dur, delay_ms: 0}]};
    controlAction(armStatus.motion != null ? 'run-timed' : 'run', {scenario: doc});
});

// ---- Ports & Connect ----
async function refreshPorts(showNote = false) {
    try {
        const data = await post('/api/control/ports', {});
        const armSel = byId('portSelect');
        const scaleSel = byId('scalePort');
        const prevArm = armSel.value;
        const prevScale = scaleSel.value;
        discoveredPorts = Array.isArray(data.ports) ? data.ports : [];
        simulatorAvailable = Boolean(data.simulator_available);
        const lockedPorts = data.locked_ports || {};

        const armOpts = [];
        if (simulatorAvailable) {
            armOpts.push(new Option('Native Simulator', 'simulator'));
        }
        for (const p of discoveredPorts) {
            const usbWarn = p.is_esp32_native_usb ? ' (ESP32 native USB — use UART bridge)' : '';
            const lockNote = lockedPorts[p.device.toUpperCase()] === 'scale' ? ' [Locked by Scale]' : '';
            armOpts.push(new Option(`${p.device} — ${p.description}${usbWarn}${lockNote}`, p.device));
        }
        if (data.active_port && !discoveredPorts.some(p => p.device === data.active_port)) {
            armOpts.unshift(new Option(`${data.active_port} (configured)`, data.active_port));
        }
        const savedPort = profileState?.saved?.hardware?.port || data.saved_port;
        if (savedPort && !armOpts.some(o => o.value === savedPort)) {
            armOpts.push(new Option(`${savedPort} (saved — offline)`, savedPort));
        }
        if (!armOpts.length) {
            armOpts.push(new Option('No COM ports detected (Offline)', ''));
        }
        armSel.replaceChildren(...armOpts);
        if (prevArm && Array.from(armSel.options).some(o => o.value === prevArm)) {
            armSel.value = prevArm;
        } else if (data.active_port && Array.from(armSel.options).some(o => o.value === data.active_port)) {
            armSel.value = data.active_port;
        } else if (savedPort && Array.from(armSel.options).some(o => o.value === savedPort)) {
            armSel.value = savedPort;
        } else if (simulatorAvailable) {
            armSel.value = 'simulator';
        }
        const targetBaud = data.active_baudrate || profileState?.saved?.hardware?.baudrate || data.saved_baudrate;
        if (targetBaud) {
            byId('baudrate').value = String(targetBaud);
        }

        const scaleOpts = [new Option('Select COM port', '')];
        for (const p of discoveredPorts) {
            scaleOpts.push(new Option(`${p.device} — ${p.description}`, p.device));
        }
        scaleSel.replaceChildren(...scaleOpts);
        if (prevScale && Array.from(scaleSel.options).some(o => o.value === prevScale)) {
            scaleSel.value = prevScale;
        }

        const countText = discoveredPorts.length
            ? `Detected COM: ${discoveredPorts.length} (${discoveredPorts.map(p => p.device).join(', ')})`
            : 'Detected COM: 0';
        setBadge('discoveredPortsCount', countText, discoveredPorts.length ? 'badge badge-sim' : 'badge badge-disconnected');
        if (showNote) note(`Port scan complete: ${countText}.`);
        renderArm();
    } catch (err) {
        note(`Port scan failed: ${err.message}`);
    }
}

function startHeartbeat() {
    if (heartbeatWorker) heartbeatWorker.terminate();
    heartbeatWorker = new Worker('/keepalive-worker.js');
    heartbeatWorker.onmessage = ev => {
        const msg = ev.data || {};
        if (msg.type === 'status') {
            armStatus = msg.status;
            renderArm();
        }
    };
    heartbeatWorker.postMessage({type: 'start', token, client});
}

function stopHeartbeat() {
    if (heartbeatWorker) {
        heartbeatWorker.terminate();
        heartbeatWorker = null;
    }
}

byId('refreshPorts').addEventListener('click', () => refreshPorts(true));
byId('portSelect').addEventListener('change', () => {
    const val = byId('portSelect').value;
    if (profileHydrated && val && val !== 'simulator') {
        savePreferences({port: val});
    }
    renderArm();
});
byId('baudrate').addEventListener('change', () => {
    if (profileHydrated) {
        savePreferences({baudrate: Number(byId('baudrate').value)});
    }
});
byId('chkConfirmSerialConnect').addEventListener('change', renderArm);
byId('connectBtn').addEventListener('click', async () => {
    const selected = byId('portSelect').value;
    const payload = selected === 'simulator'
        ? {mode: 'simulator'}
        : {
            mode: 'serial',
            port: selected,
            baudrate: Number(byId('baudrate').value),
            confirm_serial_connect: byId('chkConfirmSerialConnect').checked,
        };
    await controlAction('connect', payload);
    if (armStatus.owns) {
        startHeartbeat();
        await refreshProfile();
    }
});
byId('disconnectBtn').addEventListener('click', async () => {
    stopHeartbeat();
    await controlAction('disconnect', {});
    byId('chkConfirmSerialConnect').checked = false;
    await refreshPorts(false);
});

// ---- Home & Transition ----
async function refreshHomeTransition() {
    try { ({home} = await post('/api/control/get-home', {})); } catch (_) {}
    try { ({transition} = await post('/api/control/get-transition', {})); } catch (_) {}
    renderArm();
}
byId('setHomeBtn').addEventListener('click', () => {
    homeEdit = {angles: targets(), confirmed: true, previous: home?.saved ? home.angles : null};
    renderArm();
});
byId('cancelHomeBtn').addEventListener('click', () => { homeEdit = null; renderArm(); });
byId('confirmHomeBtn').addEventListener('click', async () => {
    try { ({home} = await post('/api/control/set-home', homeEdit)); homeEdit = null; note('Home saved.'); }
    catch (err) { note(err.message); }
    renderArm();
});
byId('returnHomeBtn').addEventListener('click', () => controlAction('return-home'));

byId('setTransitionBtn').addEventListener('click', () => {
    transitionEdit = {angles: targets(), confirmed: true, previous: transition?.saved ? transition.angles : null};
    renderArm();
});
byId('cancelTransitionBtn').addEventListener('click', () => { transitionEdit = null; renderArm(); });
byId('confirmTransitionBtn').addEventListener('click', async () => {
    try { ({transition} = await post('/api/control/set-transition', transitionEdit)); transitionEdit = null; note('Transition saved.'); }
    catch (err) { note(err.message); }
    renderArm();
});
byId('insertTransitionBtn').addEventListener('click', () => {
    if (transition?.saved) addStep(transition.angles, 'Transition');
});

// ---- Scenario Folder Store & Sequencer ----
function markDirty(val = true) {
    dirty = val;
    setBadge('saveStatus', dirty ? 'Unsaved' : 'Saved', dirty ? 'badge badge-warn' : 'badge badge-real');
    if (!byId('rawJsonDrawer').hidden) syncRawFromScript();
}

function normalizeScript(doc) {
    const steps = Array.isArray(doc.steps) ? doc.steps.map(s => s.map(Number)) : [];
    const labels = Array.isArray(doc.step_labels) && doc.step_labels.length === steps.length
        ? [...doc.step_labels]
        : steps.map((_, i) => `Step ${i + 1}`);
    const wps = Array.isArray(doc.commissioning_waypoints) && doc.commissioning_waypoints.length === steps.length
        ? doc.commissioning_waypoints.map(w => ({duration_ms: Number(w.duration_ms || 1000), delay_ms: Number(w.delay_ms ?? 120)}))
        : steps.map(() => ({duration_ms: 1000, delay_ms: 120}));
    return {version: '2.0', name: doc.name || 'New_Scenario', steps, step_labels: labels, commissioning_waypoints: wps};
}

function buildScenarioPayload() {
    const name = byId('scenarioName').value.trim() || 'New_Scenario';
    return {
        version: '2.0',
        name,
        steps: script.steps,
        step_labels: script.step_labels,
        commissioning_waypoints: script.commissioning_waypoints,
    };
}

function addStep(angles, label = '') {
    if (script.steps.length >= 30) return note('Max 30 steps.');
    script.steps.push([...angles]);
    script.step_labels.push(label || `Step ${script.steps.length}`);
    script.commissioning_waypoints.push({duration_ms: 1000, delay_ms: 120});
    markDirty(true);
    renderSteps();
}

function renderScenarioList() {
    const list = byId('scenarioFilesList');
    list.replaceChildren(...scenarioEntries.map(e => {
        const div = document.createElement('div');
        div.className = `scenario-list-item ${e.filename === activeFilename ? 'active' : ''}`;
        div.innerHTML = `<span>${e.name}</span><span class="note mono">${e.steps_count}</span>`;
        div.addEventListener('click', () => loadScenarioFile(e.filename));
        return div;
    }));
}

async function refreshScenarioList() {
    try {
        const res = await post('/api/scenarios/list', {});
        scenarioEntries = res.entries || [];
        renderScenarioList();
    } catch (_) {}
}

async function loadScenarioFile(filename) {
    try {
        const res = await post('/api/scenarios/read', {filename});
        activeFilename = res.filename;
        script = normalizeScript(res.scenario);
        byId('scenarioName').value = script.name;
        markDirty(false);
        renderScenarioList();
        renderSteps();
    } catch (err) { note(err.message); }
}

async function saveCurrentScenario() {
    try {
        const payload = buildScenarioPayload();
        const res = await post('/api/scenarios/save', {filename: payload.name, scenario: payload, overwrite: true});
        activeFilename = res.filename;
        scenarioEntries = res.entries || [];
        markDirty(false);
        renderScenarioList();
        note(`Saved ${res.filename}`);
    } catch (err) { note(err.message); }
}

function renderSteps() {
    const tbody = byId('stepTableBody');
    const ready = Boolean(armStatus.owns && armStatus.fresh && !armStatus.pending && armStatus.state === 'READY');
    tbody.replaceChildren(...script.steps.map((step, i) => {
        const tr = document.createElement('tr');
        const wp = script.commissioning_waypoints[i] || {duration_ms: 1000, delay_ms: 120};
        const lbl = script.step_labels[i] ?? `Step ${i + 1}`;
        tr.innerHTML = `
            <td class="mono">${i + 1}${previewIdx === i ? '▶' : ''}</td>
            <td><input class="hmi-input label-cell" value="${lbl.replace(/"/g, '&quot;')}"></td>
            ${step.map((ang, j) => `<td><input class="hmi-input angle-cell" type="number" min="0" max="180" data-j="${j}" value="${ang}"></td>`).join('')}
            <td><input class="hmi-input timing-cell" type="number" min="100" max="10000" data-t="dur" value="${wp.duration_ms}"></td>
            <td><input class="hmi-input timing-cell" type="number" min="0" max="10000" data-t="del" value="${wp.delay_ms}"></td>
            <td class="row" style="gap:3px;">
                <button class="btn btn-sm step-run" ${ready ? '' : 'disabled'} title="Run step">▶</button>
                <button class="btn btn-sm step-up" ${i === 0 ? 'disabled' : ''}>↑</button>
                <button class="btn btn-sm step-dn" ${i === script.steps.length - 1 ? 'disabled' : ''}>↓</button>
                <button class="btn btn-sm step-del">✕</button>
            </td>
        `;
        tr.querySelector('.label-cell').addEventListener('change', ev => { script.step_labels[i] = ev.target.value; markDirty(true); });
        for (const inp of tr.querySelectorAll('.angle-cell')) {
            inp.addEventListener('change', ev => {
                script.steps[i][Number(ev.target.dataset.j)] = Number(ev.target.value);
                markDirty(true);
            });
        }
        tr.querySelector('[data-t="dur"]').addEventListener('change', ev => { script.commissioning_waypoints[i].duration_ms = Number(ev.target.value); markDirty(true); });
        tr.querySelector('[data-t="del"]').addEventListener('change', ev => { script.commissioning_waypoints[i].delay_ms = Number(ev.target.value); markDirty(true); });
        tr.querySelector('.step-run').addEventListener('click', () => {
            const doc = {version: '2.0', steps: [script.steps[i]], commissioning_waypoints: [script.commissioning_waypoints[i]]};
            controlAction(armStatus.motion != null ? 'run-timed' : 'run', {scenario: doc});
        });
        tr.querySelector('.step-up').addEventListener('click', () => {
            [script.steps[i - 1], script.steps[i]] = [script.steps[i], script.steps[i - 1]];
            [script.step_labels[i - 1], script.step_labels[i]] = [script.step_labels[i], script.step_labels[i - 1]];
            [script.commissioning_waypoints[i - 1], script.commissioning_waypoints[i]] = [script.commissioning_waypoints[i], script.commissioning_waypoints[i - 1]];
            markDirty(true); renderSteps();
        });
        tr.querySelector('.step-dn').addEventListener('click', () => {
            [script.steps[i + 1], script.steps[i]] = [script.steps[i], script.steps[i + 1]];
            [script.step_labels[i + 1], script.step_labels[i]] = [script.step_labels[i], script.step_labels[i + 1]];
            [script.commissioning_waypoints[i + 1], script.commissioning_waypoints[i]] = [script.commissioning_waypoints[i], script.commissioning_waypoints[i + 1]];
            markDirty(true); renderSteps();
        });
        tr.querySelector('.step-del').addEventListener('click', () => {
            script.steps.splice(i, 1); script.step_labels.splice(i, 1); script.commissioning_waypoints.splice(i, 1);
            markDirty(true); renderSteps();
        });
        return tr;
    }));
    byId('previewBtn').disabled = !script.steps.length || previewTimer !== null;
    byId('cancelPreviewBtn').disabled = previewTimer === null;
}

function syncRawFromScript() {
    byId('rawJsonText').value = JSON.stringify(buildScenarioPayload(), null, 2);
}

byId('toggleRawJson').addEventListener('click', () => {
    const drawer = byId('rawJsonDrawer');
    drawer.hidden = !drawer.hidden;
    if (!drawer.hidden) syncRawFromScript();
});
byId('applyRawJson').addEventListener('click', () => {
    try {
        const parsed = JSON.parse(byId('rawJsonText').value);
        script = normalizeScript(parsed);
        byId('scenarioName').value = script.name;
        markDirty(true);
        renderSteps();
    } catch (err) { note(`Invalid JSON: ${err.message}`); }
});

byId('scenarioName').addEventListener('input', () => markDirty(true));
byId('saveScenario').addEventListener('click', saveCurrentScenario);
window.addEventListener('keydown', ev => {
    if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === 's' && activeWorkspace === 'teaching') {
        ev.preventDefault();
        saveCurrentScenario();
    }
});

byId('newScenario').addEventListener('click', () => {
    activeFilename = '';
    script = {version: '2.0', name: 'New_Scenario', steps: [], step_labels: [], commissioning_waypoints: []};
    byId('scenarioName').value = script.name;
    markDirty(false); renderScenarioList(); renderSteps();
});

byId('duplicateScenario').addEventListener('click', async () => {
    const copyName = `${byId('scenarioName').value.trim() || 'Scenario'}_copy`;
    byId('scenarioName').value = copyName;
    await saveCurrentScenario();
});

byId('deleteScenario').addEventListener('click', async () => {
    if (!activeFilename) return note('Select a saved scenario file to delete.');
    try {
        const res = await post('/api/scenarios/delete', {filename: activeFilename});
        scenarioEntries = res.entries || [];
        activeFilename = '';
        renderScenarioList();
        note(`Deleted ${res.deleted}`);
    } catch (err) { note(err.message); }
});

byId('appendStep').addEventListener('click', () => addStep(targets()));
byId('captureWaypoint').addEventListener('click', () => { if (armStatus.angles) addStep(armStatus.angles, 'Captured'); });
byId('clearSteps').addEventListener('click', () => {
    script.steps = []; script.step_labels = []; script.commissioning_waypoints = [];
    markDirty(true); renderSteps();
});

byId('previewBtn').addEventListener('click', () => {
    if (!script.steps.length || previewTimer) return;
    let idx = 0;
    const stepNext = () => {
        if (idx >= script.steps.length) {
            previewTimer = null; previewIdx = -1;
            byId('previewStatus').textContent = 'Preview complete.';
            renderSteps();
            return;
        }
        previewIdx = idx;
        setTargets(script.steps[idx]);
        byId('previewStatus').textContent = `Preview step ${idx + 1}/${script.steps.length}: [${script.steps[idx].join(', ')}]`;
        renderSteps();
        idx++;
        previewTimer = setTimeout(stepNext, 450);
    };
    stepNext();
});

byId('cancelPreviewBtn').addEventListener('click', () => {
    if (previewTimer) { clearTimeout(previewTimer); previewTimer = null; }
    previewIdx = -1;
    byId('previewStatus').textContent = 'Preview stopped.';
    renderSteps();
});

byId('runControllerBtn').addEventListener('click', () => {
    controlAction(armStatus.motion != null ? 'run-timed' : 'run', {scenario: buildScenarioPayload()});
});

byId('downloadJson').addEventListener('click', () => {
    const doc = buildScenarioPayload();
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([JSON.stringify(doc, null, 2) + '\n'], {type: 'application/json'}));
    a.download = `${doc.name.replace(/[^a-zA-Z0-9_-]/g, '_')}.json`;
    a.click();
});

async function importJsonText(text) {
    const parsed = JSON.parse(text);
    script = normalizeScript(parsed);
    byId('scenarioName').value = script.name;
    markDirty(true);
    renderSteps();
}

byId('importJsonFile').addEventListener('change', async ev => {
    const file = ev.target.files?.[0];
    if (!file) return;
    try { await importJsonText(await file.text()); } catch (err) { note(err.message); }
    ev.target.value = '';
});

const dropZone = byId('dropImportZone');
dropZone.addEventListener('dragover', ev => { ev.preventDefault(); dropZone.classList.add('dragover'); });
dropZone.addEventListener('dragleave', () => dropZone.classList.remove('dragover'));
dropZone.addEventListener('drop', async ev => {
    ev.preventDefault(); dropZone.classList.remove('dragover');
    const file = ev.dataTransfer?.files?.[0];
    if (file) { try { await importJsonText(await file.text()); } catch (err) { note(err.message); } }
});

// ---- Scale Workspace ----
function renderScale() {
    const s = scaleStatus;
    setBadge('scaleProvenance', s.provenance || 'DISCONNECTED', badgeClass(s.provenance));
    byId('scaleGrams').textContent = s.grams != null ? `${Number(s.grams).toFixed(1)} g` : '—';
    byId('scaleRaw').textContent = s.raw != null ? String(s.raw) : '—';
    byId('scaleFactor').textContent = s.factor != null ? `${s.factor} (off ${s.offset ?? '—'})` : '—';
    byId('scaleFactorState').textContent = s.factor_state || 'unknown';
    byId('scaleCalibrate').disabled = !s.readiness?.ok;
    byId('scaleReadinessText').textContent = s.readiness?.reason || 'Scale disconnected';
    byId('scaleRecordToggle').textContent = s.recording ? `Stop Recording (${s.recorded_rows})` : 'Start Recording';
    byId('scaleSimControls').style.display = s.mode === 'simulated' ? 'flex' : 'none';
    byId('scaleStats').textContent = s.window_stats
        ? `n=${s.window_stats.n} | min=${s.window_stats.min} | max=${s.window_stats.max} | mean=${s.window_stats.mean.toFixed(1)} | p2p=${s.window_stats.p2p}`
        : 'No samples yet.';
    byId('scaleLastMsg').textContent = s.error || s.last_message || '';
}

async function refreshScale() {
    try { scaleStatus = await post('/api/scale/status', {cal_grams: byId('scaleCalGrams').value}); renderScale(); }
    catch (_) {}
}

byId('scaleConnect').addEventListener('click', async () => {
    try {
        scaleStatus = await post('/api/scale/connect', {mode: byId('scaleMode').value, port: byId('scalePort').value});
        renderScale();
    } catch (err) { note(err.message); }
});
byId('scaleDisconnect').addEventListener('click', async () => {
    try { scaleStatus = await post('/api/scale/disconnect', {}); renderScale(); } catch (err) { note(err.message); }
});
byId('scaleTare').addEventListener('click', async () => {
    try { scaleStatus = await post('/api/scale/tare', {}); renderScale(); } catch (err) { note(err.message); }
});
byId('scaleCalibrate').addEventListener('click', async () => {
    try { scaleStatus = await post('/api/scale/calibrate', {grams: byId('scaleCalGrams').value}); renderScale(); }
    catch (err) { note(err.message); }
});
byId('scaleApplySimLoad').addEventListener('click', async () => {
    try { scaleStatus = await post('/api/scale/sim-load', {grams: Number(byId('scaleSimLoad').value)}); renderScale(); }
    catch (err) { note(err.message); }
});
byId('scaleRecordToggle').addEventListener('click', async () => {
    try { scaleStatus = await post('/api/scale/record', {active: !scaleStatus.recording}); renderScale(); }
    catch (err) { note(err.message); }
});
byId('scaleCalGrams').addEventListener('input', refreshScale);

// ---- Dual-Camera Vision & QR Workspace ----
let streamSessionReady = false;
let streamSessionExpiresAt = 0;
let streamSessionPromise = null;
let streamRenewTimer = null;
const attachedMjpeg = {cam1: false, cam2: false};
const mjpegRetries = {cam1: 0, cam2: 0};
let lastHeatmapSeq = 0;
let cameraRegistry = {
    cameras: [],
    scan: {state: 'idle', in_progress: false, completed: 0, total: 0, current_device_name: '', error: ''},
    discovery_error: '',
    last_discovery_ts: null,
    discovered: false,
};
const selectedCameraRef = {
    cam1: {device_id: null, cam_index: null, device_name: null},
    cam2: {device_id: null, cam_index: null, device_name: null},
};
const _lastCamSelectSig = {cam1: '', cam2: ''};
let _camRegistryScanReq = false;

// Honest Estimated Display FPS (full-frame downscaled RGB pixel-change estimate inside rAF; null => "—")
const browserPresentationFps = {cam1: null, cam2: null};
window.__kiloVisionPresentationFps = browserPresentationFps;
const _presSamples = {cam1: [], cam2: []};
const _presLastHash = {cam1: null, cam2: null};
let _presRafId = null;
const _presCanvas = document.createElement('canvas');
_presCanvas.width = 32;
_presCanvas.height = 24;
const _presCtx = _presCanvas.getContext('2d', {willReadFrequently: true});

function _stopPresLoop() {
    if (_presRafId !== null) {
        cancelAnimationFrame(_presRafId);
        _presRafId = null;
    }
    for (const sid of ['cam1', 'cam2']) {
        if (!attachedMjpeg[sid]) {
            _presSamples[sid].length = 0;
            _presLastHash[sid] = null;
            browserPresentationFps[sid] = null;
        }
    }
}

function _presTick(nowMs) {
    _presRafId = null;
    const active = (document.visibilityState === 'visible' && activeWorkspace === 'vision' && (attachedMjpeg.cam1 || attachedMjpeg.cam2));
    if (!active) {
        _stopPresLoop();
        return;
    }
    const cutoff = nowMs - 2000;
    for (const sid of ['cam1', 'cam2']) {
        if (!attachedMjpeg[sid]) {
            _presSamples[sid].length = 0;
            _presLastHash[sid] = null;
            browserPresentationFps[sid] = null;
            continue;
        }
        const img = byId(`${sid}Frame`);
        let readable = false;
        if (img && img.complete && img.naturalWidth > 0 && _presCtx) {
            try {
                _presCtx.drawImage(img, 0, 0, 32, 24);
                const data = _presCtx.getImageData(0, 0, 32, 24).data;
                let h = 2166136261;
                for (let i = 0; i < data.length; i += 8) {
                    h ^= data[i];
                    h = Math.imul(h, 16777619);
                    h ^= data[i + 1];
                    h = Math.imul(h, 16777619);
                    h ^= data[i + 2];
                    h = Math.imul(h, 16777619);
                }
                readable = true;
                if (_presLastHash[sid] !== null && h !== _presLastHash[sid]) {
                    _presSamples[sid].push(nowMs);
                }
                _presLastHash[sid] = h;
            } catch (_) {
                readable = false;
            }
        }
        if (!readable) {
            _presSamples[sid].length = 0;
            _presLastHash[sid] = null;
            browserPresentationFps[sid] = null;
            continue;
        }
        const arr = _presSamples[sid];
        while (arr.length && arr[0] < cutoff) arr.shift();
        browserPresentationFps[sid] = (arr.length >= 2 && arr[arr.length - 1] > arr[0])
            ? Math.round(((arr.length - 1) / ((arr[arr.length - 1] - arr[0]) / 1000)) * 100) / 100
            : null;
    }
    _presRafId = requestAnimationFrame(_presTick);
}

function _ensurePresLoop() {
    if (_presRafId === null && document.visibilityState === 'visible' && activeWorkspace === 'vision' && (attachedMjpeg.cam1 || attachedMjpeg.cam2)) {
        _presRafId = requestAnimationFrame(_presTick);
    }
}

function parseModeValue(val) {
    const [resPart, fourccPart] = String(val || '1280x720@30|').split('|');
    const [wh, fpsStr] = resPart.split('@');
    const [w, h] = wh.split('x');
    return {
        width: Number(w) || 1280,
        height: Number(h) || 720,
        fps: Number(fpsStr) || 30,
        fourcc: fourccPart || null,
    };
}

function fmtCamConfig(cfg) {
    if (!cfg || (!cfg.width && !cfg.height)) return '—';
    const parts = [`${cfg.width || 0}×${cfg.height || 0}`];
    if (cfg.fps) parts.push(`@${cfg.fps}`);
    if (cfg.fourcc) parts.push(cfg.fourcc);
    if (cfg.backend) parts.push(`(${cfg.backend})`);
    return parts.join(' ');
}

function clearStreamRenewTimer() {
    if (streamRenewTimer) {
        clearTimeout(streamRenewTimer);
        streamRenewTimer = null;
    }
}

function scheduleStreamRenewal(maxAgeS) {
    clearStreamRenewTimer();
    const renewMs = Math.max(10000, (Number(maxAgeS || 600) - 60) * 1000);
    streamRenewTimer = setTimeout(() => {
        if (document.visibilityState === 'visible' && activeWorkspace === 'vision') {
            ensureStreamSession(true);
        }
    }, renewMs);
}

function ensureStreamSession(force = false) {
    if (!force && streamSessionReady && Date.now() < streamSessionExpiresAt - 60000) {
        return Promise.resolve(true);
    }
    if (!streamSessionPromise) {
        streamSessionPromise = post('/api/vision/stream-session', {})
            .then(res => {
                const maxAgeS = Number(res?.max_age_s || 600);
                streamSessionReady = true;
                streamSessionExpiresAt = Date.now() + maxAgeS * 1000;
                scheduleStreamRenewal(maxAgeS);
                return true;
            })
            .catch(() => {
                streamSessionReady = false;
                return false;
            })
            .finally(() => { streamSessionPromise = null; });
    }
    return streamSessionPromise;
}

function detachMjpegStream(slotId) {
    const img = byId(`${slotId}Frame`);
    if (img && attachedMjpeg[slotId]) {
        img.removeAttribute('src');
    }
    attachedMjpeg[slotId] = false;
    _presSamples[slotId].length = 0;
    _presLastHash[slotId] = null;
    browserPresentationFps[slotId] = null;
    if (!attachedMjpeg.cam1 && !attachedMjpeg.cam2) _stopPresLoop();
}

function detachAllMjpegStreams() {
    clearStreamRenewTimer();
    detachMjpegStream('cam1');
    detachMjpegStream('cam2');
    _stopPresLoop();
}

function syncVisionStreams() {
    const visible = document.visibilityState === 'visible' && activeWorkspace === 'vision';
    if (!visible) {
        detachAllMjpegStreams();
        return;
    }
    const slots = visionStatus.slots || {};
    for (const slotId of ['cam1', 'cam2']) {
        const st = slots[slotId] || {};
        const img = byId(`${slotId}Frame`);
        if (!img) continue;
        if (st.running) {
            if (!attachedMjpeg[slotId]) {
                ensureStreamSession().then(ok => {
                    if (!ok) return;
                    if (document.visibilityState !== 'visible' || activeWorkspace !== 'vision') return;
                    const latest = (visionStatus.slots || {})[slotId] || {};
                    if (!latest.running || attachedMjpeg[slotId]) return;
                    img.src = `/api/vision/${slotId}/stream.mjpg`;
                    attachedMjpeg[slotId] = true;
                    _ensurePresLoop();
                });
            }
        } else {
            detachMjpegStream(slotId);
            mjpegRetries[slotId] = 0;
        }
    }
}

for (const slotId of ['cam1', 'cam2']) {
    const img = byId(`${slotId}Frame`);
    if (img) {
        img.addEventListener('load', () => { mjpegRetries[slotId] = 0; });
        img.addEventListener('error', () => {
            if (!attachedMjpeg[slotId]) return;
            const latest = (visionStatus.slots || {})[slotId] || {};
            if (!latest.running || document.visibilityState !== 'visible' || activeWorkspace !== 'vision') return;
            if (mjpegRetries[slotId] >= 3) return;
            mjpegRetries[slotId] += 1;
            detachMjpegStream(slotId);
            streamSessionReady = false;
            setTimeout(() => {
                ensureStreamSession(true).then(ok => {
                    if (ok) syncVisionStreams();
                });
            }, 1000 * mjpegRetries[slotId]);
        });
    }
}

document.addEventListener('visibilitychange', () => {
    if (document.visibilityState !== 'visible') detachAllMjpegStreams();
    else syncVisionStreams();
});
window.addEventListener('beforeunload', () => detachAllMjpegStreams());

// ---- Vision Freshness, Fault Banners & Non-overlapping Polling ----
let visionReqSeq = 0;
let visionAppliedSeq = 0;
let visionInFlightCount = 0;
let cam1LastConfirmedMatch = null; // {sessionId, trackId, atMs}
let cam1LastInspection = null;     // {sessionId, trackId, verdict, score, thresholdValue, thresholdKey, inferMs, cropStatus, ageMs}
let cam1SeenSessionId = null;
const slotUiFault = {cam1: null, cam2: null}; // {kind: 'conflict'|'failed', msg: string}
const slotStartedAtMs = {cam1: null, cam2: null};
const slotLastProgress = {cam1: {seq: -1, atMs: null}, cam2: {seq: -1, atMs: null}};

function formatAgeMs(ageMs) {
    if (ageMs == null || Number.isNaN(Number(ageMs))) return '—';
    const ms = Math.max(0, Number(ageMs));
    if (ms < 1000) return `${Math.round(ms)} ms`;
    return `${(ms / 1000).toFixed(1)} s`;
}

function setSlotUiFault(slotId, msg) {
    if (!msg) {
        slotUiFault[slotId] = null;
        return;
    }
    const kind = /already in use|conflict/i.test(String(msg)) ? 'conflict' : 'failed';
    slotUiFault[slotId] = {kind, msg: String(msg)};
}

function evaluateCam1State(c1, nowMs = performance.now(), graceMs = Number(layoutCfg.trackLossGraceMs ?? 1000)) {
    const pc = c1?.patchcore || {};
    const trk = c1?.tracker || {};
    const m = c1?.measured || {};
    const sessionId = m.camera_session_id ?? pc.camera_session_id ?? 0;
    const running = Boolean(c1?.running);
    const gateMode = pc.gate_mode || 'stable_once';
    const strictTtlMs = Number(c1?.result_ttl_ms ?? 500);

    if (cam1SeenSessionId !== null && sessionId !== cam1SeenSessionId) {
        cam1LastConfirmedMatch = null;
        cam1LastInspection = null;
    }
    cam1SeenSessionId = sessionId;

    const hasResult = (pc.verdict === 'NORMAL' || pc.verdict === 'ANOMALY');
    const sameSession = hasResult && pc.camera_session_id === sessionId;
    const activeTrack = Boolean(trk.active && trk.track_id != null);
    const missedFrames = Number(trk.missed_frames ?? 0);
    const exactTrackMatch = sameSession && pc.inspected_track_id != null && activeTrack && trk.track_id === pc.inspected_track_id;

    if (hasResult) {
        cam1LastInspection = {
            sessionId: pc.camera_session_id ?? sessionId,
            trackId: pc.inspected_track_id ?? null,
            verdict: pc.verdict,
            score: pc.score,
            thresholdValue: pc.threshold_value,
            thresholdKey: pc.threshold_key || 'max_f1',
            inferMs: pc.infer_ms,
            cropStatus: pc.crop_status || 'none',
            ageMs: pc.result_age_ms ?? null,
        };
    }

    const ttlOk = gateMode === 'every_locked'
        ? (pc.result_age_ms != null && Number(pc.result_age_ms) <= strictTtlMs)
        : true;

    // Track change immediately demotes prior confirmed match to Last Inspection.
    if (activeTrack && cam1LastConfirmedMatch && (cam1LastConfirmedMatch.sessionId !== sessionId || cam1LastConfirmedMatch.trackId !== trk.track_id)) {
        cam1LastConfirmedMatch = null;
    }
    if (gateMode === 'every_locked') {
        cam1LastConfirmedMatch = null;
    } else if (running && exactTrackMatch && missedFrames === 0 && ttlOk) {
        cam1LastConfirmedMatch = {sessionId, trackId: trk.track_id, atMs: nowMs};
    }

    // 1. Active inspection (session + track verified by backend)
    if (pc.inspecting === true) {
        return {mode: 'inspecting', badge: t('vis_inspecting'), cls: 'badge badge-inspecting', isCurrentVerdict: false, last: cam1LastInspection};
    }
    // 2. PatchCore error
    if (pc.state === 'ERROR' || pc.verdict === 'ERROR') {
        return {mode: 'error', badge: 'ERROR', cls: 'badge badge-danger', isCurrentVerdict: false, last: cam1LastInspection};
    }
    // 3. Explicit SKIPPED_* status
    if (typeof pc.verdict === 'string' && pc.verdict.startsWith('SKIPPED')) {
        return {mode: 'skipped', badge: pc.verdict, cls: 'badge badge-warn', isCurrentVerdict: false, last: cam1LastInspection};
    }

    // 4. Current valid verdict
    if (running && exactTrackMatch && missedFrames === 0 && ttlOk) {
        const text = pc.verdict === 'NORMAL' ? 'NORMAL (ADVISORY)' : 'ANOMALY (ADVISORY)';
        return {mode: 'current', badge: text, cls: verdictBadgeClass(pc.verdict), isCurrentVerdict: true, last: cam1LastInspection};
    }

    // 5. Track-loss grace (neutral styling, NEVER NORMAL/ANOMALY); disabled for strict every_locked TTL mode
    const matchRef = cam1LastConfirmedMatch;
    if (running && gateMode !== 'every_locked' && matchRef && matchRef.sessionId === sessionId) {
        const withinGrace = (nowMs - matchRef.atMs) <= graceMs;
        const sameMissed = activeTrack && trk.track_id === matchRef.trackId && missedFrames > 0;
        const lostWithinGrace = !activeTrack;
        if (withinGrace && (sameMissed || lostWithinGrace)) {
            return {mode: 'track_lost', badge: t('vis_track_lost'), cls: 'badge badge-neutral', isCurrentVerdict: false, last: cam1LastInspection};
        }
        cam1LastConfirmedMatch = null;
    }

    // 6. Active uninspected (or TTL-expired) track
    if (running && activeTrack) {
        const label = trk.locked ? t('vis_locked') : t('vis_tracking');
        return {mode: trk.locked ? 'locked' : 'tracking', badge: label, cls: 'badge badge-neutral', isCurrentVerdict: false, last: cam1LastInspection};
    }

    // 7. No parcel (exact screenshot scenario: old #280 result with TRK: none)
    return {mode: 'no_parcel', badge: t('vis_no_parcel'), cls: 'badge badge-neutral', isCurrentVerdict: false, last: cam1LastInspection};
}

function evaluateCam2State(c2) {
    const qm = c2?.qr_meta || {};
    const m = c2?.measured || {};
    const sessionId = m.camera_session_id ?? qm.camera_session_id ?? 0;
    const running = Boolean(c2?.running);
    const ttlMs = Number(c2?.result_ttl_ms ?? 500);
    const maxLag = Number(c2?.max_result_seq_lag ?? 15);
    const ageMs = c2?.qr_result_age_ms;
    const seqLag = (m.frame_seq != null && qm.frame_seq != null) ? (Number(m.frame_seq) - Number(qm.frame_seq)) : 0;
    const fresh = running
        && qm.camera_session_id === sessionId
        && ageMs != null && Number(ageMs) <= ttlMs
        && seqLag >= 0 && seqLag <= maxLag;

    const isCurrentValid = fresh
        && qm.status === 'VALID_QR'
        && qm.decoded_on_current_frame === true
        && !qm.recovered_from_prior_frame
        && Array.isArray(c2?.qr_results) && c2.qr_results.length > 0;

    if (isCurrentValid) {
        return {
            mode: 'current_valid',
            badge: qm.cooldown_suppressed ? `VALID_QR · ${t('vis_qr_cooldown')}` : 'VALID_QR',
            cls: 'badge badge-real',
            currentQr: c2.qr_results[c2.qr_results.length - 1],
            currentAgeMs: ageMs,
            lastQr: c2.last_valid_qr || null,
        };
    }
    if (fresh && (qm.status === 'INVALID_PAYLOAD' || qm.status === 'QR_DETECTED_UNREADABLE')) {
        return {
            mode: qm.status.toLowerCase(),
            badge: qm.status,
            cls: qm.status === 'INVALID_PAYLOAD' ? 'badge badge-danger' : 'badge badge-warn',
            currentQr: null,
            currentAgeMs: ageMs,
            lastQr: c2.last_valid_qr || null,
        };
    }
    return {
        mode: 'none',
        badge: t('vis_qr_none_in_view'),
        cls: 'badge badge-neutral',
        currentQr: null,
        currentAgeMs: null,
        lastQr: c2?.last_valid_qr || null,
    };
}

function formatQrContractText(qrObj, ageMs) {
    if (!qrObj) return '';
    const parts = [`${t('vis_qr_field_raw')}: ${qrObj.raw}`];
    if (qrObj.legacy) {
        if (qrObj.legacy.parcel_id != null) parts.push(`${t('vis_qr_field_parcel')}: ${qrObj.legacy.parcel_id}`);
        if (qrObj.legacy.origin != null) parts.push(`${t('vis_qr_field_origin')}: ${qrObj.legacy.origin}`);
        if (qrObj.legacy.zone != null) parts.push(`${t('vis_qr_field_zone')}: ${qrObj.legacy.zone}`);
    }
    if (qrObj.dynamic?.public_id != null) {
        const dynStatus = qrObj.dynamic.status ? ` (${qrObj.dynamic.status})` : '';
        parts.push(`${t('vis_qr_field_public_id')}: ${qrObj.dynamic.public_id}${dynStatus}`);
    }
    if (ageMs != null) {
        parts.push(`${formatAgeMs(ageMs)} ${t('vis_age_ago')}`);
    }
    return parts.join(' · ');
}

function computeSlotFaults(slotId, st, nowMs = performance.now()) {
    const faults = [];
    const m = st?.measured || {};
    const running = Boolean(st?.running);

    if (running) {
        if (slotStartedAtMs[slotId] === null) slotStartedAtMs[slotId] = nowMs;
        const progressSeq = Number(m.preview_seq ?? 0) + Number(m.frames_captured ?? 0);
        if (progressSeq !== slotLastProgress[slotId].seq) {
            slotLastProgress[slotId] = {seq: progressSeq, atMs: nowMs};
        }
    } else {
        slotStartedAtMs[slotId] = null;
        slotLastProgress[slotId] = {seq: -1, atMs: null};
    }

    const uiFault = slotUiFault[slotId];
    if (uiFault) {
        const prefix = uiFault.kind === 'conflict' ? t('vis_fault_cam_conflict') : t('vis_fault_cam_lost');
        faults.push({sev: 'danger', text: `${prefix}: ${uiFault.msg}`});
    }
    if (st?.error) {
        faults.push({sev: 'danger', text: `${t('vis_fault_cam_lost')}: ${st.error}`});
    }
    if (running && st?.source_kind === 'cam' && Number(m.capture_failures ?? 0) > 0 && Number(m.capture_fps ?? 0) === 0) {
        faults.push({sev: 'danger', text: `${t('vis_fault_cam_lost')}: capture_failures=${m.capture_failures}`});
    }
    if (slotId === 'cam1') {
        if (st?.yolo_state === 'ERROR') {
            faults.push({sev: 'danger', text: `${t('vis_fault_model_err')} (YOLO): ${st.yolo_error || 'ERROR'}`});
        }
        const pc = st?.patchcore || {};
        if (pc.state === 'ERROR' || pc.verdict === 'ERROR') {
            faults.push({sev: 'danger', text: `${t('vis_fault_model_err')} (PatchCore): ${pc.error || 'ERROR'}`});
        }
    }
    const warmedUp = running && slotStartedAtMs[slotId] !== null && (nowMs - slotStartedAtMs[slotId]) >= 2500;
    if (warmedUp) {
        const target = Math.min(
            Number(st?.negotiated?.fps || st?.requested?.fps || 30),
            Number(st?.preview_fps_limit || 30),
        );
        const prevFps = Number(m.preview_fps ?? 0);
        const delivFps = Number(visionStatus.mjpeg?.delivered_fps?.[slotId] ?? 0);
        if (target > 0 && (prevFps < 0.5 * target || (attachedMjpeg[slotId] && delivFps < 0.5 * target))) {
            faults.push({sev: 'warn', text: `${t('vis_fault_low_fps')}: ${prevFps.toFixed(1)}/${target.toFixed(0)} fps`});
        }
        if (Number(m.frame_age_ms ?? 0) > 500) {
            faults.push({sev: 'warn', text: `${t('vis_fault_stale')}: ${formatAgeMs(m.frame_age_ms)}`});
        }
        if (slotLastProgress[slotId].atMs !== null && (nowMs - slotLastProgress[slotId].atMs) >= 2000) {
            faults.push({sev: 'danger', text: `${t('vis_fault_stale')}: stream frozen >= 2.0 s`});
        }
    }
    return faults;
}

function renderFaultBanner(slotId, st) {
    const el = byId(`${slotId}FaultBanner`);
    if (!el) return;
    const faults = computeSlotFaults(slotId, st);
    if (!faults.length) {
        el.hidden = true;
        el.replaceChildren();
        return;
    }
    const hasDanger = faults.some(f => f.sev === 'danger');
    el.className = hasDanger ? 'fault-banner' : 'fault-banner fault-warn';
    el.hidden = false;
    el.replaceChildren(...faults.map(f => {
        const div = document.createElement('div');
        div.textContent = `⚠ ${f.text}`;
        return div;
    }));
}

function renderSlotMetrics(slotId, st) {
    const el = byId(`${slotId}Metrics`);
    const m = st.measured || {};
    const mjpegFps = st.running ? (visionStatus.mjpeg?.delivered_fps?.[slotId] ?? m.preview_fps ?? 0) : null;
    const dispFps = browserPresentationFps[slotId];
    const dispStr = dispFps == null ? '—' : `${dispFps}`;
    const streamEl = byId(`${slotId}StreamFps`);
    if (streamEl) streamEl.textContent = mjpegFps == null ? '—' : `${Number(mjpegFps).toFixed(1)}`;
    const ageEl = byId(`${slotId}FrameAge`);
    if (ageEl) ageEl.textContent = st.running ? formatAgeMs(m.frame_age_ms) : '—';
    const estEl = byId(`${slotId}EstDispFps`);
    if (estEl) estEl.textContent = dispStr;
    if (!el) return;
    el.textContent = `Req: ${fmtCamConfig(st.requested)} | Neg: ${fmtCamConfig(st.negotiated)} | Cap ${m.capture_fps ?? 0} fps | Prev ${m.preview_fps ?? 0}/${m.preview_fps_limit ?? 30} fps | Stream ${mjpegFps ?? '—'} fps | Est Disp ${dispStr} fps | Proc ${m.process_fps ?? 0} fps (${m.infer_ms ?? 0} ms) | Age ${m.frame_age_ms ?? 0} ms | Drop=${m.preview_dropped_frames ?? 0} RLim=${m.preview_rate_limited_frames ?? 0} Skip=${m.inference_skipped_frames ?? 0} Stale=${m.stale_results_dropped ?? 0} Enc=${m.jpeg_encodes ?? 0}`;
}

function modelStateBadgeClass(state) {
    if (state === 'READY') return 'badge badge-real';
    if (state === 'LOADING') return 'badge badge-sim';
    if (state === 'ERROR') return 'badge badge-danger';
    return 'badge badge-disconnected';
}

function verdictBadgeClass(verdict) {
    if (verdict === 'NORMAL') return 'badge badge-real';
    if (verdict === 'ANOMALY') return 'badge badge-danger';
    if (verdict === 'ERROR') return 'badge badge-danger';
    if (verdict && verdict.startsWith('SKIPPED')) return 'badge badge-warn';
    return 'badge badge-neutral';
}

function renderVision() {
    const v = visionStatus || {};
    setBadge('visionProvenance', v.provenance || 'DISCONNECTED', badgeClass(v.provenance));
    const mjpeg = v.mjpeg || {};
    const statsEl = byId('visionMjpegStats');
    if (statsEl) {
        const active = mjpeg.total_active_clients ?? 0;
        const limit = mjpeg.limits?.total ?? 6;
        const c1a = mjpeg.active_clients?.cam1 ?? 0;
        const c2a = mjpeg.active_clients?.cam2 ?? 0;
        statsEl.textContent = `MJPEG: ${active}/${limit} (c1:${c1a}, c2:${c2a})`;
    }

    const slots = v.slots || {};
    const c1 = slots.cam1 || {};
    const c2 = slots.cam2 || {};
    setBadge('cam1Provenance', c1.provenance || 'DISCONNECTED', badgeClass(c1.provenance));
    setBadge('cam2Provenance', c2.provenance || 'DISCONNECTED', badgeClass(c2.provenance));

    renderFaultBanner('cam1', c1);
    renderFaultBanner('cam2', c2);

    // Cam 1 YOLO honest live state sync (never trust stale saved checkbox)
    const yoloState = c1.yolo_state || 'UNLOADED';
    setBadge('cam1YoloState', yoloState, modelStateBadgeClass(yoloState));
    const yoloChk = byId('cam1UseYolo');
    if (yoloChk) yoloChk.checked = Boolean(c1.use_yolo);
    const yoloErr = byId('cam1YoloError');
    if (yoloErr) yoloErr.style.display = 'none';

    const modelSel = byId('cam1ModelSelect');
    if (modelSel && document.activeElement !== modelSel && Array.isArray(v.available_models) && v.available_models.length) {
        const cur = c1.model_path || modelSel.value;
        modelSel.replaceChildren(...v.available_models.map(m => new Option(m, m)));
        if (Array.from(modelSel.options).some(o => o.value === cur)) modelSel.value = cur;
    }

    // Cam 1 PatchCore advisory-only UI sync + honest freshness state machine
    const pc = c1.patchcore || {};
    const pcState = pc.state || 'UNLOADED';
    setBadge('cam1PatchcoreState', pcState, modelStateBadgeClass(pcState));
    const c1Eval = evaluateCam1State(c1);
    setBadge('cam1PatchcoreVerdict', c1Eval.badge, c1Eval.cls);

    const curMetaEl = byId('cam1CurrentMeta');
    if (curMetaEl) {
        if (c1Eval.isCurrentVerdict) {
            const sStr = pc.score != null ? Number(pc.score).toFixed(4) : '—';
            const tStr = pc.threshold_value != null ? Number(pc.threshold_value).toFixed(4) : '—';
            const trkStr = pc.inspected_track_id != null ? `#${pc.inspected_track_id}` : '—';
            curMetaEl.textContent = `${trkStr} · ${sStr} / ${tStr} · ${formatAgeMs(pc.result_age_ms)} ${t('vis_age_ago')}`;
        } else if (c1.tracker?.active && c1.tracker?.track_id != null) {
            curMetaEl.textContent = `#${c1.tracker.track_id} · f=${c1.tracker.consecutive_frames ?? 0}`;
        } else {
            curMetaEl.textContent = '—';
        }
    }

    const lastPanel = byId('cam1LastPanel');
    const lastSummary = byId('cam1LastSummary');
    if (lastPanel) lastPanel.classList.toggle('is-dimmed', !c1Eval.isCurrentVerdict && Boolean(c1Eval.last));
    if (lastSummary) {
        const last = c1Eval.last;
        if (last) {
            const trkPart = last.trackId != null ? `#${last.trackId}` : '—';
            const scorePart = last.score != null ? Number(last.score).toFixed(4) : '—';
            const thrPart = last.thresholdValue != null ? Number(last.thresholdValue).toFixed(4) : '—';
            const agePart = `${formatAgeMs(last.ageMs)} ${t('vis_age_ago')}`;
            lastSummary.textContent = `${trkPart} · ${last.verdict} · ${scorePart}/${thrPart} · ${agePart}`;
        } else {
            lastSummary.textContent = t('vis_last_none');
        }
    }

    const pcChk = byId('cam1PatchcoreEnable');
    if (pcChk) pcChk.checked = Boolean(pc.enabled);
    const pcModelSel = byId('cam1PatchcoreModel');
    if (pcModelSel && document.activeElement !== pcModelSel && Array.isArray(v.available_patchcore_models) && v.available_patchcore_models.length) {
        const curPc = pc.model_path || pcModelSel.value;
        pcModelSel.replaceChildren(...v.available_patchcore_models.map(m => new Option(m.model_version || m.model_path, m.model_path)));
        if (Array.from(pcModelSel.options).some(o => o.value === curPc)) pcModelSel.value = curPc;
    }
    const pcThrSel = byId('cam1PatchcoreThresholdKey');
    if (pcThrSel && document.activeElement !== pcThrSel && pc.threshold_key) {
        pcThrSel.value = pc.threshold_key;
    }
    const pcCustom = byId('cam1PatchcoreCustomThr');
    if (pcCustom) {
        pcCustom.style.display = (pcThrSel?.value === 'custom') ? 'inline-block' : 'none';
        if (document.activeElement !== pcCustom && pc.custom_threshold != null) pcCustom.value = String(pc.custom_threshold);
    }
    const pcGate = byId('cam1PatchcoreGateMode');
    if (pcGate && document.activeElement !== pcGate && pc.gate_mode) {
        pcGate.value = pc.gate_mode;
    }
    const pcInspectBtn = byId('cam1PatchcoreInspect');
    if (pcInspectBtn) pcInspectBtn.disabled = pcState !== 'READY';
    const pcMetrics = byId('cam1PatchcoreMetrics');
    if (pcMetrics) {
        const scoreStr = pc.score != null ? Number(pc.score).toFixed(4) : '—';
        const thrStr = pc.threshold_value != null ? Number(pc.threshold_value).toFixed(4) : '—';
        const msStr = pc.infer_ms ? `${pc.infer_ms} ms` : '—';
        const trkStr = pc.inspected_track_id != null ? `#${pc.inspected_track_id}` : '—';
        const ageStr = formatAgeMs(pc.result_age_ms);
        const errPart = pc.error ? ` | ERR: ${pc.error}` : '';
        pcMetrics.textContent = `Score: ${scoreStr} | Thr (${pc.threshold_key || 'max_f1'}): ${thrStr} | ${msStr} | age=${ageStr} | trk=${trkStr} | crop=${pc.crop_status || 'none'} | n=${pc.inspections_count ?? 0} | margin=0.08, 256px${errPart}`;
    }
    const heatImg = byId('cam1PatchcoreHeatmap');
    const heatEmpty = byId('cam1PatchcoreHeatmapEmpty');
    if (heatImg && heatEmpty) {
        if (pc.has_heatmap && pc.heatmap_seq) {
            if (pc.heatmap_seq !== lastHeatmapSeq) {
                const seqNow = pc.heatmap_seq;
                ensureStreamSession().then(ok => {
                    if (!ok || seqNow !== (visionStatus.slots?.cam1?.patchcore?.heatmap_seq)) return;
                    heatImg.src = `/api/vision/cam1/patchcore/heatmap.jpg?seq=${seqNow}`;
                    heatImg.style.display = 'block';
                    heatEmpty.style.display = 'none';
                    lastHeatmapSeq = seqNow;
                });
            }
        } else {
            lastHeatmapSeq = 0;
            heatImg.removeAttribute('src');
            heatImg.style.display = 'none';
            heatEmpty.style.display = 'block';
        }
    }

    renderSlotMetrics('cam1', c1);
    renderSlotMetrics('cam2', c2);

    const trk = c1.tracker || {};
    const trkChip = byId('cam1TrackChip');
    if (trkChip) {
        trkChip.textContent = trk.active
            ? `TRK#${trk.track_id} ${trk.locked ? 'LOCK' : 'TRK'}${trk.missed_frames > 0 ? ` m=${trk.missed_frames}` : ''}`
            : 'TRK: none';
    }
    const trkEl = byId('cam1TrackStatus');
    if (trkEl) {
        if (trk.active) {
            trkEl.textContent = `Track #${trk.track_id} ${trk.locked ? 'LOCKED' : 'TRACKING'} | frames=${trk.consecutive_frames} | elapsed=${trk.elapsed_s}s | IoU=${trk.last_iou} | disp=${trk.last_center_disp_norm} | miss=${trk.missed_frames}`;
        } else {
            trkEl.textContent = `Track: inactive (mode=${trk.config?.match_mode || 'iou_or_disp'}, min_f=${trk.config?.min_frames ?? 3})`;
        }
    }

    const detBody = byId('cam1DetBody');
    if (detBody) {
        detBody.replaceChildren(...(c1.detections || []).map(d => {
            const tr = document.createElement('tr');
            tr.innerHTML = `<td>${d.cls}</td><td class="mono">${d.conf}</td><td class="mono">${d.cx}, ${d.cy}</td><td class="mono">${d.w}×${d.h}</td>`;
            return tr;
        }));
    }

    // Cam 2 QR current vs dimmed last decoded (contract fields only)
    const qrMeta = c2.qr_meta || {};
    const c2Eval = evaluateCam2State(c2);
    setBadge('cam2QrStatus', c2Eval.badge, c2Eval.cls);
    const qQual = qrMeta.quality || 'GOOD';
    const qQualCls = qQual === 'GOOD' ? 'badge badge-real' : 'badge badge-warn';
    setBadge('cam2QrQuality', qQual, qQualCls);
    const qrDiag = byId('cam2QrDiag');
    if (qrDiag) {
        const m = c2.measured || {};
        const lat = qrMeta.latency_ms != null ? `${Number(qrMeta.latency_ms).toFixed(1)}ms` : '—';
        const bud = qrMeta.budget_ms != null ? `${Number(qrMeta.budget_ms).toFixed(0)}ms` : '—';
        const exc = qrMeta.budget_exceeded ? ' (BUDGET!)' : '';
        const cool = qrMeta.cooldown_suppressed ? ' [CD]' : '';
        const curFlag = qrMeta.decoded_on_current_frame ? 'cur=1' : 'cur=0';
        qrDiag.textContent = `method=${qrMeta.method || '—'} | ${curFlag} | lat=${lat}/${bud}${exc}${cool} | overruns=${m.qr_budget_overruns ?? 0} | cd=${m.qr_cooldown_suppressed ?? 0} | backlog=${m.qr_backlog_depth ?? 0} | cap=${c2.qr_process_fps_limit ?? 10}Hz`;
    }
    const qrFpsIn = byId('cam2QrFpsLimit');
    if (qrFpsIn && document.activeElement !== qrFpsIn && c2.qr_process_fps_limit != null) {
        qrFpsIn.value = String(c2.qr_process_fps_limit);
    }
    const qrBudIn = byId('cam2QrBudgetMs');
    if (qrBudIn && document.activeElement !== qrBudIn && c2.qr_time_budget_ms != null) {
        qrBudIn.value = String(c2.qr_time_budget_ms);
    }

    const qrEl = byId('cam2QrList');
    if (qrEl) {
        qrEl.textContent = c2Eval.currentQr
            ? formatQrContractText(c2Eval.currentQr, c2Eval.currentAgeMs)
            : '—';
    }
    const qrLastPanel = byId('cam2QrLastPanel');
    const qrLastEl = byId('cam2QrLast');
    if (qrLastPanel) qrLastPanel.classList.toggle('is-dimmed', c2Eval.mode !== 'current_valid' && Boolean(c2Eval.lastQr));
    if (qrLastEl) {
        qrLastEl.textContent = c2Eval.lastQr
            ? formatQrContractText(c2Eval.lastQr, c2Eval.lastQr.age_ms)
            : t('vis_qr_last_none');
    }

    // Sync shared camera registry (names, indices, explicit states, scan progress, discovery error)
    if (v.camera_registry && typeof v.camera_registry === 'object') {
        cameraRegistry = v.camera_registry;
    }
    renderCameraRegistry();

    syncVisionStreams();
}

function camStateMeta(state) {
    switch (state) {
        case 'AVAILABLE': return {label: t('vis_cam_state_available'), cls: 'badge badge-real'};
        case 'IN_USE': return {label: t('vis_cam_state_in_use'), cls: 'badge badge-sim'};
        case 'BUSY': return {label: t('vis_cam_state_busy'), cls: 'badge badge-warn'};
        case 'DISCONNECTED': return {label: t('vis_cam_state_disconnected'), cls: 'badge badge-danger'};
        case 'ERROR': return {label: t('vis_cam_state_error'), cls: 'badge badge-danger'};
        default: return {label: state || '—', cls: 'badge badge-disconnected'};
    }
}

function _selectedRegistryEntry(slotId) {
    const sel = byId(`${slotId}CamIndex`);
    const cams = Array.isArray(cameraRegistry.cameras) ? cameraRegistry.cameras : [];
    const val = sel ? sel.value : '';
    if (val) {
        const byIdMatch = cams.find(c => c.device_id === val);
        if (byIdMatch) return byIdMatch;
    }
    const ref = selectedCameraRef[slotId];
    if (ref?.device_id) {
        const byRef = cams.find(c => c.device_id === ref.device_id);
        if (byRef) return byRef;
    }
    if (ref?.cam_index != null) {
        return cams.find(c => c.present && Number(c.index) === Number(ref.cam_index)) || null;
    }
    return null;
}

function renderCameraRegistry() {
    const cams = Array.isArray(cameraRegistry.cameras) ? cameraRegistry.cameras : [];
    const scan = cameraRegistry.scan || {};
    const discErr = String(cameraRegistry.discovery_error || '');
    const presentCount = cams.filter(c => c.present).length;

    const capCount = byId('visionCapCount');
    if (capCount) capCount.textContent = `(${presentCount})`;

    const scanBtn = byId('visionScanCams');
    if (scanBtn) {
        const inProg = Boolean(scan.in_progress || _camRegistryScanReq);
        scanBtn.disabled = inProg;
        if (inProg) {
            const total = Number(scan.total || 0);
            const done = Number(scan.completed || 0);
            scanBtn.textContent = total > 0
                ? `${t('vis_scanning')} (${done}/${total})`
                : t('vis_scanning');
        } else {
            scanBtn.textContent = t('vis_scan_cams');
        }
    }

    const discBanner = byId('visionDiscoveryFault');
    if (discBanner) {
        if (discErr) {
            discBanner.hidden = false;
            discBanner.textContent = `⚠ ${t('vis_discovery_err')}: ${discErr}`;
        } else {
            discBanner.hidden = true;
            discBanner.textContent = '';
        }
    }

    const body = byId('visionCapBody');
    if (body) {
        if (!cameraRegistry.discovered && !discErr) {
            body.innerHTML = `<tr><td colspan="6" class="note">${t('vis_discovering_cams')}</td></tr>`;
        } else if (!cams.length) {
            body.innerHTML = `<tr><td colspan="6" class="note">${t('vis_no_cams')}</td></tr>`;
        } else {
            body.replaceChildren(...cams.map(c => {
                const tr = document.createElement('tr');
                const meta = camStateMeta(c.state);
                const bMap = c.backend_indices || {};
                const bPairs = Object.entries(bMap).map(([b, i]) => `${b}:${i}`).join(', ') || '—';
                const idxTxt = c.present && c.index != null ? `[${c.index}] ${bPairs}` : '—';
                const defTxt = c.default?.width ? `${c.default.width}×${c.default.height}@${c.default.fps || '?'}` : (c.resolution || '—');
                const modes = (c.supported_modes || []).map(m => `${m.width}×${m.height}@${m.fps || '?'}${m.fourcc ? '/' + m.fourcc : ''}`).join(', ') || '—';
                const tdName = document.createElement('td');
                tdName.textContent = c.name || c.device_id;
                if (c.last_error) {
                    const errDiv = document.createElement('div');
                    errDiv.className = 'note';
                    errDiv.style.color = '#ff8080';
                    errDiv.style.fontSize = '11px';
                    errDiv.textContent = c.last_error;
                    tdName.appendChild(errDiv);
                }
                const tdIdx = document.createElement('td');
                tdIdx.className = 'mono';
                tdIdx.textContent = idxTxt;
                const tdState = document.createElement('td');
                const badge = document.createElement('span');
                badge.className = meta.cls;
                badge.textContent = meta.label;
                tdState.appendChild(badge);
                const tdDef = document.createElement('td');
                tdDef.className = 'mono';
                tdDef.textContent = defTxt;
                const tdModes = document.createElement('td');
                tdModes.className = 'mono';
                tdModes.textContent = modes;
                const tdOwner = document.createElement('td');
                tdOwner.textContent = c.owner_slot || '—';
                tr.append(tdName, tdIdx, tdState, tdDef, tdModes, tdOwner);
                return tr;
            }));
        }
    }

    for (const slotId of ['cam1', 'cam2']) {
        const sel = byId(`${slotId}CamIndex`);
        if (!sel) continue;
        const ref = selectedCameraRef[slotId];
        const liveSlot = (visionStatus.slots || {})[slotId] || {};
        // Determine desired canonical device_id without silently substituting another device
        let desiredId = '';
        if (liveSlot.running && liveSlot.source_kind === 'cam' && liveSlot.device_id) {
            desiredId = liveSlot.device_id;
            ref.device_id = liveSlot.device_id;
            ref.cam_index = liveSlot.source_value;
            ref.device_name = liveSlot.device_name || ref.device_name;
        } else if (ref.device_id) {
            desiredId = ref.device_id;
        } else if (ref.cam_index != null) {
            const matchByIdx = cams.find(c => c.present && Number(c.index) === Number(ref.cam_index));
            if (matchByIdx) {
                desiredId = matchByIdx.device_id;
            }
        } else if (cams.length) {
            const presentCams = cams.filter(c => c.present);
            const fallback = slotId === 'cam1'
                ? presentCams[0]
                : (presentCams[1] || presentCams[0]);
            if (fallback) desiredId = fallback.device_id;
        }

        const options = [];
        for (const c of cams) {
            const idxPart = c.present && c.index != null ? `[${c.index}]` : '[—]';
            const meta = camStateMeta(c.state);
            const ownerPart = c.owner_slot ? ` (${c.owner_slot})` : '';
            const label = `${idxPart} ${c.name} · ${meta.label}${ownerPart}`;
            const disabled = Boolean(c.owner_slot && c.owner_slot !== slotId);
            options.push({value: c.device_id, label, disabled});
        }
        // Keep explicit DISCONNECTED entry if saved device_id is no longer in registry at all
        if (desiredId && !cams.some(c => c.device_id === desiredId) && cameraRegistry.discovered) {
            const missingName = ref.device_name || desiredId;
            options.push({
                value: desiredId,
                label: `[—] ${missingName} · ${t('vis_cam_state_disconnected')}`,
                disabled: false,
            });
        }
        if (!options.length) {
            options.push({
                value: '',
                label: cameraRegistry.discovered ? t('vis_no_cams') : t('vis_discovering_cams'),
                disabled: true,
            });
        }

        const sig = JSON.stringify({options, desiredId});
        if (_lastCamSelectSig[slotId] !== sig) {
            _lastCamSelectSig[slotId] = sig;
            sel.replaceChildren(...options.map(o => {
                const opt = new Option(o.label, o.value);
                opt.disabled = Boolean(o.disabled);
                return opt;
            }));
            if (desiredId && options.some(o => o.value === desiredId)) {
                sel.value = desiredId;
            } else if (options.length) {
                sel.value = options[0].value;
            }
            populateModeOptions(slotId, sel.value);
        }
    }
}

window.__kiloVisionHelpers = {
    evaluateCam1State,
    evaluateCam2State,
    formatQrContractText,
    renderCameraRegistry,
    getCameraRegistry() {
        return cameraRegistry;
    },
    applyStatusForTest(status) {
        visionStatus = status;
        renderVision();
    },
    setSlotFaultForTest(slotId, msg) {
        setSlotUiFault(slotId, msg);
        renderVision();
    },
    resetStateForTest() {
        cam1LastConfirmedMatch = null;
        cam1LastInspection = null;
        cam1SeenSessionId = null;
        slotUiFault.cam1 = null;
        slotUiFault.cam2 = null;
        slotStartedAtMs.cam1 = null;
        slotStartedAtMs.cam2 = null;
        slotLastProgress.cam1 = {seq: -1, atMs: null};
        slotLastProgress.cam2 = {seq: -1, atMs: null};
        _lastCamSelectSig.cam1 = '';
        _lastCamSelectSig.cam2 = '';
    },
    pushLogForTest(entry) {
        serialLogs.push(entry);
        renderLogs();
    },
};

async function refreshCameraRegistry(refresh = false) {
    try {
        const res = await post('/api/vision/cameras/registry', {refresh: Boolean(refresh)}, 8000);
        cameraRegistry = res;
        visionStatus.camera_registry = res;
        renderCameraRegistry();
    } catch (err) {
        cameraRegistry = {
            ...cameraRegistry,
            discovery_error: err.message || 'Camera discovery request failed.',
        };
        renderCameraRegistry();
    }
}

async function refreshVision(force = false) {
    if (!force && visionInFlightCount > 0) return;
    const reqId = ++visionReqSeq;
    visionInFlightCount += 1;
    try {
        const res = await post('/api/vision/slots/status', {});
        if (reqId > visionAppliedSeq) {
            visionAppliedSeq = reqId;
            visionStatus = res;
            renderVision();
        }
    } catch (_) {
    } finally {
        visionInFlightCount = Math.max(0, visionInFlightCount - 1);
    }
}

function populateModeOptions(slotId, deviceIdOrIdx) {
    const sel = byId(`${slotId}ModeSelect`);
    if (!sel) return;
    const cams = Array.isArray(cameraRegistry.cameras) ? cameraRegistry.cameras : [];
    const cap = cams.find(c => c.device_id === deviceIdOrIdx)
        || (deviceIdOrIdx !== '' && !Number.isNaN(Number(deviceIdOrIdx)) ? cams.find(c => Number(c.index) === Number(deviceIdOrIdx)) : null);
    const modes = cap?.supported_modes?.length
        ? cap.supported_modes
        : [{width: 1280, height: 720, fps: 30, fourcc: ''}, {width: 640, height: 480, fps: 30, fourcc: ''}, {width: 1920, height: 1080, fps: 30, fourcc: ''}];
    const prev = sel.value;
    sel.replaceChildren(...modes.map(m => {
        const val = `${m.width}x${m.height}@${m.fps || 30}|${m.fourcc || ''}`;
        const label = `${m.width}×${m.height} @ ${m.fps || '?'}${m.fourcc ? ` (${m.fourcc})` : ''}`;
        return new Option(label, val);
    }));
    if (Array.from(sel.options).some(o => o.value === prev)) sel.value = prev;
}

byId('visionScanCams').addEventListener('click', async () => {
    if (_camRegistryScanReq || cameraRegistry.scan?.in_progress) return;
    _camRegistryScanReq = true;
    layoutCfg.visionCapOpen = true;
    applyDisclosure('visionCapToggle', 'visionCapDrawer', 'visionCapCaret', true);
    saveLayout();
    renderCameraRegistry();
    note('Scanning cameras...');
    try {
        const res = await post('/api/vision/cameras/scan', {probe_capabilities: true}, 10000);
        if (res.registry) {
            cameraRegistry = res.registry;
            visionStatus.camera_registry = res.registry;
        }
        if (res.started === false) {
            note('Camera scan already in progress.');
        } else {
            note('Camera scan started (active streams are skipped).');
        }
    } catch (err) {
        note(err.message);
    } finally {
        _camRegistryScanReq = false;
        renderCameraRegistry();
        refreshVision(true);
    }
});

byId('visionStopAll').addEventListener('click', async () => {
    detachAllMjpegStreams();
    setSlotUiFault('cam1', null);
    setSlotUiFault('cam2', null);
    try { await post('/api/vision/slots/stop', {}); await refreshVision(true); } catch (err) { note(err.message); }
});

function wireSlotCommonControls(slotId) {
    const srcSel = byId(`${slotId}SourceKind`);
    const camSel = byId(`${slotId}CamIndex`);
    if (srcSel) {
        srcSel.addEventListener('change', () => {
            const kind = srcSel.value;
            setSlotUiFault(slotId, null);
            if (camSel) camSel.style.display = kind === 'cam' ? 'inline-block' : 'none';
            if (profileHydrated) savePreferences({vision: {[slotId]: {source_kind: kind}}});
            renderVision();
        });
    }
    if (camSel) {
        camSel.addEventListener('change', () => {
            const devId = camSel.value;
            const entry = (cameraRegistry.cameras || []).find(c => c.device_id === devId);
            selectedCameraRef[slotId] = {
                device_id: devId || null,
                cam_index: entry && entry.index != null ? Number(entry.index) : null,
                device_name: entry?.name || selectedCameraRef[slotId].device_name || null,
            };
            populateModeOptions(slotId, devId);
            if (profileHydrated) {
                const patch = {};
                if (devId) patch.device_id = devId;
                if (entry?.name) patch.device_name = entry.name;
                if (entry && entry.index != null) patch.cam_index = Number(entry.index);
                savePreferences({vision: {[slotId]: patch}});
            }
        });
    }
    byId(`${slotId}Start`).addEventListener('click', async () => {
        try {
            setSlotUiFault(slotId, null);
            const kind = byId(`${slotId}SourceKind`).value;
            let value = null;
            let device_id = null;
            let backend = null;
            if (kind === 'cam') {
                const selVal = byId(`${slotId}CamIndex`)?.value || '';
                const entry = (cameraRegistry.cameras || []).find(c => c.device_id === selVal) || _selectedRegistryEntry(slotId);
                if (!selVal) {
                    throw new Error(t('vis_no_cams'));
                }
                if (entry && !entry.present) {
                    throw new Error(`Camera '${entry.name || entry.device_id}' is disconnected.`);
                }
                if (!entry && cameraRegistry.discovered) {
                    throw new Error(`Camera '${selectedCameraRef[slotId].device_name || selVal}' is disconnected.`);
                }
                if (entry && entry.owner_slot && entry.owner_slot !== slotId) {
                    throw new Error(`Camera '${entry.name}' (${t('vis_cam_in_use_by')} ${entry.owner_slot}).`);
                }
                device_id = entry ? entry.device_id : selVal;
                value = entry && entry.index != null ? Number(entry.index) : null;
                backend = entry?.backend || null;
            }
            const mode = parseModeValue(byId(`${slotId}ModeSelect`).value);
            await ensureStreamSession();
            await post('/api/vision/slots/start', {slot: slotId, kind, value, device_id, ...mode, backend}, 10000);
            await refreshVision(true);
        } catch (err) {
            setSlotUiFault(slotId, err.message);
            renderVision();
            note(err.message);
        }
    });
    byId(`${slotId}Stop`).addEventListener('click', async () => {
        detachMjpegStream(slotId);
        setSlotUiFault(slotId, null);
        try { await post('/api/vision/slots/stop', {slot: slotId}); await refreshVision(true); } catch (err) { note(err.message); }
    });
    byId(`${slotId}Step`).addEventListener('click', async () => {
        try {
            setSlotUiFault(slotId, null);
            await ensureStreamSession();
            await post('/api/vision/slots/step', {slot: slotId}, 5000);
            await refreshVision(true);
            const img = byId(`${slotId}Frame`);
            if (img && !attachedMjpeg[slotId]) {
                img.src = `/api/vision/${slotId}/frame.jpg?t=${Date.now()}`;
            }
        } catch (err) {
            setSlotUiFault(slotId, err.message);
            renderVision();
            note(err.message);
        }
    });
    byId(`${slotId}Mirror`).addEventListener('change', () => {
        post('/api/vision/slots/config', {slot: slotId, mirror: byId(`${slotId}Mirror`).checked})
            .then(() => refreshVision())
            .catch(e => note(e.message));
    });
}

wireSlotCommonControls('cam1');
wireSlotCommonControls('cam2');

// Cam 1 inspection controls (no QR)
byId('cam1ModelSelect').addEventListener('change', () => {
    post('/api/vision/slots/config', {slot: 'cam1', model_path: byId('cam1ModelSelect').value})
        .then(() => refreshVision())
        .catch(e => note(e.message));
});
byId('cam1Conf').addEventListener('input', () => {
    byId('cam1ConfVal').textContent = byId('cam1Conf').value;
    post('/api/vision/slots/config', {slot: 'cam1', conf: Number(byId('cam1Conf').value)}).catch(() => {});
});
byId('cam1UseYolo').addEventListener('change', () => {
    post('/api/vision/slots/config', {slot: 'cam1', use_yolo: byId('cam1UseYolo').checked}, 15000)
        .then(() => refreshVision())
        .catch(e => note(e.message));
});
byId('cam1ApplyTracker').addEventListener('click', () => {
    const tracker = {
        match_mode: byId('cam1MatchMode').value,
        min_frames: Number(byId('cam1MinFrames').value) || 3,
        min_elapsed_s: Number(byId('cam1MinElapsed').value),
        min_iou: Number(byId('cam1MinIou').value),
        max_center_disp_norm: Number(byId('cam1MaxDisp').value),
    };
    post('/api/vision/slots/config', {slot: 'cam1', tracker})
        .then(() => { note('Cam 1 tracker updated.'); return refreshVision(); })
        .catch(e => note(e.message));
});

// Cam 1 advisory-only PatchCore controls (never present on Cam 2)
byId('cam1PatchcoreEnable').addEventListener('change', () => {
    const enabled = byId('cam1PatchcoreEnable').checked;
    post('/api/vision/slots/config', {slot: 'cam1', patchcore: {enabled}}, 15000)
        .then(() => refreshVision())
        .catch(e => { note(e.message); refreshVision(); });
});
byId('cam1PatchcoreModel').addEventListener('change', () => {
    post('/api/vision/slots/config', {slot: 'cam1', patchcore: {model_path: byId('cam1PatchcoreModel').value}}, 15000)
        .then(() => refreshVision())
        .catch(e => note(e.message));
});
byId('cam1PatchcoreThresholdKey').addEventListener('change', () => {
    const threshold_key = byId('cam1PatchcoreThresholdKey').value;
    if (byId('cam1PatchcoreCustomThr')) byId('cam1PatchcoreCustomThr').style.display = threshold_key === 'custom' ? 'inline-block' : 'none';
    post('/api/vision/slots/config', {slot: 'cam1', patchcore: {threshold_key}})
        .then(() => refreshVision())
        .catch(e => note(e.message));
});
byId('cam1PatchcoreCustomThr').addEventListener('change', () => {
    const raw = byId('cam1PatchcoreCustomThr').value;
    const custom_threshold = raw === '' ? null : Number(raw);
    post('/api/vision/slots/config', {slot: 'cam1', patchcore: {custom_threshold}})
        .then(() => refreshVision())
        .catch(e => note(e.message));
});
byId('cam1PatchcoreGateMode').addEventListener('change', () => {
    post('/api/vision/slots/config', {slot: 'cam1', patchcore: {gate_mode: byId('cam1PatchcoreGateMode').value}})
        .then(() => refreshVision())
        .catch(e => note(e.message));
});
byId('cam1PatchcoreInspect').addEventListener('click', () => {
    post('/api/vision/slots/patchcore/inspect', {slot: 'cam1'}, 15000)
        .then(() => refreshVision())
        .catch(e => note(e.message));
});

// Cam 2 QR controls (no YOLO/PatchCore)
byId('cam2ApplySimQr').addEventListener('click', () => {
    post('/api/vision/slots/config', {slot: 'cam2', sim_qr_payload: byId('cam2SimQr').value})
        .then(() => refreshVision())
        .catch(e => note(e.message));
});
const cam2ApplyQrCfg = byId('cam2ApplyQrCfg');
if (cam2ApplyQrCfg) {
    cam2ApplyQrCfg.addEventListener('click', () => {
        post('/api/vision/slots/config', {
            slot: 'cam2',
            qr_process_fps_limit: Number(byId('cam2QrFpsLimit').value),
            qr_time_budget_ms: Number(byId('cam2QrBudgetMs').value),
        }).then(() => refreshVision()).catch(e => note(e.message));
    });
}

// ---- Operations Workspace ----
function renderOperations() {
    const o = opsStatus;
    setBadge('opsProvenance', o.provenance || 'DISCONNECTED', badgeClass(o.provenance));
    setBadge('opsBackendBadge', o.backend?.reachable ? 'Backend: Online' : 'Backend: Offline', o.backend?.reachable ? 'badge badge-real' : 'badge badge-disconnected');
    for (const el of document.querySelectorAll('#opsFsmStrip .fsm-stage')) {
        const st = el.dataset.stage;
        el.classList.toggle('active', st === o.fsm_state && st !== 'ERROR');
        el.classList.toggle('error', st === o.fsm_state && st === 'ERROR');
    }
    const stats = o.stats || {};
    byId('statTotal').textContent = String(stats.total ?? 0);
    byId('statA').textContent = String(stats.A ?? 0);
    byId('statB').textContent = String(stats.B ?? 0);
    byId('statC').textContent = String(stats.C ?? 0);
    byId('statReject').textContent = `${stats.REJECT ?? 0} / ${stats.errors ?? 0}`;
    byId('opsRisk').textContent = o.risk != null ? `${o.risk}` : '—';
    byId('opsGrip').textContent = o.grip != null ? `${o.grip}%` : '—';
    byId('opsSpeed').textContent = o.speed != null ? `${o.speed}%` : '—';
    byId('opsFuzzyEngine').textContent = `engine: ${o.fuzzy_engine || '—'}`;
    byId('opsHistoryBody').replaceChildren(...(o.recent_history || []).map(h => {
        const tr = document.createElement('tr');
        tr.innerHTML = `<td class="mono">${h.ts}</td><td class="mono">${h.parcel_id}</td><td>${h.cls}</td><td class="mono">${h.weight_kg}</td><td class="mono">${h.risk}</td><td><strong>${h.zone}</strong></td>`;
        return tr;
    }));
}

async function refreshOperations() {
    try { opsStatus = await post('/api/operations/status', {}); renderOperations(); } catch (_) {}
}

byId('opsStartAuto').addEventListener('click', async () => {
    try { opsStatus = await post('/api/operations/start', {mode: 'simulated', interval_s: 0.25}); renderOperations(); }
    catch (err) { note(err.message); }
});
byId('opsStopAuto').addEventListener('click', async () => {
    try { opsStatus = await post('/api/operations/stop', {}); renderOperations(); } catch (err) { note(err.message); }
});
byId('opsStep').addEventListener('click', async () => {
    try { opsStatus = await post('/api/operations/step', {}); renderOperations(); } catch (err) { note(err.message); }
});
byId('opsManualBtn').addEventListener('click', async () => {
    try { opsStatus = await post('/api/operations/manual', {enabled: opsStatus.fsm_state !== 'MANUAL'}); renderOperations(); }
    catch (err) { note(err.message); }
});
byId('opsResetStats').addEventListener('click', async () => {
    try { opsStatus = await post('/api/operations/reset-stats', {}); renderOperations(); } catch (err) { note(err.message); }
});
byId('opsClearStop').addEventListener('click', async () => {
    try {
        const res = await post('/api/system/clear-stop', {});
        opsStatus = res.operations;
        renderOperations();
        await refreshSystem();
        note('Software STOP cleared.');
    } catch (err) { note(err.message); }
});
byId('opsApplySimParcel').addEventListener('click', async () => {
    try {
        opsStatus = await post('/api/operations/sim-parcel', {
            weight_kg: Number(byId('simParcelWeight').value),
            conf: Number(byId('simParcelConf').value),
            cls: byId('simParcelCls').value,
            qr: byId('simParcelQr').value,
        });
        renderOperations();
    } catch (err) { note(err.message); }
});
byId('opsCycleSimParcel').addEventListener('click', async () => {
    try { opsStatus = await post('/api/operations/sim-parcel', {use_cycle: true}); renderOperations(); }
    catch (err) { note(err.message); }
});
byId('opsBackendCheck').addEventListener('click', async () => {
    try { await post('/api/operations/backend-health', {}); await refreshOperations(); } catch (err) { note(err.message); }
});

// ---- Monitor Dock Logs ----
function renderLogs() {
    let tx = 0, rx = 0, err = 0;
    for (const e of serialLogs) {
        if (e.dir === 'TX') tx++;
        else if (e.dir === 'RX') rx++;
        if (e.level === 'ERROR') err++;
    }
    const dock = byId('monitorDock');
    const isCollapsed = dock ? dock.classList.contains('collapsed') : true;
    if (err > lastErrCount) {
        if (isCollapsed) unreadErr = true;
    } else if (err < lastErrCount) {
        ackErrCount = err;
        unreadErr = false;
    }
    lastErrCount = err;
    if (!isCollapsed) {
        unreadErr = false;
        ackErrCount = err;
    }

    const txEl = byId('monTxCount');
    const rxEl = byId('monRxCount');
    const errEl = byId('monErrBadge');
    if (txEl && rxEl && errEl) {
        txEl.textContent = String(tx);
        rxEl.textContent = String(rx);
        errEl.textContent = `ERR ${err}`;
        errEl.classList.toggle('mon-err-nonzero', err > 0);
        errEl.classList.toggle('mon-err-alert', unreadErr && err > ackErrCount);
    } else if (byId('monitorSummary')) {
        byId('monitorSummary').textContent = `TX ${tx} · RX ${rx} · ERR ${err}`;
    }
    if (dock) {
        dock.classList.toggle('dock-has-err', unreadErr && err > ackErrCount);
    }
    const filter = byId('logFilter').value;
    const q = byId('logSearch').value.trim().toLowerCase();
    const hideNoisy = byId('logHideNoisy').checked;
    const vp = byId('serialLogViewport');
    const visible = serialLogs.filter(e => {
        if (hideNoisy && e.noisy) return false;
        if (filter === 'TX' || filter === 'RX') { if (e.dir !== filter) return false; }
        else if (filter !== 'ALL' && e.level !== filter) return false;
        if (q && !`${e.dir} ${e.level} ${e.text}`.toLowerCase().includes(q)) return false;
        return true;
    });
    vp.replaceChildren(...visible.map(e => {
        const div = document.createElement('div');
        const cls = e.level === 'ERROR' ? 'log-err' : e.level === 'WARN' ? 'log-warn' : e.dir === 'TX' ? 'log-tx' : e.dir === 'RX' ? 'log-rx' : 'log-sys';
        div.className = `log-line ${cls}`;
        div.textContent = `[${e.ts}] [${e.dir}/${e.level}] ${e.text}`;
        return div;
    }));
    if (byId('logAutoscroll').checked) vp.scrollTop = vp.scrollHeight;
}

async function fetchLogs() {
    if (logPaused) return;
    try {
        const res = await post('/api/control/logs', {since_id: lastLogId});
        if (res.logs?.length) {
            serialLogs.push(...res.logs);
            lastLogId = serialLogs[serialLogs.length - 1].id;
        }
        for (const ev of (res.arbiter_events || [])) {
            if (ev.id > lastArbiterId) {
                lastArbiterId = ev.id;
                serialLogs.push({id: `a${ev.id}`, ts: ev.ts, level: ev.level, dir: ev.source, text: ev.message, noisy: false});
            }
        }
        if (serialLogs.length > 500) serialLogs.splice(0, serialLogs.length - 500);
        renderLogs();
    } catch (_) {}
}

byId('logFilter').addEventListener('change', renderLogs);
byId('logSearch').addEventListener('input', renderLogs);
byId('logHideNoisy').addEventListener('change', renderLogs);
byId('logPause').addEventListener('click', () => { logPaused = !logPaused; byId('logPause').textContent = logPaused ? 'Resume' : 'Pause'; });
byId('logClear').addEventListener('click', () => { serialLogs = []; post('/api/control/clear-logs', {}).catch(() => {}); renderLogs(); });
byId('logExport').addEventListener('click', () => {
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([serialLogs.map(e => `[${e.ts}] [${e.dir}/${e.level}] ${e.text}`).join('\n')], {type: 'text/plain'}));
    a.download = 'kilo-arm-monitor.log';
    a.click();
});

// ---- Persistent Hardware Profiles & Settings Restoration ----
function clearAllSafetyCheckboxes() {
    for (const id of ['chkConfirmSerialConnect', 'chkConfirmWiring', 'chkPhysicalReady', 'chkJ5LimitsVerified', 'chkJ5PoseVerified', 'chkCalibrateJ5Ready']) {
        const el = byId(id);
        if (el) el.checked = false;
    }
}

async function savePreferences(payload) {
    try {
        profileState = await post('/api/profile/save-preferences', payload);
        renderProfile();
    } catch (err) { note(err.message); }
}

function hydrateInputsFromProfile(state) {
    if (!state?.saved) return;
    const hw = state.saved.hardware || {};
    const vis = state.saved.vision || {};
    const ui = state.saved.ui || {};

    if (ui.theme) {
        layoutCfg.theme = ui.theme;
        document.documentElement.dataset.theme = ui.theme;
    }
    if (ui.lang) {
        layoutCfg.lang = ui.lang;
        document.documentElement.lang = ui.lang;
        applyLanguage(ui.lang);
    }
    saveLayout();
    if (ui.active_workspace) switchWorkspace(ui.active_workspace, false);
    if (ui.jog_duration_ms != null) byId('jogDuration').value = String(ui.jog_duration_ms);

    if (Array.isArray(hw.channels) && hw.channels.length === 6) {
        hw.channels.forEach((ch, i) => { byId(`mapCh${i}`).value = String(ch); });
    }
    if (Array.isArray(hw.limits) && hw.limits.length === 6) {
        byId('limitMin5').value = String(hw.limits[5][0]);
        byId('limitMax5').value = String(hw.limits[5][1]);
    }
    if (hw.j5_pulse) {
        byId('pulseMin5').value = String(hw.j5_pulse.min_us ?? 500);
        byId('pulseMax5').value = String(hw.j5_pulse.max_us ?? 2500);
    }
    if (Array.isArray(hw.direction_inversion) && hw.direction_inversion.length === 6) {
        hw.direction_inversion.forEach((inv, i) => { byId(`dirInv${i}`).checked = Boolean(inv); });
    }
    if (hw.j5_motion_mode) {
        byId('j5MotionMode').value = hw.j5_motion_mode === 'direct' ? 'direct' : 'scurve';
    }
    if (Array.isArray(hw.resting_pose_inputs) && hw.resting_pose_inputs.length === 6) {
        hw.resting_pose_inputs.forEach((val, i) => {
            byId(`initPose${i}`).value = val === null || val === undefined ? '' : String(val);
        });
    }
    if (hw.baudrate) byId('baudrate').value = String(hw.baudrate);

    const c1 = vis.cam1 || {};
    const c2 = vis.cam2 || {};
    if (byId('cam1SourceKind') && c1.source_kind) {
        byId('cam1SourceKind').value = c1.source_kind;
        if (byId('cam1CamIndex')) byId('cam1CamIndex').style.display = c1.source_kind === 'cam' ? 'inline-block' : 'none';
    }
    selectedCameraRef.cam1 = {
        device_id: c1.device_id || null,
        cam_index: c1.cam_index != null ? Number(c1.cam_index) : null,
        device_name: c1.device_name || null,
    };
    _lastCamSelectSig.cam1 = '';
    if (byId('cam1ModelSelect') && Array.isArray(state.available_models) && state.available_models.length) {
        byId('cam1ModelSelect').replaceChildren(...state.available_models.map(m => new Option(m, m)));
    }
    const c1Model = c1.model_path || vis.model_path;
    if (byId('cam1ModelSelect') && c1Model && Array.from(byId('cam1ModelSelect').options).some(o => o.value === c1Model)) {
        byId('cam1ModelSelect').value = c1Model;
    }
    if (byId('cam1Conf') && (c1.conf ?? vis.conf) != null) {
        const cv = c1.conf ?? vis.conf;
        byId('cam1Conf').value = String(cv);
        if (byId('cam1ConfVal')) byId('cam1ConfVal').textContent = String(cv);
    }
    if (byId('cam1Mirror') && c1.mirror != null) byId('cam1Mirror').checked = Boolean(c1.mirror);
    // Never restore stale use_yolo=true checkbox; live renderVision() owns YOLO state.
    if (byId('cam1UseYolo')) byId('cam1UseYolo').checked = false;
    if (c1.tracker) {
        if (byId('cam1MatchMode') && c1.tracker.match_mode) byId('cam1MatchMode').value = c1.tracker.match_mode;
        if (byId('cam1MinFrames') && c1.tracker.min_frames != null) byId('cam1MinFrames').value = String(c1.tracker.min_frames);
        if (byId('cam1MinElapsed') && c1.tracker.min_elapsed_s != null) byId('cam1MinElapsed').value = String(c1.tracker.min_elapsed_s);
        if (byId('cam1MinIou') && c1.tracker.min_iou != null) byId('cam1MinIou').value = String(c1.tracker.min_iou);
        if (byId('cam1MaxDisp') && c1.tracker.max_center_disp_norm != null) byId('cam1MaxDisp').value = String(c1.tracker.max_center_disp_norm);
    }
    if (byId('cam1PatchcoreModel') && Array.isArray(state.available_patchcore_models) && state.available_patchcore_models.length) {
        byId('cam1PatchcoreModel').replaceChildren(...state.available_patchcore_models.map(m => new Option(m.model_version || m.model_path, m.model_path)));
    }
    if (c1.patchcore) {
        if (byId('cam1PatchcoreModel') && c1.patchcore.model_path && Array.from(byId('cam1PatchcoreModel').options).some(o => o.value === c1.patchcore.model_path)) {
            byId('cam1PatchcoreModel').value = c1.patchcore.model_path;
        }
        if (byId('cam1PatchcoreThresholdKey') && c1.patchcore.threshold_key) {
            byId('cam1PatchcoreThresholdKey').value = c1.patchcore.threshold_key;
        }
        if (byId('cam1PatchcoreCustomThr')) {
            byId('cam1PatchcoreCustomThr').style.display = c1.patchcore.threshold_key === 'custom' ? 'inline-block' : 'none';
            if (c1.patchcore.custom_threshold != null) byId('cam1PatchcoreCustomThr').value = String(c1.patchcore.custom_threshold);
        }
        if (byId('cam1PatchcoreGateMode') && c1.patchcore.gate_mode) {
            byId('cam1PatchcoreGateMode').value = c1.patchcore.gate_mode;
        }
    }
    if (byId('cam1PatchcoreEnable')) byId('cam1PatchcoreEnable').checked = false;

    if (byId('cam2SourceKind') && c2.source_kind) {
        byId('cam2SourceKind').value = c2.source_kind;
        if (byId('cam2CamIndex')) byId('cam2CamIndex').style.display = c2.source_kind === 'cam' ? 'inline-block' : 'none';
    }
    selectedCameraRef.cam2 = {
        device_id: c2.device_id || null,
        cam_index: c2.cam_index != null ? Number(c2.cam_index) : null,
        device_name: c2.device_name || null,
    };
    _lastCamSelectSig.cam2 = '';
    if (byId('cam2Mirror') && c2.mirror != null) byId('cam2Mirror').checked = Boolean(c2.mirror);
    if (byId('cam2SimQr') && (c2.sim_qr_payload ?? vis.sim_qr_payload) != null) {
        byId('cam2SimQr').value = c2.sim_qr_payload ?? vis.sim_qr_payload;
    }
    if (byId('cam2QrFpsLimit') && c2.qr_process_fps_limit != null) {
        byId('cam2QrFpsLimit').value = String(c2.qr_process_fps_limit);
    }
    if (byId('cam2QrBudgetMs') && c2.qr_time_budget_ms != null) {
        byId('cam2QrBudgetMs').value = String(c2.qr_time_budget_ms);
    }

    // Never restore any physical safety confirmation checkboxes.
    clearAllSafetyCheckboxes();
}

function fmtProfileVal(v) {
    if (v === undefined || v === null) return '—';
    return typeof v === 'object' ? JSON.stringify(v) : String(v);
}

function renderProfile() {
    if (!profileState?.saved) return;
    const hw = profileState.saved.hardware || {};
    const pend = profileState.pending || {};
    const conf = profileState.confirmed || {};
    const job = profileState.apply_job || {state: 'idle', steps: [], error: ''};

    const summary = byId('profileApplySummary');
    if (job.state === 'running') {
        summary.textContent = `Applying saved profile... (${job.steps.map(s => `${s.key}:${s.status}`).join(' · ')})`;
    } else if (job.state === 'failed') {
        summary.textContent = `Profile apply failed: ${job.error}`;
    } else if (job.state === 'completed' && job.steps.length) {
        summary.textContent = `Profile sync complete: ${job.steps.map(s => `${s.key}=${s.status}`).join(' · ')}`;
    } else {
        summary.textContent = `Saved COM: ${hw.port || 'unset'} @ ${hw.baudrate || 115200} baud · Safety checkboxes always require manual confirmation.`;
    }

    const rows = [
        {key: 'channels', label: 'PCA9685 Channel Map', saved: hw.channels, pend: pend.channels, conf: conf.channels},
        {key: 'limits', label: 'Joint Limits (J5)', saved: hw.limits?.[5], pend: pend.limits?.[5], conf: conf.limits?.[5]},
        {key: 'j5_pulse', label: 'J5 Pulse Range (µs)', saved: hw.j5_pulse, pend: pend.j5_pulse, conf: conf.j5_pulse},
        {key: 'j5_motion_mode', label: 'J5 Motion Mode', saved: hw.j5_motion_mode, pend: pend.j5_motion_mode, conf: conf.j5_motion_mode},
        {key: 'direction_inversion', label: 'Direction Inversion', saved: hw.direction_inversion, pend: null, conf: null, note: 'UNSUPPORTED'},
        {key: 'resting_pose_inputs', label: 'Resting Pose Draft', saved: hw.resting_pose_inputs, pend: pend.pose_seeded, conf: conf.pose_seeded, note: conf.pose_seeded ? 'SEEDED' : 'UNVERIFIED'},
    ];

    byId('profileStateTable').replaceChildren(...rows.map(r => {
        const tr = document.createElement('tr');
        let badgeText = 'UNCONFIRMED';
        let badgeCls = 'badge badge-disconnected';
        if (r.pend !== undefined && r.pend !== null) {
            badgeText = 'PENDING ACK';
            badgeCls = 'badge badge-warn';
        } else if (r.note) {
            badgeText = r.note;
            badgeCls = r.note === 'SEEDED' ? 'badge badge-sim' : 'badge badge-warn';
        } else if (r.conf !== undefined && r.conf !== null) {
            const matches = JSON.stringify(r.saved) === JSON.stringify(r.conf);
            badgeText = matches ? 'MATCHED' : 'DIFFERS';
            badgeCls = matches ? 'badge badge-real' : 'badge badge-warn';
        }
        tr.innerHTML = `
            <td>${r.label}</td>
            <td class="mono">${fmtProfileVal(r.saved)}</td>
            <td class="mono">${fmtProfileVal(r.pend)}</td>
            <td class="mono">${fmtProfileVal(r.conf)}</td>
            <td><span class="${badgeCls}">${badgeText}</span></td>
        `;
        return tr;
    }));
}

async function refreshProfile(hydrate = false) {
    try {
        profileState = await post('/api/profile/get', {});
        if (hydrate) hydrateInputsFromProfile(profileState);
        renderProfile();
    } catch (_) {}
}

for (let i = 0; i < 6; i++) {
    byId(`dirInv${i}`).addEventListener('change', () => {
        if (!profileHydrated) return;
        savePreferences({direction_inversion: [0, 1, 2, 3, 4, 5].map(j => byId(`dirInv${j}`).checked)});
    });
    byId(`initPose${i}`).addEventListener('change', () => {
        if (!profileHydrated) return;
        const vals = [0, 1, 2, 3, 4, 5].map(j => {
            const raw = byId(`initPose${j}`).value.trim();
            return raw === '' ? null : Number(raw);
        });
        savePreferences({resting_pose_inputs: vals});
    });
}
byId('jogDuration').addEventListener('change', () => {
    if (profileHydrated) {
        const dur = Number(byId('jogDuration').value);
        if (Number.isInteger(dur) && dur >= 100 && dur <= 10000) savePreferences({ui: {jog_duration_ms: dur}});
    }
});

byId('applySavedProfileBtn').addEventListener('click', async () => {
    try {
        note('');
        const res = await post('/api/profile/apply', {confirmed_wiring: byId('chkConfirmWiring').checked}, 3000);
        profileState = res;
        if (res.arm) armStatus = res.arm;
        renderArm();
    } catch (err) { note(err.message); }
});

byId('exportProfileBtn').addEventListener('click', async () => {
    try {
        const res = await post('/api/profile/export', {});
        const a = document.createElement('a');
        a.href = URL.createObjectURL(new Blob([JSON.stringify(res.profile, null, 2) + '\n'], {type: 'application/json'}));
        a.download = 'kilo-arm-profile.json';
        a.click();
    } catch (err) { note(err.message); }
});

byId('importProfileBtn').addEventListener('click', () => byId('importProfileFile').click());
byId('importProfileFile').addEventListener('change', async ev => {
    const file = ev.target.files?.[0];
    if (!file) return;
    try {
        const parsed = JSON.parse(await file.text());
        profileState = await post('/api/profile/import', {profile: parsed});
        hydrateInputsFromProfile(profileState);
        await refreshPorts(false);
        await refreshHomeTransition();
        renderArm();
        note('Profile imported (safety confirmations reset; click Apply Saved Profile to sync firmware).');
    } catch (err) { note(`Import failed: ${err.message}`); }
    ev.target.value = '';
});

byId('resetProfileBtn').addEventListener('click', async () => {
    try {
        profileState = await post('/api/profile/reset', {});
        hydrateInputsFromProfile(profileState);
        await refreshPorts(false);
        await refreshHomeTransition();
        renderArm();
        note('Profile reset to defaults (safety confirmations reset).');
    } catch (err) { note(err.message); }
});

async function refreshSystem() {
    try {
        const res = await post('/api/system/status', {});
        armStatus = res.arm || armStatus;
        const nowPending = Boolean(armStatus.pending);
        renderArm();
        if (activeWorkspace === 'hardware' || (wasArmPending && !nowPending) || lastApplyJobState === 'running') {
            await refreshProfile();
        }
        wasArmPending = nowPending;
        lastApplyJobState = profileState?.apply_job?.state || 'idle';
    } catch (_) {}
}

function renderAll() {
    renderArm();
    renderScale();
    renderVision();
    renderOperations();
    renderProfile();
}

// ---- Boot ----
clearAllSafetyCheckboxes();
(async () => {
    await refreshProfile(true);
    profileHydrated = true;
    await refreshPorts();
    await refreshScenarioList();
    await refreshHomeTransition();
    await refreshSystem();
    await refreshScale();
    await refreshCameraRegistry(true);
    await refreshVision();
    await refreshOperations();
    document.body.dataset.hmiReady = '1';
})();

setInterval(() => {
    if (document.visibilityState !== 'visible') return;
    refreshSystem();
    fetchLogs();
    if (activeWorkspace === 'weighing') refreshScale();
    if (activeWorkspace === 'operations') refreshOperations();
}, 400);

setInterval(() => {
    if (document.visibilityState !== 'visible' || activeWorkspace !== 'vision') return;
    const c1 = visionStatus.slots?.cam1 || {};
    const c2 = visionStatus.slots?.cam2 || {};
    const anyLoading = c1.yolo_state === 'LOADING' || c1.patchcore?.state === 'LOADING';
    const scanActive = Boolean(cameraRegistry.scan?.in_progress);
    if (c1.running || c2.running || anyLoading || scanActive) refreshVision();
}, 200);

// Lightweight idle hotplug sync so USB camera insert/remove updates selectors even when stopped
setInterval(() => {
    if (document.visibilityState !== 'visible' || activeWorkspace !== 'vision') return;
    refreshVision();
}, 2500);
