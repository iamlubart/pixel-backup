#!/usr/bin/env python3
"""Перенос фото/відео на Pixel для вивантаження в Google Фото (оригінальна якість).

Як працює:
  * Копіювальник (окремий потік) заздалегідь кладе наступну частину в
    прихований каталог /sdcard/NASstage/bNNNNN (там .nomedia, тому Google Фото
    її не бачить), виставляє правильні дати.
  * Головний цикл переносить частину в DCIM/Camera (миттєво), індексує її
    і чекає, поки Google Фото надішле ≥95% її обсягу. Google Фото щохвилини
    виводиться на екран, бо у фоні цей Pixel майже не вивантажує.
  * Потім копії видаляються з телефона (у хмарі лишаються), ключі пишуться в done.txt.
  * Якщо за 20 хв тиші надіслано помітно менше (файли вже були в хмарі —
    Google не вивантажує вдруге), частина вважається завершеною, а її файли
    записуються в uncertain.txt для можливої повторної перевірки.

Оригінали на диску й NAS не змінюються. Зупинка — Ctrl-C; повторний запуск
продовжує з місця зупинки.
Опції середовища: BATCH_BYTES (за замовчуванням 3.5 ГБ), MAX_FILES (тест).
"""
import glob, html, json, os, queue, re, signal, subprocess, sys, threading, time

STATE = os.environ.get("PB_STATE") or os.path.expanduser("~/Library/Application Support/Pixel Backup")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dates  # noqa: E402
try:
    import plat  # noqa: E402  (у програмі; macOS і Windows)
except ImportError:
    plat = None


def _run(cmd, **kw):
    return plat.run(cmd, **kw) if plat else subprocess.run(cmd, **kw)

ADB = os.environ.get("PB_ADB") or "adb"
CAM = "/sdcard/DCIM/Camera"
STAGE = "/sdcard/NASstage"
WORK = os.path.join(STATE, "work.tsv")
DONE = os.path.join(STATE, "done.txt")
UNCERTAIN = os.path.join(STATE, "uncertain.txt")
LOG = os.path.join(STATE, "log.txt")
HEART = os.path.join(STATE, "heartbeat")   # «живий» сигнал для сторожа програми, коли в журнал довго нічого не пишеться


ATTN_F = os.path.join(STATE, "attention.json")   # що має зробити користувач (програма покаже сповіщення)
_ATTN = {}
UI_FAIL = [0]


def attention(key, title, body):
    if _ATTN.get(key, {}).get("title") == title:
        return
    _ATTN[key] = {"id": key, "title": title, "body": body, "t": time.time()}
    _save_attn()
    log(f"ПОТРІБНА ДІЯ: {title}. {body}")


def clear_attention(*keys):
    if any(_ATTN.pop(k, None) for k in keys):
        _save_attn()


def _save_attn():
    try:
        with open(ATTN_F + ".tmp", "w", encoding="utf-8") as f:
            json.dump(list(_ATTN.values()), f, ensure_ascii=False)
        os.replace(ATTN_F + ".tmp", ATTN_F)
    except OSError:
        pass


def beat():
    try:
        with open(HEART, "w") as f:
            f.write(str(int(time.time())))
    except OSError:
        pass
PHOTOS = "com.google.android.apps.photos"

BATCH_BYTES = int(float(os.environ.get("BATCH_BYTES", "2000000000")))
IDLE_PHONE = threading.Event()
HANDOVER_BYTES = int(os.environ.get("HANDOVER_BYTES", "200000000"))
FIRST_BATCH_BYTES = int(os.environ.get("FIRST_BATCH_BYTES", "500000000"))
COPY_OK = threading.Event()   # копіювати на телефон лише коли поточна частина майже вивантажена
COPY_OK.set()
UPLOADING = threading.Event()   # іде вивантаження — лише тоді гальмуємо копіювання
COPY_GATE = float(os.environ.get("COPY_GATE", "0.3"))   # з повільним копіюванням можна починати рано   # з якої частки вивантаження дозволено копіювати наступну
VIDEO_BATCH_BYTES = int(float(os.environ.get("VIDEO_BATCH_BYTES", "6000000000")))
MAX_BATCH_FILES = int(os.environ.get("MAX_BATCH_FILES", "600"))  # Google Фото захлинається від тисяч нових фото за раз
VIDEO_COPY_RATE = float(os.environ.get("VIDEO_COPY_RATE", "10e6"))   # байт/с для відео: 4 ГБ ≈ 7 хв; без обмеження вивантаження стояло ~4 хв щоразу
COPY_RATE = float(os.environ.get("COPY_RATE", "4e6"))   # байт/с для фото-частин: рівномірно, без провалів вивантаження   # байт/с — обмеження запису на телефон
MAX_FILES = int(os.environ.get("MAX_FILES", "0"))
DONE_RATIO = 0.95          # частка обсягу, після якої частина вважається вивантаженою
IDLE_RATE = 50_000         # байт/с — нижче вважаємо тишею
IDLE_DONE_MIN = 2          # хвилин тиші після досягнення DONE_RATIO
IDLE_GIVEUP_MIN = 60       # хвилин тиші, після яких здаємося (дублікати в хмарі)
DUP_GIVEUP_MIN = int(os.environ.get("DUP_GIVEUP_MIN", "7"))  # хв тиші з «Backup complete» (після перезапуску на 4-й хв)
MAX_WAIT_MIN = 360

_log_lock = threading.Lock()
SIZES = {}
stop = threading.Event()


def log(msg):
    line = time.strftime("%Y-%m-%d %H:%M:%S ") + msg
    with _log_lock:
        print(line, flush=True)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")


try:
    import wifiadb          # є в програмі (Resources); у старому запуску з папки — немає
except ImportError:
    wifiadb = None


def adb(*args, timeout=600, check=False):
    r = _run([ADB, *args], capture_output=True, text=True, timeout=timeout, encoding="utf-8", errors="replace")
    if check and r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip())
    return r


def push_file(src, dst, timeout):
    """adb push, але з «живим» сигналом кожні 20 с — великий файл копіюється довго й мовчки."""
    kw = {"creationflags": 0x08000000} if os.name == "nt" else {}
    p = subprocess.Popen([ADB, "push", src, dst], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         text=True, encoding="utf-8", errors="replace", **kw)
    end = time.time() + timeout
    while True:
        try:
            out, err = p.communicate(timeout=20)
            return subprocess.CompletedProcess(p.args, p.returncode, out, err)
        except subprocess.TimeoutExpired:
            beat()
            if time.time() > end:
                p.kill()
                p.communicate()
                raise


def sh(script, timeout=600):
    """Одна сесія adb shell для багатьох команд."""
    return adb("shell", script, timeout=timeout).stdout


LINK = {"v": None}


def phone_ready():
    """Є телефон (кабель або Wi-Fi)? Обирає його для всіх наступних команд adb."""
    if wifiadb:
        serial, link = wifiadb.pick(ADB, STATE)
        if serial and link != LINK["v"]:
            if LINK["v"] or link == "wifi":
                log("Телефон підключено " + ("по Wi-Fi." if link == "wifi" else "кабелем."))
            LINK["v"] = link
        return bool(serial)
    return adb("get-state", timeout=15).stdout.strip() == "device"


def wait_device():
    misses = 0
    while not stop.is_set():
        try:
            if phone_ready():
                return
        except subprocess.TimeoutExpired:
            pass
        misses += 1
        if misses % 6 == 0:   # 3 хв без телефона — перезапускаємо ADB-сервер
            log("Телефон довго не видно — перезапускаю ADB-сервер.")
            for cmd in ("kill-server", "start-server"):
                try:
                    _run([ADB, cmd], capture_output=True, timeout=30)
                except subprocess.TimeoutExpired:
                    pass
        log("Телефон не підключений, чекаю 30 с...")
        time.sleep(30)


def tx_bytes():
    out = sh("cat /proc/net/dev", timeout=30)
    for line in out.splitlines():
        p = line.replace(":", " ").split()
        if p and p[0] == "wlan0":
            return int(p[9])
    return None


def free_bytes():
    out = sh("df -k /sdcard", timeout=30).splitlines()
    try:
        return int(out[-1].split()[3]) * 1024
    except (IndexError, ValueError):
        return 0


UI = {}   # останнє, що показує Google Фото: left (файлів), min (хвилин), complete


UI_LOCK = threading.Lock()
UI_SEEN = [0.0]
STATUS_TEXT = re.compile(r"Backing up|Backup complete|remaining|Preparing backup|Scanning your|items? left|Waiting for|Paused|Backup is off|Checking|Getting ready|Can.t back up|Storage")


def save_phone_ui(xml):
    """Що зараз написано про бекап на екрані Google Фото — для сторінки (phone_ui.json)."""
    focus = sh("dumpsys window | grep -m1 mCurrentFocus", timeout=20)
    texts = []
    for t in re.findall(r'text="([^"]{3,80})"', xml or ""):
        t = html.unescape(t)
        if STATUS_TEXT.search(t) and t not in texts:
            texts.append(t)
    d = {"t": time.time(), "photos_front": PHOTOS in focus, "texts": texts[:4]}
    tmp = os.path.join(STATE, "phone_ui.json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False)
    os.replace(tmp, os.path.join(STATE, "phone_ui.json"))


def read_photos_ui():
    with UI_LOCK:
        UI_SEEN[0] = time.time()
        try:
            sh("uiautomator dump /sdcard/ui.xml >/dev/null 2>&1", timeout=60)
            xml = sh("cat /sdcard/ui.xml", timeout=30)
            if "<hierarchy" not in xml:
                raise RuntimeError("порожній знімок екрана")
        except Exception:
            _ui_failed()
            return
        if UI_FAIL[0]:
            if UI_FAIL[0] >= 4:
                log("  Телефон знову відповідає.")
            UI_FAIL[0] = 0
            clear_attention("phone_hung")
        try:
            save_phone_ui(xml)
        except Exception:
            pass
        _apply_ui(xml)
        try:
            keep_backup_screen(xml)
        except Exception:
            pass


_PANEL = [0.0]
_OFF = [0]   # скільки перевірок поспіль на екрані не сторінка бекапу


def keep_backup_screen(xml):
    """На Pixel завжди має бути сторінка бекапу Google Фото (видно «Backing up N», «N min remaining»).
    Якщо там інша програма або інший екран Google Фото — повертаємо (без кнопки «Назад»)."""
    if REBOOTING.is_set() or "isn't responding" in xml or "Not Responding" in xml or "keeps stopping" in xml:
        return
    if PHOTOS in xml and 'content-desc="Dismiss"' in xml:
        _OFF[0] = 0
        return
    _OFF[0] += 1
    if _OFF[0] < 2 or time.time() - _PANEL[0] < 20:   # дати екрану змінитися самому; не смикати частіше ніж раз на 20 с
        return
    _PANEL[0] = time.time()
    if PHOTOS in xml and _tap_status(xml):
        return
    # інша програма або інший екран Google Фото (перегляд фото, «Колекції», налаштування) — на головну Google Фото
    log("  На телефоні був інший екран — повертаю сторінку бекапу Google Фото.")
    sh("input keyevent 224", timeout=15)   # увімкнути екран, якщо згас
    sh(f"am start -n {PHOTOS}/.home.HomeActivity -f 0x14000000 >/dev/null 2>&1", timeout=30)
    time.sleep(4)
    sh("uiautomator dump /sdcard/ui.xml >/dev/null 2>&1", timeout=60)
    x2 = sh("cat /sdcard/ui.xml", timeout=30)
    if 'content-desc="Dismiss"' not in x2 and not _tap_status(x2):
        _PANEL[0] = time.time() + 100   # не вийшло — наступна спроба за 2 хв, щоб не смикати телефон


def _tap_status(xml):
    """Натискає кнопку стану бекапу зліва вгорі на головній Google Фото. True, якщо натиснули."""
    """У Google Фото зліва вгорі є кнопка стану бекапу. Натискаємо її, щоб на екрані була сторінка бекапу
    (там видно «Backing up N», «N min remaining»). Якщо панель уже відкрита (є «Dismiss») або кнопки немає — нічого."""
    for m in re.finditer(r'<node [^>]*?text="([^"]+)"[^>]*?bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"', xml):
        t = m.group(1)
        x1, y1, x2, y2 = map(int, m.group(2, 3, 4, 5))
        if y2 <= 200 and x1 < 700 and STATUS_TEXT.search(t):
            sh(f"input tap {(x1 + x2) // 2} {(y1 + y2) // 2}", timeout=15)
            return True
    return False


def _ui_failed():
    """Екран телефона не читається: спершу лікуємо самі, якщо не допомогло — просимо користувача."""
    UI_FAIL[0] += 1
    try:
        alive = phone_ready()
    except Exception:
        alive = False
    if not alive:
        return   # телефон від'єднано — це інша ситуація, її показує програма
    if UI_FAIL[0] == 4:
        log("  Телефон не віддає екран — перезапускаю Google Фото.")
        try:
            restart_photos("Телефон не відповідав")
        except Exception:
            pass
    elif UI_FAIL[0] == 8:
        log("  Телефон досі не відповідає — перезапускаю ADB.")
        for cmd in ("kill-server", "start-server"):
            try:
                _run([ADB, cmd], capture_output=True, timeout=30)
            except Exception:
                pass
    elif UI_FAIL[0] == 12:
        reboot_phone("Телефон завис і не відповідає")
    elif UI_FAIL[0] >= 14:
        attention("phone_hung", "Телефон не відповідає",
                  "Перезавантажте Pixel: утримуйте кнопку живлення 10 с. Якщо він був на Wi‑Fi — після перезавантаження під’єднайте кабель. Бекап продовжиться сам.")


def ui_watcher():
    """Стежить за екраном телефона: під час вивантаження кожні 8 с, інакше кожні 30 с."""
    while not stop.is_set():
        time.sleep(2)
        if time.time() - UI_SEEN[0] >= (8 if UPLOADING.is_set() else 30):
            try:
                read_photos_ui()
            except Exception:
                pass


def _apply_ui(xml):
    m = re.search(r"Backing up\D{0,3}(\d[\d,]*) (?:items left|photos|videos|items)", xml)
    mm = re.search(r"(\d+) (min|hr|hour)s? remaining", xml)
    if "isn't responding" in xml or "Not Responding" in xml:
        m2 = re.search(r'text="(?:Wait|Зачекати|Чекати)"[^>]*bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"', xml)
        if m2:
            x, y = (int(m2.group(1)) + int(m2.group(3))) // 2, (int(m2.group(2)) + int(m2.group(4))) // 2
            sh(f"input tap {x} {y}")
            log("  Google Фото не відповідало — натиснув «Wait».")
            return
    if "keeps stopping" in xml or "has stopped" in xml:
        restart_photos("Google Фото вилетіло")
        return
    # після перепідключення Wi-Fi Google Фото іноді «застрягає» на Waiting for Wi-Fi, хоча мережа є
    if "Waiting for Wi-Fi" in xml and time.time() - _WIFI_FIX[0] > 300 and "wlan0" in sh("ip route", timeout=15):
        _WIFI_FIX[0] = time.time()
        restart_photos("Google Фото чекало Wi-Fi, хоча мережа є")
        return
    # стани, які може виправити лише людина
    if re.search(r"Backup is off|Back up is off|Turn on backup", xml):
        attention("backup_off", "У Google Фото вимкнено резервне копіювання",
                  "На телефоні: Google Фото → фото профілю → «Увімкнути резервне копіювання».")
    elif re.search(r"[Ss]torage (is )?full|Out of storage|ran out of storage", xml):
        attention("storage_full", "Сховище Google заповнене",
                  "Google Фото не може вивантажувати. Перевірте акаунт на телефоні: чи це той, де безліміт для Pixel.")
    elif re.search(r'text="Sign in"|Signed out|sign in again', xml):
        attention("signed_out", "Google Фото просить увійти в акаунт", "Увійдіть на телефоні в Google Фото — бекап продовжиться сам.")
    elif "Backing up" in xml or 'text="Backup complete"' in xml:
        clear_attention("backup_off", "storage_full", "signed_out")
    UI.clear()
    UI.update(complete='text="Backup complete"' in xml,
              state="indexing" if ("Scanning your photo library" in xml or "Preparing backup" in xml) else None,
              left=int(m.group(1).replace(",", "")) if m else None,
              min=(int(mm.group(1)) * (60 if mm.group(2) != "min" else 1)) if mm else None)


def backup_complete():
    return bool(UI.get("complete"))


_EMA = [None]


MULTI = {}   # кілька частин на телефоні одночасно (залишки після перезапуску, режим «Заповнити телефон»)


def write_live(B, sent_b, size_sum, rate_b, minute):
    _EMA[0] = rate_b if _EMA[0] is None else 0.8 * _EMA[0] + 0.2 * rate_b   # згладжена швидкість
    rate_b = _EMA[0]
    eta = (size_sum - sent_b) / rate_b if rate_b > 1000 and size_sum > sent_b else None
    d = dict(batch=B, t=time.time(), sent=sent_b, size=size_sum, rate=rate_b, minute=minute,
             eta=eta, g_left=UI.get("left"), g_min=UI.get("min"), g_state=UI.get("state"), **MULTI)
    # тимчасовий файл свій для кожного процесу; збій запису живого стану не має зупиняти бекап
    tmp = os.path.join(STATE, "live.json.%d.tmp" % os.getpid())
    try:
        with open(tmp, "w") as f:
            json.dump(d, f)
        os.replace(tmp, os.path.join(STATE, "live.json"))
    except OSError:
        pass


def close_crash_dialog():
    """Закриває системне вікно «… keeps stopping / has stopped» (будь-якої програми, напр. Google Services Framework).
    Саме вікно лишається поверх усього і заважає Google Фото, навіть після його перезапуску."""
    for _ in range(4):
        try:
            sh("rm -f /sdcard/ui.xml; uiautomator dump /sdcard/ui.xml >/dev/null 2>&1", timeout=60)
            xml = sh("cat /sdcard/ui.xml", timeout=30)
        except Exception:
            return
        if "keeps stopping" not in xml and "has stopped" not in xml:
            return
        who = re.search(r'text="([^"]*?) (?:keeps stopping|has stopped)"', xml)
        b = re.search(r'text="(?:Close app|Close|OK|Закрити програму|Закрити)"[^>]*bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"', xml)
        if b:
            x, y = (int(b.group(1)) + int(b.group(3))) // 2, (int(b.group(2)) + int(b.group(4))) // 2
        else:   # кнопка без тексту в дереві — закриваємо «Назад»
            x = y = None
        sh(f"input tap {x} {y}" if x else "input keyevent KEYCODE_BACK")
        log(f"  Закрив вікно збою: «{who.group(1) if who else 'програма'} keeps stopping».")
        time.sleep(3)


_WIFI_FIX = [0.0]


_PURGE = [0.0]


def purge_deleted(force=False):
    """Файли частин, які користувач сам видалив з телефона: прибрати їхні записи з медіатеки
    (інакше бекап Google Фото падає по колу на неіснуючому файлі) і більше їх не копіювати.
    Повертає {назва_на_телефоні: ключ} видалених."""
    if not force and time.time() - _PURGE[0] < 50:
        return {}
    _PURGE[0] = time.time()
    try:
        out = sh("content query --uri content://media/external/file --projection _id:_data "
                 "--where \"_data LIKE '%/DCIM/Camera/NAS_%'\"", timeout=60)
        have = {l.strip() for l in sh(f"ls {CAM}", timeout=60).splitlines()}
    except Exception:
        return {}
    gone = {}
    for m in re.finditer(r"_id=(\d+), _data=\S*/DCIM/Camera/(NAS_\S+)", out):
        rid, name = m.group(1), m.group(2)
        if name in have:
            continue
        sh(f"content delete --uri content://media/external/file --where \"_id={rid}\"", timeout=60)
        gone[name] = None
    if not gone:
        return {}
    done = read_set(DONE)
    for name in gone:
        bf = os.path.join(STATE, f"batch_{name.split('_')[1]}.txt")
        try:
            for l in open(bf, encoding="utf-8"):
                q = l.rstrip("\n").split("\t")
                if len(q) >= 2 and q[0] == name:
                    gone[name] = q[1]
        except OSError:
            pass
    new = [(n, k) for n, k in gone.items() if k and k not in done]
    if new:
        with open(os.path.join(STATE, "user_skipped.txt"), "a", encoding="utf-8") as f:
            for n, k in new:
                f.write(f"{k}\tвидалено з телефона вручну — пропущено\n")
        EXCLUDE.update(k for _, k in new)
        for n, k in new:
            log(f"  Файл {k} видалено з телефона вручну — пропускаю його і працюю далі.")
    return gone


def restart_photos(why):
    purge_deleted(force=True)
    close_crash_dialog()
    sh(f"am force-stop {PHOTOS}")
    time.sleep(3)
    sh(f"monkey -p {PHOTOS} -c android.intent.category.LAUNCHER 1 >/dev/null 2>&1")
    log(f"  {why} — перезапустив Google Фото.")
    open_backup_panel()


BACKUP_TEXT = re.compile(r"Backing up|Backup complete|min remaining|Preparing backup|Scanning your photo|items? left")

REBOOTS = []          # коли програма перезавантажувала телефон (не частіше разу на 40 хв і 6 разів на добу)
REBOOTING = threading.Event()


def reboot_phone(why):
    """Телефон завис: примусово перезавантажує його, чекає завантаження і знову відкриває Google Фото.
    Повертає False, якщо перезавантаження зараз не дозволене (було нещодавно або забагато за добу)."""
    now = time.time()
    REBOOTS[:] = [t for t in REBOOTS if now - t < 86400]
    if (REBOOTS and now - REBOOTS[-1] < 2400) or len(REBOOTS) >= 6:
        return False
    REBOOTS.append(now)
    REBOOTING.set(); COPY_OK.clear()          # копіювальник стає на паузу, файл не обривається посередині
    log(f"  {why} — примусово перезавантажую телефон.")
    try:
        try:
            adb("reboot", timeout=30)
        except Exception:
            pass
        time.sleep(40)
        t0 = time.time()
        booted = False
        while time.time() - t0 < 420 and not stop.is_set():
            try:
                if phone_ready() and sh("getprop sys.boot_completed", timeout=20).strip() == "1":
                    booted = True
                    break
            except Exception:
                pass
            time.sleep(10)
        if not booted:
            log("  Телефон після перезавантаження ще не з'явився — чекаю далі.")
            wait_device()
        time.sleep(30)                         # система дозавантажує служби
        sh("input keyevent 224", timeout=30)   # розбудити екран (без «Назад»)
        UI_FAIL[0] = 0
        log("  Телефон перезавантажено — запускаю Google Фото.")
        try:
            sh(f"monkey -p {PHOTOS} -c android.intent.category.LAUNCHER 1 >/dev/null 2>&1", timeout=60)
            open_backup_panel()
        except Exception:
            pass
    finally:
        REBOOTING.clear(); COPY_OK.set()
    return True


def open_backup_panel():
    """Після запуску Google Фото розгортає верхню панель з прогресом бекапу
    («Backing up… / N min remaining»), якщо вона згорнута."""
    for _ in range(3):
        time.sleep(6)
        sh("rm -f /sdcard/ui.xml; uiautomator dump /sdcard/ui.xml >/dev/null 2>&1", timeout=60)  # без старого знімка
        xml = sh("cat /sdcard/ui.xml", timeout=30)
        if BACKUP_TEXT.search(xml):
            return True
        if "<hierarchy" in xml:            # екран прочитався, але панелі немає — тиснемо стрілку зверху зліва
            sh("input tap 70 125")
    return False


def photos_to_front():
    focus = sh("dumpsys window | grep -m2 -E 'mCurrentFocus|mFocusedApp'", timeout=30)   # на Android 10 «windows» не дає фокусу
    if "Not Responding" in focus or "Application Error" in focus or "isn't responding" in focus:
        # діалог «не відповідає»: шукаємо кнопку Wait і натискаємо її
        sh("uiautomator dump /sdcard/ui.xml >/dev/null 2>&1", timeout=60)
        xml = sh("cat /sdcard/ui.xml", timeout=30)
        m = re.search(r'text="(?:Wait|Зачекати|Чекати)"[^>]*bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"', xml)
        if m:
            x, y = (int(m.group(1)) + int(m.group(3))) // 2, (int(m.group(2)) + int(m.group(4))) // 2
            sh(f"input tap {x} {y}")
            log("  Google Фото не відповідало — натиснув «Wait».")
        else:   # аварійне закриття («keeps stopping») — перезапускаємо Google Фото
            restart_photos("Google Фото вилетіло")
        return
    if PHOTOS not in focus:
        sh(f"monkey -p {PHOTOS} -c android.intent.category.LAUNCHER 1 >/dev/null 2>&1", timeout=30)
        open_backup_panel()


def sanitize(name):
    return re.sub(r"[\x00-\x2c\x2f\x3a-\x40\x5b-\x5e\x60\x7b-\x7f]", "_", name)


def scan(paths):
    if not paths:
        return
    for k in range(0, len(paths), 30):
        sh("; ".join(
            f"am broadcast -a android.intent.action.MEDIA_SCANNER_SCAN_FILE -d file://{p} >/dev/null 2>&1"
            for p in paths[k:k + 30]), timeout=600)


def read_set(p):
    try:
        with open(p, encoding="utf-8") as f:
            return {l.rstrip("\n") for l in f if l.strip()}
    except FileNotFoundError:
        return set()


def load_fixes():
    """Готові дати з повної перевірки (dates.tsv), якщо вона вже є."""
    fx, checked = {}, set()
    p = os.path.join(STATE, "dates.tsv")
    if not os.path.exists(p):
        return None
    for line in open(p, encoding="utf-8"):
        r = line.rstrip("\n").split("\t")
        if len(r) >= 5:
            checked.add(r[0])
            if r[1] == "fix" and r[4]:
                fx[r[0]] = int(time.mktime(time.strptime(r[4], "%Y-%m-%d %H:%M:%S")))
    return fx, checked


def fix_epoch(key, src, fixes):
    if fixes is not None and key in fixes[1]:
        return fixes[0].get(key)
    r = dates.check((key, src, "0", ""))
    with open(os.path.join(STATE, "dates_live.tsv"), "a", encoding="utf-8") as f:
        f.write("\t".join(r) + "\n")
    if r[1] == "fix" and r[4]:
        return int(time.mktime(time.strptime(r[4], "%Y-%m-%d %H:%M:%S")))
    return None


def next_batch_no():
    nums = [int(m.group(1)) for f in os.listdir(STATE) if (m := re.match(r"batch_(\d+)\.txt$", f))]
    return max(nums, default=0) + 1


# ---------------- копіювальник ----------------
def volume_of(path):
    """Корінь змонтованого диска для шляху з /Volumes/… (None — внутрішній диск Mac)."""
    if plat:
        return plat.volume_of(path)
    parts = os.path.abspath(path).split(os.sep)
    return os.sep.join(parts[:3]) if len(parts) > 2 and parts[1] == "Volumes" else None


def _mounted(vol):
    return plat.is_mounted(vol) if plat else os.path.ismount(vol)


def _others_ready(todo, i):
    """Чи є далі в черзі файли з доступних дисків (тоді файл з відключеного диска відкладаємо, а не чекаємо)."""
    for w in todo[i + 1:]:
        v = volume_of(w[1])
        if not v or _mounted(v):
            return True
    return False


def real_path(src):
    """NAS по SMB розрізняє форми Юнікоду: «й» може бути записана як «и» + знак. Шукаємо файл в обох формах."""
    if os.path.exists(src):
        return src
    import unicodedata
    for form in ("NFD", "NFC"):
        alt = unicodedata.normalize(form, src)
        if alt != src and os.path.exists(alt):
            return alt
    # змішана форма (частина літер розкладена) — шукаємо в папці за нормалізованою назвою
    d, b = os.path.split(src)
    try:
        want = unicodedata.normalize("NFC", b)
        for x in os.listdir(d):
            if unicodedata.normalize("NFC", x) == want:
                return os.path.join(d, x)
    except OSError:
        pass
    return src


def wait_source(src):
    """Джерело недоступне (диск/NAS відключено) — чекаємо, а не пропускаємо всю чергу.
    Повертає False, якщо зник лише сам файл (диск на місці) — тоді файл пропускаємо."""
    if os.path.exists(src):
        return True
    vol = volume_of(src)
    if vol and not _mounted(vol):
        log(f"Диск «{os.path.basename(vol)}» недоступний — чекаю, поки його підключать...")
        attention("disk", f"Підключіть диск «{os.path.basename(vol)}»",
                  "Інші файли вже вивантажено. Бекап чекає цей диск і продовжить сам, щойно він з’явиться.")
        while not _mounted(vol) and not stop.is_set():
            beat()
            stop.wait(5)
        if stop.is_set():
            return False
        log(f"Диск «{os.path.basename(vol)}» знову доступний, продовжую.")
        clear_attention("disk")
        time.sleep(5)
        return os.path.exists(src)
    return False


PRIORITY = os.path.join(STATE, "priority.txt")   # папки, які користувач попросив вивантажити першими


def apply_priority(rest, sig_box, pos=None):
    """Якщо список пріоритетних папок змінився — ставить їхні файли на початок черги (порядок решти зберігається)."""
    try:
        st = os.stat(PRIORITY); sig = (st.st_mtime, st.st_size)
        pr = [l.rstrip("\n").rstrip("/") + "/" for l in open(PRIORITY, encoding="utf-8") if l.strip()]
    except OSError:
        sig, pr = None, []
    if sig == sig_box[0]:
        return False
    sig_box[0] = sig
    photos_first = "@photos/" in pr          # перемикач «Спершу фото» на сторінці «Файли»
    pr = [p for p in pr if p != "@photos/"]
    vid = (".mov", ".mp4", ".m4v", ".3gp", ".avi", ".mts")
    # файли з телефона (iPhone/Android) — завжди найперше, незалежно від того, де лежать їхні копії
    rank = lambda w: -1 if w[0].startswith(("./@iphone/", "./@android/")) else next((n for n, p in enumerate(pr) if w[1].startswith(p)), len(pr))
    pos = pos or {}
    rest.sort(key=lambda w: (rank(w), photos_first and os.path.splitext(w[0])[1].lower() in vid,
                             pos.get(w[0], 0)))   # обрана папка — найперше; у межах черги фото раніше відео   # решта — у початковому порядку
    if pr:
        log(f"Черговість: першими йдуть {len(pr)} обраних папок.")
    if photos_first:
        log("Черговість: спершу фото, відео — після них.")
    return True


def _sig(p):
    try:
        st = os.stat(p)
        return (st.st_mtime, st.st_size)
    except OSError:
        return None


def waits_for_more():
    """Увімкнена синхронізація iPhone — рушій не завершується, а чекає нових файлів."""
    try:
        c = json.load(open(os.path.join(STATE, "config.json"), encoding="utf-8"))
        return bool((c.get("iphone") or {}).get("on") or (c.get("android") or {}).get("on"))
    except Exception:
        return False


EXCLUDE = set()   # не ставити в чергу: файли, що вже лежать на телефоні з минулого запуску, і ті, що користувач вимкнув


def pull_new(todo, wsig):
    """work.tsv змінився (сканування додало файли) — повертає нові рядки, яких ще немає в черзі."""
    global TOTAL
    sg = _sig(WORK)
    if sg == wsig[0]:
        return []
    wsig[0] = sg
    have = {w[0] for w in todo} | read_set(DONE) | EXCLUDE
    new = []
    for l in open(WORK, encoding="utf-8"):
        p = l.rstrip("\n").split("\t")
        if len(p) >= 4 and p[2].isdigit() and p[0] not in have:
            new.append((p[0], p[1], int(p[2]), p[3]))
            have.add(p[0])
    new.sort(key=lambda w: w[1].lower())
    TOTAL += len(new)
    SIZES.update({w[0]: w[2] for w in new})
    return new


def copier(todo, q):
    fixes = load_fixes()
    log("Дати: " + ("беру з повної перевірки dates.tsv, решту перевіряю перед копіюванням."
                    if fixes else "повна перевірка ще не готова — перевіряю кожен файл перед копіюванням."))
    done_now = read_set(DONE)
    todo = [w for w in todo if w[0] not in done_now]   # те, що завершилось уже після старту
    i, copied_files = 0, 0
    pr_sig = [object()]   # щоб перше застосування відбулося завжди
    pos = {w[0]: n for n, w in enumerate(todo)}
    tries = {}
    first_batch = True
    deferred, deferred_vols = set(), set()
    wsig = [_sig(WORK)]
    told = [False]
    sk_path = os.path.join(STATE, "user_skipped.txt")
    sk_sig = [_sig(sk_path)]
    while not stop.is_set():
        if _sig(sk_path) != sk_sig[0]:      # користувач прибрав папку з бекапу — не копіюємо її файли
            sk_sig[0] = _sig(sk_path)
            try:
                skip_now = {l.split("\t")[0] for l in open(sk_path, encoding="utf-8")}
            except OSError:
                skip_now = set()
            before = len(todo) - i
            todo[i:] = [w for w in todo[i:] if w[0] not in skip_now]
            EXCLUDE.update(skip_now)
            if before - (len(todo) - i):
                log(f"Прибрано з черги на прохання користувача: {before - (len(todo) - i)} файлів.")
        new = pull_new(todo, wsig)
        if new:
            todo[i:i] = new                     # нові файли (напр. з iPhone) — у найближчі частини
            for k, w in enumerate(new):
                pos[w[0]] = -len(new) + k
            told[0] = False
            log(f"У списку нові файли: {len(new)} — додаю в чергу.")
        if i >= len(todo):
            if waits_for_more():
                if not told[0]:
                    log("Усе з черги вивантажено. Чекаю нових файлів з iPhone…")
                    told[0] = True
                stop.wait(60)
                continue
            break
        rest = todo[i:]
        if apply_priority(rest, pr_sig, pos):
            todo[i:] = rest
        # наперед готуємо лише ОДНУ частину: поки підготовлена ще чекає черги, нову не копіюємо
        # (дві частини підряд перевантажують телефон і вивантаження падає майже до нуля)
        while not q.empty() and not stop.is_set():
            time.sleep(5)
        if MAX_FILES and copied_files >= MAX_FILES:
            break
        wait_device()
        is_video = os.path.splitext(todo[i][0])[1].lower() in (".mov", ".mp4", ".m4v", ".3gp", ".avi", ".mts")
        limit = VIDEO_BATCH_BYTES if is_video else BATCH_BYTES   # відео: більші частини, менше пауз між ними
        if fill_on():
            # заповнюємо телефон до краю: остання частина — рівно стільки, скільки влазить
            while free_bytes() < todo[i][2] + FILL_RESERVE and fill_on() and not stop.is_set():
                time.sleep(30)
            if fill_on():
                limit = max(1, min(limit, free_bytes() - FILL_RESERVE))
        if first_batch:
            # перша частина після старту — маленька (≤ 500 МБ), щоб Google Фото почав вивантажувати
            # за 1–2 хв, а не чекав, поки скопіюються 6 ГБ
            limit = min(limit, FIRST_BATCH_BYTES); first_batch = False
        # місце: потрібна частина (або найбільший файл) + 1 ГБ запасу
        while (free_bytes() < (todo[i][2] + FILL_RESERVE if fill_on() else max(limit, todo[i][2]) + 1_000_000_000)
               and not stop.is_set()):
            time.sleep(30)
        no = next_batch_no()
        B = f"{no:05d}"
        bdir = f"{STAGE}/b{B}"
        sh(f"mkdir -p {bdir} && touch {STAGE}/.nomedia")
        bfile = os.path.join(STATE, f"batch_{B}.txt")
        open(bfile, "w").close()
        log(f"Частина {B}: копіюю на телефон (залишилось {len(todo) - i} файлів)...")
        rows, size_sum, touches = [], 0, []
        while i < len(todo) and not stop.is_set():
            key, src, size, origin = todo[i]
            if rows and (size_sum + size > limit or len(rows) >= MAX_BATCH_FILES):
                break
            # Google Фото вже все вивантажив і чекає — не набираємо повну частину, віддаємо скопійоване
            if rows and size_sum >= HANDOVER_BYTES and IDLE_PHONE.is_set() and not fill_on():
                log(f"  Телефон уже вільний — віддаю частину раніше ({size_sum // 1_000_000} МБ).")
                break
            if MAX_FILES and copied_files >= MAX_FILES:
                break
            while not COPY_OK.wait(5) and not stop.is_set():
                pass    # запис на телефон гальмує вивантаження — чекаємо кінця поточної частини
            # диск/NAS цього файлу відключений — не стоїмо: відкладаємо файл у кінець черги і беремо інші
            vol = volume_of(src)
            if vol and not _mounted(vol) and _others_ready(todo, i):
                deferred.add(key)
                todo.append(todo[i]); i += 1
                if vol not in deferred_vols:
                    deferred_vols.add(vol)
                    log(f"Диск «{os.path.basename(vol)}» недоступний — його файли відкладаю в кінець черги, беру інші.")
                continue
            src = real_path(src)
            if not wait_source(src):
                if stop.is_set():
                    break
                i += 1
                log(f"Файл не знайдено, пропускаю (наступного запуску спробую знову): {key}")
                continue
            i += 1
            name = f"NAS_{B}_{len(rows) + 1:04d}_{sanitize(os.path.basename(key))}"
            t_start = time.time()
            try:
                # зависле копіювання не чекаємо годину: щонайменше 0,5 МБ/с, але не менше 5 хв
                r = push_file(src, f"{bdir}/{name}", timeout=max(300, size / 5e5))
            except subprocess.TimeoutExpired:
                tries[key] = tries.get(key, 0) + 1
                log(f"Копіювання зависло: {key} — " + ("пробую ще раз." if tries[key] <= 2 else "пропускаю до наступного запуску."))
                wait_device()
                sh(f"rm -f '{bdir}/{name}'")
                if tries[key] <= 2:
                    i -= 1
                continue
            # не перевантажувати флеш-пам'ять телефона, поки Google Фото вивантажує
            pause = (size / (VIDEO_COPY_RATE if is_video else COPY_RATE) if UPLOADING.is_set() else 0) - (time.time() - t_start)   # телефон нічого не вивантажує — копіюємо на повній
            if pause > 0:
                time.sleep(pause)
            if r.returncode != 0:
                log(f"ПОМИЛКА копіювання: {key} ({origin}): {(r.stderr or r.stdout).strip()[-200:]}")
                wait_device()
                sh(f"rm -f '{bdir}/{name}'")   # недокопійований шматок не має потрапити в Google Фото
                continue
            ep = fix_epoch(key, src, fixes)
            if ep:
                touches.append(f"touch -m -d @{ep} {bdir}/{name}")
            rows.append((name, key, origin))
            size_sum += size
            copied_files += 1
            with open(bfile, "a", encoding="utf-8") as f:
                f.write(f"{name}\t{key}\t{origin}\n")
            if len(touches) >= 30:
                sh("; ".join(touches)); touches = []
        if touches:
            sh("; ".join(touches))
        if not rows:
            break
        log(f"Частина {B}: підготовлено {len(rows)} файлів, {size_sum // 1_000_000} МБ (чекає черги).")
        q.put((B, bdir, rows, size_sum))   # блокується, поки попередня ще чекає
    q.put(None)


# ---------------- вивантаження ----------------
def finish(B, rows, uncertain):
    paths = [f"{CAM}/{n}" for n, _, _ in rows]
    for k in range(0, len(paths), 40):
        sh("rm -f " + " ".join(paths[k:k + 40]))
    scan(paths)
    with open(DONE, "a", encoding="utf-8") as f:
        for _, key, _ in rows:
            f.write(key + "\n")
    if uncertain:
        with open(UNCERTAIN, "a", encoding="utf-8") as f:
            for _, key, _ in rows:
                f.write(key + "\n")
    log(f"Частина {B} завершена. Усього оброблено: {len(read_set(DONE))} / {TOTAL}")


MIN_FREE = int(os.environ.get("MIN_FREE", "6000000000"))
FILL_FLAG = os.path.join(STATE, "fill_phone")
FILL_RESERVE = 3_000_000_000   # у режимі «заповнити телефон» лишаємо на телефоні 3 ГБ — щоб Pixel «дихав»


def fill_on():
    """Режим «заповнити телефон»: частини йдуть у Google Фото одна за одною без очікування,
    поки на телефоні є місце, — щоб телефон мав роботу на кілька годин без Mac."""
    return os.path.exists(FILL_FLAG)


def phone_roomy():
    """Чи вистачає місця на телефоні, щоб копіювати наступну частину паралельно з вивантаженням."""
    try:
        f = sh("df /sdcard | tail -1", timeout=30).split()
        return int(f[3]) * 1024 >= MIN_FREE
    except Exception:
        return True


def wait_upload(B, size_sum, tx0, known_size=True, trust_ui=False, throttle=True):
    UI.clear()
    if not phone_roomy():   # копіюємо завжди, лише коли на телефоні мало місця — чекаємо
        COPY_OK.clear()
    try:
        nfiles = sum(1 for _ in open(os.path.join(STATE, f"batch_{B}.txt")))
    except Exception:
        nfiles = 999
    if nfiles <= 30 and size_sum >= 1e9:
        # частина з відео: копіювання 4 ГБ триває стільки ж, скільки вивантаження,
        # тож наступну частину готуємо одразу, інакше між частинами простій
        COPY_OK.set()
    try:
        return _wait_upload(B, size_sum, tx0, known_size, trust_ui, throttle)
    finally:
        COPY_OK.set()


def _wait_upload(B, size_sum, tx0, known_size=True, trust_ui=False, throttle=True):
    # залишки з минулого запуску довантажуються швидко — наступну частину тоді копіюємо на повній, щоб не було простою
    if throttle:
        UPLOADING.set()
    try:
        return _wait_upload_inner(B, size_sum, tx0, known_size, trust_ui)
    finally:
        UPLOADING.clear()


WAIT_ABORT = [None]   # умова, за якої спільне очікування кількох частин треба перервати (знову увімкнули «Заповнити телефон»)


def _wait_upload_inner(B, size_sum, tx0, known_size=True, trust_ui=False):
    prev, idle, minute = tx_bytes(), 0, 0
    acc = max(0, (prev or tx0) - tx0) if tx0 is not None else 0   # байти, накопичені поштучно (переживає скидання лічильника)
    sent = acc // 1_000_000
    ticks = 0
    while not stop.is_set():
        acc_min = acc
        for _ in range(6):           # заміри кожні 10 с — для живого прогресу на сторінці
            time.sleep(10)
            ticks += 1
            if WAIT_ABORT[0] and WAIT_ABORT[0]():
                return sent, None
            try:
                now = tx_bytes()
            except Exception:
                now = None
            if now is None or prev is None:
                prev = now; continue
            delta = now - prev if now >= prev else now   # лічильник скинувся (перезапуск Android/Wi-Fi)
            prev = now
            acc += max(0, delta)
            if known_size and acc >= COPY_GATE * size_sum:
                COPY_OK.set()
            # за лічильником Google Фото — лише коли частина вже наполовину вивантажена
            # (на початку Google ще не порахував нові файли і показує мале число)
            if UI.get("left") is not None and UI["left"] <= 30 and acc >= 0.5 * size_sum:
                COPY_OK.set()
            write_live(B, acc, size_sum, max(0, delta) / 10, minute)
            # біля кінця частини перевіряємо Google Фото кожні 10 с, а не щохвилини
            # залишки з минулого запуску (trust_ui): Google Фото їх уже бачив — перевіряємо одразу, з 20-ї секунди
            if (minute >= 3 or (trust_ui and ticks >= 2)) and (acc >= DONE_RATIO * size_sum or trust_ui or not known_size):
                read_photos_ui()
                if backup_complete():
                    log("  Google Фото показує «Backup complete».")
                    return acc // 1_000_000, False
        minute += 1
        wait_device()
        for n, k in purge_deleted().items():
            if n.startswith(f"NAS_{B}_") and k:
                size_sum = max(0, size_sum - SIZES.get(k, 0))   # видалений вручну файл уже не чекаємо
        try:
            photos_to_front()
            read_photos_ui()
        except Exception:
            pass
        rate = (acc - acc_min) // 60
        sent = acc // 1_000_000
        idle = idle + 1 if rate < IDLE_RATE else 0
        log(f"  хв {minute}: швидкість {rate // 1000} КБ/с, надіслано {sent} / {size_sum // 1_000_000} МБ")
        target = sent >= DONE_RATIO * size_sum / 1_000_000
        if (known_size and target and idle >= IDLE_DONE_MIN) or (not known_size and idle >= 4):
            return sent, False
        # фоновий трафік телефона може не дати «тиші» — тоді віримо самому Google Фото
        if (target or not known_size or trust_ui) and minute >= 3 and backup_complete():
            log("  Google Фото показує «Backup complete».")
            return sent, False
        # майже все надіслано (≥85 %), 2 хв тиші і Google Фото пише «Backup complete» — частина готова.
        # Решта різниці — стиснення/дублікати, а не невивантажені файли: не чекаємо 7 хв і не пишемо в uncertain.
        if known_size and sent >= 0.85 * size_sum / 1_000_000 and idle >= 2 and backup_complete():
            log(f"  Надіслано {sent} з {size_sum // 1_000_000} МБ, Google Фото показує «Backup complete» — частина готова.")
            return sent, False
        # Google Фото сам рахує файли: «лишилось 0» і «Backup complete» після хоча б половини байтів —
        # частина готова (решту він не надсилав, бо такі файли вже є в хмарі, напр. з iPhone).
        if known_size and UI.get("left") == 0 and sent >= 0.5 * size_sum / 1_000_000 and idle >= 2 and backup_complete():
            log(f"  Google Фото: лишилось 0 файлів і «Backup complete» (надіслано {sent} з {size_sum // 1_000_000} МБ, "
                f"решта вже була в хмарі) — частина готова.")
            return sent, False
        # Google Фото інколи «не помічає» нові файли: пише «Backup complete», а нічого не йде.
        # Після 4 хв такої тиші перезапускаємо його (і далі кожні 10 хв, поки не зрушить).
        if not target and idle >= 4 and idle % 10 == 4 and backup_complete():
            restart_photos("показує «Backup complete», але файли частини не вивантажуються")
        elif idle and idle % 15 == 0 and not target:   # 15 хв тиші до кінця частини — можливо, Фото завис
            # перший раз — перезапуск Google Фото; якщо й після нього тиша — телефон завис, перезавантажуємо
            if idle >= 30 and reboot_phone(f"{idle} хв без вивантаження, перезапуск Google Фото не допоміг"):
                pass
            else:
                restart_photos("15 хв без вивантаження")
        # Google Фото після перезапуску все одно пише «Backup complete» і нічого не шле —
        # отже решта файлів уже є в хмарі (точні дублікати). Не чекаємо повну годину.
        if not target and idle >= DUP_GIVEUP_MIN and backup_complete():
            log(f"  {idle} хв тиші, Google Фото показує «Backup complete» навіть після перезапуску — "
                f"решта, схоже, вже в хмарі (надіслано {sent} МБ). Записую їх у uncertain.txt.")
            return sent, True
        if idle >= IDLE_GIVEUP_MIN:
            log(f"  {IDLE_GIVEUP_MIN} хв тиші, надіслано лише {sent} МБ — схоже, файли вже були в хмарі. "
                f"Записую їх у uncertain.txt.")
            return sent, True
        if minute >= MAX_WAIT_MIN:
            log("  Перевищено час очікування."); return sent, True
    return sent, True


def adopt_leftovers(abort_if=None):
    """Файли попереднього запуску, що лишились у DCIM/Camera: дочекатися їх і завершити.
    abort_if — якщо під час спільного очікування ця умова стала істинною, повертає "aborted" і нічого не прибирає."""
    purge_deleted(force=True)
    names = [l.strip() for l in sh(f"ls {CAM}").splitlines() if l.strip().startswith("NAS_")]
    if not names:
        return
    by_batch = {}
    for n in names:
        by_batch.setdefault(n.split("_")[1], []).append(n)
    if len(by_batch) > 1:
        # кілька частин одразу: Google Фото вантажить їх упереміш, тож чекаємо на всі разом і завершуємо всі разом
        allrows, total = {}, 0
        for B, ns in by_batch.items():
            bfile = os.path.join(STATE, f"batch_{B}.txt")
            m = {}
            if os.path.exists(bfile):
                for l in open(bfile, encoding="utf-8"):
                    p = l.rstrip("\n").split("\t")
                    if len(p) >= 2:
                        m[p[0]] = (p[0], p[1], p[2] if len(p) > 2 else "nas")
            allrows[B] = [m[n] for n in ns if n in m]
            total += sum(SIZES.get(r[1], 0) for r in allrows[B])
        bs = sorted(by_batch)
        nf = sum(len(v) for v in by_batch.values())
        MULTI.clear(); MULTI.update(parts=[int(bs[0]), int(bs[-1])], files=nf)
        log(f"Частини {bs[0]}–{bs[-1]}: на телефоні {nf} файлів, {total // 1_000_000} МБ — "
            f"чекаю, поки Google Фото вивантажить усе.")
        photos_to_front()
        WAIT_ABORT[0] = abort_if
        try:
            sent, unc = wait_upload(bs[-1], total, tx_bytes() or 0, trust_ui=True, throttle=False)
        finally:
            MULTI.clear(); WAIT_ABORT[0] = None
        if unc is None:
            log("Режим «Заповнити телефон» знову увімкнено — продовжую заповнювати, вивантажене приберу пізніше.")
            return "aborted"
        log(f"Частини {bs[0]}–{bs[-1]}: надіслано через Wi-Fi ~{sent} МБ.")
        for B in bs:
            if allrows[B]:
                finish(B, allrows[B], unc)
            else:
                ns = by_batch[B]
                for k in range(0, len(ns), 40):
                    sh("rm -f " + " ".join(f"{CAM}/{n}" for n in ns[k:k + 40]))
                scan([f"{CAM}/{n}" for n in ns])
        return
    for B, ns in sorted(by_batch.items()):
        bfile = os.path.join(STATE, f"batch_{B}.txt")
        rows = []
        if os.path.exists(bfile):
            m = {}
            for l in open(bfile, encoding="utf-8"):
                p = l.rstrip("\n").split("\t")
                if len(p) >= 2:
                    m[p[0]] = (p[0], p[1], p[2] if len(p) > 2 else "nas")
            rows = [m[n] for n in ns if n in m]
        # скільки вже надіслано для цієї частини до перезапуску (з журналу)
        prior, started = 0, False
        for l in open(LOG, encoding="utf-8"):
            if f"Частина {B}: скопійовано" in l:
                started, prior = True, 0
            elif started:
                m = re.search(r"хв \d+: .*надіслано (\d+) / (\d+) МБ", l)
                if m and int(m.group(2)) > 0:
                    prior = int(m.group(1))
                elif "Частина" in l and f"Частина {B}" not in l and "копіюю" not in l and "підготовлено" not in l:
                    pass
        size_sum = sum(SIZES.get(r[1], 0) for r in rows)
        log(f"Частина {B}: на телефоні лишилось {len(ns)} файлів з минулого запуску — "
            f"чекаю, поки Google Фото їх довантажить (уже надіслано ~{prior} МБ"
            + (f" із {size_sum // 1_000_000} МБ)." if size_sum else ")."))
        photos_to_front()
        tx_now = tx_bytes() or 0
        if size_sum and started:
            sent, unc = wait_upload(B, size_sum, tx_now - prior * 1_000_000, trust_ui=True, throttle=False)
        else:
            sent, unc = wait_upload(B, 0, tx_now, known_size=False, trust_ui=True, throttle=False)
            unc = True
        log(f"Частина {B}: надіслано через Wi-Fi ~{sent} МБ (довантаження).")
        if rows:
            finish(B, rows, unc)
        else:
            for k in range(0, len(ns), 40):
                sh("rm -f " + " ".join(f"{CAM}/{n}" for n in ns[k:k + 40]))
            scan([f"{CAM}/{n}" for n in ns])


def main():
    global TOTAL
    if not os.path.exists(WORK):
        log("Немає списку файлів — додайте папки і натисніть «Сканувати» в налаштуваннях"); sys.exit(1)
    work = []
    for l in open(WORK, encoding="utf-8"):
        p = l.rstrip("\n").split("\t")
        if len(p) >= 4 and p[2].isdigit():
            work.append((p[0], p[1], int(p[2]), p[3]))
    for extra in (os.path.join(STATE, "extra.tsv"),     # додаткові списки (якщо є — від старих версій)
                  os.path.join(STATE, "takeout.tsv")):
        if not os.path.exists(extra):
            continue
        for l in open(extra, encoding="utf-8"):
            p = l.rstrip("\n").split("\t")
            if len(p) >= 4 and p[2].isdigit():
                work.append((p[0], p[1], int(p[2]), p[3]))
    TOTAL = len(work)
    SIZES.update({w[0]: w[2] for w in work})
    done = read_set(DONE)
    sk = os.path.join(STATE, "user_skipped.txt")   # файли, які користувач попросив не вивантажувати
    skip_user = {l.split("\t")[0] for l in open(sk, encoding="utf-8")} if os.path.exists(sk) else set()
    todo = [w for w in work if w[0] not in done and w[0] not in skip_user]
    # черга — по папках, у порядку шляхів; обрані на сторінці «Файли» папки йдуть першими (див. apply_priority)
    todo.sort(key=lambda w: w[1].lower())
    log(f"Старт. У списку роботи: {TOTAL} файлів, залишилось {len(todo)}.")
    wait_device()
    photos_to_front()
    sh(f"rm -rf {STAGE}")   # недоготовані частини просто перекопіюються
    # файли, що вже лежать у Camera з минулого запуску, не копіюємо вдруге
    on_phone = {l.strip() for l in sh(f"ls {CAM}").splitlines() if l.strip().startswith("NAS_")}
    if on_phone:
        keys = set()
        for bf in glob.glob(os.path.join(STATE, "batch_*.txt")):
            for l in open(bf, encoding="utf-8"):
                p = l.rstrip("\n").split("\t")
                if len(p) >= 2 and p[0] in on_phone:
                    keys.add(p[1])
        todo = [w for w in todo if w[0] not in keys]
        EXCLUDE.update(keys)
    EXCLUDE.update(skip_user)
    q = queue.Queue(maxsize=1)
    threading.Thread(target=ui_watcher, daemon=True).start()
    t = threading.Thread(target=copier, args=(todo, q), daemon=True)
    t.start()                # наступна частина готується, поки довантажуються залишки
    filled = False   # на телефоні лежать частини, покладені в режимі «заповнити телефон»
    fill_at = [0.0]  # коли поклали останню таку частину
    fill_info = {}
    left_names = [l.strip() for l in sh(f"ls {CAM}").splitlines() if l.strip().startswith("NAS_")] if fill_on() else []
    if left_names:
        # перезапуск у режимі заповнення: те, що вже на телефоні, — частина заповнення; не чекаємо, заповнюємо далі
        bs = sorted({n.split("_")[1] for n in left_names})
        size0 = 0
        for B in bs:
            try:
                for l in open(os.path.join(STATE, f"batch_{B}.txt"), encoding="utf-8"):
                    p_ = l.rstrip("\n").split("\t")
                    if len(p_) >= 2 and p_[0] in left_names:
                        size0 += SIZES.get(p_[1], 0)
            except Exception:
                pass
        fill_info.update(first=int(bs[0]), last=int(bs[-1]), files=len(left_names), size=size0, tx0=tx_bytes() or 0)
        filled = True; fill_at[0] = time.time()
        log(f"Режим «Заповнити телефон»: на телефоні вже {len(left_names)} файлів (частини {bs[0]}–{bs[-1]}) — заповнюю далі.")
        purge_deleted(force=True)
    else:
        adopt_leftovers()

    def fill_live():
        """Сторінка прогресу: усі частини, покладені в режимі заповнення, — одна спільна черга."""
        try:
            now = tx_bytes() or 0
            sent = max(0, now - fill_info["tx0"])
            prev = fill_info.get("prev")
            rate = (now - prev[0]) / max(1, time.time() - prev[1]) if prev and now >= prev[0] else 0
            fill_info["prev"] = (now, time.time())
            MULTI.clear(); MULTI.update(parts=[fill_info["first"], fill_info["last"]], files=fill_info["files"], fill=True)
            write_live(f'{fill_info["last"]:05d}', sent, fill_info["size"], rate, None)
            MULTI.clear()
        except Exception:
            pass
    while True:
        IDLE_PHONE.set()      # телефону нема чого вивантажувати — копіювальник віддасть те, що вже є
        # у режимі заповнення телефон увесь час вивантажує — копіюємо з тим самим обмеженням, що й звичайно,
        # інакше запис на повній швидкості забиває памʼять і диск телефона, і Google Фото зависає
        if filled and fill_on():
            UPLOADING.set()
        elif not filled:
            UPLOADING.clear()
        try:
            item = q.get(timeout=30)
        except queue.Empty:
            if filled:
                purge_deleted()
                fill_live()
                # сторож: у режимі заповнення ніхто не чекає частину поштучно, тож завислий Google Фото
                # («Checking time remaining», 0 КБ/с) треба помітити тут
                now_tx = tx_bytes() or 0
                if now_tx > fill_info.get("stx", 0) + 5_000_000 or now_tx + 1_000_000_000 < fill_info.get("stx", 0):
                    fill_info["stx"], fill_info["st"], fill_info["sr"] = now_tx, time.time(), 0
                elif time.time() - fill_info.setdefault("st", time.time()) > 600:
                    read_photos_ui()
                    if not backup_complete():
                        if fill_info.get("sr", 0) >= 1 and reboot_phone("Режим «Заповнити телефон»: 20 хв без вивантаження, перезапуск Google Фото не допоміг"):
                            fill_info["sr"] = 0
                        else:
                            restart_photos("Режим «Заповнити телефон»: 10 хв без вивантаження")
                            fill_info["sr"] = fill_info.get("sr", 0) + 1
                    fill_info["stx"], fill_info["st"] = now_tx, time.time()
            if filled and fill_on() and time.time() - fill_at[0] > 600:
                # нових частин 10+ хв немає (телефон повний або черга скінчилась), а Google Фото все вивантажив
                # (двічі поспіль, з хвилинним інтервалом) — прибираю вивантажене і заповнюю телефон знову
                photos_to_front(); read_photos_ui()
                if backup_complete():
                    time.sleep(60); read_photos_ui()
                    if backup_complete():
                        log("Режим «Заповнити телефон»: Google Фото все вивантажив — прибираю вивантажене з телефона і дозаповнюю.")
                        adopt_leftovers(); filled = False
            if filled and not fill_on():
                log("Режим «Заповнити телефон» вимкнено — чекаю, поки Google Фото вивантажить усе, що вже на телефоні, далі — по одній частині.")
                if adopt_leftovers(abort_if=fill_on) != "aborted":
                    filled = False
            continue
        IDLE_PHONE.clear()
        if item is None:
            break
        B, bdir, rows, size_sum = item
        wait_device()
        if fill_on():
            COPY_OK.set()
            sh(f"mv {bdir}/* {CAM}/ && rmdir {bdir}")
            log(f"Частина {B}: скопійовано {len(rows)} файлів, {size_sum // 1_000_000} МБ. "
                f"Режим «Заповнити телефон» — не чекаю вивантаження, готую наступну (вільно {free_bytes() // 1_000_000_000} ГБ).")
            scan([f"{CAM}/{n}" for n, _, _ in rows])
            photos_to_front()
            if not filled:
                fill_info.update(first=int(B), files=0, size=0, tx0=tx_bytes() or 0)
            fill_info.update(last=int(B), files=fill_info["files"] + len(rows), size=fill_info["size"] + size_sum)
            filled = True; fill_at[0] = time.time()
            fill_live()
            continue
        if filled:
            log("Режим «Заповнити телефон» вимкнено — чекаю, поки Google Фото вивантажить усе, що вже на телефоні, далі — по одній частині.")
            if adopt_leftovers(abort_if=fill_on) == "aborted":
                log(f"Частина {B}: скопійовано {len(rows)} файлів, {size_sum // 1_000_000} МБ — кладу на телефон у режимі заповнення.")
                # поки чекали, режим знову увімкнули — цю частину кладемо одразу, як у режимі заповнення
                sh(f"mv {bdir}/* {CAM}/ && rmdir {bdir}")
                scan([f"{CAM}/{n}" for n, _, _ in rows]); photos_to_front()
                fill_info.update(last=int(B), files=fill_info["files"] + len(rows), size=fill_info["size"] + size_sum)
                fill_at[0] = time.time(); fill_live()
                continue
            filled = False
        if not phone_roomy():
            COPY_OK.clear()   # мало місця на телефоні — не копіювати, поки частина вивантажується
        tx0 = tx_bytes() or 0
        sh(f"mv {bdir}/* {CAM}/ && rmdir {bdir}")
        log(f"Частина {B}: скопійовано {len(rows)} файлів, {size_sum // 1_000_000} МБ. Сканую...")
        scan([f"{CAM}/{n}" for n, _, _ in rows])
        photos_to_front()
        sent, unc = wait_upload(B, size_sum, tx0)
        log(f"Частина {B}: надіслано через Wi-Fi ~{sent} МБ із {size_sum // 1_000_000} МБ.")
        finish(B, rows, unc)
    if filled:
        adopt_leftovers()
    left = len([w for w in work if w[0] not in read_set(DONE)])
    log("Готово: усі файли оброблено." if left == 0 else f"Зупинено. Залишилось {left} файлів.")


if __name__ == "__main__":
    _save_attn()   # старі вимоги з минулого запуску не актуальні
    # запущений у фоні процес успадковує «ігнорувати Ctrl-C» — тоді «Зупинити» не діяло і рушій вбивали через 30 с
    signal.signal(signal.SIGINT, signal.default_int_handler)
    if plat:
        plat.on_interrupt(signal.default_int_handler)   # «Зупинити» на Windows (Ctrl-Break) — як Ctrl-C
        plat.keep_awake(True)                          # Windows не засинає, поки йде бекап
    try:
        main()
    except KeyboardInterrupt:
        stop.set()
        log("Зупинено вручну (Ctrl-C). Наступний запуск продовжить з місця зупинки.")
