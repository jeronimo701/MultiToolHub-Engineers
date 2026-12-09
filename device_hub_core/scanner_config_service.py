from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
import json
from uuid import uuid4


@dataclass
class ScannerConfigItem:
    id: str
    model: str
    description: str
    image_name: str
    created_at: str


class ScannerConfigService:
    def __init__(self, root_dir: Path):
        self.root_dir = Path(root_dir).resolve()
        self.images_dir = self.root_dir / "images"
        self.meta_file = self.root_dir / "items.json"
        self.images_dir.mkdir(parents=True, exist_ok=True)

    def _read_items(self) -> list[dict]:
        if not self.meta_file.exists():
            return []
        try:
            raw = json.loads(self.meta_file.read_text(encoding="utf-8"))
            return raw if isinstance(raw, list) else []
        except Exception:
            return []

    def _write_items(self, items: list[dict]) -> None:
        self.meta_file.parent.mkdir(parents=True, exist_ok=True)
        self.meta_file.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")

    def list_items(self) -> list[dict]:
        items = self._read_items()
        items.sort(key=lambda x: str(x.get("created_at", "")), reverse=True)
        return items

    def list_models(self) -> list[str]:
        models = {str(x.get("model", "")).strip() for x in self._read_items()}
        models = {x for x in models if x}
        return sorted(models, key=lambda x: x.casefold())

    def save_upload(self, *, model: str, description: str, uploaded_file) -> dict:
        if uploaded_file is None:
            raise ValueError("Файл не передан.")
        model = str(model or "").strip()
        if not model:
            raise ValueError("Укажите модель сканера.")
        description = str(description or "").strip()
        src_name = Path(str(uploaded_file.filename or "")).name.strip()
        if not src_name:
            raise ValueError("Некорректное имя файла.")
        suffix = Path(src_name).suffix.lower()
        if suffix not in {".png", ".jpg", ".jpeg", ".bmp", ".gif", ".webp"}:
            raise ValueError("Поддерживаются только изображения.")
        uid = uuid4().hex[:12]
        image_name = f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-{uid}{suffix}"
        dst = (self.images_dir / image_name).resolve()
        uploaded_file.save(dst)
        item = ScannerConfigItem(
            id=uid,
            model=model,
            description=description,
            image_name=image_name,
            created_at=datetime.now().strftime("%d.%m.%Y %H:%M:%S"),
        )
        items = self._read_items()
        items.insert(0, item.__dict__)
        self._write_items(items)
        return item.__dict__

    def delete_item(self, item_id: str) -> None:
        item_id = str(item_id or "").strip()
        if not item_id:
            raise ValueError("Укажите id элемента.")
        items = self._read_items()
        keep: list[dict] = []
        to_remove: list[Path] = []
        for x in items:
            if str(x.get("id", "")) == item_id:
                img = str(x.get("image_name", "")).strip()
                if img:
                    p = (self.images_dir / img).resolve()
                    try:
                        p.relative_to(self.images_dir.resolve())
                        to_remove.append(p)
                    except Exception:
                        pass
            else:
                keep.append(x)
        if len(keep) == len(items):
            raise ValueError("Элемент не найден.")
        self._write_items(keep)
        for p in to_remove:
            try:
                if p.exists():
                    p.unlink()
            except Exception:
                pass

    def update_item(self, *, item_id: str, model: str, description: str) -> dict:
        item_id = str(item_id or "").strip()
        if not item_id:
            raise ValueError("Укажите id элемента.")
        model = str(model or "").strip()
        if not model:
            raise ValueError("Укажите модель сканера.")
        description = str(description or "").strip()
        items = self._read_items()
        found: dict | None = None
        for x in items:
            if str(x.get("id", "")) == item_id:
                x["model"] = model
                x["description"] = description
                found = x
                break
        if found is None:
            raise ValueError("Элемент не найден.")
        self._write_items(items)
        return found

    def image_path(self, name: str) -> Path:
        p = (self.images_dir / str(name or "")).resolve()
        p.relative_to(self.images_dir.resolve())
        if not p.exists():
            raise FileNotFoundError(name)
        return p
