from __future__ import annotations

import calendar
import configparser
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from threading import Lock


RU_MONTHS = {
    1: "Январь",
    2: "Февраль",
    3: "Март",
    4: "Апрель",
    5: "Май",
    6: "Июнь",
    7: "Июль",
    8: "Август",
    9: "Сентябрь",
    10: "Октябрь",
    11: "Ноябрь",
    12: "Декабрь",
}


@dataclass
class WarrantyCheckResult:
    active: bool
    purchase_date: str
    end_date: str
    end_month_ru: str
    end_year: int
    message: str
    transit_months: int = 0
    transit_end_date: str = ""
    transit_end_month_ru: str = ""
    transit_end_year: int = 0
    transit_active: bool = False
    transit_message: str = ""


class WarrantyService:
    def __init__(self, db_path: Path, seed_ini_path: Path | None = None) -> None:
        self._db_path = db_path
        self._seed_ini_path = seed_ini_path
        self._lock = Lock()
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        new_catalog = not self._db_path.exists()
        self._init_db()
        if new_catalog:
            self._seed_if_empty()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS warranty_catalog (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    kind TEXT NOT NULL CHECK(kind IN ('equipment','zip')),
                    group_name TEXT NOT NULL,
                    item_name TEXT NOT NULL,
                    warranty_months INTEGER NOT NULL DEFAULT 12,
                    notes TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL DEFAULT (datetime('now')),
                    UNIQUE(kind, group_name, item_name)
                )
                """
            )
            conn.commit()

    def _seed_if_empty(self) -> None:
        with self._connect() as conn:
            exists = conn.execute("SELECT COUNT(1) AS c FROM warranty_catalog").fetchone()["c"]
            if int(exists) > 0:
                return

            if not self._seed_ini_path or not self._seed_ini_path.exists():
                return

            config = configparser.ConfigParser()
            config.optionxform = str
            config.read(self._seed_ini_path, encoding="utf-8")

            rows: list[tuple[str, str, str, int, str]] = []
            for section in config.sections():
                kind = "zip" if section.strip().lower() == "зип" else "equipment"
                for item_name, months in config[section].items():
                    try:
                        warranty_months = int(str(months).strip())
                    except Exception:
                        warranty_months = 12
                    rows.append((kind, section.strip(), item_name.strip(), warranty_months, ""))

            conn.executemany(
                """
                INSERT OR IGNORE INTO warranty_catalog
                (kind, group_name, item_name, warranty_months, notes)
                VALUES (?, ?, ?, ?, ?)
                """,
                rows,
            )
            conn.commit()

    def list_catalog(
        self,
        *,
        search: str = "",
        group_name: str = "",
        kind: str = "all",
        page: int = 1,
        per_page: int = 10,
    ) -> tuple[list[dict], int]:
        where = " FROM warranty_catalog WHERE 1=1"
        params: list[object] = []
        if kind in {"equipment", "zip"}:
            where += " AND kind = ?"
            params.append(kind)
        if group_name:
            where += " AND group_name = ?"
            params.append(group_name)
        if search:
            where += " AND (item_name LIKE ? OR group_name LIKE ? OR notes LIKE ?)"
            token = f"%{search}%"
            params.extend([token, token, token])

        page_i = max(1, int(page))
        per_page_i = max(1, min(200, int(per_page)))
        offset = (page_i - 1) * per_page_i

        with self._connect() as conn:
            total = int(conn.execute("SELECT COUNT(1)" + where, params).fetchone()[0])
            rows = conn.execute(
                "SELECT id, kind, group_name, item_name, warranty_months, notes"
                + where
                + " ORDER BY group_name COLLATE NOCASE, item_name COLLATE NOCASE LIMIT ? OFFSET ?",
                [*params, per_page_i, offset],
            ).fetchall()
            return [dict(row) for row in rows], total

    def groups(self, *, kind: str = "all") -> list[str]:
        query = "SELECT DISTINCT group_name FROM warranty_catalog WHERE 1=1"
        params: list[object] = []
        if kind in {"equipment", "zip"}:
            query += " AND kind = ?"
            params.append(kind)
        query += " ORDER BY group_name COLLATE NOCASE"
        with self._connect() as conn:
            return [r["group_name"] for r in conn.execute(query, params).fetchall()]

    def items_in_group(self, group_name: str, *, kind: str = "all") -> list[dict]:
        query = (
            "SELECT id, kind, group_name, item_name, warranty_months, notes "
            "FROM warranty_catalog WHERE group_name = ?"
        )
        params: list[object] = [group_name]
        if kind in {"equipment", "zip"}:
            query += " AND kind = ?"
            params.append(kind)
        query += " ORDER BY item_name COLLATE NOCASE"
        with self._connect() as conn:
            return [dict(r) for r in conn.execute(query, params).fetchall()]

    def add_or_update_item(self, *, kind: str, group_name: str, item_name: str, warranty_months: int, notes: str = "") -> dict:
        kind_norm = "zip" if str(kind).strip().lower() in {"zip", "зип"} else "equipment"
        group = str(group_name).strip()
        item = str(item_name).strip()
        if not group:
            raise ValueError("Укажи группу.")
        if not item:
            raise ValueError("Укажи название позиции.")
        months = int(warranty_months)
        if months < 0 or months > 120:
            raise ValueError("Срок гарантии должен быть от 0 до 120 месяцев.")

        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO warranty_catalog(kind, group_name, item_name, warranty_months, notes)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(kind, group_name, item_name)
                DO UPDATE SET warranty_months = excluded.warranty_months, notes = excluded.notes
                """,
                (kind_norm, group, item, months, str(notes or "").strip()),
            )
            conn.commit()
            row = conn.execute(
                """
                SELECT id, kind, group_name, item_name, warranty_months, notes
                FROM warranty_catalog
                WHERE kind = ? AND group_name = ? AND item_name = ?
                """,
                (kind_norm, group, item),
            ).fetchone()
            return dict(row) if row else {}

    def delete_item(self, item_id: int) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM warranty_catalog WHERE id = ?", (int(item_id),))
            conn.commit()

    def check_warranty(
        self,
        *,
        purchase_month: int,
        purchase_year: int,
        warranty_months: int,
        include_transit: bool = False,
        transit_months: int = 1,
    ) -> WarrantyCheckResult:
        if purchase_month < 1 or purchase_month > 12:
            raise ValueError("Месяц покупки должен быть от 1 до 12.")
        if purchase_year < 2000 or purchase_year > 2100:
            raise ValueError("Некорректный год покупки.")
        if warranty_months < 0 or warranty_months > 120:
            raise ValueError("Срок гарантии должен быть от 0 до 120 месяцев.")

        purchase = date(int(purchase_year), int(purchase_month), 1)
        end_date = self._add_months(purchase, int(warranty_months))
        today = date.today()
        active = today <= end_date
        month_name = RU_MONTHS[end_date.month]
        if active:
            message = f"Гарантия действует по {month_name} {end_date.year} ({end_date.strftime('%m.%Y')})"
        else:
            message = f"Гарантия закончилась {month_name} {end_date.year} ({end_date.strftime('%m.%Y')})"
        result = WarrantyCheckResult(
            active=active,
            purchase_date=purchase.isoformat(),
            end_date=end_date.isoformat(),
            end_month_ru=month_name,
            end_year=end_date.year,
            message=message,
        )
        if include_transit:
            tm = max(0, int(transit_months))
            t_end = self._add_months(end_date, tm)
            t_active = today <= t_end
            t_month_name = RU_MONTHS[t_end.month]
            result.transit_months = tm
            result.transit_end_date = t_end.isoformat()
            result.transit_end_month_ru = t_month_name
            result.transit_end_year = t_end.year
            result.transit_active = t_active
            if t_active:
                result.transit_message = (
                    f"С учётом дороги (+{tm} мес) гарантия действует по "
                    f"{t_month_name} {t_end.year} ({t_end.strftime('%m.%Y')})"
                )
            else:
                result.transit_message = (
                    f"С учётом дороги (+{tm} мес) гарантия закончилась "
                    f"{t_month_name} {t_end.year} ({t_end.strftime('%m.%Y')})"
                )
        return result

    def ui_info(self) -> dict:
        now = datetime.now()
        years = [y for y in range(2015, max(2041, now.year + 6))]
        return {
            "months": [{"value": i, "label": f"{i:02d} - {RU_MONTHS[i]}"} for i in range(1, 13)],
            "years": years,
            "kinds": [
                {"value": "all", "label": "Все"},
                {"value": "equipment", "label": "Оборудование"},
                {"value": "zip", "label": "ЗИП"},
            ],
            "default_month": now.month,
            "default_year": now.year,
            "default_kind": "all",
            "db_file": str(self._db_path),
        }

    @staticmethod
    def _add_months(d: date, months: int) -> date:
        month_index = d.month - 1 + months
        year = d.year + month_index // 12
        month = month_index % 12 + 1
        day = min(d.day, calendar.monthrange(year, month)[1])
        return date(year, month, day)
