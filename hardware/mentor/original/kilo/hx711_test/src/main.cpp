// HX711 + 20 kg load cell bench test (ESP32 DevKit V1 / ESP32-S3).
// Prints raw counts and grams; serial commands: t (tare), c <grams> (calibrate), r (raw), f (factor).
// Pins come from build_flags per env in platformio.ini; defaults are the DevKit V1 pins.
//
// Note: HX711 boards default to 10 SPS (RATE pin low), so read_average(10) takes ~1 s.
// Output therefore comes ~1x/s, not every 200 ms. With RATE high (80 SPS) it's ~125 ms.

#include <Arduino.h>
#include "HX711.h"

#ifndef HX711_DT_PIN
#define HX711_DT_PIN 18
#endif
#ifndef HX711_SCK_PIN
#define HX711_SCK_PIN 19
#endif

const int DOUT_PIN = HX711_DT_PIN;
const int SCK_PIN = HX711_SCK_PIN;
const int SAMPLES = 10;
const unsigned long READY_TIMEOUT_MS = 1000;
const unsigned long PRINT_INTERVAL_MS = 200;

// CALIBRATION FACTOR: set per env via -DCALIBRATION_FACTOR in platformio.ini (value from 'c' command).
#ifndef CALIBRATION_FACTOR
#define CALIBRATION_FACTOR 102.3f
#endif

// Calibration guard: reject c when the load signal is too small or still moving.
#ifndef MIN_CAL_DELTA_COUNTS
#define MIN_CAL_DELTA_COUNTS 2000  // ~20x the ~100-count noise seen on the bench
#endif
#ifndef STABLE_TOL_COUNTS
#define STABLE_TOL_COUNTS 200      // two averages must agree within max(this, 1% of delta)
#endif

float calibrationFactor = CALIBRATION_FACTOR;
// provisional: build value flagged NEEDS_RECALIBRATION; validated: build value or a guarded c.
#if NEEDS_RECALIBRATION
bool factorValidated = false;
#else
bool factorValidated = true;
#endif
bool tared = false;

HX711 scale;
unsigned long lastPrint = 0;

void printHelp() {
  Serial.println("Commands:");
  Serial.println("  t          tare (zero with empty scale)");
  Serial.println("  c <grams>  calibrate with known weight on scale, e.g. c 1000");
  Serial.println("  r          print one raw averaged reading");
  Serial.println("  f          print the active calibration factor");
}

void printFactor() {
  Serial.printf("Factor: %.4f %s\n", calibrationFactor, factorValidated ? "validated" : "provisional");
}

void rejectCal(const char *reason) {
  Serial.printf("Calibration rejected: %s. Factor unchanged: %.4f\n", reason, calibrationFactor);
}

bool ready() {
  if (scale.wait_ready_timeout(READY_TIMEOUT_MS)) return true;
  Serial.println("HX711 not found, check wiring");
  return false;
}

void handleCommand(String line) {
  line.trim();
  if (line.length() == 0) return;

  if (line == "t") {
    if (!ready()) return;
    scale.tare(SAMPLES);
    tared = true;
    Serial.printf("Tared, offset: %ld\n", scale.get_offset());
  } else if (line.startsWith("c")) {
    float grams = line.substring(1).toFloat();
    if (grams <= 0) {
      Serial.println("Usage: c <grams>, grams must be > 0");
      return;
    }
    if (!tared) {
      rejectCal("not tared, send t with empty scale first");
      return;
    }
    if (!ready()) return;
    long raw1 = scale.read_average(SAMPLES);
    if (!ready()) return;
    long raw2 = scale.read_average(SAMPLES);
    long delta = (raw1 + raw2) / 2 - scale.get_offset();
    long drift = labs(raw1 - raw2);
    long tol = max((long)STABLE_TOL_COUNTS, labs(delta) / 100);
    char why[96];
    if (labs(delta) < MIN_CAL_DELTA_COUNTS) {
      snprintf(why, sizeof why, "load signal %ld counts < %d", delta, MIN_CAL_DELTA_COUNTS);
      rejectCal(why);
      return;
    }
    if (drift > tol) {
      snprintf(why, sizeof why, "unstable, readings differ by %ld counts > %ld", drift, tol);
      rejectCal(why);
      return;
    }
    float f = delta / grams;
    if (!isfinite(f) || f == 0) {
      rejectCal("invalid factor");
      return;
    }
    calibrationFactor = f;
    factorValidated = true;
    Serial.printf("Calibration factor: %.4f  (copy into CALIBRATION_FACTOR in platformio.ini)\n", calibrationFactor);
    Serial.printf("Calibration delta: %ld counts, drift %ld\n", delta, drift);
    printFactor();
  } else if (line == "r") {
    if (!ready()) return;
    Serial.printf("raw: %ld\n", scale.read_average(SAMPLES));
  } else if (line == "f") {
    printFactor();
  } else {
    printHelp();
  }
}

void setup() {
  Serial.begin(115200);
  delay(500);
  Serial.printf("HX711 DT=GPIO%d SCK=GPIO%d\n", DOUT_PIN, SCK_PIN);
#if NEEDS_RECALIBRATION
  Serial.printf("WARNING: calibrationFactor %.4f is from the DevKit V1 setup. Recalibrate: t, then c <grams>\n",
                calibrationFactor);
#endif
  scale.begin(DOUT_PIN, SCK_PIN);

  if (scale.wait_ready_timeout(READY_TIMEOUT_MS)) {
    scale.tare(SAMPLES);
    tared = true;
    Serial.println("Tared");
  } else {
    Serial.println("HX711 not found, check wiring");
  }
  printFactor();
  printHelp();
}

void loop() {
  if (Serial.available()) {
    handleCommand(Serial.readStringUntil('\n'));
  }

  if (millis() - lastPrint < PRINT_INTERVAL_MS) return;
  lastPrint = millis();

  if (!ready()) return;
  long raw = scale.read_average(SAMPLES);
  float grams = (raw - scale.get_offset()) / calibrationFactor;
  Serial.printf("raw: %ld  grams: %.1f\n", raw, grams);
}
