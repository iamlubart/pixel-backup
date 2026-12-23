"""Усе, що залежить від операційної системи, — тут. Решта програми однакова для macOS і Windows."""
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import time

IS_WIN = sys.platform.startswith("win")
IS_MAC = sys.platform == "darwin"

# вікна консолі на Windows не показувати
NO_WINDOW = 0x08000000 if IS_WIN else 0
NEW_GROUP = 0x00000200 if IS_WIN else 0


if IS_WIN:
    # програма запускається без консолі (pythonw): дочірні adb.exe/powershell теж не повинні блимати вікнами
    _popen_init = subprocess.Popen.__init__

    def _quiet_init(self, *a, **kw):
        kw["creationflags"] = kw.get("creationflags", 0) | NO_WINDOW
        _popen_init(self, *a, **kw)
    subprocess.Popen.__init__ = _quiet_init

    # Windows не дає замінити чи видалити файл, поки його хтось читає (сторінка — список, рушій — налаштування,
    # антивірус — щойно записане). Це мить, тож пробуємо ще до 5 с, а не падаємо.
    def _patient(fn):
        def w(*a, **kw):
            for i in range(200):
                try:
                    return fn(*a, **kw)
                except PermissionError:
                    if i == 199 or not os.path.exists(a[0]) or os.path.isdir(a[0]):
                        raise
                    time.sleep(0.025)
        return w
    os.replace = _patient(os.replace)
    os.remove = _patient(os.remove)


def run(cmd, **kw):
    if IS_WIN:
        kw.setdefault("creationflags", NO_WINDOW)
    return subprocess.run(cmd, **kw)


def popen(cmd, **kw):
    if IS_WIN:
        kw["creationflags"] = kw.get("creationflags", 0) | NO_WINDOW
    return subprocess.Popen(cmd, **kw)


def local_name():
    """Назва цього комп'ютера в домашній мережі («Imac-Olena.local») або None. На відміну від IP, вона не змінюється."""
    try:
        n = (run(["scutil", "--get", "LocalHostName"], capture_output=True, text=True, timeout=5).stdout if IS_MAC else socket.gethostname()).strip()
    except Exception:
        return None
    n = re.sub(r"\.local$", "", n, flags=re.I)
    if not re.fullmatch(r"[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?", n):      # кирилиця, пробіли — в адресу не годиться
        return None
    n += ".local"
    try:
        socket.getaddrinfo(n, None)
    except (OSError, UnicodeError):
        return None
    return n


# ---------- Android platform-tools ----------
ADB_NAME = "adb.exe" if IS_WIN else "adb"
PT_URL = ("https://dl.google.com/android/repository/platform-tools-latest-windows.zip" if IS_WIN else
          "https://dl.google.com/android/repository/platform-tools-latest-darwin.zip")


def adb_candidates():
    if IS_WIN:
        return [os.path.expanduser(r"~\platform-tools\adb.exe"),
                os.path.join(os.environ.get("LOCALAPPDATA", ""), "Android", "Sdk", "platform-tools", "adb.exe"),
                shutil.which("adb")]
    return [os.path.expanduser("~/platform-tools/adb"), "/opt/homebrew/bin/adb", "/usr/local/bin/adb",
            shutil.which("adb")]


# ---------- вікна вибору / показу ----------
def pick_folder(prompt):
    """Системне вікно вибору папки. Повертає шлях або None."""
    if IS_WIN:
        ps = ("Add-Type -AssemblyName System.Windows.Forms;"
              "$d=New-Object System.Windows.Forms.FolderBrowserDialog;"
              f"$d.Description='{prompt.replace(chr(39), '')}';$d.ShowNewFolderButton=$false;"
              "$f=New-Object System.Windows.Forms.Form;$f.TopMost=$true;"
              "if($d.ShowDialog($f) -eq 'OK'){[Console]::OutputEncoding=[Text.Encoding]::UTF8;$d.SelectedPath}")
        r = run(["powershell", "-NoProfile", "-STA", "-Command", ps], capture_output=True, text=True,
                encoding="utf-8", timeout=600)
    else:
        r = run(["osascript", "-e", f'POSIX path of (choose folder with prompt "{prompt}")'],
                capture_output=True, text=True, timeout=600)
    p = (r.stdout or "").strip()
    if r.returncode != 0 or not p:
        return None
    return p.rstrip("/\\") or p


def reveal(path):
    """Показати файл у Finder / Провіднику."""
    if IS_WIN:
        popen(["explorer", "/select,", os.path.normpath(path)])
    else:
        popen(["open", "-R", path])


def https_context():
    """Перевірка сертифікатів для завантажень. Свіжа Windows підвантажує кореневі сертифікати лише за потреби, і Python
    їх ще не бачить — тому додаємо набір, що йде разом із Python (pip). Сама перевірка лишається повною."""
    import ssl
    c = ssl.create_default_context()
    if IS_WIN:
        try:
            from pip._vendor import certifi
            c.load_verify_locations(certifi.where())
        except Exception:   # noqa: BLE001 — лишаються сертифікати системи
            pass
    return c


# ---------- процеси ----------
def _win_cmdlines():
    """[(pid, командний рядок)] процесів цього користувача — напряму від системи: сторінка питає це щодві секунди,
    а запуск PowerShell коштує пів секунди процесора і псує кирилицю в шляхах."""
    import ctypes
    from ctypes import wintypes as W
    k = ctypes.WinDLL("kernel32"); nt = ctypes.WinDLL("ntdll"); ps = ctypes.WinDLL("psapi")
    k.OpenProcess.restype = W.HANDLE
    k.OpenProcess.argtypes = [W.DWORD, W.BOOL, W.DWORD]
    k.CloseHandle.argtypes = [W.HANDLE]
    nt.NtQueryInformationProcess.argtypes = [W.HANDLE, ctypes.c_int, ctypes.c_void_p, W.ULONG, ctypes.POINTER(W.ULONG)]

    class US(ctypes.Structure):
        _fields_ = [("Length", W.USHORT), ("Max", W.USHORT), ("Buffer", ctypes.c_void_p)]
    n = 4096
    while True:
        arr = (W.DWORD * n)(); got = W.DWORD()
        if not ps.EnumProcesses(arr, ctypes.sizeof(arr), ctypes.byref(got)):
            raise OSError("EnumProcesses")
        if got.value < ctypes.sizeof(arr):
            break
        n *= 2
    out = []
    for pid in arr[:got.value // 4]:
        h = k.OpenProcess(0x1000, False, pid) if pid else None      # лише читання відомостей
        if not h:
            continue
        try:
            size = 4096
            for _ in range(3):
                buf = ctypes.create_string_buffer(size); need = W.ULONG()
                st = nt.NtQueryInformationProcess(h, 60, buf, size, ctypes.byref(need))
                if st == 0:
                    u = US.from_buffer(buf)
                    if u.Buffer and u.Length:
                        out.append((pid, ctypes.wstring_at(u.Buffer, u.Length // 2)))
                    break
                size = max(need.value, size * 4)
        finally:
            k.CloseHandle(h)
    return out


def find_procs(pattern, literal=False):
    """PID процесів, у командному рядку яких є pattern (регулярний вираз; literal — звичайний текст)."""
    me = os.getpid()
    if IS_WIN:
        rx = re.compile(re.escape(pattern) if literal else pattern, re.I)
        return [pid for pid, cmd in _win_cmdlines() if pid != me and rx.search(cmd)]
    r = run(["pgrep", "-f", pattern], capture_output=True, text=True)
    return [int(x) for x in r.stdout.split() if x.isdigit() and int(x) != me]


def kill_procs(pattern, literal=False, tree=True):
    for pid in find_procs(pattern, literal):
        terminate(pid, tree)


def interrupt(pid):
    """Акуратна зупинка (як Ctrl‑C): рушій допише стан і вийде."""
    if IS_WIN:             # у програми немає консолі, Ctrl-Break до рушія не доходить — просимо через іменовану подію
        import ctypes
        k = ctypes.WinDLL("kernel32")
        k.OpenEventW.restype = ctypes.c_void_p
        h = k.OpenEventW(0x0002, False, f"Local\\PixelBackup-stop-{pid}")
        if h:
            k.SetEvent(ctypes.c_void_p(h)); k.CloseHandle(ctypes.c_void_p(h))
        return
    try:
        os.kill(pid, signal.SIGINT)
    except (OSError, ValueError):
        pass


def terminate(pid, tree=True):
    """tree — разом із дочірніми процесами (Windows)."""
    try:
        if IS_WIN:
            run(["taskkill", "/PID", str(pid), "/F"] + (["/T"] if tree else []), capture_output=True)
        else:
            os.kill(pid, signal.SIGTERM)
    except OSError:
        pass


def engine_cmd(python, script):
    """Команда запуску рушія. На Mac — під caffeinate (Mac не засинає); на Windows це робить сам рушій."""
    return [python, script] if IS_WIN else ["caffeinate", "-dimsu", python, script]


def engine_popen_kw():
    return {"creationflags": NEW_GROUP | NO_WINDOW} if IS_WIN else {}


def on_interrupt(finish):
    """Рушій на Windows: чекає прохання зупинитися (interrupt). Спершу — як Ctrl‑C у головному потоці; якщо той
    стоїть в очікуванні, яке Windows не перериває, — finish() тут і вихід."""
    if not IS_WIN:
        return
    import ctypes
    import threading
    k = ctypes.WinDLL("kernel32")
    k.CreateEventW.restype = ctypes.c_void_p
    h = k.CreateEventW(None, True, False, f"Local\\PixelBackup-stop-{os.getpid()}")
    if not h:
        return

    def wait():
        k.WaitForSingleObject(ctypes.c_void_p(h), 0xFFFFFFFF)
        signal.raise_signal(signal.SIGINT)
        threading.main_thread().join(3)
        finish()
        os._exit(0)
    threading.Thread(target=wait, daemon=True).start()


def keep_awake(on=True):
    """Windows: не засинати, поки працює рушій (на Mac це робить caffeinate)."""
    if IS_WIN:
        import ctypes
        ES_CONTINUOUS, ES_SYSTEM_REQUIRED, ES_DISPLAY_REQUIRED = 0x80000000, 0x00000001, 0x00000002
        ctypes.windll.kernel32.SetThreadExecutionState(
            ES_CONTINUOUS | (ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED if on else 0))


def low_priority():
    """Префікс для фонових важких команд."""
    return [] if IS_WIN else ["nice", "-n", "15"]


# ---------- шляхи ----------
def fold(p):
    """Для порівняння шляхів: на Windows C:\\Foto і c:\\foto — та сама папка."""
    return p.lower() if IS_WIN else p


LONG = 240        # Windows без особливого запису не відкриває шляхи, довші за 260 знаків


def plain(p):
    """Без службового початку \\\\?\\, яким Windows позначає довгі шляхи."""
    if not IS_WIN or not p.startswith("\\\\?\\"):
        return p
    return "\\\\" + p[8:] if p[4:8].upper() == "UNC\\" else p[4:]


def lp(p, always=False):
    """Довгий шлях — у записі, який Windows відкриє. Короткі й шляхи Mac — без змін."""
    if not IS_WIN or p.startswith("\\\\?\\") or not always and len(p) < LONG:
        return p
    p = os.path.abspath(p) if len(p) < LONG else p.replace("/", "\\")
    return "\\\\?\\UNC\\" + p[2:] if p.startswith("\\\\") else "\\\\?\\" + p


def adb_source(src, tmpdir):
    """(шлях для adb push, тимчасова копія або None). ADB не читає довгих шляхів: беремо коротку назву Windows або копію."""
    if not IS_WIN or len(plain(src)) < LONG:
        return src, None
    import ctypes
    b = ctypes.create_unicode_buffer(1024)
    n = ctypes.windll.kernel32.GetShortPathNameW(lp(src), b, 1024)
    s = plain(b.value) if 0 < n < 1024 else ""
    if s and len(s) < LONG and os.path.exists(s):
        return s, None
    d = os.path.join(tmpdir, "tmp"); os.makedirs(d, exist_ok=True)
    out = os.path.join(d, "push" + os.path.splitext(src)[1])
    shutil.copy2(lp(src), out)
    return out, out


def vpath(p):
    """Шлях для сторінки «Файли»: завжди від «/» і через «/». Windows: C:\\Фото → /C:/Фото, \\\\nas\\фото → /\\\\nas/фото."""
    if not IS_WIN:
        return p
    p = plain(p).replace("/", "\\")
    head = "\\\\" if p.startswith("\\\\") else ""
    return "/" + head + p[len(head):].strip("\\").replace("\\", "/")


def rpath(p):
    """Зворотно: зі шляху сторінки — справжній шлях."""
    if not IS_WIN or not p.startswith("/"):
        return p
    p = p[1:].replace("/", "\\")
    return p + "\\" if re.fullmatch(r"[A-Za-z]:", p) else lp(p)


def vol_name(vol):
    """Назва диска для повідомлень: «Extreme SSD», «E:», «\\\\nas\\photo»."""
    return vol.rstrip("\\") if IS_WIN else os.path.basename(vol)


def safe_name(name):
    """Назва файлу з телефона, яку прийме ця система (Windows не дозволяє : ? * та інше)."""
    if not IS_WIN:
        return name
    n = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).rstrip(". ") or "_"
    return "_" + n if re.fullmatch(r"(con|prn|aux|nul|com\d|lpt\d)(\..*)?", n, re.I) else n


# ---------- диски ----------
def volume_of(path):
    """Корінь знімного диска для шляху (None — системний диск)."""
    p = plain(path) if IS_WIN else os.path.abspath(path)
    if IS_WIN:
        drive = os.path.splitdrive(p)[0]
        if not drive:
            return None
        root = drive + "\\"
        sysdrive = os.environ.get("SystemDrive", "C:") + "\\"
        return None if root.lower() == sysdrive.lower() else root
    parts = p.split(os.sep)
    return os.sep.join(parts[:3]) if len(parts) > 2 and parts[1] == "Volumes" else None


def is_mounted(vol):
    return os.path.exists(vol) if IS_WIN else os.path.ismount(vol)


def free_bytes(path):
    try:
        return shutil.disk_usage(path).free
    except OSError:
        return 0


# ---------- USB ----------
USB_SPEEDS = {0: ("USB 1.0", 1.5), 1: ("USB 1.1", 12), 2: ("USB 2.0", 480), 3: ("USB 3", 5000),
              4: ("USB 3", 10000), 5: ("USB 3", 20000)}


def usb_link(serial):
    """Швидкість USB-з'єднання телефона: ("USB 2.0", 480) або None (невідомо)."""
    if not IS_MAC:
        return None
    try:
        out = run(["ioreg", "-p", "IOUSB", "-l", "-w0"], capture_output=True, text=True, timeout=10).stdout
    except Exception:
        return None
    for block in out.split("+-o ")[1:]:
        if f'"kUSBSerialNumberString" = "{serial}"' in block or f'"USB Serial Number" = "{serial}"' in block:
            m = re.search(r'"Device Speed" = (\d+)', block)
            if m:
                return USB_SPEEDS.get(int(m.group(1)))
    return None


# ---------- превʼю й метадані ----------
def image_jpeg(src, out, size=900):
    """Зменшена копія фото в JPEG. True — вдалося."""
    if IS_MAC:
        run(low_priority() + ["sips", "-s", "format", "jpeg", "-Z", str(size), src, "--out", out],
            capture_output=True, timeout=20)
        return os.path.exists(out)
    try:
        from PIL import Image, ImageOps
        try:
            import pillow_heif
            pillow_heif.register_heif_opener()
        except Exception:
            pass
        im = ImageOps.exif_transpose(Image.open(src))
        im.thumbnail((size, size))
        im.convert("RGB").save(out, "JPEG", quality=85)
        return True
    except Exception:
        return False


def video_frame(src, out, workdir, size=900):
    """Кадр з відео в JPEG. Mac — Quick Look; Windows — ffmpeg, якщо він є."""
    if IS_MAC:
        ext = os.path.splitext(src)[1]
        link = os.path.join(workdir, "v" + ext)
        tmp = link + ".new"
        if os.path.lexists(tmp):
            os.unlink(tmp)
        os.symlink(src, tmp)
        os.replace(tmp, link)
        png = link + ".png"
        if os.path.exists(png):
            os.remove(png)
        run(low_priority() + ["qlmanage", "-t", "-s", str(size), "-o", workdir, link], capture_output=True, timeout=25)
        if not os.path.exists(png):
            return False
        run(low_priority() + ["sips", "-s", "format", "jpeg", png, "--out", out], capture_output=True, timeout=20)
        return os.path.exists(out)
    ff = shutil.which("ffmpeg")
    if not ff:
        return False
    run([ff, "-y", "-loglevel", "error", "-ss", "1", "-i", src, "-frames:v", "1",
         "-vf", f"scale='min({size},iw)':-2", out], capture_output=True, timeout=30)
    return os.path.exists(out)


def media_meta(src):
    """Дата зйомки, камера, розмір кадру, тривалість — що вдасться дістати."""
    md = {}
    if IS_MAC:
        try:
            out = run(["mdls", "-name", "kMDItemContentCreationDate", "-name", "kMDItemAcquisitionMake",
                       "-name", "kMDItemAcquisitionModel", "-name", "kMDItemDurationSeconds",
                       "-name", "kMDItemPixelWidth", "-name", "kMDItemPixelHeight", src],
                      capture_output=True, text=True, timeout=5).stdout
            raw = {}
            for line in out.splitlines():
                k, _, v = line.partition("=")
                v = v.strip().strip('"')
                if v and v != "(null)":
                    raw[k.strip()] = v
            if raw.get("kMDItemPixelWidth") and raw.get("kMDItemPixelHeight"):
                md["w"], md["h"] = raw["kMDItemPixelWidth"], raw["kMDItemPixelHeight"]
            if raw.get("kMDItemDurationSeconds"):
                md["dur"] = float(raw["kMDItemDurationSeconds"])
            md["cam"] = " ".join(x for x in (raw.get("kMDItemAcquisitionMake"), raw.get("kMDItemAcquisitionModel")) if x)
            if raw.get("kMDItemContentCreationDate"):
                md["date"] = raw["kMDItemContentCreationDate"][:19]
        except Exception:
            pass
        return md
    try:
        from PIL import Image
        im = Image.open(src)
        md["w"], md["h"] = im.size
        ex = im.getexif()
        md["cam"] = " ".join(str(x).strip("\x00 ") for x in (ex.get(271), ex.get(272)) if x)
        dt = ex.get_ifd(0x8769).get(36867) or ex.get(306)
        if dt:
            md["date"] = str(dt).replace(":", "-", 2)[:19]
    except Exception:
        pass
    return md
