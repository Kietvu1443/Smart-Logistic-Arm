"use strict";

const $ = (id) => document.getElementById(id);
const types = ["3X2", "4X4", "6X3"];
const idPattern = /^PKG-[0-9A-HJKMNP-TV-Z]{12}$/;
const pilotApi = "/qr-pilot";
let token, user, previewUrl, activeId, scanLoop, absentSince;
let catalog = new Map();
const sample = document.createElement("canvas");
const sampleContext = sample.getContext("2d");
const tabId = crypto.randomUUID();
const JPEG_QUALITY = 0.85;
const SCAN_COOLDOWN_MS = 2000;
let cameraSessionId = 0;
let frameSeq = 0;
let inFlight = false;
let barcodeDetector = null;
let lastAcceptedId = "";
let lastAcceptedAt = 0;
let camFpsCount = 0;
let camFpsStart = 0;
let camFpsValue = 0;
let camFpsHandle = null;
let camLastTime = -1;

const messages = {
  INVALID_CREDENTIALS: "Sign in again to continue.",
  PARCEL_NOT_FOUND: "Unknown parcel ID.",
  INVALID_CAMERA_FRAME: "Could not scan the current camera frame (invalid format, resolution, or payload size).",
  CAMERA_BUSY: "Camera is already held by another session or app (such as Unified HMI Cam 1/Cam 2). Stop it there or choose another camera.",
  CAMERA_UNAVAILABLE: "Camera is unavailable or disconnected. Choose a camera and start again.",
  DATABASE_NOT_READY: "The pilot needs a database at the current migration. See the local runbook.",
  LABEL_DECODE_FAILED: "A label failed the OpenCV check. Parcel IDs are still registered.",
  DATABASE_UNAVAILABLE: "The database is unavailable. Try again.",
};

function initBarcodeDetector() {
  const pill = $("detector-mode");
  if (typeof BarcodeDetector === "function") {
    try {
      barcodeDetector = new BarcodeDetector({ formats: ["qr_code"] });
      if (pill) pill.textContent = "Browser fast-path + Server";
      return;
    } catch (_) {
      barcodeDetector = null;
    }
  }
  barcodeDetector = null;
  if (pill) pill.textContent = "Server staged decoder";
}
initBarcodeDetector();

async function api(path, options = {}) {
  const { body, rawBody, key, headers, ...request } = options;
  const response = await fetch("/api/v1" + path, {
    ...request,
    headers: {
      ...(token ? { Authorization: "Bearer " + token } : {}),
      ...(body ? { "Content-Type": "application/json" } : {}),
      ...(key ? { "Idempotency-Key": key } : {}),
      ...headers,
    },
    body: body ? JSON.stringify(body) : rawBody,
    cache: "no-store",
  });
  if (!response.ok) {
    const detail = await response.json().catch(() => ({}));
    const err = Error(detail.code || "Request failed (" + response.status + ").");
    err.status = response.status;
    throw err;
  }
  if (response.status === 204) return;
  return response.headers.get("Content-Type")?.includes("application/json") ? response.json() : response.blob();
}

function describe(error) {
  return messages[error.message] ?? error.message;
}

function action(handler) {
  return async (event) => {
    event.preventDefault();
    $("notice").textContent = "";
    try { await handler(event); }
    catch (error) { $("notice").textContent = describe(error); }
  };
}

function write(path, body, method = "POST") {
  return api(path, { method, body, key: crypto.randomUUID() });
}

async function refreshCatalog() {
  const found = new Map();
  for (let offset = 0; ; offset += 100) {
    const products = await api("/products?limit=100&offset=" + offset);
    for (const product of products) found.set(product.sku, product);
    if (products.length < 100) break;
  }
  catalog = found;
}

async function latest(product) {
  if (!product) return undefined;
  const [spec] = await api("/products/" + product.id + "/specifications?limit=1");
  return spec;
}

async function fillSpecification() {
  const sku = $("catalog-type").value;
  const editor = $("specification");
  const form = editor.elements;
  editor.hidden = true;
  const product = catalog.get(sku);
  const spec = await latest(product);
  if (!user || $("catalog-type").value !== sku || catalog.get(sku) !== product) return;
  $("catalog-name").textContent = product ? product.name + (product.active ? "" : " (inactive)") : "Not registered";
  $("catalog-status").textContent = spec ? "Published · Version " + spec.version : "No published specification";
  $("catalog-weight").textContent = spec ? spec.expected_weight_g + " g" : "—";
  $("catalog-tolerance").textContent = spec ? "±" + spec.tolerance_g + " g" : "—";
  form.name.value = product?.name ?? "";
  form.weight.value = spec?.expected_weight_g ?? "";
  form.tolerance.value = spec?.tolerance_g ?? "";
  form.reason.value = "";
  editor.hidden = user.role !== "ADMIN";
}

async function showCatalog() {
  await refreshCatalog();
  const selector = $("catalog-type");
  const previous = selector.value;
  const options = [...catalog.values()].map(({ sku, name }) => new Option(sku + " · " + name, sku));
  if (user.role === "ADMIN") {
    for (const sku of types) {
      if (!catalog.has(sku)) options.push(new Option(sku + " · Not registered", sku));
    }
  }
  selector.replaceChildren(...options);
  if (options.some((option) => option.value === previous)) selector.value = previous;
  selector.disabled = !options.length;
  await fillSpecification();
}

function selectTab(catalogOpen) {
  $("catalog").hidden = !catalogOpen;
  $("pilot-panel").hidden = catalogOpen;
  for (const [id, selected] of [["catalog-tab", catalogOpen], ["pilot-tab", !catalogOpen]]) {
    $(id).setAttribute("aria-selected", String(selected));
    $(id).tabIndex = selected ? 0 : -1;
  }
}

$("catalog-tab").onclick = action(async () => {
  selectTab(true);
  stopCamera();
  await showCatalog();
});
$("pilot-tab").onclick = () => selectTab(false);
for (const id of ["pilot-tab", "catalog-tab"]) {
  $(id).onkeydown = (event) => {
    if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
    const target = event.key === "Home" || (event.key !== "End" && id === "catalog-tab")
      ? $("pilot-tab") : $("catalog-tab");
    event.preventDefault();
    target.focus();
    target.click();
  };
}

$("login").onsubmit = action(async (event) => {
  const form = event.currentTarget;
  const { username, password } = Object.fromEntries(new FormData(form));
  form.elements.password.value = "";
  await api("/health/ready");
  token = (await api("/auth/login", { method: "POST", body: { username, password } })).access_token;
  user = await api(pilotApi + "/session");
  selectTab(false);
  $("workspace").hidden = $("sign-out").hidden = false;
  form.hidden = true;
  showManifest();
});

$("catalog-type").onchange = action(fillSpecification);
$("specification").onsubmit = action(async (event) => {
  const form = event.currentTarget;
  const selector = $("catalog-type");
  const sku = selector.value;
  const { name, weight, tolerance, reason } = Object.fromEntries(new FormData(form));
  const publish = event.submitter?.value === "specification";
  const product = catalog.get(sku);
  const grams = /^\d{1,9}(?:\.\d{1,3})?$/;
  if (user.role !== "ADMIN") return;
  if (!reason.trim()) throw Error("Enter a reason for the change.");
  if (publish && !product) throw Error("Save the product name before publishing its specification.");
  if (publish && (!grams.test(weight) || Number(weight) <= 0 || !grams.test(tolerance))) {
    throw Error("Enter a positive expected weight and a nonnegative tolerance, with up to three decimal places.");
  }
  if (!publish && !name.trim()) throw Error("Enter a product name.");
  const controls = [selector, $("sign-out"), ...form.querySelectorAll("button")];
  controls.forEach((control) => { control.disabled = true; });
  try {
    let message;
    if (publish) {
      const spec = await write("/products/" + product.id + "/specifications", {
        expected_weight_g: weight, tolerance_g: tolerance, reason,
      });
      message = "Published version " + spec.version + " for " + sku + ".";
    } else {
      if (!product) await write("/products", { sku, name });
      else if (product.name !== name.trim()) await write("/products/" + product.id, { name, reason }, "PATCH");
      message = "Saved the product name for " + sku + ".";
    }
    await showCatalog();
    $("notice").textContent = message;
  } finally {
    controls.forEach((control) => { control.disabled = false; });
  }
});

function manifestKey() {
  return "kilo-qr-pilot/" + user.principal_id;
}

function loadManifest() {
  return JSON.parse(localStorage.getItem(manifestKey()) || "{}");
}

function saveManifest(state) {
  localStorage.setItem(manifestKey(), JSON.stringify(state));
}

function unfinished(state) {
  return Object.keys(state).find((kind) => state[kind].some((entry) => !entry.id));
}

function showManifest(preferred) {
  const state = loadManifest();
  const pending = unfinished(state);
  const kind = preferred || pending || (state.batch ? "batch" : "pilot");
  const entries = state[kind] || [];
  const ids = entries.map((entry) => entry.id).filter(Boolean);
  $("resume").hidden = !pending;
  $("batch-status").textContent = entries.length ? ids.length + " of " + entries.length + " registered." : "";
  if (entries.length) {
    $("print").elements.ids.value = ids.join("\n");
    clearPreview();
  }
}

async function register(kind, requested) {
  if ($("sign-out").disabled) return;
  $("sign-out").disabled = true;
  try {
    await navigator.locks.request(manifestKey(), async () => {
      const state = loadManifest();
      const pending = unfinished(state);
      if (kind === "resume") kind = pending;
      else if (pending) throw Error("Resume the pending registration before starting another batch.");
      if (!kind) return;
      if (kind === "pilot" && state.pilot && !pending) {
        showManifest("pilot");
        return;
      }
      if (requested) {
        await refreshCatalog();
        for (const sku of new Set(requested)) {
          const product = catalog.get(sku);
          if (!product?.active) throw Error("An Admin must configure an active product for " + sku + " first.");
        }
        state[kind] = requested.map((sku) => ({ product_id: catalog.get(sku).id, key: crypto.randomUUID() }));
        saveManifest(state);
      }
      try {
        for (const entry of state[kind]) {
          if (entry.id) continue;
          const parcel = await api("/parcels", {
            method: "POST", body: { product_id: entry.product_id }, key: entry.key,
          });
          entry.id = parcel.public_id;
          saveManifest(state);
        }
      } finally {
        showManifest(kind);
      }
    });
  } finally {
    $("sign-out").disabled = false;
  }
}

$("batch").onsubmit = action((event) => {
  const { sku, quantity } = Object.fromEntries(new FormData(event.currentTarget));
  return register("batch", Array(Number(quantity)).fill(sku));
});
$("pilot").onclick = action(() => register("pilot", types.flatMap((sku) => [sku, sku, sku])));
$("resume").onclick = action(() => register("resume"));

function printIds() {
  const ids = [...new Set($("print").elements.ids.value.trim().split(/[\s,]+/))];
  if (ids.length > 100 || !ids.every((id) => idPattern.test(id))) throw Error("Enter 1–100 valid parcel IDs.");
  return ids;
}

function clearPreview() {
  if (previewUrl) URL.revokeObjectURL(previewUrl);
  previewUrl = undefined;
  $("preview").removeAttribute("src");
  $("preview").hidden = $("download").disabled = $("open-preview").disabled = true;
}

$("print").elements.ids.oninput = clearPreview;
$("print").onsubmit = action(async () => {
  clearPreview();
  const signedIn = token;
  const identifiers = printIds();
  const pdf = await api(pilotApi + "/preview.pdf", { method: "POST", body: { identifiers } });
  if (signedIn !== token || identifiers.join() !== printIds().join()) return;
  clearPreview();
  previewUrl = URL.createObjectURL(pdf);
  $("preview").src = previewUrl;
  $("preview").hidden = $("download").disabled = $("open-preview").disabled = false;
});

function download(url, name) {
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  link.click();
}

$("open-preview").onclick = () => window.open(previewUrl, "_blank", "noopener");
$("download").onclick = () => download(previewUrl, "kilo-arm-test-a4.pdf");
$("download-svg").onclick = action(async () => {
  const identifiers = printIds();
  if (identifiers.length !== 1) throw Error("Enter one parcel ID for an SVG download.");
  const id = identifiers[0];
  const svg = await api(pilotApi + "/labels/" + id + ".svg");
  const url = URL.createObjectURL(svg);
  download(url, id + "-test.svg");
  setTimeout(() => URL.revokeObjectURL(url), 1000);
});

function scanStatus(message) {
  $("scan-status").textContent = message;
}

async function lookup(id, loop) {
  $("scan-retry").hidden = true;
  $("scan-retry").disabled = true;
  $("result").hidden = true;
  scanStatus("Looking up " + id + "…");
  try {
    const parcel = await api("/parcels/" + id + "/lookup");
    if (scanLoop !== loop || activeId !== id) return;
    $("parcel-id").textContent = parcel.public_id;
    $("product-name").textContent = parcel.product_name;
    $("weight").textContent = parcel.expected_weight_g === null ? "—" : parcel.expected_weight_g + " g";
    $("tolerance").textContent = parcel.tolerance_g === null ? "—" : "±" + parcel.tolerance_g + " g";
    $("registration").textContent = parcel.status;
    $("result").hidden = false;
    if (parcel.status !== "ACTIVE") scanStatus("Parcel registration is " + parcel.status.toLowerCase() + ".");
    else if (!parcel.product_active) scanStatus("Product is inactive.");
    else if (parcel.specification_version === null) scanStatus("No published weight specification.");
    else scanStatus("Registered parcel found.");
  } catch (error) {
    if (scanLoop !== loop || activeId !== id) return;
    scanStatus(describe(error) + " (" + id + ")");
  } finally {
    if (scanLoop === loop && activeId === id) $("scan-retry").hidden = $("scan-retry").disabled = false;
  }
}

function canvasToJpegBlob(canvas, quality) {
  return new Promise((resolve, reject) => {
    canvas.toBlob((blob) => {
      if (blob) resolve(blob);
      else reject(Error("Failed to encode camera frame as JPEG."));
    }, "image/jpeg", quality);
  });
}

function updateQualityBadge(quality) {
  const badge = $("quality-badge");
  if (!badge) return;
  const label = quality || "GOOD";
  badge.textContent = label;
  badge.className = "badge " + (
    label === "BLURRY" ? "badge-blurry"
      : label === "LOW CONTRAST" ? "badge-low-contrast"
        : "badge-good"
  );
}

function updateDiagnostics(video, frame) {
  const wrap = $("camera-diagnostics");
  if (wrap) wrap.hidden = false;
  const w = video.videoWidth || frame?.frame_width || 0;
  const h = video.videoHeight || frame?.frame_height || 0;
  const metrics = $("camera-metrics");
  if (metrics) {
    metrics.textContent = (w && h ? w + "×" + h : "—") + " · " + camFpsValue.toFixed(1) + " FPS";
  }
  if (!frame) return;
  updateQualityBadge(frame.quality);
  const meta = $("decoder-meta");
  if (meta) {
    const parts = [
      frame.method || "none",
      typeof frame.latency_ms === "number" ? frame.latency_ms.toFixed(1) + " ms" : "",
      "attempt " + (frame.backend_attempt_count ?? 0) + "/" + (frame.attempt_limit ?? 3),
    ];
    if (frame.budget_exceeded) parts.push("soft budget exceeded");
    if (frame.cooldown_suppressed) parts.push("cooldown");
    meta.textContent = parts.filter(Boolean).join(" · ");
  }
  const cropWrap = $("crop-preview-wrap");
  const cropImg = $("crop-preview");
  if (cropWrap && cropImg) {
    if ($("show-crop").checked && frame.crop_preview_jpeg) {
      cropImg.src = "data:image/jpeg;base64," + frame.crop_preview_jpeg;
      cropWrap.hidden = false;
    } else {
      cropWrap.hidden = true;
      cropImg.removeAttribute("src");
    }
  }
}

function drawPolygon(overlay, width, height, bounds, status) {
  overlay.width = width;
  overlay.height = height;
  if (!bounds?.length || status === "NO_QR") return;
  const context = overlay.getContext("2d");
  context.beginPath();
  context.moveTo(...bounds[0]);
  for (const point of bounds.slice(1)) context.lineTo(...point);
  context.closePath();
  context.strokeStyle = status === "VALID" ? "#4ee58a" : status === "MALFORMED" ? "#e55353" : "#f0b429";
  context.lineWidth = Math.max(3, Math.round(Math.max(width, height) / 320));
  context.stroke();
}

function stopCameraFps() {
  if (camFpsHandle !== null) {
    const video = $("camera-video");
    if (typeof video.cancelVideoFrameCallback === "function") video.cancelVideoFrameCallback(camFpsHandle);
    else cancelAnimationFrame(camFpsHandle);
    camFpsHandle = null;
  }
  camFpsCount = 0;
  camFpsStart = 0;
  camFpsValue = 0;
  camLastTime = -1;
}

function startCameraFps(video, loop) {
  stopCameraFps();
  camFpsStart = performance.now();
  const tick = () => {
    if (scanLoop !== loop) return;
    const now = performance.now();
    camFpsCount += 1;
    const elapsed = now - camFpsStart;
    if (elapsed >= 1000) {
      camFpsValue = (camFpsCount * 1000) / elapsed;
      camFpsCount = 0;
      camFpsStart = now;
      updateDiagnostics(video, null);
    }
    camFpsHandle = video.requestVideoFrameCallback(tick);
  };
  if (typeof video.requestVideoFrameCallback === "function") {
    camFpsHandle = video.requestVideoFrameCallback(tick);
  } else {
    const rafTick = () => {
      if (scanLoop !== loop) return;
      if (video.currentTime !== camLastTime) {
        camLastTime = video.currentTime;
        camFpsCount += 1;
      }
      const now = performance.now();
      const elapsed = now - camFpsStart;
      if (elapsed >= 1000) {
        camFpsValue = (camFpsCount * 1000) / elapsed;
        camFpsCount = 0;
        camFpsStart = now;
        updateDiagnostics(video, null);
      }
      camFpsHandle = requestAnimationFrame(rafTick);
    };
    camFpsHandle = requestAnimationFrame(rafTick);
  }
}

function httpScanErrorMessage(error) {
  const map = {
    401: "Session expired. Sign in again to continue scanning.",
    403: "You do not have permission to scan parcels.",
    409: messages.CAMERA_BUSY,
    413: "Camera frame exceeded the maximum upload size (4 MB). Lower the resolution and retry.",
    422: "Camera frame was rejected as invalid or corrupt.",
    503: "Scanner or camera service is temporarily unavailable.",
  };
  return map[error.status] || describe(error);
}

async function poll(loop) {
  if (scanLoop !== loop || inFlight) return;
  inFlight = true;
  try {
    const video = $("camera-video");
    const width = video.videoWidth;
    const height = video.videoHeight;
    if (!width || !height) {
      if (scanLoop === loop) setTimeout(() => { if (scanLoop === loop) poll(loop); }, 100);
      return;
    }
    const enhanced = Boolean($("enhanced-scan").checked);
    const includeCrop = Boolean($("show-crop").checked);
    const frameId = crypto.randomUUID();
    const currentSeq = ++frameSeq;
    const baseQuery = new URLSearchParams({
      enhanced: enhanced ? "1" : "0",
      include_crop: includeCrop ? "1" : "0",
      frame_id: frameId,
      frame_seq: String(currentSeq),
      camera_session_id: String(cameraSessionId),
      cooldown_s: String(SCAN_COOLDOWN_MS / 1000),
    });
    const commonHeaders = {
      "X-Camera-Tab": tabId,
      "X-Frame-Id": frameId,
    };

    let frame = null;
    // Optional browser BarcodeDetector acceleration hint (never accepted without server validation).
    if (barcodeDetector) {
      try {
        const hits = await barcodeDetector.detect(video);
        if (scanLoop !== loop) return;
        const qr = hits?.find((h) => h.rawValue);
        if (qr) {
          const pts = qr.cornerPoints?.length === 4
            ? qr.cornerPoints.map((p) => [p.x, p.y])
            : null;
          frame = await api(pilotApi + "/camera/scan?" + baseQuery.toString(), {
            method: "POST",
            body: {
              browser_raw_text: qr.rawValue,
              browser_bounds: pts,
              frame_id: frameId,
              frame_seq: currentSeq,
              camera_session_id: cameraSessionId,
              enhanced,
              frame_width: width,
              frame_height: height,
              cooldown_s: SCAN_COOLDOWN_MS / 1000,
            },
            headers: commonHeaders,
            signal: loop.signal,
          });
        }
      } catch (_) {
        // Automatic fallback to server-side native-resolution JPEG decode with the SAME frame_id.
        frame = null;
      }
    }

    if (!frame) {
      if (sample.width !== width || sample.height !== height) {
        sample.width = width;
        sample.height = height;
      }
      sampleContext.drawImage(video, 0, 0, width, height);
      const blob = await canvasToJpegBlob(sample, JPEG_QUALITY);
      if (scanLoop !== loop) return;
      frame = await api(pilotApi + "/camera/scan?" + baseQuery.toString(), {
        method: "POST",
        rawBody: blob,
        headers: { ...commonHeaders, "Content-Type": "image/jpeg" },
        signal: loop.signal,
      });
    }

    if (scanLoop !== loop) return;
    drawPolygon($("camera-overlay"), width, height, frame.bounds, frame.status);
    updateDiagnostics(video, frame);

    if (frame.status === "VALID") {
      absentSince = undefined;
      const now = performance.now();
      const inCooldown = Boolean(frame.cooldown_suppressed)
        || (frame.public_id === lastAcceptedId && now - lastAcceptedAt < SCAN_COOLDOWN_MS);
      if (activeId !== frame.public_id) {
        activeId = frame.public_id;
        lastAcceptedId = frame.public_id;
        lastAcceptedAt = now;
        await lookup(activeId, loop);
      } else if (inCooldown) {
        scanStatus("Duplicate scan ignored (cooldown): " + frame.public_id);
      }
    } else if (frame.status === "NO_QR") {
      absentSince ??= performance.now();
      if (!activeId || performance.now() - absentSince >= 1000) {
        activeId = undefined;
        $("scan-retry").hidden = $("result").hidden = true;
        scanStatus("Show a sample QR to the webcam.");
      }
    } else if (frame.status === "MALFORMED") {
      absentSince = activeId = undefined;
      $("scan-retry").hidden = $("result").hidden = true;
      scanStatus("QR is outside the test namespace or malformed (INVALID_PAYLOAD).");
    } else if (!activeId) {
      absentSince = undefined;
      const hint = frame.quality === "BLURRY"
        ? "Hold steady — frame is blurry."
        : frame.quality === "LOW CONTRAST"
          ? "Improve lighting or reduce glare — low contrast."
          : "Move the QR closer or reduce glare.";
      scanStatus("QR detected but unreadable. " + hint);
    } else {
      absentSince = undefined;
    }
    if (scanLoop === loop) setTimeout(() => { if (scanLoop === loop) poll(loop); }, 120);
  } catch (error) {
    if (scanLoop === loop && error.name !== "AbortError") {
      stopCamera(httpScanErrorMessage(error));
    }
  } finally {
    inFlight = false;
  }
}

function stopCamera(message = "Camera is off.") {
  const loop = scanLoop;
  scanLoop = activeId = absentSince = undefined;
  inFlight = false;
  stopCameraFps();
  loop?.abort();
  const video = $("camera-video");
  video.srcObject?.getTracks().forEach((track) => track.stop());
  video.srcObject = null;
  $("camera-overlay").width = 0;
  $("camera-preview").hidden = $("scan-retry").hidden = $("result").hidden = true;
  $("camera-diagnostics").hidden = true;
  $("crop-preview-wrap").hidden = true;
  $("crop-preview").removeAttribute("src");
  $("camera-toggle").textContent = "Start camera";
  $("camera-device").disabled = false;
  $("camera-resolution").disabled = false;
  scanStatus(message);
}

function resolutionConstraints(value) {
  if (!value || value === "native") return {};
  const [w, h] = value.split("x").map(Number);
  return w && h ? { width: { ideal: w }, height: { ideal: h } } : {};
}

async function startCamera() {
  const media = navigator.mediaDevices;
  if (!media?.getUserMedia) {
    scanStatus("This browser does not support camera access. Open the local QR pilot in Chrome, Edge, or Firefox over localhost.");
    return;
  }
  const picker = $("camera-device");
  const resPicker = $("camera-resolution");
  const video = $("camera-video");
  const deviceId = picker.value;
  const switching = Boolean(scanLoop);
  stopCamera();
  cameraSessionId += 1;
  frameSeq = 0;
  lastAcceptedId = "";
  lastAcceptedAt = 0;
  const loop = scanLoop = new AbortController();
  picker.disabled = true;
  resPicker.disabled = true;
  $("camera-toggle").textContent = "Stop camera";
  scanStatus(switching ? "Switching camera…" : "Opening camera…");
  try {
    const stream = await media.getUserMedia({
      video: { ...resolutionConstraints(resPicker.value), ...(deviceId ? { deviceId: { exact: deviceId } } : {}) },
      audio: false,
    });
    if (scanLoop !== loop) {
      stream.getTracks().forEach((track) => track.stop());
      return;
    }
    const [track] = stream.getVideoTracks();
    track.addEventListener("ended", () => {
      if (scanLoop === loop) stopCamera("Camera disconnected. Reconnect or choose another camera and start again.");
    });
    video.srcObject = stream;
    await video.play();
    if (scanLoop !== loop) return;
    $("camera-preview").hidden = false;
    const devices = await media.enumerateDevices();
    if (scanLoop !== loop) return;
    const cameras = devices.filter((device) => device.kind === "videoinput" && device.deviceId);
    if (cameras.length) {
      picker.replaceChildren(new Option("Default camera", ""), ...cameras.map((device, i) =>
        new Option(device.label || "Camera " + (i + 1), device.deviceId)));
      const selected = track.getSettings().deviceId;
      if (cameras.some((device) => device.deviceId === selected)) picker.value = selected;
    }
    picker.disabled = false;
    resPicker.disabled = false;
    startCameraFps(video, loop);
    updateDiagnostics(video, null);
    scanStatus("Hold a QR label in view.");
    poll(loop);
  } catch (error) {
    if (scanLoop !== loop) return;
    const guidance = {
      NotAllowedError: "Camera access was denied. Allow camera access for this site and try again.",
      PermissionDeniedError: "Camera access was denied. Allow camera access for this site and try again.",
      NotFoundError: "No camera found. Connect a webcam and try again.",
      DevicesNotFoundError: "No camera found. Connect a webcam and try again.",
      NotReadableError: "Camera could not be opened — another app (such as Unified HMI Cam 1 or Cam 2) may be holding this physical camera. Stop it there or pick another camera.",
      TrackStartError: "Camera track failed to start — another app (such as Unified HMI) may already hold this physical camera.",
      AbortError: "Camera startup was aborted. Verify no other app is locking the camera and try again.",
      OverconstrainedError: "Selected camera or resolution is unavailable. Try Native / Auto or another camera.",
    };
    stopCamera(guidance[error.name] ?? describe(error));
  }
}

$("camera-toggle").onclick = () => { if (scanLoop) stopCamera(); else startCamera(); };
$("camera-device").onchange = () => { if (scanLoop) startCamera(); };
$("camera-resolution").onchange = () => { if (scanLoop) startCamera(); };
if (navigator.mediaDevices?.addEventListener) {
  navigator.mediaDevices.addEventListener("devicechange", () => {
    if (!scanLoop) return;
    const video = $("camera-video");
    const [track] = video.srcObject?.getVideoTracks() || [];
    if (!track || track.readyState === "ended") {
      stopCamera("Camera disconnected. Choose a camera and start again.");
    }
  });
}
window.addEventListener("pagehide", () => stopCamera());
$("scan-retry").onclick = () => { if (activeId && scanLoop) lookup(activeId, scanLoop); };

$("sign-out").onclick = action(async () => {
  stopCamera();
  try { await api("/auth/logout", { method: "POST" }); }
  finally {
    token = user = undefined;
    clearPreview();
    $("workspace").hidden = $("sign-out").hidden = true;
    $("login").hidden = false;
    $("print").reset();
    $("batch-status").textContent = "";
  }
});
