/* Mawson MX921 RS-232-over-LoRa Bridge — Lightweight Control Bar Application Logic */

(function () {
  'use strict';

  // API & Hard Timeout Configuration
  const API_URL = '/cgi-bin/mx921_api';
  const POLL_IDLE_MS = 1500;
  const POLL_FAST_MS = 400;
  const FETCH_STATE_TIMEOUT_MS = 2500;
  const CTRL_ATTEMPT_TIMEOUT_MS = 2500; // 2,500 ms per attempt for control & PING
  const CTRL_MAX_RETRIES = 2;           // Up to 2 automatic retries (3 attempts max)
  const SERIAL_MAX_TIMEOUT_MS = 5000;   // 5,000 ms strict max cap for single serial DATA command
  const MULTI_STEP_TIMEOUT_MS = 14000;  // Multi-step submenu traversal + ESC cleanup budget (2.4s dead-link step abort)
  const HEARTBEAT_TIMEOUT_SEC = 25;     // Sleep-aware guard heartbeat threshold

  // DOM Elements
  const elGatewayUtc = document.getElementById('txtGatewayUtc');
  const elTcpPort = document.getElementById('txtTcpPort');
  const elSelNode = document.getElementById('selNode');
  const elBadgeLiveState = document.getElementById('badgeLiveState');
  const elTxtLastContact = document.getElementById('txtLastContact');
  const elBadgeCurrentSf = document.getElementById('badgeCurrentSf');
  const elValRssi = document.getElementById('valRssi');
  const elValSnr = document.getElementById('valSnr');
  const elSignalBarFill = document.getElementById('signalBarFill');

  const elBtnToggleStayAwake = document.getElementById('btnToggleStayAwake');
  const elIconStayAwake = document.getElementById('iconStayAwake');
  const elTxtStayAwake = document.getElementById('txtStayAwake');
  const elTxtLockDesc = document.getElementById('txtLockDesc');

  const elBtnSf9 = document.getElementById('btnSf9');
  const elBtnSf11 = document.getElementById('btnSf11');
  const elTxtSfDesc = document.getElementById('txtSfDesc');

  const elBtnWakeNow = document.getElementById('btnWakeNow');
  const elBtnBannerWakeNow = document.getElementById('btnBannerWakeNow');
  const elBtnResetPing = document.getElementById('btnResetPing');
  const elTxtResetPing = document.getElementById('txtResetPing');
  const elTxtPingDesc = document.getElementById('txtPingDesc');

  const elBtnToggleNodeWifi = document.getElementById('btnToggleNodeWifi');
  const elTxtNodeWifi = document.getElementById('txtNodeWifi');
  const elBtnToggleCommission = document.getElementById('btnToggleCommission');
  const elTxtCommission = document.getElementById('txtCommission');
  const elTxtCommissionDesc = document.getElementById('txtCommissionDesc');
  let currentCommissionMode = false;
  let currentNodeWifiActive = false;

  const elInpWakeHour = document.getElementById('inpWakeHour');
  const elInpDuration = document.getElementById('inpDuration');
  const elInpHoldoff = document.getElementById('inpHoldoff');
  const elBtnSaveSchedule = document.getElementById('btnSaveSchedule');
  const elMsgScheduleSaved = document.getElementById('msgScheduleSaved');

  const elValVbat = document.getElementById('valVbat');
  const elValTemp = document.getElementById('valTemp');
  const elValVext = document.getElementById('valVext');
  const elValFallback = document.getElementById('valFallback');

  const elTxtPacketCount = document.getElementById('txtPacketCount');
  const elTblPacketLog = document.getElementById('tblPacketLog');

  // MX921 Hub Elements
  const elMxStatusPill = document.getElementById('mxStatusPill');
  const elSleepGuardBanner = document.getElementById('sleepGuardBanner');
  const elTxtSleepGuardMsg = document.getElementById('txtSleepGuardMsg');
  const elMxProgressBarContainer = document.getElementById('mxProgressBarContainer');
  const elMxProgressText = document.getElementById('mxProgressText');
  const elMxProgressTimer = document.getElementById('mxProgressTimer');
  const elMxProgressBar = document.getElementById('mxProgressBar');

  const elBtnMxIdentity = document.getElementById('btnMxIdentity');
  const elBtnMxChannel1 = document.getElementById('btnMxChannel1');
  const elBtnMxConfig = document.getElementById('btnMxConfig');
  const elBtnMxAlignment = document.getElementById('btnMxAlignment');
  const elBtnMxEscBack = document.getElementById('btnMxEscBack');
  const elBtnMxResetMenu = document.getElementById('btnMxResetMenu');

  const elLblMxModel = document.getElementById('lblMxModel');
  const elLblMxSerial = document.getElementById('lblMxSerial');
  const elLblMxVersion = document.getElementById('lblMxVersion');

  const elLblTxFreq = document.getElementById('lblTxFreq');
  const elLblRxFreq = document.getElementById('lblRxFreq');
  const elLblTxCtcss = document.getElementById('lblTxCtcss');
  const elLblRxCtcss = document.getElementById('lblRxCtcss');
  const elLblTxPower = document.getElementById('lblTxPower');
  const elLblDuplexBw = document.getElementById('lblDuplexBw');

  const elBadgeMenuSession = document.getElementById('badgeMenuSession');
  const elTxtTerminalOut = document.getElementById('txtTerminalOut');
  const elInpMxCustomCmd = document.getElementById('inpMxCustomCmd');
  const elBtnCmdBarEsc = document.getElementById('btnCmdBarEsc');
  const elBtnSendCustomCmd = document.getElementById('btnSendCustomCmd');

  const elBtnSendEsc = document.getElementById('btnSendEsc');
  const elBtnSendEnter = document.getElementById('btnSendEnter');
  const elBtnClearTerm = document.getElementById('btnClearTerm');

  // Application State
  let currentNodeId = 1;
  let currentLockState = false;
  let currentSf = 9;
  let currentNodeUnreachable = true;
  let mxMenuActive = false;
  let mxMenuPrompt = null;
  let scheduleFormTouched = false;
  let isFetchingState = false;
  let pollTimeoutHandle = null;

  // Bounded Wait / Stopwatch State
  let timerInterval = null;
  let waitingTransitionTimeout = null;
  let hideProgressTimeout = null;
  let activeSerialAbort = null;
  let trackedCtrlCmd = null;
  let activeWaitCtx = null;

  const interactiveControls = [
    elBtnToggleStayAwake,
    elBtnSf9,
    elBtnSf11,
    elBtnSaveSchedule,
    elBtnMxIdentity,
    elBtnMxChannel1,
    elBtnMxConfig,
    elBtnMxAlignment,
    elBtnMxEscBack,
    elBtnMxResetMenu,
    elInpMxCustomCmd,
    elBtnCmdBarEsc,
    elBtnSendCustomCmd,
    elBtnSendEsc,
    elBtnSendEnter
  ];

  function updateMenuSessionBadge(active, promptKind) {
    mxMenuActive = !!active;
    mxMenuPrompt = mxMenuActive ? (promptKind || 'choice') : null;
    if (!elBadgeMenuSession) return;
    if (mxMenuActive) {
      elBadgeMenuSession.style.display = 'inline-block';
      elBadgeMenuSession.textContent = mxMenuPrompt === 'input'
        ? 'INPUT PROMPT • Esc to cancel'
        : 'MENU OPEN • Press Esc to go back';
    } else {
      elBadgeMenuSession.style.display = 'none';
    }
  }

  function setInputsDisabled(disabled) {
    interactiveControls.forEach(function (el) {
      if (el) el.disabled = !!disabled;
    });
  }

  // Setup Dynamic Gateway IP in code examples
  function setupGatewayIp() {
    const host = window.location.hostname || '10.130.1.1';
    document.querySelectorAll('.gw-ip-txt').forEach(function (span) {
      span.textContent = host;
    });
  }

  // Calculate RSSI Signal Bar percentage (-120 dBm = 0%, -55 dBm = 100%)
  function calcSignalPercent(rssi) {
    if (!rssi || rssi <= -120) return 5;
    if (rssi >= -55) return 100;
    return Math.round(((rssi + 120) / 65) * 100);
  }

  function clearWaitTimersOnly() {
    if (timerInterval) {
      clearInterval(timerInterval);
      timerInterval = null;
    }
    if (waitingTransitionTimeout) {
      clearTimeout(waitingTransitionTimeout);
      waitingTransitionTimeout = null;
    }
    if (hideProgressTimeout) {
      clearTimeout(hideProgressTimeout);
      hideProgressTimeout = null;
    }
    activeWaitCtx = null;
  }

  function setPillAppearance(state, text) {
    if (!elMxStatusPill) return;
    elMxStatusPill.className = 'mx-status-pill';
    if (state === 'busy') {
      elMxStatusPill.classList.add('status-busy');
      elMxStatusPill.textContent = text || '🟡 Transmitting...';
    } else if (state === 'waiting') {
      elMxStatusPill.classList.add('status-waiting');
      elMxStatusPill.textContent = text || '🔵 Waiting Reply...';
    } else if (state === 'timeout') {
      elMxStatusPill.classList.add('status-timeout');
      elMxStatusPill.textContent = '⚠️ ' + (text || 'TIMEOUT — NO REPLY');
    } else if (state === 'sleeping') {
      elMxStatusPill.classList.add('status-sleeping');
      elMxStatusPill.textContent = '🌙 ' + (text || 'SLEEPING / UNREACHABLE');
    } else if (state === 'error') {
      elMxStatusPill.classList.add('status-error');
      elMxStatusPill.textContent = '🔴 ' + (text || 'Error');
    } else {
      elMxStatusPill.classList.add('status-ready');
      elMxStatusPill.textContent = text || '🟢 Ready (Port 9001)';
    }
  }

  // Start bounded round-trip stopwatch with strict hard timeout
  function startBoundedWait(opts) {
    clearWaitTimersOnly();

    const now = Date.now();
    const attemptCapMs = opts.attemptCapMs || SERIAL_MAX_TIMEOUT_MS;
    const maxAttempts = opts.maxAttempts || 1;
    const hardTotalCapMs = opts.hardTotalCapMs || (attemptCapMs * maxAttempts);

    activeWaitCtx = {
      kind: opts.kind || 'serial',
      label: opts.label || 'Command',
      attempt: 1,
      maxAttempts: maxAttempts,
      attemptCapMs: attemptCapMs,
      hardTotalCapMs: hardTotalCapMs,
      startedAt: now,
      attemptStartedAt: now,
      onTimeout: opts.onTimeout || null
    };

    setInputsDisabled(true);
    setPillAppearance('busy', opts.pillBusyText || '🟡 Transmitting...');

    if (elMxProgressBarContainer) {
      elMxProgressBarContainer.style.display = 'block';
      elMxProgressBarContainer.classList.remove('progress-timeout');
      elMxProgressText.textContent = opts.initialMessage || 'Transmitting over LoRa (916.8 MHz)...';
      elMxProgressTimer.textContent = '0 ms';
    }
    if (elMxProgressBar) {
      elMxProgressBar.value = 2;
    }

    waitingTransitionTimeout = setTimeout(function () {
      if (activeWaitCtx) {
        setPillAppearance('waiting', opts.pillWaitText || '🔵 Waiting Reply...');
        if (opts.waitMessage && activeWaitCtx.attempt === 1 && elMxProgressText) {
          elMxProgressText.textContent = opts.waitMessage;
        }
      }
    }, 280);

    timerInterval = setInterval(function () {
      if (!activeWaitCtx) {
        clearWaitTimersOnly();
        return;
      }
      const tickNow = Date.now();
      const totalElapsed = tickNow - activeWaitCtx.startedAt;
      let attemptElapsed = tickNow - activeWaitCtx.attemptStartedAt;

      // Roll local attempt visual counter for multi-retry control commands if daemon poll is mid-flight
      if (activeWaitCtx.maxAttempts > 1 && attemptElapsed >= activeWaitCtx.attemptCapMs &&
          activeWaitCtx.attempt < activeWaitCtx.maxAttempts) {
        activeWaitCtx.attempt += 1;
        activeWaitCtx.attemptStartedAt = tickNow;
        attemptElapsed = 0;
        const retryNum = activeWaitCtx.attempt - 1;
        const maxRetries = activeWaitCtx.maxAttempts - 1;
        setPillAppearance('busy', '🟡 Retry ' + retryNum + '/' + maxRetries + '...');
        if (elMxProgressText) {
          elMxProgressText.textContent = 'No ACK in ' + activeWaitCtx.attemptCapMs +
            ' ms — automatic retry ' + retryNum + '/' + maxRetries + ' (' + activeWaitCtx.label + ')...';
        }
      }

      const clampedMs = Math.min(activeWaitCtx.attemptCapMs, Math.max(0, attemptElapsed));
      if (elMxProgressTimer) {
        if (activeWaitCtx.maxAttempts > 1) {
          elMxProgressTimer.textContent = clampedMs + ' / ' + activeWaitCtx.attemptCapMs + ' ms (' +
            activeWaitCtx.attempt + '/' + activeWaitCtx.maxAttempts + ')';
        } else {
          elMxProgressTimer.textContent = clampedMs + ' ms';
        }
      }
      if (elMxProgressBar) {
        elMxProgressBar.value = Math.min(100, Math.max(3, Math.round((clampedMs / activeWaitCtx.attemptCapMs) * 100)));
      }

      // Enforce strict hard timeout ceiling — stopwatch NEVER counts indefinitely!
      if (totalElapsed >= activeWaitCtx.hardTotalCapMs) {
        const timeoutCb = activeWaitCtx.onTimeout;
        const capDisplay = activeWaitCtx.attemptCapMs + ' ms';
        finishWaitTimeout('TIMEOUT — NO REPLY', capDisplay);
        if (typeof timeoutCb === 'function') {
          timeoutCb();
        }
      }
    }, 50);
  }

  function finishWaitSuccess(summaryMsg, elapsedStr, pillText) {
    clearWaitTimersOnly();
    setInputsDisabled(false);
    setPillAppearance('ready', pillText || '🟢 Ready');

    if (elMxProgressBarContainer) {
      elMxProgressBarContainer.classList.remove('progress-timeout');
      elMxProgressBarContainer.style.display = 'block';
      if (elMxProgressText) elMxProgressText.textContent = summaryMsg || '✓ Reply received';
      if (elMxProgressTimer && elapsedStr) elMxProgressTimer.textContent = elapsedStr;
      if (elMxProgressBar) elMxProgressBar.value = 100;

      hideProgressTimeout = setTimeout(function () {
        if (!activeWaitCtx && elMxProgressBarContainer) {
          elMxProgressBarContainer.style.display = 'none';
        }
      }, 3500);
    }
  }

  function finishWaitTimeout(reasonText, capTimerText) {
    clearWaitTimersOnly();
    setInputsDisabled(false);

    const badgeMsg = reasonText || 'TIMEOUT — NO REPLY';
    setPillAppearance('timeout', 'TIMEOUT — NO REPLY');

    if (elMxProgressBarContainer) {
      elMxProgressBarContainer.style.display = 'block';
      elMxProgressBarContainer.classList.add('progress-timeout');
      if (elMxProgressText) {
        elMxProgressText.textContent = '⚠️ ' + badgeMsg + ' — Link unreachable, sleeping, or mismatched SF.';
      }
      if (elMxProgressTimer) {
        elMxProgressTimer.textContent = capTimerText || 'TIMEOUT';
      }
      if (elMxProgressBar) {
        elMxProgressBar.value = 100;
      }
    }
  }

  function finishWaitError(errMsg) {
    clearWaitTimersOnly();
    setInputsDisabled(false);
    setPillAppearance('error', errMsg || 'Error');
    if (elMxProgressBarContainer) {
      elMxProgressBarContainer.classList.add('progress-timeout');
      if (elMxProgressText) elMxProgressText.textContent = '🔴 ' + (errMsg || 'Communication error');
    }
  }

  // Evaluate Sleep-Aware Guard from daemon telemetry + client safety rules
  function isNodeSleepingOrUnreachable(node, heartbeatTimeoutSec) {
    if (!node || !node.last_seen_epoch || node.last_seen_epoch <= 0) {
      return true;
    }
    if (node.sleeping_or_unreachable === true || node.unreachable === true) {
      return true;
    }
    const hbLimit = heartbeatTimeoutSec || HEARTBEAT_TIMEOUT_SEC;
    const ackAge = typeof node.ack_seconds_ago === 'number' ? node.ack_seconds_ago : -1;
    const pktAge = typeof node.seconds_ago === 'number' ? node.seconds_ago : -1;
    if ((ackAge < 0 || ackAge > hbLimit) && (pktAge < 0 || pktAge > hbLimit)) {
      return true;
    }
    const holdRem = typeof node.holdoff_rem_sec === 'number' ? node.holdoff_rem_sec : 0;
    if (!node.maintenance_lock && !node.scheduled_window && holdRem <= 0) {
      return true;
    }
    return false;
  }

  // Schedule next state poll (faster while waiting for control/ping ACK, never overlapping)
  function scheduleNextPoll() {
    if (pollTimeoutHandle) {
      clearTimeout(pollTimeoutHandle);
    }
    const delay = trackedCtrlCmd ? POLL_FAST_MS : POLL_IDLE_MS;
    pollTimeoutHandle = setTimeout(fetchState, delay);
  }

  // Fetch Gateway & Node State with non-overlapping guard & AbortController
  async function fetchState() {
    if (isFetchingState) {
      scheduleNextPoll();
      return;
    }
    isFetchingState = true;
    const ctrl = typeof AbortController !== 'undefined' ? new AbortController() : null;
    const abortTimer = ctrl ? setTimeout(function () { ctrl.abort(); }, FETCH_STATE_TIMEOUT_MS) : null;

    try {
      const fetchOpts = ctrl ? { signal: ctrl.signal } : {};
      const response = await fetch(API_URL + '?t=' + Date.now(), fetchOpts);
      if (response.ok) {
        const data = await response.json();
        renderState(data);
      }
    } catch (err) {
      // Non-fatal poll timeout or transient network blip
    } finally {
      if (abortTimer) clearTimeout(abortTimer);
      isFetchingState = false;
      scheduleNextPoll();
    }
  }

  // Reconcile tracked control/PING command status reported by daemon
  function reconcileTrackedCommand(lastCmd) {
    if (!trackedCtrlCmd || !lastCmd) return;
    if (lastCmd.id !== trackedCtrlCmd.id) return;

    if (lastCmd.status === 'pending') {
      if (activeWaitCtx && typeof lastCmd.attempt === 'number' && lastCmd.attempt > activeWaitCtx.attempt) {
        activeWaitCtx.attempt = lastCmd.attempt;
        activeWaitCtx.attemptStartedAt = Date.now();
        const retryNum = lastCmd.attempt - 1;
        const maxRetries = (lastCmd.max_attempts || activeWaitCtx.maxAttempts) - 1;
        setPillAppearance('busy', '🟡 Retry ' + retryNum + '/' + maxRetries + '...');
        if (elMxProgressText) {
          elMxProgressText.textContent = lastCmd.message ||
            ('Retrying ' + trackedCtrlCmd.label + ' (' + lastCmd.attempt + '/' + lastCmd.max_attempts + ')...');
        }
      }
    } else if (lastCmd.status === 'ack') {
      const doneCmd = trackedCtrlCmd;
      trackedCtrlCmd = null;
      const rtt = lastCmd.rtt_ms || lastCmd.elapsed_ms || 0;
      const sf = lastCmd.sf || currentSf;
      if (doneCmd.isPing) {
        if (elTxtPingDesc) {
          elTxtPingDesc.textContent = '✓ PONG: ' + rtt + ' ms (SF' + sf + ')';
          elTxtPingDesc.className = 'sub-text text-success';
        }
        appendTerminal('PONG 🠔', 'Node ' + doneCmd.nodeId + ' awake on SF' + sf + ' — RTT ' + rtt + ' ms');
        finishWaitSuccess('✓ PONG received from Node ' + doneCmd.nodeId + ' on SF' + sf, rtt + ' ms', '🟢 Node Awake (' + rtt + ' ms)');
      } else {
        if (doneCmd.action === 'set_schedule' && elMsgScheduleSaved) {
          elMsgScheduleSaved.textContent = '✓ Schedule confirmed by Node ' + doneCmd.nodeId + ' (' + rtt + ' ms).';
          elMsgScheduleSaved.className = 'alert-status';
          elMsgScheduleSaved.style.display = 'block';
          setTimeout(function () { elMsgScheduleSaved.style.display = 'none'; }, 4000);
        }
        appendTerminal('ACK 🠔', doneCmd.label + ' confirmed (' + rtt + ' ms, SF' + sf + ')');
        finishWaitSuccess('✓ ' + doneCmd.label + ' confirmed by remote node', rtt + ' ms', '🟢 Ready');
      }
    } else if (lastCmd.status === 'timeout') {
      const failedCmd = trackedCtrlCmd;
      trackedCtrlCmd = null;
      if (failedCmd.isPing && elTxtPingDesc) {
        elTxtPingDesc.textContent = '⚠️ TIMEOUT — NO REPLY';
        elTxtPingDesc.className = 'sub-text text-danger';
      }
      if (failedCmd.action === 'set_schedule' && elMsgScheduleSaved) {
        elMsgScheduleSaved.textContent = '⚠️ TIMEOUT — NO REPLY: Node did not acknowledge schedule update.';
        elMsgScheduleSaved.className = 'alert-status alert-error';
        elMsgScheduleSaved.style.display = 'block';
      }
      appendTerminal('TIMEOUT', 'TIMEOUT — NO REPLY for ' + failedCmd.label +
        ' (' + (lastCmd.attempt || failedCmd.maxAttempts) + ' attempt(s))');
      finishWaitTimeout('TIMEOUT — NO REPLY (' + failedCmd.label + ')', CTRL_ATTEMPT_TIMEOUT_MS + ' ms');
      // Re-sync button states from actual node state
      updateStayAwakeButton(currentLockState);
      updateSfButtons(currentSf);
    }
  }

  // Render Data into UI
  function renderState(data) {
    if (!data) return;

    const hbTimeoutSec = (data.gateway && data.gateway.heartbeat_timeout_sec) || HEARTBEAT_TIMEOUT_SEC;

    // 1. Gateway Status & Tracked Command Reconciliation
    if (data.gateway) {
      if (data.gateway.utc_time) {
        elGatewayUtc.textContent = data.gateway.utc_time;
      }
      if (data.gateway.tcp_port) {
        elTcpPort.textContent = 'PORT ' + data.gateway.tcp_port;
      }
      if (data.gateway.current_sf) {
        currentSf = data.gateway.current_sf;
        if (!trackedCtrlCmd || trackedCtrlCmd.action !== 'set_sf') {
          updateSfButtons(currentSf);
        }
      }
      if (data.gateway.mawson_time) {
        elGatewayUtc.textContent = data.gateway.mawson_time;
      }
      if (typeof data.gateway.commissioning_mode === 'boolean') {
        currentCommissionMode = data.gateway.commissioning_mode;
        if (elBtnToggleNodeWifi) {
    elBtnToggleNodeWifi.addEventListener('click', function () {
      const nextState = !currentNodeWifiActive;
      elBtnToggleNodeWifi.className = 'btn-toggle ' + (nextState ? 'btn-lock-on' : 'btn-lock-off');
      if (elTxtNodeWifi) elTxtNodeWifi.textContent = nextState ? 'HENDO WIFI: ON' : 'HENDO WIFI: OFF';
      sendTrackedControlAction(
        'set_remote_commission_wifi',
        { enabled: nextState },
        'Hendo Setup Wi-Fi ' + (nextState ? 'ON' : 'OFF'),
        false
      );
    });
  }

  if (elBtnToggleCommission) {
          if (currentCommissionMode) {
            elBtnToggleCommission.className = 'btn-toggle btn-lock-on';
            if (elTxtCommission) elTxtCommission.textContent = 'BEACONS: ON (1/min)';
            if (elTxtCommissionDesc) elTxtCommissionDesc.textContent = 'Stays ON until turned OFF';
          } else {
            elBtnToggleCommission.className = 'btn-toggle btn-lock-off';
            if (elTxtCommission) elTxtCommission.textContent = 'BEACONS: OFF';
            if (elTxtCommissionDesc) elTxtCommissionDesc.textContent = '1/min beacon (phone can also ping anytime)';
          }
        }
      }
      if (data.gateway.last_cmd) {
        reconcileTrackedCommand(data.gateway.last_cmd);
      }
      if (typeof data.gateway.menu_active === 'boolean' && !activeWaitCtx) {
        updateMenuSessionBadge(data.gateway.menu_active, data.gateway.menu_prompt);
      }
    }

    // 2. Active Node Details
    const node = (data.nodes && data.nodes[String(currentNodeId)]) || {};
    const wakeHr = (node.schedule_config && node.schedule_config.wake_hour_utc !== undefined)
      ? node.schedule_config.wake_hour_utc : 7;
    const mawsonWakeHr = (wakeHr + 5) % 24;
    const wakeStr = String(mawsonWakeHr).padStart(2, '0') + ':00 Mawson (' + String(wakeHr).padStart(2, '0') + ':00 UTC)';

    currentLockState = !!(node.maintenance_lock || node.prearm_stay_awake);
    if (!trackedCtrlCmd || trackedCtrlCmd.action !== 'set_maintenance_lock') {
      updateStayAwakeButton(currentLockState);
      if (node.prearm_stay_awake && !node.maintenance_lock && elTxtStayAwake) {
        elTxtStayAwake.textContent = 'STAY AWAKE: ARMED';
      }
    }

    currentNodeWifiActive = !!node.commission_wifi_active;
    if (elBtnToggleNodeWifi && elTxtNodeWifi && (!trackedCtrlCmd || trackedCtrlCmd.action !== 'set_remote_commission_wifi')) {
      elBtnToggleNodeWifi.className = 'btn-toggle ' + (currentNodeWifiActive ? 'btn-lock-on' : 'btn-lock-off');
      elTxtNodeWifi.textContent = currentNodeWifiActive ? 'HENDO WIFI: ON' : 'HENDO WIFI: OFF';
    }

    // Sleep-Aware UI Guard Evaluation
    currentNodeUnreachable = isNodeSleepingOrUnreachable(node, hbTimeoutSec);

    if (currentNodeUnreachable) {
      elBadgeLiveState.textContent = 'SLEEPING / UNREACHABLE';
      elBadgeLiveState.className = 'state-badge badge-unreachable';
      elTxtLockDesc.textContent = (node.prearm_stay_awake ? 'ARMED for ' : 'Next wake: ') + wakeStr;

      if (elSleepGuardBanner) {
        elSleepGuardBanner.style.display = 'flex';
        if (elTxtSleepGuardMsg) {
          const ackInfo = (node.ack_seconds_ago !== undefined && node.ack_seconds_ago >= 0)
            ? ('Last ACK ' + node.ack_seconds_ago + 's ago (>' + hbTimeoutSec + 's heartbeat limit)')
            : 'No heartbeat ACK received yet';
          elTxtSleepGuardMsg.textContent = ackInfo +
            ' and Stay Awake is not locked. Next scheduled wake: ' + wakeStr +
            ' — avoid waiting on commands or click "Reset Timer / Ping Node" to probe.';
        }
      }
      if (!activeWaitCtx && elMxStatusPill && !elMxStatusPill.classList.contains('status-timeout')) {
        setPillAppearance('sleeping', 'SLEEPING / UNREACHABLE');
      }
    } else {
      if (elSleepGuardBanner) {
        elSleepGuardBanner.style.display = 'none';
      }
      if (!activeWaitCtx && elMxStatusPill && elMxStatusPill.classList.contains('status-sleeping')) {
        setPillAppearance('ready', '🟢 Ready (Port 9001)');
      }

      if (node.maintenance_lock) {
        elBadgeLiveState.textContent = 'MAINTENANCE LOCK';
        elBadgeLiveState.className = 'state-badge badge-lock';
        elTxtLockDesc.textContent = 'Node locked awake 24/7';
      } else if (node.activity_hold && (node.holdoff_rem_sec || 0) > 0) {
        const remSec = node.holdoff_rem_sec || 0;
        const remM = Math.floor(remSec / 60);
        const remS = remSec % 60;
        const timeStr = String(remM).padStart(2, '0') + ':' + String(remS).padStart(2, '0');
        elBadgeLiveState.textContent = 'AWAKE - IDLE HOLD (' + timeStr + ')';
        elBadgeLiveState.className = 'state-badge badge-idle-hold';
        elTxtLockDesc.textContent = 'Watchdog active (resets on traffic)';
      } else if (node.scheduled_window) {
        elBadgeLiveState.textContent = 'AWAKE - SCHEDULED';
        elBadgeLiveState.className = 'state-badge badge-scheduled';
        elTxtLockDesc.textContent = 'Inside scheduled daily window';
      } else {
        elBadgeLiveState.textContent = 'SLEEPING / UNREACHABLE';
        elBadgeLiveState.className = 'state-badge badge-unreachable';
        elTxtLockDesc.textContent = 'Next wake window: ' + wakeStr;
      }
    }

    // Last contact & heartbeat age
    if (node.last_seen_epoch && node.last_seen_epoch > 0) {
      const secAgo = node.seconds_ago !== undefined ? node.seconds_ago : -1;
      if (secAgo >= 0) {
        elTxtLastContact.textContent = 'Last contact: ' + secAgo + 's ago' +
          (currentNodeUnreachable ? ' • Wake ' + wakeStr : '');
      } else {
        elTxtLastContact.textContent = 'Last contact: ' + (node.last_seen_str || '--');
      }
    } else {
      elTxtLastContact.textContent = 'No packets yet • Wake ' + wakeStr;
    }

    // RF Metrics
    const hasPackets = node.link && node.link.packet_count > 0;
    const rssi = hasPackets ? node.link.rssi_dbm : -120.0;
    const snr = hasPackets ? node.link.snr_db : 0.0;
    elValRssi.innerHTML = (hasPackets ? rssi.toFixed(1) : '--') + ' <small>dBm</small>';
    elValSnr.textContent = 'SNR: ' + (hasPackets ? ((snr >= 0 ? '+' : '') + snr.toFixed(1) + ' dB') : '--');
    elSignalBarFill.style.width = (hasPackets ? calcSignalPercent(rssi) : 0) + '%';

    // Telemetry
    if (node.telemetry) {
      const vbat = node.telemetry.vbat_mv || 5000;
      elValVbat.innerHTML = (vbat / 1000.0).toFixed(1) + ' <small>V (USB-C)</small>';
      const temp = node.telemetry.temp_c || 21.5;
      elValTemp.innerHTML = temp.toFixed(1) + ' <small>°C</small>';
    }

    // Switched Vext & Dead-Man Fallback status
    if (currentNodeUnreachable) {
      elValVext.textContent = 'OFF / ASLEEP';
      elValVext.className = 'telem-val text-muted';
    } else if (node.vext_enabled !== undefined) {
      elValVext.textContent = node.vext_enabled ? '3.3V ON' : 'POWER OFF';
      elValVext.className = node.vext_enabled ? 'telem-val text-success' : 'telem-val text-muted';
    }

    if (node.sf_fallback_active) {
      elValFallback.textContent = 'ACTIVE (60s)';
      elValFallback.className = 'telem-val text-warning';
    } else {
      elValFallback.textContent = 'Inactive';
      elValFallback.className = 'telem-val text-muted';
    }

    // Schedule Form (only update if user is not actively editing it)
    if (!scheduleFormTouched && node.schedule_config) {
      elInpWakeHour.value = node.schedule_config.wake_hour_utc !== undefined ? node.schedule_config.wake_hour_utc : 0;
      elInpDuration.value = node.schedule_config.duration_min || 60;
      elInpHoldoff.value = node.schedule_config.holdoff_min || 10;
    }

    // Packet Log Table
    if (data.packet_log && Array.isArray(data.packet_log)) {
      renderPacketLog(data.packet_log);
    }
  }

  // Decode hex LoRa frame into human-readable ASCII / label (no raw hex clutter)
  function decodePacketChars(hexStr) {
    if (!hexStr || typeof hexStr !== 'string') return '—';
    const clean = hexStr.replace(/[^0-9A-Fa-f]/g, '');
    if (clean.length < 2) return '—';
    const bytes = [];
    for (let i = 0; i + 1 < clean.length; i += 2) {
      bytes.push(parseInt(clean.substr(i, 2), 16));
    }

    function bytesToAscii(arr) {
      let out = '';
      for (let i = 0; i < arr.length; i++) {
        const b = arr[i];
        if (b === 0x1B) out += '[ESC]';
        else if (b === 0x0D) out += '↵';
        else if (b === 0x0A) out += ' ';
        else if (b >= 32 && b <= 126) out += String.fromCharCode(b);
        else out += '·';
      }
      return out.trim() || '(control bytes)';
    }

    // Standard Mawson MX frame: [0x4D 'M', 0x58 'X', node_id, pkt_type, seq_lo, seq_hi, flags, ...payload..., crc_lo, crc_hi]
    if (bytes.length >= 9 && bytes[0] === 0x4D && bytes[1] === 0x58) {
      const ptype = bytes[3];
      const payload = bytes.slice(7, bytes.length - 2);
      if (ptype === 0x01) {
        return bytesToAscii(payload);
      }
      if (ptype === 0x02 && payload.length >= 4) {
        const cmdNames = {
          0x10: 'Set Stay Awake = ' + (payload[1] ? 'ON' : 'OFF'),
          0x11: 'Switch SF -> SF' + payload[1],
          0x12: 'Set Schedule ' + String(payload[1]).padStart(2, '0') + ':00 UTC (' + payload[2] + 'm)',
          0x13: 'Status Poll',
          0x14: 'Confirm SF',
          0x15: 'Node Wi-Fi = ' + (payload[1] ? 'ON' : 'OFF'),
          0x16: 'Sleep Now (' + payload[1] + 'm)',
          0x17: 'Rehearsal ' + (payload[1] ? 'PASSED' : 'FAILED')
        };
        return cmdNames[payload[0]] || ('Control Cmd 0x' + payload[0].toString(16).toUpperCase());
      }
      if (ptype === 0x03 && payload.length >= 1) {
        const ackNames = {
          0x00: 'Heartbeat OK',
          0x04: 'Ping / Wake Reply',
          0x10: 'Stay Awake Confirmed',
          0x11: 'SF Switch Confirmed',
          0x12: 'Schedule Saved',
          0x13: 'Status Reply',
          0x15: 'Wi-Fi Mode Confirmed',
          0x16: 'Sleep Command Accepted',
          0xFE: 'Rehearsal Wake Notice',
          0xFF: 'Entering Deep Sleep'
        };
        return ackNames[payload[0]] || 'Node ACK';
      }
      if (ptype === 0x04) return 'Ping / Wake Request';
      if (ptype === 0x05) return 'Commissioning RSSI Beacon';
    }
    return bytesToAscii(bytes);
  }

  // Render Packet Log Rows
  function renderPacketLog(packets) {
    elTxtPacketCount.textContent = packets.length + ' Packets';
    if (packets.length === 0) return;

    let html = '';
    for (let i = 0; i < Math.min(packets.length, 15); i++) {
      const p = packets[i];
      const rawDir = p.dir || 'RX';
      const dirClass = rawDir.toLowerCase().indexOf('tx') === 0 ? 'tx'
        : (rawDir.toLowerCase() === 'err' ? 'err' : 'rx');
      const rssiStr = p.rssi !== undefined ? p.rssi.toFixed(1) + ' dBm' : '--';
      const snrStr = p.snr !== undefined ? (p.snr >= 0 ? '+' : '') + p.snr.toFixed(1) + ' dB' : '--';
      const decodedText = decodePacketChars(p.hex || '');

      html += '<tr>' +
        '<td>' + escapeHtml(p.time || '--') + '</td>' +
        '<td><span class="badge-dir ' + dirClass + '">' + escapeHtml(rawDir) + '</span></td>' +
        '<td>SF' + (p.sf || 9) + '</td>' +
        '<td>' + rssiStr + '</td>' +
        '<td>' + snrStr + '</td>' +
        '<td>' + escapeHtml(p.summary || '') + '</td>' +
        '<td class="text-muted" title="Raw hex: ' + escapeHtml(p.hex || '') + '">' + escapeHtml(decodedText) + '</td>' +
        '</tr>';
    }
    elTblPacketLog.innerHTML = html;
  }

  function escapeHtml(str) {
    return String(str).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  }

  // Update Visuals for Stay Awake Toggle
  function updateStayAwakeButton(isLocked) {
    if (isLocked) {
      elBtnToggleStayAwake.className = 'btn-toggle btn-lock-on';
      elIconStayAwake.textContent = '🔒';
      elTxtStayAwake.textContent = 'STAY AWAKE: ON';
    } else {
      elBtnToggleStayAwake.className = 'btn-toggle btn-lock-off';
      elIconStayAwake.textContent = '🔓';
      elTxtStayAwake.textContent = 'STAY AWAKE: OFF';
    }
  }

  // Update Visuals for SF Buttons
  function updateSfButtons(sf) {
    if (sf === 11) {
      elBtnSf9.classList.remove('active');
      elBtnSf11.classList.add('active');
      elBadgeCurrentSf.textContent = 'SF11 STORM';
      elBadgeCurrentSf.className = 'sf-pill sf-11';
    } else {
      elBtnSf9.classList.add('active');
      elBtnSf11.classList.remove('active');
      elBadgeCurrentSf.textContent = 'SF9 NORMAL';
      elBadgeCurrentSf.className = 'sf-pill sf-9';
    }
  }

  // Dispatch Tracked Control Command or Single Lightweight PING
  async function sendTrackedControlAction(action, payload, label, isSinglePing) {
    if (activeWaitCtx && !isSinglePing) return;

    const maxAttempts = isSinglePing ? 1 : (1 + CTRL_MAX_RETRIES);
    // Give daemon 400ms margin past maxAttempts * 2500ms before client fallback cutoff fires
    const clientHardCapMs = (CTRL_ATTEMPT_TIMEOUT_MS * maxAttempts) + 400;

    startBoundedWait({
      kind: isSinglePing ? 'ping' : 'ctrl',
      label: label,
      attemptCapMs: CTRL_ATTEMPT_TIMEOUT_MS,
      maxAttempts: maxAttempts,
      hardTotalCapMs: clientHardCapMs,
      pillBusyText: isSinglePing ? '🟡 Pinging Node...' : '🟡 Sending Command...',
      pillWaitText: isSinglePing ? '🔵 Awaiting PONG...' : '🔵 Awaiting Node ACK...',
      initialMessage: isSinglePing
        ? ('Sending lightweight PING to Node ' + currentNodeId + ' on SF' + currentSf + ' (2,500 ms cap)...')
        : ('Transmitting ' + label + ' to Node ' + currentNodeId + ' (2,500 ms/attempt, up to 2 retries)...'),
      waitMessage: isSinglePing
        ? ('Listening for Node ' + currentNodeId + ' ACK on SF' + currentSf + '...')
        : ('Awaiting ACK for ' + label + ' (attempt 1/' + maxAttempts + ')...'),
      onTimeout: function () {
        trackedCtrlCmd = null;
        if (isSinglePing && elTxtPingDesc) {
          elTxtPingDesc.textContent = '⚠️ TIMEOUT — NO REPLY';
          elTxtPingDesc.className = 'sub-text text-danger';
        }
        appendTerminal('TIMEOUT', 'TIMEOUT — NO REPLY for ' + label);
        updateStayAwakeButton(currentLockState);
        updateSfButtons(currentSf);
      }
    });

    const ctrl = typeof AbortController !== 'undefined' ? new AbortController() : null;
    const postAbortTimer = ctrl ? setTimeout(function () { ctrl.abort(); }, CTRL_ATTEMPT_TIMEOUT_MS) : null;

    try {
      const body = Object.assign({ action: action, node_id: currentNodeId }, payload || {});
      const res = await fetch(API_URL, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
        signal: ctrl ? ctrl.signal : undefined
      });
      const data = await res.json();
      if (data && data.success && data.command) {
        trackedCtrlCmd = {
          id: data.command.id,
          action: action,
          nodeId: currentNodeId,
          label: label,
          isPing: !!isSinglePing,
          maxAttempts: maxAttempts
        };
        scheduleNextPoll();
      } else {
        trackedCtrlCmd = null;
        finishWaitError((data && data.error) || 'Failed queueing command');
      }
    } catch (err) {
      trackedCtrlCmd = null;
      finishWaitTimeout('TIMEOUT — NO REPLY (Gateway unreachable)', CTRL_ATTEMPT_TIMEOUT_MS + ' ms');
    } finally {
      if (postAbortTimer) clearTimeout(postAbortTimer);
    }
  }

  // One-Click Reset Timer & Lightweight Ping Handler
  async function resetTimerAndPingNode() {
    // 1. Immediately abort any stuck serial HTTP request & clear all wait timers
    if (activeSerialAbort) {
      try { activeSerialAbort.abort(); } catch (e) { /* ignore */ }
      activeSerialAbort = null;
    }
    trackedCtrlCmd = null;
    clearWaitTimersOnly();
    setInputsDisabled(false);

    if (elTxtPingDesc) {
      elTxtPingDesc.textContent = 'Probing Node ' + currentNodeId + ' on SF' + currentSf + '...';
      elTxtPingDesc.className = 'sub-text';
    }
    appendTerminal('PING ➔', 'Reset wait timer & sent single PING to Node ' + currentNodeId + ' (SF' + currentSf + ')');

    // 2. Dispatch single lightweight PING packet (2,500 ms cap, 0 retries)
    await sendTrackedControlAction('ping_node', {}, 'PING Node ' + currentNodeId, true);
  }

  // One-Click Hardware Wake-on-LoRa Handler (300-symbol preamble -> SX1262 DIO1 EXT0)
  async function wakeNodeNow() {
    if (activeSerialAbort) {
      try { activeSerialAbort.abort(); } catch (e) { /* ignore */ }
      activeSerialAbort = null;
    }
    trackedCtrlCmd = null;
    clearWaitTimersOnly();
    setInputsDisabled(false);

    if (elTxtPingDesc) {
      elTxtPingDesc.textContent = '⚡ Sending 1.2s Wake-on-LoRa preamble to Node ' + currentNodeId + '...';
      elTxtPingDesc.className = 'sub-text';
    }
    appendTerminal('WAKE ➔', 'Transmitting 300-symbol Wake-on-LoRa preamble (+WAKE) to Node ' + currentNodeId + ' (SF' + currentSf + ')');

    const wakeAttemptCapMs = 5200;
    const wakeMaxAttempts = 2;
    const wakeHardCapMs = (wakeAttemptCapMs * wakeMaxAttempts) + 500;

    startBoundedWait({
      kind: 'ping',
      label: 'Wake Node ' + currentNodeId,
      attemptCapMs: wakeAttemptCapMs,
      maxAttempts: wakeMaxAttempts,
      hardTotalCapMs: wakeHardCapMs,
      pillBusyText: '⚡ Waking Hendo...',
      pillWaitText: '🔵 Awaiting Wake ACK...',
      initialMessage: 'Transmitting 1.2s Wake-on-LoRa preamble to Node ' + currentNodeId + ' (SF' + currentSf + ')...',
      waitMessage: 'Waiting for Mount Henderson ESP32 to boot and send wake ACK (~2-3s)...',
      onTimeout: function () {
        trackedCtrlCmd = null;
        if (elTxtPingDesc) {
          elTxtPingDesc.textContent = '⚠️ Wake timed out — check link or try again';
          elTxtPingDesc.className = 'sub-text text-danger';
        }
        appendTerminal('TIMEOUT', 'Wake-on-LoRa timed out — no wake ACK from Node ' + currentNodeId);
      }
    });

    try {
      const res = await fetch(API_URL, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ action: 'wake_node', node_id: currentNodeId })
      });
      const data = await res.json();
      if (data && data.success && data.command) {
        trackedCtrlCmd = {
          id: data.command.id,
          action: 'wake_node',
          nodeId: currentNodeId,
          label: 'Wake Node ' + currentNodeId,
          isPing: true,
          maxAttempts: wakeMaxAttempts
        };
        scheduleNextPoll();
      } else {
        trackedCtrlCmd = null;
        finishWaitError((data && data.error) || 'Failed queueing wake command');
      }
    } catch (err) {
      trackedCtrlCmd = null;
      finishWaitTimeout('TIMEOUT — NO REPLY (Gateway unreachable)', wakeAttemptCapMs + ' ms');
    }
  }

  // Execute Serial Request (Auto-Query or Direct Command) with strict hard cap
  async function runSerialTransaction(payload, desc, txLogLine, customCapMs) {
    if (activeWaitCtx) return;

    const capMs = customCapMs || SERIAL_MAX_TIMEOUT_MS;

    if (activeSerialAbort) {
      try { activeSerialAbort.abort(); } catch (e) { /* ignore */ }
    }
    const abortCtrl = typeof AbortController !== 'undefined' ? new AbortController() : null;
    activeSerialAbort = abortCtrl;

    appendTerminal('TX ➔', txLogLine);

    startBoundedWait({
      kind: 'serial',
      label: desc,
      attemptCapMs: capMs,
      maxAttempts: 1,
      hardTotalCapMs: capMs,
      pillBusyText: '🟡 Transmitting...',
      pillWaitText: '🔵 Waiting Reply...',
      initialMessage: 'Transmitting ' + desc + ' over LoRa RF (916.8 MHz)...',
      waitMessage: 'Awaiting MX921 serial reply over LoRa (' + (capMs / 1000).toFixed(1) + 's max cap)...',
      onTimeout: function () {
        if (activeSerialAbort) {
          try { activeSerialAbort.abort(); } catch (e) { /* ignore */ }
          activeSerialAbort = null;
        }
        appendTerminal('TIMEOUT', 'TIMEOUT — NO REPLY after ' + capMs + ' ms (' + desc + ')');
      }
    });

    try {
      const res = await fetch(API_URL, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
        signal: abortCtrl ? abortCtrl.signal : undefined
      });

      // Ignore if user already clicked Reset or hard timeout already fired
      if (activeSerialAbort !== abortCtrl) return;
      activeSerialAbort = null;

      let data = null;
      try {
        data = await res.json();
      } catch (parseErr) {
        finishWaitTimeout('TIMEOUT — NO REPLY', capMs + ' ms');
        appendTerminal('ERR', 'Invalid gateway response');
        return;
      }

      if (data && data.success && data.output) {
        const elapsedMs = Math.min(capMs, data.elapsed_ms || 0);
        const note = data.partial_timeout ? ' (partial before timeout)' : '';
        if (typeof data.menu_active === 'boolean') {
          updateMenuSessionBadge(data.menu_active, data.menu_prompt);
        }
        finishWaitSuccess(
          '✓ Reply received (' + data.output.length + ' bytes)' + note,
          elapsedMs + ' ms',
          '🟢 Ready (' + elapsedMs + ' ms)'
        );
        appendTerminal('RX 🠔', data.output);
        applyParsedData(data.parsed);
        fetchState();
      } else if (data && (data.timeout || !data.output)) {
        const tMs = Math.min(capMs, data.elapsed_ms || capMs);
        finishWaitTimeout(data.error || 'TIMEOUT — NO REPLY', tMs + ' ms');
        appendTerminal('TIMEOUT', (data.error || 'TIMEOUT — NO REPLY') + ' (' + tMs + ' ms)');
      } else {
        finishWaitError((data && data.error) || 'Command failed');
        appendTerminal('ERR', (data && data.error) || 'Command failed');
      }
    } catch (err) {
      if (activeSerialAbort !== abortCtrl) return;
      activeSerialAbort = null;
      if (err && err.name === 'AbortError') {
        finishWaitTimeout('TIMEOUT — NO REPLY', capMs + ' ms');
      } else {
        finishWaitTimeout('TIMEOUT — NO REPLY (Network error)', capMs + ' ms');
        appendTerminal('ERR', String(err));
      }
    }
  }

  function appendTerminal(prefix, text) {
    if (!elTxtTerminalOut) return;
    const timeStr = new Date().toTimeString().split(' ')[0];
    const line = '\n[' + timeStr + '] ' + (prefix ? prefix + ' ' : '') + text;
    elTxtTerminalOut.textContent += line;
    elTxtTerminalOut.scrollTop = elTxtTerminalOut.scrollHeight;
  }

  function applyParsedData(parsed) {
    if (!parsed) return;
    if (parsed.model_number && elLblMxModel) elLblMxModel.textContent = parsed.model_number;
    if (parsed.serial_number && elLblMxSerial) elLblMxSerial.textContent = parsed.serial_number;
    if (parsed.firmware_version && elLblMxVersion) elLblMxVersion.textContent = 'v' + parsed.firmware_version;

    if (parsed.tx_freq_mhz && elLblTxFreq) elLblTxFreq.innerHTML = escapeHtml(parsed.tx_freq_mhz) + ' <small>MHz</small>';
    if (parsed.rx_freq_mhz && elLblRxFreq) elLblRxFreq.innerHTML = escapeHtml(parsed.rx_freq_mhz) + ' <small>MHz</small>';
    if (parsed.tx_ctcss_hz && elLblTxCtcss) elLblTxCtcss.innerHTML = escapeHtml(parsed.tx_ctcss_hz) + ' <small>Hz</small>';
    if (parsed.rx_ctcss_hz && elLblRxCtcss) elLblRxCtcss.innerHTML = escapeHtml(parsed.rx_ctcss_hz) + ' <small>Hz</small>';
    if (parsed.tx_power_w && elLblTxPower) elLblTxPower.innerHTML = escapeHtml(parsed.tx_power_w) + ' <small>W</small>';
    if ((parsed.duplex || parsed.bandwidth) && elLblDuplexBw) {
      elLblDuplexBw.textContent = (parsed.duplex || 'Simplex') + ' / ' + (parsed.bandwidth || 'WIDE');
    }
  }

  function executeAutoQuery(queryType, params, desc) {
    const payload = Object.assign({
      action: 'mx921_auto_query',
      query: queryType,
      node_id: currentNodeId
    }, params || {});
    return runSerialTransaction(
      payload,
      desc,
      'Running query: ' + desc + '...',
      MULTI_STEP_TIMEOUT_MS
    );
  }

  function sendEscKey() {
    const payload = {
      action: 'mx921_esc',
      node_id: currentNodeId
    };
    return runSerialTransaction(payload, 'ESC (Back / Exit)', '⎋ ESC (0x1B)', SERIAL_MAX_TIMEOUT_MS);
  }

  function executeCustomCmd(cmdStr) {
    if (cmdStr === null || cmdStr === undefined) return;
    const trimmed = cmdStr.trim();
    const clean = trimmed.toUpperCase();
    if (!clean) return;

    // Standalone ESC / Back commands (case-insensitive)
    if (clean === 'ESC' || clean === 'ESCAPE' || clean === 'BACK' || clean === '\\E' || clean === '\\X1B') {
      return sendEscKey();
    }

    // Explicit multi-letter menu shortcuts always jump cleanly to target menu
    if (clean === 'CONFIG') {
      return executeAutoQuery('config', {}, 'Configuration Menu');
    }
    if (clean === 'CHANNEL' || clean === 'CH1') {
      return executeAutoQuery('channel', { channel: 1 }, 'Channel 1');
    }
    if (clean === 'ALIGN') {
      return executeAutoQuery('alignment', {}, 'Alignment Menu');
    }
    if (clean === 'RMENU' || clean === 'MENU') {
      return executeAutoQuery('identity', {}, 'Main Menu');
    }

    // Single-letter smart shortcuts ONLY when repeater is NOT already inside an open menu
    // (so 'A' inside Configuration Menu selects Alarm Configuration, 'E' inside Channel Edit selects Edit Channel, etc.)
    if (!mxMenuActive) {
      if (clean === 'C') {
        return executeAutoQuery('config', {}, 'Configuration Menu');
      }
      if (clean === 'E') {
        return executeAutoQuery('channel', { channel: 1 }, 'Channel 1');
      }
      if (clean === 'A') {
        return executeAutoQuery('alignment', {}, 'Alignment Menu');
      }
    }

    const label = clean === 'ENTER' ? 'Enter (CR)' : ('[' + trimmed + ']');
    const payload = {
      action: 'mx921_cmd',
      cmd: clean === 'ENTER' ? 'ENTER' : trimmed,
      node_id: currentNodeId
    };
    return runSerialTransaction(payload, 'Command ' + label, label);
  }

  // =========================================================================
  // Control Bar & Hub Event Listeners
  // =========================================================================
  elSelNode.addEventListener('change', async function () {
    currentNodeId = parseInt(this.value, 10);
    try {
      await fetch(API_URL, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ action: 'select_node', node_id: currentNodeId })
      });
    } catch (e) { /* ignore */ }
    fetchState();
  });

  elBtnToggleStayAwake.addEventListener('click', function () {
    const nextState = !currentLockState;
    updateStayAwakeButton(nextState);
    sendTrackedControlAction(
      'set_maintenance_lock',
      { enabled: nextState },
      'Stay Awake ' + (nextState ? 'ON' : 'OFF'),
      false
    );
  });

  if (elBtnToggleNodeWifi) {
    elBtnToggleNodeWifi.addEventListener('click', function () {
      const nextState = !currentNodeWifiActive;
      elBtnToggleNodeWifi.className = 'btn-toggle ' + (nextState ? 'btn-lock-on' : 'btn-lock-off');
      if (elTxtNodeWifi) elTxtNodeWifi.textContent = nextState ? 'HENDO WIFI: ON' : 'HENDO WIFI: OFF';
      sendTrackedControlAction(
        'set_remote_commission_wifi',
        { enabled: nextState },
        'Hendo Setup Wi-Fi ' + (nextState ? 'ON' : 'OFF'),
        false
      );
    });
  }

  if (elBtnToggleCommission) {
    elBtnToggleCommission.addEventListener('click', async function () {
      const nextState = !currentCommissionMode;
      try {
        await fetch(API_URL, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ action: 'set_commissioning_mode', node_id: currentNodeId, enabled: nextState })
        });
      } catch (e) { /* ignore */ }
      fetchState();
    });
  }

  elBtnSf9.addEventListener('click', function () {
    if (currentSf === 9) return;
    updateSfButtons(9);
    sendTrackedControlAction('set_sf', { sf: 9 }, 'Switch to SF9 Normal', false);
  });

  elBtnSf11.addEventListener('click', function () {
    if (currentSf === 11) return;
    updateSfButtons(11);
    sendTrackedControlAction('set_sf', { sf: 11 }, 'Switch to SF11 Storm', false);
  });

  if (elBtnWakeNow) {
    elBtnWakeNow.addEventListener('click', function () {
      wakeNodeNow();
    });
  }

  if (elBtnBannerWakeNow) {
    elBtnBannerWakeNow.addEventListener('click', function () {
      wakeNodeNow();
    });
  }

  if (elBtnResetPing) {
    elBtnResetPing.addEventListener('click', function () {
      resetTimerAndPingNode();
    });
  }

  [elInpWakeHour, elInpDuration, elInpHoldoff].forEach(function (inp) {
    inp.addEventListener('input', function () {
      scheduleFormTouched = true;
    });
  });

  elBtnSaveSchedule.addEventListener('click', function () {
    const hh = parseInt(elInpWakeHour.value, 10) || 0;
    const dur = parseInt(elInpDuration.value, 10) || 60;
    const hold = parseInt(elInpHoldoff.value, 10) || 10;
    scheduleFormTouched = false;
    sendTrackedControlAction(
      'set_schedule',
      { wake_hour_utc: hh, duration_min: dur, holdoff_min: hold },
      'Schedule (' + String(hh).padStart(2, '0') + ':00 UTC, ' + dur + 'm)',
      false
    );
  });

  if (elBtnMxIdentity) {
    elBtnMxIdentity.addEventListener('click', function () {
      executeAutoQuery('identity', {}, 'Read Identity');
    });
  }

  if (elBtnMxChannel1) {
    elBtnMxChannel1.addEventListener('click', function () {
      executeAutoQuery('channel', { channel: 1 }, 'Read Channel 1');
    });
  }

  if (elBtnMxConfig) {
    elBtnMxConfig.addEventListener('click', function () {
      executeAutoQuery('config', {}, 'Configuration Menu');
    });
  }

  if (elBtnMxAlignment) {
    elBtnMxAlignment.addEventListener('click', function () {
      executeAutoQuery('alignment', {}, 'Alignment Menu');
    });
  }

  if (elBtnMxEscBack) {
    elBtnMxEscBack.addEventListener('click', function () {
      sendEscKey();
    });
  }

  if (elBtnMxResetMenu) {
    elBtnMxResetMenu.addEventListener('click', function () {
      executeAutoQuery('reset_menu', {}, 'Main Menu (RMENU)');
    });
  }

  if (elBtnCmdBarEsc) {
    elBtnCmdBarEsc.addEventListener('click', function () {
      if (elInpMxCustomCmd) elInpMxCustomCmd.value = '';
      sendEscKey();
    });
  }

  if (elBtnSendCustomCmd && elInpMxCustomCmd) {
    elBtnSendCustomCmd.addEventListener('click', function () {
      const val = elInpMxCustomCmd.value.trim();
      if (val) {
        elInpMxCustomCmd.value = '';
        executeCustomCmd(val);
      }
    });

    elInpMxCustomCmd.addEventListener('keydown', function (e) {
      if (e.key === 'Enter') {
        e.preventDefault();
        if (e.isComposing || e.keyCode === 229) {
          return;
        }
        const val = elInpMxCustomCmd.value.trim();
        if (val) {
          elInpMxCustomCmd.value = '';
          executeCustomCmd(val);
        }
      } else if (e.key === 'Escape') {
        e.preventDefault();
        e.stopPropagation();
        elInpMxCustomCmd.value = '';
        sendEscKey();
      }
    });
  }

  if (elBtnSendEsc) {
    elBtnSendEsc.addEventListener('click', function () {
      sendEscKey();
    });
  }

  // Global keyboard Escape shortcut to step back / exit repeater menu
  document.addEventListener('keydown', function (e) {
    if (e.key !== 'Escape' || e.defaultPrevented) return;
    if (activeWaitCtx) return;
    const activeEl = document.activeElement;
    if (activeEl && (activeEl === elSelNode || activeEl === elInpWakeHour ||
        activeEl === elInpDuration || activeEl === elInpHoldoff)) {
      return;
    }
    e.preventDefault();
    if (elInpMxCustomCmd) elInpMxCustomCmd.value = '';
    sendEscKey();
  });

  if (elBtnSendEnter) {
    elBtnSendEnter.addEventListener('click', function () {
      executeCustomCmd('ENTER');
    });
  }

  if (elBtnClearTerm && elTxtTerminalOut) {
    elBtnClearTerm.addEventListener('click', function () {
      elTxtTerminalOut.textContent = 'Console cleared. Ready for next command.';
    });
  }

  // Initialization
  setupGatewayIp();
  fetchState();

})();
