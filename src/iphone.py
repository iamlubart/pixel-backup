"""Фото й відео з iPhone: програма сама забирає нові файли з «Камери» iPhone (по Wi-Fi або кабелю)
у вибрану папку на диску, а звідти вони стають у чергу на Google Фото.

- Читає /DCIM і /PhotoData/CPLAssets iPhone (оригінали, що лежать на телефоні: зняті на ньому і завантажені з iCloud). На iPhone нічого не змінює і не видаляє.
- Що вже скопійовано, пам'ятає в iphone_db.json (ключ — ідентифікатор iPhone/папка/назва, значення — розмір).
- Файл пишеться під тимчасовою назвою і перейменовується лише після повного копіювання.
- Потрібна бібліотека pymobiledevice3 (pip3 install --user pymobiledevice3) і один раз «Довіряти» на iPhone.
"""
import asyncio
import inspect
import json
import os
import re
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
PH = {}                        # стан кожного вибраного iPhone: {udid: {at, ok_at, failed, msg, warn, next}}
NEWS = []                      # [(назва, скільки нових)] — для сповіщень
KEEP_FREE = 5e9                # стільки місця на Mac завжди лишаємо вільним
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
                            "--disable-pip-version-check", "pymobiledevice3"], capture_output=True, text=True, encoding="utf-8", errors="replace")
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


# ---------- кілька iPhone ----------
# Папки й назви на різних iPhone однакові (100APPLE/IMG_0001.HEIC). Перший телефон має ключі ./@iphone/100APPLE/…,
# кожен інший — власну позначку: ./@iphone/iPhone-XXXXXXXX/100APPLE/… і власну папку, щоб файли не сплутались.
TAG = re.compile(r"^iPhone-[0-9A-Za-z]{8}$")
UDID = re.compile(r"^[0-9A-Za-z-]{8,64}$")


MODELS = {"12,1": "11", "12,3": "11 Pro", "12,5": "11 Pro Max", "12,8": "SE (2020)", "13,1": "12 mini", "13,2": "12",
          "13,3": "12 Pro", "13,4": "12 Pro Max", "14,2": "13 Pro", "14,3": "13 Pro Max", "14,4": "13 mini", "14,5": "13",
          "14,6": "SE (2022)", "14,7": "14", "14,8": "14 Plus", "15,2": "14 Pro", "15,3": "14 Pro Max", "15,4": "15",
          "15,5": "15 Plus", "16,1": "15 Pro", "16,2": "15 Pro Max", "17,1": "16 Pro", "17,2": "16 Pro Max", "17,3": "16",
          "17,4": "16 Plus", "17,5": "16e", "18,1": "17 Pro", "18,2": "17 Pro Max", "18,3": "17", "18,4": "Air"}


def model_name(product):
    m = MODELS.get((product or "").replace("iPhone", ""))
    return "iPhone " + m if m else ""


def _known(state):
    try:
        return json.load(open(os.path.join(state, "iphone_known.json"), encoding="utf-8"))
    except Exception:
        return {}


def _remember(state, udid, name, model=""):
    k = _known(state)
    v = {"name": name or (k.get(udid) or {}).get("name") or "iPhone", "model": model or (k.get(udid) or {}).get("model", "")}
    if k.get(udid) != v:
        k[udid] = v
        p = os.path.join(state, "iphone_known.json")
        json.dump(k, open(p + ".tmp", "w", encoding="utf-8"), ensure_ascii=False)
        os.replace(p + ".tmp", p)


def first_udid(state):
    """Телефон, з якого копіювали найперше: його ключі без позначки."""
    return next((k.split("/", 1)[0] for k in _load_db(state)), None)


def chosen(state, cfg):
    """Який iPhone бекапимо: вибраний у налаштуваннях, інакше — той, з яким програма вже працювала."""
    return cfg.get("udid") or first_udid(state)


def targets(state, cf):
    """Які iPhone бекапити зараз. [None] — телефон ще не вибрано й не копіювали: беремо той, що підключений."""
    c = cf.get("iphone") or {}
    if cf.get("phones_off") or not c.get("on") or not c.get("dest") or not available():
        return []
    return list(c["udids"]) if "udids" in c else [chosen(state, c)]


def fit(todo, size, dest):
    """Скільки файлів влізе на диск, лишивши KEEP_FREE вільними. Решта — наступного разу, коли копії вивантажаться."""
    free, out, b = plat.free_bytes(dest) - KEEP_FREE, [], 0
    for t in todo:
        if b + size(t) <= free:
            out.append(t); b += size(t)
    return out


def tag_of(state, udid):
    first = first_udid(state)
    return "" if not first or not udid or udid == first else "iPhone-" + udid.replace("-", "")[-8:]


def key_tag(key):
    """Позначка телефона в ключі ./@iphone/…; для першого телефона — порожня."""
    p = key.split("/")
    return p[2] if len(p) > 3 and TAG.match(p[2]) else ""


def row_key(e):
    return "./@iphone/" + (e["tag"] + "/" if e.get("tag") else "") + f"{e['dir']}/{os.path.basename(e['path'])}"


async def _devices(state):
    from pymobiledevice3.lockdown import create_using_usbmux
    from pymobiledevice3.usbmux import list_devices
    seen = {}
    for d in await _aw(list_devices()):
        seen.setdefault(d.serial, set()).add("usb" if str(d.connection_type).upper() == "USB" else "wifi")

    async def ask(u):
        ld = None
        try:
            ld = await asyncio.wait_for(_aw(create_using_usbmux(serial=u, autopair=False)), 8)
            v = ld.all_values or {}
            if v.get("DeviceName") and str(v.get("DeviceClass", "iPhone")) == "iPhone":
                _remember(state, u, v["DeviceName"], v.get("ProductType", ""))
            return u, str(v.get("DeviceClass", "iPhone")), getattr(ld, "paired", True) is not False
        except Exception:
            return u, "iPhone", None
        finally:
            try:
                if ld is not None:
                    await _aw(ld.close())
            except Exception:
                pass
    info = {u: (cls, ok) for u, cls, ok in await asyncio.gather(*[ask(u) for u in seen])}
    return {u: (seen[u], info[u][1]) for u in seen if info[u][0] == "iPhone"}


def devices(state):
    """Які iPhone видно зараз (кабель або Wi‑Fi): {udid: {name, model, link, trusted}}."""
    now = {}
    if available():
        loop = asyncio.new_event_loop()
        try:
            now = loop.run_until_complete(asyncio.wait_for(_devices(state), 15))
            loop.run_until_complete(asyncio.sleep(0.2))
        except Exception:
            pass
        finally:
            loop.close()
    known = _known(state)
    return {u: {"name": (known.get(u) or {}).get("name") or "iPhone", "model": model_name((known.get(u) or {}).get("model")),
                "link": "usb" if "usb" in now[u][0] else "wifi", "trusted": now[u][1]} for u in now}


LIVE_PAIR = (".heic", ".jpg", ".jpeg")
# Новий iPhone спершу кладе чернетку 12 Мп (IMG_0008D.HEIC), а за хвилини замінює її готовим фото 24 Мп (IMG_0008.HEIC).
DRAFT = re.compile(r"^(IMG_\d+)D$", re.I)
_DEFER = set()                 # {"100apple/img_0008.heic"}: iPhone ще обробляє це фото (з бази «Фото»)


_TRASH = {}                    # тег телефона -> {"100apple/img_0001.heic"}: лежить у «Нещодавно видалених» на iPhone


def find_trash(rows):
    """rows: (тека, файл, позначка видалення) з бази «Фото». Повертає (видалені, живі) — шляхи в нижньому регістрі."""
    gone, alive = set(), set()
    for dr, fn, t in rows:
        if dr and fn and str(dr).startswith("DCIM/"):
            (gone if t else alive).add(f"{dr[5:]}/{fn}".lower())
    return gone - alive, alive


_LIB = {}                      # тег телефона -> уся медіатека з бази «Фото» (read_library)
CPL = "PhotoData/CPLAssets/"    # сюди iPhone кладе оригінали, завантажені з iCloud (зняті на інших пристроях)


def read_library(con, t):
    """Уся власна медіатека (без видаленого, спільних альбомів і невибраних кадрів серій):
    [(тека, файл, справжня назва, розмір, дата, чи є оригінал на телефоні, 1 — відео)]."""
    return [(d or "", f or "", o or f or "", int(z or 0), (c or 0) + APPLE_EPOCH, (loc or 0) > 0, int(k == 1)) for d, f, o, z, c, loc, k in con.execute(f"""
        select a.ZDIRECTORY, a.ZFILENAME, x.ZORIGINALFILENAME, x.ZORIGINALFILESIZE, a.ZDATECREATED,
          (select max(r.ZLOCALAVAILABILITY) from ZINTERNALRESOURCE r where r.ZASSET = a.Z_PK and r.ZVERSION = 0 and r.ZRESOURCETYPE = a.ZKIND), a.ZKIND
        from {t} a left join ZADDITIONALASSETATTRIBUTES x on x.ZASSET = a.Z_PK
        where a.ZTRASHEDSTATE = 0 and a.ZBUNDLESCOPE = 0 and a.ZVISIBILITYSTATE = 0""")]


def icloud_name(name, f):
    return plat.safe_name((name or f).replace("/", "_").replace("\t", " ").replace("\n", " ").lstrip(".") or f)


def from_icloud(lib, udid):
    """Оригінали з CPLAssets, що є на телефоні, у вигляді рядків raw. Тека своя для кожного файлу: назви IMG_0001 тут повторюються.
    Повертає (raw, {ключ: шлях на iPhone}, {шлях для дат: дата зйомки})."""
    raw, remote, cap = [], {}, {}
    for d, f, name, size, when, local, _ in lib:
        if not d.startswith(CPL) or not local or not size or os.path.splitext(name)[1].lower() in SKIP_EXT:
            continue
        name = icloud_name(name, f)
        dd = "iCloud/" + os.path.splitext(f)[0]
        key = f"{udid}/{dd}/{name}"
        raw.append((key, dd, name, size, when)); remote[key] = f"/{d}/{f}"; cap[f"{dd}/{name}".lower()] = when
    return raw, remote, cap


def only_icloud(lib, dcim):
    """Чого немає на телефоні, а є лише в iCloud. dcim — {"100apple/img_0001.heic"}, що справді лежить у DCIM."""
    out = {"total": len(lib), "photo": 0, "video": 0, "bytes": 0}
    for d, f, _, size, _, local, vid in lib:
        here = f"{d[5:]}/{f}".lower() in dcim if d.startswith("DCIM/") else local
        if not here:
            out["video" if vid else "photo"] += 1; out["bytes"] += size
    return out


def _lib_file(state, tag):
    return os.path.join(state, "iphone_library" + ("_" + tag if tag else "") + ".json")


def library_state(state, udid):
    """Останній підрахунок для сторінки або None."""
    try:
        return json.load(open(_lib_file(state, tag_of(state, udid)), encoding="utf-8"))
    except Exception:
        return None


GOOGLE = ("com.google.photos",)    # програма, якою збережено знімок: завантажене з Google Фото вже є в хмарі
_GOOGLE = {}                   # тег телефона -> (збережені з Google Фото, решта) — шляхи в нижньому регістрі


def find_google(rows):
    """rows: (тека, файл, справжня назва, програма, що зберегла) з бази «Фото». Шляхи такі самі, як у raw."""
    ours, rest = set(), set()
    for dr, fn, orig, app in rows:
        dr = str(dr or "")
        if not fn:
            continue
        if dr.startswith("DCIM/"):
            p = f"{dr[5:]}/{fn}"
        elif dr.startswith(CPL):
            p = f"iCloud/{os.path.splitext(fn)[0]}/{icloud_name(orig, fn)}"
        else:
            continue
        (ours if str(app or "").lower() in GOOGLE else rest).add(p.lower())
    return ours - rest, rest


def is_google(d, n, tag=""):
    """Знімок збережено на iPhone з Google Фото."""
    return _in(_GOOGLE.get(tag), d, n)


def is_trashed(d, n, tag=""):
    """Файл видалено на iPhone (ще 30 днів лежить у DCIM)."""
    return _in(_TRASH.get(tag), d, n)


def _in(sets, d, n):
    """Чи належить файл до першого набору. Супутні файли (відео Live Photo, RAW, чернетка) — разом зі своїм фото."""
    gone, alive = sets or ((), ())
    p = f"{d}/{n}".lower()
    if p in gone or p in alive:
        return p in gone
    stem = lambda x: DRAFT.sub(r"\1", os.path.splitext(os.path.basename(x))[0]).lower()
    me, dr = stem(p), d.lower() + "/"
    return any(x.startswith(dr) and stem(x) == me for x in gone) and not any(x.startswith(dr) and stem(x) == me for x in alive)


def is_draft(d, n, mt):
    """Чернетка камери: чекаємо, поки iPhone зробить готове фото. Відео Live Photo теж має «D», але це не чернетка фото."""
    st, ext = os.path.splitext(n)
    if ext.lower() not in LIVE_PAIR + (".dng",):
        return False
    if f"{d}/{n}".lower() in _DEFER:
        return True
    return bool(DRAFT.match(st)) and time.time() - (mt or time.time()) < 86400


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


async def _capture_dates(afc, state, tag=""):
    """Дата зйомки кожного файлу з бази «Фото» на iPhone (PhotoData/Photos.sqlite, лише читання копії).
    Повертає {"100APPLE/img_0001.heic": unix-час}. Копія бази оновлюється, лише коли база змінилась."""
    import sqlite3
    d = os.path.join(state, "iphone_photos_db" + ("_" + tag if tag else ""))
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
    _DEFER.clear()
    try:
        con = sqlite3.connect(os.path.join(d, "Photos.sqlite"))
        tabs = {r[0] for r in con.execute("select name from sqlite_master where type='table'")}
        t = "ZASSET" if "ZASSET" in tabs else "ZGENERICASSET"
        for dr, fn, dc in con.execute(f"select ZDIRECTORY, ZFILENAME, ZDATECREATED from {t} where ZDATECREATED is not null"):
            if dr and fn and str(dr).startswith("DCIM/"):
                out[f"{dr[5:]}/{fn}".lower()] = dc + APPLE_EPOCH
        if "ZDEFERREDPROCESSINGNEEDED" in {r[1] for r in con.execute(f"pragma table_info({t})")}:
            for dr, fn in con.execute(f"select ZDIRECTORY, ZFILENAME from {t} where ZDEFERREDPROCESSINGNEEDED > 0"):
                if dr and fn and str(dr).startswith("DCIM/"):
                    _DEFER.add(f"{dr[5:]}/{fn}".lower())
        # не вдалось прочитати — лишається попередній список; бекап від цього не зупиняється
        if "ZTRASHEDSTATE" in {r[1] for r in con.execute(f"pragma table_info({t})")}:
            _TRASH[tag] = find_trash(con.execute(f"select ZDIRECTORY, ZFILENAME, ZTRASHEDSTATE from {t}"))
        try:                             # немає такого поля (інша iOS) — просто не відсіюємо
            _GOOGLE[tag] = find_google(con.execute(f"""select a.ZDIRECTORY, a.ZFILENAME, x.ZORIGINALFILENAME, x.ZIMPORTEDBYBUNDLEIDENTIFIER
                from {t} a left join ZADDITIONALASSETATTRIBUTES x on x.ZASSET = a.Z_PK"""))
        except sqlite3.Error:
            pass
        try:
            _LIB[tag] = read_library(con, t)
        except sqlite3.Error:            # інша версія iOS — без iCloud-частини, решта працює
            _LIB.pop(tag, None)
        con.close()
    except Exception:
        return {}
    return out


def _backup_index(state, dest, tag=""):
    """Що вже є в списку бекапу (крім самої папки iPhone): (назва в нижньому регістрі, розмір)."""
    out = set()
    for n in ("work.tsv", "extra.tsv", "takeout.tsv"):
        try:
            with open(os.path.join(state, n), encoding="utf-8") as f:
                for l in f:
                    r = l.rstrip("\n").split("\t")
                    if len(r) >= 3 and r[2].isdigit() and (key_tag(r[0]) != tag if r[0].startswith("./@iphone/") else not r[1].startswith(os.path.join(dest, ""))):
                        out.add((os.path.basename(r[1]).lower(), int(r[2])))
        except OSError:
            pass
    return out


def classify(state, cfg, dest, raw, db, cap=None, tag=""):
    """Статус кожного файлу iPhone: new / copied / trash (видалено на iPhone) / google (збережено з Google Фото) / dup (уже є в бекапі) / live (відео Live Photo) / off (вимкнено)."""
    have = _backup_index(state, dest, tag)
    stems = {}
    for key, d, n, size, mt in raw:
        st, ext = os.path.splitext(n.lower())
        if ext in LIVE_PAIR:
            stems.setdefault(d, set()).add(DRAFT.sub(r"\1", st))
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
        if ext == ".mov" and DRAFT.sub(r"\1", st) in stems.get(d, ()) and size <= 60 << 20 and cfg.get("skip_live", True):
            s = "live"
        elif cfg.get("skip_dups", True) and (n.lower(), size) in have:
            s = "dup"
        elif month in ex_m or key in ex_f:
            s = "off"
        elif not copied and is_trashed(d, n, tag):
            s = "trash"
        elif not copied and cfg.get("skip_google", True) and is_google(d, n, tag):
            s = "google"
        elif not copied and is_draft(d, n, mt):
            s = "draft"
        else:
            s = "copied" if copied else "new"
        path = (rec.get("path") if isinstance(rec, dict) else None) or os.path.join(dest, d, n)
        out.append({"key": key, "dir": d, "name": n, "size": size, "mtime": when, "month": month,
                    "status": s, "path": path, "tag": tag})
    return out


def _counts(index):
    c = {}
    for e in index:
        c[e["status"]] = c.get(e["status"], 0) + 1
    return c


def _rows(index, dest):
    """Рядки для черги: скопійовані файли, які треба бекапити."""
    return [(row_key(e), e["path"], e["size"])
            for e in index if e["status"] == "copied" and os.path.exists(e["path"])]


def _index_file(state, tag):
    return os.path.join(state, "iphone_index" + ("_" + tag if tag else "") + ".json")


def _save_index(state, index, tag=""):
    p = _index_file(state, tag)
    json.dump(index, open(p + ".tmp", "w", encoding="utf-8"), ensure_ascii=False)
    os.replace(p + ".tmp", p)


def load_index(state):
    """Файли всіх iPhone, з якими працювала програма (кожен телефон — свій файл списку)."""
    out = []
    first = first_udid(state)
    tags = {""} | {tag_of(state, u) for u in _known(state) if first}
    for tag in sorted(tags):
        try:
            out += [e for e in json.load(open(_index_file(state, tag), encoding="utf-8")) if e.get("tag", "") == tag]
        except Exception:
            pass
    return out


async def _sync(state, cfg, dest, log, on_rows):
    from pymobiledevice3.lockdown import create_using_usbmux
    from pymobiledevice3.services.afc import AfcService
    want = chosen(state, cfg)
    try:
        ld = await _aw(create_using_usbmux(serial=want, autopair=False))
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
        if want and udid != want:        # підстраховка: лише вибраний телефон
            raise IOError("відповів інший iPhone")
        if getattr(ld, "paired", True) is False:
            ST.update(failed=True, msg="Підключіть iPhone кабелем і натисніть на ньому «Довіряти».")
            return 0
        _remember(state, udid, name)
        tag = tag_of(state, udid)
        if tag:
            dest = os.path.join(dest, tag)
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
        cap = await _capture_dates(afc, state, tag)
        remote = {}
        if tag in _LIB:
            cloud = only_icloud(_LIB[tag], {f"{d}/{n}".lower() for _, d, n, _, _ in raw})
            more, remote, dates = from_icloud(_LIB[tag], udid)
            raw += more; cap = dict(cap, **dates)
            p = _lib_file(state, tag)
            json.dump(dict(cloud, at=time.time()), open(p + ".tmp", "w")); os.replace(p + ".tmp", p)
        index = classify(state, cfg, dest, raw, db, cap, tag)
        _save_index(state, index, tag)
        todo = [(e["key"], e["dir"], e["name"], e["size"], e["mtime"]) for e in index if e["status"] == "new"]
        ST.update(files=len(index), total_bytes=sum(e["size"] for e in index), counts=_counts(index))
        if any(e["status"] == "draft" for e in index):
            ST["soon"] = True            # готове фото буде за кілька хвилин — перевіримо раніше
        on_rows(_rows(index, dest))      # уже скопійоване, що ще не в черзі (напр. після обриву)
        if not todo:
            ST["msg"] = f"Нових файлів немає. На iPhone {len(index)} фото й відео."
            return 0
        need = sum(t[3] for t in todo)
        os.makedirs(dest, exist_ok=True)
        part = fit(todo, lambda t: t[3], dest)
        if len(part) < len(todo):
            ST["warn"] = "На Mac мало місця — копіюю частинами." if part else f"На Mac замало місця: звільніть хоча б {(KEEP_FREE + min(t[3] for t in todo)) / 1e9:.0f} ГБ."
            if not part:
                ST["msg"] = ST["warn"]; log("iPhone: " + ST["msg"])
                return 0
            todo, need = part, sum(t[3] for t in part)
        log(f"iPhone: нових файлів {len(todo)} ({need / 1e9:.1f} ГБ) — копіюю в {dest}.")
        ST.update(copied=0, bytes=0, done_b=0, need_b=need)
        ST["msg"] = f"Копіюю з iPhone: 0 з {len(todo)}…"
        odd = 0
        for key, d, n, size, mt in todo:
            src = remote.get(key) or f"/DCIM/{d}/{n}"
            if key in remote:            # розмір тут із бази «Фото» — звіряємо зі справжнім файлом
                try:
                    real = int((await _aw(afc.stat(src))).get("st_size", 0))
                except Exception:
                    real = -1
                ST["progress_at"] = time.time()
                if real != size:
                    odd += 1; continue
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
                h = await asyncio.wait_for(_aw(afc.fopen(src)), STALL)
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
                            ST["bytes"] += len(b); ST["done_b"] += len(b); ST["progress_at"] = time.time()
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
        _save_index(state, index, tag)
        ST["counts"] = _counts(index)
        ST["msg"] = f"Скопійовано нових файлів: {new}."
        log(f"iPhone: скопійовано {new} файлів." + (f" Ще {odd} iPhone зараз не віддає — спробую пізніше." if odd else ""))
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
    ST.update(busy=True, msg="Перевіряю iPhone…", failed=False, warn=None, soon=False, cur=cfg.get("udid"), done_b=0, need_b=0, progress_at=time.time())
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


def _visible():
    """Які iPhone система бачить цієї миті. Лише локальний запит до usbmuxd — самого телефона не турбує."""
    if not available():
        return set()
    from pymobiledevice3.usbmux import list_devices
    loop = asyncio.new_event_loop()
    try:
        return {d.serial for d in loop.run_until_complete(asyncio.wait_for(_aw(list_devices()), 5))}
    except Exception:
        return set()
    finally:
        loop.close()


def _wait(ids, secs):
    """Пауза між перевірками. По Wi‑Fi iPhone з'являється у списку системи лише на кілька секунд,
    тому поки зв'язку немає, дивимось у список кожні 3 с і пробуємо, щойно він там є."""
    end = time.time() + secs
    while time.time() < end:
        lost = [u for u in ids if (PH.get(u) or {}).get("failed")]
        if _wake.wait(min(3 if lost else secs, max(0.1, end - time.time()))):
            return True
        now = time.time()
        lost = [u for u in lost if now - PH[u].get("at", 0) >= PH[u].get("gap", 3)]
        seen = _visible() if lost else ()
        hit = [u for u in lost if u in seen]
        for u in hit:
            # видно, але не з'єднується (напр. без «Довіряти») — пробуємо дедалі рідше
            PH[u].update(next=0, gap=min(RETRY, PH[u].get("gap", 3) * 2))
        if hit:
            return False
    return False


def start_loop(get_cfg, state, log, on_new):
    """Фоновий цикл: вибрані телефони по черзі, кожен раз на 30 хв (або одразу після «Перевірити зараз»).
    Телефон без зв'язку пробуємо частіше, решти це не затримує."""
    def loop():
        time.sleep(20)
        force = True
        while True:
            ids = targets(state, get_cfg())
            for u in ids:
                if u not in targets(state, get_cfg()):   # щойно зняли галочку
                    continue
                p = PH.setdefault(u, {})
                if not force and time.time() < p.get("next", 0):
                    continue
                new = run_once(state, dict(get_cfg().get("iphone") or {}, udid=u), log, on_new)
                now = time.time()
                p.update(failed=bool(ST.get("failed")), msg=ST.get("msg"), warn=ST.get("warn"), at=now,
                         next=now + (RETRY if ST.get("failed") else 600 if ST.get("warn") or ST.get("soon") else EVERY))
                if not ST.get("failed"):
                    p["ok_at"] = now
                    p.pop("gap", None)
                if new:
                    NEWS.append((ST.get("device") or "iPhone", new))
                if _wake.is_set():
                    break
            wait = min([PH[u].get("next", 0) - time.time() for u in ids if u in PH] or [EVERY])
            force = _wait(ids, max(5, min(EVERY, wait)))
            _wake.clear()
    threading.Thread(target=loop, daemon=True).start()
