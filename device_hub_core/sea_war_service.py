from __future__ import annotations

import random
from dataclasses import dataclass
from threading import Lock

from PIL import Image, ImageDraw, ImageFont, ImageWin
import win32print
import win32ui


@dataclass
class SeaWarOptions:
    label_width_mm: int = 60
    label_height_mm: int = 30
    grid_size: int = 10
    is_check_label: bool = False
    ship_display_mode: str = "outline"  # outline | dithering


class SeaWarService:
    def __init__(self) -> None:
        self._dpi = 7.56
        self._ships: list[tuple[int, int, int, int]] = []
        self._occupied_cells: set[tuple[int, int]] = set()
        self._lock = Lock()

    def list_printers(self) -> list[str]:
        return [p[2] for p in win32print.EnumPrinters(win32print.PRINTER_ENUM_LOCAL | win32print.PRINTER_ENUM_CONNECTIONS)]

    def generate_ships(self, options: SeaWarOptions) -> None:
        with self._lock:
            self._generate_ships_no_lock(options)

    def preview(self, options: SeaWarOptions, *, show_ships: bool) -> Image.Image:
        with self._lock:
            if not self._ships:
                self._generate_ships_no_lock(options)
            return self._draw_grid_image(options, show_ships=show_ships).convert("RGB")

    def print_battlefield(self, printer_name: str, options: SeaWarOptions, *, regenerate_before_print: bool = True) -> None:
        if not printer_name:
            raise ValueError("Выберите принтер.")
        with self._lock:
            if regenerate_before_print or not self._ships:
                self._generate_ships_no_lock(options)
            image_clean = self._draw_grid_image(options, show_ships=False).convert("RGB")
            image_with_ships = self._draw_grid_image(options, show_ships=True).convert("RGB")

        self._print_image(printer_name, image_clean, "Поле противника без кораблей")
        self._print_image(printer_name, image_with_ships, "Поле противника с кораблями")

    def _label_size_px(self, options: SeaWarOptions) -> tuple[int, int]:
        if options.is_check_label:
            width = height = 78
        else:
            width = int(options.label_width_mm)
            height = int(options.label_height_mm)
        return int(width * self._dpi), int(height * self._dpi)

    def _cell_size_px(self, options: SeaWarOptions) -> int:
        width_px, height_px = self._label_size_px(options)
        return max(1, min(width_px, height_px) // max(6, min(10, int(options.grid_size))))

    def _generate_ships_no_lock(self, options: SeaWarOptions) -> None:
        self._ships = []
        self._occupied_cells = set()
        grid = max(6, min(10, int(options.grid_size)))
        cell_size = self._cell_size_px(options)
        ship_sizes = [4] + [3] * 2 + [2] * 3 + [1] * 4
        random.shuffle(ship_sizes)

        for size in ship_sizes:
            placed = False
            attempts = 0
            while not placed and attempts < 150:
                attempts += 1
                orientation = random.choice(["horizontal", "vertical"])
                x = random.randint(0, grid - (size if orientation == "horizontal" else 1))
                y = random.randint(0, grid - (size if orientation == "vertical" else 1))
                if self._can_place_ship(x, y, size, orientation):
                    self._place_ship(x, y, size, orientation, cell_size)
                    placed = True

    def _can_place_ship(self, x: int, y: int, size: int, orientation: str) -> bool:
        for i in range(size):
            cx = x + i if orientation == "horizontal" else x
            cy = y if orientation == "horizontal" else y + i
            if (cx, cy) in self._occupied_cells:
                return False
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    if (cx + dx, cy + dy) in self._occupied_cells:
                        return False
        return True

    def _place_ship(self, x: int, y: int, size: int, orientation: str, cell_size: int) -> None:
        for i in range(size):
            cx = x + i if orientation == "horizontal" else x
            cy = y if orientation == "horizontal" else y + i
            self._occupied_cells.add((cx, cy))
        if orientation == "horizontal":
            rect = (x * cell_size, y * cell_size, (x + size) * cell_size, (y + 1) * cell_size)
        else:
            rect = (x * cell_size, y * cell_size, (x + 1) * cell_size, (y + size) * cell_size)
        self._ships.append(rect)

    def _draw_grid_image(self, options: SeaWarOptions, *, show_ships: bool) -> Image.Image:
        width_px, height_px = self._label_size_px(options)
        grid = max(6, min(10, int(options.grid_size)))
        cell_size = self._cell_size_px(options)
        image = Image.new("RGB", (width_px, height_px), "white")
        draw = ImageDraw.Draw(image)

        padding = int(1 * self._dpi)
        start_x = (width_px - grid * cell_size) // 2 + padding
        start_y = (height_px - grid * cell_size) // 2 + padding

        font_size = max(10, int(cell_size * 0.32))
        try:
            font = ImageFont.truetype("arial.ttf", font_size)
        except Exception:
            font = ImageFont.load_default()
        letters = ["А", "Б", "В", "Г", "Д", "Е", "Ж", "З", "И", "К"]

        for i in range(grid):
            for j in range(grid):
                x0 = start_x + i * cell_size
                y0 = start_y + j * cell_size
                x1 = x0 + cell_size
                y1 = y0 + cell_size
                draw.rectangle([x0, y0, x1, y1], outline="black")
                label = f"{letters[i]}{j + 1}"
                draw.text((x0 + cell_size // 2, y0 + cell_size // 2), label, fill="black", font=font, anchor="mm")

        if show_ships:
            mode = options.ship_display_mode if options.ship_display_mode in {"outline", "dithering"} else "outline"
            for ship in self._ships:
                x0, y0, x1, y1 = ship
                x0 += start_x
                y0 += start_y
                x1 += start_x
                y1 += start_y
                if mode == "dithering":
                    self._draw_dithering(draw, x0, y0, x1, y1)
                else:
                    self._draw_outline(draw, x0, y0, x1, y1)

        return image

    @staticmethod
    def _draw_dithering(draw: ImageDraw.ImageDraw, x0: int, y0: int, x1: int, y1: int) -> None:
        pattern = 5
        for i in range(int(x0), int(x1), pattern):
            for j in range(int(y0), int(y1), pattern):
                if (i // pattern + j // pattern) % 2 == 0:
                    draw.rectangle([i, j, i + pattern, j + pattern], fill="lightblue", outline="black")

    @staticmethod
    def _draw_outline(draw: ImageDraw.ImageDraw, x0: int, y0: int, x1: int, y1: int) -> None:
        width = 3
        draw.rectangle([x0 + width / 2, y0 + width / 2, x1 - width / 2, y1 - width / 2], outline="black", width=width)

    @staticmethod
    def _print_image(printer_name: str, image: Image.Image, doc_name: str) -> None:
        hdc = win32ui.CreateDC()
        hdc.CreatePrinterDC(printer_name)
        try:
            printer_size = hdc.GetDeviceCaps(8), hdc.GetDeviceCaps(10)
            img_w, img_h = image.size
            x0 = max(0, int((printer_size[0] - img_w) / 2))
            y0 = max(0, int((printer_size[1] - img_h) / 2))
            dib = ImageWin.Dib(image)
            hdc.StartDoc(doc_name)
            hdc.StartPage()
            dib.draw(hdc.GetHandleOutput(), (x0, y0, x0 + img_w, y0 + img_h))
            hdc.EndPage()
            hdc.EndDoc()
        finally:
            hdc.DeleteDC()
