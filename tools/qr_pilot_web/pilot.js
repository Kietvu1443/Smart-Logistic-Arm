"use strict";

const $ = (id) => document.getElementById(id);
const types = ["3X2", "4X4", "6X3"];
const idPattern = /^PKG-[0-9A-HJKMNP-TV-Z]{12}$/;
const pilotApi = "/qr-pilot";
let token, user, previewUrl, activeId, scanLoop, absentSince;
let catalog = new Map();
const sample = document.createElement("canvas");
const sampleContext = sample.getContext("2d", { willReadFrequently: true });

const messages = {
  INVALID_CREDENTIALS: "Sign in again to continue.",
  PARCEL_NOT_FOUND: "Unknown parcel ID.",
  INVALID_CAMERA_FRAME: "Could not scan the current camera frame.",
  DATABASE_NOT_READY: "The pilot needs a database at the current migration. See the local runbook.",
  LABEL_DECODE_FAILED: "A label failed the OpenCV check. Parcel IDs are still registered.",
  DATABASE_UNAVAILABLE: "The database is unavailable. Try again.",
};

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
    throw Error(detail.code || "Request failed (" + response.status + ").");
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

async function poll(loop) {
  try {
    const video = $("camera-video");
    const scale = Math.min(1, 1280 / Math.max(video.videoWidth, video.videoHeight));
    const width = Math.round(video.videoWidth * scale);
    const height = Math.round(video.videoHeight * scale);
    if (sample.width !== width || sample.height !== height) {
      sample.width = width;
      sample.height = height;
    }
    sampleContext.drawImage(video, 0, 0, width, height);
    const rgba = sampleContext.getImageData(0, 0, width, height).data;
    const pixels = new Uint8Array(width * height);
    for (let i = 0, pixel = 0; pixel < pixels.length; i += 4, pixel++) {
      pixels[pixel] = (77 * rgba[i] + 150 * rgba[i + 1] + 29 * rgba[i + 2]) >> 8;
    }
    const frame = await api(pilotApi + "/camera/scan?width=" + width + "&height=" + height, {
      method: "POST", rawBody: pixels, signal: loop.signal,
    });
    if (scanLoop !== loop) return;
    const overlay = $("camera-overlay");
    overlay.width = width;
    overlay.height = height;
    if (frame.bounds?.length) {
      const context = overlay.getContext("2d");
      context.beginPath();
      context.moveTo(...frame.bounds[0]);
      for (const point of frame.bounds.slice(1)) context.lineTo(...point);
      context.closePath();
      context.strokeStyle = "#4ee58a";
      context.lineWidth = 4;
      context.stroke();
    }
    if (frame.status === "VALID") {
      absentSince = undefined;
      if (activeId !== frame.public_id) {
        activeId = frame.public_id;
        await lookup(activeId, loop);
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
      scanStatus("QR is outside the test namespace or malformed.");
    } else if (!activeId) {
      absentSince = undefined;
      scanStatus("QR detected. Move it closer or reduce glare.");
    } else {
      absentSince = undefined;
    }
    if (scanLoop === loop) setTimeout(() => { if (scanLoop === loop) poll(loop); }, 130);
  } catch (error) {
    if (scanLoop === loop) {
      stopCamera(describe(error));
    }
  }
}

function stopCamera(message = "Camera is off.") {
  const loop = scanLoop;
  scanLoop = activeId = absentSince = undefined;
  loop?.abort();
  const video = $("camera-video");
  video.srcObject?.getTracks().forEach((track) => track.stop());
  video.srcObject = null;
  $("camera-overlay").width = 0;
  $("camera-preview").hidden = $("scan-retry").hidden = $("result").hidden = true;
  $("camera-toggle").textContent = "Start camera";
  $("camera-device").disabled = false;
  scanStatus(message);
}

async function startCamera() {
  const media = navigator.mediaDevices;
  if (!media?.getUserMedia) {
    scanStatus("Open the local QR pilot in a browser with camera access.");
    return;
  }
  const picker = $("camera-device");
  const video = $("camera-video");
  const deviceId = picker.value;
  const switching = Boolean(scanLoop);
  stopCamera();
  const loop = scanLoop = new AbortController();
  picker.disabled = true;
  $("camera-toggle").textContent = "Stop camera";
  scanStatus(switching ? "Switching camera…" : "Opening camera…");
  try {
    const stream = await media.getUserMedia({
      video: { width: { ideal: 1280 }, ...(deviceId ? { deviceId: { exact: deviceId } } : {}) },
      audio: false,
    });
    if (scanLoop !== loop) {
      stream.getTracks().forEach((track) => track.stop());
      return;
    }
    const [track] = stream.getVideoTracks();
    track.addEventListener("ended", () => {
      if (scanLoop === loop) stopCamera("Camera disconnected. Choose a camera and start again.");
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
    scanStatus("Hold a QR label in view.");
    poll(loop);
  } catch (error) {
    if (scanLoop !== loop) return;
    const guidance = {
      NotAllowedError: "Camera access was blocked. Allow camera access for this site and try again.",
      NotFoundError: "No camera found. Connect a webcam and try again.",
      NotReadableError: "Could not open the camera. Close any app using it and try again.",
      OverconstrainedError: "This camera is unavailable. Choose another camera and try again.",
    };
    stopCamera(guidance[error.name] ?? describe(error));
  }
}

$("camera-toggle").onclick = () => { if (scanLoop) stopCamera(); else startCamera(); };
$("camera-device").onchange = () => { if (scanLoop) startCamera(); };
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
