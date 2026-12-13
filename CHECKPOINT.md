# Mawson MX921 LoRa Repeater Bridge — Session Checkpoint

**Checkpoint Date:** 13 December 2026  
**Status:** Bench Testing + `+22 dBm` Production Power + Live `900Tools` (`CONNECT` & `DIAGNOSTIC`) 100% Verified Over LoRa. Field Commissioning App & Midday Deep-Sleep Spec Locked In (Ready to Build Next).

---

## 1. Executive Summary & Accomplishments

1. **Hardware Loopback & Electrical Verification Proved:**
   - Designed and assembled the level-shifting interface using a **MAX232/MAX3232** IC between the Heltec Wireless Stick Lite V3 (3.3V TTL) and the Spectra MX921 repeater's front RJ45 `MIC` port (true RS-232 $\pm 8\text{V}$ to $\pm 12\text{V}$).
   - Bench measured voltage charge pump rails: $V_{CC} = +3.3\text{V}$, $V+ = +9.41\text{V}$, $V- = -8.62\text{V}$, $T1OUT = -8.42\text{V}$ (RS-232 mark state).
   - Conducted physical hardware loopback (bridging Pins 7 & 8 on the RJ45 socket): verified 0 CRC errors, zero packet corruption, and clean round-trip echo over LoRa at 57,600 baud.
2. **Live Spectra Engineering MX921 Interrogation Proved:**
   - Connected directly to the MX921 front RJ45 `MIC` port at Mawson Station.
   - Successfully queried the repeater over the 916.8 MHz LoRa link:
     - **Model Number:** `MX921D3D3H`
     - **Serial Number:** `91D300004`
     - **Firmware Version:** `0.2.22`
     - **Channel 1 Data:** Tx `0.00000 MHz`, Rx `0.00000 MHz`, Tx Power `50.0 W`, Bandwidth `WIDE`, Subtone `CTCSS`.
     - **Submenus Traversed:** Configuration Menu, Channel Edit Menu, Option T45 System Interface Menu.
3. **Responsive Web GUI & REST API Deployed to Gateway (`10.130.1.1`):**
   - Built and deployed a mobile-friendly dashboard on the Duinotech XC-4394 (`/www/`).
   - Integrated real-time visual progress bar (`TX ➔ LoRa ➔ MX921 ➔ RX`), smart atomic query burst routing (bypassing the 30-second menu timeout), and a live serial terminal.
4. **RF Link Health:**
   - 916.8 MHz, SF9, 125 kHz BW, CR 4/5, RSSI `-61 dBm`, SNR `+10 dB` to `+14 dB`, 0 CRC errors.

---

## 2. Hardware Wiring Reference (Bench Verified)

```text
========================================================================================
MX921 Front RJ45 MIC Socket        Signal Function     MAX232 / Level Shifter
========================================================================================
RJ45 Pin 5 (GND)          <----->  Signal Ground  <---> MAX232 Pin 15 (GND)
RJ45 Pin 7 (Radio TXD)    ------>  RS-232 TX Data --->  MAX232 Pin 13 (R1IN)
RJ45 Pin 8 (Radio RXD)    <------  RS-232 RX Data <---  MAX232 Pin 14 (T1OUT)

RJ45 Pin 1 (Mic Audio)     ------> ISOLATED / DISCONNECTED
RJ45 Pin 2 (PTT Line)      ------> ISOLATED / DISCONNECTED
RJ45 Pin 3 (+8V/+12V Bias) ------> ISOLATED / DISCONNECTED
RJ45 Pin 4 (Aux Logic/NC)  ------> ISOLATED / DISCONNECTED
RJ45 Pin 6 (Hook/Monitor)  ------> ISOLATED / DISCONNECTED
========================================================================================

MAX232 to Heltec Wireless Stick Lite V3 (ESP32-S3):
• MAX232 Pin 11 (T1IN)  <---> Heltec GPIO 48 (TX1, 3.3V TTL)
• MAX232 Pin 12 (R1OUT) <---> 10k Resistor <---> Heltec GPIO 47 (RX1, 3.3V TTL)
• MAX232 Pin 15 (GND)   <---> Heltec GND
• MAX232 Pin 16 (VCC)   <---> Heltec 3.3V / Switched Vext (GPIO 36)
```

---

## 3. Why We Run FreeRTOS

The firmware running on the Heltec WSL V3 (`node_mx921/`) relies on **FreeRTOS on the ESP32-S3FN8**:

1. **Decoupling Asynchronous UART from Half-Duplex LoRa Airtime:**
   * Transmitting a 180-byte packet at `SF9` takes **~200–300 ms** of radio airtime, during which the SPI bus and SX1262 driver are locked.
   * At 57,600 baud, incoming serial data arrives at 5.76 kB/s. The hardware UART FIFO (128 bytes) would overflow in ~22 ms if the system were single-threaded.
   * FreeRTOS isolates `RadioTask` on **Core 0** and `UartBridgeTask` on **Core 1**. Core 1 continuously empties the hardware UART into FreeRTOS queues while Core 0 handles RF transmission.
2. **Deterministic Packet Framing:**
   * `UartBridgeTask` enforces a **15 ms inter-byte silence detector** to group incoming serial streams into coherent atomic packets.
3. **Power Management & RTC Wake:**
   * `PowerManagerTask` monitors a 10-minute inactivity countdown, toggles switched $V_{ext}$ (`GPIO 36`) to cut power to the MAX232 during deep sleep, and synchronizes UTC time from gateway ACKs.

---

## 4. Key Engineering Findings: `RMENU` vs. `900Tools`

### The Challenges with `RMENU` (Terminal Menu)
* **Strict Carriage Return Terminator (`\r` vs `\r\n`):**
  The MX921 strictly requires `\r` (ASCII 0x0D). Sending CRLF (`\r\n`) causes the trailing `\n` to be evaluated as a second empty command, immediately terminating menus with `ERROR: Invalid command -> `.
* **30-Second Inactivity Watchdog:**
  The MX921 firmware automatically closes `rmenu` after 30 seconds of inactivity to protect against unattended terminal lockouts. Once closed, typing menu choices returns `ERROR: Invalid command -> E`.
* **Latency & Half-Duplex Collisions:**
  Over LoRa, interactive human typing feels sluggish (~500 ms round trip). Sending background keep-alive pings over half-duplex LoRa is dangerous because pings collide with manual keystrokes.

### Why `900Tools` is Superior
* **Stateless Machine Protocol:** Uses direct, atomic command-response frames (memory block dumps and parameter writes).
* **Zero Timeout Risk:** Never enters `rmenu`; therefore, the 30-second watchdog never activates.
* **Full Access:** Programs all 16 channels, alignment, squelch thresholds, and CTCSS matrices.

---

## 5. Virtual COM Port & Linux Considerations

* **Architecture:** `900Tools` is a Windows 32-bit application expecting a hardware COM port (`COM1`–`COMx`).
* **Linux Mint Setup (Wine + `socat`):**
  1. `socat pty,link=/tmp/ttyMX921,raw,echo=0 tcp:10.130.1.1:9001 &`
  2. `ln -s /tmp/ttyMX921 ~/.wine/dosdevices/com1`
  3. Run `900Tools` under Wine, selecting `COM1`.
* **Linux Challenges:**
  * **Timing/Latency:** Wine serial emulation needs relaxed timeout thresholds. Set `900Tools` communications timeout to **1500–2000 ms** to accommodate the ~500 ms LoRa wireless round-trip.
  * **PTY Persistence:** If `socat` terminates, the PTY symlink must be refreshed before restarting Wine.
  * **Windows Alternative:** Running `900Tools` on Windows with **HW VSP3** or **com0com** creates a native driver-level virtual COM port that transparently bridges to `10.130.1.1:9001`.

---

## 6. Deployment Roadmap (Field Implementation)

With bench testing 100% complete, the remaining steps are:

1. **Full `900Tools` Archive Backup:**
   - Execute a full "Read All Channels" and save the `.mx9` codeplug file across the LoRa bridge.
2. **Environmental Ruggedization:**
   - Enclose Heltec WSL V3 and MAX232 PCB in an IP67 sealed weatherproof enclosure with desiccant packs.
   - Install snap-on ferrite chokes on the RJ45 serial patch cable to eliminate VHF transmitter RF pickup.
3. **Mount Henderson Site Installation (~13 km SSE):**
   - Connect to the hut's 12V/24V battery bank using an isolated DC-DC step-down converter (12V $\rightarrow$ 5V).
   - Mount and align a high-gain 915 MHz directional Yagi or collinear antenna toward Mawson Station.
4. **Cold-Boot & Power-Cycle Fail-Safe Test:**
   - Simulate complete battery cut/restore to verify both ends auto-boot and re-establish the LoRa bridge without human intervention.

---

## 7. Save Point — Completed Dec 12–13, 2026 & Next Build Plan

### Completed Since Initial Bench Checkpoint
1. **RF Link & `+22 dBm` Production Power Verified:**
   - Passed a **4-metallic-wall torture test** at `+2 dBm` (`1.6 mW`) bench power with **0% packet loss** (`-120/-121 dBm` raw RSSI, `~-128 dBm` true signal, `-6.5` to `-9.3 dB` SNR — roughly 25–40 dB harsher than the 13 km Mt Henderson clear-air hop).
   - Upgraded and flashed [node_mx921/src/main.cpp](file:///home/ross/projects/MawsonLoRa/node_mx921/src/main.cpp) to **`LORA_TX_POWER_MAX_DBM` (`+22 dBm` / `158 mW`)**.
   - Updated [README.md](file:///home/ross/projects/MawsonLoRa/README.md) with full protocol mechanics, link budget, ESP32 serial wiring adaptations (`RS-232`, `3.3V/5V TTL`, `RS-485/Modbus`, direct sensors), and remote monitoring use cases.
2. **Spectra `900TOOLS v2.0.4.0` Installed & Verified Over LoRa on Linux Mint:**
   - Extracted from USB (`DATATAKER/900TOOLS Setup.msi`) into `/home/ross/900tools/Spectra_900TOOLS/` running on a self-contained **Wine 10.0 WoW64 + `wine-mono-9.4.0`** runtime (no `sudo`/multiarch bloat).
   - Built [libpty_modem_shim.so](file:///home/ross/900tools/libpty_modem_shim.so) (emulates `TIOCMGET`/`CTS`/`DSR`/`DCD` on `socat` PTYs and throttles Wine 10's `async_wait_proc` from `300% CPU` to `<1% CPU`) and [900TOOLS_Runner.exe](file:///home/ross/900tools/Spectra_900TOOLS/900TOOLS_Runner.exe) (enforces `KeepSerialPortOpen = true` to avoid Wine 10's `SerialPort.Close()` hang while keeping `900TOOLS.exe` untouched).
   - Added Desktop launcher [Spectra_900Tools.desktop](file:///home/ross/Desktop/Spectra_900Tools.desktop) → [launch_900tools.sh](file:///home/ross/900tools/launch_900tools.sh) (drains gateway welcome banner, sends `ESC` pre-clear, maps `COM1` → `10.130.1.1:9001`).
   - Added **ESP32 one-shot `DIAG1` guard** (`node_mx921/src/main.cpp`, prevents `10 Hz` MX921 diagnostic flooding) and **Gateway `<10 ms` 2-line `DG` diagnostic cache** (`gateway_openwrt/mx921_daemon.py`, 190 bytes / 35 fields satisfying stock `900Tools`'s `>=97B` and `>18` comma checks on *any* unmodified Windows or Linux laptop).
   - Verified full `900Tools` `CONNECT` (Model `MX921D3D3H`, PA `050W`, DTMF `123`, T45 `S01SIB`, all channels) and live `DIAGNOSTIC` over LoRa (`13.0 V` PSU, `21.2 °C` PA, `161.600 / 157.000 MHz`).

### Next Build Plan (Locked In — Ready to Implement on Resume)
When resuming from this save point, implement the **3-part Field Commissioning & Midday Deep-Sleep System**:

1. **Pixel 7 Native Android Commissioning App (`.apk`, built with local Android SDK):**
   - Connects to ESP32 over **local Wi-Fi** (zero GPS/storage/web-UI bloat on the ESP32; **no OLED** used on ESP32). Uses Pixel 7's native dual-band (`L1+L5`) GPS offline in Airplane Mode + Wi-Fi.
   - **5-Stage Guided Commissioning Flow:**
     1. **Traverse RF + GPS Survey:** Continuous bidirectional ping monitoring while driving Mawson → Mt Henderson, `[OMNI]` vs `[YAGI]` antenna tagging, live GPS distance & true bearing back to Mawson (`-67.6027°, 62.8738°`), and phone-stored `.csv` + `.kml` map export.
     2. **Guided 4-Step Yagi Bracket Tuner:** `Measure Center` → `Measure Left (~20°)` → `Measure Right (~20°)` (averaging 5 pings per stop) → plain-English aim hint (*"Nudge slightly right/left..."*) → `Verify Lock` after tightening mast U-bolts.
     3. **Repeater Round-Trip Check:** Confirms Mawson → Hendo → MX921 `INFO?` → Mawson reply.
     4. **10-Min Deep-Sleep & Auto-Wake Rehearsal:** Drops ESP32 into true deep sleep (`~1 mA`, Wi-Fi OFF, `Vext` OFF) for 10 min → auto-wakes via RTC → repeats Mawson ↔ MX921 `INFO?` verification → confirms pass on Pixel 7 before locking Wi-Fi permanently OFF.
     5. **Production Mode Handoff:** Confirms next wake time in **Mawson Local Time (`12:00 PM` / `UTC+5`)**.
2. **Mawson Base Gateway (`gateway_openwrt/`) Updates:**
   - **Latching "Field Commissioning Beacons: ON / OFF"** toggle (`1 Hz` continuous pings until manually turned OFF, embedding Mawson's last RX RSSI/SNR).
   - **Pre-Armable "Stay On at Hendo"** switch (can be armed anytime before midday; automatically locks Hendo awake on its very first wake packet even with winter RTC drift; logs exact Mawson wall-clock wake time & daily drift; flicking OFF puts Hendo straight back to deep sleep until `12:00 PM` next day).
   - Display **Mawson Local Time (`UTC+5`)** natively across dashboard.
3. **ESP32 Node (`node_mx921/`) Updates:**
   - Change default daily wake schedule from `00:00 UTC` → **`07:00 UTC` (`12:00 PM` Midday Mawson Time)**, `10-min` wake window.
   - Lightweight on-demand Commissioning Wi-Fi AP (small live RF status JSON/UDP stream only — permanently disabled in production mode; no OLED driver).
   - Immediate deep-sleep return on `Stay On = OFF` (after `ACK`) + 10-min rehearsal RTC wake timer.

### Physical Deployment Notes (Locked In)
- **Antennas:** `3 dBi` omni **Vertical** (`|`) at Mawson; Yagi boom horizontal pointing at Mawson with cross-elements **Vertical** (`| | | |`), clamped behind the rear reflector on the mast.
- **Power Budget (`12:00 PM` 10-min daily wake):** `~58 mAh/day` (`~21.2 Ah/year`) on a `12 V` hut battery bank using a low-quiescent (`<2 mA` idle) `12V/24V → 5V` DC-DC buck converter + snap-on ferrite chokes on RJ45 & 5V leads.
