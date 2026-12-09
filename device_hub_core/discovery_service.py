from __future__ import annotations

import json
import socket
import threading
from typing import Callable


DiscoveryInfoProvider = Callable[[], dict]


class LanDiscoveryService:
    def __init__(self, info_provider: DiscoveryInfoProvider, *, listen_port: int = 37021) -> None:
        self._info_provider = info_provider
        self._listen_port = int(listen_port)
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._sock: socket.socket | None = None

    @property
    def listen_port(self) -> int:
        return self._listen_port

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._serve_loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        sock = self._sock
        self._sock = None
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass

    def _serve_loop(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("0.0.0.0", self._listen_port))
            sock.settimeout(1.0)
            self._sock = sock
            while not self._stop_event.is_set():
                try:
                    data, addr = sock.recvfrom(4096)
                except socket.timeout:
                    continue
                except OSError:
                    break
                payload = self._parse_packet(data)
                if payload is None:
                    continue
                msg_type = str(payload.get("type", "")).strip().lower()
                if msg_type != "jeronimo701_multitool_discover":
                    continue
                response = {
                    "type": "jeronimo701_multitool_announce",
                    "protocol_version": 1,
                }
                response.update(self._safe_info())
                raw = json.dumps(response, ensure_ascii=False).encode("utf-8")
                try:
                    sock.sendto(raw, addr)
                except OSError:
                    continue
        finally:
            try:
                sock.close()
            except Exception:
                pass

    def _safe_info(self) -> dict:
        try:
            info = self._info_provider() or {}
            if isinstance(info, dict):
                return info
        except Exception:
            pass
        return {}

    @staticmethod
    def _parse_packet(raw: bytes) -> dict | None:
        try:
            text = raw.decode("utf-8", errors="ignore").strip()
            data = json.loads(text)
            if isinstance(data, dict):
                return data
        except Exception:
            return None
        return None

