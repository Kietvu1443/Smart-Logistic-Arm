# arm_i2c_test - Phase 1: kiem tra I2C / PCA9685 (CHI DOC)

Firmware PlatformIO (Arduino) cho ESP32-S3 (CH343, COM12). Quet I2C tren SDA=GPIO10 / SCL=GPIO11 @100 kHz, doc MODE1, MODE2, PRE_SCALE va thanh ghi LED cua cac kenh servo du kien [0, 1, 8, 3, 4, 5]. **Khong ghi thanh ghi nao**: khong PWM, khong doi MODE, khong ve home. GPIO15/16 (HX711) khong bi dung toi. Bao cao lap lai moi 5 s qua UART 115200.

Khac voi `firmware/arm_test/arm_test.py` (MicroPython cu, COM11, SDA8/SCL9, 0x70, co ghi PWM): file do giu nguyen, khong lien quan.

## An toan
- Nguon servo va bang tai phai **rut ra** suot Phase 1.
- Khong gia dinh PCA9685 dang ngu: doc dong `Oscillator` va FULL_OFF cua tung kenh trong log.
- Rut USB truoc khi sua / cam lai day.
- Dong Scale Monitor GUI (va moi chuong trinh dang mo COM12) truoc khi nap hoac doc serial.
- 0x70 tra loi co the chi la dia chi ALLCALL cua PCA9685, khong phai thiet bi rieng.

## Lenh
```
pio run -d firmware/arm_i2c_test                 # build
pio run -d firmware/arm_i2c_test -t upload       # nap COM12 (ghi de firmware HX711 tren board)
pio device monitor -d firmware/arm_i2c_test      # doc log
```
`pio` = `%USERPROFILE%\.platformio\penv\Scripts\pio.exe`.

Nap lai HX711 sau khi xong: `pio run -d firmware/hx711_test -e esp32-s3-devkitc-1 -t upload`.

## Ket qua mong doi
```
I2C scan: 0x40 0x70  (2 device(s))
MODE1=0x11 ... SLEEP=1 ...   (mac dinh khi moi cap nguon)
MODE2=0x04 ...
RESULT: PCA9685 OK (register reads succeeded)
```
`RESULT: FAIL (...)` -> kiem tra day, dien tro keo len, VCC PCA9685, chung GND.
