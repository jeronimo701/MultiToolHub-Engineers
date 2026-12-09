from __future__ import annotations

from collections import deque
from pathlib import Path
import threading
import time
from typing import Any

import serial
import serial.tools.list_ports


class ScannerService:
    def __init__(self, images_dir: Path) -> None:
        self.images_dir = images_dir
        self.images_dir.mkdir(parents=True, exist_ok=True)
        self._conn: serial.Serial | None = None
        self._lock = threading.Lock()
        self._read_thread: threading.Thread | None = None
        self._running = False
        self._lines: deque[str] = deque(maxlen=1500)
        self._auto_clear_enabled = True
        self._auto_clear_seconds = 10.0
        self._last_input_at: float | None = None
        self._stream_generation = 0

    def list_ports(self) -> list[str]:
        return [p.device for p in serial.tools.list_ports.comports()]

    def status(self) -> dict[str, Any]:
        with self._lock:
            connected = self._conn is not None and self._conn.is_open
            return {
                "connected": connected,
                "port": self._conn.port if connected else None,
                "running": self._running,
            }

    def list_images(self) -> list[str]:
        out: list[str] = []
        for p in sorted(self.images_dir.glob("*")):
            if p.suffix.lower() in {".png", ".jpg", ".jpeg", ".gif", ".bmp"}:
                out.append(p.name)
        return out

    def image_path(self, name: str) -> Path:
        path = (self.images_dir / name).resolve()
        if self.images_dir.resolve() not in path.parents:
            raise ValueError("Invalid filename.")
        if not path.exists():
            raise FileNotFoundError(name)
        return path

    def get_lines(self, limit: int = 300) -> list[str]:
        with self._lock:
            return list(self._lines)[-max(1, min(5000, limit)) :]

    def stream_snapshot(self, limit: int = 300) -> dict[str, Any]:
        with self._lock:
            return {
                "lines": list(self._lines)[-max(1, min(5000, limit)) :],
                "generation": self._stream_generation,
            }

    def clear_lines(self) -> None:
        with self._lock:
            self._lines.clear()
            self._last_input_at = None
            self._stream_generation += 1

    def auto_clear_config(self) -> dict[str, int | bool]:
        with self._lock:
            return {
                "enabled": self._auto_clear_enabled,
                "seconds": int(self._auto_clear_seconds),
            }

    def configure_auto_clear(self, *, enabled: bool, seconds: int | float) -> dict[str, int | bool]:
        with self._lock:
            self._auto_clear_enabled = bool(enabled)
            self._auto_clear_seconds = max(1.0, min(float(seconds), 3600.0))
            return {
                "enabled": self._auto_clear_enabled,
                "seconds": int(self._auto_clear_seconds),
            }

    def _append_input_unlocked(self, text: str) -> None:
        now = time.monotonic()
        if (
            self._auto_clear_enabled
            and self._last_input_at is not None
            and now - self._last_input_at >= self._auto_clear_seconds
        ):
            self._lines.clear()
            self._stream_generation += 1
        self._lines.append(text)
        self._last_input_at = now

    def append_keyboard_event(self, event_type: str, key: str, code: str = "") -> None:
        token = self._normalize_key_token(key, code)
        prefix = "Key Press" if event_type == "down" else "Key Release"
        with self._lock:
            self._append_input_unlocked(f"{prefix}: {token}\n")

    def connect(self, *, port: str, baudrate: int, databits: int, parity: str, stopbits: str) -> dict[str, Any]:
        with self._lock:
            self._disconnect_unlocked()
            stopbits_value: float | int = 1.5 if stopbits == "1.5" else int(float(stopbits))
            self._conn = serial.Serial(
                port=port,
                baudrate=int(baudrate),
                bytesize=int(databits),
                parity=parity,
                stopbits=stopbits_value,
                timeout=0.2,
            )
            self._running = True
            self._lines.append(f"Connected: {port} @ {baudrate}\n")
            self._read_thread = threading.Thread(target=self._reader_worker, daemon=True)
            self._read_thread.start()
        return self.status()

    def disconnect(self) -> dict[str, Any]:
        with self._lock:
            self._disconnect_unlocked()
        return self.status()

    def _disconnect_unlocked(self) -> None:
        self._running = False
        if self._conn and self._conn.is_open:
            self._conn.close()
        self._conn = None

    def _reader_worker(self) -> None:
        while True:
            with self._lock:
                if not self._running or not self._conn or not self._conn.is_open:
                    return
                conn = self._conn
            try:
                raw = conn.read_all()
                if raw:
                    decoded = raw.decode(errors="replace")
                    # For COM/VCOM stream we can reliably show real control bytes.
                    out: list[str] = []
                    i = 0
                    while i < len(decoded):
                        ch = decoded[i]
                        if ch == "\r":
                            if i + 1 < len(decoded) and decoded[i + 1] == "\n":
                                out.append("[CR][LF]\n")
                                i += 2
                                continue
                            out.append("[CR]\n")
                            i += 1
                            continue
                        if ch == "\n":
                            out.append("[LF]\n")
                            i += 1
                            continue
                        if ch == "\x1d":
                            out.append("[GS]")
                            i += 1
                            continue
                        if ch == "\x1b":
                            out.append("[ESC]")
                            i += 1
                            continue
                        out.append(ch)
                        i += 1
                    mapped = "".join(out)
                    with self._lock:
                        self._append_input_unlocked(mapped)
            except Exception as exc:
                with self._lock:
                    self._lines.append(f"Read error: {exc}")
                    self._disconnect_unlocked()
                return
            time.sleep(0.05)

    @staticmethod
    def _normalize_key_token(key: str, code: str = "") -> str:
        if not key:
            return "[UNKNOWN]"
        code_upper = str(code or "").upper()
        if code_upper == "NUMPADENTER":
            return "[NUMPAD ENTER]"
        if code_upper.startswith("NUMPAD"):
            suffix = code_upper.removeprefix("NUMPAD")
            if suffix.isdigit() and len(suffix) == 1:
                return f"[NUMPAD {suffix}]"
            aliases = {"ADD": "+", "SUBTRACT": "-", "MULTIPLY": "*", "DIVIDE": "/", "DECIMAL": "."}
            if suffix in aliases:
                return f"[NUMPAD {aliases[suffix]}]"
        if key == " ":
            return "[SPACE]"
        k = key.upper()
        if k.startswith("F") and k[1:].isdigit():
            num = int(k[1:])
            if 1 <= num <= 12:
                return f"[F{num}]"
        if k in {"ESCAPE", "ESC"}:
            return "[ESC]"
        if k in {"CONTROL", "CTRL", "CONTROLLEFT", "CONTROLRIGHT"}:
            return "[CTRL]"
        if k in {"ALT", "ALTLEFT", "ALTRIGHT"}:
            return "[ALT]"
        if k in {"SHIFT", "SHIFTLEFT", "SHIFTRIGHT"}:
            return "[SHIFT]"
        if k in {"TAB"}:
            return "[TAB]"
        if k in {"ENTER", "RETURN"}:
            return "[ENTER]"
        if k in {"BACKSPACE"}:
            return "[BACKSPACE]"
        if k in {"DELETE", "DEL"}:
            return "[DEL]"
        if k in {"INSERT", "INS"}:
            return "[INS]"
        if k in {"HOME"}:
            return "[HOME]"
        if k in {"END"}:
            return "[END]"
        if k in {"PAGEUP", "PGUP"}:
            return "[PGUP]"
        if k in {"PAGEDOWN", "PGDN"}:
            return "[PGDN]"
        if k in {"ARROWLEFT", "LEFT"}:
            return "[LEFT]"
        if k in {"ARROWRIGHT", "RIGHT"}:
            return "[RIGHT]"
        if k in {"ARROWUP", "UP"}:
            return "[UP]"
        if k in {"ARROWDOWN", "DOWN"}:
            return "[DOWN]"
        if k in {"META", "OS", "WINDOWS", "WIN", "COMMAND", "CMD"}:
            return "[META]"
        if k in {"GS", "GROUPSEPARATOR"}:
            return "[GS]"
        if len(key) == 1:
            return key
        return f"[{k}]"
