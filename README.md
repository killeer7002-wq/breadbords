# Макетки p-bit: файлы макеток, схемы, SVG для сборки, редактор на localhost

* **Макетка** — отдельный файл `*.board.json`: детали в отверстиях и именованные выходы (точка или
  плашка с именем и цветом; управляющие выходы помечаются).
* **Схема** — файл `*.schematic.json`: экземпляры макеток из файлов (одну макетку можно поставить
  много раз: P1, P2 …) и связи между их выходами. ESP32 стоит на своей макетке и связывается
  так же, через выходы. Связи не рисуются проводами: у выхода пишется, куда он подключён
  (`⇄ ESP.IO34`), а в редакторе наведение на выход подсвечивает его пару.
* Экземпляр в схеме можно **свернуть в блок** с управляющими и подключёнными выходами.
* **Лист сборки** макетки в SVG в стиле `materials/Схемы.sec/pbit2_layout.png`: 4 панели
  (микросхемы и провода → резисторы → конденсаторы → всё вместе) и спецификация.
* Нетлист с учётом полос, проводов и связей и **SPICE** для ngspice/LTspice.

Подробный формат и Python API: [FORMAT.md](FORMAT.md). Нужен только Python 3.10+, сторонних пакетов нет.

## Запуск

```bash
cd ~/p-bit
python3 tools/breadboard/bb.py serve --open              # редактор: http://127.0.0.1:8765
python3 tools/breadboard/bb.py serve --dir ДРУГАЯ/ПАПКА  # своя папка проектов

python3 tools/breadboard/bb.py render tools/breadboard/projects/boards/pbit2.board.json -o pbit2.svg   # лист сборки
python3 tools/breadboard/bb.py render tools/breadboard/projects/two_pbits.schematic.json              # вид схемы
python3 tools/breadboard/bb.py render tools/breadboard/projects/two_pbits.schematic.json --instance P1  # лист макетки P1
python3 tools/breadboard/bb.py render tools/breadboard/projects/two_pbits.schematic.json --all -o out/  # всё сразу
python3 tools/breadboard/bb.py validate tools/breadboard/projects/pbit2.schematic.json
python3 tools/breadboard/bb.py netlist  tools/breadboard/projects/pbit2.schematic.json --spice -o pbit2.cir
python3 -m unittest discover -s tools/breadboard/tests
```

## Примеры (`projects/`)

| файл | что это |
|---|---|
| `boards/pbit2.board.json` | «Два p-бита на одной макетке» из `pbit2_layout.png`: все 54 детали, выходы OUT1/TH1/OUT2/TH2 управляющие |
| `boards/pbit1.board.json` | однобитная схема из `pbit_layout.png` |
| `boards/esp32.board.json` | ESP32 DevKit на своей макетке + источник 9,3 В; выходы IO34, IO35, IO25, IO26, GND, 5V, 3V3, V9 |
| `pbit2.schematic.json` | pbit2 + ESP32, обе макетки целиком |
| `two_pbits.schematic.json` | два экземпляра pbit1 (блоками) + ESP32 |

## Редактор

* **Слева** — файлы папки проектов (схемы и макетки). Клик открывает файл; «+ в схему» у макетки
  добавляет её экземпляр в открытую схему. Ниже — экземпляры, связи («Соединить кликами» или два
  списка и «+»), выбор земли.
* **Схема**: перетаскивайте экземпляры за фон, R — поворот, в свойствах — вид «целиком / блок»,
  id, список выходов с тем, куда они подключены. Наведение на выход подсвечивает его пару,
  клик по выходу показывает его связи и даёт добавить новую. Двойной клик по экземпляру
  открывает его макетку.
* **Макетка**: детали ставятся кликами по отверстиям (выберите вид в палитре; у DIP и ESP32 —
  только вывод 1; у транзистора по порядку C, B, E; Esc — закончить). Выходы: имя → «+ выход» →
  клик по отверстию; дальше направление, цвет, точка/плашка, сторона подписи, «упр.», примечание.
  «⇩ SVG для сборки» — лист в стиле pbit2_layout.png.
* «Сохранить» (Ctrl+S) пишет схему и все изменённые файлы макеток. Ctrl+Z/Ctrl+Y — отмена/повтор.
  Клик по отверстию подсвечивает его цепь. Внизу справа — ошибки и предупреждения проверки.

## Устройство

```
tools/breadboard/
├── bb.py            запуск: serve / render / validate / netlist
├── FORMAT.md        формат файлов и API для других модулей
├── bbkit/
│   ├── model.py     формат, проверка, геометрия отверстий, нетлист, SPICE, чтение файлов
│   ├── render.py    SVG: лист сборки, схема (макетки целиком и блоки)
│   ├── server.py    http.server: статика + /api/*, точки расширения register_get/register_post
│   └── cli.py
├── web/             index.html, app.js, style.css (без сборки и внешних библиотек)
├── projects/        примеры: boards/*.board.json, *.schematic.json
└── tests/
```
