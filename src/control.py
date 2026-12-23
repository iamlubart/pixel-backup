"""Керування програмою Pixel Backup: налаштування, сканування папок, ADB, старт і стоп бекапу.

Усе зберігається в ~/Library/Application Support/Pixel Backup (або PB_STATE).
Файли в обраних папках лише читаються — програма їх не змінює і не видаляє.
Видаляються тільки тимчасові копії на телефоні, після того як Google Фото їх вивантажило.
"""
import json, os, re, shutil, signal, subprocess, sys, threading, time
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
    try:                               # повний диск не має валити сервер через рядок журналу
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")
    except OSError:
        pass


def rd(p):
    """Файл стану на читання: пошкоджений рядок не має валити сторінку чи сканування."""
    return open(p, encoding="utf-8", errors="replace")


def versioned(key, size):
    """Ключ нової версії файлу, який змінився після вивантаження (та сама назва, інший вміст)."""
    b, e = os.path.splitext(key)
    return f"{b}~{size}{e}"


# ---------- налаштування ----------
IPH_LOOP = []
LANGS = ("uk", "en", "pl", "de", "es", "fr", "pt", "it")

CFG_LOCK = threading.RLock()


def load_cfg():
    c = {}
    for p in (CFG, CFG + ".bak"):      # .bak — остання справна копія: зіпсований файл не стирає список папок
        try:
            with open(p, encoding="utf-8") as f:
                c = json.load(f)
            if isinstance(c, dict):
                break
        except FileNotFoundError:
            if p == CFG:               # нова програма (або налаштування скинули) — копію не чіпаємо
                break
        except Exception:
            pass
        c = {}
    if not isinstance(c.get("sources"), list):
        c["sources"] = []
    c.setdefault("sources", [])
    c.setdefault("adb", "")
    return c


def save_cfg(c):
    with CFG_LOCK:
        for p in (CFG, CFG + ".bak"):
            with open(p + ".tmp", "w", encoding="utf-8") as f:
                json.dump(c, f, ensure_ascii=False, indent=2)
                f.flush(); os.fsync(f.fileno())
            os.replace(p + ".tmp", p)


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
            with urllib.request.urlopen(PT_URL, timeout=600, context=plat.https_context()) as r, open(z, "wb") as f:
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
        out = plat.run([adb, "devices", "-l"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15).stdout
    except Exception:
        return {"adb": adb, "state": "error"}
    src = set((load_cfg().get("android") or {}).get("serials") or [])
    lines = [l for l in out.splitlines()[1:] if l.strip() and l.split()[0] not in src]   # без телефонів-джерел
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
                return plat.run([adb, "shell", c], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15).stdout.strip()
            except Exception:
                return ""
        d["model"] = sh("getprop ro.product.model")
        d["android"] = sh("getprop ro.build.version.release")
        d["photos"] = "com.google.android.apps.photos" in sh("pm list packages com.google.android.apps.photos")
        import preflight
        d["tier"] = preflight.tier(d["model"])
    return d


# ---------- вибір папок ----------
def pick_folder():
    return plat.pick_folder("Оберіть папку з фото й відео для бекапу")


def add_source(path):
    c = load_cfg()
    path = os.path.abspath(os.path.expanduser(path))
    if not os.path.isdir(path):
        return "Папку не знайдено"
    if any(plat.fold(s["path"]) == plat.fold(path) for s in c["sources"]):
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


def _build_id():
    """Відбиток файлів програми: змінився — відкриті сторінки перечитують себе самі."""
    import hashlib
    h = hashlib.md5()
    for d in (HERE, os.path.join(HERE, "assets")):
        try:
            for n in sorted(os.listdir(d)):
                if n.endswith((".py", ".html", ".js", ".css", ".json")):
                    h.update(n.encode()); h.update(open(os.path.join(d, n), "rb").read())
        except OSError:
            pass
    return h.hexdigest()[:12]


BUILD = _build_id()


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
    th = load_cfg().get("theme", "classic")   # classic — основний вигляд; apple і minimal лишились від старих версій
    if th in ("apple", "minimal"):
        tag += '<link rel="stylesheet" href="/assets/theme-apple.css">'
    if th == "minimal":
        tag += '<link rel="stylesheet" href="/assets/theme-minimal.css">' 
    tag += '<link rel="icon" href="/assets/logo.png">'      # іконка вікна на Windows
    tag += '<script src="/assets/fixed.js"></script>'   # фіксована розкладка: масштабується, а не розповзається
    html = html.replace("</head>", tag + "</head>", 1)
    return html.encode("utf-8")


SCAN = {"busy": False, "files": 0, "bytes": 0, "photos": 0, "videos": 0, "msg": "", "at": None}


SYS_DIRS = {"System Volume Information", "Thumbs", "lost+found"}   # плюс усе, що починається з . @ # $ (@eaDir, #recycle, $RECYCLE.BIN)


SCAN_LOCK = threading.Lock()


def scan_sources():
    """Складає work.tsv: ключ, повний шлях, розмір, походження. Файли лише читаються."""
    with SCAN_LOCK:                    # два швидкі натискання — одне сканування
        if SCAN["busy"]:
            return
        SCAN["busy"] = True
    c = load_cfg()
    def read_rows(p):
        out = []
        if os.path.exists(p):
            for l in rd(p):
                r = l.rstrip("\n").split("\t")
                if len(r) >= 4 and r[2].isdigit():
                    out.append(r)
        return out
    def job():
        try:
            work()
        except Exception as e:
            SCAN["msg"] = f"Помилка сканування: {e}"
        finally:
            SCAN["busy"] = False

    def work():
        import dates, files
        SCAN.update(busy=True, files=0, bytes=0, photos=0, videos=0, msg="Сканую папки…")
        # Наявний список не губимо: старі рядки лишаються з тими самими ключами (по них ведеться облік
        # вивантаженого), а файли з extra.tsv/takeout.tsv run.py і так додає — їх не дублюємо.
        old = read_rows(WORK)
        other = {r[1] for n in ("extra.tsv", "takeout.tsv") for r in read_rows(os.path.join(STATE, n))}
        import unicodedata
        nfc = lambda x: plat.fold(unicodedata.normalize("NFC", plat.plain(x)))   # «ї» у назвах буває записана двома способами
        rows = [r[:4] for r in old]
        at = {nfc(r[1]): r for r in rows}          # шлях -> останній рядок цього файлу
        known = {nfc(x) for x in other}
        keys = {r[0] for r in rows}
        sent = files._read_keys(os.path.join(STATE, "done.txt"), col0=False) | files._in_work(STATE)
        off, closed, odd, renewed = [], [], 0, 0
        def denied(e):
            if len(closed) < 1000:
                closed.append(getattr(e, "filename", "") or "")
        # файли, які раніше свідомо пропустили (дублікати, відеочастини Live Photo) — не повертати в чергу
        skipped = {nfc(r.split("\t", 1)[0]) for r in (rd(os.path.join(STATE, "skipped.tsv"))
                                                  if os.path.exists(os.path.join(STATE, "skipped.tsv")) else [])}
        skip_live = (c.get("iphone") or {}).get("skip_live", True)
        if True:
            for s in c["sources"]:
                root = s["path"]
                if not os.path.isdir(root):
                    off.append(os.path.basename(root) or root)
                    continue
                for dp, dns, fns in os.walk(plat.lp(root, always=True), onerror=denied):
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
                        p = plat.lp(plat.plain(os.path.join(dp, fn)))
                        try:
                            size = os.path.getsize(p)
                            p.encode("utf-8")
                        except (OSError, UnicodeError):
                            odd += 1
                            continue
                        if size == 0:
                            continue
                        if re.search(r"[\t\r\n]", p):       # у списку файлів ці знаки — роздільники
                            odd += 1
                            continue
                        rel = os.path.relpath(plat.plain(p), root).replace(os.sep, "/")
                        was = at.get(nfc(p))
                        if was:
                            if was[2] != str(size):
                                if was[0] not in sent:      # ще не вивантажували — просто новий розмір
                                    was[2] = str(size)
                                else:                       # під тією ж назвою вже інший файл — це нова версія
                                    k = versioned(f"./{s['label']}/{rel}", size)
                                    if k not in keys:
                                        r = [k, p, str(size), "disk"]
                                        rows.append(r); at[nfc(p)] = r; keys.add(k); renewed += 1
                                        SCAN["files"] += 1; SCAN["bytes"] += size
                            continue
                        if nfc(p) in known or nfc(f"./{s['label']}/{rel}") in skipped:
                            continue
                        if skip_live and ext in (".mov", ".mp4") and os.path.splitext(fn)[0].lower() in stems and dates.is_live_video(p):
                            continue   # відеочастина Live Photo (а не ролик з обкладинкою)
                        k = f"./{s['label']}/{rel}"
                        if k in keys:
                            k = versioned(k, size)
                            if k in keys:
                                continue
                        r = [k, p, str(size), "disk"]
                        rows.append(r); at[nfc(p)] = r; keys.add(k)
                        SCAN["files"] += 1; SCAN["bytes"] += size
                        SCAN["videos" if ext in VIDEO_EXT else "photos"] += 1
            with WORK_LOCK:                # поки сканували, у чергу могли додатись файли з телефона
                rows += [r[:4] for r in read_rows(WORK) if r[0] not in keys]
                tmp = WORK + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    f.write("".join("\t".join(r) + "\n" for r in rows))
                os.replace(tmp, WORK)
            new = SCAN["files"]
            tot = {"files": 0, "bytes": 0, "photos": 0, "videos": 0}
            for f in rows:
                tot["files"] += 1; tot["bytes"] += int(f[2])
                tot["videos" if os.path.splitext(f[1])[1].lower() in VIDEO_EXT else "photos"] += 1
            SCAN.update(tot)
            msg = [f"Нових файлів: {new}." if new else "Нових файлів немає."]
            if renewed:
                msg.append(f"З них змінених після бекапу: {renewed}.")
            if off:
                msg.append(f"Папка недоступна: {', '.join(off)}.")
            if closed:
                msg.append(f"Немає доступу до папок: {len(closed)}.")
                log("Немає доступу: " + "; ".join(closed[:10]))
            if odd:
                msg.append(f"Не взято через знаки в назві: {odd}. Перейменуйте ці файли.")
            SCAN.update(msg=" ".join(msg), at=time.time())
            log(f"Сканування: нових {new} файлів ({SCAN['bytes'] / 1e9:.1f} ГБ) у {len(c['sources'])} папках.")
    threading.Thread(target=job, daemon=True).start()


# ---------- бекап ----------
ENGINE = {"want": False, "proc": None, "thermal": None, "thread": None, "since": None, "gen": 0}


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
    started = seen = time.time()
    while True:
        try:
            return proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            pass
        now = time.time()
        if now - seen > 120:      # комп’ютер спав — сон не рахуємо як зависання
            started = now
        seen = now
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


def _supervisor(gen=0):
    """Тримає бекап увімкненим: якщо run.py завершився — перезапускає через 60 с. Mac не засинає.
    gen — номер запуску: після «Перезапустити» старий наглядач бачить новий номер і виходить, а не запускає другу копію."""
    mine = lambda: ENGINE["want"] and ENGINE["gen"] == gen
    # бекап, запущений попереднім сервером, підхоплюємо: чекаємо, поки він сам завершиться
    while ENGINE["want"] and engine_pids():
        time.sleep(5)
    while mine():
        ENGINE["proc"] = subprocess.Popen(plat.engine_cmd(sys.executable, os.path.join(HERE, "run.py")),
                                          cwd=STATE, env=_env(), stdout=subprocess.DEVNULL,
                                          stderr=open(os.path.join(STATE, "engine_err.txt"), "a"), **plat.engine_popen_kw())
        code = _wait_alive(ENGINE["proc"])
        if not mine():
            break
        try:
            with open(LOG, "rb") as f:
                f.seek(max(0, os.path.getsize(LOG) - 1500))
                tail = f.read().decode("utf-8", "ignore")[-400:]
        except Exception:
            tail = ""
        if "Готово: усі файли оброблено" in tail:
            log("Бекап завершено.")
            ENGINE["want"] = False
            break
        # лишились тільки файли, які зараз не беруться (не влізають, зникли): не смикаємо телефон щохвилини
        idle = "Черга пройдена" in tail
        if not idle:
            log(f"run.py завершився (код {code}), перезапуск через 60 с...")
        mark = lambda: os.path.getmtime(WORK) if os.path.exists(WORK) else 0
        m0 = mark()
        for _ in range(1800 if idle else 60):
            if not mine() or idle and mark() != m0:
                break
            time.sleep(1)
    if ENGINE["gen"] == gen:
        _stop_thermal()


def _start_thermal():
    ENGINE["thermal"] = plat.popen([sys.executable, os.path.join(HERE, "thermal_log.py")], env=_env(),
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _stop_thermal():
    t = ENGINE.get("thermal")
    if t and t.poll() is None:
        t.terminate()
    ENGINE["thermal"] = None


PF = {"busy": False}


def preflight_run(force=False, accept=False):
    """Перевірка Pixel (preflight.py). Повертає список перевірок; [] — телефона зараз немає на зв'язку."""
    import preflight, wifiadb
    adb = find_adb()
    serial, _ = wifiadb.pick(adb, STATE, manage=False) if adb else (None, None)
    if not serial:
        return []
    PF["busy"] = True
    try:
        return preflight.run(STATE, adb, serial, force, accept)
    except Exception as e:   # noqa: BLE001 — збій самої перевірки не має зупиняти бекап
        log(f"Перевірка телефона не вдалась: {e}")
        return []
    finally:
        PF["busy"] = False


START_LOCK = threading.Lock()


def start(check=True, accept=False):
    with START_LOCK:
        return _start(check, accept)


def _start(check, accept):
    if not os.path.exists(WORK):
        return "Спершу додайте папки і натисніть «Сканувати»."
    if not find_adb():
        return "Спершу встановіть ADB."
    import wifiadb
    if phone_state().get("state") != "device" and not wifiadb.enabled(STATE):
        return "Телефон не підключено або не дозволено налагодження USB."
    if is_running():
        return "Бекап уже працює."
    if check:
        import preflight
        bad = preflight.blocked(preflight_run(accept=accept))
        if bad and not accept:
            log("Бекап не запущено: " + "; ".join(c["title"] for c in bad) + ".")
            return "\n".join(x for c in bad for x in (c["title"], c["hint"]))
        if is_running():                 # поки перевіряли, бекап уже запустили
            return "Бекап уже працює."
    ENGINE.update(want=True, since=time.time(), gen=ENGINE["gen"] + 1)
    _start_thermal()
    ENGINE["thread"] = threading.Thread(target=_supervisor, args=(ENGINE["gen"],), daemon=True)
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
        done = {l.rstrip("\n") for l in rd(os.path.join(STATE, "done.txt"))}
    except OSError:
        return 0
    n = b = 0
    with WORK_LOCK:
        try:
            rows = [l.rstrip("\n").split("\t") for l in rd(WORK)]
        except OSError:
            rows = []
    wait = {r[1] for r in rows if len(r) > 1 and r[0] not in done}      # за цим шляхом лежить ще не вивантажене
    for r in rows:
        if len(r) < 2 or r[0] not in done or not (r[0].startswith("./@iphone/") or r[0].startswith("./@android/")):
            continue
        fp = os.path.realpath(r[1])
        if not fp.startswith(root) or not os.path.isfile(fp) or r[1] in wait:
            continue
        try:
            if len(r) > 2 and r[2].isdigit() and os.path.getsize(fp) != int(r[2]):
                continue               # під старою назвою вже новий файл, його ще не поставили в чергу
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


DEV = {"t": 0, "iphone": {}, "android": {}, "busy": False}     # які телефони видно (остання перевірка)


def phones_probe():
    """Перевіряє, які телефони видно зараз (кабель, Wi‑Fi)."""
    import iphone, android
    if DEV["busy"]:
        return
    DEV["busy"] = True
    try:
        for k, m in (("iphone", iphone), ("android", android)):
            try:
                DEV[k] = m.devices(STATE)
            except Exception:
                DEV[k] = {}
        DEV["t"] = time.time()
    finally:
        DEV["busy"] = False


def phones_state(c=None):
    """Список телефонів для сторінки: вибрані, знайомі й видимі зараз, зі станом кожного."""
    import iphone, android
    c = c or load_cfg()
    fresh = time.time() - DEV["t"] < 90
    act = dict(c, phones_off=False)
    hidden = set(c.get("hidden_phones") or [])       # телефони, яких уже немає (кнопка «Прибрати»)
    out = []
    for k, m in (("iphone", iphone), ("android", android)):
        on = [u for u in m.targets(STATE, act) if u]
        known, now = m._known(STATE), DEV[k] if fresh else {}
        for u in dict.fromkeys(on + sorted(known) + sorted(now)):
            if u in hidden and u not in on and u not in now:
                continue
            v, n, p = known.get(u) or {}, now.get(u), m.PH.get(u) or {}
            busy = bool(m.ST.get("busy") and m.ST.get("cur") in (u, None))
            out.append({"kind": k, "id": u, "name": v.get("name") or (n or {}).get("name") or ("iPhone" if k == "iphone" else "Android"),
                        "model": iphone.model_name(v.get("model")) if k == "iphone" else "", "end": u[-4:], "on": u in on,
                        "link": n and n["link"], "trusted": n and n["trusted"], "probed": fresh, "busy": busy and u in on,
                        "done_b": m.ST.get("done_b") if busy else 0, "need_b": m.ST.get("need_b") if busy else 0,
                        "failed": bool(p.get("failed")), "ok_at": p.get("ok_at"), "msg": p.get("msg") or "", "warn": p.get("warn"),
                        "lib": iphone.library_state(STATE, u) if k == "iphone" and u in on else None})
    names = [x["name"] for x in out]
    for x in out:     # однакові імена розрізняємо моделлю, а якщо й вона однакова — кінцем номера
        x["title"] = x["name"] + (" · " + x["model"] if x["model"] and x["model"] != x["name"] else "")
    titles = [x["title"] for x in out]
    for x in out:
        if titles.count(x["title"]) > 1:
            x["title"] += " · …" + x["end"]
        x["short"] = x["name"] if names.count(x["name"]) == 1 else (x["model"] or x["title"])
    return out


def phone_hide(uid):
    """Прибрати телефон, якого вже немає, зі списку. Облік його файлів і ключі не змінюються;
    якщо його знову підключать — з'явиться сам."""
    if not re.match(r"^[0-9A-Za-z._:-]{4,80}$", uid):
        return "Невідомий телефон."
    import iphone, android
    c = load_cfg()
    for m in (iphone, android):
        if uid in m.targets(STATE, dict(c, phones_off=False)):
            return "Спершу зніміть галочку біля цього телефона."
    c["hidden_phones"] = sorted(set(c.get("hidden_phones") or []) | {uid})
    save_cfg(c)
    return None


def phones_set(kind, uid, on):
    """Галочка біля телефона. Повертає текст помилки або None."""
    import iphone, android
    m = {"iphone": iphone, "android": android}.get(kind)
    if not m or not re.match(r"^[0-9A-Za-z._:-]{4,80}$", uid):
        return "Невідомий телефон."
    if kind == "android" and uid == wifi_serial():
        return "Це Pixel, через який іде вивантаження."
    c = load_cfg(); s = c.setdefault(kind, {})
    ids = [u for u in m.targets(STATE, dict(c, phones_off=False)) if u and u != uid]
    if on:
        ids.append(uid); c["phones_off"] = False
        c["hidden_phones"] = [u for u in c.get("hidden_phones") or [] if u != uid]
        s["dest"] = s.get("dest") or phone_dest(kind)
    s["udids" if kind == "iphone" else "serials"] = ids
    s.pop("udid", None); s["on"] = bool(ids)
    save_cfg(c)
    m.PH.pop(uid, None)
    if on or (m.ST.get("busy") and m.ST.get("cur") == uid):
        m.restart()
    log(f"{'iPhone' if kind == 'iphone' else 'Android'} …{uid[-4:]}: {'додано до бекапу' if on else 'прибрано з бекапу'}.")
    return None


def wifi_serial():
    import wifiadb
    return wifiadb.info(STATE).get("serial")


_PQ = {"sig": None, "n": 0}


def phone_pending():
    """Скільки файлів з телефона (iPhone/Android) ще не вивантажено в Google Фото."""
    try:
        dn = os.path.join(STATE, "done.txt")       # у нового користувача цього файлу ще немає
        sig = (os.stat(WORK).st_mtime, os.stat(dn).st_mtime if os.path.exists(dn) else 0)
    except OSError:
        return 0
    if sig != _PQ["sig"]:
        keys = set()
        with rd(WORK) as f:
            for l in f:
                if l.startswith(("./@iphone/", "./@android/")):
                    keys.add(l.split("\t", 1)[0])
        if keys and sig[1]:
            with rd(dn) as f:
                for l in f:
                    keys.discard(l.rstrip("\n"))
        _PQ.update(sig=sig, n=len(keys))
    return _PQ["n"]


def phone_sync():
    """Короткий стан копіювання з телефонів — для меню у верхній панелі і сторінок."""
    c = load_cfg()
    if c.get("phones_off"):
        return None
    import iphone, android
    ph = [x for x in phones_state(c) if x["on"]]
    if not ph:
        if not iphone.targets(STATE, c) and not android.targets(STATE, c):
            return None
        ph = [{"short": "Телефон", "name": "Телефон", "busy": False, "failed": False, "ok_at": None, "need_b": 0, "warn": None}]
    name = ph[0]["name"] if len(ph) == 1 else "Телефони"
    act = next((x for x in ph if x["busy"]), None)
    bad, ok = [x for x in ph if x["failed"]], [x["ok_at"] for x in ph if x["ok_at"]]
    pre = f"{act['short']}: " if act and len(ph) > 1 else ""
    hm = lambda t: time.strftime("%H:%M", time.localtime(t))
    if act and act["need_b"]:
        txt = f"{pre}копіюю {act['done_b'] / 1e9:.1f} з {act['need_b'] / 1e9:.1f} ГБ"
    elif act:
        txt = f"{pre}перевіряю…"
    elif any(x["warn"] for x in ph):
        txt = next(x["warn"] for x in ph if x["warn"])
    elif len(bad) == len(ph):
        txt = "немає зв’язку, повторю за 2 хв"
    elif bad:
        txt = f"оновлено · {hm(max(ok))} · немає зв’язку: {', '.join(x['short'] for x in bad)}" if ok else f"немає зв’язку: {', '.join(x['short'] for x in bad)}"
    elif ok:
        txt = f"усе оновлено · {hm(max(ok))}"
    else:
        txt = "чекає першої перевірки"
    return {"kind": "phones", "name": name, "copy": txt, "text": f"{name}: {txt}", "busy": bool(act), "waiting": phone_pending(),
            "frac": act["done_b"] / act["need_b"] if act and act["need_b"] else None}


def _watch_phones():
    """Після кожної перевірки телефона — сповіщення, якщо скопійовано нове."""
    import iphone, android
    while True:
        for m in (iphone, android):
            while m.NEWS:
                name, n = m.NEWS.pop(0)
                event(f"З {name} скопійовано {n} нових файлів",
                      "Вони вже в черзі на Google Фото. Після вивантаження копії приберуться з Mac.")
        time.sleep(5)


def _watch_heat():
    """Сповіщення, коли батарея телефона перегрівається (дані з thermal.tsv, раз на хвилину)."""
    hot = False
    path = os.path.join(STATE, "thermal.tsv")
    while True:
        try:
            if time.time() - os.path.getmtime(path) < 180:
                with open(path, "rb") as f:
                    f.seek(max(0, os.path.getsize(path) - 400))
                    last = f.read().decode("utf-8", "ignore").strip().splitlines()[-1].split("\t")
                t = float(last[1])
                if not hot and t >= 43:
                    hot = True
                    event("Телефон перегрівається",
                          "Вивантаження сповільнюється, а батарея від нагріву зношується. Охолодіть телефон: кулер на задній кришці, без чохла, подалі від тепла.")
                elif hot and t <= 39:
                    hot = False
        except (OSError, ValueError, IndexError):
            pass
        time.sleep(60)


def _prio_temp():
    """Файли з телефона йдуть у Google Фото першими: тимчасова папка — у списку пріоритетних."""
    p = os.path.join(STATE, "priority.txt")
    try:
        have = [l.rstrip("\n") for l in rd(p)]
    except OSError:
        have = []
    if TEMP not in have:
        with open(p + ".tmp", "w", encoding="utf-8") as f:
            f.write("\n".join([TEMP] + [l for l in have if l.strip()]) + "\n")
        os.replace(p + ".tmp", p)


def android_new(rows):
    phone_new(rows, "android")


def iphone_new(rows):
    phone_new(rows, "iphone")


def phone_new(rows, origin):
    _prio_temp()
    """Файли, скопійовані з iPhone, — у чергу (work.tsv), без повного сканування. Ключі ./@iphone/…"""
    if not rows:
        return
    with WORK_LOCK:                    # сканування перечитує список перед записом, тож чекати на нього не треба
        have, tail = {}, ""
        if os.path.exists(WORK):
            with rd(WORK) as f:
                for tail in f:
                    r = tail.rstrip("\n").split("\t")
                    have[r[0]] = r[2] if len(r) > 2 else ""
        add = []
        for k, p, size in rows:
            if k in have and have[k] != str(size):      # та сама назва, інший файл (правка на телефоні, назва повторилась)
                k = versioned(k, size)
            if k in have or re.search(r"[\t\r\n]", k + p):
                continue
            have[k] = str(size); add.append((k, p, size))
        if not add:
            return
        with open(WORK, "a", encoding="utf-8") as f:
            if tail and not tail.endswith("\n"):        # останній рядок обірвався при аварії
                f.write("\n")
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
        threading.Thread(target=_watch_heat, daemon=True).start()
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
        plat.kill_procs(_re.escape(adb_path) + r"\"? push .* /sdcard/NASstage/")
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
            "build": BUILD, "iphone": _iphone_state(c), "android": _android_state(c), "temp": TEMP, "phones": phones_state(c), "phones_on": bool(phone_sync()), "phone_sync": phone_sync(), "lan_url": lan_url(), "lan_name": lan_name_url(), "lan_qr": _lan_qr(),
            "theme": c.get("theme", "classic"), "preflight": _preflight_state()}


def _preflight_state():
    import preflight
    p = preflight.last(STATE)
    return {"busy": PF["busy"], "at": p.get("at"), "checks": p.get("checks") or [], "account": p.get("seen_account"), "version": p.get("version")}


_NAME = {"t": 0, "v": None, "busy": False}


def lan_name_url():
    """Адреса з назвою комп'ютера: не змінюється разом з IP, тож іконка на телефоні працює й далі. None — назви в мережі не видно."""
    def find():
        try:
            _NAME["v"] = plat.local_name()
        finally:
            _NAME.update(t=time.time(), busy=False)
    if time.time() - _NAME["t"] > 60 and not _NAME["busy"]:      # пошук назви може тривати секунди — сторінка не чекає довго
        _NAME["busy"] = True
        t = threading.Thread(target=find, daemon=True); t.start()
        if not _NAME["t"]:
            t.join(2)
    return f"http://{_NAME['v']}:{os.environ.get('PB_LAN_PORT', '8778')}" if _NAME["v"] and lan_url() else None


def _lan_qr():
    import qr
    for u in (lan_name_url(), lan_url()):       # надто довга назва не влазить у код — тоді цифрова адреса
        try:
            if u:
                return qr.svg(u, px=4)
        except Exception:
            pass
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


def _android_state(c):
    import android
    ac = c.get("android") or {}
    return dict(android.ST, on=bool(ac.get("on")), dest=ac.get("dest") or "", skip_dups=ac.get("skip_dups", True),
                skip_live=(c.get("iphone") or {}).get("skip_live", True))


def _shown_index(c):
    """Файли iPhone для сторінки: без телефонів, прибраних кнопкою «Прибрати»."""
    import iphone
    gone = {iphone.tag_of(STATE, u) for u in c.get("hidden_phones") or [] if u in iphone._known(STATE)}
    return [e for e in iphone.load_index(STATE) if e.get("tag", "") not in gone]


def _iphone_state(c):
    import iphone
    ic = c.get("iphone") or {}
    months = {}
    idx = _shown_index(c)
    for e in idx:
        m = months.setdefault(e["month"], {"month": e["month"], "n": 0, "bytes": 0})
        m["n"] += 1; m["bytes"] += e["size"]
        m[e["status"]] = m.get(e["status"], 0) + 1
    ex = set(ic.get("exclude_months") or [])
    ml = sorted(months.values(), key=lambda m: m["month"], reverse=True)
    for m in ml:
        m["off_month"] = m["month"] in ex
    if idx:   # разом по всіх iPhone
        iphone.ST.update(files=len(idx), total_bytes=sum(e["size"] for e in idx), counts=iphone._counts(idx))
    return dict(iphone.ST, available=iphone.available(), months=ml,
                **{k: v for k, v in ic.items() if k != "exclude_files"})


def _iphone_skip_sync(ic):
    """Вимкнені місяці: уже скопійовані файли з них не вивантажувати (user_skipped.txt, лише ключі ./@iphone/)."""
    import iphone
    ex = set(ic.get("exclude_months") or [])
    idx = iphone.load_index(STATE)
    if not idx:
        return
    tags = {e.get("tag", "") for e in idx}      # рядки телефонів, списку яких зараз немає, не чіпаємо
    keys = {iphone.row_key(e) for e in idx if e["month"] in ex}
    p = os.path.join(STATE, "user_skipped.txt")
    lines = []
    if os.path.exists(p):
        lines = [l.rstrip("\n") for l in rd(p) if l.strip() and not (
            l.startswith("./@iphone/") and iphone.key_tag(l.split("\t")[0]) in tags)]
    lines += sorted(keys)
    with open(p + ".tmp", "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + ("\n" if lines else ""))
    os.replace(p + ".tmp", p)


def iphone_export():
    import iphone
    names = {"new": "нове — ще не скопійовано", "copied": "скопійовано на диск (у черзі / вивантажено)",
             "dup": "уже є в бекапі (не копіюється)", "live": "відео Live Photo (пропущено)", "draft": "iPhone ще обробляє фото — заберу готове", "trash": "видалено на iPhone (пропущено)", "google": "збережено з Google Фото (пропущено)", "off": "вимкнено вами"}
    idx = _shown_index(load_cfg())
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
        remove_source(str(data.get("path", ""))); return 200, {"ok": True}
    if path == "/api/scan":
        scan_sources(); return 200, {"ok": True}
    if path == "/api/install-adb":
        install_adb(); return 200, {"ok": True}
    if path == "/api/start":
        err = start(accept=bool(data.get("force"))); return 200, {"ok": not err, "msg": err or "Бекап запущено.", "check": bool(err and "\n" in err)}
    if path == "/api/preflight":
        if not PF["busy"]:
            threading.Thread(target=preflight_run, args=(True,), daemon=True).start()
        return 200, {"ok": True}
    if path == "/api/files/confirm":
        import files
        n = files.confirm(STATE)
        log(f"Файли без підтвердження позначено перевіреними: {n}.")
        return 200, {"ok": True, "count": n}
    if path == "/api/stop":
        stop(); return 200, {"ok": True, "msg": "Бекап зупинено."}
    if path == "/api/files/export":
        import files
        try:
            out, n = files.export(STATE, data.get("path") or "/", data.get("which") or "todo")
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
            err = start(check=False)
            if err and "вже працює" in err:
                time.sleep(10); err = start(check=False)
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
        picked = pick_folder() if data.get("pick") else None      # вікно може бути відкрите довго — налаштування читаємо після нього
        c = load_cfg(); ic = c.get("iphone") or {}
        if "on" in data:
            ic["on"] = bool(data["on"])
        for k in ("skip_live", "skip_dups", "skip_google"):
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
            import files
            with files.WRITE:
                _iphone_skip_sync(ic)
        if data.get("pick"):
            if not picked:
                return 200, {"ok": False, "msg": ""}
            ic["dest"] = picked
        if ic.get("on") and not ic.get("dest"):
            ic["dest"] = phone_dest("iphone")
        c["iphone"] = ic; save_cfg(c)
        if ic.get("on"):
            iphone.restart()      # нові умови — одразу перелічити файли наново
        return 200, {"ok": True}
    if path == "/api/phones":
        import iphone, android
        if data.get("hide"):
            err = phone_hide(str(data["hide"]))
            return 200, {"ok": not err, "msg": err or ""}
        if "id" in data:
            err = phones_set(str(data.get("kind")), str(data["id"]), bool(data.get("on")))
            return 200, {"ok": not err, "msg": err or ""}
        c = load_cfg()
        if data.get("on") and not iphone.targets(STATE, dict(c, phones_off=False)) and not android.targets(STATE, dict(c, phones_off=False)):
            phones_probe()
            see = [(k, u) for k in ("iphone", "android") for u, v in DEV[k].items() if v["trusted"]]
            if len(see) != 1:
                return 200, {"ok": False, "msg": "Поставте галочку біля телефона, з якого забирати фото." if see else "Телефон не знайдено. Підключіть його кабелем."}
            err = phones_set(see[0][0], see[0][1], True)
            return 200, {"ok": not err, "msg": err or ""}
        c["phones_off"] = not data.get("on"); save_cfg(c)
        for m in (iphone, android):
            if data.get("on") or m.ST.get("busy"):
                m.restart()
        return 200, {"ok": True}
    if path == "/api/phones/devices":
        phones_probe(); return 200, {"ok": True, "phones": phones_state()}
    if path == "/api/phones/dups":
        c = load_cfg()
        for k in ("iphone", "android"):
            c.setdefault(k, {})["skip_dups"] = bool(data.get("on"))
        save_cfg(c); return 200, {"ok": True}
    if path in ("/api/phones/sync", "/api/phones/restart"):
        import iphone, android
        for m in (iphone, android):
            (m.sync_now if path.endswith("sync") else m.restart)()
        return 200, {"ok": True}
    if path == "/api/android":
        import android
        picked = pick_folder() if data.get("pick") else None
        c = load_cfg(); ac = c.get("android") or {}
        if "on" in data:
            ac["on"] = bool(data["on"])
        if "skip_dups" in data:
            ac["skip_dups"] = bool(data["skip_dups"])
        if "skip_live" in data:
            ic = c.get("iphone") or {}; ic["skip_live"] = bool(data["skip_live"]); c["iphone"] = ic
        if data.get("pick"):
            if not picked:
                return 200, {"ok": False, "msg": ""}
            ac["dest"] = picked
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
