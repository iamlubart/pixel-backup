"""Керування програмою Pixel Backup: налаштування, сканування папок, ADB, старт і стоп бекапу.

Усе зберігається в ~/Library/Application Support/Pixel Backup (або PB_STATE).
Файли в обраних папках лише читаються — програма їх не змінює і не видаляє.
Видаляються тільки тимчасові копії на телефоні, після того як Google Фото їх вивантажило.
"""
import json, os, shutil, signal, subprocess, sys, threading, time
import plat

HERE = os.path.dirname(os.path.abspath(__file__))
STATE = os.environ.get("PB_STATE") or (os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "Pixel Backup")
                                       if plat.IS_WIN else os.path.expanduser("~/Library/Application Support/Pixel Backup"))
os.makedirs(STATE, exist_ok=True)
CFG = os.path.join(STATE, "config.json")
WORK = os.path.join(STATE, "work.tsv")
LOG = os.path.join(STATE, "log.txt")
PT_URL = plat.PT_URL

PHOTO_EXT = {".jpg", ".jpeg", ".png", ".heic", ".heif", ".gif", ".webp", ".dng", ".tif", ".tiff",
             ".cr2", ".cr3", ".nef", ".arw", ".raf", ".orf", ".rw2"}
VIDEO_EXT = {".mov", ".mp4", ".m4v", ".3gp", ".avi", ".mts"}
MEDIA_EXT = PHOTO_EXT | VIDEO_EXT


def log(msg):
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")


# ---------- налаштування ----------
IPH_LOOP = []
LANGS = ("uk", "en", "pl", "de", "es", "fr", "pt", "it")

def load_cfg():
    try:
        c = json.load(open(CFG, encoding="utf-8"))
    except Exception:
        c = {}
    c.setdefault("sources", [])
    c.setdefault("adb", "")
    return c


def save_cfg(c):
    tmp = CFG + ".tmp"
    json.dump(c, open(tmp, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    os.replace(tmp, CFG)


# ---------- ADB ----------
def find_adb():
    c = load_cfg()
    cands = [c.get("adb"), os.path.join(STATE, "platform-tools", plat.ADB_NAME)] + plat.adb_candidates()
    for p in cands:
        if p and os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return None


ADB_JOB = {"busy": False, "msg": ""}


def install_adb():
    """Завантажує офіційні Android platform-tools від Google у папку програми."""
    if ADB_JOB["busy"]:
        return
    def job():
        ADB_JOB.update(busy=True, msg="Завантажую Android platform-tools від Google…")
        z = os.path.join(STATE, "platform-tools.zip")
        try:
            import urllib.request, zipfile
            with urllib.request.urlopen(PT_URL, timeout=600) as r, open(z, "wb") as f:
                shutil.copyfileobj(r, f)
            with zipfile.ZipFile(z) as zf:
                zf.extractall(STATE)
            adb = os.path.join(STATE, "platform-tools", plat.ADB_NAME)
            if not plat.IS_WIN and os.path.exists(adb):
                for n in os.listdir(os.path.dirname(adb)):      # zipfile не зберігає права на запуск
                    fp = os.path.join(os.path.dirname(adb), n)
                    if os.path.isfile(fp):
                        os.chmod(fp, 0o755)
            os.remove(z)   # лише наш тимчасовий архів
            ADB_JOB["msg"] = "ADB встановлено."
        except Exception as e:
            ADB_JOB["msg"] = f"Помилка: {e}"
        finally:
            ADB_JOB["busy"] = False
    threading.Thread(target=job, daemon=True).start()


def phone_state():
    adb = find_adb()
    if not adb:
        return {"adb": None, "state": "no-adb"}
    try:
        out = plat.run([adb, "devices", "-l"], capture_output=True, text=True, timeout=15).stdout
    except Exception:
        return {"adb": adb, "state": "error"}
    lines = [l for l in out.splitlines()[1:] if l.strip()]
    import wifiadb
    serial, link = wifiadb.pick(adb, STATE, manage=False)
    w = {"wifi": wifiadb.enabled(STATE), "wifi_ip": wifiadb.info(STATE).get("ip"), "link": link}
    if serial:
        st = "device"
    elif not lines:
        return dict(w, adb=adb, state="none")
    elif len([l for l in lines if ":" not in l.split()[0]]) > 1:
        return dict(w, adb=adb, state="many")
    else:
        parts = lines[0].split()
        st = parts[1] if len(parts) > 1 else "?"
    d = dict(w, adb=adb, state=st)
    if st == "device":
        def sh(c):
            try:
                return plat.run([adb, "shell", c], capture_output=True, text=True, timeout=15).stdout.strip()
            except Exception:
                return ""
        d["model"] = sh("getprop ro.product.model")
        d["android"] = sh("getprop ro.build.version.release")
        d["photos"] = "com.google.android.apps.photos" in sh("pm list packages com.google.android.apps.photos")
        d["pixel1"] = d["model"] in ("Pixel", "Pixel XL")
    return d


# ---------- вибір папок ----------
def pick_folder():
    return plat.pick_folder("Оберіть папку з фото й відео для бекапу")


def add_source(path):
    c = load_cfg()
    path = os.path.abspath(os.path.expanduser(path))
    if not os.path.isdir(path):
        return "Папку не знайдено"
    if any(s["path"] == path for s in c["sources"]):
        return "Ця папка вже в списку"
    labels = {s["label"] for s in c["sources"]}
    base = os.path.basename(path) or "root"
    label, k = base, 2
    while label in labels:
        label, k = f"{base} {k}", k + 1
    c["sources"].append({"path": path, "label": label})
    save_cfg(c)
    return None


def remove_source(path):
    c = load_cfg()
    c["sources"] = [s for s in c["sources"] if s["path"] != path]
    save_cfg(c)


# ---------- сканування ----------
def page(html):
    """Прибирає @font-face, якщо шрифтів у програмі немає (збірка для поширення)."""
    if isinstance(html, bytes):
        html = html.decode("utf-8")
    if not os.path.exists(os.path.join(HERE, "assets", "Gilroy-Regular.ttf")):
        import re
        html = re.sub(r"@font-face\{[^}]*\}", "", html)
    lang = load_cfg().get("lang", "")
    if lang not in LANGS:
        lang = ""
    tag = '<script>window.PB_LANG="%s"</script><script src="/assets/i18n.js"></script>' % lang
    th = load_cfg().get("theme", "apple")   # apple — новий вигляд, minimal — мінімалізм, classic — попередній
    if th in ("apple", "minimal"):
        tag += '<link rel="stylesheet" href="/assets/theme-apple.css">'
    if th == "minimal":
        tag += '<link rel="stylesheet" href="/assets/theme-minimal.css">' 
    tag += '<script src="/assets/fixed.js"></script>'   # фіксована розкладка: масштабується, а не розповзається
    html = html.replace("</head>", tag + "</head>", 1)
    return html.encode("utf-8")


SCAN = {"busy": False, "files": 0, "bytes": 0, "photos": 0, "videos": 0, "msg": "", "at": None}


SYS_DIRS = {"System Volume Information", "Thumbs", "lost+found"}   # плюс усе, що починається з . @ # $ (@eaDir, #recycle, $RECYCLE.BIN)


def scan_sources():
    """Складає work.tsv: ключ, повний шлях, розмір, походження. Файли лише читаються."""
    if SCAN["busy"]:
        return
    c = load_cfg()
    def read_rows(p):
        out = []
        if os.path.exists(p):
            for l in open(p, encoding="utf-8"):
                r = l.rstrip("\n").split("\t")
                if len(r) >= 4 and r[2].isdigit():
                    out.append(r)
        return out
    def job():
        SCAN.update(busy=True, files=0, bytes=0, photos=0, videos=0, msg="Сканую папки…")
        # Наявний список не губимо: старі рядки лишаються з тими самими ключами (по них ведеться облік
        # вивантаженого), а файли з extra.tsv/takeout.tsv run.py і так додає — їх не дублюємо.
        old = read_rows(WORK)
        other = {r[1] for n in ("extra.tsv", "takeout.tsv") for r in read_rows(os.path.join(STATE, n))}
        import unicodedata
        nfc = lambda x: unicodedata.normalize("NFC", x)   # «ї» у назвах буває записана двома способами
        known = {nfc(r[1]) for r in old} | {nfc(x) for x in other}
        # файли, які раніше свідомо пропустили (дублікати, відеочастини Live Photo) — не повертати в чергу
        skipped = {nfc(r.split("\t", 1)[0]) for r in (open(os.path.join(STATE, "skipped.tsv"), encoding="utf-8")
                                                  if os.path.exists(os.path.join(STATE, "skipped.tsv")) else [])}
        skip_live = (c.get("iphone") or {}).get("skip_live", True)
        rows = ["\t".join(r[:4]) for r in old]
        try:
            for s in c["sources"]:
                root = s["path"]
                if not os.path.isdir(root):
                    SCAN["msg"] = f"Папка недоступна: {root}"
                    continue
                for dp, dns, fns in os.walk(root):
                    dns[:] = sorted(d for d in dns if not d.startswith((".", "@", "#", "$")) and d not in SYS_DIRS
                                    and not d.endswith((".photoslibrary", ".fcpbundle")))
                    stems = {os.path.splitext(f)[0].lower() for f in fns
                             if os.path.splitext(f)[1].lower() in (".heic", ".heif", ".jpg", ".jpeg")}
                    for fn in sorted(fns):
                        if fn.startswith("."):
                            continue
                        ext = os.path.splitext(fn)[1].lower()
                        if ext not in MEDIA_EXT:
                            continue
                        p = os.path.join(dp, fn)
                        try:
                            size = os.path.getsize(p)
                        except OSError:
                            continue
                        if size == 0:
                            continue
                        rel = os.path.relpath(p, root)
                        if nfc(p) in known or nfc(f"./{s['label']}/{rel}") in skipped:
                            continue
                        if skip_live and ext in (".mov", ".mp4") and os.path.splitext(fn)[0].lower() in stems:
                            continue   # відеочастина Live Photo
                        known.add(nfc(p))
                        rows.append(f"./{s['label']}/{rel}\t{p}\t{size}\tdisk")
                        SCAN["files"] += 1; SCAN["bytes"] += size
                        SCAN["videos" if ext in VIDEO_EXT else "photos"] += 1
            tmp = WORK + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                f.write("\n".join(rows) + ("\n" if rows else ""))
            os.replace(tmp, WORK)
            new = SCAN["files"]
            tot = {"files": 0, "bytes": 0, "photos": 0, "videos": 0}
            for r in rows:
                f = r.split("\t")
                tot["files"] += 1; tot["bytes"] += int(f[2])
                tot["videos" if os.path.splitext(f[1])[1].lower() in VIDEO_EXT else "photos"] += 1
            SCAN.update(tot)
            SCAN.update(msg=f"Нових файлів: {new}." if new else "Нових файлів немає.", at=time.time())
            log(f"Сканування: нових {new} файлів ({SCAN['bytes'] / 1e9:.1f} ГБ) у {len(c['sources'])} папках.")
        except Exception as e:
            SCAN["msg"] = f"Помилка сканування: {e}"
        finally:
            SCAN["busy"] = False
    threading.Thread(target=job, daemon=True).start()


# ---------- бекап ----------
ENGINE = {"want": False, "proc": None, "thermal": None, "thread": None, "since": None}


def engine_pids():
    """run.py цієї програми, навіть запущений попереднім сервером (після його перезапуску)."""
    return plat.find_procs(os.path.join(HERE, "run.py"), literal=True)


def is_running():
    p = ENGINE["proc"]
    return bool(ENGINE["want"] or (p and p.poll() is None) or engine_pids())


def _env():
    e = dict(os.environ, PB_STATE=STATE, PB_ADB=find_adb() or "adb", PYTHONUNBUFFERED="1")
    return e


HANG_MIN = 40   # стільки хвилин без жодного запису в журнал і без «живого» сигналу = рушій завис


def _last_sign():
    t = 0
    for f in (LOG, os.path.join(STATE, "heartbeat")):
        try:
            t = max(t, os.path.getmtime(f))
        except OSError:
            pass
    return t


def _wait_alive(proc):
    """Чекає завершення run.py; якщо він завис (довго мовчить) — зупиняє його, щоб сторож запустив наново."""
    started = time.time()
    while True:
        try:
            return proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            pass
        if not ENGINE["want"]:
            continue
        quiet = time.time() - max(_last_sign(), started)
        if quiet > HANG_MIN * 60:
            log(f"Бекап не подавав ознак життя {HANG_MIN} хв — схоже, завис. Перезапускаю.")
            pids = set(engine_pids()) | {proc.pid}
            for pid in pids:
                plat.interrupt(pid)
            try:
                return proc.wait(timeout=60)
            except subprocess.TimeoutExpired:
                for pid in set(engine_pids()) | {proc.pid}:
                    plat.terminate(pid)
                try:
                    return proc.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    return proc.wait()


def _supervisor():
    """Тримає бекап увімкненим: якщо run.py завершився — перезапускає через 60 с. Mac не засинає."""
    # бекап, запущений попереднім сервером, підхоплюємо: чекаємо, поки він сам завершиться
    while ENGINE["want"] and engine_pids():
        time.sleep(5)
    while ENGINE["want"]:
        ENGINE["proc"] = subprocess.Popen(plat.engine_cmd(sys.executable, os.path.join(HERE, "run.py")),
                                          cwd=STATE, env=_env(), stdout=subprocess.DEVNULL,
                                          stderr=open(os.path.join(STATE, "engine_err.txt"), "a"), **plat.engine_popen_kw())
        code = _wait_alive(ENGINE["proc"])
        if not ENGINE["want"]:
            break
        try:
            tail = open(LOG, encoding="utf-8").read()[-400:]
        except Exception:
            tail = ""
        if "Готово: усі файли оброблено" in tail:
            log("Бекап завершено.")
            ENGINE["want"] = False
            break
        log(f"run.py завершився (код {code}), перезапуск через 60 с...")
        for _ in range(60):
            if not ENGINE["want"]:
                break
            time.sleep(1)
    _stop_thermal()


def _start_thermal():
    ENGINE["thermal"] = plat.popen([sys.executable, os.path.join(HERE, "thermal_log.py")], env=_env(),
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _stop_thermal():
    t = ENGINE.get("thermal")
    if t and t.poll() is None:
        t.terminate()
    ENGINE["thermal"] = None


def start():
    if not os.path.exists(WORK):
        return "Спершу додайте папки і натисніть «Сканувати»."
    if not find_adb():
        return "Спершу встановіть ADB."
    import wifiadb
    if phone_state().get("state") != "device" and not wifiadb.enabled(STATE):
        return "Телефон не підключено або не дозволено налагодження USB."
    if is_running():
        return "Бекап уже працює."
    ENGINE.update(want=True, since=time.time())
    _start_thermal()
    ENGINE["thread"] = threading.Thread(target=_supervisor, daemon=True)
    ENGINE["thread"].start()
    return None


WORK_LOCK = threading.Lock()


TEMP = os.path.join(os.path.expanduser("~"), "Documents", "Pixel Backup — тимчасово")


def phone_dest(kind):
    """Куди складати копії з телефона: тимчасова папка в «Документах»; після вивантаження файли звідти прибираються."""
    return os.path.join(TEMP, "iPhone" if kind == "iphone" else "Android")


def cleanup_temp():
    """Видаляє з тимчасової папки копії, які вже вивантажено в Google Фото (є в done.txt). Лише файли всередині TEMP."""
    root = os.path.realpath(TEMP) + os.sep
    try:
        done = {l.rstrip("\n") for l in open(os.path.join(STATE, "done.txt"), encoding="utf-8")}
    except OSError:
        return 0
    n = b = 0
    with WORK_LOCK:
        try:
            rows = [l.rstrip("\n").split("\t") for l in open(WORK, encoding="utf-8")]
        except OSError:
            rows = []
    for r in rows:
        if len(r) < 2 or r[0] not in done or not (r[0].startswith("./@iphone/") or r[0].startswith("./@android/")):
            continue
        fp = os.path.realpath(r[1])
        if not fp.startswith(root) or not os.path.isfile(fp):
            continue
        try:
            b += os.path.getsize(fp); os.remove(fp); n += 1
        except OSError:
            continue
        d = os.path.dirname(fp)
        while d.startswith(root) and d + os.sep != root:
            try:
                os.rmdir(d)   # лише порожні папки
            except OSError:
                break
            d = os.path.dirname(d)
    if n:
        log(f"Тимчасова папка: прибрано {n} вже вивантажених файлів ({b / 1e9:.1f} ГБ).")
        left = sum(len([f for f in fs if not f.endswith(".part") and not f.startswith(".")]) for _, _, fs in os.walk(TEMP))
        if left:
            event(f"У Google Фото ще {n} файлів з телефона", f"Залишилось вивантажити: {left}. Копії вже прибрано з Mac.")
        else:
            event("Усе з телефона — у Google Фото", f"Вивантажено і прибрано з Mac: {n} файлів, {b / 1e9:.1f} ГБ.")
    return n


def _cleanup_loop():
    while True:
        try:
            cleanup_temp()
        except Exception:
            pass
        time.sleep(300)


EVENTS = []          # [{id, t, title, body}] — програма показує їх як сповіщення macOS


def event(title, body=""):
    EVENTS.append({"id": f"{time.time():.3f}", "t": time.time(), "title": title, "body": body})
    del EVENTS[:-20]


def phone_kind(c=None):
    c = c or load_cfg()
    k = c.get("phone_kind")
    if k in ("iphone", "android"):
        return k
    return "android" if (c.get("android") or {}).get("on") and not (c.get("iphone") or {}).get("on") else "iphone"


_PQ = {"sig": None, "n": 0}


def phone_pending():
    """Скільки файлів з телефона (iPhone/Android) ще не вивантажено в Google Фото."""
    try:
        sig = (os.stat(WORK).st_mtime, os.stat(os.path.join(STATE, "done.txt")).st_mtime)
    except OSError:
        return 0
    if sig != _PQ["sig"]:
        keys = set()
        with open(WORK, encoding="utf-8") as f:
            for l in f:
                if l.startswith(("./@iphone/", "./@android/")):
                    keys.add(l.split("\t", 1)[0])
        if keys:
            with open(os.path.join(STATE, "done.txt"), encoding="utf-8") as f:
                for l in f:
                    keys.discard(l.rstrip("\n"))
        _PQ.update(sig=sig, n=len(keys))
    return _PQ["n"]


def phone_sync():
    """Короткий стан копіювання з телефона — для меню у верхній панелі і сторінок."""
    c = load_cfg(); k = phone_kind(c)
    on = bool((c.get(k) or {}).get("on"))
    if not on:
        return None
    m = __import__(k).ST
    name = "iPhone" if k == "iphone" else "Android"
    if m.get("busy") and m.get("bytes"):
        txt = f"{name}: копіюю {(m.get('copied') or 0) / 1e9:.1f} з {m['bytes'] / 1e9:.1f} ГБ"
    elif m.get("busy"):
        txt = f"{name}: перевіряю…"
    elif m.get("failed"):
        txt = f"{name}: немає зв’язку, повторю за 2 хв"
    elif m.get("at"):
        txt = f"{name}: усе скопійовано · {time.strftime('%H:%M', time.localtime(m['at']))}"
    else:
        txt = f"{name}: чекає першої перевірки"
    left = phone_pending()
    return {"kind": k, "name": name, "copy": txt.split(": ", 1)[-1], "text": txt, "busy": bool(m.get("busy")), "waiting": left,
            "frac": (m.get("copied") or 0) / m["bytes"] if m.get("busy") and m.get("bytes") else None}


def _watch_phones():
    """Після кожної перевірки телефона — сповіщення, якщо скопійовано нове."""
    import iphone, android
    was = {"iphone": False, "android": False}
    while True:
        for k, m in (("iphone", iphone.ST), ("android", android.ST)):
            if was[k] and not m.get("busy") and (m.get("new") or 0) > 0:
                name = "iPhone" if k == "iphone" else (m.get("device") or "Android")
                event(f"З {name} скопійовано {m['new']} нових файлів",
                      "Вони вже в черзі на Google Фото. Після вивантаження копії приберуться з Mac.")
            was[k] = bool(m.get("busy"))
        time.sleep(5)


def _prio_temp():
    """Файли з телефона йдуть у Google Фото першими: тимчасова папка — у списку пріоритетних."""
    p = os.path.join(STATE, "priority.txt")
    try:
        have = [l.rstrip("\n") for l in open(p, encoding="utf-8")]
    except OSError:
        have = []
    if TEMP not in have:
        with open(p, "w", encoding="utf-8") as f:
            f.write("\n".join([TEMP] + [l for l in have if l.strip()]) + "\n")


def android_new(rows):
    phone_new(rows, "android")


def iphone_new(rows):
    phone_new(rows, "iphone")


def phone_new(rows, origin):
    _prio_temp()
    """Файли, скопійовані з iPhone, — у чергу (work.tsv), без повного сканування. Ключі ./@iphone/…"""
    if not rows:
        return
    t = 0
    while SCAN["busy"] and t < 600:
        time.sleep(2); t += 2
    with WORK_LOCK:
        have = set()
        if os.path.exists(WORK):
            with open(WORK, encoding="utf-8") as f:
                have = {l.split("\t", 1)[0] for l in f}
        add = [r for r in rows if r[0] not in have]
        if not add:
            return
        with open(WORK, "a", encoding="utf-8") as f:
            for k, p, size in add:
                f.write(f"{k}\t{p}\t{size}\t{origin}\n")
    log(f"{'iPhone' if origin == 'iphone' else 'Android'}: у чергу додано {len(add)} файлів.")


def adopt():
    """Після перезапуску сервера: якщо бекап уже йде — знову стежимо за ним (і лог температури)."""
    import iphone
    if not IPH_LOOP:
        IPH_LOOP.append(1)
        iphone.start_loop(load_cfg, STATE, log, iphone_new)
        import android
        android.start_loop(load_cfg, STATE, log, android_new)
        threading.Thread(target=_cleanup_loop, daemon=True).start()
        threading.Thread(target=_watch_phones, daemon=True).start()
    if engine_pids() and not ENGINE["want"]:
        ENGINE.update(want=True, since=time.time())
        if not plat.find_procs(os.path.join(HERE, "thermal_log"), literal=True):
            _start_thermal()
        ENGINE["thread"] = threading.Thread(target=_supervisor, daemon=True)
        ENGINE["thread"].start()
        log("Сервер перезапущено — бекап, що вже йде, підхоплено.")


def stop():
    ENGINE["want"] = False
    # run.py зупиняється акуратно (Ctrl-C), наступного разу продовжить з місця
    pids = set(engine_pids())
    p = ENGINE["proc"]
    if p and p.poll() is None:
        pids.add(p.pid)
    for pid in pids:
        plat.interrupt(pid)
    for _ in range(60):
        if not engine_pids():
            break
        time.sleep(0.5)
    for pid in engine_pids():
        plat.terminate(pid)
    _stop_thermal()
    plat.kill_procs(os.path.join(HERE, "thermal_log"), literal=True)
    # копіювання на телефон, яке рушій запустив і не встиг дочекатись, — теж зупинити,
    # інакше воно йде паралельно з новим і забирає швидкість
    adb_path = find_adb()
    if adb_path:   # лише копіювання цієї програми (її adb), а не інших копій програми на цьому комп'ютері
        import re as _re
        plat.kill_procs(_re.escape(adb_path) + r" push .* /sdcard/NASstage/")
    # незавершена частина на телефоні: прибрати одразу, щоб не займала місце (після старту вона перекопіюється)
    try:
        import wifiadb
        adb = find_adb()
        serial, _ = wifiadb.pick(adb, STATE, manage=False) if adb else (None, None)
        if serial:
            plat.run([adb, "-s", serial, "shell", "rm", "-rf", "/sdcard/NASstage"], capture_output=True, timeout=30)
    except Exception:
        pass


def setup_state():
    c = load_cfg()
    srcs = [dict(s, ok=os.path.isdir(s["path"])) for s in c["sources"]]
    return {"sources": srcs, "scan": SCAN, "adb_job": ADB_JOB, "phone": phone_state(),
            "work": os.path.exists(WORK), "running": is_running(), "state_dir": STATE,
            "iphone": _iphone_state(c), "android": _android_state(c), "temp": TEMP, "phone_kind": phone_kind(c), "phone_sync": phone_sync(), "lan_url": lan_url(), "lan_qr": _lan_qr(),
            "theme": c.get("theme", "apple")}


def _lan_qr():
    u = lan_url()
    if not u:
        return None
    try:
        import qr
        return qr.svg(u, px=4)
    except Exception:
        return None


def lan_url():
    """Адреса сторінки прогресу для телефона в домашній мережі (лише перегляд)."""
    import socket
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        ip = s.getsockname()[0]
        s.close()
        return f"http://{ip}:{os.environ.get('PB_LAN_PORT', '8778')}" if not ip.startswith("127.") else None
    except OSError:
        return None


_CL = {}


def iphone_cleanup(c=None):
    import iphone
    m = []
    for n in ("done.txt", "uncertain.txt", "work.tsv", "iphone_index.json"):
        try:
            m.append(os.path.getmtime(os.path.join(STATE, n)))
        except OSError:
            m.append(0)
    if _CL.get("m") != m:
        _CL.update(m=m, r=_iphone_cleanup())
    return _CL["r"]


def _iphone_cleanup(c=None):
    """Що можна видалити з iPhone: фото й відео, які програма забрала з телефона (DCIM) і які вже точно
    в Google Фото (done.txt, не в uncertain.txt). Ключ для Команди на iPhone: «K:ІМ'Я#РРРРММДДггххсс».
    Live Photo — один запис (фото); його відео видаляється разом з ним. Фото з iCloud (не з DCIM) сюди не потрапляють."""
    import iphone
    def rd(n):
        try:
            return {l.rstrip("\n") for l in open(os.path.join(STATE, n), encoding="utf-8")}
        except OSError:
            return set()
    done, unc = rd("done.txt"), rd("uncertain.txt")
    ok_twin = set()          # (назва, розмір) файлів з інших папок, які вже вивантажено — для статусу «уже є в бекапі»
    try:
        with open(WORK, encoding="utf-8") as f:
            for l in f:
                r = l.rstrip("\n").split("\t")
                if len(r) >= 3 and r[0] in done and r[0] not in unc and r[2].isdigit():
                    ok_twin.add((os.path.basename(r[1]).lower(), int(r[2])))
    except OSError:
        pass
    orig = {}                # (папка, назва на iPhone) → оригінальна назва файлу (так її бачать «Команди»)
    try:
        import sqlite3
        con = sqlite3.connect("file:" + os.path.join(STATE, "iphone_photos_db", "Photos.sqlite") + "?mode=ro", uri=True)
        for dd, fn, of in con.execute("select a.ZDIRECTORY, a.ZFILENAME, b.ZORIGINALFILENAME from ZASSET a "
                                      "join ZADDITIONALASSETATTRIBUTES b on b.ZASSET = a.Z_PK where a.ZDIRECTORY like 'DCIM/%'"):
            if fn and of:
                orig[(dd.split("/")[-1].upper(), fn.upper())] = of
    except Exception:
        pass
    groups = {}              # (папка, назва без розширення) → записи (фото + відео Live Photo)
    for e in iphone.load_index(STATE):
        groups.setdefault((e["dir"], os.path.splitext(e["name"])[0].upper()), []).append(e)
    keys, size, n = [], 0, 0
    for (d, stem), es in groups.items():
        safe = True
        for e in es:
            k = f"./@iphone/{e['dir']}/{e['name']}"
            if e["status"] == "copied":
                safe = safe and k in done and k not in unc
            elif e["status"] == "dup":
                safe = safe and (e["name"].lower(), e["size"]) in ok_twin
            elif e["status"] == "live":
                pass         # відео Live Photo: користувач вирішив його не бекапити; видаляється разом з фото
            else:
                safe = False  # нове / вимкнений місяць — ще не в Google Фото
        main = [e for e in es if e["status"] != "live"]
        if not safe or not main or not main[0].get("mtime"):
            continue
        dt = time.strftime('%Y%m%d%H%M%S', time.localtime(int(main[0]['mtime'])))
        # формат рядка: K:НАЗВА#ДАТА — Команда шукає рядок цілком (^…$); без «K:» нічого не збігається
        names = {stem, main[0]["name"].upper()}          # «Команди» можуть дати назву з розширенням або без
        o = orig.get((d.upper(), main[0]["name"].upper()))
        if o:                                            # …а для імпортованих фото — оригінальну назву (DSC_0148)
            names |= {o.upper(), os.path.splitext(o)[0].upper()}
        keys.append((int(main[0]["mtime"]), sum(e["size"] for e in es)) + tuple(f"K:{x}#{dt}#" for x in sorted(names)))
    return {"items": sorted(keys)}


CLEAN_WIN = 400   # стільки фото з бібліотеки iPhone Команда перебирає за один запуск (більше — iOS її зупиняє)


def _library_dates():
    """Дати зйомки всіх фото й відео в бібліотеці iPhone (з копії бази «Фото», яку програма бере при синхронізації)."""
    import sqlite3
    try:
        con = sqlite3.connect("file:" + os.path.join(STATE, "iphone_photos_db", "Photos.sqlite") + "?mode=ro", uri=True)
        return sorted(r[0] + 978307200 for r in con.execute("select ZDATECREATED from ZASSET where ZTRASHEDSTATE=0 and ZDATECREATED is not null"))
    except Exception:
        return []


def cleanup_windows(keep_days=0):
    """Порції за датою: [(від, до, [елементи])], у кожній — не більше CLEAN_WIN фото бібліотеки."""
    import bisect
    cut = time.time() - keep_days * 86400 if keep_days else None
    its = [i for i in iphone_cleanup()["items"] if cut is None or i[0] < cut]
    lib = _library_dates()
    wins, cur = [], []
    for it in its:
        if cur and lib:
            n = bisect.bisect_right(lib, it[0] + 1) - bisect.bisect_left(lib, cur[0][0] - 1)
            if n > CLEAN_WIN:
                wins.append(cur); cur = []
        cur.append(it)
    if cur:
        wins.append(cur)
    return [(w[0][0] - 1, w[-1][0] + 1, w) for w in wins]


def cleanup_pick(keep_days=0):
    """(кількість, байти, рядки) того, що можна видалити; keep_days — лишити зняте за останні N днів."""
    cut = time.time() - keep_days * 86400 if keep_days else None
    its = [i for i in iphone_cleanup()["items"] if cut is None or i[0] < cut]
    return len(its), sum(i[1] for i in its), [k for i in its for k in i[2:]]


def cleanup_shortcut_file():
    """Підписаний файл Команди «Почистити iPhone після бекапу» під адресу цього Mac у домашній мережі."""
    u = lan_url()
    if not u:
        return None
    dest = os.path.join(STATE, "Очистити iPhone.shortcut")
    tag = dest + ".url"
    try:
        if os.path.exists(dest) and open(tag, encoding="utf-8").read() == u:
            return dest
    except OSError:
        pass
    import cleanup_shortcut
    if not cleanup_shortcut.build(u + "/api/iphone/cleanup.txt", dest):
        return None
    with open(tag, "w", encoding="utf-8") as f:
        f.write(u)
    return dest


def _android_state(c):
    import android
    ac = c.get("android") or {}
    return dict(android.ST, on=bool(ac.get("on")), dest=ac.get("dest") or "", skip_dups=ac.get("skip_dups", True),
                skip_live=(c.get("iphone") or {}).get("skip_live", True))


def _iphone_state(c):
    import iphone
    ic = c.get("iphone") or {}
    months = {}
    for e in iphone.load_index(STATE):
        m = months.setdefault(e["month"], {"month": e["month"], "n": 0, "bytes": 0})
        m["n"] += 1; m["bytes"] += e["size"]
        m[e["status"]] = m.get(e["status"], 0) + 1
    ex = set(ic.get("exclude_months") or [])
    ml = sorted(months.values(), key=lambda m: m["month"], reverse=True)
    for m in ml:
        m["off_month"] = m["month"] in ex
    idx = iphone.load_index(STATE)
    if idx and not iphone.ST.get("counts"):   # одразу після запуску — цифри з минулої перевірки, не порожньо
        iphone.ST.update(files=len(idx), total_bytes=sum(e["size"] for e in idx), counts=iphone._counts(idx))
    return dict(iphone.ST, available=iphone.available(), months=ml,
                **{k: v for k, v in ic.items() if k != "exclude_files"})


def _iphone_skip_sync(ic):
    """Вимкнені місяці: уже скопійовані файли з них не вивантажувати (user_skipped.txt, лише ключі ./@iphone/)."""
    import iphone
    ex = set(ic.get("exclude_months") or [])
    keys = {f"./@iphone/{e['dir']}/{os.path.basename(e['path'])}" for e in iphone.load_index(STATE) if e["month"] in ex}
    p = os.path.join(STATE, "user_skipped.txt")
    lines = []
    if os.path.exists(p):
        lines = [l.rstrip("\n") for l in open(p, encoding="utf-8") if l.strip() and not l.startswith("./@iphone/")]
    lines += sorted(keys)
    with open(p + ".tmp", "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + ("\n" if lines else ""))
    os.replace(p + ".tmp", p)


def iphone_export():
    import iphone
    names = {"new": "нове — ще не скопійовано", "copied": "скопійовано на диск (у черзі / вивантажено)",
             "dup": "уже є в бекапі (не копіюється)", "live": "відео Live Photo (пропущено)", "off": "вимкнено вами"}
    idx = iphone.load_index(STATE)
    if not idx:
        return None
    path = os.path.expanduser(time.strftime("~/Downloads/Pixel Backup — iPhone %Y-%m-%d %H%M.txt"))
    with open(path, "x", encoding="utf-8") as f:
        f.write("Місяць\tФайл\tРозмір, МБ\tСтан\n")
        for e in sorted(idx, key=lambda e: (e["month"], e["name"])):
            f.write(f"{e['month']}\t{e['dir']}/{e['name']}\t{e['size'] / 1e6:.1f}\t{names.get(e['status'], e['status'])}\n")
    plat.reveal(path)
    return path


def handle_post(path, data):
    """API для сторінки налаштувань. Повертає (код, dict)."""
    if path == "/api/pick":
        p = pick_folder()
        if p:
            err = add_source(p)
            return 200, {"ok": not err, "msg": err or f"Додано: {p}"}
        return 200, {"ok": False, "msg": ""}
    if path == "/api/remove":
        remove_source(data.get("path", "")); return 200, {"ok": True}
    if path == "/api/scan":
        scan_sources(); return 200, {"ok": True}
    if path == "/api/install-adb":
        install_adb(); return 200, {"ok": True}
    if path == "/api/start":
        err = start(); return 200, {"ok": not err, "msg": err or "Бекап запущено."}
    if path == "/api/stop":
        stop(); return 200, {"ok": True, "msg": "Бекап зупинено."}
    if path == "/api/fill":
        f = os.path.join(STATE, "fill_phone")
        if data.get("on", True):
            open(f, "w").write(str(int(time.time())))
            log("Режим «Заповнити телефон» увімкнено: частини йдуть на телефон без очікування, поки є місце.")
        else:
            try:
                os.remove(f)
            except OSError:
                pass
            log("Режим «Заповнити телефон» вимкнено.")
        return 200, {"ok": True, "on": os.path.exists(f)}
    if path == "/api/files/export":
        import files
        try:
            out, n = files.export(STATE, data.get("path") or "/")
            return 200, {"ok": True, "count": n, "name": os.path.basename(out)}
        except Exception as e:   # noqa: BLE001
            return 200, {"ok": False, "msg": str(e)}
    if path == "/api/files/skip":
        import files
        p = data.get("path") or ""
        if not p.startswith("/"):
            return 400, {"ok": False}
        n = files.set_skip(STATE, p, bool(data.get("on", True)))
        log(f"Папку {'прибрано з бекапу' if data.get('on', True) else 'повернуто в бекап'}: {p} ({n} файлів). Файли на диску не змінювались.")
        return 200, {"ok": True, "count": n}
    if path == "/api/files/priority":
        import files
        p = data.get("path") or ""
        if not p.startswith("/") and p != "@photos":
            return 400, {"ok": False}
        return 200, {"ok": True, "priority": files.set_priority(STATE, p, bool(data.get("on", True)))}
    if path == "/api/restart":
        # перезапуск рушія: зупинка + старт; бекап продовжиться з місця зупинки
        def job():
            log("Перезапуск бекапу на прохання користувача.")
            stop()
            # чекаємо, поки старий рушій справді завершиться (до 90 с), інакше start() вважає, що бекап іде
            for _ in range(45):
                if not engine_pids():
                    break
                time.sleep(2)
            time.sleep(1)
            err = start()
            if err and "вже працює" in err:
                time.sleep(10); err = start()
            if err:
                log("Перезапуск: " + err)
        threading.Thread(target=job, daemon=True).start()
        return 200, {"ok": True, "msg": "Перезапускаю — бекап продовжиться з того ж місця."}
    if path == "/api/iphone/restart":
        import iphone
        iphone.restart(); return 200, {"ok": True}
    if path == "/api/files/dates_check":
        import files
        files.dates_check(STATE, log); return 200, {"ok": True}
    if path == "/api/iphone":
        import iphone
        c = load_cfg(); ic = c.get("iphone") or {}
        if "on" in data:
            ic["on"] = bool(data["on"])
        for k in ("skip_live", "skip_dups"):
            if k in data:
                ic[k] = bool(data[k])
        if "skip_live" in data:      # діє на всі папки: те, що вже в черзі, теж пропускаємо / повертаємо
            import files
            n = files.set_live_skip(STATE, bool(data["skip_live"]))
            log(f"Відео живих фото: {'пропускаю' if data['skip_live'] else 'вивантажую'} ({n} у списку).")
        if "month" in data:      # {"month": "2024-05", "include": false}
            ex = set(ic.get("exclude_months") or [])
            (ex.discard if data.get("include") else ex.add)(str(data["month"]))
            ic["exclude_months"] = sorted(ex)
            _iphone_skip_sync(ic)
        if data.get("pick"):
            p = pick_folder()
            if not p:
                return 200, {"ok": False, "msg": ""}
            ic["dest"] = p
        if ic.get("on") and not ic.get("dest"):
            ic["dest"] = phone_dest("iphone")
        c["iphone"] = ic; save_cfg(c)
        if ic.get("on"):
            iphone.restart()      # нові умови — одразу перелічити файли наново
        return 200, {"ok": True}
    if path == "/api/phone":
        c = load_cfg(); k = data.get("kind")
        if k in ("iphone", "android"):
            old = phone_kind(c)
            if k != old:
                was_on = bool((c.get(old) or {}).get("on"))
                c.setdefault(old, {})["on"] = False
                if was_on:
                    c.setdefault(k, {})["on"] = True
                    c[k].setdefault("dest", phone_dest(k))
            c["phone_kind"] = k; save_cfg(c)
            if (c.get(k) or {}).get("on"):
                __import__(k).restart()
        return 200, {"ok": True}
    if path == "/api/android":
        import android
        c = load_cfg(); ac = c.get("android") or {}
        if "on" in data:
            ac["on"] = bool(data["on"])
        if "skip_dups" in data:
            ac["skip_dups"] = bool(data["skip_dups"])
        if "skip_live" in data:
            ic = c.get("iphone") or {}; ic["skip_live"] = bool(data["skip_live"]); c["iphone"] = ic
        if data.get("pick"):
            p = pick_folder()
            if not p:
                return 200, {"ok": False, "msg": ""}
            ac["dest"] = p
        if ac.get("on") and not ac.get("dest"):
            ac["dest"] = phone_dest("android")
        c["android"] = ac; save_cfg(c)
        if ac.get("on"):
            android.restart()
        return 200, {"ok": True}
    if path == "/api/android/sync":
        import android
        android.sync_now(); return 200, {"ok": True}
    if path == "/api/android/restart":
        import android
        android.restart(); return 200, {"ok": True}
    if path == "/api/iphone/export":
        p = iphone_export()
        return 200, {"ok": bool(p), "msg": ("Збережено в «Завантаження»: " + os.path.basename(p)) if p else "Список ще не готовий — спершу перевірте iPhone."}
    if path == "/api/iphone/sync":
        import iphone
        iphone.sync_now(); return 200, {"ok": True}
    if path == "/api/iphone/install":
        import iphone
        iphone.install(log); return 200, {"ok": True}
    if path == "/api/wifi":
        c = load_cfg(); c["wifi_adb"] = bool(data.get("on")); save_cfg(c)
        return 200, {"ok": True}
    if path == "/api/theme":
        th = data.get("theme") or ("apple" if data.get("apple") else "classic")
        if th not in ("apple", "minimal", "classic"):
            return 400, {"ok": False}
        c = load_cfg(); c["theme"] = th; save_cfg(c)
        return 200, {"ok": True}
    if path == "/api/lang":
        l = str(data.get("lang", ""))
        if l not in LANGS:
            return 400, {"ok": False, "msg": "unknown language"}
        c = load_cfg(); c["lang"] = l; save_cfg(c)
        return 200, {"ok": True}
    if path == "/api/quit":
        stop()
        threading.Timer(0.5, lambda: os._exit(0)).start()
        return 200, {"ok": True}
    return 404, {"ok": False}
