# Mawson MX921 Transparent RS-232-over-LoRa Wireless Bridge

[![Platform](https://img.shields.io/badge/Platform-ESP32--S3%20%7C%20OpenWrt-blue.svg)](https://github.com/rossdem699/MawsonLoRa)
[![RF](https://img.shields.io/badge/LoRa-916.8%20MHz%20SF9%2FSF11-emerald.svg)](https://github.com/rossdem699/MawsonLoRa)
[![Serial](https://img.shields.io/badge/Serial-57600%20baud%208--N--1-purple.svg)](https://github.com/rossdem699/MawsonLoRa)
[![Status](https://img.shields.io/badge/Bench%20Testing-100%25%20Verified-brightgreen.svg)](https://github.com/rossdem699/MawsonLoRa)

A robust, bidirectional 915 MHz transparent RS-232-over-LoRa wireless serial bridge connecting a **Spectra Engineering MX921 base station/repeater** (front RJ45 `MIC` port at Mount Henderson, ~13 km SSE line-of-sight from Mawson Station, Antarctica) to an **OpenWrt Duinotech XC-4394 LoRa gateway** over Mawson Station Ethernet and Wi-Fi.

---

## 1. System Architecture & Complete Signal Path

```mermaid
flowchart TD
    subgraph Mawson ["Mawson Station (Base / Operations)"]
        direction TB
        Client["Operator Laptop (Linux Mint / Windows)<br/>• Web Browser (http://10.130.1.1/)<br/>• Spectra 900Tools (Virtual COM /dev/ttyV0 or COM3)<br/>• PuTTY Terminal"]
        Ethernet["Mawson Station LAN / Wi-Fi (10.130.1.x)"]
        
        subgraph Gateway ["Duinotech XC-4394 OpenWrt Gateway (10.130.1.1)"]
            AR9331["Atheros AR9331 (OpenWrt Linux)<br/>• uhttpd Web Server (Web GUI & REST API)<br/>• mx921_daemon.py (TCP Port 9001 Server)<br/>• Hayes +++ AT Command Interceptor"]
            AVR["ATmega328P + SX1276 Bridge MCU<br/>• LoRa Driver (115200 baud /dev/ttyATH0)<br/>• Packet Framer (CRC16)"]
            AR9331 <-->|Internal UART 115200 baud| AVR
        end
        Client <-->|Ethernet / Wi-Fi| AR9331
    end

    subgraph RFHop ["Antarctic 915 MHz Wireless Hop (~13 km SSE Line-of-Sight)"]
        LoRaLink["916.8 MHz LoRa Link (22 dBm / 158 mW Node TX)<br/>• SF9 Normal (125 kHz BW, CR 4/5, ~120 ms airtime)<br/>• SF11 Storm Mode (Blizzard link margin, 60s fallback)<br/>• 13 km Expected RSSI: ~-85 dBm | Bench Room: -61 dBm, SNR +10.3 dB"]
    end

    subgraph MtHenderson ["Mount Henderson Field Site (~13 km SSE)"]
        direction TB
        Heltec["Heltec Wireless Stick Lite V3 (ESP32-S3FN8 + SX1262)<br/>• FreeRTOS Dual-Core Architecture<br/>• Core 0: RadioTask (SX1262 SPI, CRC16, SF Manager)<br/>• Core 1: UartBridgeTask (57600 baud, 15ms Gap Coalescing)<br/>• Core 1: PowerManagerTask (Sleep, Watchdog, Switched Vext)"]
        
        MAX232["MAX232 / MAX3232 Level Shifter<br/>• Converts 3.3V TTL <---> ±8V to ±12V RS-232<br/>• Charge pump: V+ = +9.4V, V- = -8.6V"]
        
        Repeater["Spectra Engineering MX921 Base Station / Repeater<br/>• Front RJ45 MIC Socket (57,600 baud, 8-N-1)<br/>• Model: MX921D3D3H | Serial: 91D300004 | v0.2.22"]
        
        Heltec <-->|UART1: GPIO 48 TX / GPIO 47 RX| MAX232
        MAX232 <-->|Strict 3-Wire RS-232 Cable| Repeater
    end

    AVR <== "916.8 MHz LoRa" ==> LoRaLink
    LoRaLink <== "916.8 MHz LoRa" ==> Heltec
```

---

## 2. Hardware Wiring & Pinout Reference (Bench Verified)

### Front RJ45 MIC Socket Interface (Spectra MX921)
The MX921 front panel `MIC` socket provides a true RS-232 serial interface at **57,600 baud, 8 data bits, no parity, 1 stop bit (8-N-1)**.

> [!CAUTION]
> **Isolation Required:** Pins 1, 2, 3, 4, and 6 **must be left completely disconnected and isolated**. Connecting them risks shorting the repeater's +8V/+12V microphone bias line or accidentally pulling the PTT (Push-To-Talk) line to ground, which would key the transmitter continuously.

```text
========================================================================================
MX921 Front RJ45 Socket           Signal Type         MAX232 Level Shifter
========================================================================================
RJ45 Pin 5 (GND)          <-----> Signal Ground <---> MAX232 Pin 15 (GND)
RJ45 Pin 7 (Radio TXD)    ------> RS-232 Data   ---> MAX232 Pin 13 (R1IN)
RJ45 Pin 8 (Radio RXD)    <------ RS-232 Data   <--- MAX232 Pin 14 (T1OUT)

RJ45 Pin 1 (Mic In / Audio)     --> NOT CONNECTED (ISOLATED)
RJ45 Pin 2 (PTT Line)           --> NOT CONNECTED (ISOLATED)
RJ45 Pin 3 (+8V / +12V DC Bias) --> NOT CONNECTED (ISOLATED)
RJ45 Pin 4 (Aux Logic / NC)     --> NOT CONNECTED (ISOLATED)
RJ45 Pin 6 (Hook / Monitor)     --> NOT CONNECTED (ISOLATED)
========================================================================================
```

### MAX232 to Heltec Wireless Stick Lite V3 (ESP32-S3)
```text
MAX232 Pin 11 (T1IN)    <---> Heltec GPIO 48 (TX1, 3.3V TTL)
MAX232 Pin 12 (R1OUT)   <---> 10k Resistor <---> Heltec GPIO 47 (RX1, 3.3V TTL)
MAX232 Pin 15 (GND)     <---> Heltec GND
MAX232 Pin 16 (VCC)     <---> Heltec 3.3V or Switched Vext (GPIO 36)
```

**Measured Voltage Rails (Verified on Bench):**
* $V_{CC}$: `+3.30 V`
* $V+$ (Pin 2): `+9.41 V`
* $V-$ (Pin 6): `-8.62 V`
* $T1OUT$ (Pin 14 idle mark state): `-8.42 V` (true RS-232 compliant)

---

## 3. Why We Run FreeRTOS (Dual-Core Firmware Architecture)

The remote Heltec node runs **FreeRTOS on the ESP32-S3FN8** for deterministic real-time scheduling. This architecture is vital for RS-232-over-LoRa bridging:

```mermaid
flowchart LR
    subgraph Core0 ["Core 0: Dedicated RF Task"]
        RadioTask["RadioTask<br/>• SX1262 SPI Driver (RadioLib)<br/>• Hardware DIO1 RX Interrupts<br/>• CCITT CRC-16 & Auth Verification<br/>• SF9 / SF11 Dynamic Switching<br/>• 60s Dead-Man Watchdog Fallback"]
    end

    subgraph IPC ["FreeRTOS Inter-Task Queues"]
        TxQueue["UART-to-LoRa Queue (tx_queue)"]
        RxQueue["LoRa-to-UART Queue (rx_queue)"]
    end

    subgraph Core1 ["Core 1: Serial & Power Management"]
        UartTask["UartBridgeTask (Priority 3)<br/>• External UART1 (57,600 baud)<br/>• 15 ms Inter-Byte Gap Detector<br/>• 180-Byte Packet Coalescing<br/>• Hardware FIFO Overflow Protection"]
        PowerTask["PowerManagerTask (Priority 1)<br/>• 10-Min Inactivity Countdown<br/>• Switched Vext (GPIO 36)<br/>• Persistent Maintenance Lock<br/>• RTC Deep Sleep Scheduling"]
    end

    RadioTask --> RxQueue --> UartTask
    UartTask --> TxQueue --> RadioTask
```

### Why FreeRTOS is Essential:
1. **Preventing UART FIFO Overflow During LoRa Airtime:**
   * At `SF9` (125 kHz BW), transmitting a 180-byte packet takes **~200 ms to 300 ms** of continuous RF airtime.
   * During this transmission window, the SX1262 SPI bus is completely occupied.
   * At 57,600 baud, the MX921 can output **5,760 bytes/second**. The ESP32 hardware UART FIFO is only 128 bytes deep and would overflow in ~22 ms if the CPU were blocked in a single-threaded loop.
   * FreeRTOS allows `UartBridgeTask` on Core 1 to continuously drain the UART ring buffer into FreeRTOS queues while Core 0 handles the radio transmission.
2. **Deterministic Inter-Byte Gap Coalescing:**
   * `UartBridgeTask` uses a **15 ms silence detector** to group bursts of serial characters into single atomic LoRa packets, matching the natural packet framing of `900Tools` and VT100 menus.

---

## 4. Why `RMENU` is Challenging vs. Why `900Tools` is Superior

Bench testing thoroughly interrogated the MX921 via terminal and identified distinct operational characteristics:

### The Pitfalls of `RMENU` (Terminal Menu)
1. **Strict Carriage Return Delimiter (`\r` vs `\r\n`):**
   * The MX921 UART expects **strictly Carriage Return (`\r`, ASCII 0x0D)** as its command terminator.
   * Standard terminal programs (PuTTY, minicom) often send CRLF (`\r\n`).
   * When `\r\n` is sent, the radio executes the command on `\r`, and immediately evaluates the trailing `\n` (ASCII 0x0A) as an empty command, which instantly aborts the menu:
     ```text
     ERROR: Invalid command -> 
     ```
2. **The 30-Second Inactivity Watchdog:**
   * The MX921 firmware has a hardcoded ~30-second inactivity watchdog in `rmenu` to prevent technicians from locking base station CPU routines in the field.
   * If no key is received within 30 seconds, it silently drops to the root CLI. Once outside the menu, pressing menu letters like `E` or `C` produces:
     ```text
     ERROR: Invalid command -> E
     ```
3. **Half-Duplex LoRa Collisions with Manual Typing:**
   * LoRa round-trip latency is ~500 ms. If a technician hesitates while reading menu options, the session times out.
   * Attempting to send background "keep-alive" pings over half-duplex LoRa risks packet collisions if the user types at the same moment.
4. **VT100 Escape Sequences:**
   * Pressing `ESC` in PuTTY sends `\x1b`. If followed by Enter, the radio receives `^[` and prints `ERROR: Invalid command -> ^[`.

### Why `900Tools` is the Preferred Engineering Tool
* **Stateless Machine-to-Machine Protocol:** `900Tools` does **not** navigate `rmenu`. Instead, it communicates via direct, atomic machine commands (request/response memory block queries).
* **Immune to Timeouts:** Because it never enters `rmenu`, the 30-second watchdog never triggers.
* **Full Repeater Control:** Reads and writes complete EEPROM blocks, 16-channel tables, CTCSS subtone matrices, IF/discriminator alignment, and alarm thresholds.

---

## 5. Virtual COM Port Architecture & Linux Considerations

`900Tools` is a Windows 32-bit application designed for standard Windows COM ports (`COM1`–`COMx`). To run it over our network bridge:

```mermaid
flowchart LR
    subgraph ClientPC ["Client Workstation (Linux Mint or Windows)"]
        direction TB
        App["Spectra 900Tools"]
        VCOM["Virtual COM Driver<br/>• Linux Mint: socat PTY -> ~/.wine/dosdevices/com1<br/>• Windows: HW VSP3 / com0com -> COM3"]
        App <--> VCOM
    end

    subgraph NetworkHop ["Mawson Local Network (Ethernet or Wi-Fi)"]
        Socket["TCP Port 9001 (10.130.1.1)"]
    end

    subgraph GatewayBox ["Duinotech OpenWrt Gateway"]
        Daemon["mx921_daemon.py"]
    end

    VCOM <-->|TCP Stream| Socket <--> Daemon
```

### Linux Mint Implementation (via Wine & `socat`)
1. Create a bidirectional virtual serial PTY linked to the Duinotech gateway:
   ```bash
   socat pty,link=/tmp/ttyMX921,raw,echo=0 tcp:10.130.1.1:9001 &
   ```
2. Map the virtual PTY into Wine's DOS devices directory:
   ```bash
   ln -s /tmp/ttyMX921 ~/.wine/dosdevices/com1
   ```
3. Launch `900Tools` inside Wine and select `COM1`.

### Challenges When Running on Linux:
* **Wine Serial Latency Handling:** `900Tools` was written for local hardware UARTs with sub-millisecond latency. Over a 916.8 MHz LoRa hop, latency is ~250–500 ms. If `900Tools` exhibits timeout alerts, the Communications Timeout setting in `900Tools` must be increased to **1500 ms – 2000 ms**.
* **PTY Lifetime:** If the network drops or `socat` terminates, the PTY link `/tmp/ttyMX921` breaks and must be cleanly re-established before restarting Wine.
* **Windows Alternative:** On a native Windows laptop, **HW VSP3 (HW Virtual Serial Port)** or **com0com** creates a driver-level virtual `COM3` that handles network reconnects automatically.

---

## 6. Lightweight Web Control Bar & REST API (`http://10.130.1.1/`)

To eliminate the need for PuTTY or complex terminal setups during routine checks, a mobile-friendly Web GUI is served directly from the Duinotech gateway (`/www/`):

* **Smart Atomic Transactions:** Replaces slow manual menu typing. Clicking **"Read Identity"** or **"Read Channel 1"** triggers an atomic 1-second burst (`rmenu\r` $\rightarrow$ `E\r` $\rightarrow$ `1\r`), displays the data, and exits cleanly before the 30-second watchdog can fire.
* **Real-Time Visual Progress Bar:** Displays `TX ➔ LoRa ➔ MX921 ➔ RX` state changes so operators never stare at a blank unresponsive terminal.
* **Mobile-Optimized Touch Grid:** Minimum 48px touch targets, iOS 16px font-protection against auto-zoom, and responsive layout for field tablets and smartphones.
* **One-Click Diagnostic Quick Buttons:** Standalone buttons for `rmenu`, `Enter ⏎`, `ESC (Back)`, `Channel 1`, and `Read Configuration`.

### Duinotech Gateway Web Dashboard Preview
*Served directly from the Duinotech XC-4394 at `http://10.130.1.1/`, the dashboard displays Mount Henderson's live power/sleep state, 916.8 MHz RSSI/SNR, one-click controls (`STAY AWAKE`, `SF9/SF11`, `Wake Hendo Now`, `HENDO WIFI`, and `BEACONS`), interactive Spectra MX921 interrogation & serial console, daily UTC wake schedule, remote node telemetry, Virtual COM quick-connect commands, and a live human-readable LoRa packet stream.*

![Duinotech Gateway Web Dashboard](docs/screenshots/duinotech_dashboard.png)

---

## 7. End-to-End Protocol, Packet Flow & Power Management Mechanics

Understanding how bytes traverse the system from an operator's laptop to a remote field device makes it straightforward to maintain, audit, or repurpose this architecture:

1. **Client & Gateway Ingestion (`gateway_openwrt/mx921_daemon.py`):**
   * The Python daemon on the Duinotech XC-4394's OpenWrt Linux processor (`AR9331`, `64 MB RAM`) listens simultaneously on **TCP Port `9001`** (for `socat` / `HW VSP3` virtual COM ports and `PuTTY`) and a **local IPC interface** used by the web dashboard (`mx921_api.py`).
   * An inline **Hayes `+++` AT Command Interceptor** watches TCP Port `9001` for local bridge management commands (`AT+STATUS?`, `AT+AWAKE=1|0`, `AT+SF=9|11`, `AT+SCHED=HH,DUR`) so operators can control the LoRa link in-band without leaking `AT` strings out of the remote RS-232 port.
2. **Gateway Internal UART (`AR9331` $\leftrightarrow$ `ATmega328P` via `/dev/ttyATH0` @ `115,200 baud`):**
   * Because the ATmega328P connected to the SX1276 LoRa radio has only `2 KB SRAM`, it holds zero JSON/TCP state (`gateway_mcu/src/main.cpp`). It runs a lean deterministic ASCII-hex bridge (`+TX:<hex>`, `+RX:<rssi>,<snr>,<len>,<hex>`, `+SF:<9|11>`) with a `25 ms` RX-to-TX turnaround guard.
3. **Over-the-Air LoRa Framing (`shared/mx921_packet.h`, `916.8 MHz`, `125 kHz` BW, `CR 4/5`, Sync `0x12`):**
   * Every RF packet carries a 7-byte binary header (`Magic 0x4D58 "MX"`, `NodeID`, `PktType: DATA|CTRL|ACK|PING`, `Seq 16-bit`, `PowerFlags`), up to `180 bytes` of payload, and a **CCITT CRC-16 (`0x1021`)** trailer.
   * **Authenticated Control (`PKT_TYPE_CTRL`):** Remote configuration commands (`CMD_SET_SF`, `CMD_SET_LOCK`, `CMD_SET_SCHED`, `CMD_REBOOT_NODE`) embed the gateway's UTC epoch timestamp (auto-calibrating the ESP32's RTC clock) plus a **4-byte keyed authentication tag** derived from `MX921_SHARED_SECRET` to prevent unauthorized or corrupted RF commands from altering remote node state.
   * **Synchronized Spreading Factor Switch + 60 s Dead-Man Fallback:** Switching from `SF9` (`~120 ms` airtime, `<500 ms` RTT) to `SF11` ("Storm Mode", `+5 dB` extra demodulation sensitivity down to `-17.5 dB` SNR) uses a two-phase handshake. If the remote node receives zero valid packets on the new SF within `60 seconds`, it automatically reverts to `SF9` so neither end can ever be stranded out of sync.
4. **Remote Node Power & Sleep State Machine (`node_mx921/src/main.cpp`):**
   * **Scheduled Wake + 10-Minute Activity Hold-Off:** To conserve off-grid hut batteries during the Antarctic winter, the ESP32 enters RTC deep sleep (`~1 mA`), pulling `Vext` (`GPIO 36`) HIGH to completely power down the external `MAX3232` IC. It wakes at a scheduled daily UTC window (or via Hardware Wake-on-LoRa), stays awake for `10 minutes` (`600 s`) after the most recent valid LoRa packet, or stays awake while the NVS-persisted **Maintenance Lock ("Stay Awake")** flag is active.
   * **24-Hour Stay Awake Safety Cap:** If Maintenance Lock (`STAY AWAKE`) is accidentally left ON, `PowerManagerTask` automatically releases it after **24 hours of zero LoRa/serial activity** so Mount Henderson can never be stranded awake all winter.
5. **Hardware Watchdogs & Unattended Lockup Recovery:**
   * **ESP32-S3 30-Second Task Watchdog (`TWDT`):** Configured in `node_mx921/src/main.cpp` (`esp_task_wdt_reconfigure`, `timeout_ms = 30000`, `trigger_panic = true`). `RadioTask` subscribes (`esp_task_wdt_add(NULL)`), feeds the watchdog (`esp_task_wdt_reset()`) on every 20 ms loop tick, and cleanly unsubscribes (`esp_task_wdt_delete(NULL)`) before entering deep sleep. If the ESP32 or SX1262 SPI bus ever hangs for more than 30 seconds, the silicon watchdog forces an automatic hardware reboot to restore unattended operation.
   * **Gateway ATmega328P 8-Second Watchdog (`WDTO_8S`):** Enabled in `gateway_mcu/src/main.cpp` (`avr/wdt.h`) and reset in `loop()` as well as immediately before/after blocking `LoRa.endPacket()` transmissions (sized to cover SF11 long-preamble wake frames of ~5.2 s), automatically rebooting the gateway bridge MCU if the SX1276 SPI bus stalls.

---

## 8. RF Link Budget & 4-Metallic-Wall Stress Test Verification

* **Production TX Power:** The remote Heltec SX1262 transmits at **`+22 dBm` (`158 mW`, `LORA_TX_POWER_MAX_DBM`)** (including RadioLib's SX1262 `fixPaClamping()`), while the base gateway SX1276 transmits at **`+17 dBm` (`50 mW`)**.
* **13 km Mount Henderson Link Budget (`916.8 MHz`):**
  * Clear line-of-sight Free-Space Path Loss (FSPL) over `13.0 km` at `916.8 MHz` is **`114.0 dB`** (`~118 dB` including coax/connector losses).
  * With a directional Yagi (`~9–12 dBi`) at one end and a `3 dBi` omnidirectional antenna at the other (`~13 dB` combined gain), net clear-air link loss is **`~105 dB`**, yielding an expected clear-weather signal of **`-83` to `-88 dBm` RSSI** (`>40 dB` link margin above `SF9`'s `-129 dBm` sensitivity floor, and `>45 dB` margin in `SF11` Storm Mode).
* **4-Metallic-Wall Torture Test:**
  * Prior to bumping the Heltec node from bench power (`+2 dBm` / `1.6 mW`) to `+22 dBm` (`158 mW`), the link was tested at `SF9` through **four insulated metal-clad station walls** (acting as nested Faraday shields with heavy multipath and polarization scrambling).
  * Even at `1.6 mW` (`20 dB` below field power), the gateway achieved **100% packet delivery (0% packet loss)** at **`-120` to `-121 dBm` raw RSSI** (`~-127` to `-129 dBm` true signal power) and **`-6.5` to `-9.3 dB` SNR** (`3.2` to `6.0 dB` above `SF9`'s `-12.5 dB` demodulation floor) — proving reliable operation across `~130+ dB` of net system attenuation (`~25 dB` harsher than the actual 13 km open-air hop).

---

## 9. Adapting the Bridge for Other Serial Devices & Remote Monitoring Use Cases

Although the web dashboard's top panel features one-click workflows tailored for the Spectra MX921 repeater, **the underlying LoRa transport (`PKT_TYPE_DATA`), FreeRTOS UART coalescer, and TCP Port `9001` socket are 100% byte-transparent and protocol-agnostic**. Note that on the Heltec Wireless Stick Lite V3, the **SX1262 LoRa transceiver uses dedicated internal SPI pins (`GPIO 8–14`)**, leaving the external serial interface on **`GPIO 48` (`UART1 TX`)**, **`GPIO 47` (`UART1 RX`)**, and **`GPIO 36` (`Switched Vext 3.3 V`)** completely independent and freely modifiable for other hardware interfaces:

### Hardware Wiring Modifications on the ESP32 End
1. **Other RS-232 Equipment (`±8 V` to `±12 V` DB9 or RJ45 Ports):**
   * Keep the existing `MAX232`/`MAX3232` transceiver wired to `GPIO 48` (`TX1`), `GPIO 47` (`RX1`), and `GPIO 36` (`Vext`).
   * Simply map the MAX3232's 3-wire RS-232 side (`T1OUT`, `R1IN`, `GND`) to the target device's serial connector (e.g., standard DB9 `Pin 2 RXD`, `Pin 3 TXD`, `Pin 5 GND`). If a legacy device requires hardware flow control before transmitting, jumper `RTS–CTS` (`DB9 Pins 7–8`) and `DTR–DSR` (`DB9 Pins 4–6`) locally inside the connector hood.
2. **3.3 V or 5 V Logic-Level TTL UART Devices (e.g., Victron `VE.Direct`, GPS/GNSS, Microcontrollers):**
   * Remove/bypass the `MAX3232` level-shifter completely and wire the target device's logic-level UART directly to **`GPIO 48` (`TX1`)**, **`GPIO 47` (`RX1`)**, and **`GND`** (adding a simple resistor divider or MOSFET level-shifter on `GPIO 47` if the external device outputs `5 V` TTL logic).
3. **Industrial RS-485 / Modbus RTU Multi-Drop Buses:**
   * Replace the `MAX3232` with a 3.3 V half-duplex **RS-485 transceiver** (such as a `MAX3485` or `SN65HVD72`), wiring `DI`/`RO` to `GPIO 48`/`47` and tying `DE`/`/RE` to any spare ESP32-S3 GPIO (configuring ESP-IDF `UART_MODE_RS485_HALF_DUPLEX` in `setup()`). A single LoRa node can then poll dozens of daisy-chained Modbus RTU sensors over hundreds of meters of twisted-pair cable.
4. **Direct Sensor Buses (`I2C`, `1-Wire`, `SDI-12`, or `ADC`):**
   * Because the LoRa radio is isolated on internal SPI (`GPIO 8–14`), spare header GPIOs on the Heltec ESP32-S3 can also read digital environmental sensors (`BME280`, `DS18B20`, `INA226` shunt monitors, or `SDI-12` snow/ice probes) directly without an external RS-232 device attached.

### Firmware & Dashboard Reconfiguration for New Devices
* **Baud Rate & Serial Framing:** Update `.baud_rate` in `node_mx921/src/main.cpp` (`uart_config_t`, currently `57600 8-N-1`) to match the target device (`9600`, `19200`, `38400`, `115200`, or `7-E-1`), or expose a remote `CMD_SET_BAUD` LoRa control command stored in NVS.
* **Web Dashboard Profiles (Zero MCU Reflashing):** Only the quick-action cards and regex parsers in `gateway_openwrt/www/` (`index.html`, `app.js`) and `mx921_api.py` are MX921-specific. Reconfiguring the dashboard to send custom ASCII/binary commands (or adding a selectable **Device Profile** dropdown) requires updating only the OpenWrt gateway files over Ethernet (`deploy_gateway.sh`).
* **Throughput Envelope:** At `SF9 / 125 kHz`, effective half-duplex LoRa payload throughput is **`~700–1,000 bytes/sec`** (`180-byte` frames). This makes the bridge ideal for interactive CLI sessions, polling, Modbus queries, alarms, and periodic telemetry snapshots (rather than continuous multi-kilobyte/sec streaming).

### Remote Monitoring Options & Potential Use Cases
Beyond VHF repeater management, this wireless serial architecture serves as a general-purpose, ultra-low-power **long-range remote telemetry and out-of-band console platform** for remote stations, field huts, and off-grid infrastructure where running fiber, Wi-Fi bridges, or satellite links is impractical or power-prohibitive. By adapting the ESP32 serial front-end as described above—and leveraging the packet header's built-in `node_id` field (`0x01`–`0xFE`) so a single base gateway can poll multiple remote field nodes in a star topology—this exact hardware stack can be deployed for **off-grid renewable power monitoring** (interrogating Victron `VE.Direct` MPPT solar regulators, wind turbine controllers, and smart battery shunts at remote field huts), **environmental and scientific data acquisition** (polling Automatic Weather Stations, ultrasonic anemometers, tide gauges, magnetometers, glaciological/permafrost loggers, or seismic digitizers), **facility and life-support telemetry** (monitoring backup diesel generator controllers, UPS interfaces, fuel-tank level gauges, and cold-room temperature alarms), and **out-of-band IT/comms console recovery** (providing an independent 915 MHz emergency serial console into remote network switches, routers, or satellite terminals whenever primary IP backhaul fails).

---

## 10. Android Field Commissioning App (`android_commissioning/`)

To survey the ~13 km traverse from Mawson Station to Mount Henderson, align the directional Yagi antenna, verify end-to-end MX921 relay traffic, and lock the node into production deep-sleep mode without needing a laptop in the field, the repository includes a standalone, 100% offline Android app: **[`android_commissioning/MawsonLoRaField.apk`](android_commissioning/MawsonLoRaField.apk)**.

### What It Does & How It Works
* **Direct Local Wi-Fi Control:** Connects directly to the Heltec ESP32-S3 commissioning SoftAP (`MawsonLoRa-Field`, password `mawson921`) at `http://192.168.4.1`, using Android's `ConnectivityManager.bindProcessToNetwork()` so local HTTP requests work reliably offline (even in Airplane Mode with Wi-Fi + GPS on).
* **Live Dual-Direction RF & Offline GPS:** Polls `GET /api/status` every `750 ms` to display both `HENDO RX (from Mawson)` and `MAWSON RX (from Hendo)` RSSI/SNR, packet success rate, RTT, peak hold, optional hands-free RSSI audio tones, and offline GPS distance & true bearing back to Mawson Station.
* **5-Stage Commissioning Workflow:**
  1. **Traverse RF + GPS Survey:** Tags `OMNI 3dBi` vs `YAGI` measurements (manual or 5-second auto-log) and exports timestamped **CSV** and **Google Earth KML** logs.
  2. **Guided 4-Step Yagi Alignment:** Averages 5 pings each at `Center`, `20° Left`, `20° Right`, and `Final Lock` to guide antenna aiming and verify U-bolt tightening.
  3. **End-to-End Repeater Test (`POST /api/repeater_test`):** Triggers a live `Mawson ↔ Hendo ↔ MX921 INFO?` round-trip verification.
  4. **Deep-Sleep & Auto-Wake Rehearsal (`POST /api/rehearsal`):** Runs a 60-second bench test or 10-minute field sleep rehearsal (`~1 mA`, Wi-Fi/MAX3232 off) and automatically reconnects on RTC wake to confirm pass/fail.
  5. **Lock Production Mode (`POST /api/production`):** Permanently turns commissioning Wi-Fi off, locks the daily 12:00 PM Mawson Time (`07:00 UTC`) wake window, and puts Mount Henderson into deep sleep.

### Quick Install on Android (Android 10+ / API 29+)
* **On the phone:** Download [`android_commissioning/MawsonLoRaField.apk`](android_commissioning/MawsonLoRaField.apk), open it in the **Files** app, allow **Install unknown apps** when prompted, install, and grant **Precise Location** permission.
* **Via USB (`adb`):** `adb install -r android_commissioning/MawsonLoRaField.apk`

### Android Field Commissioning App Screenshots
| 1. Live Dual-Direction RF & Offline GPS | 2. Traverse Survey & Yagi Alignment | 3. End-to-End Test, Sleep Rehearsal & Lock |
| :---: | :---: | :---: |
| ![Live RF and GPS](docs/screenshots/android_commissioning_1_rf_gps.png) | ![Traverse Survey and Yagi Alignment](docs/screenshots/android_commissioning_2_survey_yagi.png) | ![MX921 Test, Sleep Rehearsal and Production Lock](docs/screenshots/android_commissioning_3_test_prod.png) |
| Displays live two-way RSSI/SNR, ping RTT, peak hold, hands-free audio tones, and offline GPS distance & true bearing back to Mawson Station. | Logs `OMNI` vs `YAGI` survey points to CSV & Google Earth KML, then guides 4-step (`Center → Left → Right → Lock`) Yagi antenna peaking. | Verifies live `Mawson ↔ Hendo ↔ MX921` relay, runs a 60s/10-min ~1 mA deep-sleep wake rehearsal, and locks daily 12:00 PM Mawson production mode. |

For full architecture details, API endpoints, usage instructions, and source-build steps (`build_apk.sh`), see **[`android_commissioning/README.md`](android_commissioning/README.md)**.

---

## 11. What is Left to Do (Field Deployment Roadmap)

Bench testing at Mawson Station is **100% complete and verified**. The following tasks remain before and during deployment to Mount Henderson (~13 km SSE):

```mermaid
flowchart TD
    A["Bench Verification Complete<br/>(RF, Loopback, Radio Interrogation, Web GUI)"] --> B["Full 900Tools Backup Test<br/>(Read complete 16-ch EEPROM table over LoRa)"]
    B --> C["Hardware Ruggedization<br/>(IP67 enclosure, UV/cold-rated RJ45, ferrite chokes)"]
    C --> D["Field Power & Solar Integration<br/>(Connect to Mount Henderson 12V/24V battery bank)"]
    D --> E["Antenna Installation<br/>(Mount & tune 916.8 MHz high-gain antenna towards Mawson)"]
    E --> F["Cold-Boot Fail-Safe Verification<br/>(Full power-cycle test to ensure auto-reconnection)"]
```

1. **Full `900Tools` EEPROM Backup Test:**
   * Perform a complete "Read All Channels" and "Save Archive (.mx9)" using `900Tools` over the LoRa link to ensure large multi-packet blocks transfer without CRC failures.
2. **Outdoor Weatherproofing & Cabling:**
   * Fabricate a cold-rated, shielded RJ45 patch cable (0.5–1 m) with dual snap-on ferrite chokes to prevent VHF RF ingress into the serial lines.
   * House the Heltec WSL V3 and MAX232 PCB inside an IP67 sealed junction box suitable for Antarctic conditions (-30°C to -40°C windchill).
3. **Power System Integration at Mount Henderson:**
   * Connect Heltec $V_{in}$ to the hut’s solar/wind battery bank via an isolated DC-DC converter (12V/24V $\rightarrow$ 5V).
   * Verify switched $V_{ext}$ deep-sleep current draw (~1 mA) in sub-zero temperatures.
4. **Antenna Mounting & Link Margin Verification:**
   * Mount a directional 915 MHz Yagi or high-gain collinear antenna on the Mt Henderson mast pointed line-of-sight toward Mawson Station.
   * Verify link budget maintains $\ge 25\text{ dB}$ fade margin under severe weather conditions.
5. **Cold-Boot & Power-Cycle Testing:**
   * Power-cycle both the Duinotech gateway and Heltec remote node simultaneously to verify that all daemons, SPI radios, and UART tasks resume and establish communications with zero manual intervention.
