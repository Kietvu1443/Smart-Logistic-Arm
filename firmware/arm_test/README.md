# arm_test - bench test servo / bang tai / feeder / cam bien

Script MicroPython doc lap (`arm_test.py`), test **tung kenh** PCA9685. Khong sua gi trong `WritingEX`. Chua chay tren board (chi kiem tra cu phap + dry-run may tinh).

## An toan
- Do tay/gia dat canh tay, don vung lam viec, E-STOP trong tam tay.
- Bat nguon 5V servo, **chung GND** voi ESP32.
- E-STOP la phan cung (cat OE cua PCA9685, khong co GPIO doc). Servo khong dong -> kiem tra E-STOP truoc.
- Lan dau dong 1 kenh, servo chua biet vi tri -> buoc ve 90 do se **giat**.
- Bien do test chi +/-10 do quanh 90 (clamp 5..175).

## Clean boot (de boot.py/main.py khong chay)
`boot.py` bat WDT 30s va `main.py`/`plc.py` chay PLC + WiFi thread ghi PCA9685 -> danh nhau voi script test va board se reset sau 30s. WDT khong tat duoc, nen doi ten file tren board (co the hoan tac).

1. Tim cong: `python -m mpremote devs` (agent_test dung COM11, FLASH_GUIDE ghi COM3 - xac nhan bang lenh nay).
2. Doi ten:
   ```
   python -m mpremote connect COM11 fs mv :main.py :main.py.bak
   python -m mpremote connect COM11 fs mv :boot.py :boot.py.bak
   python -m mpremote connect COM11 reset
   ```
   Neu mpremote cu khong co `fs mv`: `fs cp :main.py :main.py.bak` roi `fs rm :main.py` (tuong tu boot.py).
3. Chay khong can copy:
   ```
   python -m mpremote connect COM11 run C:\Work\Kilo-Arm\firmware\arm_test\arm_test.py
   ```
   Hoac copy: `python -m mpremote connect COM11 fs cp C:\Work\Kilo-Arm\firmware\arm_test\arm_test.py :arm_test.py` roi trong REPL `import arm_test`. Thonny cung duoc (chay file nay).
4. **Khoi phuc** khi xong:
   ```
   python -m mpremote connect COM11 fs mv :main.py.bak :main.py
   python -m mpremote connect COM11 fs mv :boot.py.bak :boot.py
   python -m mpremote connect COM11 fs rm :arm_test.py
   python -m mpremote connect COM11 reset
   ```

## Lenh
| Lenh | Tac dung |
|---|---|
| `t N` | Test kenh N (0-6): 90 -> 100 -> 80 -> 90, 1 do/30 ms. Chi kenh do chuyen dong, cac kenh khac nha. Hoi xac nhan y/N. CH6 khong co trong config.py, dung cung khoang 80-100. |
| `a` | In goc lenh cuoi moi kenh (None = nha/chua biet) |
| `r` | Nha tat ca kenh (tat PWM) |
| `c [s]` | Relay bang tai (GPIO17) bat s giay (mac dinh 2) roi tu tat |
| `f [s]` | Feeder (GPIO6), tuong tu |
| `p` / `p f` | Xung 0.5s relay / feeder de xem LED relay, xac nhan cuc tinh |
| `s` / `s w` | Doc cam bien E18 (GPIO5, active-low) / theo doi 10s |
| `b` | 10s in thay doi nut GPIO16 (vang), GPIO7 (do), GPIO15 (xanh), pull-up, active-low |
| `q` | Tat bang tai/feeder, nha servo, thoat |

Ctrl+C bat cu luc nao -> GPIO17/GPIO6 ve muc TAT, nha tat ca servo.

## Cuc tinh relay
Chua xac nhan trong repo. Dau file co `RELAY_ACTIVE_LOW` / `FEEDER_ACTIVE_LOW` (mac dinh False = muc cao la BAT). Luc khoi dong script dua ca hai chan ve muc TAT theo hang so nay. **Truoc khi noi tai**: chay `p`, xem LED relay; neu LED sang luc dang "TAT" thi dao hang so. Module relay thuong co jumper chon trigger High/Low - kiem tra jumper tren board, no cung dao cuc tinh.

## Luu y (khong khop trong WritingEX)
- COM11 (agent_test) vs COM3 (FLASH_GUIDE).
- FLASH_GUIDE.md ghi I2C SDA=1/SCL=2, 0x70, 400 kHz; config.py ghi 8/9, 0x40, 100 kHz (script theo config.py). boot.py:17 va robot_task.py:31 con fallback 1/2 cu.
- Servo MG996R/SG996 lon xon; giu 50 Hz khi test.
- Dau/offset va ten joint chua kiem chung - bang duoi dung de ghi lai.

## Checklist
| Kenh | Khop du kien (config.py) | Khop thuc te quan sat | Chieu dung? | Ghi chu |
|---|---|---|---|---|
| CH0 | Base | | | |
| CH1 | Vai (shoulder) | | | |
| CH2 | Khuyu (elbow) | | | |
| CH3 | Co tay (wrist) | | | |
| CH4 | Xoay tay (wrist rotate) | | | |
| CH5 | Kep (gripper) | | | |
| CH6 | (khong co trong config) | | | |
| Bang tai GPIO17 | Relay | | | cuc tinh: |
| Feeder GPIO6 | Relay/driver | | | cuc tinh: |
| E18 GPIO5 | Cam bien, active-low | | | |
| Nut GPIO16/7/15 | vang / do / xanh | | | nut do thu 2? |
