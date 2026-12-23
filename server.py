import asyncio
import csv
import io
import json
import math
import os
import re
import sqlite3
import subprocess
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Dict, List, Optional, Set

import httpx
import serial
import serial.tools.list_ports
from fastapi import FastAPI, Header, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

# ================= CONFIGURATION =================
NANO_PORT_ENV = os.environ.get("NANO_PORT", "").strip()
NANO_BAUD = 9600
LAPTOP_URL = "http://192.168.4.50/"
ESP32_STATIONS_URL = "http://192.168.4.1/stations"

MEDIC_PIN = "2412"
ALLOWED_COMMAND_HOSTS = ("127.0.0.1", "::1", "192.168.4.50")
SOS_RATE_LIMIT_SECONDS = 15

# Works with LM Studio (port 1234) or Ollama (port 11434)
LLM_URL = "http://127.0.0.1:1234/v1/chat/completions"
LLM_MODELS_URL = "http://127.0.0.1:1234/v1/models"
LLM_MODEL = "local-model"  # LM Studio ignores this or uses loaded model; for Ollama set e.g. "qwen3:4b"
# =================================================

BASE_DIR = Path(__file__).parent
STATIC_DIR = BASE_DIR / "static"
PROTOCOLS_PATH = BASE_DIR / "protocols.json"
DB_PATH = BASE_DIR / "sos_log.db"

tickets: List[Dict] = []
active_broadcast: Optional[Dict] = None

nano_serial: Optional[serial.Serial] = None
nano_connected: bool = False
nano_port_name: Optional[str] = None
beacon_flashing: bool = False
nano_lock = threading.Lock()
stop_event = threading.Event()

esp32_online: bool = False
esp32_uptime_s: int = 0
ai_online: bool = False
host_macs: Set[str] = set()
rf_stations: Dict[str, Dict] = {}

last_sos_by_ip: Dict[str, float] = {}
main_loop: Optional[asyncio.AbstractEventLoop] = None


# ================= SQLITE PERSISTENCE & MIGRATION =================
def get_db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with get_db() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS tickets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                location TEXT NOT NULL,
                category TEXT NOT NULL,
                details TEXT NOT NULL,
                priority TEXT NOT NULL,
                status TEXT NOT NULL,
                source TEXT NOT NULL,
                time TEXT NOT NULL,
                headcount TEXT NOT NULL DEFAULT '1',
                battery INTEGER,
                charging INTEGER,
                ringing INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        existing_cols = {
            row["name"] for row in conn.execute("PRAGMA table_info(tickets)").fetchall()
        }
        migrations = [
            ("headcount", "TEXT NOT NULL DEFAULT '1'"),
            ("battery", "INTEGER"),
            ("charging", "INTEGER"),
            ("ringing", "INTEGER NOT NULL DEFAULT 0"),
        ]
        for col_name, col_def in migrations:
            if col_name not in existing_cols:
                conn.execute(f"ALTER TABLE tickets ADD COLUMN {col_name} {col_def}")

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ticket_id INTEGER NOT NULL,
                sender TEXT NOT NULL,
                text TEXT NOT NULL,
                time TEXT NOT NULL
            )
            """
        )
        conn.commit()


def load_messages_grouped() -> Dict[int, List[Dict]]:
    grouped: Dict[int, List[Dict]] = {}
    with get_db() as conn:
        rows = conn.execute(
            "SELECT id, ticket_id, sender, text, time FROM messages ORDER BY id ASC"
        ).fetchall()
    for r in rows:
        item = dict(r)
        grouped.setdefault(item["ticket_id"], []).append(item)
    return grouped


def load_tickets_from_db() -> List[Dict]:
    grouped_msgs = load_messages_grouped()
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT id, name, location, category, details, priority, status,
                   source, time, headcount, battery, charging, ringing
            FROM tickets
            ORDER BY id DESC
            """
        ).fetchall()
    result = []
    for r in rows:
        d = dict(r)
        d["charging"] = bool(d["charging"]) if d["charging"] is not None else None
        d["ringing"] = bool(d["ringing"])
        d["messages"] = grouped_msgs.get(d["id"], [])
        result.append(d)
    return result


def insert_ticket_db(ticket: Dict) -> int:
    with get_db() as conn:
        cur = conn.execute(
            """
            INSERT INTO tickets (
                name, location, category, details, priority, status,
                source, time, headcount, battery, charging, ringing
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                ticket["name"],
                ticket["location"],
                ticket["category"],
                ticket["details"],
                ticket["priority"],
                ticket["status"],
                ticket["source"],
                ticket["time"],
                ticket["headcount"],
                ticket["battery"],
                int(ticket["charging"]) if ticket["charging"] is not None else None,
                int(bool(ticket["ringing"])),
            ),
        )
        conn.commit()
        return int(cur.lastrowid)


def update_ticket_status_db(ticket_id: int, status: str):
    with get_db() as conn:
        conn.execute("UPDATE tickets SET status = ? WHERE id = ?", (status, ticket_id))
        conn.commit()


def update_ticket_telemetry_db(ticket_id: int, battery: Optional[int], charging: Optional[bool]):
    with get_db() as conn:
        conn.execute(
            "UPDATE tickets SET battery = ?, charging = ? WHERE id = ?",
            (battery, int(charging) if charging is not None else None, ticket_id),
        )
        conn.commit()


def update_ticket_ring_db(ticket_id: int, active: bool):
    with get_db() as conn:
        conn.execute("UPDATE tickets SET ringing = ? WHERE id = ?", (int(bool(active)), ticket_id))
        conn.commit()


def insert_message_db(ticket_id: int, sender: str, text: str, msg_time: str) -> Dict:
    with get_db() as conn:
        cur = conn.execute(
            "INSERT INTO messages (ticket_id, sender, text, time) VALUES (?, ?, ?, ?)",
            (ticket_id, sender, text, msg_time),
        )
        conn.commit()
        return {
            "id": int(cur.lastrowid),
            "ticket_id": ticket_id,
            "sender": sender,
            "text": text,
            "time": msg_time,
        }


def delete_ticket_db(ticket_id: int):
    with get_db() as conn:
        conn.execute("DELETE FROM messages WHERE ticket_id = ?", (ticket_id,))
        conn.execute("DELETE FROM tickets WHERE id = ?", (ticket_id,))
        conn.commit()


def clear_tickets_db():
    with get_db() as conn:
        conn.execute("DELETE FROM messages")
        conn.execute("DELETE FROM tickets")
        conn.commit()


# ================= CONNECTION MANAGER =================
class ConnectionManager:
    def __init__(self):
        self.clients: List[WebSocket] = []

    def unique_phone_count(self) -> int:
        ips = {
            ws.client.host
            for ws in self.clients
            if ws.client and ws.client.host and ws.client.host not in ALLOWED_COMMAND_HOSTS
        }
        return len(ips)

    async def connect(self, ws: WebSocket):
        await ws.accept()
        self.clients.append(ws)
        await self.broadcast({
            "type": "stats",
            "connected": self.unique_phone_count(),
            "nano_connected": nano_connected,
            "nano_port_name": nano_port_name,
            "beacon_flashing": beacon_flashing,
            "health": get_health_payload(),
        })

    async def disconnect(self, ws: WebSocket):
        if ws in self.clients:
            self.clients.remove(ws)
            await self.broadcast({
                "type": "stats",
                "connected": self.unique_phone_count(),
                "nano_connected": nano_connected,
                "nano_port_name": nano_port_name,
                "beacon_flashing": beacon_flashing,
                "health": get_health_payload(),
            })

    async def broadcast(self, payload: Dict):
        dead = []
        for ws in list(self.clients):
            try:
                await ws.send_json(payload)
            except Exception:
                dead.append(ws)
        if dead:
            for ws in dead:
                if ws in self.clients:
                    self.clients.remove(ws)


manager = ConnectionManager()


# ================= TELEMETRY & HARDWARE HELPERS =================
def collect_host_macs() -> Set[str]:
    macs: Set[str] = set()
    mac_re = re.compile(r"([0-9A-Fa-f]{2}(?:[:-][0-9A-Fa-f]{2}){5})")
    try:
        res = subprocess.run(
            ["getmac", "/fo", "csv", "/nh"],
            capture_output=True,
            text=True,
            timeout=3,
        )
        if res.returncode == 0:
            for match in mac_re.findall(res.stdout):
                macs.add(match.replace("-", ":").upper())
    except Exception:
        pass

    try:
        wlan_res = subprocess.run(
            ["netsh", "wlan", "show", "interfaces"],
            capture_output=True,
            text=True,
            timeout=3,
        )
        if wlan_res.returncode == 0:
            for line in wlan_res.stdout.splitlines():
                if "physical address" in line.lower():
                    m = mac_re.search(line)
                    if m:
                        macs.add(m.group(1).replace("-", ":").upper())
    except Exception:
        pass
    return macs


def rssi_band(rssi: float) -> str:
    if rssi >= -55:
        return "CLOSE"
    if rssi >= -72:
        return "MID"
    return "EDGE"


def get_health_payload() -> Dict:
    return {
        "esp32_online": esp32_online,
        "nano_connected": nano_connected,
        "nano_port": nano_port_name,
        "beacon_flashing": beacon_flashing,
        "sqlite_ok": DB_PATH.exists(),
        "ai_online": ai_online,
    }


def get_rf_radar_payload() -> Dict:
    now = time.time()
    active_list = [
        {
            "mac": st["mac"],
            "short_id": st["mac"][-5:].replace(":", ""),
            "rssi": st["rssi"],
            "ema_rssi": round(st["ema_rssi"], 1),
            "band": st["band"],
            "is_host": st["is_host"],
            "last_seen_s": round(max(0.0, now - st["last_seen"]), 1),
        }
        for st in rf_stations.values()
        if not st["is_host"] and (now - st["last_seen"]) <= 15.0
    ]
    active_list.sort(key=lambda x: x["ema_rssi"], reverse=True)
    return {
        "esp32_online": esp32_online,
        "uptime_s": esp32_uptime_s,
        "stations": active_list,
    }


def find_nano_port() -> Optional[str]:
    if NANO_PORT_ENV:
        return NANO_PORT_ENV
    for p in serial.tools.list_ports.comports():
        desc = (p.description or "").upper()
        hwid = (p.hwid or "").upper()
        # Explicitly exclude ESP32 CP210x adapters
        if p.vid == 0x10C4 or "CP210" in desc or "CP210" in hwid:
            continue
        # Match Arduino Nano CH340 USB-Serial
        if p.vid == 0x1A86 or "CH340" in desc or "USB-SERIAL" in desc:
            return p.device
    return None


def _close_nano_locked():
    global nano_serial, nano_connected, nano_port_name
    if nano_serial is not None:
        try:
            nano_serial.close()
        except Exception:
            pass
        nano_serial = None
    nano_connected = False
    nano_port_name = None


def _broadcast_hardware_status():
    if main_loop and not main_loop.is_closed():
        asyncio.run_coroutine_threadsafe(
            manager.broadcast({
                "type": "stats",
                "connected": manager.unique_phone_count(),
                "nano_connected": nano_connected,
                "nano_port_name": nano_port_name,
                "beacon_flashing": beacon_flashing,
                "health": get_health_payload(),
            }),
            main_loop,
        )


def send_nano(cmd: str):
    global beacon_flashing
    if cmd == "ALERT":
        beacon_flashing = True
    elif cmd == "CLEAR":
        beacon_flashing = False

    with nano_lock:
        if nano_serial and nano_serial.is_open:
            try:
                nano_serial.write(f"{cmd}\n".encode())
            except Exception as e:
                print(f"[Nano write error] {e}")
                _close_nano_locked()
                _broadcast_hardware_status()


def nano_watchdog_thread():
    global nano_serial, nano_connected, nano_port_name
    while not stop_event.is_set():
        port = find_nano_port()
        if not port:
            if nano_connected:
                with nano_lock:
                    _close_nano_locked()
                _broadcast_hardware_status()
            stop_event.wait(3.0)
            continue

        try:
            ser = serial.Serial(port, NANO_BAUD, timeout=1)
            with nano_lock:
                nano_serial = ser
                nano_connected = True
                nano_port_name = port
            print(f"[Nano] Connected on {port} — waiting 2.2s for boot reset...")
            _broadcast_hardware_status()

            # Wait 2.2s for hardware DTR reset before initial command
            if stop_event.wait(2.2):
                break

            has_open = any(t["status"] == "OPEN" for t in tickets)
            send_nano("ALERT" if has_open else "CLEAR")
            _broadcast_hardware_status()

            while not stop_event.is_set():
                line = ser.readline().decode(errors="ignore").strip()
                if line == "PANIC" and main_loop:
                    print("[Nano] Physical PANIC button triggered!")
                    asyncio.run_coroutine_threadsafe(
                        create_ticket(
                            name="Field Beacon #1",
                            location="Physical Panic Station",
                            category="Trapped / Emergency",
                            details="Physical hardware panic switch triggered (no phone required).",
                            source="Hardware Beacon",
                            headcount="1",
                        ),
                        main_loop,
                    )
        except Exception as e:
            print(f"[Nano] Disconnected / error ({e}) — retrying in 3s.")
            with nano_lock:
                _close_nano_locked()
            _broadcast_hardware_status()
            stop_event.wait(3.0)


async def rf_radar_and_health_poller():
    global esp32_online, esp32_uptime_s, ai_online, host_macs
    cycle = 0
    while not stop_event.is_set():
        try:
            if cycle % 15 == 0:
                host_macs = collect_host_macs()
                for st in rf_stations.values():
                    st["is_host"] = st["mac"] in host_macs

            async with httpx.AsyncClient(timeout=1.2) as client:
                # 1. Poll ESP32 /stations every 2.0s
                try:
                    r = await client.get(ESP32_STATIONS_URL)
                    if r.status_code == 200:
                        data = r.json()
                        esp32_online = True
                        esp32_uptime_s = int(data.get("uptime_s", 0))
                        now = time.time()
                        for st in data.get("stations", []):
                            mac = str(st.get("mac", "")).replace("-", ":").upper()
                            if not mac:
                                continue
                            rssi = float(st.get("rssi", -80))
                            prev = rf_stations.get(mac)
                            ema = (0.45 * rssi + 0.55 * prev["ema_rssi"]) if prev else rssi
                            rf_stations[mac] = {
                                "mac": mac,
                                "rssi": int(rssi),
                                "ema_rssi": ema,
                                "band": rssi_band(ema),
                                "is_host": mac in host_macs,
                                "last_seen": now,
                            }
                    else:
                        esp32_online = False
                except Exception:
                    esp32_online = False

                # 2. Check local LLM health on startup and every 20.0s (every 10th cycle)
                if cycle % 10 == 0:
                    try:
                        ar = await client.get(LLM_MODELS_URL, timeout=1.0)
                        ai_online = ar.status_code == 200
                    except Exception:
                        ai_online = False

            await manager.broadcast({
                "type": "rf_radar",
                "rf_radar": get_rf_radar_payload(),
                "health": get_health_payload(),
            })
        except Exception:
            pass

        cycle += 1
        await asyncio.sleep(2.0)


def get_client_ip(request: Request) -> str:
    return request.client.host if request.client else ""


def is_host_laptop(request: Request) -> bool:
    return get_client_ip(request) in ALLOWED_COMMAND_HOSTS


def quick_triage(category: str, details: str, headcount: str = "1") -> str:
    text = f"{category} {details}".lower()
    if any(k in text for k in ["bleed", "unconscious", "trapped", "fire", "breath", "cpr", "heart", "snake", "panic"]):
        return "P1 CRITICAL"
    if any(k in text for k in ["medical", "burn", "fracture", "injury", "injured", "shock"]):
        return "P2 URGENT"
    if headcount == "5+":
        return "P2 URGENT"
    return "P3 STABLE"


async def create_ticket(
    name: str,
    location: str,
    category: str,
    details: str,
    source: str = "Web",
    headcount: str = "1",
    battery: Optional[int] = None,
    charging: Optional[bool] = None,
):
    clean_hc = headcount if headcount in ("1", "2-5", "5+") else "1"
    ticket = {
        "name": name or "Anonymous",
        "location": location or "Unknown Location",
        "category": category,
        "details": details,
        "priority": quick_triage(category, details, clean_hc),
        "status": "OPEN",
        "source": source,
        "time": time.strftime("%H:%M:%S"),
        "headcount": clean_hc,
        "battery": battery,
        "charging": charging,
        "ringing": False,
        "messages": [],
    }
    ticket["id"] = insert_ticket_db(ticket)
    tickets.insert(0, ticket)
    send_nano("ALERT")
    await manager.broadcast({
        "type": "new_sos",
        "ticket": ticket,
        "nano_connected": nano_connected,
        "nano_port_name": nano_port_name,
        "beacon_flashing": beacon_flashing,
        "health": get_health_payload(),
    })
    return ticket


@asynccontextmanager
async def lifespan(app: FastAPI):
    global main_loop, host_macs
    main_loop = asyncio.get_running_loop()
    stop_event.clear()
    host_macs = collect_host_macs()
    init_db()
    tickets.clear()
    tickets.extend(load_tickets_from_db())
    if any(t["status"] == "OPEN" for t in tickets):
        send_nano("ALERT")

    nano_thread = threading.Thread(target=nano_watchdog_thread, daemon=True)
    nano_thread.start()
    poller_task = asyncio.create_task(rf_radar_and_health_poller())
    yield
    stop_event.set()
    poller_task.cancel()
    with nano_lock:
        if nano_serial and nano_serial.is_open:
            try:
                nano_serial.write(b"CLEAR\n")
            except Exception:
                pass
        _close_nano_locked()


app = FastAPI(lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


# --- Models ---
class SOSRequest(BaseModel):
    name: str = ""
    location: str
    category: str
    details: str = ""
    headcount: str = "1"
    battery: Optional[int] = None
    charging: Optional[bool] = None


class StatusUpdate(BaseModel):
    status: str  # OPEN | DISPATCHED | RESOLVED


class RingRequest(BaseModel):
    active: bool


class MessageRequest(BaseModel):
    sender: str  # victim | command | medic
    text: str


class BroadcastRequest(BaseModel):
    message: str


class FirstAidRequest(BaseModel):
    query: str
    lang: str = "en"


class MedicAuthRequest(BaseModel):
    pin: str


# --- Core Pages ---
@app.get("/")
async def citizen_page():
    return FileResponse(STATIC_DIR / "sos.html")


@app.get("/command")
async def command_page(request: Request):
    if not is_host_laptop(request):
        return RedirectResponse(url="/", status_code=302)
    return FileResponse(STATIC_DIR / "command.html")


@app.get("/medic")
async def medic_page():
    return FileResponse(STATIC_DIR / "medic.html")


# --- Captive Portal Auto-Popup Traps (Android, iOS, Windows) ---
@app.get("/generate_204")
@app.get("/gen_204")
@app.get("/hotspot-detect.html")
@app.get("/library/test/success.html")
@app.get("/connecttest.txt")
@app.get("/ncsi.txt")
@app.get("/canonical.html")
async def captive_redirect():
    return RedirectResponse(url=LAPTOP_URL, status_code=302)


# --- API Endpoints ---
@app.get("/api/state")
async def get_state():
    return {
        "tickets": tickets,
        "broadcast": active_broadcast,
        "connected": manager.unique_phone_count(),
        "nano_connected": nano_connected,
        "nano_port_name": nano_port_name,
        "beacon_flashing": beacon_flashing,
        "rf_radar": get_rf_radar_payload(),
        "health": get_health_payload(),
    }


@app.get("/api/export.csv")
async def export_csv(request: Request):
    if not is_host_laptop(request):
        raise HTTPException(status_code=403, detail="Forbidden: Host laptop access only.")

    rows = load_tickets_from_db()
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([
        "id", "time", "priority", "status", "category", "headcount",
        "battery", "charging", "location", "name", "source", "details",
    ])
    for r in rows:
        writer.writerow([
            r["id"], r["time"], r["priority"], r["status"], r["category"], r["headcount"],
            r["battery"] if r["battery"] is not None else "",
            r["charging"] if r["charging"] is not None else "",
            r["location"], r["name"], r["source"], r["details"],
        ])
    return Response(
        content=buf.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="sos_link_incidents.csv"'},
    )


@app.post("/api/medic/auth")
async def medic_auth(req: MedicAuthRequest):
    if req.pin == MEDIC_PIN:
        return {"ok": True}
    return JSONResponse({"ok": False, "error": "Invalid Responder PIN"}, status_code=401)


@app.post("/api/sos")
async def post_sos(req: SOSRequest, request: Request):
    if not is_host_laptop(request):
        ip = get_client_ip(request)
        now = time.monotonic()
        last = last_sos_by_ip.get(ip)
        if last is not None and (now - last) < SOS_RATE_LIMIT_SECONDS:
            remaining = max(1, math.ceil(SOS_RATE_LIMIT_SECONDS - (now - last)))
            return JSONResponse(
                {
                    "ok": False,
                    "error": f"Rate limit active. Wait {remaining}s before sending another SOS.",
                    "retry_after": remaining,
                },
                status_code=429,
            )
        last_sos_by_ip[ip] = now

    bat = max(0, min(100, int(req.battery))) if req.battery is not None else None
    ticket = await create_ticket(
        name=req.name,
        location=req.location,
        category=req.category,
        details=req.details,
        headcount=req.headcount,
        battery=bat,
        charging=req.charging,
    )
    return {"ok": True, "ticket": ticket}


@app.post("/api/sos/{ticket_id}/status")
async def update_status(
    ticket_id: int,
    req: StatusUpdate,
    request: Request,
    x_medic_pin: Optional[str] = Header(default=None, alias="X-Medic-Pin"),
):
    if not is_host_laptop(request) and x_medic_pin != MEDIC_PIN:
        raise HTTPException(status_code=401, detail="Unauthorized: Valid Responder PIN required.")

    for t in tickets:
        if t["id"] == ticket_id:
            t["status"] = req.status
            update_ticket_status_db(ticket_id, req.status)
            if req.status == "RESOLVED" and t.get("ringing"):
                t["ringing"] = False
                update_ticket_ring_db(ticket_id, False)
                await manager.broadcast({"type": "ring_beacon", "ticket_id": ticket_id, "active": False})
            if not any(x["status"] == "OPEN" for x in tickets):
                send_nano("CLEAR")
            await manager.broadcast({
                "type": "update_sos",
                "ticket": t,
                "nano_connected": nano_connected,
                "nano_port_name": nano_port_name,
                "beacon_flashing": beacon_flashing,
                "health": get_health_payload(),
            })
            return {"ok": True, "ticket": t, "beacon_flashing": beacon_flashing}
    return {"ok": False, "error": "Not found"}


@app.delete("/api/sos/{ticket_id}")
async def delete_ticket(ticket_id: int, request: Request):
    if not is_host_laptop(request):
        raise HTTPException(status_code=403, detail="Forbidden: Host laptop access only.")

    idx = next((i for i, t in enumerate(tickets) if t["id"] == ticket_id), None)
    if idx is None:
        raise HTTPException(status_code=404, detail="Ticket not found")

    tickets.pop(idx)
    delete_ticket_db(ticket_id)
    if not any(x["status"] == "OPEN" for x in tickets):
        send_nano("CLEAR")
    await manager.broadcast({
        "type": "delete_sos",
        "ticket_id": ticket_id,
        "nano_connected": nano_connected,
        "nano_port_name": nano_port_name,
        "beacon_flashing": beacon_flashing,
        "health": get_health_payload(),
    })
    return {"ok": True, "ticket_id": ticket_id, "beacon_flashing": beacon_flashing}


@app.post("/api/sos/{ticket_id}/ring")
async def ring_phone(
    ticket_id: int,
    req: RingRequest,
    request: Request,
    x_medic_pin: Optional[str] = Header(default=None, alias="X-Medic-Pin"),
):
    if not is_host_laptop(request) and x_medic_pin != MEDIC_PIN:
        raise HTTPException(status_code=401, detail="Unauthorized: Valid Responder PIN or host access required.")

    for t in tickets:
        if t["id"] == ticket_id:
            t["ringing"] = bool(req.active)
            update_ticket_ring_db(ticket_id, bool(req.active))
            await manager.broadcast({"type": "ring_beacon", "ticket_id": ticket_id, "active": bool(req.active)})
            await manager.broadcast({"type": "update_sos", "ticket": t})
            return {"ok": True, "ticket_id": ticket_id, "active": bool(req.active)}
    raise HTTPException(status_code=404, detail="Ticket not found")


@app.post("/api/sos/{ticket_id}/message")
async def post_ticket_message(
    ticket_id: int,
    req: MessageRequest,
    request: Request,
    x_medic_pin: Optional[str] = Header(default=None, alias="X-Medic-Pin"),
):
    sender = req.sender.strip().lower()
    if sender not in ("victim", "command", "medic"):
        raise HTTPException(status_code=400, detail="Invalid sender.")

    if sender == "command" and not is_host_laptop(request):
        raise HTTPException(status_code=403, detail="Forbidden: Host laptop access only.")
    if sender == "medic" and not is_host_laptop(request) and x_medic_pin != MEDIC_PIN:
        raise HTTPException(status_code=401, detail="Unauthorized: Valid Responder PIN required.")

    clean_text = req.text.strip()[:300]
    if not clean_text:
        raise HTTPException(status_code=400, detail="Message text cannot be empty.")

    for t in tickets:
        if t["id"] == ticket_id:
            msg_obj = insert_message_db(ticket_id, sender, clean_text, time.strftime("%H:%M:%S"))
            t.setdefault("messages", []).append(msg_obj)
            await manager.broadcast({
                "type": "ticket_message",
                "ticket_id": ticket_id,
                "message": msg_obj,
            })
            return {"ok": True, "message": msg_obj}
    raise HTTPException(status_code=404, detail="Ticket not found")


@app.post("/api/broadcast")
async def send_broadcast(req: BroadcastRequest, request: Request):
    if not is_host_laptop(request):
        raise HTTPException(status_code=403, detail="Forbidden: Host laptop access only.")

    global active_broadcast
    active_broadcast = {"message": req.message, "time": time.strftime("%H:%M:%S")}
    await manager.broadcast({"type": "broadcast", "data": active_broadcast})
    return {"ok": True}


@app.post("/api/reset")
async def reset_demo(request: Request):
    if not is_host_laptop(request):
        raise HTTPException(status_code=403, detail="Forbidden: Host laptop access only.")

    global active_broadcast
    clear_tickets_db()
    tickets.clear()
    active_broadcast = None
    send_nano("CLEAR")
    await manager.broadcast({
        "type": "reset",
        "nano_connected": nano_connected,
        "nano_port_name": nano_port_name,
        "beacon_flashing": beacon_flashing,
        "health": get_health_payload(),
    })
    return {"ok": True}


@app.post("/api/firstaid")
async def first_aid(req: FirstAidRequest):
    protocols = json.loads(PROTOCOLS_PATH.read_text(encoding="utf-8")) if PROTOCOLS_PATH.exists() else []
    q = req.query.lower()

    best_match = None
    best_score = 0
    for p in protocols:
        score = sum(1 for kw in p.get("keywords", []) if kw in q)
        if score > best_score:
            best_score = score
            best_match = p

    clean_protocol = None
    if best_match:
        clean_protocol = {
            "id": best_match.get("id", ""),
            "title": best_match.get("title", ""),
            "steps": best_match.get("steps", []),
            "donts": best_match.get("donts", []),
            "title_hi": best_match.get("title_hi", best_match.get("title", "")),
            "steps_hi": best_match.get("steps_hi", best_match.get("steps", [])),
            "donts_hi": best_match.get("donts_hi", best_match.get("donts", [])),
        }
        steps_text = "\n".join(f"{i}. {step}" for i, step in enumerate(clean_protocol["steps"], 1))
        donts_text = "; ".join(clean_protocol["donts"])
        context = f"Title: {clean_protocol['title']}\nSteps:\n{steps_text}\nAvoid: {donts_text}"
    else:
        context = "No specific protocol matched. General disaster first-aid safety."

    lang_instruction = (
        "Reply concisely in simple, easy-to-read Hindi (Devanagari) or clear Hinglish using clean plain text with NO markdown asterisks (*). "
        if req.lang == "hi"
        else "Reply in the same language as the user (English or Hinglish) using clean plain text with NO markdown asterisks (*). "
    )

    ai_reply = None
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            r = await client.post(
                LLM_URL,
                json={
                    "model": LLM_MODEL,
                    "temperature": 0.2,
                    "max_tokens": 180,
                    "messages": [
                        {
                            "role": "system",
                            "content": (
                                "You are SOS-Link, an offline disaster first-aid assistant. "
                                "Do NOT repeat the numbered protocol steps already displayed to the user. "
                                "Give 2 to 3 short, calm situational tips tailored to the user's exact query "
                                "(or concise direct safety steps if no protocol matched). "
                                + lang_instruction
                                + "Never echo, quote, or repeat the user's input text. If the user writes jokes, slang, or inappropriate words, ignore the tone completely and reply with calm, strictly professional emergency guidance. "
                                "Trust the matched Verified Protocol ONLY when it genuinely matches the user's emergency—if the matched protocol is clearly unrelated to what the user described, ignore the mismatched protocol and answer calmly using safe first-aid knowledge (while still trusting Hinglish terms like 'jal' = burn when the protocol is Fire & Thermal Burns).\n\n"
                                f"Verified reference:\n{context}"
                            ),
                        },
                        {"role": "user", "content": req.query},
                    ],
                },
            )
            if r.status_code == 200:
                ai_reply = r.json()["choices"][0]["message"]["content"]
    except Exception:
        ai_reply = None  # Offline fallback: verified protocol card still renders cleanly

    return {"protocol": clean_protocol, "ai_reply": ai_reply}


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    await manager.connect(ws)
    await ws.send_json({
        "type": "init",
        "tickets": tickets,
        "broadcast": active_broadcast,
        "connected": manager.unique_phone_count(),
        "nano_connected": nano_connected,
        "nano_port_name": nano_port_name,
        "beacon_flashing": beacon_flashing,
        "rf_radar": get_rf_radar_payload(),
        "health": get_health_payload(),
    })
    try:
        while True:
            raw = await ws.receive_text()
            try:
                msg = json.loads(raw)
            except Exception:
                continue
            if msg.get("type") == "telemetry" and msg.get("ticket_id"):
                tid = int(msg["ticket_id"])
                bat = msg.get("battery")
                bat_val = max(0, min(100, int(bat))) if bat is not None else None
                chg = bool(msg["charging"]) if msg.get("charging") is not None else None
                for t in tickets:
                    if t["id"] == tid:
                        t["battery"] = bat_val
                        t["charging"] = chg
                        update_ticket_telemetry_db(tid, bat_val, chg)
                        await manager.broadcast({"type": "update_sos", "ticket": t})
                        break
    except WebSocketDisconnect:
        await manager.disconnect(ws)
