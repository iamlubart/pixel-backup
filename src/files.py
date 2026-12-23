"""Сторінка «Файли»: що вже вивантажено в Google Фото, а що ні — по папках.

Лише читає списки програми (work.tsv / extra.tsv / takeout.tsv, done.txt, uncertain.txt).
Пише тільки priority.txt (черговість папок) і, на прохання, список невивантаженого в «Завантаження».
"""
import glob
import os
import subprocess
import threading
import time

import plat
import posixpath as P          # шляхи тут — у вигляді plat.vpath: на Windows теж через «/»
import re as _re


def _natural(s):
    """Порядок як у Finder: v2 перед v10."""
    return [int(t) if t.isdigit() else t for t in _re.split(r"(\d+)", s.lower())]

LISTS = ("work.tsv", "extra.tsv", "takeout.tsv")
_LOCK = threading.Lock()
WRITE = threading.RLock()          # зміни priority.txt / user_skipped.txt — по одній


def _one(fn):
    import functools
    @functools.wraps(fn)
    def w(*a, **k):
        with WRITE:
            return fn(*a, **k)
    return w

_CACHE = {"sig": None}


def _sig(state):
    names = list(LISTS) + ["done.txt", "uncertain.txt", "unsure_ok.txt", "user_skipped.txt"]
    out = []
    for n in names:
        try:
            st = os.stat(os.path.join(state, n)); out.append((n, st.st_mtime, st.st_size))
        except OSError:
            out.append((n, 0, 0))
    for p in sorted(glob.glob(os.path.join(state, "batch_*.txt")))[-2:]:      # що зараз на телефоні
        try:
            st = os.stat(p); out.append((P.basename(p), st.st_mtime, st.st_size))
        except OSError:
            pass
    return tuple(out)


def _read_keys(path, col0=True):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return {(l.split("\t")[0] if col0 else l).rstrip("\n") for l in f if l.strip()}
    except OSError:
        return set()


def _in_work(state):
    """Ключі частин, що зараз на телефоні (дві останні частини, ще не завершені)."""
    keys = set()
    for bf in sorted(glob.glob(os.path.join(state, "batch_*.txt")))[-2:]:
        try:
            for l in open(bf, encoding="utf-8", errors="replace"):
                p = l.rstrip("\n").split("\t")
                if len(p) >= 2:
                    keys.add(p[1])
        except OSError:
            pass
    return keys


def load(state):
    """Повертає (files, dirs). files: список [key, src, size, status]; dirs: dir -> [n, bytes, n_done, bytes_done, n_skip]."""
    sig = _sig(state)
    with _LOCK:
        if _CACHE["sig"] == sig and time.time() - _CACHE.get("at", 0) < 600:   # змін немає — 65 тис. рядків не перечитуємо
            return _CACHE["files"], _CACHE["dirs"]
    done = _read_keys(os.path.join(state, "done.txt"))
    unc = _read_keys(os.path.join(state, "uncertain.txt")) - _read_keys(os.path.join(state, "unsure_ok.txt"))
    skip = _read_keys(os.path.join(state, "user_skipped.txt"))
    work = _in_work(state)
    files, seen, dirs = [], set(), {}
    for n in LISTS:
        p = os.path.join(state, n)
        if not os.path.exists(p):
            continue
        for l in open(p, encoding="utf-8", errors="replace"):
            r = l.rstrip("\n").split("\t")
            if len(r) < 3 or not r[2].isdigit() or r[0] in seen:
                continue
            seen.add(r[0])
            key, src, size = r[0], plat.vpath(r[1]), int(r[2])
            st = ("skip" if key in skip and key not in done and key not in unc else "unsure" if key in unc else "done" if key in done
                  else "work" if key in work else "todo")
            files.append([key, src, size, st])
            d = P.dirname(src)
            while True:
                a = dirs.setdefault(d, [0] * 6)
                a[0] += 1; a[1] += size
                if st in ("done", "unsure"):
                    a[2] += 1; a[3] += size
                elif st == "skip":
                    a[4] += 1; a[5] += size
                if d in ("/", ""):
                    break
                d = P.dirname(d)
    with _LOCK:
        _CACHE.update(sig=sig, files=files, dirs=dirs, at=time.time())
    return files, dirs


def _children(dirs, path):
    """Прямі підпапки path; ланцюжки з однієї підпапки зливаються в одну назву (a/b/c)."""
    pref = path.rstrip("/") + "/"
    kids = {}
    for d in dirs:
        if d.startswith(pref) and d != path:
            first = d[len(pref):].split("/")[0]
            kids[pref + first] = True
    out = []
    for k in sorted(kids, key=lambda s: s.lower()):
        name, cur = P.basename(k), k
        while True:   # злиття ланцюжка
            sub = [d for d in _direct(dirs, cur)]
            if len(sub) == 1 and dirs[cur][0] == dirs[sub[0]][0]:
                cur = sub[0]; name += "/" + P.basename(cur)
            else:
                break
        out.append((name, cur))
    return out


def _direct(dirs, path):
    pref = path.rstrip("/") + "/"
    return [d for d in dirs if d != path and d.startswith(pref) and d[len(pref):] and "/" not in d[len(pref):]]


def root(dirs):
    """Найглибша спільна папка всіх файлів."""
    cur = "/"
    while True:
        sub = _direct(dirs, cur)
        if len(sub) == 1 and dirs[sub[0]][0] == dirs.get(cur, [0])[0]:
            cur = sub[0]
        else:
            return cur


def _offline(path):
    """Папка на диску, який зараз не підключено (NAS чи зовнішній)."""
    try:
        vol = plat.volume_of(plat.rpath(path))
        return bool(vol) and not plat.is_mounted(vol)
    except Exception:
        return False


def _stat(a):
    return {"files": a[0], "bytes": a[1], "done": a[2], "done_bytes": a[3], "skip": a[4], "skip_bytes": a[5]}


def tree(state, path=None):
    files, dirs = load(state)
    if not dirs:
        return {"path": "", "root": "", "stat": _stat([0] * 6), "dirs": [], "loose": None, "priority": read_priority(state)}
    r = root(dirs)
    path = path if path in dirs else r
    kids = [{"name": n, "path": p, "offline": _offline(p), **_stat(dirs[p])} for n, p in _children(dirs, path)]
    # файли прямо в цій папці (не в підпапках)
    loose = [0] * 6
    sub_n = sum(k["files"] for k in kids)
    if dirs[path][0] > sub_n:
        a = dirs[path]
        loose = [a[0] - sub_n, a[1] - sum(k["bytes"] for k in kids), a[2] - sum(k["done"] for k in kids),
                 a[3] - sum(k["done_bytes"] for k in kids), a[4] - sum(k["skip"] for k in kids),
                 a[5] - sum(k["skip_bytes"] for k in kids)]
    total = dirs[r]
    crumbs, p = [], path
    while True:
        crumbs.append({"name": P.basename(p) or p, "path": p})
        if p == r or p in ("/", ""):
            break
        p = P.dirname(p)
    vids = (".mov", ".mp4", ".m4v", ".3gp", ".avi", ".mts", ".mkv", ".webm")
    left_v = left_p = left_live = 0
    pics = {os.path.splitext(f[0].lower())[0] for f in files if not f[0].lower().endswith(vids)}
    for f in files:
        if f[3] in ("todo", "work"):
            k = f[0].lower()
            if not k.endswith(vids):
                left_p += 1
            elif os.path.splitext(k)[0] in pics:   # відео-частина живого фото (IMG_1234.HEIC + IMG_1234.MOV)
                left_live += 1
            else:
                left_v += 1
    return {"path": path, "root": r, "stat": _stat(dirs[path]), "total": _stat(total), "dirs": kids,
            "unsure": sum(1 for f in files if f[3] == "unsure"),
            "left_kinds": {"photo": left_p, "live": left_live, "video": left_v},
            "loose": _stat(loose) if loose[0] else None, "crumbs": crumbs[::-1], "priority": read_priority(state),
            # скільки ще не вивантажено в першочергових папках (0 — усе вже в Google Фото або папка порожня)
            "prio_left": {q: (dirs[q][0] - dirs[q][2] - dirs[q][4]) if q in dirs else 0
                          for q in read_priority(state) if q != "@photos"},
            # те саме для доданих папок: повністю вивантажені сторінка ховає зі списку
            "src_left": _src_left(state, dirs)}


def _src_left(state, dirs):
    try:
        import json as _j
        srcs = [x["path"].rstrip("/") for x in _j.load(open(os.path.join(state, "config.json"), encoding="utf-8", errors="replace")).get("sources", [])]
    except Exception:
        return {}
    out = {}
    for q in srcs:
        v = plat.vpath(q)
        if v in dirs:
            out[q] = (dirs[v][0] - dirs[v][2] - dirs[v][4], dirs[v][2])
    return out


def _order(state):
    try:
        with open(os.path.join(state, "uncertain.txt"), encoding="utf-8", errors="replace") as f:
            return {l.rstrip("\n"): i for i, l in enumerate(f)}
    except OSError:
        return {}


@_one
def confirm(state):
    """«Я перевірив»: прибирає позначку з усіх поточних файлів без підтвердження. Самі списки не змінюються — ключі дописуються в unsure_ok.txt."""
    files, _ = load(state)
    keys = [f[0] for f in files if f[3] == "unsure"]
    with open(os.path.join(state, "unsure_ok.txt"), "a", encoding="utf-8") as f:
        f.write("".join(k + "\n" for k in keys))
    with _LOCK:
        _CACHE["sig"] = None
    return len(keys)


def listing(state, path, which="todo", offset=0, limit=200):
    files, _ = load(state)
    pref = path.rstrip("/") + "/"
    want = {"todo": ("todo", "work"), "done": ("done", "unsure"), "skip": ("skip",), "unsure": ("unsure",), "all": None}.get(which, ("todo", "work"))
    sel = [f for f in files if f[1].startswith(pref) and (want is None or f[3] in want)]
    if which == "unsure":                # найновіші вгорі: порядок рядків uncertain.txt — це порядок вивантаження
        pos = _order(state)
        sel.sort(key=lambda f: -pos.get(f[0], 0))
    else:
        sel.sort(key=lambda f: _natural(f[1]))
    return {"total": len(sel), "bytes": sum(f[2] for f in sel), "offset": offset,
            "items": [{"name": P.basename(f[1]), "rel": f[1][len(pref):], "size": f[2], "status": f[3]}
                      for f in sel[max(0, offset):max(0, offset) + limit]]}


def export(state, path, which="todo"):
    """Список невивантаженого — у новий файл у «Завантаженнях»; показує його у Finder."""
    files, _ = load(state)
    pref = path.rstrip("/") + "/"
    sel = sorted((f for f in files if f[1].startswith(pref) and f[3] in (("unsure",) if which == "unsure" else ("todo", "work"))), key=lambda f: f[1].lower())
    dl = os.path.expanduser("~/Downloads")
    unsure = which == "unsure"
    name = time.strftime(f"Pixel Backup — {'без підтвердження' if unsure else 'не вивантажено'} %Y-%m-%d %H%M.txt")
    out = os.path.join(dl, name)
    with open(out, "x", encoding="utf-8") as f:   # "x": ніколи не перезаписуємо наявний файл
        f.write(f"# {'Без підтвердження' if unsure else 'Не вивантажено'} в Google Фото: {len(sel)} файлів, {sum(x[2] for x in sel) / 1e9:.1f} ГБ\n")
        f.write(f"# Папка: {plat.rpath(path)}\n# {time.strftime('%d.%m.%Y %H:%M')}\n")
        for x in sel:
            f.write(plat.plain(plat.rpath(x[1])) + "\n")
    plat.reveal(out)
    return out, len(sel)


def read_priority(state):
    try:
        return [l.rstrip("\n") for l in open(os.path.join(state, "priority.txt"), encoding="utf-8", errors="replace") if l.strip()]
    except OSError:
        return []


@_one
def set_priority(state, path, on=True):
    pr = [p for p in read_priority(state) if p != path]
    if on:
        pr.insert(0, path)   # остання обрана — найперша
    tmp = os.path.join(state, "priority.txt.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("".join(p + "\n" for p in pr))
    os.replace(tmp, os.path.join(state, "priority.txt"))
    return pr


@_one
def set_skip(state, path, on=True):
    """Прибрати папку з бекапу (або повернути). Файли на диску не чіпаються — лише список user_skipped.txt."""
    files, _ = load(state)
    pref = path.rstrip("/") + "/"
    keys = {f[0] for f in files if f[1].startswith(pref) and f[3] in ("todo", "skip")}
    sk = os.path.join(state, "user_skipped.txt")
    try:
        lines = open(sk, encoding="utf-8", errors="replace").read().split("\n")
    except OSError:
        lines = []
    lines = [l for l in lines if l and l.split("\t")[0] not in keys]
    if on:
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        lines += [f"{k}\t{stamp} папку прибрано з бекапу: {path}" for k in sorted(keys)]
        if path in read_priority(state):
            set_priority(state, path, False)
    tmp = sk + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("".join(l + "\n" for l in lines))
    os.replace(tmp, sk)
    with _LOCK:
        _CACHE["sig"] = None
    return len(keys)


LIVE_NOTE = "відео живого фото — не вивантажувати"


@_one
def set_live_skip(state, on=True):
    """Відеочастини живих фото (IMG_1.HEIC + IMG_1.MOV): пропускати чи повертати в бекап."""
    files, _ = load(state)
    vids = (".mov", ".mp4")
    pics = {os.path.splitext(f[0].lower())[0] for f in files if not f[0].lower().endswith(vids + (".m4v", ".3gp", ".avi", ".mts"))}
    import dates
    live = {f[0] for f in files if f[0].lower().endswith(vids) and os.path.splitext(f[0].lower())[0] in pics
            and f[3] in ("todo", "skip")
            and (not on or f[2] <= 60 << 20 and (dates.is_live_video(plat.rpath(f[1])) or not os.path.exists(plat.rpath(f[1])) and f[2] <= 12 << 20))}
    sk = os.path.join(state, "user_skipped.txt")
    try:
        lines = open(sk, encoding="utf-8", errors="replace").read().split("\n")
    except OSError:
        lines = []
    if on:
        lines = [l for l in lines if l]
        have = {l.split("\t")[0] for l in lines}
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        lines += [f"{k}\t{stamp} {LIVE_NOTE}" for k in sorted(live - have)]
    else:
        lines = [l for l in lines if l and not ("відео живого фото" in l and l.split("\t")[0] in live)]
    tmp = sk + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("".join(l + "\n" for l in lines))
    os.replace(tmp, sk)
    with _LOCK:
        _CACHE["sig"] = None
    return len(live)


# ---------- дати ----------
# Google Фото ставить файл на дату зйомки з метаданих; якщо її немає — на дату зміни файлу.
# Програма перевіряє кожен файл (dates.py) і, де метаданих немає, ставить копії на телефоні
# дату з назви файлу або з папки рік/місяць. Оригінали не змінюються.
DJ = {"busy": False, "done": 0, "total": 0, "at": None, "msg": ""}
GROUPS = {"meta": ("ok_meta",), "fixed": ("fix",), "mtime": ("ok_mtime",),
          "only": ("only_mtime",), "mismatch": ("meta_mismatch",)}


def _dates(state):
    """Результати перевірки: dates.tsv (повна) + dates_live.tsv (перед копіюванням); пізніші перекривають."""
    out = {}
    for n in ("dates.tsv", "dates_live.tsv"):
        try:
            with open(os.path.join(state, n), encoding="utf-8", errors="replace") as f:
                for l in f:
                    r = l.rstrip("\n").split("\t")
                    if len(r) >= 2:
                        out[r[0]] = r
        except OSError:
            pass
    return out


def dates_summary(state):
    files, _ = load(state)
    d = _dates(state)
    c = {"all": {}, "todo": {}}
    unchecked = 0
    for key, src, size, st in files:
        r = d.get(key)
        if not r:
            if st not in ("done", "unsure", "skip"):
                unchecked += 1
            continue
        g = next((k for k, v in GROUPS.items() if r[1] in v), "other")
        c["all"][g] = c["all"].get(g, 0) + 1
        if st not in ("done", "unsure", "skip"):
            c["todo"][g] = c["todo"].get(g, 0) + 1
    return {"counts": c, "unchecked": unchecked, "job": DJ}


def dates_list(state, group, offset=0, limit=10):
    files, _ = load(state)
    d = _dates(state)
    want = GROUPS.get(group, ())
    items = []
    for key, src, size, st in files:
        r = d.get(key)
        if r and r[1] in want and st not in ("done", "unsure", "skip"):
            items.append({"name": P.basename(src), "rel": plat.plain(plat.rpath(src)), "meta": r[2] if len(r) > 2 else "",
                          "mtime": r[3] if len(r) > 3 else "", "fix": r[4] if len(r) > 4 else "",
                          "how": r[5] if len(r) > 5 else ""})
    items.sort(key=lambda x: _natural(x["rel"]))
    return {"total": len(items), "items": items[max(0, offset):max(0, offset) + limit]}


def dates_check(state, log):
    """Перевіряє дати всіх ще не вивантажених файлів (у фоні) і дописує результат у dates.tsv."""
    if DJ["busy"]:
        return
    def job():
        import dates
        from concurrent.futures import ThreadPoolExecutor
        files, _ = load(state)
        rows = [(k, plat.rpath(s), str(z), "") for k, s, z, st in files if st not in ("done", "unsure", "skip")]
        DJ.update(busy=True, done=0, total=len(rows), msg="")
        res = {}
        try:
            with ThreadPoolExecutor(4) as ex:
                for r in ex.map(dates.check, rows):
                    res[r[0]] = r
                    DJ["done"] += 1
            old = {}
            p = os.path.join(state, "dates.tsv")
            if os.path.exists(p):
                for l in open(p, encoding="utf-8", errors="replace"):
                    r = l.rstrip("\n").split("\t")
                    if r and r[0]:
                        old[r[0]] = r
            old.update(res)
            with open(p + ".tmp", "w", encoding="utf-8") as f:
                for k in sorted(old):
                    f.write("\t".join(old[k]) + "\n")
            os.replace(p + ".tmp", p)
            DJ["msg"] = "Перевірено."
            log(f"Дати: перевірено {len(res)} файлів.")
        except Exception as e:
            DJ["msg"] = f"Помилка перевірки: {e}"
        finally:
            DJ.update(busy=False, at=time.time())
    threading.Thread(target=job, daemon=True).start()
