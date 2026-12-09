from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import threading
import time
from typing import Any
from uuid import uuid4

from PIL import Image, ImageOps
from PIL import ImageWin
import pypdfium2 as pdfium
import win32ui


@dataclass
class PdfPrintOptions:
    label_width_mm: int = 60
    label_height_mm: int = 40
    copies: int = 1
    dither_enabled: bool = False
    dither_level: float = 1.0
    invert: bool = False
    scale_percent: int = 100


class PdfPrintService:
    def __init__(self, pdf_dir: Path, *, idle_unload_seconds: int = 90) -> None:
        self.pdf_dir = pdf_dir
        self.pdf_dir.mkdir(parents=True, exist_ok=True)
        self.idle_unload_seconds = max(20, int(idle_unload_seconds))
        self._lock = threading.Lock()
        self._docs: dict[str, dict[str, Any]] = {}

    def list_files(self) -> list[dict[str, Any]]:
        self._cleanup_idle()
        out: list[dict[str, Any]] = []
        for path in sorted(self.pdf_dir.glob("*.pdf")):
            out.append(
                {
                    "id": path.name,
                    "name": path.name,
                    "size": path.stat().st_size,
                }
            )
        return out

    def save_upload(self, file_storage) -> str:
        suffix = Path(file_storage.filename or "").suffix.lower()
        if suffix != ".pdf":
            raise ValueError("Supported format: pdf.")
        filename = f"{uuid4().hex}.pdf"
        target = self.pdf_dir / filename
        file_storage.save(target)
        self._drop_doc(filename)
        return filename

    def file_path(self, file_id: str) -> Path:
        path = (self.pdf_dir / str(file_id)).resolve()
        if self.pdf_dir.resolve() not in path.parents:
            raise ValueError("Invalid filename.")
        if not path.exists():
            raise FileNotFoundError(file_id)
        return path

    def page_count(self, file_id: str) -> int:
        doc = self._get_doc(file_id)
        return int(len(doc))

    def build_preview(self, file_id: str, page: int, options: PdfPrintOptions) -> Image.Image:
        base = self._render_page(file_id, page)
        return self._prepare_image(base, options)

    def print_page(self, printer_name: str, file_id: str, page: int, options: PdfPrintOptions) -> None:
        page_index = max(1, int(page))
        self._print_pages(printer_name, file_id, options, first_page=page_index, last_page=page_index)

    def print_all(
        self,
        printer_name: str,
        file_id: str,
        options: PdfPrintOptions,
        *,
        first_page: int | None = None,
        last_page: int | None = None,
    ) -> None:
        self._print_pages(printer_name, file_id, options, first_page=first_page, last_page=last_page)

    def debug_state(self) -> dict[str, Any]:
        self._cleanup_idle()
        with self._lock:
            open_docs = len(self._docs)
        return {"open_docs": open_docs, "idle_unload_seconds": self.idle_unload_seconds}

    def clear_files(self) -> int:
        self._cleanup_idle()
        removed = 0
        for path in self.pdf_dir.glob("*.pdf"):
            self._drop_doc(path.name)
            try:
                path.unlink()
                removed += 1
            except Exception:
                continue
        return removed

    def _print_pages(
        self,
        printer_name: str,
        file_id: str,
        options: PdfPrintOptions,
        *,
        first_page: int | None,
        last_page: int | None,
    ) -> None:
        self._cleanup_idle()
        doc = self._get_doc(file_id)
        total_pages = int(len(doc))
        if total_pages <= 0:
            raise RuntimeError("PDF has no pages.")

        start = 1 if first_page is None else max(1, int(first_page))
        end = total_pages if last_page is None else min(total_pages, int(last_page))
        if end < start:
            raise ValueError("Invalid page range.")

        copies = max(1, int(options.copies))
        hdc = win32ui.CreateDC()
        hdc.CreatePrinterDC(printer_name)
        printer_size = hdc.GetDeviceCaps(8), hdc.GetDeviceCaps(10)
        try:
            hdc.StartDoc("PDF Label Print")
            for p in range(start, end + 1):
                rendered = self._render_page(file_id, p)
                prepared = self._prepare_image(rendered, options)
                for _ in range(copies):
                    hdc.StartPage()
                    w, h = prepared.size
                    x_start = int((printer_size[0] - w) / 2)
                    y_start = int((printer_size[1] - h) / 2)
                    dib = ImageWin.Dib(prepared)
                    dib.draw(hdc.GetHandleOutput(), (x_start, y_start, x_start + w, y_start + h))
                    hdc.EndPage()
            hdc.EndDoc()
        finally:
            hdc.DeleteDC()

    def _render_page(self, file_id: str, page: int) -> Image.Image:
        self._cleanup_idle()
        doc = self._get_doc(file_id)
        total_pages = int(len(doc))
        index = max(1, int(page)) - 1
        if index < 0 or index >= total_pages:
            raise ValueError(f"Page out of range. 1..{total_pages}")
        pdf_page = doc.get_page(index)
        try:
            # Scale for good preview/print source quality before label downscale.
            bitmap = pdf_page.render(scale=2.0)
            return bitmap.to_pil().convert("RGB")
        finally:
            pdf_page.close()

    def _prepare_image(self, img: Image.Image, options: PdfPrintOptions) -> Image.Image:
        label_width_px = self._mm_to_pixels(options.label_width_mm)
        label_height_px = self._mm_to_pixels(options.label_height_mm)
        if label_width_px <= 0 or label_height_px <= 0:
            raise ValueError("Invalid label size.")

        img_width, img_height = img.size
        if img_width <= 0 or img_height <= 0:
            raise ValueError("Invalid image size.")
        aspect = img_width / img_height
        if (label_width_px / label_height_px) > aspect:
            new_height = label_height_px
            new_width = int(new_height * aspect)
        else:
            new_width = label_width_px
            new_height = int(new_width / aspect)

        scale = max(10, min(300, int(options.scale_percent or 100))) / 100.0
        new_width = max(1, int(new_width * scale))
        new_height = max(1, int(new_height * scale))
        out = img.resize((new_width, new_height), Image.LANCZOS).convert("RGB")
        if options.invert:
            out = ImageOps.invert(out)
        if options.dither_enabled:
            out = out.convert("L").point(lambda x: x * float(options.dither_level))
            out = ImageOps.grayscale(out).convert("1")
        return out.convert("RGB")

    @staticmethod
    def _mm_to_pixels(mm: int) -> int:
        return int(mm * 7.7)

    def _cleanup_idle(self) -> None:
        now = time.time()
        stale_ids: list[str] = []
        with self._lock:
            for file_id, item in self._docs.items():
                last = float(item.get("last_access", 0.0))
                if (now - last) >= float(self.idle_unload_seconds):
                    stale_ids.append(file_id)
            for file_id in stale_ids:
                item = self._docs.pop(file_id, None)
                if item and item.get("doc") is not None:
                    try:
                        item["doc"].close()
                    except Exception:
                        pass

    def _drop_doc(self, file_id: str) -> None:
        with self._lock:
            item = self._docs.pop(file_id, None)
        if item and item.get("doc") is not None:
            try:
                item["doc"].close()
            except Exception:
                pass

    def _get_doc(self, file_id: str):
        self._cleanup_idle()
        with self._lock:
            hit = self._docs.get(file_id)
            if hit and hit.get("doc") is not None:
                hit["last_access"] = time.time()
                return hit["doc"]
        path = self.file_path(file_id)
        doc = pdfium.PdfDocument(str(path))
        with self._lock:
            self._docs[file_id] = {"doc": doc, "last_access": time.time()}
        return doc
