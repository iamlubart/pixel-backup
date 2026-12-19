"""Усе, що залежить від операційної системи, — тут. Решта програми однакова для macOS і Windows."""
import os
import re
import shutil
import signal
import subprocess
import sys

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


def run(cmd, **kw):
    if IS_WIN:
        kw.setdefault("creationflags", NO_WINDOW)
    return subprocess.run(cmd, **kw)


def popen(cmd, **kw):
    if IS_WIN:
        kw["creationflags"] = kw.get("creationflags", 0) | NO_WINDOW
    return subprocess.Popen(cmd, **kw)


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


# ---------- процеси ----------
def find_procs(pattern, literal=False):
    """PID процесів, у командному рядку яких є pattern (регулярний вираз; literal — звичайний текст)."""
    me = os.getpid()
    if IS_WIN:
        r = run(["powershell", "-NoProfile", "-Command",
                 "Get-CimInstance Win32_Process | ForEach-Object { \"$($_.ProcessId)`t$($_.CommandLine)\" }"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
        out = []
        rx = re.compile(re.escape(pattern) if literal else pattern, re.I)
        for l in (r.stdout or "").splitlines():
            pid, _, cmd = l.partition("\t")
            if pid.isdigit() and int(pid) != me and "Get-CimInstance" not in cmd and rx.search(cmd or ""):
                out.append(int(pid))
        return out
    r = run(["pgrep", "-f", pattern], capture_output=True, text=True)
    return [int(x) for x in r.stdout.split() if x.isdigit() and int(x) != me]


def kill_procs(pattern, literal=False):
    for pid in find_procs(pattern, literal):
        terminate(pid)


def interrupt(pid):
    """Акуратна зупинка (як Ctrl‑C): рушій допише стан і вийде."""
    try:
        os.kill(pid, signal.CTRL_BREAK_EVENT if IS_WIN else signal.SIGINT)
    except (OSError, ValueError):
        pass


def terminate(pid):
    try:
        if IS_WIN:
            run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
        else:
            os.kill(pid, signal.SIGTERM)
    except OSError:
        pass


def engine_cmd(python, script):
    """Команда запуску рушія. На Mac — під caffeinate (Mac не засинає); на Windows це робить сам рушій."""
    return [python, script] if IS_WIN else ["caffeinate", "-dimsu", python, script]


def engine_popen_kw():
    return {"creationflags": NEW_GROUP | NO_WINDOW} if IS_WIN else {}


def on_interrupt(handler):
    """Рушій: зупинка з програми (Ctrl‑Break на Windows) — як Ctrl‑C."""
    if IS_WIN:
        signal.signal(signal.SIGBREAK, handler)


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


# ---------- диски ----------
def volume_of(path):
    """Корінь знімного диска для шляху (None — системний диск)."""
    p = os.path.abspath(path)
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
