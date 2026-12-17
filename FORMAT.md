# Формат файлов макеток и схем (версия 2)

Две вещи хранятся отдельно:

* **макетка** — файл `*.board.json`: что и в какие отверстия вставлено, какие у неё выходы;
* **схема** — файл `*.schematic.json`: какие макетки (экземпляры) в неё входят, где они лежат
  на экране и какой выход какого экземпляра соединён с каким.

Одна и та же макетка может входить в схему много раз (P1, P2, P3 … из одного `pbit1.board.json`).
Правка файла макетки меняет все её экземпляры. ESP32 — это не особый блок, а деталь на своей
макетке (`esp32.board.json`), со своими выходами, и связывается с остальными так же, через связи.

Примеры: `examples/boards/*.board.json`, `examples/*.schematic.json` (свои файлы — в `projects/`, она не в git).

## Макетка: `*.board.json`

```jsonc
{
  "format": "pbit-board/2",
  "id": "pbit1",                       // без точек, пробелов, «:» и «/»
  "title": "Один p-бит: два усилителя и компаратор",
  "description": "подзаголовок листа сборки",
  "rows": 30,                          // размер: 30, 63 …
  "rails": true,                       // шины L+ L− R+ R−
  "split_rails": false,                // шины разрезаны посередине
  "parts": [ … ],
  "ports": [ … ],
  "notes": ["строки блока «Примечания» на листе сборки"]
}
```

### Отверстия

`a1 … j30` (столбец + ряд) и шины `L+N`, `L-N`, `R+N`, `R-N` (можно `L−5`). Слева направо:
`L+ L− a b c d e | f g h i j R+ R−`. Электрически `a–e` одного ряда — одна полоса, `f–j` — другая,
каждая шина — одна цепь (или две половины при `split_rails`).

### Детали (`parts[]`)

Общие поля: `id` (уникален в макетке), `kind`, необязательные `value`, `model`, `label` (подпись
на картинке), `color`, `sim` (параметры физики, см. ниже).

| kind | ножки | пример |
|---|---|---|
| `wire` | `pins: [a, b]` | `{"id":"J1","kind":"wire","pins":["L-9","a9"]}` |
| `resistor` | `pins: [a, b]` | `{"id":"R1","kind":"resistor","pins":["b1","b5"],"value":"100к"}` |
| `capacitor` | `pins: [a, b]` | `{"id":"C1","kind":"capacitor","pins":["c5","c8"],"value":"100н"}` |
| `diode`, `led` | `pins: [анод, катод]` | |
| `pot` | `pins: [край, движок, край]` | |
| `transistor` | `pins: {"C","B","E"}` или список C, B, E | `{"id":"Q1","kind":"transistor","pins":{"C":"d3","B":"d4","E":"d5"}}` |
| `dip` | `size`, `pin1` | `{"id":"U1","kind":"dip","size":8,"pin1":"e6","model":"LM358"}` |
| `source` | `pins: [плюс, минус]` | `{"id":"BAT","kind":"source","pins":["a19","b20"],"value":"9,3 В"}` |
| `esp32` | `preset`, `pin1`, `right_col` | `{"id":"ESP","kind":"esp32","preset":"esp32_devkit_30","pin1":"c3","right_col":"h"}` |
| `tag` | `at`, `text` (ничего не вставляет) | `{"id":"T1","kind":"tag","at":"e1","text":"+9,3 В"}` |

* `dip`: ножка 1 в `a–e` — выемка вверху, ножки 1…n/2 идут вниз, остальные — вверх по зеркальному
  столбцу (`e↔f`, `d↔g` …). Ножка 1 в `f–j` — корпус повёрнут на 180°.
* `esp32`: левые выводы пресета идут вниз от `pin1`, правые — в столбце `right_col` (по умолчанию
  зеркальный) с того же ряда. Пресеты: `esp32_devkit_30` (EN, IO36, IO39, IO34, IO35, IO32, IO33,
  IO25, IO26, IO27, IO14, IO12, IO13, GND, VIN | IO23, IO22, TX, RX, IO21, IO19, IO18, IO5, IO17,
  IO16, IO4, IO2, IO15, GND2, 3V3), `esp32_devkit_30w` — та же плата, но шире на 3 отверстия
  (правый ряд через 8 столбцов: вывод 1 в `b` → правые в `j`; подписи как на шелкографии: VP, VN,
  D34…D13, TX0/RX0, TX2/RX2) и `esp32_devkit_38`. Ширину своей платы задают `span` (столбцов
  между рядами) или прямо `right_col`, подписи — `labels` {имя: надпись}. Выводы `GND/GND2(/GND3)` соединены внутри.
  Свой набор выводов: поля `left`, `right`, `bus` у детали.

### Выходы (`ports[]`)

```jsonc
{"name": "OUT", "hole": "g17", "dir": "out", "control": true,
 "color": "#e76f51", "style": "tag", "label_side": "right", "note": "p-бит → GPIO34"}
```

* `name` — уникально в макетке; в схеме выход называется `Экземпляр.name` (`P1.OUT`).
* `dir`: `in`, `out`, `io`, `power`, `gnd` или пусто. Задаёт цвет по умолчанию
  (in бирюзовый, out оранжевый, io фиолетовый, power красный, gnd тёмный) и сторону в блоке
  (in/power/gnd — слева, остальные — справа). Выходы `gnd` по умолчанию считаются землёй (цепь 0).
* `control: true` — управляющий выход: он остаётся у экземпляра, свёрнутого в блок.
* `style`: `tag` (плашка с именем, по умолчанию) или `dot` (точка + имя мелко).
* `label_side`: `left` / `right` — куда вынести подпись; по умолчанию к центральной канавке,
  у столбцов a, b, i, j — наружу; выходы на шинах подписываются снаружи макетки.

### Ориентация (`orientation`)

`"orientation": 0 | 90 | 180 | 270` — поворот макетки по часовой (необязательно, по умолчанию 0).
Так макетка стоит в редакторе макетки и на листе сборки, и такой `rotation` получают новые
экземпляры на схеме. У уже стоящих экземпляров действует их собственный `rotation`.

### Блок на схеме (`block`)

Как макетка выглядит на схеме в видах «свёрнутая» и «упрощённая». Всё необязательно:

```jsonc
"block": {"shape": "chip", "width": 10, "fill": "#ffffff", "label": "p-бит, 1 канал",
          "sides": {"V9": "top", "GND": "bottom", "TH": "left", "OUT": "right"},
          "order": ["V9", "USB5V", "3V3"]}
```

* `shape`: `rect` (по умолчанию), `chip` (выемка сверху), `round`, `module` (тёмная шапка).
* `width` — ширина в шагах отверстий (4…60, по умолчанию 9); блок сам расширяется, если подписи не влезают.
* `sides` — сторона выхода: `left`, `right`, `top`, `bottom` или `auto` (in/power/gnd слева, остальные справа).
* `order` — порядок выходов на сторонах (сверху вниз / слева направо); неупомянутые идут следом.
* `label` — вторая строка блока вместо названия макетки.

### Варианты (`variants[]`)

Слегка изменённые копии макетки хранятся в её же файле и содержат только отличия:

```jsonc
"variants": [
  {"id": "soft", "title": "R14 = 4,7к, без C5",
   "parts": {"R14": {"id": "R14", "kind": "resistor", "pins": ["b10", "b14"], "value": "4,7к"},
             "C5": null},
   "ports": {}}
]
```

* `parts` / `ports` — словарь «id детали (имя выхода) → новый объект»; объект заменяет или
  добавляет деталь, `null` — удаляет её.
* Экземпляр в схеме выбирает вариант полем `"variant": "soft"`; без него — базовая макетка.
* Вариант можно «выделить в макетку» (`M.detach_variant`) — получится отдельный `*.board.json`,
  а сам вариант из исходного файла удаляется.

## Схема: `*.schematic.json`

```jsonc
{
  "format": "pbit-schematic/2",
  "name": "Два p-бита + ESP32",
  "instances": [
    {"id": "P1",  "board": "boards/pbit1.board.json", "position": [0, 0],   "rotation": 0, "view": "block"},
    {"id": "P2",  "board": "boards/pbit1.board.json", "position": [0, 260], "rotation": 0, "view": "block"},
    {"id": "ESP", "board": "boards/esp32.board.json", "position": [460, 0], "rotation": 0, "view": "full"}
  ],
  "links": [
    {"from": "P1.OUT", "to": "ESP.IO34"},
    {"name": "GND", "ends": ["ESP.GND", "P1.GND", "P2.GND"]}
  ],
  "ground": ["ESP.GND"]
}
```

* `board` — путь к файлу макетки **относительно файла схемы** (или сама макетка объектом).
* `position` — px на общем поле (шаг отверстий 18 px); `rotation` — 0/90/180/270 по часовой.
* `view` — вид экземпляра: `full` (полная) — макетка целиком; `block` (свёрнутая) — блок с
  управляющими и подключёнными выходами (если таких нет — со всеми); `simple` (упрощённая) —
  блок только с управляющими выходами (`control: true`), внизу — сколько выходов скрыто.
* `links` соединяют выходы экземпляров; один выход может быть в нескольких связях. Проводами они
  **не рисуются**: у каждого связанного выхода стоит плашка «⇄ ESP.IO34» с адресом партнёра
  (экземпляр + выход, поэтому одинаковые имена у разных экземпляров не путаются), а в редакторе
  наведение на выход подсвечивает его пару.
* Связь бывает **одиночной** `{"from", "to"}` и **множественной** `{"name", "ends": [...]}` —
  общая шина (земля, питание) из любого числа выходов. Рядом с выходом множественной связи
  пишется «⇄ GND (3)». При копировании экземпляра копия добавляется во все множественные связи
  оригинала, одиночные не переносятся (`M.copy_instance`).
* `variant` у экземпляра — id варианта его макетки (см. выше).
* `ground` — выходы, чья цепь считается землёй (цепь 0 в SPICE). Пусто — все выходы с `dir: "gnd"`.

## Параметры физики (для симуляции)

Поле `sim` (объект) разрешено у любой детали; переопределения для конкретного экземпляра —
`schematic.sim.parts["Экземпляр/Деталь"]`. Модель эти поля не трогает и передаёт насквозь
(`netlist()[“parts”][i]["sim"]`). Что внутри — решает модуль симуляции (`bbkit/sim/`).

## Python API (`tools/breadboard/bbkit`)

```python
from bbkit import model as M, render as R

s, boards, kind = M.load_any("examples/two_pbits.schematic.json")  # или *.board.json
# s — схема, boards — {ссылка из instance.board: макетка}, kind — "schematic" | "board"
# файл одной макетки превращается в схему из одного экземпляра (id = id макетки)

M.validate_schematic(s, boards)   # Report(errors, warnings); validate_board(board) — одна макетка
nl = M.netlist(s, boards)
nl["nets"]       # {"P1_OUT": ["P1:17R", "ESP:6L", …], "0": […]}; узел = "Экземпляр:полоса"
nl["hole_net"]   # {"P1:g17": "P1_OUT", …} — цепь каждого занятого отверстия
nl["parts"]      # [{"inst","board","id","kind","value","model","preset","sim","pins":[(ножка, цепь)]}]
M.to_spice(s, boards)             # текст SPICE

R.render_board_sheet(board)                       # лист сборки (4 панели + спецификация), SVG
R.render_schematic(s, boards, interactive=False)  # общий вид схемы, SVG
M.part_legs(part), M.strip_of(hole, board), M.links_of(s), M.find_instance(s, id), M.board_of(inst, boards)
M.normalize_board(d), M.normalize_schematic(d), M.single_board_schematic(board)
M.apply_variant(board, vid), M.variant_diff(base, eff), M.detach_variant(board, vid, new_id)
M.link_ends(link), M.is_multi(link), M.peer_labels(s), M.copy_instance(s, iid)  # board_of применяет instance.variant
```

Сервер (`bbkit/server.py`): `GET /api/library`, `GET /api/files`, `GET /api/file?path=`,
`POST /api/file {path, data}` (пути `@examples/…` — примеры, только чтение),
`POST /api/examples/copy {path, dir?}` (копия примера в папку проектов, без перезаписи), `POST /api/mkdir {path}`, `POST /api/rmdir {path}` (только пустую), `GET /api/files` → `{files, dirs}`, `POST /api/rename {from, to}` (переименование/перенос файла или папки без перезаписи; ссылки `instance.board` во всех схемах обновляются, ответ `{path, kind, updated: [схемы]}`), `POST /api/render {mode: schematic|board|sheet, schematic, boards | board}` (для `sheet`: `panels` = `classic` | `layers` (слой сборки на панель) | `layer:N` (N-й слой, собранные бледно) | `single`; `rotation` — по умолчанию `orientation` макетки; слои — `assembly_layers` в `/api/library`),
`POST /api/netlist`, `POST /api/spice`, `POST /api/validate` (тело `{schematic, boards}` или `{board}`).
Свои адреса: `server.register_get(prefix, fn)` / `server.register_post(prefix, fn)`.
CLI: `cli.build_parser()` возвращает argparse-парсер, к нему можно добавить подкоманды.
Редактор (`web/app.js`): состояние в `window.bb.st`, событие `bb:select` при выборе чего-либо.
