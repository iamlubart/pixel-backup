#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Локальна сторінка прогресу для run.sh (NAS -> Pixel -> Google Фото).

Запускає його start_server.sh; окремо: PB_STATE=<папка даних> python3 dashboard.py
Відкрити: http://127.0.0.1:8777
Нічого не змінює: лише читає журнали скрипта, розміри файлів на NAS і стан телефона.
"""
import json, os, re, subprocess, sys, threading, time, glob, random, tempfile, urllib.parse
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import control  # noqa: E402
STATE = control.STATE
SRC = ""
ADB = control.find_adb() or "adb"
WORK = os.path.join(STATE, "work.tsv")
SKIPPED = os.path.join(STATE, "skipped.tsv")
DONE = os.path.join(STATE, "done.txt")
LOG = os.path.join(STATE, "log.txt")
SIZES = os.path.join(STATE, "sizes.tsv")
PORT = int(os.environ.get("PB_PORT", "8777"))

sizes = {}
sizes_lock = threading.Lock()
sizes_state = {"ready": False, "counted": 0}
phone = {"t": 0, "data": None}


def read_lines(p):
    try:
        with open(p, encoding="utf-8", errors="replace") as f:
            t = f.read().split("\n")       # не splitlines(): у назвах бувають інші знаки кінця рядка
        return t[:-1] if t and not t[-1] else t
    except FileNotFoundError:
        return []


work_cache = {"mtime": None, "sizes": {}, "origin": {}, "skip": {}}


def load_work():
    """Читає work.tsv і skipped.tsv (кешує, поки файли не змінились)."""
    try:
        ex = os.path.join(STATE, "extra.tsv")
        tk = os.path.join(STATE, "takeout.tsv")
        m = (os.path.getmtime(WORK), os.path.getmtime(SKIPPED) if os.path.exists(SKIPPED) else 0,
             os.path.getmtime(ex) if os.path.exists(ex) else 0,
             os.path.getmtime(tk) if os.path.exists(tk) else 0)
    except OSError:
        return work_cache
    if m != work_cache["mtime"]:
        sizes_, origin = {}, {}
        for line in read_lines(WORK) + read_lines(os.path.join(STATE, "extra.tsv")) + read_lines(os.path.join(STATE, "takeout.tsv")):
            p = line.split("\t")
            if len(p) >= 4 and p[2].isdigit():
                sizes_[p[0]] = int(p[2]); origin[p[0]] = p[3]
        skip = {"live": [0, 0], "dup": [0, 0]}
        for line in read_lines(SKIPPED):
            p = line.split("\t")
            if len(p) >= 3 and p[1] in skip:
                skip[p[1]][0] += 1
                if p[1] == "live" and p[2].isdigit():
                    skip["live"][1] += int(p[2])
                elif p[1] == "dup":
                    skip["dup"][1] += sizes_.get(p[2], 0)
        work_cache.update(mtime=m, sizes=sizes_, origin=origin, skip=skip)
    return work_cache


def adb(*args, timeout=8):
    try:
        r = subprocess.run([control.find_adb() or ADB, *args], capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=timeout)
        return r.stdout
    except Exception:
        return ""


LAST_WIFI = {}
BAT = []          # (час, % батареї), поки телефон не заряджається


def _phone_ui():
    try:
        d = json.load(open(os.path.join(STATE, "phone_ui.json"), encoding="utf-8"))
        return d if time.time() - d.get("t", 0) < 120 else None
    except Exception:
        return None


def phone_status():
    if time.time() - phone["t"] < 20 and phone["data"] is not None:
        return phone["data"]
    try:
        import wifiadb
        serial, link = wifiadb.pick(ADB, STATE, manage=wifiadb.enabled(STATE))   # на кабелі — вмикає Wi-Fi-режим
        usb = [x for x, st in wifiadb.devices(ADB) if st == "device" and ":" not in x]
        ul = wifiadb.usb_link(usb[0]) if usb else None
        d = {"usb": ({"name": ul[0], "mbps": ul[1]} if ul else None),
             "connected": bool(serial), "via": link, "wifi_mode": wifiadb.enabled(STATE),
             "ip": wifiadb.info(STATE).get("ip")}
    except ImportError:
        d = {"connected": adb("get-state").strip() == "device"}
    if d["connected"]:
        df = adb("shell", "df", "-k", "/sdcard").splitlines()
        if len(df) >= 2:
            p = df[-1].split()
            try:
                d["total_gb"] = int(p[1]) / 1e6 * 1.024
                d["free_gb"] = int(p[3]) / 1e6 * 1.024
            except (ValueError, IndexError):
                pass
        bat = adb("shell", "dumpsys", "battery")
        m = re.search(r"level: (\d+)", bat)
        if m:
            d["battery"] = int(m.group(1))
        d["charging"] = bool(re.search(r"(AC|USB|Wireless) powered: true", bat))
        # як швидко сідає батарея без зарядки: % за хвилину за останні 30 хв
        if d.get("battery") is not None:
            if d["charging"]:
                BAT.clear()
            else:
                now = time.time()
                BAT.append((now, d["battery"]))
                while BAT and now - BAT[0][0] > 1800:
                    BAT.pop(0)
                t0, l0 = BAT[0]
                if now - t0 >= 300 and l0 > d["battery"]:
                    d["drain"] = (l0 - d["battery"]) / ((now - t0) / 60)
                    d["left_min"] = d["battery"] / d["drain"]
        d["temp"] = None
        m = re.search(r"temperature: (\d+)", bat)
        if m:
            d["temp"] = int(m.group(1)) / 10
        wifi = adb("shell", "f=/sdcard/.w$$.txt; dumpsys wifi > $f; grep -m1 -E 'Wi-Fi is' $f; grep -m1 mWifiInfo $f; rm -f $f")
        d["wifi"] = ("Wi-Fi is enabled" in wifi) if "Wi-Fi is" in wifi else LAST_WIFI.get("wifi")   # не прочиталось — беремо останнє відоме
        if "Wi-Fi is" in wifi:
            LAST_WIFI["wifi"] = d["wifi"]
        for key, rx in (("link", r"Tx Link speed: (\d+)Mbps"), ("rssi", r"RSSI: (-?\d+)"), ("freq", r"Frequency: (\d+)MHz")):
            m = re.search(rx, wifi)
            if m:
                d[key] = LAST_WIFI[key] = int(m.group(1))
            elif key in LAST_WIFI:
                d[key] = LAST_WIFI[key]
        # фактична швидкість відправки з телефона: різниця лічильника wlan0 між замірами
        m = re.search(r"wlan0:\s*\d+\s+\d+(?:\s+\d+){6}\s+(\d+)", adb("shell", "cat", "/proc/net/dev"))
        if m:
            tx, now = int(m.group(1)), time.time()
            pt = phone.get("tx")
            if pt and tx >= pt[0] and now > pt[1]:
                d["up"] = (tx - pt[0]) / (now - pt[1])
            phone["tx"] = (tx, now)
    phone.update(t=time.time(), data=d)
    return d


TS = r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) "


def ts(s):
    return datetime.strptime(s, "%Y-%m-%d %H:%M:%S").timestamp()


def sync_status():
    """Стан копіювання NAS → диск із sync.log."""
    p = os.path.join(STATE, "sync.log")
    if not os.path.exists(p):
        return None
    last, errs, done = None, 0, None
    for l in read_lines(p):
        if "ПОМИЛКА" in l:
            errs += 1
        elif "ГОТОВО" in l:
            done = l[20:].strip()
        m = re.search(r"(\d+)/(\d+) файлів · ([\d.]+)/([\d.]+) ГБ · ([\d.]+) МБ/с · залишилось ≈ (.+)$", l)
        if m:
            last = dict(t=ts(l[:19]), files=int(m.group(1)), files_total=int(m.group(2)),
                        gb=float(m.group(3)), gb_total=float(m.group(4)), mbs=float(m.group(5)), left=m.group(6).strip())
    running = subprocess.run(["pgrep", "-f", "sync_nas_to_disk"], capture_output=True).returncode == 0
    return dict(last=last, errors=errs, done=done, running=running)


BASE_CACHE = {"m": None, "v": frozenset()}
DONE_LOCK = threading.Lock()
BASE_F = os.path.join(STATE, "session_base.txt")      # що вже було у хмарі, коли завершився попередній бекап
SESS_F = os.path.join(STATE, "sessions.json")         # історія завершених бекапів


def user_skipped():
    """Файли, які користувач попросив не вивантажувати."""
    return {l.split("\t")[0] for l in read_lines(os.path.join(STATE, "user_skipped.txt")) if l.strip()}


def session_base():
    try:
        m = os.stat(BASE_F).st_mtime_ns
    except OSError:
        return frozenset()
    if BASE_CACHE["m"] != m:
        BASE_CACHE.update(m=m, v=frozenset(read_lines(BASE_F)))
    return BASE_CACHE["v"]


def sessions():
    try:
        hist = json.load(open(SESS_F, encoding="utf-8"))
        for h in hist:
            h.setdefault("kind", "regular" if h.get("phone") and h["phone"] >= h["files"] else "big")
        return hist
    except (OSError, ValueError):
        return []


PHONE_KEYS = ("./@iphone/", "./@android/")
OPEN_F = os.path.join(STATE, "sessions_open.json")    # коли почався поточний бекап кожного виду


def log_since(log, t):
    """Рядки журналу, новіші за час t."""
    if not t:
        return log
    mark = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t))
    i = len(log)
    while i and (log[i - 1][:19] >= mark or not log[i - 1][:4].isdigit()):
        i -= 1
    return log[i:]


def _put(path, text):
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(path + ".tmp", path)


def batches_with(keys, since):
    """Номери частин, у яких є хоча б один файл з keys (лише частини, створені після since)."""
    out = set()
    for f in glob.glob(os.path.join(STATE, "batch_*.txt")):
        try:
            if os.path.getmtime(f) < since - 600:
                continue
        except OSError:
            continue
        if any(l.split("\t")[1] in keys for l in read_lines(f) if "\t" in l):
            out.add(re.search(r"batch_(\d+)", f).group(1))
    return out


def done_summary(log, sizes, done, skipped, nos):
    """Підсумок одного бекапу за його частинами (nos): обсяг, час, швидкість, гігабайти по днях."""
    days, sent, end, spans = {}, 0, None, {}
    for line in log:
        m = re.match(TS + r"Частина (\d+)(.*)$", line)
        if not m or m.group(2) not in nos:
            continue
        t, msg = ts(m.group(1)), m.group(3)
        sp = spans.setdefault(m.group(2), [t, t]); sp[1] = t
        g = re.match(r": надіслано через Wi-Fi ~(\d+) МБ", msg)
        if g:
            mb = int(g.group(1)); sent += mb
            days[line[:10]] = days.get(line[:10], 0) + mb
        elif msg.startswith(" завершена"):
            end = t
    sec, till = 0, 0
    for a, b in sorted(spans.values()):     # частини йдуть внахлест: спільний час рахуємо раз
        sec += max(0, b - max(a, till)); till = max(till, b)
    VID = (".mov", ".mp4", ".m4v", ".3gp", ".avi", ".mts")
    videos = sum(1 for k in done if os.path.splitext(k)[1].lower() in VID)
    return {"end": end or time.time(), "files": len(done), "videos": videos, "photos": len(done) - videos,
            "bytes": sum(sizes.get(k, 0) for k in done), "sec": sec, "speed": sent * 1e6 / sec if sec else None,
            "days": [{"d": d, "mb": mb} for d, mb in sorted(days.items())][-14:], "skipped": skipped,
            "unsure": len(set(read_lines(os.path.join(STATE, "uncertain.txt"))) & done)}


def _saver():
    try:
        return bool(json.load(open(os.path.join(STATE, "live.json"))).get("saver"))
    except Exception:
        return False


def track_sessions(log, sizes, done, skipped):
    """Два окремі обліки: великі бекапи з комп’ютера (big) і регулярні нові файли з телефона (regular).
    Повертає (вид поточного бекапу або None, його ключі, коли почався). Завершені записує в історію."""
    with DONE_LOCK:
        base = session_base()
        new = {"big": set(), "regular": set()}
        for k in sizes:
            if k not in base:
                new["regular" if k.startswith(PHONE_KEYS) else "big"].add(k)
        try:
            opened = json.load(open(OPEN_F, encoding="utf-8"))
        except (OSError, ValueError):
            opened = {}
        was = dict(opened); hist = None; closed = set()
        for kind, keys in new.items():
            if not keys:
                opened.pop(kind, None)
            elif not keys <= done:
                # найперший бекап програми міг початись ще до цього обліку
                opened.setdefault(kind, time.time() if base else (ts(log[0][:19]) if log else time.time()))
            else:
                since = opened.pop(kind, 0) or time.time() - 86400
                hist = sessions() if hist is None else hist
                e = done_summary(log_since(log, since - 60), sizes, keys, 0 if base else skipped, batches_with(keys, since))
                e["kind"] = kind
                last = next((h for h in reversed(hist) if h.get("kind") == "regular"), None)
                if kind == "regular" and last and time.localtime(last["end"])[:3] == time.localtime(e["end"])[:3]:
                    for f in ("files", "videos", "photos", "bytes", "sec", "unsure"):   # регулярні — один рядок на день
                        last[f] = last.get(f, 0) + e[f]
                    last["end"] = e["end"]
                else:
                    hist.append(e)
                closed |= keys
                c = globals().get("control")
                if c and kind == "big":     # про файли з телефона є окреме сповіщення
                    c.event("Бекап завершено", "Усі файли вивантажено в Google Фото.")
        if closed:
            big = [h for h in hist if h.get("kind") != "regular"][-50:]
            hist = sorted(big + [h for h in hist if h.get("kind") == "regular"][-400:], key=lambda h: h["end"])
            _put(SESS_F, json.dumps(hist, ensure_ascii=False))
            _put(BASE_F, "\n".join(sorted((base | closed) & (done | base))))
        if opened != was:
            _put(OPEN_F, json.dumps(opened))
        for kind in ("big", "regular"):
            if kind in opened:
                return kind, new[kind], opened[kind]
        return None, set(), None


def active_time(log, gap=600):
    """Скільки секунд скрипт реально працював: сума проміжків між записами журналу,
    коротших за 10 хв (довші проміжки — скрипт був зупинений)."""
    total, prev = 0, None
    for line in log:
        try:
            t = ts(line[:19])
        except ValueError:
            continue
        if prev is not None and 0 <= t - prev <= gap:
            total += t - prev
        prev = t
    return {"sec": total, "last": prev}

IDLE_CACHE = {"t": 0, "v": None}

def idle_report(since=0):
    """Простої за 24 год: хвилини з вивантаженням <250 КБ/с або без даних (thermal.tsv), що йдуть підряд ≥3 хв, з причиною з log.txt."""
    if time.time() - IDLE_CACHE["t"] < 60 and IDLE_CACHE["v"] is not None and IDLE_CACHE.get("s") == since:
        return IDLE_CACHE["v"]
    rows = [l.split("\t") for l in read_lines(os.path.join(STATE, "thermal.tsv"))[1:]][-1440:]
    if not rows:    # бекап ще жодного разу не працював — простоїв немає
        v = {"total": 0, "items": [], "by": [], "span": 0}
        IDLE_CACHE.update(t=time.time(), v=v, s=since)
        return v
    # абсолютний час: йдемо з кінця, коли години «зростають» назад — це попередня доба
    day = time.time(); pts = []; prev = None
    for r in reversed(rows):
        try:
            hh, mm = map(int, r[0].split(":")); kb = float(r[6]) if len(r) > 6 and r[6] else None
        except ValueError:
            continue
        if prev is not None and hh * 60 + mm > prev:
            day -= 86400
        prev = hh * 60 + mm
        lt = time.localtime(day)
        t = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, hh, mm, 0, 0, 0, -1))
        if kb is not None:
            pts.append((t, kb))
    pts.reverse()
    # похвилинна шкала за останню добу: хвилина «робоча», лише якщо в ній було вивантаження ≥50 КБ/с.
    # Хвилини без жодного запису (телефон відпав, програма/Mac вимкнені) — теж простій.
    now_m = int(time.time() // 60) * 60
    _lt = time.localtime(); midnight = int(time.mktime((_lt.tm_year, _lt.tm_mon, _lt.tm_mday, 0, 0, 0, 0, 0, -1)))
    midnight = max(midnight, int(since) // 60 * 60)     # новий бекап: простої й обсяг попереднього не враховуємо
    start = max(midnight, int(pts[0][0])) if pts else midnight   # доба — з 00:00, о півночі скидається
    busy = {int(t) for t, kb in pts if kb >= 250}   # <250 КБ/с — службовий трафік (ADB по Wi‑Fi), не вивантаження
    # точніше джерело — журнал рушія: «хв N: швидкість X КБ/с» щохвилини під час вивантаження
    for l in read_lines(os.path.join(STATE, "log.txt"))[-8000:]:
        m = re.search(r"хв \d+: швидкість (\d+) КБ/с", l)
        if m and int(m.group(1)) >= 250:
            try:
                t = int(time.mktime(time.strptime(l[:16], "%Y-%m-%d %H:%M")))
            except ValueError:
                continue
            busy.add(t); busy.add(t - 60)
    runs, cur = [], None
    for t in range(start, now_m, 60):
        if t in busy:
            cur = None; continue
        if cur and t - cur[1] <= 60:
            cur[1] = t
        else:
            cur = [t, t]; runs.append(cur)
    runs = [r for r in runs if r[1] - r[0] >= 120]
    log = []
    for l in read_lines(os.path.join(STATE, "log.txt"))[-6000:]:
        try:
            log.append((time.mktime(time.strptime(l[:19], "%Y-%m-%d %H:%M:%S")), l[20:]))
        except ValueError:
            pass
    have = {int(t) for t, kb in pts}
    def cause(a, b):
        ev = " ".join(m for t, m in log if a - 120 <= t <= b + 60)
        gap = sum(1 for t in range(int(a), int(b) + 60, 60) if t not in have) / ((b - a) / 60 + 1)
        if gap > 0.5:     # більше половини часу без даних з телефона
            if not ev.strip(): return "програма не працювала"
            if re.search(r"не підключений|не видно|offline", ev): return "немає зв'язку"
            if re.search(r"зупинено|Зупин", ev) and not re.search(r"Старт\.", ev): return "зупинено"
        if re.search(r"вилетіло|збою|не відповідало", ev): return "збій"
        if re.search(r"завершився|Старт\.", ev): return "перезапуск"
        if re.search(r"uncertain|тиші", ev): return "дублікати"
        if re.search(r"adb|device|offline", ev, re.I): return "немає зв'язку"
        if "підготовлено" in ev: return "копіювання"
        if re.search(r"Сканую|хв 1:|завершена", ev): return "індексація"
        return "інше"
    items = [{"t": a, "min": int((b - a) / 60) + 1, "why": cause(a, b)} for a, b in runs]
    by, cnt = {}, {}
    for it in items:
        by[it["why"]] = by.get(it["why"], 0) + it["min"]; cnt[it["why"]] = cnt.get(it["why"], 0) + 1
    v = {"total": sum(i["min"] for i in items), "items": items[::-1][:8], "by": sorted(([w, m, cnt[w]] for w, m in by.items()), key=lambda x: -x[1]),
         "span": max(1, (now_m - start) / 60)}
    # скільки вивантажено сьогодні: частини, завершені після 00:00 (файли й МБ — з рядка «підготовлено»)
    prep, tf, tmb, tparts = {}, 0, 0, 0
    for l in read_lines(os.path.join(STATE, "log.txt"))[-20000:]:
        m = re.search(r"Частина (\d+): підготовлено (\d+) файлів, (\d+) МБ", l)
        if m:
            prep[m.group(1)] = (int(m.group(2)), int(m.group(3))); continue
        m = re.search(r"Частина (\d+) завершена", l)
        if m and m.group(1) in prep:
            try:
                t = time.mktime(time.strptime(l[:19], "%Y-%m-%d %H:%M:%S"))
            except ValueError:
                continue
            if t >= midnight:
                tf += prep[m.group(1)][0]; tmb += prep[m.group(1)][1]; tparts += 1
    v["today"] = {"files": tf, "mb": tmb, "parts": tparts}
    IDLE_CACHE.update(t=time.time(), v=v, s=since)
    return v


def _phone_sync():
    c = globals().get("control")
    try:
        return c.phone_sync() if c else None
    except Exception:
        return None


def status():
    now = time.time()
    w = load_work()
    wsizes = w["sizes"]
    done = set(read_lines(DONE)) & set(wsizes)
    # пропущене на прохання користувача не рахуємо: інакше бекап ніколи не дійде до 100 %
    skipped = (user_skipped() & set(wsizes)) - done
    if skipped:
        wsizes = {k: v for k, v in wsizes.items() if k not in skipped}
    log = read_lines(LOG)
    # кожен бекап рахуємо окремо: лише його файли й лише те, що сталося після його початку
    asizes, adone = wsizes, done
    kind, keys, since = track_sessions(log, asizes, adone, len(skipped))
    if kind:
        wsizes = {k: asizes[k] for k in keys}
        done = adone & keys
    total = len(wsizes)

    # --- журнал ---
    run_start = None
    batches = {}          # номер -> інфо
    rates = []            # (час, КБ/с)
    errors = []
    last_line_ts = None
    disconnected_at = None
    finished = False
    for line in log:
        m = re.match(TS + r"(.*)$", line)
        if not m:
            continue
        t, msg = ts(m.group(1)), m.group(2)
        last_line_ts = t
        if msg.startswith("Складаю список") or msg.startswith("Старт."):
            run_start = t
            disconnected_at = None
            finished = False
        elif msg.startswith("Телефон не підключений"):
            disconnected_at = disconnected_at or t
            continue
        elif "ПОМИЛКА" in msg:
            if time.time() - t < 3 * 3600:
                errors.append({"t": t, "msg": msg})
        elif msg.startswith("Готово") or msg.startswith("Досягнуто MAX_FILES"):
            finished = True
        disconnected_at = None
        mm = re.match(r"Частина (\d+): скопійовано (\d+) файлів, (\d+) МБ", msg)
        if mm:
            b = batches.setdefault(mm.group(1), {})
            b.update(copied_at=t, files=int(mm.group(2)), mb=int(mm.group(3)), phase="upload", run=run_start)
            continue
        mm = re.match(r"\s*хв (\d+): швидкість (\d+) КБ/с, надіслано (-?\d+) / (\d+) МБ", msg)
        if mm:
            rates.append((t, int(mm.group(2))))
            up = [k for k, v in batches.items() if v.get("phase") in ("upload",)]
            if up:
                cb = batches[max(up)]
                cb.update(minute=int(mm.group(1)), rate=int(mm.group(2)), sent=int(mm.group(3)))
                if int(mm.group(2)) >= 100 and cb.get("copied_at") and not cb.get("up_at"):
                    cb["up_at"] = t - 60 * 0.5   # вивантаження почалось приблизно в цю хвилину
            continue
        mm = re.match(r"Частина (\d+): підготовлено (\d+) файлів, (\d+) МБ", msg)
        if mm:
            batches.setdefault(mm.group(1), {}).update(phase="staged")
            continue
        mm = re.match(r"Частина (\d+): копіюю", msg)
        if mm:
            batches.setdefault(mm.group(1), {}).update(phase="copy")
            continue
        mm = re.match(r"Частина (\d+): надіслано через Wi-Fi", msg)
        if mm:
            batches.setdefault(mm.group(1), {})["phase"] = "delete"
            continue
        mm = re.match(r"Частина (\d+) завершена", msg)
        if mm:
            b = batches.setdefault(mm.group(1), {})
            b.update(phase="done", done_at=t)

    # --- частини: та, що вивантажується, і та, що готується ---
    def batch_info(no):
        f = os.path.join(STATE, f"batch_{no}.txt")
        rows = [l.split("\t") for l in read_lines(f) if "\t" in l]
        info = batches.get(no, {})
        cbytes = sum(asizes.get(r[1], 0) for r in rows)
        try:
            st = os.stat(f); started = getattr(st, "st_birthtime", st.st_mtime)
        except OSError:
            started = now
        end = info.get("copied_at") if info.get("phase") != "copy" else None
        live = {}
        try:
            lj = json.load(open(os.path.join(STATE, "live.json")))
            if int(lj.get("batch", -1)) == int(no) and now - lj.get("t", 0) < 40:
                live = lj
        except Exception:
            pass
        # індексування: скільки секунд на файл ішло в попередніх частинах (від «скопійовано» до старту вивантаження)
        spf = [(b["up_at"] - b["copied_at"]) / b["files"] for b in batches.values()
               if b.get("up_at") and b.get("copied_at") and b.get("files", 0) >= 50 and b["up_at"] > b["copied_at"]]
        index = None
        if info.get("phase") == "upload" and info.get("copied_at") and not info.get("up_at"):
            avg = sum(spf[-6:]) / len(spf[-6:]) if spf else 0.6
            est = avg * len(rows)
            el = now - info["copied_at"]
            index = {"files": len(rows), "elapsed": el, "est": est, "left": max(0, est - el), "spf": avg, "history": len(spf)}
        return {
            "index": index,
            "live": live or None,
            "no": int(no) - (int(nos[0]) - 1 if since and nos else 0), "phase": info.get("phase", "copy"), "files": len(rows), "bytes": cbytes,
            # як у run.py: тип частини — за першим файлом; відео до 4 ГБ, фото до 2 ГБ
            "limit": (4000000000 if rows and os.path.splitext(rows[0][1])[1].lower() in VIDEO_EXT else 2000000000),
            "copy_speed": cbytes / max(1, (end or now) - started),
            "minute": info.get("minute"), "rate_kb": info.get("rate"), "sent_mb": info.get("sent"),
            "from_nas": sum(1 for r in rows if (r[2] if len(r) > 2 else "nas") == "nas"),
            "recent": [{"key": r[1][2:], "origin": r[2] if len(r) > 2 else "nas"} for r in rows[-8:]][::-1],
        }

    nos = sorted(re.search(r"batch_(\d+)", f).group(1) for f in glob.glob(os.path.join(STATE, "batch_*.txt")))
    if since:
        def fresh(n):
            try:
                return os.path.getmtime(os.path.join(STATE, f"batch_{n}.txt")) >= since - 60
            except OSError:
                return False
        nos = [n for n in nos if fresh(n)]
        rates = [x for x in rates if x[0] >= since]
        errors = [e for e in errors if e["t"] >= since]
    last_done = max([n for n in nos if batches.get(n, {}).get("phase") == "done"] or ["0"])
    # стара частина, що лишилась «у вивантаженні» після перезапуску, — не поточна
    up = [n for n in nos if batches.get(n, {}).get("phase") in ("upload", "delete") and n > last_done]
    cur = batch_info(up[-1]) if up else (batch_info(nos[-1]) if nos else None)
    stage = None
    if nos and (not up or nos[-1] != up[-1]) and batches.get(nos[-1], {}).get("phase", "copy") in ("copy", "staged"):
        stage = batch_info(nos[-1])

    # --- обсяги ---
    total_bytes = sum(wsizes.values()) if wsizes else None
    done_bytes = sum(wsizes.get(r, 0) for r in done)
    nas_left = sum(1 for k, o in w["origin"].items() if o == "nas" and k not in adone and k not in skipped)
    # фото і відео окремо (run.py спершу вивантажує всі фото, потім відео)
    VID = (".mov", ".mp4", ".m4v", ".3gp", ".avi", ".mts")
    kinds = {"photo": [0, 0, 0, 0], "video": [0, 0, 0, 0], "takeout": [0, 0, 0, 0]}   # файлів, готово, байт, байт готово
    for k, sz in wsizes.items():
        kd = kinds["takeout" if k.startswith("./@takeout/") else "video" if os.path.splitext(k)[1].lower() in VID else "photo"]
        kd[0] += 1; kd[2] += sz
        if k in done:
            kd[1] += 1; kd[3] += sz

    # --- швидкість і прогноз: за завершеними частинами поточного запуску ---
    eta = None
    finished_batches = [b for b in batches.values() if b.get("phase") == "done" and b.get("done_at", 0) >= (since or 1)]
    run_batches = [b for b in finished_batches if run_start and b.get("run") == run_start and b.get("mb", 0) > 500]
    throughput = None
    # середня швидкість вивантаження за останні 3 год (з хвилинних замірів, переживає перезапуски)
    recent = [kb for t, kb in rates if t > time.time() - 3 * 3600]
    if len(recent) >= (3 if since else 20):
        throughput = sum(recent) * 1000 / len(recent)
        if total_bytes:
            eta = (total_bytes - done_bytes) / throughput if throughput > 0 else None
    elif run_batches and run_start:
        mb = sum(b["mb"] for b in run_batches)
        span = max(b["done_at"] for b in run_batches) - max(run_start, since or 0)
        if span > 0:
            throughput = mb * 1e6 / span
            if total_bytes:
                eta = (total_bytes - done_bytes) / throughput

    if eta and _saver():     # стиснення: надіслано менше, ніж важать файли — перераховуємо за завершеними частинами
        fb = [b for b in finished_batches if b.get("mb") and b.get("sent")]     # mb — розмір частини, sent — скільки надіслано
        src, out = sum(b["mb"] for b in fb), sum(b["sent"] for b in fb)
        eta = eta * min(1, out / src) if src and out else None

    running = control.is_running() or subprocess.run(["pgrep", "-f", re.escape(os.path.join(control.HERE, "run.py"))],
                             capture_output=True).returncode == 0

    try:
        attn = json.load(open(os.path.join(STATE, "attention.json"), encoding="utf-8")) if running else []
    except Exception:
        attn = []
    # рушій після кінця черги не вимикається, а чекає нових фото з телефона — тому дивимось на список, а не на процес
    finished = bool(asizes) and kind is None
    if finished:        # між бекапами жодна частина не «поточна»
        eta = None; cur = stage = None
    hist = sessions()
    active = active_time(log_since(log, since))
    return {
        "sessions": [h for h in hist if h.get("kind") != "regular"][-20:][::-1],
        "regular": [h for h in hist if h.get("kind") == "regular"][-60:][::-1], "kind": kind, "since": since,
        "cloud": {"files": len(adone), "bytes": sum(asizes[k] for k in adone)},
        "now": now, "running": running, "finished": finished, "attention": attn, "events": (globals().get("control").EVENTS if globals().get("control") else []), "phone_sync": _phone_sync(), "fill": os.path.exists(os.path.join(STATE, "fill_phone")),
        "started": ts(log[0][:19]) if log else None, "active": active,
        "disconnected_since": disconnected_at,
        "total": total, "done": len(done),
        "total_bytes": total_bytes, "done_bytes": done_bytes,
        "build": getattr(globals().get("control"), "BUILD", ""), "skip": w["skip"], "nas_left": nas_left, "kinds": kinds,
        "current": cur, "stage": stage, "throughput": throughput, "eta": eta,
        "batches_done": len(finished_batches),
        "rates": [{"t": t, "kb": kb} for t, kb in rates[-240:]],
        "errors": errors[-10:][::-1], "error_count": len(errors), "idle": idle_report(since or 0),
        "phone": phone_status(), "phone_ui": _phone_ui(), "last_log": last_line_ts, "sync": sync_status(),
    }


PAGE = r"""<!DOCTYPE html>
<html lang="uk"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Pixel Backup</title>
<style>
:root{--bg:#101119;--card:#171926;--ink:#fff;--ink2:#8c90a6;--line:#262a3d;--track:#232638;
--accent:#ee3f72;--cyan:#44c9f2;--purple:#9863a9;--good:#3ddc97;--warn:#ffb84d;--bad:#ff5a4f;}
@font-face{font-family:Gilroy;src:url(/assets/Gilroy-Regular.ttf);font-weight:400}
@font-face{font-family:Gilroy;src:url(/assets/Gilroy-SemiBold.ttf);font-weight:600}
@font-face{font-family:Gilroy;src:url(/assets/Gilroy-Bold.ttf);font-weight:700}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.45 Gilroy,-apple-system,BlinkMacSystemFont,sans-serif;font-variant-numeric:tabular-nums}
.wrap{max-width:1480px;margin:0 auto;padding:clamp(12px,2.4vw,28px) clamp(12px,2.4vw,28px) 32px}
header{display:flex;align-items:center;gap:12px;flex-wrap:wrap;margin-bottom:22px}
h1{font-size:clamp(16px,1.9vw,22px);margin:0;font-weight:700;white-space:nowrap}
.logo{height:40px;margin:0}
header{min-height:42px}header .nav{display:flex;gap:2px;background:var(--track);border-radius:99px;padding:3px;margin-left:16px}
header .nav a{margin:0;padding:5px 14px;border:0;border-radius:99px;font-size:13px;font-weight:600;color:var(--ink2);text-decoration:none;white-space:nowrap}
header .nav a:hover{color:var(--ink)}header .nav a.cur{background:var(--card);color:var(--ink);box-shadow:0 1px 3px rgba(0,0,0,.35)}
@media(max-width:620px){header .nav{margin-left:0;order:3;width:100%;justify-content:center}header .nav a{flex:1;text-align:center;padding:5px 8px}}

.hctl{display:flex;gap:6px;margin-left:auto;align-self:center;flex-wrap:wrap;justify-content:flex-end}
.hctl button{font:inherit;font-size:13px;font-weight:700;border:0;border-radius:99px;padding:6px 14px;cursor:pointer;background:var(--track);color:var(--ink)}
.hctl button.go{background:var(--accent);color:#fff}.hctl button:disabled{opacity:.5;cursor:default}
.hctl #hcRe,.hctl #hcMini{padding:6px 11px;line-height:0}
.hctl .i{display:none;line-height:0}.hctl .i svg{vertical-align:-1px}
@media(max-width:900px){header .pill .rt{display:none}header .nav{margin-left:6px}}
@media(max-width:560px){.hctl .i{display:inline}.hctl .t{display:none}.hctl #hcGo{padding:6px 12px}.hctl{margin-left:0}}
.hctl #hcRe.hot{background:var(--warn);color:#000}
#cpRestart{display:none!important}
h1 em{font-style:normal;color:var(--accent)}
.pill{display:inline-flex;align-items:center;gap:6px;padding:3px 10px;border-radius:99px;font-size:12px;font-weight:600;border:1px solid var(--line);background:var(--card)}
.dot{width:8px;height:8px;border-radius:50%;background:var(--ink2)}
.grid{display:grid;gap:14px;grid-template-columns:repeat(12,1fr)}
.card{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:16px 18px}
.c12{grid-column:span 12}.c8{grid-column:span 8}.c4{grid-column:span 4}.c6{grid-column:span 6}

.label{font-size:12px;color:var(--ink2);text-transform:uppercase;letter-spacing:.08em;font-weight:600;margin-bottom:6px}
.hero{font-size:52px;font-weight:700;letter-spacing:-.02em;line-height:1}
.sub{color:var(--ink2)}
.bar{height:10px;background:var(--track);border-radius:99px;overflow:hidden;margin:12px 0 8px}
.bar>i{display:block;height:100%;background:var(--accent);border-radius:99px;transition:width .6s}
.stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:12px;margin-top:14px}
.stat b{display:block;font-size:20px;font-weight:700}
.stat span{font-size:12px;color:var(--ink2)}
.steps{display:flex;gap:6px;margin:4px 0 12px}
.step{flex:1;padding:8px 10px;border-radius:8px;background:var(--track);color:var(--ink2);font-size:12px;font-weight:600}
.step.on{background:var(--accent);color:#fff}
.sum{padding:14px 18px}
.sum .top{display:flex;align-items:flex-end;gap:36px;flex-wrap:wrap}
.sum .big{display:flex;align-items:baseline;gap:8px}
.sum .big span{font-size:13px;color:var(--ink2)}
.sum .hero{font-size:clamp(26px,3.2vw,38px);line-height:1}
#sEta{color:var(--accent)}
.kpis{display:flex;justify-content:space-between;gap:6px 18px;flex-wrap:wrap;font-size:13px;color:var(--ink2);margin-top:10px}
.bar.thin{height:6px;margin:10px 0 8px}
.mini{display:grid;grid-template-columns:64px minmax(60px,1fr) auto;align-items:center;gap:12px;font-size:12px}
.mini .bar{margin:5px 0}
.ml{color:var(--ink2);font-weight:600;text-transform:uppercase;letter-spacing:.06em;font-size:11px}
.mt{text-align:right;color:var(--ink2);white-space:nowrap;min-width:170px}
.mt b{color:var(--ink);font-size:14px;margin-right:8px}

#tkBar{background:var(--purple)}#viBar{background:var(--cyan)}
.step.ok{color:var(--good)}
ul{list-style:none;margin:0;padding:0}
li{padding:5px 0;border-top:1px solid var(--line);font-size:13px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
li:first-child{border-top:0}
.idlebox{margin-top:22px}
.up{display:grid;grid-template-columns:1fr 1fr;gap:12px;margin-top:6px}
.up div b{display:block;font-size:28px;font-weight:700;line-height:1.1}.up div span{display:block;font-size:13px;color:var(--ink2);margin-top:2px}
.up .idl b{color:var(--ink)}
.errb{display:inline-block;margin-top:10px;font-size:13px;font-weight:700;color:var(--bad);background:rgba(255,90,79,.12);border-radius:99px;padding:3px 10px}
.causes{display:grid;grid-template-columns:auto 1fr auto;gap:8px 10px;align-items:center;font-size:13px;margin-top:4px}
.causes .n{color:var(--ink2);white-space:nowrap}.causes .n i{display:inline-block;width:8px;height:8px;border-radius:2px;margin-right:6px}
.causes .t{height:6px;border-radius:3px;background:var(--track);overflow:hidden}.causes .t i{display:block;height:100%}
.causes .v{text-align:right;white-space:nowrap;font-weight:600}
.ibar{display:flex;gap:2px;height:8px;border-radius:4px;overflow:hidden;margin:8px 0}
.ibar i{display:block;height:100%}
.ileg{display:flex;gap:14px;flex-wrap:wrap;font-size:12px;color:var(--ink2);margin-bottom:10px}
.ileg i{display:inline-block;width:8px;height:8px;border-radius:2px;margin-right:5px}.ileg b{color:var(--ink);font-weight:600;margin-left:4px}
.idle{list-style:none;padding:0;margin:0;font-size:12px;display:flex;flex-direction:column;gap:4px;overflow:auto}
.idle li{display:flex;align-items:center;gap:8px;padding:5px 8px;border-radius:8px;background:var(--track);white-space:nowrap;overflow:hidden}
.idle li b{font-weight:700;min-width:40px}.idle li em{font-style:normal;min-width:44px}.idle li.e{color:var(--bad)}.idle li.e span{color:var(--bad);white-space:normal}.idle li span{color:var(--ink2);overflow:hidden;text-overflow:ellipsis}
.idle li i{width:6px;height:6px;border-radius:2px;flex:none}

.err li{white-space:normal;color:var(--bad)}
.kv{display:grid;grid-template-columns:auto 1fr;gap:6px 14px;font-size:13px}
.ptl{display:grid;grid-template-columns:1fr 1fr;gap:8px}
.pt{background:var(--track);border-radius:12px;padding:10px 12px;min-width:0}
.pt .k{display:flex;align-items:center;gap:6px;font-size:12px;color:var(--ink2)}
.pt .k svg{width:15px;height:15px;flex:none}
.pt .v{font-size:19px;font-weight:700;line-height:1.2;margin-top:4px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.pt .v small{font-size:12px;font-weight:600;color:var(--ink2);margin-left:4px}
.pt .mb{height:5px;border-radius:99px;background:#2e3247;margin-top:7px;overflow:hidden}.pt .mb i{display:block;height:100%;border-radius:99px}
.pt.wide{grid-column:1/-1}
.pui{margin-top:8px;font-size:12.5px;color:var(--ink2);display:flex;gap:6px;align-items:center}.pui:empty{display:none}.pui b{color:var(--ink);font-weight:600}
.rbtn{font:inherit;font-size:11.5px;font-weight:600;color:var(--ink2);background:transparent;border:1px solid var(--line);border-radius:99px;padding:3px 10px;cursor:pointer;margin-right:6px}
.rbtn:hover{color:var(--ink)}.rbtn.hot{color:#fff;background:var(--warn);border-color:var(--warn)}.rbtn:disabled{opacity:.5;cursor:default}
.pt.warn{box-shadow:inset 0 0 0 1px var(--warn)}.pt.bad{box-shadow:inset 0 0 0 1px var(--bad)}
#alerts{display:flex;flex-direction:column;gap:8px;margin-bottom:14px}#alerts:empty{display:none}
.alrt{display:flex;gap:12px;align-items:center;border-radius:14px;padding:12px 16px;background:rgba(255,184,77,.1);box-shadow:inset 0 0 0 1px rgba(255,184,77,.45);font-size:14px;line-height:1.45}
.alrt.bad{background:rgba(255,90,79,.12);box-shadow:inset 0 0 0 1px rgba(255,90,79,.5)}
.alrt svg{width:22px;height:22px;flex:none;color:var(--warn)}.alrt.bad svg{color:var(--bad)}
#rest{display:none}.wrap.resting>.grid{display:none!important}.wrap.resting>#rest{display:flex;flex-direction:column;gap:12px;flex:1 1 auto;min-height:0}
.rhero{position:relative;flex:1 1 0;min-height:190px;display:flex;flex-direction:column;align-items:center;justify-content:center;text-align:center}
.rhero>i{width:76px;height:76px;border-radius:50%;background:var(--good);color:#101119;display:grid;place-items:center;margin-bottom:20px}.rhero>i svg{width:42px;height:42px}.rhero.off>i{background:var(--warn)}
.rhero h2{margin:0;font-size:34px;line-height:1.15;font-weight:700;letter-spacing:-.01em}.rhero p{margin:8px 0 0;color:var(--ink2);font-size:15px}
.rctl{position:absolute;top:4px;right:0;display:flex;gap:8px}
#rest button,#rest a.b{display:inline-flex;align-items:center;justify-content:center;background:var(--track);color:var(--ink);border:0;border-radius:99px;height:36px;padding:0 18px;font:inherit;font-weight:600;font-size:13px;cursor:pointer;text-decoration:none;white-space:nowrap}#rest button.sq{width:36px;padding:0}#rest button.go{background:var(--accent);color:#fff}#rest button:disabled{opacity:.5}
.r3{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px;flex:none}
.r3>div{background:var(--card);box-shadow:inset 0 0 0 1px var(--line);border-radius:18px;padding:22px;height:216px;display:flex;flex-direction:column;align-items:flex-start}
.r3 .ic{color:var(--cyan);height:26px;margin-bottom:16px}.r3 .ic svg{width:26px;height:26px}.r3 b{font-size:17px;line-height:1.25}.r3 p{margin:6px 0 0;color:var(--ink2);font-size:13px;line-height:1.45}.r3 .f{margin-top:auto;width:100%}
.r3 .m{display:flex;justify-content:space-between}.r3 .m span{color:var(--ink2);font-size:11px}.r3 .m b{display:block;font-size:15px;font-variant-numeric:tabular-nums}.r3 .bar{margin:0}
.r2{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:12px;flex:0 1 auto;min-height:0;grid-template-rows:minmax(0,1fr)}.r2:has(details[open]){grid-template-columns:minmax(0,1fr) minmax(0,2.3fr)}.hr{display:flex;align-items:baseline;padding:11px 2px;font-size:14px;border-top:1px solid var(--line);font-variant-numeric:tabular-nums}.hr:first-child{border-top:0}.hr em{font-style:normal;color:var(--ink2)}.hr b+em{margin-left:auto}
.ring{position:relative;width:112px;height:112px;margin-bottom:16px}.ring svg{width:100%;height:100%}.ring circle{fill:none;stroke-width:7;stroke-linecap:round;transition:stroke-dasharray .6s}.ring b{position:absolute;inset:0;display:grid;place-items:center;font-size:24px;font-variant-numeric:tabular-nums}
.rhist{min-height:0;display:flex;flex-direction:column;background:var(--card);box-shadow:inset 0 0 0 1px var(--line);border-radius:18px;padding:18px 22px 8px}
.hist{overflow:auto;min-height:0}.hist details{border-top:1px solid var(--line)}.hist details:first-child{border-top:0}.hist summary{display:flex;gap:16px;align-items:baseline;padding:11px 2px;cursor:pointer;list-style:none;font-size:14px;font-variant-numeric:tabular-nums}.hist summary::-webkit-details-marker{display:none}
.hist summary>b{min-width:130px}.hist summary>span{color:var(--ink2)}.hist summary>em{margin-left:auto;font-style:normal;color:var(--ink2)}.hist summary::after{content:'›';color:var(--ink2);transition:transform .2s}.hist details[open] summary::after{transform:rotate(90deg)}.hist .dst{margin:4px 0 0}.hist .dnote{padding-bottom:12px}
.dhead{display:flex;align-items:center;gap:14px;flex-wrap:wrap}.dhead>i{width:42px;height:42px;flex:none;border-radius:50%;background:var(--good);color:#101119;display:grid;place-items:center}.dhead>i svg{width:24px;height:24px}
.dhead b{display:block;font-size:22px;line-height:1.2}.dhead span,.dhead em{color:var(--ink2);font-style:normal}.dhead em{margin-left:auto;font-size:13px}
.dst{display:grid;grid-template-columns:repeat(auto-fit,minmax(118px,1fr));gap:10px;margin-top:18px}.dst>div{background:var(--track);border-radius:12px;padding:12px 14px}
.dst b{display:block;font-size:19px;white-space:nowrap}.dst>div>span{color:var(--ink2);font-size:12px}.dst small{display:block;color:var(--ink2);font-size:11px;margin-top:3px}
.dbars{display:flex;gap:10px;align-items:stretch;height:130px}.dbars>div{flex:1;max-width:72px;min-width:0;display:flex;flex-direction:column;justify-content:flex-end;align-items:center;gap:4px;padding-bottom:18px;position:relative}
.dbars b{font-size:12px}.dbars i{width:100%;max-width:34px;background:var(--cyan);border-radius:4px 4px 0 0;flex:none}.dbars span{position:absolute;bottom:0;font-size:11px;color:var(--ink2)}
.dnote{margin-top:14px;font-size:13px;color:var(--ink2)}.dnote p{margin:4px 0}.dnote b{color:var(--ink)}
.alrt b{display:block;font-size:14px}.alrt span{color:var(--ink2)}
.sig{display:inline-flex;align-items:flex-end;gap:2px;height:14px;margin-left:6px;vertical-align:-1px}.sig i{width:4px;border-radius:1px;background:#3a3f57}.sig i.on{background:currentColor}
.kv dt{color:var(--ink2);white-space:nowrap}.kv dd{margin:0;font-weight:600;text-align:right;min-width:0}
svg text{fill:var(--ink2);font-size:11px}
.spd{display:flex;align-items:center;gap:10px;margin-top:8px}
.spd b{font-size:28px;font-weight:700;line-height:1}
.verd{font-size:12px;font-weight:700;padding:3px 9px;border-radius:99px;background:var(--track)}
.legend{display:flex;gap:10px;flex-wrap:wrap;font-size:11px;color:var(--ink2);margin-top:6px}
.legend i{display:inline-block;width:8px;height:8px;border-radius:2px;margin-right:4px}
#tip{position:fixed;pointer-events:none;background:var(--ink);color:var(--bg);padding:5px 8px;border-radius:6px;font-size:12px;display:none;white-space:nowrap}
.muted{color:var(--ink2);font-size:12px}
.pv{position:relative;margin:16px 0 0;border-radius:12px;overflow:hidden;background:#0b0c12;flex:none;aspect-ratio:16/9;width:100%;min-height:0}
.left{display:flex;flex-direction:column}.right{display:flex;flex-direction:column}
#pvbox{display:flex;gap:4px;height:100%;opacity:0;transition:opacity .5s}
#pvbox.on{opacity:1}
.tile{position:relative;flex:1 1 0;min-width:0;height:100%;overflow:hidden;border-radius:8px}
.tile img{position:relative;width:100%;height:100%;object-fit:cover;display:block}
.tile.single img{object-fit:cover}.tile.single img.bg{display:none}
/* вертикальні фото й відео: повністю, по боках — розмита копія */
.tile.single.vert img{object-fit:contain}
.tile.single.vert img.bg{display:block;position:absolute;inset:0;object-fit:cover;filter:blur(24px) brightness(.55);transform:scale(1.15)}
.pvlib{display:grid;grid-template-columns:repeat(auto-fill,minmax(64px,1fr));gap:8px;margin-top:8px;align-content:start}
@media(min-width:901px){.left .pvlib{flex:1 1 64px;min-height:64px;contain:size;overflow:hidden}}.pvlib:empty{display:none}
.pvlib button{position:relative;padding:0!important;border:0;border-radius:8px!important;overflow:hidden;width:auto;height:auto;aspect-ratio:1;background:#0b0c12!important;cursor:pointer;box-shadow:none!important}
.pvlib img{width:100%;height:100%;object-fit:cover;display:block;transition:transform .3s,opacity .3s;opacity:.85}
.pvlib button:hover img{transform:scale(1.05);opacity:1}
.pvlib i{position:absolute;right:4px;bottom:2px;font-style:normal;font-size:9px;color:#fff;text-shadow:0 1px 3px #000}
.tile img.bg{position:absolute;inset:-20px;width:calc(100% + 40px);height:calc(100% + 40px);object-fit:cover;filter:blur(22px) brightness(.55)}
.tile .cap{position:absolute;left:0;right:0;bottom:0;padding:28px 12px 9px;background:linear-gradient(transparent,rgba(16,17,25,.92));font-size:12px;color:var(--ink2)}
.tile .cap b{display:block;color:var(--ink);font-size:14px;font-weight:700;margin-bottom:2px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.tile.multi .cap{font-size:11px;padding:24px 9px 7px}.tile.multi .cap b{font-size:12px}
.rs+.rs{margin-top:22px}
.pbfoot{display:flex;align-items:center;justify-content:space-between;gap:10px 16px;flex-wrap:wrap;margin-top:14px}
.pbfoot .links{display:flex;gap:8px;flex-wrap:wrap}
.pbfoot a{font-size:12px;font-weight:600;color:var(--ink2);text-decoration:none;padding:5px 12px;border:1px solid var(--line);border-radius:99px}
.pbfoot a:hover{color:var(--ink)}.pbfoot a.don{color:#fff;background:var(--accent);border-color:var(--accent)}.pbfoot a.don:hover{filter:brightness(1.1)}

.tday{display:block;margin-top:4px;text-transform:none;letter-spacing:0;font-weight:700;color:var(--ink)}
.idlebox .up b{white-space:nowrap}
.lhint{text-transform:none;letter-spacing:0;font-weight:400;margin-left:8px;color:var(--ink2);opacity:.8}
.lanes{display:flex;flex-direction:column;gap:10px;margin-top:4px}
.lane{border:1px solid var(--line);border-radius:12px;padding:12px 14px;background:rgba(255,255,255,.015)}
.lane .bar{margin:9px 0 6px;height:8px}
.lh{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
.lt{font-weight:700;font-size:13px;display:flex;align-items:center;gap:7px}.lt i{width:8px;height:8px;border-radius:50%}
.ln{color:var(--ink2);font-size:12px}
.chips{margin-left:auto;display:flex;gap:4px;flex-wrap:wrap}
.chips span{font-size:11px;font-weight:600;padding:3px 9px;border-radius:99px;background:var(--track);color:var(--ink2)}
.chips span.ok{color:var(--good)}.chips span.ok::before{content:"✓ "}
#laneUp .chips span.on{background:var(--accent);color:#fff}#laneCp .chips span.on{background:rgba(68,201,242,.16);color:var(--cyan)}
#laneCp .chips span.done{background:rgba(61,220,151,.14);color:var(--good)}
.lm{font-size:15px;font-weight:600;margin-top:8px}
.lane.main .lm{font-size:clamp(17px,2vw,22px)}
.lane.idle{opacity:.6}.lane.idle .bar{display:none}
/* ---- адаптація під розмір вікна ---- */
/* сторінка завжди на всю висоту вікна: основний ряд розтягується, фото росте */
@media(min-width:901px){.wrap{min-height:100vh;display:flex;flex-direction:column}.wrap>.grid{flex:1;grid-template-rows:auto 1fr}}
/* широке вікно: права колонка фіксованої ширини, фото займає решту */
@media(min-width:1280px){.grid{grid-template-columns:minmax(0,1fr) 380px}.c12{grid-column:1/-1}.c8,.c4{grid-column:auto}}
/* середнє: колонки 7/5, щоб праві значення не переносились */
@media(max-width:1080px){.c8{grid-column:span 7}.c4{grid-column:span 5}.steps .step{font-size:11px;padding:7px 8px}}
/* вузьке: одна колонка; секції правої картки стають поруч, фото — нижче за висотою */
@media(max-width:900px){
 .c8,.c4{grid-column:span 12}
 .right{display:grid;grid-template-columns:repeat(auto-fit,minmax(250px,1fr));gap:22px 28px;align-items:start}
 .rs+.rs{margin-top:0}
 .pv{flex:none;height:clamp(260px,52vw,460px);min-height:0}
 .kpis{justify-content:flex-start;gap:6px 16px}
 .sum .top{gap:8px 28px}
}
/* дуже вузьке: кроки 2×2, рядки Takeout/Відео у два рядки */
@media(max-width:620px){
 .steps{display:grid;grid-template-columns:1fr 1fr}
 .mini{grid-template-columns:64px 1fr}.mt{grid-column:1/-1;text-align:left;min-width:0;margin-top:-4px}
 header .pill .rt{display:none}
 header{gap:8px;align-items:center}.logo{height:30px;margin:0}h1{font-size:16px}
 .card{padding:14px}
}
/* невисоке вікно: фото нижче */
@media(max-height:700px) and (min-width:901px){.pv{max-height:260px}}
.tag{display:inline-block;min-width:38px;margin-right:8px;padding:0 6px;border-radius:4px;background:var(--track);color:var(--ink2);font-size:11px;font-weight:600;text-align:center}

/* ── більше повітря: без рамок у рамках, менше дрібних деталей ── */
.grid{gap:20px}
.card{padding:22px 24px}
.label{text-transform:none;letter-spacing:0;font-size:13px;font-weight:600;margin-bottom:10px}
.lhint{display:none}
.lanes{gap:30px;margin-top:6px}
.lane{border:0!important;background:none!important;padding:0!important}
.lane .bar{margin:12px 0 8px}
.chips span{background:none!important;padding:0!important;font-size:12px}
#laneUp .chips span:not(.on){display:none}
#laneUp .chips span.on{color:var(--accent);background:none}
#laneCp .chips span.on,#laneCp .chips span.done{background:none!important}
.ptl{gap:16px 20px}
.pt{background:none!important;padding:0!important;box-shadow:none!important;border-radius:0}
.pt .mb{display:none}.pt.batt .mb{display:block;max-width:140px}
.pt.warn .v{color:var(--warn)}.pt.bad .v{color:var(--bad)}
.rs+.rs{margin-top:34px}
.idlebox{margin-top:34px}
.causes{grid-template-columns:1fr auto;gap:6px 12px}.causes .t{display:none}
.legend{display:none}
.pv{margin-top:28px}
.phsec{position:relative}.phsec>*:not(.pxart){position:relative;z-index:1}
.pxart{position:absolute;right:4%;top:-6px;height:190px;width:auto;color:var(--ink);opacity:.07;transform:rotate(-8deg);pointer-events:none;z-index:0}
@media(max-width:620px){.pxart{height:150px;right:0}}
@media(max-width:900px) and (min-width:621px){.right .rs:first-child{grid-row:span 2}.right .idlebox{margin-top:0}}
@media(max-width:620px){.card{padding:16px}.grid{gap:14px}.lanes{gap:22px}}
.psrc{font-size:11px;font-weight:700;color:var(--accent);background:color-mix(in srgb,var(--accent) 14%,transparent);border-radius:99px;padding:2px 8px;margin-left:6px}.psrc:empty{display:none}</style></head><body><div class="wrap">
<header><img class="logo" src="/assets/logo.png" alt=""><h1>Pixel <em>Backup</em></h1><nav class="nav"><a href="/" class="cur">Прогрес</a><a href="/files">Файли</a><a href="/setup">Налаштування</a></nav><span class="pill" id="state" style="margin-left:auto;font-variant-numeric:tabular-nums" title="Стан бекапу і скільки часу він реально працював (паузи не рахуються)"><span class="dot" id="stDot"></span><span id="stTxt">…</span><span class="rt" id="runtime"></span></span></header>
<div id="tipVid" class="alrt" style="display:none;background:rgba(68,201,242,.08);box-shadow:inset 0 0 0 1px rgba(68,201,242,.35)"><div style="flex:1"><b>Відео на Pixel можуть виглядати рожевими чи зеленими — це нормально.</b> <span>Pixel 2016 не вміє показувати деякі сучасні відео (HDR, 10-біт), але в Google Фото вони вивантажуються в оригіналі й виглядають правильно. Більше — у «Налаштування» → «Що варто знати».</span></div><button id="tipVidX" style="flex:none;background:var(--track);color:var(--ink);border:0;border-radius:99px;padding:7px 16px;font:inherit;font-weight:600;font-size:13px;cursor:pointer">Зрозуміло</button></div>
<div id="alerts"></div>
<div id="rest"></div>
<div class="grid">
  <div class="card c12 sum">
    <div class="top">
      <div class="big"><div class="hero" id="pct">—</div><span>завантажено</span></div>
      <div class="big"><div class="hero" id="sEta">—</div><span>до кінця</span></div>
      <span class="hctl"><button id="hcMini" title="Міні-вікно: маленьке вікно поверх інших, щоб стежити за бекапом" aria-label="Міні-вікно"><svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M13.5 6.5h-4v-4M2.5 9.5h4v4M9.5 6.5 14 2M6.5 9.5 2 14"/></svg></button><button id="hcGo" title="">…</button><button id="hcRe" title="Зупинити й одразу запустити бекап знову — якщо щось зависло. Бекап продовжиться з того ж місця.">↻</button></span>
    </div>
    <div class="bar"><i id="pbar" style="width:0"></i></div>
    <div class="kpis"><span id="pctsub"></span><span id="sSpeed"></span><span id="sPhone" style="display:none"></span><span id="sParts" title="Номер поточної частини / орієнтовно всього (частина — до 6 ГБ відео або 2 ГБ фото, не більше 600 файлів)"></span><span id="sFiles"></span></div>
  </div>
  <div class="card c8 left">
    <div class="label">Частини в роботі <span class="lhint">два процеси йдуть одночасно</span></div>
    <div class="lanes">
      <div class="lane" id="laneUp">
        <div class="lh"><span class="lt"><i style="background:var(--accent)"></i>У Google Фото</span><span class="ln" id="upNo"></span><span class="psrc" id="upSrc"></span>
          <span class="chips"><span id="st-index">Індексування</span><span id="st-upload">Вивантаження</span><span id="st-delete">Очищення</span></span></div>
        <div class="lm" id="curMain">—</div>
        <div class="bar"><i id="cbar" style="width:0"></i></div>
        <div class="muted" id="curSub"></div>
        <div class="pui" id="pui" title="Що зараз написано на екрані Google Фото на телефоні. Програма перевіряє кожні 30 с."></div>
      </div>
      <div class="lane" id="laneCp">
        <div class="lh"><span class="lt"><i style="background:var(--cyan)"></i>На телефон</span><span class="ln" id="cpNo"></span><span class="psrc" id="cpSrc"></span><span class="chips"><button class="rbtn" id="cpRestart" title="Зупинити й одразу запустити бекап знову. Він продовжиться з того ж місця — нічого не втрачається.">↻ Перезапустити</button><span id="cpState" class="on"></span></span></div>
        <div class="lm" id="cpMain">—</div>
        <div class="bar"><i id="cpBar" style="width:0;background:var(--cyan)"></i></div>
        <div class="muted" id="cpSub"></div>
      </div>
    </div>
    <figure class="pv" style="display:none"><div id="pvbox"></div></figure>
    <div class="pvlib" id="pvlib"></div>
  </div>
  <div class="card c4 right">
    <section class="rs phsec"><div class="label">Телефон</div><svg class="pxart" viewBox="0 0 80 160" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.6"><rect x="2" y="2" width="76" height="156" rx="11"/><path d="M2 62H78" /><path d="M2 13a11 11 0 0 1 11-11h54a11 11 0 0 1 11 11v49H2z" fill="currentColor" fill-opacity=".18" stroke="none"/><circle cx="17" cy="16" r="6"/><circle cx="17" cy="16" r="2.6"/><circle cx="31" cy="16" r="2.4"/><circle cx="40" cy="44" r="8.5"/><path d="M44.6 134.2a5.4 5.4 0 1 1-1.6-4.1M40.2 134h5" stroke-width="1.4"/></svg>
    <div class="ptl" id="phone"></div></section>
    <section class="rs"><div class="label">Швидкість, МБ/с</div>
    <div class="spd"><b id="spNow">—</b><span class="verd" id="spVerd"></span></div>
    <div class="muted" id="spSub" style="font-size:12px;margin:4px 0 8px"></div>
    <svg id="chart" width="100%" height="130" role="img" aria-label="Швидкість по 10 хвилин за останні години"></svg>
    <div class="legend"><span><i style="background:var(--good)"></i>швидко</span><span><i style="background:var(--cyan)"></i>норма</span><span><i style="background:var(--warn)"></i>повільно</span><span><i style="background:var(--bad)"></i>стоїть</span></div></section>
    <section class="rs idlebox"><div class="label"><span id="todayL">Сьогодні</span> <span class="tday" id="todayN"></span></div>
      <div class="up"><div title="Скільки часу від 00:00 телефон справді надсилав файли в Google Фото"><b id="upPct">—</b><span>часу вивантажує</span></div>
        <div class="idl" title="Сумарний час, коли вивантаження стояло (від 3 хв підряд)"><b id="upIdle">—</b><span>простої</span></div></div>
      <div class="ibar" id="idleBar"></div>
      <div class="causes" id="idleBy"></div><span class="errb" id="errB" style="display:none"></span></section>
  </div>
</div>
<footer class="pbfoot"><span class="muted" id="upd"></span><span class="links"><a href="https://www.instagram.com/iamlubart/" target="_blank" rel="noopener">Instagram @iamlubart</a><a class="don" href="https://send.monobank.ua/jar/6WUFX7Mb1" target="_blank" rel="noopener">♥ Підтримати на банку</a></span></footer>
</div><div id="tip"></div>
<script>
const $=id=>document.getElementById(id);
// Превʼю: горизонтальне — одне на 5 с; вертикальні — по 3 поруч, повністю, на 10 с.
const PVQ=[];let pvTimer=null;
async function pvGet(){const r=await fetch('/preview.jpg?'+Date.now()+'-'+Math.random());if(!r.ok)return null;
  let i={};try{i=JSON.parse(decodeURIComponent(r.headers.get('X-Caption')||'{}'))}catch(e){}
  const url=URL.createObjectURL(await r.blob()),im=new Image();
  await new Promise(res=>{im.onload=res;im.onerror=res;im.src=url});
  return {url,i,w:im.naturalWidth,h:im.naturalHeight};}
function pvCap(i,multi){if(!i.name)return'';
  const meta=(multi?[i.date,i.dur]:[i.date,i.kind,i.dur,i.res,i.mb!=null?i.mb+' МБ':null,i.cam,i.source]).filter(Boolean).map(esc).join(' · ');
  return `<b translate="no">${esc(i.name)}</b><span>${meta}</span>`;}
function pvNext(ms){clearTimeout(pvTimer);pvTimer=setTimeout(rotatePreview,ms);}
// «бібліотека»: 3 попередні превʼю під великим; клік — показати велике
const PVH=[];let PVCUR=null;
function pvLib(){const el=$('pvlib');
  // скільки мініатюр влазить: повні ряди в доступному місці, без обрізаних
  const W=el.clientWidth||300,cols=Math.max(1,Math.floor((W+8)/72)),cell=(W-(cols-1)*8)/cols;
  const wide=innerWidth>900;
  const rows=wide?Math.max(1,Math.floor((el.clientHeight+8)/(cell+8))):2;
  el.innerHTML=PVH.slice(0,cols*rows).map((x,k)=>`<button data-k="${k}" title="${esc(x.i.name||'')}"><img src="${x.url}" alt="">${x.i.kind==='відео'?'<i>▶</i>':''}</button>`).join('');}
function pvKeep(prev){if(!prev)return;PVH.unshift(prev);while(PVH.length>80){const d=PVH.pop();URL.revokeObjectURL(d.url);}pvLib();}
addEventListener('resize',()=>{clearTimeout(window._pvr);window._pvr=setTimeout(pvLib,200)});
$('pvlib').onclick=e=>{const b=e.target.closest('button[data-k]');if(!b)return;const x=PVH.splice(+b.dataset.k,1)[0];if(!x)return;
  PVQ.unshift(x);pvSkipKeep=false;rotatePreview(12000);};
let pvSkipKeep=false;
async function rotatePreview(hold){try{
  const first=PVQ.shift()||await pvGet();document.querySelector('figure.pv').style.display=first?'':'none';if(!first)return pvNext(5000);
  if(PVCUR&&PVCUR!==first)pvKeep(PVCUR);PVCUR=first;
  const items=[first];
  const box=$('pvbox'),multi=items.length>1;box.classList.remove('on');
  setTimeout(()=>{
    const fill=items.reduce((t,x)=>t+x.w/x.h,0)/(16/9),blur=!multi||fill<0.8;
    box.innerHTML=items.map(x=>`<div class="tile ${multi?'multi':''} ${blur?'single':''} ${x.h>x.w*1.05?'vert':''}" style="flex-grow:${multi&&!blur?(x.w/x.h).toFixed(3):1}">${blur?`<img class="bg" src="${x.url}" alt="">`:''}<img src="${x.url}" alt=""><div class="cap">${pvCap(x.i,multi)}</div></div>`).join('');
    box.classList.add('on');},350);
  pvNext(typeof hold==='number'?hold:first.h>first.w?7000:5000);
}catch(e){pvNext(5000);}}
setTimeout(rotatePreview,500);
const fmtB=b=>b==null?'—':b>=1e12?(b/1e12).toFixed(2)+' ТБ':b>=1e9?(b/1e9).toFixed(1)+' ГБ':(b/1e6).toFixed(0)+' МБ';
const fmtN=n=>n.toLocaleString('uk-UA');
const fmtT=t=>new Date(t*1000).toLocaleTimeString('uk-UA',{hour:'2-digit',minute:'2-digit'});
let ACTIVE=null, RUNNING=false;
function tickRuntime(){ if(!ACTIVE)return;
  let t=ACTIVE.sec+(RUNNING?Math.min(Math.max(0,Date.now()/1000-ACTIVE.last),600):0); t=Math.floor(t);
  const d=Math.floor(t/86400),h=Math.floor(t%86400/3600),m=Math.floor(t%3600/60),sec=t%60,p=n=>String(n).padStart(2,'0');
  const el=document.getElementById('runtime');
  el.textContent=d?` · ${d} д ${h} год`:` · ${p(h)}:${p(m)}:${p(sec)}`;
  el.style.opacity=RUNNING?.75:.5; }
setInterval(tickRuntime,1000);
function fmtDur(s){if(s==null)return'—';s=Math.round(s);const d=Math.floor(s/86400),h=Math.floor(s%86400/3600),m=Math.floor(s%3600/60);
 return d?`${d} д ${h} год`:h?`${h} год ${m} хв`:`${m} хв`;}
function esc(s){return String(s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]))}

const SPD=[[5,'швидко','var(--good)'],[2,'нормально','var(--cyan)'],[0.3,'повільно','var(--warn)'],[-1,'стоїть','var(--bad)']];
const lvl=m=>SPD.find(l=>m>=l[0]);let PAUSED=false;const CPW={k:'',t:Date.now()};
let lastPts=null,rzT=null;
addEventListener('resize',()=>{clearTimeout(rzT);rzT=setTimeout(()=>{if(lastPts)chart(lastPts)},120)});
function chart(pts){
  lastPts=pts;
  const svg=$('chart'),W=svg.clientWidth||300,H=130,L=22,R=4,T=8,B=20,STEP=600;
  if(!pts.length){svg.innerHTML=`<text x="0" y="60">Даних ще немає.</text>`;$('spNow').textContent='—';return;}
  // середні по 10 хв, МБ/с
  const now=pts[pts.length-1].t,start=now-4*3600,bk=[];
  for(let t=Math.floor(start/STEP)*STEP;t<=now;t+=STEP)bk.push({t,sum:0,n:0});
  for(const p of pts){if(p.t<start)continue;const k=Math.floor((p.t-bk[0].t)/STEP);if(bk[k]){bk[k].sum+=p.kb;bk[k].n++;}}
  bk.forEach(b=>b.m=b.n?b.sum/b.n/1000:null);
  // заголовок: середнє за останні 10 хв
  const last=pts.filter(p=>p.t>now-600),cur=last.reduce((a,p)=>a+p.kb,0)/Math.max(1,last.length)/1000;
  const lv=lvl(cur);$('spNow').textContent=cur.toFixed(1)+' МБ/с';
  const vd=$('spVerd');vd.textContent=lv[1];vd.style.color=lv[2];vd.style.boxShadow=`inset 0 0 0 1px ${lv[2]}`;
  const all=pts.filter(p=>p.t>now-3*3600),avg=all.reduce((a,p)=>a+p.kb,0)/Math.max(1,all.length)/1000;
  $('spSub').textContent=`за останні 10 хв · ≈ ${(cur*3.6).toFixed(0)} ГБ/год · за 3 год ${avg.toFixed(1)} МБ/с`;
  if(PAUSED||Date.now()/1000-now>300){$('spNow').textContent='—';vd.textContent='пауза';vd.style.color='var(--warn)';vd.style.boxShadow='inset 0 0 0 1px var(--warn)';
    $('spSub').textContent=PAUSED?'телефон не на зв’язку':'немає свіжих даних';}
  const top=Math.max(10,Math.ceil(Math.max(...bk.map(b=>b.m||0))/2)*2);
  const n=bk.length,bw=(W-L-R)/n,y=v=>T+(1-v/top)*(H-T-B);
  let g='';for(const v of [0,5,top]){if(v>top)continue;g+=`<line x1="${L}" x2="${W-R}" y1="${y(v)}" y2="${y(v)}" stroke="var(--line)"/><text x="${L-5}" y="${y(v)+4}" text-anchor="end">${v}</text>`;}
  bk.forEach((b,i)=>{const x=L+i*bw+1,w=Math.max(2,bw-2);
    if(b.m==null)return;
    const v=Math.max(b.m,0.15),c=lvl(b.m)[2];
    g+=`<rect x="${x.toFixed(1)}" y="${y(v).toFixed(1)}" width="${w.toFixed(1)}" height="${(y(0)-y(v)).toFixed(1)}" rx="2" fill="${c}"/>`;});
  g+=`<line x1="${L}" x2="${W-R}" y1="${y(avg)}" y2="${y(avg)}" stroke="var(--ink)" stroke-dasharray="4 3" opacity=".6"/>`;
  for(const i of [0,Math.floor(n/2),n-1])g+=`<text x="${L+i*bw+(i==n-1?bw:0)}" y="${H-5}" text-anchor="${i==0?'start':i==n-1?'end':'middle'}">${fmtT(i==n-1?now:bk[i].t)}</text>`;
  g+=`<rect x="${L}" y="${T}" width="${W-L-R}" height="${H-T-B}" fill="transparent" id="hit"/>`;
  svg.innerHTML=g;
  const tip=$('tip');
  $('hit').onmousemove=e=>{const r=svg.getBoundingClientRect(),i=Math.min(n-1,Math.max(0,Math.floor((e.clientX-r.left-L)/bw))),b=bk[i];
    tip.style.display='block';tip.style.left=(e.clientX+12)+'px';tip.style.top=(e.clientY-30)+'px';
    tip.textContent=b.m==null?`${fmtT(b.t)} · немає даних`:`${fmtT(b.t)}–${fmtT(b.t+STEP)} · ${b.m.toFixed(1)} МБ/с · ${lvl(b.m)[1]}`;};
  $('hit').onmouseleave=()=>{tip.style.display='none';};
}

// між бекапами: головне — постійний бекап з телефона, нове й історія, а не цифри минулого завантаження
let IDLE_OPEN=null,SID;
function sessDetails(d){
  const D=x=>x.slice(8,10)+'.'+x.slice(5,7),mx=Math.max(1,...d.days.map(x=>x.mb)),best=d.days.reduce((a,b)=>b.mb>a.mb?b:a,d.days[0]||{mb:0,d:''});
  const t=(v,l,x)=>`<div><b>${v}</b><span>${l}</span>${x?`<small>${x}</small>`:''}</div>`;
  return `<div class="dst">${t(fmtN(d.photos),'фото')}${t(fmtN(d.videos),'відео')}${d.sec>=60?t(fmtDur(d.sec),'час роботи'):''}${d.speed?t((d.speed/1e6).toFixed(1)+' МБ/с','середня швидкість'):''}${d.days.length>1?t(fmtB(best.mb*1e6),'найкращий день',D(best.d)):''}</div>
  ${d.days.length>1?`<div class="label" style="margin:16px 0 8px">Вивантажено по днях, ГБ</div><div class="dbars">${d.days.map(x=>`<div><b>${(x.mb/1000).toFixed(x.mb<10000?1:0)}</b><i style="height:${Math.max(2,Math.round(x.mb/mx*86))}px"></i><span>${D(x.d)}</span></div>`).join('')}</div>`:''}
  <div class="dnote">${d.skipped?`<p><span>Пропущено на ваше прохання, файлів:</span> <b>${fmtN(d.skipped)}</b></p>`:''}${d.unsure?`<p title="Google Фото не передавав ці файли повторно. Зазвичай це означає, що такі самі вже є в хмарі."><span>Без передавання, ймовірно вже були в хмарі, файлів:</span> <b>${fmtN(d.unsure)}</b></p>`:''}</div>`;}
const fmtF=n=>fmtN(n)+' '+(n%10==1&&n%100!=11?'файл':n%10>=2&&n%10<=4&&(n%100<12||n%100>14)?'файли':'файлів');
const RI=(d,w)=>`<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="${w||1.7}" stroke-linecap="round" stroke-linejoin="round">${d}</svg>`;
function drawIdle(s){const reg=s.kind==='regular',on=!!s.finished||reg,R=$('rest');document.querySelector('.wrap').classList.toggle('resting',on);if(!on)return;
  const c=s.cloud||{files:s.done,bytes:s.done_bytes},p=s.phone_sync,ph=s.phone||{},off=!s.running&&!!p;
  const phone=!p?['Телефон','Увімкніть, і нові фото з iPhone чи Android самі йтимуть у Google Фото.','<button data-a="files">Увімкнути</button>']
    :[esc(p.name),`<span>${esc(p.copy.charAt(0).toUpperCase()+p.copy.slice(1))}</span><br>${off?'Нові фото чекатимуть, поки бекап на паузі.':'Нові фото самі йдуть у Google Фото.'}`,
      p.frac!=null?`<div class="bar"><i style="width:${Math.min(100,p.frac*100).toFixed(0)}%;background:var(--cyan)"></i></div>`:`<button data-a="sync" data-k="${esc(p.kind)}" ${p.busy?'disabled':''}>Перевірити зараз</button>`];
  // регулярний бекап: кілька нових файлів з телефона — той самий екран, у колі відсоток
  let circ='',ttl='Усе в Google Фото',sub=`${fmtF(c.files)} · ${fmtB(c.bytes)}`;
  if(reg){const L=(s.current||{}).live,b=Math.min(s.total_bytes||0,(s.done_bytes||0)+(L&&s.running?Math.min(L.sent||0,L.size||0):0)),q=s.total_bytes?b/s.total_bytes:0;
    circ=`<div class="ring"><svg viewBox="0 0 100 100"><circle cx="50" cy="50" r="45" stroke="var(--track)"/><circle cx="50" cy="50" r="45" stroke="var(--accent)" stroke-dasharray="${(q*282.7).toFixed(1)} 283" transform="rotate(-90 50 50)"/></svg><b>${Math.floor(q*100)}%</b></div>`;
    ttl='Нове з телефона';sub=`${fmtN(s.done)} з ${fmtF(s.total)} · ${fmtB(s.total_bytes)}`;}
  const card=(ic,a)=>`<div><span class="ic">${RI(ic)}</span><b>${a[0]}</b><p>${a[1]}</p><div class="f">${a[2]}</div></div>`;
  const m=(v,l)=>`<div><b>${v}</b><span>${l}</span></div>`;
  const px=['Pixel',ph.connected===false?'Не підключено. Перевірте кабель.':'На зв’язку, готовий вивантажувати.',ph.connected===false?'':`<div class="m">${m(ph.temp!=null?ph.temp.toFixed(0)+' °C':'—','температура')}${m(ph.battery!=null?ph.battery+' %':'—','батарея')}${m(ph.free_gb!=null?ph.free_gb.toFixed(0)+' ГБ':'—','вільно')}</div>`];
  const day=t=>new Date(t*1000).toLocaleDateString('uk-UA',{day:'2-digit',month:'2-digit',year:'numeric'});
  const H=(s.sessions||[]).map(d=>`<details data-e="${d.end}" ${IDLE_OPEN==d.end?'open':''}><summary><b>${day(d.end)}</b><em>${fmtF(d.files)} · ${fmtB(d.bytes)}</em></summary>${sessDetails(d)}</details>`).join('');
  const G=(s.regular||[]).map(d=>`<div class="hr"><b>${day(d.end)}</b><em>${fmtF(d.files)} · ${fmtB(d.bytes)}</em></div>`).join('');
  const h=`<div class="rhero ${off?'off':''}"><div class="rctl"><button class="sq" data-a="mini" title="Міні-вікно">${$('hcMini').innerHTML}</button><button data-a="${s.running?'stop':'start'}" class="${off?'go':''}">${s.running?'Призупинити':off?'Продовжити':'Почати бекап'}</button></div>
    ${circ&&!off?circ:`<i>${off?RI('<path d="M9 6v12M15 6v12"/>',3):RI('<path d="M5 12.5l4.5 4.5L19 7.5"/>',2.6)}</i>`}<h2>${off?'На паузі':ttl}</h2><p>${sub}</p></div>
  <div class="r3">${card('<rect x="7" y="2.5" width="10" height="19" rx="2.5"/><path d="M11 18.5h2"/>',phone)}${card('<path d="M3 7.5a2 2 0 0 1 2-2h4l2 2.5h8a2 2 0 0 1 2 2v7.5a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/><path d="M12 11v5M9.5 13.5h5"/>',['Папка або диск','Додайте фото й відео з комп’ютера. Програма вивантажить лише нове.','<a class="b" href="/files">+ Додати папку</a>'])}${card('<path d="M7 18.5h10a4 4 0 0 0 .6-7.95A6 6 0 0 0 6.1 9.6 4.5 4.5 0 0 0 7 18.5z"/><path d="M12 16v-5M9.8 13 12 10.8 14.2 13"/>',px)}</div>
  <div class="r2"><div class="rhist"><div class="label">Регулярні, з телефона</div><div class="hist">${G||'<div class="hr"><em>Тут з’являться нові файли з телефона.</em></div>'}</div></div><div class="rhist"><div class="label">Великі бекапи</div><div class="hist">${H||'<div class="hr"><em>Ще не було.</em></div>'}</div></div></div>`;
  if(R._h!==h){R._h=h;R.innerHTML=h;}}
$('rest').addEventListener('toggle',e=>{const d=e.target;if(!d.dataset||!d.dataset.e)return;if(d.open){IDLE_OPEN=d.dataset.e;$('rest').querySelectorAll('details[open]').forEach(x=>{if(x!==d)x.open=false;});}else if(IDLE_OPEN==d.dataset.e)IDLE_OPEN=null;},true);
$('rest').addEventListener('click',async e=>{const b=e.target.closest('button[data-a]');if(!b)return;
  const a=b.dataset.a;if(a==='files'){location.href='/files';return;}if(a==='mini'){$('hcMini').click();return;}
  b.disabled=true;const r=await hcPost(a==='sync'?'/api/'+b.dataset.k+'/sync':'/api/'+a);if(r&&r.ok===false&&r.msg)alert(r.msg);setTimeout(tick,800);});

async function tick(pre){
  let s=pre;if(!s){try{s=await (await fetch('/api/status')).json();}catch(e){$('upd').textContent='Сервер сторінки не відповідає.';return;}
    if(s.build){if(window.PBB&&PBB!==s.build){location.reload();return;}window.PBB=s.build;}
    try{localStorage.setItem('pbLast',JSON.stringify(s));}catch(e){}}
  // стан
  let st='Працює',col='var(--good)';
  if(s.finished&&(s.running||!s.phone_sync)){st=s.running?'Чекає нового':'Усе вивантажено';col='var(--good)';}
  else if(s.kind==='regular'&&s.running&&!s.disconnected_since&&s.phone&&s.phone.connected){st='Вивантажує нове';}
  else if(!s.running){st='Зупинено';col='var(--bad)';}
  else if(s.disconnected_since||(s.phone&&!s.phone.connected)){st='Пауза: телефон не на зв’язку';col='var(--warn)';}
  PAUSED=!!(s.running&&!s.finished&&(s.disconnected_since||(s.phone&&!s.phone.connected)));
  if(SID!==undefined&&SID!==s.since){[...PVH,...PVQ].forEach(x=>URL.revokeObjectURL(x.url));PVH.length=0;PVQ.length=0;PVCUR=null;$('pvbox').innerHTML='';pvLib();}   // новий бекап — без кадрів попереднього
  SID=s.since;
  try{drawPui(s);}catch(e){}
  if(s.active&&s.active.last){ACTIVE=s.active; RUNNING=!!s.running&&!s.finished; tickRuntime();}
  {let seen=0;try{seen=localStorage.getItem('pbTipVid');}catch(e){}$('tipVid').style.display=s.running&&!s.finished&&s.kind!=='regular'&&!seen?'':'none';}
  $('stDot').style.background=col;$('stTxt').textContent=st;$('runtime').style.display=s.finished||s.kind==='regular'?'none':'';
  // загальний
  const pctB=s.total_bytes?s.done_bytes/s.total_bytes:null, pctF=s.total?s.done/s.total:0;
  const pct=(pctB??pctF)*100;
  $('pct').textContent=pct.toFixed(pct<10?2:1)+'%';
  $('pbar').style.width=Math.max(pct,.3)+'%';
  $('pctsub').textContent=s.total_bytes?`${fmtB(s.done_bytes)} з ${fmtB(s.total_bytes)}`:'список готується…';
  $('sFiles').textContent=`${fmtN(s.done)} з ${fmtN(s.total)} файлів`;
  if(s.kinds){const v=s.kinds.video,p=s.kinds.photo;
    const left=Math.max(Math.ceil((v[2]-v[3])/3.7e9),Math.ceil((v[0]-v[1])/600))+(p[0]-p[1]>0?1:0);
    {const no=(s.current&&s.current.no)||s.batches_done;$('sParts').textContent=`частина ${fmtN(no)} з ~${fmtN(no+left)}`;}}
  $('sSpeed').textContent=s.throughput&&!s.finished?'в середньому '+(s.throughput/1e6).toFixed(1)+' МБ/с':'';$('sSpeed').title='Середня швидкість бекапу — з неї рахується час до кінця';
  $('sEta').textContent=s.eta?fmtDur(s.eta):'—';$('sParts').style.display='none';
  drawIdle(s);
  // частини в роботі: вивантаження в Google Фото і паралельне копіювання наступної частини на телефон
  {
  const c=s.current,g=s.stage;
  const isCopy=x=>x&&(x.phase==='copy'||x.phase==='staged');
  const up=c&&!isCopy(c)?c:null;                 // частина, що йде в Google Фото
  const cp=isCopy(c)?c:(g||null);                // частина, що копіюється на телефон
  $('laneUp').classList.toggle('main',!!up);$('laneUp').classList.toggle('idle',!up);
  $('laneCp').classList.toggle('main',!up);
  $('laneCp').style.order=up?1:0;$('laneUp').style.order=up?0:1;   // на старті копіювання — першим
  // вивантаження
  if(!up){
    $('upNo').textContent='';
    ['index','upload','delete'].forEach(p=>$('st-'+p).className='');
    $('curMain').textContent=cp?'Чекає першої частини':'—';
    $('curSub').textContent=cp?'Почнеться, щойно перша частина скопіюється на телефон.':'';
  }else{
    $('upNo').textContent=`частина № ${up.no} · ${fmtN(up.files)} файлів · ${fmtB(up.bytes)}`;
    const ph=up.phase==='upload'&&up.index?'index':up.phase;
    const order=['index','upload','delete','done'],i=order.indexOf(ph);
    ['index','upload','delete'].forEach((p,j)=>{$('st-'+p).className=j===i?'on':j<i?'ok':'';});
    let c=up;
    if(c.phase==='upload'){
      const L=c.live, I=c.index;
      if(I){
        $('curMain').textContent=`Google Фото готує ${fmtN(I.files)} файлів`;
        $('cbar').style.width=Math.min(100,I.elapsed/Math.max(I.est,1)*100)+'%';
        $('curSub').textContent=I.left>0?`Вивантаження почнеться приблизно за ${fmtDur(I.left)}`:'Вивантаження от-от почнеться';
      }else{
        const multi=L&&L.parts;   // кілька частин на телефоні — показуємо їх разом
        const tot=(multi?L.size:c.bytes)/1e6,sent=L?L.sent/1e6:Math.max(0,c.sent_mb||0);
        if(multi){c=Object.assign({},c,{files:L.files});$('upNo').textContent=`на телефоні ${fmtB(L.size)} · ${fmtN(L.files)} файлів · частини № ${L.parts[0]}–${L.parts[1]}`+(L.fill?' · заповнення':'');}
        const gl=L&&L.g_left!=null&&L.g_left<=c.files?L.g_left:null;
        const pu=s.phone_ui, fresh=pu&&pu.photos_front&&Date.now()/1000-pu.t<120;
        const comp=fresh&&(pu.texts||[]).some(x=>/Backup complete/.test(x));
        if(comp&&sent>=0.5*tot){
          $('curMain').textContent=`Вивантажено ${fmtN(c.files)} з ${fmtN(c.files)} файлів`;
          $('cbar').style.width='100%';
        }else if(gl!=null){
          const u=c.files-gl;
          $('curMain').textContent=`Вивантажено ${fmtN(u)} з ${fmtN(c.files)} файлів`;
          $('cbar').style.width=Math.min(100,u/Math.max(c.files,1)*100)+'%';
        }else if(L&&L.saver){
          $('curMain').textContent=`Надіслано ≈ ${fmtN(Math.round(sent))} МБ · Google Фото стискає файли`;
          $('cbar').style.width=Math.min(95,sent/Math.max(tot,1)*100)+'%';
        }else{
          $('curMain').textContent=`Надіслано ≈ ${fmtN(Math.round(Math.min(sent,tot)))} з ${fmtN(Math.round(tot))} МБ`;
          $('cbar').style.width=Math.min(100,sent/Math.max(tot,1)*100)+'%';
        }
        if(L){
          const eta=L.g_min!=null?L.g_min*60:(sent<tot?L.eta:null);
          if(comp&&sent>=0.5*tot)$('curSub').textContent='Google Фото пише «усе вивантажено» — закриваю частину, беру наступну';
          else $('curSub').textContent=`до кінця ${multi?'':'частини '}≈ ${eta!=null?fmtDur(eta):'—'} · оновлено ${Math.max(0,Math.round(Date.now()/1000-L.t))} с тому`;
        }else $('curSub').textContent=c.minute!=null?`Хвилина ${c.minute} · зараз ${fmtN(c.rate_kb)} КБ/с`:'Android індексує нові файли…';
      }
    }else if(c.phase==='delete'){
      $('curMain').textContent=`Видаляю ${fmtN(c.files)} копій з телефона`;$('cbar').style.width='100%';
      $('curSub').textContent='У хмарі Google Фото вони лишаються.';
    }else{
      $('curMain').textContent='Частину завершено';$('cbar').style.width='100%';
      $('curSub').textContent=cp?`Далі — частина № ${cp.no}`:'';
    }
  }
  {const src=b=>{const r=(b&&b.recent)||[];const ph=r.filter(x=>/^(\.\/)?@(iphone|android)\//.test(x.key||'')).length;return ph&&ph>=r.length/2?('з '+(/@iphone/.test(r[0].key)?'iPhone':'Android')):'';};
   $('upSrc').textContent=s.running?src(s.current):'';$('cpSrc').textContent=s.running?src(s.stage):'';
   const p=s.phone_sync;$('sPhone').style.display=p&&p.waiting?'':'none';if(p&&p.waiting)$('sPhone').textContent=`${p.name}: ще ${Number(p.waiting).toLocaleString('uk-UA')} файлів у черзі`;}
  // копіювання
  if(!cp){
    $('cpNo').textContent='';$('cpState').textContent='очікує';$('cpState').className='';
    $('cpMain').textContent=s.done>=s.total&&s.total?'Усі файли вже скопійовано':(s.running?'Готую наступну частину…':'Бекап не запущено');
    $('cpBar').style.width='0';$('cpSub').textContent=s.running||(s.done>=s.total&&s.total)?'':'Натисніть «Почати бекап» у Налаштуваннях.';
    if(!s.running)$('cpState').textContent='зупинено';
  }else{
    const ready=cp.phase==='staged';
    $('cpNo').textContent=`частина № ${cp.no}`;
    $('cpState').textContent=ready?'готова':'копіюється';$('cpState').className=ready?'done':'on';
    $('cpBar').style.width=(ready?100:Math.min(100,cp.bytes/Math.max(cp.limit,1)*100))+'%';
    $('cpMain').textContent=`${fmtB(cp.bytes)}${ready?'':' з '+fmtB(cp.limit)} · ${fmtN(cp.files)} файлів`;
    const left=(cp.limit-cp.bytes)/Math.max(cp.copy_speed,1);
    $('cpSub').title=ready&&up&&!false?`Уже на телефоні. Піде в Google Фото, щойно завершиться частина № ${up.no}. Наступну частину почну копіювати після цього — щоб не переповнити пам'ять телефона.`:'';
    $('cpSub').textContent=ready?(false?'Зараз піде на телефон':up?`Чекає черги — піде після частини № ${up.no}`:'Зараз піде в Google Фото')
      :(cp.copy_speed>1e5&&cp.bytes>0?`${(cp.copy_speed/1e6).toFixed(1)} МБ/с · до кінця ≈ ${fmtDur(left)}`:'Починається…');
    // зависання: розмір частини не росте 8+ хв, хоча телефон на зв'язку (пауза на час індексації — кілька хвилин)
    if(!ready){const k=cp.no+':'+cp.bytes;if(k!==CPW.k){CPW.k=k;CPW.t=Date.now();}
      const st=(Date.now()-CPW.t)/60000;
      if(st>=8&&!PAUSED){$('cpSub').textContent=`Копіювання не рухається ${Math.round(st)} хв. Натисніть «Перезапустити» — бекап продовжиться з того ж місця.`;}
      $('cpRestart').classList.toggle('hot',st>=8&&!PAUSED);$('hcRe').classList.toggle('hot',st>=8&&!PAUSED);}
    else {$('cpRestart').classList.remove('hot');$('hcRe').classList.remove('hot');}
  }
  if(PAUSED){
    const w='Продовжу, щойно телефон знову підключиться.';
    if(up){$('curMain').textContent='Пауза';$('curSub').textContent=w;['index','upload','delete'].forEach(p=>$('st-'+p).className='');}
    if(cp&&cp.phase!=='staged'){$('cpState').textContent='пауза';$('cpState').className='';$('cpSub').textContent=w;}
  }
  }
  // телефон
  const p=Object.assign({},s.phone);
  // телефон іноді не встигає відповісти на одне з питань (кабель, батарея, температура…) — тоді беремо останнє відоме
  // значення (до 2 хв), щоб блок «Телефон» не стрибав
  {const K=['usb','battery','charging','left_min','temp','free_gb','total_gb','wifi','rssi','freq'],L=window.PHLAST||{};
   if(p.connected){K.forEach(k=>{if(p[k]==null&&L[k]!=null&&Date.now()-L.at<120000)p[k]=L[k];});
     window.PHLAST=Object.assign({},L,Object.fromEntries(K.filter(k=>s.phone[k]!=null).map(k=>[k,s.phone[k]])),{at:Date.now()});}}
  const IC={usb:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M9 7V3h6v4"/><rect x="6" y="7" width="12" height="7" rx="2"/><path d="M12 14v8"/></svg>',
    disk:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="3" y="5" width="18" height="14" rx="3"/><path d="M7 15h4"/></svg>',
    bat:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="2" y="7" width="18" height="10" rx="2"/><path d="M22 11v2"/></svg>',
    temp:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M14 14.8V5a2 2 0 1 0-4 0v9.8a4 4 0 1 0 4 0z"/></svg>',
    wifi:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M2 9a15 15 0 0 1 20 0M5.5 12.5a10 10 0 0 1 13 0M9 16a5 5 0 0 1 6 0"/><circle cx="12" cy="19.5" r="1"/></svg>',
    up:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M12 19V5M6 11l6-6 6 6"/></svg>'};
  const T=(ic,k,v,extra='',cls='')=>`<div class="pt ${cls}"><div class="k">${IC[ic]}${k}</div><div class="v">${v}</div>${extra}</div>`;
  const MB=(pc,c)=>`<div class="mb"><i style="width:${Math.max(0,Math.min(100,pc))}%;background:${c}"></i></div>`;
  let ph='';
  const fmtLeft=m=>m>=90?`≈ ${Math.round(m/60)} год`:`≈ ${Math.max(1,Math.round(m))} хв`;
  const AL=[], WARN='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M12 3 2 20h20L12 3z"/><path d="M12 10v4M12 17.5v.01"/></svg>';
  if(!p.connected){
    ph=T('usb','Телефон','<span style="color:var(--bad)">не на зв’язку</span>','','wide');
    if(s.running&&!s.finished)AL.push(['bad','Телефон не на зв’язку',p.wifi_mode?
      `Програма шукає його в мережі${p.ip?' ('+p.ip+')':''}. Перевірте, що телефон увімкнений і на тому ж Wi‑Fi. Якщо він перезапускався — підключіть кабелем на кілька секунд.`
      :'Перевірте USB-кабель і чи увімкнений телефон. Бекап продовжиться сам.']);
  }
  else{
    {const w=p.via==='wifi';
     const u=p.usb,us=u?`${u.name} · ${u.mbps>=1000?u.mbps/1000+' Гбіт/с':u.mbps+' Мбіт/с'}`:'';
     const ut=u&&u.mbps<480?` · кабель ${us} — повільний, замініть`:(u?` · кабель ${us}`:'');
     ph+=T(w?'wifi':'usb','Підключення',w?`Wi‑Fi<small>${esc(p.ip||'')}${ut}</small>`:`<span title="${p.wifi_mode?'Можна від’єднати — бекап перейде на Wi‑Fi':''}">Кабель<small>${us}</small></span>`,'',(u&&u.mbps<480?'wide warn':'wide'));}
    if(p.battery!=null&&!p.charging){
      const low=p.battery<25||(p.left_min!=null&&p.left_min<45);
      AL.push([low?'bad':'warn','Телефон не заряджається',
        `Батарея ${p.battery}%${p.left_min!=null?` — вистачить ${fmtLeft(p.left_min)}`:''}. Поставте телефон на зарядку: коли він сяде, бекап зупиниться.${p.via==='wifi'?' Підійде будь-яка зарядка — кабель до Mac не потрібен.':''}`]);
    }
    if(p.temp!=null&&p.temp>=42)AL.push([p.temp>=45?'bad':'warn','Телефон перегрівається','Від нагріву Pixel сам пригальмовує, і вивантаження йде в 2–3 рази повільніше, а батарея зношується. Охолодіть телефон: кулер для телефона на задній кришці, без чохла, на твердій поверхні, подалі від тепла.']);
    if(p.free_gb!=null){const used=(1-p.free_gb/p.total_gb)*100;ph+=T('disk','Вільно',`${p.free_gb.toFixed(1)}<small>з ${p.total_gb.toFixed(0)} ГБ</small>`,MB(used,used>85?'var(--warn)':'var(--cyan)'));}
    if(p.battery!=null){const bc=p.charging?'':(p.battery<25||(p.left_min!=null&&p.left_min<45)?'bad':'warn');
      ph+=T('bat','Батарея',`${p.battery}%<small>${p.charging?'⚡':(p.left_min!=null?'не заряджається · '+fmtLeft(p.left_min):'не заряджається')}</small>`,MB(p.battery,p.battery<30?'var(--bad)':p.charging?'var(--good)':'var(--warn)'),(bc||'')+' batt');}
    if(p.temp!=null){const tc=p.temp>=44?'var(--bad)':p.temp>=40?'var(--warn)':'var(--good)';ph+=T('temp','Температура',`<span style="color:${tc}">${p.temp.toFixed(1)} °C</span>`,MB((p.temp-20)/30*100,tc));}
    {let v='—';if(p.wifi===false)v='<span style="color:var(--bad)">вимкнено</span>';
     else if(p.wifi){const n=p.rssi?(p.rssi>=-55?4:p.rssi>=-65?3:p.rssi>=-75?2:1):0,c=n>=3?'var(--good)':n==2?'var(--warn)':'var(--bad)';
       v=p.rssi?`${p.freq>4900?'5':'2.4'} ГГц<span class="sig" style="color:${c}" title="Сигнал ${p.rssi} дБм">${[1,2,3,4].map(k=>`<i class="${k<=n?'on':''}" style="height:${k*3+2}px"></i>`).join('')}</span>`:'увімкнено';}
     ph+=T('wifi','Wi-Fi',v);}
    if(false&&p.up!=null)ph+=T('up','Відправка зараз',`${(p.up/1e6).toFixed(2)} МБ/с<small>${(p.up*8/1e6).toFixed(1)} Мбіт/с</small>`,'','wide');
  }
  $('phone').innerHTML=ph;
  $('alerts').innerHTML=AL.map(a=>`<div class="alrt ${a[0]}">${WARN}<div><b>${a[1]}</b><span>${a[2]}</span></div></div>`).join('');
  chart(s.rates);
  if(s.idle){const I=s.idle,h=m=>m>=60?`${Math.floor(m/60)} год ${m%60} хв`:`${m} хв`;
    const C={'дублікати':'var(--purple)','копіювання':'var(--warn)','перезапуск':'var(--cyan)','збій':'var(--bad)','індексація':'var(--ink2)','немає зв\'язку':'var(--bad)','програма не працювала':'var(--bad)','зупинено':'var(--ink2)','інше':'var(--line)'};
    const T={'дублікати':'Google Фото не вантажить: файли вже в хмарі','копіювання':'наступна частина копіюється на телефон','перезапуск':'перезапуск скрипту','збій':'збій на телефоні','індексація':'Google Фото індексує нову частину','немає зв\'язку':'телефон не на зв\'язку','інше':'причина невідома','програма не працювала':'програма або Mac були вимкнені','зупинено':'бекап зупинили кнопкою'};
    const span=Math.max(1,I.span),up=Math.max(0,100-I.total/span*100);
    $('upPct').textContent=up.toFixed(0)+'%';
    $('upIdle').textContent=I.total?h(I.total):'0';
    {const d=I.today||{},own=s.since&&s.since>new Date().setHours(0,0,0,0)/1000;$('todayL').textContent=own?'Цей бекап':'Сьогодні';$('todayN').textContent=d.parts?`вивантажено ${d.mb>=1000?(d.mb/1000).toFixed(1)+' ГБ':d.mb+' МБ'} · ${d.files.toLocaleString('uk-UA')} файлів`:own?'':'з 00:00';}
    if(!I.span){$('upPct').textContent='—';$('upIdle').textContent='—';}
    const eb=$('errB');eb.style.display='none';eb.textContent=`⚠ Помилок за 3 год: ${s.error_count}`;
    $('idleBar').innerHTML=!I.span?'':`<i style="flex:${span-I.total};background:var(--good)" title="вивантаження"></i>`+I.by.map(([w,m])=>`<i title="${esc(T[w]||w)}: ${h(m)}" style="flex:${m};background:${C[w]||'var(--line)'}"></i>`).join('');
    const mx=Math.max(1,...I.by.map(x=>x[1]));
    const NM={'дублікати':'файли вже в хмарі','копіювання':'чекав на копіювання','перезапуск':'перезапуск','збій':'збій телефона','індексація':'Google Фото індексує','немає зв\'язку':'телефон відʼєднано','інше':'інше','програма не працювала':'програма не працювала','зупинено':'зупинено вами'};
    const top=I.by.filter(x=>x[1]>=10).slice(0,3),rest=I.by.filter(x=>!top.includes(x));
    const restM=rest.reduce((a,x)=>a+x[1],0);
    $('idleBy').innerHTML=top.map(([w,m,c])=>`<span class="n" title="${esc(T[w]||w)} · ${c} раз(и)"><i style="background:${C[w]||'var(--line)'}"></i>${esc(NM[w]||w)}</span><span class="t"><i style="width:${m/mx*100}%;background:${C[w]||'var(--line)'}"></i></span><span class="v">${h(m)}</span>`).join('')+(restM?`<span class="n" title="${esc(rest.map(([w,m])=>(NM[w]||w)+': '+h(m)).join(' · '))}"><i style="background:var(--line)"></i>${top.length?'інші причини':'короткі паузи'}</span><span class="t"></span><span class="v">${h(restM)}</span>`:'')||(I.span?'<span class="n">простоїв немає</span>':'<span class="n">даних ще немає — бекап не запускався</span>');}
  $('upd').textContent='Pixel Backup · автор Любомир Гаврильчак';
  drawHc(s);
}

// керування з головної: призупинити / продовжити / перезапустити
let HC={busy:false};
async function hcPost(path){const r=await fetch(path,{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});
  try{return await r.json()}catch(e){return {ok:r.ok}}}
function drawHc(s){if(HC.busy)return;HC.running=!!s.running;const g=$('hcGo'),r=$('hcRe');
  if(s.running){g.innerHTML='<span class="i"><svg width="10" height="11" viewBox="0 0 10 11"><rect x="1" y="0" width="3" height="11" rx="1" fill="currentColor"/><rect x="6" y="0" width="3" height="11" rx="1" fill="currentColor"/></svg></span><span class="t">Призупинити</span>';g.className='';g.title='Акуратно зупиняє бекап. Що вже вивантажено — збережено; незавершена частина скопіюється знову після «Продовжити».';r.style.display='';}
  else{g.innerHTML='<span class="i"><svg width="10" height="11" viewBox="0 0 10 11"><path d="M1 0.8v9.4c0 .6.7 1 1.2.6l7-4.7c.4-.3.4-.9 0-1.2l-7-4.7C1.7-.2 1 .2 1 .8z" fill="currentColor"/></svg></span><span class="t">'+(s.done>0?'Продовжити':'Почати бекап')+'</span>';g.className='go';g.title='Запускає бекап. Продовжить з місця, де зупинився.';r.style.display='none';}
  g.disabled=false;r.disabled=false;}
$('tipVidX').onclick=()=>{try{localStorage.setItem('pbTipVid','1');}catch(e){}$('tipVid').style.display='none';};
$('hcMini').onclick=()=>{try{webkit.messageHandlers.pb.postMessage('mini:on');}catch(e){location.href='/mini';}};
$('hcGo').onclick=async()=>{const run=HC.running;
  HC.busy=true;$('hcGo').disabled=true;$('hcGo').textContent=run?'Зупиняю…':'Запускаю…';
  const res=await hcPost(run?'/api/stop':'/api/start');HC.busy=false;
  if(res&&res.check){location.href='/setup';return}
  if(res&&res.ok===false&&res.msg)alert(res.msg);tick();};
$('hcRe').onclick=async()=>{if(!confirm('Перезапустити бекап? Він зупиниться і одразу почнеться знову з того ж місця.'))return;
  HC.busy=true;$('hcRe').disabled=true;$('hcGo').disabled=true;await hcPost('/api/restart');HC.busy=false;tick();};
// одразу показати останні відомі цифри, поки не прийшли свіжі
try{const pl=localStorage.getItem('pbLast');const pj=pl&&JSON.parse(pl);if(pj&&Date.now()/1000-pj.now<120)tick(pj).catch(()=>{});}catch(e){}
tick();setInterval(tick,5000);
$('cpRestart').onclick=async()=>{if(!confirm('Перезапустити бекап? Він зупиниться і одразу почнеться знову з того ж місця. Частина, що копіювалась, докопіюється.'))return;
  const b=$('cpRestart');b.disabled=true;b.textContent='Перезапускаю…';
  try{await fetch('/api/restart',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});}catch(e){}
  setTimeout(()=>{b.disabled=false;b.textContent='↻ Перезапустити';CPW.t=Date.now();},20000);};
function puiText(t){let m;
  if(m=t.match(/^Backing up (\d[\d,]*) (photos?|videos?|items?)/i))return 'лишилось '+m[1]+' '+(/video/i.test(m[2])?'відео':'файлів');
  if(m=t.match(/(\d+) (min|hr|hour)s? remaining/i))return '≈ '+m[1]+(m[2]=='min'?' хв':' год');
  if(m=t.match(/(\d[\d,]*) items? left/i))return 'лишилось '+m[1]+' файлів';
  const M={'Backup complete':'усе вивантажено','Checking time remaining':'рахує час','Preparing backup':'готується до вивантаження','Scanning your photo library':'сканує бібліотеку','Waiting for Wi-Fi':'чекає Wi‑Fi','Waiting for connection':'чекає з’єднання','Paused':'на паузі','Backup is off':'бекап вимкнено','Getting ready to back up':'готується'};
  for(const k in M)if(t.indexOf(k)===0)return M[k];return t;}
function drawPui(s){const u=s.phone_ui,el=$('pui');if(!u){el.innerHTML='';return;}
  const tx=(u.texts||[]).filter(t=>!/^Backing up|remaining|items? left/i.test(t));
  el.innerHTML=u.photos_front?(tx.length?'Google Фото на телефоні: <b>'+tx.map(puiText).join(' · ')+'</b>':''):'На телефоні не відкрито Google Фото';}
</script></body></html>"""


VIDEO_EXT = {".mov", ".mp4", ".m4v", ".3gp", ".avi", ".mts"}
PV_DIR = tempfile.mkdtemp(prefix="pixel-preview-")
def _jpeg_size(b):
    """(ширина, висота) JPEG з байтів; None — якщо не вдалося."""
    i = 2
    while i + 9 < len(b):
        if b[i] != 0xFF:
            return None
        m = b[i + 1]
        if m in (0xC0, 0xC1, 0xC2):
            return int.from_bytes(b[i + 7:i + 9], "big"), int.from_bytes(b[i + 5:i + 7], "big")
        i += 2 + int.from_bytes(b[i + 2:i + 4], "big")
    return None


class _HPool:
    """Черга превʼю з перевагою горизонтальних: вертикальні чекають у запасі
    і йдуть на показ, лише коли горизонтальних немає або вертикальних набралось більше 3."""
    def __init__(self):
        self.main, self.held = __import__("collections").deque(maxlen=12), __import__("collections").deque()

    def append(self, item):
        wh = _jpeg_size(item[0])
        if wh and wh[1] > wh[0] * 1.05:
            self.held.append(item)
            if len(self.held) > 3:
                self.main.append(self.held.popleft())
        else:
            self.main.append(item)

    def popleft(self):
        return self.main.popleft() if self.main else self.held.popleft()

    def __len__(self):
        return len(self.main) + len(self.held)


PREVIEW = {"pool": _HPool(), "seen": set(), "last": None, "last_req": time.time(), "lock": threading.Lock()}
path_cache = {"m": None, "map": {}}


def src_paths():
    fs = [WORK, os.path.join(STATE, "extra.tsv"), os.path.join(STATE, "takeout.tsv")]
    m = tuple(os.path.getmtime(f) if os.path.exists(f) else 0 for f in fs)
    if m != path_cache["m"]:
        mp = {}
        for f in fs:
            for line in read_lines(f):
                q = line.split("\t")
                if len(q) >= 2:
                    mp[q[0]] = q[1]
        path_cache.update(m=m, map=mp)
    return path_cache["map"]


dates_cache = {"m": None, "map": {}}


def shown_date(key):
    """Дата, яку покаже Google Фото: виправлена, з метаданих або дата файлу (з dates.tsv)."""
    f = os.path.join(STATE, "dates.tsv")
    m = os.path.getmtime(f) if os.path.exists(f) else 0
    if m != dates_cache["m"]:
        mp = {}
        for line in read_lines(f):
            r = line.split("\t")
            if len(r) >= 5:
                d = r[4] if r[1] == "fix" and r[4] else (r[2].split(" (")[0] if r[2] else r[3])
                mp[r[0]] = d
        dates_cache.update(m=m, map=mp)
    return dates_cache["map"].get(key)


def file_info(key, src, ext):
    info = {"name": os.path.basename(src), "kind": "відео" if ext in VIDEO_EXT else "фото"}
    parts = key[2:].split("/")
    info["source"] = "Google Takeout" if parts[0] == "@takeout" else parts[0]
    try:
        info["mb"] = round(os.path.getsize(src) / 1e6, 1)
    except OSError:
        pass
    d = shown_date(key)
    try:
        out = subprocess.run(["mdls", "-name", "kMDItemContentCreationDate", "-name", "kMDItemAcquisitionMake",
                              "-name", "kMDItemAcquisitionModel", "-name", "kMDItemDurationSeconds",
                              "-name", "kMDItemPixelWidth", "-name", "kMDItemPixelHeight", src],
                             capture_output=True, text=True, timeout=5).stdout
        md = {}
        for line in out.splitlines():
            k, _, v = line.partition("=")
            v = v.strip().strip('"')
            if v and v != "(null)":
                md[k.strip()] = v
        if md.get("kMDItemPixelWidth") and md.get("kMDItemPixelHeight"):
            info["res"] = f'{md["kMDItemPixelWidth"]}×{md["kMDItemPixelHeight"]}'
        if md.get("kMDItemDurationSeconds") and ext in VIDEO_EXT:
            sec = int(float(md["kMDItemDurationSeconds"]))
            info["dur"] = f"{sec // 60}:{sec % 60:02d}"
        cam = " ".join(x for x in (md.get("kMDItemAcquisitionMake"), md.get("kMDItemAcquisitionModel")) if x)
        if cam:
            info["cam"] = cam
        if not d and md.get("kMDItemContentCreationDate"):
            d = md["kMDItemContentCreationDate"][:19]
    except Exception:
        pass
    if d:
        try:
            info["date"] = time.strftime("%d.%m.%Y %H:%M", time.strptime(d[:19], "%Y-%m-%d %H:%M:%S"))
        except ValueError:
            info["date"] = d
    return info


def make_one():
    """Готує одне превʼю (фото або кадр з відео) з двох останніх частин і кладе в пул."""
    bfs = sorted(glob.glob(os.path.join(STATE, "batch_*.txt")))[-2:]
    keys = []
    for bf in bfs:
        keys += [l.split("\t")[1] for l in read_lines(bf) if l.count("\t") >= 1]
    base = session_base()
    keys = [k for k in keys if k not in base]
    fresh = [k for k in keys if k not in PREVIEW["seen"]]
    if not fresh:  # усі файли цих частин уже показані — починаємо коло заново
        PREVIEW["seen"].clear(); fresh = keys
    keys = fresh
    random.shuffle(keys)
    paths = src_paths()
    for key in keys[:6]:
        src = paths.get(key)
        if not src or not os.path.exists(src):
            continue
        ext = os.path.splitext(src)[1].lower()
        out = os.path.join(PV_DIR, "p.jpg")
        t0 = time.time() - 1
        try:
            if ext in VIDEO_EXT:
                link = os.path.join(PV_DIR, "v" + ext)
                tmp = link + ".new"
                if os.path.lexists(tmp):
                    os.unlink(tmp)
                os.symlink(src, tmp); os.replace(tmp, link)
                helper = os.path.join(control.HERE, "frame")
                if os.path.exists(helper):
                    subprocess.run(["nice", "-n", "15", helper, src, out], capture_output=True, timeout=25)
                    if os.path.exists(out) and os.path.getmtime(out) >= t0:
                        PREVIEW["seen"].add(key)
                        PREVIEW["pool"].append((open(out, "rb").read(), json.dumps(file_info(key, src, ext), ensure_ascii=False)))
                        return True
                q = subprocess.run(["nice", "-n", "15", "qlmanage", "-t", "-s", "900", "-o", PV_DIR, link],
                               capture_output=True, text=True, timeout=25)
                png = link + ".png"
                if not os.path.exists(png) or os.path.getmtime(png) < t0:
                    print("qlmanage без кадру:", src, (q.stdout + q.stderr)[-300:], file=__import__("sys").stderr, flush=True)
                    continue
                subprocess.run(["nice", "-n", "15", "sips", "-s", "format", "jpeg", png, "--out", out],
                               capture_output=True, timeout=20)
            else:
                subprocess.run(["nice", "-n", "15", "sips", "-s", "format", "jpeg", "-Z", "900", src, "--out", out],
                               capture_output=True, timeout=20)
            if not os.path.exists(out) or os.path.getmtime(out) < t0:
                continue
            PREVIEW["seen"].add(key)
            PREVIEW["pool"].append((open(out, "rb").read(), json.dumps(file_info(key, src, ext), ensure_ascii=False)))
            return True
        except Exception:
            continue
    return False


def preview_worker():
    """Поки сторінку хтось дивиться (запит за останні 30 с) — тримає 6 готових превʼю наперед; інакше спить."""
    while True:
        if time.time() - PREVIEW["last_req"] < 30 and len(PREVIEW["pool"]) < 6:
            with PREVIEW["lock"]:
                make_one()
            time.sleep(0.5)
        else:
            time.sleep(1)


def preview():
    """Кожне превʼю віддається один раз; файл не повторюється, доки не покажуться всі з двох останніх частин."""
    PREVIEW["last_req"] = time.time()
    m = BASE_CACHE["m"]
    if PREVIEW.get("base") != m:        # почався новий бекап — кадри попереднього викидаємо
        PREVIEW["base"] = m; PREVIEW["last"] = None
        while PREVIEW["pool"]:
            PREVIEW["pool"].popleft()
    if not PREVIEW["pool"]:
        with PREVIEW["lock"]:
            if not PREVIEW["pool"]:
                make_one()
    if PREVIEW["pool"]:
        PREVIEW["last"] = PREVIEW["pool"].popleft()
        return PREVIEW["last"]
    return PREVIEW["last"] if any(k not in session_base() for k in PREVIEW["seen"]) else None


ASSETS = {"logo.png": "image/png", "Gilroy-Regular.ttf": "font/ttf",
          "Gilroy-SemiBold.ttf": "font/ttf", "Gilroy-Bold.ttf": "font/ttf",
          "i18n.js": "text/javascript; charset=utf-8", "i18n.json": "application/json; charset=utf-8",
          "theme-apple.css": "text/css; charset=utf-8", "theme-minimal.css": "text/css; charset=utf-8",
          "fixed.js": "text/javascript; charset=utf-8"}


_ST = {"t": 0.0, "body": b""}
_ST_LOCK = threading.Lock()


def status_body():
    """Стан для всіх відкритих сторінок (вікно, міні, телефон) рахуємо раз на 2 с, а не для кожної окремо."""
    with _ST_LOCK:
        if time.time() - _ST["t"] > 2 or time.time() < _ST["t"]:
            _ST["body"] = json.dumps(status()).encode()
            _ST["t"] = time.time()
        return _ST["body"]


class H(BaseHTTPRequestHandler):
    def bad_host(self):
        if (self.headers.get("Host") or "") not in (f"127.0.0.1:{PORT}", f"localhost:{PORT}"):
            self.send_response(403); self.end_headers(); return True
        return False

    def fail(self, code, e):
        if not isinstance(e, ConnectionError):
            print(time.strftime("%Y-%m-%d %H:%M:%S"), self.command, self.path[:200], type(e).__name__, str(e)[:300], file=sys.stderr, flush=True)
            try:
                self.send_response(code); self.end_headers()
            except OSError:
                pass

    def do_GET(self):
        try:
            self.get()
        except ConnectionError:
            pass
        except ValueError as e:            # offset=abc тощо
            self.fail(400, e)
        except Exception as e:   # noqa: BLE001
            self.fail(500, e)

    def get(self):
        if self.bad_host():
            return
        if self.path.startswith("/api/status"):
            body = status_body()
            ctype = "application/json"
        elif self.path in ("/", "/index.html"):
            if not os.path.exists(WORK):
                self.send_response(302); self.send_header("Location", "/setup"); self.end_headers(); return
            body, ctype = control.page(PAGE), "text/html; charset=utf-8"
        elif self.path == "/setup":
            body = control.page(open(os.path.join(control.HERE, "setup.html"), "rb").read()); ctype = "text/html; charset=utf-8"
        elif self.path == "/api/setup":
            body = json.dumps(control.setup_state(), ensure_ascii=False).encode(); ctype = "application/json"
        elif self.path == "/files":
            body = control.page(open(os.path.join(control.HERE, "files.html"), "rb").read()); ctype = "text/html; charset=utf-8"
        elif self.path.startswith("/api/files/"):
            import files
            u = urllib.parse.urlparse(self.path); q = urllib.parse.parse_qs(u.query)
            g = lambda k, d=None: (q.get(k) or [d])[0]
            if u.path == "/api/files/tree":
                res = files.tree(control.STATE, g("path"))
            elif u.path == "/api/files/list":
                res = files.listing(control.STATE, g("path", "/"), g("which", "todo"), int(g("offset", "0") or 0), max(1, min(500, int(g("limit", "200") or 200))))
            elif u.path == "/api/files/dates":
                res = files.dates_summary(control.STATE)
            elif u.path == "/api/files/dates_list":
                res = files.dates_list(control.STATE, g("group", "only"), int(g("offset", "0") or 0), max(1, min(200, int(g("limit", "10") or 10))))
            else:
                self.send_response(404); self.end_headers(); return
            body = json.dumps(res, ensure_ascii=False).encode(); ctype = "application/json"
        elif self.path.split("?")[0] == "/mini":
            mp = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mini.html")
            if not os.path.exists(mp):
                mp = os.path.join(os.path.dirname(os.path.abspath(__file__)), "app_build", "src", "mini.html")
            html = open(mp, encoding="utf-8").read()
            c = globals().get("control")
            body, ctype = (c.page(html) if c else html.encode()), "text/html; charset=utf-8"
        elif self.path.startswith("/preview.jpg"):
            pv = preview()
            if not pv:
                self.send_response(404); self.end_headers(); return
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Caption", urllib.parse.quote(pv[1]))
            self.end_headers(); self.wfile.write(pv[0]); return
        elif self.path.startswith("/assets/") and os.path.basename(self.path) in ASSETS and os.path.exists(os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", os.path.basename(self.path))):
            name = os.path.basename(self.path)
            body = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", name), "rb").read()
            ctype = ASSETS[name]
        else:
            self.send_response(404); self.end_headers(); return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    timeout = 60           # завислий клієнт не тримає потік вічно

    def handle(self):
        try:
            super().handle()
        except (ConnectionError, TimeoutError, OSError):
            pass           # сторінку закрили або оновили посеред відповіді — це не помилка

    def do_POST(self):
        if self.bad_host():
            return
        # лише запити з цієї ж сторінки (захист від сторонніх сайтів) — до читання тіла
        if (self.headers.get("Origin") or f"http://127.0.0.1:{PORT}") not in (f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}") \
                or (self.headers.get("Sec-Fetch-Site") or "none") not in ("same-origin", "none"):
            self.send_response(403); self.end_headers(); return
        n = self.headers.get("Content-Length") or "0"
        if not n.isdigit() or int(n) > 1 << 20:
            self.close_connection = True
            self.send_response(400); self.end_headers(); return
        n = int(n)
        try:
            data = json.loads(self.rfile.read(n) or b"{}")
            if not isinstance(data, dict):
                raise ValueError
        except ValueError:   # зіпсований запит — нічого не змінюємо
            self.send_response(400); self.end_headers(); return
        try:
            code, res = control.handle_post(self.path, data)
        except (TypeError, AttributeError, ValueError, KeyError) as e:     # поле не того типу
            return self.fail(400, e)
        except Exception as e:   # noqa: BLE001
            return self.fail(500, e)
        body = json.dumps(res, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.end_headers(); self.wfile.write(body)

    def log_message(self, *a):
        pass


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = os.name != "nt"     # на Windows із цим прапором два сервери зайняли б один порт
    request_queue_size = 128


LAN_PORT = int(os.environ.get("PB_LAN_PORT", "8778"))
RO_CSS = ("<style>button,nav,.nav,a[href^='/setup'],a[href^='/files'],#cpRestart{display:none!important}"
          "body::after{content:'Лише перегляд';display:block;text-align:center;opacity:.5;font-size:12px;padding:12px}</style>")


class RO(H):
    """Сторінка прогресу для телефона в домашній мережі: лише перегляд, без кнопок і без налаштувань."""
    def bad_host(self):
        return False

    def do_GET(self):
        path = self.path.split("?")[0]
        if path in ("/", "/index.html"):
            mob = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mobile.html")
            page = open(mob, encoding="utf-8").read() if os.path.exists(mob) else PAGE.replace("</head>", RO_CSS + "</head>", 1)
            c = globals().get("control")
            body = c.page(page) if c else page.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.end_headers(); self.wfile.write(body); return
        if path == "/api/status" or path == "/preview.jpg" or path.startswith("/assets/"):
            return H.do_GET(self)
        self.send_response(403); self.end_headers()

    def do_POST(self):
        self.send_response(403); self.end_headers()


def lan_server():
    try:
        Server(("0.0.0.0", LAN_PORT), RO).serve_forever()
    except OSError:
        pass   # порт зайнятий — працюємо без перегляду з телефона


if __name__ == "__main__":
    try:
        srv = Server(("127.0.0.1", PORT), H)
    except OSError as e:
        print(f"Порт {PORT} зайнятий: {e}", flush=True)
        raise SystemExit(1)
    threading.Thread(target=lan_server, daemon=True).start()
    print(f"Сторінка прогресу: http://127.0.0.1:{PORT}  (Ctrl-C — зупинити)")
    threading.Thread(target=preview_worker, daemon=True).start()
    control.adopt()
    srv.serve_forever()
