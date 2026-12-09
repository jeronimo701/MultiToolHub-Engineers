# Jeronimo701 Connect

Утилита для поиска MultiTool Hub в локальной сети. Открывает выбранный Hub в браузере по умолчанию или в полноэкранном режиме kiosk через Edge или Chrome.

Установите зависимости из корня проекта после создания окружения по основному README:

    .\.venv\Scripts\python.exe -m pip install -r connect_app\requirements.txt
    .\.venv\Scripts\python.exe connect_app\main.py

Включите LAN на компьютере с Hub. Нажмите «Поиск», затем «Подключиться» на карточке нужного Hub. Поиск работает по UDP-порту 37021. Оба устройства должны быть в одной локальной сети.
