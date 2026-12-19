# SOS-Link

**SOS-Link** is a zero-internet disaster-relief Wi-Fi mesh, hardware beacon, and offline AI first-aid platform. When cellular networks and power grids fail, an ESP32 creates an open captive-portal Wi-Fi hub (`EMERGENCY-SOS-HUB`) that routes nearby smartphones directly to a laptop-hosted FastAPI Mission Control server, an authenticated Field Medic dispatch view, a physical Arduino Nano Morse SOS beacon, and a local LLM grounded in verified NDMA/Red Cross protocols.

---

## Architecture

```text
  [ Citizen Phones ] ──Wi-Fi──▶ [ ESP32 Captive Portal ] ──LAN/AP──▶ [ Host Laptop (192.168.4.50:80) ]
   (No SIM / No Net)             SSID: EMERGENCY-SOS-HUB              ├─ FastAPI + WebSockets (server.py)
                                                                      ├─ /         Citizen SOS & First-Aid AI
  [ Field Medic Unit ] ──PIN──▶  /medic (2412)                        ├─ /command  Mission Control (Host-Only)
                                                                      ├─ Local LLM (LM Studio / Ollama :1234)
  [ Arduino Nano (COM8) ] ◀────USB Serial (9600 baud)─────────────────┘
   ├─ Outgoing: ALERT / CLEAR (Morse SOS Beacon)
   └─ Incoming: PANIC (Physical D2 Button -> P1 Ticket)
```

---

## Hardware Requirements

- **Host Laptop:** Windows/Linux laptop running Python 3.10+ and a local OpenAI-compatible LLM server (LM Studio or Ollama).
- **ESP32 Dev Board:** Configured as an open Wi-Fi Access Point (`EMERGENCY-SOS-HUB`) with DNS captive-portal redirection to `192.168.4.50`.
- **Arduino Nano:** Connected over USB Serial (`COM8`, `9600` baud) driving a status LED/buzzer beacon and an optional physical `PANIC` push-button on `D2`.

---

## Folder Structure

```text
sos-link/
├── firmware/
│   ├── sos_tower.ino        # ESP32 open AP + captive portal firmware
│   └── sos_beacon.ino       # Arduino Nano serial beacon & D2 panic switch
├── static/
│   ├── style.css            # 100% offline tactical UI styles
│   ├── sos.html             # Mobile-first Citizen SOS & First-Aid AI portal
│   ├── command.html         # Desktop Mission Control cockpit
│   └── medic.html           # PIN-protected Field Medic dispatch app
├── protocols.json           # Verified NDMA / Red Cross first-aid protocols
├── server.py                # FastAPI backend, WebSockets, triage & security
├── make_tent_card.py        # Printable 2-step QR table tent card generator
├── start_sos_link.bat       # 1-click Windows exhibition launcher
└── .gitignore
```

---

## Setup Guide

### 1. Flash Firmware
- Flash `firmware/sos_tower.ino` to your **ESP32** so it broadcasts `EMERGENCY-SOS-HUB` and redirects captive-portal probes to `192.168.4.50`.
- Flash `firmware/sos_beacon.ino` to your **Arduino Nano** and connect it via USB (`COM8`, `9600` baud; update `NANO_PORT` in `server.py` if needed).

### 2. Configure Host Laptop Network & Firewall
1. Connect the host laptop to `EMERGENCY-SOS-HUB`.
2. Assign the laptop a static IPv4 address of **`192.168.4.50`** (subnet `255.255.255.0`).
3. Allow inbound TCP **Port 80** in Windows Defender Firewall (or your OS firewall) so connected phones can reach the server.

### 3. Install Python Dependencies
```bash
python -m venv venv
# Windows:
venv\Scripts\activate
pip install fastapi uvicorn httpx pyserial websockets
# Optional (for printable QR tent cards):
pip install "qrcode[pil]"
```

### 4. Start Local LLM (Optional Offline AI)
- **LM Studio:** Load a compact medical/general model (e.g., MedGemma / Qwen) and start the Local Server on port `1234` (`http://127.0.0.1:1234/v1/chat/completions`).
- **Ollama:** Update `LLM_URL` and `LLM_MODEL` at the top of `server.py`.
- If no LLM server is running, SOS-Link automatically falls back to rendering the verified `protocols.json` action cards cleanly.

### 5. Launch SOS-Link
- **Windows 1-Click:** Double-click `start_sos_link.bat`.
- **Manual:**
  ```bash
  uvicorn server:app --host 0.0.0.0 --port 80
  ```

---

## Built-In Security & Demo-Proofing

- **Host-Locked Mission Control:** `/command`, `/api/broadcast`, and `/api/reset` are restricted to host-laptop IPs (`127.0.0.1`, `::1`, `192.168.4.50`). Visiting `/command` from any external device redirects to `/`.
- **PIN-Protected Field Medic View:** `/medic` is gated behind a 4-digit Responder PIN (`MEDIC_PIN = "2412"` in `server.py`), validated via `POST /api/medic/auth` and sent via `X-Medic-Pin` on status updates.
- **Anti-Spam Rate Limiting:** Citizen SOS submissions (`POST /api/sos`) are rate-limited to 1 ticket per 15 seconds per external IP (`HTTP 429` with retry countdown). Hardware `PANIC` events and host-laptop requests are exempt.
- **100% Offline Frontend:** All HTML, CSS, JS, and inline SVGs are served locally with zero external network dependencies.

