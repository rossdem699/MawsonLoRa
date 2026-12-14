# MawsonLoRa Field — Android Commissioning App

**MawsonLoRa Field** (`MawsonLoRaField.apk`) is a lightweight, 100% offline Android field-commissioning application built specifically for surveying, aligning, testing, and locking the Mount Henderson LoRa-to-RS232 repeater bridge along the ~13 km traverse from Mawson Station, Antarctica.

It requires **no internet connection, no Google Play Services, and no cellular signal**—it works reliably in Airplane Mode with Wi-Fi and GPS enabled.

---

## 1. Repository Files & How They Work

| File / Folder | Purpose |
| :--- | :--- |
| `MawsonLoRaField.apk` | Ready-to-install, signed Android APK (~95 KB, Android 10 / API 29+). |
| `src/au/gov/aad/mawsonlora/MainActivity.java` | Complete single-activity Java application (~880 lines) implementing the dark-mode field UI, Wi-Fi network binding, offline GPS calculations, HTTP telemetry polling, audio RSSI tones, CSV/KML export, Yagi alignment wizard, and ESP32 control calls. |
| `AndroidManifest.xml` | Declares minimum/target SDK (`29`–`35`), portrait lock, cleartext HTTP access for local `192.168.4.1`, and required permissions (`INTERNET`, `ACCESS_NETWORK_STATE`, `ACCESS_WIFI_STATE`, `ACCESS_FINE_LOCATION`, `ACCESS_COARSE_LOCATION`, `WAKE_LOCK`). |
| `res/mipmap-*/ic_launcher.png` | App launcher icons across `hdpi`, `xhdpi`, `xxhdpi`, and `xxxhdpi` densities. |
| `build_apk.sh` | Zero-Gradle bash build script that compiles resources (`aapt2`), compiles Java (`javac`), converts to DEX (`d8`), aligns (`zipalign`), and signs (`apksigner`) the APK in seconds using only the Android SDK command-line tools. |

---

## 2. How the App Communicates with the Field Node

```mermaid
flowchart LR
    Phone["Android Phone<br/>(MawsonLoRa Field App)<br/>• Offline GPS Receiver<br/>• Bound to ESP32 Wi-Fi"]
    ESP32["Mount Henderson Node<br/>(Heltec ESP32-S3 + SX1262)<br/>• SoftAP: MawsonLoRa-Field<br/>• HTTP API: http://192.168.4.1"]
    Mawson["Mawson Station Gateway<br/>(Duinotech OpenWrt + SX1276)<br/>• 916.8 MHz LoRa Link"]
    MX921["Spectra MX921 Repeater<br/>(57600 baud RS-232)"]

    Phone <-->|"Wi-Fi HTTP/JSON<br/>750 ms poll + POST cmds"| ESP32
    ESP32 <-->|"916.8 MHz LoRa<br/>Two-way pings & relay"| Mawson
    ESP32 <-->|"RS-232 (MAX3232)"| MX921
```

1. **Forced Wi-Fi Binding (`bindProcessToNetwork`):** Modern Android phones often ignore Wi-Fi networks that have no internet access. `MainActivity.java` registers a `ConnectivityManager.NetworkCallback` for `TRANSPORT_WIFI` and binds the app's sockets directly to the ESP32's SoftAP (`MawsonLoRa-Field`), guaranteeing HTTP traffic always routes to `http://192.168.4.1`.
2. **Live Telemetry Polling (`GET /api/status` every 750 ms):** Reads both directions of the RF link—what Hendo hears from Mawson (`rx_rssi`, `rx_snr`) and what Mawson heard from Hendo (`gw_rssi`, `gw_snr`)—plus TX/RX packet counts, round-trip time (`rtt_ms`), spreading factor (`sf`), UTC clock, and rehearsal/repeater test state.
3. **Offline GPS & True Bearing:** Uses the phone's internal GNSS (`LocationManager.GPS_PROVIDER`) to compute live distance (km) and true bearing (°) back to Mawson Station (default `-67.6027, 62.8738`, customizable on-site with **Set Mawson Base GPS Here**).
4. **Control Endpoints (`POST`):**
   * `POST /api/ping` — Triggers a LoRa ping from the field node to Mawson.
   * `POST /api/reset_counts` — Resets TX/RX counters and peak RSSI hold.
   * `POST /api/repeater_test` — Requests Mawson to send `INFO?` over LoRa through the field node to the MX921 and confirm the full round-trip reply.
   * `POST /api/rehearsal?sec=<60|600>` — Puts the ESP32 into ~1 mA deep sleep (Wi-Fi & MAX3232 OFF), wakes via RTC after the timer, and automatically verifies the Mawson ↔ MX921 round-trip.
   * `POST /api/production?wake_hour_utc=7` — Permanently disables commissioning Wi-Fi, locks the daily 12:00 PM Mawson Time (`07:00 UTC`) 10-minute wake schedule, and enters deep sleep.

---

## 3. What the App Does (5-Stage Commissioning Workflow)

| 1. Live RF & Offline GPS | 2. Stage 1 Survey & Stage 2 Yagi Tuner | 3. Stages 3–5 Test, Rehearsal & Lock |
| :---: | :---: | :---: |
| ![Live RF and GPS](../docs/screenshots/android_commissioning_1_rf_gps.png) | ![Traverse Survey and Yagi Alignment](../docs/screenshots/android_commissioning_2_survey_yagi.png) | ![MX921 Test, Sleep Rehearsal and Production Lock](../docs/screenshots/android_commissioning_3_test_prod.png) |
| Live two-way RSSI/SNR, packet counters, peak hold, audio tones, and offline GPS bearing to Mawson. | Antenna-tagged CSV/KML traverse logging and guided 5-ping-averaged Yagi bracket alignment. | End-to-end MX921 `INFO?` relay check, ~1 mA deep-sleep auto-wake rehearsal, and production lock. |

* **Live Dual-Direction RF & GPS Card (Top):**
  * Shows real-time `HENDO RX (from Mawson)` and `MAWSON RX (from Hendo)` RSSI/SNR, packet delivery percentage, RTT, and Peak Hold RSSI.
  * Includes **Send Ping**, **Auto-Ping 2s**, **Reset Peak & Counts**, **Audio Tone** (4-pitch DTMF beep scaling with signal strength so you can tune antennas hands-free without looking at the screen), and **Set Mawson Base GPS Here**.
* **Stage 1 — Traverse RF + GPS Survey:**
  * Tag the active antenna (`OMNI 3dBi` vs `YAGI`), log points manually (**Log Point Now**) or automatically every 5 seconds (**Auto-Log 5s**), and export timestamped **CSV** and **Google Earth KML** files to the phone's `Documents/MawsonLoRa/` app storage folder (`Android/data/au.gov.aad.mawsonlora/files/Documents/MawsonLoRa/`).
* **Stage 2 — Guided 4-Step Yagi Alignment (`Center → Left → Right → Verify Lock`):**
  * Averages 5 LoRa pings per antenna position and compares Left vs. Center vs. Right to tell you whether to swing further left/right, nudge slightly, or tighten U-bolts—then verifies tightening didn't shift the peak.
* **Stage 3 — End-to-End `Mawson ↔ Hendo ↔ MX921` Test:**
  * Confirms the full wireless serial bridge is passing live `INFO?` interrogation traffic to and from the Spectra MX921 repeater.
* **Stage 4 — Deep-Sleep & Auto-Wake Rehearsal:**
  * Offers a **Quick 60s Bench Test** or a **10-Min Rehearsal**. Displays a live sleep countdown while the ESP32 drops to ~1 mA with Wi-Fi off, then automatically reconnects when the node wakes and reports pass/fail.
* **Stage 5 — Lock Production Mode:**
  * Final sign-off button (protected by a confirmation dialog) that turns commissioning Wi-Fi permanently off, locks the daily 12:00 PM Mawson Time (`07:00 UTC`) schedule, and puts Mount Henderson straight into deep sleep.

---

## 4. How to Install on an Android Phone

**Requirements:** Android 10 or newer (API 29+).

### Option A: Direct Install on the Phone (No PC Required)
1. **Download the APK** onto your Android phone:
   * On GitHub, open [`android_commissioning/MawsonLoRaField.apk`](MawsonLoRaField.apk) and tap **Download** (or transfer the `.apk` file to the phone via USB cable / file share).
2. **Open the downloaded APK** from your browser downloads or Android **Files** app.
3. **Allow sideloading if prompted:** Android will warn *"For your security, your phone isn't allowed to install unknown apps from this source."* Tap **Settings** → toggle **Allow from this source** ON → go back and tap **Install**.
   * *(If Google Play Protect displays a warning because the APK is self-signed, tap **More details** → **Install anyway**.)*
4. **Launch `MawsonLoRa Field`** from your app drawer and tap **Allow** (Precise Location) when prompted for GPS permission.

### Option B: Install via USB from a Computer (`adb`)
If you have USB Debugging enabled on the phone and `adb` installed on your laptop:
```bash
adb install -r android_commissioning/MawsonLoRaField.apk
```

### Connecting to the Field Node
1. Power on the Heltec ESP32-S3 node in commissioning mode (or enable **HENDO WIFI: ON** from the Mawson web dashboard).
2. On the Android phone, open **Wi-Fi Settings** and connect to:
   * **SSID:** `MawsonLoRa-Field`
   * **Password:** `mawson921`
3. If Android asks *"This Wi-Fi network has no internet access — stay connected?"*, tap **Stay connected**.
4. Open **MawsonLoRa Field** — the top status banner will turn green (`● CONNECTED to ESP32 (192.168.4.1)`).

---

## 5. Rebuilding the APK from Source (Optional)

If you modify `MainActivity.java` or `AndroidManifest.xml`, rebuild `MawsonLoRaField.apk` using the included script (requires JDK 17+ and Android SDK Build-Tools 35 / Platform `android-35`):

```bash
cd android_commissioning
./build_apk.sh
```

> **Note:** Update the `SDK="..."` path at the top of `build_apk.sh` if your Android SDK is installed in a different directory.
