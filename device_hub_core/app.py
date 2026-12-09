from __future__ import annotations

import argparse
import atexit
import ctypes
import getpass
import io
import json
import logging
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time
from datetime import datetime
import webbrowser

from flask import Flask, jsonify, render_template, request, send_from_directory
from flask import send_file
from pystrich.datamatrix import DataMatrixEncoder

try:
    from .autosleep_service import AutoSleepService
    from .printer_service import PrintOptions, PrinterService
    from .pdf_print_service import PdfPrintOptions, PdfPrintService
    from .scanner_service import ScannerService
    from .serial_service import DisplayService
    from .sea_war_service import SeaWarOptions, SeaWarService
    from .warranty_service import WarrantyService
    from .kkt_service import KktService
    from .scanner_config_service import ScannerConfigService
    from .discovery_service import LanDiscoveryService
except ImportError:
    from autosleep_service import AutoSleepService
    from printer_service import PrintOptions, PrinterService
    from pdf_print_service import PdfPrintOptions, PdfPrintService
    from scanner_service import ScannerService
    from serial_service import DisplayService
    from sea_war_service import SeaWarOptions, SeaWarService
    from warranty_service import WarrantyService
    from kkt_service import KktService
    from scanner_config_service import ScannerConfigService
    from discovery_service import LanDiscoveryService


def _resolve_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        candidates = [
            exe_dir / "device_hub_core",
            exe_dir / "device_hub_core" / "device_hub_core",
            exe_dir,
        ]
        for path in candidates:
            if (path / "templates").exists() and (path / "data").exists():
                return path
        for path in candidates:
            if path.exists():
                return path
    return Path(__file__).resolve().parent


BASE_DIR = _resolve_base_dir()
DATA_DIR = BASE_DIR / "data"
PRINTER_UPLOADED_IMAGES_DIR = DATA_DIR / "images"
PRINTER_DEFAULT_IMAGES_DIR = DATA_DIR / "printer_images"
PRINTER_PDF_DIR = DATA_DIR / "printer_pdf"
SCANNER_IMAGES_DIR = DATA_DIR / "scanner_images"
SCANNER_CONFIG_DIR = DATA_DIR / "scanner_configs"
LOG_DIR = DATA_DIR / "logs"
WARRANTY_DIR = DATA_DIR / "warranty"
WARRANTY_DB = WARRANTY_DIR / "warranty.db"
WARRANTY_EXAMPLE_INI = WARRANTY_DIR / "example.ini"
SETTINGS_FILE = DATA_DIR / "settings.json"
KKT_DIR = DATA_DIR / "kkt"
AUTOSLEEP_STATE_FILE = DATA_DIR / "autosleep_state.json"
FAVICON_FILE = DATA_DIR / "my_icon.ico"
LOG_DIR.mkdir(parents=True, exist_ok=True)
LOG_FILE = LOG_DIR / "app.log"
MAX_LOG_SIZE_BYTES = 5 * 1024 * 1024

class SizeCappedFileHandler(logging.FileHandler):
    def emit(self, record):
        try:
            if os.path.exists(self.baseFilename) and os.path.getsize(self.baseFilename) > MAX_LOG_SIZE_BYTES:
                self.acquire()
                try:
                    if self.stream is not None:
                        try:
                            self.stream.flush()
                        except Exception:
                            pass
                        self.stream.close()
                        self.stream = None
                    try:
                        os.remove(self.baseFilename)
                    except FileNotFoundError:
                        pass
                finally:
                    self.release()
        except Exception:
            pass
        super().emit(record)


LOG_FILE_HANDLER = SizeCappedFileHandler(LOG_FILE, encoding="utf-8", delay=True)
LOGGING_ENABLED = False
LOGGING_LOCK = threading.Lock()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    handlers=[LOG_FILE_HANDLER],
)
logger = logging.getLogger("device_hub_core")
SERVER_HOST = "127.0.0.1"
SERVER_PORT = 8787
PRINT_REMOTE_COOLDOWN_SECONDS = 60
_PRINT_COOLDOWN_BY_IP: dict[str, float] = {}
_PRINT_COOLDOWN_LOCK = threading.Lock()
DISCOVERY_UDP_PORT = 37021
def _remove_log_file_on_exit() -> None:
    with LOGGING_LOCK:
        try:
            LOG_FILE_HANDLER.flush()
        except Exception:
            pass
        try:
            LOG_FILE_HANDLER.close()
        except Exception:
            pass
        try:
            root_logger = logging.getLogger()
            if LOG_FILE_HANDLER in root_logger.handlers:
                root_logger.removeHandler(LOG_FILE_HANDLER)
        except Exception:
            pass
        try:
            if LOG_FILE.exists():
                LOG_FILE.unlink()
        except Exception:
            pass


def _set_logging_enabled(enabled: bool) -> bool:
    global LOGGING_ENABLED
    with LOGGING_LOCK:
        LOGGING_ENABLED = bool(enabled)
        LOG_FILE_HANDLER.setLevel(logging.INFO if LOGGING_ENABLED else logging.CRITICAL + 1)
    return LOGGING_ENABLED


def _read_settings() -> dict:
    if not SETTINGS_FILE.exists():
        return {}
    try:
        with open(SETTINGS_FILE, "r", encoding="utf-8") as fh:
            raw = json.load(fh)
        return raw if isinstance(raw, dict) else {}
    except Exception:
        logger.exception("Failed to read settings file")
        return {}


def _save_settings(data: dict, *, merge: bool = True) -> None:
    current = _read_settings() if merge else {}
    current.update(data or {})
    SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(SETTINGS_FILE, "w", encoding="utf-8") as fh:
        json.dump(current, fh, ensure_ascii=False, indent=2)




def _detect_local_ip() -> str:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("8.8.8.8", 80))
        return sock.getsockname()[0]
    except Exception:
        return "127.0.0.1"
    finally:
        sock.close()


def _detect_local_user() -> str:
    for getter in (lambda: os.environ.get("USERNAME", ""), lambda: getpass.getuser()):
        try:
            name = str(getter() or "").strip()
            if name:
                return name
        except Exception:
            continue
    return "unknown"


def _is_external_access_enabled() -> bool:
    return SERVER_HOST in {"0.0.0.0", "::"}


def _client_ip() -> str:
    return (request.remote_addr or "").removeprefix("::ffff:")


def _is_local_client() -> bool:
    ip = _client_ip()
    return bool(ip) and (ip in {"127.0.0.1", "::1"} or ip == _detect_local_ip())


def _require_local_access(feature_name: str):
    if _is_local_client():
        return None
    return _err(f"Действие доступно только на компьютере с Hub: {feature_name}.", 403)


def _remote_print_cooldown_seconds() -> int:
    if _is_local_client():
        return 0
    ip = _client_ip()
    if not ip:
        return 0
    now = time.time()
    with _PRINT_COOLDOWN_LOCK:
        until = float(_PRINT_COOLDOWN_BY_IP.get(ip, 0.0))
    if until <= now:
        return 0
    return int(max(1, round(until - now)))


def _acquire_remote_print_slot() -> tuple[bool, int]:
    if _is_local_client():
        return True, 0
    ip = _client_ip()
    if not ip:
        return True, 0
    now = time.time()
    with _PRINT_COOLDOWN_LOCK:
        until = float(_PRINT_COOLDOWN_BY_IP.get(ip, 0.0))
        if until > now:
            rem = int(max(1, round(until - now)))
            return False, rem
        _PRINT_COOLDOWN_BY_IP[ip] = now + float(PRINT_REMOTE_COOLDOWN_SECONDS)
    return True, 0


def _run_powershell_json(script: str):
    try:
        creationflags = 0
        startupinfo = None
        if os.name == "nt":
            creationflags = int(getattr(subprocess, "CREATE_NO_WINDOW", 0))
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startupinfo.wShowWindow = 0
        proc = subprocess.run(
            ["powershell", "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script],
            capture_output=True,
            timeout=15,
            creationflags=creationflags,
            startupinfo=startupinfo,
        )
        stdout_text = _decode_process_output(proc.stdout)
        stderr_text = _decode_process_output(proc.stderr)
        if proc.returncode != 0:
            return {"error": (stderr_text or stdout_text or "").strip() or "PowerShell failed."}
        out = (stdout_text or "").strip()
        if not out:
            return {}
        return json.loads(out)
    except Exception as exc:
        return {"error": str(exc)}


def _decode_process_output(raw) -> str:
    if raw is None:
        return ""
    if isinstance(raw, str):
        return raw
    if not isinstance(raw, (bytes, bytearray)):
        return str(raw)
    data = bytes(raw)
    for enc in ("utf-8", "cp866", "cp1251", "latin-1"):
        try:
            return data.decode(enc)
        except Exception:
            continue
    return data.decode("utf-8", errors="replace")


def _enumerate_display_modes() -> list[dict]:
    if os.name != "nt":
        return []

    user32 = ctypes.windll.user32

    class DISPLAY_DEVICEW(ctypes.Structure):
        _fields_ = [
            ("cb", ctypes.c_ulong),
            ("DeviceName", ctypes.c_wchar * 32),
            ("DeviceString", ctypes.c_wchar * 128),
            ("StateFlags", ctypes.c_ulong),
            ("DeviceID", ctypes.c_wchar * 128),
            ("DeviceKey", ctypes.c_wchar * 128),
        ]

    class DEVMODEW(ctypes.Structure):
        _fields_ = [
            ("dmDeviceName", ctypes.c_wchar * 32),
            ("dmSpecVersion", ctypes.c_ushort),
            ("dmDriverVersion", ctypes.c_ushort),
            ("dmSize", ctypes.c_ushort),
            ("dmDriverExtra", ctypes.c_ushort),
            ("dmFields", ctypes.c_ulong),
            ("dmPositionX", ctypes.c_long),
            ("dmPositionY", ctypes.c_long),
            ("dmDisplayOrientation", ctypes.c_ulong),
            ("dmDisplayFixedOutput", ctypes.c_ulong),
            ("dmColor", ctypes.c_short),
            ("dmDuplex", ctypes.c_short),
            ("dmYResolution", ctypes.c_short),
            ("dmTTOption", ctypes.c_short),
            ("dmCollate", ctypes.c_short),
            ("dmFormName", ctypes.c_wchar * 32),
            ("dmLogPixels", ctypes.c_ushort),
            ("dmBitsPerPel", ctypes.c_ulong),
            ("dmPelsWidth", ctypes.c_ulong),
            ("dmPelsHeight", ctypes.c_ulong),
            ("dmDisplayFlags", ctypes.c_ulong),
            ("dmDisplayFrequency", ctypes.c_ulong),
            ("dmICMMethod", ctypes.c_ulong),
            ("dmICMIntent", ctypes.c_ulong),
            ("dmMediaType", ctypes.c_ulong),
            ("dmDitherType", ctypes.c_ulong),
            ("dmReserved1", ctypes.c_ulong),
            ("dmReserved2", ctypes.c_ulong),
            ("dmPanningWidth", ctypes.c_ulong),
            ("dmPanningHeight", ctypes.c_ulong),
        ]

    devices: list[dict] = []
    i = 0
    while True:
        dd = DISPLAY_DEVICEW()
        dd.cb = ctypes.sizeof(DISPLAY_DEVICEW)
        if not user32.EnumDisplayDevicesW(None, i, ctypes.byref(dd), 0):
            break
        dev_name = str(dd.DeviceName or "").strip()
        if not dev_name:
            i += 1
            continue
        modes: set[tuple[int, int, int]] = set()
        m = 0
        while True:
            dm = DEVMODEW()
            dm.dmSize = ctypes.sizeof(DEVMODEW)
            if not user32.EnumDisplaySettingsW(dev_name, m, ctypes.byref(dm)):
                break
            w = int(dm.dmPelsWidth)
            h = int(dm.dmPelsHeight)
            hz = int(dm.dmDisplayFrequency or 0)
            if w > 0 and h > 0:
                modes.add((w, h, hz))
            m += 1
            if m > 600:
                break
        mode_items = [{"width": w, "height": h, "hz": hz} for (w, h, hz) in sorted(modes, key=lambda x: (x[0] * x[1], x[0], x[1], x[2]))]
        devices.append(
            {
                "device_name": dev_name,
                "device_string": str(dd.DeviceString or "").strip(),
                "device_id": str(dd.DeviceID or "").strip(),
                "state_flags": int(dd.StateFlags),
                "modes": mode_items[-120:],
            }
        )
        i += 1
        if i > 24:
            break
    return devices


_set_logging_enabled(False)

app = Flask(__name__, template_folder=str(BASE_DIR / "templates"))
display_service = DisplayService()
printer_service = PrinterService(PRINTER_UPLOADED_IMAGES_DIR, PRINTER_DEFAULT_IMAGES_DIR)
pdf_print_service = PdfPrintService(PRINTER_PDF_DIR, idle_unload_seconds=90)
scanner_service = ScannerService(SCANNER_IMAGES_DIR)
try:
    _scanner_auto_clear_settings = _read_settings()
    scanner_service.configure_auto_clear(
        enabled=bool(_scanner_auto_clear_settings.get("scanner_auto_clear_enabled", True)),
        seconds=int(_scanner_auto_clear_settings.get("scanner_auto_clear_seconds", 10)),
    )
except (TypeError, ValueError):
    scanner_service.configure_auto_clear(enabled=True, seconds=10)
autosleep_service = AutoSleepService(state_file=AUTOSLEEP_STATE_FILE)
sea_war_service = SeaWarService()
warranty_service = WarrantyService(WARRANTY_DB, seed_ini_path=WARRANTY_EXAMPLE_INI)
kkt_service = KktService(KKT_DIR)
scanner_config_service = ScannerConfigService(SCANNER_CONFIG_DIR)
discovery_service = LanDiscoveryService(
    lambda: {
        "name": "Jeronimo701's MultiTool Hub Engineers",
        "computer_name": socket.gethostname(),
        "user_name": _detect_local_user(),
        "ip": _detect_local_ip(),
        "port": SERVER_PORT,
        "host": SERVER_HOST,
        "external_access": _is_external_access_enabled(),
        "discovery_port": DISCOVERY_UDP_PORT,
    },
    listen_port=DISCOVERY_UDP_PORT,
)


def _ok(payload=None, **kwargs):
    if payload is None:
        payload = {}
    payload.update(kwargs)
    return jsonify({"ok": True, **_normalize_texts(payload)})


def _err(message: str, code: int = 400):
    return jsonify({"ok": False, "error": _normalize_texts(message)}), code


def _looks_like_mojibake(text: str) -> bool:
    # Typical broken UTF-8 interpreted as CP1251: lots of 'Р'/'С' digraph noise.
    markers = ("Р", "С", "Ѓ", "Ќ", "љ", "Ґ", "ў")
    return sum(text.count(m) for m in markers) >= 2


def _fix_mojibake_text(text: str) -> str:
    if not text or not _looks_like_mojibake(text):
        return text
    try:
        fixed = text.encode("cp1251").decode("utf-8")
    except Exception:
        return text
    # Keep conversion only if it meaningfully reduces mojibake markers.
    if _looks_like_mojibake(fixed) and fixed.count("Р") + fixed.count("С") >= text.count("Р") + text.count("С"):
        return text
    return fixed


def _normalize_texts(value):
    if isinstance(value, str):
        return _fix_mojibake_text(value)
    if isinstance(value, list):
        return [_normalize_texts(v) for v in value]
    if isinstance(value, tuple):
        return tuple(_normalize_texts(v) for v in value)
    if isinstance(value, dict):
        return {k: _normalize_texts(v) for k, v in value.items()}
    return value


@app.get("/")
def index():
    logger.info("UI opened from %s", request.remote_addr)
    return render_template("index.html")


@app.get("/api/health")
def api_health():
    try:
        checks = {
            "base_dir_exists": BASE_DIR.exists(),
            "data_dir_exists": DATA_DIR.exists(),
            "template_exists": (BASE_DIR / "templates" / "index.html").exists(),
        }
        status = "ok" if all(bool(v) for v in checks.values()) else "degraded"
        return _ok(
            status=status,
            ts=datetime.now().isoformat(timespec="seconds"),
            app="device_hub_core",
            checks=checks,
        )
    except Exception as exc:
        return _err(str(exc), 500)


@app.get("/api/display/ports")
def display_ports():
    try:
        return _ok(ports=display_service.list_ports(), status=display_service.status())
    except Exception as exc:
        return _err(str(exc), 500)


@app.get("/api/display/status")
def display_status():
    return _ok(status=display_service.status())


@app.get("/api/display/system-info")
def display_system_info():
    try:
        ps_script = r"""
$ErrorActionPreference = 'SilentlyContinue'
$connMap = @{}
try {
  Get-CimInstance -Namespace root\wmi -ClassName WmiMonitorConnectionParams | ForEach-Object {
    $connMap[$_.InstanceName] = [int]$_.VideoOutputTechnology
  }
} catch {}

$connNames = @{
  '-2'='UNINITIALIZED'; '-1'='OTHER'; '0'='VGA'; '1'='SVIDEO'; '2'='COMPOSITE_VIDEO';
  '3'='COMPONENT_VIDEO'; '4'='DVI'; '5'='HDMI'; '6'='LVDS'; '8'='D_JPN'; '9'='SDI';
  '10'='DISPLAYPORT_EXTERNAL'; '11'='DISPLAYPORT_EMBEDDED'; '12'='UDI_EXTERNAL';
  '13'='UDI_EMBEDDED'; '14'='SDTV_DONGLE'; '15'='MIRACAST'; '16'='INDIRECT_WIRED';
  '2147483648'='INTERNAL'
}

$mon = @()
try {
  $mon = Get-CimInstance -Namespace root\wmi -ClassName WmiMonitorID | ForEach-Object {
    $name = (($_.UserFriendlyName | Where-Object { $_ -ne 0 }) | ForEach-Object { [char]$_ }) -join ''
    $man = (($_.ManufacturerName | Where-Object { $_ -ne 0 }) | ForEach-Object { [char]$_ }) -join ''
    $serial = (($_.SerialNumberID | Where-Object { $_ -ne 0 }) | ForEach-Object { [char]$_ }) -join ''
    $inst = [string]$_.InstanceName
    $code = if ($connMap.ContainsKey($inst)) { [int]$connMap[$inst] } else { $null }
    $nameConn = if ($null -ne $code -and $connNames.ContainsKey([string]$code)) { $connNames[[string]$code] } else { 'UNKNOWN' }
    [pscustomobject]@{
      instance_name=$inst
      manufacturer=$man
      model=$name
      serial=$serial
      connection_code=$code
      connection_type=$nameConn
    }
  }
} catch {}

$desk = @()
try {
  $desk = Get-CimInstance Win32_DesktopMonitor | Select-Object Name,ScreenWidth,ScreenHeight,PNPDeviceID,Status
} catch {}

$gpu = @()
try {
  $gpu = Get-CimInstance Win32_VideoController | Select-Object Name,VideoProcessor,DriverVersion,DriverDate,AdapterRAM,CurrentHorizontalResolution,CurrentVerticalResolution,CurrentRefreshRate,InfFilename,InfSection,Status
} catch {}

$os = @{}
try {
  $os = Get-CimInstance Win32_OperatingSystem | Select-Object Caption,Version,BuildNumber
} catch {}

[pscustomobject]@{
  monitors=$mon
  desktop_monitors=$desk
  gpus=$gpu
  os=$os
} | ConvertTo-Json -Depth 8
"""
        ps_data = _run_powershell_json(ps_script)
        modes = _enumerate_display_modes()
        return _ok(info=ps_data, display_modes=modes)
    except Exception as exc:
        return _err(str(exc))


@app.post("/api/display/connect")
def display_connect():
    try:
        body = request.get_json(force=True)
        logger.info("Display connect requested: %s", body.get("port"))
        status = display_service.connect(
            port=body["port"],
            baudrate=int(body.get("baudrate", 9600)),
            databits=int(body.get("databits", 8)),
            parity=body.get("parity", "N"),
            stopbits=str(body.get("stopbits", "1")),
            encoding=body.get("encoding", "cp866"),
        )
        return _ok(status=status)
    except Exception as exc:
        return _err(str(exc))


@app.post("/api/display/disconnect")
def display_disconnect():
    try:
        logger.info("Display disconnect requested")
        return _ok(status=display_service.disconnect())
    except Exception as exc:
        return _err(str(exc))


@app.post("/api/display/send")
def display_send():
    try:
        body = request.get_json(force=True)
        return _ok(
            status=display_service.send_text(
                line1=body.get("line1", ""),
                line2=body.get("line2", ""),
                encoding=body.get("encoding"),
            )
        )
    except Exception as exc:
        return _err(str(exc))


@app.post("/api/display/clear")
def display_clear():
    try:
        return _ok(status=display_service.clear())
    except Exception as exc:
        return _err(str(exc))


@app.post("/api/display/scroll/start")
def display_scroll_start():
    try:
        body = request.get_json(force=True)
        kind = body.get("kind", "cyrillic")
        return _ok(status=display_service.start_scroll(kind))
    except Exception as exc:
        return _err(str(exc))


@app.post("/api/display/scroll/stop")
def display_scroll_stop():
    try:
        return _ok(status=display_service.stop_scroll())
    except Exception as exc:
        return _err(str(exc))


@app.get("/api/printer/printers")
def printer_printers():
    try:
        return _ok(printers=printer_service.list_printers())
    except Exception as exc:
        return _err(str(exc), 500)


@app.get("/api/printer/images")
def printer_images():
    try:
        return _ok(
            images=printer_service.list_images(),
            default_dir=str(PRINTER_DEFAULT_IMAGES_DIR),
            uploaded_dir=str(PRINTER_UPLOADED_IMAGES_DIR),
        )
    except Exception as exc:
        return _err(str(exc), 500)


@app.get("/api/printer/images/<name>")
def printer_image(name: str):
    try:
        safe_path = printer_service.image_path(name)
        return send_from_directory(safe_path.parent, safe_path.name)
    except Exception as exc:
        return _err(str(exc), 404)


@app.get("/api/printer/preview/<path:image_id>")
def printer_preview(image_id: str):
    try:
        options = PrintOptions(
            label_width_mm=int(request.args.get("label_width_mm", "60")),
            label_height_mm=int(request.args.get("label_height_mm", "40")),
            copies=1,
            dither_enabled=request.args.get("dither_enabled", "0") in {"1", "true", "True"},
            dither_level=float(request.args.get("dither_level", "1")),
        )
        out = printer_service.build_preview(image_id, options)
        buff = io.BytesIO()
        out.save(buff, format="PNG")
        buff.seek(0)
        return send_file(buff, mimetype="image/png")
    except Exception as exc:
        return _err(str(exc), 404)


@app.get("/api/scanner/ports")
def scanner_ports():
    try:
        return _ok(ports=scanner_service.list_ports(), status=scanner_service.status())
    except Exception as exc:
        return _err(str(exc), 500)


@app.get("/api/scanner/status")
def scanner_status():
    return _ok(status=scanner_service.status())


@app.post("/api/scanner/connect")
def scanner_connect():
    try:
        body = request.get_json(force=True)
        logger.info("Scanner connect requested: %s", body.get("port"))
        status = scanner_service.connect(
            port=body["port"],
            baudrate=int(body.get("baudrate", 9600)),
            databits=int(body.get("databits", 8)),
            parity=body.get("parity", "N"),
            stopbits=str(body.get("stopbits", "1")),
        )
        return _ok(status=status)
    except Exception as exc:
        return _err(str(exc))


@app.post("/api/scanner/disconnect")
def scanner_disconnect():
    try:
        logger.info("Scanner disconnect requested")
        return _ok(status=scanner_service.disconnect())
    except Exception as exc:
        return _err(str(exc))


@app.get("/api/scanner/stream")
def scanner_stream():
    try:
        limit = int(request.args.get("limit", "300"))
        return _ok(**scanner_service.stream_snapshot(limit=limit))
    except Exception as exc:
        return _err(str(exc))


@app.post("/api/scanner/stream/clear")
def scanner_stream_clear():
    scanner_service.clear_lines()
    return _ok()


@app.get("/api/scanner/autoclear")
def scanner_auto_clear_info():
    return _ok(config=scanner_service.auto_clear_config())


@app.post("/api/scanner/autoclear")
def scanner_auto_clear_save():
    denied = _require_local_access("Scanner auto clear settings")
    if denied:
        return denied
    try:
        body = request.get_json(force=True)
        raw_enabled = body.get("enabled", True)
        enabled = raw_enabled if isinstance(raw_enabled, bool) else str(raw_enabled).strip().lower() in {"1", "true", "yes", "on"}
        seconds = int(body.get("seconds", 10))
        config = scanner_service.configure_auto_clear(enabled=enabled, seconds=seconds)
        _save_settings({
            "scanner_auto_clear_enabled": config["enabled"],
            "scanner_auto_clear_seconds": config["seconds"],
        })
        return _ok(config=config, message="Scanner auto clear settings saved.")
    except (TypeError, ValueError):
        return _err("Время автоочистки должно быть от 1 до 3600 секунд.")
    except Exception as exc:
        return _err(str(exc))


@app.post("/api/scanner/keyboard/event")
def scanner_keyboard_event():
    try:
        body = request.get_json(force=True)
        event_type = str(body.get("event_type", "down")).lower()
        key = str(body.get("key", ""))
        code = str(body.get("code", ""))
        if event_type not in {"down", "up"}:
            return _err("Invalid event_type.")
        scanner_service.append_keyboard_event(event_type, key, code)
        return _ok()
    except Exception as exc:
        return _err(str(exc))


@app.get("/api/scanner/images")
def scanner_images():
    try:
        return _ok(images=scanner_service.list_images())
    except Exception as exc:
        return _err(str(exc), 500)


@app.get("/api/scanner/images/<name>")
def scanner_image(name: str):
    try:
        safe_path = scanner_service.image_path(name)
        return send_from_directory(safe_path.parent, safe_path.name)
    except Exception as exc:
        return _err(str(exc), 404)


@app.get("/api/scanner/datamatrix")
def scanner_datamatrix_preview():
    try:
        # The visible [GS] marker is encoded as the real group-separator byte.
        text = str(request.args.get("text", "123[GS]123"))[:2000].replace("[GS]", "\x1d")
        inverted = request.args.get("inverted", "0") in {"1", "true", "True"}
        style = str(request.args.get("style", "square"))
        dot_scale = max(0.2, min(float(request.args.get("dot_scale", "0.75")), 1.0))
        encoder = DataMatrixEncoder(text, force_byte_mode=True)
        cell_size = 12
        image = encoder.get_pilimage(cell_size).convert("RGB")
        if style == "dots":
            from PIL import Image, ImageDraw
            background, foreground = (("black", "white") if inverted else ("white", "black"))
            styled = Image.new("RGB", image.size, background)
            draw = ImageDraw.Draw(styled)
            pixels = image.load()
            for y in range(0, image.height, cell_size):
                for x in range(0, image.width, cell_size):
                    if pixels[min(x + cell_size // 2, image.width - 1), min(y + cell_size // 2, image.height - 1)] == (0, 0, 0):
                        module_size = cell_size * dot_scale
                        offset = (cell_size - module_size) / 2
                        box = (x + offset, y + offset, x + offset + module_size, y + offset + module_size)
                        draw.ellipse(box, fill=foreground)
            image = styled
        elif inverted:
            from PIL import ImageOps
            image = ImageOps.invert(image)
        buff = io.BytesIO()
        image.save(buff, format="PNG")
        buff.seek(0)
        return send_file(buff, mimetype="image/png")
    except Exception as exc:
        return _err(str(exc), 400)


@app.get("/api/scanner/configs")
def scanner_configs():
    try:
        return _ok(items=scanner_config_service.list_items(), models=scanner_config_service.list_models())
    except Exception as exc:
        return _err(str(exc))


@app.get("/api/scanner/configs/image/<name>")
def scanner_config_image(name: str):
    try:
        p = scanner_config_service.image_path(name)
        return send_from_directory(p.parent, p.name)
    except Exception as exc:
        return _err(str(exc), 404)


@app.post("/api/scanner/configs/upload")
def scanner_config_upload():
    try:
        denied = _require_local_access("Сканеры: загрузка настроек")
        if denied:
            return denied
        model = request.form.get("model", "")
        description = request.form.get("description", "")
        file = request.files.get("file")
        item = scanner_config_service.save_upload(model=model, description=description, uploaded_file=file)
        return _ok(message="Конфигурация сканера сохранена.", item=item)
    except Exception as exc:
        return _err(str(exc))


@app.post("/api/scanner/configs/delete")
def scanner_config_delete():
    try:
        denied = _require_local_access("Сканеры: удаление настроек")
        if denied:
            return denied
        body = request.get_json(force=True)
        scanner_config_service.delete_item(str(body.get("id", "")))
        return _ok(message="Конфигурация удалена.")
    except Exception as exc:
        return _err(str(exc))


@app.post("/api/scanner/configs/update")
def scanner_config_update():
    try:
        denied = _require_local_access("Сканеры: редактирование настроек")
        if denied:
            return denied
        body = request.get_json(force=True)
        item = scanner_config_service.update_item(
            item_id=str(body.get("id", "")),
            model=str(body.get("model", "")),
            description=str(body.get("description", "")),
        )
        return _ok(message="Конфигурация обновлена.", item=item)
    except Exception as exc:
        return _err(str(exc))


@app.post("/api/printer/upload")
def printer_upload():
    file = request.files.get("file")
    if file is None:
        return _err("File not provided.")
    try:
        name = printer_service.save_upload(file)
        return _ok(name=name, images=printer_service.list_images())
    except Exception as exc:
        return _err(str(exc))


@app.get("/api/printer/pdf/files")
def printer_pdf_files():
    try:
        state = pdf_print_service.debug_state()
        return _ok(
            files=pdf_print_service.list_files(),
            dir=str(PRINTER_PDF_DIR),
            cache=state,
        )
    except Exception as exc:
        return _err(str(exc), 500)


@app.post("/api/printer/pdf/upload")
def printer_pdf_upload():
    file = request.files.get("file")
    if file is None:
        return _err("File not provided.")
    try:
        file_id = pdf_print_service.save_upload(file)
        return _ok(file_id=file_id, files=pdf_print_service.list_files())
    except Exception as exc:
        return _err(str(exc))


@app.post("/api/printer/pdf/clear-files")
def printer_pdf_clear_files():
    denied = _require_local_access("Очистка папки PDF")
    if denied:
        return denied
    try:
        removed = pdf_print_service.clear_files()
        return _ok(message=f"PDF С„Р°Р№Р»РѕРІ СѓРґР°Р»РµРЅРѕ: {removed}.", removed=removed, files=pdf_print_service.list_files())
    except Exception as exc:
        return _err(str(exc))


@app.get("/api/printer/pdf/info/<path:file_id>")
def printer_pdf_info(file_id: str):
    try:
        return _ok(file_id=file_id, pages=pdf_print_service.page_count(file_id))
    except Exception as exc:
        return _err(str(exc), 404)


@app.get("/api/printer/pdf/preview/<path:file_id>")
def printer_pdf_preview(file_id: str):
    try:
        page = int(request.args.get("page", "1"))
        options = _read_pdf_print_options(request.args)
        out = pdf_print_service.build_preview(file_id, page, options)
        buff = io.BytesIO()
        out.save(buff, format="PNG")
        buff.seek(0)
        return send_file(buff, mimetype="image/png")
    except Exception as exc:
        return _err(str(exc), 400)


@app.post("/api/printer/pdf/print/page")
def printer_pdf_print_page():
    try:
        allowed, wait_sec = _acquire_remote_print_slot()
        if not allowed:
            return _err(f"Р”Р»СЏ СѓРґР°Р»С‘РЅРЅРѕРіРѕ РґРѕСЃС‚СѓРїР° РїРµС‡Р°С‚СЊ РґРѕСЃС‚СѓРїРЅР° 1 СЂР°Р· РІ РјРёРЅСѓС‚Сѓ. РџРѕРґРѕР¶РґРёС‚Рµ {wait_sec} СЃРµРє.", 429)
        body = request.get_json(force=True)
        file_id = str(body.get("file_id", "")).strip()
        if not file_id:
            return _err("file_id is required.")
        page = int(body.get("page", 1))
        logger.info("Printer PDF single page print: printer=%s file=%s page=%s", body.get("printer"), file_id, page)
        pdf_print_service.print_page(
            printer_name=str(body.get("printer", "")),
            file_id=file_id,
            page=page,
            options=_read_pdf_print_options(body),
        )
        return _ok(message="PDF page sent to printer.")
    except Exception as exc:
        return _err(str(exc))


@app.post("/api/printer/pdf/print/all")
def printer_pdf_print_all():
    try:
        allowed, wait_sec = _acquire_remote_print_slot()
        if not allowed:
            return _err(f"Р”Р»СЏ СѓРґР°Р»С‘РЅРЅРѕРіРѕ РґРѕСЃС‚СѓРїР° РїРµС‡Р°С‚СЊ РґРѕСЃС‚СѓРїРЅР° 1 СЂР°Р· РІ РјРёРЅСѓС‚Сѓ. РџРѕРґРѕР¶РґРёС‚Рµ {wait_sec} СЃРµРє.", 429)
        body = request.get_json(force=True)
        file_id = str(body.get("file_id", "")).strip()
        if not file_id:
            return _err("file_id is required.")
        first_page = body.get("first_page")
        last_page = body.get("last_page")
        fp = int(first_page) if first_page not in (None, "", 0, "0") else None
        lp = int(last_page) if last_page not in (None, "", 0, "0") else None
        logger.info("Printer PDF full print: printer=%s file=%s range=%s..%s", body.get("printer"), file_id, fp, lp)
        pdf_print_service.print_all(
            printer_name=str(body.get("printer", "")),
            file_id=file_id,
            options=_read_pdf_print_options(body),
            first_page=fp,
            last_page=lp,
        )
        return _ok(message="PDF document sent to printer.")
    except Exception as exc:
        return _err(str(exc))


def _read_print_options(body: dict) -> PrintOptions:
    return PrintOptions(
        label_width_mm=int(body.get("label_width_mm", 60)),
        label_height_mm=int(body.get("label_height_mm", 40)),
        copies=int(body.get("copies", 1)),
        dither_enabled=bool(body.get("dither_enabled", False)),
        dither_level=float(body.get("dither_level", 1)),
    )


def _read_pdf_print_options(body: dict) -> PdfPrintOptions:
    raw_dither = body.get("dither_enabled", False)
    raw_invert = body.get("invert", False)
    dither = raw_dither if isinstance(raw_dither, bool) else str(raw_dither).strip().lower() in {"1", "true", "yes", "on"}
    invert = raw_invert if isinstance(raw_invert, bool) else str(raw_invert).strip().lower() in {"1", "true", "yes", "on"}
    return PdfPrintOptions(
        label_width_mm=int(body.get("label_width_mm", 60)),
        label_height_mm=int(body.get("label_height_mm", 40)),
        copies=int(body.get("copies", 1)),
        dither_enabled=bool(dither),
        dither_level=float(body.get("dither_level", 1)),
        invert=bool(invert),
        scale_percent=int(body.get("scale_percent", 100)),
    )


def _read_seawar_options(data: dict) -> SeaWarOptions:
    raw_check = data.get("is_check_label", False)
    check_label = raw_check if isinstance(raw_check, bool) else str(raw_check).strip().lower() in {"1", "true", "yes", "on"}
    return SeaWarOptions(
        label_width_mm=int(data.get("label_width_mm", 60)),
        label_height_mm=int(data.get("label_height_mm", 30)),
        grid_size=int(data.get("grid_size", 10)),
        is_check_label=check_label,
        ship_display_mode=str(data.get("ship_display_mode", "outline")),
    )


@app.post("/api/printer/print/current")
def printer_print_current():
    try:
        allowed, wait_sec = _acquire_remote_print_slot()
        if not allowed:
            return _err(f"Р”Р»СЏ СѓРґР°Р»С‘РЅРЅРѕРіРѕ РґРѕСЃС‚СѓРїР° РїРµС‡Р°С‚СЊ РґРѕСЃС‚СѓРїРЅР° 1 СЂР°Р· РІ РјРёРЅСѓС‚Сѓ. РџРѕРґРѕР¶РґРёС‚Рµ {wait_sec} СЃРµРє.", 429)
        body = request.get_json(force=True)
        image_id = body.get("image_id") or body.get("image_name")
        if not image_id:
            return _err("Image is required.")
        logger.info("Printer current image print: printer=%s image=%s", body.get("printer"), image_id)
        printer_service.print_current(
            printer_name=body["printer"],
            image_id=image_id,
            options=_read_print_options(body),
        )
        return _ok(message="Current image sent to printer.")
    except Exception as exc:
        return _err(str(exc))


@app.post("/api/printer/print/all")
def printer_print_all():
    try:
        allowed, wait_sec = _acquire_remote_print_slot()
        if not allowed:
            return _err(f"Р”Р»СЏ СѓРґР°Р»С‘РЅРЅРѕРіРѕ РґРѕСЃС‚СѓРїР° РїРµС‡Р°С‚СЊ РґРѕСЃС‚СѓРїРЅР° 1 СЂР°Р· РІ РјРёРЅСѓС‚Сѓ. РџРѕРґРѕР¶РґРёС‚Рµ {wait_sec} СЃРµРє.", 429)
        body = request.get_json(force=True)
        logger.info("Printer all images print: printer=%s", body.get("printer"))
        printer_service.print_all(
            printer_name=body["printer"],
            options=_read_print_options(body),
        )
        return _ok(message="All images sent to printer.")
    except Exception as exc:
        return _err(str(exc))


@app.post("/api/printer/print/text")
def printer_print_text():
    try:
        allowed, wait_sec = _acquire_remote_print_slot()
        if not allowed:
            return _err(f"Р”Р»СЏ СѓРґР°Р»С‘РЅРЅРѕРіРѕ РґРѕСЃС‚СѓРїР° РїРµС‡Р°С‚СЊ РґРѕСЃС‚СѓРїРЅР° 1 СЂР°Р· РІ РјРёРЅСѓС‚Сѓ. РџРѕРґРѕР¶РґРёС‚Рµ {wait_sec} СЃРµРє.", 429)
        body = request.get_json(force=True)
        logger.info("Printer text print: printer=%s copies=%s", body.get("printer"), body.get("copies", 1))
        printer_service.print_text(
            printer_name=body["printer"],
            text=body.get("text", ""),
            copies=int(body.get("copies", 1)),
            encoding=body.get("encoding", "utf-8"),
            left_margin_mm=int(body.get("left_margin_mm", 3)),
            top_margin_mm=int(body.get("top_margin_mm", 1)),
            line_spacing_mm=int(body.get("line_spacing_mm", 1)),
            font_size=int(body.get("font_size", 30)),
        )
        return _ok(message="Text sent to printer.")
    except Exception as exc:
        return _err(str(exc))


@app.post("/api/printer/print/text/test-encodings")
def printer_print_text_test_encodings():
    try:
        allowed, wait_sec = _acquire_remote_print_slot()
        if not allowed:
            return _err(f"Р”Р»СЏ СѓРґР°Р»С‘РЅРЅРѕРіРѕ РґРѕСЃС‚СѓРїР° РїРµС‡Р°С‚СЊ РґРѕСЃС‚СѓРїРЅР° 1 СЂР°Р· РІ РјРёРЅСѓС‚Сѓ. РџРѕРґРѕР¶РґРёС‚Рµ {wait_sec} СЃРµРє.", 429)
        body = request.get_json(force=True)
        logger.info("Printer text test encodings: printer=%s", body.get("printer"))
        encodings = body.get("encodings") or ["866", "1252", "1251", "utf-8", "cp1251", "koi8-r", "iso-8859-5"]
        printer_service.test_all_encodings(
            printer_name=body["printer"],
            text=body.get("text", ""),
            encodings=[str(x) for x in encodings],
            left_margin_mm=int(body.get("left_margin_mm", 3)),
            top_margin_mm=int(body.get("top_margin_mm", 1)),
            line_spacing_mm=int(body.get("line_spacing_mm", 1)),
            font_size=int(body.get("font_size", 30)),
        )
        return _ok(message="Encoding test pages sent to printer.")
    except Exception as exc:
        return _err(str(exc))


@app.post("/api/printer/print/text/compare-encodings")
def printer_print_text_compare_encodings():
    try:
        allowed, wait_sec = _acquire_remote_print_slot()
        if not allowed:
            return _err(f"Р”Р»СЏ СѓРґР°Р»С‘РЅРЅРѕРіРѕ РґРѕСЃС‚СѓРїР° РїРµС‡Р°С‚СЊ РґРѕСЃС‚СѓРїРЅР° 1 СЂР°Р· РІ РјРёРЅСѓС‚Сѓ. РџРѕРґРѕР¶РґРёС‚Рµ {wait_sec} СЃРµРє.", 429)
        body = request.get_json(force=True)
        logger.info("Printer compare encodings one-page: printer=%s", body.get("printer"))
        encodings = body.get("encodings") or ["866", "1252", "1251", "utf-8", "cp1251", "koi8-r", "iso-8859-5"]
        printer_service.compare_encodings_one_page(
            printer_name=body["printer"],
            text=body.get("text", ""),
            encodings=[str(x) for x in encodings],
            left_margin_mm=int(body.get("left_margin_mm", 3)),
            top_margin_mm=int(body.get("top_margin_mm", 1)),
            line_spacing_mm=int(body.get("line_spacing_mm", 1)),
            font_size=int(body.get("font_size", 30)),
        )
        return _ok(message="РЎСЂР°РІРЅРµРЅРёРµ РєРѕРґРёСЂРѕРІРѕРє РѕС‚РїСЂР°РІР»РµРЅРѕ РЅР° РѕРґРЅСѓ СЃС‚СЂР°РЅРёС†Сѓ.")
    except Exception as exc:
        return _err(str(exc))


@app.get("/api/seawar/info")
def seawar_info():
    try:
        return _ok(
            printers=sea_war_service.list_printers(),
            defaults={
                "label_width_mm": 60,
                "label_height_mm": 30,
                "grid_size": 10,
                "is_check_label": False,
                "ship_display_mode": "outline",
            },
        )
    except Exception as exc:
        return _err(str(exc), 500)


@app.post("/api/seawar/generate")
def seawar_generate():
    try:
        body = request.get_json(force=True) if request.data else {}
        options = _read_seawar_options(body)
        sea_war_service.generate_ships(options)
        return _ok(message="РљРѕСЂР°Р±Р»Рё СЃРіРµРЅРµСЂРёСЂРѕРІР°РЅС‹.")
    except Exception as exc:
        return _err(str(exc))


@app.get("/api/seawar/preview")
def seawar_preview():
    try:
        options = _read_seawar_options(request.args)
        show_ships = request.args.get("show_ships", "0") in {"1", "true", "True"}
        out = sea_war_service.preview(options, show_ships=show_ships)
        buff = io.BytesIO()
        out.save(buff, format="PNG")
        buff.seek(0)
        return send_file(buff, mimetype="image/png")
    except Exception as exc:
        return _err(str(exc), 400)


@app.post("/api/seawar/print")
def seawar_print():
    try:
        allowed, wait_sec = _acquire_remote_print_slot()
        if not allowed:
            return _err(f"Р”Р»СЏ СѓРґР°Р»С‘РЅРЅРѕРіРѕ РґРѕСЃС‚СѓРїР° РїРµС‡Р°С‚СЊ РґРѕСЃС‚СѓРїРЅР° 1 СЂР°Р· РІ РјРёРЅСѓС‚Сѓ. РџРѕРґРѕР¶РґРёС‚Рµ {wait_sec} СЃРµРє.", 429)
        body = request.get_json(force=True)
        options = _read_seawar_options(body)
        sea_war_service.print_battlefield(
            printer_name=str(body.get("printer", "")).strip(),
            options=options,
            regenerate_before_print=bool(body.get("regenerate_before_print", True)),
        )
        return _ok(message="SeaWar РѕС‚РїСЂР°РІР»РµРЅ РЅР° РїРµС‡Р°С‚СЊ (2 Р»РёСЃС‚Р°).")
    except Exception as exc:
        return _err(str(exc))


@app.get("/api/autosleep/info")
def autosleep_info():
    try:
        denied = _require_local_access("РђРІС‚РѕРІС‹РєР»СЋС‡РµРЅРёРµ")
        if denied:
            return denied
        return _ok(
            now=autosleep_service.now_str(),
            default=autosleep_service.default_shutdown_time(),
            status=autosleep_service.status(),
        )
    except Exception as exc:
        return _err(str(exc), 500)


@app.post("/api/autosleep/set-timer")
def autosleep_set_timer():
    try:
        denied = _require_local_access("РђРІС‚РѕРІС‹РєР»СЋС‡РµРЅРёРµ")
        if denied:
            return denied
        body = request.get_json(force=True)
        msg = autosleep_service.set_timer(
            hours=int(body.get("hours", 0)),
            minutes=int(body.get("minutes", 0)),
        )
        return _ok(message=msg)
    except Exception as exc:
        return _err(str(exc))


@app.post("/api/autosleep/set-time")
def autosleep_set_time():
    try:
        denied = _require_local_access("РђРІС‚РѕРІС‹РєР»СЋС‡РµРЅРёРµ")
        if denied:
            return denied
        body = request.get_json(force=True)
        msg = autosleep_service.set_shutdown_at(
            hour=int(body.get("hour", 0)),
            minute=int(body.get("minute", 0)),
        )
        return _ok(message=msg)
    except Exception as exc:
        return _err(str(exc))


@app.post("/api/autosleep/cancel")
def autosleep_cancel():
    try:
        denied = _require_local_access("РђРІС‚РѕРІС‹РєР»СЋС‡РµРЅРёРµ")
        if denied:
            return denied
        msg = autosleep_service.cancel_shutdown()
        return _ok(message=msg)
    except Exception as exc:
        return _err(str(exc))


@app.get("/api/warranty/info")
def warranty_info():
    try:
        info = warranty_service.ui_info()
        kind = str(request.args.get("kind", info["default_kind"]))
        groups = warranty_service.groups(kind=kind)
        return _ok(info=info, groups=groups)
    except Exception as exc:
        return _err(str(exc), 500)


@app.get("/api/warranty/catalog")
def warranty_catalog():
    try:
        kind = str(request.args.get("kind", "all"))
        group = str(request.args.get("group", "")).strip()
        search = str(request.args.get("search", "")).strip()
        page = max(1, int(request.args.get("page", "1")))
        per_page = max(1, min(200, int(request.args.get("per_page", "10"))))
        rows, total = warranty_service.list_catalog(
            search=search,
            group_name=group,
            kind=kind,
            page=page,
            per_page=per_page,
        )
        pages = max(1, (total + per_page - 1) // per_page)
        if page > pages and total > 0:
            page = pages
            rows, total = warranty_service.list_catalog(
                search=search,
                group_name=group,
                kind=kind,
                page=page,
                per_page=per_page,
            )
        return _ok(
            groups=warranty_service.groups(kind=kind),
            items=warranty_service.items_in_group(group, kind=kind) if group else [],
            catalog=rows,
            total=total,
            page=page,
            per_page=per_page,
            pages=pages,
        )
    except Exception as exc:
        return _err(str(exc), 500)


@app.post("/api/warranty/catalog/save")
def warranty_catalog_save():
    denied = _require_local_access("Изменение каталога гарантии")
    if denied:
        return denied
    try:
        body = request.get_json(force=True)
        row = warranty_service.add_or_update_item(
            kind=str(body.get("kind", "equipment")),
            group_name=str(body.get("group_name", "")),
            item_name=str(body.get("item_name", "")),
            warranty_months=int(body.get("warranty_months", 12)),
            notes=str(body.get("notes", "")),
        )
        return _ok(message="РџРѕР·РёС†РёСЏ СЃРѕС…СЂР°РЅРµРЅР°.", row=row)
    except Exception as exc:
        return _err(str(exc))


@app.post("/api/warranty/catalog/delete")
def warranty_catalog_delete():
    denied = _require_local_access("Удаление из каталога гарантии")
    if denied:
        return denied
    try:
        body = request.get_json(force=True)
        warranty_service.delete_item(int(body.get("id")))
        return _ok(message="РџРѕР·РёС†РёСЏ СѓРґР°Р»РµРЅР°.")
    except Exception as exc:
        return _err(str(exc))


@app.post("/api/warranty/check")
def warranty_check():
    try:
        body = request.get_json(force=True)
        raw_transit = body.get("include_transit", False)
        include_transit = raw_transit if isinstance(raw_transit, bool) else str(raw_transit).strip().lower() in {"1", "true", "yes", "on"}
        result = warranty_service.check_warranty(
            purchase_month=int(body.get("purchase_month")),
            purchase_year=int(body.get("purchase_year")),
            warranty_months=int(body.get("warranty_months")),
            include_transit=include_transit,
            transit_months=int(body.get("transit_months", 1)),
        )
        return _ok(result=result.__dict__)
    except Exception as exc:
        return _err(str(exc))


@app.get("/api/kkt/info")
def kkt_info():
    try:
        return _ok(files=kkt_service.list_files(), dirs={"root": str(KKT_DIR)})
    except Exception as exc:
        return _err(str(exc), 500)


@app.get("/api/kkt/files")
def kkt_files():
    try:
        return _ok(files=kkt_service.list_files())
    except Exception as exc:
        return _err(str(exc), 500)


@app.post("/api/kkt/upload")
def kkt_upload():
    file = request.files.get("file")
    if file is None:
        return _err("Р¤Р°Р№Р» РЅРµ РїРµСЂРµРґР°РЅ.")
    try:
        file_id = kkt_service.save_upload(file)
        return _ok(file_id=file_id, files=kkt_service.list_files())
    except Exception as exc:
        return _err(str(exc))


@app.post("/api/kkt/parse")
def kkt_parse():
    try:
        body = request.get_json(force=True)
        file_id = str(body.get("file_id", "")).strip()
        if not file_id:
            return _err("Р’С‹Р±РµСЂРёС‚Рµ CSV С„Р°Р№Р».")
        parsed = kkt_service.parse_for_web(
            file_id=file_id,
            search=str(body.get("search", "")),
            show_diff=bool(body.get("show_diff", False)),
        )
        return _ok(parsed=parsed)
    except Exception as exc:
        return _err(str(exc))


@app.post("/api/kkt/clear-files")
def kkt_clear_files():
    denied = _require_local_access("Очистка CSV")
    if denied:
        return denied
    try:
        removed = kkt_service.clear_csv_folders()
        return _ok(message=f"РЈРґР°Р»РµРЅРѕ CSV С„Р°Р№Р»РѕРІ: {removed}.", removed=removed, files=kkt_service.list_files())
    except Exception as exc:
        return _err(str(exc))


@app.post("/api/system/com/disconnect-all")
def system_com_disconnect_all():
    denied = _require_local_access("Отключить все COM")
    if denied:
        return denied
    errors: list[str] = []
    try:
        d_status = display_service.disconnect()
    except Exception as exc:
        d_status = {}
        errors.append(f"Display: {exc}")
    try:
        s_status = scanner_service.disconnect()
    except Exception as exc:
        s_status = {}
        errors.append(f"Scanner: {exc}")
    if errors:
        return _ok(message="Отключение выполнено с ошибками.", display=d_status, scanner=s_status, errors=errors)
    return _ok(message="Все COM-подключения отключены.", display=d_status, scanner=s_status)


@app.get("/api/system/info")
def system_info():
    local = _is_local_client()
    external_access = _is_external_access_enabled()
    return _ok(
        host=SERVER_HOST,
        port=SERVER_PORT,
        local_ip=_detect_local_ip(),
        external_access=external_access,
        discovery_udp_port=DISCOVERY_UDP_PORT if external_access else 0,
        discovery_enabled=external_access,
        autosleep=autosleep_service.status() if local else None,
        access={
            "is_local_client": local,
            "is_guest": not local,
            "restricted_remote": not local,
            "can_system_control": local,
            "can_autosleep": local,
            "print_cooldown_seconds": _remote_print_cooldown_seconds(),
            "print_cooldown_limit_seconds": PRINT_REMOTE_COOLDOWN_SECONDS,
        },
    )


@app.post("/api/system/external-access")
def system_external_access():
    denied = _require_local_access("Переключить LAN-доступ")
    if denied:
        return denied
    try:
        body = request.get_json(force=True)
        raw_enabled = body.get("enabled", False)
        enabled = raw_enabled if isinstance(raw_enabled, bool) else str(raw_enabled).strip().lower() in {"1", "true", "yes", "on"}
        _save_settings({"external_access": enabled})

        shutdown_fn = request.environ.get("werkzeug.server.shutdown")
        parent_pid_raw = os.getenv("SLIV_PARENT_PID", "").strip()
        parent_pid = int(parent_pid_raw) if parent_pid_raw.isdigit() else None
        run_mode = str(os.getenv("SLIV_RUN_MODE", "")).strip().lower()

        def _restart_now() -> None:
            time.sleep(0.5)
            try:
                if getattr(sys, "frozen", False):
                    args = [sys.executable, "--no-browser"]
                    spawn_cwd = Path(sys.executable).resolve().parent
                else:
                    main_py = BASE_DIR.parent / "main.py"
                    args = [sys.executable, str(main_py), "--no-browser"]
                    spawn_cwd = BASE_DIR.parent
                if run_mode == "no_tray":
                    args.append("--no-tray")
                subprocess.Popen(
                    args,
                    cwd=str(spawn_cwd),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            except Exception:
                logger.exception("Failed to spawn restarted app process")
            if parent_pid and parent_pid != os.getpid():
                try:
                    os.kill(parent_pid, 15)
                except Exception:
                    logger.exception("Failed to stop parent tray pid=%s during LAN toggle", parent_pid)
            if shutdown_fn is not None:
                shutdown_fn()
                return
            os._exit(0)

        threading.Thread(target=_restart_now, daemon=True).start()
        mode_label = "включен" if enabled else "выключен"
        return _ok(
            message=f"LAN-доступ {mode_label}. Выполняется перезапуск сервера...",
            external_access=enabled,
            restarting=True,
        )
    except Exception as exc:
        return _err(str(exc))


@app.get("/favicon.ico")
def favicon():
    if FAVICON_FILE.exists():
        return send_from_directory(FAVICON_FILE.parent, FAVICON_FILE.name)
    return _err("Favicon not found.", 404)


@app.post("/api/system/shutdown")
def system_shutdown():
    denied = _require_local_access("РћСЃС‚Р°РЅРѕРІРёС‚СЊ РІСЃС‘ Рё РІС‹Р№С‚Рё")
    if denied:
        return denied
    logger.warning("Shutdown requested from UI by %s", request.remote_addr)
    try:
        display_service.disconnect()
    except Exception:
        logger.exception("Display disconnect during shutdown failed")
    try:
        scanner_service.disconnect()
    except Exception:
        logger.exception("Scanner disconnect during shutdown failed")
    try:
        discovery_service.stop()
    except Exception:
        logger.exception("Discovery stop during shutdown failed")

    shutdown_fn = request.environ.get("werkzeug.server.shutdown")
    parent_pid_raw = os.getenv("SLIV_PARENT_PID", "").strip()
    parent_pid = int(parent_pid_raw) if parent_pid_raw.isdigit() else None

    def _do_shutdown():
        time.sleep(0.35)
        logger.warning("Server shutdown started")
        if parent_pid and parent_pid != os.getpid():
            try:
                os.kill(parent_pid, 15)
            except Exception:
                logger.exception("Parent (tray) shutdown failed for pid=%s", parent_pid)
        if shutdown_fn is not None:
            shutdown_fn()
            return
        os._exit(0)

    threading.Thread(target=_do_shutdown, daemon=True).start()
    return _ok(message="Server is shutting down.")


def _open_browser_later(url: str) -> None:
    def _runner() -> None:
        webbrowser.open(url)

    timer = threading.Timer(1.1, _runner)
    timer.daemon = True
    timer.start()


def run(*, host: str | None = None, port: int | None = None, no_browser: bool | None = None) -> None:
    global SERVER_HOST, SERVER_PORT
    if host is None or port is None or no_browser is None:
        parser = argparse.ArgumentParser()
        parser.add_argument("--host", default="127.0.0.1")
        parser.add_argument("--port", type=int, default=8787)
        parser.add_argument("--no-browser", action="store_true")
        args = parser.parse_args()
        host = str(args.host)
        port = int(args.port)
        no_browser = bool(args.no_browser)
    else:
        host = str(host)
        port = int(port)
        no_browser = bool(no_browser)
    SERVER_HOST = host
    SERVER_PORT = port

    # Silence Flask/Werkzeug console spam (startup banner + per-request access logs).
    try:
        import flask.cli

        flask.cli.show_server_banner = lambda *_, **__: None
    except Exception:
        pass
    werkzeug_logger = logging.getLogger("werkzeug")
    werkzeug_logger.setLevel(logging.ERROR)
    werkzeug_logger.propagate = False

    atexit.register(display_service.disconnect)
    atexit.register(scanner_service.disconnect)
    atexit.register(discovery_service.stop)
    atexit.register(_remove_log_file_on_exit)
    if _is_external_access_enabled():
        discovery_service.start()
    else:
        discovery_service.stop()
    url = f"http://{host}:{port}"
    logger.info("Starting Unified GUI on %s (pid=%s)", url, os.getpid())
    if not no_browser:
        _open_browser_later(url)
    app.run(host=host, port=port, threaded=True, debug=False)

