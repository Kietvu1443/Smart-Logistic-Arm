const byId = id => document.getElementById(id);
const sliders = Array.from({length: 6}, (_, index) => byId(`servo${index}`));
const token = document.querySelector('meta[name="hmi-token"]').content;
const client = crypto.randomUUID();
const limits = [[0, 180], [0, 180], [0, 180], [0, 180], [0, 180], [50, 150]];
const jogLimits = [[0, 180], [0, 180], [0, 180], [0, 180], [0, 180], [70, 105]];
const storageKey = 'kilo-arm.mentor-scenarios.v2';
const defaultTiming = {duration_ms: 1000, delay_ms: 120};
let status = {};
let script;
let customTiming = false;
let home = null;
let homeEdit = null;
let transition = null;
let transitionEdit = null;
let saved;
let dirty = false;
let busy = false;
let saving = false;
let serverScenarios = [];
let previewFrame = null;
let serialLogs = [];
let lastLogId = 0;
let logPaused = false;
let syncedOnce = false;
let heartbeatWorker = null;

function activeSingleJoint() {
    if (typeof status.outputs === 'string' && status.outputs.startsWith('PHYSICAL_SINGLE_')) {
        const j = Number(status.outputs.slice(-1));
        return Number.isInteger(j) && j >= 0 && j <= 5 ? j : null;
    }
    return null;
}

function isCalibrateJ5() {
    return status.outputs === 'PHYSICAL_CALIBRATE_5';
}

function note(text) { byId('message').textContent = text; }

function gateBlockers() {
    if (!status.owns || !status.fresh) return ['Click Connect to claim exclusive controller access.'];
    if (status.state === 'FAULT') return [`Fault ${status.fault} is latched. Click Reset Fault, then re-verify prerequisites.`];
    const missing = [];
    if (status.state === 'DISARMED') {
        if (!status.allow_physical) missing.push('Server is in virtual-only mode (--allow-physical required for physical outputs).');
        if (!status.probe?.ok) missing.push('Wait for I2C probe.');
        if (!Array.isArray(status.channel_map) || status.channel_map.length !== 6) missing.push('Apply PCA9685 channel map.');
        if (!Array.isArray(status.pose_seeded) || status.pose_seeded.length !== 6) missing.push('Set Initial Resting Pose.');
        if (!byId('chkPhysicalReady').checked) missing.push('Confirm physical safety prerequisites.');
        if (status.j5_limits_verified !== true || status.j5_pose_verified !== true) {
            missing.push('Verify J5 mechanical limits & physical J5 position (or use restricted J5 Calibration Mode 1–2°).');
        }
        if (!missing.length) missing.push('Click Arm Single-Joint or Arm Full-Arm (or Arm Virtual).');
    } else if (status.state === 'READY') {
        return [];
    } else if (status.state === 'RUNNING') {
        return ['Trajectory is currently running (use Software STOP to halt immediately).'];
    }
    return missing;
}

function renderLogs() {
    let txCount = 0, rxCount = 0, errCount = 0;
    for (const entry of serialLogs) {
        if (entry.dir === 'TX') txCount++;
        else if (entry.dir === 'RX') rxCount++;
        if (entry.level === 'ERROR') errCount++;
    }
    byId('serialMonitorSummary').textContent = `Live Serial Monitor · TX ${txCount} · RX ${rxCount} · ERR ${errCount}`;
    const filter = byId('logFilter').value;
    const query = byId('logSearch').value.trim().toLowerCase();
    const hideNoisy = byId('logHideNoisy').checked;
    const viewport = byId('serialLogViewport');
    const visible = serialLogs.filter(entry => {
        if (hideNoisy && entry.noisy) return false;
        if (filter === 'TX' || filter === 'RX') {
            if (entry.dir !== filter) return false;
        } else if (filter !== 'ALL' && entry.level !== filter) {
            return false;
        }
        if (query && !`${entry.dir} ${entry.level} ${entry.text}`.toLowerCase().includes(query)) return false;
        return true;
    });
    viewport.replaceChildren(...visible.map(entry => {
        const line = document.createElement('div');
        const cls = entry.level === 'ERROR' ? 'log-err' : entry.level === 'WARN' ? 'log-warn'
            : entry.dir === 'TX' ? 'log-tx' : entry.dir === 'RX' ? 'log-rx' : 'log-sys';
        line.className = `log-line ${cls}`;
        line.textContent = `[${entry.ts}] [${entry.dir}/${entry.level}] ${entry.text}`;
        return line;
    }));
    if (byId('logAutoscroll').checked) {
        viewport.scrollTop = viewport.scrollHeight;
    }
}

async function refreshPorts() {
    try {
        const data = await post('/api/control/ports', {}, 1500);
        const select = byId('portSelect');
        const current = select.value || data.active_port || '';
        const options = [];
        if (data.serial_mode) {
            for (const p of data.ports) {
                const warn = p.is_esp32_native_usb ? ' (ESP32 native USB — use CH343 UART)' : '';
                options.push(new Option(`${p.device} — ${p.description}${warn}`, p.device));
            }
            if (data.active_port && !data.ports.some(p => p.device === data.active_port)) {
                options.unshift(new Option(`${data.active_port} (configured)`, data.active_port));
            }
            if (!options.length) options.push(new Option('No COM ports detected', ''));
        } else {
            options.push(new Option('Native Simulator', 'simulator'));
        }
        select.replaceChildren(...options);
        if (current && Array.from(select.options).some(o => o.value === current)) select.value = current;
        if (data.active_baudrate) byId('baudrate').value = String(data.active_baudrate);
        select.disabled = !data.serial_mode;
        byId('refreshPorts').disabled = !data.serial_mode;
        byId('baudrate').disabled = !data.serial_mode;
    } catch (error) {
        note(error.message);
    }
}

function render() {
    if (!status.fresh) syncedOnce = false;
    else if (!syncedOnce && Array.isArray(status.angles)) {
        setTargets(status.angles);
        syncedOnce = true;
    }
    const ready = status.owns && status.fresh && !status.pending && !busy && status.state === 'READY';
    const connected = Boolean(status.owns && status.fresh);
    const singleJoint = activeSingleJoint();
    const calJ5 = isCalibrateJ5();
    const isPhysical = typeof status.outputs === 'string' && status.outputs.startsWith('PHYSICAL_');
    byId('connectBtn').disabled = busy || connected;
    byId('disconnectBtn').disabled = busy || !connected;
    byId('portSelect').disabled = busy || connected || status.serial_mode === false;
    byId('baudrate').disabled = busy || connected || status.serial_mode === false;
    byId('refreshPorts').disabled = busy || connected || status.serial_mode === false;
    byId('arm').disabled = busy || !status.owns || !status.fresh || status.pending || status.state !== 'DISARMED';
    byId('reset').disabled = busy || !status.owns || !status.fresh || status.pending || status.state !== 'FAULT';
    byId('stop').disabled = !status.verified;
    byId('arm').title = byId('arm').disabled ? 'Requires connected DISARMED state without faults.' : 'Arm controller';
    byId('reset').title = byId('reset').disabled ? 'Enabled only when a fault is latched.' : 'Reset latched fault';
    const timed = status.motion != null;
    const timingsValid = !customTiming || script.commissioning_waypoints.every(validTiming);
    byId('jogTiming').hidden = !timed;
    byId('apply').disabled = !ready || (timed && !byId('jogDuration').validity.valid);
    byId('apply').textContent = calJ5
        ? 'Apply J5 calibration jog (1–2°)'
        : isPhysical
            ? (singleJoint !== null ? `Apply physical target (J${singleJoint}, ≤15°)` : 'Apply physical target')
            : 'Apply virtual target';
    sliders.forEach((input, idx) => {
        const locked = (singleJoint !== null && idx !== singleJoint) || (calJ5 && idx !== 5) || (calJ5 && idx === 5);
        input.disabled = locked;
        if (locked && Array.isArray(status.angles)) {
            input.value = status.angles[idx];
            byId(`value${idx}`).textContent = `${status.angles[idx]}°`;
        }
    });
    for (const button of document.querySelectorAll('.nudge-btn')) {
        const idx = Number(button.dataset.nudgeJoint);
        button.disabled = (singleJoint !== null && idx !== singleJoint) || (calJ5 && idx !== 5);
    }
    const homeReady = ready && !calJ5 && status.guarded && home !== null;
    if (!homeReady) homeEdit = null;
    byId('homeConfirmation').hidden = homeEdit === null;
    byId('returnHome').disabled = byId('setHome').disabled = !homeReady || homeEdit !== null;
    byId('homePose').textContent = home
        ? `Arm 2 ${home.saved ? 'saved Home' : 'unverified Mentor Home'} · ${home.angles.map(a => `${a}°`).join(' · ')}${status.guarded ? '' : ' · Requires guarded motion'}`
        : 'Arm 2 Home unavailable';
    if (transitionEdit !== null && (!status.owns || !status.fresh)) transitionEdit = null;
    byId('transitionConfirmation').hidden = transitionEdit === null;
    byId('insertTransition').disabled = !transition?.saved || script.steps.length >= 30;
    byId('transitionPose').textContent = transition?.saved
        ? `Arm 2 saved Transition Pose · ${transition.angles.map(a => `${a}°`).join(' · ')}`
        : 'Arm 2 Transition Pose unset (teach and capture before PICK/PLACE handoff)';
    const disarmed = status.owns && status.fresh && !status.pending && !busy && status.state === 'DISARMED';
    const physicalEnabled = Boolean(status.allow_physical);
    byId('probeI2c').disabled = !physicalEnabled || !disarmed;
    byId('applyMap').disabled = !physicalEnabled || !disarmed || !byId('chkConfirmWiring').checked;
    byId('seedPose').disabled = !physicalEnabled || !disarmed;
    byId('applyGripperLimits').disabled = !physicalEnabled || !disarmed;
    const stationary = !status.motion || status.motion.phase === 'IDLE';
    const inhibited = !status.outputs || status.outputs === 'INHIBITED';
    const canSwitchJ5Mode = physicalEnabled && disarmed && inhibited && stationary;
    const j5ModeSelect = byId('j5MotionMode');
    j5ModeSelect.disabled = !canSwitchJ5Mode;
    j5ModeSelect.title = canSwitchJ5Mode
        ? 'Switch J5 between S-Curve interpolation and experimental Direct PWM'
        : 'Requires disarmed, inhibited, and stationary state with --allow-physical';
    if (!busy && !status.pending) {
        j5ModeSelect.value = status.direct_gripper ? 'direct' : 'scurve';
    }
    const pulse = status.j5_pulse;
    byId('j5PulseRange').textContent = pulse
        ? `J5 PWM: ${pulse.min_us}–${pulse.max_us} µs (${pulse.min_ticks}–${pulse.max_ticks} ticks)`
        : 'J5 PWM: 500–2500 µs (102–512 ticks)';
    byId('syncSliders').disabled = !status.fresh || !Array.isArray(status.angles);
    if (Array.isArray(status.limits) && status.limits.length === 6) {
        jogLimits[5] = [...status.limits[5]];
        byId('servo5').min = jogLimits[5][0];
        byId('servo5').max = jogLimits[5][1];
        byId('initPose5').min = jogLimits[5][0];
        byId('initPose5').max = jogLimits[5][1];
    }
    const checksOk = byId('chkPhysicalReady').checked;
    const mapReady = Array.isArray(status.channel_map) && status.channel_map.length === 6;
    const poseReady = Array.isArray(status.pose_seeded) && status.pose_seeded.length === 6;
    const probeOk = Boolean(status.probe?.ok);
    const j5LimitsVerified = Boolean(status.j5_limits_verified);
    const j5PoseVerified = Boolean(status.j5_pose_verified);
    const j5Verified = j5LimitsVerified && j5PoseVerified;
    const selectedSingle = Number(byId('singleJointSelect').value);
    byId('seedPoseStatus').textContent = poseReady
        ? `Pose: [${status.pose_seeded.join(',')}]`
        : 'Pose not seeded';
    byId('seedPoseStatus').className = `status-badge ${poseReady ? 'status-connected' : 'status-disconnected'}`;
    byId('j5LimitsStatus').textContent = j5LimitsVerified ? 'J5 Limits: Physically verified' : 'J5 Limits: Accepted (unverified)';
    byId('j5LimitsStatus').className = `status-badge ${j5LimitsVerified ? 'status-connected' : 'status-disconnected'}`;
    byId('j5PoseStatus').textContent = j5PoseVerified
        ? 'J5 Position: Physically verified'
        : (poseReady ? 'J5 Position: Unverified (seeded only)' : 'J5 Position: Unverified');
    byId('j5PoseStatus').className = `status-badge ${j5PoseVerified ? 'status-connected' : 'status-disconnected'}`;
    byId('probeStatus').textContent = status.probe
        ? (status.probe.ok ? `I2C OK (${status.probe.address})` : `I2C FAIL (${status.probe.address})`)
        : 'I2C unverified';
    byId('probeStatus').className = `status-badge ${probeOk ? 'status-connected' : 'status-disconnected'}`;
    if (mapReady) {
        byId('savedMapStatus').textContent = `Active Map: [${status.channel_map.join(',')}]`;
        byId('savedMapStatus').className = 'status-badge status-connected';
        status.channel_map.forEach((ch, idx) => {
            if (byId(`mapCh${idx}`).value === '') byId(`mapCh${idx}`).value = String(ch);
        });
    }
    byId('verifyJ5Pose').disabled = !physicalEnabled || !disarmed || !inhibited || !stationary || !poseReady || !byId('chkJ5PoseVerified').checked;
    byId('verifyJ5Limits').disabled = !physicalEnabled || !disarmed || !inhibited || !stationary || !probeOk || !mapReady || !byId('chkJ5LimitsVerified').checked;
    byId('authSingle').disabled = !physicalEnabled || !disarmed || !probeOk || !mapReady || !poseReady || !checksOk || (selectedSingle === 5 && !j5Verified);
    byId('authFull').disabled = !physicalEnabled || !disarmed || !probeOk || !mapReady || !poseReady || !checksOk || !j5Verified;
    byId('authCalibrateJ5').disabled = !physicalEnabled || !disarmed || !probeOk || !mapReady || !poseReady || !checksOk || !byId('chkCalibrateJ5Ready').checked;
    byId('inhibitOutputs').disabled = !physicalEnabled || !status.owns || !status.fresh || status.pending || busy;
    byId('capture').disabled = !ready || saving;
    byId('runSimulation').disabled = !ready || calJ5 || !script.steps.length || previewFrame !== null ||
        !timingsValid || (customTiming && !timed);
    byId('runSimulation').textContent = isPhysical
        ? (customTiming ? 'Run timed physical scenario' : 'Run physical scenario')
        : (customTiming ? 'Run timed controller simulation' : 'Run controller with built-in timing');
    byId('timingSupport').textContent = customTiming
        ? (timed ? 'The virtual controller extends a move if needed to stay within its simulation limits.'
            : 'This controller cannot play custom timing. Custom timing remains available in browser preview.')
        : 'Built-in timing uses virtual velocity limits and 120 ms settling. Edit timing to enable custom timing.';
    byId('preview').disabled = !script.steps.length || !timingsValid || previewFrame !== null;
    byId('cancelPreview').disabled = previewFrame === null;
    byId('export').disabled = !script.steps.length;
    byId('connStatus').textContent = status.state || 'Disconnected';
    byId('connStatus').className = `status-badge ${status.state === 'FAULT' ? 'status-error' : status.fresh ? 'status-connected' : 'status-disconnected'}`;
    byId('telemetryPort').textContent = status.port ? (status.baudrate ? `${status.port} @ ${status.baudrate}` : status.port) : '—';
    byId('telemetryFirmware').textContent = status.firmware || '—';
    byId('telemetryHb').textContent = status.heartbeat_age_ms != null ? `${status.heartbeat_age_ms} ms` : '—';
    byId('faultStatus').textContent = `Fault ${status.fault || '—'}`;
    byId('outputStatus').textContent = status.outputs === 'INHIBITED' ? 'VIRTUAL · Inhibited'
        : status.outputs === 'PHYSICAL_FULL' ? 'PHYSICAL · Full Arm'
        : status.outputs === 'PHYSICAL_CALIBRATE_5' ? 'CALIBRATION · J5 Only (1–2°)'
        : typeof status.outputs === 'string' && status.outputs.startsWith('PHYSICAL_SINGLE_') ? `PHYSICAL · Single Joint ${status.outputs.slice(-1)}`
        : 'Unconfirmed';
    byId('outputStatus').className = `status-badge ${status.outputs === 'INHIBITED' ? 'status-connected' : status.outputs ? 'status-error' : 'status-disconnected'}`;
    const blockers = gateBlockers();
    const hintText = blockers.length ? `Blocked: ${blockers.join(' ')}` : 'Ready for teaching commands.';
    byId('teachingGateHint').textContent = status.state === 'READY'
        ? (status.outputs === 'INHIBITED' ? 'VIRTUAL · Inhibited (sliders move virtual model only).' : `${status.outputs} active — move slider or nudge to command servo.`)
        : hintText;
    byId('apply').title = byId('apply').disabled ? hintText : 'Move to slider target';
    byId('runSimulation').title = byId('runSimulation').disabled ? hintText : 'Run scenario on controller';
    byId('angles') && (byId('angles').textContent = status.angles?.map(a => `${a}°`).join(' · ') || '—');
    sliders.forEach((_, index) => {
        byId(`commanded${index}`).textContent = status.angles ? `${status.angles[index]}°` : '—';
    });
    const motion = status.motion;
    if (status.state === 'RUNNING') {
        byId('motionStatus').textContent = motion
            ? `${motion.phase} · Waypoint ${motion.waypoint} of ${motion.total} · Move ${motion.duration_ms} ms · Settle ${motion.delay_ms} ms`
            : 'RUNNING · Movement and settling share one status on this controller';
    } else {
        byId('motionStatus').textContent = status.fault === 'STOP' && status.state === 'FAULT' ? 'STOPPED'
            : status.state === 'READY'
                ? (isPhysical ? `IDLE · Ready for ${status.outputs}` : 'IDLE · Ready for virtual commands')
                : status.state || 'Disconnected';
    }
}

async function post(path, data, timeout) {
    const response = await fetch(path, {
        method: 'POST', headers: {'Content-Type': 'application/json', 'X-HMI-Token': token, 'X-HMI-Client': client},
        body: JSON.stringify(data), signal: AbortSignal.timeout(timeout)
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error);
    return result;
}

async function request(action, data = {}) {
    status = await post(`/api/control/${action}`, data, 650);
    if (status.error) note(status.error);
}

async function perform(action, data) {
    // STOP remains independent of an outstanding command or poll in this page.
    if (busy && action !== 'stop') return;
    const alreadyBusy = busy;
    busy = true;
    render();
    try {
        note('');
        await request(action, data);
    } catch (error) {
        if ((action === 'run' || action === 'run-timed') && Array.isArray(status.angles)) {
            setTargets(status.angles);
        }
        note(action === 'stop' ? `Software STOP unconfirmed. ${error.message}` : error.message);
    } finally {
        if (!alreadyBusy) busy = false;
        render();
    }
}

async function fetchLogs() {
    if (logPaused || document.visibilityState !== 'visible') return;
    try {
        const data = await post('/api/control/logs', {since_id: lastLogId}, 650);
        if (data.logs?.length) {
            serialLogs.push(...data.logs);
            if (serialLogs.length > 500) serialLogs.splice(0, serialLogs.length - 500);
            lastLogId = serialLogs[serialLogs.length - 1].id;
            renderLogs();
        }
    } catch (_) {}
}

function startHeartbeat() {
    if (typeof Worker !== 'undefined') {
        if (heartbeatWorker !== null) heartbeatWorker.terminate();
        heartbeatWorker = new Worker('/keepalive-worker.js');
        heartbeatWorker.onmessage = event => {
            const msg = event.data || {};
            if (msg.type === 'status') {
                if (!busy) {
                    status = msg.status;
                    if (status.error) note(status.error);
                    render();
                    fetchLogs();
                }
            } else if (msg.type === 'error' && !busy) {
                status = {};
                note('Commissioning server unavailable. Software STOP unconfirmed.');
                render();
            }
        };
        heartbeatWorker.postMessage({type: 'start', token, client});
        return;
    }
    setInterval(async () => {
        if (busy) return;
        try {
            await request('poll');
            await fetchLogs();
        } catch (_) {
            status = {};
            note('Commissioning server unavailable. Software STOP unconfirmed.');
        }
        render();
    }, 250);
}

function validStep(step) {
    return Array.isArray(step) && step.length === 6 && step.every((angle, index) =>
        Number.isInteger(angle) && angle >= limits[index][0] && angle <= limits[index][1]);
}

function validTiming(value) {
    return value && Number.isInteger(value.duration_ms) && value.duration_ms >= 100 && value.duration_ms <= 10000 &&
        Number.isInteger(value.delay_ms) && value.delay_ms >= 0 && value.delay_ms <= 10000;
}

function validateScript(value, {allowEmpty = false} = {}) {
    if (value?.version !== '2.0' || !Array.isArray(value.steps) || (!allowEmpty && !value.steps.length) ||
        value.steps.length > 30 || !value.steps.every(validStep)) throw new Error('Expected Mentor v2 JSON with 1–30 valid six-angle waypoints.');
    if (value.commissioning_preview !== undefined && !validTiming(value.commissioning_preview)) {
        throw new Error('Move duration must be 100–10000 ms and waypoint delay 0–10000 ms, in whole milliseconds.');
    }
    if (value.commissioning_waypoints !== undefined && (!Array.isArray(value.commissioning_waypoints) ||
        value.commissioning_waypoints.length !== value.steps.length || !value.commissioning_waypoints.every(validTiming))) {
        throw new Error('Each waypoint must have valid move duration and settling delay.');
    }
}

function openScript(value = {version: '2.0', name: '', steps: []}, savedScenario = null) {
    cancelPreview('');
    script = structuredClone(value);
    customTiming = value.commissioning_waypoints !== undefined || value.commissioning_preview !== undefined;
    saved = savedScenario;
    dirty = false;
    byId('scenarioName').value = typeof value.name === 'string' ? value.name.slice(0, 80) : '';
    script.commissioning_waypoints ??= script.steps.map(() => ({...(value.commissioning_preview ?? defaultTiming)}));
    byId('previewAngles').textContent = '';
    renderSteps();
}

function scenarioDocument() {
    const document = {...script};
    if (!customTiming) delete document.commissioning_waypoints;
    return document;
}

function draft() {
    const name = byId('scenarioName').value.trim();
    if (!name || name.length > 80) throw new Error('Enter a scenario name of 1–80 characters.');
    const document = {...scenarioDocument(), name, target_color: null, commissioning_status: 'virtual_only_unverified'};
    validateScript(document);
    return document;
}

function browserSaved() {
    const entries = JSON.parse(localStorage.getItem(storageKey) || '[]');
    if (!Array.isArray(entries) || entries.some(entry => typeof entry?.name !== 'string')) {
        throw new Error('Browser saves could not be read. The original data is still in browser storage.');
    }
    return entries;
}

function fillSelect(id, entries, name = byId(id).value) {
    const select = byId(id);
    select.replaceChildren(new Option('Select a saved scenario', ''),
        ...entries.map(entry => new Option(entry.name, entry.name)));
    select.value = entries.some(entry => entry.name === name) ? name : '';
}

function refreshBrowserSaves() {
    fillSelect('browserScenarios', browserSaved());
    byId('openBrowser').disabled = byId('migrateBrowser').disabled = !byId('browserScenarios').value;
}

function showServerSaves(entries, name) {
    serverScenarios = entries;
    fillSelect('savedScenarios', entries, name);
    byId('openSaved').disabled = !byId('savedScenarios').value;
}

const storedRequest = (operation, body = {}) => post(`/api/scenario-store/${operation}`, body, 2500);
const discardChanges = () => !dirty || confirm('Discard unsaved changes to this scenario?');

async function saveScenario(copy = false) {
    const current = draft();
    if (copy) {
        const name = prompt('Name for the duplicate scenario', `${current.name.slice(0, 75)} copy`);
        if (name === null) return;
        current.name = name.trim();
        if (!current.name || current.name.length > 80) throw new Error('Enter a scenario name of 1–80 characters.');
        if (!discardChanges()) return;
    }
    const original = copy ? null : saved;
    if (original && current.name !== original.name && !confirm(`Rename “${original.name}” to “${current.name}”?`)) return;
    const {entries, scenario} = await storedRequest('save', {scenario: current, previous: original});
    showServerSaves(entries, scenario.name);
    openScript(scenario, scenario);
    note(copy ? 'Duplicate saved.' : 'Scenario saved on this computer.');
}

function markEdited(rebuild = true) {
    dirty = true;
    cancelPreview('');
    byId('previewAngles').textContent = '';
    if (rebuild) renderSteps();
    else byId('saveStatus').textContent = 'Unsaved changes';
}

const targets = () => sliders.map(input => Number(input.value));

function setTargets(step) {
    sliders.forEach((input, index) => {
        input.value = step[index];
        byId(`value${index}`).textContent = `${input.value}°`;
    });
}

function addStep(step) {
    if (!validStep(step) || script.steps.length >= 30) return note('Cannot add waypoint. Limit is 30 valid steps.');
    script.steps.push([...step]);
    script.commissioning_waypoints.push({...defaultTiming});
    markEdited();
    return true;
}

function renderTransitionAlignment() {
    const el = byId('transitionAlignment');
    if (!transition?.saved || !script.steps.length) {
        el.textContent = '';
        return;
    }
    const name = byId('scenarioName').value.trim().toUpperCase();
    const target = transition.angles;
    const matchPose = step => step && [0, 1, 2, 3, 4].every(j => step[j] === target[j]);
    if (name.startsWith('PICK_')) {
        el.textContent = matchPose(script.steps[script.steps.length - 1])
            ? 'Transition pose aligned: last PICK waypoint matches Transition Pose (J0–J4).'
            : 'Transition pose not yet aligned: end PICK scenario at the common Transition Pose (J0–J4).';
    } else if (name.startsWith('PLACE_')) {
        el.textContent = matchPose(script.steps[0])
            ? 'Transition pose aligned: first PLACE waypoint matches Transition Pose (J0–J4).'
            : 'Transition pose not yet aligned: start PLACE scenario from the common Transition Pose (J0–J4).';
    } else {
        el.textContent = '';
    }
}

function renderSteps() {
    byId('saveStatus').textContent = dirty ? 'Unsaved changes' : saved ? 'Saved on this computer' : 'Unsaved worksheet';
    byId('delete').disabled = !saved;
    byId('duplicate').disabled = !script.steps.length;
    byId('save').disabled = !script.steps.length;
    byId('clearSteps').disabled = !script.steps.length;
    renderTransitionAlignment();
    byId('scenarioList').replaceChildren(...script.steps.map((step, index) => {
        const row = document.createElement('div');
        row.className = 'step-item';
        const label = document.createElement('span');
        label.className = 'step-text';
        label.textContent = `${index + 1}. ${step.map(value => `${value}°`).join(' · ')}`;
        row.append(label);
        const settings = script.commissioning_waypoints[index];
        const timingRow = document.createElement('div');
        timingRow.className = 'preview-timing';
        for (const [key, title, min] of [['duration_ms', 'Move duration (ms)', 100], ['delay_ms', 'Settling delay (ms)', 0]]) {
            const label = document.createElement('label');
            label.textContent = title;
            const input = document.createElement('input');
            input.type = 'number';
            input.min = min;
            input.max = 10000;
            input.required = true;
            input.className = 'hmi-input';
            input.setAttribute('aria-label', `${title} — waypoint ${index + 1}`);
            input.value = Number.isFinite(settings[key]) ? settings[key] : '';
            input.addEventListener('input', () => {
                settings[key] = input.valueAsNumber;
                customTiming = true;
                markEdited(false);
                render();
            });
            label.append(input);
            timingRow.append(label);
        }
        row.append(timingRow);
        const move = offset => {
            const next = index + offset;
            [script.steps[index], script.steps[next]] = [script.steps[next], script.steps[index]];
            const timings = script.commissioning_waypoints;
            [timings[index], timings[next]] = [timings[next], timings[index]];
        };
        const actions = [
            ['To sliders', () => setTargets(step)],
            ['Replace', () => { script.steps[index] = targets(); }],
            ['Move up', () => move(-1), index === 0],
            ['Move down', () => move(1), index === script.steps.length - 1],
            ['Duplicate waypoint', () => {
                script.steps.splice(index + 1, 0, [...step]);
                script.commissioning_waypoints.splice(index + 1, 0, {...settings});
            }, script.steps.length >= 30],
            ['Remove', () => { script.steps.splice(index, 1); script.commissioning_waypoints.splice(index, 1); }]
        ];
        for (const [text, act, disabled = false] of actions) {
            const button = document.createElement('button');
            button.className = 'btn btn-secondary';
            button.textContent = text;
            button.disabled = disabled;
            button.setAttribute('aria-label', `${text} — waypoint ${index + 1}`);
            button.addEventListener('click', () => {
                act();
                if (text !== 'To sliders') markEdited();
            });
            row.append(button);
        }
        return row;
    }));
    render();
}

function cancelPreview(message = 'Preview canceled.') {
    if (previewFrame !== null) cancelAnimationFrame(previewFrame);
    previewFrame = null;
    byId('previewStatus').textContent = message;
    if (script) render();
}

function startPreview() {
    const steps = script.steps;
    const initial = status.angles ?? targets();
    // Match the timed firmware's 20 ms grid and virtual quintic speed/acceleration limits.
    let end = 0;
    const segments = steps.map((step, index) => {
        const from = index === 0 ? initial : steps[index - 1];
        const distance = Math.max(...step.map((angle, joint) => Math.abs(angle - from[joint])));
        const {duration_ms, delay_ms} = script.commissioning_waypoints[index];
        const legacyMs = Math.max(20, 1875 * distance / 45);
        const minimumMs = customTiming
            ? Math.max(legacyMs, duration_ms, 1000 * Math.sqrt(5.773503 * distance / 90))
            : legacyMs;
        const duration = 20 * Math.ceil(minimumMs / 20);
        const delay = customTiming ? delay_ms : 120;
        const segment = {from, step, start: end, duration, delay};
        end += duration + delay;
        return segment;
    });
    if (end + 2000 + (customTiming ? 20 * steps.length : 0) > 60000) {
        return note('Scenario exceeds the controller’s 60 s limit.');
    }
    const start = performance.now();
    let lastLabel = '';
    function frame(now) {
        const elapsed = Math.max(0, now - start);
        const active = segments.findIndex(segment => elapsed < segment.start + segment.duration + segment.delay);
        const index = active < 0 ? steps.length - 1 : active;
        const {from, step, start: offset, duration} = segments[index];
        const t = Math.min(1, (elapsed - offset) / duration);
        const blend = t * t * t * (10 + t * (-15 + 6 * t));
        const angles = step.map((angle, joint) => Math.round(from[joint] + (angle - from[joint]) * blend));
        byId('previewAngles').textContent = `Preview angles · ${angles.map(angle => `${angle}°`).join(' · ')}`;
        if (active < 0) {
            cancelPreview(`Preview complete · ${steps.length} of ${steps.length} waypoints.`);
            return;
        }
        const label = `Waypoint ${index + 1} of ${steps.length} · ${t < 1 ? 'Moving' : 'Settling'} · Move ${duration} ms`;
        if (label !== lastLabel) byId('previewStatus').textContent = lastLabel = label;
        previewFrame = requestAnimationFrame(frame);
    }
    previewFrame = requestAnimationFrame(frame);
    render();
}

for (const button of document.querySelectorAll('.nav-item')) {
    button.addEventListener('click', () => {
        for (const item of document.querySelectorAll('.nav-item, .view-section')) item.classList.remove('active');
        button.classList.add('active');
        byId(`view-${button.dataset.view}`).classList.add('active');
        byId('activeViewTitle').textContent = button.textContent.trim();
    });
}
sliders.forEach((input, index) => {
    input.addEventListener('input', () => { byId(`value${index}`).textContent = `${input.value}°`; });
    input.addEventListener('change', () => {
        if (status.owns && status.fresh && !status.pending && !busy && status.state === 'READY') {
            dispatchTargetMove();
        }
    });
});
for (const button of document.querySelectorAll('.nudge-btn')) {
    button.addEventListener('click', () => {
        const joint = Number(button.dataset.nudgeJoint);
        const delta = Number(button.dataset.nudgeDelta);
        const slider = sliders[joint];
        const next = Math.min(jogLimits[joint][1], Math.max(jogLimits[joint][0], Number(slider.value) + delta));
        slider.value = next;
        byId(`value${joint}`).textContent = `${next}°`;
        if (status.owns && status.fresh && !status.pending && !busy && status.state === 'READY') {
            dispatchTargetMove();
        }
    });
}
byId('syncSliders').addEventListener('click', () => {
    if (Array.isArray(status.angles)) {
        setTargets(status.angles);
        note('Synced sliders to controller angles.');
    }
});
byId('applyGripperLimits').addEventListener('click', () => {
    const lo = byId('limitMin5').valueAsNumber;
    const hi = byId('limitMax5').valueAsNumber;
    if (!Number.isInteger(lo) || !Number.isInteger(hi) || lo < 0 || hi > 180 || lo > hi) {
        return note('Enter valid integer Gripper limits (0 <= min <= max <= 180).');
    }
    const nextLimits = [[0, 180], [0, 180], [0, 180], [0, 180], [0, 180], [lo, hi]];
    perform('set-limits', {limits: nextLimits}).then(() => {
        jogLimits[5] = [lo, hi];
        const clamped = Math.min(hi, Math.max(lo, Number(sliders[5].value)));
        sliders[5].min = lo;
        sliders[5].max = hi;
        sliders[5].value = clamped;
        byId('value5').textContent = `${clamped}°`;
        byId('chkJ5LimitsVerified').checked = false;
        refreshHardwareConfig();
    });
});
byId('j5MotionMode').addEventListener('change', () => {
    const select = byId('j5MotionMode');
    const mode = select.value;
    perform('set-direct-gripper', {mode}).catch(() => {
        select.value = status.direct_gripper ? 'direct' : 'scurve';
    });
});
for (const [button, action] of [['arm', 'arm'], ['reset', 'reset'], ['stop', 'stop'], ['disconnectBtn', 'disconnect']]) {
    byId(button).addEventListener('click', () => {
        if (action === 'stop' && previewFrame !== null) cancelPreview();
        perform(action);
    });
}
byId('connectBtn').addEventListener('click', () => {
    const payload = {};
    if (byId('portSelect').value && byId('portSelect').value !== 'simulator') {
        payload.port = byId('portSelect').value;
        payload.baudrate = Number(byId('baudrate').value);
    }
    perform('connect', payload);
});
byId('refreshPorts').addEventListener('click', refreshPorts);
byId('logFilter').addEventListener('change', renderLogs);
byId('logSearch').addEventListener('input', renderLogs);
byId('logHideNoisy').addEventListener('change', renderLogs);
byId('logPause').addEventListener('click', () => {
    logPaused = !logPaused;
    byId('logPause').textContent = logPaused ? 'Resume' : 'Pause';
});
byId('logClear').addEventListener('click', async () => {
    try {
        await post('/api/control/clear-logs', {}, 650);
        serialLogs = [];
        renderLogs();
    } catch (error) { note(error.message); }
});
byId('logExport').addEventListener('click', () => {
    const text = serialLogs.map(e => `[${e.ts}] [${e.dir}/${e.level}] ${e.text}`).join('\n') + '\n';
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([text], {type: 'text/plain'}));
    a.download = `kilo-arm-serial-${new Date().toISOString().replace(/[:.]/g, '-')}.log`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
});
byId('chkPhysicalReady').addEventListener('change', render);
byId('singleJointSelect').addEventListener('change', render);
byId('chkJ5PoseVerified').addEventListener('change', render);
byId('chkJ5LimitsVerified').addEventListener('change', render);
byId('chkCalibrateJ5Ready').addEventListener('change', render);
byId('verifyJ5Pose').addEventListener('click', () => {
    if (!Array.isArray(status.pose_seeded) || status.pose_seeded.length !== 6) {
        return note('Set Resting Pose before confirming the physical J5 position.');
    }
    perform('verify-j5-pose', {angle: status.pose_seeded[5], confirmed_physical_j5_pose: true});
});
byId('verifyJ5Limits').addEventListener('click', () => {
    const pulse = status.j5_pulse || {min_us: 500, max_us: 2500};
    perform('verify-j5-limits', {
        min_angle: jogLimits[5][0],
        max_angle: jogLimits[5][1],
        min_us: pulse.min_us,
        max_us: pulse.max_us,
        confirmed_mechanical_limits: true,
    }).then(() => refreshHardwareConfig());
});
byId('probeI2c').addEventListener('click', () => perform('probe'));
byId('chkConfirmWiring').addEventListener('change', render);
byId('loadMentorMapPreset').addEventListener('click', () => {
    [0, 1, 8, 3, 4, 5].forEach((ch, idx) => { byId(`mapCh${idx}`).value = String(ch); });
    byId('chkConfirmWiring').checked = false;
    render();
    note('Loaded Mentor preset [0, 1, 8, 3, 4, 5]. Confirm against actual physical wiring before applying.');
});
byId('applyMap').addEventListener('click', () => {
    const channels = [0, 1, 2, 3, 4, 5].map(i => byId(`mapCh${i}`).valueAsNumber);
    if (channels.some(ch => !Number.isInteger(ch) || ch < 0 || ch > 15) || new Set(channels).size !== 6) {
        return note('Enter six unique PCA9685 channels in 0–15.');
    }
    if (!byId('chkConfirmWiring').checked) {
        return note('Confirm the PCA9685 channels against the actual physical wiring before applying.');
    }
    perform('set-map', {channels, confirmed_wiring: true}).then(() => { refreshSavedMap(); refreshHardwareConfig(); });
});
byId('seedPose').addEventListener('click', () => {
    const angles = [0, 1, 2, 3, 4, 5].map(i => byId(`initPose${i}`).valueAsNumber);
    if (angles.some((a, i) => !Number.isInteger(a) || a < jogLimits[i][0] || a > jogLimits[i][1])) {
        return note(`Enter all six resting joint angles within valid joint limits (J0–J4: 0–180°, J5: ${jogLimits[5][0]}–${jogLimits[5][1]}°).`);
    }
    perform('set-pose', {angles}).then(() => {
        setTargets(angles);
        syncedOnce = true;
    });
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
async function authorizeAndArm(payload) {
    await perform('authorize-physical', payload);
    const deadline = performance.now() + 2000;
    while (performance.now() < deadline && status.pending) {
        await new Promise(r => setTimeout(r, 40));
    }
    if (status.state === 'DISARMED' && !status.pending) {
        await perform('arm');
    }
}
byId('authSingle').addEventListener('click', () => {
    authorizeAndArm({mode: 'single', joint: Number(byId('singleJointSelect').value), checks: physicalChecks()});
});
byId('authFull').addEventListener('click', () => {
    authorizeAndArm({mode: 'full', checks: physicalChecks()});
});
byId('authCalibrateJ5').addEventListener('click', () => {
    authorizeAndArm({mode: 'calibrate_j5', checks: physicalChecks(), calibration_acknowledged: true});
});
byId('inhibitOutputs').addEventListener('click', () => perform('inhibit'));
byId('setTransition').addEventListener('click', () => {
    const angles = targets();
    transitionEdit = {angles, confirmed: true, previous: transition?.saved ? transition.angles : null};
    byId('transitionReplacement').textContent = `Save ${angles.map(a => `${a}°`).join(' · ')} as Arm 2 Transition Pose?`;
    render();
    byId('confirmTransition').focus();
});
byId('cancelTransition').addEventListener('click', () => {
    transitionEdit = null;
    render();
    byId('setTransition').focus();
});
byId('confirmTransition').addEventListener('click', async () => {
    const replacement = transitionEdit;
    if (replacement === null) return;
    busy = true;
    render();
    try {
        ({transition} = await post('/api/control/set-transition', replacement, 650));
        transitionEdit = null;
        note('Arm 2 Transition Pose saved.');
        renderSteps();
    } catch (error) {
        note(error.message);
        await refreshTransition();
    } finally {
        busy = false;
        render();
    }
});
byId('insertTransition').addEventListener('click', () => {
    if (transition?.saved && addStep(transition.angles)) {
        note(`Added Transition Pose at waypoint ${script.steps.length}.`);
    }
});
byId('clearSteps').addEventListener('click', () => {
    if (!script.steps.length || !confirm('Clear all waypoints in this worksheet?')) return;
    script.steps = [];
    script.commissioning_waypoints = [];
    markEdited();
});
byId('jogDuration').addEventListener('input', render);
byId('returnHome').addEventListener('click', () => {
    perform('return-home').then(() => {
        if (home?.angles) setTargets(home.angles);
    });
});
byId('setHome').addEventListener('click', () => {
    const angles = targets();
    homeEdit = {angles, confirmed: true, previous: home.saved ? home.angles : null};
    byId('homeReplacement').textContent = `Save ${angles.map(a => `${a}°`).join(' · ')} as Arm 2 Home?`;
    render();
    byId('confirmHome').focus();
});
byId('cancelHome').addEventListener('click', () => {
    homeEdit = null;
    render();
    byId('setHome').focus();
});
byId('confirmHome').addEventListener('click', async () => {
    const replacement = homeEdit;
    if (replacement === null) return;
    busy = true;
    render();
    try {
        ({home} = await post('/api/control/set-home', replacement, 650));
        note('Arm 2 Home saved.');
    } catch (error) {
        note(error.message);
        await refreshHome();
    } finally {
        busy = false;
        render();
    }
});
function dispatchTargetMove() {
    let step = targets();
    const singleJoint = activeSingleJoint();
    if (isCalibrateJ5() && Array.isArray(status.angles)) {
        step = [...status.angles];
        step[5] = Number(sliders[5].value);
        const delta = Math.abs(step[5] - status.angles[5]);
        if (delta < 1 || delta > 2) {
            setTargets(status.angles);
            return note(`J5 Calibration Mode allows 1–2° diagnostic jogs only (current J5: ${status.angles[5]}°).`);
        }
    } else if (singleJoint !== null && Array.isArray(status.angles)) {
        step = [...status.angles];
        step[singleJoint] = Number(sliders[singleJoint].value);
        if (Math.abs(step[singleJoint] - status.angles[singleJoint]) > 15) {
            setTargets(status.angles);
            return note(`Single-joint mode limits each move to ±15° (current J${singleJoint}: ${status.angles[singleJoint]}°). Move in ≤15° steps or use Arm Full-Arm.`);
        }
    }
    if (Array.isArray(status.angles) && step.every((v, i) => v === status.angles[i])) {
        return;
    }
    const scenario = {version: '2.0', steps: [step]};
    if (status.motion != null) {
        scenario.commissioning_waypoints = [{duration_ms: byId('jogDuration').valueAsNumber, delay_ms: 0}];
    }
    perform(status.motion != null ? 'run-timed' : 'run', {scenario});
}
byId('apply').addEventListener('click', dispatchTargetMove);
byId('runSimulation').addEventListener('click', () => perform('run', {scenario: scenarioDocument()}));
byId('preview').addEventListener('click', startPreview);
byId('cancelPreview').addEventListener('click', () => cancelPreview());
byId('capture').addEventListener('click', () => {
    if (addStep(status.angles)) note(`Captured commanded waypoint ${script.steps.length}.`);
});
byId('append').addEventListener('click', () => addStep(targets()));
byId('scenarioName').addEventListener('input', () => markEdited(false));
byId('newScenario').addEventListener('click', () => {
    if (!discardChanges()) return;
    openScript();
    byId('scenarioName').focus();
    note('');
});
for (const [id, action] of [
    ['save', () => saveScenario()],
    ['duplicate', () => saveScenario(true)],
    ['delete', async () => {
        if (!confirm(`Delete saved scenario “${saved.name}”?`) || !discardChanges()) return;
        const {entries} = await storedRequest('delete', {previous: saved});
        showServerSaves(entries, '');
        openScript();
        note('Scenario deleted.');
    }],
    ['openSaved', async () => {
        const name = byId('savedScenarios').value;
        showServerSaves(await storedRequest('list'), name);
        const value = serverScenarios.find(entry => entry.name === name);
        validateScript(value);
        if (!discardChanges()) return;
        openScript(value, value);
        note('');
    }],
    ['openBrowser', () => {
        const value = browserSaved().find(entry => entry.name === byId('browserScenarios').value);
        validateScript(value);
        if (!discardChanges()) return;
        openScript(value);
        note('Opened a browser copy. Save to create a server scenario.');
    }],
    ['migrateBrowser', async () => {
        const value = browserSaved().find(entry => entry.name === byId('browserScenarios').value);
        validateScript(value);
        if (!confirm(`Copy “${value.name}” to the server and keep the browser original?`)) return;
        const {entries, scenario} = await storedRequest('save', {scenario: value});
        showServerSaves(entries, scenario.name);
        note('Copied to the server. The browser original is still available.');
    }]
]) {
    byId(id).addEventListener('click', async () => {
        if (saving) return;
        const panel = byId('studioEditor');
        saving = panel.inert = true;
        render();
        try { await action(); } catch (error) { note(error.message); }
        finally {
            saving = panel.inert = false;
            render();
        }
    });
}
byId('savedScenarios').addEventListener('change', event => { byId('openSaved').disabled = !event.target.value; });
byId('browserScenarios').addEventListener('change', event => {
    byId('openBrowser').disabled = byId('migrateBrowser').disabled = !event.target.value;
});
window.addEventListener('storage', event => {
    if (event.key === storageKey || event.key === null) {
        try { refreshBrowserSaves(); } catch (error) { note(error.message); }
    }
});
window.addEventListener('beforeunload', event => {
    if (dirty) { event.preventDefault(); event.returnValue = true; }
});
byId('load').addEventListener('click', async () => {
    try {
        const response = await fetch(`/api/scenarios/${byId('scenarioFileSelect').value}`);
        if (!response.ok) throw new Error('Worksheet unavailable.');
        const value = await response.json();
        validateScript(value, {allowEmpty: true});
        if (discardChanges()) { openScript(value); note(''); }
    } catch (error) { note(error.message); }
});
byId('import').addEventListener('change', async event => {
    try {
        const file = event.target.files[0];
        if (!file) return;
        if (file.size > 8192) throw new Error('Worksheet file exceeds 8 KiB.');
        const value = JSON.parse(await file.text());
        validateScript(value);
        if (discardChanges()) { openScript(value); markEdited(); note('Imported worksheet. Save to keep it locally.'); }
    } catch (error) { note(error.message); }
    finally { event.target.value = ''; }
});
byId('export').addEventListener('click', () => {
    let value;
    try { value = draft(); } catch (error) { note(error.message); return; }
    const download = document.createElement('a');
    download.href = URL.createObjectURL(new Blob([JSON.stringify(value, null, 2) + '\n'], {type: 'application/json'}));
    download.download = `${value.name.replace(/[^a-zA-Z0-9_-]/g, '_')}.json`;
    download.click();
    setTimeout(() => URL.revokeObjectURL(download.href), 1000);
});
openScript();
async function refreshHome() {
    try { ({home} = await post('/api/control/get-home', {}, 650)); }
    catch (error) { home = null; note(error.message); }
    render();
}
async function refreshTransition() {
    try { ({transition} = await post('/api/control/get-transition', {}, 650)); }
    catch (error) { transition = null; note(error.message); }
    render();
}
async function refreshSavedMap() {
    try {
        const {map} = await post('/api/control/get-map', {}, 650);
        if (map?.saved && Array.isArray(map.channels)) {
            byId('savedMapStatus').textContent = `Saved Map: [${map.channels.join(',')}]`;
            map.channels.forEach((ch, idx) => {
                if (byId(`mapCh${idx}`).value === '') byId(`mapCh${idx}`).value = String(ch);
            });
        } else {
            byId('savedMapStatus').textContent = 'Map unset';
        }
    } catch (_) {}
}
async function refreshHardwareConfig() {
    try {
        const {hardware} = await post('/api/control/get-hardware', {}, 650);
        const el = byId('hwConfigStatus');
        if (!hardware?.saved) {
            el.textContent = 'No saved hardware configuration';
        } else if (!hardware.valid) {
            el.textContent = `Saved hardware config invalidated: ${hardware.invalidated_reason}. Re-verify wiring before physical authorization.`;
        } else {
            const cfg = hardware.config;
            el.textContent = `Saved verified config (${cfg.port || 'any port'} · ${cfg.firmware || 'unknown fw'}): Map [${cfg.channels.join(', ')}]`;
            if (Array.isArray(cfg.limits) && cfg.limits[5]) {
                jogLimits[5] = [...cfg.limits[5]];
                byId('limitMin5').value = String(cfg.limits[5][0]);
                byId('limitMax5').value = String(cfg.limits[5][1]);
            }
        }
    } catch (_) {}
}
refreshPorts();
refreshHome();
refreshTransition();
refreshSavedMap();
refreshHardwareConfig();
try { refreshBrowserSaves(); } catch (error) { note(error.message); }
storedRequest('list').then(entries => showServerSaves(entries)).catch(error => note(error.message));
startHeartbeat();
