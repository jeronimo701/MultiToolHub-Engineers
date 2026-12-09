from __future__ import annotations

from datetime import datetime, timedelta
import json
from pathlib import Path
import subprocess


class AutoSleepService:
    def __init__(self, state_file: Path | None = None) -> None:
        self._state_file = state_file
        self._state_file_parent_created = False

    def now_str(self) -> str:
        return datetime.now().strftime("%H:%M:%S")

    def default_shutdown_time(self) -> dict[str, str]:
        dt = datetime.now() + timedelta(hours=1)
        return {"hour": f"{dt.hour:02d}", "minute": f"{dt.minute:02d}"}

    def set_timer(self, hours: int, minutes: int) -> str:
        if hours < 0 or minutes < 0:
            raise ValueError("Часы и минуты должны быть неотрицательными.")
        total_seconds = hours * 3600 + minutes * 60
        if total_seconds <= 0:
            raise ValueError("Таймер должен быть больше 0.")
        subprocess.run(["shutdown", "/s", "/t", str(total_seconds)], check=True)
        self._save_state(datetime.now() + timedelta(seconds=total_seconds), total_seconds)
        return f"ПК будет выключен через {hours} ч. {minutes} мин."

    def set_shutdown_at(self, hour: int, minute: int) -> str:
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            raise ValueError("Введите корректные часы/минуты.")
        now = datetime.now()
        shutdown_time = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if shutdown_time < now:
            shutdown_time += timedelta(days=1)
        total_seconds = int((shutdown_time - now).total_seconds())
        if total_seconds <= 0:
            total_seconds = 1
        subprocess.run(["shutdown", "/s", "/t", str(total_seconds)], check=True)
        self._save_state(now + timedelta(seconds=total_seconds), total_seconds)
        return f"ПК будет выключен в {hour:02d}:{minute:02d}."

    def cancel_shutdown(self) -> str:
        subprocess.run(["shutdown", "/a"], check=True)
        self._clear_state()
        return "Выключение ПК отменено."

    def status(self) -> dict:
        state = self._read_state()
        if not state:
            return {"active": False, "remaining_seconds": 0, "end_at": None}
        end_at = state.get("end_at")
        if not end_at:
            return {"active": False, "remaining_seconds": 0, "end_at": None}
        try:
            dt = datetime.fromisoformat(end_at)
        except Exception:
            self._clear_state()
            return {"active": False, "remaining_seconds": 0, "end_at": None}
        rem = int((dt - datetime.now()).total_seconds())
        if rem <= 0:
            self._clear_state()
            return {"active": False, "remaining_seconds": 0, "end_at": None}
        return {
            "active": True,
            "remaining_seconds": rem,
            "end_at": dt.isoformat(timespec="seconds"),
        }

    def _read_state(self) -> dict:
        if self._state_file is None or not self._state_file.exists():
            return {}
        try:
            with open(self._state_file, "r", encoding="utf-8") as fh:
                raw = json.load(fh)
            return raw if isinstance(raw, dict) else {}
        except Exception:
            return {}

    def _save_state(self, end_dt: datetime, total_seconds: int) -> None:
        if self._state_file is None:
            return
        self._ensure_state_parent()
        data = {
            "end_at": end_dt.isoformat(timespec="seconds"),
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "total_seconds": int(total_seconds),
        }
        with open(self._state_file, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)

    def _clear_state(self) -> None:
        if self._state_file is None:
            return
        try:
            if self._state_file.exists():
                self._state_file.unlink()
        except Exception:
            return

    def _ensure_state_parent(self) -> None:
        if self._state_file is None:
            return
        if not self._state_file_parent_created:
            self._state_file.parent.mkdir(parents=True, exist_ok=True)
            self._state_file_parent_created = True
