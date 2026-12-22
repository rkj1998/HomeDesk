(() => {
  const statusEl = document.getElementById("status");
  const pinInput = document.getElementById("pin-input");
  const connectBtn = document.getElementById("connect-btn");
  const remoteVideo = document.getElementById("remote-video");
  const placeholder = document.getElementById("placeholder");

  let ws = null;
  let pc = null;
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

  function cleanupPeer() {
    pendingCandidates = [];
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

  pinInput.addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      connect();
    }
  });

  updateControls();
})();
