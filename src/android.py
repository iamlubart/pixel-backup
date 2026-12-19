"""Автоматичний бекап з іншого Android-телефона (не того Pixel, через який іде вивантаження).

Кожні 30 хв (або одразу після «Перевірити зараз») програма через adb знаходить телефон — кабелем або по Wi‑Fi —
читає список фото й відео в DCIM, Pictures і Movies і копіює нові на Mac у вибрану папку.
Скопійовані файли стають у чергу на Google Фото з ключами ./@android/… На телефоні нічого не змінюється і не видаляється.
"""
import json
import os
import re
import shlex
import subprocess
import threading
import time

import plat

EXT = {".jpg", ".jpeg", ".png", ".heic", ".heif", ".webp", ".gif", ".dng",
       ".mp4", ".mov", ".3gp", ".mkv", ".webm", ".m4v"}
ROOTS = ("/sdcard/DCIM", "/sdcard/Pictures", "/sdcard/Movies")
EVERY = 30 * 60
RETRY = 120
ST = {"busy": False, "msg": "", "at": None, "device": None, "serial": None, "counts": None,
      "files": 0, "total_bytes": 0, "copied": None, "bytes": None, "progress_at": None, "failed": False}
_wake = threading.Event()
_abort = threading.Event()


def _adb():
    for p in (os.path.expanduser("~/platform-tools/adb"), "/opt/homebrew/bin/adb", "/usr/local/bin/adb"):
        if os.path.exists(p):
            return p
    try:
        return plat.adb_path()
    except Exception:
        return "adb"


def _run(args, serial=None, timeout=60):
    env = dict(os.environ)
    env.pop("ANDROID_SERIAL", None)
    cmd = [_adb()] + (["-s", serial] if serial else []) + list(args)
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env).stdout
    except Exception:
        return ""


def _backup_phone(state):
    """Pixel, через який іде вивантаження: його серійний номер і Wi‑Fi-адреса — їх не чіпаємо."""
    try:
        d = json.load(open(os.path.join(state, "wifi_adb.json"), encoding="utf-8"))
    except Exception:
        d = {}
    return d.get("serial"), d.get("ip")


def phones(state):
    """Підключені Android-телефони, крім Pixel для бекапу: [(serial, модель)]."""
    px, ip = _backup_phone(state)
    out = []
    for l in _run(["devices", "-l"], timeout=15).splitlines()[1:]:
        p = l.split()
        if len(p) < 2 or p[1] != "device":
            continue
        s = p[0]
        if s == px or (ip and s.split(":")[0] == ip):
            continue
        m = re.search(r"model:(\S+)", l)
        out.append((s, (m.group(1) if m else s).replace("_", " ")))
    return out


def _safe(name):
    return re.sub(r'[\\/:*?"<>|]+', "_", name).strip() or "Android"


def _list(serial):
    """[(шлях на телефоні, розмір, mtime)] усіх фото й відео в ROOTS, без прихованих і кошика."""
    roots = " ".join(shlex.quote(r) for r in ROOTS)
    cmd = (f"for r in {roots}; do [ -d \"$r\" ] && find \"$r\" -type f "
           "! -path '*/.*' -exec stat -c '%s|%Y|%n' {} + 2>/dev/null; done")
    out = []
    for l in _run(["shell", cmd], serial, timeout=600).splitlines():
        p = l.split("|", 2)
        if len(p) == 3 and p[0].isdigit() and os.path.splitext(p[2])[1].lower() in EXT:
            out.append((p[2], int(p[0]), int(p[1] or 0)))
    return out


def _backup_index(state, dest):
    have = set()
    for n in ("work.tsv", "extra.tsv", "takeout.tsv"):
        try:
            with open(os.path.join(state, n), encoding="utf-8") as f:
                for l in f:
                    r = l.rstrip("\n").split("\t")
                    if len(r) >= 3 and r[2].isdigit() and not r[0].startswith("./@android/") and not r[1].startswith(dest + "/"):
                        have.add((os.path.basename(r[1]).lower(), int(r[2])))
        except OSError:
            pass
    return have


def _db_path(state):
    return os.path.join(state, "android_copied.json")


def load_db(state):
    try:
        return json.load(open(_db_path(state), encoding="utf-8"))
    except Exception:
        return {}


def _save_db(state, db):
    p = _db_path(state)
    json.dump(db, open(p + ".tmp", "w", encoding="utf-8"), ensure_ascii=False)
    os.replace(p + ".tmp", p)


def _sync(state, cfg, log, on_rows):
    dest = cfg["dest"]
    ph = phones(state)
    if not ph:
        ST.update(device=None, serial=None, failed=True,
                  msg="Android-телефон не знайдено. Підключіть його кабелем з увімкненим «Налагодженням USB» і дозвольте цьому Mac.")
        return 0
    serial, model = ph[0]
    ST.update(device=model, serial=serial, msg=f"Читаю список файлів на {model}…", progress_at=time.time())
    files = _list(serial)
    if not files:
        ST.update(msg="На телефоні не видно фото. Розблокуйте його і перевірте, що дозволено доступ до файлів.", failed=True)
        return 0
    db = load_db(state)
    have = _backup_index(state, dest) if cfg.get("skip_dups", True) else set()
    sub = _safe(model)
    counts = {"new": 0, "copied": 0, "dup": 0, "live": 0}
    todo = []
    stems = {os.path.splitext(f[0])[0].lower() for f in files if os.path.splitext(f[0])[1].lower() in (".jpg", ".jpeg", ".heic")}
    for path, size, mt in files:
        if cfg.get("skip_live", True) and os.path.splitext(path)[1].lower() in (".mov", ".mp4") and os.path.splitext(path)[0].lower() in stems:
            counts["live"] += 1
            continue
        key = f"{serial}:{path}"
        if db.get(key, {}).get("size") == size:
            counts["copied"] += 1
        elif (os.path.basename(path).lower(), size) in have:
            counts["dup"] += 1
        else:
            counts["new"] += 1
            todo.append((key, path, size, mt))
    ST.update(counts=counts, files=len(files), total_bytes=sum(f[1] for f in files))
    total = sum(t[2] for t in todo)
    done_b, new, rows = 0, 0, []
    ST.update(copied=0, bytes=total)
    for key, path, size, mt in todo:
        if _abort.is_set():
            break
        rel = os.path.relpath(path, "/sdcard")
        local = os.path.join(dest, sub, rel)
        os.makedirs(os.path.dirname(local), exist_ok=True)
        tmp = local + ".part"
        ST.update(msg=f"Копіюю з {model}: {new + 1} з {len(todo)} ·", progress_at=time.time())
        _run(["pull", "-a", path, tmp], serial, timeout=max(120, size // 2_000_000))
        if not os.path.exists(tmp) or os.path.getsize(tmp) != size:
            try:
                os.remove(tmp)   # недокачаний тимчасовий файл програми, не файл користувача
            except OSError:
                pass
            if not phones(state):
                ST.update(msg="Телефон відключився — продовжу, коли з'явиться.", failed=True)
                break
            continue
        os.replace(tmp, local)
        if mt:
            os.utime(local, (mt, mt))
        db[key] = {"size": size, "path": local}
        new += 1; done_b += size
        ST.update(copied=done_b)
        rows.append((f"./@android/{sub}/{rel}", local, size))
        if len(rows) >= 50:
            _save_db(state, db); on_rows(rows); rows = []
    _save_db(state, db)
    if rows:
        on_rows(rows)
    counts["copied"] += new; counts["new"] -= new
    ST.update(counts=counts)
    if new:
        log(f"Android ({model}): скопійовано {new} нових файлів.")
    if not ST.get("failed"):
        ST["msg"] = f"Скопійовано нових: {new}." if new else "Нових файлів немає."
    return new


def run_once(state, cfg, log, on_rows):
    if ST["busy"]:
        return 0
    ST.update(busy=True, failed=False, msg="Шукаю Android-телефон…", progress_at=time.time())
    _abort.clear()
    try:
        new = _sync(state, cfg, log, on_rows)
    except Exception as e:
        new = 0
        ST.update(msg=f"Помилка Android: {e}", failed=True)
    ST.update(busy=False, at=time.time(), new=new)
    return new


def rows_for_queue(state):
    """Усе скопійоване раніше, що ще лежить на диску — щоб після перезапуску черга знала про ці файли."""
    out = []
    for key, r in load_db(state).items():
        p = r.get("path")
        if p and os.path.exists(p):
            parts = p.split(os.sep)
            out.append((p, r["size"]))
    return out


def sync_now():
    _wake.set()


def restart():
    if ST["busy"]:
        _abort.set()
    _wake.set()


def start_loop(get_cfg, state, log, on_new):
    def loop():
        time.sleep(30)
        while True:
            cf = get_cfg()
            c = dict(cf.get("android") or {}, skip_live=(cf.get("iphone") or {}).get("skip_live", True))
            if cf.get("phone_kind") == "iphone":
                c["on"] = False
            if c.get("on") and c.get("dest"):
                run_once(state, c, log, on_new)
            _wake.wait(RETRY if ST.get("failed") else EVERY)
            _wake.clear()
    threading.Thread(target=loop, daemon=True).start()
