"""Фото й відео з iPhone: програма сама забирає нові файли з «Камери» iPhone (по Wi-Fi або кабелю)
у вибрану папку на диску, а звідти вони стають у чергу на Google Фото.

- Читає тільки /DCIM iPhone (оригінали, що лежать на телефоні). На iPhone нічого не змінює і не видаляє.
- Що вже скопійовано, пам'ятає в iphone_db.json (ключ — ідентифікатор iPhone/папка/назва, значення — розмір).
- Файл пишеться під тимчасовою назвою і перейменовується лише після повного копіювання.
- Потрібна бібліотека pymobiledevice3 (pip3 install --user pymobiledevice3) і один раз «Довіряти» на iPhone.
"""
import asyncio
import inspect
import json
import os
import subprocess
import sys
import threading
import time
import warnings

import plat

warnings.filterwarnings("ignore")

SKIP_EXT = {".aae"}            # файли правок iPhone — Google Фото їх не показує
CHUNK = 4 * 1024 * 1024
EVERY = 30 * 60                # як часто перевіряти iPhone

ST = {"progress_at": None, "busy": False, "msg": "", "at": None, "new": 0, "device": None, "files": 0, "copied": 0,
      "bytes": 0, "total_bytes": 0, "lib": None, "installing": False}
_wake = threading.Event()
_abort = threading.Event()
RETRY = 120                    # після обриву — нова спроба за 2 хв
STALL = 120                    # жодного байта 2 хв — вважаємо, що зависло


def available():
    try:
        import pymobiledevice3  # noqa: F401
        return True
    except Exception:
        return False


def install(log):
    """Встановлює pymobiledevice3 для поточного користувача (лише на запит із налаштувань)."""
    if ST["installing"]:
        return
    def job():
        ST.update(installing=True, msg="Встановлюю підтримку iPhone…")
        r = subprocess.run([sys.executable, "-m", "pip", "install", "--user", "--quiet",
                            "--disable-pip-version-check", "pymobiledevice3"], capture_output=True, text=True)
        import site, importlib
        if site.getusersitepackages() not in sys.path:
            sys.path.append(site.getusersitepackages())
        importlib.invalidate_caches()
        ok = available()
        ST.update(installing=False, msg="Підтримку iPhone встановлено." if ok else
                  "Не вдалося встановити: " + (r.stderr or r.stdout).strip()[-200:])
        log("iPhone: бібліотеку pymobiledevice3 " + ("встановлено." if ok else "не встановлено."))
        if ok:
            _wake.set()
    threading.Thread(target=job, daemon=True).start()


async def _aw(x):
    return (await x) if inspect.isawaitable(x) else x


def _mtime(st):
    m = st.get("st_mtime")
    if hasattr(m, "timestamp"):
        return m.timestamp()
    try:
        m = float(m)
        return m / 1e9 if m > 1e12 else m
    except Exception:
        return None


def _load_db(state):
    try:
        return json.load(open(os.path.join(state, "iphone_db.json"), encoding="utf-8"))
    except Exception:
        return {}


def _save_db(state, db):
    p = os.path.join(state, "iphone_db.json")
    json.dump(db, open(p + ".tmp", "w", encoding="utf-8"))
    os.replace(p + ".tmp", p)


LIVE_PAIR = (".heic", ".jpg", ".jpeg")
APPLE_EPOCH = 978307200        # 2001-01-01 UTC — початок відліку дат у базі «Фото»


async def _pull(afc, src, dst):
    size = int((await _aw(afc.stat(src))).get("st_size", 0))
    h = await asyncio.wait_for(_aw(afc.fopen(src)), STALL)
    try:
        with open(dst, "wb") as f:
            left = size
            while left > 0:
                b = await asyncio.wait_for(_aw(afc.fread(h, min(CHUNK, left))), STALL)
                if not b:
                    break
                f.write(b); left -= len(b)
                ST["progress_at"] = time.time()
    finally:
        try:
            await asyncio.wait_for(_aw(afc.fclose(h)), 15)
        except Exception:
            pass


async def _capture_dates(afc, state):
    """Дата зйомки кожного файлу з бази «Фото» на iPhone (PhotoData/Photos.sqlite, лише читання копії).
    Повертає {"100APPLE/img_0001.heic": unix-час}. Копія бази оновлюється, лише коли база змінилась."""
    import sqlite3
    d = os.path.join(state, "iphone_photos_db")
    os.makedirs(d, exist_ok=True)
    try:
        sig = []
        for n in ("Photos.sqlite", "Photos.sqlite-wal"):
            st = await _aw(afc.stat(f"/PhotoData/{n}"))
            sig.append([n, int(st.get("st_size", 0)), str(st.get("st_mtime"))])
    except Exception:
        return {}
    sp = os.path.join(d, "sig.json")
    try:
        old = json.load(open(sp))
    except Exception:
        old = None
    if old != sig:
        ST["msg"] = "Читаю дати зйомки з iPhone…"
        for n in ("Photos.sqlite-shm",):
            if os.path.exists(os.path.join(d, n)):
                os.replace(os.path.join(d, n), os.path.join(d, n + ".old"))   # стара службова копія; перезапишеться
        for n, _, _ in sig:
            await _pull(afc, f"/PhotoData/{n}", os.path.join(d, n))
        json.dump(sig, open(sp, "w"))
    out = {}
    try:
        con = sqlite3.connect(os.path.join(d, "Photos.sqlite"))
        tabs = {r[0] for r in con.execute("select name from sqlite_master where type='table'")}
        t = "ZASSET" if "ZASSET" in tabs else "ZGENERICASSET"
        for dr, fn, dc in con.execute(f"select ZDIRECTORY, ZFILENAME, ZDATECREATED from {t} where ZDATECREATED is not null"):
            if dr and fn and str(dr).startswith("DCIM/"):
                out[f"{dr[5:]}/{fn}".lower()] = dc + APPLE_EPOCH
        con.close()
    except Exception:
        return {}
    return out


def _backup_index(state, dest):
    """Що вже є в списку бекапу (крім самої папки iPhone): (назва в нижньому регістрі, розмір)."""
    out = set()
    for n in ("work.tsv", "extra.tsv", "takeout.tsv"):
        try:
            with open(os.path.join(state, n), encoding="utf-8") as f:
                for l in f:
                    r = l.rstrip("\n").split("\t")
                    if len(r) >= 3 and r[2].isdigit() and not r[0].startswith("./@iphone/") and not r[1].startswith(dest + "/"):
                        out.add((os.path.basename(r[1]).lower(), int(r[2])))
        except OSError:
            pass
    return out


def classify(state, cfg, dest, raw, db, cap=None):
    """Статус кожного файлу iPhone: new / copied / dup (уже є в бекапі) / live (відео Live Photo) / off (вимкнено)."""
    have = _backup_index(state, dest)
    stems = {}
    for key, d, n, size, mt in raw:
        st, ext = os.path.splitext(n.lower())
        if ext in LIVE_PAIR:
            stems.setdefault(d, set()).add(st)
    ex_m = set(cfg.get("exclude_months") or [])
    ex_f = set(cfg.get("exclude_files") or [])
    out = []
    for key, d, n, size, mt in raw:
        st, ext = os.path.splitext(n.lower())
        # дата зйомки з бази «Фото»; відео Live Photo — дата його фото; інакше — дата файлу
        taken = (cap or {}).get(f"{d}/{n}".lower())
        if taken is None and cap:
            taken = next((cap.get(f"{d}/{st}{x}".lower()) for x in LIVE_PAIR if cap.get(f"{d}/{st}{x}".lower())), None)
        when = taken or mt
        month = time.strftime("%Y-%m", time.localtime(when)) if when else "????-??"
        rec = db.get(key)
        copied = (rec if isinstance(rec, int) else (rec or {}).get("size")) == size
        if ext == ".mov" and st in stems.get(d, ()) and cfg.get("skip_live", True):
            s = "live"
        elif cfg.get("skip_dups", True) and (n.lower(), size) in have:
            s = "dup"
        elif month in ex_m or key in ex_f:
            s = "off"
        else:
            s = "copied" if copied else "new"
        path = (rec.get("path") if isinstance(rec, dict) else None) or os.path.join(dest, d, n)
        out.append({"key": key, "dir": d, "name": n, "size": size, "mtime": when, "month": month,
                    "status": s, "path": path})
    return out


def _counts(index):
    c = {}
    for e in index:
        c[e["status"]] = c.get(e["status"], 0) + 1
    return c


def _rows(index, dest):
    """Рядки для черги: скопійовані файли, які треба бекапити."""
    return [(f"./@iphone/{e['dir']}/{os.path.basename(e['path'])}", e["path"], e["size"])
            for e in index if e["status"] == "copied" and os.path.exists(e["path"])]


def _save_index(state, index):
    p = os.path.join(state, "iphone_index.json")
    json.dump(index, open(p + ".tmp", "w", encoding="utf-8"), ensure_ascii=False)
    os.replace(p + ".tmp", p)


def load_index(state):
    try:
        return json.load(open(os.path.join(state, "iphone_index.json"), encoding="utf-8"))
    except Exception:
        return []


async def _sync(state, cfg, dest, log, on_rows):
    from pymobiledevice3.lockdown import create_using_usbmux
    from pymobiledevice3.services.afc import AfcService
    try:
        ld = await _aw(create_using_usbmux(autopair=False))
    except Exception:
        ST.update(device=None, failed=True, msg="iPhone поки не відповідає (по Wi‑Fi він буває недоступний, коли заблокований). Спробую ще раз за 2 хв.")
        return 0
    afc = None
    new = 0
    try:
        name = ""
        try:
            name = ld.all_values.get("DeviceName", "") if hasattr(ld, "all_values") else ""
        except Exception:
            pass
        udid = getattr(ld, "udid", None) or getattr(ld, "identifier", "iphone")
        ST["device"] = name or "iPhone"
        afc = AfcService(ld)
        if hasattr(afc, "__aenter__"):
            await afc.__aenter__()
        db = _load_db(state)
        raw = []
        for d in sorted(await _aw(afc.listdir("/DCIM"))):
            if d.startswith("."):
                continue
            try:
                names = await _aw(afc.listdir(f"/DCIM/{d}"))
            except Exception:
                continue
            for n in sorted(names):
                if n.startswith(".") or os.path.splitext(n)[1].lower() in SKIP_EXT:
                    continue
                st = await _aw(afc.stat(f"/DCIM/{d}/{n}"))
                ST["progress_at"] = time.time()
                if st.get("st_ifmt") == "S_IFDIR":
                    continue
                raw.append((f"{udid}/{d}/{n}", d, n, int(st.get("st_size", 0)), _mtime(st)))
        cap = await _capture_dates(afc, state)
        index = classify(state, cfg, dest, raw, db, cap)
        _save_index(state, index)
        todo = [(e["key"], e["dir"], e["name"], e["size"], e["mtime"]) for e in index if e["status"] == "new"]
        ST.update(files=len(index), total_bytes=sum(e["size"] for e in index), counts=_counts(index))
        on_rows(_rows(index, dest))      # уже скопійоване, що ще не в черзі (напр. після обриву)
        if not todo:
            ST["msg"] = f"Нових файлів немає. На iPhone {len(index)} фото й відео."
            return 0
        need = sum(t[3] for t in todo)
        os.makedirs(dest, exist_ok=True)
        free = plat.free_bytes(dest)
        if free < need + 2e9:
            ST["msg"] = f"На диску замало місця: потрібно {need / 1e9:.1f} ГБ, вільно {free / 1e9:.1f} ГБ."
            log("iPhone: " + ST["msg"])
            return 0
        log(f"iPhone: нових файлів {len(todo)} ({need / 1e9:.1f} ГБ) — копіюю в {dest}.")
        ST.update(copied=0, bytes=0)
        ST["msg"] = f"Копіюю з iPhone: 0 з {len(todo)}…"
        for key, d, n, size, mt in todo:
            out_dir = os.path.join(dest, d)
            os.makedirs(out_dir, exist_ok=True)
            out = os.path.join(out_dir, n)
            if os.path.exists(out) and os.path.getsize(out) != size:      # iPhone повторив назву
                stem, ext = os.path.splitext(n)
                k = 2
                while os.path.exists(os.path.join(out_dir, f"{stem}_{k}{ext}")):
                    k += 1
                out = os.path.join(out_dir, f"{stem}_{k}{ext}")
            if not (os.path.exists(out) and os.path.getsize(out) == size):
                tmp = os.path.join(out_dir, "." + os.path.basename(out) + ".part")
                h = await asyncio.wait_for(_aw(afc.fopen(f"/DCIM/{d}/{n}")), STALL)
                try:
                    with open(tmp, "wb") as f:
                        left = size
                        while left > 0:
                            if _abort.is_set():
                                raise IOError("перезапуск на прохання користувача")
                            b = await asyncio.wait_for(_aw(afc.fread(h, min(CHUNK, left))), STALL)
                            if not b:
                                break
                            f.write(b); left -= len(b)
                            ST["bytes"] += len(b); ST["progress_at"] = time.time()
                finally:
                    try:
                        await asyncio.wait_for(_aw(afc.fclose(h)), 15)
                    except Exception:
                        pass
                if os.path.getsize(tmp) != size:   # недокопійований .part перезапишеться наступного разу
                    raise IOError(f"обірвалось копіювання {n}")
                if mt:
                    os.utime(tmp, (mt, mt))
                os.replace(tmp, out)
            db[key] = {"size": size, "path": out}
            _save_db(state, db)
            for e in index:
                if e["key"] == key:
                    e["status"], e["path"] = "copied", out
            if new % 20 == 0:
                on_rows(_rows(index, dest))
            new += 1
            ST["copied"] = new
            ST["msg"] = f"Копіюю з iPhone: {new} з {len(todo)}…"
        on_rows(_rows(index, dest))
        _save_index(state, index)
        ST["counts"] = _counts(index)
        ST["msg"] = f"Скопійовано нових файлів: {new}."
        log(f"iPhone: скопійовано {new} файлів.")
    except Exception as e:
        ST["failed"] = True
        why = "зависло" if isinstance(e, asyncio.TimeoutError) else str(e)
        ST["msg"] = f"Копіювання з iPhone перервалось ({why}). Продовжу за 2 хв з того ж місця."
        log("iPhone: " + ST["msg"])
    finally:
        try:
            if afc is not None:
                await _aw(afc.close())
        except Exception:
            pass
        try:
            await _aw(ld.close())
        except Exception:
            pass
    return new


async def _guarded(state, cfg, dest, log, on_rows):
    """Сторож: якщо з iPhone нічого не надходить 4 хв або натиснули «Перезапустити» — обриваємо спробу."""
    t = asyncio.ensure_future(_sync(state, cfg, dest, log, on_rows))
    while not t.done():
        await asyncio.sleep(3)
        if _abort.is_set() or time.time() - (ST.get("progress_at") or time.time()) > 2 * STALL:
            t.cancel()
            break
    try:
        return await t
    except asyncio.CancelledError:
        ST["failed"] = True
        ST["msg"] = ("Перезапускаю копіювання з iPhone…" if _abort.is_set()
                     else "Копіювання з iPhone зависло. Продовжу за 2 хв з того ж місця.")
        log("iPhone: " + ST["msg"])
        return ST.get("copied") or 0


def run_once(state, cfg, log, on_rows):
    dest = cfg["dest"]
    if ST["busy"]:
        return 0
    ST.update(busy=True, msg="Перевіряю iPhone…", failed=False, progress_at=time.time())
    _abort.clear()
    try:
        loop = asyncio.new_event_loop()
        try:
            new = loop.run_until_complete(_guarded(state, cfg, dest, log, on_rows))
            loop.run_until_complete(asyncio.sleep(0.2))   # дати закритися з'єднанням
        finally:
            loop.close()
    except Exception as e:
        new = 0
        ST["msg"] = f"Помилка iPhone: {e}"
    ST.update(busy=False, at=time.time(), new=new)
    return new


def sync_now():
    _wake.set()


def restart():
    """Кнопка «Перезапустити»: обірвати поточне копіювання (якщо є) і одразу почати знову."""
    if ST["busy"]:
        _abort.set()
    _wake.set()


def start_loop(get_cfg, state, log, on_new):
    """Фоновий цикл: кожні 30 хв (або одразу після «Синхронізувати зараз») забирає нове з iPhone."""
    def loop():
        time.sleep(20)
        while True:
            c = get_cfg().get("iphone") or {}
            if c.get("on") and c.get("dest") and available():
                run_once(state, c, log, on_new)
            _wake.wait(RETRY if ST.get("failed") else EVERY)
            _wake.clear()
    threading.Thread(target=loop, daemon=True).start()
