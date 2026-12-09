from __future__ import annotations

import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4


@dataclass
class KktFileRef:
    id: str
    name: str
    source: str
    size: int


class KktService:
    def __init__(self, root_dir: Path, legacy_dir: Path | None = None) -> None:
        self.root_dir = root_dir
        self.defaults_dir = self.root_dir / "defaults"
        self.uploads_dir = self.root_dir / "uploads"
        self.base_file = self.root_dir / "base.csv"
        self.root_dir.mkdir(parents=True, exist_ok=True)
        self.defaults_dir.mkdir(parents=True, exist_ok=True)
        self.uploads_dir.mkdir(parents=True, exist_ok=True)
        self._seed_from_legacy(legacy_dir)

    def _seed_from_legacy(self, legacy_dir: Path | None) -> None:
        if legacy_dir is None or not legacy_dir.exists():
            return
        try:
            if not self.base_file.exists():
                src = legacy_dir / "base.csv"
                if src.exists():
                    shutil.copy2(src, self.base_file)
            if not any(self.defaults_dir.glob("*.csv")):
                for src in legacy_dir.glob("*.csv"):
                    if src.name.lower() == "base.csv":
                        continue
                    shutil.copy2(src, self.defaults_dir / src.name)
        except Exception:
            # Silent fallback: migration seed is best-effort only.
            return

    @staticmethod
    def _detect_type(value: str) -> Any:
        if re.match(r"^-?\d+$", value):
            return int(value)
        if re.match(r"^-?\d+\.\d+$", value):
            return float(value)
        return value

    def list_files(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        if self.base_file.exists():
            items.append({"id": "base:base.csv", "name": self.base_file.name, "source": "base", "size": self.base_file.stat().st_size})
        for p in sorted(self.defaults_dir.glob("*.csv")):
            items.append({"id": f"default:{p.name}", "name": p.name, "source": "default", "size": p.stat().st_size})
        for p in sorted(self.uploads_dir.glob("*.csv")):
            items.append({"id": f"upload:{p.name}", "name": p.name, "source": "upload", "size": p.stat().st_size})
        return items

    def save_upload(self, file_storage) -> str:
        suffix = Path(file_storage.filename or "").suffix.lower()
        if suffix != ".csv":
            raise ValueError("Поддерживаются только CSV файлы.")
        filename = f"{uuid4().hex}.csv"
        target = self.uploads_dir / filename
        file_storage.save(target)
        return f"upload:{filename}"

    def _resolve_path(self, file_id: str) -> Path:
        if ":" not in file_id:
            raise ValueError("Некорректный идентификатор файла.")
        source, name = file_id.split(":", 1)
        if not name or source not in {"base", "default", "upload"}:
            raise ValueError("Некорректный идентификатор файла.")
        if source == "base":
            path = self.base_file.resolve()
            if not path.exists():
                raise FileNotFoundError(file_id)
            return path
        base = self.defaults_dir if source == "default" else self.uploads_dir
        path = (base / name).resolve()
        if base.resolve() not in path.parents:
            raise ValueError("Неверное имя файла.")
        if not path.exists():
            raise FileNotFoundError(file_id)
        return path

    def clear_csv_folders(self) -> int:
        removed = 0
        for folder in (self.defaults_dir, self.uploads_dir):
            for p in folder.glob("*.csv"):
                try:
                    p.unlink()
                    removed += 1
                except Exception:
                    continue
        return removed

    def _read_lines(self, path: Path) -> list[str]:
        for enc in ("utf-8", "cp1251", "windows-1251"):
            try:
                return path.read_text(encoding=enc).splitlines()
            except Exception:
                continue
        raise ValueError("Не удалось прочитать файл в кодировках utf-8/cp1251/windows-1251.")

    def _parse_file(self, path: Path) -> tuple[list[tuple[str, str]], dict[str, dict[str, Any]]]:
        lines = self._read_lines(path)
        main_info: list[tuple[str, str]] = []
        tables: dict[str, dict[str, Any]] = {}
        current_table: str | None = None
        headers: list[str] | None = None

        for raw in lines:
            line = raw.strip()
            if line.startswith("///"):
                parts = line[3:].split(":", 1)
                if len(parts) == 2:
                    main_info.append((parts[0].strip(), parts[1].strip()))
            elif line.startswith("// Таблица"):
                table_name = line.replace("//", "").strip()
                if table_name.lower().startswith("таблица "):
                    table_name = table_name[8:].strip()
                m = re.match(r"^\d+\s*,\s*(.*)", table_name)
                if m:
                    table_name = m.group(1).strip()
                current_table = table_name
                headers = None
                tables[current_table] = {"headers": [], "rows": []}
            elif line.startswith("//") and current_table:
                headers = [h.strip() for h in line.replace("//", "").strip().split(",")]
                tables[current_table]["headers"] = headers
            elif current_table and line:
                parts = [c.strip().strip("'") for c in line.split(",")]
                if headers and len(parts) == len(headers):
                    tables[current_table]["rows"].append([self._detect_type(c) for c in parts])
        return main_info, tables

    def parse_for_web(self, *, file_id: str, search: str = "", show_diff: bool = False) -> dict[str, Any]:
        path = self._resolve_path(file_id)
        main_info, tables = self._parse_file(path)
        base_tables: dict[str, dict[str, Any]] = {}
        if self.base_file.exists():
            _, base_tables = self._parse_file(self.base_file)

        token = search.casefold().strip()
        out_tables: list[dict[str, Any]] = []
        idx = 1
        for name, data in tables.items():
            headers = data.get("headers", [])
            rows = data.get("rows", [])
            base_rows = base_tables.get(name, {}).get("rows", [])
            out_rows: list[dict[str, Any]] = []
            for r_i, row in enumerate(rows):
                srow = [str(v) for v in row]
                if token and not any(token in cell.casefold() for cell in srow):
                    continue
                diff_last = False
                if show_diff and base_rows and row:
                    if r_i < len(base_rows) and len(base_rows[r_i]) == len(row):
                        diff_last = str(row[-1]) != str(base_rows[r_i][-1])
                out_rows.append({"cells": srow, "diff_last": diff_last})
            out_tables.append(
                {
                    "index": idx,
                    "name": name,
                    "headers": headers,
                    "rows": out_rows,
                    "row_count": len(out_rows),
                }
            )
            idx += 1

        main_rows = [{"cells": [str(k), str(v)], "diff_last": False} for k, v in main_info if (not token or token in (f"{k} {v}").casefold())]
        return {
            "file_id": file_id,
            "file_name": path.name,
            "main_info": {"headers": ["Параметр", "Значение"], "rows": main_rows, "row_count": len(main_rows)},
            "tables": out_tables,
            "base_exists": self.base_file.exists(),
            "dirs": {"root": str(self.root_dir), "base_file": str(self.base_file)},
        }
