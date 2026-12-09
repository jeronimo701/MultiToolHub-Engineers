from __future__ import annotations

import threading
import time
from typing import Any

import serial
import serial.tools.list_ports


class DisplayService:
    def __init__(self) -> None:
        self._conn: serial.Serial | None = None
        self._encoding = "cp866"
        self._lock = threading.Lock()
        self._scroll_thread: threading.Thread | None = None
        self._scrolling = False

    def list_ports(self) -> list[str]:
        return [p.device for p in serial.tools.list_ports.comports()]

    def status(self) -> dict[str, Any]:
        with self._lock:
            connected = self._conn is not None and self._conn.is_open
            return {
                "connected": connected,
                "port": self._conn.port if connected else None,
                "encoding": self._encoding,
                "scrolling": self._scrolling,
            }

    def connect(self, *, port: str, baudrate: int, databits: int, parity: str, stopbits: str, encoding: str) -> dict[str, Any]:
        with self._lock:
            self._disconnect_unlocked()
            stopbits_value: float | int = 1.5 if stopbits == "1.5" else int(float(stopbits))
            self._conn = serial.Serial(
                port=port,
                baudrate=int(baudrate),
                bytesize=int(databits),
                parity=parity,
                stopbits=stopbits_value,
                timeout=1,
            )
            self._encoding = encoding or "cp866"
        return self.status()

    def disconnect(self) -> dict[str, Any]:
        with self._lock:
            self._disconnect_unlocked()
        return self.status()

    def send_text(self, line1: str, line2: str, encoding: str | None = None) -> dict[str, Any]:
        encoding_to_use = encoding or self._encoding
        with self._lock:
            if not self._conn or not self._conn.is_open:
                raise RuntimeError("Display is not connected.")
            payload = (line1.ljust(20)[:20] + line2.ljust(20)[:20]).encode(encoding_to_use)
            self._conn.write(payload)
            self._conn.flush()
            self._encoding = encoding_to_use
        return self.status()

    def clear(self) -> dict[str, Any]:
        with self._lock:
            if not self._conn or not self._conn.is_open:
                raise RuntimeError("Display is not connected.")
            self._scrolling = False
            self._conn.write(b"\x0c")
            self._conn.flush()
        return self.status()

    def start_scroll(self, kind: str) -> dict[str, Any]:
        lines = self._make_scroll_lines(kind)
        with self._lock:
            if not self._conn or not self._conn.is_open:
                raise RuntimeError("Display is not connected.")
            self._scrolling = True
            if self._scroll_thread is None or not self._scroll_thread.is_alive():
                self._scroll_thread = threading.Thread(target=self._scroll_worker, args=(lines,), daemon=True)
                self._scroll_thread.start()
        return self.status()

    def stop_scroll(self) -> dict[str, Any]:
        with self._lock:
            self._scrolling = False
        return self.status()

    def _disconnect_unlocked(self) -> None:
        self._scrolling = False
        if self._conn and self._conn.is_open:
            self._conn.close()
        self._conn = None

    def _scroll_worker(self, lines: list[str]) -> None:
        while True:
            with self._lock:
                if not self._scrolling or not self._conn or not self._conn.is_open:
                    return
            for i in range(len(lines)):
                with self._lock:
                    if not self._scrolling or not self._conn or not self._conn.is_open:
                        return
                    payload = (lines[i].ljust(20)[:20] + lines[(i + 1) % len(lines)].ljust(20)[:20]).encode(self._encoding)
                    self._conn.write(payload)
                    self._conn.flush()
                time.sleep(1.5)

    def _make_scroll_lines(self, kind: str) -> list[str]:
        if kind == "kazakh":
            self._encoding = "kz1048"
            source = (
                "АаӘәБбВвГгҒғДдЕеЁёЖжЗзИиЙйКкҚқЛлМмНнҢңОоӨөПпРрСсТтУуҰұҮүФфХхҺһ"
                "ЦцЧчШшЩщЪъЫыІіЬьЭэЮюЯя 1234567890 !№;%:?*()@#$%^&_+<>,./[]"
            )
        else:
            self._encoding = "cp866"
            source = (
                "АаБбВвГгДдЕеЁёЖжЗзИиЙйКкЛлМмНнОоПпРрСсТтУуФфХхЦцЧчШшЩщЪъЫыЬьЭэЮюЯя "
                "1234567890 !№;%:?*()@#$%^&_+<>,./[]"
            )
        return [source[i : i + 20] for i in range(0, len(source), 20)]
