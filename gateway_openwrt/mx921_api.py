#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Mawson MX921 LoRa Gateway — CGI / Local RPC API Endpoint
Location on OpenWrt: /root/mx921_api.py (invoked via warm daemon RPC on 127.0.0.1:9002)

Resilience & MX921 Protocol Features:
  - Prompt-aware LoRa burst collector: accommodates the MX921's ~800ms internal EEPROM
    pause between Main Menu banner and Model/Serial readout, and finishes within 100ms
    once the 'Enter ... :' prompt arrives.
  - Automatic RMENU state recovery: if MX921 was already inside RMENU (causing 'R' to
    exit to CLI with 'Invalid command -> MENU'), automatically re-enters RMENU cleanly.
  - Sends single-keystroke menu choices ('C', 'A', 'E') without spurious CR, and cleanly
    exits RMENU via ESC upon completion so consecutive queries never collide or error.
  - Immediate ~2.4s TIMEOUT — NO REPLY detection when the node/repeater is unreachable.
"""

import os
import sys
import json
import time
import socket
import select
import re

STATE_FILE = '/tmp/mx921_state.json'
CMD_QUEUE_FILE = '/tmp/mx921_cmd_queue.json'
SINGLE_CMD_MAX_SEC = 4.80
MULTI_STEP_MAX_SEC = 12.50
RMENU_IDLE_TIMEOUT_SEC = 32.0  # MX921 firmware auto-exits RMENU after ~30s of inactivity
_STR_TYPES = (str, unicode) if sys.version_info[0] < 3 else (str,)

# Persistent in-memory session tracker (lives inside warm mx921_daemon.py RPC server)
_MENU_SESSION = {
    "active": False,
    "prompt_kind": None,  # 'choice' (single keystroke, no CR) or 'input' (line + CR)
    "updated_ts": 0.0
}


def _is_menu_session_active():
    if not _MENU_SESSION.get("active"):
        return False
    if (time.time() - _MENU_SESSION.get("updated_ts", 0.0)) > RMENU_IDLE_TIMEOUT_SEC:
        _MENU_SESSION["active"] = False
        _MENU_SESSION["prompt_kind"] = None
        return False
    return True


def _update_menu_session_from_output(raw_text, clean_text):
    now = time.time()
    raw = raw_text or ""
    cleaned = (clean_text or "").strip()

    # Check if MX921 echoed ESC + clear-screen with no new menu (exited RMENU to root CLI)
    if not cleaned or cleaned == "^[":
        if "\x1b[2J" in raw or "^[" in raw:
            _MENU_SESSION["active"] = False
            _MENU_SESSION["prompt_kind"] = None
            _MENU_SESSION["updated_ts"] = now
        return

    if "Invalid command ->" in cleaned:
        _MENU_SESSION["active"] = False
        _MENU_SESSION["prompt_kind"] = None
        _MENU_SESSION["updated_ts"] = now
        return

    stripped = raw.rstrip(" \r\n")
    if ("Enter choice" in cleaned and stripped.endswith(":")) or (
        ("MAIN MENU ##" in cleaned or "MENU ---" in cleaned or "(ESC)" in cleaned) and
        not ("Channel number" in cleaned and stripped.endswith(":"))
    ):
        _MENU_SESSION["active"] = True
        _MENU_SESSION["prompt_kind"] = "choice"
        _MENU_SESSION["updated_ts"] = now
    elif stripped.endswith(":") and (
        "Enter " in cleaned or "Channel number" in cleaned or "(Y/N)" in cleaned
    ):
        _MENU_SESSION["active"] = True
        _MENU_SESSION["prompt_kind"] = "input"
        _MENU_SESSION["updated_ts"] = now


def get_state():
    data = None
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, 'r') as f:
                data = json.load(f)
        except Exception:
            data = None
    if not isinstance(data, dict):
        data = {
            "gateway": {"status": "INITIALIZING", "current_sf": 9, "active_target_node": 1},
            "nodes": {},
            "packet_log": []
        }
    gw = data.setdefault("gateway", {})
    menu_active = _is_menu_session_active()
    gw["menu_active"] = menu_active
    gw["menu_prompt"] = _MENU_SESSION.get("prompt_kind") if menu_active else None
    return data


def clean_ansi(text, last_screen_only=False):
    """Strip VT100 clear-screen escape sequences while preserving readable layout."""
    if not text:
        return ""
    raw = text
    if last_screen_only and '\x1b[2J' in raw:
        screens = raw.split('\x1b[2J')
        for candidate in reversed(screens):
            cand_clean = re.sub(r'\x1b\[[0-9;]*[A-Za-z]', '', candidate).replace('\x1b', '').strip('\r\n ')
            if cand_clean and cand_clean != '^[':
                raw = candidate
                break
    cleaned = re.sub(r'\x1b\[[0-9;]*[A-Za-z]', '', raw)
    cleaned = cleaned.replace('\x1b', '')
    cleaned = re.sub(r'^\^\[[\r\n]*', '', cleaned)
    return cleaned.strip('\r\n')


def _drain_quiet(sock, wait_sec):
    chunks = []
    end_by = time.time() + max(0.02, wait_sec)
    while True:
        rem = end_by - time.time()
        if rem <= 0:
            break
        try:
            r, _, _ = select.select([sock], [], [], rem)
        except Exception:
            break
        if not r:
            break
        try:
            data = sock.recv(1024)
            if not data:
                break
            chunks.append(data.decode('ascii', errors='replace'))
            end_by = min(end_by + 0.15, time.time() + 0.25)
        except Exception:
            break
    return "".join(chunks)


def _send_and_collect_step(sock, raw_bytes, first_byte_sec, burst_gap_sec, deadline):
    """
    Send raw_bytes to port 9001 and collect the complete multi-chunk LoRa response.
    Returns (step_text, got_any_bytes).
    """
    rem_total = deadline - time.time()
    if rem_total <= 0.05:
        return ("", False)

    try:
        sock.sendall(raw_bytes)
    except Exception:
        return ("", False)

    # 1. Wait for first response byte
    wait1 = min(first_byte_sec, max(0.05, deadline - time.time()))
    try:
        r, _, _ = select.select([sock], [], [], wait1)
    except Exception:
        r = []

    if not r:
        return ("", False)

    buf = ""
    try:
        first_chunk = sock.recv(1024)
        if not first_chunk:
            return ("", False)
        buf += first_chunk.decode('ascii', errors='replace')
    except Exception:
        return ("", False)

    # 2. Continue collecting chunks across MX921 EEPROM pauses until prompt or quiet gap
    while time.time() < deadline:
        stripped = buf.rstrip(' \r\n')
        prompt_done = (
            (stripped.endswith(':') and (
                'Enter ' in buf or 'Channel number' in buf or '(Y/N)' in buf
            )) or
            ('Invalid command ->' in buf and buf.endswith('\n'))
        )
        if prompt_done:
            try:
                r_tail, _, _ = select.select([sock], [], [], min(0.12, max(0.01, deadline - time.time())))
            except Exception:
                r_tail = []
            if not r_tail:
                break

        # Keep >=1.25s gap after ESC screen-clear so MX921's ~900ms EEPROM pause before
        # redrawing a parent menu is never cut short
        esc_clear_only = (
            raw_bytes == b'\x1b' and
            ('\x1b[2J' in buf or buf.startswith('^[')) and
            not stripped.endswith(':')
        )
        gap_wait = 1.25 if esc_clear_only else burst_gap_sec
        rem_wait = min(gap_wait, max(0.02, deadline - time.time()))
        try:
            r_more, _, _ = select.select([sock], [], [], rem_wait)
        except Exception:
            break
        if not r_more:
            break
        try:
            more = sock.recv(1024)
            if not more:
                break
            buf += more.decode('ascii', errors='replace')
        except Exception:
            break

    return (buf, True)


def _force_exit_to_cli(sock, deadline):
    """
    Safely back out of any active MX921 submenu / RMENU level and flush the root CLI
    input buffer so a subsequent 'RMENU\\r' never triggers '(R)' inside a submenu or
    collides with buffered bytes.
    """
    for wait_s in (0.55, 0.45):
        if time.time() >= deadline - 0.30:
            break
        try:
            sock.sendall(b'\x1b')
        except Exception:
            break
        _drain_quiet(sock, min(wait_s, max(0.10, deadline - time.time())))

    if time.time() < deadline - 0.20:
        try:
            sock.sendall(b'\r')
        except Exception:
            pass
        _drain_quiet(sock, min(0.55, max(0.10, deadline - time.time())))

    _MENU_SESSION["active"] = False
    _MENU_SESSION["prompt_kind"] = None
    _MENU_SESSION["updated_ts"] = time.time()


def send_esc_to_radio(max_total_sec=SINGLE_CMD_MAX_SEC):
    """
    Send standalone ESC (0x1B) to navigate back one menu level or exit RMENU cleanly.
    - If inside a deeper submenu (e.g. Channel 1), returns the parent menu screen.
    - If exiting top/2nd-level RMENU ('^[\\r\\n\\x1b[2J'), returns a clear confirmation.
    - If RMENU had already timed out at root CLI (where 0x1B echoes nothing and sits
      in the CLI buffer), flushes the CLI buffer via CR so subsequent commands stay clean.
    """
    state = get_state()
    current_sf = int(state.get("gateway", {}).get("current_sf", 9))
    was_menu_active = _is_menu_session_active()

    first_wait = 2.80 if current_sf >= 11 else 2.20
    burst_gap = 2.10 if current_sf >= 11 else 1.80

    t0 = time.time()
    deadline = t0 + float(max_total_sec)

    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(1.0)
    try:
        s.connect(('127.0.0.1', 9001))
        s.setblocking(0)
        _drain_quiet(s, 0.06)
    except Exception as e:
        try:
            s.close()
        except Exception:
            pass
        return {
            "command": "ESC",
            "success": False,
            "timeout": True,
            "output": "",
            "parsed": {},
            "menu_active": False,
            "menu_prompt": None,
            "elapsed_ms": int((time.time() - t0) * 1000),
            "error": "Cannot connect to virtual COM on port 9001: %s" % e
        }

    out_str, got_bytes = _send_and_collect_step(s, b'\x1b', first_wait, burst_gap, deadline)

    # Single automatic retry if node was in an active menu and a 1-byte LoRa packet dropped
    if not got_bytes and was_menu_active and time.time() < deadline - 1.20:
        out_str, got_bytes = _send_and_collect_step(s, b'\x1b', min(1.50, first_wait), burst_gap, deadline)

    if got_bytes:
        try:
            s.close()
        except Exception:
            pass
        elapsed = int((time.time() - t0) * 1000)
        cleaned = clean_ansi(out_str)
        _update_menu_session_from_output(out_str, cleaned)
        menu_active = _is_menu_session_active()

        if not cleaned:
            cleaned = "[ESC] Exited MX921 menu — back at root prompt. (Click 'Main Menu (RMENU)' to re-open.)"

        return {
            "command": "ESC",
            "success": True,
            "timeout": False,
            "partial_timeout": False,
            "output": cleaned,
            "parsed": parse_mx921_info(cleaned),
            "menu_active": menu_active,
            "menu_prompt": _MENU_SESSION.get("prompt_kind") if menu_active else None,
            "elapsed_ms": elapsed
        }

    # No bytes returned for 0x1B: if MX921 was already at root CLI (e.g. 30s idle timeout),
    # 0x1B is buffered silently at the CLI prompt. Send CR to flush it and verify link health!
    flush_out, flush_got = _send_and_collect_step(
        s, b'\r', min(1.60, max(0.30, deadline - time.time())), 0.50, deadline
    )
    elapsed = int((time.time() - t0) * 1000)
    try:
        s.close()
    except Exception:
        pass

    _MENU_SESSION["active"] = False
    _MENU_SESSION["prompt_kind"] = None
    _MENU_SESSION["updated_ts"] = time.time()

    if flush_got:
        return {
            "command": "ESC",
            "success": True,
            "timeout": False,
            "partial_timeout": False,
            "output": "[ESC] Repeater menu was already closed (30s timeout) — back at root prompt.",
            "parsed": {},
            "menu_active": False,
            "menu_prompt": None,
            "elapsed_ms": elapsed
        }

    return {
        "command": "ESC",
        "success": False,
        "timeout": True,
        "partial_timeout": False,
        "output": "",
        "parsed": {},
        "menu_active": False,
        "menu_prompt": None,
        "elapsed_ms": elapsed,
        "error": "TIMEOUT — NO REPLY"
    }


def talk_to_radio(steps, max_total_sec=SINGLE_CMD_MAX_SEC, force_pre_reset=False):
    """
    Execute a sequence of MX921 serial steps over local TCP port 9001.
    Each step in `steps` can be:
      - 'RMENU': enters RMENU (safely resets out of any open submenu first if needed)
      - ('KEY', 'E'): single-keystroke menu choice without CR
      - 'ESC': standalone ESC byte (0x1B)
      - 'ENTER': standalone CR byte (0x0D)
      - any str: sent as `<str>\\r`

    Returns (clean_output_text, elapsed_ms, timed_out, error_msg, full_text)
    """
    state = get_state()
    current_sf = int(state.get("gateway", {}).get("current_sf", 9))

    if current_sf >= 11:
        first_byte_sec = 3.00
        burst_gap_sec = 2.10
    else:
        first_byte_sec = 2.40
        burst_gap_sec = 1.80

    t0 = time.time()
    deadline = t0 + float(max_total_sec)

    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(1.0)
    try:
        s.connect(('127.0.0.1', 9001))
        s.setblocking(0)
        _drain_quiet(s, 0.06)
    except Exception as e:
        try:
            s.close()
        except Exception:
            pass
        return ("", int((time.time() - t0) * 1000), True,
                "Cannot connect to virtual COM on port 9001: %s" % e, "")

    # ALWAYS back out to root CLI before sending 'RMENU\r' so 'R' can NEVER trigger
    # '(R) Restore Factory Configuration' if the repeater was left inside Configuration Menu
    # (e.g. across daemon restarts, other browser tabs, or TCP port 9001 sessions).
    starts_with_rmenu = (
        len(steps) > 0 and isinstance(steps[0], _STR_TYPES) and steps[0].strip().upper() == 'RMENU'
    )
    if force_pre_reset or starts_with_rmenu:
        _force_exit_to_cli(s, deadline)

    collected_steps = []
    raw_last_step = ""
    timed_out = False

    for idx, step in enumerate(steps):
        if time.time() >= deadline - 0.05:
            timed_out = True
            break

        is_tuple_key = isinstance(step, (tuple, list)) and len(step) == 2 and step[0] == 'KEY'
        if is_tuple_key:
            raw_bytes = step[1].encode('ascii')
            is_rmenu_entry = False
            is_intermediate_esc = False
        elif isinstance(step, _STR_TYPES) and step.strip().upper() == 'ESC':
            raw_bytes = b'\x1b'
            is_rmenu_entry = False
            is_intermediate_esc = (idx + 1) < len(steps)
        elif step == 'ENTER' or step == '':
            raw_bytes = b'\r'
            is_rmenu_entry = False
            is_intermediate_esc = False
        else:
            is_rmenu_entry = (step.strip().upper() == 'RMENU')
            raw_bytes = (step + '\r').encode('ascii')
            is_intermediate_esc = False

        wait1 = 0.55 if is_intermediate_esc else first_byte_sec
        out_str, got_bytes = _send_and_collect_step(s, raw_bytes, wait1, burst_gap_sec, deadline)

        # Auto-recover if MX921 had stray bytes in CLI buffer when entering RMENU
        if is_rmenu_entry and got_bytes and 'Invalid command ->' in out_str:
            time.sleep(0.20)
            out_str, got_bytes = _send_and_collect_step(s, b'RMENU\r', first_byte_sec, burst_gap_sec, deadline)

        if not got_bytes and not is_intermediate_esc:
            timed_out = True
            break

        if not is_intermediate_esc:
            raw_last_step = out_str
            collected_steps.append(out_str)

    elapsed = int((time.time() - t0) * 1000)
    try:
        s.close()
    except Exception:
        pass

    # For multi-step queries (e.g. Channel 1, Config, Alignment), show the target screen cleanly
    if len(collected_steps) > 1:
        primary_text = clean_ansi(collected_steps[-1], last_screen_only=True)
        full_text = clean_ansi("\n".join(collected_steps), last_screen_only=False)
    elif len(collected_steps) == 1:
        primary_text = clean_ansi(collected_steps[0], last_screen_only=True)
        full_text = clean_ansi(collected_steps[0], last_screen_only=False)
    else:
        primary_text = ""
        full_text = ""

    if raw_last_step:
        _update_menu_session_from_output(raw_last_step, primary_text)

    if not primary_text and not full_text:
        return ("", elapsed, True, "TIMEOUT — NO REPLY", "")

    return (primary_text or full_text, elapsed, timed_out, None, full_text)


def parse_mx921_info(text):
    info = {}
    for line in text.splitlines():
        line = line.strip()
        m = re.search(r'Model number\s*:\s*([A-Za-z0-9]+)', line)
        if m:
            info['model_number'] = m.group(1)
        m = re.search(r'Serial number\s*:\s*([A-Za-z0-9]+)', line)
        if m:
            info['serial_number'] = m.group(1)
        m = re.search(r'Version\s*:\s*([0-9\.]+)', line)
        if m:
            info['firmware_version'] = m.group(1)
        m = re.search(r'Channel number\s*:\s*(\d+)', line)
        if m:
            info['channel_number'] = m.group(1)
        m = re.search(r'Tx frequency\s*:\s*([\d\.]+)\s*MHz', line)
        if m:
            info['tx_freq_mhz'] = m.group(1)
        m = re.search(r'Rx frequency\s*:\s*([\d\.]+)\s*MHz', line)
        if m:
            info['rx_freq_mhz'] = m.group(1)
        m = re.search(r'Tx output power\s*:\s*([\d\.]+)\s*W', line)
        if m:
            info['tx_power_w'] = m.group(1)
        m = re.search(r'Tx CTCSS frequency\s*:\s*([\d\.]+)\s*Hz', line)
        if m:
            info['tx_ctcss_hz'] = m.group(1)
        m = re.search(r'Rx CTCSS frequency\s*:\s*([\d\.]+)\s*Hz', line)
        if m:
            info['rx_ctcss_hz'] = m.group(1)
        m = re.search(r'Simplex / Duplex\s*:\s*(\w+)', line)
        if m:
            info['duplex'] = m.group(1)
        m = re.search(r'Rx bandwidth\s*:\s*(\w+)', line)
        if m:
            info['bandwidth'] = m.group(1)
        m = re.search(r'Busy channel lock-out\s*:\s*(\w+)', line)
        if m:
            info['bclo'] = m.group(1)
    return info


def send_response(status_code, data):
    print("Status: %d OK" % status_code)
    print("Content-Type: application/json; charset=utf-8")
    print("Cache-Control: no-cache, no-store, must-revalidate")
    print("Access-Control-Allow-Origin: *")
    print("")
    print(json.dumps(data))
    sys.exit(0)


def queue_command(action, node_id, params=None):
    cmd_entry = {
        "id": int(time.time() * 1000),
        "action": action,
        "node_id": int(node_id),
        "params": params or {},
        "time": time.strftime("%H:%M:%S", time.gmtime())
    }

    existing = []
    if os.path.exists(CMD_QUEUE_FILE):
        try:
            with open(CMD_QUEUE_FILE, 'r') as f:
                existing = json.load(f)
            if not isinstance(existing, list):
                existing = []
        except Exception:
            existing = []

    existing.append(cmd_entry)
    tmp_file = CMD_QUEUE_FILE + ".tmp"
    try:
        with open(tmp_file, 'w') as f:
            json.dump(existing, f)
        os.rename(tmp_file, CMD_QUEUE_FILE)
    except Exception as e:
        return {"success": False, "error": "Failed writing cmd queue: %s" % e}

    return {"success": True, "command": cmd_entry}


def format_serial_result(payload_base, steps, max_total_sec=SINGLE_CMD_MAX_SEC, force_pre_reset=False):
    result = talk_to_radio(steps, max_total_sec=max_total_sec, force_pre_reset=force_pre_reset)
    if len(result) == 5:
        out, elapsed, timed_out, err_msg, full_text = result
    else:
        out, elapsed, timed_out, err_msg = result
        full_text = out

    parsed = parse_mx921_info(full_text or out)
    has_reply = bool(out)
    menu_active = _is_menu_session_active()
    res = dict(payload_base)
    res.update({
        "success": has_reply,
        "timeout": bool(timed_out and not has_reply),
        "partial_timeout": bool(timed_out and has_reply),
        "output": out,
        "parsed": parsed,
        "menu_active": menu_active,
        "menu_prompt": _MENU_SESSION.get("prompt_kind") if menu_active else None,
        "elapsed_ms": elapsed
    })
    if not has_reply:
        res["error"] = err_msg or "TIMEOUT — NO REPLY"
    return res


def handle_post_request(req):
    """Process a parsed JSON POST request dict and return (status_code, response_dict)."""
    action = req.get('action')
    node_id = req.get('node_id', 1)

    if action in ('ping_node', 'reset_and_ping'):
        return (200, queue_command('ping_node', node_id))

    elif action == 'set_maintenance_lock':
        enabled = bool(req.get('enabled', False))
        return (200, queue_command('set_maintenance_lock', node_id, {"enabled": enabled}))

    elif action == 'set_commissioning_mode':
        enabled = bool(req.get('enabled', False))
        return (200, queue_command('set_commissioning_mode', node_id, {"enabled": enabled}))

    elif action == 'set_remote_commission_wifi':
        enabled = bool(req.get('enabled', False))
        return (200, queue_command('set_remote_commission_wifi', node_id, {"enabled": enabled}))

    elif action == 'set_sf':
        sf = int(req.get('sf', 9))
        if sf not in (9, 11):
            return (400, {"error": "Invalid SF. Must be 9 or 11."})
        return (200, queue_command('set_sf', node_id, {"sf": sf}))

    elif action == 'set_schedule':
        hh = int(req.get('wake_hour_utc', 0))
        dur = int(req.get('duration_min', 60))
        hold = int(req.get('holdoff_min', 10))
        return (200, queue_command('set_schedule', node_id, {
            "wake_hour_utc": hh,
            "duration_min": dur,
            "holdoff_min": hold
        }))

    elif action == 'select_node':
        return (200, queue_command('select_node', node_id))

    elif action == 'wake_node':
        return (200, queue_command('wake_node', node_id))

    elif action == 'sleep_now':
        return (200, queue_command('sleep_now', node_id, {'minutes': int(req.get('minutes', 5))}))

    elif action == 'mx921_esc':
        budget = min(float(req.get('max_wait', SINGLE_CMD_MAX_SEC)), SINGLE_CMD_MAX_SEC)
        return (200, send_esc_to_radio(max_total_sec=budget))

    elif action == 'mx921_cmd':
        cmd = req.get('cmd', '')
        if cmd is None or (cmd == '' and not req.get('allow_empty', False)):
            return (400, {"error": "Missing cmd parameter"})

        budget = min(float(req.get('max_wait', SINGLE_CMD_MAX_SEC)), SINGLE_CMD_MAX_SEC)
        trimmed = cmd.strip()
        upper = trimmed.upper()

        # Route standalone ESC / Back aliases directly to 0x1B handler
        if cmd == '\x1b' or upper in ('ESC', 'ESCAPE', 'BACK', '\\E', '\\X1B'):
            return (200, send_esc_to_radio(max_total_sec=budget))

        if upper == 'ENTER' or trimmed == '':
            steps = ['ENTER']
        elif len(trimmed) == 1 and _is_menu_session_active() and _MENU_SESSION.get('prompt_kind') == 'choice':
            # Inside an active MX921 'Enter choice :' menu, single-key selections take effect without CR
            steps = [('KEY', upper)]
        else:
            steps = [trimmed]

        return (200, format_serial_result({"command": cmd}, steps, max_total_sec=budget, force_pre_reset=False))

    elif action == 'mx921_auto_query':
        query = req.get('query', 'identity')
        if query == 'identity':
            return (200, format_serial_result(
                {"query": "identity"},
                ['RMENU'],
                max_total_sec=8.50
            ))
        elif query == 'channel':
            ch = str(req.get('channel', 1))
            return (200, format_serial_result(
                {"query": "channel", "channel": ch},
                ['RMENU', ('KEY', 'E'), ('KEY', 'E'), ch],
                max_total_sec=MULTI_STEP_MAX_SEC
            ))
        elif query == 'config':
            return (200, format_serial_result(
                {"query": "config"},
                ['RMENU', ('KEY', 'C')],
                max_total_sec=MULTI_STEP_MAX_SEC
            ))
        elif query == 'alignment':
            return (200, format_serial_result(
                {"query": "alignment"},
                ['RMENU', ('KEY', 'A')],
                max_total_sec=MULTI_STEP_MAX_SEC
            ))
        elif query == 'reset_menu':
            return (200, format_serial_result(
                {"query": "reset_menu"},
                ['RMENU'],
                max_total_sec=MULTI_STEP_MAX_SEC,
                force_pre_reset=True
            ))
        else:
            return (400, {"error": "Unknown auto_query: %s" % query})

    return (400, {"error": "Unknown action: %s" % action})


def main():
    method = os.environ.get('REQUEST_METHOD', 'GET').upper()

    if method == 'GET':
        state = get_state()
        send_response(200, state)

    elif method == 'POST':
        try:
            length = int(os.environ.get('CONTENT_LENGTH', 0))
            body = sys.stdin.read(length) if length > 0 else ""
            req = json.loads(body) if body else {}
        except Exception as e:
            send_response(400, {"error": "Invalid JSON body: %s" % e})

        code, res = handle_post_request(req)
        send_response(code, res)


if __name__ == '__main__':
    main()
