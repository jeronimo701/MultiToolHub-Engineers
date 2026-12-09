from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

from PIL import Image, ImageOps
from PIL import ImageWin
import win32print
import win32ui


@dataclass
class PrintOptions:
    label_width_mm: int = 60
    label_height_mm: int = 40
    copies: int = 1
    dither_enabled: bool = False
    dither_level: float = 1.0


class PrinterService:
    def __init__(self, uploaded_images_dir: Path, default_images_dir: Path) -> None:
        self.uploaded_images_dir = uploaded_images_dir
        self.default_images_dir = default_images_dir
        self.uploaded_images_dir.mkdir(parents=True, exist_ok=True)
        self.default_images_dir.mkdir(parents=True, exist_ok=True)

    def list_printers(self) -> list[str]:
        return [p[2] for p in win32print.EnumPrinters(win32print.PRINTER_ENUM_LOCAL | win32print.PRINTER_ENUM_CONNECTIONS)]

    def save_upload(self, file_storage) -> str:
        suffix = Path(file_storage.filename or "").suffix.lower()
        if suffix not in {".png", ".jpg", ".jpeg", ".bmp"}:
            raise ValueError("Supported formats: png, jpg, jpeg, bmp.")
        filename = f"{uuid4().hex}{suffix}"
        target = self.uploaded_images_dir / filename
        file_storage.save(target)
        return f"upload:{filename}"

    def list_images(self) -> list[dict[str, Any]]:
        images: list[dict[str, Any]] = []
        for path in sorted(self.default_images_dir.glob("*")):
            if path.suffix.lower() in {".png", ".jpg", ".jpeg", ".bmp"}:
                images.append(
                    {
                        "id": f"default:{path.name}",
                        "name": path.name,
                        "size": path.stat().st_size,
                        "source": "default",
                    }
                )
        for path in sorted(self.uploaded_images_dir.glob("*")):
            if path.suffix.lower() in {".png", ".jpg", ".jpeg", ".bmp"}:
                images.append(
                    {
                        "id": f"upload:{path.name}",
                        "name": path.name,
                        "size": path.stat().st_size,
                        "source": "upload",
                    }
                )
        return images

    def image_path(self, image_id: str) -> Path:
        source, name = self._split_image_id(image_id)
        base = self.default_images_dir if source == "default" else self.uploaded_images_dir
        path = (base / name).resolve()
        if base.resolve() not in path.parents:
            raise ValueError("Invalid filename.")
        if not path.exists():
            raise FileNotFoundError(image_id)
        return path

    def print_current(self, printer_name: str, image_id: str, options: PrintOptions) -> None:
        img = Image.open(self.image_path(image_id))
        self._print_images(printer_name, [img], options)

    def build_preview(self, image_id: str, options: PrintOptions) -> Image.Image:
        img = Image.open(self.image_path(image_id))
        return self._prepare_image(img, options)

    def print_all(self, printer_name: str, options: PrintOptions) -> None:
        images = [Image.open(self.image_path(item["id"])) for item in self.list_images()]
        if not images:
            raise RuntimeError("No images found.")
        self._print_images(printer_name, images, options)

    def print_text(
        self,
        printer_name: str,
        text: str,
        *,
        copies: int,
        encoding: str,
        left_margin_mm: int,
        top_margin_mm: int,
        line_spacing_mm: int,
        font_size: int,
    ) -> None:
        hdc = win32ui.CreateDC()
        hdc.CreatePrinterDC(printer_name)
        try:
            hdc.StartDoc("Text Print")
            for _ in range(max(1, copies)):
                hdc.StartPage()
                encoded = text.encode(encoding, errors="ignore").decode(encoding, errors="ignore")
                hfont = win32ui.CreateFont({"name": "Arial", "height": int(font_size), "weight": 400})
                hdc.SelectObject(hfont)
                text_x = self._mm_to_pixels(left_margin_mm)
                text_y = self._mm_to_pixels(top_margin_mm)
                line_gap = self._mm_to_pixels(line_spacing_mm)
                for line in encoded.splitlines():
                    hdc.TextOut(text_x, text_y, line)
                    text_y += int(font_size) + line_gap
                hdc.EndPage()
            hdc.EndDoc()
        finally:
            hdc.DeleteDC()

    def test_all_encodings(
        self,
        printer_name: str,
        text: str,
        *,
        encodings: list[str],
        left_margin_mm: int,
        top_margin_mm: int,
        line_spacing_mm: int,
        font_size: int,
    ) -> None:
        hdc = win32ui.CreateDC()
        hdc.CreatePrinterDC(printer_name)
        try:
            for encoding in encodings:
                hdc.StartDoc(f"Text Test ({encoding})")
                hdc.StartPage()
                encoded = text.encode(encoding, errors="ignore").decode(encoding, errors="ignore")
                hfont = win32ui.CreateFont({"name": "Arial", "height": int(font_size), "weight": 400})
                hdc.SelectObject(hfont)
                text_x = self._mm_to_pixels(left_margin_mm)
                text_y = self._mm_to_pixels(top_margin_mm)
                line_gap = self._mm_to_pixels(line_spacing_mm)
                frame = "*" * 35
                for line in (frame, f"☭ Кодировка: {encoding} ☭", frame):
                    hdc.TextOut(text_x, text_y, line)
                    text_y += int(font_size) + line_gap
                for line in encoded.splitlines():
                    hdc.TextOut(text_x, text_y, line)
                    text_y += int(font_size) + line_gap
                hdc.EndPage()
                hdc.EndDoc()
        finally:
            hdc.DeleteDC()

    def compare_encodings_one_page(
        self,
        printer_name: str,
        text: str,
        *,
        encodings: list[str],
        left_margin_mm: int,
        top_margin_mm: int,
        line_spacing_mm: int,
        font_size: int,
    ) -> None:
        hdc = win32ui.CreateDC()
        hdc.CreatePrinterDC(printer_name)
        try:
            hdc.StartDoc("Encoding Compare (One Page)")
            hdc.StartPage()
            hfont = win32ui.CreateFont({"name": "Arial", "height": int(font_size), "weight": 400})
            hdc.SelectObject(hfont)

            text_x = self._mm_to_pixels(left_margin_mm)
            text_y = self._mm_to_pixels(top_margin_mm)
            line_gap = self._mm_to_pixels(line_spacing_mm)
            page_height = hdc.GetDeviceCaps(10)  # VERTRES

            for encoding in encodings:
                title = f"=== Кодировка: {encoding} ==="
                hdc.TextOut(text_x, text_y, title)
                text_y += int(font_size) + line_gap

                encoded = text.encode(encoding, errors="ignore").decode(encoding, errors="ignore")
                for line in encoded.splitlines():
                    if text_y + int(font_size) >= page_height:
                        # Keep a single page as requested; stop once page is full.
                        hdc.TextOut(text_x, text_y, "...(дальше не поместилось на одну страницу)")
                        hdc.EndPage()
                        hdc.EndDoc()
                        return
                    hdc.TextOut(text_x, text_y, line)
                    text_y += int(font_size) + line_gap

                text_y += int(font_size)
                if text_y + int(font_size) >= page_height:
                    hdc.TextOut(text_x, text_y, "...(дальше не поместилось на одну страницу)")
                    hdc.EndPage()
                    hdc.EndDoc()
                    return

            hdc.EndPage()
            hdc.EndDoc()
        finally:
            hdc.DeleteDC()

    def _print_images(self, printer_name: str, images: list[Image.Image], options: PrintOptions) -> None:
        copies = max(1, int(options.copies))
        hdc = win32ui.CreateDC()
        hdc.CreatePrinterDC(printer_name)
        printer_size = hdc.GetDeviceCaps(8), hdc.GetDeviceCaps(10)
        try:
            hdc.StartDoc("Label Print")
            for img in images:
                for _ in range(copies):
                    hdc.StartPage()
                    out = self._prepare_image(img, options)
                    new_width, new_height = out.size
                    x_start = int((printer_size[0] - new_width) / 2)
                    y_start = int((printer_size[1] - new_height) / 2)
                    dib = ImageWin.Dib(out)
                    dib.draw(hdc.GetHandleOutput(), (x_start, y_start, x_start + new_width, y_start + new_height))
                    hdc.EndPage()
            hdc.EndDoc()
        finally:
            hdc.DeleteDC()

    def _prepare_image(self, img: Image.Image, options: PrintOptions) -> Image.Image:
        label_width_px = self._mm_to_pixels(options.label_width_mm)
        label_height_px = self._mm_to_pixels(options.label_height_mm)
        img_width, img_height = img.size
        aspect = img_width / img_height
        if (label_width_px / label_height_px) > aspect:
            new_height = label_height_px
            new_width = int(new_height * aspect)
        else:
            new_width = label_width_px
            new_height = int(new_width / aspect)
        out = img.resize((new_width, new_height), Image.LANCZOS)
        if options.dither_enabled:
            out = out.convert("L").point(lambda x: x * float(options.dither_level))
            out = ImageOps.grayscale(out).convert("1")
        return out.convert("RGB")

    @staticmethod
    def _mm_to_pixels(mm: int) -> int:
        return int(mm * 7.7)

    @staticmethod
    def _split_image_id(image_id: str) -> tuple[str, str]:
        if ":" not in image_id:
            # Backward compatibility for old clients: treat as uploaded file name.
            return "upload", image_id
        source, name = image_id.split(":", 1)
        if source not in {"default", "upload"} or not name:
            raise ValueError("Invalid image id.")
        return source, name
