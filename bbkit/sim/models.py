"""Параметры физических моделей элементов: описание, значения по умолчанию, готовые модели.

Откуда берётся значение параметра (каждый следующий источник перекрывает предыдущий):

1. умолчание вида детали (PARAMS[kind]);
2. готовая модель по полю ``model`` (MODELS[kind]["2N3904"], «LM358» …);
3. номинал из поля ``value`` (сопротивление, ёмкость, напряжение источника);
4. ``sim`` самой детали в файле макетки (``{"bv": 7.4}``) — для всех экземпляров этой макетки;
5. ``sim.parts["Экземпляр/Деталь"]`` в файле схемы — только для этого экземпляра.

Если в ``sim`` проекта включено ``mismatch``, к номиналам добавляется разброс: каждому экземпляру
свой, но повторяемый (зависит от seed и имени детали), величина — параметры ``*_tol``/``*_sigma``.
"""
from __future__ import annotations

import hashlib
import math

from .units import parse_value


def P(key, title, unit="", default=0.0, lo=None, hi=None, kind="float", help="", choices=None):
    d = {"key": key, "title": title, "unit": unit, "default": default, "kind": kind, "help": help}
    if lo is not None:
        d["min"] = lo
    if hi is not None:
        d["max"] = hi
    if choices:
        d["choices"] = choices
    return d


# ---------------------------------------------------------------- проект целиком

PROJECT_PARAMS = [
    P("dt_us", "Шаг интегрирования", "мкс", 0.5, 0.01, 50,
      help="Меньше — точнее быстрые фронты, медленнее счёт. 0,5 мкс хватает для LM358."),
    P("idle_dt_us", "Шаг в паузах виртуального стенда", "мкс", 20, 1, 500,
      help="Пока программа на компьютере думает или спит, схема досчитывается крупным шагом без шума."),
    P("idle_max_ms", "Предел паузы", "мс", 100, 0, 10000,
      help="Пауза между командами длиннее этого считается за столько (схема уже успокоилась)."),
    P("temp_c", "Температура", "°C", 25, -40, 125, help="Для теплового шума резисторов."),
    P("thermal_noise", "Тепловой шум резисторов", "", True, kind="bool"),
    P("seed", "Семя генератора случайных чисел", "", 1, 0, 2**31 - 1, kind="int"),
    P("mismatch", "Разброс деталей между экземплярами", "", False, kind="bool",
      help="Каждому резистору, конденсатору, транзистору и ОУ свой случайный, но повторяемый сдвиг."),
]

# ---------------------------------------------------------------- виды деталей

PARAMS: dict[str, list[dict]] = {
    "resistor": [
        P("R", "Сопротивление", "Ом", 10e3, 1e-3, 1e12, help="По умолчанию из номинала детали."),
        P("tol_pct", "Допуск (для разброса)", "%", 5, 0, 50),
        P("noise", "Тепловой шум", "", True, kind="bool"),
    ],
    "capacitor": [
        P("C", "Ёмкость", "Ф", 100e-9, 1e-15, 10, help="По умолчанию из номинала детали."),
        P("tol_pct", "Допуск (для разброса)", "%", 10, 0, 80),
        P("leak_mohm", "Утечка (0 — нет)", "МОм", 0, 0, 1e6),
    ],
    "pot": [
        P("R", "Полное сопротивление", "Ом", 10e3, 1, 1e9),
        P("pos", "Положение движка", "0…1", 0.5, 0, 1),
        P("tol_pct", "Допуск (для разброса)", "%", 10, 0, 50),
    ],
    "diode": [
        P("vf", "Прямое напряжение (излом)", "В", 0.62, 0, 5),
        P("ron", "Сопротивление в прямом направлении", "Ом", 6, 0.01, 1e6),
        P("bv", "Напряжение пробоя", "В", 100, 0.5, 10000),
        P("rz", "Дифф. сопротивление пробоя", "Ом", 10, 0.01, 1e7),
        P("noise_uV", "Шум пробоя (плотность)", "мкВ/√Гц", 0.0, 0, 1e4,
          help="Белый шум напряжения на переходе, пока он в пробое (лавинный/зенеровский)."),
    ],
    "led": [
        P("vf", "Прямое напряжение", "В", 1.9, 0, 5),
        P("ron", "Сопротивление в прямом направлении", "Ом", 15, 0.01, 1e6),
        P("bv", "Напряжение пробоя", "В", 5, 0.5, 1000),
        P("rz", "Дифф. сопротивление пробоя", "Ом", 100, 0.01, 1e7),
        P("noise_uV", "Шум пробоя (плотность)", "мкВ/√Гц", 0.0, 0, 1e4),
    ],
    "transistor": [
        P("type", "Тип", "", "npn", kind="choice", choices=["npn", "pnp"]),
        P("beta", "Усиление по току βF", "", 200, 1, 5000),
        P("beta_r", "Инверсное усиление βR", "", 2, 0.01, 100),
        P("vbe", "Напряжение открывания Б–Э", "В", 0.65, 0, 2),
        P("re", "Внутреннее сопротивление (≈1/gm)", "Ом", 25, 0.1, 1e5,
          help="Наклон кусочно-линейной модели: Iк ≈ (Uбэ − vbe)/re."),
        P("bv_ebo", "Пробой Э–Б (обратный)", "В", 7.2, 0.5, 100,
          help="На этом пробое работает шумящий p-бит: эмиттер под плюсом, база на земле."),
        P("rz_eb", "Дифф. сопротивление пробоя Э–Б", "Ом", 1500, 1, 1e7),
        P("noise_uV", "Лавинный шум пробоя Э–Б", "мкВ/√Гц", 4.2, 0, 1e4,
          help="Плотность белого шума напряжения на переходе в пробое. Задаёт ширину сигмоиды V_T."),
        P("rtn_uA", "Микроплазма: ступенька тока", "мкА", 0.0, 0, 1e4,
          help="Случайный телеграфный шум пробоя (0 — нет). Даёт негауссовы выбросы."),
        P("rtn_rate_khz", "Микроплазма: частота переключений", "кГц", 10, 0.001, 1e4),
        P("bv_cbo", "Пробой К–Б", "В", 60, 1, 2000),
        P("bv_sigma_mV", "Разброс пробоя Э–Б (для разброса)", "мВ", 150, 0, 5000),
    ],
    "opamp": [  # один канал микросхемы; у DIP параметры общие для всех каналов
        P("a0_db", "Усиление без ОС", "дБ", 100, 20, 160),
        P("gbw_mhz", "Частота единичного усиления", "МГц", 0.7, 1e-4, 1000),
        P("sr_v_us", "Скорость нарастания", "В/мкс", 0.3, 1e-4, 1e4),
        P("vos_mv", "Смещение нуля", "мВ", 0.0, -100, 100),
        P("vos_sigma_mv", "Разброс смещения (для разброса)", "мВ", 2.0, 0, 100),
        P("voh_drop", "Выход не доходит до V+ на", "В", 1.5, 0, 5),
        P("vol", "Выход не доходит до V− на", "В", 0.02, 0, 5),
        P("rout", "Выходное сопротивление", "Ом", 50, 0.01, 1e6),
        P("en_nv", "Шум входа", "нВ/√Гц", 40, 0, 1e5),
        P("open_collector", "Открытый коллектор (компаратор)", "", False, kind="bool"),
    ],
    "esp32": [
        P("dac_lsb_mv", "Шаг ЦАП", "мВ/код", 12.94, 1, 50, help="Напряжение ЦАП = смещение + код·шаг."),
        P("dac_offset_mv", "Смещение ЦАП", "мВ", 0.0, -500, 500),
        P("dac_inl_mv", "Нелинейность ЦАП (амплитуда)", "мВ", 3.0, 0, 100,
          help="Случайная, но постоянная ошибка каждого кода (своя у каждого вывода)."),
        P("dac_rout", "Выходное сопротивление ЦАП", "Ом", 300, 0.1, 1e6),
        P("dac_noise_uV", "Шум ЦАП (плотность)", "мкВ/√Гц", 5.0, 0, 1e4),
        P("gpio_vth", "Порог входа GPIO", "В", 1.3, 0.1, 3.3,
          help="Реальный порог ESP32 около 1,2–1,5 В; по документации гарантирован только при 2,5 В."),
        P("gpio_hyst", "Гистерезис входа GPIO", "В", 0.1, 0, 1),
        P("gpio_cin_pf", "Ёмкость входа GPIO", "пФ", 5, 0, 1000),
        P("adc_noise_mv", "Шум АЦП на отсчёт", "мВ", 3.0, 0, 100),
        P("adc_gain", "Ошибка усиления АЦП", "", 1.0, 0.5, 1.5),
        P("adc_offset_mv", "Смещение АЦП", "мВ", 0.0, -200, 200),
        P("v3v3", "Напряжение 3V3", "В", 3.3, 0, 5),
        P("r3v3", "Выходное сопротивление 3V3", "Ом", 0.2, 0.001, 1e3),
        P("vin", "Напряжение на VIN/5V от USB", "В", 4.7, 0, 15),
        P("rvin", "Выходное сопротивление VIN", "Ом", 0.5, 0.001, 1e3),
        P("loop_ns", "Период опроса при dt=0", "нс", 60, 4, 10000,
          help="Сколько длится один шаг цикла meas/cap без ожидания."),
        P("capmax", "Предел отсчётов cap", "", 440000, 1000, 10_000_000, kind="int"),
        P("fw_dac_a", "Прошивка bench: ЦАП канала A", "GPIO", 25, 0, 39, kind="int"),
        P("fw_dac_b", "Прошивка bench: ЦАП канала B", "GPIO", 26, 0, 39, kind="int"),
        P("fw_out_a", "Прошивка bench: вход канала A", "GPIO", 34, 0, 39, kind="int"),
        P("fw_out_b", "Прошивка bench: вход канала B", "GPIO", 35, 0, 39, kind="int"),
    ],
    "source": [
        P("V", "Напряжение", "В", 9.3, -1000, 1000, help="По умолчанию из номинала детали."),
        P("rout", "Внутреннее сопротивление", "Ом", 0.05, 1e-4, 1e6),
        P("ripple_mv", "Пульсации (амплитуда)", "мВ", 0.0, 0, 1e4),
        P("ripple_hz", "Частота пульсаций", "Гц", 100, 0.01, 1e7),
        P("noise_uV", "Шум (плотность)", "мкВ/√Гц", 0.0, 0, 1e5),
    ],
    "wire": [],
    "tag": [],
}

# ---------------------------------------------------------------- готовые модели

MODELS: dict[str, dict[str, dict]] = {
    "transistor": {
        "2N3904": {"type": "npn", "beta": 200, "bv_ebo": 7.2, "bv_cbo": 60},
        "2N2222": {"type": "npn", "beta": 150, "bv_ebo": 6.5, "bv_cbo": 75},
        "BC547": {"type": "npn", "beta": 300, "bv_ebo": 6.2, "bv_cbo": 50},
        "КТ315": {"type": "npn", "beta": 100, "bv_ebo": 6.0, "bv_cbo": 25},
        "KT315": {"type": "npn", "beta": 100, "bv_ebo": 6.0, "bv_cbo": 25},
        "2N3906": {"type": "pnp", "beta": 200, "bv_ebo": 6.5, "bv_cbo": 40},
        "BC557": {"type": "pnp", "beta": 250, "bv_ebo": 6.0, "bv_cbo": 50},
    },
    "diode": {
        "1N4148": {"vf": 0.62, "ron": 6, "bv": 100, "rz": 10},
        "1N4007": {"vf": 0.7, "ron": 0.05, "bv": 1000, "rz": 10},
        "1N5819": {"vf": 0.3, "ron": 0.05, "bv": 40, "rz": 10},
        "BZX55C5V1": {"vf": 0.7, "ron": 1, "bv": 5.1, "rz": 30, "noise_uV": 0.5},
        "BZX55C6V2": {"vf": 0.7, "ron": 1, "bv": 6.2, "rz": 10, "noise_uV": 1.0},
    },
    "led": {
        "red": {"vf": 1.8}, "красный": {"vf": 1.8},
        "green": {"vf": 2.1}, "зелёный": {"vf": 2.1}, "зеленый": {"vf": 2.1},
        "yellow": {"vf": 2.0}, "жёлтый": {"vf": 2.0},
        "blue": {"vf": 2.9}, "синий": {"vf": 2.9}, "white": {"vf": 2.9}, "белый": {"vf": 2.9},
    },
    "opamp": {
        "LM358": {}, "LM2904": {}, "LM324": {},
        "TL072": {"gbw_mhz": 3, "sr_v_us": 13, "vol": 1.5, "voh_drop": 1.5, "en_nv": 18, "a0_db": 106},
        "TL082": {"gbw_mhz": 3, "sr_v_us": 13, "vol": 1.5, "voh_drop": 1.5, "en_nv": 18, "a0_db": 106},
        "TL074": {"gbw_mhz": 3, "sr_v_us": 13, "vol": 1.5, "voh_drop": 1.5, "en_nv": 18, "a0_db": 106},
        "NE5532": {"gbw_mhz": 10, "sr_v_us": 9, "vol": 1.0, "voh_drop": 1.0, "en_nv": 5, "a0_db": 100},
        "MCP6002": {"gbw_mhz": 1, "sr_v_us": 0.6, "vol": 0.025, "voh_drop": 0.025, "en_nv": 28, "a0_db": 112},
        "LM741": {"gbw_mhz": 1, "sr_v_us": 0.5, "vol": 1.0, "voh_drop": 1.0, "en_nv": 20, "a0_db": 106},
        "TL071": {"gbw_mhz": 3, "sr_v_us": 13, "vol": 1.5, "voh_drop": 1.5, "en_nv": 18, "a0_db": 106},
        "LM393": {"open_collector": True, "gbw_mhz": 50, "sr_v_us": 20, "a0_db": 106, "en_nv": 0},
        "LM339": {"open_collector": True, "gbw_mhz": 50, "sr_v_us": 20, "a0_db": 106, "en_nv": 0},
    },
}

# Разводка выводов DIP: каналы (выход, −вход, +вход), питание V+, V−
DIP_PINOUTS = {
    "dual": {"size": 8, "ch": [(1, 2, 3), (7, 6, 5)], "vcc": 8, "vee": 4},
    "quad": {"size": 14, "ch": [(1, 2, 3), (7, 6, 5), (8, 9, 10), (14, 13, 12)], "vcc": 4, "vee": 11},
    "single": {"size": 8, "ch": [(6, 2, 3)], "vcc": 7, "vee": 4},
    "quad339": {"size": 14, "ch": [(2, 4, 5), (1, 6, 7), (14, 8, 9), (13, 10, 11)], "vcc": 3, "vee": 12},
}
DIP_LAYOUT = {
    "LM358": "dual", "LM2904": "dual", "TL072": "dual", "TL082": "dual", "NE5532": "dual",
    "MCP6002": "dual", "LM393": "dual", "LM324": "quad", "TL074": "quad", "LM741": "single",
    "TL071": "single", "LM339": "quad339",
}

# Какие параметры берутся из номинала (value) детали
VALUE_PARAM = {"resistor": "R", "capacitor": "C", "pot": "R", "source": "V"}

# Параметры, к которым применяется разброс: (параметр, параметр-величина, вид: rel %/abs)
MISMATCH = {
    "resistor": [("R", "tol_pct", "rel")],
    "capacitor": [("C", "tol_pct", "rel")],
    "pot": [("R", "tol_pct", "rel")],
    "transistor": [("bv_ebo", "bv_sigma_mV", "abs_mV")],
    "opamp": [("vos_mv", "vos_sigma_mv", "abs")],
}


def model_kind(kind: str, model: str = "") -> str:
    """Вид физической модели детали: DIP с известной моделью ОУ → «opamp»."""
    if kind == "dip":
        return "opamp" if dip_layout(model) else "dip"
    if kind in ("module",):
        return "module"
    return kind


def dip_layout(model: str) -> str | None:
    m = (model or "").upper().replace(" ", "")
    for name, lay in DIP_LAYOUT.items():
        if m.startswith(name):
            return lay
    return None


def find_model(mkind: str, model: str) -> dict:
    lib = MODELS.get(mkind, {})
    if not model:
        return {}
    if model in lib:
        return lib[model]
    up = model.upper().replace(" ", "")
    for name, d in lib.items():
        if up.startswith(name.upper()):
            return d
    return {}


def defaults(mkind: str) -> dict:
    return {p["key"]: p["default"] for p in PARAMS.get(mkind, [])}


def project_params(sim: dict | None) -> dict:
    out = {p["key"]: p["default"] for p in PROJECT_PARAMS}
    for k, v in (sim or {}).items():
        if k in out:
            out[k] = _coerce(v, next(p for p in PROJECT_PARAMS if p["key"] == k))
    return out


def _coerce(v, spec):
    kind = spec.get("kind", "float")
    if kind == "bool":
        if isinstance(v, str):
            return v.strip().lower() in ("1", "true", "да", "yes", "on")
        return bool(v)
    if kind == "int":
        return int(float(v))
    if kind == "choice":
        return str(v)
    x = parse_value(v)
    if x is None:
        return spec["default"]
    return float(x)


def resolve(mkind: str, model: str = "", value=None, *overrides: dict | None) -> dict:
    """Итоговые параметры детали: умолчания ← модель ← номинал ← overrides по порядку."""
    specs = {p["key"]: p for p in PARAMS.get(mkind, [])}
    out = defaults(mkind)
    out.update(find_model(mkind, model))
    vk = VALUE_PARAM.get(mkind)
    if vk and value not in (None, ""):
        x = parse_value(value)
        if x is not None:
            out[vk] = x
    for ov in overrides:
        for k, v in (ov or {}).items():
            if k in specs:
                out[k] = _coerce(v, specs[k])
    return out


def _hash_normal(seed: int, key: str) -> float:
    """Повторяемое N(0,1) по строке: одно и то же для одной детали при одном seed."""
    h = hashlib.sha256(f"{seed}:{key}".encode()).digest()
    u1 = (int.from_bytes(h[:8], "little") + 0.5) / 2**64
    u2 = (int.from_bytes(h[8:16], "little") + 0.5) / 2**64
    return math.sqrt(-2 * math.log(u1)) * math.cos(2 * math.pi * u2)


def apply_mismatch(mkind: str, params: dict, key: str, seed: int) -> dict:
    """Сдвигает номиналы на случайную (повторяемую) величину. Возвращает новый словарь."""
    out = dict(params)
    for name, tol_key, mode in MISMATCH.get(mkind, []):
        tol = float(out.get(tol_key, 0) or 0)
        if not tol:
            continue
        z = _hash_normal(seed, f"{key}/{name}")
        if mode == "rel":   # допуск — это примерно 2σ
            out[name] = out[name] * (1 + z * tol / 100 / 2)
        elif mode == "abs_mV":
            out[name] = out[name] + z * tol / 1000
        else:
            out[name] = out[name] + z * tol
    return out


def schema() -> dict:
    """Описание всех параметров для веб-интерфейса."""
    return {"project": PROJECT_PARAMS, "kinds": PARAMS,
            "models": {k: sorted(v) for k, v in MODELS.items()},
            "dip_models": sorted(DIP_LAYOUT)}
