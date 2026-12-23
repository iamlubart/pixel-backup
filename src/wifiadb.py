"""Підключення телефона по Wi-Fi (ADB через мережу, Android 10 і старші).

Як це працює:
- Поки телефон на кабелі і в налаштуваннях увімкнено Wi-Fi, програма вмикає на ньому ADB по мережі
  (adb tcpip 5555) і запам'ятовує його IP.
- Без кабелю програма підключається до телефона за цим IP.
- Якщо доступні обидва способи — працює кабель (він швидший), Wi-Fi лишається запасним.
- Після перезапуску телефона режим скидається: потрібен кабель ще раз на кілька секунд.

pick() обирає телефон і ставить ANDROID_SERIAL, щоб усі команди adb цього процесу йшли на нього.
"""
import json
import os
import re
import subprocess
import time

import plat

PORT = 5555
_last = {"tcpip": 0.0, "connect": 0.0}


def _cfg(state):
    try:
        return json.load(open(os.path.join(state, "config.json"), encoding="utf-8"))
    except Exception:
        return {}


def enabled(state):
    return bool(_cfg(state).get("wifi_adb"))


def info(state):
    try:
        return json.load(open(os.path.join(state, "wifi_adb.json"), encoding="utf-8"))
    except Exception:
        return {}


def _save_info(state, d):
    p = os.path.join(state, "wifi_adb.json")
    json.dump(d, open(p + ".tmp", "w", encoding="utf-8"))
    os.replace(p + ".tmp", p)


def _run(adb, *args, timeout=15, serial=None):
    env = dict(os.environ)
    env.pop("ANDROID_SERIAL", None)
    cmd = [adb] + (["-s", serial] if serial else []) + list(args)
    try:
        return plat.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, env=env).stdout
    except Exception:
        return ""


def devices(adb):
    out = []
    for line in _run(adb, "devices").splitlines()[1:]:
        p = line.split()
        if len(p) >= 2:
            out.append((p[0], p[1]))
    return out


def _ensure_tcpip(adb, serial, state):
    """Телефон на кабелі: запам'ятати IP і ввімкнути ADB по мережі (не частіше разу на хвилину)."""
    if time.time() - _last["tcpip"] < 60:
        return
    _last["tcpip"] = time.time()
    m = re.search(r"inet (\d+\.\d+\.\d+\.\d+)", _run(adb, "shell", "ip -f inet addr show wlan0", serial=serial))
    if not m:
        return
    ip = m.group(1)
    d = info(state)
    if d.get("ip") != ip:
        d["ip"] = ip
    d["serial"] = serial
    if _run(adb, "shell", "getprop service.adb.tcp.port", serial=serial).strip() != str(PORT):
        _run(adb, "tcpip", str(PORT), serial=serial)   # adbd перезапускається; кабель відновлюється за кілька секунд
        time.sleep(4)
    _run(adb, "connect", f"{ip}:{PORT}", timeout=10)
    d["ready_at"] = time.time()
    _save_info(state, d)


def usb_link(serial):
    """Швидкість USB-з'єднання телефона: ("USB 2.0", 480) або None."""
    return plat.usb_link(serial)


def _usb_slow(adb, serial, manage):
    """Кабель повільний, якщо macOS підключила телефон повільніше за USB 2.0 (480 Мбіт/с)."""
    l = usb_link(serial)
    return bool(l and l[1] < 480)


def _pixels(adb, usb):
    import preflight
    m = {l.split()[0]: re.search(r"model:(\S+)", l) for l in _run(adb, "devices", "-l").splitlines()[1:] if l.strip()}
    px = [s for s in usb if m.get(s) and preflight.tier(m[s].group(1).replace("_", " "))]
    return px if len(px) == 1 else []


def pick(adb, state, manage=True):
    """Повертає (serial, "usb"|"wifi") підключеного телефона або (None, None). manage=True — рушій:
    вмикає мережевий режим і перепідключається; сторінки лише читають стан."""
    on = enabled(state)
    devs = devices(adb)
    usb = [s for s, st in devs if st == "device" and ":" not in s]
    net = [s for s, st in devs if st == "device" and ":" in s]
    # Інший Android (джерело фото) може бути підключений одночасно — працюємо лише з Pixel для бекапу.
    known = info(state)
    src = set((_cfg(state).get("android") or {}).get("serials") or [])   # з них лише забираємо фото
    usb = [s for s in usb if s not in src]
    if known.get("serial") and usb:
        usb = [s for s in usb if s == known["serial"]]
    elif len(usb) > 1:                 # кілька телефонів, а який із них для бекапу — ще не знаємо: беремо єдиний Pixel
        usb = _pixels(adb, usb)
    if known.get("ip") and net:
        net = [s for s in net if s.split(":")[0] == known["ip"]]
    elif not known.get("ip"):
        net = []      # адреси Pixel ще не знаємо — чужий телефон по мережі не беремо
    if usb and on and manage:
        _ensure_tcpip(adb, usb[0], state)
    if not usb and not net and on and manage:
        ip = info(state).get("ip")
        if ip and time.time() - _last["connect"] > 10:
            _last["connect"] = time.time()
            for s, st in devs:            # завислі offline-записи заважають новому підключенню
                if ":" in s and st != "device":
                    _run(adb, "disconnect", s)
            _run(adb, "connect", f"{ip}:{PORT}", timeout=10)
            net = [s for s, st in devices(adb) if st == "device" and ":" in s]
    if usb and net and on and _usb_slow(adb, usb[0], manage):
        serial, link = net[0], "wifi"     # кабель повільний (поганий кабель/порт) — Wi‑Fi швидший
    elif usb:
        serial, link = usb[0], "usb"
    elif net and on:
        serial, link = net[0], "wifi"
    else:
        serial, link = None, None
    if serial:
        os.environ["ANDROID_SERIAL"] = serial
    else:
        os.environ.pop("ANDROID_SERIAL", None)
    return serial, link
