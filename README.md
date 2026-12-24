# HomeDesk

Local-network remote desktop server for Windows built on Python, `aiohttp`, WebSockets, WebRTC (`aiortc`), `dxcam`, and Win32 `SendInput`.

## Architecture

- **`server.py`**: Single-process `aiohttp` HTTPS server serving `web/`, `GET /health`, and a PIN-gated WebSocket signaling endpoint (`GET /ws`) with WebRTC video & DataChannel setup.
- **`capture.py`**: Desktop screen capture (`ScreenVideoTrack`) powered by `dxcam` with configurable FPS and resolution profiles.
- **`input_win.py`**: DPI-aware Win32 `SendInput` mouse, keyboard, hotkey combo, and clipboard injection helpers (`WinInputInjector`).
- **`web/`**: Full-bleed dark web client (`index.html`, `styles.css`, `app.js`) with PIN modal, touch gestures for iPad/phone, collapsible floating toolbar, soft keyboard forwarding, clipboard sync, and live stats HUD.
- **`launcher.py`**: Dark-mode `customtkinter` GUI control panel and `pystray` system tray app with network interface picker, PIN management, live QR code pairing, automatic TLS cert sync, and collapsible live server log pane.
- **`HomeDesk.vbs`**: Silent double-click launcher that starts the GUI control panel without a console window (bootstraps `venv` via `start_homedesk.ps1` on first run).
- **`start_homedesk.ps1`**: PowerShell launcher that prepares `venv` and dependencies, opens the GUI control panel by default, or runs the CLI-only server with `--headless` / `-Headless`.
- **`scripts/gen_cert.py`**: Generates a self-signed RSA-2048 TLS certificate and private key (`certs/homedesk.pem`, `certs/homedesk.key`) with SAN entries for `localhost`, `127.0.0.1`, detected local IPv4 addresses, and any extra `--ip` arguments.
- **`config.example.json`**: Tracked configuration template. Copy to `config.local.json` (gitignored) for your local settings.

## Quick Start (Windows GUI & System Tray)

1. Double-click **`HomeDesk.vbs`** in the repository folder (no console window), or run:

   ```powershell
   .\start_homedesk.ps1
   ```

   On first run, `start_homedesk.ps1` creates `.\venv` and installs `requirements.txt` (pass `-InstallDeps` anytime to reinstall dependencies).

2. In the **HomeDesk Control Panel**:
   - Choose your network adapter (e.g., `Wi-Fi`, `Ethernet`, or `All Interfaces (0.0.0.0)`) and port, then click **Start**.
   - HomeDesk automatically initializes `config.local.json` with a random PIN if missing, and generates/updates the TLS certificate SANs to match the selected IP.
   - Scan the **QR code** with your iPad or phone (or click **Copy URL**), then enter the **PIN** (editable directly in the launcher with **Save PIN**, masked by default; also supports **Show**, **Copy PIN**, and **Regenerate**). Custom PINs must be 4–32 printable ASCII characters with no whitespace; saving while the server is running restarts it automatically.
   - Closing the window hides HomeDesk to the **system tray** (green dot when running, gray when stopped). Use the tray menu to reopen the control panel, start/stop the server, copy the URL, or **Quit** cleanly.
   - Click **Show Logs** to inspect live `server.py` output and launcher events.

## Headless / CLI Mode

To run the server directly in the foreground without the GUI or tray icon:

```powershell
.\start_homedesk.ps1 --headless
```

(PowerShell switch syntax `.\start_homedesk.ps1 -Headless` is also supported.)

In headless mode, `start_homedesk.ps1` will:

1. Ensure `.\venv` and `requirements.txt` are ready.
2. Copy `config.example.json` to `config.local.json` and generate a random 8-character hex PIN (printed once in the console) if missing.
3. Run `scripts/gen_cert.py` if the TLS certificate/key referenced in `config.local.json` are missing.
4. Print your LAN URL(s) (`https://<LAN_IP>:8443`) and start `server.py`.

### Manual Setup (Optional)

```powershell
python -m venv venv
venv\Scripts\pip.exe install -r requirements.txt
venv\Scripts\python.exe scripts/gen_cert.py
Copy-Item config.example.json config.local.json
# Edit config.local.json and set a strong random PIN
venv\Scripts\python.exe server.py
```

Pass `--ip <LAN_IP>` (repeatable) to `scripts/gen_cert.py` if you need extra IP addresses in the certificate SAN list, or `--days <N>` to change validity (default: `825`). Never commit `config.local.json`, `*.pem`, or `*.key`.

## Touch Gestures (iPad & Phone)

| Gesture | Action |
| --- | --- |
| Single-finger tap | Move cursor and left-click |
| Two-finger tap | Right-click |
| Single-finger drag | Smooth absolute cursor move |
| Long-press + drag (or toggle **Drag** mode) | Left-button click-and-hold drag (windows, text selection) |
| Two-finger pinch | Zoom in/out (1× to 4×) around the pinch midpoint |
| Two-finger drag (when zoomed) | Pan around the zoomed desktop |
| Two-finger vertical drag (at 1×) | Scroll wheel |

Native browser overscroll bounce and accidental text selection are disabled on the video canvas so gestures feel native, while the floating toolbar and login modal remain crisp and un-zoomed.

## Floating Toolbar & HUD

The top-center pill toolbar collapses to a compact handle to keep your desktop unobstructed:

- **Fullscreen**: Toggle browser fullscreen mode.
- **Zoom (`1x`)**: Quick toggle between `1x` and `2x` centered zoom, or reset back to `1x` when zoomed.
- **Quality / FPS**: Switch live between `1440p 60fps`, `1080p 60fps`, `1080p 30fps`, `720p 60fps`, and `720p 30fps` (sent over `/ws`).
- **Keyboard**: Toggle the off-screen soft keyboard input for iPad/phone typing.
- **Drag**: Toggle sticky click-and-hold mode for single-finger touch dragging.
- **Ctrl+Alt+Del**: Send the `ctrl_alt_del` hotkey combo over the WebRTC DataChannel.
- **Clipboard**: Read your browser clipboard and push it to the Windows PC clipboard (with toast confirmation).
- **HUD**: Toggle the live corner overlay showing connection state, FPS, resolution, and RTT (polled every second from `pc.getStats()`).
- **Reconnect / Disconnect**: Quickly re-establish the session or disconnect back to the PIN login modal.

## Keyboard & Clipboard Notes

- On laptops/desktops, physical `keydown`/`keyup` events are forwarded automatically whenever no input/select control (such as the PIN box, quality selector, or soft keyboard input) is focused.
- On iPad/phone, tap **Keyboard** in the toolbar to open the OS keyboard. Typed text is sent via `{"type": "text", ...}` and special keys (`Backspace`, `Enter`, `Tab`, `Escape`, arrow keys, `Delete`, `Home`, `End`, `PageUp`, `PageDown`) are sent via `{"type": "key", ...}`.
- **Clipboard** sync uses `navigator.clipboard.readText()`. Some browsers prompt for clipboard permission on first click, and HTTPS is required (already provided by HomeDesk).

## LAN-Only Binding

`config.example.json` defaults to `"host": "0.0.0.0"` for quick setup. For strict LAN-only binding, set `"host"` in `config.local.json` to your PC's Wi-Fi or Ethernet IPv4 address (for example from `ipconfig`).

## Remote Access over the Internet (Tailscale)

To access HomeDesk securely from outside your home network without opening router ports, install and sign in to [Tailscale](https://tailscale.com/) on both your Windows PC and your remote device (laptop, iPad, or phone).

1. In the **HomeDesk Control Panel**, select **`All Interfaces (0.0.0.0)`** (for dual LAN + Tailscale access) or the **`Tailscale`** interface, then start or restart the server.
2. When Tailscale is running, the launcher automatically detects your Tailscale IPv4 address and MagicDNS hostname, includes them in the self-signed TLS certificate SANs, and displays a **Remote (Tailscale)** URL (`https://<machine>.<tailnet>.ts.net:8443`) with **Copy Remote** and a **QR** toggle button.
3. On slower hotel, café, or mobile connections, switch the floating toolbar quality preset to **`720p 30fps`** for smoother responsiveness.
4. Set Windows **Sleep** to **Never** in Power Settings (on AC power) so the PC stays reachable while you are away.
5. **Windows Lock Screen note**: Screen capture (`dxcam`) cannot capture the Windows secure desktop (Lock Screen / UAC prompts). Keep the PC unlocked when unattended remote access is needed, or use Windows' built-in sign-in only after connecting via a secondary method if the session locks.

## Public Internet Access (Port Forwarding + DuckDNS)

If you want to reach HomeDesk directly from any browser over the internet without installing Tailscale on client devices:

1. **Set a strong PIN (12+ characters)** in `config.local.json` (or via the launcher). HomeDesk includes built-in brute-force protection: **5 failed PIN attempts within 5 minutes trigger a 15-minute per-IP lockout** (`429` / WS close code `4429`).
2. **Set up DuckDNS** (free dynamic DNS):
   - Create a subdomain at [duckdns.org](https://www.duckdns.org/) and copy your token.
   - Add them to `config.local.json` under `"duckdns": { "domain": "<subdomain>", "token": "<token>" }` (never commit `config.local.json`).
   - Run the updater to point your subdomain at your public IP (add `--loop 300` to keep it updated):
     ```powershell
     venv\Scripts\python.exe scripts/duckdns_update.py
     ```
   - Regenerate the TLS certificate so `<subdomain>.duckdns.org` is automatically included in its SANs:
     ```powershell
     venv\Scripts\python.exe scripts/gen_cert.py
     ```
3. **Open Windows Firewall** by running the helper script in an **Administrator PowerShell**:
   ```powershell
   .\scripts\setup_firewall.ps1
   ```
   (Use `-Port <PORT>` if you changed the default `8443`, or `-Remove` to delete the rules.)
4. **Forward TCP `8443`** on your home router to your PC's LAN IPv4 address. Reserve a static LAN IP for the PC in your router's **DHCP reservation** settings so the forward stays valid after reboots.
5. **Connect from any browser** at:
   ```
   https://<subdomain>.duckdns.org:8443
   ```
   HomeDesk configures public STUN servers (`ice_servers` in `config.example.json`) automatically for WebRTC NAT traversal; you can also add a TURN relay server with `username` and `credential` if needed on restrictive networks.

## Windows Firewall

To allow connections from laptops, iPads, or phones on your home network, configure Windows Defender Firewall for the **Private** network profile:

- Allow inbound **TCP** traffic on your configured port (default `8443`) for HTTPS and WebSocket signaling.
- Allow inbound **UDP** traffic (for Python/`venv\Scripts\python.exe` or your WebRTC port range) so WebRTC media and DataChannel streams connect smoothly on the LAN.

## Browser Self-Signed Certificate

Because the certificate generated by `scripts/gen_cert.py` is self-signed, your browser will show a TLS warning on the first visit. Confirm you are connecting to your own HomeDesk PC and accept/proceed past the warning to load the page and allow `wss://` connections.
