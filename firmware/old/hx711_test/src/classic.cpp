#ifdef HX711_CLASSIC_FINAL

#include <Arduino.h>
#include <Preferences.h>

#include "HX711.h"
#include "weight_window.h"

namespace {
const int DOUT_PIN = 18;
const int SCK_PIN = 19;
const int SAMPLES = 10;
const unsigned long READY_TIMEOUT_MS = 1000;
const unsigned long PRINT_INTERVAL_MS = 200;
const long MIN_CAL_DELTA_COUNTS = 2000;
const long STABLE_TOL_COUNTS = 200;
const float MAX_AUTO_TARE_G = 3.0f;
const float MAX_REFERENCE_G = 20000.0f;
const char NVS_NAMESPACE[] = "hx711-bench";
const char NVS_FACTOR[] = "counts-per-g";

HX711 scale;
WeightWindow<HX711_STABILITY_SAMPLES> window;
const char *sensorHealth = "starting";
bool healthy = false;
bool tared = false;
bool factorStored = false;
float calibrationFactor = CALIBRATION_FACTOR;
long latestRaw = 0;
long offset = 0;
long manualOffset = 0;
unsigned long lastPrint = 0;

static_assert(HX711_STABILITY_SPAN_G > 0, "Stability span must be positive");

bool validFactor(float factor) {
  return isfinite(factor) && fabsf(factor) >= MIN_CAL_DELTA_COUNTS / MAX_REFERENCE_G;
}

void loadFactor() {
  Preferences nvs;
  if (nvs.begin(NVS_NAMESPACE)) {
    const float saved = nvs.isKey(NVS_FACTOR) ? nvs.getFloat(NVS_FACTOR) : NAN;
    if (validFactor(saved)) {
      calibrationFactor = saved;
      factorStored = true;
      Serial.println("NVS calibration loaded");
      return;
    }
    factorStored = nvs.putFloat(NVS_FACTOR, calibrationFactor) == sizeof(calibrationFactor);
  }
  Serial.println(factorStored ? "NVS calibration seeded" : "NVS unavailable, using build factor");
}

bool saveFactor(float factor) {
  if (factorStored && factor == calibrationFactor) return true;
  Preferences nvs;
  return nvs.begin(NVS_NAMESPACE) && nvs.putFloat(NVS_FACTOR, factor) == sizeof(factor);
}

void printHelp() {
  Serial.println("Commands:");
  Serial.println("  t          manual tare (confirm platform empty first)");
  Serial.println("  c <grams>  calibrate with a known weight (saved in NVS)");
  Serial.println("  r          print one raw averaged reading");
  Serial.println("  f          print the active calibration factor");
  Serial.println("  e          confirm empty and request one bounded auto-tare");
  Serial.println("  j          print one JSON status line");
}

void printFactor() {
  Serial.printf("Factor: %.4f validated\n", calibrationFactor);
  Serial.printf("Calibration storage: %s\n", factorStored ? "nvs" : "build");
}

bool sensorFault(const char *status, const char *message) {
  healthy = false;
  sensorHealth = status;
  window.reset();
  Serial.println(message);
  return false;
}

bool readAverage(long &raw) {
  long total = 0;
  for (int i = 0; i < SAMPLES; ++i) {
    if (!scale.wait_ready_timeout(READY_TIMEOUT_MS)) {
      return sensorFault("timeout", "HX711 not found, check wiring");
    }
    const long sample = scale.read();
    if (scale.is_ready()) {
      return sensorFault("data_stuck_low", "HX711 data line stayed low after read");
    }
    if (sample == -8388608L || sample == 8388607L) {
      return sensorFault("saturated", "HX711 conversion saturated");
    }
    total += sample;
  }
  raw = total / SAMPLES;
  latestRaw = raw;
  healthy = true;
  sensorHealth = "ok";
  return true;
}

float grams() {
  return (latestRaw - offset) / calibrationFactor;
}

void printStatus() {
  const bool weightAvailable = healthy && tared;
  const bool stable = weightAvailable &&
      window.stable(fabsf(calibrationFactor), HX711_STABILITY_SPAN_G);
  Serial.printf("{\"version\":1,\"sensor_health\":\"%s\",\"tared\":%s,"
                "\"stable\":%s,\"auto_tare_pending\":%s,\"raw_counts\":",
                sensorHealth, tared ? "true" : "false", stable ? "true" : "false",
                window.pending() ? "true" : "false");
  if (healthy) Serial.print(latestRaw);
  else Serial.print("null");
  Serial.print(",\"weight_g\":");
  if (weightAvailable) Serial.print(grams(), 2);
  else Serial.print("null");
  Serial.printf(",\"calibration_factor\":%.4f,\"calibration_source\":\"%s\","
                "\"window_samples\":%u,\"window_size\":%u}\n",
                calibrationFactor, factorStored ? "nvs" : "build",
                static_cast<unsigned>(window.count()), HX711_STABILITY_SAMPLES);
}

void observe(long raw) {
  const AutoTareResult result = window.add(raw, fabsf(calibrationFactor),
      HX711_STABILITY_SPAN_G, MAX_AUTO_TARE_G, manualOffset, offset);
  if (result == AutoTareResult::Applied) Serial.printf("Auto-tared, offset: %ld\n", offset);
  if (result == AutoTareResult::Cancelled) Serial.println("Auto-tare cancelled: load moved or left zero band");
}

void rejectCalibration(const char *reason) {
  Serial.printf("Calibration rejected: %s. Factor unchanged: %.4f\n", reason, calibrationFactor);
}

void calibrate(const char *input) {
  char *end;
  const float reference = strtof(input, &end);
  if (end == input || *end != '\0' || !isfinite(reference) ||
      reference <= 0 || reference > MAX_REFERENCE_G) {
    Serial.println("Usage: c <grams>, grams must be > 0 and <= 20000");
    return;
  }
  if (!tared) {
    rejectCalibration("not tared, send t with empty scale first");
    return;
  }
  window.reset();
  long first, second;
  if (!readAverage(first) || !readAverage(second)) return;
  const long delta = (first + second) / 2 - offset;
  const long spread = labs(first - second);
  if (labs(delta) < MIN_CAL_DELTA_COUNTS) {
    rejectCalibration("load signal too small");
    return;
  }
  if (spread > max(STABLE_TOL_COUNTS, labs(delta) / 100)) {
    rejectCalibration("load signal unstable");
    return;
  }
  const float factor = delta / reference;
  if (!validFactor(factor) || !saveFactor(factor)) {
    rejectCalibration("invalid factor or NVS write failed");
    return;
  }
  calibrationFactor = factor;
  factorStored = true;
  Serial.printf("Calibration factor: %.4f (saved in NVS)\n", calibrationFactor);
  Serial.printf("Calibration delta: %ld counts, drift %ld\n", delta, spread);
  printFactor();
}

void handleCommand(String line) {
  line.trim();
  if (line.length() == 0) return;
  if (line == "t") {
    window.reset();
    long raw;
    if (!readAverage(raw)) return;
    offset = manualOffset = raw;
    tared = true;
    Serial.printf("Tared, offset: %ld\n", offset);
  } else if (line.startsWith("c")) {
    calibrate(line.c_str() + 1);
  } else if (line == "r") {
    long raw;
    if (!readAverage(raw)) return;
    observe(raw);
    Serial.printf("raw: %ld\n", raw);
  } else if (line == "f") {
    printFactor();
  } else if (line == "j") {
    printStatus();
  } else if (line == "e") {
    if (healthy && tared && window.confirmEmpty(offset, manualOffset,
          fabsf(calibrationFactor), HX711_STABILITY_SPAN_G, MAX_AUTO_TARE_G)) {
      Serial.println("Empty confirmed, checking fresh samples for auto-tare");
    } else {
      Serial.println("Auto-tare refused: need a healthy, tared, stable platform near zero");
    }
  } else {
    printHelp();
  }
}
}  // namespace

void setup() {
  Serial.begin(115200);
  delay(500);
  Serial.printf("HX711 DT=GPIO%d SCK=GPIO%d\n", DOUT_PIN, SCK_PIN);
  scale.begin(DOUT_PIN, SCK_PIN);
  loadFactor();
  printFactor();
  Serial.println("Weight unavailable until manual tare on an empty platform");
  printHelp();
}

void loop() {
  if (Serial.available()) handleCommand(Serial.readStringUntil('\n'));
  if (millis() - lastPrint < PRINT_INTERVAL_MS) {
    delay(1);
    return;
  }
  lastPrint = millis();
  long raw;
  if (!readAverage(raw)) return;
  observe(raw);
  if (tared) Serial.printf("raw: %ld  grams: %.1f\n", raw, grams());
  else Serial.printf("raw: %ld  grams: unavailable\n", raw);
}

#endif
