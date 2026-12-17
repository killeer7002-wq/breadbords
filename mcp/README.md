# MCP-сервер макеток: нейросеть собирает и правит макетки

Часть репозитория макеток: сервер живёт рядом с `bbkit` и меняется вместе с форматом.

Сервер даёт модели (Claude Code, Claude Desktop и любому клиенту MCP) инструменты для работы с
файлами редактора макеток (папка выше, `tools/breadboard`): создать макетку, расставить детали по отверстиям, назначить
выходы, собрать схему из экземпляров макеток и связать их выходы, проверить, посчитать цепи и SPICE,
нарисовать лист сборки. Формат файлов — [`../FORMAT.md`](../FORMAT.md) (`pbit-board/2`,
`pbit-schematic/2`); вся логика берётся из `bbkit`, так что сервер видит файлы ровно как редактор.

Нужен только Python 3.10+, сторонних пакетов нет. Сервер работает по stdio, в сеть не ходит и
пишет файлы только внутри папки проектов (по умолчанию `tools/breadboard/projects`).

## Подключение

### Claude Code

Из корня репозитория (`~/p-bit`):

```bash
claude mcp add breadboard -- python3 /home/egor/p-bit/tools/breadboard/mcp/server.py
```

Чтобы сервер был виден всем, кто открывает репозиторий, добавьте `--scope project` — команда
запишет `.mcp.json` в корень. Можно и руками, тот же `.mcp.json`:

```json
{
  "mcpServers": {
    "breadboard": {
      "command": "python3",
      "args": ["tools/breadboard/mcp/server.py"]
    }
  }
}
```

Проверка: `claude mcp list` или `/mcp` внутри Claude Code — должен быть `breadboard` и 33 инструмента `bb_*`.

### Claude Desktop

Настройки → Developer → Edit Config (на Linux это `~/.config/Claude/claude_desktop_config.json`,
на macOS `~/Library/Application Support/Claude/claude_desktop_config.json`), добавить:

```json
{
  "mcpServers": {
    "breadboard": {
      "command": "python3",
      "args": ["/home/egor/p-bit/tools/breadboard/mcp/server.py"]
    }
  }
}
```

и перезапустить приложение. Путь должен быть абсолютным.

### Параметры

```
python3 tools/breadboard/mcp/server.py [--dir ПАПКА_ПРОЕКТОВ] [--bb-home ПУТЬ/К/tools/breadboard]
```

То же через переменные `BB_PROJECTS` и `BB_HOME` (в конфиге клиента — поле `"env"`).

## Что попросить

> Сделай макетку boards/rc_test: 30 рядов, LM358 с ножкой 1 в e5, делитель 10к/10к с шины L+ на
> неинвертирующий вход, выход усилителя выведи выходом OUT (out, управляющий). Потом добавь её
> в схему test.schematic.json вместе с boards/esp32 и свяжи OUT с ESP.IO34, землю с ESP.GND.
> Проверь и покажи лист сборки. Потом сделай вариант soft с R1 = 1М и поставь его экземпляром P2.

Модель сама прочитает `bb_guide`, поставит детали, посмотрит `bb_board_map`, проверит `bb_validate` и
нарисует SVG. Если редактор открыт в браузере, после правок откройте файл в нём заново.

## Инструменты

| инструмент | что делает |
|---|---|
| `bb_guide` | справка: раскладка отверстий, виды деталей и ножки, выводы ESP32, выходы, связи |
| `bb_list_files`, `bb_get` | файлы папки проектов; содержимое файла + проверка |
| `bb_board_map` | текстовая карта макетки: что в каком отверстии, цепь каждой полосы, выходы и их связи |
| `bb_validate`, `bb_inspect_net` | проверка; кто сидит в цепи (по имени цепи или отверстию) |
| `bb_netlist` | цепи в JSON или SPICE |
| `bb_render` | SVG листа сборки макетки, вида схемы или блока (`block`); `preview=true` — ещё PNG для модели |
| `bb_create_board`, `bb_update_board` | файл макетки и его поля |
| `bb_add_parts`, `bb_update_part`, `bb_remove_parts` | детали (пачкой, id выдаются сами) |
| `bb_set_block` | как макетка выглядит блоком на схеме (форма, ширина, стороны выходов) |
| `bb_set_port`, `bb_remove_port` | выходы; переименование и удаление чинят связи во всех схемах |
| `bb_create_schematic`, `bb_set_schematic` | файл схемы, название, земля |
| `bb_add_instance`, `bb_update_instance`, `bb_remove_instance` | экземпляры макеток в схеме (с вариантом) |
| `bb_copy_instance` | копия экземпляра; входит во все множественные связи оригинала |
| `bb_connect`, `bb_disconnect` | связи: одиночные (from/to) и множественные шины (name + ends) |
| `bb_set_variant`, `bb_remove_variant`, `bb_detach_variant` | варианты макетки (только отличия); выделить вариант в свой файл |
| `bb_copy_example` | скопировать пример `@examples/…` в проекты (примеры читаются всеми инструментами, но не правятся) |
| `bb_rename`, `bb_mkdir`, `bb_rmdir` | переименовать/перенести файл или папку (ссылки в схемах обновляются); создать папку; удалить пустую |
| `bb_save_file` | записать файл целиком (крупные правки) |
| `bb_undo` | откатить последнюю правку файла (в пределах сессии сервера) |

Правка, после которой появляются новые ошибки проверки (ножка вне макетки, связь на несуществующий
выход…), не сохраняется, а модель получает список ошибок; `force=true` сохраняет всё равно.
Предупреждения (две ножки в отверстии, деталь закорочена) не мешают, но возвращаются в ответе.

PNG для `preview` делается через `cairosvg` (`pip install cairosvg`) или `rsvg-convert`
(`sudo apt install librsvg2-bin`). Без них `bb_render` пишет только SVG.

## Устройство

```
tools/breadboard/mcp/
├── server.py          запуск (stdio)
├── bbmcp/protocol.py  JSON-RPC/MCP без сторонних пакетов: initialize, tools/list, tools/call
├── bbmcp/tools.py     инструменты поверх tools/breadboard/bbkit
└── tests/             python3 -m unittest discover -s tools/breadboard/mcp/tests
                       (примеры берутся из ../examples)
```

Новые поля формата (например, `sim` у деталей) сервер пропускает как есть: `bb_add_parts` и
`bb_update_part` принимают любые поля детали.
