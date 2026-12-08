# -*- coding: utf-8 -*-
# system_profile.py v0.1 - системный профиль LogGrapher (этап 1 дорожной карты v2)
# Опрос железа БЕЗ прав администратора. Каждое поле собирается независимо:
# отсутствие любого поля не ломает профиль (NaN-safe по духу - раздел 2
# дорожной карты). Кэш пишется рядом с exe (get_base_dir() - тот же фикс
# onefile-сборки, что в LogGrapher v1.0.0).
#
# Источники (только стандартная библиотека; pip-пакет wmi - опционально):
#   ЦП       - реестр HKLM\HARDWARE\DESCRIPTION\System\CentralProcessor
#   ОЗУ      - ctypes GlobalMemoryStatusEx (видимый объём); частота - пакет
#              wmi, если установлен (не обязателен)
#   ГП       - PowerShell Get-CimInstance Win32_VideoController; объём VRAM -
#              реестр HardwareInformation.qwMemorySize: AdapterRAM в WMI
#              32-битный и обрезается на ~4 ГБ - известная ловушка (у карты
#              на 16 ГБ WMI отдаёт 4293918720)
#   Монитор  - EnumDisplaySettings (ctypes), активный режим
#   ОС       - реестр CurrentVersion: ProductName + DisplayVersion
#   Питание  - powercfg /getactivescheme
#
# Использование из основной программы:
#   import system_profile
#   profile = system_profile.get_profile()          # кэш или скан
#   profile = system_profile.get_profile(rescan=True)  # принудительный скан
# CLI: python system_profile.py [--rescan]
#
# Разработчики: [CNTR] KyBAJIgA + [AI Assistant]
VERSION = "0.1"
BANNER = f"system_profile v{VERSION} - системный профиль LogGrapher (этап 1 roadmap v2)"

PROFILE_SCHEMA = 1
PROFILE_NAME = "system_profile.json"

import json
import os
import re
import sys
import ctypes
import struct
import platform
import subprocess

try:
    import winreg
except ImportError:
    winreg = None  # не Windows - все реестровые поля просто пропадут


def get_base_dir():
    """Базовая папка программы: в exe - папка самого exe (sys.executable),
    в скрипте - папка скрипта (__file__). Как в LogGrapher v1.0.0: иначе
    в onefile-сборке кэш уйдёт во временную папку _MEI... и пропадёт."""
    if getattr(sys, 'frozen', False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def profile_path():
    """Полный путь к кэш-файлу профиля (рядом с exe/скриптом)."""
    return os.path.join(get_base_dir(), PROFILE_NAME)


# --- вспомогательные: реестр и подпроцессы ---------------------------------

def _reg_get(path, name, root=None):
    """Безопасное чтение значения реестра. Любая ошибка -> None."""
    if winreg is None:
        return None
    try:
        with winreg.OpenKey(root or winreg.HKEY_LOCAL_MACHINE, path) as key:
            value, _ = winreg.QueryValueEx(key, name)
            return value
    except Exception:
        return None


def _reg_subkeys(path, root=None):
    """Список имён подключей (для подсчёта логических процессоров)."""
    if winreg is None:
        return []
    try:
        with winreg.OpenKey(root or winreg.HKEY_LOCAL_MACHINE, path) as key:
            names, i = [], 0
            while True:
                try:
                    names.append(winreg.EnumKey(key, i))
                    i += 1
                except OSError:
                    break
            return names
    except Exception:
        return []


def _run(cmd):
    """Запуск внешней команды с устойчивым декодированием вывода (консольная
    кодировка локали, ошибки замещаются). Возвращает stdout или None."""
    try:
        res = subprocess.run(cmd, capture_output=True, timeout=15)
        enc = locale_encoding()
        return res.stdout.decode(enc, errors='replace')
    except Exception:
        return None


def locale_encoding():
    import locale
    try:
        return locale.getpreferredencoding(False) or 'utf-8'
    except Exception:
        return 'utf-8'


# --- ЦП --------------------------------------------------------------------

def _collect_cpu():
    """Название и число логических процессоров из реестра (каждый логический
    ЦП - отдельный подключ CentralProcessor). Ядра без WMI не достоверны -
    не выдумываем."""
    info = {}
    name = _reg_get(r"HARDWARE\DESCRIPTION\System\CentralProcessor\0",
                    "ProcessorNameString")
    if not name:
        name = platform.processor() or None
    if name:
        info["name"] = str(name).strip()
    threads = len(_reg_subkeys(r"HARDWARE\DESCRIPTION\System\CentralProcessor"))
    if threads:
        info["threads"] = threads
    elif hasattr(os, 'cpu_count') and os.cpu_count():
        info["threads"] = os.cpu_count()
    return info


# --- ОЗУ -------------------------------------------------------------------

def _collect_ram():
    """Объём: видимый ОС объём через GlobalMemoryStatusEx (чуть меньше
    установленного на резерв под интегрированную графику и LAA - в отчёте
    это честнее, чем номинал). Частота - только если есть пакет wmi."""
    info = {}
    try:
        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong),
                        ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong),
                        ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong),
                        ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong),
                        ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
        stat = MEMORYSTATUSEX()
        stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
            info["total_gb"] = round(stat.ullTotalPhys / (1024 ** 3), 1)
    except Exception:
        pass
    try:
        import wmi  # опциональный pip-пакет
        speeds = [m.ConfiguredClockSpeed or m.Speed
                  for m in wmi.WMI().Win32_PhysicalMemory()
                  if getattr(m, 'ConfiguredClockSpeed', None) or getattr(m, 'Speed', None)]
        if speeds:
            info["speed_mhz"] = int(max(speeds))
        sticks = len(list(wmi.WMI().Win32_PhysicalMemory())) or None
        if sticks:
            info["modules"] = sticks
    except Exception:
        pass
    return info


# --- ГП --------------------------------------------------------------------

def _vendor_from_name(name):
    """Определение вендора по названию адаптера (нужно правилам
    рекомендаций: HWINFO_MAP для RDNA3 и NVIDIA уже разделены)."""
    low = (name or '').lower()
    if 'radeon' in low or 'amd' in low or 'ati ' in low:
        return 'AMD'
    if 'nvidia' in low or 'geforce' in low or 'quadro' in low:
        return 'NVIDIA'
    if 'intel' in low or 'arc' in low or 'iris' in low or 'uhd' in low:
        return 'Intel'
    return None


def _gpu_vram_from_registry():
    """Объём VRAM из реестра класса дисплеев: HardwareInformation.qwMemorySize.
    Хранится как 8-байтовый BINARY или DWORD. Берём максимум по всем
    подключам 0000..0099 - это дискретная карта (монитор подключён к ней),
    iGPU заведомо меньше."""
    best = None
    base = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
    for sub in _reg_subkeys(base):
        if not re.fullmatch(r"\d{4}", sub):
            continue
        value = _reg_get(base + "\\" + sub, "HardwareInformation.qwMemorySize")
        if value is None:
            continue
        if isinstance(value, bytes) and len(value) >= 8:
            value = struct.unpack_from('<Q', value)[0]
        elif isinstance(value, bytes) and len(value) == 4:
            value = struct.unpack_from('<I', value)[0]
        if isinstance(value, int) and value > 0x100000:  # >1 МБ - здравый смысл
            if best is None or value > best:
                best = value
    return best


def _collect_gpu():
    """ГП: имя и драйвер из PowerShell CIM; VRAM - из реестра (qwMemorySize),
    с откатом на AdapterRAM (обрезанный) как заведомо худший, но честный
    минимум. Вендор выводится из имени - он нужен движку рекомендаций."""
    info = {}
    adapters = []
    out = _run(["powershell", "-NoProfile", "-Command",
                "Get-CimInstance Win32_VideoController | "
                "Select-Object Name,DriverVersion,AdapterRAM | "
                "ConvertTo-Json -Compress"])
    if out:
        try:
            data = json.loads(out)
            if isinstance(data, dict):
                data = [data]
            adapters = [a for a in data if isinstance(a, dict) and a.get('Name')]
        except Exception:
            adapters = []
    if adapters:
        # предпочтение дискретной карте: вендор известен и AdapterRAM максимален
        adapters.sort(key=lambda a: (a.get('AdapterRAM') or 0), reverse=True)
        pick = adapters[0]
        for a in adapters:
            if _vendor_from_name(a.get('Name')):
                pick = a
                break
        info["name"] = str(pick['Name']).strip()
        info["vendor"] = _vendor_from_name(info["name"])
        if pick.get('DriverVersion'):
            info["driver"] = str(pick['DriverVersion'])
        fallback_vram = pick.get('AdapterRAM') or None
    else:
        fallback_vram = None
    vram = _gpu_vram_from_registry()
    if not vram and fallback_vram:
        vram = fallback_vram  # откат: WMI-значение обрезано на ~4 ГБ
    if vram:
        info["vram_mb"] = int(round(vram / (1024 * 1024)))
    return info


# --- Монитор ---------------------------------------------------------------

def _collect_display():
    """Активный видеорежим: EnumDisplaySettingsW с ENUM_CURRENT_SETTINGS.
    Критично для рекомендаций (совет «включите FSR» зависит от 1080p/4K)."""
    if sys.platform != 'win32':
        return {}
    try:
        class DEVMODEW(ctypes.Structure):
            _fields_ = [
                ("dmDeviceName", ctypes.c_wchar * 32),
                ("dmSpecVersion", ctypes.c_ushort),
                ("dmDriverVersion", ctypes.c_ushort),
                ("dmSize", ctypes.c_ushort),
                ("dmDriverExtra", ctypes.c_ushort),
                ("dmFields", ctypes.c_ulong),
                ("dmPositionX", ctypes.c_long),
                ("dmPositionY", ctypes.c_long),
                ("dmDisplayOrientation", ctypes.c_ulong),
                ("dmDisplayFixedOutput", ctypes.c_ulong),
                ("dmColor", ctypes.c_short),
                ("dmDuplex", ctypes.c_short),
                ("dmYResolution", ctypes.c_short),
                ("dmTTOption", ctypes.c_short),
                ("dmCollate", ctypes.c_short),
                ("dmFormName", ctypes.c_wchar * 32),
                ("dmLogPixels", ctypes.c_ushort),
                ("dmBitsPerPel", ctypes.c_ulong),
                ("dmPelsWidth", ctypes.c_ulong),
                ("dmPelsHeight", ctypes.c_ulong),
                ("dmDisplayFlags", ctypes.c_ulong),
                ("dmDisplayFrequency", ctypes.c_ulong),
                ("dmICMMethod", ctypes.c_ulong),
                ("dmICMIntent", ctypes.c_ulong),
                ("dmMediaType", ctypes.c_ulong),
                ("dmDitherType", ctypes.c_ulong),
                ("dmReserved1", ctypes.c_ulong),
                ("dmReserved2", ctypes.c_ulong),
                ("dmPanningWidth", ctypes.c_ulong),
                ("dmPanningHeight", ctypes.c_ulong)]
        dm = DEVMODEW()
        dm.dmSize = ctypes.sizeof(DEVMODEW)
        user32 = ctypes.windll.user32
        ENUM_CURRENT_SETTINGS = ctypes.c_int(-1)  # -1: текущий режим
        if user32.EnumDisplaySettingsW(None, ENUM_CURRENT_SETTINGS, ctypes.byref(dm)):
            info = {}
            if dm.dmPelsWidth and dm.dmPelsHeight:
                info.update(width=int(dm.dmPelsWidth), height=int(dm.dmPelsHeight))
            if dm.dmDisplayFrequency and dm.dmDisplayFrequency < 1000:
                info["hz"] = int(dm.dmDisplayFrequency)
            return info
    except Exception:
        pass
    return {}


# --- ОС и питание ----------------------------------------------------------

def _collect_os():
    """ProductName из реестра. Известная ловушка: на Windows 11 ProductName
    всё ещё «Windows 10 ...» - исправляем по номеру сборки (>= 22000)."""
    product = _reg_get(r"SOFTWARE\Microsoft\Windows NT\CurrentVersion",
                       "ProductName")
    display = _reg_get(r"SOFTWARE\Microsoft\Windows NT\CurrentVersion",
                       "DisplayVersion")
    build = _reg_get(r"SOFTWARE\Microsoft\Windows NT\CurrentVersion",
                     "CurrentBuildNumber")
    if product:
        try:
            if build is not None and int(build) >= 22000:
                product = product.replace("Windows 10", "Windows 11", 1)
        except (TypeError, ValueError):
            pass
        text = f"{product}" + (f" {display}" if display else "")
        if build:
            text += f" (сборка {build})"
        return {"os": text}
    return {"os": platform.platform()}


def _collect_power():
    """Активный набор питания: powercfg /getactivescheme. Название строки
    зависит от локали, поэтому парсим GUID и берём хвост строки как имя."""
    out = _run(["powercfg", "/getactivescheme"])
    if not out:
        return {}
    match = re.search(r"([0-9a-fA-F-]{36})\s*(.*)", out)
    if not match:
        return {}
    name = match.group(2).strip()
    return {"power_scheme": name or match.group(1)}


# --- сборка, кэш, API ------------------------------------------------------

def collect_profile():
    """Полный опрос системы. Каждый сборщик в try/except: поле может
    отсутствовать - профиль живёт без него, программа не падает."""
    profile = {"schema": PROFILE_SCHEMA, "collected": None}
    for key, func in (("cpu", _collect_cpu), ("ram", _collect_ram),
                      ("gpu", _collect_gpu), ("display", _collect_display),
                      ("os", _collect_os), ("power", _collect_power)):
        try:
            data = func()
            if data:
                profile[key] = data
        except Exception:
            pass  # поле не собралось - живём без него (NaN-safe по духу)
    profile["collected"] = datetime_stamp()
    return profile


def datetime_stamp(spec='%d.%m.%Y %H:%M'):
    import datetime as _dt
    return _dt.datetime.now().strftime(spec)


def save_profile(profile):
    """Робастное сохранение кэша: json может упасть только на не-сериализуемом
    - собираемые данные состоят из строк и чисел."""
    tmp = profile_path() + '.tmp'
    try:
        with open(tmp, 'w', encoding='utf-8') as fh:
            json.dump(profile, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, profile_path())  # атомарная замена: без «полус файла»
        return True
    except Exception:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        return False


def load_profile():
    """Чтение кэша. Старая схема (schema != PROFILE_SCHEMA) игнорируется -
    после обновления словаря полей профиль пересоберётся сам."""
    try:
        with open(profile_path(), encoding='utf-8') as fh:
            profile = json.load(fh)
        if isinstance(profile, dict) and profile.get('schema') == PROFILE_SCHEMA:
            return profile
    except Exception:
        pass
    return None


def get_profile(rescan=False):
    """Точка входа для основной программы: кэш, а если его нет (или явно
    просят) - свежий скан с сохранением."""
    if not rescan:
        cached = load_profile()
        if cached is not None:
            return cached
    profile = collect_profile()
    save_profile(profile)
    return profile


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(
        prog='system_profile', description=BANNER)
    parser.add_argument('--rescan', action='store_true',
                        help='принудительно пересобрать профиль')
    parser.add_argument('--show', action='store_true',
                        help='показать профиль в консоли (без него - тоже показ)')
    args = parser.parse_args(argv)
    profile = get_profile(rescan=args.rescan)
    print(json.dumps(profile, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    sys.exit(main())
