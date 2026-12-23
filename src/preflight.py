"""Перевірка Pixel перед стартом бекапу: мова, акаунт, чи ввімкнено бекап, чи діє безліміт, версія Google Фото.

Лише читає екрани Google Фото (відкриває «Backup settings»), нічого в них не перемикає і не натискає «Назад».
Результат: список {id, ok: True / False / None (не вдалось перевірити), title, hint, block}.
Якщо екран не впізнано — це попередження, а не заборона: інакше зміна тексту в Google зупинила б бекап."""
import json, os, re, threading, time
import xml.etree.ElementTree as ET

import plat

PHOTOS = "com.google.android.apps.photos"
FRESH = 12 * 3600          # після вдалої перевірки екрани не відкриваємо знову пів доби
LOCK = threading.Lock()
OFF = re.compile(r"back ?up is off|turn on back ?up", re.I)
# Безліміт для Pixel за правилами Google: 2016 — оригінали; від Pixel 2 до Pixel 5 — лише «Storage saver» (фото до 16 Мп,
# відео до 1080p); Pixel 5a, 6 і новіші — безліміту немає.
FREE_SAVER = re.compile(r"Pixel (2|3|3a|4)( XL)?|Pixel 4a( \(5G\)| 5G)?|Pixel 5", re.I)
QUALITY = (("original", re.compile(r"original( quality)?\b", re.I)), ("saver", re.compile(r"(storage saver|high quality)\b", re.I)),
           ("express", re.compile(r"express( quality)?\b", re.I)))
NOCHARGE = re.compile(r"unlimited .*(at no charge|for free)", re.I)


def tier(model):
    """Який безліміт має телефон: "original", "saver" або None."""
    m = (model or "").strip()
    return "original" if m in ("Pixel", "Pixel XL") else "saver" if FREE_SAVER.fullmatch(m) else None


def read_quality(texts):
    """Обрана якість бекапу: рядок одразу під «Backup quality». Згадки якості деінде (реклама, пояснення) не рахуються."""
    for i, t in enumerate(texts):
        if re.fullmatch(r"(back ?up|upload) (quality|size)", t.strip(), re.I):
            for nxt in texts[i + 1:i + 2]:
                return next((k for k, rx in QUALITY if rx.match(nxt.strip())), None)
    return None


def saver_mode(state, model):
    """Чи стискає Google Фото файли на цьому телефоні: тоді надіслано буде менше, ніж важать файли."""
    d = last(state)
    q = (d.get("deep") or {}).get("quality") if d.get("model") == model else None
    return q in ("saver", "express") or (q is None and tier(model) == "saver")


def nodes(xml):
    """[(текст, опис, id, (x, y))] з uiautomator."""
    out = []
    try:
        root = ET.fromstring(xml[xml.index("<?xml") if "<?xml" in xml else xml.index("<hierarchy"):].strip())
    except (ValueError, ET.ParseError):
        return out
    for n in root.iter("node"):
        b = re.findall(r"-?\d+", n.get("bounds") or "")
        if len(b) == 4:
            x1, y1, x2, y2 = map(int, b)
            out.append((n.get("text") or "", n.get("content-desc") or "", (n.get("resource-id") or "").split("/")[-1], ((x1 + x2) // 2, (y1 + y2) // 2)))
    return out


def read_settings(ns):
    """Що видно на сторінці «Backup settings». None — це не вона."""
    texts = [t for t, _, _, _ in ns if t]
    if "Backup settings" not in texts and not any(re.fullmatch(r"Back ?up is (on|off)", t, re.I) for t in texts):
        return None
    joined = "\n".join(texts)
    on = False if OFF.search(joined) else True if re.search(r"back ?up is on", joined, re.I) else None
    mail = next((t for t in texts if re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", t)), None)
    return {"on": on, "account": mail, "unlimited": bool(NOCHARGE.search(joined)), "quality": read_quality(texts)}


def deep(sh):
    """Відкриває Google Фото → акаунт → Backup і читає сторінку. {} — не вдалось."""
    was_off = "Awake" not in sh("dumpsys power | grep mWakefulness=")

    def dump():
        sh("uiautomator dump /sdcard/pf.xml >/dev/null 2>&1", 30)
        return nodes(sh("cat /sdcard/pf.xml"))

    def wait(cond, n=3):
        for _ in range(n):
            time.sleep(1.5)
            ns = dump()
            r = cond(ns)
            if r:
                return r
        return None

    try:
        sh("input keyevent 224; wm dismiss-keyguard")
        sh(f"am start -n {PHOTOS}/.home.HomeActivity -f 0x14000000 >/dev/null 2>&1")
        disc = wait(lambda ns: next(((d, p) for t, d, i, p in ns if i == "selected_account_disc"), None)
                    or next((("signin", p) for t, d, i, p in ns if t in ("Sign in", "Sign in again")), None))
        if not disc:
            return {}
        if disc[0] == "signin" or not re.search(r"Signed in|@", disc[0]):
            return {"signed_out": True} if disc[0] == "signin" else {}
        sh(f"input tap {disc[1][0]} {disc[1][1]}")

        def menu(ns):
            if any(OFF.search(t) for t, _, _, _ in ns):
                return "off"             # не натискаємо: це могло б увімкнути бекап без відома людини
            return next((p for t, _, _, p in ns if t == "Backup"), None)
        m = wait(menu)
        if not m:
            return {}
        if m == "off":
            return {"on": False}
        sh(f"input tap {m[0]} {m[1]}")
        return wait(read_settings) or {}
    finally:
        sh(f"am start -n {PHOTOS}/.home.HomeActivity -f 0x14000000 >/dev/null 2>&1")
        if was_off:
            sh("input keyevent 223")


def judge(f, prev=None):
    """Факти з телефона → список перевірок. Чиста функція (для тестів)."""
    out = []
    add = lambda i, ok, title, hint="", block=False: out.append({"id": i, "ok": ok, "title": title, "hint": hint, "block": block and ok is False})
    if not f.get("version"):
        add("photos", False, "Google Фото не знайдено", "Встановіть Google Фото на Pixel і увійдіть в акаунт.", True)
        return out
    if not f["lang"].lower().startswith("en"):
        add("lang", False, "Мова телефона не англійська",
            "На Pixel: Settings → System → Languages & input → Languages — поставте English першою. Програма читає англійські написи Google Фото.", True)
        return out                       # інших написів не прочитаємо
    add("lang", True, "Мова телефона — англійська")
    d = f.get("deep") or {}
    if d.get("signed_out"):
        add("account", False, "У Google Фото не виконано вхід", "Увійдіть на Pixel в акаунт, куди мають потрапляти фото.", True)
        return out
    if d.get("on") is False:
        add("backup", False, "У Google Фото вимкнено резервне копіювання", "На Pixel: Google Фото → фото профілю → Backup → увімкніть.", True)
        return out
    if d.get("on") is None:
        add("screen", None, "Не вдалося прочитати налаштування Google Фото",
            "Можливо, екран заблоковано або застосунок оновився. Бекап запуститься, але перевірте на Pixel самі: бекап увімкнено, акаунт правильний.")
        return out
    add("backup", True, "Резервне копіювання увімкнено")
    was = (prev or {}).get("account")
    if d.get("account") and was and was != d["account"]:
        add("account", False, "Акаунт Google Фото змінився", "Раніше фото йшли в інший акаунт. Якщо так і треба — натисніть «Почати все одно».", True)
    elif d.get("account"):
        add("account", True, "Акаунт")
    q, kind = d.get("quality"), f.get("tier")
    if kind == "saver":
        if q in ("original", "express"):
            add("quality", False, "На цьому Pixel безліміт діє лише в якості Storage saver",
                "На Pixel: Google Фото → фото профілю → Backup → Backup quality → Storage saver. Інакше фото займатимуть місце в акаунті.", True)
        elif q == "saver":
            add("quality", True, "Безліміт діє, але зі стисненням",
                "Фото зменшуються до 16 Мп, відео — до 1080p. Оригінали залишайте на комп’ютері або диску.")
        else:
            add("quality", None, "Не вдалося прочитати якість бекапу",
                "Перевірте на Pixel: Google Фото → фото профілю → Backup → Backup quality має бути Storage saver. З Original quality фото займатимуть місце в акаунті.")
    elif kind is None:
        add("quality", None, "Для цього телефона безліміту немає", "Фото й відео займатимуть місце в акаунті Google. Безліміт мають лише Pixel від 2016 року до Pixel 5.")
    elif q in ("saver", "express"):
        add("quality", False, "Google Фото стискає фото", "На Pixel: Google Фото → фото профілю → Backup → Backup quality → Original quality.", True)
    elif d.get("unlimited"):
        add("quality", True, "Безліміт для цього Pixel діє")
    else:
        add("quality", None, "Не видно напису про безліміт", "Перевірте в Google Фото, чи фото не займають місце в акаунті.")
    return out


def _path(state):
    return os.path.join(state, "preflight.json")


def last(state):
    try:
        return json.load(open(_path(state), encoding="utf-8"))
    except Exception:
        return {}


def blocked(checks):
    return [c for c in checks if c["block"]]


def run(state, adb, serial, force=False, accept=False):
    """accept — людина натиснула «Почати все одно»: новий акаунт запам'ятовуємо як правильний."""
    def sh(c, timeout=15):
        try:
            return plat.run([adb, "-s", serial, "shell", c], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout).stdout.strip()
        except Exception:
            return ""
    with LOCK:
        prev = last(state)
        if accept and prev.get("seen_account"):
            prev["account"] = prev["seen_account"]
        ver = re.search(r"versionName=(\S+)", sh(f"dumpsys package {PHOTOS} | grep -m1 versionName="))
        lang = sh("settings get system system_locales")
        lang = lang if lang and lang != "null" else sh("getprop persist.sys.locale") or sh("getprop ro.product.locale")
        if not lang:                     # телефон не відповів — це не привід щось забороняти
            return prev.get("checks") or []
        f = {"version": ver.group(1) if ver else "", "lang": lang, "model": sh("getprop ro.product.model")}
        f["tier"] = tier(f["model"])
        good = prev.get("deep_ok") and prev.get("version") == f["version"] and prev.get("serial") == sh("getprop ro.serialno")
        if good and not force and time.time() - prev.get("deep_at", 0) < FRESH:
            f["deep"], at = prev.get("deep"), prev["deep_at"]
        else:
            f["deep"] = None
            if f["version"] and f["lang"].lower().startswith("en"):
                f["deep"] = deep(sh)
                if not f["deep"]:        # рушій міг саме погасити екран або повернути сторінку бекапу — ще раз
                    time.sleep(2)
                    f["deep"] = deep(sh)
            at = time.time()
        checks = judge(f, prev)
        d = f["deep"] or {}
        ok = not any(c["ok"] is not True and not (c["id"] == "quality" and f["tier"] is None) for c in checks)
        now = {"at": time.time(), "deep_at": at, "deep_ok": ok, "deep": f["deep"], "version": f["version"], "model": f["model"], "serial": sh("getprop ro.serialno"),
               "account": prev.get("account") or d.get("account"), "seen_account": d.get("account") or prev.get("seen_account"), "checks": checks}
        tmp = _path(state) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(now, fh, ensure_ascii=False)
        os.replace(tmp, _path(state))
        return checks
