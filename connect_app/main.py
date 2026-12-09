from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import time
import webbrowser
from dataclasses import dataclass
from functools import partial

from PySide6 import QtCore, QtGui, QtWidgets


DISCOVERY_PORT = 37021
DISCOVERY_REQUEST = {
    "type": "jeronimo701_multitool_discover",
    "protocol_version": 1,
    "from": "connect_app",
}
DISCOVERY_TIMEOUT_SECONDS = 1.1


def _collect_local_ips() -> set[str]:
    out: set[str] = {"127.0.0.1", "::1", "localhost"}
    try:
        host = socket.gethostname()
        out.add(str(host))
        for ip in socket.gethostbyname_ex(host)[2]:
            if ip:
                out.add(str(ip).strip())
    except Exception:
        pass
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.connect(("8.8.8.8", 80))
        ip = sock.getsockname()[0]
        if ip:
            out.add(str(ip).strip())
    except Exception:
        pass
    finally:
        try:
            sock.close()
        except Exception:
            pass
    return out


def _is_local_ip(ip: str, local_ips: set[str]) -> bool:
    raw = str(ip or "").strip().lower()
    if not raw:
        return False
    if raw in {"127.0.0.1", "::1", "localhost"}:
        return True
    return raw in {x.lower() for x in local_ips}


def _resolve_icon_path() -> Path | None:
    base = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
    candidates = [
        Path(getattr(sys, "_MEIPASS", base)) / "my_icon.ico",
        base / "my_icon.ico",
        base.parent / "device_hub_core" / "data" / "my_icon.ico",
        base / "device_hub_core" / "data" / "my_icon.ico",
        base / "MultiToolHub" / "device_hub_core" / "data" / "my_icon.ico",
        base / "MultiToolHub" / "device_hub_core" / "device_hub_core" / "data" / "my_icon.ico",
        base.parent / "MultiToolHub" / "device_hub_core" / "data" / "my_icon.ico",
        base.parent / "MultiToolHub" / "device_hub_core" / "device_hub_core" / "data" / "my_icon.ico",
    ]
    for path in candidates:
        if path.exists():
            return path
    return None


@dataclass
class HubInfo:
    name: str
    computer_name: str
    user_name: str
    ip: str
    port: int
    host: str
    external_access: bool
    discovered_at: float

    @property
    def url(self) -> str:
        return f"http://{self.ip}:{self.port}"


def discover_hubs(timeout_sec: float = DISCOVERY_TIMEOUT_SECONDS) -> list[HubInfo]:
    request_raw = json.dumps(DISCOVERY_REQUEST, ensure_ascii=False).encode("utf-8")
    found: dict[str, HubInfo] = {}
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.settimeout(0.25)
        sock.bind(("0.0.0.0", 0))
        sock.sendto(request_raw, ("255.255.255.255", DISCOVERY_PORT))
        end = time.time() + float(timeout_sec)
        while time.time() < end:
            try:
                raw, addr = sock.recvfrom(8192)
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                packet = json.loads(raw.decode("utf-8", errors="ignore"))
            except Exception:
                continue
            if not isinstance(packet, dict):
                continue
            if str(packet.get("type", "")).strip().lower() != "jeronimo701_multitool_announce":
                continue
            ip = str(packet.get("ip") or addr[0] or "").strip()
            if not ip:
                continue
            port = int(packet.get("port", 0) or 0)
            if port <= 0:
                continue
            key = f"{ip}:{port}"
            found[key] = HubInfo(
                name=str(packet.get("name") or "Jeronimo701's MultiTool Hub"),
                computer_name=str(packet.get("computer_name") or "").strip(),
                user_name=str(packet.get("user_name") or "").strip(),
                ip=ip,
                port=port,
                host=str(packet.get("host") or ""),
                external_access=bool(packet.get("external_access", False)),
                discovered_at=time.time(),
            )
    finally:
        try:
            sock.close()
        except Exception:
            pass
    return sorted(found.values(), key=lambda x: (x.name.lower(), x.ip, x.port))


def open_kiosk(url: str) -> bool:
    creationflags = 0
    if os.name == "nt":
        creationflags = int(getattr(subprocess, "CREATE_NO_WINDOW", 0)) | int(getattr(subprocess, "DETACHED_PROCESS", 0))

    candidates: list[str] = [
        "msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        "chrome.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ]
    local = os.environ.get("LOCALAPPDATA", "").strip()
    if local:
        candidates.append(str(Path(local) / "Microsoft" / "Edge" / "Application" / "msedge.exe"))
        candidates.append(str(Path(local) / "Google" / "Chrome" / "Application" / "chrome.exe"))

    resolved: list[str] = []
    for item in candidates:
        if os.path.isabs(item) and Path(item).exists():
            resolved.append(item)
            continue
        found = shutil.which(item)
        if found:
            resolved.append(found)

    for exe in resolved:
        try:
            name = Path(exe).name.lower()
            if "edge" in name:
                cmd = [exe, "--kiosk", url, "--edge-kiosk-type=fullscreen"]
            else:
                cmd = [exe, "--kiosk", url]
            subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creationflags,
            )
            return True
        except Exception:
            continue
    return False


def open_url(url: str) -> None:
    if os.name == "nt":
        try:
            # ShellExecute resolves an HTTP URL through the user's default browser.
            # explorer.exe can open Documents instead on some Windows setups.
            os.startfile(url)  # type: ignore[attr-defined]
            return
        except Exception:
            pass
    webbrowser.open(url)


class DiscoverWorker(QtCore.QThread):
    done = QtCore.Signal(list, str)

    def run(self) -> None:
        try:
            items = discover_hubs()
            self.done.emit(items, "")
        except Exception as exc:
            self.done.emit([], str(exc))


class ConnectWindow(QtWidgets.QDialog):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Jeronimo701 Connect")
        icon_path = _resolve_icon_path()
        if icon_path is not None:
            self.setWindowIcon(QtGui.QIcon(str(icon_path)))
        self.setMinimumSize(420, 560)
        self.resize(460, 620)
        self._worker: DiscoverWorker | None = None
        self._local_ips = _collect_local_ips()

        self.setStyleSheet(
            """
            QDialog { background:#0b1324; color:#e2e8f0; }
            QLabel#title { font-size:22px; font-weight:700; color:#dbeafe; }
            QLabel#sub { color:#93a3b8; }
            QPushButton {
              background:#1b2e4e; border:1px solid #31507c; border-radius:12px;
              color:#e2e8f0; padding:10px 14px; font-size:14px;
            }
            QPushButton:hover { background:#23406a; }
            QPushButton:disabled { color:#71839e; border-color:#2a3a54; background:#152338; }
            QCheckBox { color:#bfdbfe; }
            QCheckBox::indicator { width:18px; height:18px; }
            QScrollArea { border:none; background:transparent; }
            QWidget#card {
              background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #101f3a, stop:1 #0f1a31);
              border:1px solid #2e4b75; border-radius:14px;
            }
            QLabel#card_name { font-size:16px; font-weight:700; color:#e0f2fe; }
            QLabel#card_meta { color:#9db4d4; }
            QLabel#status { color:#93a3b8; }
            """
        )

        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 14)
        root.setSpacing(10)

        title = QtWidgets.QLabel("Jeronimo701 Connect")
        title.setObjectName("title")
        sub = QtWidgets.QLabel("Найди Hub в сети и подключись одним нажатием.")
        sub.setObjectName("sub")
        root.addWidget(title)
        root.addWidget(sub)

        self.scan_btn = QtWidgets.QPushButton("Поиск")
        self.scan_btn.clicked.connect(self.scan_once)
        root.addWidget(self.scan_btn)

        self.kiosk_box = QtWidgets.QCheckBox("Открывать в kiosk mode")
        root.addWidget(self.kiosk_box)

        self.scroll = QtWidgets.QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.cards_host = QtWidgets.QWidget()
        self.cards_layout = QtWidgets.QVBoxLayout(self.cards_host)
        self.cards_layout.setContentsMargins(2, 4, 2, 4)
        self.cards_layout.setSpacing(10)
        self.cards_layout.addStretch(1)
        self.scroll.setWidget(self.cards_host)
        root.addWidget(self.scroll, 1)

        self.status = QtWidgets.QLabel("Нажми «Поиск».")
        self.status.setObjectName("status")
        root.addWidget(self.status)

    def _clear_cards(self) -> None:
        while self.cards_layout.count() > 1:
            item = self.cards_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

    def _add_card(self, hub: HubInfo) -> None:
        card = QtWidgets.QFrame()
        card.setObjectName("card")
        lay = QtWidgets.QVBoxLayout(card)
        lay.setContentsMargins(12, 10, 12, 12)
        lay.setSpacing(7)

        name = QtWidgets.QLabel(hub.name)
        name.setObjectName("card_name")
        comp = hub.computer_name or "-"
        user = hub.user_name or "-"
        meta1 = QtWidgets.QLabel(f"IP: {hub.ip}    Порт: {hub.port}")
        meta1.setObjectName("card_meta")
        meta1.setWordWrap(True)
        meta2 = QtWidgets.QLabel(f"ПК: {comp}    Пользователь: {user}")
        meta2.setObjectName("card_meta")
        meta2.setWordWrap(True)
        location = "Локалхост (мой комп)" if _is_local_ip(hub.ip, self._local_ips) else "Удаленный"
        mode = QtWidgets.QLabel(f"{location}  |  LAN: {'ВКЛ' if hub.external_access else 'ВЫКЛ'}")
        mode.setObjectName("card_meta")
        mode.setWordWrap(True)

        btn = QtWidgets.QPushButton("Подключиться")
        btn.clicked.connect(partial(self.connect_to_hub, hub))

        lay.addWidget(name)
        lay.addWidget(meta1)
        lay.addWidget(meta2)
        lay.addWidget(mode)
        lay.addWidget(btn)

        self.cards_layout.insertWidget(self.cards_layout.count() - 1, card)

    def scan_once(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            return
        self.scan_btn.setEnabled(False)
        self.status.setText("Идёт поиск Hub...")
        self._clear_cards()
        self._worker = DiscoverWorker(self)
        self._worker.done.connect(self._on_scan_done)
        self._worker.start()

    def _on_scan_done(self, hubs: list[HubInfo], error: str) -> None:
        self.scan_btn.setEnabled(True)
        if error:
            self.status.setText(f"Ошибка поиска: {error}")
            return
        if not hubs:
            self.status.setText("Ничего не найдено. Проверь, что на Hub включен LAN.")
            return
        for hub in hubs:
            self._add_card(hub)
        local_count = sum(1 for x in hubs if _is_local_ip(x.ip, self._local_ips))
        remote_count = len(hubs) - local_count
        self.status.setText(f"Найдено: {len(hubs)} (локалхост: {local_count}, удаленных: {remote_count})")

    def connect_to_hub(self, hub: HubInfo) -> None:
        url = hub.url
        if self.kiosk_box.isChecked():
            if open_kiosk(url):
                self.status.setText(f"Открыто в kiosk: {hub.url}")
                return
            open_url(url)
            self.status.setText(f"Kiosk не найден, открыл в браузере: {hub.url}")
            return
        open_url(url)
        self.status.setText(f"Открыто: {hub.url}")


def main() -> int:
    app = QtWidgets.QApplication(sys.argv)
    app.setApplicationName("Jeronimo701 Connect")
    icon_path = _resolve_icon_path()
    if icon_path is not None:
        app.setWindowIcon(QtGui.QIcon(str(icon_path)))
    w = ConnectWindow()
    w.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
