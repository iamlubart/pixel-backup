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
from iphone import fit, KEEP_FREE

EXT = {".jpg", ".jpeg", ".png", ".heic", ".heif", ".webp", ".gif", ".dng",
       ".mp4", ".mov", ".3gp", ".mkv", ".webm", ".m4v"}
ROOTS = ("/sdcard/DCIM", "/sdcard/Pictures", "/sdcard/Movies")
EVERY = 30 * 60
RETRY = 120
ST = {"busy": False, "msg": "", "at": None, "device": None, "serial": None, "counts": None,
      "files": 0, "total_bytes": 0, "copied": None, "bytes": None, "progress_at": None, "failed": False}
PH = {}      # стан кожного вибраного телефона
NEWS = []
_wake = threading.Event()
_abort = threading.Event()


def _adb():
    try:                               # той самий ADB, що й у решти програми (зокрема встановлений нею)
        import control
        p = control.find_adb()
        if p:
            return p
    except Exception:
        pass
    for p in (os.path.expanduser("~/platform-tools/adb"), "/opt/homebrew/bin/adb", "/usr/local/bin/adb"):
        if os.path.exists(p):
            return p
    return "adb"


def _run(args, serial=None, timeout=60):
    env = dict(os.environ)
    env.pop("ANDROID_SERIAL", None)
    cmd = [_adb()] + (["-s", serial] if serial else []) + list(args)
    try:
        return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, env=env).stdout
    except Exception:
        return ""


def _backup_phone(state):
    """Pixel, через який іде вивантаження: його серійний номер і Wi‑Fi-адреса — їх не чіпаємо."""
    try:
        d = json.load(open(os.path.join(state, "wifi_adb.json"), encoding="utf-8"))
    except Exception:
        d = {}
    return d.get("serial"), d.get("ip")


PIXEL1 = ("sailfish", "marlin")     # Pixel і Pixel XL 2016 — телефон для вивантаження, а не джерело фото
_SID = {}


def _raw(state):
    """Рядки adb devices без Pixel для бекапу: [(адреса adb, стан, модель)]."""
    px, ip = _backup_phone(state)
    out = []
    for l in _run(["devices", "-l"], timeout=15).splitlines()[1:]:
        p = l.split()
        if len(p) < 2:
            continue
        s = p[0]
        if s == px or (ip and s.split(":")[0] == ip):
            continue
        prod = re.search(r"product:(\S+)", l)
        if not px and prod and prod.group(1) in PIXEL1:
            continue
        m = re.search(r"model:(\S+)", l)
        out.append((s, p[1], (m.group(1) if m else "Android").replace("_", " ")))
    return out


def _stable(s):
    """Серійний номер телефона: однаковий по кабелю і по Wi‑Fi."""
    if ":" not in s and "._adb" not in s:
        return s
    if s not in _SID:
        v = _run(["shell", "getprop ro.serialno"], s, timeout=15).strip()
        if not v:
            return s
        _SID[s] = v
    return _SID[s]


def phones(state):
    """Підключені Android-телефони, крім Pixel для бекапу: [(адреса adb, модель, серійний номер)]."""
    return [(s, m, _stable(s)) for s, st, m in _raw(state) if st == "device"]


def _known(state):
    try:
        return json.load(open(os.path.join(state, "android_known.json"), encoding="utf-8"))
    except Exception:
        return {}


def _folder(state, sid, model, serial=None):
    """Папка і позначка телефона в ключах. Два телефони однієї моделі отримують різні."""
    k = _known(state)
    if sid not in k:
        sub = _safe(model)
        if any(v.get("sub") == sub for v in k.values()):
            sub += "-" + re.sub(r"\W", "", sid)[-4:]
        name = _run(["shell", "settings get global device_name"], serial or sid, timeout=15).strip()   # як телефон названо в його налаштуваннях
        k[sid] = {"name": name if 0 < len(name) < 60 and name != "null" and "\n" not in name else model, "sub": sub}
        p = os.path.join(state, "android_known.json")
        json.dump(k, open(p + ".tmp", "w", encoding="utf-8"), ensure_ascii=False)
        os.replace(p + ".tmp", p)
    return k[sid]["sub"]


def devices(state):
    """Які Android видно зараз: {серійний номер: {name, model, link, trusted}}."""
    out = {}
    for s, st, m in _raw(state):
        if st in ("device", "unauthorized"):
            sid = _stable(s) if st == "device" else s
            if st == "device":
                _folder(state, sid, m, s)
            out[sid] = {"name": (_known(state).get(sid) or {}).get("name") or m, "model": "", "link": "wifi" if ":" in s or "._adb" in s else "usb", "trusted": st == "device"}
    return out


def targets(state, cf):
    """Які Android бекапити зараз. [None] — увімкнено в старій версії без вибору: перший підключений."""
    c = cf.get("android") or {}
    if cf.get("phones_off") or not c.get("on") or not c.get("dest"):
        return []
    return list(c["serials"]) if "serials" in c else [next(iter(_known(state)), None)]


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


def _backup_index(state, dest, sub):
    have = set()
    for n in ("work.tsv", "extra.tsv", "takeout.tsv"):
        try:
            with open(os.path.join(state, n), encoding="utf-8") as f:
                for l in f:
                    r = l.rstrip("\n").split("\t")
                    if len(r) >= 3 and r[2].isdigit() and (
                            not r[0].startswith(f"./@android/{sub}/") if r[0].startswith("./@android/") else not r[1].startswith(os.path.join(dest, ""))):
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
    want = cfg.get("serial")
    ph = [x for x in phones(state) if want in (None, x[2])]
    if not ph:
        ST.update(device=None, serial=None, failed=True,
                  msg="Телефон не підключено. Під’єднайте його кабелем з увімкненим «Налагодженням USB» і дозвольте цьому Mac.")
        return 0
    serial, model, sid = ph[0]
    ST.update(device=model, serial=serial, msg=f"Читаю список файлів на {model}…", progress_at=time.time())
    files = _list(serial)
    if not files:
        ST.update(msg="На телефоні не видно фото. Розблокуйте його і перевірте, що дозволено доступ до файлів.", failed=True)
        return 0
    db = load_db(state)
    sub = _folder(state, sid, model, serial)
    have = _backup_index(state, dest, sub) if cfg.get("skip_dups", True) else set()
    counts = {"new": 0, "copied": 0, "dup": 0, "live": 0}
    todo = []
    stems = {os.path.splitext(f[0])[0].lower() for f in files if os.path.splitext(f[0])[1].lower() in (".jpg", ".jpeg", ".heic")}
    for path, size, mt in files:
        if cfg.get("skip_live", True) and os.path.splitext(path)[1].lower() in (".mov", ".mp4") and os.path.splitext(path)[0].lower() in stems and size <= 12 << 20:   # більше — окремий ролик, а не живе фото
            counts["live"] += 1
            continue
        key = f"{sid}:{path}"
        if db.get(key, {}).get("size") == size:
            counts["copied"] += 1
        elif (os.path.basename(path).lower(), size) in have:
            counts["dup"] += 1
        else:
            counts["new"] += 1
            todo.append((key, path, size, mt))
    ST.update(counts=counts, files=len(files), total_bytes=sum(f[1] for f in files))
    part = fit(todo, lambda t: t[2], dest if os.path.isdir(dest) else os.path.expanduser("~"))
    if len(part) < len(todo):
        ST["warn"] = "На Mac мало місця — копіюю частинами." if part else f"На Mac замало місця: звільніть хоча б {(KEEP_FREE + min(t[2] for t in todo)) / 1e9:.0f} ГБ."
        if not part:
            ST["msg"] = ST["warn"]; log("Android: " + ST["msg"])
            return 0
        todo = part
    taken = {}                       # куди вже скопійовано: на комп'ютері A.JPG і a.jpg — той самий файл, на телефоні — різні
    for k_, r_ in db.items():
        if isinstance(r_, dict) and r_.get("path"):
            taken[r_["path"].lower()] = k_
    total = sum(t[2] for t in todo)
    done_b, new, rows = 0, 0, []
    ST.update(copied=0, bytes=total, done_b=0, need_b=total)
    for key, path, size, mt in todo:
        if _abort.is_set():
            break
        rel = "/".join(plat.safe_name(x) for x in re.sub(r"^/sdcard/", "", path).split("/"))
        base, ext = os.path.splitext(rel); n = 1
        while taken.get(plat.lp(os.path.join(dest, sub, *rel.split("/"))).lower(), key) != key:
            n += 1; rel = f"{base}_{n}{ext}"
        local = plat.lp(os.path.join(dest, sub, *rel.split("/")))
        taken[local.lower()] = key
        os.makedirs(os.path.dirname(local), exist_ok=True)
        tmp = local + ".part"
        ST.update(msg=f"Копіюю з {model}: {new + 1} з {len(todo)} ·", progress_at=time.time())
        _run(["pull", "-a", path, tmp], serial, timeout=max(120, size // 2_000_000))
        if not os.path.exists(tmp) or os.path.getsize(tmp) != size:
            try:
                os.remove(tmp)   # недокачаний тимчасовий файл програми, не файл користувача
            except OSError:
                pass
            if sid not in {x[2] for x in phones(state)}:
                ST.update(msg="Телефон відключився — продовжу, коли з'явиться.", failed=True)
                break
            continue
        os.replace(tmp, local)
        if mt:
            os.utime(local, (mt, mt))
        db[key] = {"size": size, "path": local}
        new += 1; done_b += size
        ST.update(copied=done_b, done_b=done_b)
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
    ST.update(busy=True, failed=False, msg="Шукаю Android-телефон…", warn=None, cur=cfg.get("serial"), done_b=0, need_b=0, progress_at=time.time())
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
    """Фоновий цикл: вибрані телефони по черзі, кожен раз на 30 хв (або одразу після «Перевірити зараз»).
    Телефон без зв'язку пробуємо частіше, решти це не затримує."""
    def loop():
        time.sleep(30)
        force = True
        while True:
            ids = targets(state, get_cfg())
            for u in ids:
                if u not in targets(state, get_cfg()):   # щойно зняли галочку
                    continue
                p = PH.setdefault(u, {})
                if not force and time.time() < p.get("next", 0):
                    continue
                new = run_once(state, dict(get_cfg().get("android") or {}, serial=u, skip_live=(get_cfg().get("iphone") or {}).get("skip_live", True)), log, on_new)
                now = time.time()
                p.update(failed=bool(ST.get("failed")), msg=ST.get("msg"), warn=ST.get("warn"), at=now,
                         next=now + (RETRY if ST.get("failed") else 600 if ST.get("warn") else EVERY))
                if not ST.get("failed"):
                    p["ok_at"] = now
                if new:
                    NEWS.append((ST.get("device") or "Android", new))
                if _wake.is_set():
                    break
            wait = min([PH[u].get("next", 0) - time.time() for u in ids if u in PH] or [EVERY])
            force = _wake.wait(max(5, min(EVERY, wait)))
            _wake.clear()
    threading.Thread(target=loop, daemon=True).start()
