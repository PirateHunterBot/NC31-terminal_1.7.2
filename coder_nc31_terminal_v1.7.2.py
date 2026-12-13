# coding: utf-8
"""
🔌 УНИВЕРСАЛЬНЫЙ ТЕРМИНАЛ ЧПУ ver.1.6.9
Эмуляция считывателя перфоленты и НМЛ для стоек НЦ31-02, 2Р22, 4Р22, НЦ31М и др.
Передача/приём УП через RS-232 (с преобразователем токовая петля ↔ RS-232)
по правилам ГОСТ 20999-83 (ISO 6983 / RS-274), формат стойки НЦ31.

Что нового в 1.6.7:
• [NEW] Выбор модели ЧПУ в главном окне (НЦ31М, НЦ31-02, 2Р22, МС-2109, 2С42, НЦ3110Р)
• [NEW] Автонастройка параметров порта при выборе модели
• [NEW] Словарь CNC_MODELS с настройками по умолчанию для каждой стойки
• [NEW] Сохранение модели в профиле
• [FIX] Скорость приёма дампа НЦ31М — 2400 бод (не 38400)
• [FIX] HEX-просмотр работает после загрузки .bin из файла
Что нового в 1.6.8:
• [FIX] Декомпилятор: исправлена таблица CODE_TO_ADDR (коды без бита 0x80)
• [FIX] Декомпилятор: правильное декодирование M/G/T (BCD), X/Z (знаковые), F/S/P
• [NEW] Версия 1.6.8

Что нового в 1.6.9:
• [FIX] Декомпилятор: исправлена формула F/S/P — (word1_lo << 8) | val_byte (не word1)
• [FIX] Декомпилятор: добавлены коды 0x07 → P, 0x08 → F для параметров в составе G-цикла
• [FIX] Декомпилятор: исправлена формула X/Z для больших значений
• [FIX] Компилятор: обратная формула кодирования F/S/P с использованием word1_lo
• [FIX] Компилятор: P в составе G-цикла кодируется как 0x07, переход как 0x87
"""
import tkinter as tk
from tkinter import ttk, messagebox, filedialog, scrolledtext, simpledialog
import serial
import serial.tools.list_ports
import threading
import queue
import time
import logging
import logging.handlers
import os
import sys
import shutil
import configparser
import re
import traceback
from datetime import datetime
from pathlib import Path
import webbrowser

VERSION = "1.7.2"

# ======================================================================
# 1. ПУТИ
# ======================================================================
def get_base_path():
    if getattr(sys, 'frozen', False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))

def get_resource_path(filename):
    if getattr(sys, 'frozen', False):
        base = sys._MEIPASS
    else:
        base = BASE_PATH
    p = os.path.join(base, filename)
    if os.path.exists(p):
        return p
    p2 = os.path.join(os.path.dirname(sys.executable) if getattr(sys, 'frozen', False) else BASE_PATH, filename)
    return p2 if os.path.exists(p2) else None

BASE_PATH = get_base_path()
PROFILES_DIR = os.path.join(BASE_PATH, "profiles")
PROGRAMS_DIR = os.path.join(BASE_PATH, "programs")
TERMINAL_INI = os.path.join(BASE_PATH, "terminal.ini")
LOG_FILE = os.path.join(BASE_PATH, "nc31_terminal.log")
DEBUG_LOG_FILE = os.path.join(BASE_PATH, "debug.log")
DEBUG_LOG_MAX_BYTES = 5 * 1024 * 1024
DEBUG_LOG_BACKUP_COUNT = 2
ACTION_LOG_FILE = os.path.join(BASE_PATH, "actions.log")
HELP_FILE = "Help RS-232 Terminal.html"

try:
    os.chdir(BASE_PATH)
except Exception:
    pass

for _d in (PROFILES_DIR, PROGRAMS_DIR):
    try:
        os.makedirs(_d, exist_ok=True)
    except Exception:
        pass

logging.basicConfig(
    level=logging.INFO,
    format='[%(asctime)s] [%(levelname)s] %(message)s',
    datefmt='%H:%M:%S',
    handlers=[
        logging.FileHandler(LOG_FILE, mode='w', encoding='utf-8-sig'),
        logging.StreamHandler(sys.stdout)
    ]
)
logger = logging.getLogger("NC31Terminal")
logger.info("=" * 60)
logger.info(f"ЗАПУСК ТЕРМИНАЛА НЦ31 ver. {VERSION}")
logger.info(f"BASE_PATH:    {BASE_PATH}")
logger.info(f"PROFILES_DIR: {PROFILES_DIR}")
logger.info(f"PROGRAMS_DIR: {PROGRAMS_DIR}")
logger.info("=" * 60)

debug_logger = logging.getLogger("NC31Debug")
debug_logger.setLevel(logging.DEBUG)
debug_logger.propagate = False

try:
    _rfh = logging.handlers.RotatingFileHandler(
        DEBUG_LOG_FILE, maxBytes=DEBUG_LOG_MAX_BYTES,
        backupCount=DEBUG_LOG_BACKUP_COUNT, encoding='utf-8-sig',
    )
    _rfh.setFormatter(logging.Formatter(
        '[%(asctime)s.%(msecs)03d] [%(levelname)-5s] [%(name)s] %(message)s',
        datefmt='%Y-%m-%d %H:%M:%S',
    ))
    debug_logger.addHandler(_rfh)
except Exception as e:
    print(f"⚠ Не удалось создать debug.log: {e}")

try:
    _afh = logging.handlers.RotatingFileHandler(
        ACTION_LOG_FILE, maxBytes=2 * 1024 * 1024,
        backupCount=1, encoding='utf-8-sig',
    )
    _afh.setFormatter(logging.Formatter('[%(asctime)s] %(message)s', datefmt='%H:%M:%S'))
    action_logger = logging.getLogger("NC31Actions")
    action_logger.setLevel(logging.INFO)
    action_logger.addHandler(_afh)
    action_logger.propagate = False
except Exception:
    action_logger = None

debug_logger.info("=" * 70)
debug_logger.info(f"DEBUG-СЕСИЯ НАЧАТА. Версия терминала: {VERSION}")
debug_logger.info(f"Python: {sys.version}")
debug_logger.info(f"Платформа: {sys.platform}")
debug_logger.info(f"BASE_PATH: {BASE_PATH}")
debug_logger.info("=" * 70)

def safe_initial_dir(preferred=None):
    candidates = []
    if preferred:
        if os.path.isfile(preferred):
            candidates.append(os.path.dirname(preferred))
        elif os.path.isdir(preferred):
            candidates.append(preferred)
    candidates += [PROGRAMS_DIR, BASE_PATH, os.path.expanduser("~")]
    for c in candidates:
        try:
            if c and os.path.isdir(c):
                return c
        except Exception:
            continue
    return None

# ======================================================================
# [1.6.2] СЛОВАРЬ МОДЕЛЕЙ ЧПУ С НАСТРОЙКАМИ ПО УМОЛЧАНИЮ
# ======================================================================
CNC_MODELS = {
    'NC31M': {
        'name': 'НЦ31М (клон, одноплатная)',
        'description': 'Современный клон НЦ31 на MCU. RS-232 DB-9.',
        'monitor_baud': 2400,
        'monitor_bytesize': 8,
        'monitor_stopbits': 1,
        'monitor_parity': 'None',
        'monitor_handshake': 'None',
        'irps_baud': 2400,
        'irps_bytesize': 8,
        'irps_stopbits': 1,
        'irps_parity': 'None',
        'irps_handshake': 'CTS/RTS',
        'has_binary_dump': True,  # поддерживает ~+6/~+9
        'zone_count': 12,
        'zone_capacity': 250,
        'protocol': 'FA...F5',
    },
    'NC31': {
        'name': 'НЦ31-02 (оригинал, многоплатная)',
        'description': 'Оригинальная стойка на К1801ВМ2. ИРПС токовая петля.',
        'monitor_baud': 1200,
        'monitor_bytesize': 7,
        'monitor_stopbits': 2,
        'monitor_parity': 'Even',
        'monitor_handshake': 'None',
        'irps_baud': 1200,
        'irps_bytesize': 7,
        'irps_stopbits': 2,
        'irps_parity': 'Even',
        'irps_handshake': 'None',
        'has_binary_dump': False,
        'zone_count': 12,
        'zone_capacity': 250,
        'protocol': 'ИРПС ГОСТ 20999-83',
    },
    '2R22': {
        'name': '2Р22 (Электроника)',
        'description': 'Стойка 2Р22. ИРПС токовая петля.',
        'monitor_baud': 1200,
        'monitor_bytesize': 7,
        'monitor_stopbits': 2,
        'monitor_parity': 'Even',
        'monitor_handshake': 'None',
        'irps_baud': 1200,
        'irps_bytesize': 7,
        'irps_stopbits': 2,
        'irps_parity': 'Even',
        'irps_handshake': 'None',
        'has_binary_dump': False,
        'zone_count': 12,
        'zone_capacity': 250,
        'protocol': 'ИРПС ГОСТ 20999-83',
    },
    '4R22': {
        'name': '4Р22 (Электроника)',
        'description': 'Стойка 4Р22. ИРПС с аппаратным handshake.',
        'monitor_baud': 4800,
        'monitor_bytesize': 8,
        'monitor_stopbits': 2,
        'monitor_parity': 'Even',
        'monitor_handshake': 'RTS/CTS',
        'irps_baud': 4800,
        'irps_bytesize': 8,
        'irps_stopbits': 2,
        'irps_parity': 'Even',
        'irps_handshake': 'RTS/CTS',
        'has_binary_dump': False,
        'zone_count': 12,
        'zone_capacity': 250,
        'protocol': 'ИРПС ГОСТ 20999-83',
    },
    'MS2109': {
        'name': 'МС-2109',
        'description': 'Стойка МС-2109. Настройки требуют уточнения.',
        'monitor_baud': 1200,
        'monitor_bytesize': 7,
        'monitor_stopbits': 2,
        'monitor_parity': 'Even',
        'monitor_handshake': 'None',
        'irps_baud': 1200,
        'irps_bytesize': 7,
        'irps_stopbits': 2,
        'irps_parity': 'Even',
        'irps_handshake': 'None',
        'has_binary_dump': False,
        'zone_count': 12,
        'zone_capacity': 250,
        'protocol': 'ИРПС (требует уточнения)',
    },
    '2S42': {
        'name': '2С42',
        'description': 'Стойка 2С42. Настройки требуют уточнения.',
        'monitor_baud': 1200,
        'monitor_bytesize': 7,
        'monitor_stopbits': 2,
        'monitor_parity': 'Even',
        'monitor_handshake': 'None',
        'irps_baud': 1200,
        'irps_bytesize': 7,
        'irps_stopbits': 2,
        'irps_parity': 'Even',
        'irps_handshake': 'None',
        'has_binary_dump': False,
        'zone_count': 12,
        'zone_capacity': 250,
        'protocol': 'ИРПС (требует уточнения)',
    },
    'NC3110R': {
        'name': 'НЦ3110Р',
        'description': 'Стойка НЦ3110Р. Настройки требуют уточнения.',
        'monitor_baud': 1200,
        'monitor_bytesize': 7,
        'monitor_stopbits': 2,
        'monitor_parity': 'Even',
        'monitor_handshake': 'None',
        'irps_baud': 1200,
        'irps_bytesize': 7,
        'irps_stopbits': 2,
        'irps_parity': 'Even',
        'irps_handshake': 'None',
        'has_binary_dump': False,
        'zone_count': 12,
        'zone_capacity': 250,
        'protocol': 'ИРПС (требует уточнения)',
    },
}

# ======================================================================
# 2. МЕНЕДЖЕР ПРОФИЛЕЙ
# ======================================================================
class ProfileManager:
    @staticmethod
    def ensure_dirs():
        os.makedirs(PROFILES_DIR, exist_ok=True)

    @staticmethod
    def list_profiles():
        ProfileManager.ensure_dirs()
        return sorted(f for f in os.listdir(PROFILES_DIR) if f.lower().endswith('.ini'))

    @staticmethod
    def load_profile(filename):
        filepath = os.path.join(PROFILES_DIR, filename)
        if not os.path.exists(filepath):
            return None
        config = configparser.ConfigParser(interpolation=None)
        try:
            config.read(filepath, encoding='utf-8')
        except Exception as e:
            logger.error(f"Ошибка чтения профиля {filename}: {e}")
            return None
        data = {'_filename': filename, '_filepath': filepath}
        for section in config.sections():
            for key, value in config.items(section):
                data[f"{section}.{key}"] = value
        return data

    @staticmethod
    def save_profile(filename, data):
        ProfileManager.ensure_dirs()
        filepath = os.path.join(PROFILES_DIR, filename)
        config = configparser.ConfigParser(interpolation=None)
        sections = {}
        for key, value in data.items():
            if key.startswith('_'):
                continue
            if '.' in key:
                section, option = key.split('.', 1)
                sections.setdefault(section, {})[option] = str(value)
        for section, options in sections.items():
            config[section] = options
        try:
            with open(filepath, 'w', encoding='utf-8') as f:
                config.write(f)
            logger.info(f"💾 Профиль сохранён: {filename}")
            return True
        except Exception as e:
            logger.error(f"Ошибка сохранения профиля {filename}: {e}")
            return False

    @staticmethod
    def delete_profile(filename):
        filepath = os.path.join(PROFILES_DIR, filename)
        if os.path.exists(filepath):
            os.remove(filepath)
            return True
        return False

    @staticmethod
    def copy_profile(src_filename, dst_filename):
        src = os.path.join(PROFILES_DIR, src_filename)
        dst = os.path.join(PROFILES_DIR, dst_filename)
        if os.path.exists(src):
            shutil.copy2(src, dst)
            return True
        return False

    @staticmethod
    def export_profile(filename, dest_path):
        src = os.path.join(PROFILES_DIR, filename)
        if os.path.exists(src):
            shutil.copy2(src, dest_path)
            return True
        return False

    @staticmethod
    def import_profile(src_path):
        ProfileManager.ensure_dirs()
        filename = os.path.basename(src_path)
        shutil.copy2(src_path, os.path.join(PROFILES_DIR, filename))
        return filename

    @staticmethod
    def get_profile_name(data):
        return data.get('Profile.name', data.get('_filename', 'Без имени'))

    @staticmethod
    def get_profile_summary(data):
        port = data.get('Connection.port', '?')
        baud = data.get('Connection.baudrate', '?')
        mode = data.get('Mode.mode', '?')
        model = data.get('CNC.model', '?')
        return f"{model} | {port} | {baud} бод | {mode}"

# ======================================================================
# 3. ПРОФИЛИ ПО УМОЛЧАНИЮ
# ======================================================================
def _now():
    return datetime.now().strftime('%Y-%m-%d %H:%M:%S')

def _base_profile(name, desc, baud, mode, char_delay, line_delay, handshake, comment,
                  bytesize='7', stopbits='2', parity='Even', tmode='char', cnc_model='NC31'):
    return {
        'Profile.name': name,
        'Profile.description': desc,
        'Profile.author': 'Система',
        'Profile.created': _now(),
        'Profile.modified': _now(),
        'Profile.version': VERSION,
        'CNC.model': cnc_model,
        'Connection.port': 'COM1',
        'Connection.baudrate': str(baud),
        'Connection.bytesize': bytesize,
        'Connection.stopbits': stopbits,
        'Connection.parity': parity,
        'Connection.handshake': handshake,
        'Mode.mode': mode,
        'Protocol.start_symbol': '%',
        'Protocol.end_symbol': '%',
        'Protocol.add_start_symbol': '1',
        'Protocol.add_end_symbol': '1',
        'Protocol.transmission_mode': tmode,
        'Protocol.char_delay_ms': str(char_delay),
        'Protocol.line_delay_ms': str(line_delay),
        'Protocol.file_encoding': 'auto',
        'Notes.comment': comment,
    }

DEFAULT_PROFILES_DATA = [
    {'filename': 'nc31m-monitor-2400.ini', 'data': _base_profile(
        'НЦ31М RS-232 монитор (2400 бод)',
        'Для команд монитора НЦ31М: ~+6 (дамп), ~+9 (загрузка). Формат: 8/1/None',
        2400, 'raw_sender', 0, 0, 'None',
        'НЦ31М МОНИТОР: 2400 бит/с, 8 бит, 1 стоп, без чётности, без handshake.',
        bytesize='8', stopbits='1', parity='None', tmode='bulk', cnc_model='NC31M')},
    {'filename': 'nc31m-irps-2400-cts.ini', 'data': _base_profile(
        'НЦ31М Передача УП (2400 бод, CTS/RTS)',
        'Эмуляция перфоленты для загрузки УП в стойку. Требуется CTS/RTS!',
        2400, 'punch_reader', 5, 10, 'CTS/RTS',
        'НЦ31М ИРПС: 2400 бит/с, 8 бит, 1 стоп, без чётности, CTS/RTS.',
        bytesize='8', stopbits='1', parity='None', tmode='char', cnc_model='NC31M')},
    {'filename': 'nc31-irps-1200.ini', 'data': _base_profile(
        'НЦ31-02 ИРПС стандарт (1200 бод)',
        'Стандартные настройки для ИРПС НЦ31-02 через преобразователь токовая петля',
        1200, 'punch_reader', 5, 10, 'None',
        'ИРПС: 7 бит, 2 стоп-бита, чётность Even.',
        bytesize='7', stopbits='2', parity='Even', cnc_model='NC31')},
    {'filename': 'nc31-irps-1200-8bit.ini', 'data': _base_profile(
        'НЦ31-02 ИРПС 8 бит (1200 бод)',
        'Настройки для ISO кода (8 бит)',
        1200, 'punch_reader', 5, 10, 'None',
        'ИРПС: 8 бит, 2 стоп-бита, чётность Even.',
        bytesize='8', stopbits='2', parity='Even', cnc_model='NC31')},
    {'filename': 'nc31-irps-600.ini', 'data': _base_profile(
        'НЦ31-02 ИРПС медленный (600 бод)',
        'Низкая скорость для старых стоек',
        600, 'punch_reader', 10, 20, 'None',
        'ИРПС: 7 бит, 2 стоп-бита, чётность Even.',
        bytesize='7', stopbits='2', parity='Even', cnc_model='NC31')},
    {'filename': 'nc31-irps-2400.ini', 'data': _base_profile(
        'НЦ31-02 ИРПС быстрый (2400 бод)',
        'Высокая скорость для НМЛ',
        2400, 'magnetic_tape', 2, 5, 'None',
        'ИРПС: 8 бит, 2 стоп-бита, чётность Even.',
        bytesize='8', stopbits='2', parity='Even', tmode='line', cnc_model='NC31')},
    {'filename': '2r22-irps-1200.ini', 'data': _base_profile(
        'Электроника 2Р22 ИРПС (1200 бод)',
        'Стандартные настройки для 2Р22',
        1200, 'punch_reader', 5, 10, 'None',
        'ИРПС: 7 бит, 2 стоп-бита, чётность Even',
        bytesize='7', stopbits='2', parity='Even', cnc_model='2R22')},
    {'filename': '4r22-irps-4800.ini', 'data': _base_profile(
        'Электроника 4Р22 ИРПС (4800 бод)',
        'Высокая скорость для 4Р22',
        4800, 'punch_reader', 2, 5, 'RTS/CTS',
        'ИРПС: 8 бит, 2 стоп-бита, чётность Even.',
        bytesize='8', stopbits='2', parity='Even', tmode='line', cnc_model='4R22')},
    {'filename': 'nc31-raw-binary.ini', 'data': _base_profile(
        'НЦ31 RAW бинарный (1200 бод, без handshake)',
        'Для загрузки бинарных дампов зон НЦ31 через ~+9.',
        1200, 'raw_sender', 0, 0, 'None',
        'Бинарная передача: 8 бит, 1 стоп, без чётности, без handshake.',
        bytesize='8', stopbits='1', parity='None', tmode='bulk', cnc_model='NC31')},
    {'filename': 'nc31-load-2400.ini', 'data': _base_profile(
        'НЦ31 ЗАГРУЗКА (2400 бод, 8/1/None)',
        'Для загрузки бинарных образов в стойку через ~+9.',
        2400, 'raw_sender', 0, 0, 'None',
        'Бинарная загрузка: 8 бит, 1 стоп, без чётности, без handshake.',
        bytesize='8', stopbits='1', parity='None', tmode='bulk', cnc_model='NC31')},
    {'filename': 'monitor-9600.ini', 'data': _base_profile(
        'Монитор порта (9600 бод)',
        'Для отладки и просмотра обмена',
        9600, 'monitor', 0, 0, 'None',
        'Режим монитора порта для отладки',
        bytesize='8', stopbits='1', parity='None', tmode='bulk', cnc_model='NC31')},
]

def create_default_profiles():
    ProfileManager.ensure_dirs()
    for item in DEFAULT_PROFILES_DATA:
        filepath = os.path.join(PROFILES_DIR, item['filename'])
        if not os.path.exists(filepath):
            ProfileManager.save_profile(item['filename'], item['data'])
            logger.info(f"✅ Создан профиль по умолчанию: {item['filename']}")

# ======================================================================
# 4. ГЛАВНЫЙ КОНФИГ ПРОГРАММЫ
# ======================================================================
class TerminalConfig:
    def __init__(self):
        self.config = configparser.ConfigParser(interpolation=None)
        self.load()

    def load(self):
        if os.path.exists(TERMINAL_INI):
            try:
                self.config.read(TERMINAL_INI, encoding='utf-8')
            except Exception as e:
                logger.warning(f"Ошибка чтения terminal.ini: {e}")

    def save(self):
        try:
            with open(TERMINAL_INI, 'w', encoding='utf-8') as f:
                self.config.write(f)
        except Exception as e:
            logger.error(f"Ошибка сохранения terminal.ini: {e}")

    def get_last_profile(self):
        return self.config.get('Terminal', 'last_profile', fallback='')

    def set_last_profile(self, filename):
        self.config.setdefault('Terminal', {})['last_profile'] = filename
        self.save()

    def get_last_cnc_model(self):
        return self.config.get('Terminal', 'last_cnc_model', fallback='NC31M')

    def set_last_cnc_model(self, model):
        self.config.setdefault('Terminal', {})['last_cnc_model'] = model
        self.save()

    def get_window_geometry(self):
        return (
            self.config.getint('Terminal', 'window_x', fallback=100),
            self.config.getint('Terminal', 'window_y', fallback=100),
            self.config.getint('Terminal', 'window_w', fallback=1000),
            self.config.getint('Terminal', 'window_h', fallback=820),
        )

    def set_window_geometry(self, x, y, w, h):
        s = self.config.setdefault('Terminal', {})
        s['window_x'], s['window_y'], s['window_w'], s['window_h'] = str(x), str(y), str(w), str(h)
        self.save()

# ======================================================================
# 5. РАБОТА С COM-ПОРТОМ
# ======================================================================
class RS232Terminal:
    def __init__(self):
        self.serial = None
        self.is_connected = False
        self.last_tx_at = 0.0
        self.last_rx_at = 0.0

    def connect(self, port, baudrate=1200, bytesize=8, stopbits=1, parity='None', handshake='RTS/CTS'):
        try:
            self.disconnect()
            parity_map = {'None': serial.PARITY_NONE, 'Even': serial.PARITY_EVEN, 'Odd': serial.PARITY_ODD}
            self.serial = serial.Serial(
                port=port, baudrate=int(baudrate), bytesize=int(bytesize),
                parity=parity_map.get(parity, serial.PARITY_NONE),
                stopbits=float(stopbits), timeout=0.1, write_timeout=2.0,
                rtscts=(handshake == 'RTS/CTS'),
                dsrdtr=(handshake == 'DTR/DSR'),
                xonxoff=(handshake == 'XON/XOFF'),
            )
            self.is_connected = True
            logger.info(f"✅ Подключено к {port} @ {baudrate} бод, handshake={handshake}")
            return True
        except Exception as e:
            logger.error(f"❌ Ошибка подключения: {e}")
            self.is_connected = False
            return False

    def disconnect(self):
        if self.serial and self.serial.is_open:
            try:
                self.serial.close()
            except Exception:
                pass
        self.is_connected = False
        self.serial = None

    def send_text(self, text):
        if not self.is_connected or not self.serial:
            return False, 0
        data = text.encode('ascii', errors='ignore')
        if len(data) != len(text):
            logger.warning("⚠ В тексте были не-ASCII символы, они пропущены")
        try:
            written = self.serial.write(data)
            self.last_tx_at = time.time()
            if written != len(data):
                logger.error(f"❌ Частичная запись: {written}/{len(data)} байт")
                return False, written or 0
            return True, len(data)
        except Exception as e:
            logger.error(f"❌ Ошибка записи в порт: {e}")
            return False, 0

    def send_bytes(self, data: bytes):
        if not self.is_connected or not self.serial:
            return False, 0
        if not isinstance(data, (bytes, bytearray)):
            logger.error(f"❌ send_bytes: ожидался bytes, получено {type(data).__name__}")
            return False, 0
        try:
            written = self.serial.write(bytes(data))
            self.last_tx_at = time.time()
            if written != len(data):
                logger.error(f"❌ Частичная запись RAW: {written}/{len(data)} байт")
                return False, written or 0
            return True, len(data)
        except Exception as e:
            logger.error(f"❌ Ошибка записи RAW в порт: {e}")
            return False, 0

    def read_available(self):
        if not self.is_connected or not self.serial:
            return b''
        try:
            if not self.serial.is_open:
                return b''
            n = self.serial.in_waiting
            if n > 0:
                data = self.serial.read(n)
                if data:
                    self.last_rx_at = time.time()
                return data
            return b''
        except Exception:
            return b''

    def get_signal_states(self):
        if not self.is_connected or not self.serial:
            return {}
        try:
            return {'CTS': self.serial.cts, 'DSR': self.serial.dsr,
                    'RTS': self.serial.rts, 'DTR': self.serial.dtr}
        except Exception:
            return {}

    def clear_buffers(self):
        if self.serial and self.serial.is_open:
            try:
                self.serial.reset_input_buffer()
                self.serial.reset_output_buffer()
            except Exception:
                pass

# ======================================================================
# 6. АНАЛИЗ УП НЦ31-02 (ГОСТ 20999-83)
# ======================================================================
WORD_KIND_BY_ADDR = {
    'N': 'seq', 'O': 'seq', 'G': 'prep', 'M': 'misc',
    'X': 'axis', 'Y': 'axis', 'Z': 'axis', 'U': 'axis', 'V': 'axis', 'W': 'axis',
    'A': 'axis', 'B': 'axis', 'C': 'axis',
    'I': 'interp', 'J': 'interp', 'K': 'interp', 'R': 'interp', 'P': 'interp', 'Q': 'interp',
    'F': 'tech', 'S': 'tech', 'T': 'tech', 'D': 'tech', 'H': 'tech', 'E': 'tech', 'L': 'tech',
}

MODIFIER_LABELS = {
    '#': 'БЫСТРОЕ перемещение', '"': 'ОТНОСИТЕЛЬНОЕ движение',
    '<': 'Фаска -45°', '>': 'Фаска +45°', '*': 'ОБЪЕДИНЕНИЕ со следующим кадром',
}

WORD_TOKEN_RE = re.compile(
    r"%|\*"
    r"|([A-Za-z])([#\"<>*]+)?([+-]?\d+\.?\d*|[+-]?\.\d+)?"
    r"|[A-Za-z]+"
    r"|[+-]?\d+\.?\d*"
    r"|\S+"
)

def tokenize_nc_line(line):
    words = []
    for m in WORD_TOKEN_RE.finditer(line):
        raw = m.group(0)
        if raw == '%':
            words.append({'raw': raw, 'kind': 'special', 'meaning': 'начало/конец УП'})
            continue
        if raw == '*':
            words.append({'raw': raw, 'kind': 'modifier', 'mod': '*', 'meaning': MODIFIER_LABELS['*']})
            continue
        addr = m.group(1)
        mods = m.group(2) or ''
        value = m.group(3)
        if addr:
            addr_upper = addr.upper()
            kind = WORD_KIND_BY_ADDR.get(addr_upper, 'other')
            word = {'raw': raw, 'addr': addr_upper, 'modifiers': mods, 'value': value, 'kind': kind}
            meanings = [MODIFIER_LABELS[ch] for ch in mods if ch in MODIFIER_LABELS]
            if meanings:
                word['meaning'] = '; '.join(meanings)
            words.append(word)
            continue
        words.append({'raw': raw, 'kind': 'other'})
    return words

def parse_nc_text(text):
    frames = []
    term_counts = {'CRLF': 0, 'CR': 0, 'LF': 0, 'EOF': 0}
    cur = ''
    i = 0
    n = len(text)

    def push(terminator):
        nonlocal cur
        raw = cur
        cur = ''
        if not raw.strip():
            return
        words = tokenize_nc_line(raw)
        if not words:
            return
        seq = next((w for w in words if w['kind'] == 'seq'), None)
        has_merge = any(w.get('mod') == '*' for w in words)
        frames.append({
            'index': len(frames) + 1, 'raw': raw, 'words': words,
            'terminator': terminator,
            'seq': seq['value'] if seq and seq.get('value') is not None else (seq['raw'] if seq else None),
            'has_merge': has_merge,
        })
        term_counts[terminator] += 1

    while i < n:
        c = text[i]
        if c == '\r' and i + 1 < n and text[i + 1] == '\n':
            push('CRLF'); i += 2
        elif c == '\r':
            push('CR'); i += 1
        elif c == '\n':
            push('LF'); i += 1
        else:
            cur += c; i += 1
    if cur:
        push('EOF')

    g_codes, m_codes, seq_nums, seq_raws = set(), set(), [], []
    merge_count = 0
    modifier_stats = {'#': 0, '"': 0, '<': 0, '>': 0, '*': 0}
    for f in frames:
        for w in f['words']:
            if w['kind'] == 'prep' and w.get('value'):
                g_codes.add('G' + w['value'])
            elif w['kind'] == 'misc' and w.get('value'):
                m_codes.add('M' + w['value'])
            for ch in w.get('modifiers', ''):
                if ch in modifier_stats:
                    modifier_stats[ch] += 1
            if w.get('mod') == '*':
                modifier_stats['*'] += 1
        if f.get('has_merge'):
            merge_count += 1
        if f['seq'] is not None:
            seq_raws.append(f['seq'])
            try:
                seq_nums.append(float(f['seq']))
            except ValueError:
                pass

    line_terms = [t for t in ('CRLF', 'CR', 'LF') if term_counts[t] > 0]
    if len(line_terms) == 1:
        dominant = line_terms[0]
    elif len(line_terms) > 1:
        dominant = 'MIXED'
    elif term_counts['EOF'] > 0:
        dominant = 'EOF'
    else:
        dominant = 'NONE'

    step, regular = None, False
    if len(seq_nums) >= 2:
        step = seq_nums[1] - seq_nums[0]
        regular = all(seq_nums[k] - seq_nums[k - 1] == step for k in range(2, len(seq_nums)))
        if not regular:
            step = None
    elif len(seq_nums) == 1:
        regular = True

    stats = {
        'frame_count': len(frames), 'word_count': sum(len(f['words']) for f in frames),
        'char_count': n, 'term_counts': term_counts, 'dominant_term': dominant,
        'g_codes': sorted(g_codes), 'm_codes': sorted(m_codes),
        'seq_first': seq_raws[0] if seq_raws else None,
        'seq_last': seq_raws[-1] if seq_raws else None,
        'seq_step': step, 'seq_regular': regular,
        'modifier_stats': modifier_stats, 'merge_count': merge_count,
        'start_percent': bool(frames) and any(w['raw'] == '%' for w in frames[0]['words']),
        'end_percent': bool(frames) and any(w['raw'] == '%' for w in frames[-1]['words']),
    }
    return frames, stats

TERM_LABELS = {
    'CRLF': 'CR+LF (0D 0A)', 'CR': 'CR (0D)', 'LF': 'LF (0A) — конец кадра',
    'EOF': 'конец файла (без EOB)', 'MIXED': 'СМЕШАННЫЕ (внимание!)', 'NONE': 'не определён',
}

SAMPLE_NC = (
    "N0000 P2\nN0001 M41\nN0002 T1\nN0003 G97\nN0006 S700\nN0007 M3\n"
    "N0008 F300\nN0009 M7\nN0011 X#69500\nN0012 Z#10000\nN0013 Z3200\n"
    "N0116 M30\n"
)

def read_text_file_auto(path, encoding_pref='auto'):
    raw = open(path, 'rb').read()
    order = ['utf-8', 'cp1251', 'koi8-r', 'ascii']
    if encoding_pref and encoding_pref != 'auto' and encoding_pref in order + ['latin-1']:
        order = [encoding_pref] + [e for e in order if e != encoding_pref]
    for enc in order:
        try:
            return raw.decode(enc), enc
        except UnicodeDecodeError:
            continue
    return raw.decode('utf-8', errors='replace'), 'utf-8 (с потерями)'

# ======================================================================
# 6A. КОМПИЛЯТОР УП НЦ31 (текст → бинарный формат стойки)
# ======================================================================
class Nc31BinaryCompiler:
    CODE_STANDALONE = {'M': 0x84, 'S': 0x85, 'T': 0x86, 'P': 0x87, 'F': 0x88}
    CODE_IN_GROUP   = {'F': 0x08}
    CODE_AXIS       = {'X': 0x01, 'Z': 0x02, 'G': 0x03}
    ALL_CODES       = {**CODE_STANDALONE, **CODE_AXIS}
    UNSUPPORTED_MODS = {'"', '<', '>'}

    @staticmethod
    def bcd_encode(value):
        if value < 0 or value > 99:
            raise ValueError(f"BCD: {value} вне 0..99")
        return ((value // 10) << 4) | (value % 10)

    @staticmethod
    def encode_value(addr, value_str):
        if value_str is None or value_str == '':
            return [b'\x00\x00']
        value_str = value_str.strip()
        addr = addr.upper()
        v = int(value_str)
        if addr in ('M', 'G'):
            return [bytes([Nc31BinaryCompiler.bcd_encode(v), 0x00])]
        if addr == 'T':
            if v < 0 or v > 255:
                raise ValueError(f"T{v}: вне 0..255")
            return [bytes([v & 0xFF, 0x00])]
        if addr in ('X', 'Z'):
            if v < -999999 or v > 999999:
                raise ValueError(f"{addr}{v}: вне ±999999")
            if -32768 <= v <= 32767:
                v &= 0xFFFF
                return [bytes([v & 0xFF, (v >> 8) & 0xFF])]
            else:
                v &= 0xFFFFFFFF
                low = v & 0xFFFF
                high = (v >> 16) & 0xFFFF
                return [bytes([low & 0xFF, (low >> 8) & 0xFF]),
                        bytes([high & 0xFF, (high >> 8) & 0xFF])]
        if addr in ('P', 'F', 'S'):
            if v < 0 or v > 999999:
                raise ValueError(f"{addr}{v}: вне 0..999999")
            if v <= 65535:
                return [bytes([v & 0xFF, (v >> 8) & 0xFF])]
            else:
                low = v & 0xFFFF
                high = (v >> 16) & 0xFFFF
                return [bytes([low & 0xFF, (low >> 8) & 0xFF]),
                        bytes([high & 0xFF, (high >> 8) & 0xFF])]
        raise ValueError(f"неизвестный адрес {addr}")

    @staticmethod
    def parse_word(token):
        m = re.match(r'^([#"<>*]*)([A-Za-z])([#"<>*]*)([+-]?\d+\.?\d*)?([#"<>*]*)$', token)
        if not m:
            return None
        prefix_mods, addr, mid_mods, value, suffix_mods = m.groups()
        all_mods = prefix_mods + mid_mods + suffix_mods
        in_group = '*' in all_mods
        clean_mods = all_mods.replace('*', '')
        return addr.upper(), value, clean_mods, in_group

    @staticmethod
    def compile_text(text, program_name=''):
        text = text.replace('\r\n', '\n').replace('\r', '\n')
        frames = []
        for line in text.split('\n'):
            line = line.strip()
            if not line:
                continue
            line = re.sub(r'^N\d+\s*', '', line)
            tokens = line.split()
            if tokens:
                frames.append(tokens)

        all_records = []
        warnings = []
        encoded_frames = 0
        skipped_frames = 0

        for i, tokens in enumerate(frames):
            frame_records = []
            frame_has_error = False
            for tok in tokens:
                parsed = Nc31BinaryCompiler.parse_word(tok)
                if parsed is None:
                    warnings.append(f"  ⚠  Кадр {i+1}: не разобрать '{tok}'")
                    continue
                addr, value_str, mods, in_group = parsed
                unsupported = set(mods) & Nc31BinaryCompiler.UNSUPPORTED_MODS
                if unsupported:
                    warnings.append(f"  ⚠  Кадр {i+1}: '{tok}' — модификатор(ы) {unsupported} не закодированы")
                    frame_has_error = True
                    continue
                if addr == 'G' and not in_group:
                    warnings.append(f"  ⚠  Кадр {i+1}: '{tok}' — G без *, пропуск")
                    frame_has_error = True
                    continue
                if addr not in Nc31BinaryCompiler.ALL_CODES:
                    warnings.append(f"  ⚠  Кадр {i+1}: адрес '{addr}' неизвестен")
                    frame_has_error = True
                    continue
                if in_group:
                    if addr in Nc31BinaryCompiler.CODE_IN_GROUP:
                        code = Nc31BinaryCompiler.CODE_IN_GROUP[addr]
                    elif addr in Nc31BinaryCompiler.CODE_STANDALONE:
                        code = Nc31BinaryCompiler.CODE_STANDALONE[addr] & 0x7F
                    elif addr in Nc31BinaryCompiler.CODE_AXIS:
                        code = Nc31BinaryCompiler.CODE_AXIS[addr]
                    else:
                        code = Nc31BinaryCompiler.ALL_CODES[addr]
                else:
                    code = Nc31BinaryCompiler.ALL_CODES[addr]
                try:
                    val_blocks = Nc31BinaryCompiler.encode_value(addr, value_str)
                except ValueError as e:
                    warnings.append(f"  ⚠  Кадр {i+1}: '{tok}' — {e}")
                    frame_has_error = True
                    continue
                for vb in val_blocks:
                    frame_records.append(bytes([code, vb[0], vb[1], 0x00]))
            if frame_has_error and not frame_records:
                skipped_frames += 1
            else:
                all_records.extend(frame_records)
                encoded_frames += 1

        block = bytearray()
        block.append(0xFA)
        name_bytes = program_name.encode('ascii', errors='ignore')[:20]
        name_bytes = name_bytes + b' ' * (20 - len(name_bytes))
        block.extend(name_bytes)
        block.append(0xFB)
        block.append(0x00)
        for rec in all_records:
            block.extend(rec)
        block.extend(b'\x00\x00')
        block.append(0xF5)

        stats = {
            'total_frames': len(frames), 'encoded_frames': encoded_frames,
            'skipped_frames': skipped_frames, 'total_records': len(all_records),
            'block_size': len(block), 'warnings': warnings,
        }
        return bytes(block), stats

# ======================================================================
# [1.6.9] ДЕКОМПИЛЯТОР УП НЦ31М (исправлены формулы F/S/P/X/Z, добавлены 0x07/0x08)
# ======================================================================
class Nc31RamDecompiler:
    """
    Обратное преобразование: бинарные кадры ОЗУ → текст УП НЦ31М.

    Формат кадра: word0:word1
      word0 = [значение:8][код_адреса:8]
        - Младший байт (word0 & 0xFF): код адреса
          * M: 0x84 (всегда)
          * S: 0x85 (всегда)
          * T: 0x86 (всегда)
          * P (переход): 0x87
          * P (параметр G-цикла): 0x07
          * F (технологич.): 0x88
          * F (параметр G-цикла): 0x08
          * X: 0x01 (без *), 0x81 (со *)
          * Z: 0x02 (без *), 0x82 (со *)
          * G (режимная, G94/95/97): 0x83 (без *)
          * G (цикловая, G2-G93): 0x03 (со *)
        - Старший байт ((word0 >> 8) & 0xFF): значение
    
    Формулы декодирования значения:
      M/G/T: BCD_decode(value_byte) — значение 0-99
      X/Z (малые, word1==0): value_byte (0-255)
      X/Z (большие, word1!=0): (word1_lo << 8) | val_byte, знаковое ±32768
      F/S/P (малые): (word1_lo << 8) | val_byte — беззнаковое до 65535
      P в составе G-цикла (0x07): как P

    [1.6.9] Исправлено:
      - F/S/P: формула (word1_lo << 8) | val_byte (использовать только младший байт word1)
      - X/Z: формула (word1_lo << 8) | val_byte, знаковое при word1_hi > 0x7F
      - Добавлены коды 0x07 → P, 0x08 → F (параметры в составе G-цикла)
    """

    # [1.6.9] Полные коды адресов + коды для G-циклов
    CODE_TO_ADDR = {
        0x84: 'M', 0x85: 'S', 0x86: 'T', 0x87: 'P', 0x88: 'F',
        0x01: 'X', 0x02: 'Z', 0x03: 'G',
        0x07: 'P', 0x08: 'F',  # параметры в составе G-цикла
    }

    # [1.6.9] Коды, у которых младшая версия (0x8X) = отдельная команда
    AXIS_CODES = {0x01: 'X', 0x02: 'Z', 0x81: 'X', 0x82: 'Z'}
    
    # [1.6.9] Коды, у которых младшая = G-цикл, старшая = отдельная команда
    MODE_CODES = {0x03: 'G_STAR', 0x83: 'G_NO_STAR'}
    
    # [1.6.9] Коды G-циклов: младшие
    G_CYCLE_CODES = {0x07: 'P', 0x08: 'F'}

    # [1.6.9] Режимные G-функции (всегда без *)
    MODAL_G_CODES = {94, 95, 97}

    EMPTY_FRAME = (0x8000, 0x0000)
    EMPTY_FRAME_ALT = (0x0080, 0x0000)  # альтернативный пустой кадр (очищенный вручную)

    @staticmethod
    def is_empty_frame(word0, word1):
        """Проверяет, является ли кадр пустым."""
        return (word0, word1) in (Nc31RamDecompiler.EMPTY_FRAME, Nc31RamDecompiler.EMPTY_FRAME_ALT)

    @staticmethod
    def bcd_decode(byte):
        """Декодирует BCD байт в число 0-99."""
        return (byte >> 4) * 10 + (byte & 0x0F)

    @staticmethod
    def decode_frame(word0, word1):
        """
        Декодирует один кадр (2 слова) в строку УП.
        Возвращает строку типа 'M0', 'X100*', 'G25*', 'P300' или None.
        [1.6.9] Исправлены формулы F/S/P и X/Z, добавлены 0x07/0x08
        """
        # Пустой кадр
        if Nc31RamDecompiler.is_empty_frame(word0, word1):
            return None

        # Нулевой кадр (конец данных)
        if word0 == 0 and word1 == 0:
            return None

        # Извлекаем байты
        code_byte = word0 & 0xFF          # младший байт = код адреса
        value_byte = (word0 >> 8) & 0xFF  # старший байт = значение
        word1_lo = word1 & 0xFF           # младший байт word1
        word1_hi = (word1 >> 8) & 0xFF    # старший байт word1

        # [1.6.9] Определяем адрес и модификатор *
        has_star = False
        addr = None
        mod = ''
        error_marker = ""

        # [1.7.0] Декодируем адрес и модификатор из кода адреса
        if code_byte in (0x01, 0x81, 0x31, 0xB1, 0x41, 0xC1, 0x51, 0xD1, 0x61, 0xE1):
            # X с модификаторами
            has_star = not bool(code_byte & 0x80)  # 0x81=нет *, 0x01=*
            mod_idx = (code_byte >> 4) & 0x07
            MOD_CHARS = {0: '', 3: '#', 4: '"', 5: '<', 6: '>'}
            mod = MOD_CHARS.get(mod_idx, '?')
            addr = 'X'
        elif code_byte in (0x02, 0x82, 0x32, 0xB2, 0x42, 0xC2, 0x52, 0xD2, 0x62, 0xE2):
            # Z с модификаторами
            has_star = not bool(code_byte & 0x80)  # 0x82=нет *, 0x02=*
            mod_idx = (code_byte >> 4) & 0x07
            MOD_CHARS = {0: '', 3: '#', 4: '"', 5: '<', 6: '>'}
            mod = MOD_CHARS.get(mod_idx, '?')
            addr = 'Z'
        elif code_byte in (0x07, 0x87):
            # P
            addr = 'P'
            has_star = not bool(code_byte & 0x80)
        elif code_byte in (0x08, 0x88):
            # F
            addr = 'F'
            has_star = not bool(code_byte & 0x80)
        elif code_byte in Nc31RamDecompiler.MODE_CODES:
            mode_type = Nc31RamDecompiler.MODE_CODES[code_byte]
            addr = 'G'
            g_value = Nc31RamDecompiler.bcd_decode(value_byte)
            if mode_type == 'G_STAR':
                has_star = True
            else:  # G_NO_STAR
                has_star = False

        # 3) Проверяем параметры G-циклов (0x07 = P, 0x08 = F)
        elif code_byte in (0x07, 0x08):
            addr = Nc31RamDecompiler.G_CYCLE_CODES.get(code_byte)
            # 0x07/P, 0x08/F → со *, 0x87/P, 0x88/F → без *
            has_star = not bool(code_byte & 0x80)

        # 4) Старшие коды M/S/T/P/F
        elif code_byte >= 0x84:
            addr = Nc31RamDecompiler.CODE_TO_ADDR.get(code_byte)
            # M/S/T/P/F всегда без *
            has_star = False

        else:
            # Неизвестный код
            return f"?{word0:04X}:{word1:04X}"

        if addr is None:
            return f"?{word0:04X}:{word1:04X}"

        # [1.6.9] Декодируем значение в зависимости от адреса
        if addr in ('M', 'G', 'T'):
            # BCD значение в старшем байте word0
            value = Nc31RamDecompiler.bcd_decode(value_byte)

        elif addr in ('X', 'Z'):
            # Декодирование значения X/Z
            # word1 * 256 + value_byte
            word1_lo = word1 & 0xFF
            if word1_lo >= 128:
                value = (word1_lo - 256) * 256 + value_byte
            else:
                value = word1 * 256 + value_byte

        elif addr in ('P', 'F'):
            # [1.7.0] DEC-кодирование: word0_hi + word1_lo * 256
            word0_hi = (word0 >> 8) & 0xFF
            word1_lo = word1 & 0xFF
            value = word0_hi + word1_lo * 256

        elif addr in ('S',):
            # [1.7.0] BCD-кодирование: word0_hi + word1_lo*100 + word1_hi*10000
            word0_hi = (word0 >> 8) & 0xFF
            word1_hi = (word1 >> 8) & 0xFF
            word1_lo = word1 & 0xFF
            value = (Nc31RamDecompiler.bcd_decode(word0_hi)
                     + Nc31RamDecompiler.bcd_decode(word1_lo) * 100
                     + Nc31RamDecompiler.bcd_decode(word1_hi) * 10000)

        else:
            value = word1

        # Формируем строку
        star = '*' if has_star else ''
        return f"{addr}{mod}{value}{star}{error_marker}"

    @staticmethod
    def decode_zone(dump, zone_slot):
        """
        Декодирует зону ОЗУ.
        Возвращает список кортежей: (word0, word1, decoded_text)
        """
        start_word = zone_slot['start_word']
        end_word = zone_slot['end_word']
        capacity = zone_slot['capacity']
        data_start = start_word * 2
        data_end = (end_word + 2) * 2
        frames = []
        addr = data_start
        frame_count = 0
        while addr < data_end and frame_count < capacity:
            word0 = dump.get_word(addr)
            word1 = dump.get_word(addr + 2)
            # Нулевой кадр (0000:0000) — всегда конец данных
            if word0 == 0 and word1 == 0:
                break
            # Пустые кадры (8000:0000, 0080:0000) — добавляем как пробел
            if Nc31RamDecompiler.is_empty_frame(word0, word1):
                frames.append((word0, word1, " "))
                addr += 4
                frame_count += 1
                continue
            frame_text = Nc31RamDecompiler.decode_frame(word0, word1)
            if frame_text:
                frames.append((word0, word1, frame_text))
            addr += 4
            frame_count += 1
        return frames

    @staticmethod
    def get_program_name(dump, zone_slot):
        """
        Читает имя программы из первых 4 слов (8 байт) зоны.
        Возвращает строку или '' если пусто.
        """
        start_word = zone_slot['start_word']
        data_start = start_word * 2
        name_bytes = bytearray()
        for i in range(4):
            word = dump.get_word(data_start + i * 2)
            name_bytes.append(word & 0xFF)
            name_bytes.append((word >> 8) & 0xFF)
        try:
            return name_bytes.decode('ascii', errors='replace').strip()
        except Exception:
            return ''

    @staticmethod
    def save_program_name(dump, zone_slot, name):
        """
        Записывает имя программы в первые 4 слова (8 байт) зоны.
        """
        start_word = zone_slot['start_word']
        data_start = start_word * 2
        name_bytes = name.encode('ascii', errors='replace')[:8].ljust(8, b'\x00')
        for i in range(4):
            word = name_bytes[i * 2] | (name_bytes[i * 2 + 1] << 8)
            dump.set_word(data_start + i * 2, word)

    @staticmethod
    def zone_to_text(dump, zone_slot, add_numbers=True, show_hex=True):
        """
        Преобразует зону в текст УП с выравниванием колонок.
        Формат: N0000  X#-000000      0084:0000
        Колонки:
          1. Номер кадра: 5 знаков (справа)
          2. Пробел: 1
          3. Адрес+значение+модификаторы: 12 знаков (справа)
          4. Пробелы: 2
          5. Hex-коды: 11 знаков (отладка, будет убрана)
        """
        frames = Nc31RamDecompiler.decode_zone(dump, zone_slot)
        if not frames:
            return "; Зона пуста"
        lines = []
        for i, (word0, word1, frame_text) in enumerate(frames):
            if add_numbers:
                # Колонка 1: номер кадра (5 знаков справа, с буквой N)
                line = f"N{i:04d}"
            else:
                line = ""

            # Колонка 2: пробел (1)
            line += " "

            # Колонка 3: адрес+значение+модификаторы (12 знаков справа)
            line += f"{frame_text:>12s}"

            if show_hex:
                # Колонка 4: пробелы (2)
                line += "  "
                # Колонка 4: hex-коды (11 знаков, для отладки)
                line += f"{word0:04X}:{word1:04X}"

            lines.append(line)
        return '\n'.join(lines)
    
# ======================================================================
# [1.6.9] КОМПИЛЯТОР УП НЦ31М (исправлены формулы F/S/P/X/Z, добавлены 0x07/0x08)
# ======================================================================
class Nc31RamCompiler:
    """
    Компилятор текстовой УП НЦ31М → бинарный формат ОЗУ.
    [1.6.9] Исправлены формулы F/S/P и X/Z, добавлены коды 0x07/0x08
    """
    # [1.6.9] Коды для отдельных команд
    CODE_M = 0x84
    CODE_S = 0x85
    CODE_T = 0x86
    CODE_P = 0x87  # безусловный переход
    CODE_F = 0x88  # технологическая функция
    CODE_X = 0x01
    CODE_Z = 0x02
    CODE_G = 0x03  # цикловая G (со *)
    
    # [1.6.9] Коды для параметров в составе G-цикла
    CODE_P_GCYCLE = 0x07  # P в составе G-цикла
    CODE_F_GCYCLE = 0x08  # F в составе G-цикла

    # [1.6.9] Режимные G-функции (всегда без *)
    MODAL_G_CODES = {94, 95, 97}

    ADDR_TO_CODE = {
        'M': CODE_M, 'S': CODE_S, 'T': CODE_T, 'P': CODE_P, 'F': CODE_F,
        'X': CODE_X, 'Z': CODE_Z, 'G': CODE_G,
    }
    
    @staticmethod
    def bcd_encode(value):
        """Кодирует число 0-99 в BCD байт."""
        if value < 0 or value > 99:
            raise ValueError(f"BCD: {value} вне 0..99")
        return ((value // 10) << 4) | (value % 10)
    
    @staticmethod
    def parse_word(token):
        """
        Парсит токен УП.
        Возвращает (addr, value, has_star) или None.
        """
        import re
        m = re.match(r'^([A-Za-z])(\d+)(\*?)$', token)
        if not m:
            return None
        addr = m.group(1).upper()
        value = int(m.group(2))
        has_star = bool(m.group(3))
        return addr, value, has_star
    
    @staticmethod
    def compile_text(text, program_name=''):
        """
        Компилирует текст УП в бинарный блок для ОЗУ НЦ31М.
        Возвращает (binary_block: bytes, stats: dict).
        [1.6.8] Исправлена логика G-функций
        """
        text = text.replace('\r\n', '\n').replace('\r', '\n')
        frames = []
        for line in text.split('\n'):
            line = line.strip()
            if not line:
                continue
            line = re.sub(r'^N\d+\s*', '', line)
            tokens = line.split()
            if tokens:
                frames.append(tokens)
        
        all_records = []
        warnings = []
        encoded_frames = 0
        skipped_frames = 0
        
        for i, tokens in enumerate(frames):
            frame_records = []
            frame_has_error = False
            for tok in tokens:
                # [1.7.0] Поддержка модификаторов X/Z: #, ", <, >
                match = re.match(r'^([XZ])([#"<>]?)(-?\d+)$', tok, re.I)
                if match:
                    addr = match.group(1).upper()
                    mod_char = match.group(2)
                    value = int(match.group(3))
                    has_star = False
                    MOD_MAP = {'': 0, '#': 3, '"': 4, '<': 5, '>': 6}
                    mod_idx = MOD_MAP.get(mod_char, 0)
                    code = Nc31RamCompiler.ADDR_TO_CODE[addr] | (mod_idx << 4)
                    code_byte = code
                else:
                    parsed = Nc31RamCompiler.parse_word(tok)
                    if parsed is None:
                        warnings.append(f"  ⚠  Кадр {i+1}: не разобрать '{tok}'")
                        continue

                    addr, value, has_star = parsed

                    if addr not in Nc31RamCompiler.ADDR_TO_CODE:
                        warnings.append(f"  ⚠  Кадр {i+1}: адрес '{addr}' неизвестен")
                        frame_has_error = True
                        continue

                    code = Nc31RamCompiler.ADDR_TO_CODE[addr]
                    code_byte = code
                # [1.6.8] Логика звёздочки для G-функций
                if addr == 'G':
                    if value in Nc31RamCompiler.MODAL_G_CODES:
                        # Режимная G — всегда без *
                        if has_star:
                            warnings.append(f"  ⚠  Кадр {i+1}: '{tok}' — режимная G со *, пропуск")
                            frame_has_error = True
                            continue
                        code = 0x83  # с битом 0x80
                    else:
                        # Цикловая G — всегда со *
                        if not has_star:
                            warnings.append(f"  ⚠  Кадр {i+1}: '{tok}' — цикловая G без *, добавляем *")
                            has_star = True
                        code = 0x03  # без бита 0x80
                elif addr in ('X', 'Z'):
                    # X/Z: * не кодируется в binary (определяется контекстом)
                    # 0x81 = X, 0x82 = Z (без учёта *)
                    code = Nc31RamCompiler.ADDR_TO_CODE[addr]  # 0x01 или 0x02
                # M/S/T/P/F: бит 0x80 уже часть кода адреса

                # [1.6.9] Кодируем значение в зависимости от адреса
                if addr in ('M', 'G', 'T'):
                    # BCD в старшем байте word0
                    try:
                        bcd = Nc31RamCompiler.bcd_encode(value)
                        word0 = (bcd << 8) | code
                        word1 = 0x0000
                    except ValueError as e:
                        warnings.append(f"  ⚠  Кадр {i+1}: '{tok}' — {e}")
                        frame_has_error = True
                        continue
                elif addr in ('X', 'Z'):
                    # Кодируем X/Z с поддержкой модификаторов (#, ", <, >)
                    # code_byte уже содержит модификатор и бит *
                    if value < 0:
                        abs_val = abs(value)
                        word1_pos = abs_val // 256
                        value_byte_pos = abs_val % 256
                        value_byte = 256 - value_byte_pos
                        word1 = (255 - word1_pos) & 0xFF
                        word0 = (value_byte << 8) | code_byte
                    elif value == 0:
                        word0 = code_byte
                        word1 = 0x0000
                    else:
                        # Обычные модификаторы или без модификатора
                        word1 = value // 256
                        value_byte = value % 256
                        if word1 == 0:
                            word0 = (value_byte << 8) | code_byte
                        else:
                            word0 = (value_byte << 8) | (code_byte | (value_byte & 0x01))
                elif addr in ('P', 'F'):
                    # [1.7.0] DEC-кодирование: value_byte = value & 0xFF, word1_lo = (value >> 8) & 0xFF
                    # 0x87/P, 0x88/F — без *, 0x07/P, 0x08/F — со *
                    if value < 0 or value > 65535:
                        warnings.append(f"  ⚠  Кадр {i+1}: '{tok}' — значение вне 0..65535")
                        frame_has_error = True
                        continue
                    value_byte = (value & 0xFF) | code  # code = 0x87 или 0x88
                    word1_lo = (value >> 8) & 0xFF
                    word0 = (value_byte << 8) | (code & 0x07)
                    word1 = word1_lo
                elif addr in ('S',):
                    # [1.7.0] BCD-кодирование: word0_hi = value%100, word1 = value//100
                    word0_dec = value % 100
                    word1_dec = value // 100
                    word0_hi_bcd = (word0_dec // 10) << 4 | (word0_dec % 10)
                    word1_lo_bcd = ((word1_dec % 100) // 10) << 4 | ((word1_dec % 100) % 10)
                    word1_hi_bcd = (((word1_dec // 100) % 100) // 10) << 4 | (((word1_dec // 100) % 100) % 10)
                    word0 = (word0_hi_bcd << 8) | code
                    word1 = (word1_hi_bcd << 8) | word1_lo_bcd
                else:
                    word0 = code
                    word1 = value
                
                # Запись little-endian (как в дампе НЦ31М)
                frame_records.append(bytes([
                    word0 & 0xFF,          # младший байт word0
                    (word0 >> 8) & 0xFF,   # старший байт word0
                    word1 & 0xFF,          # младший байт word1
                    (word1 >> 8) & 0xFF    # старший байт word1
                ]))
            
            if frame_has_error and not frame_records:
                skipped_frames += 1
            else:
                all_records.extend(frame_records)
                encoded_frames += 1
        
        block = bytearray()
        for rec in all_records:
            block.extend(rec)
        
        stats = {
            'total_frames': len(frames),
            'encoded_frames': encoded_frames,
            'skipped_frames': skipped_frames,
            'total_records': len(all_records),
            'block_size': len(block),
            'warnings': warnings,
        }
        return bytes(block), stats

# ======================================================================
# [1.6.2] КАРТА ЗОН НЦ31М — все 12 зон (0-11)
# ======================================================================
ZONE_SLOTS = {
    0:  {'start_word': 0x45A7, 'end_word': 0x4799, 'capacity': 250},
    1:  {'start_word': 0x479D, 'end_word': 0x498F, 'capacity': 250},
    2:  {'start_word': 0x4993, 'end_word': 0x4B85, 'capacity': 250},
    3:  {'start_word': 0x4B89, 'end_word': 0x4D7B, 'capacity': 250},
    4:  {'start_word': 0x5000, 'end_word': 0x51F2, 'capacity': 250},
    5:  {'start_word': 0x51F6, 'end_word': 0x53E8, 'capacity': 250},
    6:  {'start_word': 0x53EC, 'end_word': 0x55DE, 'capacity': 250},
    7:  {'start_word': 0x55E2, 'end_word': 0x57D4, 'capacity': 250},
    8:  {'start_word': 0x57D8, 'end_word': 0x59CA, 'capacity': 250},
    9:  {'start_word': 0x59CE, 'end_word': 0x5BC0, 'capacity': 250},
    10: {'start_word': 0x5BC4, 'end_word': 0x5DB6, 'capacity': 250},
    11: {'start_word': 0x5DBA, 'end_word': 0x5FAC, 'capacity': 250},
}

ZONE_SLOTS_RAM = ZONE_SLOTS

OP_ZONE_ADDR = 0x4320
EMPTY_FRAME = (0x8000, 0x0000)
ADR_RE = re.compile(r'^ADR\s+([0-9A-Fa-f]{4})\s*:\s*(.*)$')
WORD_RE = re.compile(r'[0-9A-Fa-f]{4}')

# ======================================================================
# ПАРСЕР КОНТЕЙНЕРА НЦ31М (FA...F5)
# ======================================================================
class Nc31mContainer:
    def __init__(self):
        self.program_name = ''
        self.data_bytes = b''
        self.ascii_tail = b''
        self.found_f5 = False
        self.valid = False

    @classmethod
    def parse(cls, raw_bytes: bytes):
        c = cls()
        if len(raw_bytes) < 25:
            c.ascii_tail = raw_bytes
            return c
        fa_pos = -1
        for i in range(len(raw_bytes) - 24):
            if raw_bytes[i] == 0xFA:
                fa_pos = i
                break
        if fa_pos < 0:
            c.ascii_tail = raw_bytes
            return c
        if fa_pos > 0:
            c.ascii_tail = raw_bytes[:fa_pos]
        name_bytes = raw_bytes[fa_pos + 1: fa_pos + 21]
        c.program_name = name_bytes.decode('ascii', errors='replace').strip()
        if raw_bytes[fa_pos + 21] != 0xFB or raw_bytes[fa_pos + 22] != 0x00:
            c.ascii_tail = raw_bytes[fa_pos:]
            return c
        data_start = fa_pos + 23
        f5_pos = -1
        for i in range(len(raw_bytes) - 1, data_start - 1, -1):
            if raw_bytes[i] == 0xF5:
                f5_pos = i
                break
        if f5_pos < 0:
            c.data_bytes = raw_bytes[data_start:]
            c.valid = False
        else:
            c.data_bytes = raw_bytes[data_start:f5_pos]
            c.ascii_tail = raw_bytes[f5_pos + 1:]
            c.found_f5 = True
            c.valid = True
        return c

    def summary(self):
        lines = []
        lines.append(f"Имя программы: «{self.program_name}»")
        lines.append(f"Данных: {len(self.data_bytes)} байт")
        lines.append(f"Контейнер: {'✅ валидный (FA...F5)' if self.valid else '⚠ неполный'}")
        if self.ascii_tail:
            tail_text = self.ascii_tail.decode('ascii', errors='replace').strip()
            if tail_text:
                lines.append(f"ASCII-хвост: «{tail_text[:60]}»")
        return '\n'.join(lines)



# ======================================================================
# ПАТЧЕР ДАМПА ОЗУ НЦ31М
# ======================================================================
class RamDump:
    FULL_WORDS = 0x10000 // 2

    def __init__(self):
        self.words = [0] * self.FULL_WORDS
        self.source = None
        self.header_lines = []

    @classmethod
    def parse_text(cls, text):
        d = cls()
        for line in text.splitlines():
            s = line.strip()
            if not s:
                continue
            m = ADR_RE.match(s)
            if not m:
                d.header_lines.append(s)
                continue
            base = int(m.group(1), 16)
            for j, wm in enumerate(WORD_RE.finditer(m.group(2))):
                w = int(wm.group(0), 16)
                addr = base + j * 2
                if addr < 0x10000:
                    d.words[addr // 2] = w
        return d

    @classmethod
    def from_binary(cls, data, base=0):
        """[1.6.4] Читаем слова как LITTLE-endian (как в оригинальном дампе)."""
        d = cls()
        for i in range(0, len(data) - 1, 2):
            addr = base + i
            if addr < 0x10000:
                # Little-endian: младший байт первый
                d.words[addr // 2] = data[i] | (data[i + 1] << 8)
        return d
    
    def to_binary(self, start=0, end=0x10000):
        """[1.6.4] Пишем слова как LITTLE-endian."""
        out = bytearray()
        for a in range(start & ~1, min(end, 0x10000), 2):
            w = self.words[a // 2]
            out.append(w & 0xFF)          # младший байт
            out.append((w >> 8) & 0xFF)   # старший байт
        return bytes(out)

    def to_text(self):
        lines = list(self.header_lines)
        for a in range(0, 0x10000, 16):
            ws = ' '.join(f'{self.words[(a + i) // 2]:04X}' for i in range(0, 16, 2))
            lines.append(f"ADR {a:04X}:{ws}")
        return '\n'.join(lines)

    def get_word(self, addr):
        return self.words[(addr & 0xFFFE) // 2]

    def set_word(self, addr, val):
        self.words[(addr & 0xFFFE) // 2] = val & 0xFFFF

    def get_bytes(self, addr, n):
        """[1.6.4] Little-endian."""
        out = bytearray()
        for i in range(0, n - 1, 2):
            w = self.get_word(addr + i)
            out.append(w & 0xFF)
            out.append((w >> 8) & 0xFF)
        return bytes(out)
    
    def set_bytes(self, addr, data):
        """[1.6.4] Little-endian."""
        for i in range(0, len(data) - 1, 2):
            self.set_word(addr + i, data[i] | (data[i + 1] << 8))

    def find_word(self, val, start=0, end=0x10000):
        for a in range(start & ~1, min(end, 0x10000), 2):
            if self.words[a // 2] == val:
                return a
        return None

    def count_nonzero(self, start=0, end=0x10000):
        return sum(1 for a in range(start, min(end, 0x10000), 2)
                   if self.words[a // 2] != 0)

class ZoneMap:
    def __init__(self, dump, ram_start=0x4000, ram_end=0x6000, use_ram_only=True):
        self.dump = dump
        self.ram_start = ram_start
        self.ram_end = ram_end
        self.zones = []
        self.use_ram_only = use_ram_only
        self.scan()

    def scan(self):
        self.zones = []
        slots = ZONE_SLOTS_RAM if self.use_ram_only else ZONE_SLOTS
        for zone_num, slot in slots.items():
            start_word = slot['start_word']
            end_word = slot['end_word']
            capacity = slot['capacity']
            data_start = start_word * 2
            data_end = (end_word + 2) * 2
            non_empty = 0
            a = data_start
            for _ in range(capacity):
                w0 = self.dump.get_word(a)
                w1 = self.dump.get_word(a + 2)
                if (w0, w1) != EMPTY_FRAME and (w0 != 0 or w1 != 0):
                    non_empty += 1
                a += 4
            self.zones.append({
                'number': zone_num, 'data_start': data_start,
                'data_end': data_end, 'capacity': capacity,
                'non_empty_frames': non_empty,
            })

    def all(self):
        return sorted(self.zones, key=lambda z: z['number'])

    def summary(self):
        lines = [f"Найдено зон: {len(self.zones)} "
                 f"({'ОЗУ 0-3' if self.use_ram_only else 'все 0-11'})"]
        for z in self.zones:
            status = "🟢 ПУСТА" if z['non_empty_frames'] == 0 else f"🟡 {z['non_empty_frames']} кадров"
            lines.append(
                f"  Зона {z['number']:>2}: "
                f"адреса {z['data_start']:04X}h–{z['data_end']:04X}h, "
                f"ёмкость {z['capacity']} кадров, {status}"
            )
        return '\n'.join(lines)

# ======================================================================
# [1.6.3] ПРИЁМНИК ДАМПА (исправлено: не останавливаться на первом F5)
# ======================================================================
class RamDumpReceiver:
    """
    Слушает порт и принимает бинарный дамп ОЗУ НЦ31М.
    Команду ~+6 оператор вводит САМ на стойке!
    Терминал только ждёт поток данных.
    [1.6.3] Исправлено: используем таймаут вместо поиска F5
    """
    def __init__(self, terminal, log_cb=None):
        self.terminal = terminal
        self.log = log_cb or (lambda m, l='INFO': None)
        self.is_receiving = False
        self.raw_bytes = b''
        self.container = None
        self.dump = None
        self.idle_timeout = 30.0  # [1.6.3] увеличен до 30 секунд
        self.hard_timeout = 180.0

    def start(self):
        if self.is_receiving:
            return False
        if not self.terminal.is_connected:
            self.log("❌ Порт не подключён", "ERROR")
            return False
        self.is_receiving = True
        self.raw_bytes = b''
        self.container = None
        self.dump = None
        threading.Thread(target=self._loop, daemon=True).start()
        return True

    def _loop(self):
        try:
            self.terminal.clear_buffers()
            self.log("👂 Слушаю порт... (оператор вводит ~+6 на стойке)", "INFO")
            buf = bytearray()
            start = time.time()
            last = time.time()
            f5_count = 0

            while self.is_receiving:
                now = time.time()
                if now - start > self.hard_timeout:
                    self.log("⚠ Таймаут приёма (180 с)", "WARN")
                    break

                data = self.terminal.read_available()
                if data:
                    last = now
                    buf.extend(data)
                    self.log(f"RX-RAW: +{len(data)} Б (всего {len(buf)})", "RX")
                    
                    # [1.6.3] Считаем F5, но не останавливаемся
                    f5_count += data.count(0xF5)
                    if f5_count == 1:
                        self.log(f"ℹ Найден первый F5 (offset {len(buf)-1})", "INFO")
                    elif f5_count > 1:
                        self.log(f"ℹ Найдено F5: {f5_count} (продолжаем приём)", "INFO")

                elif buf and (now - last) > self.idle_timeout:
                    self.log(f"ℹ Пауза {self.idle_timeout:.0f} с — приём завершён", "INFO")
                    break

                time.sleep(0.02)

            self.raw_bytes = bytes(buf)

            if self.raw_bytes:
                self.container = Nc31mContainer.parse(self.raw_bytes)
                self.log(f"📦 Контейнер: {self.container.summary()}", "INFO")

                if self.container.data_bytes:
                    self.dump = RamDump.from_binary(self.container.data_bytes, base=0x45A7 * 2)
                    nz = self.dump.count_nonzero(0x4000, 0x6000)
                    self.log(f"📥 Дамп ОЗУ: {len(self.container.data_bytes)} Б, "
                             f"{nz} ненулевых слов", "INFO")
                else:
                    self.log("⚠ Контейнер не содержит данных", "WARN")
            else:
                self.log("❌ Данных не получено", "ERROR")

        except Exception as e:
            self.log(f"❌ Ошибка приёма: {e}", "ERROR")
        finally:
            self.is_receiving = False

    def stop(self):
        self.is_receiving = False

    def save_raw(self, filepath):
        try:
            with open(filepath, 'wb') as f:
                f.write(self.raw_bytes)
            self.log(f"💾 Сохранено: {filepath} ({len(self.raw_bytes)} Б)", "INFO")
            return True
        except Exception as e:
            self.log(f"❌ Ошибка сохранения: {e}", "ERROR")
            return False

# ======================================================================
# HEX-ПРОСМОТРЩИК
# ======================================================================
class HexViewerDialog(tk.Toplevel):
    BYTES_PER_LINE = 16

    def __init__(self, parent, raw_bytes: bytes, title="HEX-просмотр", container=None):
        super().__init__(parent)
        self.title(f"🔍 {title} — {len(raw_bytes)} байт")
        self.geometry("1000x700")
        self.configure(bg="#111")
        self.transient(parent)
        self.raw_bytes = raw_bytes
        self.container = container
        self._setup_ui()

    def _setup_ui(self):
        top = tk.Frame(self, bg="#111")
        top.pack(fill=tk.X, padx=10, pady=8)

        tk.Label(top, text=f"🔍 HEX-ДАМП: {len(self.raw_bytes)} байт",
                 bg="#111", fg="#0ff", font=("Consolas", 12, "bold")).pack(side=tk.LEFT)

        btns = tk.Frame(top, bg="#111")
        btns.pack(side=tk.RIGHT)
        tk.Button(btns, text="💾 .bin", bg="#004488", fg="#fff",
                  command=self._save_bin).pack(side=tk.LEFT, padx=2)
        tk.Button(btns, text="💾 .hex", bg="#004488", fg="#fff",
                  command=self._save_hex).pack(side=tk.LEFT, padx=2)

        if self.container:
            info_frame = tk.Frame(self, bg="#1c2833", padx=8, pady=3)
            info_frame.pack(fill=tk.X, padx=10, pady=4)
            info_lines = []
            info_lines.append(f"📦 Имя программы: «{self.container.program_name}»")
            info_lines.append(f"📊 Размер данных: {len(self.container.data_bytes)} байт")
            info_lines.append(f"{'✅' if self.container.valid else '⚠'} Контейнер: "
                             f"{'FA...F5 найден' if self.container.valid else 'неполный'}")
            if self.container.ascii_tail:
                tail = self.container.ascii_tail.decode('ascii', errors='replace').strip()
                if tail:
                    info_lines.append(f"📝 ASCII-хвост: «{tail[:80]}»")
            tk.Label(info_frame, text='\n'.join(info_lines),
                     bg="#1c2833", fg="#fa0", font=("Consolas", 9),
                     justify=tk.LEFT).pack(anchor="w")

        search_frame = tk.Frame(self, bg="#1c2833", padx=8, pady=3)
        search_frame.pack(fill=tk.X, padx=10, pady=4)
        tk.Label(search_frame, text="🔍 Поиск HEX (напр. 8400):",
                 bg="#1c2833", fg="#fa0", font=("Consolas", 9)).pack(side=tk.LEFT)
        self.search_var = tk.StringVar()
        self.search_var.trace_add('write', lambda *a: self._search_live())
        tk.Entry(search_frame, textvariable=self.search_var, bg="#222", fg="#fff",
                 font=("Consolas", 10), width=20).pack(side=tk.LEFT, padx=5)
        self.search_info = tk.Label(search_frame, text="", bg="#1c2833", fg="#0f0",
                                    font=("Consolas", 9))
        self.search_info.pack(side=tk.LEFT, padx=10)
        tk.Button(search_frame, text="⬇ След.", bg="#444", fg="#fff",
                  command=self._search_next).pack(side=tk.LEFT, padx=2)

        legend = tk.Frame(self, bg="#111")
        legend.pack(fill=tk.X, padx=10, pady=2)
        for text, color in [("FA — начало", "#ff6b6b"), ("FB — конец шапки", "#4fc3f7"),
                            ("F5 — конец", "#ff6b6b"), ("Слова связи", "#ffd93d")]:
            tk.Label(legend, text=text, bg="#111", fg=color,
                     font=("Consolas", 8, "bold")).pack(side=tk.LEFT, padx=8)

        hex_frame = tk.Frame(self, bg="#111")
        hex_frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=5)

        xscroll = tk.Scrollbar(hex_frame, orient=tk.HORIZONTAL)
        xscroll.pack(side=tk.BOTTOM, fill=tk.X)
        yscroll = tk.Scrollbar(hex_frame, orient=tk.VERTICAL)
        yscroll.pack(side=tk.RIGHT, fill=tk.Y)

        self.hex_text = tk.Text(hex_frame, bg="#0a0a0a", fg="#cfe3d8",
                                font=("Consolas", 10), wrap=tk.NONE,
                                xscrollcommand=xscroll.set,
                                yscrollcommand=yscroll.set,
                                state=tk.DISABLED)
        self.hex_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        xscroll.config(command=self.hex_text.xview)
        yscroll.config(command=self.hex_text.yview)

        self.hex_text.tag_configure('addr', foreground="#6a9955")
        self.hex_text.tag_configure('hex', foreground="#cfe3d8")
        self.hex_text.tag_configure('ascii', foreground="#d4d4d4")
        self.hex_text.tag_configure('separator', foreground="#555555")
        self.hex_text.tag_configure('highlight', background="#444400", foreground="#ffff00")
        self.hex_text.tag_configure('fa', foreground="#ff6b6b", font=("Consolas", 10, "bold"))
        self.hex_text.tag_configure('f5', foreground="#ff6b6b", font=("Consolas", 10, "bold"))
        self.hex_text.tag_configure('fb', foreground="#4fc3f7", font=("Consolas", 10, "bold"))
        self.hex_text.tag_configure('link_word', foreground="#ffd93d")
        self.hex_text.tag_configure('tail_section', foreground="#888888")

        self._render()

    def _render(self):
        self.hex_text.config(state=tk.NORMAL)
        self.hex_text.delete('1.0', tk.END)

        self.hex_text.insert(tk.END, "АДРЕС   ", 'addr')
        hex_header = ' '.join(f'{i:02X}' for i in range(self.BYTES_PER_LINE))
        self.hex_text.insert(tk.END, hex_header, 'hex')
        self.hex_text.insert(tk.END, "  │  ", 'separator')
        self.hex_text.insert(tk.END, "0123456789ABCDEF", 'ascii')
        self.hex_text.insert(tk.END, '\n')
        self.hex_text.insert(tk.END, "─" * 75 + '\n', 'separator')

        link_word_positions = set()
        if self.container and self.container.data_bytes:
            ZONE_SIZE = 1000
            for i in range(4):
                link_offset = (i + 1) * ZONE_SIZE - 2
                if link_offset < len(self.container.data_bytes):
                    link_word_positions.add(link_offset)
                    link_word_positions.add(link_offset + 1)

        fa_pos = -1
        f5_pos = -1
        fb_pos = -1
        if self.container:
            fa_pos = self.raw_bytes.find(b'\xFA')
            if fa_pos >= 0:
                fb_pos = self.raw_bytes.find(b'\xFB', fa_pos)
                f5_pos = self.raw_bytes.rfind(b'\xF5')

        bpl = self.BYTES_PER_LINE
        for offset in range(0, len(self.raw_bytes), bpl):
            chunk = self.raw_bytes[offset:offset + bpl]

            self.hex_text.insert(tk.END, f"{offset:06X}  ", 'addr')

            for i, b in enumerate(chunk):
                abs_pos = offset + i
                if abs_pos == fa_pos:
                    tag = 'fa'
                elif abs_pos == f5_pos:
                    tag = 'f5'
                elif abs_pos == fb_pos:
                    tag = 'fb'
                elif abs_pos in link_word_positions:
                    tag = 'link_word'
                else:
                    tag = 'hex'

                self.hex_text.insert(tk.END, f"{b:02X}", tag)
                if i == 7:
                    self.hex_text.insert(tk.END, "  ", 'hex')
                elif i < len(chunk) - 1:
                    self.hex_text.insert(tk.END, " ", 'hex')

            padding = bpl - len(chunk)
            if padding > 0:
                pad_str = "   " * padding
                if len(chunk) <= 8:
                    pad_str = "  " + pad_str
                self.hex_text.insert(tk.END, pad_str, 'hex')

            self.hex_text.insert(tk.END, " │ ", 'separator')

            ascii_str = ''
            for b in chunk:
                if 32 <= b < 127:
                    ascii_str += chr(b)
                else:
                    ascii_str += '·'
            self.hex_text.insert(tk.END, ascii_str, 'ascii')

            self.hex_text.insert(tk.END, '\n')

        if self.container and self.container.ascii_tail:
            tail = self.container.ascii_tail
            self.hex_text.insert(tk.END, "\n" + "─" * 75 + '\n', 'separator')
            self.hex_text.insert(tk.END, "ASCII-ХВОСТ МОНИТОРА СТОЙКИ:\n", 'tail_section')
            tail_text = tail.decode('ascii', errors='replace')
            self.hex_text.insert(tk.END, tail_text, 'tail_section')

        self.hex_text.config(state=tk.DISABLED)

    def _search_live(self):
        query = self.search_var.get().strip().replace(' ', '').upper()
        if len(query) < 2 or len(query) % 2 != 0:
            self.search_info.config(text="")
            self.hex_text.config(state=tk.NORMAL)
            self.hex_text.tag_remove('highlight', '1.0', tk.END)
            self.hex_text.config(state=tk.DISABLED)
            return
        try:
            search_bytes = bytes.fromhex(query)
        except ValueError:
            self.search_info.config(text="❌ Некорректный HEX", fg="#f44")
            return

        pos = self.raw_bytes.find(search_bytes)
        if pos < 0:
            self.search_info.config(text=f"❌ {query} не найдено", fg="#f44")
            self.hex_text.config(state=tk.NORMAL)
            self.hex_text.tag_remove('highlight', '1.0', tk.END)
            self.hex_text.config(state=tk.DISABLED)
            return

        self._highlight_at(pos, len(search_bytes))
        self.search_info.config(text=f"✅ Найдено на offset {pos:06X}h", fg="#0f0")

    def _search_next(self):
        query = self.search_var.get().strip().replace(' ', '').upper()
        if len(query) < 2 or len(query) % 2 != 0:
            return
        try:
            search_bytes = bytes.fromhex(query)
        except ValueError:
            return

        try:
            cursor_pos = self.hex_text.index(tk.INSERT)
            current_line = int(cursor_pos.split('.')[0])
            current_offset = (current_line - 3) * self.BYTES_PER_LINE
            if current_offset < 0:
                current_offset = 0
        except Exception:
            current_offset = 0

        pos = self.raw_bytes.find(search_bytes, current_offset + 1)
        if pos < 0:
            pos = self.raw_bytes.find(search_bytes)

        if pos < 0:
            self.search_info.config(text=f"❌ {query} не найдено", fg="#f44")
            return

        self._highlight_at(pos, len(search_bytes))
        self.search_info.config(text=f"✅ Offset {pos:06X}h", fg="#0f0")

    def _highlight_at(self, pos, length):
        line_no = pos // self.BYTES_PER_LINE + 3
        col_in_line = pos % self.BYTES_PER_LINE

        col_start = 8 + col_in_line * 3
        if col_in_line > 8:
            col_start += 2

        bytes_to_highlight = min(length, self.BYTES_PER_LINE - col_in_line)
        col_end = col_start + bytes_to_highlight * 3 - 1

        self.hex_text.config(state=tk.NORMAL)
        self.hex_text.tag_remove('highlight', '1.0', tk.END)
        try:
            self.hex_text.tag_add('highlight', f"{line_no}.{col_start}", f"{line_no}.{col_end + 1}")
            self.hex_text.see(f"{line_no}.0")
            self.hex_text.mark_set(tk.INSERT, f"{line_no}.0")
        except Exception:
            pass
        self.hex_text.config(state=tk.DISABLED)

    def _save_bin(self):
        path = filedialog.asksaveasfilename(
            title="Сохранить бинарник", defaultextension=".bin",
            filetypes=[("Бинарные файлы", "*.bin"), ("Все файлы", "*.*")]
        )
        if path:
            try:
                with open(path, 'wb') as f:
                    f.write(self.raw_bytes)
                messagebox.showinfo("Успех", f"✅ Сохранено: {path}\n{len(self.raw_bytes)} байт")
            except Exception as e:
                messagebox.showerror("Ошибка", str(e))

    def _save_hex(self):
        path = filedialog.asksaveasfilename(
            title="Сохранить HEX-дамп", defaultextension=".hex",
            filetypes=[("HEX файлы", "*.hex *.txt"), ("Все файлы", "*.*")]
        )
        if path:
            try:
                content = self.hex_text.get('1.0', tk.END)
                with open(path, 'w', encoding='utf-8') as f:
                    f.write(content)
                messagebox.showinfo("Успех", f"✅ Сохранено: {path}")
            except Exception as e:
                messagebox.showerror("Ошибка", str(e))

# ======================================================================
# РЕДАКТОР ЗОН ОЗУ (12 зон, скорость 2400 бод)
# ======================================================================
class ZoneEditorDialog(tk.Toplevel):
    def __init__(self, parent, terminal, raw_sender=None, cnc_model='NC31M'):
        super().__init__(parent)
        model_info = CNC_MODELS.get(cnc_model, CNC_MODELS['NC31M'])
        self.title(f"🧠 Редактор зон ОЗУ {model_info['name']} (4х250)")
        self.geometry("1024x768")
        self.configure(bg="#111")
        # Убран transient — окно видно в панели задач
        self.terminal = terminal
        self.raw_sender = raw_sender
        self.cnc_model = cnc_model
        self.dump = None
        self.receiver = None
        self.container = None
        self.raw_bytes = b''
        self.zone_texts = {}
        self.zone_modified = {}
        self._maximized = False
        self._saved_geometry = None
        self._setup_ui()

    def _setup_ui(self):
        # --- Верхняя панель с заголовком и кнопками управления окном ---
        top = tk.Frame(self, bg="#111", padx=10, pady=8)
        top.pack(fill=tk.X)

        model_info = CNC_MODELS.get(self.cnc_model, CNC_MODELS['NC31M'])
        tk.Label(top, text=f"🧠 РЕДАКТОР ЗОН ОЗУ {model_info['name']} (0-11)",
                 bg="#111", fg="#0ff", font=("Consolas", 12, "bold")).pack(side=tk.LEFT)

        self.status_lbl = tk.Label(top, text="⚪ дамп не загружен",
                                   bg="#111", fg="#888", font=("Consolas", 9, "bold"))
        self.status_lbl.pack(side=tk.RIGHT, padx=(0, 10))

        info = tk.Frame(self, bg="#1c2833", padx=8, pady=3)
        info.pack(fill=tk.X, padx=10, pady=4)
        info_text = (f"📌 Модель: {model_info['name']}\n"
                     f"📌 Протокол: {model_info['protocol']}\n"
                     f"📌 Зоны: {model_info['zone_count']} × {model_info['zone_capacity']} кадров\n"
                     f"⚠ Команду ~+6 вводит ОПЕРАТОР на стойке, терминал только слушает порт")
        tk.Label(info, text=info_text, bg="#1c2833", fg="#fa0",
                 font=("Consolas", 8), justify=tk.LEFT).pack(anchor="w")

        # --- ПОЛОСКА МЕНЮ (Файл, Дамп, Стойка) ---
        menu_bar = tk.Menu(self, bg="#2c2c2c", fg="#fff", activebackground="#444", activeforeground="#fff", tearoff=0)
        self.config(menu=menu_bar)

        # === МЕНЮ: ФАЙЛ ===
        file_menu = tk.Menu(menu_bar, bg="#2c2c2c", fg="#fff", activebackground="#444", activeforeground="#fff", tearoff=0)
        menu_bar.add_cascade(label="Файл", menu=file_menu)
        file_menu.add_command(label="💾 Сохранить все зоны...", command=self._save_all_zones, accelerator="Ctrl+S")
        file_menu.add_command(label="📁 Сохранить зону как...", command=self._save_zone_as, accelerator="Ctrl+Shift+S")
        file_menu.add_separator()
        file_menu.add_command(label="📂 Загрузить все зоны...", command=self._load_all_zones, accelerator="Ctrl+O")
        file_menu.add_command(label="📂 Загрузить зону в активную...", command=self._load_zone_into_active, accelerator="Ctrl+Shift+O")

        # === МЕНЮ: ДАМП ОЗУ ===
        dump_menu = tk.Menu(menu_bar, bg="#2c2c2c", fg="#fff", activebackground="#444", activeforeground="#fff", tearoff=0)
        menu_bar.add_cascade(label="Дамп ОЗУ", menu=dump_menu)
        dump_menu.add_command(label="📂 Открыть дамп (.bin)...", command=self._load_dump, accelerator="Ctrl+D")
        dump_menu.add_command(label="💾 Сохранить дамп (.bin)...", command=self._save_dump, accelerator="Ctrl+Shift+D")
        dump_menu.add_separator()
        dump_menu.add_command(label="🔍 HEX-просмотр", command=self._show_hex)

        # === МЕНЮ: СТОЙКА ===
        machine_menu = tk.Menu(menu_bar, bg="#2c2c2c", fg="#fff", activebackground="#444", activeforeground="#fff", tearoff=0)
        menu_bar.add_cascade(label="Стойка", menu=machine_menu)
        machine_menu.add_command(label="👂 Принять со стойки (~+6)...", command=self._recv_dump, accelerator="Ctrl+R")
        machine_menu.add_command(label="📤 Отправить в стойку (~+9)...", command=self._send_patched, accelerator="Ctrl+Enter")

        # Горячие клавиши
        self.bind_all("<Control-s>", lambda e: self._save_all_zones())
        self.bind_all("<Control-S>", lambda e: self._save_zone_as())
        self.bind_all("<Control-o>", lambda e: self._load_all_zones())
        self.bind_all("<Control-O>", lambda e: self._load_zone_into_active())
        self.bind_all("<Control-d>", lambda e: self._load_dump())
        self.bind_all("<Control-D>", lambda e: self._save_dump())
        self.bind_all("<Control-r>", lambda e: self._recv_dump())
        self.bind_all("<Control-Return>", lambda e: self._send_patched())

        self.notebook = ttk.Notebook(self)
        self.notebook.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)

        self.zone_editors = {}
        for zone_num in range(12):
            frame = tk.Frame(self.notebook, bg="#111")
            self.notebook.add(frame, text=f" Зона {zone_num} ")

            slot = ZONE_SLOTS[zone_num]
            info_label = tk.Label(frame,
                                  text=f"Зона {zone_num}: адреса {slot['start_word']:04X}h–{slot['end_word']:04X}h, "
                                       f"ёмкость {slot['capacity']} кадров",
                                  bg="#1c2833", fg="#fa0", font=("Consolas", 8),
                                  padx=8, pady=3)
            info_label.pack(fill=tk.X)

            text_widget = scrolledtext.ScrolledText(frame, bg="#0a0a0a", fg="#0f0",
                                                    font=("Consolas", 10), wrap=tk.NONE)
            text_widget.pack(fill=tk.BOTH, expand=True, padx=5, pady=5)

            text_widget.bind('<KeyRelease>', lambda e, zn=zone_num: self._on_zone_modified(zn))

            self.zone_editors[zone_num] = text_widget
            self.zone_texts[zone_num] = ""
            self.zone_modified[zone_num] = False

        bottom = tk.Frame(self, bg="#111")
        bottom.pack(fill=tk.X, padx=10, pady=5)

        self.info_label = tk.Label(bottom, text="Выберите зону для редактирования",
                                   bg="#111", fg="#888", font=("Consolas", 9))
        self.info_label.pack(side=tk.LEFT)

        tk.Button(bottom, text="🔄 Обновить все зоны",
                  bg="#006400", fg="#fff",
                  command=self._refresh_all_zones).pack(side=tk.RIGHT, padx=3)

    def _on_zone_modified(self, zone_num):
        self.zone_modified[zone_num] = True
        self.notebook.tab(zone_num, text=f" Зона {zone_num} * ")

    def _recv_dump(self):
        if not self.terminal.is_connected:
            messagebox.showwarning("Порт", "Сначала подключитесь к COM-порту")
            return

        try:
            current_baud = self.terminal.serial.baudrate if self.terminal.serial else 0
        except Exception:
            current_baud = 0

        model_info = CNC_MODELS.get(self.cnc_model, CNC_MODELS['NC31M'])
        required_baud = model_info['monitor_baud']

        if current_baud != required_baud:
            result = messagebox.askyesno(
                "Неверная скорость",
                f"Текущая скорость: {current_baud} бод\n\n"
                f"Для модели {model_info['name']} требуется {required_baud} бод.\n\n"
                f"Переключить скорость автоматически?",
            )
            if result:
                try:
                    port = self.terminal.serial.port
                except Exception:
                    messagebox.showerror("Ошибка", "Не удалось определить порт")
                    return
                self.terminal.disconnect()
                time.sleep(0.5)
                if not self.terminal.connect(port, required_baud,
                                             model_info['monitor_bytesize'],
                                             model_info['monitor_stopbits'],
                                             model_info['monitor_parity'],
                                             model_info['monitor_handshake']):
                    messagebox.showerror("Ошибка", f"Не удалось подключиться на {required_baud} бод")
                    return
                self.status_lbl.config(text=f"🔄 Скорость изменена на {required_baud}", fg="#fa0")
            else:
                return

        self.status_lbl.config(text=f"👂 СЛУШАЮ ПОРТ ({required_baud} бод)...", fg="#fa0")
        self.info_label.config(text="⏳ Введите ~+6 на стойке...")

        self.receiver = RamDumpReceiver(self.terminal, log_cb=self._log_message)

        if self.receiver.start():
            def check():
                if self.receiver.is_receiving:
                    self.after(500, check)
                else:
                    if self.receiver.container and self.receiver.container.valid:
                        self.container = self.receiver.container
                        self.dump = self.receiver.dump
                        self.raw_bytes = self.receiver.raw_bytes
                        self._refresh_all_zones()
                        self.status_lbl.config(
                            text=f"✅ Дамп принят ({len(self.raw_bytes)} Б)",
                            fg="#0f0")
                        self.info_label.config(
                            text=f"Программа: «{self.container.program_name}»")
                        self._show_hex()
                    else:
                        self.status_lbl.config(text="❌ Дамп не получен", fg="#f44")
                        self.info_label.config(text="Ошибка приёма")
            self.after(500, check)

    def _show_hex(self):
        if not self.raw_bytes:
            messagebox.showwarning("Внимание", "Нет данных для просмотра")
            return
        HexViewerDialog(self, self.raw_bytes,
                        title=f"Дамп {self.cnc_model} — «{self.container.program_name if self.container else '?'}»",
                        container=self.container)

    def _load_dump(self):
        path = filedialog.askopenfilename(
            title="Загрузить дамп",
            filetypes=[("Бинарные файлы", "*.bin"), ("Все файлы", "*.*")]
        )
        if not path:
            return

        try:
            raw = open(path, 'rb').read()
            self.raw_bytes = raw
            self.container = Nc31mContainer.parse(raw)

            if self.container.data_bytes:
                self.dump = RamDump.from_binary(self.container.data_bytes, base=0x45A7 * 2)
                self._refresh_all_zones()
                self.status_lbl.config(
                    text=f"✅ Загружено ({len(raw)} Б)",
                    fg="#0f0")
                self.info_label.config(text=f"Программа: «{self.container.program_name}»")
            else:
                messagebox.showwarning("Внимание", "Не удалось распарсить контейнер")
        except Exception as e:
            messagebox.showerror("Ошибка", str(e))

    def _save_dump(self):
        if not self.raw_bytes:
            messagebox.showwarning("Внимание", "Нет данных для сохранения")
            return

        path = filedialog.asksaveasfilename(
            title="Сохранить дамп",
            defaultextension=".bin",
            filetypes=[("Бинарные файлы", "*.bin")]
        )
        if path:
            try:
                with open(path, 'wb') as f:
                    f.write(self.raw_bytes)
                self.info_label.config(text=f"💾 Сохранено: {path} ({len(self.raw_bytes)} Б)")
            except Exception as e:
                messagebox.showerror("Ошибка", str(e))

    # ======================================================================
    # [1.6.9] МЕТОДЫ СОХРАНЕНИЯ/ЗАГРУЗКИ ЗОН В ФАЙЛЫ УП
    # ======================================================================
    def _get_zone_text_from_editor(self, zone_num):
        """Получить текст из редактора зоны (без hex-кодов, номер пробел текст)"""
        editor = self.zone_editors[zone_num]
        full_text = editor.get('1.0', tk.END).strip()
        lines = full_text.split('\n')
        cleaned = []
        for line in lines:
            line = line.strip()
            if not line:
                continue
            if line.startswith(';'):
                cleaned.append(line)
                continue
            # Формат в редакторе: "N0000  M3           0084:0000"
            # Номер (5) + пробел (1) + текст (12) + пробелы (2) + hex
            # Разделяем по "  " (2 пробела) — это разделитель между текстом и hex
            parts = line.split('  ')
            if len(parts) >= 2:
                # parts[0] = "N0000  M3" (5 + 1 + текст с заполнением пробелами)
                # parts[1] = hex-коды
                first_part = parts[0]
                number = first_part[:5]        # "N0000"
                text = first_part[6:].strip()   # "M3" (пропускаем 1 пробел после номера)
                cleaned.append(f"{number} {text}")
            else:
                cleaned.append(line)
        return '\n'.join(cleaned)

    def _get_text_from_zone_editor(self, zone_num):
        """Получить чистый текст УП из редактора"""
        editor = self.zone_editors[zone_num]
        full_text = editor.get('1.0', tk.END).strip()
        lines = full_text.split('\n')
        cleaned = []
        for line in lines:
            line = line.strip()
            if not line:
                continue
            if line.startswith(';'):
                cleaned.append(line)
                continue
            # Формат: "N0000  M3           0084:0000"
            parts = line.split('  ')
            if len(parts) >= 2:
                first_part = parts[0]
                number = first_part[:5]
                text = first_part[6:].strip()
                cleaned.append(f"{number} {text}")
            else:
                cleaned.append(line)
        return '\n'.join(cleaned)

    def _save_all_zones(self):
        """Сохранить все 4 зоны в файлы programs/"""
        zones_to_save = [0, 1, 2, 3]
        filenames = ["program.nc", "program_1.nc", "program_2.nc", "program_3.nc"]
        saved = 0

        for zone_num in zones_to_save:
            text = self._get_text_from_zone_editor(zone_num)
            if not text or text == "; Зона пуста":
                continue
            filename = filenames[zone_num]
            path = os.path.join(PROGRAMS_DIR, filename)
            try:
                with open(path, 'w', encoding='utf-8-sig') as f:
                    f.write(text)
                saved += 1
            except Exception as e:
                messagebox.showerror("Ошибка сохранения", f"Не удалось сохранить {filename}: {e}")

        if saved > 0:
            self.info_label.config(text=f"💾 Сохранено {saved} зон в {PROGRAMS_DIR}")
            messagebox.showinfo("Готово", f"Сохранено {saved} зон в папку programs/")
        else:
            messagebox.showwarning("Пусто", "Нет данных для сохранения")

    def _save_zone_as(self):
        """Сохранить выбранную зону в файл с выбором имени"""
        # Определяем активную зону
        active_zone = self.notebook.index(self.notebook.select())
        text = self._get_text_from_zone_editor(active_zone)
        if not text or text == "; Зона пуста":
            messagebox.showwarning("Пусто", f"Зона {active_zone} пуста")
            return

        path = filedialog.asksaveasfilename(
            title=f"Сохранить Зону {active_zone} как...",
            defaultextension=".nc",
            filetypes=[("Файлы УП", "*.nc *.txt"), ("Все файлы", "*.*")],
            initialfile=f"Зона_{active_zone}.nc"
        )
        if path:
            try:
                with open(path, 'w', encoding='utf-8-sig') as f:
                    f.write(text)
                self.info_label.config(text=f"💾 Зона {active_zone} сохранена в {path}")
                messagebox.showinfo("Готово", f"Зона {active_zone} сохранена:\n{path}")
            except Exception as e:
                messagebox.showerror("Ошибка", f"Не удалось сохранить: {e}")

    def _load_all_zones(self):
        """Загрузить все 4 зоны из файлов programs/"""
        filenames = ["program.nc", "program_1.nc", "program_2.nc", "program_3.nc"]
        loaded = 0

        for zone_num in range(4):
            filename = filenames[zone_num]
            path = os.path.join(PROGRAMS_DIR, filename)
            if not os.path.exists(path):
                continue
            try:
                text = open(path, 'r', encoding='utf-8-sig').read()
                # Добавляем hex-коды через zone_to_text
                self._insert_text_into_zone(zone_num, text)
                loaded += 1
            except Exception as e:
                messagebox.showwarning(f"Ошибка загрузки Зоны {zone_num}", str(e))

        if loaded > 0:
            self.info_label.config(text=f"📂 Загружено {loaded} зон из {PROGRAMS_DIR}")
            messagebox.showinfo("Готово", f"Загружено {loaded} зон из папки programs/")
        else:
            messagebox.showwarning("Не найдено",
                                   f"Не найдены файлы:\n{chr(10).join(filenames)}")

    def _load_zone_into_active(self):
        """Загрузить текстовый файл в активную зону"""
        active_zone = self.notebook.index(self.notebook.select())

        path = filedialog.askopenfilename(
            title=f"Загрузить в Зону {active_zone}",
            filetypes=[("Файлы УП", "*.nc *.txt"), ("Все файлы", "*.*")]
        )
        if not path:
            return

        try:
            text = open(path, 'r', encoding='utf-8-sig').read()
            self._insert_text_into_zone(active_zone, text)
            self.info_label.config(text=f"📂 Зона {active_zone} загружена из {path}")
            messagebox.showinfo("Готово", f"Зона {active_zone} загружена из:\n{path}")
        except Exception as e:
            messagebox.showerror("Ошибка загрузки", f"Не удалось загрузить:\n{e}")

    def _insert_text_into_zone(self, zone_num, text):
        """Вставить текст УП в редактор зоны, добавляя hex-коды"""
        # Парсим строки УП и компилируем их в hex
        text = text.replace('\r\n', '\n').replace('\r', '\n')
        lines = text.split('\n')
        compiled_lines = []

        for line in lines:
            line = line.strip()
            if not line or line.startswith(';'):
                compiled_lines.append(line)
                continue

            # Парсим строку "N0001  M0" или "M0"
            parts = line.split('  ')
            if len(parts) >= 2:
                keywords = parts[1]
            elif len(parts) == 1:
                keywords = parts[0]
            else:
                continue

            # Убираем номер N
            keywords = re.sub(r'^N\d+\s*', '', keywords)

            # Компилируем через Nc31RamCompiler
            try:
                block, stats = Nc31RamCompiler.compile_text(keywords)
                if stats['encoded_frames'] > 0 and self.dump:
                    # Получаем hex-кадры из дампа (первый кадр)
                    for rec in block:
                        w0 = rec[0] | (rec[1] << 8)
                        w1 = rec[2] | (rec[3] << 8)
                        decoded = Nc31RamDecompiler.decode_frame(w0, w1)
                        if decoded:
                            compiled_lines.append(f"{keywords}  {w0:04X}:{w1:04X}")
                else:
                    # Если не удалось скомпилировать — вставляем как есть
                    compiled_lines.append(line)
            except Exception:
                compiled_lines.append(line)

        editor = self.zone_editors[zone_num]
        editor.config(state=tk.NORMAL)
        # Не очищаем — добавляем к существующим данным
        # editor.delete('1.0', tk.END)
        # editor.insert('1.0', '\n'.join(compiled_lines))
        editor.insert('1.0', '\n'.join(compiled_lines))
        editor.config(state=tk.DISABLED)
        self._on_zone_modified(zone_num)

    def _refresh_all_zones(self):
        if not self.dump:
            return

        for zone_num in range(12):
            slot = ZONE_SLOTS[zone_num]
            text = Nc31RamDecompiler.zone_to_text(self.dump, slot, add_numbers=True, show_hex=True)
            self.zone_texts[zone_num] = text
            self.zone_modified[zone_num] = False

            editor = self.zone_editors[zone_num]
            editor.config(state=tk.NORMAL)
            editor.delete('1.0', tk.END)
            editor.insert('1.0', text)

            self.notebook.tab(zone_num, text=f" Зона {zone_num} ")

    def _toggle_maximize(self):
        """Свернуть/развернуть окно редактора"""
        if self._maximized:
            # Восстановить размер
            if self._saved_geometry:
                self.geometry(self._saved_geometry)
                self._maximized = False
                self._max_btn.config(text="□")
        else:
            # Запомнить текущий размер и развернуть на весь экран
            self._saved_geometry = self.geometry()
            screen_w = self.winfo_screenwidth()
            screen_h = self.winfo_screenheight()
            self.geometry(f"{screen_w}x{screen_h}+0+0")
            self._maximized = True
            self._max_btn.config(text="❐")

    def _send_patched(self):
        if not self.dump:
            messagebox.showwarning("Внимание", "Нет дампа для отправки")
            return

        if not self.terminal.is_connected:
            messagebox.showwarning("Порт", "Сначала подключитесь к COM-порту")
            return

        if not self.raw_sender:
            messagebox.showerror("Ошибка", "RAW-отправитель недоступен")
            return

        patched_zones = []
        for zone_num in range(12):
            if self.zone_modified[zone_num]:
                editor = self.zone_editors[zone_num]
                text = editor.get('1.0', tk.END).strip()

                try:
                    binary, stats = Nc31RamCompiler.compile_text(text, f"ZONE{zone_num}")

                    slot = ZONE_SLOTS[zone_num]
                    start_word = slot['start_word']
                    end_word = slot['end_word']

                    data_start = start_word * 2
                    data_end = (end_word + 2) * 2

                    addr = data_start
                    while addr < data_end:
                        self.dump.set_word(addr, 0x8000)
                        self.dump.set_word(addr + 2, 0x0000)
                        addr += 4

                    self.dump.set_bytes(data_start, binary)

                    patched_zones.append(zone_num)
                except Exception as e:
                    messagebox.showerror("Ошибка компиляции",
                                        f"Зона {zone_num}: {e}")
                    return

        if not patched_zones:
            messagebox.showinfo("Информация", "Нет изменённых зон для отправки")
            return

        data = self.dump.to_binary(0x4000, 0x6000)
        self.status_lbl.config(text="📤 ОТПРАВКА ДАМПА...", fg="#fa0")
        self.info_label.config(text=f"Отправка патченного дампа ({len(data)} байт)...")

        self.raw_sender.load_bytes(data)
        self.raw_sender.start_sending()

        for zone_num in patched_zones:
            self.zone_modified[zone_num] = False
            self.notebook.tab(zone_num, text=f" Зона {zone_num} ")

    def _log_message(self, msg, level="INFO"):
        try:
            debug_logger.log(
                getattr(logging, level.upper(), logging.DEBUG),
                f"[ZoneEditor] {msg}",
            )
        except Exception:
            pass
        print(f"[{level}] {msg}")

# ======================================================================
# ЭМУЛЯТОР СЧИТЫВАТЕЛЯ (передача УП)
# ======================================================================
class PunchReaderEmulator:
    def __init__(self, terminal, log_callback=None, status_callback=None):
        self.terminal = terminal
        self.log_callback = log_callback
        self.status_callback = status_callback
        self.is_reading = False
        self.is_paused = False
        self.file_content = None
        self.file_encoding = '?'
        self.errors = 0
        self.protocol = {
            'start_symbol': '%', 'end_symbol': '%',
            'add_start_symbol': True, 'add_end_symbol': True,
            'transmission_mode': 'char',
            'char_delay_ms': 5, 'line_delay_ms': 10,
            'file_encoding': 'auto',
        }
        self.debug_log = lambda msg, lvl='DEBUG': debug_logger.log(
            getattr(logging, lvl.upper(), logging.DEBUG), f"[PunchReader] {msg}"
        )

    def log(self, message, level="INFO"):
        if self.log_callback:
            self.log_callback(message, level)

    def set_status(self, message, color="#0ff"):
        if self.status_callback:
            self.status_callback(message, color)

    def load_file(self, file_path):
        try:
            self.file_content, enc = read_text_file_auto(
                file_path, self.protocol.get('file_encoding', 'auto'))
            self.file_content = self.file_content.replace('\r\n', '\n').replace('\r', '\n')
            self.file_encoding = enc
            self.log(f"📂 Файл загружен: {os.path.basename(file_path)} ({len(self.file_content)} симв., кодировка {enc})")
            return True
        except Exception as e:
            self.log(f"❌ Ошибка загрузки файла: {e}", "ERROR")
            return False

    def start_reading(self):
        if self.is_reading:
            self.log("⚠ Передача уже идёт", "WARN")
            return False
        if not self.file_content or not self.terminal.is_connected:
            return False
        self.is_reading = True
        self.is_paused = False
        self.errors = 0
        self.terminal.clear_buffers()
        self.log(f"▶️ Начало передачи")
        self.set_status("ПЕРЕДАЧА...", "#0f0")
        threading.Thread(target=self._read_loop, daemon=True).start()
        return True

    def _send_text(self, text, description=""):
        ok, written = self.terminal.send_text(text)
        if ok:
            preview = ''.join(ch if ch not in '\r\n' else {'\r': '␍', '\n': '␊'}[ch] for ch in text)
            self.log(f"TX: {text.encode('ascii', 'ignore').hex().upper()}  «{preview}» — {description}", "TX")
            return True
        self.errors += 1
        self.log(f"❌ Ошибка записи ({written} байт): {description}. Передача остановлена.", "ERROR")
        self.is_reading = False
        self.set_status("ОШИБКА ЗАПИСИ", "#f44")
        return False

    def _wait_unpaused(self):
        while self.is_paused and self.is_reading:
            time.sleep(0.1)

    def _read_loop(self):
        try:
            if self.terminal.serial and getattr(self.terminal.serial, 'rtscts', False):
                self.set_status("ОЖИДАНИЕ CTS...", "#fa0")
                start = time.time()
                while self.is_reading and not self.terminal.serial.cts:
                    if time.time() - start > 30.0:
                        self.log("⚠ CTS не появился за 30 с — идём дальше", "WARN")
                        break
                    time.sleep(0.05)
            p = self.protocol
            if p.get('add_start_symbol'):
                self._wait_unpaused()
                if not self._send_text(p.get('start_symbol', '%'), "символ начала УП"):
                    return
                time.sleep(0.05)
            mode = p.get('transmission_mode', 'char')
            content = self.file_content
            if mode == 'bulk':
                if not self._send_text(content, f"весь файл ({len(content)} симв.)"):
                    return
            elif mode == 'line':
                lines = content.split('\n')
                total = len(lines)
                for i, line in enumerate(lines):
                    if not self.is_reading:
                        break
                    self._wait_unpaused()
                    chunk = line + '\n'
                    if not self._send_text(chunk, f"кадр {i + 1}/{total}"):
                        return
                    time.sleep(p.get('line_delay_ms', 10) / 1000.0)
            else:
                total = len(content)
                for i, ch in enumerate(content):
                    if not self.is_reading:
                        break
                    self._wait_unpaused()
                    if ch == '\n':
                        if not self._send_text(ch, "конец кадра (LF)"):
                            return
                        time.sleep(p.get('line_delay_ms', 10) / 1000.0)
                    else:
                        if not self._send_text(ch, f"символ {i + 1}/{total}"):
                            return
                        time.sleep(p.get('char_delay_ms', 5) / 1000.0)
            if self.is_reading and p.get('add_end_symbol'):
                if not self._send_text(p.get('end_symbol', '%'), "символ конца УП"):
                    return
            if self.is_reading:
                if self.errors == 0:
                    self.log("✅ Передача завершена без ошибок", "INFO")
                    self.set_status("ПЕРЕДАЧА ЗАВЕРШЕНА", "#0f0")
        except Exception as e:
            self.log(f"❌ Ошибка передачи: {e}", "ERROR")
            self.set_status("ОШИБКА", "#f44")
        finally:
            self.is_reading = False
            self.is_paused = False

    def pause_reading(self):
        if not self.is_reading:
            return
        self.is_paused = not self.is_paused
        self.set_status("ПАУЗА" if self.is_paused else "ПЕРЕДАЧА...",
                        "#fa0" if self.is_paused else "#0f0")
        self.log("⏸ Пауза" if self.is_paused else "▶ Продолжение", "SYS")

    def stop_reading(self):
        self.is_reading = False
        self.is_paused = False
        self.set_status("ОСТАНОВЛЕНО", "#888")

# ======================================================================
# ЭМУЛЯТОР ПЕРФОРАТОРА (приём УП)
# ======================================================================
class PunchReceiver:
    def __init__(self, terminal, log_callback=None, status_callback=None):
        self.terminal = terminal
        self.log_callback = log_callback
        self.status_callback = status_callback
        self.is_receiving = False
        self.received_data = []
        self.save_path = None
        self.hard_timeout_sec = 180.0
        self.idle_timeout_sec = 30.0
        self.start_symbol = '%'
        self.end_symbol = '%'
        self.add_start_symbol = True
        self.add_end_symbol = True

    def log(self, message, level="INFO"):
        if self.log_callback:
            self.log_callback(message, level)

    def set_status(self, message, color="#0ff"):
        if self.status_callback:
            self.status_callback(message, color)

    def apply_protocol(self, protocol):
        self.start_symbol = protocol.get('start_symbol', '%')
        self.end_symbol = protocol.get('end_symbol', '%')
        self.add_start_symbol = bool(protocol.get('add_start_symbol', True))
        self.add_end_symbol = bool(protocol.get('add_end_symbol', True))

    def start_receiving(self, save_path=None):
        if self.is_receiving:
            self.log("⚠ Приём уже идёт", "WARN")
            return False
        if not self.terminal.is_connected:
            return False
        self.is_receiving = True
        self.received_data = []
        self.save_path = save_path
        self.terminal.clear_buffers()
        self.log("📥 Начало приёма")
        self.set_status("ПРИЁМ...", "#0ff")
        threading.Thread(target=self._receive_loop, daemon=True).start()
        return True

    def _receive_loop(self):
        start_time = time.time()
        last_data_time = time.time()
        protocol_syms = set()
        if self.add_start_symbol and self.start_symbol:
            protocol_syms.add(self.start_symbol)
        if self.add_end_symbol and self.end_symbol:
            protocol_syms.add(self.end_symbol)
        try:
            while self.is_receiving:
                now = time.time()
                if now - start_time > self.hard_timeout_sec:
                    self.log("⚠ Таймаут приёма", "WARN")
                    break
                if not self.add_end_symbol and self.received_data and now - last_data_time > self.idle_timeout_sec:
                    self.log(f"ℹ Пауза {self.idle_timeout_sec:.0f} с — приём завершён", "INFO")
                    break
                data = self.terminal.read_available()
                if data:
                    last_data_time = time.time()
                    for byte in data:
                        char = chr(byte)
                        if self.add_end_symbol and char == self.end_symbol:
                            self.is_receiving = False
                            break
                        if char in protocol_syms:
                            continue
                        self.received_data.append(char)
                time.sleep(0.01)
            text = ''.join(self.received_data)
            if self.received_data and self.save_path:
                with open(self.save_path, 'w', encoding='utf-8', newline='') as f:
                    f.write(text)
                self.log(f"💾 Сохранено: {self.save_path} ({len(self.received_data)} симв.)")
                self.set_status(f"ПРИЁМ ЗАВЕРШЁН: {len(self.received_data)} симв.", "#0f0")
            else:
                self.set_status("ДАННЫЕ НЕ ПОЛУЧЕНЫ", "#fa0")
        except Exception as e:
            self.log(f"❌ Ошибка приёма: {e}", "ERROR")
            self.set_status("ОШИБКА ПРИЁМА", "#f44")
        finally:
            self.is_receiving = False

    def stop_receiving(self):
        self.is_receiving = False
        self.set_status("ОСТАНОВЛЕНО", "#888")

# ======================================================================
# RAW-ОТПРАВИТЕЛЬ
# ======================================================================
class RawSender:
    def __init__(self, terminal, log_callback=None, status_callback=None):
        self.terminal = terminal
        self.log_callback = log_callback
        self.status_callback = status_callback
        self.is_sending = False
        self.is_paused = False
        self.file_data = None
        self.file_path = None
        self.errors = 0
        self.bytes_sent = 0
        self.total_bytes = 0
        self.settings = {
            'chunk_size': 64, 'chunk_delay_ms': 5,
            'send_prefix': False, 'prefix_text': '~+9\n', 'prefix_delay_ms': 50,
        }
        self.debug_log = lambda msg, lvl='DEBUG': debug_logger.log(
            getattr(logging, lvl.upper(), logging.DEBUG), f"[RawSender] {msg}"
        )

    def log(self, message, level="INFO"):
        if self.log_callback:
            self.log_callback(message, level)

    def set_status(self, message, color="#0ff"):
        if self.status_callback:
            self.status_callback(message, color)

    def load_file(self, file_path):
        try:
            with open(file_path, 'rb') as f:
                self.file_data = f.read()
            self.file_path = file_path
            self.total_bytes = len(self.file_data)
            self.log(f"📂 RAW-файл загружен: {os.path.basename(file_path)} ({self.total_bytes} байт)", "INFO")
            return True
        except Exception as e:
            self.log(f"❌ Ошибка загрузки RAW-файла: {e}", "ERROR")
            return False

    def start_sending(self):
        if self.is_sending:
            self.log("⚠ RAW-передача уже идёт", "WARN")
            return False
        if self.file_data is None or not self.terminal.is_connected:
            return False
        self.is_sending = True
        self.is_paused = False
        self.errors = 0
        self.bytes_sent = 0
        self.terminal.clear_buffers()
        self.log(f"▶️ Начало RAW-передачи ({self.total_bytes} байт)", "INFO")
        self.set_status("RAW ПЕРЕДАЧА...", "#0f0")
        threading.Thread(target=self._send_loop, daemon=True).start()
        return True

    def _wait_unpaused(self):
        while self.is_paused and self.is_sending:
            time.sleep(0.1)

    def _send_loop(self):
        try:
            s = self.settings
            if s.get('send_prefix') and s.get('prefix_text'):
                prefix = s['prefix_text'].encode('ascii', errors='ignore')
                self.log(f"TX-PREFIX: {prefix!r} ({len(prefix)} байт)", "TX")
                ok, w = self.terminal.send_bytes(prefix)
                if not ok:
                    self.log(f"❌ Ошибка отправки префикса", "ERROR")
                    self.errors += 1
                    self._finish(False)
                    return
                time.sleep(s.get('prefix_delay_ms', 50) / 1000.0)
            chunk_size = max(1, int(s.get('chunk_size', 64)))
            delay = max(0, int(s.get('chunk_delay_ms', 5))) / 1000.0
            data = self.file_data
            n = len(data)
            i = 0
            chunk_no = 0
            while i < n and self.is_sending:
                self._wait_unpaused()
                chunk = data[i:i + chunk_size]
                ok, w = self.terminal.send_bytes(chunk)
                if not ok:
                    self.log(f"❌ Ошибка записи чанка #{chunk_no}", "ERROR")
                    self.errors += 1
                    self._finish(False)
                    return
                chunk_no += 1
                self.bytes_sent += w
                i += chunk_size
                if delay > 0 and i < n:
                    time.sleep(delay)
            self._finish(self.errors == 0)
        except Exception as e:
            self.log(f"❌ Ошибка RAW-передачи: {e}", "ERROR")
            self._finish(False)

    def _finish(self, ok):
        if ok:
            self.log(f"✅ RAW-передача завершена: {self.bytes_sent} байт", "INFO")
            self.set_status(f"RAW ЗАВЕРШЕНО: {self.bytes_sent} Б", "#0f0")
        else:
            self.log(f"⚠ RAW-передача прервана: {self.bytes_sent}/{self.total_bytes}", "WARN")
            self.set_status("RAW ОШИБКА", "#f44")
        self.is_sending = False
        self.is_paused = False

    def pause_sending(self):
        if not self.is_sending:
            return
        self.is_paused = not self.is_paused
        self.set_status("RAW ПАУЗА" if self.is_paused else "RAW ПЕРЕДАЧА...",
                        "#fa0" if self.is_paused else "#0f0")

    def stop_sending(self):
        self.is_sending = False
        self.is_paused = False
        self.set_status("RAW ОСТАНОВЛЕНО", "#888")

    def load_bytes(self, data: bytes):
        self.file_data = bytes(data)
        self.file_path = None
        self.total_bytes = len(self.file_data)
        self.log(f"📂 RAW-образ загружен из памяти: {self.total_bytes} байт", "INFO")
        return True

# ======================================================================
# МОНИТОР ПОРТА
# ======================================================================
class PortMonitor:
    def __init__(self, terminal, log_callback=None, status_callback=None):
        self.terminal = terminal
        self.log_callback = log_callback
        self.status_callback = status_callback
        self.is_monitoring = False

    def log(self, message, level="INFO"):
        if self.log_callback:
            self.log_callback(message, level)

    def set_status(self, message, color="#0ff"):
        if self.status_callback:
            self.status_callback(message, color)

    def start(self):
        if self.is_monitoring or not self.terminal.is_connected:
            return False
        self.is_monitoring = True
        self.terminal.clear_buffers()
        self.log("👁 Монитор порта запущен")
        self.set_status("МОНИТОРИНГ...", "#0ff")
        threading.Thread(target=self._monitor_loop, daemon=True).start()
        return True

    def _monitor_loop(self):
        try:
            while self.is_monitoring:
                if not (self.terminal.is_connected and self.terminal.serial and self.terminal.serial.is_open):
                    break
                data = self.terminal.read_available()
                if data:
                    for byte in data:
                        char = chr(byte) if 32 <= byte < 127 else '.'
                        self.log(f"RX: 0x{byte:02X} «{char}»", "RX")
                time.sleep(0.02)
        except Exception as e:
            self.log(f"❌ Ошибка монитора: {e}", "ERROR")
        finally:
            self.is_monitoring = False

    def stop(self):
        self.is_monitoring = False
        self.set_status("ОСТАНОВЛЕНО", "#888")

# ======================================================================
# ДИАЛОГИ
# ======================================================================
class SaveProfileDialog(tk.Toplevel):
    def __init__(self, parent, current_data=None):
        super().__init__(parent)
        self.title("Сохранить конфигурацию")
        self.geometry("500x450")
        self.configure(bg="#111")
        self.transient(parent)
        self.grab_set()
        self.result = None
        self.current_data = current_data or {}
        self._setup_ui()

    def _setup_ui(self):
        tk.Label(self, text="💾 СОХРАНИТЬ КОНФИГУРАЦИЮ", bg="#111", fg="#0ff",
                 font=("Consolas", 12, "bold")).pack(pady=10)
        f1 = tk.Frame(self, bg="#111"); f1.pack(fill=tk.X, padx=20, pady=5)
        tk.Label(f1, text="Имя файла:", bg="#111", fg="#ccc", font=("Consolas", 10)).pack(anchor="w")
        self.filename_var = tk.StringVar(value=self._suggest_filename())
        tk.Entry(f1, textvariable=self.filename_var, bg="#222", fg="#fff", font=("Consolas", 10)).pack(fill=tk.X, pady=2)
        f2 = tk.Frame(self, bg="#111"); f2.pack(fill=tk.X, padx=20, pady=5)
        tk.Label(f2, text="Отображаемое имя:", bg="#111", fg="#ccc", font=("Consolas", 10)).pack(anchor="w")
        self.name_var = tk.StringVar(value=self.current_data.get('Profile.name', 'Новая конфигурация'))
        tk.Entry(f2, textvariable=self.name_var, bg="#222", fg="#fff", font=("Consolas", 10)).pack(fill=tk.X, pady=2)
        # [1.6.2] Модель ЧПУ
        f2b = tk.Frame(self, bg="#111"); f2b.pack(fill=tk.X, padx=20, pady=5)
        tk.Label(f2b, text="Модель ЧПУ:", bg="#111", fg="#ccc", font=("Consolas", 10)).pack(anchor="w")
        self.model_var = tk.StringVar(value=self.current_data.get('CNC.model', 'NC31M'))
        model_combo = ttk.Combobox(f2b, textvariable=self.model_var,
                                   values=list(CNC_MODELS.keys()),
                                   state="readonly", width=30)
        model_combo.pack(fill=tk.X, pady=2)
        f4 = tk.Frame(self, bg="#111"); f4.pack(fill=tk.X, padx=20, pady=5)
        tk.Label(f4, text="Комментарий:", bg="#111", fg="#ccc", font=("Consolas", 10)).pack(anchor="w")
        self.comment_text = tk.Text(f4, bg="#222", fg="#fff", font=("Consolas", 9), height=3)
        self.comment_text.pack(fill=tk.X, pady=2)
        self.comment_text.insert('1.0', self.current_data.get('Notes.comment', ''))
        btn_frame = tk.Frame(self, bg="#111"); btn_frame.pack(fill=tk.X, padx=20, pady=15)
        tk.Button(btn_frame, text="💾 Сохранить", bg="#006400", fg="#fff", font=("Consolas", 10, "bold"),
                  command=self._save).pack(side=tk.LEFT, padx=5)
        tk.Button(btn_frame, text="Отмена", bg="#444", fg="#fff", command=self.destroy).pack(side=tk.RIGHT, padx=5)

    def _suggest_filename(self):
        port = self.current_data.get('Connection.port', 'COM1').lower()
        baud = self.current_data.get('Connection.baudrate', '1200')
        model = self.current_data.get('CNC.model', 'NC31')
        return f"{model.lower()}-{port}-{baud}.ini"

    def _save(self):
        filename = self.filename_var.get().strip()
        if not filename:
            messagebox.showwarning("Внимание", "Введите имя файла")
            return
        if filename.lower().endswith('.ini'):
            filename = filename[:-4]
        if not re.match(r'^[a-zA-Z0-9_\-]+$', filename):
            messagebox.showwarning("Внимание", "Имя файла может содержать только латиницу, цифры, - и _")
            return
        filename += '.ini'
        filepath = os.path.join(PROFILES_DIR, filename)
        if os.path.exists(filepath) and not messagebox.askyesno("Внимание", f"Файл '{filename}' уже существует.\nПерезаписать?"):
            return
        self.result = {
            'filename': filename,
            'Profile.name': self.name_var.get(),
            'Profile.description': self.current_data.get('Profile.description', ''),
            'CNC.model': self.model_var.get(),
            'Notes.comment': self.comment_text.get('1.0', tk.END).strip(),
            'Profile.modified': _now(),
        }
        self.destroy()

class ConfigManagerDialog(tk.Toplevel):
    def __init__(self, parent, on_apply_callback=None):
        super().__init__(parent)
        self.title("📦 Менеджер конфигураций")
        self.geometry("820x600")
        self.configure(bg="#111")
        self.transient(parent)
        self.grab_set()
        self.on_apply_callback = on_apply_callback
        self.selected_profile = None
        self._items = []
        self._setup_ui()
        self._refresh_list()

    def _setup_ui(self):
        search_frame = tk.Frame(self, bg="#1a1a1a"); search_frame.pack(fill=tk.X, padx=10, pady=5)
        tk.Label(search_frame, text="🔍 Поиск:", bg="#1a1a1a", fg="#0ff", font=("Consolas", 10)).pack(side=tk.LEFT, padx=5)
        self.search_var = tk.StringVar()
        self.search_var.trace_add('write', lambda *a: self._refresh_list())
        tk.Entry(search_frame, textvariable=self.search_var, bg="#222", fg="#fff", font=("Consolas", 10), width=30).pack(side=tk.LEFT, padx=5)
        main_frame = tk.Frame(self, bg="#111"); main_frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=5)
        left_frame = tk.Frame(main_frame, bg="#1a1a1a", width=380)
        left_frame.pack(side=tk.LEFT, fill=tk.BOTH, padx=(0, 5))
        left_frame.pack_propagate(False)
        tk.Label(left_frame, text="📋 СПИСОК КОНФИГУРАЦИЙ", bg="#1a1a1a", fg="#0ff",
                 font=("Consolas", 10, "bold")).pack(pady=5)
        self.profile_listbox = tk.Listbox(left_frame, bg="#0a0a0a", fg="#0ff", font=("Consolas", 10),
                                          selectbackground="#004400", selectforeground="#fff")
        self.profile_listbox.pack(fill=tk.BOTH, expand=True, padx=5, pady=5)
        self.profile_listbox.bind('<<ListboxSelect>>', self._on_select)
        right_frame = tk.Frame(main_frame, bg="#1a1a1a")
        right_frame.pack(side=tk.RIGHT, fill=tk.BOTH, expand=True)
        tk.Label(right_frame, text="📊 ИНФОРМАЦИЯ О ПРОФИЛЕ", bg="#1a1a1a", fg="#0ff",
                 font=("Consolas", 10, "bold")).pack(pady=5)
        self.info_text = scrolledtext.ScrolledText(right_frame, bg="#0a0a0a", fg="#0ff",
                                                   font=("Consolas", 9), height=20, state=tk.DISABLED)
        self.info_text.pack(fill=tk.BOTH, expand=True, padx=5, pady=5)
        btn_frame = tk.Frame(self, bg="#222"); btn_frame.pack(fill=tk.X, padx=10, pady=10)
        tk.Button(btn_frame, text="✅ Применить", bg="#006400", fg="#fff", font=("Consolas", 10, "bold"),
                  command=self._apply).pack(side=tk.LEFT, padx=2)
        tk.Button(btn_frame, text="📋 Копировать", bg="#008B8B", fg="#fff", command=self._copy_profile).pack(side=tk.LEFT, padx=2)
        tk.Button(btn_frame, text="🗑 Удалить", bg="#8B0000", fg="#fff", command=self._delete_profile).pack(side=tk.LEFT, padx=2)
        tk.Button(btn_frame, text="📤 Экспорт", bg="#004488", fg="#fff", command=self._export_profile).pack(side=tk.RIGHT, padx=2)
        tk.Button(btn_frame, text="📥 Импорт", bg="#004488", fg="#fff", command=self._import_profile).pack(side=tk.RIGHT, padx=2)
        tk.Button(btn_frame, text="❌ Закрыть", bg="#444", fg="#fff", command=self.destroy).pack(side=tk.RIGHT, padx=2)

    def _refresh_list(self):
        self.profile_listbox.delete(0, tk.END)
        self._items = []
        search = self.search_var.get().lower()
        for filename in ProfileManager.list_profiles():
            data = ProfileManager.load_profile(filename)
            if not data:
                continue
            name = ProfileManager.get_profile_name(data)
            summary = ProfileManager.get_profile_summary(data)
            if search and search not in name.lower() and search not in filename.lower():
                continue
            self.profile_listbox.insert(tk.END, f"{name}\n  └─ {summary}  [{filename}]")
            self._items.append(filename)

    def _on_select(self, event):
        sel = self.profile_listbox.curselection()
        if not sel or sel[0] >= len(self._items):
            return
        filename = self._items[sel[0]]
        data = ProfileManager.load_profile(filename)
        if not data:
            return
        self.selected_profile = filename
        self.info_text.config(state=tk.NORMAL)
        self.info_text.delete('1.0', tk.END)
        p = self._p = data
        model_key = p.get('CNC.model', '?')
        model_name = CNC_MODELS.get(model_key, {}).get('name', model_key)
        info = [
            f"📄 Файл: {filename}",
            f"📛 Имя: {p.get('Profile.name', '?')}",
            f"🏭 Модель ЧПУ: {model_name} ({model_key})",
            f"📝 Описание: {p.get('Profile.description', '-')}",
            f"📅 Изменён: {p.get('Profile.modified', '-')}", "",
            "═══ ПОДКЛЮЧЕНИЕ ═══",
            f"Порт: {p.get('Connection.port', '?')}",
            f"Скорость: {p.get('Connection.baudrate', '?')} бод",
            f"Биты: {p.get('Connection.bytesize', '?')}, Стоп: {p.get('Connection.stopbits', '?')}, Чётность: {p.get('Connection.parity', '?')}",
            f"Handshake: {p.get('Connection.handshake', '?')}", "",
            "═══ ПРОТОКОЛ ═══",
            f"Начало УП: «{p.get('Protocol.start_symbol', '%')}»",
            f"Конец УП:  «{p.get('Protocol.end_symbol', '%')}»",
            f"Режим передачи: {p.get('Protocol.transmission_mode', 'char')}", "",
            "═══ РЕЖИМ ═══", f"Режим: {p.get('Mode.mode', '?')}", "",
            "═══ КОММЕНТАРИЙ ═══", p.get('Notes.comment', '-'),
        ]
        self.info_text.insert('1.0', '\n'.join(info))
        self.info_text.config(state=tk.DISABLED)

    def _apply(self):
        if self.selected_profile and self.on_apply_callback:
            self.on_apply_callback(self.selected_profile)
        self.destroy()

    def _copy_profile(self):
        if not self.selected_profile:
            return
        new_name = simpledialog.askstring("Копирование", "Новое имя файла (без .ini):", parent=self)
        if new_name:
            if not new_name.endswith('.ini'):
                new_name += '.ini'
            if ProfileManager.copy_profile(self.selected_profile, new_name):
                self._refresh_list()

    def _delete_profile(self):
        if not self.selected_profile:
            return
        if messagebox.askyesno("Удаление", f"Удалить профиль '{self.selected_profile}'?"):
            if ProfileManager.delete_profile(self.selected_profile):
                self.selected_profile = None
                self._refresh_list()
                self.info_text.config(state=tk.NORMAL)
                self.info_text.delete('1.0', tk.END)
                self.info_text.config(state=tk.DISABLED)

    def _export_profile(self):
        if not self.selected_profile:
            return
        init = safe_initial_dir()
        try:
            path = filedialog.asksaveasfilename(title="Экспорт", defaultextension=".ini",
                                                initialdir=init, initialfile=self.selected_profile,
                                                filetypes=[("INI файлы", "*.ini")])
        except Exception:
            path = filedialog.asksaveasfilename(title="Экспорт", defaultextension=".ini",
                                                filetypes=[("INI файлы", "*.ini")])
        if path:
            ProfileManager.export_profile(self.selected_profile, path)

    def _import_profile(self):
        init = safe_initial_dir()
        try:
            path = filedialog.askopenfilename(title="Импорт", initialdir=init, filetypes=[("INI файлы", "*.ini")])
        except Exception:
            path = filedialog.askopenfilename(title="Импорт", filetypes=[("INI файлы", "*.ini")])
        if path:
            ProfileManager.import_profile(path)
            self._refresh_list()

class RestoreDefaultsDialog(tk.Toplevel):
    DEFAULT_PROFILES = [(item['filename'], item['data']['Profile.name']) for item in DEFAULT_PROFILES_DATA]

    def __init__(self, parent):
        super().__init__(parent)
        self.title("🔄 Восстановить профили по умолчанию")
        self.geometry("560x470")
        self.configure(bg="#111")
        self.transient(parent)
        self.grab_set()
        self.result = []
        self.check_vars = {}
        self._setup_ui()

    def _setup_ui(self):
        tk.Label(self, text="🔄 ВОССТАНОВЛЕНИЕ ПРОФИЛЕЙ ПО УМОЛЧАНИЮ", bg="#111", fg="#0ff",
                 font=("Consolas", 12, "bold")).pack(pady=10)
        tk.Label(self, text="Отметьте профили для восстановления:", bg="#111", fg="#ccc",
                 font=("Consolas", 10)).pack(pady=5)
        list_frame = tk.Frame(self, bg="#1a1a1a")
        list_frame.pack(fill=tk.BOTH, expand=True, padx=15, pady=10)
        for filename, name in self.DEFAULT_PROFILES:
            var = tk.BooleanVar(value=True)
            self.check_vars[filename] = var
            row = tk.Frame(list_frame, bg="#1a1a1a"); row.pack(fill=tk.X, pady=2)
            tk.Checkbutton(row, variable=var, bg="#1a1a1a", fg="#0ff", selectcolor="#333",
                           activebackground="#1a1a1a", activeforeground="#0ff").pack(side=tk.LEFT)
            tk.Label(row, text=name, bg="#1a1a1a", fg="#fff", font=("Consolas", 10)).pack(side=tk.LEFT, padx=5)
            tk.Label(row, text=f"({filename})", bg="#1a1a1a", fg="#888", font=("Consolas", 9)).pack(side=tk.RIGHT, padx=5)
        btn_row = tk.Frame(self, bg="#111"); btn_row.pack(fill=tk.X, padx=15)
        tk.Button(btn_row, text="✅ Выбрать все", bg="#006400", fg="#fff", font=("Consolas", 9),
                  command=lambda: [v.set(True) for v in self.check_vars.values()]).pack(side=tk.LEFT, padx=5)
        tk.Button(btn_row, text="⬜ Снять все", bg="#8B0000", fg="#fff", font=("Consolas", 9),
                  command=lambda: [v.set(False) for v in self.check_vars.values()]).pack(side=tk.LEFT, padx=5)
        action_frame = tk.Frame(self, bg="#111"); action_frame.pack(fill=tk.X, padx=15, pady=15)
        tk.Button(action_frame, text="🔄 Восстановить", bg="#006400", fg="#fff", font=("Consolas", 10, "bold"),
                  command=self._restore).pack(side=tk.LEFT, padx=5)
        tk.Button(action_frame, text="Отмена", bg="#444", fg="#fff", font=("Consolas", 10),
                  command=self.destroy).pack(side=tk.RIGHT, padx=5)

    def _restore(self):
        selected = [fn for fn, var in self.check_vars.items() if var.get()]
        if not selected:
            messagebox.showwarning("Внимание", "Не выбрано ни одного профиля")
            return
        existing = [fn for fn in selected if os.path.exists(os.path.join(PROFILES_DIR, fn))]
        if existing:
            msg = (f"Следующие профили уже существуют и будут ПЕРЕЗАПИСАНЫ:\n\n"
                   f"{chr(10).join(existing)}\n\nПродолжить?")
            if not messagebox.askyesno("Подтверждение", msg):
                return
        self.result = selected
        self.destroy()

class Nc31CompilerDialog(tk.Toplevel):
    def __init__(self, parent):
        super().__init__(parent)
        self.title("🛠 Конвертер УП НЦ31 → бинарник стойки")
        self.geometry("650x550")
        self.configure(bg="#111")
        self.transient(parent)
        self.grab_set()
        self.src_path = tk.StringVar()
        self.zone_var = tk.StringVar(value="0")
        self.name_var = tk.StringVar(value="")
        self.last_binary = None
        self.last_stats = None
        self._setup_ui()

    def _setup_ui(self):
        tk.Label(self, text="🛠 КОНВЕРТЕР УП НЦ31 → БИНАРНИК СТОЙКИ", bg="#111", fg="#0ff",
                 font=("Consolas", 12, "bold")).pack(pady=10)
        f1 = tk.Frame(self, bg="#111"); f1.pack(fill=tk.X, padx=20, pady=5)
        tk.Label(f1, text="Файл УП (.txt):", bg="#111", fg="#ccc", font=("Consolas", 10)).pack(anchor="w")
        fr1 = tk.Frame(f1, bg="#111"); fr1.pack(fill=tk.X, pady=2)
        tk.Entry(fr1, textvariable=self.src_path, bg="#222", fg="#fff", font=("Consolas", 10)).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 5))
        tk.Button(fr1, text="Обзор...", bg="#444", fg="#fff", command=self._browse_src).pack(side=tk.LEFT)
        f2 = tk.Frame(self, bg="#111"); f2.pack(fill=tk.X, padx=20, pady=5)
        tk.Label(f2, text="Зона стойки:", bg="#111", fg="#ccc", font=("Consolas", 10)).pack(side=tk.LEFT, padx=(0, 5))
        ttk.Combobox(f2, textvariable=self.zone_var, values=["0", "000", "1"], state="readonly", width=5).pack(side=tk.LEFT, padx=(0, 20))
        tk.Label(f2, text="Имя программы (до 20 симв.):", bg="#111", fg="#ccc", font=("Consolas", 10)).pack(side=tk.LEFT, padx=(0, 5))
        tk.Entry(f2, textvariable=self.name_var, bg="#222", fg="#fff", font=("Consolas", 10), width=22).pack(side=tk.LEFT)
        f3 = tk.Frame(self, bg="#111"); f3.pack(fill=tk.X, padx=20, pady=10)
        tk.Button(f3, text="▶ СКОМПИЛИРОВАТЬ", bg="#006400", fg="#fff", font=("Consolas", 11, "bold"),
                  command=self._compile).pack(side=tk.LEFT, padx=5)
        self.save_btn = tk.Button(f3, text="💾 Сохранить бинарник...", bg="#004488", fg="#fff",
                                  font=("Consolas", 10), state=tk.DISABLED, command=self._save_binary)
        self.save_btn.pack(side=tk.LEFT, padx=5)
        tk.Button(f3, text="Закрыть", bg="#444", fg="#fff", command=self.destroy).pack(side=tk.RIGHT, padx=5)
        f4 = tk.Frame(self, bg="#111"); f4.pack(fill=tk.BOTH, expand=True, padx=20, pady=5)
        tk.Label(f4, text="СТАТИСТИКА И ПРЕДУПРЕЖДЕНИЯ:", bg="#111", fg="#fa0",
                 font=("Consolas", 9, "bold")).pack(anchor="w")
        self.stats_text = scrolledtext.ScrolledText(f4, bg="#0a0a0a", fg="#cfe3d8",
                                                    font=("Consolas", 9), height=18, state=tk.DISABLED)
        self.stats_text.pack(fill=tk.BOTH, expand=True, pady=3)

    def _browse_src(self):
        init = safe_initial_dir(self.src_path.get())
        try:
            path = filedialog.askopenfilename(title="Выберите файл УП", initialdir=init,
                                              filetypes=[("Текстовые УП", "*.txt"), ("Все файлы", "*.*")])
        except Exception:
            path = filedialog.askopenfilename(title="Выберите файл УП",
                                              filetypes=[("Текстовые УП", "*.txt"), ("Все файлы", "*.*")])
        if path:
            self.src_path.set(path)
            if not self.name_var.get():
                base = os.path.splitext(os.path.basename(path))[0]
                self.name_var.set(base[:20].upper())

    def _compile(self):
        src = self.src_path.get()
        if not src or not os.path.exists(src):
            messagebox.showwarning("Внимание", "Выберите файл УП")
            return
        try:
            text, enc = read_text_file_auto(src)
        except Exception as e:
            messagebox.showerror("Ошибка", f"Не удалось прочитать файл:\n{e}")
            return
        name = self.name_var.get().strip() or 'PROGRAM'
        zone = self.zone_var.get()
        try:
            binary, stats = Nc31BinaryCompiler.compile_text(text, name)
        except Exception as e:
            messagebox.showerror("Ошибка компиляции", str(e))
            return
        self.last_binary = binary
        self.last_stats = stats
        self.stats_text.config(state=tk.NORMAL)
        self.stats_text.delete('1.0', tk.END)
        self.stats_text.insert(tk.END, f"═══ РЕЗУЛЬТАТ КОМПИЛЯЦИИ ═══\n\n", 'hdr')
        self.stats_text.insert(tk.END, f"Исходный файл: {os.path.basename(src)} ({enc})\n")
        self.stats_text.insert(tk.END, f"Зона: {zone}   Имя: {name}\n\n")
        self.stats_text.insert(tk.END, f"Всего кадров в файле:    {stats['total_frames']}\n")
        self.stats_text.insert(tk.END, f"Закодировано кадров:     {stats['encoded_frames']}\n")
        self.stats_text.insert(tk.END, f"Пропущено кадров:        {stats['skipped_frames']}\n")
        self.stats_text.insert(tk.END, f"Записей в бинарнике:     {stats['total_records']}\n")
        self.stats_text.insert(tk.END, f"Размер блока зоны:       {stats['block_size']} байт\n\n")
        if stats['warnings']:
            self.stats_text.insert(tk.END, f"═══ ПРЕДУПРЕЖДЕНИЯ ({len(stats['warnings'])}) ═══\n\n", 'warn')
            for w in stats['warnings']:
                self.stats_text.insert(tk.END, w + "\n")
        else:
            self.stats_text.insert(tk.END, "✅ Все кадры закодированы без предупреждений\n", 'ok')
        self.stats_text.config(state=tk.DISABLED)
        self.save_btn.config(state=tk.NORMAL)

    def _save_binary(self):
        if not self.last_binary:
            return
        zone = self.zone_var.get()
        name = self.name_var.get().strip() or 'PROGRAM'
        default_name = f"zone_{zone}_{name}.bin"
        init = safe_initial_dir(self.src_path.get())
        try:
            path = filedialog.asksaveasfilename(title="Сохранить бинарник зоны",
                                                initialdir=init, initialfile=default_name,
                                                defaultextension=".bin",
                                                filetypes=[("Бинарные файлы", "*.bin"), ("Все файлы", "*.*")])
        except Exception:
            path = filedialog.asksaveasfilename(title="Сохранить бинарник зоны",
                                                defaultextension=".bin",
                                                filetypes=[("Бинарные файлы", "*.bin"), ("Все файлы", "*.*")])
        if path:
            try:
                with open(path, 'wb') as f:
                    f.write(self.last_binary)
                messagebox.showinfo("Успех", f"✅ Бинарник зоны сохранён:\n{path}\n\nРазмер: {len(self.last_binary)} байт")
            except Exception as e:
                messagebox.showerror("Ошибка", f"Не удалось сохранить:\n{e}")

class NcAnalyzerDialog(tk.Toplevel):
    KIND_COLORS = {
        'seq': '#9aa7b8', 'prep': '#4fc3f7', 'misc': '#ffb454',
        'axis': '#52e5a4', 'interp': '#c792ea', 'tech': '#f78c6c',
        'special': '#ff5566', 'modifier': '#ffd93d', 'other': '#e6edf3',
    }

    def __init__(self, parent, initial_text="", recv_path_var=None):
        super().__init__(parent)
        self.title("🔬 Анализатор УП НЦ31-02 (ГОСТ 20999-83)")
        self.geometry("1100x750")
        self.configure(bg="#111")
        self.transient(parent)
        self.recv_path_var = recv_path_var
        self._setup_ui()
        if initial_text:
            self.source_text.insert('1.0', initial_text)
            self._analyze()

    def _setup_ui(self):
        top = tk.Frame(self, bg="#111"); top.pack(fill=tk.X, padx=10, pady=8)
        tk.Label(top, text="🔬 АНАЛИЗАТОР УП НЦ31", bg="#111", fg="#0ff",
                 font=("Consolas", 12, "bold")).pack(side=tk.LEFT)
        tk.Button(top, text="📥 Загрузить принятый файл...", bg="#004488", fg="#fff",
                  command=self._load_received).pack(side=tk.RIGHT, padx=3)
        tk.Button(top, text="📄 Пример УП (Муфта НКТ 73)", bg="#444", fg="#fff", command=self._load_sample).pack(side=tk.RIGHT, padx=3)
        paned = tk.PanedWindow(self, orient=tk.HORIZONTAL, bg="#111", sashwidth=6)
        paned.pack(fill=tk.BOTH, expand=True, padx=10, pady=(0, 10))
        left = tk.Frame(paned, bg="#1a1a1a"); paned.add(left, width=450)
        tk.Label(left, text="ИСХОДНЫЙ ТЕКСТ УП", bg="#1a1a1a", fg="#fa0",
                 font=("Consolas", 9, "bold")).pack(anchor="w", padx=6, pady=(6, 2))
        self.source_text = scrolledtext.ScrolledText(left, bg="#0a0a0a", fg="#cfe3d8",
                                                     font=("Consolas", 10), wrap=tk.NONE)
        self.source_text.pack(fill=tk.BOTH, expand=True, padx=6, pady=4)
        btns = tk.Frame(left, bg="#1a1a1a"); btns.pack(fill=tk.X, padx=6, pady=(0, 6))
        tk.Button(btns, text="▶ РАЗОБРАТЬ", bg="#006400", fg="#fff", font=("Consolas", 10, "bold"),
                  command=self._analyze).pack(side=tk.LEFT)
        tk.Button(btns, text="📋 Скопировать отчёт", bg="#008B8B", fg="#fff",
                  command=self._copy_report).pack(side=tk.LEFT, padx=5)
        right = tk.Frame(paned, bg="#1a1a1a"); paned.add(right)
        tk.Label(right, text="РЕЗУЛЬТАТ РАЗБОРА", bg="#1a1a1a", fg="#fa0",
                 font=("Consolas", 9, "bold")).pack(anchor="w", padx=6, pady=(6, 2))
        self.result_text = scrolledtext.ScrolledText(right, bg="#0a0a0a", fg="#cfe3d8",
                                                     font=("Consolas", 10), wrap=tk.WORD, state=tk.DISABLED)
        self.result_text.pack(fill=tk.BOTH, expand=True, padx=6, pady=(0, 6))
        for kind, color in self.KIND_COLORS.items():
            self.result_text.tag_configure(kind, foreground=color)
        self.result_text.tag_configure('hdr', foreground="#0ff", font=("Consolas", 10, "bold"))
        self.result_text.tag_configure('dim', foreground="#7a8699")
        self.result_text.tag_configure('bad', foreground="#ff5566", font=("Consolas", 10, "bold"))
        self.result_text.tag_configure('rapid',        foreground="#ff6b6b", font=("Consolas", 10, "bold"))
        self.result_text.tag_configure('relative',     foreground="#ffd93d")
        self.result_text.tag_configure('chamfer_neg',  foreground="#6bcb77")
        self.result_text.tag_configure('chamfer_pos',  foreground="#6bcb77")
        self.result_text.tag_configure('merge',        foreground="#c792ea", font=("Consolas", 10, "bold"))
        self.result_text.tag_configure('frame_raw',    foreground="#e6edf3", font=("Consolas", 10))
        self.result_text.tag_configure('mod_meaning',  foreground="#8be9fd")
        self.result_text.tag_configure('merge_warn',   foreground="#ff6b6b")

    def _load_received(self):
        preferred = self.recv_path_var.get() if self.recv_path_var else None
        init = safe_initial_dir(preferred)
        try:
            path = filedialog.askopenfilename(
                title="Открыть принятый файл УП", initialdir=init,
                filetypes=[("NC файлы", "*.nc *.cnc *.txt"), ("Все файлы", "*.*")])
        except Exception:
            path = filedialog.askopenfilename(title="Открыть принятый файл УП",
                                              filetypes=[("NC файлы", "*.nc *.cnc *.txt"), ("Все файлы", "*.*")])
        if not path:
            return
        try:
            text, enc = read_text_file_auto(path)
            self.source_text.delete('1.0', tk.END)
            self.source_text.insert('1.0', text)
            self._analyze(f"Загружен {os.path.basename(path)} (кодировка {enc})")
        except Exception as e:
            messagebox.showerror("Ошибка", f"Не удалось прочитать файл:\n{e}")

    def _load_sample(self):
        self.source_text.delete('1.0', tk.END)
        self.source_text.insert('1.0', SAMPLE_NC)
        self._analyze("Загружен пример УП «Муфта НКТ 73»")

    def _out(self, text, tag=None):
        self.result_text.insert(tk.END, text, tag)

    def _analyze(self, note=""):
        text = self.source_text.get('1.0', tk.END)
        if text.endswith('\n'):
            text = text[:-1]
        frames, st = parse_nc_text(text)
        self.result_text.config(state=tk.NORMAL)
        self.result_text.delete('1.0', tk.END)
        self._out("═══ СВОДКА ═══\n", 'hdr')
        if note:
            self._out(note + "\n", 'dim')
        self._out(f"Кадров: {st['frame_count']}   "
                  f"Слов: {st['word_count']}   "
                  f"Символов: {st['char_count']}\n")
        tc = st['term_counts']
        det = ', '.join(f"{TERM_LABELS[t]}: {tc[t]}"
                        for t in ('CRLF', 'CR', 'LF', 'EOF') if tc[t])
        self._out("Конец кадра: ")
        tag = 'bad' if st['dominant_term'] in ('MIXED', 'NONE') else None
        self._out(TERM_LABELS[st['dominant_term']]
                  + ("  (" + det + ")" if det else "") + "\n", tag)
        if st['seq_first'] is not None:
            step_txt = f", шаг {int(st['seq_step'])}" if st['seq_step'] is not None else ""
            reg_txt = "регулярная" if st['seq_regular'] else "НЕРЕГУЛЯРНАЯ"
            self._out(f"Нумерация: N{st['seq_first']} → N{st['seq_last']}"
                      f"{step_txt} — {reg_txt}\n")
        else:
            self._out("Нумерация кадров (N) не обнаружена\n", 'dim')
        self._out(f"G-коды: {' '.join(st['g_codes']) or '—'}\n", 'prep')
        self._out(f"M-коды: {' '.join(st['m_codes']) or '—'}\n", 'misc')
        ms = st['modifier_stats']
        self._out("\n═══ ПРИЗНАКИ (МОДИФИКАТОРЫ) НЦ31 ═══\n", 'hdr')
        self._out(f"  #  (быстрое перемещение)       : {ms['#']}\n", 'rapid')
        rel_count = ms['"']
        self._out(f'  "  (относительное движение)    : {rel_count}\n', 'relative')
        self._out(f"  <  (фаска -45°)                : {ms['<']}\n", 'chamfer_neg')
        self._out(f"  >  (фаска +45°)                : {ms['>']}\n", 'chamfer_pos')
        self._out(f"  *  (объединение кадров)        : {ms['*']} "
                  f"(кадров с признаком: {st['merge_count']})\n", 'merge')
        self._out(f"\nСимвол «%»: {'в начале' if st['start_percent'] else ''}"
                  f"{'+в конце' if st['end_percent'] else ''}"
                  f"{' — нет' if not (st['start_percent'] or st['end_percent']) else ''}\n")
        self._out("\n═══ СОДЕРЖИМОЕ КАДРОВ ═══\n", 'hdr')
        self._out("Формат: [номер]  <содержимое кадра целиком>\n"
                  "        ↳ расшифровка признаков\n\n", 'dim')
        for f in frames:
            self._out(f"[{f['index']:>4}]  ", 'dim')
            self._out(f['raw'], 'frame_raw')
            self._out(f"  ⟨{TERM_LABELS[f['terminator']].split(' ')[0]}⟩\n", 'dim')
            mods_in_frame = []
            for w in f['words']:
                for ch in w.get('modifiers', ''):
                    if ch in MODIFIER_LABELS:
                        mods_in_frame.append(f"{ch}={MODIFIER_LABELS[ch]}")
                if w.get('mod') == '*':
                    mods_in_frame.append(f"*={MODIFIER_LABELS['*']}")
            if mods_in_frame:
                self._out("         ↳ ", 'dim')
                self._out(' | '.join(mods_in_frame), 'mod_meaning')
                self._out("\n")
            if f.get('has_merge'):
                self._out("         ⚠ этот кадр объединён со следующим в один блок\n",
                          'merge_warn')
        self.result_text.config(state=tk.DISABLED)
        self._report = self.result_text.get('1.0', tk.END)

    def _copy_report(self):
        try:
            self.clipboard_clear()
            self.clipboard_append(getattr(self, '_report', ''))
            self.update()
        except Exception:
            pass

# ======================================================================
# 12. ГЛАВНОЕ ОКНО ТЕРМИНАЛА
# ======================================================================
TX_MODES = [('char', 'Посимвольно'), ('line', 'Покадрово (по строкам)'), ('bulk', 'Весь файл сразу')]
ENCODINGS = ['auto', 'utf-8', 'cp1251', 'koi8-r', 'ascii']

class TerminalApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(f"🔌 Универсальный Терминал ЧПУ ver. {VERSION}")
        self.terminal_config = TerminalConfig()
        x, y, w, h = self.terminal_config.get_window_geometry()
        self.geometry(f"{w}x{h}+{x}+{y}")
        self.configure(bg="#111")
        self.minsize(800, 700)

        self._log_q = queue.Queue()
        self.rs232 = RS232Terminal()
        self.punch_reader = PunchReaderEmulator(self.rs232, log_callback=self.add_log, status_callback=self.set_status)
        self.punch_receiver = PunchReceiver(self.rs232, log_callback=self.add_log, status_callback=self.set_status)
        self.port_monitor = PortMonitor(self.rs232, log_callback=self.add_log, status_callback=self.set_status)
        self.raw_sender = RawSender(self.rs232, log_callback=self.add_log, status_callback=self.set_status)
        self.ram_dump_receiver = None
        self.current_profile = None
        self.current_mode = tk.StringVar(value="punch_reader")
        self.selected_send_file = tk.StringVar(value="")
        self.selected_recv_file = tk.StringVar(value="")
        self.selected_dump_file = tk.StringVar(value="")
        self.raw_chunk_size_var = tk.StringVar(value="64")
        self.raw_chunk_delay_var = tk.StringVar(value="5")
        self.raw_prefix_enabled = tk.BooleanVar(value=True)
        self.raw_prefix_text = tk.StringVar(value="~+9\n")
        self.raw_prefix_delay_var = tk.StringVar(value="50")
        
        # [1.6.2] Модель ЧПУ
        self.cnc_model_var = tk.StringVar(value=self.terminal_config.get_last_cnc_model())

        self._create_menu()
        self._setup_ui()
        self._refresh_ports()
        self._load_last_profile()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self._drain_log()
        self._update_indicators()

        model_info = CNC_MODELS.get(self.cnc_model_var.get(), CNC_MODELS['NC31M'])
        self.add_log(f"🖥️ Терминал ЧПУ запущен. Модель: {model_info['name']}", "SYS")
        self.add_log(f"Папка файлов УП: {PROGRAMS_DIR}", "SYS")
        self.add_log("⚡ Подключите преобразователь токовая петля ↔ RS-232", "INFO")
        self.add_log("Выберите профиль и подключитесь к COM-порту", "INFO")

        self.bind_all('<Key>', self._on_global_key)
        self.bind_all('<Button-1>', self._on_global_click)
        self._key_names = {
            'F1': 'F1 (Справка)', 'F5': 'F5 (Передать)', 'F6': 'F6 (Приём)',
            'F7': 'F7 (Тест)', 'F8': 'F8 (RAW)', 'F9': 'F9 (Пауза)',
            'Escape': 'Esc (Стоп)', 'Return': 'Enter', 'space': 'Пробел',
            'Tab': 'Tab', 'BackSpace': 'Backspace', 'Delete': 'Delete',
        }

        self._debug("Главное окно создано", "INFO", "STARTUP")

    def _debug(self, message, level="DEBUG", source="UI"):
        try:
            debug_logger.log(
                getattr(logging, level.upper(), logging.DEBUG),
                f"[{source}] {message}",
            )
            if level.upper() == "ACTION" and action_logger:
                action_logger.info(f"[{source}] {message}")
        except Exception:
            pass

    def _on_global_key(self, event):
        widget_name = type(event.widget).__name__
        if widget_name in ('Entry', 'Text', 'ScrolledText', 'Combobox'):
            return
        key = self._key_names.get(event.keysym, event.keysym)
        mods = []
        if event.state & 0x0004: mods.append('Ctrl')
        if event.state & 0x0001: mods.append('Shift')
        if event.state & 0x0008: mods.append('Alt')
        prefix = '+'.join(mods) + '+' if mods else ''
        self._debug(f"Клавиша: {prefix}{key}", "ACTION", "KEY")

    def _on_global_click(self, event):
        widget = event.widget
        if not hasattr(widget, 'master'):
            return
        w = widget
        visited = set()
        while w is not None and id(w) not in visited:
            visited.add(id(w))
            if isinstance(w, tk.Button):
                try:
                    btn_text = w.cget('text') or '(без текста)'
                except Exception:
                    btn_text = '(ошибка чтения)'
                self._debug(f"Клик по кнопке: «{btn_text}»", "ACTION", "CLICK")
                return
            if not hasattr(w, 'master'):
                break
            w = w.master

    def _create_menu(self):
        menubar = tk.Menu(self, bg="#1a1a1a", fg="#0ff", activebackground="#004488",
                          activeforeground="#fff", font=("Consolas", 10))
        mstyle = dict(bg="#1a1a1a", fg="#0ff", activebackground="#004488",
                      activeforeground="#fff", font=("Consolas", 10))

        file_menu = tk.Menu(menubar, tearoff=0, **mstyle)
        file_menu.add_command(label="📂 Открыть файл УП для передачи...",
                              command=lambda: self._browse_file(self.selected_send_file), accelerator="Ctrl+O")
        file_menu.add_command(label="💾 Сохранить принятый файл как...",
                              command=lambda: self._browse_file_save(self.selected_recv_file), accelerator="Ctrl+S")
        file_menu.add_separator()
        file_menu.add_command(label="📤 Передать файл", command=self._start_send, accelerator="F5")
        file_menu.add_command(label="📤 Передать бинарный файл (RAW)...",
                              command=self._start_raw_send, accelerator="F8")
        file_menu.add_command(label="📥 Начать приём УП", command=self._start_receive, accelerator="F6")
        file_menu.add_command(label="📥 Принять дамп ОЗУ (~+6)...",
                              command=self._start_ram_dump_receive, accelerator="Ctrl+F6")
        file_menu.add_command(label="🔄 Тестовый цикл (передача → приём)", command=self._start_test_cycle, accelerator="F7")
        file_menu.add_separator()
        file_menu.add_command(label="⏸ Пауза / Продолжить", command=self._pause_transfer, accelerator="F9")
        file_menu.add_command(label="⏹ Остановить всё", command=self._stop_all, accelerator="Escape")
        file_menu.add_separator()
        file_menu.add_command(label="❌ Выход", command=self._exit_app, accelerator="Alt+F4")
        menubar.add_cascade(label="📁 Файл", menu=file_menu)

        profile_menu = tk.Menu(menubar, tearoff=0, **mstyle)
        profile_menu.add_command(label="📦 Менеджер профилей...", command=self._open_config_manager, accelerator="Ctrl+P")
        profile_menu.add_command(label="💾 Сохранить текущий профиль...", command=self._save_current_profile)
        profile_menu.add_separator()
        profile_menu.add_command(label="🔄 Обновить список профилей", command=self._refresh_profiles)
        profile_menu.add_separator()
        profile_menu.add_command(label="🔄 Восстановить профили по умолчанию...", command=self._restore_default_profiles)
        menubar.add_cascade(label="📋 Профиль", menu=profile_menu)

        conn_menu = tk.Menu(menubar, tearoff=0, **mstyle)
        conn_menu.add_command(label="🔌 Подключиться / Отключиться", command=self._toggle_connection, accelerator="Ctrl+L")
        conn_menu.add_command(label="🔍 Проверить сигналы порта", command=self._test_connection, accelerator="Ctrl+T")
        conn_menu.add_separator()
        conn_menu.add_command(label="🔄 Обновить список COM-портов", command=self._refresh_ports)
        menubar.add_cascade(label="🔌 Подключение", menu=conn_menu)

        mode_menu = tk.Menu(menubar, tearoff=0, **mstyle)
        for text, value in [("📤 Эмуляция считывателя (передача)", "punch_reader"),
                            ("📥 Эмуляция перфоратора (приём)", "receive"),
                            ("🔄 Тест: передача → приём → сравнение", "test_cycle"),
                            ("📤 Бинарная передача (RAW)", "raw_sender"),
                            ("👁 Монитор порта", "monitor")]:
            mode_menu.add_radiobutton(label=text, variable=self.current_mode, value=value,
                                      command=self._on_mode_changed)
        menubar.add_cascade(label="⚙ Режим", menu=mode_menu)

        tools_menu = tk.Menu(menubar, tearoff=0, **mstyle)
        tools_menu.add_command(label="🔬 Анализатор УП...", command=self._open_analyzer, accelerator="Ctrl+A")
        tools_menu.add_command(label="🛠 Конвертер УП → бинарник НЦ31...", command=self._open_compiler, accelerator="Ctrl+K")
        tools_menu.add_command(label="🧠 Редактор зон ОЗУ (0-11)...",
                               command=self._open_zone_editor, accelerator="Ctrl+R")
        tools_menu.add_separator()
        tools_menu.add_command(label="📋 Экспорт Debug-лога...", command=self._export_debug_log)
        tools_menu.add_command(label="📋 Открыть папку с логами", command=self._open_log_folder)
        menubar.add_cascade(label="🛠 Инструменты", menu=tools_menu)

        view_menu = tk.Menu(menubar, tearoff=0, **mstyle)
        view_menu.add_command(label="🗑 Очистить лог", command=self._clear_log, accelerator="Ctrl+Delete")
        menubar.add_cascade(label="👁 Вид", menu=view_menu)

        help_menu = tk.Menu(menubar, tearoff=0, **mstyle)
        help_menu.add_command(label="📖 Справка...", command=self._open_help, accelerator="F1")
        help_menu.add_command(label="❓ О программе...", command=self._show_about)
        help_menu.add_separator()
        help_menu.add_command(label="☕ Поддержать проект...", command=self.show_donation_window)
        menubar.add_cascade(label="❓ Справка", menu=help_menu)

        self.config(menu=menubar)

        self.bind_all("<Control-o>", lambda e: self._browse_file(self.selected_send_file))
        self.bind_all("<Control-s>", lambda e: self._browse_file_save(self.selected_recv_file))
        self.bind_all("<Control-p>", lambda e: self._open_config_manager())
        self.bind_all("<Control-l>", lambda e: self._toggle_connection())
        self.bind_all("<Control-t>", lambda e: self._test_connection())
        self.bind_all("<Control-a>", lambda e: self._open_analyzer())
        self.bind_all("<Control-k>", lambda e: self._open_compiler())
        self.bind_all("<Control-r>", lambda e: self._open_zone_editor())
        self.bind_all("<Control-F6>", lambda e: self._start_ram_dump_receive())
        self.bind_all("<Control-Delete>", lambda e: self._clear_log())
        self.bind_all("<F1>", lambda e: self._open_help())
        self.bind_all("<F5>", lambda e: self._start_send())
        self.bind_all("<F6>", lambda e: self._start_receive())
        self.bind_all("<F7>", lambda e: self._start_test_cycle())
        self.bind_all("<F8>", lambda e: self._start_raw_send())
        self.bind_all("<F9>", lambda e: self._pause_transfer())
        self.bind_all("<Escape>", lambda e: self._stop_all())

    def _setup_ui(self):
        main_paned = tk.PanedWindow(self, orient=tk.HORIZONTAL, bg="#111", sashwidth=4)
        main_paned.pack(fill=tk.BOTH, expand=True)

        left_frame = tk.Frame(main_paned, bg="#111")
        main_paned.add(left_frame, width=620)

        # [1.6.2] Выбор модели ЧПУ
        model_frame = tk.Frame(left_frame, bg="#0d1b2a", padx=8, pady=5)
        model_frame.pack(fill=tk.X)
        tk.Label(model_frame, text="🏭 МОДЕЛЬ ЧПУ:", bg="#0d1b2a", fg="#0ff",
                 font=("Consolas", 9, "bold")).pack(side=tk.LEFT, padx=3)
        self.cnc_model_combo = ttk.Combobox(model_frame, textvariable=self.cnc_model_var,
                                            values=list(CNC_MODELS.keys()),
                                            state="readonly", width=30)
        self.cnc_model_combo.pack(side=tk.LEFT, padx=3)
        self.cnc_model_combo.bind('<<ComboboxSelected>>', self._on_cnc_model_selected)
        self.model_info_lbl = tk.Label(model_frame, text="", bg="#0d1b2a", fg="#fa0",
                                       font=("Consolas", 8))
        self.model_info_lbl.pack(side=tk.LEFT, padx=10)
        self._update_model_info()

        hint_frame = tk.Frame(left_frame, bg="#1c2833", padx=8, pady=3)
        hint_frame.pack(fill=tk.X)
        hint_text = ("⚡ НЦ31М: RS-232, 2400 бод, 8/1/None\n"
                     "📌 Команды ~+6 (дамп) и ~+9 (загрузка) — оператор вводит на стойке")
        tk.Label(hint_frame, text=hint_text, bg="#1c2833", fg="#fa0",
                 font=("Consolas", 8), justify=tk.LEFT).pack(anchor="w")

        profile_frame = tk.Frame(left_frame, bg="#1a1a1a", padx=8, pady=3)
        profile_frame.pack(fill=tk.X)
        tk.Label(profile_frame, text="Профиль:", bg="#1a1a1a", fg="#0ff",
                 font=("Consolas", 9, "bold")).pack(side=tk.LEFT, padx=3)
        self.profile_combo = ttk.Combobox(profile_frame, state="readonly", width=36)
        self.profile_combo.pack(side=tk.LEFT, padx=3)
        self.profile_combo.bind('<<ComboboxSelected>>', self._on_profile_selected)
        tk.Button(profile_frame, text="🔄", width=3, command=self._refresh_profiles).pack(side=tk.LEFT, padx=1)
        tk.Button(profile_frame, text="📦 Менеджер", bg="#004488", fg="#fff",
                  command=self._open_config_manager).pack(side=tk.LEFT, padx=3)

        indicator_frame = tk.Frame(left_frame, bg="#1a1a1a", padx=8, pady=3)
        indicator_frame.pack(fill=tk.X)
        tk.Label(indicator_frame, text="📡 СОСТОЯНИЕ ПОРТА", bg="#1a1a1a", fg="#0ff",
                 font=("Consolas", 9, "bold")).pack(anchor="w")
        self.indicators = {}
        ind_row = tk.Frame(indicator_frame, bg="#1a1a1a")
        ind_row.pack(fill=tk.X, pady=2)
        for signal in ['TX', 'RX', 'RTS', 'CTS', 'DTR', 'DSR']:
            f = tk.Frame(ind_row, bg="#1a1a1a"); f.pack(side=tk.LEFT, padx=6)
            tk.Label(f, text=signal, bg="#1a1a1a", fg="#888", font=("Consolas", 8)).pack()
            lbl = tk.Label(f, text="●", bg="#1a1a1a", fg="#444", font=("Consolas", 12, "bold"))
            lbl.pack()
            self.indicators[signal] = lbl
        self.status_label = tk.Label(indicator_frame, text="⚪ Отключено", bg="#1a1a1a", fg="#888",
                                     font=("Consolas", 9, "bold"))
        self.status_label.pack(anchor="w", pady=2)

        mode_frame = tk.Frame(left_frame, bg="#222", padx=8, pady=3)
        mode_frame.pack(fill=tk.X)
        tk.Label(mode_frame, text="РЕЖИМ РАБОТЫ", bg="#222", fg="#fa0",
                 font=("Consolas", 9, "bold")).pack(anchor="w")
        for text, value in [("📤 Эмуляция считывателя (передача)", "punch_reader"),
                            ("📥 Эмуляция перфоратора (приём)", "receive"),
                            ("🔄 ТЕСТ: передача → приём → сравнение", "test_cycle"),
                            ("📤 Бинарная передача (RAW)", "raw_sender"),
                            ("👁 Монитор порта", "monitor")]:
            tk.Radiobutton(mode_frame, text=text, variable=self.current_mode, value=value, bg="#222", fg="#0ff",
                           selectcolor="#333", font=("Consolas", 8),
                           command=self._on_mode_changed).pack(anchor="w", padx=15, pady=0)

        self.settings_frame = tk.Frame(left_frame, bg="#1a1a1a", padx=8, pady=3)
        self.settings_frame.pack(fill=tk.X)
        tk.Label(self.settings_frame, text="НАСТРОЙКИ COM-ПОРТА", bg="#1a1a1a", fg="#fa0",
                 font=("Consolas", 9, "bold")).pack(anchor="w")

        row1 = tk.Frame(self.settings_frame, bg="#1a1a1a"); row1.pack(fill=tk.X, pady=2)
        tk.Label(row1, text="Порт:", bg="#1a1a1a", fg="#ccc", font=("Consolas", 8)).pack(side=tk.LEFT, padx=3)
        self.port_combo = ttk.Combobox(row1, state="readonly", width=16)
        self.port_combo.pack(side=tk.LEFT, padx=3)
        tk.Button(row1, text="🔄", width=3, command=self._refresh_ports).pack(side=tk.LEFT, padx=3)
        tk.Label(row1, text="Скорость:", bg="#1a1a1a", fg="#ccc", font=("Consolas", 8)).pack(side=tk.LEFT, padx=(15, 3))
        self.baud_combo = ttk.Combobox(row1, values=["300", "600", "1200", "2400", "4800", "9600", "19200", "38400"],
                                       state="readonly", width=7)
        self.baud_combo.set("1200"); self.baud_combo.pack(side=tk.LEFT, padx=3)

        row2 = tk.Frame(self.settings_frame, bg="#1a1a1a"); row2.pack(fill=tk.X, pady=2)
        tk.Label(row2, text="Биты:", bg="#1a1a1a", fg="#ccc", font=("Consolas", 8)).pack(side=tk.LEFT, padx=3)
        self.bits_combo = ttk.Combobox(row2, values=["7", "8"], state="readonly", width=4)
        self.bits_combo.set("7"); self.bits_combo.pack(side=tk.LEFT, padx=3)
        tk.Label(row2, text="Стоп:", bg="#1a1a1a", fg="#ccc", font=("Consolas", 8)).pack(side=tk.LEFT, padx=(10, 3))
        self.stop_combo = ttk.Combobox(row2, values=["1", "2"], state="readonly", width=4)
        self.stop_combo.set("2"); self.stop_combo.pack(side=tk.LEFT, padx=3)
        tk.Label(row2, text="Чётность:", bg="#1a1a1a", fg="#ccc", font=("Consolas", 8)).pack(side=tk.LEFT, padx=(10, 3))
        self.parity_combo = ttk.Combobox(row2, values=["None", "Even", "Odd"], state="readonly", width=7)
        self.parity_combo.set("Even"); self.parity_combo.pack(side=tk.LEFT, padx=3)
        tk.Label(row2, text="Handshake:", bg="#1a1a1a", fg="#ccc", font=("Consolas", 8)).pack(side=tk.LEFT, padx=(10, 3))
        self.handshake_combo = ttk.Combobox(row2, values=["None", "RTS/CTS", "DTR/DSR", "XON/XOFF"],
                                            state="readonly", width=9)
        self.handshake_combo.set("None"); self.handshake_combo.pack(side=tk.LEFT, padx=3)

        conn_frame = tk.Frame(self.settings_frame, bg="#1a1a1a"); conn_frame.pack(fill=tk.X, pady=4)
        self.connect_btn = tk.Button(conn_frame, text="🔌 Подключить", bg="#006400", fg="#fff",
                                     font=("Consolas", 9, "bold"), command=self._toggle_connection)
        self.connect_btn.pack(side=tk.LEFT, padx=3)
        tk.Button(conn_frame, text="🔍 Проверить", bg="#004488", fg="#fff", font=("Consolas", 8),
                  command=self._test_connection).pack(side=tk.LEFT, padx=3)
        tk.Button(conn_frame, text="💾 Сохранить профиль", bg="#8B4513", fg="#fff", font=("Consolas", 8),
                  command=self._save_current_profile).pack(side=tk.LEFT, padx=3)

        self.proto_frame = tk.Frame(left_frame, bg="#1c2222", padx=8, pady=3)
        self.proto_frame.pack(fill=tk.X)
        tk.Label(self.proto_frame, text="ПРОТОКОЛ ПЕРЕДАЧИ УП", bg="#1c2222", fg="#fa0",
                 font=("Consolas", 9, "bold")).pack(anchor="w")

        prow1 = tk.Frame(self.proto_frame, bg="#1c2222"); prow1.pack(fill=tk.X, pady=2)
        self.add_start_var = tk.BooleanVar(value=True)
        self.add_end_var = tk.BooleanVar(value=True)
        tk.Checkbutton(prow1, text="Начинать УП символом", variable=self.add_start_var, bg="#1c2222", fg="#0ff",
                       selectcolor="#333", font=("Consolas", 8),
                       command=self._sync_symbol_entries).pack(side=tk.LEFT)
        self.start_sym_var = tk.StringVar(value="%")
        self.start_sym_entry = tk.Entry(prow1, textvariable=self.start_sym_var, bg="#111", fg="#fff",
                                        font=("Consolas", 9), width=3)
        self.start_sym_entry.pack(side=tk.LEFT, padx=3)
        tk.Checkbutton(prow1, text="Заканчивать УП символом", variable=self.add_end_var, bg="#1c2222", fg="#0ff",
                       selectcolor="#333", font=("Consolas", 8),
                       command=self._sync_symbol_entries).pack(side=tk.LEFT, padx=(15, 0))
        self.end_sym_var = tk.StringVar(value="%")
        self.end_sym_entry = tk.Entry(prow1, textvariable=self.end_sym_var, bg="#111", fg="#fff",
                                      font=("Consolas", 9), width=3)
        self.end_sym_entry.pack(side=tk.LEFT, padx=3)
        tk.Label(prow1, text="Кодировка:", bg="#1c2222", fg="#ccc", font=("Consolas", 8)).pack(side=tk.LEFT, padx=(15, 3))
        self.encoding_combo = ttk.Combobox(prow1, values=ENCODINGS, state="readonly", width=7)
        self.encoding_combo.set("auto"); self.encoding_combo.pack(side=tk.LEFT)

        prow2 = tk.Frame(self.proto_frame, bg="#1c2222"); prow2.pack(fill=tk.X, pady=2)
        tk.Label(prow2, text="Режим передачи:", bg="#1c2222", fg="#ccc", font=("Consolas", 8)).pack(side=tk.LEFT, padx=3)
        self.tx_mode_combo = ttk.Combobox(prow2, values=[t for _, t in TX_MODES], state="readonly", width=20)
        self.tx_mode_combo.set(TX_MODES[0][1]); self.tx_mode_combo.pack(side=tk.LEFT, padx=3)
        tk.Label(prow2, text="Задержка символа, мс:", bg="#1c2222", fg="#ccc", font=("Consolas", 8)).pack(side=tk.LEFT, padx=(15, 3))
        self.char_delay_var = tk.StringVar(value="5")
        tk.Entry(prow2, textvariable=self.char_delay_var, bg="#111", fg="#fff", width=4,
                 font=("Consolas", 9)).pack(side=tk.LEFT)
        tk.Label(prow2, text="Задержка кадра, мс:", bg="#1c2222", fg="#ccc", font=("Consolas", 8)).pack(side=tk.LEFT, padx=(15, 3))
        self.line_delay_var = tk.StringVar(value="10")
        tk.Entry(prow2, textvariable=self.line_delay_var, bg="#111", fg="#fff", width=4,
                 font=("Consolas", 9)).pack(side=tk.LEFT)

        self.raw_frame = tk.Frame(left_frame, bg="#1c1c2a", padx=8, pady=3)
        self.raw_frame.pack(fill=tk.X)
        tk.Label(self.raw_frame, text="НАСТРОЙКИ RAW-ПЕРЕДАЧИ",
                 bg="#1c1c2a", fg="#fa0", font=("Consolas", 9, "bold")).pack(anchor="w")

        rr1 = tk.Frame(self.raw_frame, bg="#1c1c2a"); rr1.pack(fill=tk.X, pady=2)
        tk.Label(rr1, text="Размер чанка, байт:", bg="#1c1c2a", fg="#ccc",
                 font=("Consolas", 8)).pack(side=tk.LEFT, padx=3)
        tk.Entry(rr1, textvariable=self.raw_chunk_size_var, bg="#111", fg="#fff",
                 width=5, font=("Consolas", 9)).pack(side=tk.LEFT, padx=3)
        tk.Label(rr1, text="Пауза между чанками, мс:", bg="#1c1c2a", fg="#ccc",
                 font=("Consolas", 8)).pack(side=tk.LEFT, padx=(10, 3))
        tk.Entry(rr1, textvariable=self.raw_chunk_delay_var, bg="#111", fg="#fff",
                 width=5, font=("Consolas", 9)).pack(side=tk.LEFT, padx=3)

        rr2 = tk.Frame(self.raw_frame, bg="#1c1c2a"); rr2.pack(fill=tk.X, pady=2)
        tk.Checkbutton(rr2, text="ASCII-префикс перед блоком:", variable=self.raw_prefix_enabled,
                       bg="#1c1c2a", fg="#0ff", selectcolor="#333", font=("Consolas", 8),
                       command=self._sync_raw_prefix).pack(side=tk.LEFT)
        self.raw_prefix_entry = tk.Entry(rr2, textvariable=self.raw_prefix_text,
                                         bg="#111", fg="#fff", width=10, font=("Consolas", 9))
        self.raw_prefix_entry.pack(side=tk.LEFT, padx=3)
        tk.Label(rr2, text="Пауза после префикса, мс:", bg="#1c1c2a", fg="#ccc",
                 font=("Consolas", 8)).pack(side=tk.LEFT, padx=(10, 3))
        tk.Entry(rr2, textvariable=self.raw_prefix_delay_var, bg="#111", fg="#fff",
                 width=5, font=("Consolas", 9)).pack(side=tk.LEFT, padx=3)

        cmd_frame = tk.Frame(left_frame, bg="#222", padx=8, pady=3)
        cmd_frame.pack(fill=tk.X)
        tk.Label(cmd_frame, text="КОМАНДНАЯ ПАНЕЛЬ", bg="#222", fg="#fa0",
                 font=("Consolas", 9, "bold")).pack(anchor="w")

        file_frame1 = tk.Frame(cmd_frame, bg="#222"); file_frame1.pack(fill=tk.X, pady=2)
        tk.Label(file_frame1, text="📤 Файл для передачи:", bg="#222", fg="#ccc", font=("Consolas", 8),
                 width=18, anchor="w").pack(side=tk.LEFT, padx=3)
        tk.Entry(file_frame1, textvariable=self.selected_send_file, bg="#111", fg="#fff",
                 width=38).pack(side=tk.LEFT, padx=3, fill=tk.X, expand=True)
        tk.Button(file_frame1, text="Обзор...", bg="#444", fg="#fff", font=("Consolas", 8),
                  command=lambda: self._browse_file(self.selected_send_file)).pack(side=tk.LEFT, padx=3)

        file_frame2 = tk.Frame(cmd_frame, bg="#222"); file_frame2.pack(fill=tk.X, pady=2)
        tk.Label(file_frame2, text="📥 Файл для сохранения:", bg="#222", fg="#ccc", font=("Consolas", 8),
                 width=18, anchor="w").pack(side=tk.LEFT, padx=3)
        tk.Entry(file_frame2, textvariable=self.selected_recv_file, bg="#111", fg="#fff",
                 width=38).pack(side=tk.LEFT, padx=3, fill=tk.X, expand=True)
        tk.Button(file_frame2, text="Обзор...", bg="#444", fg="#fff", font=("Consolas", 8),
                  command=lambda: self._browse_file_save(self.selected_recv_file)).pack(side=tk.LEFT, padx=3)

        dump_frame = tk.Frame(cmd_frame, bg="#222"); dump_frame.pack(fill=tk.X, pady=2)
        tk.Label(dump_frame, text="📥 Файл дампа ОЗУ:", bg="#222", fg="#ccc", font=("Consolas", 8),
                 width=18, anchor="w").pack(side=tk.LEFT, padx=3)
        tk.Entry(dump_frame, textvariable=self.selected_dump_file, bg="#111", fg="#fff",
                 width=38).pack(side=tk.LEFT, padx=3, fill=tk.X, expand=True)
        tk.Button(dump_frame, text="Обзор...", bg="#444", fg="#fff", font=("Consolas", 8),
                  command=self._browse_dump_file).pack(side=tk.LEFT, padx=3)
        tk.Button(dump_frame, text="📂 Открыть", bg="#004488", fg="#fff", font=("Consolas", 8),
                  command=self._open_dump_in_editor).pack(side=tk.LEFT, padx=3)

        ctrl_frame = tk.Frame(cmd_frame, bg="#222"); ctrl_frame.pack(fill=tk.X, pady=4)
        self.send_btn = tk.Button(ctrl_frame, text="📤 ПЕРЕДАЧА", bg="#006400", fg="#fff",
                                  font=("Consolas", 9, "bold"), width=12, command=self._start_send)
        self.send_btn.pack(side=tk.LEFT, padx=2)
        self.recv_btn = tk.Button(ctrl_frame, text="📥 ПРИЁМ УП", bg="#004488", fg="#fff",
                                  font=("Consolas", 9, "bold"), width=12, command=self._start_receive)
        self.recv_btn.pack(side=tk.LEFT, padx=2)
        self.dump_btn = tk.Button(ctrl_frame, text="📥 ДАМП ОЗУ", bg="#8B4513", fg="#fff",
                                  font=("Consolas", 9, "bold"), width=12, command=self._start_ram_dump_receive)
        self.dump_btn.pack(side=tk.LEFT, padx=2)
        self.test_btn = tk.Button(ctrl_frame, text="🔄 ТЕСТ", bg="#8B4513", fg="#fff",
                                  font=("Consolas", 9, "bold"), width=10, command=self._start_test_cycle)
        self.test_btn.pack(side=tk.LEFT, padx=2)
        tk.Button(ctrl_frame, text="🔬 АНАЛИЗ УП", bg="#008B8B", fg="#fff",
                  font=("Consolas", 9, "bold"), width=11, command=self._open_analyzer).pack(side=tk.LEFT, padx=2)
        self.pause_btn = tk.Button(ctrl_frame, text="⏸ ПАУЗА", bg="#444", fg="#fff",
                                   font=("Consolas", 9), width=9, command=self._pause_transfer, state=tk.DISABLED)
        self.pause_btn.pack(side=tk.LEFT, padx=2)
        self.stop_btn = tk.Button(ctrl_frame, text="⏹ СТОП", bg="#8B0000", fg="#fff",
                                  font=("Consolas", 9), width=9, command=self._stop_all, state=tk.DISABLED)
        self.stop_btn.pack(side=tk.LEFT, padx=2)

        right_frame = tk.Frame(main_paned, bg="#111")
        main_paned.add(right_frame, width=180)

        log_header = tk.Frame(right_frame, bg="#111"); log_header.pack(fill=tk.X, padx=5, pady=3)
        tk.Label(log_header, text="ЛОГ ОБМЕНА", bg="#111", fg="#0ff",
                 font=("Consolas", 9, "bold")).pack(side=tk.LEFT)
        tk.Button(log_header, text="🗑", bg="#444", fg="#fff", font=("Consolas", 8), width=3,
                  command=self._clear_log).pack(side=tk.RIGHT)

        self.log_text = scrolledtext.ScrolledText(right_frame, bg="#0a0a0a", fg="#0f0",
                                                  font=("Consolas", 8), state=tk.DISABLED)
        self.log_text.pack(fill=tk.BOTH, expand=True, padx=5, pady=(0, 5))
        self.log_text.tag_configure("TX", foreground="#00ffff")
        self.log_text.tag_configure("RX", foreground="#ffff00")
        self.log_text.tag_configure("INFO", foreground="#00ff00")
        self.log_text.tag_configure("WARN", foreground="#ffa500")
        self.log_text.tag_configure("ERROR", foreground="#ff0000")
        self.log_text.tag_configure("SYS", foreground="#888888")

    # [1.6.2] Обработчик выбора модели ЧПУ
    def _on_cnc_model_selected(self, event=None):
        model_key = self.cnc_model_var.get()
        model_info = CNC_MODELS.get(model_key, CNC_MODELS['NC31M'])
        self._update_model_info()
        self._debug(f"Выбрана модель ЧПУ: {model_info['name']} ({model_key})", "ACTION", "CNC_MODEL")
        self.add_log(f"🏭 Модель ЧПУ: {model_info['name']}", "INFO")
        
        # Если порт подключён — предупредить о необходимости переподключения
        if self.rs232.is_connected:
            self.add_log("⚠ Для применения настроек модели переподключите порт", "WARN")

    def _update_model_info(self):
        model_key = self.cnc_model_var.get()
        model_info = CNC_MODELS.get(model_key, CNC_MODELS['NC31M'])
        info = (f"{model_info['name']} | {model_info['protocol']} | "
                f"Монитор: {model_info['monitor_baud']}/{model_info['monitor_bytesize']}/"
                f"{model_info['monitor_stopbits']}/{model_info['monitor_parity']}")
        self.model_info_lbl.config(text=info)

    def _apply_cnc_model_defaults(self, for_mode='monitor'):
        """Применяет настройки по умолчанию для выбранной модели ЧПУ."""
        model_key = self.cnc_model_var.get()
        model_info = CNC_MODELS.get(model_key, CNC_MODELS['NC31M'])
        
        if for_mode == 'monitor':
            self.baud_combo.set(str(model_info['monitor_baud']))
            self.bits_combo.set(str(model_info['monitor_bytesize']))
            self.stop_combo.set(str(model_info['monitor_stopbits']))
            self.parity_combo.set(model_info['monitor_parity'])
            self.handshake_combo.set(model_info['monitor_handshake'])
        elif for_mode == 'irps':
            self.baud_combo.set(str(model_info['irps_baud']))
            self.bits_combo.set(str(model_info['irps_bytesize']))
            self.stop_combo.set(str(model_info['irps_stopbits']))
            self.parity_combo.set(model_info['irps_parity'])
            self.handshake_combo.set(model_info['irps_handshake'])

    def _sync_raw_prefix(self):
        state = tk.NORMAL if self.raw_prefix_enabled.get() else tk.DISABLED
        self.raw_prefix_entry.config(state=state)

    def _sync_symbol_entries(self):
        self.start_sym_entry.config(state=tk.NORMAL if self.add_start_var.get() else tk.DISABLED)
        self.end_sym_entry.config(state=tk.NORMAL if self.add_end_var.get() else tk.DISABLED)

    def add_log(self, message, level="INFO"):
        stamp = datetime.now().strftime('%H:%M:%S')
        self._log_q.put((f"[{stamp}] {message}", level))

    def _drain_log(self):
        try:
            while True:
                message, level = self._log_q.get_nowait()
                if not self.log_text.winfo_exists():
                    break
                self.log_text.config(state=tk.NORMAL)
                self.log_text.insert(tk.END, message + "\n", level)
                self.log_text.see(tk.END)
                if int(self.log_text.index('end-1c').split('.')[0]) > 1000:
                    self.log_text.delete('1.0', '200.0')
                self.log_text.config(state=tk.DISABLED)
        except queue.Empty:
            pass
        finally:
            self.after(50, self._drain_log)

    def set_status(self, message, color="#0ff"):
        self.after(0, lambda: self.status_label.winfo_exists() and
                   self.status_label.config(text=message, fg=color))

    def _clear_log(self):
        self.log_text.config(state=tk.NORMAL)
        self.log_text.delete('1.0', tk.END)
        self.log_text.config(state=tk.DISABLED)

    def _update_indicators(self):
        if not self.winfo_exists():
            return
        if self.rs232.is_connected:
            now = time.time()
            signals = self.rs232.get_signal_states()
            for signal, lbl in self.indicators.items():
                if signal == 'TX':
                    on = now - self.rs232.last_tx_at < 0.25
                elif signal == 'RX':
                    on = now - self.rs232.last_rx_at < 0.25
                else:
                    on = bool(signals.get(signal, False))
                lbl.config(fg="#0f0" if on else "#444")
            self.after(120, self._update_indicators)
        else:
            for lbl in self.indicators.values():
                lbl.config(fg="#444")

    def _update_mode_visibility(self):
        mode = self.current_mode.get()
        if hasattr(self, 'proto_frame'):
            if mode == 'raw_sender':
                self.proto_frame.pack_forget()
            else:
                if not self.proto_frame.winfo_ismapped():
                    self.proto_frame.pack(fill=tk.X, after=self.settings_frame, pady=3)
        if hasattr(self, 'raw_frame'):
            if mode == 'raw_sender':
                if not self.raw_frame.winfo_ismapped():
                    self.raw_frame.pack(fill=tk.X, after=self.proto_frame if self.proto_frame.winfo_ismapped() else self.settings_frame, pady=3)
            else:
                self.raw_frame.pack_forget()

    def _refresh_ports(self):
        current = (self.port_combo.get() or "").split(" - ")[0]
        ports = serial.tools.list_ports.comports()
        port_list = [f"{port.device} - {port.description}" for port in ports]
        self.port_combo['values'] = port_list
        for i, p in enumerate(port_list):
            if p.split(" - ")[0] == current:
                self.port_combo.current(i)
                return
        if port_list:
            self.port_combo.current(0)
            self.add_log(f"🔍 Найдено {len(port_list)} COM-портов", "INFO")

    def _refresh_profiles(self):
        profiles = ProfileManager.list_profiles()
        display_list = []
        for filename in profiles:
            data = ProfileManager.load_profile(filename)
            if data:
                display_list.append(f"{ProfileManager.get_profile_name(data)} "
                                    f"[{ProfileManager.get_profile_summary(data)}] ({filename})")
        self.profile_combo['values'] = display_list
        if self.current_profile:
            for i, p in enumerate(profiles):
                if p == self.current_profile:
                    self.profile_combo.current(i)
                    break

    def _load_last_profile(self):
        create_default_profiles()
        self._refresh_profiles()
        last = self.terminal_config.get_last_profile()
        if last and last in ProfileManager.list_profiles():
            data = ProfileManager.load_profile(last)
            if data:
                self._apply_profile_data(data, last)
                return
        if ProfileManager.list_profiles():
            self.add_log("ℹ Последний профиль не найден — примените профиль из списка", "WARN")

    def _on_profile_selected(self, event):
        idx = self.profile_combo.current()
        profiles = ProfileManager.list_profiles()
        if 0 <= idx < len(profiles):
            filename = profiles[idx]
            self._debug(f"Выбран профиль: {filename}", "ACTION", "PROFILE")
            data = ProfileManager.load_profile(filename)
            if data:
                self._apply_profile_data(data, filename)
                self.terminal_config.set_last_profile(filename)
                self._debug(f"Применён профиль: {filename}", "INFO", "PROFILE")

    def _get_protocol_from_ui(self):
        tmode = self.tx_mode_combo.get()
        tmode_key = next((k for k, t in TX_MODES if t == tmode), 'char')
        try:
            char_delay = max(0, int(self.char_delay_var.get()))
        except ValueError:
            char_delay = 5
        try:
            line_delay = max(0, int(self.line_delay_var.get()))
        except ValueError:
            line_delay = 10
        return {
            'start_symbol': self.start_sym_var.get() or '%',
            'end_symbol': self.end_sym_var.get() or '%',
            'add_start_symbol': self.add_start_var.get(),
            'add_end_symbol': self.add_end_var.get(),
            'transmission_mode': tmode_key,
            'char_delay_ms': char_delay,
            'line_delay_ms': line_delay,
            'file_encoding': self.encoding_combo.get() or 'auto',
        }

    def _apply_protocol(self, proto):
        self.punch_reader.protocol = dict(proto)
        self.punch_receiver.apply_protocol(proto)
        self.start_sym_var.set(proto['start_symbol'])
        self.end_sym_var.set(proto['end_symbol'])
        self.add_start_var.set(bool(proto['add_start_symbol']))
        self.add_end_var.set(bool(proto['add_end_symbol']))
        self.tx_mode_combo.set(next((t for k, t in TX_MODES if k == proto['transmission_mode']), TX_MODES[0][1]))
        self.char_delay_var.set(str(proto['char_delay_ms']))
        self.line_delay_var.set(str(proto['line_delay_ms']))
        self.encoding_combo.set(proto.get('file_encoding', 'auto'))
        self._sync_symbol_entries()

    def _apply_profile_data(self, data, filename):
        self.current_profile = filename
        profiles = ProfileManager.list_profiles()
        for i, p in enumerate(profiles):
            if p == filename:
                self.profile_combo.current(i)
                break
        
        # [1.6.2] Восстанавливаем модель ЧПУ из профиля
        model_key = data.get('CNC.model', 'NC31M')
        if model_key in CNC_MODELS:
            self.cnc_model_var.set(model_key)
            self._update_model_info()
        
        port = data.get('Connection.port', 'COM1')
        for i, p in enumerate(self.port_combo['values']):
            if p.split(" - ")[0] == port:
                self.port_combo.current(i)
                break
        self.baud_combo.set(data.get('Connection.baudrate', '1200'))
        self.bits_combo.set(data.get('Connection.bytesize', '7'))
        self.stop_combo.set(data.get('Connection.stopbits', '2'))
        self.parity_combo.set(data.get('Connection.parity', 'Even'))
        self.handshake_combo.set(data.get('Connection.handshake', 'None'))
        self.current_mode.set(data.get('Mode.mode', 'punch_reader'))
        self._apply_protocol({
            'start_symbol': data.get('Protocol.start_symbol', '%'),
            'end_symbol': data.get('Protocol.end_symbol', '%'),
            'add_start_symbol': data.get('Protocol.add_start_symbol', '1') == '1',
            'add_end_symbol': data.get('Protocol.add_end_symbol', '1') == '1',
            'transmission_mode': data.get('Protocol.transmission_mode', 'char'),
            'char_delay_ms': int(data.get('Protocol.char_delay_ms', '5') or 5),
            'line_delay_ms': int(data.get('Protocol.line_delay_ms', '10') or 10),
            'file_encoding': data.get('Protocol.file_encoding', 'auto'),
        })
        self.selected_send_file.set(data.get('Files.last_send_file', ''))
        self.selected_recv_file.set(data.get('Files.last_receive_file', ''))
        self._on_mode_changed(silent=True)
        self.add_log(f"📋 Применён профиль: {filename}", "SYS")

    def _save_current_profile(self):
        port_text = self.port_combo.get()
        port = port_text.split(" - ")[0] if port_text else 'COM1'
        proto = self._get_protocol_from_ui()
        data = {
            'CNC.model': self.cnc_model_var.get(),  # [1.6.2]
            'Connection.port': port,
            'Connection.baudrate': self.baud_combo.get(),
            'Connection.bytesize': self.bits_combo.get(),
            'Connection.stopbits': self.stop_combo.get(),
            'Connection.parity': self.parity_combo.get(),
            'Connection.handshake': self.handshake_combo.get(),
            'Mode.mode': self.current_mode.get(),
            'Protocol.start_symbol': proto['start_symbol'],
            'Protocol.end_symbol': proto['end_symbol'],
            'Protocol.add_start_symbol': '1' if proto['add_start_symbol'] else '0',
            'Protocol.add_end_symbol': '1' if proto['add_end_symbol'] else '0',
            'Protocol.transmission_mode': proto['transmission_mode'],
            'Protocol.char_delay_ms': str(proto['char_delay_ms']),
            'Protocol.line_delay_ms': str(proto['line_delay_ms']),
            'Protocol.file_encoding': proto['file_encoding'],
            'Files.last_send_file': self.selected_send_file.get(),
            'Files.last_receive_file': self.selected_recv_file.get(),
        }
        if self.current_profile:
            existing = ProfileManager.load_profile(self.current_profile)
            if existing:
                for key in ['Profile.name', 'Profile.description', 'Profile.created', 'Profile.version']:
                    if key in existing:
                        data[key] = existing[key]
        dialog = SaveProfileDialog(self, data)
        self.wait_window(dialog)
        if dialog.result:
            filename = dialog.result.pop('filename')
            full_data = dict(data)
            full_data.update(dialog.result)
            full_data['Profile.modified'] = _now()
            full_data.setdefault('Profile.created', full_data['Profile.modified'])
            if ProfileManager.save_profile(filename, full_data):
                self.current_profile = filename
                self.terminal_config.set_last_profile(filename)
                self._refresh_profiles()
                messagebox.showinfo("Успех", f"Профиль сохранён: {filename}")

    def _open_config_manager(self):
        self._debug("Открыт менеджер профилей (Ctrl+P)", "ACTION", "DIALOG")
        ConfigManagerDialog(self, on_apply_callback=self._apply_profile_by_filename)

    def _apply_profile_by_filename(self, filename):
        data = ProfileManager.load_profile(filename)
        if data:
            self._apply_profile_data(data, filename)
            self.terminal_config.set_last_profile(filename)
            self._refresh_profiles()

    def _restore_default_profiles(self):
        dialog = RestoreDefaultsDialog(self)
        self.wait_window(dialog)
        if not dialog.result:
            return
        restored = []
        for item in DEFAULT_PROFILES_DATA:
            if item['filename'] in dialog.result:
                if ProfileManager.save_profile(item['filename'], dict(item['data'])):
                    restored.append(item['filename'])
        if restored:
            self._refresh_profiles()
            messagebox.showinfo("Восстановление завершено",
                                f"✅ Восстановлено профилей: {len(restored)}\n\n"
                                f"{chr(10).join('• ' + f for f in restored)}")
            self.add_log(f"🔄 Восстановлено профилей: {len(restored)}", "INFO")

    def _browse_file(self, var):
        init = safe_initial_dir(var.get())
        try:
            path = filedialog.askopenfilename(
                title="Выберите файл УП", initialdir=init,
                filetypes=[("Все файлы", "*.*"), ("Текстовые", "*.txt *.nc *.cnc")])
        except Exception as e:
            logger.warning(f"Диалог с initialdir не открылся ({e})")
            path = filedialog.askopenfilename(title="Выберите файл УП",
                                              filetypes=[("Все файлы", "*.*"), ("Текстовые", "*.txt *.nc *.cnc")])
        if path:
            var.set(path)

    def _browse_file_save(self, var):
        init = safe_initial_dir(var.get())
        try:
            path = filedialog.asksaveasfilename(
                title="Сохранить как...", initialdir=init, defaultextension=".nc",
                filetypes=[("NC файлы", "*.nc"), ("Текстовые", "*.txt")])
        except Exception as e:
            logger.warning(f"Диалог с initialdir не открылся ({e})")
            path = filedialog.asksaveasfilename(title="Сохранить как...", defaultextension=".nc",
                                                filetypes=[("NC файлы", "*.nc"), ("Текстовые", "*.txt")])
        if path:
            var.set(path)

    def _browse_dump_file(self):
        init = safe_initial_dir(self.selected_dump_file.get())
        try:
            path = filedialog.askopenfilename(
                title="Выберите файл дампа ОЗУ", initialdir=init,
                filetypes=[("Бинарные файлы", "*.bin"), ("Все файлы", "*.*")])
        except Exception:
            path = filedialog.askopenfilename(title="Выберите файл дампа ОЗУ",
                                              filetypes=[("Бинарные файлы", "*.bin"), ("Все файлы", "*.*")])
        if path:
            self.selected_dump_file.set(path)

    def _open_dump_in_editor(self):
        dump_path = self.selected_dump_file.get()
        if not dump_path or not os.path.exists(dump_path):
            messagebox.showwarning("Внимание", "Выберите файл дампа ОЗУ (.bin)")
            return
        self._debug(f"Открытие дампа {dump_path} в редакторе зон", "ACTION", "DUMP")
        editor = ZoneEditorDialog(self, self.rs232, self.raw_sender,
                                  cnc_model=self.cnc_model_var.get())
        try:
            raw = open(dump_path, 'rb').read()
            editor.container = Nc31mContainer.parse(raw)
            if editor.container.data_bytes:
                editor.dump = RamDump.from_binary(editor.container.data_bytes, base=0x45A7 * 2)
                editor._refresh_all_zones()
                editor.status_lbl.config(text=f"✅ Загружено ({len(raw)} Б)", fg="#0f0")
                editor.info_label.config(text=f"Программа: «{editor.container.program_name}»")
            else:
                messagebox.showwarning("Внимание", "Не удалось распарсить контейнер")
        except Exception as e:
            messagebox.showerror("Ошибка", f"Не удалось загрузить дамп:\n{e}")

    def _start_ram_dump_receive(self):
        """Принять дамп ОЗУ НЦ31М (~+6) и сохранить в .bin"""
        self._debug("Пользователь запустил приём дампа ОЗУ (Ctrl+F6)", "ACTION", "DUMP")

        if not self.rs232.is_connected:
            messagebox.showerror("Ошибка", "Сначала подключитесь к COM-порту")
            return

        if self._any_busy():
            self.add_log("⚠ Идёт другая операция — нажмите СТОП", "WARN")
            return

        # [1.6.2] Используем настройки модели ЧПУ
        model_key = self.cnc_model_var.get()
        model_info = CNC_MODELS.get(model_key, CNC_MODELS['NC31M'])
        required_baud = model_info['monitor_baud']

        try:
            current_baud = self.rs232.serial.baudrate if self.rs232.serial else 0
        except Exception:
            current_baud = 0

        if current_baud != required_baud:
            result = messagebox.askyesno(
                "Неверная скорость",
                f"Текущая скорость: {current_baud} бод\n\n"
                f"Для модели {model_info['name']} требуется {required_baud} бод.\n\n"
                f"Переключить скорость автоматически?",
            )
            if result:
                try:
                    port = self.rs232.serial.port
                except Exception:
                    messagebox.showerror("Ошибка", "Не удалось определить порт")
                    return
                self.rs232.disconnect()
                time.sleep(0.5)
                if not self.rs232.connect(port, required_baud,
                                          model_info['monitor_bytesize'],
                                          model_info['monitor_stopbits'],
                                          model_info['monitor_parity'],
                                          model_info['monitor_handshake']):
                    messagebox.showerror("Ошибка", f"Не удалось подключиться на {required_baud} бод")
                    return
                self.add_log(f"🔄 Скорость изменена на {required_baud} бод", "INFO")
            else:
                return

        dump_path = self.selected_dump_file.get()
        if not dump_path:
            dump_path = os.path.join(PROGRAMS_DIR, f"{model_key.lower()}_dump_{datetime.now():%Y%m%d_%H%M%S}.bin")
            self.selected_dump_file.set(dump_path)

        def dump_log(msg, level="INFO"):
            self.add_log(msg, level)
            try:
                debug_logger.log(
                    getattr(logging, level.upper(), logging.DEBUG),
                    f"[DumpRX] {msg}",
                )
            except Exception:
                pass

        self.ram_dump_receiver = RamDumpReceiver(self.rs232, log_cb=dump_log)

        self.add_log("📥 Начало приёма дампа ОЗУ (~+6)...", "INFO")
        self.add_log("⏳ Введите ~+6 на стойке", "INFO")
        self.set_status("ПРИЁМ ДАМПА ОЗУ...", "#fa0")
        self._set_buttons_state(running=True)

        if self.ram_dump_receiver.start():
            def check():
                if self.ram_dump_receiver.is_receiving:
                    self.after(500, check)
                else:
                    self._set_buttons_state(running=False)
                    if self.ram_dump_receiver.raw_bytes:
                        try:
                            with open(dump_path, 'wb') as f:
                                f.write(self.ram_dump_receiver.raw_bytes)
                            self.add_log(f"💾 Дамп сохранён: {dump_path} ({len(self.ram_dump_receiver.raw_bytes)} Б)", "INFO")
                            debug_logger.info(f"[DumpRX] 💾 Сохранён: {dump_path} ({len(self.ram_dump_receiver.raw_bytes)} Б)")
                            self.set_status(f"ДАМП СОХРАНЁН: {len(self.ram_dump_receiver.raw_bytes)} Б", "#0f0")
                            messagebox.showinfo("Успех",
                                f"✅ Дамп ОЗУ принят и сохранён:\n{dump_path}\n\n"
                                f"Размер: {len(self.ram_dump_receiver.raw_bytes)} байт\n\n"
                                f"Откройте файл в редакторе зон (Ctrl+R → 📂 Загрузить дамп)")
                        except Exception as e:
                            self.add_log(f"❌ Ошибка сохранения: {e}", "ERROR")
                            debug_logger.error(f"[DumpRX] ❌ Ошибка сохранения: {e}")
                            self.set_status("ОШИБКА СОХРАНЕНИЯ", "#f44")
                    else:
                        self.add_log("❌ Дамп не получен", "ERROR")
                        debug_logger.error("[DumpRX] ❌ Дамп не получен (пустой буфер)")
                        self.set_status("ДАМП НЕ ПОЛУЧЕН", "#f44")
            self.after(500, check)

    def _toggle_connection(self):
        if self.rs232.is_connected:
            self._debug("Пользователь нажал «Отключить»", "ACTION", "CONN")
            self._stop_all()
            self.rs232.disconnect()
            self.connect_btn.config(text="🔌 Подключить", bg="#006400")
            self.status_label.config(text="⚪ Отключено", fg="#888")
            self._update_indicators()
            self.add_log("🔌 Порт отключён", "SYS")
            self._debug("Порт отключён", "INFO", "CONN")
        else:
            self._debug("Пользователь нажал «Подключить»", "ACTION", "CONN")
            port_text = self.port_combo.get()
            if not port_text:
                self._debug("Ошибка: COM-порт не выбран", "WARN", "CONN")
                messagebox.showerror("Ошибка", "Выберите COM-порт")
                return
            port = port_text.split(" - ")[0]
            baud = self.baud_combo.get()
            bits = self.bits_combo.get()
            stop = self.stop_combo.get()
            parity = self.parity_combo.get()
            hs = self.handshake_combo.get()
            self._debug(
                f"Попытка подключения: {port} @ {baud} бод, "
                f"{bits}/{stop}/{parity}, handshake={hs}",
                "INFO", "CONN",
            )
            if self.rs232.connect(port, baud, bits, stop, parity, hs):
                self.connect_btn.config(text="🔌 Отключить", bg="#8B0000")
                model_key = self.cnc_model_var.get()
                model_info = CNC_MODELS.get(model_key, CNC_MODELS['NC31M'])
                self.status_label.config(text=f"🟢 {model_info['name']}: {port}", fg="#0f0")
                self._update_indicators()
                self._debug(f"✅ Подключено к {port}", "INFO", "CONN")
                if self.current_mode.get() == 'monitor':
                    self.port_monitor.start()
                    self._debug("Автоматически запущен монитор порта", "INFO", "CONN")
            else:
                self._debug(f"❌ Ошибка подключения к {port}", "ERROR", "CONN")

    def _test_connection(self):
        if not self.rs232.is_connected:
            messagebox.showinfo("Порт закрыт", "Сначала подключитесь к COM-порту")
            return
        self.add_log("🔍 Проверка сигналов порта...", "INFO")
        for name, value in self.rs232.get_signal_states().items():
            self.add_log(f"   {name}: {'●' if value else '○'}", "INFO")

    def _on_mode_changed(self, silent=False):
        mode = self.current_mode.get()
        if not silent:
            self._debug(f"Режим изменён на: {mode}", "ACTION", "MODE")
            self.add_log(f"🔄 Режим: {mode}", "INFO")
        if self.rs232.is_connected:
            if mode == 'monitor':
                self.port_monitor.start()
                self._debug("Монитор порта запущен", "INFO", "MODE")
            else:
                self.port_monitor.stop()
        self._update_mode_visibility()

    def _any_busy(self):
        return (self.punch_reader.is_reading or
                self.punch_receiver.is_receiving or
                self.port_monitor.is_monitoring or
                self.raw_sender.is_sending)

    def _start_send(self):
        self._debug("Пользователь запустил передачу (F5)", "ACTION", "TX")
        if not self.rs232.is_connected:
            self._debug("Ошибка: порт не подключён", "ERROR", "TX")
            messagebox.showerror("Ошибка", "Сначала подключитесь")
            return
        if self._any_busy():
            self._debug("Ошибка: другая операция активна", "WARN", "TX")
            self.add_log("⚠ Идёт другая операция — нажмите СТОП", "WARN")
            return
        file_path = self.selected_send_file.get()
        if not file_path or not os.path.exists(file_path):
            self._debug(f"Ошибка: файл не найден: {file_path}", "ERROR", "TX")
            messagebox.showerror("Ошибка", "Выберите существующий файл для передачи")
            return
        self._debug(f"Файл для передачи: {file_path} ({os.path.getsize(file_path)} байт)", "INFO", "TX")
        if self.current_mode.get() == 'raw_sender':
            self._apply_raw_settings()
            if self.raw_sender.load_file(file_path):
                if self.raw_sender.start_sending():
                    self._set_buttons_state(running=True)
            return
        if self.punch_reader.load_file(file_path):
            if self.punch_reader.start_reading():
                self._set_buttons_state(running=True)

    def _start_raw_send(self):
        self._debug("Пользователь запустил RAW-передачу (F8)", "ACTION", "RAW")
        self.current_mode.set('raw_sender')
        self._on_mode_changed()
        self._start_send()

    def _apply_raw_settings(self):
        try:
            cs = max(1, int(self.raw_chunk_size_var.get()))
        except ValueError:
            cs = 64
        try:
            cd = max(0, int(self.raw_chunk_delay_var.get()))
        except ValueError:
            cd = 5
        try:
            pd = max(0, int(self.raw_prefix_delay_var.get()))
        except ValueError:
            pd = 50
        self.raw_sender.settings = {
            'chunk_size': cs, 'chunk_delay_ms': cd,
            'send_prefix': bool(self.raw_prefix_enabled.get()),
            'prefix_text': self.raw_prefix_text.get(), 'prefix_delay_ms': pd,
        }

    def _start_receive(self):
        self._debug("Пользователь запустил приём (F6)", "ACTION", "RX")
        if not self.rs232.is_connected:
            messagebox.showerror("Ошибка", "Сначала подключитесь")
            return
        if self._any_busy():
            self.add_log("⚠ Идёт другая операция — нажмите СТОП", "WARN")
            return
        save_path = self.selected_recv_file.get()
        if not save_path:
            messagebox.showerror("Ошибка", "Укажите файл для сохранения")
            return
        if self.punch_receiver.start_receiving(save_path):
            self._set_buttons_state(running=True)

    def _start_test_cycle(self):
        if not self.rs232.is_connected or not self.selected_send_file.get() or not self.selected_recv_file.get():
            messagebox.showerror("Ошибка", "Подключитесь и выберите файлы для передачи и сохранения")
            return
        if self._any_busy():
            self.add_log("⚠ Идёт другая операция — нажмите СТОП", "WARN")
            return
        if not os.path.exists(self.selected_send_file.get()):
            messagebox.showerror("Ошибка", "Файл для передачи не найден")
            return
        self.current_mode.set('test_cycle')
        self.add_log("🔄 ЗАПУСК ТЕСТОВОГО ЦИКЛА", "SYS")
        def on_send_complete():
            self.add_log("⏳ Передача завершена. Ожидание 3 сек...", "INFO")
            time.sleep(3)
            self.add_log("📥 Запуск приёма УП от стойки...", "INFO")
            self.after(0, lambda: self._start_receive_after_send(
                self.selected_recv_file.get(), self.selected_send_file.get()))
        if self.punch_reader.load_file(self.selected_send_file.get()):
            def send_with_callback():
                self.punch_reader.start_reading()
                while self.punch_reader.is_reading:
                    time.sleep(0.1)
                on_send_complete()
            threading.Thread(target=send_with_callback, daemon=True).start()
            self._set_buttons_state(running=True)

    def _start_receive_after_send(self, recv_file, original_file):
        if self.punch_receiver.start_receiving(recv_file):
            self._set_buttons_state(running=True)
            def check_receive():
                if not self.punch_receiver.is_receiving:
                    self._compare_files(original_file, recv_file)
                else:
                    self.after(500, check_receive)
            self.after(500, check_receive)

    def _compare_files(self, original_file, received_file):
        self.add_log("═" * 50, "SYS")
        self.add_log("📊 СРАВНЕНИЕ ФАЙЛОВ", "SYS")
        try:
            orig, enc_o = read_text_file_auto(original_file, self.punch_reader.protocol.get('file_encoding', 'auto'))
            orig = orig.replace('\r\n', '\n').replace('\r', '\n')
            with open(received_file, 'r', encoding='utf-8') as f:
                recv = f.read().replace('\r\n', '\n').replace('\r', '\n')
            self.add_log(f"Исходный: {os.path.basename(original_file)} ({len(orig)} симв., {enc_o})", "INFO")
            self.add_log(f"Принятый: {os.path.basename(received_file)} ({len(recv)} симв.)", "INFO")
            differences = []
            min_len = min(len(orig), len(recv))
            for i in range(min_len):
                if orig[i] != recv[i]:
                    differences.append((i, orig[i], recv[i]))
            if len(orig) != len(recv):
                differences.append(('length', len(orig), len(recv)))
            if not differences:
                self.add_log("✅ ФАЙЛЫ ИДЕНТИЧНЫ!", "INFO")
                messagebox.showinfo("Тест завершён", f"✅ УП передана и принята без ошибок!\n\nРазмер: {len(orig)} символов")
            else:
                self.add_log(f"❌ ОБНАРУЖЕНО РАЗЛИЧИЙ: {len(differences)}", "ERROR")
                for pos, o, r in differences[:10]:
                    if pos == 'length':
                        self.add_log(f"   Длина: {o} vs {r}", "ERROR")
                    else:
                        o_hex = f"0x{ord(o):02X}" if o else 'N/A'
                        r_hex = f"0x{ord(r):02X}" if r else 'N/A'
                        self.add_log(f"   Позиция {pos}: «{o}» ({o_hex}) → «{r}» ({r_hex})", "ERROR")
                messagebox.showwarning("Обнаружены ошибки", f"Обнаружено {len(differences)} различий.\nСмотрите лог.")
        except Exception as e:
            self.add_log(f"❌ Ошибка сравнения: {e}", "ERROR")
        self._set_buttons_state(running=False)

    def _pause_transfer(self):
        self._debug("Пользователь нажал ПАУЗА (F9)", "ACTION", "CTRL")
        if self.raw_sender.is_sending:
            self.raw_sender.pause_sending()
        else:
            self.punch_reader.pause_reading()

    def _stop_all(self):
        self._debug("Пользователь нажал СТОП (Esc)", "ACTION", "CTRL")
        self.punch_reader.stop_reading()
        self.punch_receiver.stop_receiving()
        self.raw_sender.stop_sending()
        if self.current_mode.get() != 'monitor':
            self.port_monitor.stop()
        self._set_buttons_state(running=False)
        self._debug("Все операции остановлены", "INFO", "CTRL")

    def _set_buttons_state(self, running):
        state = tk.DISABLED if running else tk.NORMAL
        self.send_btn.config(state=state)
        self.recv_btn.config(state=state)
        self.test_btn.config(state=state)
        self.dump_btn.config(state=state)
        self.pause_btn.config(state=tk.NORMAL if running else tk.DISABLED)
        self.stop_btn.config(state=tk.NORMAL if running else tk.DISABLED)

    def _open_analyzer(self):
        self._debug("Открыт анализатор УП (Ctrl+A)", "ACTION", "DIALOG")
        NcAnalyzerDialog(self, recv_path_var=self.selected_recv_file)

    def _open_compiler(self):
        self._debug("Открыт конвертер УП → бинарник (Ctrl+K)", "ACTION", "DIALOG")
        Nc31CompilerDialog(self)

    def _open_zone_editor(self):
        self._debug("Открыт редактор зон ОЗУ 0-11 (Ctrl+R)", "ACTION", "DIALOG")
        ZoneEditorDialog(self, self.rs232, self.raw_sender,
                         cnc_model=self.cnc_model_var.get())

    def _export_debug_log(self):
        self._debug("Пользователь запросил экспорт Debug-лога", "ACTION", "EXPORT")
        if not os.path.exists(DEBUG_LOG_FILE):
            messagebox.showinfo("Информация", "Debug-лог ещё не создан.")
            return
        init = safe_initial_dir()
        try:
            dst = filedialog.asksaveasfilename(
                title="Сохранить Debug-лог", initialdir=init,
                initialfile=f"debug_log_{datetime.now():%Y%m%d_%H%M%S}.txt",
                defaultextension=".txt",
                filetypes=[("Текстовые файлы", "*.txt"), ("Все файлы", "*.*")],
            )
        except Exception:
            dst = filedialog.asksaveasfilename(
                title="Сохранить Debug-лог", defaultextension=".txt",
                filetypes=[("Текстовые файлы", "*.txt"), ("Все файлы", "*.*")],
            )
        if dst:
            try:
                shutil.copy2(DEBUG_LOG_FILE, dst)
                if os.path.exists(ACTION_LOG_FILE):
                    actions_dst = dst.replace('.txt', '_actions.txt')
                    shutil.copy2(ACTION_LOG_FILE, actions_dst)
                self._debug(f"Debug-лог экспортирован: {dst}", "INFO", "EXPORT")
                messagebox.showinfo(
                    "Успех",
                    f"✅ Debug-лог сохранён:\n{dst}\n\n"
                    f"Размер: {os.path.getsize(dst)} байт\n\n"
                    f"Отправьте этот файл разработчику.",
                )
            except Exception as e:
                self._debug(f"Ошибка экспорта: {e}", "ERROR", "EXPORT")
                messagebox.showerror("Ошибка", f"Не удалось сохранить:\n{e}")

    def _open_log_folder(self):
        self._debug("Пользователь открыл папку с логами", "ACTION", "EXPORT")
        try:
            os.startfile(BASE_PATH)
        except AttributeError:
            try:
                import subprocess
                subprocess.Popen(['xdg-open', BASE_PATH])
            except Exception:
                messagebox.showinfo("Папка", f"Логи находятся в:\n{BASE_PATH}")

    def _open_help(self):
        help_path = os.path.join(BASE_PATH, HELP_FILE)
        if os.path.exists(help_path):
            try:
                webbrowser.open(Path(help_path).as_uri())
                self.add_log("📖 Открыт файл справки", "INFO")
            except Exception as e:
                messagebox.showerror("Ошибка", f"Не удалось открыть справку:\n{e}")
        else:
            messagebox.showwarning("Файл не найден",
                                   f"Файл справки «{HELP_FILE}» не найден.\n\n"
                                   f"Ожидаемый путь:\n{help_path}\n\n"
                                   f"Положите файл справки в папку с программой.")

    def _show_about(self):
        about_win = tk.Toplevel(self)
        about_win.title("О программе")
        about_win.geometry("500x520")
        about_win.configure(bg="#111")
        about_win.transient(self)
        about_win.grab_set()
        tk.Label(about_win, text="🔌 Универсальный Терминал ЧПУ", bg="#111", fg="#0ff",
                 font=("Consolas", 14, "bold")).pack(pady=(20, 5))
        tk.Label(about_win, text=f"RS-232 Terminal ver. {VERSION}", bg="#111", fg="#0ff",
                 font=("Consolas", 12)).pack(pady=5)
        tk.Label(about_win, text="(поддержка НЦ31М, НЦ31-02, 2Р22, 4Р22, МС-2109, 2С42, НЦ3110Р)", bg="#111", fg="#fa0",
                 font=("Consolas", 9)).pack(pady=5)
        tk.Frame(about_win, bg="#333", height=2).pack(fill=tk.X, padx=20, pady=10)
        tk.Label(about_win, text="Разработчик:", bg="#111", fg="#888", font=("Consolas", 10)).pack()
        tk.Label(about_win, text="Дмитрий Шумилин", bg="#111", fg="#fff",
                 font=("Consolas", 12, "bold")).pack(pady=5)
        tk.Label(about_win, text="Email:", bg="#111", fg="#888", font=("Consolas", 10)).pack()
        email_lbl = tk.Label(about_win, text="simulator_nc31@mail.ru", bg="#111", fg="#0ff",
                             font=("Consolas", 10), cursor="hand2")
        email_lbl.pack(pady=5)
        email_lbl.bind("<Button-1>", lambda e: webbrowser.open("mailto:simulator_nc31@mail.ru"))
        tk.Frame(about_win, bg="#333", height=2).pack(fill=tk.X, padx=20, pady=10)
        tk.Label(about_win, text="Благодарность за тестирование:", bg="#111", fg="#888",
                 font=("Consolas", 10)).pack()
        tk.Label(about_win, text="Анатолий Макаревич", bg="#111", fg="#fa0",
                 font=("Consolas", 11, "bold")).pack(pady=5)
        tk.Label(about_win, text="Аня Марко", bg="#111", fg="#fa0",
                 font=("Consolas", 11, "bold")).pack(pady=5)
        tk.Frame(about_win, bg="#333", height=2).pack(fill=tk.X, padx=20, pady=10)
        desc_text = ("Программа предназначена для эмуляции\n"
                     "считывателя перфоленты и НМЛ для стоек ЧПУ\n"
                     "НЦ31-02, НЦ31М, 2Р22, 4Р22 через RS-232.\n\n"
                     "⚡ Поддерживаемые модели:\n"
                     "  • НЦ31М (клон, RS-232, 2400 бод)\n"
                     "  • НЦ31-02 (ИРПС, 1200 бод)\n"
                     "  • 2Р22, 4Р22 (ИРПС)\n"
                     "  • МС-2109, 2С42, НЦ3110Р\n\n"
                     "© 2026 Дмитрий Шумилин")
        tk.Label(about_win, text=desc_text, bg="#111", fg="#888", font=("Consolas", 9),
                 justify=tk.CENTER).pack(pady=10)
        tk.Button(about_win, text="Закрыть", bg="#444", fg="#fff", font=("Consolas", 10),
                  width=15, command=about_win.destroy).pack(pady=10)

    def show_donation_window(self):
        win = tk.Toplevel(self)
        win.title("Поддержать проект ☕")
        win.geometry("450x580")
        win.configure(bg="#111")
        win.transient(self)
        win.grab_set()
        tk.Label(win, text="Программа в открытом бета-тестировании.",
                 bg="#111", fg="#00ff00", font=("Consolas", 10)).pack(pady=(10, 0))
        tk.Label(win, text="Если вам нравится терминал, вы можете поддержать разработку!",
                 bg="#111", fg="#ffff00", font=("Consolas", 9)).pack(pady=5)
        qr_frame = tk.Frame(win, bg="#222", padx=15, pady=15)
        qr_frame.pack(fill=tk.X, padx=20, pady=10)
        tk.Label(qr_frame, text="📱 QR-код для быстрой оплаты",
                 bg="#222", fg="#00ffff", font=("Consolas", 10, "bold")).pack()
        qr_path = get_resource_path("fpsQrQode.png")
        if qr_path:
            try:
                from PIL import Image, ImageTk
                qr_img = Image.open(qr_path).resize((200, 200))
                photo = ImageTk.PhotoImage(qr_img)
                qr_label = tk.Label(qr_frame, image=photo, bg="white")
                qr_label.image = photo
                qr_label.pack(pady=10)
            except Exception as e:
                tk.Label(qr_frame, text=f"QR-код не загружен: {e}",
                         bg="#222", fg="#f44", font=("Consolas", 9)).pack(pady=10)
        else:
            tk.Label(qr_frame, text="Файл fpsQrQode.png не найден\n(положите рядом с программой)",
                     bg="#222", fg="#fa0", font=("Consolas", 9), justify=tk.CENTER).pack(pady=10)
        tk.Label(qr_frame, text="Отсканируйте камерой телефона",
                 bg="#222", fg="#888", font=("Consolas", 8)).pack()
        req_frame = tk.Frame(win, bg="#222", padx=15, pady=10)
        req_frame.pack(fill=tk.X, padx=20, pady=10)
        tk.Label(req_frame, text="📋 Реквизиты для перевода:",
                 bg="#222", fg="#00ff00", font=("Consolas", 10, "bold")).pack(anchor="w")
        card_number = "2200 2488 0296 5433"
        card_holder = "ДМИТРИЙ ШУМИЛИН"
        card_frame = tk.Frame(req_frame, bg="#333", pady=5)
        card_frame.pack(fill=tk.X, pady=5)
        tk.Label(card_frame, text="Банк: ВТБ",
                 bg="#333", fg="#00ffff", font=("Consolas", 9)).pack(anchor="w")
        tk.Label(card_frame, text=card_number,
                 bg="#333", fg="#ffffff", font=("Consolas", 12, "bold")).pack(anchor="w")
        tk.Label(card_frame, text=f"Получатель: {card_holder}",
                 bg="#333", fg="#888", font=("Consolas", 8)).pack(anchor="w")
        def copy_card():
            try:
                win.clipboard_clear()
                win.clipboard_append(card_number.replace(" ", ""))
                win.update()
                messagebox.showinfo("Скопировано", "Номер карты скопирован в буфер обмена!", parent=win)
            except Exception:
                pass
        tk.Button(req_frame, text="📋 Скопировать номер карты", bg="#004488", fg="white",
                  command=copy_card, font=("Consolas", 9)).pack(anchor="w", pady=5)
        instr = tk.Text(win, height=3, bg="#111", fg="#888", font=("Consolas", 9),
                        wrap=tk.WORD, relief=tk.FLAT)
        instr.pack(fill=tk.X, padx=20, pady=5)
        instr.insert(tk.END, "💡 Любая сумма — это вклад в развитие проекта.\nСпасибо за вашу поддержку! 🙏")
        instr.config(state=tk.DISABLED)
        tk.Button(win, text="Закрыть", bg="#444", fg="white",
                  command=win.destroy, width=20).pack(pady=15)

    def _on_close(self):
        self._debug("Пользователь закрыл окно (×)", "ACTION", "EXIT")
        try:
            self._stop_all()
            time.sleep(0.15)
        except Exception:
            pass
        try:
            self.terminal_config.set_window_geometry(self.winfo_x(), self.winfo_y(),
                                                     self.winfo_width(), self.winfo_height())
            self.terminal_config.set_last_cnc_model(self.cnc_model_var.get())
        except Exception:
            pass
        if self.rs232.is_connected:
            self.rs232.disconnect()
        if self.current_profile:
            try:
                data = ProfileManager.load_profile(self.current_profile)
                if data:
                    port_text = self.port_combo.get()
                    data['CNC.model'] = self.cnc_model_var.get()
                    data['Connection.port'] = port_text.split(" - ")[0] if port_text else 'COM1'
                    data['Connection.baudrate'] = self.baud_combo.get()
                    data['Connection.bytesize'] = self.bits_combo.get()
                    data['Connection.stopbits'] = self.stop_combo.get()
                    data['Connection.parity'] = self.parity_combo.get()
                    data['Connection.handshake'] = self.handshake_combo.get()
                    data['Mode.mode'] = self.current_mode.get()
                    proto = self._get_protocol_from_ui()
                    data['Protocol.start_symbol'] = proto['start_symbol']
                    data['Protocol.end_symbol'] = proto['end_symbol']
                    data['Protocol.add_start_symbol'] = '1' if proto['add_start_symbol'] else '0'
                    data['Protocol.add_end_symbol'] = '1' if proto['add_end_symbol'] else '0'
                    data['Protocol.transmission_mode'] = proto['transmission_mode']
                    data['Protocol.char_delay_ms'] = str(proto['char_delay_ms'])
                    data['Protocol.line_delay_ms'] = str(proto['line_delay_ms'])
                    data['Protocol.file_encoding'] = proto['file_encoding']
                    data['Files.last_send_file'] = self.selected_send_file.get()
                    data['Files.last_receive_file'] = self.selected_recv_file.get()
                    data['Profile.modified'] = _now()
                    ProfileManager.save_profile(self.current_profile, data)
            except Exception:
                pass
        self._debug("Приложение завершено", "INFO", "EXIT")
        debug_logger.info("=" * 70)
        debug_logger.info("DEBUG-СЕСИЯ ЗАВЕРШЕНА")
        debug_logger.info("=" * 70)
        self.destroy()

    def _exit_app(self):
        if self.rs232.is_connected or self._any_busy():
            if not messagebox.askyesno("Выход", "Есть активное подключение/операция.\nВы действительно хотите выйти?"):
                return
        self._on_close()

# ======================================================================
# 13. ТОЧКА ВХОДА
# ======================================================================
def handle_exception(exc_type, exc_value, exc_traceback):
    if issubclass(exc_type, KeyboardInterrupt):
        sys.excepthook(exc_type, exc_value, exc_traceback)
        return
    error_msg = "".join(traceback.format_exception(exc_type, exc_value, exc_traceback))
    logger.critical(f"КРИТИЧЕСКАЯ ОШИБКА:\n{error_msg}")
    debug_logger.critical(f"КРИТИЧЕСКАЯ ОШИБКА:\n{error_msg}")
    try:
        messagebox.showerror("Критическая ошибка",
                             f"Произошла непредвиденная ошибка:\n\n{exc_type.__name__}: {exc_value}\n\n"
                             f"Подробности в файле:\n{LOG_FILE}")
    except Exception:
        pass
    sys.exit(1)

def _thread_exception_hook(args):
    msg = ''.join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback))
    logger.critical(f"ОШИБКА В ПОТОКЕ {args.thread}:\n{msg}")
    debug_logger.critical(f"ОШИБКА В ПОТОКЕ {args.thread}:\n{msg}")

if __name__ == "__main__":
    sys.excepthook = handle_exception
    try:
        threading.excepthook = _thread_exception_hook
    except AttributeError:
        pass
    try:
        logger.info("Запуск приложения...")
        debug_logger.info("Запуск приложения...")
        app = TerminalApp()
        app.mainloop()
        logger.info("Приложение завершено нормально")
        debug_logger.info("Приложение завершено нормально")
    except SystemExit:
        raise
    except Exception as e:
        handle_exception(type(e), e, e.__traceback__)
