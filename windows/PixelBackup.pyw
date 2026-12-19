"""Pixel Backup для Windows: запускач і фоновий помічник.

- піднімає локальний сервер програми (dashboard.py) і перезапускає його, якщо той впав;
- відкриває вікно програми (Microsoft Edge у режимі застосунку, інакше — звичайний браузер);
- показує сповіщення Windows, коли бекапу потрібна дія користувача (attention.json).
Другий запуск лише відкриває вікно: помічник працює один.
Закриття вікна не зупиняє бекап — як і на Mac. Зупинити: кнопка «Призупинити» у програмі.
"""
import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
import webbrowser

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import plat  # noqa: E402  (ховає консольні вікна дочірніх процесів)

PORT = 8777
URL = f"http://127.0.0.1:{PORT}/"
LOCK_PORT = 8779          # зайнятий порт = помічник уже працює
BASE = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "Pixel Backup")
os.makedirs(BASE, exist_ok=True)


def state_dir():
    """Папка даних; data_dir — якщо користувач переніс дані в іншу папку."""
    try:
        d = open(os.path.join(BASE, "data_dir"), encoding="utf-8").read().strip()
        if d and os.path.isdir(d):
            return d
    except OSError:
        pass
    return BASE


STATE = state_dir()


def log(msg):
    try:
        with open(os.path.join(STATE, "server.txt"), "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + "[запускач] " + msg + "\n")
    except OSError:
        pass


def alive(timeout=2):
    try:
        urllib.request.urlopen(URL + "api/setup", timeout=timeout).read(1)
        return True
    except Exception:
        return False


def start_server():
    env = dict(os.environ, PB_STATE=STATE, PB_PORT=str(PORT), PYTHONIOENCODING="utf-8")
    out = open(os.path.join(STATE, "server.txt"), "a", encoding="utf-8")
    # pythonw.exe без консолі; шлях той самий, що в запускача
    subprocess.Popen([sys.executable, os.path.join(HERE, "dashboard.py")], cwd=HERE, env=env,
                     stdout=out, stderr=out, stdin=subprocess.DEVNULL)
    for _ in range(80):
        if alive(1):
            return True
        time.sleep(0.25)
    return False


def edge():
    for root in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"), os.environ.get("LOCALAPPDATA")):
        if root:
            p = os.path.join(root, "Microsoft", "Edge", "Application", "msedge.exe")
            if os.path.exists(p):
                return p
    return None


def open_window():
    e = edge()
    if e:
        # окремий профіль: вікно без вкладок і адресного рядка, як звичайна програма
        subprocess.Popen([e, f"--app={URL}", "--window-size=1240,900",
                          "--user-data-dir=" + os.path.join(BASE, "window"), "--no-first-run",
                          "--disable-features=Translate"])
    else:
        webbrowser.open(URL)


def toast(title, body):
    """Сповіщення Windows 10/11 через PowerShell (без сторонніх бібліотек)."""
    q = lambda s: str(s).replace("'", "''").replace("\n", " ")[:250]
    ps = ("[Windows.UI.Notifications.ToastNotificationManager,Windows.UI.Notifications,ContentType=WindowsRuntime]|Out-Null;"
          "$t=[Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02);"
          "$x=$t.GetElementsByTagName('text');"
          f"$x.Item(0).AppendChild($t.CreateTextNode('{q(title)}'))|Out-Null;"
          f"$x.Item(1).AppendChild($t.CreateTextNode('{q(body)}'))|Out-Null;"
          "$n=[Windows.UI.Notifications.ToastNotification]::new($t);"
          "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier("
          "'{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe').Show($n)")
    try:
        subprocess.Popen(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps])
    except Exception:
        pass


def check_attention(shown):
    """Нові повідомлення «потрібна дія» від бекапу — показати один раз."""
    try:
        r = json.loads(urllib.request.urlopen(URL + "api/status", timeout=10).read().decode("utf-8"))
    except Exception:
        return
    for a in r.get("attention") or []:
        key = f'{a.get("id")}|{a.get("title")}'
        if key not in shown:
            shown.add(key)
            toast(a.get("title") or "Pixel Backup", a.get("body") or "")
    # повідомлення, яких більше немає, забуваємо — якщо повториться, покажемо знову
    now = {f'{a.get("id")}|{a.get("title")}' for a in r.get("attention") or []}
    shown.intersection_update(now)


def main():
    lock = socket.socket()
    try:
        lock.bind(("127.0.0.1", LOCK_PORT))
    except OSError:
        # помічник уже працює: лише вікно (сервер підніме він)
        for _ in range(40):
            if alive(1):
                break
            time.sleep(0.25)
        open_window()
        return
    if not alive() and not start_server():
        log("сервер не відповів за 20 с")
    open_window()
    shown, fails = set(), 0
    while True:
        time.sleep(15)
        if alive(5):
            fails = 0
            check_attention(shown)
            continue
        fails += 1
        if fails >= 2:          # 30 с без відповіді — сервер упав або завис: піднімаємо знову
            log("сервер не відповідає — перезапускаю")
            plat.kill_procs(os.path.join(HERE, "dashboard.py"), literal=True)
            time.sleep(2)
            start_server()
            fails = 0


if __name__ == "__main__":
    main()
