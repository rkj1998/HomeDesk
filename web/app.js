(() => {
  const statusEl = document.getElementById("status");
  const pinInput = document.getElementById("pin-input");
  const connectBtn = document.getElementById("connect-btn");
  const remoteVideo = document.getElementById("remote-video");
  const placeholder = document.getElementById("placeholder");

  let ws = null;
  let pc = null;
  let inputChannel = null;
  let pendingCandidates = [];

  function setStatus(text, state = "") {
    statusEl.textContent = text;
    statusEl.className = "status" + (state ? ` ${state}` : "");
  }

  function updateControls() {
    const active = Boolean(ws || pc);
    connectBtn.textContent = active ? "Disconnect" : "Connect";
    pinInput.disabled = active;
  }

  function sendInput(payload) {
    if (inputChannel && inputChannel.readyState === "open") {
      inputChannel.send(JSON.stringify(payload));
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

    if (videoAspect > elemAspect) {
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
    // DOM_DELTA_PIXEL (typical mouse notch is ~100px in browsers)
    return delta / 100;
  }

  function isTextInputFocused() {
    const active = document.activeElement;
    return active === pinInput;
  }

  function cleanupPeer() {
    pendingCandidates = [];
    if (inputChannel) {
      try {
        inputChannel.onopen = null;
        inputChannel.onclose = null;
        inputChannel.onmessage = null;
        inputChannel.close();
      } catch {
        // Ignore close errors during teardown.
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
        // Ignore close errors during teardown.
      }
      pc = null;
    }
    remoteVideo.srcObject = null;
    placeholder.classList.remove("hidden");
  }

  function disconnect(statusText = "Disconnected", statusState = "") {
    cleanupPeer();
    if (ws) {
      const socket = ws;
      ws = null;
      try {
        socket.close();
      } catch {
        // Ignore close errors during teardown.
      }
    }
    setStatus(statusText, statusState);
    updateControls();
  }

  function sendJson(payload) {
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify(payload));
    }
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

    pc = new RTCPeerConnection({ iceServers: [] });
    inputChannel = pc.createDataChannel("input", { ordered: true });
    inputChannel.onopen = () => {
      console.info("Input DataChannel open");
    };
    inputChannel.onclose = () => {
      console.info("Input DataChannel closed");
    };
    pc.addTransceiver("video", { direction: "recvonly" });

    pc.ontrack = (event) => {
      const stream = event.streams && event.streams[0]
        ? event.streams[0]
        : new MediaStream([event.track]);
      remoteVideo.srcObject = stream;
      placeholder.classList.add("hidden");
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
          setStatus("Connected", "connected");
          break;
        case "connecting":
          setStatus("Connecting…", "connecting");
          break;
        case "disconnected":
          setStatus("Disconnected", "error");
          break;
        case "failed":
          setStatus("Stream failed", "error");
          cleanupPeer();
          updateControls();
          break;
        case "closed":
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

  function connect() {
    const pin = pinInput.value.trim();
    if (!pin) {
      setStatus("Enter PIN", "error");
      pinInput.focus();
      return;
    }

    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    const url = `${proto}//${location.host}/ws`;

    setStatus("Connecting…", "connecting");
    ws = new WebSocket(url);
    updateControls();

    ws.addEventListener("open", () => {
      sendJson({ type: "auth", pin });
    });

    ws.addEventListener("message", async (event) => {
      let payload;
      try {
        payload = JSON.parse(event.data);
      } catch {
        return;
      }

      if (payload.type === "auth_ok") {
        try {
          await startWebRTC();
        } catch (err) {
          console.error("Failed to start WebRTC:", err);
          setStatus("WebRTC error", "error");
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
        } catch (err) {
          console.error("Failed to set remote answer:", err);
          setStatus("Answer error", "error");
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

      if (payload.type === "error") {
        console.error("Server error:", payload.message);
        setStatus(payload.message || "Server error", "error");
      }
    });

    ws.addEventListener("close", (event) => {
      ws = null;
      cleanupPeer();
      if (event.code === 4401) {
        setStatus("Unauthorized", "error");
      } else {
        setStatus("Disconnected");
      }
      updateControls();
    });

    ws.addEventListener("error", () => {
      setStatus("Connection error", "error");
    });
  }

  connectBtn.addEventListener("click", () => {
    if (ws || pc) {
      disconnect();
    } else {
      connect();
    }
  });

  remoteVideo.addEventListener("pointermove", (event) => {
    const coords = getNormalizedCoords(event.clientX, event.clientY);
    if (!coords) return;
    sendInput({ type: "move", x: coords.x, y: coords.y });
  });

  remoteVideo.addEventListener("pointerdown", (event) => {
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

  remoteVideo.addEventListener("pointerup", (event) => {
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

  window.addEventListener("keydown", (event) => {
    if (isTextInputFocused() || !inputChannel || inputChannel.readyState !== "open") {
      return;
    }
    if (event.code) {
      sendInput({ type: "key", code: event.code, down: true });
      event.preventDefault();
    }
  });

  window.addEventListener("keyup", (event) => {
    if (isTextInputFocused() || !inputChannel || inputChannel.readyState !== "open") {
      return;
    }
    if (event.code) {
      sendInput({ type: "key", code: event.code, down: false });
      event.preventDefault();
    }
  });

  pinInput.addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      connect();
    }
  });

  updateControls();
})();
