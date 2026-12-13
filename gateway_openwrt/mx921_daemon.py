#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Mawson MX921 LoRa Repeater Bridge — OpenWrt Gateway Daemon
Target: Duinotech XC-4394 (Atheros AR9331 OpenWrt Chaos Calmer, Python 2.7 / 3 compatible)

Features:
  - Interfaces with ATmega328P LoRa bridge MCU over /dev/ttyATH0 (115200 baud).
  - TCP Serial Bridge on Port 9001 for Spectra 900Tools / PuTTY / RMENU.
  - Intercepts Hayes-style +++ / AT commands (AT+STATUS?, AT+PING, AT+AWAKE=1|0, AT+SF=9|11, AT+SCHED=HH,DUR).
  - Transparent LoRa data framing with 15ms idle-gap coalescing (<=180B payload).
  - Half-duplex collision avoidance: 25ms RX-to-TX turnaround guard & >=1,500ms background poll suppression
    around serial DATA TX/RX bursts.
  - Tracked control commands with 2,500ms attempt timeout & up to 2 automatic retries, plus lightweight PING.
  - Sleep-aware node telemetry tracking (/tmp/mx921_state.json) & command queue (/tmp/mx921_cmd_queue.json).
"""

import os
import sys
import time
import socket
import select
import struct
import json
import threading

try:
    from BaseHTTPServer import BaseHTTPRequestHandler, HTTPServer
    from SocketServer import ThreadingMixIn
except ImportError:
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from socketserver import ThreadingMixIn

import mx921_api

# Platform-specific serial import
try:
    import termios
except ImportError:
    termios = None

SERIAL_PORT = '/dev/ttyATH0'
SERIAL_BAUD_INT = 115200
TCP_BRIDGE_PORT = 9001
LOCAL_API_PORT = 9002
STATE_FILE = '/tmp/mx921_state.json'
CMD_QUEUE_FILE = '/tmp/mx921_cmd_queue.json'
LOG_MAX_ENTRIES = 50

# Protocol Constants
MX_MAGIC = b'MX'
NODE_ID_GATEWAY = 0x00
NODE_ID_MT_HENDERSON = 0x01
NODE_ID_MT_PARSONS = 0x02

PKT_TYPE_DATA       = 0x01
PKT_TYPE_CTRL       = 0x02
PKT_TYPE_ACK        = 0x03
PKT_TYPE_PING       = 0x04
PKT_TYPE_COMMISSION = 0x05

CMD_SET_SF           = 0x10
CMD_SET_LOCK         = 0x11
CMD_SET_SCHED        = 0x12
CMD_REQ_STATUS       = 0x13
CMD_REBOOT_NODE      = 0x14
CMD_SET_COMMISSION   = 0x15
CMD_SLEEP_NOW        = 0x16
CMD_REQ_REPEATER_TEST = 0x17
CMD_REHEARSAL_RESULT = 0x18

CMD_ACK_PERIODIC_BEACON = 0x00
CMD_ACK_COMMISSION_PONG = 0xFC
CMD_ACK_REHEARSAL_WAKE  = 0xFD
CMD_ACK_SLEEP_NOTICE    = 0xFE
CMD_ACK_SF_FALLBACK     = 0xFF

PWR_STATE_SCHEDULED_WINDOW   = (1 << 0)
PWR_STATE_ACTIVITY_HOLD      = (1 << 1)
PWR_STATE_MAINTENANCE_LOCK   = (1 << 2)
PWR_STATE_VEXT_ENABLED       = (1 << 3)
PWR_STATE_SF_FALLBACK_ACTIVE = (1 << 4)
PWR_STATE_COMMISSION_WIFI    = (1 << 5)

MAWSON_TZ_OFFSET_SEC         = 5 * 3600
DEFAULT_WAKE_HOUR_UTC        = 7     # 07:00 UTC = 12:00 PM Mawson Time (UTC+5)
COMMISSION_BEACON_INTERVAL_SEC = 60.0  # 1/minute background beacon when enabled on Duinotech

SHARED_SECRET = b"MWS921LK"

# Timing & Resilience Parameters
RX_TX_TURNAROUND_SEC         = 0.025  # 25 ms RX-to-TX turnaround guard (20-30 ms)
SERIAL_DATA_POLL_SUPPRESS_SEC = 1.60  # >= 1,500 ms poll suppression after any serial DATA TX/RX
HEARTBEAT_POLL_INTERVAL_SEC  = 15.0   # Periodic lightweight gateway PING when RF link is idle
HEARTBEAT_TIMEOUT_SEC        = 25     # Mark node SLEEPING / UNREACHABLE if no ACK within 25s
CTRL_ATTEMPT_TIMEOUT_SEC     = 2.5    # 2,500 ms per attempt for control / ping packets
CTRL_MAX_RETRIES             = 2      # Up to 2 automatic retries (3 attempts total) for CTRL


def crc16_ccitt(data):
    """CCITT CRC-16 (Polynomial 0x1021, init 0xFFFF)."""
    crc = 0xFFFF
    for byte in bytearray(data):
        crc ^= (byte << 8)
        for _ in range(8):
            if crc & 0x8000:
                crc = ((crc << 1) ^ 0x1021) & 0xFFFF
            else:
                crc = (crc << 1) & 0xFFFF
    return crc


def calc_auth_tag(data, secret=SHARED_SECRET):
    """32-bit keyed FNV-1a hash matching node firmware."""
    hash_val = 2166136261
    for b in bytearray(secret):
        hash_val ^= b
        hash_val = (hash_val * 16777619) & 0xFFFFFFFF
    for b in bytearray(data):
        hash_val ^= b
        hash_val = (hash_val * 16777619) & 0xFFFFFFFF
    return hash_val


class _ThreadedHTTPServer(ThreadingMixIn, HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class _LocalApiHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        return  # Keep stdout clean

    def do_GET(self):
        payload = json.dumps(mx921_api.get_state()).encode('utf-8')
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_POST(self):
        try:
            length = int(self.headers.get('content-length') or 0)
            raw = self.rfile.read(length) if length > 0 else b""
            body_text = raw.decode('utf-8', errors='replace') if raw else ""
            req = json.loads(body_text) if body_text else {}
            code, res = mx921_api.handle_post_request(req)
        except Exception as e:
            code, res = 400, {"success": False, "error": "Invalid JSON body: %s" % e}

        payload = json.dumps(res).encode('utf-8')
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


class Mx921GatewayDaemon(object):
    def __init__(self):
        self.fd = None
        self.tcp_server = None
        self.tcp_clients = []
        self.tcp_rx_buffers = {}
        self.tx_seq = 0
        self.active_node_id = NODE_ID_MT_HENDERSON
        self.current_sf = 9
        self.pending_sf_switch = None
        self.pending_cmd = None

        # RF timing & collision-avoidance trackers
        self.last_rf_rx_ts = 0.0
        self.last_rf_tx_ts = 0.0
        self.last_serial_data_ts = 0.0
        self.last_heartbeat_poll_ts = time.time()

        # Stock 900Tools 300ms Diagnostic Snapshot Cache & Coalescer
        # (900Tools sets ReceivedBytesThreshold=97, sends DIAGM=FAST/DIAG1/DIAG0, and checks within 300ms)
        self.cached_diag_payload = None
        self.cached_diag_ts = 0.0
        self.last_diag_fast_ts = 0.0
        self.last_diag_lora_poll_ts = 0.0
        self.diag_awaiting_live_reply = False

        # Field Commissioning & Deep-Sleep Rehearsal State
        self.commissioning_mode = False
        self.last_comm_beacon_ts = 0.0
        self.rehearsal_verify_node = None
        self.rehearsal_verify_deadline = 0.0
        self.rehearsal_last_mx_info = ""

        self.state = {
            "gateway": {
                "uptime_sec": 0,
                "utc_time": "",
                "mawson_time": "",
                "commissioning_mode": False,
                "lora_freq_mhz": 916.8,
                "current_sf": 9,
                "bw_khz": 125.0,
                "active_target_node": 1,
                "tcp_port": TCP_BRIDGE_PORT,
                "connected_clients": 0,
                "heartbeat_interval_sec": int(HEARTBEAT_POLL_INTERVAL_SEC),
                "heartbeat_timeout_sec": HEARTBEAT_TIMEOUT_SEC,
                "poll_suppress_ms": int(SERIAL_DATA_POLL_SUPPRESS_SEC * 1000),
                "turnaround_guard_ms": int(RX_TX_TURNAROUND_SEC * 1000),
                "last_cmd": None,
                "status": "RUNNING"
            },
            "nodes": {
                "1": {
                    "node_id": 1,
                    "name": "Mount Henderson (~13 km SSE)",
                    "last_seen_epoch": 0,
                    "last_seen_str": "Never",
                    "seconds_ago": -1,
                    "last_ack_epoch": 0,
                    "ack_seconds_ago": -1,
                    "ack_holdoff_rem_sec": 0,
                    "unreachable": True,
                    "sleeping_or_unreachable": True,
                    "power_state_raw": 0,
                    "power_state_desc": "SLEEPING / UNREACHABLE",
                    "maintenance_lock": False,
                    "prearm_stay_awake": False,
                    "commission_wifi_active": False,
                    "last_wake_mawson": "—",
                    "last_wake_drift_sec": None,
                    "scheduled_window": False,
                    "activity_hold": False,
                    "holdoff_rem_sec": 0,
                    "vext_enabled": False,
                    "sf_fallback_active": False,
                    "current_sf": 9,
                    "link": {
                        "rssi_dbm": 0.0,
                        "snr_db": 0.0,
                        "packet_count": 0,
                        "crc_errors": 0
                    },
                    "telemetry": {
                        "vbat_mv": 5000,
                        "temp_c": 21.5
                    },
                    "schedule_config": {
                        "wake_hour_utc": DEFAULT_WAKE_HOUR_UTC,
                        "duration_min": 10,
                        "holdoff_min": 10
                    }
                },
                "2": {
                    "node_id": 2,
                    "name": "Mount Parsons (Standby)",
                    "last_seen_epoch": 0,
                    "last_seen_str": "Never",
                    "seconds_ago": -1,
                    "last_ack_epoch": 0,
                    "ack_seconds_ago": -1,
                    "ack_holdoff_rem_sec": 0,
                    "unreachable": True,
                    "sleeping_or_unreachable": True,
                    "power_state_raw": 0,
                    "power_state_desc": "SLEEPING / UNREACHABLE",
                    "maintenance_lock": False,
                    "scheduled_window": False,
                    "activity_hold": False,
                    "holdoff_rem_sec": 0,
                    "vext_enabled": False,
                    "sf_fallback_active": False,
                    "current_sf": 9,
                    "link": {"rssi_dbm": 0.0, "snr_db": 0.0, "packet_count": 0, "crc_errors": 0},
                    "telemetry": {"vbat_mv": 0, "temp_c": 0.0},
                    "schedule_config": {"wake_hour_utc": 0, "duration_min": 60, "holdoff_min": 10}
                }
            },
            "command_queue": [],
            "packet_log": []
        }
        self.start_time = time.time()

    def open_serial(self):
        if not os.path.exists(SERIAL_PORT):
            print("[DAEMON] Serial port %s not found (running in mock mode)." % SERIAL_PORT)
            return

        print("[DAEMON] Opening %s at 115200 baud..." % SERIAL_PORT)
        try:
            self.fd = os.open(SERIAL_PORT, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
            if termios:
                attrs = termios.tcgetattr(self.fd)
                attrs[0] = 0  # iflag
                attrs[1] = 0  # oflag
                attrs[2] = termios.CS8 | termios.CREAD | termios.CLOCAL  # cflag
                attrs[3] = 0  # lflag
                attrs[4] = termios.B115200
                attrs[5] = termios.B115200
                termios.tcsetattr(self.fd, termios.TCSANOW, attrs)
                termios.tcflush(self.fd, termios.TCIOFLUSH)
            print("[DAEMON] Serial port %s initialized." % SERIAL_PORT)
        except Exception as e:
            print("[DAEMON] Error opening serial port: %s" % e)
            self.fd = None

    def start_tcp_server(self):
        print("[DAEMON] Starting TCP Serial Bridge on 0.0.0.0:%d..." % TCP_BRIDGE_PORT)
        self.tcp_server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.tcp_server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.tcp_server.bind(('0.0.0.0', TCP_BRIDGE_PORT))
        self.tcp_server.listen(8)
        self.tcp_server.setblocking(0)
        print("[DAEMON] TCP Serial Bridge ready.")

    def update_node_sleep_state(self, node, now):
        last_seen = node.get("last_seen_epoch", 0)
        last_ack = node.get("last_ack_epoch", 0)

        if last_seen > 0:
            node["seconds_ago"] = max(0, int(now - last_seen))
        else:
            node["seconds_ago"] = -1

        if last_ack > 0:
            node["ack_seconds_ago"] = max(0, int(now - last_ack))
        else:
            node["ack_seconds_ago"] = -1

        # Dynamically decay activity holdoff countdown between ACKs
        if node.get("activity_hold") and not node.get("maintenance_lock") and last_ack > 0:
            base_hold = node.get("ack_holdoff_rem_sec", node.get("holdoff_rem_sec", 0))
            live_hold = max(0, int(base_hold - max(0.0, now - last_ack)))
            node["holdoff_rem_sec"] = live_hold
            if live_hold <= 0:
                node["activity_hold"] = False

        # Sleep-Aware Guard Conditions:
        # 1) Node never seen or explicitly flagged unreachable (sleep notice / command timeout)
        # 2) No ACK (and no valid LoRa traffic) received within HEARTBEAT_TIMEOUT_SEC
        # 3) Last ACK / live countdown reached Holdoff == 0 without Stay Awake lock or Scheduled Window
        heartbeat_stale = (
            last_seen <= 0 or
            (
                (node["ack_seconds_ago"] < 0 or node["ack_seconds_ago"] > HEARTBEAT_TIMEOUT_SEC) and
                (node["seconds_ago"] < 0 or node["seconds_ago"] > HEARTBEAT_TIMEOUT_SEC)
            )
        )
        holdoff_expired_without_lock = (
            last_ack > 0 and
            not node.get("maintenance_lock") and
            not node.get("scheduled_window") and
            node.get("holdoff_rem_sec", 0) <= 0
        )

        is_unreachable = bool(
            node.get("unreachable", False) or
            heartbeat_stale or
            holdoff_expired_without_lock
        )
        node["sleeping_or_unreachable"] = is_unreachable

        if is_unreachable:
            node["power_state_desc"] = "SLEEPING / UNREACHABLE"
            node["vext_enabled"] = False
        elif node.get("maintenance_lock"):
            node["power_state_desc"] = "MAINTENANCE LOCK"
        elif node.get("activity_hold") and node.get("holdoff_rem_sec", 0) > 0:
            rem_m = node["holdoff_rem_sec"] // 60
            rem_s = node["holdoff_rem_sec"] % 60
            node["power_state_desc"] = "AWAKE - IDLE HOLD (%02d:%02d)" % (rem_m, rem_s)
        elif node.get("scheduled_window"):
            node["power_state_desc"] = "AWAKE - SCHEDULED"
        else:
            node["sleeping_or_unreachable"] = True
            node["power_state_desc"] = "SLEEPING / UNREACHABLE"
            node["vext_enabled"] = False

    def save_state(self):
        now = time.time()
        self.state["gateway"]["uptime_sec"] = int(now - self.start_time)
        self.state["gateway"]["utc_time"] = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(now))
        self.state["gateway"]["mawson_time"] = time.strftime("%Y-%m-%d %H:%M:%S Mawson (UTC+5)", time.gmtime(now + MAWSON_TZ_OFFSET_SEC))
        self.state["gateway"]["commissioning_mode"] = self.commissioning_mode
        self.state["gateway"]["connected_clients"] = len(self.tcp_clients)
        self.state["gateway"]["current_sf"] = self.current_sf
        self.state["gateway"]["active_target_node"] = self.active_node_id
        menu_active = mx921_api._is_menu_session_active()
        self.state["gateway"]["menu_active"] = menu_active
        self.state["gateway"]["menu_prompt"] = mx921_api._MENU_SESSION.get("prompt_kind") if menu_active else None

        if self.pending_cmd and self.state["gateway"].get("last_cmd"):
            last_cmd = self.state["gateway"]["last_cmd"]
            if last_cmd.get("status") == "pending":
                last_cmd["elapsed_ms"] = max(0, int((now - self.pending_cmd["started_ts"]) * 1000))
                last_cmd["attempt_elapsed_ms"] = min(
                    int(CTRL_ATTEMPT_TIMEOUT_SEC * 1000),
                    max(0, int((now - self.pending_cmd["attempt_start_ts"]) * 1000))
                )

        for _, node in self.state["nodes"].items():
            self.update_node_sleep_state(node, now)

        tmp_file = STATE_FILE + ".tmp"
        try:
            with open(tmp_file, 'w') as f:
                json.dump(self.state, f, indent=2)
            os.rename(tmp_file, STATE_FILE)
        except Exception as e:
            print("[DAEMON] Failed writing state file: %s" % e)

    def log_packet(self, direction, hex_data, summary, rssi=None, snr=None):
        entry = {
            "time": time.strftime("%H:%M:%S", time.gmtime()),
            "dir": direction,
            "hex": hex_data[:48] + ("..." if len(hex_data) > 48 else ""),
            "len": len(hex_data) // 2,
            "summary": summary,
            "sf": self.current_sf
        }
        if rssi is not None:
            entry["rssi"] = float(rssi)
        if snr is not None:
            entry["snr"] = float(snr)

        self.state["packet_log"].insert(0, entry)
        self.state["packet_log"] = self.state["packet_log"][:LOG_MAX_ENTRIES]

    def wait_rx_tx_turnaround(self):
        """Enforce 25 ms RX-to-TX turnaround guard before switching SX1276 to TX."""
        now = time.time()
        if self.last_rf_rx_ts > 0:
            since_rx = now - self.last_rf_rx_ts
            if 0.0 <= since_rx < RX_TX_TURNAROUND_SEC:
                time.sleep(RX_TX_TURNAROUND_SEC - since_rx)

    def send_raw_lora(self, payload_bytes, summary="", tx_prefix="+TX"):
        self.wait_rx_tx_turnaround()
        hex_data = "".join(["%02X" % (b if isinstance(b, int) else ord(b)) for b in payload_bytes])
        cmd = "%s:%s\r\n" % (tx_prefix, hex_data)
        if self.fd is not None:
            try:
                os.write(self.fd, cmd.encode('ascii') if sys.version_info[0] >= 3 else cmd)
                self.last_rf_tx_ts = time.time()
                self.log_packet("TX", hex_data, summary)
            except Exception as e:
                print("[DAEMON] Serial TX Error: %s" % e)
        else:
            self.last_rf_tx_ts = time.time()
            self.log_packet("TX(mock)", hex_data, summary)

    def send_wake_packet(self, node_id=None, summary=""):
        if node_id is None:
            node_id = self.active_node_id
        self.tx_seq = (self.tx_seq + 1) & 0xFFFF
        hdr = struct.pack('<2sBBHB', MX_MAGIC, node_id, PKT_TYPE_PING, self.tx_seq, 0)
        crc = crc16_ccitt(hdr)
        full_packet = hdr + struct.pack('<H', crc)
        self.send_raw_lora(
            full_packet,
            summary or ("WAKE_ON_LORA (300 sym) -> Node %d (SF%d)" % (node_id, self.current_sf)),
            tx_prefix="+WAKE"
        )

    def send_mcu_cmd(self, cmd_str):
        if self.fd is not None:
            try:
                line = cmd_str.strip() + "\r\n"
                os.write(self.fd, line.encode('ascii') if sys.version_info[0] >= 3 else line)
                print("[DAEMON] Sent MCU CMD: %s" % cmd_str)
            except Exception as e:
                print("[DAEMON] Error writing MCU CMD: %s" % e)

    def send_ping_packet(self, node_id=None, summary=""):
        if node_id is None:
            node_id = self.active_node_id
        self.tx_seq = (self.tx_seq + 1) & 0xFFFF
        hdr = struct.pack('<2sBBHB', MX_MAGIC, node_id, PKT_TYPE_PING, self.tx_seq, 0)
        crc = crc16_ccitt(hdr)
        full_packet = hdr + struct.pack('<H', crc)
        self.send_raw_lora(full_packet, summary or ("PING #%d -> Node %d (SF%d)" % (self.tx_seq, node_id, self.current_sf)))

    def send_control_packet(self, node_id, cmd_id, p1=0, p2=0, p3=0, summary=""):
        self.tx_seq = (self.tx_seq + 1) & 0xFFFF
        hdr = struct.pack('<2sBBHB', MX_MAGIC, node_id, PKT_TYPE_CTRL, self.tx_seq, 0)

        epoch_utc = int(time.time())
        ctrl_body = struct.pack('<BBBBI', cmd_id, p1, p2, p3, epoch_utc)
        auth_tag_val = calc_auth_tag(ctrl_body, SHARED_SECRET)
        auth_tag_bytes = struct.pack('<I', auth_tag_val)

        packet_body = hdr + ctrl_body + auth_tag_bytes
        crc = crc16_ccitt(packet_body)
        full_packet = packet_body + struct.pack('<H', crc)

        self.send_raw_lora(full_packet, summary or ("CTRL CMD=0x%02X -> Node %d" % (cmd_id, node_id)))

    def send_data_packet(self, data_bytes, node_id=None):
        if not data_bytes:
            return
        if node_id is None:
            node_id = self.active_node_id

        self.last_serial_data_ts = time.time()

        # Chunk into max 180 byte frames
        chunk_size = 180
        total_chunks = (len(data_bytes) + chunk_size - 1) // chunk_size
        for idx, i in enumerate(range(0, len(data_bytes), chunk_size)):
            chunk = data_bytes[i:i + chunk_size]
            self.tx_seq = (self.tx_seq + 1) & 0xFFFF
            hdr = struct.pack('<2sBBHB', MX_MAGIC, node_id, PKT_TYPE_DATA, self.tx_seq, 0)
            packet_body = hdr + chunk
            crc = crc16_ccitt(packet_body)
            full_packet = packet_body + struct.pack('<H', crc)

            summary = "DATA len=%d -> Node %d (Transparent RS-232)" % (len(chunk), node_id)
            self.send_raw_lora(full_packet, summary)
            self.last_serial_data_ts = time.time()

            # Pace multi-chunk TX so ATmega328P (64B UART RX FIFO) completes blocking LoRa TX
            if idx + 1 < total_chunks:
                airtime_guard = 0.35 if self.current_sf == 9 else 1.20
                time.sleep(airtime_guard + RX_TX_TURNAROUND_SEC)

    def _transmit_tracked_cmd(self, cmd):
        attempt = cmd["attempt"]
        max_attempts = cmd["max_attempts"]
        suffix = " (attempt %d/%d)" % (attempt, max_attempts) if max_attempts > 1 else ""
        if cmd["pkt_kind"] == "wake":
            self.send_wake_packet(
                cmd["node_id"],
                summary=(cmd["summary"] + suffix)
            )
        elif cmd["pkt_kind"] == "ping":
            self.send_ping_packet(
                cmd["node_id"],
                summary=(cmd["summary"] + suffix)
            )
        else:
            self.send_control_packet(
                cmd["node_id"],
                cmd["cmd_id"],
                p1=cmd["p1"],
                p2=cmd["p2"],
                p3=cmd["p3"],
                summary=(cmd["summary"] + suffix)
            )

    def start_tracked_command(self, req_id, action, node_id, pkt_kind, cmd_id=0,
                              p1=0, p2=0, p3=0, max_retries=CTRL_MAX_RETRIES,
                              summary="", meta=None, timeout_sec=None):
        now = time.time()
        max_attempts = 1 + int(max_retries)
        eff_timeout = float(timeout_sec) if timeout_sec is not None else CTRL_ATTEMPT_TIMEOUT_SEC
        cmd = {
            "id": req_id,
            "action": action,
            "node_id": int(node_id),
            "pkt_kind": pkt_kind,
            "cmd_id": cmd_id,
            "expected_ack": PKT_TYPE_PING if pkt_kind in ("ping", "wake") else cmd_id,
            "p1": int(p1),
            "p2": int(p2),
            "p3": int(p3),
            "attempt": 1,
            "max_attempts": max_attempts,
            "timeout_sec": eff_timeout,
            "started_ts": now,
            "attempt_start_ts": now,
            "summary": summary or ("%s -> Node %d" % (action, node_id)),
            "meta": meta or {}
        }
        self.pending_cmd = cmd
        self.state["gateway"]["last_cmd"] = {
            "id": req_id,
            "action": action,
            "node_id": int(node_id),
            "status": "pending",
            "attempt": 1,
            "max_attempts": max_attempts,
            "timeout_ms": int(eff_timeout * 1000),
            "started_epoch": now,
            "elapsed_ms": 0,
            "attempt_elapsed_ms": 0,
            "rtt_ms": None,
            "error": None,
            "message": "Transmitting %s (attempt 1/%d)..." % (action, max_attempts)
        }
        self._transmit_tracked_cmd(cmd)
        self.save_state()

    def initiate_sf_switch(self, target_sf, node_id=None, req_id=None):
        if target_sf not in (9, 11):
            return False
        if node_id is None:
            node_id = self.active_node_id
        if req_id is None:
            req_id = int(time.time() * 1000)

        print("[DAEMON] Initiating synchronized SF switch to SF%d for Node %d..." % (target_sf, node_id))
        self.pending_sf_switch = {
            "target_sf": target_sf,
            "node_id": int(node_id),
            "start_time": time.time(),
            "req_id": req_id
        }
        self.start_tracked_command(
            req_id=req_id,
            action="set_sf",
            node_id=node_id,
            pkt_kind="ctrl",
            cmd_id=CMD_SET_SF,
            p1=target_sf,
            max_retries=CTRL_MAX_RETRIES,
            summary="CMD_SET_SF (target SF%d) -> Node %d" % (target_sf, node_id),
            meta={"target_sf": target_sf}
        )
        return True

    def process_pending_cmd_timeouts(self, now):
        if not self.pending_cmd:
            return

        cmd = self.pending_cmd
        attempt_elapsed = now - cmd["attempt_start_ts"]

        # Backward-compatibility for manual Ping Node: if an older Heltec firmware
        # does not yet handle PKT_TYPE_PING (0x04), follow up once at 0.85s with
        # CMD_REQ_STATUS (0x13) inside the same 2,500ms timeout window.
        if (cmd["pkt_kind"] == "ping" and attempt_elapsed >= 0.85 and
                not cmd.get("compat_status_sent")):
            cmd["compat_status_sent"] = True
            self.send_control_packet(
                cmd["node_id"],
                CMD_REQ_STATUS,
                summary="PING_STATUS_FALLBACK -> Node %d (SF%d)" % (cmd["node_id"], self.current_sf)
            )

        eff_timeout = cmd.get("timeout_sec", CTRL_ATTEMPT_TIMEOUT_SEC)
        if attempt_elapsed < eff_timeout:
            return

        if cmd["attempt"] < cmd["max_attempts"]:
            cmd["attempt"] += 1
            cmd["attempt_start_ts"] = now
            print("[DAEMON] Retry %d/%d for %s -> Node %d (no ACK in %.1fs)" % (
                cmd["attempt"] - 1, cmd["max_attempts"] - 1,
                cmd["action"], cmd["node_id"], CTRL_ATTEMPT_TIMEOUT_SEC
            ))
            last_cmd = self.state["gateway"].get("last_cmd")
            if last_cmd and last_cmd.get("id") == cmd["id"]:
                last_cmd["attempt"] = cmd["attempt"]
                last_cmd["attempt_elapsed_ms"] = 0
                last_cmd["elapsed_ms"] = int((now - cmd["started_ts"]) * 1000)
                last_cmd["message"] = "No ACK — retrying (%d/%d)..." % (cmd["attempt"], cmd["max_attempts"])
            self._transmit_tracked_cmd(cmd)
            self.save_state()
        else:
            total_ms = int((now - cmd["started_ts"]) * 1000)
            print("[DAEMON] TIMEOUT — NO REPLY for %s -> Node %d after %d attempt(s) (%d ms)" % (
                cmd["action"], cmd["node_id"], cmd["max_attempts"], total_ms
            ))
            if self.pending_sf_switch and self.pending_sf_switch.get("node_id") == cmd["node_id"]:
                self.pending_sf_switch = None

            node_str = str(cmd["node_id"])
            if node_str in self.state["nodes"]:
                self.state["nodes"][node_str]["unreachable"] = True

            self.log_packet(
                "ERR",
                "",
                "TIMEOUT — NO REPLY: %s -> Node %d (%d/%d attempts)" % (
                    cmd["action"], cmd["node_id"], cmd["attempt"], cmd["max_attempts"]
                )
            )
            self.state["gateway"]["last_cmd"] = {
                "id": cmd["id"],
                "action": cmd["action"],
                "node_id": cmd["node_id"],
                "status": "timeout",
                "attempt": cmd["attempt"],
                "max_attempts": cmd["max_attempts"],
                "timeout_ms": int(CTRL_ATTEMPT_TIMEOUT_SEC * 1000),
                "started_epoch": cmd["started_ts"],
                "elapsed_ms": total_ms,
                "attempt_elapsed_ms": int(CTRL_ATTEMPT_TIMEOUT_SEC * 1000),
                "rtt_ms": None,
                "error": "TIMEOUT — NO REPLY",
                "message": "TIMEOUT — NO REPLY from Node %d on SF%d" % (cmd["node_id"], self.current_sf)
            }
            self.pending_cmd = None
            self.save_state()

    def send_commissioning_beacon(self, node_id=None, is_reply=False):
        """Send Commissioning beacon (1/min) or immediate reply (flags=1) carrying Mawson's RX RSSI/SNR + UTC epoch."""
        if node_id is None:
            node_id = self.active_node_id
        node = self.state["nodes"].get(str(node_id))
        now = time.time()
        gw_rssi_x10 = -32768
        gw_snr_x10 = 0
        gw_age_s = 0xFFFF
        if node and node.get("last_seen_epoch", 0) > 0:
            age = max(0, int(now - node["last_seen_epoch"]))
            gw_age_s = min(age, 65534)
            gw_rssi_x10 = int(round(node["link"].get("rssi_dbm", -120.0) * 10.0))
            gw_snr_x10 = int(round(node["link"].get("snr_db", 0.0) * 10.0))
        self.tx_seq = (self.tx_seq + 1) & 0xFFFF
        hdr_flags = 1 if is_reply else 0
        hdr = struct.pack('<2sBBHB', MX_MAGIC, node_id, PKT_TYPE_COMMISSION, self.tx_seq, hdr_flags)
        payload = struct.pack('<hhHI', gw_rssi_x10, gw_snr_x10, gw_age_s, int(now))
        body = hdr + payload
        crc = crc16_ccitt(body)
        pkt = body + struct.pack('<H', crc)
        tag = "COMM_REPLY" if is_reply else "COMM_BEACON"
        self.send_raw_lora(pkt, summary="%s #%d -> Node %d (Mawson RX %.1f dBm)" % (
            tag, self.tx_seq, node_id, gw_rssi_x10 / 10.0 if gw_rssi_x10 > -30000 else -120.0
        ))

    def maybe_send_background_heartbeat(self, now):
        """
        Send periodic lightweight PING (or 1.25s Field Commissioning beacons when enabled),
        strictly suppressed for >= 1,500 ms after any serial DATA TX or RX activity so
        multi-chunk RMENU / 900Tools bursts cannot collide in mid-air with gateway polls.
        """
        # Check rehearsal MX921 verification timeout
        if self.rehearsal_verify_node is not None and now >= self.rehearsal_verify_deadline:
            nid = self.rehearsal_verify_node
            self.rehearsal_verify_node = None
            print("[DAEMON] Rehearsal MX921 INFO? timed out -> sending FAIL to Node %d" % nid)
            self.send_control_packet(nid, CMD_REHEARSAL_RESULT, p1=0, summary="REHEARSAL_FAIL -> Node %d" % nid)

        if self.pending_cmd is not None or self.pending_sf_switch is not None:
            return

        # Suppress if any TCP client has pending outgoing serial bytes
        for buf in self.tcp_rx_buffers.values():
            if buf:
                return

        # Suppress for >= 1,500 ms after any serial DATA TX or RX activity
        if self.last_serial_data_ts > 0 and (now - self.last_serial_data_ts) < SERIAL_DATA_POLL_SUPPRESS_SEC:
            return

        # Latching Field Commissioning Mode: continuous ~1 Hz beacons until operator turns it OFF
        if self.commissioning_mode:
            if (now - self.last_comm_beacon_ts) >= COMMISSION_BEACON_INTERVAL_SEC:
                self.last_comm_beacon_ts = now
                self.last_heartbeat_poll_ts = now
                self.send_commissioning_beacon(self.active_node_id)
            return

        if (now - self.last_heartbeat_poll_ts) < HEARTBEAT_POLL_INTERVAL_SEC:
            return

        # Do NOT transmit background HEARTBEAT_PING while node is in deep sleep
        # (prevents accidental Wake-on-LoRa triggers; node sends an immediate ACK on wake)
        active_node = self.state["nodes"].get(str(self.active_node_id))
        if active_node and active_node.get("sleeping_or_unreachable"):
            self.last_heartbeat_poll_ts = now
            return

        self.last_heartbeat_poll_ts = now
        self.send_ping_packet(
            self.active_node_id,
            summary="HEARTBEAT_PING -> Node %d (SF%d)" % (self.active_node_id, self.current_sf)
        )

    def handle_incoming_lora(self, rssi, snr, length, hex_str):
        now = time.time()
        self.last_rf_rx_ts = now

        if len(hex_str) % 2 != 0:
            return
        try:
            raw = bytearray.fromhex(hex_str)
        except Exception:
            return

        if len(raw) < 9:  # Min: Header(7) + CRC(2)
            return

        if raw[0] != 0x4D or raw[1] != 0x58:  # 'M', 'X'
            return

        # CRC verification
        body = raw[:-2]
        expected_crc = struct.unpack('<H', bytes(raw[-2:]))[0]
        calc_crc = crc16_ccitt(body)

        node_id = raw[2]
        pkt_type = raw[3]
        seq = struct.unpack('<H', bytes(raw[4:6]))[0]
        flags = raw[6]

        node_str = str(node_id)
        if node_str not in self.state["nodes"]:
            return

        node = self.state["nodes"][node_str]
        node["link"]["packet_count"] += 1
        node["link"]["rssi_dbm"] = float(rssi)
        node["link"]["snr_db"] = float(snr)

        if expected_crc != calc_crc:
            node["link"]["crc_errors"] += 1
            self.log_packet("RX", hex_str, "CRC ERROR (Calc 0x%04X != Exp 0x%04X)" % (calc_crc, expected_crc), rssi, snr)
            return

        payload = bytes(raw[7:-2])
        now_int = int(now)
        was_sleeping = bool(node.get("sleeping_or_unreachable", True))
        node["last_seen_epoch"] = now_int
        node["last_seen_str"] = time.strftime("%Y-%m-%d %H:%M:%S Mawson", time.gmtime(now_int + MAWSON_TZ_OFFSET_SEC))
        node["power_state_raw"] = flags
        node["unreachable"] = False
        node["commission_wifi_active"] = bool(flags & PWR_STATE_COMMISSION_WIFI)

        if was_sleeping and pkt_type != PKT_TYPE_DATA:
            mawson_tm = time.gmtime(now_int + MAWSON_TZ_OFFSET_SEC)
            node["last_wake_mawson"] = time.strftime("%Y-%m-%d %H:%M:%S", mawson_tm)
            sched_hr_mawson = (node["schedule_config"]["wake_hour_utc"] + 5) % 24
            actual_sec = mawson_tm.tm_hour * 3600 + mawson_tm.tm_min * 60 + mawson_tm.tm_sec
            target_sec = sched_hr_mawson * 3600
            drift = actual_sec - target_sec
            if drift > 43200:
                drift -= 86400
            elif drift < -43200:
                drift += 86400
            node["last_wake_drift_sec"] = drift

        node["scheduled_window"] = bool(flags & PWR_STATE_SCHEDULED_WINDOW)
        node["activity_hold"] = bool(flags & PWR_STATE_ACTIVITY_HOLD)
        node["maintenance_lock"] = bool(flags & PWR_STATE_MAINTENANCE_LOCK)
        node["vext_enabled"] = bool(flags & PWR_STATE_VEXT_ENABLED)
        node["sf_fallback_active"] = bool(flags & PWR_STATE_SF_FALLBACK_ACTIVE)

        summary = "Node %d Type=0x%02X Seq=%d" % (node_id, pkt_type, seq)

        if pkt_type == PKT_TYPE_COMMISSION:
            # Phone-initiated commissioning ping from Node -> immediately reply with Mawson's RX RSSI/SNR!
            self.last_heartbeat_poll_ts = now
            summary = "PHONE_PING #%d from Node %d (Mawson RX %.1f dBm, SNR %.1f dB)" % (
                seq, node_id, float(rssi), float(snr)
            )
            self.send_commissioning_beacon(node_id, is_reply=True)

        elif pkt_type == PKT_TYPE_DATA:
            # Record serial DATA RX timestamp so background heartbeat polls stay suppressed >= 1,500 ms
            self.last_serial_data_ts = now
            # Also extend heartbeat poll timer so we never poll right after a burst
            self.last_heartbeat_poll_ts = now
            summary = "DATA from Node %d: %d bytes (transparent serial)" % (node_id, len(payload))
            if payload.lstrip().startswith(b"DG,"):
                # Stock 900Tools requires ReceivedBytesThreshold>=97 AND Split(',').Length > 18
                # (expecting >=2 back-to-back 18-field DG lines from a 300ms 10Hz burst).
                # Duplicating the single fresh 95-byte DG line (190B, 35 fields) satisfies both checks!
                single_dg = payload.strip() + b"\r\n"
                self.cached_diag_payload = single_dg + single_dg
                self.cached_diag_ts = now
                if (now - self.last_diag_fast_ts) <= 3.5:
                    if self.diag_awaiting_live_reply:
                        # Cold-cache first click: deliver the 190-byte 2-line DG payload immediately (~420ms < 3000ms CommTimer)
                        self.diag_awaiting_live_reply = False
                        self.broadcast_to_tcp_clients(self.cached_diag_payload)
                else:
                    self.broadcast_to_tcp_clients(payload)
            elif payload.strip() == b"\x1b[2J" and (now - self.last_diag_fast_ts) <= 3.5:
                # Suppress MX921's 4-byte ANSI clear-screen echo from local DIAG0 quench during 900Tools diagnostics
                pass
            else:
                # Check if this DATA packet completes an automated Mawson->Hendo->MX921 rehearsal check
                if self.rehearsal_verify_node == node_id and b"MX921" in payload:
                    self.rehearsal_verify_node = None
                    self.rehearsal_last_mx_info = payload.decode('ascii', errors='replace').strip()
                    print("[DAEMON] Automated MX921 round-trip PASSED: %s" % self.rehearsal_last_mx_info)
                    self.send_control_packet(
                        node_id,
                        CMD_REHEARSAL_RESULT,
                        p1=1,
                        summary="REHEARSAL_PASS -> Node %d (%s)" % (node_id, self.rehearsal_last_mx_info[:24])
                    )
                self.broadcast_to_tcp_clients(payload)

        elif pkt_type == PKT_TYPE_ACK:
            self.last_heartbeat_poll_ts = now
            if len(payload) >= 14:
                cmd_ack, status_code, current_sf, ack_flags, holdoff_rem, vbat, temp_x10, epoch_utc = struct.unpack('<BBBBHHhI', payload[:14])
                node["last_ack_epoch"] = now_int
                node["ack_holdoff_rem_sec"] = holdoff_rem
                node["current_sf"] = current_sf
                node["holdoff_rem_sec"] = holdoff_rem
                node["telemetry"]["vbat_mv"] = vbat
                node["telemetry"]["temp_c"] = temp_x10 / 10.0

                if cmd_ack == CMD_ACK_SLEEP_NOTICE:
                    node["unreachable"] = True
                    node["activity_hold"] = False
                    node["scheduled_window"] = False
                    node["vext_enabled"] = False
                    node["holdoff_rem_sec"] = 0
                    summary = "SLEEP_ACK #%d: Node %d entering deep sleep (next wake %02d:00 Mawson)" % (
                        seq, node_id, (node["schedule_config"]["wake_hour_utc"] + 5) % 24
                    )
                elif cmd_ack == CMD_ACK_COMMISSION_PONG:
                    summary = "COMM_PONG #%d: SF%d, RSSI %.1f dBm, SNR %.1f dB" % (
                        seq, current_sf, float(rssi), float(snr)
                    )
                elif cmd_ack == CMD_ACK_REHEARSAL_WAKE:
                    summary = "REHEARSAL_WAKE #%d: Node %d requesting Mawson MX921 INFO? check" % (seq, node_id)
                    print("[DAEMON] Node %d requested automated MX921 INFO? round-trip verification!" % node_id)
                    self.rehearsal_verify_node = node_id
                    self.rehearsal_verify_deadline = now + 4.0
                    self.send_data_packet(b"INFO?\r", node_id)
                else:
                    summary = "ACK #%d: cmd=0x%02X, SF%d, Holdoff=%ds, %dmV, %.1fC" % (
                        seq, cmd_ack, current_sf, holdoff_rem, vbat, node["telemetry"]["temp_c"]
                    )

                # Pre-Arm "Stay On at Hendo": if armed while sleeping, lock awake immediately on first wake ACK!
                if (cmd_ack != CMD_ACK_SLEEP_NOTICE and
                    node.get("prearm_stay_awake") and
                    not node.get("maintenance_lock") and
                    self.pending_cmd is None):
                    print("[DAEMON] Pre-Armed Stay-On triggered for Node %d! Locking awake..." % node_id)
                    self.start_tracked_command(
                        req_id=int(now * 1000),
                        action="set_maintenance_lock",
                        node_id=node_id,
                        pkt_kind="ctrl",
                        cmd_id=CMD_SET_LOCK,
                        p1=1,
                        max_retries=CTRL_MAX_RETRIES,
                        summary="PREARM_LOCK: StayAwake=1 -> Node %d" % node_id,
                        meta={"enabled": True}
                    )

                # Resolve pending SF switch if matching
                if self.pending_sf_switch and self.pending_sf_switch["node_id"] == node_id and cmd_ack == CMD_SET_SF:
                    target_sf = self.pending_sf_switch["target_sf"]
                    print("[DAEMON] Node %d confirmed SF switch to SF%d! Switching local MCU..." % (node_id, target_sf))
                    self.send_mcu_cmd("+SF:%d" % target_sf)
                    self.current_sf = target_sf
                    self.pending_sf_switch = None
                    # Send confirmation ping at new SF after short turnaround so node clears 60s fallback watchdog
                    time.sleep(0.08)
                    self.send_control_packet(
                        node_id,
                        CMD_REQ_STATUS,
                        summary="CONFIRM_SF%d_PING -> Node %d" % (target_sf, node_id)
                    )

                # Resolve tracked control / ping command if matching
                if self.pending_cmd and self.pending_cmd["node_id"] == node_id:
                    pcmd = self.pending_cmd
                    ping_matched = (
                        pcmd["pkt_kind"] in ("ping", "wake") and
                        cmd_ack in (PKT_TYPE_PING, CMD_ACK_PERIODIC_BEACON, CMD_REQ_STATUS)
                    )
                    ctrl_matched = (pcmd["pkt_kind"] == "ctrl" and cmd_ack == pcmd["expected_ack"])
                    if ping_matched or ctrl_matched:
                        rtt_ms = max(1, int((now - pcmd["attempt_start_ts"]) * 1000))
                        total_ms = max(1, int((now - pcmd["started_ts"]) * 1000))
                        meta = pcmd.get("meta") or {}
                        if pcmd["action"] == "set_schedule":
                            node["schedule_config"]["wake_hour_utc"] = meta.get("wake_hour_utc", node["schedule_config"]["wake_hour_utc"])
                            node["schedule_config"]["duration_min"] = meta.get("duration_min", node["schedule_config"]["duration_min"])
                            node["schedule_config"]["holdoff_min"] = meta.get("holdoff_min", node["schedule_config"]["holdoff_min"])

                        self.state["gateway"]["last_cmd"] = {
                            "id": pcmd["id"],
                            "action": pcmd["action"],
                            "node_id": node_id,
                            "status": "ack",
                            "attempt": pcmd["attempt"],
                            "max_attempts": pcmd["max_attempts"],
                            "timeout_ms": int(CTRL_ATTEMPT_TIMEOUT_SEC * 1000),
                            "started_epoch": pcmd["started_ts"],
                            "elapsed_ms": total_ms,
                            "attempt_elapsed_ms": rtt_ms,
                            "rtt_ms": rtt_ms,
                            "sf": current_sf,
                            "rssi_dbm": float(rssi),
                            "snr_db": float(snr),
                            "error": None,
                            "message": "PONG / ACK from Node %d on SF%d (%d ms)" % (node_id, current_sf, rtt_ms)
                        }
                        self.pending_cmd = None

        self.log_packet("RX", hex_str, summary, rssi, snr)
        self.save_state()

    def broadcast_to_tcp_clients(self, data):
        disconnected = []
        for client in self.tcp_clients:
            try:
                client.sendall(data)
            except Exception:
                disconnected.append(client)
        for d in disconnected:
            self.remove_tcp_client(d)

    def remove_tcp_client(self, client):
        if client in self.tcp_clients:
            self.tcp_clients.remove(client)
        if client in self.tcp_rx_buffers:
            del self.tcp_rx_buffers[client]
        try:
            client.close()
        except Exception:
            pass
        print("[DAEMON] TCP Client disconnected. Active clients: %d" % len(self.tcp_clients))

    def handle_at_command(self, client, cmd_line):
        cmd = cmd_line.strip()
        cmd_upper = cmd.upper()
        print("[DAEMON] Intercepted AT Command: %s" % cmd)

        if cmd_upper == "AT" or cmd_upper == "+++":
            client.sendall(b"OK\r\n")
            return

        node = self.state["nodes"].get(str(self.active_node_id), {})

        if cmd_upper == "AT+STATUS?":
            resp = (
                "\r\n+STATUS: NODE %d (%s)\r\n"
                "STATE: %s\r\n"
                "LINK: SF%d | RSSI: %.1f dBm | SNR: %.1f dB\r\n"
                "SUPPLY: %d mV | TEMP: %.1f C\r\n"
                "SCHED: WAKE %02d:00 UTC | DUR: %dm | HOLDOFF: %dm (REM: %ds)\r\n"
                "MAINT_LOCK: %s | FALLBACK: %s\r\n"
                "OK\r\n"
            ) % (
                self.active_node_id,
                node.get("name", "Unknown"),
                node.get("power_state_desc", "SLEEPING / UNREACHABLE"),
                node.get("current_sf", self.current_sf),
                node.get("link", {}).get("rssi_dbm", 0.0),
                node.get("link", {}).get("snr_db", 0.0),
                node.get("telemetry", {}).get("vbat_mv", 0),
                node.get("telemetry", {}).get("temp_c", 0.0),
                node.get("schedule_config", {}).get("wake_hour_utc", 0),
                node.get("schedule_config", {}).get("duration_min", 60),
                node.get("schedule_config", {}).get("holdoff_min", 10),
                node.get("holdoff_rem_sec", 0),
                "ENABLED" if node.get("maintenance_lock") else "DISABLED",
                "ACTIVE (TRIAL)" if node.get("sf_fallback_active") else "INACTIVE"
            )
            client.sendall(resp.encode('utf-8'))

        elif cmd_upper == "AT+PING":
            req_id = int(time.time() * 1000)
            self.pending_sf_switch = None
            self.start_tracked_command(
                req_id=req_id,
                action="ping_node",
                node_id=self.active_node_id,
                pkt_kind="ping",
                max_retries=0,
                summary="AT+PING -> Node %d" % self.active_node_id
            )
            client.sendall(b"OK: PING_SENT\r\n")

        elif cmd_upper.startswith("AT+AWAKE="):
            val = cmd_upper[9:].strip()
            lock = (val == "1")
            req_id = int(time.time() * 1000)
            self.start_tracked_command(
                req_id=req_id,
                action="set_maintenance_lock",
                node_id=self.active_node_id,
                pkt_kind="ctrl",
                cmd_id=CMD_SET_LOCK,
                p1=(1 if lock else 0),
                max_retries=CTRL_MAX_RETRIES,
                summary="AT+AWAKE=%d -> Node %d" % (1 if lock else 0, self.active_node_id),
                meta={"enabled": lock}
            )
            client.sendall(b"OK: STAY_AWAKE_REQ=" + (b"1" if lock else b"0") + b"\r\n")

        elif cmd_upper.startswith("AT+SF="):
            val = cmd_upper[6:].strip()
            if val in ("9", "11"):
                target_sf = int(val)
                success = self.initiate_sf_switch(target_sf, self.active_node_id)
                if success:
                    client.sendall(b"OK: SWITCHING_TO_SF" + val.encode('ascii') + b"\r\n")
                else:
                    client.sendall(b"ERROR: SF_SWITCH_BUSY\r\n")
            else:
                client.sendall(b"ERROR: INVALID_SF (Use 9 or 11)\r\n")

        elif cmd_upper.startswith("AT+SCHED="):
            parts = cmd_upper[9:].split(',')
            if len(parts) >= 2:
                try:
                    hh = int(parts[0])
                    dur = int(parts[1])
                    hold = int(parts[2]) if len(parts) > 2 else 10
                    req_id = int(time.time() * 1000)
                    self.start_tracked_command(
                        req_id=req_id,
                        action="set_schedule",
                        node_id=self.active_node_id,
                        pkt_kind="ctrl",
                        cmd_id=CMD_SET_SCHED,
                        p1=hh,
                        p2=dur,
                        p3=hold,
                        max_retries=CTRL_MAX_RETRIES,
                        summary="AT+SCHED=%02d,%d,%d -> Node %d" % (hh, dur, hold, self.active_node_id),
                        meta={"wake_hour_utc": hh, "duration_min": dur, "holdoff_min": hold}
                    )
                    client.sendall(b"OK: SCHEDULE_REQ_SENT\r\n")
                except ValueError:
                    client.sendall(b"ERROR: INVALID_PARAMS\r\n")
            else:
                client.sendall(b"ERROR: SYNTAX (AT+SCHED=HH,DUR[,HOLD])\r\n")
        else:
            client.sendall(b"ERROR: UNKNOWN_AT_CMD\r\n")

    def process_tcp_client_data(self, client):
        try:
            chunk = client.recv(1024)
            if not chunk:
                self.remove_tcp_client(client)
                return
        except Exception:
            self.remove_tcp_client(client)
            return

        self.last_serial_data_ts = time.time()
        buf = self.tcp_rx_buffers.get(client, b"") + chunk

        # Check if client is issuing Hayes AT commands
        while b'\n' in buf or b'\r' in buf:
            if b'\r\n' in buf:
                idx = buf.find(b'\r\n')
                line = buf[:idx].decode('ascii', errors='replace').strip()
                buf = buf[idx + 2:]
            elif b'\n' in buf:
                idx = buf.find(b'\n')
                line = buf[:idx].decode('ascii', errors='replace').strip()
                buf = buf[idx + 1:]
            else:
                idx = buf.find(b'\r')
                line = buf[:idx].decode('ascii', errors='replace').strip()
                buf = buf[idx + 1:]

            u_line = line.upper()
            if u_line.startswith("AT") or line == "+++":
                self.handle_at_command(client, line)
            elif u_line == "DIAGM=FAST":
                # 900Tools diagnostic burst step 1/3: record session & kick off single background LoRa poll
                now_d = time.time()
                self.last_diag_fast_ts = now_d
                if (now_d - self.last_diag_lora_poll_ts) >= 0.85:
                    self.last_diag_lora_poll_ts = now_d
                    self.send_data_packet(b"DIAG1\r")
            elif u_line == "DIAG1" and (time.time() - self.last_diag_fast_ts) <= 3.5:
                # 900Tools diagnostic burst step 2/3: already polling via DIAGM=FAST above; avoid 2nd RF packet
                now_d = time.time()
                if (now_d - self.last_diag_lora_poll_ts) >= 0.85:
                    self.last_diag_lora_poll_ts = now_d
                    self.send_data_packet(b"DIAG1\r")
            elif u_line == "DIAG0" and (time.time() - self.last_diag_fast_ts) <= 3.5:
                # 900Tools diagnostic burst step 3/3 (CommStep=1 & ReceivedBytesThreshold=97 are now armed):
                # Absorb DIAG0 over RF (ESP32 auto-quenches locally) and immediately return fresh cached DG frame (<5.5s TTL),
                # or mark awaiting_live_reply=True so a cold-cache first click delivers as soon as LoRa returns (~420ms).
                now_d = time.time()
                if self.cached_diag_payload and (now_d - self.cached_diag_ts) <= 5.5:
                    self.diag_awaiting_live_reply = False
                    try:
                        client.sendall(self.cached_diag_payload)
                    except Exception:
                        pass
                else:
                    self.diag_awaiting_live_reply = True
            elif line:
                # Normal transparent line - Spectra MX921 RS-232 expects CR (\r) delimiter
                self.send_data_packet((line + "\r").encode('ascii'))
            else:
                # User pressed Enter alone in terminal - send single CR
                self.send_data_packet(b"\r")

        # Any remaining non-newline transparent serial bytes buffered for idle-flush
        self.tcp_rx_buffers[client] = buf

    def check_cmd_queue(self):
        if not os.path.exists(CMD_QUEUE_FILE):
            return
        try:
            with open(CMD_QUEUE_FILE, 'r') as f:
                cmds = json.load(f)
            os.remove(CMD_QUEUE_FILE)
        except Exception:
            return

        for cmd in cmds:
            req_id = cmd.get("id", int(time.time() * 1000))
            action = cmd.get("action")
            node_id = int(cmd.get("node_id", self.active_node_id))
            params = cmd.get("params", {})

            if action in ("ping_node", "reset_and_ping"):
                # Immediately cancel any stuck pending command / SF switch and send 1 lightweight PING
                self.pending_sf_switch = None
                self.pending_cmd = None
                self.start_tracked_command(
                    req_id=req_id,
                    action="ping_node",
                    node_id=node_id,
                    pkt_kind="ping",
                    max_retries=0,
                    summary="WEB_PING -> Node %d (SF%d)" % (node_id, self.current_sf)
                )

            elif action == "wake_node":
                # Hardware Wake-on-LoRa: transmit 300-symbol preamble (+WAKE:) to trigger SX1262 DIO1 EXT0
                self.pending_sf_switch = None
                self.pending_cmd = None
                self.start_tracked_command(
                    req_id=req_id,
                    action="wake_node",
                    node_id=node_id,
                    pkt_kind="wake",
                    max_retries=1,
                    timeout_sec=5.0,
                    summary="WAKE_ON_LORA (300 sym) -> Node %d (SF%d)" % (node_id, self.current_sf)
                )

            elif action == "sleep_now":
                mins = int(params.get("minutes", 5))
                self.start_tracked_command(
                    req_id=req_id,
                    action="sleep_now",
                    node_id=node_id,
                    pkt_kind="ctrl",
                    cmd_id=CMD_SLEEP_NOW,
                    p1=mins,
                    max_retries=1,
                    summary="CMD_SLEEP_NOW (%dm) -> Node %d" % (mins, node_id)
                )

            elif action == "set_maintenance_lock":
                lock = bool(params.get("enabled", False))
                node_obj = self.state["nodes"].get(str(node_id))
                if node_obj:
                    node_obj["prearm_stay_awake"] = lock
                if lock and node_obj and node_obj.get("sleeping_or_unreachable"):
                    # Node is currently asleep: keep Pre-Arm armed so first wake packet locks it awake!
                    self.state["gateway"]["last_cmd"] = {
                        "id": req_id,
                        "action": "set_maintenance_lock",
                        "node_id": node_id,
                        "status": "ok",
                        "message": "PRE-ARMED: Will lock Node %d awake on next 12:00 PM Mawson wake" % node_id
                    }
                    self.save_state()
                else:
                    self.start_tracked_command(
                        req_id=req_id,
                        action="set_maintenance_lock",
                        node_id=node_id,
                        pkt_kind="ctrl",
                        cmd_id=CMD_SET_LOCK,
                        p1=(1 if lock else 0),
                        max_retries=CTRL_MAX_RETRIES,
                        summary="WEB_CMD: StayAwake=%d -> Node %d" % (1 if lock else 0, node_id),
                        meta={"enabled": lock}
                    )

            elif action == "set_commissioning_mode":
                en = bool(params.get("enabled", False))
                self.commissioning_mode = en
                self.last_comm_beacon_ts = 0.0
                print("[DAEMON] Field Commissioning Beacons -> %s" % ("ON" if en else "OFF"))
                self.state["gateway"]["commissioning_mode"] = en
                self.state["gateway"]["last_cmd"] = {
                    "id": req_id,
                    "action": "set_commissioning_mode",
                    "node_id": node_id,
                    "status": "ok",
                    "message": "Field Commissioning Beacons %s" % ("ACTIVE (1/min)" if en else "STOPPED")
                }
                self.save_state()

            elif action == "set_remote_commission_wifi":
                en = bool(params.get("enabled", False))
                self.start_tracked_command(
                    req_id=req_id,
                    action="set_remote_commission_wifi",
                    node_id=node_id,
                    pkt_kind="ctrl",
                    cmd_id=CMD_SET_COMMISSION,
                    p1=(1 if en else 0),
                    max_retries=CTRL_MAX_RETRIES,
                    summary="WEB_CMD: NodeWiFi=%d -> Node %d" % (1 if en else 0, node_id),
                    meta={"enabled": en}
                )

            elif action == "set_sf":
                target_sf = int(params.get("sf", 9))
                self.initiate_sf_switch(target_sf, node_id, req_id=req_id)

            elif action == "set_schedule":
                hh = int(params.get("wake_hour_utc", 0))
                dur = int(params.get("duration_min", 60))
                hold = int(params.get("holdoff_min", 10))
                self.start_tracked_command(
                    req_id=req_id,
                    action="set_schedule",
                    node_id=node_id,
                    pkt_kind="ctrl",
                    cmd_id=CMD_SET_SCHED,
                    p1=hh,
                    p2=dur,
                    p3=hold,
                    max_retries=CTRL_MAX_RETRIES,
                    summary="WEB_CMD: Sched %02d:00 (%dm) -> Node %d" % (hh, dur, node_id),
                    meta={"wake_hour_utc": hh, "duration_min": dur, "holdoff_min": hold}
                )

            elif action == "select_node":
                self.active_node_id = node_id
                self.save_state()

    def start_local_api_server(self):
        try:
            srv = _ThreadedHTTPServer(('127.0.0.1', LOCAL_API_PORT), _LocalApiHandler)
            t = threading.Thread(target=srv.serve_forever)
            t.daemon = True
            t.start()
            print("[DAEMON] Warm local API RPC ready on 127.0.0.1:%d" % LOCAL_API_PORT)
        except Exception as e:
            print("[DAEMON] Warning: could not bind local API port %d: %s" % (LOCAL_API_PORT, e))

    def run(self):
        self.open_serial()
        self.start_tcp_server()
        self.start_local_api_server()
        self.save_state()

        print("[DAEMON] Mawson MX921 LoRa Gateway daemon active.")
        serial_buf = ""
        last_save_time = time.time()
        last_queue_check = 0.0

        while True:
            now = time.time()

            # Check web command queue promptly (~50ms) so UI actions have minimal dispatch delay
            if now - last_queue_check >= 0.05:
                last_queue_check = now
                self.check_cmd_queue()

            # Enforce 2,500ms per-attempt timeout & up to 2 automatic retries on pending CTRL/PING
            self.process_pending_cmd_timeouts(now)

            # Periodic background gateway heartbeat poll (suppressed >= 1,500ms after serial DATA TX/RX)
            self.maybe_send_background_heartbeat(now)

            # Refresh state file frequently (0.5s while command pending, 1.5s when idle)
            save_interval = 0.4 if self.pending_cmd else 1.5
            if now - last_save_time >= save_interval:
                last_save_time = now
                self.save_state()

            # Flush any pending transparent serial buffers from TCP clients (15ms idle coalescing)
            for client, buf in list(self.tcp_rx_buffers.items()):
                if buf and not (buf.startswith(b"AT") or buf.startswith(b"at") or buf.startswith(b"+")):
                    self.send_data_packet(buf)
                    self.tcp_rx_buffers[client] = b""

            # Select multiplexing
            read_sockets = [self.tcp_server] + self.tcp_clients
            read_fds = read_sockets[:]
            if self.fd is not None:
                read_fds.append(self.fd)

            try:
                readable, _, _ = select.select(read_fds, [], [], 0.03)
            except Exception:
                continue

            for s in readable:
                if s is self.tcp_server:
                    client_sock, addr = self.tcp_server.accept()
                    client_sock.setblocking(0)
                    self.tcp_clients.append(client_sock)
                    self.tcp_rx_buffers[client_sock] = b""
                    # Mark serial activity when a VCOM/CGI client connects to suppress heartbeat polls
                    self.last_serial_data_ts = time.time()
                    print("[DAEMON] New TCP Bridge connection from %s:%d (Active: %d)" % (addr[0], addr[1], len(self.tcp_clients)))
                    if addr[0] != '127.0.0.1':
                        welcome = (
                            "\r\n=== Mawson MX921 RS-232-over-LoRa Virtual COM Bridge ===\r\n"
                            "Connected to Node %d (Mt Henderson). 57600 baud transparent stream active.\r\n"
                            "Type AT+STATUS? for RF/sleep diagnostics, AT+PING to probe, AT+AWAKE=1 to lock awake.\r\n\r\n"
                        ) % self.active_node_id
                        try:
                            client_sock.sendall(welcome.encode('utf-8'))
                        except Exception:
                            pass
                elif s in self.tcp_clients:
                    self.process_tcp_client_data(s)
                elif s == self.fd:
                    try:
                        chunk = os.read(self.fd, 512)
                        if chunk:
                            text = chunk.decode('ascii', errors='replace') if sys.version_info[0] >= 3 else chunk
                            serial_buf += text
                            while '\n' in serial_buf:
                                line, serial_buf = serial_buf.split('\n', 1)
                                line = line.strip()
                                if not line:
                                    continue
                                if line.startswith('+RX:'):
                                    parts = line[4:].split(',')
                                    if len(parts) >= 4:
                                        self.handle_incoming_lora(parts[0], parts[1], parts[2], parts[3])
                    except OSError:
                        pass


if __name__ == '__main__':
    daemon = Mx921GatewayDaemon()
    daemon.run()
