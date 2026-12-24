(() => {
  const SESSION_PIN_KEY = "homedesk_pin";
  const TOOLBAR_COLLAPSED_KEY = "homedesk_toolbar_collapsed";
  const FIT_MODE_KEY = "homedesk_fit_mode";
  const FIT_MODES = ["contain", "cover", "fill"];
  const FIT_MODE_LABELS = {
    contain: "Fit",
    cover: "Fill",
    fill: "Stretch",
  };
  const MODIFIER_KEY_CODES = new Set([
    "ShiftLeft",
    "ShiftRight",
    "ControlLeft",
    "ControlRight",
    "AltLeft",
    "AltRight",
    "MetaLeft",
    "MetaRight",
  ]);

  // DOM elements
  const viewport = document.getElementById("viewport");
  const videoStage = document.getElementById("video-stage");
  const remoteVideo = document.getElementById("remote-video");
  const toolbarWrap = document.getElementById("floating-toolbar");
  const toolbarToggle = document.getElementById("toolbar-toggle");
  const handleDot = document.getElementById("handle-dot");
  const handleLabel = document.getElementById("handle-label");

  const fullscreenBtn = document.getElementById("fullscreen-btn");
  const zoomBtn = document.getElementById("zoom-btn");
  const fitBtn = document.getElementById("fit-btn");
  const qualitySelect = document.getElementById("quality-select");
  const keyboardBtn = document.getElementById("keyboard-btn");
  const dragBtn = document.getElementById("drag-btn");
  const cadBtn = document.getElementById("cad-btn");
  const clipboardBtn = document.getElementById("clipboard-btn");
  const hudBtn = document.getElementById("hud-btn");
  const reconnectBtn = document.getElementById("reconnect-btn");
  const disconnectBtn = document.getElementById("disconnect-btn");

  const hud = document.getElementById("hud");
  const hudDot = document.getElementById("hud-dot");
  const hudState = document.getElementById("hud-state");
  const hudFps = document.getElementById("hud-fps");
  const hudRes = document.getElementById("hud-res");
  const hudRtt = document.getElementById("hud-rtt");

  const softKeyboardInput = document.getElementById("soft-keyboard-input");
  const toastEl = document.getElementById("toast");

  const loginModal = document.getElementById("login-modal");
  const loginForm = document.getElementById("login-form");
  const modalDot = document.getElementById("modal-dot");
  const modalStatusText = document.getElementById("modal-status-text");
  const pinInput = document.getElementById("pin-input");
  const rememberPinCheckbox = document.getElementById("remember-pin");
  const loginError = document.getElementById("login-error");
  const connectBtn = document.getElementById("connect-btn");

  // Connection & UI state
  let ws = null;
  let pc = null;
  let inputChannel = null;
  let pendingCandidates = [];
  let activeIceServers = [];
  let activePin = "";
  let intentionalDisconnect = false;
  let hudVisible = true;
  let dragMode = false;
  let dragHeld = false;
  let lastTouchCoords = null;
  let toastTimer = null;
  let statsTimer = null;
  let prevFramesDecoded = null;
  let prevStatsTimestamp = null;
  let pendingMoveCoords = null;
  let moveFlushTimer = null;
  let lastMoveSentAt = 0;
  let disconnectRecoveryTimer = null;
  let userSelectedQuality = false;

  const MOVE_THROTTLE_MS = 16;
  const DISCONNECT_RECOVERY_MS = 5000;

  // Touch gesture & zoom/pan state
  const activeTouches = new Map();
  let gestureState = null;
  const TAP_MAX_MS = 260;
  const TAP_MOVE_PX = 12;
  const LONG_PRESS_MS = 450;
  const TWO_FINGER_SCROLL_SCALE = 0.04;
  const MIN_ZOOM = 1;
  const MAX_ZOOM = 4;
  const ZOOM_ACTIVE_EPS = 1.01;
  const PINCH_START_PX = 10;
  let zoom = 1;
  let panX = 0;
  let panY = 0;
  let fitMode = "contain";
  const pressedKeys = new Set();

  // Map special keys from soft keyboard to KeyboardEvent.code values
  const SOFT_KEY_CODE_MAP = {
    Backspace: "Backspace",
    Enter: "Enter",
    Tab: "Tab",
    Escape: "Escape",
    ArrowUp: "ArrowUp",
    ArrowDown: "ArrowDown",
    ArrowLeft: "ArrowLeft",
    ArrowRight: "ArrowRight",
    Delete: "Delete",
    Home: "Home",
    End: "End",
    PageUp: "PageUp",
    PageDown: "PageDown",
  };

  function showToast(message, tone = "", durationMs = 2400) {
    if (toastTimer) {
      clearTimeout(toastTimer);
      toastTimer = null;
    }
    toastEl.textContent = message;
    toastEl.className = "toast visible" + (tone ? ` ${tone}` : "");
    toastTimer = setTimeout(() => {
      toastEl.className = "toast";
      toastTimer = null;
    }, durationMs);
  }

  function setStatus(text, state = "") {
    const dotClass = "status-dot" + (state ? ` ${state}` : "");
    handleDot.className = dotClass;
    hudDot.className = dotClass;
    modalDot.className = dotClass;
    hudState.textContent = text;
    modalStatusText.textContent = text;
    handleLabel.textContent = state === "connected" ? "Live" : "HomeDesk";
  }

  function setLoginError(message = "") {
    loginError.textContent = message;
  }

  function showLoginModal(errorMessage = "") {
    loginModal.classList.remove("hidden");
    hud.classList.add("hidden");
    setLoginError(errorMessage);
    connectBtn.disabled = false;
    pinInput.disabled = false;
  }

  function hideLoginModal() {
    loginModal.classList.add("hidden");
    setLoginError("");
    if (hudVisible) {
      hud.classList.remove("hidden");
    }
  }

  function updateControls() {
    const isConnected = Boolean(pc && pc.connectionState === "connected");
    const isActive = Boolean(ws || pc);
    disconnectBtn.disabled = !isActive;
    reconnectBtn.disabled = !(activePin || pinInput.value.trim());
    cadBtn.disabled = !isConnected;
    clipboardBtn.disabled = !isConnected;
    qualitySelect.disabled = !ws || ws.readyState !== WebSocket.OPEN;
    dragBtn.classList.toggle("active", dragMode);
    hudBtn.classList.toggle("active", hudVisible);
    keyboardBtn.classList.toggle("active", document.activeElement === softKeyboardInput);
  }

  function loadSessionPreferences() {
    try {
      const savedPin = sessionStorage.getItem(SESSION_PIN_KEY);
      if (savedPin) {
        pinInput.value = savedPin;
        rememberPinCheckbox.checked = true;
      }
    } catch {
      // sessionStorage may be unavailable in restricted contexts.
    }

    try {
      const collapsed = localStorage.getItem(TOOLBAR_COLLAPSED_KEY) === "1";
      setToolbarCollapsed(collapsed);
    } catch {
      // Ignore storage errors.
    }

    try {
      const savedFit = localStorage.getItem(FIT_MODE_KEY);
      if (savedFit && FIT_MODES.includes(savedFit)) {
        setFitMode(savedFit, { announce: false });
      } else {
        setFitMode("contain", { announce: false });
      }
    } catch {
      setFitMode("contain", { announce: false });
    }
  }

  function savePinPreference(pin) {
    try {
      if (rememberPinCheckbox.checked && pin) {
        sessionStorage.setItem(SESSION_PIN_KEY, pin);
      } else {
        sessionStorage.removeItem(SESSION_PIN_KEY);
      }
    } catch {
      // Ignore storage errors.
    }
  }

  function setToolbarCollapsed(collapsed) {
    toolbarWrap.classList.toggle("collapsed", collapsed);
    toolbarToggle.setAttribute("aria-expanded", String(!collapsed));
    try {
      localStorage.setItem(TOOLBAR_COLLAPSED_KEY, collapsed ? "1" : "0");
    } catch {
      // Ignore storage errors.
    }
  }

  function setFitMode(mode, { announce = true } = {}) {
    const nextMode = FIT_MODES.includes(mode) ? mode : "contain";
    fitMode = nextMode;
    remoteVideo.classList.remove("fit-contain", "fit-cover", "fit-fill");
    remoteVideo.classList.add(`fit-${nextMode}`);
    if (fitBtn) {
      const label = FIT_MODE_LABELS[nextMode] || "Fit";
      fitBtn.textContent = label;
      fitBtn.classList.toggle("active", nextMode !== "contain");
    }
    try {
      localStorage.setItem(FIT_MODE_KEY, nextMode);
    } catch {
      // Ignore storage errors.
    }
    if (announce) {
      showToast(`Display: ${FIT_MODE_LABELS[nextMode] || nextMode}`);
    }
  }

  function clearPendingMove() {
    if (moveFlushTimer) {
      clearTimeout(moveFlushTimer);
      moveFlushTimer = null;
    }
    pendingMoveCoords = null;
  }

  function clearDisconnectRecoveryTimer() {
    if (disconnectRecoveryTimer) {
      clearTimeout(disconnectRecoveryTimer);
      disconnectRecoveryTimer = null;
    }
  }

  function sendThrottledMove(coords) {
    if (!coords) return;
    const now = performance.now();
    const elapsed = now - lastMoveSentAt;
    if (elapsed >= MOVE_THROTTLE_MS && !moveFlushTimer) {
      lastMoveSentAt = now;
      pendingMoveCoords = null;
      sendInput({ type: "move", x: coords.x, y: coords.y });
      return;
    }
    pendingMoveCoords = coords;
    if (!moveFlushTimer) {
      const delay = Math.max(0, MOVE_THROTTLE_MS - elapsed);
      moveFlushTimer = setTimeout(() => {
        moveFlushTimer = null;
        if (pendingMoveCoords) {
          const next = pendingMoveCoords;
          pendingMoveCoords = null;
          lastMoveSentAt = performance.now();
          sendInput({ type: "move", x: next.x, y: next.y });
        }
      }, delay);
    }
  }

  function sendInput(payload) {
    if (payload && payload.type === "mouse") {
      clearPendingMove();
    }
    if (inputChannel && inputChannel.readyState === "open") {
      inputChannel.send(JSON.stringify(payload));
      return true;
    }
    return false;
  }

  function releaseAllRemoteKeys() {
    pressedKeys.clear();
    if (inputChannel && inputChannel.readyState === "open") {
      try {
        inputChannel.send(JSON.stringify({ type: "release_all" }));
      } catch {
        // Ignore send errors during disconnect/teardown.
      }
    }
  }

  function sendJson(payload) {
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify(payload));
      return true;
    }
    return false;
  }

  function releaseDragHoldIfNeeded() {
    if (dragHeld) {
      dragHeld = false;
      const coords = lastTouchCoords || { x: 0.5, y: 0.5 };
      sendInput({ type: "mouse", x: coords.x, y: coords.y, button: 0, down: false });
    }
  }

  function clearLongPressTimer() {
    if (gestureState && gestureState.longPressTimer) {
      clearTimeout(gestureState.longPressTimer);
      gestureState.longPressTimer = null;
    }
  }

  function getNormalizedCoords(clientX, clientY) {
    const rect = remoteVideo.getBoundingClientRect();
    const vw = remoteVideo.videoWidth;
    const vh = remoteVideo.videoHeight;
    if (!rect.width || !rect.height || !vw || !vh) {
      return null;
    }

    const elemAspect = rect.width / rect.height;
    const videoAspect = vw / vh;
    let renderWidth;
    let renderHeight;
    let offsetX;
    let offsetY;

    if (fitMode === "fill") {
      renderWidth = rect.width;
      renderHeight = rect.height;
      offsetX = 0;
      offsetY = 0;
    } else if (fitMode === "cover") {
      if (videoAspect > elemAspect) {
        renderHeight = rect.height;
        renderWidth = rect.height * videoAspect;
        offsetX = (rect.width - renderWidth) / 2;
        offsetY = 0;
      } else {
        renderWidth = rect.width;
        renderHeight = rect.width / videoAspect;
        offsetX = 0;
        offsetY = (rect.height - renderHeight) / 2;
      }
    } else if (videoAspect > elemAspect) {
      renderWidth = rect.width;
      renderHeight = rect.width / videoAspect;
      offsetX = 0;
      offsetY = (rect.height - renderHeight) / 2;
    } else {
      renderHeight = rect.height;
      renderWidth = rect.height * videoAspect;
      offsetX = (rect.width - renderWidth) / 2;
      offsetY = 0;
    }

    const x = (clientX - rect.left - offsetX) / renderWidth;
    const y = (clientY - rect.top - offsetY) / renderHeight;
    return {
      x: Math.min(1, Math.max(0, x)),
      y: Math.min(1, Math.max(0, y)),
    };
  }

  function normalizeWheelDelta(delta, deltaMode) {
    if (deltaMode === WheelEvent.DOM_DELTA_LINE) {
      return delta / 3;
    }
    if (deltaMode === WheelEvent.DOM_DELTA_PAGE) {
      return delta * 3;
    }
    return delta / 100;
  }

  function isFormControlFocused() {
    const el = document.activeElement;
    if (!el) return false;
    const tag = el.tagName;
    return (
      el === pinInput ||
      el === softKeyboardInput ||
      tag === "INPUT" ||
      tag === "TEXTAREA" ||
      tag === "SELECT" ||
      el.isContentEditable
    );
  }

  function parseQualityValue(value) {
    const match = /^(\d+)x(\d+)@(\d+)$/.exec(value || "");
    if (!match) return null;
    return {
      max_width: Number(match[1]),
      max_height: Number(match[2]),
      fps: Number(match[3]),
    };
  }

  function isPrivateLanHostname(hostname) {
    const host = (hostname || "").toLowerCase();
    if (!host || host === "localhost" || host === "::1" || host === "[::1]" || host.endsWith(".local")) {
      return true;
    }
    const ipv4 = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/.exec(host);
    if (!ipv4) {
      return false;
    }
    const a = Number(ipv4[1]);
    const b = Number(ipv4[2]);
    return (
      a === 127 ||
      a === 10 ||
      (a === 192 && b === 168) ||
      (a === 172 && b >= 16 && b <= 31)
    );
  }

  function applySmartDefaultQuality() {
    if (userSelectedQuality || !qualitySelect) return;
    const isMobile =
      typeof window.matchMedia === "function" &&
      window.matchMedia("(pointer: coarse)").matches;
    const host = (location.hostname || "").toLowerCase();
    const isRemote = !isPrivateLanHostname(host);

    let preset = "2560x1440@60";
    if (isRemote && isMobile) {
      preset = "1280x720@30";
    } else if (isRemote) {
      preset = "1920x1080@30";
    } else if (isMobile) {
      preset = "1920x1080@60";
    }
    qualitySelect.value = preset;
  }

  function sendSelectedQuality() {
    const q = parseQualityValue(qualitySelect.value);
    if (!q) return;
    sendJson({
      type: "quality",
      max_width: q.max_width,
      max_height: q.max_height,
      fps: q.fps,
    });
  }

  // Stats polling for live HUD
  function resetStats() {
    prevFramesDecoded = null;
    prevStatsTimestamp = null;
    hudFps.textContent = "--";
    hudRes.textContent = "--";
    hudRtt.textContent = "--";
  }

  function stopStatsPolling() {
    if (statsTimer) {
      clearInterval(statsTimer);
      statsTimer = null;
    }
    resetStats();
  }

  async function pollStats() {
    if (!pc || pc.connectionState !== "connected") {
      return;
    }
    try {
      const report = await pc.getStats();
      let fps = null;
      let width = null;
      let height = null;
      let rttMs = null;

      report.forEach((stat) => {
        if (stat.type === "inbound-rtp" && (stat.kind === "video" || stat.mediaType === "video")) {
          if (typeof stat.framesPerSecond === "number" && Number.isFinite(stat.framesPerSecond)) {
            fps = stat.framesPerSecond;
          } else if (typeof stat.framesDecoded === "number" && typeof stat.timestamp === "number") {
            if (prevFramesDecoded !== null && prevStatsTimestamp !== null && stat.timestamp > prevStatsTimestamp) {
              const dtSec = (stat.timestamp - prevStatsTimestamp) / 1000;
              if (dtSec > 0) {
                fps = (stat.framesDecoded - prevFramesDecoded) / dtSec;
              }
            }
            prevFramesDecoded = stat.framesDecoded;
            prevStatsTimestamp = stat.timestamp;
          }
          if (stat.frameWidth && stat.frameHeight) {
            width = stat.frameWidth;
            height = stat.frameHeight;
          }
        }
        if (stat.type === "candidate-pair" && (stat.state === "succeeded" || stat.nominated)) {
          if (typeof stat.currentRoundTripTime === "number" && Number.isFinite(stat.currentRoundTripTime)) {
            rttMs = stat.currentRoundTripTime * 1000;
          }
        }
      });

      if ((!width || !height) && remoteVideo.videoWidth && remoteVideo.videoHeight) {
        width = remoteVideo.videoWidth;
        height = remoteVideo.videoHeight;
      }

      hudFps.textContent = fps !== null ? `${Math.round(Math.max(0, fps))}` : "--";
      hudRes.textContent = width && height ? `${width}×${height}` : "--";
      hudRtt.textContent = rttMs !== null ? `${Math.round(rttMs)} ms` : "--";
    } catch {
      // Ignore transient getStats errors during teardown.
    }
  }

  function startStatsPolling() {
    stopStatsPolling();
    pollStats();
    statsTimer = setInterval(pollStats, 1000);
  }

  function clampPan() {
    const vw = viewport.clientWidth || window.innerWidth;
    const vh = viewport.clientHeight || window.innerHeight;
    const minX = vw * (1 - zoom);
    const minY = vh * (1 - zoom);
    panX = Math.min(0, Math.max(minX, panX));
    panY = Math.min(0, Math.max(minY, panY));
  }

  function updateZoomButton() {
    if (!zoomBtn) return;
    if (zoom > ZOOM_ACTIVE_EPS) {
      zoomBtn.textContent = `${zoom.toFixed(1)}x ↺`;
      zoomBtn.classList.add("active");
    } else {
      zoomBtn.textContent = "1x";
      zoomBtn.classList.remove("active");
    }
  }

  function applyStageTransform() {
    if (zoom <= ZOOM_ACTIVE_EPS) {
      zoom = 1;
      panX = 0;
      panY = 0;
      videoStage.style.transform = "";
    } else {
      clampPan();
      videoStage.style.transform = `translate3d(${panX}px, ${panY}px, 0) scale(${zoom})`;
    }
    updateZoomButton();
  }

  function resetZoom() {
    zoom = 1;
    panX = 0;
    panY = 0;
    applyStageTransform();
  }

  function setZoomAtPoint(targetZoom, clientX, clientY) {
    const rect = viewport.getBoundingClientRect();
    const localX = clientX - rect.left;
    const localY = clientY - rect.top;
    const prevZoom = zoom;
    const nextZoom = Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, targetZoom));

    if (nextZoom <= ZOOM_ACTIVE_EPS) {
      resetZoom();
      return;
    }

    const stageX = (localX - panX) / prevZoom;
    const stageY = (localY - panY) / prevZoom;
    zoom = nextZoom;
    panX = localX - stageX * zoom;
    panY = localY - stageY * zoom;
    applyStageTransform();
  }

  function cleanupPeer() {
    stopStatsPolling();
    clearDisconnectRecoveryTimer();
    clearPendingMove();
    clearLongPressTimer();
    releaseDragHoldIfNeeded();
    releaseAllRemoteKeys();
    resetZoom();
    activeTouches.clear();
    gestureState = null;
    pendingCandidates = [];

    if (inputChannel) {
      try {
        inputChannel.onopen = null;
        inputChannel.onclose = null;
        inputChannel.onmessage = null;
        inputChannel.close();
      } catch {
        // Ignore close errors.
      }
      inputChannel = null;
    }

    if (pc) {
      try {
        pc.onicecandidate = null;
        pc.ontrack = null;
        pc.onconnectionstatechange = null;
        pc.close();
      } catch {
        // Ignore close errors.
      }
      pc = null;
    }

    remoteVideo.srcObject = null;
  }

  function disconnect({ statusText = "Disconnected", statusState = "", errorMessage = "", openModal = true } = {}) {
    intentionalDisconnect = true;
    cleanupPeer();
    if (ws) {
      const socket = ws;
      ws = null;
      try {
        socket.close();
      } catch {
        // Ignore close errors.
      }
    }
    setStatus(statusText, statusState);
    if (openModal) {
      showLoginModal(errorMessage);
    }
    updateControls();
  }

  async function flushPendingCandidates() {
    if (!pc || !pc.remoteDescription) {
      return;
    }
    const items = pendingCandidates;
    pendingCandidates = [];
    for (const candidate of items) {
      try {
        await pc.addIceCandidate(candidate);
      } catch (err) {
        console.warn("Failed to add queued ICE candidate:", err);
      }
    }
  }

  async function startWebRTC() {
    cleanupPeer();
    setStatus("Negotiating…", "connecting");

    pc = new RTCPeerConnection({ iceServers: activeIceServers });
    inputChannel = pc.createDataChannel("input", { ordered: true });

    inputChannel.onopen = () => {
      updateControls();
    };

    inputChannel.onclose = () => {
      updateControls();
    };

    inputChannel.onmessage = (event) => {
      let msg;
      try {
        msg = JSON.parse(event.data);
      } catch {
        return;
      }
      if (msg.type === "clipboard_ack") {
        if (msg.ok) {
          showToast("Clipboard synced to PC", "ok");
        } else {
          showToast("Failed to write PC clipboard", "error");
        }
      }
    };

    pc.addTransceiver("video", { direction: "recvonly" });

    pc.ontrack = (event) => {
      const stream = event.streams && event.streams[0]
        ? event.streams[0]
        : new MediaStream([event.track]);
      remoteVideo.srcObject = stream;
      remoteVideo.play().catch((err) => {
        console.warn("Autoplay blocked:", err);
      });
    };

    pc.onicecandidate = (event) => {
      if (event.candidate) {
        sendJson({
          type: "ice",
          candidate: event.candidate.candidate,
          sdpMid: event.candidate.sdpMid,
          sdpMLineIndex: event.candidate.sdpMLineIndex,
        });
      }
    };

    pc.onconnectionstatechange = () => {
      if (!pc) return;
      switch (pc.connectionState) {
        case "connected":
          clearDisconnectRecoveryTimer();
          setStatus("Connected", "connected");
          hideLoginModal();
          startStatsPolling();
          updateControls();
          break;
        case "connecting":
          setStatus("Connecting…", "connecting");
          updateControls();
          break;
        case "disconnected":
          setStatus("Reconnecting…", "error");
          stopStatsPolling();
          updateControls();
          if (!disconnectRecoveryTimer && activePin && !intentionalDisconnect) {
            disconnectRecoveryTimer = setTimeout(() => {
              disconnectRecoveryTimer = null;
              if (
                pc &&
                pc.connectionState === "disconnected" &&
                activePin &&
                !intentionalDisconnect
              ) {
                showToast("Connection stalled — reconnecting…");
                connect(activePin);
              }
            }, DISCONNECT_RECOVERY_MS);
          }
          break;
        case "failed":
          clearDisconnectRecoveryTimer();
          setStatus("Stream failed", "error");
          cleanupPeer();
          showLoginModal("WebRTC stream failed. Check your network and reconnect.");
          updateControls();
          break;
        case "closed":
          clearDisconnectRecoveryTimer();
          stopStatsPolling();
          updateControls();
          break;
        default:
          break;
      }
    };

    const offer = await pc.createOffer();
    await pc.setLocalDescription(offer);

    if (pc.localDescription) {
      sendJson({
        type: "offer",
        sdp: pc.localDescription.sdp,
        sdpType: pc.localDescription.type,
      });
    }
  }

  function connect(overridePin = null) {
    const pin = (overridePin !== null ? overridePin : pinInput.value).trim();
    if (!pin) {
      setStatus("Enter PIN", "error");
      showLoginModal("Please enter your access PIN.");
      pinInput.focus();
      return;
    }

    if (ws || pc) {
      disconnect({ openModal: false });
    }

    intentionalDisconnect = false;
    activePin = pin;
    savePinPreference(pin);

    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    const url = `${proto}//${location.host}/ws`;

    setStatus("Connecting…", "connecting");
    setLoginError("");
    connectBtn.disabled = true;
    pinInput.disabled = true;

    const socket = new WebSocket(url);
    ws = socket;
    updateControls();

    socket.addEventListener("open", () => {
      if (ws !== socket) return;
      sendJson({ type: "auth", pin });
    });

    socket.addEventListener("message", async (event) => {
      if (ws !== socket) return;
      let payload;
      try {
        payload = JSON.parse(event.data);
      } catch {
        return;
      }

      if (payload.type === "auth_ok") {
        activeIceServers = Array.isArray(payload.iceServers) ? payload.iceServers : [];
        try {
          await startWebRTC();
        } catch (err) {
          console.error("Failed to start WebRTC:", err);
          setStatus("WebRTC error", "error");
          showLoginModal("Failed to start WebRTC session.");
        }
        return;
      }

      if (payload.type === "answer" && pc) {
        try {
          await pc.setRemoteDescription({
            type: payload.sdpType || "answer",
            sdp: payload.sdp,
          });
          await flushPendingCandidates();
          sendSelectedQuality();
        } catch (err) {
          console.error("Failed to set remote answer:", err);
          setStatus("Answer error", "error");
          showLoginModal("Failed to negotiate video stream.");
        }
        return;
      }

      if (payload.type === "ice" && pc && payload.candidate) {
        const candidateInit = typeof payload.candidate === "string"
          ? {
              candidate: payload.candidate,
              sdpMid: payload.sdpMid ?? null,
              sdpMLineIndex: payload.sdpMLineIndex ?? null,
            }
          : payload.candidate;

        if (pc.remoteDescription) {
          try {
            await pc.addIceCandidate(candidateInit);
          } catch (err) {
            console.warn("Failed to add ICE candidate:", err);
          }
        } else {
          pendingCandidates.push(candidateInit);
        }
        return;
      }

      if (payload.type === "quality_ack") {
        const w = payload.max_width;
        const h = payload.max_height;
        const fps = payload.fps;
        if (w && h && fps) {
          showToast(`Quality: ${h}p ${fps}fps`);
        }
        return;
      }

      if (payload.type === "error") {
        console.error("Server error:", payload.message);
        setStatus(payload.message || "Server error", "error");
        showToast(payload.message || "Server error", "error");
      }
    });

    socket.addEventListener("close", (event) => {
      if (ws !== socket) return;
      ws = null;
      cleanupPeer();
      connectBtn.disabled = false;
      pinInput.disabled = false;

      if (event.code === 4401) {
        setStatus("Unauthorized", "error");
        showLoginModal("Invalid PIN. Please try again.");
      } else if (event.code === 4429) {
        setStatus("Locked out", "error");
        showLoginModal("Too many failed PIN attempts. Wait 15 minutes and try again.");
      } else if (intentionalDisconnect) {
        setStatus("Disconnected");
        showLoginModal();
      } else {
        setStatus("Disconnected", "error");
        showLoginModal("Connection lost. Enter PIN or tap Reconnect.");
      }
      updateControls();
    });

    socket.addEventListener("error", () => {
      if (ws !== socket) return;
      setStatus("Connection error", "error");
      setLoginError("Could not reach HomeDesk server. Check HTTPS certificate & network.");
      connectBtn.disabled = false;
      pinInput.disabled = false;
    });
  }

  // Touch gesture helpers
  function getTouchMidpoint() {
    let sumX = 0;
    let sumY = 0;
    let count = 0;
    for (const pt of activeTouches.values()) {
      sumX += pt.x;
      sumY += pt.y;
      count += 1;
    }
    if (!count) return null;
    return { x: sumX / count, y: sumY / count };
  }

  function getTwoTouchMetrics() {
    if (activeTouches.size < 2) return null;
    const iter = activeTouches.values();
    const a = iter.next().value;
    const b = iter.next().value;
    if (!a || !b) return null;
    return {
      midX: (a.x + b.x) / 2,
      midY: (a.y + b.y) / 2,
      dist: Math.hypot(b.x - a.x, b.y - a.y),
    };
  }

  function handleTouchDown(event) {
    activeTouches.set(event.pointerId, {
      x: event.clientX,
      y: event.clientY,
      startX: event.clientX,
      startY: event.clientY,
      startTime: performance.now(),
    });

    if (activeTouches.size === 1) {
      const coords = getNormalizedCoords(event.clientX, event.clientY);
      if (coords) {
        lastTouchCoords = coords;
      }

      gestureState = {
        maxTouches: 1,
        moved: false,
        startTime: performance.now(),
        lastMidY: event.clientY,
        longPressTriggered: false,
        longPressTimer: null,
      };

      if (dragMode && coords) {
        dragHeld = true;
        sendInput({ type: "mouse", x: coords.x, y: coords.y, button: 0, down: true });
      } else {
        gestureState.longPressTimer = setTimeout(() => {
          if (!gestureState || gestureState.maxTouches !== 1 || gestureState.moved) return;
          if (!lastTouchCoords) return;
          gestureState.longPressTriggered = true;
          dragHeld = true;
          sendInput({ type: "mouse", x: lastTouchCoords.x, y: lastTouchCoords.y, button: 0, down: true });
          navigator.vibrate?.(15);
          showToast("Drag hold active", "", 1000);
        }, LONG_PRESS_MS);
      }
    } else if (activeTouches.size === 2) {
      clearLongPressTimer();
      releaseDragHoldIfNeeded();
      const metrics = getTwoTouchMetrics();
      const midX = metrics ? metrics.midX : event.clientX;
      const midY = metrics ? metrics.midY : event.clientY;
      const dist = metrics ? metrics.dist : 0;
      if (!gestureState) {
        gestureState = {
          maxTouches: 2,
          moved: false,
          startTime: performance.now(),
          lastMidX: midX,
          lastMidY: midY,
          lastPinchDist: dist,
          startPinchDist: dist,
          pinchActive: false,
          longPressTriggered: false,
          longPressTimer: null,
        };
      } else {
        gestureState.maxTouches = Math.max(gestureState.maxTouches, 2);
        gestureState.lastMidX = midX;
        gestureState.lastMidY = midY;
        gestureState.lastPinchDist = dist;
        gestureState.startPinchDist = dist;
        gestureState.pinchActive = false;
        gestureState.moved = false;
      }
    } else {
      clearLongPressTimer();
      if (gestureState) {
        gestureState.maxTouches = Math.max(gestureState.maxTouches, activeTouches.size);
      }
    }
  }

  function handleTouchMove(event) {
    const touch = activeTouches.get(event.pointerId);
    if (!touch) return;
    touch.x = event.clientX;
    touch.y = event.clientY;

    if (!gestureState) return;

    if (activeTouches.size === 1 && gestureState.maxTouches === 1) {
      const dist = Math.hypot(touch.x - touch.startX, touch.y - touch.startY);
      if (dist > TAP_MOVE_PX) {
        gestureState.moved = true;
        clearLongPressTimer();
      }
      const coords = getNormalizedCoords(touch.x, touch.y);
      if (coords) {
        lastTouchCoords = coords;
        sendThrottledMove(coords);
      }
    } else if (activeTouches.size >= 2) {
      const metrics = getTwoTouchMetrics();
      if (!metrics) return;

      const dxMid = metrics.midX - gestureState.lastMidX;
      const dyMid = metrics.midY - gestureState.lastMidY;
      const distDelta = metrics.dist - gestureState.lastPinchDist;
      const scaleRatio = gestureState.lastPinchDist > 10 ? metrics.dist / gestureState.lastPinchDist : 1;

      const isZooming =
        gestureState.pinchActive ||
        Math.abs(metrics.dist - gestureState.startPinchDist) > PINCH_START_PX;

      if (isZooming) {
        gestureState.moved = true;
        gestureState.pinchActive = true;
        panX += dxMid;
        panY += dyMid;
        const targetZoom = Math.abs(distDelta) > 1 ? zoom * scaleRatio : zoom;
        setZoomAtPoint(targetZoom, metrics.midX, metrics.midY);
      } else if (zoom > ZOOM_ACTIVE_EPS) {
        if (Math.hypot(dxMid, dyMid) > 1.5) {
          gestureState.moved = true;
          panX += dxMid;
          panY += dyMid;
          applyStageTransform();
        }
      } else if (Math.abs(dyMid) > 1.5) {
        gestureState.moved = true;
        // Natural-feeling vertical scroll (drag up -> scroll down, drag down -> scroll up).
        const dy = dyMid * TWO_FINGER_SCROLL_SCALE;
        sendInput({ type: "wheel", dx: 0, dy });
      }

      gestureState.lastMidX = metrics.midX;
      gestureState.lastMidY = metrics.midY;
      gestureState.lastPinchDist = metrics.dist;
    }
  }

  function handleTouchUp(event) {
    const touch = activeTouches.get(event.pointerId);
    const midBeforeDelete = getTouchMidpoint();
    activeTouches.delete(event.pointerId);

    if (!touch || !gestureState) {
      return;
    }

    const duration = performance.now() - gestureState.startTime;

    // Two-finger tap -> right click
    if (gestureState.maxTouches === 2 && !gestureState.moved && duration <= TAP_MAX_MS && activeTouches.size === 0) {
      const target = midBeforeDelete || { x: touch.x, y: touch.y };
      const coords = getNormalizedCoords(target.x, target.y);
      if (coords) {
        sendInput({ type: "mouse", x: coords.x, y: coords.y, button: 2, down: true });
        sendInput({ type: "mouse", x: coords.x, y: coords.y, button: 2, down: false });
      }
    } else if (gestureState.maxTouches === 1 && activeTouches.size === 0) {
      clearLongPressTimer();
      const coords = getNormalizedCoords(touch.x, touch.y) || lastTouchCoords;

      if (dragHeld) {
        dragHeld = false;
        if (coords) {
          sendInput({ type: "mouse", x: coords.x, y: coords.y, button: 0, down: false });
        }
      } else if (!gestureState.moved && duration <= TAP_MAX_MS && coords) {
        // Single-finger tap -> move + left click
        sendInput({ type: "mouse", x: coords.x, y: coords.y, button: 0, down: true });
        sendInput({ type: "mouse", x: coords.x, y: coords.y, button: 0, down: false });
      }
    }

    if (activeTouches.size === 0) {
      clearLongPressTimer();
      gestureState = null;
    }
  }

  // Pointer & wheel events on video canvas
  remoteVideo.addEventListener("pointerdown", (event) => {
    if (event.pointerType === "touch") {
      remoteVideo.setPointerCapture?.(event.pointerId);
      handleTouchDown(event);
      event.preventDefault();
      return;
    }

    if (document.activeElement && document.activeElement !== document.body && document.activeElement !== softKeyboardInput) {
      document.activeElement.blur();
    }

    const coords = getNormalizedCoords(event.clientX, event.clientY);
    if (!coords) return;
    remoteVideo.setPointerCapture?.(event.pointerId);
    sendInput({
      type: "mouse",
      x: coords.x,
      y: coords.y,
      button: event.button,
      down: true,
    });
    event.preventDefault();
  });

  remoteVideo.addEventListener("pointermove", (event) => {
    if (event.pointerType === "touch") {
      handleTouchMove(event);
      event.preventDefault();
      return;
    }

    const coords = getNormalizedCoords(event.clientX, event.clientY);
    if (!coords) return;
    sendThrottledMove(coords);
  });

  remoteVideo.addEventListener("pointerup", (event) => {
    if (event.pointerType === "touch") {
      handleTouchUp(event);
      event.preventDefault();
      return;
    }

    const coords = getNormalizedCoords(event.clientX, event.clientY);
    if (!coords) return;
    sendInput({
      type: "mouse",
      x: coords.x,
      y: coords.y,
      button: event.button,
      down: false,
    });
    event.preventDefault();
  });

  remoteVideo.addEventListener("pointercancel", (event) => {
    if (event.pointerType === "touch") {
      activeTouches.delete(event.pointerId);
      if (activeTouches.size === 0) {
        clearLongPressTimer();
        releaseDragHoldIfNeeded();
        gestureState = null;
      }
    }
  });

  remoteVideo.addEventListener("wheel", (event) => {
    if (!inputChannel || inputChannel.readyState !== "open") return;
    const dx = normalizeWheelDelta(event.deltaX, event.deltaMode);
    const dy = -normalizeWheelDelta(event.deltaY, event.deltaMode);
    sendInput({ type: "wheel", dx, dy });
    event.preventDefault();
  }, { passive: false });

  remoteVideo.addEventListener("contextmenu", (event) => {
    event.preventDefault();
  });

  // Prevent browser pinch-zoom on iOS Safari
  document.addEventListener("gesturestart", (event) => event.preventDefault(), { passive: false });
  document.addEventListener("gesturechange", (event) => event.preventDefault(), { passive: false });

  // Laptop physical keyboard forwarding (skipped when inputs/selects are focused)
  window.addEventListener("keydown", (event) => {
    if (isFormControlFocused() || !inputChannel || inputChannel.readyState !== "open") {
      return;
    }
    if (event.code) {
      if (event.repeat && MODIFIER_KEY_CODES.has(event.code)) {
        event.preventDefault();
        return;
      }
      pressedKeys.add(event.code);
      sendInput({ type: "key", code: event.code, down: true });
      event.preventDefault();
    }
  });

  window.addEventListener("keyup", (event) => {
    if (!event.code) {
      return;
    }
    const wasPressed = pressedKeys.has(event.code);
    if (wasPressed) {
      pressedKeys.delete(event.code);
      if (inputChannel && inputChannel.readyState === "open") {
        sendInput({ type: "key", code: event.code, down: false });
      }
      event.preventDefault();
      return;
    }
    if (isFormControlFocused() || !inputChannel || inputChannel.readyState !== "open") {
      return;
    }
    sendInput({ type: "key", code: event.code, down: false });
    event.preventDefault();
  });

  window.addEventListener("blur", () => {
    releaseAllRemoteKeys();
  });

  document.addEventListener("visibilitychange", () => {
    if (document.hidden) {
      releaseAllRemoteKeys();
    }
  });

  // Soft keyboard forwarding for iPad / phone
  softKeyboardInput.addEventListener("keydown", (event) => {
    if (!inputChannel || inputChannel.readyState !== "open") return;
    const mappedCode = SOFT_KEY_CODE_MAP[event.key];
    if (mappedCode) {
      sendInput({ type: "key", code: mappedCode, down: true });
      sendInput({ type: "key", code: mappedCode, down: false });
      event.preventDefault();
    }
  });

  softKeyboardInput.addEventListener("input", () => {
    if (!inputChannel || inputChannel.readyState !== "open") {
      softKeyboardInput.value = "";
      return;
    }
    const text = softKeyboardInput.value;
    if (text) {
      sendInput({ type: "text", text });
      softKeyboardInput.value = "";
    }
  });

  softKeyboardInput.addEventListener("focus", () => {
    keyboardBtn.classList.add("active");
  });

  softKeyboardInput.addEventListener("blur", () => {
    keyboardBtn.classList.remove("active");
  });

  // Login form submission
  loginForm.addEventListener("submit", (event) => {
    event.preventDefault();
    connect();
  });

  rememberPinCheckbox.addEventListener("change", () => {
    savePinPreference(pinInput.value.trim());
  });

  // Floating toolbar handlers
  toolbarToggle.addEventListener("click", () => {
    setToolbarCollapsed(!toolbarWrap.classList.contains("collapsed"));
    toolbarToggle.blur();
  });

  fullscreenBtn.addEventListener("click", async () => {
    fullscreenBtn.blur();
    const doc = document;
    const isFs = Boolean(doc.fullscreenElement || doc.webkitFullscreenElement);
    try {
      if (isFs) {
        if (doc.exitFullscreen) {
          await doc.exitFullscreen();
        } else if (doc.webkitExitFullscreen) {
          doc.webkitExitFullscreen();
        }
      } else {
        const target = document.documentElement;
        if (target.requestFullscreen) {
          await target.requestFullscreen();
        } else if (target.webkitRequestFullscreen) {
          target.webkitRequestFullscreen();
        } else {
          showToast("Fullscreen not supported here", "error");
        }
      }
    } catch {
      showToast("Could not toggle fullscreen", "error");
    }
  });

  const syncFullscreenButton = () => {
    const isFs = Boolean(document.fullscreenElement || document.webkitFullscreenElement);
    fullscreenBtn.classList.toggle("active", isFs);
    fullscreenBtn.textContent = isFs ? "Exit Full" : "Fullscreen";
    releaseAllRemoteKeys();
    handleViewportResize();
  };
  document.addEventListener("fullscreenchange", syncFullscreenButton);
  document.addEventListener("webkitfullscreenchange", syncFullscreenButton);

  zoomBtn.addEventListener("click", () => {
    if (zoom > ZOOM_ACTIVE_EPS) {
      resetZoom();
    } else {
      const rect = viewport.getBoundingClientRect();
      setZoomAtPoint(2, rect.left + rect.width / 2, rect.top + rect.height / 2);
    }
    zoomBtn.blur();
  });

  if (fitBtn) {
    fitBtn.addEventListener("click", () => {
      const idx = FIT_MODES.indexOf(fitMode);
      const nextMode = FIT_MODES[(idx + 1) % FIT_MODES.length];
      setFitMode(nextMode);
      fitBtn.blur();
    });
  }

  const handleViewportResize = () => {
    if (zoom > ZOOM_ACTIVE_EPS) {
      applyStageTransform();
    }
  };
  window.addEventListener("resize", handleViewportResize);
  window.addEventListener("orientationchange", handleViewportResize);

  qualitySelect.addEventListener("change", () => {
    userSelectedQuality = true;
    sendSelectedQuality();
    qualitySelect.blur();
  });

  keyboardBtn.addEventListener("click", () => {
    if (document.activeElement === softKeyboardInput) {
      softKeyboardInput.blur();
    } else {
      softKeyboardInput.focus({ preventScroll: true });
    }
  });

  dragBtn.addEventListener("click", () => {
    dragMode = !dragMode;
    if (!dragMode) {
      releaseDragHoldIfNeeded();
    }
    dragBtn.classList.toggle("active", dragMode);
    showToast(dragMode ? "Touch Drag mode ON" : "Touch Drag mode OFF", dragMode ? "ok" : "");
    dragBtn.blur();
  });

  cadBtn.addEventListener("click", () => {
    if (sendInput({ type: "combo", combo: "ctrl_alt_del" })) {
      showToast("Sent Ctrl+Alt+Del");
    } else {
      showToast("Not connected", "error");
    }
    cadBtn.blur();
  });

  clipboardBtn.addEventListener("click", async () => {
    clipboardBtn.blur();
    if (!inputChannel || inputChannel.readyState !== "open") {
      showToast("Not connected", "error");
      return;
    }
    if (!navigator.clipboard || !navigator.clipboard.readText) {
      showToast("Clipboard API unavailable in this browser", "error");
      return;
    }
    try {
      const text = await navigator.clipboard.readText();
      if (!text) {
        showToast("Browser clipboard is empty");
        return;
      }
      sendInput({ type: "clipboard_set", text });
    } catch {
      showToast("Clipboard permission denied", "error");
    }
  });

  hudBtn.addEventListener("click", () => {
    hudVisible = !hudVisible;
    hudBtn.classList.toggle("active", hudVisible);
    const modalOpen = !loginModal.classList.contains("hidden");
    hud.classList.toggle("hidden", !hudVisible || modalOpen);
    hudBtn.blur();
  });

  reconnectBtn.addEventListener("click", () => {
    reconnectBtn.blur();
    const pin = activePin || pinInput.value.trim();
    if (!pin) {
      showLoginModal("Enter your PIN to reconnect.");
      pinInput.focus();
      return;
    }
    showToast("Reconnecting…");
    connect(pin);
  });

  disconnectBtn.addEventListener("click", () => {
    disconnectBtn.blur();
    disconnect({ statusText: "Disconnected", openModal: true });
    showToast("Disconnected");
  });

  // Initialize
  loadSessionPreferences();
  applySmartDefaultQuality();
  syncFullscreenButton();
  updateZoomButton();
  setStatus("Disconnected");
  updateControls();
})();
