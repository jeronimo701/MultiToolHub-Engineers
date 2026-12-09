# Сторонние компоненты

Собственные части приложения сохраняют условия LICENSE.txt и LICENSE-SCOPE.md. Библиотеки и runtime сохраняют собственные лицензии и уведомления; права на их использование и модификацию не ограничиваются авторской лицензией приложения.

В комплект входят Python 3.13.12, PyInstaller runtime, Flask/Werkzeug/Jinja2 и зависимости, Pillow, pypdfium2/PDFium, pySerial, pyStray, pyStrich, pywin32, PySide6/Qt и Shiboken. Версии пакетов из фактической среды сборки записаны в DEPENDENCIES-OBSERVED.json. Пути к этой среде подтверждаются Analysis TOC; локальные абсолютные пути в публикуемый отчёт не перенесены.

Доступные тексты уведомлений и лицензий из установленных пакетов сохранены в third-party-licenses/. Для Qt/PySide и pySerial сохранены дополнительные уведомления прежнего проекта. Qt/PySide используют динамические библиотеки. Для изменения библиотек клиент можно пересобрать из connect_app/main.py; содержимое onefile EXE доступно через средства PyInstaller.

Исходные проекты:

- Python: https://www.python.org/downloads/source/
- PyInstaller и исключение для bootloader: https://github.com/pyinstaller/pyinstaller
- Flask/Werkzeug/Jinja2: https://github.com/pallets
- Pillow: https://github.com/python-pillow/Pillow
- pyStrich: https://github.com/mmulqueen/pyStrich
- pySerial: https://github.com/pyserial/pyserial
- pyStray: https://github.com/moses-palmer/pystray
- pywin32: https://github.com/mhammond/pywin32
- pypdfium2 и источники сборок PDFium: https://github.com/pypdfium2-team/pypdfium2 ; https://pdfium.googlesource.com/pdfium/
- Qt 6.11.0: https://download.qt.io/archive/qt/6.11/6.11.0/submodules/
- PySide/Shiboken 6.11.0: https://code.qt.io/cgit/pyside/pyside-setup.git/tree/?h=v6.11.0 ; сведения о лицензировании: https://doc.qt.io/qtforpython-6/licenses.html
- Средства чтения архивов PyInstaller: https://pyinstaller.org/en/stable/advanced-topics.html#using-pyi-archive-viewer

Изменения сторонних библиотек в этой публикации не заявлены. Файлы Microsoft runtime сохраняют условия Microsoft. Изображения и значки не получают авторскую лицензию на код автоматически.
