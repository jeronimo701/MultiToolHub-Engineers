from __future__ import annotations

import argparse
import atexit
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import urllib.error
import webbrowser


if getattr(sys, "frozen", False):
    BASE_DIR = Path(sys.executable).resolve().parent
else:
    BASE_DIR = Path(__file__).resolve().parent


def _resolve_data_dir() -> Path:
    candidates: list[Path] = []
    if getattr(sys, "frozen", False):
        candidates.append(BASE_DIR / "device_hub_core" / "data")
        candidates.append(BASE_DIR / "device_hub_core" / "device_hub_core" / "data")
    else:
        candidates.append(BASE_DIR / "device_hub_core" / "data")
    for path in candidates:
        if path.exists():
            return path
    return candidates[0]


DATA_DIR = _resolve_data_dir()
SETTINGS_FILE = DATA_DIR / "settings.json"
ICON_FILE = DATA_DIR / "my_icon.ico"

DEFAULT_PORT = 8787
DEFAULT_EXTERNAL = False


def _popen_detached(cmd: list[str], *, cwd: Path) -> None:
    creationflags = 0
    if os.name == "nt":
        creationflags = int(getattr(subprocess, "CREATE_NO_WINDOW", 0)) | int(getattr(subprocess, "DETACHED_PROCESS", 0))
    subprocess.Popen(
        cmd,
        cwd=str(cwd),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creationflags,
    )


def _spawn_hidden(cmd: list[str], *, cwd: Path, env: dict | None = None) -> subprocess.Popen:
    creationflags = 0
    startupinfo = None
    if os.name == "nt":
        creationflags = int(getattr(subprocess, "CREATE_NO_WINDOW", 0)) | int(getattr(subprocess, "DETACHED_PROCESS", 0))
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = 0
    return subprocess.Popen(
        cmd,
        cwd=str(cwd),
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creationflags,
        startupinfo=startupinfo,
    )


def _which_first(candidates: list[str]) -> str | None:
    for c in candidates:
        if os.path.isabs(c) and Path(c).exists():
            return c
        resolved = shutil.which(c)
        if resolved:
            return resolved
    return None


def _edge_candidates() -> list[str]:
    out = [
        "msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    ]
    local = os.environ.get("LOCALAPPDATA", "").strip()
    if local:
        out.append(str(Path(local) / "Microsoft" / "Edge" / "Application" / "msedge.exe"))
    return out


def _chrome_candidates() -> list[str]:
    out = [
        "chrome.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ]
    local = os.environ.get("LOCALAPPDATA", "").strip()
    if local:
        out.append(str(Path(local) / "Google" / "Chrome" / "Application" / "chrome.exe"))
    return out


def _open_url_external(url: str) -> bool:
    if os.name == "nt":
        try:
            # Let Windows route HTTP links to the configured default browser.
            os.startfile(url)  # type: ignore[attr-defined]
            return True
        except Exception:
            pass
    for exe in (_which_first(_edge_candidates()), _which_first(_chrome_candidates())):
        if exe:
            try:
                _popen_detached([exe, url], cwd=BASE_DIR)
                return True
            except Exception:
                continue
    return False


def _is_port_available(host: str, port: int) -> bool:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((host, int(port)))
        return True
    except OSError:
        return False
    finally:
        try:
            sock.close()
        except Exception:
            pass


def _pick_port(host: str, preferred_port: int, *, max_tries: int = 100) -> int:
    start = max(1, int(preferred_port))
    for p in range(start, start + max_tries):
        if _is_port_available(host, p):
            return p
    raise RuntimeError(f"No free TCP port found in range [{start}, {start + max_tries - 1}] for host {host}.")


def _ensure_venv_python() -> None:
    if getattr(sys, "frozen", False):
        return
    candidates = [
        BASE_DIR / ".venv" / "Scripts" / "python.exe",
        BASE_DIR.parent / ".venv" / "Scripts" / "python.exe",
    ]
    venv_python = next((p for p in candidates if p.exists()), None)
    if venv_python is None:
        return
    venv_pythonw = venv_python.with_name("pythonw.exe")
    current = Path(sys.executable).resolve()
    allowed = {venv_python.resolve()}
    if venv_pythonw.exists():
        allowed.add(venv_pythonw.resolve())
    if current not in allowed and os.getenv("SLIV_VENV_BOOTSTRAP") != "1":
        env = os.environ.copy()
        env["SLIV_VENV_BOOTSTRAP"] = "1"
        code = subprocess.call([str(venv_python), str(BASE_DIR / "main.py"), *sys.argv[1:]], env=env)
        raise SystemExit(code)


def _ensure_windows_pythonw() -> None:
    if os.name != "nt" or getattr(sys, "frozen", False):
        return
    if os.getenv("SLIV_PYTHONW_BOOTSTRAP") == "1":
        return
    args_set = set(str(x).strip().lower() for x in sys.argv[1:])
    if "--serve" in args_set or "--foreground" in args_set:
        return
    cur = Path(sys.executable).resolve()
    if cur.name.lower() == "pythonw.exe":
        return
    pythonw = cur.with_name("pythonw.exe")
    if not pythonw.exists():
        return
    env = os.environ.copy()
    env["SLIV_PYTHONW_BOOTSTRAP"] = "1"
    subprocess.Popen(
        [str(pythonw), str(BASE_DIR / "main.py"), *sys.argv[1:]],
        cwd=str(BASE_DIR),
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=int(getattr(subprocess, "CREATE_NO_WINDOW", 0)),
    )
    raise SystemExit(0)


def _read_settings() -> dict:
    if not SETTINGS_FILE.exists():
        return {}
    try:
        with open(SETTINGS_FILE, "r", encoding="utf-8") as fh:
            raw = json.load(fh)
        return raw if isinstance(raw, dict) else {}
    except Exception:
        return {}


def _write_settings(data: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with open(SETTINGS_FILE, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)


class ServerManager:
    def __init__(self, *, port: int | None = None, external_access: bool | None = None) -> None:
        self._lock = threading.Lock()
        self.proc: subprocess.Popen | None = None
        self.runtime_port: int | None = None
        self.settings = _read_settings()
        self.settings.setdefault("external_access", DEFAULT_EXTERNAL)
        self.settings.setdefault("port", DEFAULT_PORT)
        self.settings.setdefault("preferred_port", int(self.settings.get("port", DEFAULT_PORT)))
        if port is not None:
            self.settings["preferred_port"] = int(port)
            self.settings["port"] = int(port)  # backward compatibility
        if external_access is not None:
            self.settings["external_access"] = bool(external_access)
        _write_settings(self.settings)

    @property
    def host(self) -> str:
        return "0.0.0.0" if bool(self.settings.get("external_access", False)) else "127.0.0.1"

    @property
    def port(self) -> int:
        return int(self.settings.get("preferred_port", self.settings.get("port", DEFAULT_PORT)))

    @property
    def local_url(self) -> str:
        effective_port = int(self.runtime_port or self.port)
        return f"http://127.0.0.1:{effective_port}"

    def start(self) -> None:
        with self._lock:
            if self.proc is not None and self.proc.poll() is None:
                return
            preferred_port = self.port
            run_port = _pick_port(self.host, preferred_port)
            self.runtime_port = run_port
            env = os.environ.copy()
            env["SLIV_VENV_BOOTSTRAP"] = "1"
            env["SLIV_PARENT_PID"] = str(os.getpid())
            env["SLIV_RUN_MODE"] = "tray_child"
            if getattr(sys, "frozen", False):
                cmd = [
                    sys.executable,
                    "--serve",
                    "--host",
                    self.host,
                    "--port",
                    str(run_port),
                    "--no-browser",
                ]
            else:
                cmd = [
                    sys.executable,
                    str(BASE_DIR / "main.py"),
                    "--serve",
                    "--host",
                    self.host,
                    "--port",
                    str(run_port),
                    "--no-browser",
                ]
            self.proc = subprocess.Popen(
                cmd,
                cwd=str(BASE_DIR),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=(int(getattr(subprocess, "CREATE_NO_WINDOW", 0)) | int(getattr(subprocess, "DETACHED_PROCESS", 0))) if os.name == "nt" else 0,
            )
            if run_port != preferred_port:
                print(f"[MultiTool Hub] Порт {preferred_port} занят, временно использую {run_port}.")

    def stop(self) -> None:
        with self._lock:
            p = self.proc
            port = int(self.runtime_port or self.port)
        self._request_shutdown(port)
        with self._lock:
            self.proc = None
            self.runtime_port = None
        if p is None:
            return
        if p.poll() is not None:
            return
        p.terminate()
        try:
            p.wait(timeout=5)
        except Exception:
            p.kill()

    def _request_shutdown(self, port: int) -> None:
        try:
            url = f"http://127.0.0.1:{int(port)}/api/system/shutdown"
            req = urllib.request.Request(url, method="POST", data=b"{}")
            req.add_header("Content-Type", "application/json")
            with urllib.request.urlopen(req, timeout=1.8):
                return
        except Exception:
            return

    def restart(self) -> None:
        self.stop()
        time.sleep(0.4)
        self.start()

    def set_external_access(self, enabled: bool) -> None:
        self.settings["external_access"] = bool(enabled)
        _write_settings(self.settings)
        self.restart()

    def open_browser(self) -> None:
        url = self.local_url
        if _open_url_external(url):
            return
        if os.name == "nt":
            try:
                os.startfile(url)  # type: ignore[attr-defined]
                return
            except Exception:
                pass
        webbrowser.open(url)

    def open_kiosk(self) -> None:
        url = self.local_url
        edge = _which_first(_edge_candidates())
        if edge:
            try:
                _popen_detached([edge, "--kiosk", url, "--edge-kiosk-type=fullscreen"], cwd=BASE_DIR)
                return
            except Exception:
                pass
        chrome = _which_first(_chrome_candidates())
        if chrome:
            try:
                _popen_detached([chrome, "--kiosk", url], cwd=BASE_DIR)
                return
            except Exception:
                pass
        self.open_browser()


def _run_server_mode(host: str, port: int, no_browser: bool, test_timeout_seconds: int = 0) -> int:
    if getattr(sys, "frozen", False):
        try:
            from app import run as run_app  # type: ignore[reportMissingImports]  # PyInstaller bundle layout.
        except Exception:
            from device_hub_core.app import run as run_app
    else:
        from device_hub_core.app import run as run_app

    timeout_sec = max(0, int(test_timeout_seconds or 0))
    if timeout_sec > 0:
        def _auto_stop() -> None:
            time.sleep(timeout_sec)
            os._exit(0)

        threading.Thread(target=_auto_stop, daemon=True).start()

    run_app(host=host, port=port, no_browser=no_browser)
    return 0


def _run_with_tray(manager: ServerManager, open_browser_at_start: bool) -> int:
    try:
        import pystray
        from PIL import Image
    except Exception as exc:
        try:
            logs_dir = DATA_DIR / "logs"
            logs_dir.mkdir(parents=True, exist_ok=True)
            with open(logs_dir / "tray_bootstrap.log", "a", encoding="utf-8") as fh:
                fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} tray disabled: {exc}\n")
        except Exception:
            pass
        # Fallback without tray if dependency is unavailable.
        manager.start()
        if open_browser_at_start:
            manager.open_browser()
        try:
            while True:
                p = manager.proc
                if p is not None and p.poll() is not None:
                    break
                time.sleep(0.5)
        except KeyboardInterrupt:
            pass
        finally:
            manager.stop()
        return 0

    manager.start()
    if open_browser_at_start:
        manager.open_browser()

    if ICON_FILE.exists():
        icon_image = Image.open(ICON_FILE)
    else:
        # minimal fallback icon
        icon_image = Image.new("RGB", (64, 64), (20, 30, 50))

    stop_event = threading.Event()

    def _open_browser(_icon, _item):
        manager.open_browser()

    def _open_kiosk(_icon, _item):
        manager.open_kiosk()

    def _toggle_external(_icon, _item):
        enabled = not bool(manager.settings.get("external_access", DEFAULT_EXTERNAL))
        manager.set_external_access(enabled)

    def _quit(icon, _item):
        stop_event.set()
        manager.stop()
        icon.stop()

    menu = pystray.Menu(
        pystray.MenuItem("Открыть в браузере", _open_browser),
        pystray.MenuItem("Открыть в Kiosk", _open_kiosk),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem(
            "Доступ извне (LAN)",
            _toggle_external,
            checked=lambda item: bool(manager.settings.get("external_access", DEFAULT_EXTERNAL)),
        ),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Остановить", _quit),
    )
    icon = pystray.Icon("Jeronimo701MultiToolHub", icon_image, "Jeronimo701's MultiTool Hub", menu)

    def _watch_server() -> None:
        while not stop_event.is_set():
            p = manager.proc
            if p is not None and p.poll() is not None:
                stop_event.set()
                try:
                    icon.stop()
                except Exception:
                    pass
                return
            time.sleep(0.7)

    watcher = threading.Thread(target=_watch_server, daemon=True)
    watcher.start()
    atexit.register(manager.stop)
    icon.run()
    manager.stop()
    return 0


def main() -> int:
    _ensure_venv_python()
    _ensure_windows_pythonw()
    parser = argparse.ArgumentParser()
    parser.add_argument("--serve", action="store_true", help="Internal mode: run Flask server directly.")
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--no-tray", action="store_true")
    parser.add_argument("--foreground", action="store_true", help="Debug mode: keep server in current console.")
    parser.add_argument("--test-timeout-seconds", type=int, default=0, help="Auto-exit server after N seconds (for tests).")
    args = parser.parse_args()

    if args.serve:
        host = str(args.host or "127.0.0.1")
        port = int(args.port or DEFAULT_PORT)
        return _run_server_mode(
            host=host,
            port=port,
            no_browser=bool(args.no_browser),
            test_timeout_seconds=int(args.test_timeout_seconds or 0),
        )

    ext_override: bool | None = None
    if args.host:
        host_norm = str(args.host).strip()
        if host_norm in {"0.0.0.0", "::"}:
            ext_override = True
        elif host_norm == "127.0.0.1":
            ext_override = False

    if args.no_tray:
        os.environ["SLIV_RUN_MODE"] = "no_tray"
        settings = _read_settings()
        settings.setdefault("port", DEFAULT_PORT)
        settings.setdefault("preferred_port", int(settings.get("port", DEFAULT_PORT)))
        if args.port is not None:
            settings["preferred_port"] = int(args.port)
            settings["port"] = int(args.port)  # backward compatibility
        if ext_override is not None:
            settings["external_access"] = bool(ext_override)
        preferred_port = int(settings.get("preferred_port", settings.get("port", DEFAULT_PORT)))
        host = "0.0.0.0" if bool(settings.get("external_access", DEFAULT_EXTERNAL)) else "127.0.0.1"
        port = _pick_port(host, preferred_port)
        if port != preferred_port:
            print(f"[MultiTool Hub] Порт {preferred_port} занят, временно использую {port}.")
        _write_settings(settings)
        if args.foreground:
            return _run_server_mode(
                host=host,
                port=port,
                no_browser=bool(args.no_browser),
                test_timeout_seconds=int(args.test_timeout_seconds or 0),
            )
        env = os.environ.copy()
        env["SLIV_VENV_BOOTSTRAP"] = "1"
        env["SLIV_PARENT_PID"] = str(os.getpid())
        env["SLIV_RUN_MODE"] = "no_tray"
        # In a PyInstaller bundle there is no standalone main.py beside the EXE.
        # Re-launch the frozen executable itself; source mode still uses main.py.
        cmd = [sys.executable]
        if not getattr(sys, "frozen", False):
            cmd.append(str(BASE_DIR / "main.py"))
        cmd += [
            "--serve",
            "--host",
            host,
            "--port",
            str(port),
            "--no-browser",
        ]
        _spawn_hidden(cmd, cwd=BASE_DIR, env=env)
        if not args.no_browser:
            _open_url_external(f"http://127.0.0.1:{port}")
        return 0

    manager = ServerManager(port=args.port, external_access=ext_override)
    return _run_with_tray(manager, open_browser_at_start=(not args.no_browser))


if __name__ == "__main__":
    raise SystemExit(main())
