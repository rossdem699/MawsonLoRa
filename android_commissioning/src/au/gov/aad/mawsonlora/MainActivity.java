package au.gov.aad.mawsonlora;

import android.Manifest;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.Context;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.location.Location;
import android.location.LocationListener;
import android.location.LocationManager;
import android.media.AudioManager;
import android.media.ToneGenerator;
import android.net.ConnectivityManager;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.net.NetworkRequest;
import android.os.Bundle;
import android.os.Environment;
import android.os.Handler;
import android.os.Looper;
import android.view.Gravity;
import android.view.View;
import android.view.WindowManager;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONObject;

import java.io.BufferedReader;
import java.io.File;
import java.io.FileOutputStream;
import java.io.InputStreamReader;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Date;
import java.util.List;
import java.util.Locale;
import java.util.TimeZone;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

public class MainActivity extends Activity implements LocationListener {

    private static final String ESP_BASE = "http://192.168.4.1";
    private static final double DEFAULT_MAWSON_LAT = -67.6027;
    private static final double DEFAULT_MAWSON_LON = 62.8738;
    private static final int REQ_LOC = 101;
    private double mawsonLat = DEFAULT_MAWSON_LAT;
    private double mawsonLon = DEFAULT_MAWSON_LON;

    private final Handler uiHandler = new Handler(Looper.getMainLooper());
    private final ExecutorService netExec = Executors.newSingleThreadExecutor();
    private ConnectivityManager connMgr;
    private ConnectivityManager.NetworkCallback wifiCb;
    private LocationManager locMgr;
    private ToneGenerator toneGen;

    // Live Telemetry State
    private volatile boolean espConnected = false;
    private volatile double hendoRssi = -120.0;
    private volatile double hendoSnr = 0.0;
    private volatile double peakRssi = -140.0;
    private volatile long txCount = 0;
    private volatile long rxCount = 0;
    private volatile long pingRttMs = 0;
    private volatile long rxAgeMs = 999999;
    private volatile double mawsonRssi = -120.0;
    private volatile double mawsonSnr = 0.0;
    private volatile boolean mawsonValid = false;
    private volatile int mawsonAgeS = 9999;
    private volatile int currentSf = 9;
    private volatile long nodeEpochUtc = 0;
    private volatile String rehearsalState = "IDLE";
    private volatile String lastMxInfo = "";

    // GPS State
    private volatile boolean hasGps = false;
    private volatile double gpsLat = 0.0, gpsLon = 0.0, gpsAlt = 0.0;
    private volatile float gpsAcc = 999f;
    private volatile double distMawsonKm = 0.0;
    private volatile double bearingMawsonDeg = 0.0;

    // Survey Logger State
    private String activeAntenna = "OMNI";
    private boolean autoLogEnabled = false;
    private boolean autoPingEnabled = false;
    private boolean audioToneEnabled = false;
    private long lastAutoLogMs = 0;
    private long lastAutoPingMs = 0;
    private final List<SurveyPoint> surveyPoints = new ArrayList<>();

    // Yagi 3-Point Bracket State
    private int bracketActiveSlot = 0; // 0=none, 1=Center, 2=Left, 3=Right, 4=Lock
    private int bracketPingsSent = 0;
    private long bracketLastSendMs = 0;
    private final List<Double> bracketSamples = new ArrayList<>();
    private long bracketLastRxCount = -1;
    private Double valCenter = null, valLeft = null, valRight = null, valLock = null;

    // Rehearsal Countdown State
    private long rehearsalEndMs = 0;

    // UI References
    private TextView tvConnBanner, tvHendoSig, tvMawsonSig, tvPeakSig, tvGpsInfo;
    private TextView tvSurveyCount, tvYagiHint, tvYagiVals, tvRepeaterStatus, tvRehearsalStatus, tvProdStatus;
    private Button btnOmni, btnYagi, btnAutoLog, btnAutoPing, btnAudio;
    private Button btnCenter, btnLeft, btnRight, btnLock;

    private static class SurveyPoint {
        String utcIso, mawsonTime, antenna;
        double lat, lon, alt, distKm, bearingDeg;
        float acc;
        double hRssi, hSnr, mRssi, mSnr;
        int sf;
    }

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        try {
            toneGen = new ToneGenerator(AudioManager.STREAM_MUSIC, 85);
        } catch (Exception ignored) {}

        android.content.SharedPreferences sp = getSharedPreferences("mawson_lora", MODE_PRIVATE);
        mawsonLat = Double.longBitsToDouble(sp.getLong("base_lat", Double.doubleToRawLongBits(DEFAULT_MAWSON_LAT)));
        mawsonLon = Double.longBitsToDouble(sp.getLong("base_lon", Double.doubleToRawLongBits(DEFAULT_MAWSON_LON)));

        buildUi();
        bindWifiNetwork();
        requestLocationAndStart();
        startPollLoop();
    }

    private void buildUi() {
        ScrollView scroll = new ScrollView(this);
        scroll.setBackgroundColor(Color.parseColor("#0B1120"));

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        int pad = dp(14);
        root.setPadding(pad, dp(24), pad, dp(36));

        // Header
        TextView title = makeText("MAWSON LORA FIELD COMMISSIONING", 18, "#38BDF8", true);
        root.addView(title);
        tvConnBanner = makeText("Connecting to ESP32 Wi-Fi (MawsonLoRa-Field / 192.168.4.1)...", 13, "#F59E0B", true);
        tvConnBanner.setPadding(0, dp(4), 0, dp(10));
        root.addView(tvConnBanner);

        // Live Dual-Direction RF + GPS Card
        LinearLayout rfCard = makeCard("#111C33", "#1E3A5F");
        tvHendoSig = makeText("HENDO RX (from Mawson):  -- dBm  |  SNR -- dB", 16, "#22C55E", true);
        tvMawsonSig = makeText("MAWSON RX (from Hendo): -- dBm  |  SNR -- dB", 15, "#38BDF8", true);
        tvPeakSig = makeText("PEAK HOLD: -- dBm   |   Pings: 0   |   SF9", 14, "#FACC15", true);
        tvGpsInfo = makeText("GPS: Waiting for satellite lock (works offline in Airplane Mode)...", 13, "#CBD5E1", false);

        LinearLayout pingBtns = makeRow();
        Button btnSendPing = makeBtn("Send Ping to Mawson", "#2563EB", v -> sendPhonePing());
        btnAutoPing = makeBtn("Auto-Ping 2s: OFF", "#334155", v -> {
            autoPingEnabled = !autoPingEnabled;
            btnAutoPing.setText(autoPingEnabled ? "Auto-Ping 2s: ON" : "Auto-Ping 2s: OFF");
            styleBtn(btnAutoPing, autoPingEnabled ? "#16A34A" : "#334155");
            if (autoPingEnabled) {
                lastAutoPingMs = 0;
                sendPhonePing();
            }
        });
        pingBtns.addView(btnSendPing, rowLp(1));
        pingBtns.addView(spaceH(8));
        pingBtns.addView(btnAutoPing, rowLp(1));

        LinearLayout rfBtns = makeRow();
        Button btnResetPeak = makeBtn("Reset Peak & Counts", "#334155", v -> {
            peakRssi = -140.0;
            txCount = 0;
            rxCount = 0;
            pingRttMs = 0;
            postEsp("/api/reset_counts", ok -> {});
            updateRfDisplay();
        });
        btnAudio = makeBtn("Audio Tone: OFF", "#334155", v -> {
            audioToneEnabled = !audioToneEnabled;
            btnAudio.setText(audioToneEnabled ? "Audio Tone: ON" : "Audio Tone: OFF");
            styleBtn(btnAudio, audioToneEnabled ? "#0284C7" : "#334155");
        });
        rfBtns.addView(btnResetPeak, rowLp(1));
        rfBtns.addView(spaceH(8));
        rfBtns.addView(btnAudio, rowLp(1));

        rfCard.addView(tvHendoSig);
        rfCard.addView(tvMawsonSig);
        rfCard.addView(tvPeakSig);
        rfCard.addView(tvGpsInfo);
        rfCard.addView(spaceV(8));
        rfCard.addView(pingBtns);
        rfCard.addView(spaceV(8));
        rfCard.addView(rfBtns);
        rfCard.addView(spaceV(8));
        Button btnSetBase = makeBtn("Set Mawson Base GPS Here", "#0F766E", v -> {
            if (!hasGps) {
                Toast.makeText(this, "Waiting for GPS satellite fix first...", Toast.LENGTH_SHORT).show();
                return;
            }
            mawsonLat = gpsLat;
            mawsonLon = gpsLon;
            getSharedPreferences("mawson_lora", MODE_PRIVATE).edit()
                    .putLong("base_lat", Double.doubleToRawLongBits(mawsonLat))
                    .putLong("base_lon", Double.doubleToRawLongBits(mawsonLon))
                    .apply();
            distMawsonKm = 0.0;
            updateRfDisplay();
            Toast.makeText(this, String.format(Locale.US, "Saved Mawson Base GPS: %.5f, %.5f", mawsonLat, mawsonLon), Toast.LENGTH_LONG).show();
        });
        rfCard.addView(btnSetBase);
        root.addView(rfCard);
        root.addView(spaceV(12));

        // STAGE 1: Traverse RF + GPS Survey
        LinearLayout s1 = makeCard("#111C33", "#1E293B");
        s1.addView(makeText("STAGE 1: TRAVERSE RF + GPS SURVEY", 14, "#38BDF8", true));
        s1.addView(makeText("Tag active antenna along the 13 km drive. Stored locally on Pixel 7.", 12, "#94A3B8", false));
        s1.addView(spaceV(8));

        LinearLayout antRow = makeRow();
        btnOmni = makeBtn("ANT: OMNI 3dBi", "#16A34A", v -> setAntenna("OMNI"));
        btnYagi = makeBtn("ANT: YAGI", "#334155", v -> setAntenna("YAGI"));
        antRow.addView(btnOmni, rowLp(1));
        antRow.addView(spaceH(8));
        antRow.addView(btnYagi, rowLp(1));
        s1.addView(antRow);
        s1.addView(spaceV(8));

        LinearLayout logRow = makeRow();
        btnAutoLog = makeBtn("Auto-Log 5s: OFF", "#334155", v -> {
            autoLogEnabled = !autoLogEnabled;
            btnAutoLog.setText(autoLogEnabled ? "Auto-Log 5s: ON" : "Auto-Log 5s: OFF");
            styleBtn(btnAutoLog, autoLogEnabled ? "#0284C7" : "#334155");
        });
        Button btnLogNow = makeBtn("Log Point Now", "#2563EB", v -> logCurrentPoint(true));
        logRow.addView(btnAutoLog, rowLp(1));
        logRow.addView(spaceH(8));
        logRow.addView(btnLogNow, rowLp(1));
        s1.addView(logRow);
        s1.addView(spaceV(8));

        tvSurveyCount = makeText("Logged Points: 0   (Exports to Documents/MawsonLoRa/)", 13, "#E2E8F0", false);
        s1.addView(tvSurveyCount);
        s1.addView(spaceV(6));
        Button btnExport = makeBtn("Export CSV + Google Earth KML", "#0F766E", v -> exportSurveyFiles());
        s1.addView(btnExport);
        root.addView(s1);
        root.addView(spaceV(12));

        // STAGE 2: Guided 4-Step Yagi Bracket Tuner
        LinearLayout s2 = makeCard("#111C33", "#1E293B");
        s2.addView(makeText("STAGE 2: YAGI ALIGNMENT (CENTER -> LEFT -> RIGHT)", 14, "#38BDF8", true));
        s2.addView(makeText("Mount Yagi elements VERTICAL (| | | |). Averages 5 pings per position.", 12, "#94A3B8", false));
        s2.addView(spaceV(8));

        LinearLayout yRow1 = makeRow();
        btnCenter = makeBtn("1. Measure Center", "#2563EB", v -> startBracketCapture(1));
        btnLeft = makeBtn("2. Swing ~20° Left", "#475569", v -> startBracketCapture(2));
        yRow1.addView(btnCenter, rowLp(1));
        yRow1.addView(spaceH(8));
        yRow1.addView(btnLeft, rowLp(1));
        s2.addView(yRow1);
        s2.addView(spaceV(8));

        LinearLayout yRow2 = makeRow();
        btnRight = makeBtn("3. Swing ~20° Right", "#475569", v -> startBracketCapture(3));
        btnLock = makeBtn("4. Verify Lock", "#15803D", v -> startBracketCapture(4));
        yRow2.addView(btnRight, rowLp(1));
        yRow2.addView(spaceH(8));
        yRow2.addView(btnLock, rowLp(1));
        s2.addView(yRow2);
        s2.addView(spaceV(8));

        tvYagiVals = makeText("Center: --   |   Left: --   |   Right: --   |   Lock: --", 13, "#CBD5E1", true);
        tvYagiHint = makeText("Aim roughly at Mawson using GPS bearing above, then tap [1. Measure Center].", 14, "#FACC15", true);
        s2.addView(tvYagiVals);
        s2.addView(spaceV(4));
        s2.addView(tvYagiHint);
        root.addView(s2);
        root.addView(spaceV(12));

        // STAGE 3: End-to-End MX921 Repeater Round-Trip Test
        LinearLayout s3 = makeCard("#111C33", "#1E293B");
        s3.addView(makeText("STAGE 3: MAWSON <-> HENDO <-> MX921 TEST", 14, "#38BDF8", true));
        s3.addView(makeText("Asks Mawson to send INFO? over LoRa to MX921 and confirm full relay.", 12, "#94A3B8", false));
        s3.addView(spaceV(8));
        Button btnRepTest = makeBtn("Run End-to-End Repeater Test", "#2563EB", v -> triggerRepeaterTest());
        tvRepeaterStatus = makeText("Status: Not run yet", 13, "#CBD5E1", true);
        s3.addView(btnRepTest);
        s3.addView(spaceV(6));
        s3.addView(tvRepeaterStatus);
        root.addView(s3);
        root.addView(spaceV(12));

        // STAGE 4: 10-Min Deep-Sleep & Auto-Wake Rehearsal
        LinearLayout s4 = makeCard("#111C33", "#1E293B");
        s4.addView(makeText("STAGE 4: DEEP-SLEEP & AUTO-WAKE REHEARSAL", 14, "#38BDF8", true));
        s4.addView(makeText("Cuts Wi-Fi & MAX3232 (~1 mA sleep), wakes via RTC, re-runs Mawson MX921 INFO? test.", 12, "#94A3B8", false));
        s4.addView(spaceV(8));
        LinearLayout rehRow = makeRow();
        Button btnReh10 = makeBtn("Start 10-Min Rehearsal", "#D97706", v -> confirmRehearsal(600));
        Button btnReh60 = makeBtn("Quick 60s Bench Test", "#475569", v -> confirmRehearsal(60));
        rehRow.addView(btnReh10, rowLp(1));
        rehRow.addView(spaceH(8));
        rehRow.addView(btnReh60, rowLp(1));
        s4.addView(rehRow);
        s4.addView(spaceV(6));
        tvRehearsalStatus = makeText("Rehearsal: IDLE", 13, "#CBD5E1", true);
        s4.addView(tvRehearsalStatus);
        root.addView(s4);
        root.addView(spaceV(12));

        // STAGE 5: Lock Production Mode (12:00 PM Mawson Time)
        LinearLayout s5 = makeCard("#1E1B4B", "#4F46E5");
        s5.addView(makeText("STAGE 5: LOCK PRODUCTION MODE (12:00 PM MAWSON)", 14, "#A5B4FC", true));
        s5.addView(makeText("Turns ESP32 Wi-Fi permanently OFF, locks daily 12:00 PM Mawson (07:00 UTC) 10-min wake, and enters Deep Sleep.", 12, "#C7D2FE", false));
        s5.addView(spaceV(8));
        Button btnProd = makeBtn("LOCK PRODUCTION & DEEP SLEEP", "#DC2626", v -> confirmProduction());
        tvProdStatus = makeText("Next Scheduled Wake: 12:00 PM Mawson Time (07:00 UTC) daily", 13, "#E0E7FF", true);
        s5.addView(btnProd);
        s5.addView(spaceV(6));
        s5.addView(tvProdStatus);
        root.addView(s5);

        scroll.addView(root);
        setContentView(scroll);
    }

    private void setAntenna(String ant) {
        activeAntenna = ant;
        styleBtn(btnOmni, "OMNI".equals(ant) ? "#16A34A" : "#334155");
        styleBtn(btnYagi, "YAGI".equals(ant) ? "#16A34A" : "#334155");
    }

    private void bindWifiNetwork() {
        connMgr = (ConnectivityManager) getSystemService(Context.CONNECTIVITY_SERVICE);
        if (connMgr == null) return;
        NetworkRequest req = new NetworkRequest.Builder()
                .addTransportType(NetworkCapabilities.TRANSPORT_WIFI)
                .build();
        wifiCb = new ConnectivityManager.NetworkCallback() {
            @Override
            public void onAvailable(Network network) {
                connMgr.bindProcessToNetwork(network);
            }
            @Override
            public void onLost(Network network) {
                connMgr.bindProcessToNetwork(null);
            }
        };
        try {
            connMgr.registerNetworkCallback(req, wifiCb);
        } catch (Exception ignored) {}
    }

    private void requestLocationAndStart() {
        if (checkSelfPermission(Manifest.permission.ACCESS_FINE_LOCATION) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[]{
                    Manifest.permission.ACCESS_FINE_LOCATION,
                    Manifest.permission.ACCESS_COARSE_LOCATION
            }, REQ_LOC);
        } else {
            startGps();
        }
    }

    @Override
    public void onRequestPermissionsResult(int reqCode, String[] perms, int[] results) {
        super.onRequestPermissionsResult(reqCode, perms, results);
        if (reqCode == REQ_LOC && results.length > 0 && results[0] == PackageManager.PERMISSION_GRANTED) {
            startGps();
        }
    }

    private void startGps() {
        try {
            locMgr = (LocationManager) getSystemService(Context.LOCATION_SERVICE);
            if (locMgr != null && checkSelfPermission(Manifest.permission.ACCESS_FINE_LOCATION) == PackageManager.PERMISSION_GRANTED) {
                locMgr.requestLocationUpdates(LocationManager.GPS_PROVIDER, 1000L, 0f, this);
                Location last = locMgr.getLastKnownLocation(LocationManager.GPS_PROVIDER);
                if (last != null) onLocationChanged(last);
            }
        } catch (Exception e) {
            tvGpsInfo.setText("GPS Error: " + e.getMessage());
        }
    }

    @Override
    public void onLocationChanged(Location loc) {
        hasGps = true;
        gpsLat = loc.getLatitude();
        gpsLon = loc.getLongitude();
        gpsAlt = loc.getAltitude();
        gpsAcc = loc.getAccuracy();
        float[] res = new float[2];
        Location.distanceBetween(gpsLat, gpsLon, mawsonLat, mawsonLon, res);
        distMawsonKm = res[0] / 1000.0;
        double brg = res[1];
        if (brg < 0) brg += 360.0;
        bearingMawsonDeg = brg;
        uiHandler.post(this::updateRfDisplay);
    }

    private void startPollLoop() {
        Runnable pollTask = new Runnable() {
            @Override
            public void run() {
                netExec.execute(() -> fetchEspStatus());
                uiHandler.post(MainActivity.this::updateCountdownUi);
                uiHandler.postDelayed(this, 750);
            }
        };
        uiHandler.post(pollTask);
    }

    private void fetchEspStatus() {
        HttpURLConnection conn = null;
        try {
            URL url = new URL(ESP_BASE + "/api/status");
            conn = (HttpURLConnection) url.openConnection();
            conn.setConnectTimeout(1200);
            conn.setReadTimeout(1200);
            if (conn.getResponseCode() == 200) {
                BufferedReader br = new BufferedReader(new InputStreamReader(conn.getInputStream()));
                StringBuilder sb = new StringBuilder();
                String line;
                while ((line = br.readLine()) != null) sb.append(line);
                br.close();

                JSONObject j = new JSONObject(sb.toString());
                espConnected = true;
                hendoRssi = j.optDouble("rx_rssi", -120.0);
                hendoSnr = j.optDouble("rx_snr", 0.0);
                txCount = j.optLong("tx_count", 0);
                long newCount = j.optLong("rx_count", 0);
                pingRttMs = j.optLong("rtt_ms", 0);
                rxAgeMs = j.optLong("rx_age_ms", 999999);
                mawsonRssi = j.optDouble("gw_rssi", -120.0);
                mawsonSnr = j.optDouble("gw_snr", 0.0);
                mawsonValid = j.optBoolean("gw_valid", false);
                mawsonAgeS = j.optInt("gw_rx_age_s", 9999);
                currentSf = j.optInt("sf", 9);
                nodeEpochUtc = j.optLong("epoch_utc", 0);
                rehearsalState = j.optString("rehearsal_state", "IDLE");
                lastMxInfo = j.optString("last_mx_info", "");

                if (rxAgeMs < 5000 && hendoRssi > peakRssi) {
                    peakRssi = hendoRssi;
                }

                boolean newPingArrived = (newCount != rxCount && newCount > 0);
                rxCount = newCount;

                uiHandler.post(() -> {
                    updateRfDisplay();
                    if (newPingArrived && audioToneEnabled) playRssiTone(hendoRssi);
                    if (bracketActiveSlot != 0 && newPingArrived && rxCount != bracketLastRxCount) {
                        bracketLastRxCount = rxCount;
                        collectBracketSample(hendoRssi);
                    }
                    if (autoLogEnabled && (System.currentTimeMillis() - lastAutoLogMs) >= 5000L && rxAgeMs < 5000) {
                        lastAutoLogMs = System.currentTimeMillis();
                        logCurrentPoint(false);
                    }
                    if ("PASSED".equals(rehearsalState)) {
                        rehearsalEndMs = 0;
                        String msg = "✓ PASSED! MX921: " + (lastMxInfo.isEmpty() ? "Confirmed by Mawson" : lastMxInfo);
                        tvRepeaterStatus.setText(msg);
                        tvRepeaterStatus.setTextColor(Color.parseColor("#22C55E"));
                        tvRehearsalStatus.setText("✓ DEEP-SLEEP WAKE + MAWSON MX921 TEST PASSED!");
                        tvRehearsalStatus.setTextColor(Color.parseColor("#22C55E"));
                    } else if ("FAILED".equals(rehearsalState)) {
                        tvRepeaterStatus.setText("✗ FAILED: No MX921 reply received at Mawson");
                        tvRepeaterStatus.setTextColor(Color.parseColor("#EF4444"));
                        tvRehearsalStatus.setText("✗ Rehearsal MX921 check timed out");
                        tvRehearsalStatus.setTextColor(Color.parseColor("#EF4444"));
                    }
                });
            }
        } catch (Exception e) {
            espConnected = false;
            uiHandler.post(this::updateRfDisplay);
        } finally {
            if (conn != null) conn.disconnect();
        }
    }

    private void updateRfDisplay() {
        if (espConnected) {
            tvConnBanner.setText("● CONNECTED to ESP32 (192.168.4.1)  |  Mawson Time: " + formatMawsonTime(System.currentTimeMillis()));
            tvConnBanner.setTextColor(Color.parseColor("#22C55E"));
        } else if (rehearsalEndMs > System.currentTimeMillis()) {
            tvConnBanner.setText("🌙 ESP32 IN DEEP SLEEP REHEARSAL (~1 mA, Wi-Fi OFF)");
            tvConnBanner.setTextColor(Color.parseColor("#38BDF8"));
        } else {
            tvConnBanner.setText("○ Connect Pixel 7 Wi-Fi to 'MawsonLoRa-Field' (pass: mawson921)");
            tvConnBanner.setTextColor(Color.parseColor("#F59E0B"));
        }

        if (rxAgeMs < 15000) {
            tvHendoSig.setText(String.format(Locale.US, "HENDO RX (from Mawson):  %.1f dBm  |  SNR %+.1f dB  (%.1fs)",
                    hendoRssi, hendoSnr, rxAgeMs / 1000.0));
        } else {
            tvHendoSig.setText("HENDO RX (from Mawson):  Waiting for Mawson 1 Hz Beacons...");
        }

        if (mawsonValid && mawsonAgeS < 30) {
            tvMawsonSig.setText(String.format(Locale.US, "MAWSON RX (from Hendo): %.1f dBm  |  SNR %+.1f dB  (%ds ago)",
                    mawsonRssi, mawsonSnr, mawsonAgeS));
        } else {
            tvMawsonSig.setText("MAWSON RX (from Hendo): Waiting for two-way echo...");
        }

        String pk = (peakRssi > -139.0) ? String.format(Locale.US, "%.1f dBm", peakRssi) : "--";
        String pct = (txCount > 0) ? String.format(Locale.US, " (%.0f%%)", Math.min(100.0, (rxCount * 100.0) / txCount)) : "";
        String rtt = (pingRttMs > 0) ? (pingRttMs + "ms") : "--";
        tvPeakSig.setText(String.format(Locale.US, "SENT: %d  |  RECV: %d%s  |  RTT: %s  |  PEAK: %s",
                txCount, rxCount, pct, rtt, pk));

        if (hasGps) {
            tvGpsInfo.setText(String.format(Locale.US,
                    "GPS: %.5f, %.5f  (±%.0fm, %.0fm alt)\nTo Mawson: %.2f km  |  Point Yagi: %.0f° True",
                    gpsLat, gpsLon, gpsAcc, gpsAlt, distMawsonKm, bearingMawsonDeg));
        }
    }

    private void updateCountdownUi() {
        long now = System.currentTimeMillis();
        if (rehearsalEndMs > now) {
            long remSec = (rehearsalEndMs - now) / 1000L;
            tvRehearsalStatus.setText(String.format(Locale.US,
                    "🌙 Sleeping (~1 mA)... Auto-wake in %02d:%02d (reconnecting automatically)",
                    remSec / 60, remSec % 60));
            tvRehearsalStatus.setTextColor(Color.parseColor("#38BDF8"));
        }
        // Drive phone-initiated Auto-Ping (every 2.0s) or Yagi Bracket 5-ping burst (every 1.4s)
        if (espConnected) {
            if (bracketActiveSlot != 0 && bracketPingsSent < 5 && (now - bracketLastSendMs) >= 1400L) {
                bracketLastSendMs = now;
                bracketPingsSent++;
                sendPhonePing();
            } else if (bracketActiveSlot == 0 && autoPingEnabled && (now - lastAutoPingMs) >= 2000L) {
                lastAutoPingMs = now;
                sendPhonePing();
            }
        }
    }

    private void sendPhonePing() {
        postEsp("/api/ping", ok -> {});
    }

    private void playRssiTone(double rssi) {
        if (toneGen == null) return;
        int tone = (rssi > -85) ? ToneGenerator.TONE_DTMF_D :
                   (rssi > -95) ? ToneGenerator.TONE_DTMF_9 :
                   (rssi > -108) ? ToneGenerator.TONE_DTMF_5 : ToneGenerator.TONE_DTMF_1;
        toneGen.startTone(tone, 80);
    }

    // --- STAGE 1: Survey Logging & CSV/KML Export ---
    private void logCurrentPoint(boolean showToast) {
        SurveyPoint p = new SurveyPoint();
        long now = System.currentTimeMillis();
        SimpleDateFormat utcFmt = new SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss'Z'", Locale.US);
        utcFmt.setTimeZone(TimeZone.getTimeZone("UTC"));
        p.utcIso = utcFmt.format(new Date(now));
        p.mawsonTime = formatMawsonTime(now);
        p.antenna = activeAntenna;
        p.lat = gpsLat;
        p.lon = gpsLon;
        p.alt = gpsAlt;
        p.acc = gpsAcc;
        p.distKm = distMawsonKm;
        p.bearingDeg = bearingMawsonDeg;
        p.hRssi = hendoRssi;
        p.hSnr = hendoSnr;
        p.mRssi = mawsonValid ? mawsonRssi : -140.0;
        p.mSnr = mawsonValid ? mawsonSnr : 0.0;
        p.sf = currentSf;
        surveyPoints.add(p);
        tvSurveyCount.setText("Logged Points: " + surveyPoints.size() + "   (Last: " + p.antenna + " " + String.format(Locale.US, "%.1f dBm", p.hRssi) + ")");
        if (showToast) {
            Toast.makeText(this, "Logged #" + surveyPoints.size() + " (" + p.antenna + " " + String.format(Locale.US, "%.1f dBm", p.hRssi) + ")", Toast.LENGTH_SHORT).show();
        }
    }

    private void exportSurveyFiles() {
        if (surveyPoints.isEmpty()) {
            Toast.makeText(this, "No survey points logged yet!", Toast.LENGTH_SHORT).show();
            return;
        }
        try {
            File baseDir = new File(getExternalFilesDir(Environment.DIRECTORY_DOCUMENTS), "MawsonLoRa");
            if (!baseDir.exists()) baseDir.mkdirs();
            String stamp = new SimpleDateFormat("yyyyMMdd_HHmmss", Locale.US).format(new Date());
            File csvFile = new File(baseDir, "mawson_survey_" + stamp + ".csv");
            File kmlFile = new File(baseDir, "mawson_survey_" + stamp + ".kml");

            StringBuilder csv = new StringBuilder("utc_time,mawson_time,antenna,lat,lon,alt_m,acc_m,dist_mawson_km,bearing_deg,hendo_rssi_dbm,hendo_snr_db,mawson_rssi_dbm,mawson_snr_db,sf\n");
            StringBuilder kml = new StringBuilder("<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n<kml xmlns=\"http://www.opengis.net/kml/2.2\"><Document><name>Mawson-Hendo LoRa Survey</name>\n");
            for (int i = 0; i < surveyPoints.size(); i++) {
                SurveyPoint p = surveyPoints.get(i);
                csv.append(String.format(Locale.US, "%s,%s,%s,%.6f,%.6f,%.1f,%.1f,%.3f,%.1f,%.1f,%.1f,%.1f,%.1f,%d\n",
                        p.utcIso, p.mawsonTime, p.antenna, p.lat, p.lon, p.alt, p.acc, p.distKm, p.bearingDeg,
                        p.hRssi, p.hSnr, p.mRssi, p.mSnr, p.sf));
                kml.append(String.format(Locale.US,
                        "<Placemark><name>#%d %s %.1f dBm</name><description>MawsonTime: %s | Hendo: %.1f dBm (SNR %+.1f) | Mawson: %.1f dBm | Dist: %.2f km</description>" +
                        "<Point><coordinates>%.6f,%.6f,%.1f</coordinates></Point></Placemark>\n",
                        i + 1, p.antenna, p.hRssi, p.mawsonTime, p.hRssi, p.hSnr, p.mRssi, p.distKm, p.lon, p.lat, p.alt));
            }
            kml.append("</Document></kml>\n");

            try (FileOutputStream f1 = new FileOutputStream(csvFile)) { f1.write(csv.toString().getBytes(StandardCharsets.UTF_8)); }
            try (FileOutputStream f2 = new FileOutputStream(kmlFile)) { f2.write(kml.toString().getBytes(StandardCharsets.UTF_8)); }

            tvSurveyCount.setText("Saved " + surveyPoints.size() + " pts -> " + csvFile.getName() + " & .kml");
            Toast.makeText(this, "Exported CSV & KML (" + surveyPoints.size() + " points)", Toast.LENGTH_LONG).show();
        } catch (Exception e) {
            Toast.makeText(this, "Export failed: " + e.getMessage(), Toast.LENGTH_LONG).show();
        }
    }

    // --- STAGE 2: Guided 4-Step Yagi Bracket Tuner ---
    private void startBracketCapture(int slot) {
        if (!espConnected) {
            tvYagiHint.setText("Connect to ESP32 Wi-Fi ('MawsonLoRa-Field') first...");
            return;
        }
        bracketActiveSlot = slot;
        bracketPingsSent = 0;
        bracketLastSendMs = 0;
        bracketSamples.clear();
        bracketLastRxCount = rxCount;
        String name = (slot == 1) ? "CENTER" : (slot == 2) ? "LEFT" : (slot == 3) ? "RIGHT" : "FINAL LOCK";
        tvYagiHint.setText("Hold steady! Sending 5 pings to Mawson for " + name + " (0/5)...");
        tvYagiHint.setTextColor(Color.parseColor("#38BDF8"));
    }

    private void collectBracketSample(double rssi) {
        bracketSamples.add(rssi);
        int n = bracketSamples.size();
        String name = (bracketActiveSlot == 1) ? "CENTER" : (bracketActiveSlot == 2) ? "LEFT" : (bracketActiveSlot == 3) ? "RIGHT" : "FINAL LOCK";
        if (n < 5) {
            tvYagiHint.setText("Hold steady! Averaging 5 pings for " + name + " (" + n + "/5)...");
            return;
        }
        double sum = 0;
        for (double v : bracketSamples) sum += v;
        double avg = sum / n;
        int doneSlot = bracketActiveSlot;
        bracketActiveSlot = 0;

        if (doneSlot == 1) valCenter = avg;
        else if (doneSlot == 2) valLeft = avg;
        else if (doneSlot == 3) valRight = avg;
        else if (doneSlot == 4) valLock = avg;

        updateYagiGuidance();
    }

    private void updateYagiGuidance() {
        String c = (valCenter != null) ? String.format(Locale.US, "%.1f", valCenter) : "--";
        String l = (valLeft != null) ? String.format(Locale.US, "%.1f", valLeft) : "--";
        String r = (valRight != null) ? String.format(Locale.US, "%.1f", valRight) : "--";
        String k = (valLock != null) ? String.format(Locale.US, "%.1f", valLock) : "--";
        tvYagiVals.setText("Center: " + c + "  |  Left: " + l + "  |  Right: " + r + "  |  Lock: " + k + " dBm");

        if (valLock != null) {
            double best = Math.max(valCenter != null ? valCenter : -140,
                    Math.max(valLeft != null ? valLeft : -140, valRight != null ? valRight : -140));
            if (valLock >= best - 1.5) {
                tvYagiHint.setText(String.format(Locale.US, "✓ YAGI LOCKED ON PEAK (%.1f dBm)! Proceed to Stage 3.", valLock));
                tvYagiHint.setTextColor(Color.parseColor("#22C55E"));
            } else {
                tvYagiHint.setText(String.format(Locale.US, "⚠ Tightening shifted aim by %.1f dB below peak (%.1f). Re-nudge slightly.", best - valLock, best));
                tvYagiHint.setTextColor(Color.parseColor("#F59E0B"));
            }
            return;
        }

        if (valCenter != null && valLeft == null) {
            tvYagiHint.setText("Center saved! Now swing Yagi ~20° LEFT and tap [2. Swing ~20° Left].");
            tvYagiHint.setTextColor(Color.parseColor("#FACC15"));
        } else if (valCenter != null && valLeft != null && valRight == null) {
            if (valLeft > valCenter + 1.0) {
                tvYagiHint.setText("← LEFT IS STRONGER (+" + String.format(Locale.US, "%.1f dB", valLeft - valCenter) + ")! Make this your new Center and swing 20° further LEFT.");
                tvYagiHint.setTextColor(Color.parseColor("#38BDF8"));
            } else {
                tvYagiHint.setText("Left dropped cleanly. Now swing ~20° RIGHT past Center and tap [3. Swing ~20° Right].");
                tvYagiHint.setTextColor(Color.parseColor("#FACC15"));
            }
        } else if (valCenter != null && valLeft != null && valRight != null) {
            if (valLeft > valCenter + 1.0 && valLeft >= valRight) {
                tvYagiHint.setText("← Peak is further LEFT! Rotate past your Left mark and re-measure Center.");
                tvYagiHint.setTextColor(Color.parseColor("#38BDF8"));
            } else if (valRight > valCenter + 1.0 && valRight > valLeft) {
                tvYagiHint.setText("→ Peak is further RIGHT! Rotate past your Right mark and re-measure Center.");
                tvYagiHint.setTextColor(Color.parseColor("#38BDF8"));
            } else {
                double diff = valRight - valLeft;
                if (Math.abs(diff) <= 1.0) {
                    tvYagiHint.setText("✓ DEAD-CENTER! Return to Center mark, tighten U-bolts, and tap [4. Verify Lock].");
                    tvYagiHint.setTextColor(Color.parseColor("#22C55E"));
                } else if (diff > 1.0) {
                    tvYagiHint.setText("→ Nudge slightly RIGHT of Center (~1/4 toward Right mark), tighten U-bolts, and tap [4. Verify Lock].");
                    tvYagiHint.setTextColor(Color.parseColor("#22C55E"));
                } else {
                    tvYagiHint.setText("← Nudge slightly LEFT of Center (~1/4 toward Left mark), tighten U-bolts, and tap [4. Verify Lock].");
                    tvYagiHint.setTextColor(Color.parseColor("#22C55E"));
                }
            }
        }
    }

    // --- STAGE 3, 4, 5: ESP32 Control POST Calls ---
    private void triggerRepeaterTest() {
        tvRepeaterStatus.setText("Running Mawson -> Hendo -> MX921 INFO? round-trip...");
        tvRepeaterStatus.setTextColor(Color.parseColor("#38BDF8"));
        postEsp("/api/repeater_test", ok -> {
            if (!ok) {
                tvRepeaterStatus.setText("✗ Could not reach ESP32 Wi-Fi (192.168.4.1)");
                tvRepeaterStatus.setTextColor(Color.parseColor("#EF4444"));
            }
        });
    }

    private void confirmRehearsal(int sec) {
        new AlertDialog.Builder(this)
                .setTitle("Start Deep-Sleep Rehearsal (" + (sec / 60) + " min)?")
                .setMessage("ESP32 will turn Wi-Fi OFF, drop to ~1 mA deep sleep for " + sec + "s, auto-wake via RTC, and verify Mawson <-> MX921 INFO? automatically.")
                .setPositiveButton("Start Sleep Test", (d, w) -> {
                    rehearsalEndMs = System.currentTimeMillis() + (sec * 1000L);
                    postEsp("/api/rehearsal?sec=" + sec, ok -> {
                        if (!ok) {
                            rehearsalEndMs = 0;
                            Toast.makeText(this, "Failed to send rehearsal command", Toast.LENGTH_SHORT).show();
                        }
                    });
                })
                .setNegativeButton("Cancel", null)
                .show();
    }

    private void confirmProduction() {
        new AlertDialog.Builder(this)
                .setTitle("Lock Production Mode?")
                .setMessage("This will turn ESP32 Wi-Fi permanently OFF, set daily wake to 12:00 PM Mawson Time (07:00 UTC) for 10 mins, and put Mt Henderson into Deep Sleep now.")
                .setPositiveButton("Lock & Sleep", (d, w) -> {
                    postEsp("/api/production?wake_hour_utc=7", ok -> {
                        if (ok) {
                            tvProdStatus.setText("✓ PRODUCTION LOCKED! Wi-Fi OFF. Next wake: 12:00 PM Mawson Time (07:00 UTC).");
                            tvProdStatus.setTextColor(Color.parseColor("#22C55E"));
                            Toast.makeText(this, "Production Mode Locked — Safe to leave site!", Toast.LENGTH_LONG).show();
                        } else {
                            Toast.makeText(this, "Could not reach ESP32 (192.168.4.1)", Toast.LENGTH_SHORT).show();
                        }
                    });
                })
                .setNegativeButton("Cancel", null)
                .show();
    }

    private interface BoolCb { void onResult(boolean ok); }

    private void postEsp(String path, BoolCb cb) {
        netExec.execute(() -> {
            boolean ok = false;
            HttpURLConnection conn = null;
            try {
                URL url = new URL(ESP_BASE + path);
                conn = (HttpURLConnection) url.openConnection();
                conn.setRequestMethod("POST");
                conn.setConnectTimeout(1500);
                conn.setReadTimeout(1500);
                ok = (conn.getResponseCode() == 200);
            } catch (Exception ignored) {
            } finally {
                if (conn != null) conn.disconnect();
            }
            boolean finalOk = ok;
            uiHandler.post(() -> cb.onResult(finalOk));
        });
    }

    private static String formatMawsonTime(long epochMs) {
        SimpleDateFormat fmt = new SimpleDateFormat("HH:mm:ss", Locale.US);
        fmt.setTimeZone(TimeZone.getTimeZone("GMT+05:00"));
        return fmt.format(new Date(epochMs));
    }

    // --- UI Helpers ---
    private int dp(int v) {
        return Math.round(v * getResources().getDisplayMetrics().density);
    }

    private LinearLayout makeCard(String bgHex, String borderHex) {
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        int p = dp(12);
        box.setPadding(p, p, p, p);
        GradientDrawable gd = new GradientDrawable();
        gd.setColor(Color.parseColor(bgHex));
        gd.setCornerRadius(dp(10));
        gd.setStroke(dp(1), Color.parseColor(borderHex));
        box.setBackground(gd);
        return box;
    }

    private LinearLayout makeRow() {
        LinearLayout row = new LinearLayout(this);
        row.setOrientation(LinearLayout.HORIZONTAL);
        return row;
    }

    private LinearLayout.LayoutParams rowLp(float weight) {
        return new LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, weight);
    }

    private View spaceV(int d) {
        View v = new View(this);
        v.setLayoutParams(new LinearLayout.LayoutParams(1, dp(d)));
        return v;
    }

    private View spaceH(int d) {
        View v = new View(this);
        v.setLayoutParams(new LinearLayout.LayoutParams(dp(d), 1));
        return v;
    }

    private TextView makeText(String txt, int sp, String hex, boolean bold) {
        TextView tv = new TextView(this);
        tv.setText(txt);
        tv.setTextSize(sp);
        tv.setTextColor(Color.parseColor(hex));
        if (bold) tv.setTypeface(Typeface.DEFAULT_BOLD);
        return tv;
    }

    private Button makeBtn(String label, String hex, View.OnClickListener l) {
        Button b = new Button(this);
        b.setText(label);
        b.setTextColor(Color.WHITE);
        b.setTextSize(13);
        b.setAllCaps(false);
        b.setMinHeight(dp(48));
        b.setGravity(Gravity.CENTER);
        styleBtn(b, hex);
        b.setOnClickListener(l);
        return b;
    }

    private void styleBtn(Button b, String hex) {
        GradientDrawable gd = new GradientDrawable();
        gd.setColor(Color.parseColor(hex));
        gd.setCornerRadius(dp(8));
        b.setBackground(gd);
    }

    @Override
    protected void onDestroy() {
        super.onDestroy();
        try { if (wifiCb != null && connMgr != null) connMgr.unregisterNetworkCallback(wifiCb); } catch (Exception ignored) {}
        try { if (locMgr != null) locMgr.removeUpdates(this); } catch (Exception ignored) {}
        if (toneGen != null) toneGen.release();
        netExec.shutdownNow();
    }
}
