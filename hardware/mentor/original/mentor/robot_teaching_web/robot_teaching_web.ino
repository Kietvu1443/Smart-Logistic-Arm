/*

 * robot_teaching_web.ino

 * Firmware cho ESP32-S3 - Robot Arm 6 DOF + BTS7960 Conveyor Belt + UART Communication

 *

 * Hardware moi (da bo relay + bien tang):

 *   - PCA9685 o dia chi 0x40 (SDA=10, SCL=11) -> dieu khien 6 servo

 *   - BTS7960 (H-bridge, PWM 1-25 kHz) dieu khien dong co DC JGB37-545:

 *       BTS7960 RPWM (pin 1)  -> ESP32 GPIO 2 (forward PWM)

 *       BTS7960 LPWM (pin 4)  -> ESP32 GPIO 4 (reverse PWM)

 *       BTS7960 R_EN / L_EN   -> 5V (always enabled - khong can chan enable)

 *       BTS7960 R_IS / L_IS   -> NC (current sense, khong dung)

 *       BTS7960 VCC           -> 5V

 *       BTS7960 GND           -> GND ESP32

 *   - JGB37-545 DC motor + encoder (Hall sensor, 11 PPR motor, 1:30 gearbox = 330 PPR output):

 *       Motor+ (red)    -> BTS7960 Motor+

 *       Motor- (black)  -> BTS7960 Motor-

 *       Encoder GND     -> ESP32 GND

 *       Encoder VCC     -> ESP32 3V3

 *       Encoder Channel A (yellow) -> ESP32 GPIO 5 (PCNT input)

 *       Encoder Channel B (white)  -> ESP32 GPIO 6 (PCNT ctrl)

 *   - Sensor LM393 tien can: GPIO 19 (HIGH = clear, LOW = obstacle)

 *

 * Baud: 115200, RX buffer 1024 bytes (de chua du RUN dai ~ 18 steps)

 *

 * Bang dieu khien belt moi (thay cho relay ON/OFF):

 *   Forward : RPWM = duty,  LPWM = 0

 *   Reverse : RPWM = 0,     LPWM = duty

 *   Coast   : RPWM = 0,     LPWM = 0   (motor free-wheel qua body diodes)

 *   Brake   : RPWM = duty,  LPWM = duty (low-side short brake)

 *

 * UART Protocol (line-based, ket thuc bang \n):

 *

 *   ESP32 -> Python:

 *     READY                Sau khi khoi dong xong

 *     SENSOR:BLOCK         Sensor vua phat hien vat can

 *     SENSOR:CLEAR         Sensor da trong

 *     DETECT               Yeu cau detection

 *     DONE                 Hoan thanh sequence

 *     PONG                 Tra loi PING

 *     ERROR:<msg>          Bao loi

 *     LOG:<msg>            Log message

 *     BELT_STATUS:rpm=<r>,duty=<d>,state=<S>  Trang thai belt (sau khi duoc query)

 *

 *   Python -> ESP32:

 *     PING                 Kiem tra alive

 *     SERVO:<id>:<angle>   Dieu khien servo rieng le (id 0..5, angle 0..180)

 *     HOME                 Ve vi tri home

 *     RUN:<step1>|<step2>|...  Chay kich ban (moi step "b,s,e,w,t,g")

 *     RUNHOLD:<steps>          Chay pha 1, giu bang tai dung cho pha 2

 *     STOP                 Dung khan cap (sequence)

 *     NO_DETECT            Python thong bao khong co cube -> resume belt

 *     RELEASE_OBJECT       Giao vien chu dong bo qua vat dang bi sensor giu

 *     CONVEYOR:ON / CONVEYOR:OFF  (cu, van hoat dong) Alias cho BELT:START / BELT:STOP

 *     BELT:START           Bat belt (PWM len duty hien tai)

 *     BELT:STOP            Dung belt (PWM ve 0)

 *     BELT:DIR:FWD|REV     Doi chieu (FWD mac dinh)

 *     BELT:SPEED:<pct>     Set toc do (0..100%, mac dinh ~75%)

 *     BELT:DUTY:<0..255>   Open-loop PWM duty (bo qua PID, dung de test)

 *     BELT:STATUS          Tra trang thai (BELT_STATUS:rpm=...,duty=...,state=...)

 *     BELT:PID:<Kp>,<Ki>,<Kd>   Cap nhat he so PID (vi du: BELT:PID:1.5,0.2,0.0)

 *     GETPOS               Tra vi tri servo hien tai (POS:..)

 *     GETHOME              Tra ve homeAngles

 *     GETMAP / SETMAP      Mapping servo -> PCA channel

 *     SETHOME:a,b,c,d,e,f|delay   Cap nhat home

 *     SETSPEED:steps:delay  Cau hinh smooth movement

 *     SETPAUSE:ms          Delay giua steps

 *     SETCONTINUOUS:on/off Che do continuous (khong pause)

 *     GETJOINT             Tra ve joint angles (dung cho debug FK)

 *     SYNC_TO_PYTHON       Tra ve currentAngles (verify FK)

 *     CALIBSERVO:id,offset Cap nhat zero_offset cho 1 servo

 *     IK_ACK:x,y,z,r,p,g   Acknowledge IK target (debug)

 *

 *   ESP32 -> Python (them):

 *     POS_CURRENT:b,s,e,w,t,g    Vi tri servo hien tai (cho FK verify)

 *     CALIBSERVO_ACK:id,offset   Ack sau khi calib servo

 */



#include <Wire.h>

#include <Adafruit_PWMServoDriver.h>

// Arduino ESP32 core 3.x: PCNT driver moved to esp_driver_pcnt.h.

// Su dung backward-compat header (deprecated/driver/pcnt.h) de giu API cu.

// Note: API moi (pcnt_new_unit, ...) khac nhieu - xem tai lieu ESP-IDF 5.x.

#include "driver/pcnt.h"

// LEDC dung Arduino API moi (ledcAttach + ledcWrite nhan pin, khong can channel).

// Khong include "driver/ledc.h" de tranh xung dot symbol.



// ============== HARDWARE CONFIG ==============

#define SDA_PIN       10

#define SCL_PIN       11

#define PCA_ADDR      0x40



// --- BTS7960 (thay cho RELAY_PIN=2) ---

#define BTS_RPWM_PIN     2     // Forward PWM

#define BTS_LPWM_PIN     4     // Reverse PWM

#define BTS_PWM_FREQ_HZ  5000  // 5 kHz (BTS7960 spec: 1-25 kHz)

#define BTS_PWM_RES_BITS 8     // 0..255

#define BTS_PWM_MAX      255   // full duty

#define BTS_PWM_FWD_FULL 240   // duty toi da khi speed=100% (de headroom cho PID)

// R_EN / L_EN noi 5V (always enabled) -> khong can chan GPIO



// --- JGB37-545 encoder (thay cho RELAY) ---

#define ENC_A_PIN        5     // Channel A (yellow)

#define ENC_B_PIN        6     // Channel B (white)

#define ENC_PPR_SHAFT    330   // JGB37-545: 11 PPR motor * 30:1 gearbox

                                // Do giai ti so gearbox thật tren phan cung cua ban

                                // (1:30 -> 330, 1:45 -> 495, 1:60 -> 660)

#define PCNT_UNIT_ENC    PCNT_UNIT_0

#define PCNT_CHAN_A      PCNT_CHANNEL_0

#define PCNT_CHAN_B      PCNT_CHANNEL_1



// --- Sensor (giu nguyen GPIO 19) ---

#define SENSOR2_PIN      19    // Sensor LM393

// LM393 cua he hien tai active-LOW: LOW = co vat can, dung belt.

// Neu sensor cua ban active-HIGH, doi LOW thanh HIGH.

#define SENSOR_ACTIVE_LEVEL LOW



// ============== SERVO CONFIG ==============

// --- Dinh nghia day xung (pulse width) theo TUNG LOAI servo ---
// MG995  (servo 0 "Base", servo 5 "Gripper"): datasheet 1000..2000 us
// MG996R (servo 1..4):                    datasheet 1000..2000 us
//   (MG996R chay duoc toi 600..2400 us, nhung dung chung 1000..2000 de
//    moi goc <-> do rong xung cua ca 6 khap luon mot mot => DONG BO HOA)
#define MG995_MIN_US   1000
#define MG995_MAX_US   2000
#define MG996R_MIN_US  1000
#define MG996R_MAX_US  2000

#define SERVO_FREQ    50

#define SERVO_COUNT   6

#define MAX_STEPS     30

// Loai servo tung khap (dung de chon day xung phu hop)
enum ServoType {
  SERVO_TYPE_MG995  = 0,
  SERVO_TYPE_MG996R = 1
};



Adafruit_PWMServoDriver pwm = Adafruit_PWMServoDriver();



const char* servoNames[SERVO_COUNT] = {

  "Base", "Shoulder", "Elbow", "Wrist", "Tool Rotate", "Gripper"

};

// Loai servo tung khap: 0 = Base (MG995), 5 = Gripper (MG995), 1..4 = MG996R
const uint8_t servoTypes[SERVO_COUNT] = {

  SERVO_TYPE_MG995, SERVO_TYPE_MG996R, SERVO_TYPE_MG996R,

  SERVO_TYPE_MG996R, SERVO_TYPE_MG996R, SERVO_TYPE_MG995

};



// Vi tri hien tai cua cac servo

uint16_t currentAngles[SERVO_COUNT] = {90, 90, 90, 90, 90, 90};

// Vi tri thuc te (dung cho smooth movement)

float actualAngles[SERVO_COUNT] = {90, 90, 90, 90, 90, 90};

// Vi tri cuoi cung da hoan thanh (ky thuat VaToLe)

uint16_t lastCompletedAngles[SERVO_COUNT] = {90, 90, 90, 90, 90, 90};



// Home position - co the thay doi runtime qua lenh SETHOME

uint16_t homeAngles[SERVO_COUNT] = {95, 90, 180, 54, 82, 50};

uint16_t homeDelayMs = 0;  // delay giua cac servo khi ve home (0 = simultaneous smooth)



// Mapping tu servo logical id -> PCA9685 PWM channel thuc te tren board.

// Cho phep servo logical (0..SERVO_COUNT-1) anh xa sang channel bat ky (0..15) tren PCA.

// Mac dinh: Servo 0..4 -> PWM 0..4, Servo 5 (Gripper) -> PWM 5 (chan 5 tren PCA).

// Co the doi runtime bang lenh UART `SETMAP:c0,c1,c2,c3,c4,c5`.

uint8_t pcaChannel[SERVO_COUNT] = {0, 1, 8, 3, 4, 5};

#define PCA_CHANNELS_TOTAL 16



// ============== BELT TYPES (enum + struct) ==============
//
// Dinh nghia o day (truoc moi ham) de prototype sinh tu dong cua
// Arduino luon thay BeltStateEnum truoc khi dung.

enum BeltStateEnum : uint8_t {

  BELT_STOPPED  = 0,

  BELT_RUN_FWD  = 1,

  BELT_RUN_REV  = 2,

};



struct BeltController {

  // --- High-level state ---

  BeltStateEnum state;            // STOPPED / FWD / REV

  uint8_t       targetDuty;       // duty yeu cau (0..255), co the den tu user (open-loop) hoac PID

  uint8_t       currentDuty;      // duty dang ap (co ramp)

  float       targetRPM;            // RPM yeu cau khi dung PID mode

  float       currentRPM;         // RPM do tu encoder

  // --- PID ---

  float       pidKp, pidKi, pidKd;

  float       pidIntegral;

  float       pidLastError;

  bool      usePID;               // false = open-loop (BELT:DUTY:N)

  // --- Ramp timing ---

  unsigned long lastRampMs;

  unsigned long lastPIDMs;

  unsigned long lastRPMMs;

  // --- Stall detection ---

  bool      stalled;

  unsigned long stallCheckStartMs;

  int32_t   stallStartCount;

  // --- Direction change deadtime ---

  unsigned long lastDirChangeMs;

  // --- Last raw count for stall detection ---

  int32_t   lastEncoderRaw;

  // --- Encoder (PCNT) wrapper ---

  int32_t   encoderAccum;         // tich luy signed count tu PCNT (xu ly wraparound)

  int16_t   lastPcntValue;        // gia tri PCNT doc lan truoc (16-bit signed, de detect wrap)

} belt = {

  BELT_STOPPED,

  0, 0,

  60.0, 0.0,

  1.5, 0.2, 0.0,

  0.0, 0.0,

  true,

  0, 0, 0,

  false, 0, 0,

  0,

  0,

  0, 0,

};


// ============== I2C BIT-BANG DIAGNOSTIC ==============

// Doc mot byte tu thiet bi I2C bang cach "noi" truc tiep SDA/SCL.
// Muc dich: doc chu ky xung THAT tren bus, doc lap voi thu vien Arduino
// (giup kiem tra day co bi keo, bus co bi treo, hay thiet bi khong phan hoi).

void bbSdaRelease() {

  pinMode(SDA_PIN, INPUT);  // dong mo (pull-up noi san)

}

void bbSdaLow() {

  pinMode(SDA_PIN, OUTPUT);

  digitalWrite(SDA_PIN, LOW);

}

void bbSclRelease() {

  pinMode(SCL_PIN, INPUT);

}

void bbSclLow() {

  pinMode(SCL_PIN, OUTPUT);

  digitalWrite(SCL_PIN, LOW);

}

void bbDelay() {

  delayMicroseconds(12);  // ~40kHz: du cham cho day dai + module PCA9685

}

bool bbWriteBit(bool bit) {

  if (bit) bbSdaRelease(); else bbSdaLow();

  bbDelay();

  bbSclRelease();

  bbDelay();

  bool ack = (digitalRead(SDA_PIN) == LOW);  // slave keo SDA low = ACK

  bbSclLow();

  bbDelay();

  return ack;

}

bool bbWriteByte(uint8_t byte) {

  for (int i = 7; i >= 0; i--) {

    bbWriteBit((byte >> i) & 1);

  }

  return bbWriteBit(true);  // ACK bit

}

uint8_t bbReadByte(bool sendAck) {

  uint8_t value = 0;

  bbSdaRelease();

  for (int i = 7; i >= 0; i--) {

    bbSclRelease();

    bbDelay();

    if (digitalRead(SDA_PIN)) value |= (1 << i);

    bbSclLow();

    bbDelay();

  }

  // ACK/NACK
  if (sendAck) bbSdaRelease(); else bbSdaLow();

  bbDelay();

  bbSclRelease();

  bbDelay();

  bbSclLow();

  bbSdaRelease();

  bbDelay();

  return value;

}

uint8_t bitBangReadI2C(uint8_t devAddr, uint8_t reg) {

  // Start
  bbSdaRelease();

  bbSclRelease();

  bbDelay();

  bbSdaLow();

  bbDelay();

  bbSclLow();

  bbDelay();

  // Dia chi + write
  bbWriteByte((uint8_t)(devAddr << 1));

  // Ghi dia chi register
  bbWriteByte(reg);

  // Repeated start
  bbSdaRelease();

  bbDelay();

  bbSclRelease();

  bbDelay();

  bbSdaLow();

  bbDelay();

  bbSclLow();

  bbDelay();

  // Dia chi + read
  bbWriteByte((uint8_t)((devAddr << 1) | 1));

  uint8_t value = bbReadByte(false);

  // Stop
  bbSdaLow();

  bbDelay();

  bbSclRelease();

  bbDelay();

  bbSdaRelease();

  bbDelay();

  return value;

}

// ============== MOVEMENT CONFIG ==============

// PCA9685 servo output is 50 Hz. A 20 ms trajectory tick gives the hardware

// a real new target each update instead of rapid repeated PWM commands.

uint8_t smoothSteps = 18;        // minimum samples for every S-curve move

uint8_t smoothDelay = 20;        // trajectory tick (ms), safe range 15..30

uint16_t stepPauseDelay = 120;   // short settle time between taught waypoints



// Conservative maximum joint speeds (degree/s). Shoulder and elbow carry the

// load, therefore a large move is synchronized to their safe duration.

const float JOINT_MAX_SPEED_DPS[SERVO_COUNT] = {

  80.0f, 45.0f, 45.0f, 70.0f, 100.0f, 55.0f

};

const uint16_t MIN_SCURVE_MOVE_MS = 320;

const uint16_t MAX_SCURVE_MOVE_MS = 1800;

bool continuousMode = false;



// ============== STATE ==============

enum SystemState {

  STATE_IDLE,        // Dang cho, belt chay

  STATE_DETECTING,   // Da gui DETECT, doi Python

  STATE_RUNNING,     // Dang chay kich ban

  STATE_WAITING_PHASE2, // Pha 1 da xong, giu khung va cho RUN pha 2

};



SystemState sysState = STATE_IDLE;

bool conveyorRunning = false;  // Backward-compat flag (conveyor ON/OFF nhu relay)

bool lastSensorState = HIGH;

bool scriptRunning = false;

bool holdConveyorAfterRun = false;

unsigned long detectSentTime = 0;

const unsigned long DETECT_TIMEOUT_MS = 30000;



// ===== Sensor debouncing + Relay hold time =====

// Cam bien phai LOW lien tuc >= SENSOR_DEBOUNCE_MS moi tinh la co vat can that

// (chong nhieu/bouncing cua LM393)

const unsigned long SENSOR_DEBOUNCE_MS = 80;



// Sau khi sensor trigger, relay phai giu OFF >= RELAY_HOLD_MIN_MS

// (chong "nhay" - OFF roi ON ngay khi Python gui NO_DETECT qua som,

// chua kip xu ly detection de gui RUN)

const unsigned long RELAY_HOLD_MIN_MS = 2000;



// State cho debouncing

unsigned long sensorLowSinceMs = 0;

bool sensorLowActive = false;

// Da xu ly mot lan cho muc LOW hien tai. Chi reset khi sensor tro lai HIGH.

// Bien nay tranh bo sot trigger khi canh HIGH -> LOW xay ra truoc khi du 80 ms debounce.

bool sensorBlockHandled = false;



// Belt phai giu dung tu luc sensor phat hien vat cho den khi RUN ket thuc.

// Dung de ngan lenh BELT:START/CONVEYOR:ON bat lai belt trong khi robot dang xu ly vat.

bool conveyorBlockedBySensor = false;



// State cho hold time

unsigned long sensorTriggerTime = 0;   // Thoi diem sensor vua trigger (relay vua OFF)

bool noDetectPending = false;          // NO_DETECT den som, doi het thoi gian giu toi thieu

// Report a timeout once, but never release a detected object automatically.

bool detectionTimeoutReported = false;



// Sequence dang chay

uint16_t runningSequence[MAX_STEPS][SERVO_COUNT];

uint8_t runningStepCount = 0;

uint8_t currentStepIndex = 0;



// ============================================================================

// BELT CONTROLLER (BTS7960 + JGB37-545 encoder)

// ============================================================================

//

// Trang thai belt (state machine don gian):

//   BELT_STOPPED  : belt khong quay, RPWM=LPWM=0

//   BELT_RUN_FWD  : belt chay toi, RPWM=duty, LPWM=0

//   BELT_RUN_REV  : belt chay lui, RPWM=0, LPWM=duty

//

// Baud ramp: tang/giam currentDuty 5 don vi moi 20ms (de khong giat dong co)

// PID toc do: cap nhat moi 100ms, muc tieu giu RPM o targetRPM

// Encoder: doc PCNT, tinh delta, RPM = (delta / PPR) * (60000 / windowMs)

// ============================================================================







// PID + ramp timing constants

const uint8_t  BTS_RAMP_STEP       = 5;     // duty units / ramp tick (~2% per tick)

const uint16_t BTS_RAMP_INTERVAL   = 20;    // ms

const uint16_t BTS_PID_INTERVAL    = 100;   // ms

const uint16_t BTS_RPM_WINDOW_MS   = 200;   // do RPM trong 200ms

const uint16_t BTS_STALL_TIMEOUT_MS = 1500; // duty>0 nhung RPM<5 trong 1.5s -> stalled

const unsigned long BTS_DIR_DEADTIME_MS = 800; // tranh shoot-through khi doi chieu

const float BTS_PID_OUTPUT_SCALE = 2.55;     // 1% PWM ~ 2.55 duty units (heuristic)



// ============== UTIL ==============

uint16_t angleToPulse(int angle, uint8_t servoId) {
  angle = constrain(angle, 0, 180);
  if (servoId >= SERVO_COUNT) servoId = 0;
  const bool isMG995 = (servoTypes[servoId] == SERVO_TYPE_MG995);
  const int minUs = isMG995 ? MG995_MIN_US : MG996R_MIN_US;
  const int maxUs = isMG995 ? MG995_MAX_US : MG996R_MAX_US;
  const uint32_t pulseUs = map(angle, 0, 180, minUs, maxUs);
  const float periodUs = 1000000.0f / SERVO_FREQ;
  return (uint16_t)roundf(pulseUs * 4096.0f / periodUs);
}



// S-curve easing (jerk-limited)

inline float sCurve(float t) {

  return t * t * t * (t * (6.0f * t - 15.0f) + 10.0f);

}



void sendMsg(const String &msg) {

  Serial.println(msg);

}



void logMsg(const String &msg) {

  Serial.println("LOG:" + msg);

}



void errorMsg(const String &msg) {

  Serial.println("ERROR:" + msg);

}



// ============== SERVO MOVEMENT ==============

// Helper: ghi PWM cho 1 servo (anh xa servoNum -> pcaChannel)

inline void setServoPWM(uint8_t servoNum, uint16_t pulse) {

  if (servoNum >= SERVO_COUNT) return;

  pwm.setPWM(pcaChannel[servoNum], 0, pulse);

}



void writeServoAngle(uint8_t servoNum, uint16_t angle) {

  if (servoNum >= SERVO_COUNT) return;

  if (angle > 180) angle = 180;

  setServoPWM(servoNum, angleToPulse(angle, servoNum));

  actualAngles[servoNum] = angle;

  currentAngles[servoNum] = angle;

  lastCompletedAngles[servoNum] = angle;

}



uint8_t synchronizedSCurveSteps(const float diff[SERVO_COUNT]) {

  float requiredMs = MIN_SCURVE_MOVE_MS;

  for (uint8_t i = 0; i < SERVO_COUNT; i++) {

    float jointMs = fabs(diff[i]) * 1000.0f / JOINT_MAX_SPEED_DPS[i];

    if (jointMs > requiredMs) requiredMs = jointMs;

  }

  requiredMs = constrain(requiredMs, (float)MIN_SCURVE_MOVE_MS,

                         (float)MAX_SCURVE_MOVE_MS);

  uint8_t speedBasedSteps = (uint8_t)ceilf(requiredMs / smoothDelay);

  uint8_t minimumSteps = constrain(smoothSteps, (uint8_t)8, (uint8_t)90);

  return constrain(max(speedBasedSteps, minimumSteps), (uint8_t)8, (uint8_t)90);

}



void moveAllServosSmooth(const uint16_t targetAngles[SERVO_COUNT]);



void moveServoSmooth(uint8_t servoNum, uint16_t targetAngle) {

  if (servoNum >= SERVO_COUNT) return;

  uint16_t target[SERVO_COUNT];

  for (uint8_t i = 0; i < SERVO_COUNT; i++) {

    target[i] = (uint16_t)(actualAngles[i] + 0.5f);

  }

  target[servoNum] = min((uint16_t)180, targetAngle);

  moveAllServosSmooth(target);

}



// One common S-curve time base for all six joints. Every joint starts from

// its actual completed angle and reaches its target at the same instant.

void moveAllServosSmooth(const uint16_t targetAngles[SERVO_COUNT]) {

  float start[SERVO_COUNT];

  float diff[SERVO_COUNT];

  bool hasMotion = false;



  for (uint8_t i = 0; i < SERVO_COUNT; i++) {

    start[i] = actualAngles[i];

    diff[i] = (float)min((uint16_t)180, targetAngles[i]) - start[i];

    if (fabs(diff[i]) >= 0.5f) hasMotion = true;

  }

  if (!hasMotion) return;



  uint8_t steps = synchronizedSCurveSteps(diff);

  for (uint8_t step = 1; step <= steps; step++) {

    float t = (float)step / (float)steps;

    float eased = sCurve(t);  // zero velocity and acceleration at both ends

    for (uint8_t i = 0; i < SERVO_COUNT; i++) {

      float pos = start[i] + diff[i] * eased;

      setServoPWM(i, angleToPulse((uint16_t)(pos + 0.5f), i));

      actualAngles[i] = pos;

    }

    delay(smoothDelay);

  }



  for (uint8_t i = 0; i < SERVO_COUNT; i++) {

    writeServoAngle(i, min((uint16_t)180, targetAngles[i]));

  }

}



// Di chuyen ve home - tuy chon sequential (co delay giua cac servo) hoac simultaneous smooth

void moveToHome() {

  if (homeDelayMs > 0) {

    // Sequential: di chuyen tung servo, delay giua moi servo

    for (uint8_t i = 0; i < SERVO_COUNT; i++) {

      moveServoSmooth(i, homeAngles[i]);

      if (i < SERVO_COUNT - 1) delay(homeDelayMs);

    }

  } else {

    // Simultaneous smooth: tat ca servo ve home cung luc

    moveAllServosSmooth(homeAngles);

  }

  logMsg("Moved to HOME");

}



// ============================================================================

// BELT IMPLEMENTATION

// ============================================================================



// --- LEDC (PWM) ---

// Arduino ESP32 3.x su dung pin-based API: ledcAttach(pin, freq, res) + ledcWrite(pin, duty).

// Ham cu (ledcSetup/ledcAttachPin/ledcWrite voi channel) da bi loai bo.

static inline void beltWritePWM(uint8_t rpwm_duty, uint8_t lpwm_duty) {

  ledcWrite(BTS_RPWM_PIN, rpwm_duty);

  ledcWrite(BTS_LPWM_PIN, lpwm_duty);

}



void setupBeltPWM() {

  // Moi pin duoc gan channel LEDC tu dong boi Arduino core.

  ledcAttach(BTS_RPWM_PIN, BTS_PWM_FREQ_HZ, BTS_PWM_RES_BITS);

  ledcAttach(BTS_LPWM_PIN, BTS_PWM_FREQ_HZ, BTS_PWM_RES_BITS);

  beltWritePWM(0, 0);  // Start with belt fully OFF (coast)

}



// --- PCNT (Encoder) ---

// Doc PCNT va cap nhat belt.encoderAccum (int32_t signed, xu ly wraparound 16-bit)

static void beltReadEncoder() {

  int16_t raw;

  pcnt_get_counter_value(PCNT_UNIT_ENC, &raw);

  // Xu ly wraparound 16-bit signed: raw trong [-32768, 32767]

  // delta = raw - lastPcntValue (signed), neu lon hon 32767 -> wrap xuong, neu nho hon -32767 -> wrap len

  int32_t delta = (int32_t)raw - (int32_t)belt.lastPcntValue;

  if (delta >  32767) delta -= 65536;

  if (delta < -32767) delta += 65536;

  belt.encoderAccum += delta;

  belt.lastPcntValue = raw;

}



void setupBeltEncoder() {

  pcnt_config_t cfgA = {

    .pulse_gpio_num = ENC_A_PIN,

    .ctrl_gpio_num  = ENC_B_PIN,

    .lctrl_mode     = PCNT_MODE_REVERSE,

    .hctrl_mode     = PCNT_MODE_KEEP,

    .pos_mode       = PCNT_COUNT_INC,

    .neg_mode       = PCNT_COUNT_DEC,

    .counter_h_lim  = 32767,

    .counter_l_lim  = -32768,

    .unit           = PCNT_UNIT_ENC,

    .channel        = PCNT_CHAN_A,

  };

  pcnt_unit_config(&cfgA);

  pcnt_config_t cfgB = {

    .pulse_gpio_num = ENC_B_PIN,

    .ctrl_gpio_num  = ENC_A_PIN,

    .lctrl_mode     = PCNT_MODE_REVERSE,

    .hctrl_mode     = PCNT_MODE_KEEP,

    .pos_mode       = PCNT_COUNT_INC,

    .neg_mode       = PCNT_COUNT_DEC,

    .counter_h_lim  = 32767,

    .counter_l_lim  = -32768,

    .unit           = PCNT_UNIT_ENC,

    .channel        = PCNT_CHAN_B,

  };

  pcnt_unit_config(&cfgB);

  // Bo qua glitch filter - pcnt_set_glitch_filter bi loai trong ESP-IDF 5.x/PCNT driver moi.

  // Encoder tin hiu sach (E6B2-CWZ6C output totem-pole) nen khong can filter.

  // Neu can filter, su dung pcnt_new_glitch_filter() + pcnt_glitch_filter_enable() (API moi).

  pcnt_counter_pause(PCNT_UNIT_ENC);

  pcnt_counter_clear(PCNT_UNIT_ENC);

  pcnt_counter_resume(PCNT_UNIT_ENC);

  belt.lastPcntValue = 0;

  belt.encoderAccum = 0;

}



// Tinh RPM moi (goi moi ~200ms)

static void beltComputeRPM() {

  unsigned long now = millis();

  // pcnt_get_counter_value tra ve int16_t* (signed 16-bit) - vi bo dem PCNT la 16-bit hardware.

  int16_t raw_now;

  pcnt_get_counter_value(PCNT_UNIT_ENC, &raw_now);

  // Xu ly wraparound 16-bit signed (raw_now va belt.lastPcntValue cung int16_t)

  int32_t delta = (int32_t)raw_now - (int32_t)belt.lastPcntValue;

  if (delta >  32767) delta -= 65536;

  if (delta < -32767) delta += 65536;

  belt.encoderAccum += delta;

  belt.lastPcntValue = raw_now;

  unsigned long dt = now - belt.lastRPMMs;

  if (dt == 0) dt = 1;

  // RPM = (delta / PPR) * (60000 / dt_ms)

  // Neu encoderAccum giam (REV), RPM se am - day la tin hieu tot

  float revs = (float)belt.encoderAccum / (float)ENC_PPR_SHAFT;

  belt.currentRPM = revs * (60000.0f / (float)dt);

  belt.encoderAccum = 0;  // reset accumulator (chi tinh RPM trong window)

  belt.lastRPMMs = now;

}



// PID: cap nhat targetDuty de dat targetRPM

static void beltUpdatePID() {

  if (!belt.usePID) return;

  if (belt.targetRPM <= 0.0f) {

    belt.targetDuty = 0;

    belt.pidIntegral = 0;

    belt.pidLastError = 0;

    return;

  }

  float error = belt.targetRPM - belt.currentRPM;

  // Chieu quan trong: RPM am (REV) khi targetRPM duong (FWD) -> error lon

  // -> PID se tang duty de quay dung chieu

  belt.pidIntegral += error;

  // Anti-windup: gioi han integral

  if (belt.pidIntegral >  500.0f) belt.pidIntegral =  500.0f;

  if (belt.pidIntegral < -500.0f) belt.pidIntegral = -500.0f;

  float derivative = error - belt.pidLastError;

  float pidOut = belt.pidKp * error + belt.pidKi * belt.pidIntegral + belt.pidKd * derivative;

  belt.pidLastError = error;

  // pidOut la "thay le RPM" => duty = pidOut * ffoll + baseline de toi ieu targetRPM

  // Baseline: duty tieu chuan de dat RPM muc tieu (gia su tuyen tinh)

  // Lay heuristic: targetRPM * BTS_PWM_FWD_FULL / 100 (vi: 100% PWM -> ~ 100 RPM)

  float baseline = (float)BTS_PWM_FWD_FULL * (belt.targetRPM / 100.0f);

  int newDuty = (int)(baseline + pidOut * BTS_PID_OUTPUT_SCALE);

  // Re-scale theo state (FWD vs REV)

  if (belt.state == BELT_RUN_FWD) {

    belt.targetDuty = (uint8_t)constrain(newDuty, 0, BTS_PWM_FWD_FULL);

  } else if (belt.state == BELT_RUN_REV) {

    belt.targetDuty = (uint8_t)constrain(abs(newDuty), 0, BTS_PWM_FWD_FULL);

  } else {

    belt.targetDuty = 0;

  }

}



// Ramp currentDuty -> targetDuty (chong giat dong co)

static void beltRampStep() {

  unsigned long now = millis();

  if (now - belt.lastRampMs < BTS_RAMP_INTERVAL) return;

  belt.lastRampMs = now;

  if (belt.currentDuty < belt.targetDuty) {

    belt.currentDuty = (uint8_t)min((int)belt.targetDuty, (int)belt.currentDuty + BTS_RAMP_STEP);

  } else if (belt.currentDuty > belt.targetDuty) {

    belt.currentDuty = (uint8_t)max((int)belt.targetDuty, (int)belt.currentDuty - BTS_RAMP_STEP);

  }

}



// Stall detection: duty > 50 nhung RPM gan 0 trong 1.5s

static void beltCheckStall() {

  unsigned long now = millis();

  if (belt.state == BELT_STOPPED || belt.currentDuty < 50) {

    belt.stalled = false;

    belt.stallCheckStartMs = 0;

    belt.stallStartCount = belt.encoderAccum;

    return;

  }

  if (belt.stallCheckStartMs == 0) {

    belt.stallCheckStartMs = now;

    belt.stallStartCount = belt.encoderAccum;

    return;

  }

  if (now - belt.stallCheckStartMs >= BTS_STALL_TIMEOUT_MS) {

    // Trong 1.5s, neu RPM van < 5 -> stalled

    if (fabsf(belt.currentRPM) < 5.0f) {

      belt.stalled = true;

      logMsg("Belt STALL detected (duty=" + String(belt.currentDuty) +

             " but RPM=" + String(belt.currentRPM, 1) + ")");

    }

    belt.stallCheckStartMs = 0;

  }

}



// Apply PWM dua tren state va currentDuty

static void beltApply() {

  uint8_t rpwm = 0, lpwm = 0;

  if (belt.state == BELT_RUN_FWD) {

    rpwm = belt.currentDuty;

    lpwm = 0;

  } else if (belt.state == BELT_RUN_REV) {

    rpwm = 0;

    lpwm = belt.currentDuty;

  } else {

    rpwm = 0;

    lpwm = 0;

  }

  beltWritePWM(rpwm, lpwm);

}



// API: set state (STOPPED/FWD/REV)

static void beltSetState(BeltStateEnum newState) {

  if (newState == belt.state) return;

  unsigned long now = millis();

  // Deadtime khi doi chieu (tranh shoot-through tren H-bridge)

  if ((belt.state == BELT_RUN_FWD && newState == BELT_RUN_REV) ||

      (belt.state == BELT_RUN_REV && newState == BELT_RUN_FWD)) {

    if (now - belt.lastDirChangeMs < BTS_DIR_DEADTIME_MS) {

      logMsg("Belt dir change blocked (deadtime " +

             String(now - belt.lastDirChangeMs) + "ms < " +

             String(BTS_DIR_DEADTIME_MS) + "ms)");

      return;

    }

  }

  // Neu dang chay FWD/REV va chuyen sang STOPPED -> giam duty ve 0 truoc

  // (handled by ramp); neu tu STOPPED sang FWD/REV -> cap nhat targetDuty

  if (newState == BELT_STOPPED) {

    belt.targetDuty = 0;

  } else if (belt.usePID) {

    // PID se tinh targetDuty tu targetRPM o beltUpdatePID()

    belt.targetDuty = (uint8_t)(BTS_PWM_FWD_FULL * belt.targetRPM / 100.0f);

  }

  belt.state = newState;

  belt.lastDirChangeMs = now;

  if (newState == BELT_RUN_FWD) {

    logMsg("Belt -> FWD (target RPM=" + String(belt.targetRPM, 1) +

           ", PID=" + (belt.usePID ? "on" : "off") + ")");

  } else if (newState == BELT_RUN_REV) {

    logMsg("Belt -> REV (target RPM=" + String(belt.targetRPM, 1) +

           ", PID=" + (belt.usePID ? "on" : "off") + ")");

  } else {

    logMsg("Belt -> STOP");

  }

}



// API: set RPM (khi PID bat)

static void beltSetSpeedPct(uint8_t pct) {

  if (pct > 100) pct = 100;

  belt.targetRPM = (float)pct;  // gia su 0..100 RPM (he so tu dong dat quan)

  // Hoac scale theo PPR: rpm = pct * (max_rpm / 100)

  // Mac dinh: targetRPM=60.0, nen pct=100 -> 60 RPM

  belt.targetRPM = pct * (60.0f / 100.0f);

  if (belt.usePID && belt.state != BELT_STOPPED) {

    belt.targetDuty = (uint8_t)(BTS_PWM_FWD_FULL * pct / 100.0f);

  }

  logMsg("Belt speed set to " + String(pct) + "% (target RPM=" +

         String(belt.targetRPM, 1) + ")");

}



// API: set open-loop duty (bo qua PID)

static void beltSetDuty(uint8_t duty) {

  belt.usePID = false;

  if (belt.state == BELT_STOPPED) {

    belt.state = (duty > 0) ? BELT_RUN_FWD : BELT_STOPPED;

  }

  belt.targetDuty = duty;

  logMsg("Belt duty set to " + String(duty) + " (open-loop, PID off)");

}



// Public update: goi tu loop()

void updateBelt() {

  unsigned long now = millis();

  // 1) Tinh RPM moi ~200ms

  if (now - belt.lastRPMMs >= BTS_RPM_WINDOW_MS) {

    beltComputeRPM();

  }

  // 2) PID moi ~100ms

  if (now - belt.lastPIDMs >= BTS_PID_INTERVAL) {

    beltUpdatePID();

    belt.lastPIDMs = now;

  }

  // 3) Ramp duty

  beltRampStep();

  // 4) Apply PWM

  beltApply();

  // 5) Stall detection

  beltCheckStall();

}



// API tra ve trang thai (de BELT:STATUS)

String beltStatusString() {

  String s = "BELT_STATUS:rpm=" + String(belt.currentRPM, 1) +

             ",duty=" + String(belt.currentDuty) +

             ",target_duty=" + String(belt.targetDuty) +

             ",state=";

  switch (belt.state) {

    case BELT_STOPPED: s += "STOPPED"; break;

    case BELT_RUN_FWD: s += "FWD";    break;

    case BELT_RUN_REV: s += "REV";    break;

  }

  s += ",dir=";

  s += (belt.state == BELT_RUN_FWD) ? "FWD" : (belt.state == BELT_RUN_REV) ? "REV" : "STOP";

  s += ",target_rpm=" + String(belt.targetRPM, 1);

  s += ",pid=" + String(belt.pidKp, 2) + "," + String(belt.pidKi, 2) + "," + String(belt.pidKd, 2);

  s += ",stalled=" + String(belt.stalled ? "1" : "0");

  return s;

}



// ============================================================================

// BACKWARD-COMPATIBLE CONVEYOR API (CONVEYOR:ON/OFF -> alias cua BELT:START/STOP)

// ============================================================================

void setConveyor(bool on) {

  if (on && conveyorBlockedBySensor) {

    logMsg("Belt start ignored: waiting for sensor workflow/script");

    return;

  }

  conveyorRunning = on;  // giu bien cu de tuong thich

  if (on) {

    // Belt chay theo chieu da set (mac dinh FWD)

    if (belt.state == BELT_STOPPED) {

      beltSetState(BELT_RUN_FWD);

    }

  } else {

    beltSetState(BELT_STOPPED);

  }

}



// ============== SEQUENCE EXECUTION ==============

void executeNextStep() {

  if (currentStepIndex >= runningStepCount) {

    // Het step

    logMsg("Sequence complete");

    sendMsg("DONE");

    scriptRunning = false;

    sendMsg("RUN_END");

    if (holdConveyorAfterRun) {

      // Phase 1 finished: Python remembers the detected class and will send

      // phase 2 as a new RUN. Never release the belt while the gripper holds

      // the object between these two independently taught scripts.

      holdConveyorAfterRun = false;

      sysState = STATE_WAITING_PHASE2;

      conveyorBlockedBySensor = true;

      setConveyor(false);

      sendMsg("STATE:WAIT_PHASE2");

    } else {

      sysState = STATE_IDLE;

      sendMsg("STATE:IDLE");

      // Chi mo khoa sau khi toan bo kich ban da chay xong, roi bat lai belt.

      conveyorBlockedBySensor = false;

      delay(200);

      setConveyor(true);

    }

    return;

  }



  uint16_t target[SERVO_COUNT];

  for (uint8_t i = 0; i < SERVO_COUNT; i++) {

    target[i] = runningSequence[currentStepIndex][i];

  }



  Serial.print("LOG:Step ");

  Serial.print(currentStepIndex + 1);

  Serial.print("/");

  Serial.println(runningStepCount);

  sendMsg("STEP:" + String(currentStepIndex + 1) + "/" + String(runningStepCount));



  moveAllServosSmooth(target);



  currentStepIndex++;



  if (!continuousMode && currentStepIndex < runningStepCount) {

    delay(stepPauseDelay);

  }

}



// ============== COMMAND PARSING ==============

void parseRunCommand(const String &payload, bool holdAfterRun = false) {

  // payload la phan sau "RUN:"

  // format: "90,90,90,90,90|45,60,90,90,30|..."

  runningStepCount = 0;

  currentStepIndex = 0;



  int pos = 0;

  while (pos < (int)payload.length() && runningStepCount < MAX_STEPS) {

    int sep = payload.indexOf('|', pos);

    String stepStr;

    if (sep == -1) {

      stepStr = payload.substring(pos);

      pos = payload.length();

    } else {

      stepStr = payload.substring(pos, sep);

      pos = sep + 1;

    }

    stepStr.trim();

    if (stepStr.length() == 0) break;



    // Parse SERVO_COUNT goc phan cach boi dau ','

    uint16_t angles[SERVO_COUNT] = {90, 90, 90, 90, 90, 90};

    int aPos = 0;

    uint8_t idx = 0;

    while (idx < SERVO_COUNT && aPos < (int)stepStr.length()) {

      int comma = stepStr.indexOf(',', aPos);

      String aStr = (comma == -1) ? stepStr.substring(aPos) : stepStr.substring(aPos, comma);

      aStr.trim();

      angles[idx++] = (uint16_t)aStr.toInt();

      if (comma == -1) break;

      aPos = comma + 1;

    }

    for (uint8_t i = 0; i < SERVO_COUNT; i++) {

      runningSequence[runningStepCount][i] = angles[i];

    }

    runningStepCount++;

  }



  Serial.print("LOG:RUN received ");

  Serial.print(runningStepCount);

  Serial.println(" steps");



  if (runningStepCount == 0) {

    errorMsg("Empty RUN sequence");

    return;

  }



  sysState = STATE_RUNNING;

  scriptRunning = true;

  holdConveyorAfterRun = holdAfterRun;

  sendMsg("RUN_START:" + String(runningStepCount));

  sendMsg("STATE:RUNNING");

  executeNextStep();

}



void handleSerialCommand(String cmd) {

  cmd.trim();

  if (cmd.length() == 0) return;



  // PING

  if (cmd == "PING") {

    sendMsg("PONG");

    return;

  }



  // SERVO:id:angle

  if (cmd.startsWith("SERVO:")) {

    int p1 = cmd.indexOf(':');

    int p2 = cmd.indexOf(':', p1 + 1);

    if (p1 > 0 && p2 > p1) {

      uint8_t id = cmd.substring(p1 + 1, p2).toInt();

      uint16_t angle = cmd.substring(p2 + 1).toInt();

      if (id < SERVO_COUNT) {

        moveServoSmooth(id, angle);

        Serial.print("LOG:Servo ");

        Serial.print(id);

        Serial.print(" -> ");

        Serial.print(angle);

        Serial.println("°");

      } else {

        errorMsg("Invalid servo id");

      }

    } else {

      errorMsg("Bad SERVO format");

    }

    return;

  }



  // HOME

  if (cmd == "HOME") {

    moveToHome();

    return;

  }



  // SETHOME:a1,a2,a3,a4,a5|delay_ms

  // Cap nhat homeAngles va vi vi tri moi

  if (cmd.startsWith("SETHOME:")) {

    String payload = cmd.substring(8);

    payload.trim();



    // Tach delay (sau dau |) neu co

    uint16_t newDelay = 0;

    int barIdx = payload.indexOf('|');

    String anglesStr = payload;

    if (barIdx >= 0) {

      anglesStr = payload.substring(0, barIdx);

      String delayStr = payload.substring(barIdx + 1);

      delayStr.trim();

      newDelay = (uint16_t)delayStr.toInt();

    }



    // Parse SERVO_COUNT goc phan cach boi dau ','

    uint16_t newAngles[SERVO_COUNT] = {90, 90, 90, 90, 90, 90};

    int aPos = 0;

    uint8_t idx = 0;

    while (idx < SERVO_COUNT && aPos < (int)anglesStr.length()) {

      int comma = anglesStr.indexOf(',', aPos);

      String aStr = (comma == -1) ? anglesStr.substring(aPos) : anglesStr.substring(aPos, comma);

      aStr.trim();

      newAngles[idx++] = (uint16_t)aStr.toInt();

      if (comma == -1) break;

      aPos = comma + 1;

    }



    // Ap dung (kep ve 0..180)

    for (uint8_t i = 0; i < SERVO_COUNT; i++) {

      homeAngles[i] = (newAngles[i] > 180) ? 180 : newAngles[i];

    }

    homeDelayMs = (newDelay > 10000) ? 10000 : newDelay;



    Serial.print("LOG:Home set to [");

    for (uint8_t i = 0; i < SERVO_COUNT; i++) {

      Serial.print(homeAngles[i]);

      if (i < SERVO_COUNT - 1) Serial.print(",");

    }

    Serial.print("] delay=");

    Serial.println(homeDelayMs);



    String ack = "HOME_SET:";

    for (uint8_t i = 0; i < SERVO_COUNT; i++) {

      ack += String(homeAngles[i]);

      if (i < SERVO_COUNT - 1) ack += ",";

    }

    ack += "|" + String(homeDelayMs);

    sendMsg(ack);

    return;

  }



  // GETHOME - tra ve homeAngles hien tai

  if (cmd == "GETHOME") {

    String msg = "HOME:";

    for (uint8_t i = 0; i < SERVO_COUNT; i++) {

      msg += String(homeAngles[i]);

      if (i < SERVO_COUNT - 1) msg += ",";

    }

    msg += "|" + String(homeDelayMs);

    sendMsg(msg);

    return;

  }



  // GETPOS - tra ve vi tri thuc cua cac servo (actualAngles[] - da lam tron ve int).

  // Dung de server dong bo slider truoc khi luu step, tranh lech do moveSmooth chua xong.

  if (cmd == "GETPOS") {

    String msg = "POS:";

    for (uint8_t i = 0; i < SERVO_COUNT; i++) {

      uint16_t ang = (uint16_t)(actualAngles[i] + 0.5f);

      msg += String(ang);

      if (i < SERVO_COUNT - 1) msg += ",";

    }

    sendMsg(msg);

    return;

  }



  // SETMAP:c0,c1,c2,c3,c4,c5

  // Doi mapping tu servo logical id -> PCA9685 PWM channel.

  // VD: SETMAP:0,1,2,3,4,6 -> Servo 5 (Gripper) noi vao PWM channel 6

  if (cmd.startsWith("SETMAP:")) {

    String payload = cmd.substring(7);

    payload.trim();



    uint8_t newMap[SERVO_COUNT];

    int aPos = 0;

    uint8_t idx = 0;

    while (idx < SERVO_COUNT && aPos < (int)payload.length()) {

      int comma = payload.indexOf(',', aPos);

      String aStr = (comma == -1) ? payload.substring(aPos) : payload.substring(aPos, comma);

      aStr.trim();

      newMap[idx++] = (uint8_t)aStr.toInt();

      if (comma == -1) break;

      aPos = comma + 1;

    }

    if (idx != SERVO_COUNT) {

      errorMsg("SETMAP: thieu gia tri (can " + String(SERVO_COUNT) + " channels)");

      return;

    }

    // Validate trong khoang 0..15

    for (uint8_t i = 0; i < SERVO_COUNT; i++) {

      if (newMap[i] >= PCA_CHANNELS_TOTAL) {

        errorMsg("SETMAP: channel " + String(newMap[i]) + " ngoai khoang [0.." + String(PCA_CHANNELS_TOTAL - 1) + "]");

        return;

      }

    }

    for (uint8_t i = 0; i < SERVO_COUNT; i++) {

      pcaChannel[i] = newMap[i];

    }

    Serial.print("LOG:PCA map = [");

    for (uint8_t i = 0; i < SERVO_COUNT; i++) {

      Serial.print(pcaChannel[i]);

      if (i < SERVO_COUNT - 1) Serial.print(",");

    }

    Serial.println("]");



    String ack = "MAP_SET:";

    for (uint8_t i = 0; i < SERVO_COUNT; i++) {

      ack += String(pcaChannel[i]);

      if (i < SERVO_COUNT - 1) ack += ",";

    }

    sendMsg(ack);

    return;

  }



  // GETMAP - tra ve mapping hien tai

  if (cmd == "GETMAP") {

    String msg = "MAP:";

    for (uint8_t i = 0; i < SERVO_COUNT; i++) {

      msg += String(pcaChannel[i]);

      if (i < SERVO_COUNT - 1) msg += ",";

    }

    sendMsg(msg);

    return;

  }



  // PCA:IO - doc muc logic thuc cua SDA/SCL va do keo pull-up

  if (cmd == "PCA:IO") {

    pinMode(SDA_PIN, INPUT);

    pinMode(SCL_PIN, INPUT);

    int sdaIdle = digitalRead(SDA_PIN);

    int sclIdle = digitalRead(SCL_PIN);

    // Do pull-up that: keo SDA xuong LOW, sau do THA ra (INPUT) va doc lai.
    // Neu co pull-up noi san (module PCA9685), dien ap se keo len HIGH.
    pinMode(SDA_PIN, OUTPUT);

    digitalWrite(SDA_PIN, LOW);

    delayMicroseconds(200);

    pinMode(SDA_PIN, INPUT);          // tha chan (keo len boi pull-up ngoai)

    delayMicroseconds(200);

    int sdaPulled = digitalRead(SDA_PIN);

    // Tuong tu cho SCL
    pinMode(SCL_PIN, OUTPUT);

    digitalWrite(SCL_PIN, LOW);

    delayMicroseconds(200);

    pinMode(SCL_PIN, INPUT);

    delayMicroseconds(200);

    int sclPulled = digitalRead(SCL_PIN);

    String sm = "PCA_IO:sda_idle=" + String(sdaIdle) +

                ",scl_idle=" + String(sclIdle) +

                ",sda_pulled=" + String(sdaPulled) +

                ",scl_pulled=" + String(sclPulled);

    sendMsg(sm);

    return;

  }



  // PCA:BITREAD - doc I2C thu cong (bit-bang) doc lap voi driver Arduino

  if (cmd == "PCA:BITREAD") {

    uint8_t data = bitBangReadI2C(PCA_ADDR, 0x00);

    uint8_t pre = bitBangReadI2C(PCA_ADDR, 0xFE);

    String sm = "PCA_BIT:mode1=0x" + String(data, HEX) +

                ",prescale=" + String(pre);

    sendMsg(sm);

    return;

  }



  // SERVOS:INFO - thong tin loai servo + dai xung cua tung khap (de dong bo hoa)

  if (cmd == "SERVOS:INFO") {

    for (uint8_t i = 0; i < SERVO_COUNT; i++) {

      const bool isMG995 = (servoTypes[i] == SERVO_TYPE_MG995);

      const int minUs = isMG995 ? MG995_MIN_US : MG996R_MIN_US;

      const int maxUs = isMG995 ? MG995_MAX_US : MG996R_MAX_US;

      String sm = "SERVO_INFO:id=" + String(i) +

                  ",name=" + servoNames[i] +

                  ",type=" + (isMG995 ? "MG995" : "MG996R") +

                  ",min_us=" + String(minUs) +

                  ",max_us=" + String(maxUs) +

                  ",ch=" + String(pcaChannel[i]);

      sendMsg(sm);

    }

    sendMsg("SERVOS_INFO_END");

    return;

  }



  // PCA:BBACK - kiem tra ACK o muc bit (doc lap hoan toan voi driver Wire)
  // Dung de ket luan: bus co pull-up nhung slave khong ACK => module khong
  // duoc cap nguon / GND chung / cap sai day.

  if (cmd == "PCA:BBACK") {

    uint8_t probe[3] = {PCA_ADDR, 0x41, 0x42};

    for (uint8_t i = 0; i < 3; i++) {

      bbSdaRelease();

      bbSclRelease();

      bbDelay();

      bbSdaLow();

      bbDelay();

      bbSclLow();

      bbDelay();

      bool ack = bbWriteByte((uint8_t)(probe[i] << 1));  // ghi + doc ACK bit

      // Stop condition
      bbSdaLow();

      bbDelay();

      bbSclRelease();

      bbDelay();

      bbSdaRelease();

      bbDelay();

      sendMsg("PCA_BBACK:addr=0x" + String(probe[i], HEX) +

              ",ack=" + String(ack ? 1 : 0));

    }

    return;

  }



  // PCA:READ:<ch> - doc nguoc thanh ghi PWM cua 1 kenh (0..15) de xac nhan
  // lenh dieu khien servo da that su den PCA9685.

  if (cmd.startsWith("PCA:READ:")) {

    int ch = cmd.substring(9).toInt();

    if (ch < 0 || ch > 15) {

      sendMsg("PCA_READ_ERR:kenh_khong_hop_le");

      return;

    }

    // LED0..LED15: 4 byte moi kenh, offset = 0x06 + 4*ch
    // (0x00 MODE1, 0x01 MODE2, 0x02..0x05 SUBADR/ALLCALL, 0x06 = LED0_ON_L)
    uint8_t reg = (uint8_t)(0x06 + 4 * ch);

    Wire.beginTransmission(PCA_ADDR);

    Wire.write(reg);

    Wire.endTransmission(false);

    uint8_t n = (uint8_t)Wire.requestFrom((uint8_t)PCA_ADDR, (uint8_t)4);

    uint8_t b0 = 0, b1 = 0, b2 = 0, b3 = 0;

    if (n == 4) {

      b0 = (uint8_t)Wire.read();

      b1 = (uint8_t)Wire.read();

      b2 = (uint8_t)Wire.read();

      b3 = (uint8_t)Wire.read();

    }

    uint16_t on = (uint16_t)(((uint16_t)b1 << 8) | b0);

    uint16_t off = (uint16_t)(((uint16_t)b3 << 8) | b2);

    sendMsg("PCA_READ:ch=" + String(ch) +

            ",on=" + String(on) +

            ",off=" + String(off) +

            ",us=" + String((uint32_t)off * 20000UL / 4096UL) +

            ",read_ok=" + String(n == 4 ? 1 : 0));

    return;

  }



  // PCA:PINS:<sda>,<scl> - doi chan I2C runtime roi quet lai, dung de
  // tim cap chan SDA/SCL that dang noi vao PCA9685 (khong can flash lai).

  if (cmd.startsWith("PCA:PINS:")) {

    int comma = cmd.indexOf(',', 9);

    if (comma < 0) {

      sendMsg("PCA_PINS_ERR:can_dinh_dang_PCA:PINS:sda,scl");

      return;

    }

    int sda = cmd.substring(9, comma).toInt();

    int scl = cmd.substring(comma + 1).toInt();

    if (sda < 0 || sda > 51 || scl < 0 || scl > 51 || sda == scl) {

      sendMsg("PCA_PINS_ERR:chan_khong_hop_le");

      return;

    }

    Wire.end();

    Wire.begin(sda, scl);

    Wire.setClock(400000);

    delay(50);

    // Quet dia chi 0x40 (PCA9685 mac dinh) va ca dai 0x08..0x77

    bool found = false;

    for (uint8_t addr = 0x08; addr < 0x78; addr++) {

      Wire.beginTransmission(addr);

      Wire.write(0x00);

      if (Wire.endTransmission() == 0) {

        found = true;

        String sm = "PCA_PINS_DEV:sda=" + String(sda) +

                    ",scl=" + String(scl) +

                    ",addr=0x" + String(addr, HEX);

        sendMsg(sm);

      }

    }

    // Neu tim thay dung dia chi PCA_ADDR thi khoi tao lai driver

    if (found) {

      pwm.begin();

      pwm.setOscillatorFrequency(27000000);

      pwm.setPWMFreq(SERVO_FREQ);

    }

    // Do pull-up cua cap chan dang thu (INPUT, tha chan -> pull-up keo len HIGH)
    pinMode(sda, INPUT);

    pinMode(scl, INPUT);

    delayMicroseconds(100);

    int sdaIdle = digitalRead(sda);

    int sclIdle = digitalRead(scl);

    pinMode(sda, OUTPUT);

    digitalWrite(sda, LOW);

    delayMicroseconds(200);

    pinMode(sda, INPUT);

    delayMicroseconds(200);

    int sdaPulled = digitalRead(sda);

    pinMode(scl, OUTPUT);

    digitalWrite(scl, LOW);

    delayMicroseconds(200);

    pinMode(scl, INPUT);

    delayMicroseconds(200);

    int sclPulled = digitalRead(scl);

    // Kiem tra pull-up NGOAI: dat INPUT_PULLDOWN (keo xuong manh boi ESP32).
    // Neu co pull-up ngoai (module PCA9685) thi dong len se len HIGH.
    // Neu chi co pull-up noi cua ESP32 (Wire) thi dong se xuong LOW.
    pinMode(sda, INPUT_PULLDOWN);

    pinMode(scl, INPUT_PULLDOWN);

    delayMicroseconds(500);

    int sdaDown = digitalRead(sda);

    int sclDown = digitalRead(scl);

    pinMode(sda, INPUT);

    pinMode(scl, INPUT);

    sendMsg("PCA_PINS_DONE:sda=" + String(sda) +

            ",scl=" + String(scl) +

            ",found=" + String(found ? 1 : 0) +

            ",sda_idle=" + String(sdaIdle) +

            ",scl_idle=" + String(sclIdle) +

            ",sda_pulled=" + String(sdaPulled) +

            ",scl_pulled=" + String(sclPulled) +

            ",sda_pulldown=" + String(sdaDown) +

            ",scl_pulldown=" + String(sclDown));

    return;

  }



  // PCA:SCAN - quet tat ca dia chi I2C de tim thiet bi PCA9685 that

  if (cmd == "PCA:SCAN") {

    for (uint8_t addr = 0x08; addr < 0x78; addr++) {

      Wire.beginTransmission(addr);

      Wire.write(0x00);

      uint8_t err = Wire.endTransmission();

      if (err == 0) {

        // Thu doc register 0x00 (MODE1) de xac nhan doc duoc

        uint8_t got = 0xFF;

        bool ok = false;

        Wire.beginTransmission(addr);

        Wire.write(0x00);

        if (Wire.endTransmission(false) == 0) {

          if (Wire.requestFrom((uint8_t)addr, (uint8_t)1) == 1) {

            got = (uint8_t)Wire.read();

            ok = true;

          }

        }

        String sm = "PCA_DEV:addr=0x" + String(addr, HEX) +

                    ",mode1=0x" + String(got, HEX) +

                    ",read_ok=" + String(ok ? 1 : 0);

        sendMsg(sm);

      }

    }

    sendMsg("PCA_SCAN_END");

    return;

  }



  // PCA:TEST - do phong do I2C chi doc, doc MODE1/MODE2/PRESCALE va LED0

  if (cmd == "PCA:TEST") {

    for (uint32_t clk : {100000UL, 400000UL}) {

      Wire.setClock(clk);

      uint8_t errTx = 2;

      uint8_t mode1 = 0xFF, mode2 = 0xFF, pre = 0xFF;

      uint8_t recvN = 0;

      errTx = Wire.endTransmission(true); // probe

      Wire.beginTransmission(PCA_ADDR);

      Wire.write(0x00);

      errTx = Wire.endTransmission(false);

      recvN = (uint8_t)Wire.requestFrom((uint8_t)PCA_ADDR, (uint8_t)2);

      if (recvN == 2) {

        mode1 = (uint8_t)Wire.read();

        mode2 = (uint8_t)Wire.read();

      }

      Wire.beginTransmission(PCA_ADDR);

      Wire.write(0xFE);

      Wire.endTransmission(false);

      uint8_t n2 = (uint8_t)Wire.requestFrom((uint8_t)PCA_ADDR, (uint8_t)1);

      if (n2 == 1) pre = (uint8_t)Wire.read();

      String sm = "PCA_TEST:clk=" + String(clk) +

                  ",tx_err=" + String(errTx) +

                  ",recv=" + String(recvN) +

                  ",mode1=0x" + String(mode1, HEX) +

                  ",mode2=0x" + String(mode2, HEX) +

                  ",prescale=" + String(pre);

      sendMsg(sm);

    }

    Wire.setClock(400000);

    return;

  }



  // PCA:READ - doc trang thai thuc cua PCA9685 (register raw + xung quy doi)

  if (cmd == "PCA:READ") {

    uint8_t prescale = pwm.readPrescale();

    // Doc MODE1 (0x00) va MODE2 (0x01) truc tiep qua Wire de xem trang thai chip.

    uint8_t mode1 = 0xFF, mode2 = 0xFF;

    Wire.beginTransmission(PCA_ADDR);

    Wire.write(0x00);

    if (Wire.endTransmission(false) == 0 && Wire.requestFrom((uint8_t)PCA_ADDR, (uint8_t)2) == 2) {

      mode1 = (uint8_t)Wire.read();

      mode2 = (uint8_t)Wire.read();

    }

    float tickUs = 1000000.0f * (prescale + 1) / 27000000.0f / 4096.0f;

    float freq = 27000000.0f / (4096.0f * (prescale + 1));

    String msg = "PCA_RAW:prescale=" + String(prescale) +

                 ",tick_us=" + String(tickUs, 3) +

                 ",freq=" + String(freq, 2) +

                 ",mode1=0x" + String(mode1, HEX) +

                 ",mode2=0x" + String(mode2, HEX) +

                 ",sleep=" + String((mode1 & 0x10) ? 1 : 0) +

                 ",osc_declared=27000000";

    sendMsg(msg);

    for (uint8_t ch = 0; ch < 16; ch++) {

      uint16_t on = pwm.getPWM(ch, false);

      uint16_t off = pwm.getPWM(ch, true);

      String cm = "PCA_CH:" + String(ch) +

                  ",on=" + String(on) +

                  ",off=" + String(off) +

                  ",ticks=" + String((uint16_t)(off - on)) +

                  ",us=" + String((float)(off - on) * tickUs, 1);

      sendMsg(cm);

    }

    String sm = "PCA_MAP:";

    for (uint8_t i = 0; i < SERVO_COUNT; i++) {

      sm += String(pcaChannel[i]);

      if (i < SERVO_COUNT - 1) sm += ",";

    }

    sendMsg(sm);

    return;

  }



  // RUNHOLD:... (phase 1: do not resume belt after DONE)

  if (cmd.startsWith("RUNHOLD:")) {

    String payload = cmd.substring(8);

    parseRunCommand(payload, true);

    return;

  }



  // RUN:...

  if (cmd.startsWith("RUN:")) {

    String payload = cmd.substring(4);

    parseRunCommand(payload, false);

    return;

  }



  // Python sends this after a negative or skipped DETECT result.

  // Bat buoc cho toi thieu RELAY_HOLD_MIN_MS (2s) truoc khi cho phep bat

  // lai belt - chong hien tuong "nhay" (OFF roi ON ngay) khi

  // NO_DETECT den qua som truoc khi Python kip xu ly detection va gui RUN.

  if (cmd == "NO_DETECT") {

    if (sysState == STATE_DETECTING) {

      unsigned long heldMs = millis() - sensorTriggerTime;

      if (heldMs < RELAY_HOLD_MIN_MS) {

        noDetectPending = true;

        logMsg("NO_DETECT queued until hold period ends (held=" + String(heldMs) +

               "ms < " + String(RELAY_HOLD_MIN_MS) + "ms)");

        return;

      }

      logMsg("No detection - resuming conveyor");

      sysState = STATE_IDLE;

      conveyorBlockedBySensor = false;

      noDetectPending = false;

      detectionTimeoutReported = false;

      setConveyor(true);

    }

    return;

  }



  // Fail-closed workflow: uncertain vision must not release a real object.

  // This is the explicit instructor override for skipping that object.

  if (cmd == "RELEASE_OBJECT") {

    if (sysState == STATE_DETECTING || sysState == STATE_WAITING_PHASE2) {

      sysState = STATE_IDLE;

      scriptRunning = false;

      holdConveyorAfterRun = false;

      conveyorBlockedBySensor = false;

      noDetectPending = false;

      detectionTimeoutReported = false;

      // Do not trigger again until this physical object clears the sensor.

      sensorBlockHandled = true;

      logMsg("Object released by operator - resuming conveyor");

      sendMsg("STATE:IDLE");

      setConveyor(true);

    } else {

      logMsg("RELEASE_OBJECT ignored: no sensor-held object");

    }

    return;

  }



  // STOP

  if (cmd == "STOP") {

    runningStepCount = 0;

    currentStepIndex = 0;

    sysState = STATE_IDLE;

    scriptRunning = false;

    holdConveyorAfterRun = false;

    conveyorBlockedBySensor = false;

    noDetectPending = false;

    detectionTimeoutReported = false;

    logMsg("STOP - sequence cancelled");

    return;

  }



  // ===== CONVEYOR:ON / CONVEYOR:OFF (cu, alias cho BELT:START/STOP) =====

  if (cmd.startsWith("CONVEYOR:")) {

    String state = cmd.substring(9);

    state.trim();

    if (state == "ON") {

      setConveyor(true);

    } else if (state == "OFF") {

      setConveyor(false);

    } else {

      errorMsg("Bad CONVEYOR state");

    }

    return;

  }



  // ===== BELT commands (moi) =====

  if (cmd == "BELT:START") {

    setConveyor(true);

    return;

  }

  if (cmd == "BELT:STOP") {

    setConveyor(false);

    return;

  }

  if (cmd.startsWith("BELT:DIR:")) {

    String d = cmd.substring(9);

    d.trim();

    d.toUpperCase();

    if (d == "FWD") {

      if (belt.state == BELT_RUN_REV) beltSetState(BELT_RUN_FWD);

      else if (belt.state == BELT_STOPPED) belt.state = BELT_RUN_FWD;  // pre-select direction

      logMsg("Belt direction preset -> FWD");

    } else if (d == "REV") {

      if (belt.state == BELT_RUN_FWD) beltSetState(BELT_RUN_REV);

      else if (belt.state == BELT_STOPPED) belt.state = BELT_RUN_REV;

      logMsg("Belt direction preset -> REV");

    } else {

      errorMsg("BELT:DIR phai la FWD hoac REV");

    }

    return;

  }

  if (cmd.startsWith("BELT:SPEED:")) {

    String s = cmd.substring(11);

    s.trim();

    int pct = s.toInt();

    if (pct < 0 || pct > 100) {

      errorMsg("BELT:SPEED phai trong khoang 0..100");

      return;

    }

    belt.usePID = true;

    beltSetSpeedPct((uint8_t)pct);

    return;

  }

  if (cmd.startsWith("BELT:DUTY:")) {

    String s = cmd.substring(10);

    s.trim();

    int d = s.toInt();

    if (d < 0 || d > 255) {

      errorMsg("BELT:DUTY phai trong khoang 0..255");

      return;

    }

    beltSetDuty((uint8_t)d);

    return;

  }

  if (cmd == "BELT:STATUS") {

    sendMsg(beltStatusString());

    return;

  }

  if (cmd.startsWith("BELT:PID:")) {

    String s = cmd.substring(9);

    int p1 = s.indexOf(',');

    int p2 = s.indexOf(',', p1 + 1);

    if (p1 < 0 || p2 < 0) {

      errorMsg("BELT:PID can 3 gia tri Kp,Ki,Kd (vi du: BELT:PID:1.5,0.2,0.0)");

      return;

    }

    belt.pidKp = s.substring(0, p1).toFloat();

    belt.pidKi = s.substring(p1 + 1, p2).toFloat();

    belt.pidKd = s.substring(p2 + 1).toFloat();

    belt.pidIntegral = 0;

    belt.pidLastError = 0;

    logMsg("Belt PID set Kp=" + String(belt.pidKp, 2) +

           " Ki=" + String(belt.pidKi, 2) +

           " Kd=" + String(belt.pidKd, 2));

    return;

  }



  // SETSPEED:steps:delay

  if (cmd.startsWith("SETSPEED:")) {

    int p1 = cmd.indexOf(':');

    int p2 = cmd.indexOf(':', p1 + 1);

    if (p1 > 0 && p2 > p1) {

      smoothSteps = constrain(cmd.substring(p1 + 1, p2).toInt(), 8, 90);

      smoothDelay = constrain(cmd.substring(p2 + 1).toInt(), 15, 30);

      Serial.print("LOG:Speed steps=");

      Serial.print(smoothSteps);

      Serial.print(" delay=");

      Serial.println(smoothDelay);

    }

    return;

  }



  // SETPAUSE:ms

  if (cmd.startsWith("SETPAUSE:")) {

    stepPauseDelay = cmd.substring(9).toInt();

    Serial.print("LOG:StepPause=");

    Serial.println(stepPauseDelay);

    return;

  }



  // SETCONTINUOUS:on/off

  if (cmd.startsWith("SETCONTINUOUS:")) {

    String v = cmd.substring(14);

    v.trim();

    continuousMode = (v == "on" || v == "ON" || v == "1" || v == "true");

    Serial.print("LOG:Continuous=");

    Serial.println(continuousMode ? "ON" : "OFF");

    return;

  }



  // ====== XYZ / Kinematics commands (mo rong cho he cong nghiep) ======

  // Note: IK tinh ben Python, ESP32 chi nhan joint angles tu Python.

  // Nhung cung cap 1 so tien ich cho calibration/debug.



  // IK_ACK:x,y,z,roll,pitch,gripper - Python gui ack sau khi tinh IK

  // Format ack: "IK_ACK:200,0,250,0,60,30" -> ghi log va cap nhat lastIKTarget

  if (cmd.startsWith("IK_ACK:")) {

    String payload = cmd.substring(7);

    Serial.print("LOG:IK ACK received - target=");

    Serial.println(payload);

    // Tra ve POS de Python verify

    sendMsg("POS:" + payload);

    return;

  }



  // GETJOINT - tra ve joint angles (estimated tu servo angles)

  // Dung de Python verify IK output

  if (cmd == "GETJOINT") {

    String msg = "JOINT:";

    for (uint8_t i = 0; i < SERVO_COUNT; i++) {

      // Gan gia tri tu currentAngles (servo) - khong qua calibration phuc tap

      uint16_t ang = currentAngles[i];

      msg += String(ang);

      if (i < SERVO_COUNT - 1) msg += ",";

    }

    sendMsg(msg);

    return;

  }



  // CALIBSERVO:id,offset - cap nhat zero_offset cho 1 servo (luu trong RAM)

  // Note: khong persistent qua power cycle, can SETHOME de luu vao EEPROM sau

  if (cmd.startsWith("CALIBSERVO:")) {

    String payload = cmd.substring(11);

    int comma = payload.indexOf(',');

    if (comma > 0) {

      uint8_t id = payload.substring(0, comma).toInt();

      int newOffset = payload.substring(comma + 1).toInt();

      if (id < SERVO_COUNT && newOffset >= 0 && newOffset <= 180) {

        // Cap nhat homeAngles[id] = newOffset (gan voi gia tri hien tai)

        homeAngles[id] = (uint16_t)newOffset;

        Serial.print("LOG:Servo ");

        Serial.print(id);

        Serial.print(" home offset = ");

        Serial.println(newOffset);

        sendMsg("CALIBSERVO_ACK:" + String(id) + "," + String(newOffset));

      } else {

        errorMsg("CALIBSERVO: id hoac offset ngoai khoang");

      }

    } else {

      errorMsg("CALIBSERVO: format khong hop le (can id,offset)");

    }

    return;

  }



  // SYNC_TO_PYTHON:<x>,<y>,<z>,<r>,<p>,<g> - gui pos hien tai len Python

  // Python dung de verify FK (joint -> xyz)

  if (cmd == "SYNC_TO_PYTHON") {

    String msg = "POS_CURRENT:";

    for (uint8_t i = 0; i < SERVO_COUNT; i++) {

      msg += String(currentAngles[i]);

      if (i < SERVO_COUNT - 1) msg += ",";

    }

    sendMsg(msg);

    return;

  }



  errorMsg("Unknown command: " + cmd);

}



// ============== SENSOR HANDLING ==============

void checkSensor() {

  if (scriptRunning || sysState == STATE_DETECTING || sysState == STATE_RUNNING ||

      sysState == STATE_WAITING_PHASE2) {

    return;  // Bo qua khi dang ban

  }



  int sensorValue = digitalRead(SENSOR2_PIN);

  unsigned long now = millis();



  // Debouncing: theo doi sensor LOW bao lau de chong nhieu/bouncing

  if (sensorValue == SENSOR_ACTIVE_LEVEL) {

    if (!sensorLowActive) {

      sensorLowActive = true;

      sensorLowSinceMs = now;

    }

  } else {

    sensorLowActive = false;

    sensorBlockHandled = false;

  }



  // Chi trigger mot lan khi sensor LOW on dinh >= SENSOR_DEBOUNCE_MS (mac dinh 80ms).

  // Khong dung lastSensorState == HIGH o day: canh co the da xay ra truoc khi het debounce.

  if (sensorValue == SENSOR_ACTIVE_LEVEL && conveyorRunning && !sensorBlockHandled &&

      sensorLowActive && (now - sensorLowSinceMs) >= SENSOR_DEBOUNCE_MS) {

    sensorBlockHandled = true;

    Serial.println("LOG:Obstacle detected (debounced)");

    sendMsg("SENSOR:BLOCK");

    sendMsg("STATE:SENSOR_BLOCK");

    setConveyor(false);  // Dung belt NGAY

    conveyorBlockedBySensor = true;  // Giu dung den khi RUN hoan tat

    noDetectPending = false;

    detectionTimeoutReported = false;

    sensorTriggerTime = now;     // Danh dau thoi diem sensor trigger

    sysState = STATE_DETECTING;

    detectSentTime = millis();

    // Gui yeu cau detection ngay (Python se tra ve RESULT + RUN)

    sendMsg("DETECT");

    sendMsg("STATE:DETECTING");

  }

  // Vat can duoc lay di

  else if (sensorValue != SENSOR_ACTIVE_LEVEL && lastSensorState == SENSOR_ACTIVE_LEVEL) {

    sendMsg("SENSOR:CLEAR");

  }



  lastSensorState = sensorValue;

}



// ============== SETUP ==============

void setup() {

  Serial.begin(115200);

  // FIX TREO SERVER: tang RX buffer 256 -> 1024 bytes de chua du RUN dai

  // (RUN 18 steps ~ 280 bytes, vuot buffer mac dinh -> rot byte -> parse sai)

  Serial.setRxBufferSize(1024);

  delay(300);



  Serial.println("\n=================================");

  Serial.println(" ESP32-S3 Robot Arm 6 DOF");

  Serial.println(" BTS7960 Conveyor + UART");

  Serial.println("=================================");



  // I2C + PCA9685

  Wire.begin(SDA_PIN, SCL_PIN);

  // Bus I2C: 400 kHz. Day noi moi (GPIO10/11) doc register dung o ca 400 kHz
  // (mode1/mode2 chuan cua PCA9685). Neu day bi keo dai, ha xuong 100000.
  Wire.setClock(400000);



  // Kiem tra ACK that cua PCA9685 (driver Adafruit tra ve true du bus khong
  // co phan hoi, nen phai tu kiem tra bang Wire truoc khi tin dung).

  Wire.beginTransmission(PCA_ADDR);

  Wire.write(0x00);

  uint8_t pcaErr = Wire.endTransmission();

  if (!pwm.begin()) {

    logMsg("PCA9685 ERROR: driver init fail");

  } else {

    pwm.setOscillatorFrequency(27000000);

    pwm.setPWMFreq(SERVO_FREQ);

    delay(100);

  }

  if (pcaErr == 0) {

    logMsg("PCA9685 OK @ addr 0x40");

  } else {

    logMsg("PCA9685 ERROR: khong ACK 0x40 (err=" + String(pcaErr) +

           ") - kiem tra nguon module / GND chung / day SDA-SCL");

  }



  // --- BTS7960 + Encoder belt (thay cho relay) ---

  setupBeltPWM();

  setupBeltEncoder();

  logMsg("BTS7960 PWM OK (RPWM=" + String(BTS_RPWM_PIN) +

         ", LPWM=" + String(BTS_LPWM_PIN) +

         ", freq=" + String(BTS_PWM_FREQ_HZ) + "Hz)");

  logMsg("JGB37-545 encoder OK (A=" + String(ENC_A_PIN) +

         ", B=" + String(ENC_B_PIN) +

         ", PPR=" + String(ENC_PPR_SHAFT) + ")");



  // Dong bo vi tri - bat dau tu homeAngles de moveToHome() di thang toi home

  // (khong bi di vong qua 80 truoc)

  for (uint8_t i = 0; i < SERVO_COUNT; i++) {

    actualAngles[i] = homeAngles[i];

    currentAngles[i] = homeAngles[i];

    lastCompletedAngles[i] = homeAngles[i];

  }



  // Apply initial PWM on every channel even when the logical angles already
  // equal HOME. Without this, moveToHome() exits on hasMotion=false and no
  // PWM is written after boot; the servos may lose holding torque.
  for (uint8_t i = 0; i < SERVO_COUNT; i++) {
    writeServoAngle(i, homeAngles[i]);
  }
  logMsg("Servo PWM initialized at HOME");



  // Sensor pin

  pinMode(SENSOR2_PIN, INPUT);



  // --- Bat belt luau chay tu dau (workflow yeu cau) ---

  // Start belt FWD, PID se dieu chinh duty de dat targetRPM

  belt.lastRPMMs = millis();

  belt.lastPIDMs  = millis();

  belt.lastRampMs = millis();

  belt.state = BELT_RUN_FWD;

  belt.usePID = true;

  belt.targetRPM = 60.0f;       // mac dinh 60 RPM (60% speed)

  belt.targetDuty = (uint8_t)(BTS_PWM_FWD_FULL * belt.targetRPM / 100.0f);

  conveyorRunning = true;

  logMsg("Belt FWD started (target RPM=" + String(belt.targetRPM, 1) + "), sensor monitoring");



  sendMsg("READY");

  sendMsg("STATE:IDLE");

}



// ============== LOOP ==============

unsigned long _lastLoopMs = 0;

String _serialBuf = "";   // buffer doc thu cong de tranh block khi RUN bi cat giua chung



void loop() {

  // Doc UART command (non-blocking, co timeout)

  // FIX TREO SERVER: doc thu cong tung byte, timeout 50ms de tranh block

  // vinh vien khi cu tu bi chia cat (readStringUntil co the treo neu

  // khong gap '\n' do ESP32 buffer tran).

  while (Serial.available() && (millis() - _lastLoopMs) < 50) {

    char c = Serial.read();

    if (c == '\n') {

      String cmd = _serialBuf;

      _serialBuf = "";

      cmd.trim();

      if (cmd.length() > 0) {

        handleSerialCommand(cmd);

      }

    } else if (c != '\r') {

      _serialBuf += c;

      // Bao ve buffer noi bo khoi lenh qua dai (RUN 18 steps ~ 280 bytes)

      if (_serialBuf.length() > 600) {

        // Lenh bi hong/rot byte -> reset cat va tiep tuc

        errorMsg("Cmd too long, dropping buffer");

        _serialBuf = "";

      }

    }

  }

  _lastLoopMs = millis();



  // Chay sequence (moi lan loop mot step de khong chiem CPU)

  if (sysState == STATE_RUNNING && scriptRunning) {

    executeNextStep();

  }



  // --- Cap nhat belt moi vong lap ---

  // (PID 10Hz, RPM measurement 5Hz, ramp 50Hz - updateBelt() check noi bo)

  updateBelt();



  // Timeout + hold period expiry khi Python khong phan hoi

  if (sysState == STATE_DETECTING) {

    unsigned long heldMs = millis() - sensorTriggerTime;

    if (heldMs >= DETECT_TIMEOUT_MS && !detectionTimeoutReported) {

      // Fail closed: an object still waiting to be picked must not leave the

      // pick zone when vision, calibration or IK has failed.

      errorMsg("Detection timeout - belt remains stopped");

      sendMsg("STATE:ERROR_WAITING");

      detectionTimeoutReported = true;

    } else if (noDetectPending && heldMs >= RELAY_HOLD_MIN_MS) {

      logMsg("Queued NO_DETECT accepted - resuming conveyor");

      sysState = STATE_IDLE;

      conveyorBlockedBySensor = false;

      noDetectPending = false;

      setConveyor(true);

    }

  }



  // Kiem tra sensor

  checkSensor();



  delay(10);

}
