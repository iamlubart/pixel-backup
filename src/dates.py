#!/usr/bin/env python3
"""Перевіряє, з якою датою кожен файл з'явиться в Google Фото.

Google Фото бере дату так:
  - фото: EXIF DateTimeOriginal; якщо його немає — дату зміни файлу (mtime);
  - відео: дату створення з метаданих MOV/MP4; якщо її немає — mtime.
adb push переносить mtime з оригіналу, тож для файлів без метаданих
важливо, щоб mtime був правильним.

Для кожного файлу з work.tsv визначає:
  ok_meta        — є дата в метаданих, вона збігається з папкою рік/місяць
  meta_mismatch  — дата в метаданих є, але далека від папки (лише звіт)
  ok_mtime       — метаданих немає, mtime збігається з папкою
  fix            — метаданих немає (або вони биті), mtime не збігається:
                   run.sh виставить копії на телефоні дату з назви файлу
                   або з папки (оригінал не змінюється)
Результат: dates.tsv (ключ, статус, дата-метаданих, mtime, дата-для-виправлення, джерело-дати).
"""
import os, re, struct, sys, time
from datetime import datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor

STATE = os.environ.get("PB_STATE") or os.path.expanduser("~/Library/Application Support/Pixel Backup")
EPOCH_1904 = datetime(1904, 1, 1, tzinfo=timezone.utc)


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


# ---------- EXIF ----------
def parse_tiff(b):
    if len(b) < 8 or b[:2] not in (b"II", b"MM"):
        return None
    e = "<" if b[:2] == b"II" else ">"

    def ifd(off):
        out = {}
        if off + 2 > len(b):
            return out
        n = struct.unpack_from(e + "H", b, off)[0]
        for i in range(min(n, 500)):
            p = off + 2 + i * 12
            if p + 12 > len(b):
                break
            tag, typ, cnt = struct.unpack_from(e + "HHI", b, p)
            if typ == 2:  # ASCII
                vo = p + 8 if cnt <= 4 else struct.unpack_from(e + "I", b, p + 8)[0]
                out[tag] = b[vo:vo + cnt].split(b"\0")[0].decode("ascii", "ignore")
            elif typ == 4:
                out[tag] = struct.unpack_from(e + "I", b, p + 8)[0]
        return out

    try:
        i0 = ifd(struct.unpack_from(e + "I", b, 4)[0])
        ex = ifd(i0[0x8769]) if isinstance(i0.get(0x8769), int) else {}
        for v in (ex.get(0x9003), ex.get(0x9004), i0.get(0x0132)):
            d = parse_exif_date(v)
            if d:
                return d
    except (struct.error, IndexError):
        pass
    return None


def parse_exif_date(v):
    if not isinstance(v, str):
        return None
    m = re.match(r"(\d{4}):(\d\d):(\d\d)[ T](\d\d):(\d\d):(\d\d)", v.strip())
    if not m or m.group(1) == "0000":
        return None
    try:
        return datetime(*map(int, m.groups()))
    except ValueError:
        return None


def exif_date(path, limit):
    with open(path, "rb") as f:
        buf = f.read(limit)
    i = buf.find(b"Exif\x00\x00")
    while i != -1:
        d = parse_tiff(buf[i + 6:])
        if d:
            return d
        i = buf.find(b"Exif\x00\x00", i + 6)
    return None


# ---------- QuickTime / MP4 ----------
def atoms(f, start, end):
    pos = start
    while pos + 8 <= end:
        f.seek(pos)
        h = f.read(8)
        if len(h) < 8:
            return
        size, typ = struct.unpack(">I4s", h)
        hdr = 8
        if size == 1:
            big = f.read(8)
            if len(big) < 8:
                return
            size = struct.unpack(">Q", big)[0]; hdr = 16
        elif size == 0:
            size = end - pos
        if size < hdr:
            return
        yield typ, pos + hdr, pos + size
        pos += size


def video_date(path):
    """Повертає (дата, як) — спершу Apple creationdate (місцевий час), потім mvhd (UTC)."""
    size = os.path.getsize(path)
    with open(path, "rb") as f:
        moov = None
        for typ, s, e in atoms(f, 0, size):
            if typ == b"moov":
                moov = (s, e); break
        if not moov or moov[1] - moov[0] > 64 << 20:
            return None, None
        f.seek(moov[0])
        data = f.read(moov[1] - moov[0])
    # Apple: ключ com.apple.quicktime.creationdate, значення ISO-рядок
    m = re.search(rb"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)([+-]\d{4}|Z)?", data)
    if b"com.apple.quicktime.creationdate" in data and m:
        try:
            return datetime.strptime(m.group(1).decode(), "%Y-%m-%dT%H:%M:%S"), "apple"
        except ValueError:
            pass
    i = data.find(b"mvhd")
    if i != -1 and i + 16 <= len(data):
        ver = data[i + 4]
        try:
            secs = struct.unpack_from(">Q" if ver == 1 else ">I", data, i + 8)[0]
        except struct.error:
            return None, None
        if secs > 0:
            try:
                return (EPOCH_1904 + timedelta(seconds=secs)).astimezone().replace(tzinfo=None), "mvhd"
            except OverflowError:
                pass
    return None, None


def is_live_video(path):
    """Чи відео поруч з однойменним фото — справді частина Live Photo, а не окремий ролик з обкладинкою.
    Live Photo триває до ~3 с і зазвичай має позначку Apple content.identifier."""
    try:
        size = os.path.getsize(path)
        if size > 60 << 20:
            return False
        with open(path, "rb") as f:
            for typ, s, e in atoms(f, 0, size):
                if typ == b"moov" and e - s <= 64 << 20:
                    f.seek(s)
                    data = f.read(e - s)
                    if b"com.apple.quicktime.content.identifier" in data:
                        return True
                    i = data.find(b"mvhd")
                    if i == -1:
                        return False
                    if data[i + 4] == 1:
                        ts, dur = struct.unpack_from(">IQ", data, i + 24)
                    else:
                        ts, dur = struct.unpack_from(">II", data, i + 16)
                    return bool(ts) and dur / ts <= 4.5
    except (OSError, ValueError, struct.error):
        pass
    return False           # не впевнені — краще забекапити зайве відео, ніж загубити потрібне


# ---------- очікувана дата: з назви або з папки ----------
NAME_PATTERNS = [
    (re.compile(r"(20\d\d|19\d\d)[-_.]?(\d\d)[-_.]?(\d\d)[ _T-]?(\d\d)[-_.:]?(\d\d)[-_.:]?(\d\d)"), 6),
    (re.compile(r"(20\d\d|19\d\d)[-_.](\d\d)[-_.](\d\d)"), 3),
]


def name_date(base):
    for rx, n in NAME_PATTERNS:
        m = rx.search(base)
        if m:
            try:
                return datetime(*map(int, m.groups()[:n]))
            except ValueError:
                pass
    m = re.search(r"(1[3-9]\d{8})(?!\d)", base)  # unix-час, напр. RPReplay_Final1686852407
    if m:
        d = datetime.fromtimestamp(int(m.group(1)))
        if 2012 <= d.year <= datetime.now().year + 1:
            return d
    return None


def folder_month(key):
    m = re.search(r"/(20\d\d|19\d\d)/(\d\d)/", key.replace("\\", "/"))
    return (int(m.group(1)), int(m.group(2))) if m else None


def near(d, ym, months=1):
    if not d or not ym:
        return False
    return abs((d.year * 12 + d.month) - (ym[0] * 12 + ym[1])) <= months


def plausible(d):
    return d is not None and 1995 <= d.year <= datetime.now().year + 1


def check(row):
    key, src, size, origin = row
    ext = os.path.splitext(key)[1].lower()
    ym = folder_month(key)
    try:
        mt = datetime.fromtimestamp(os.stat(src).st_mtime)
    except OSError:
        return key, "error", "", "", "", ""
    meta, how = None, ""
    try:
        if ext in (".jpg", ".jpeg"):
            meta, how = exif_date(src, 256 << 10), "exif"
        elif ext in (".heic", ".arw", ".nef", ".dng", ".cr2", ".webp", ".png"):
            meta, how = exif_date(src, 2 << 20), "exif"
        elif ext in (".mov", ".mp4", ".m4v", ".3gp"):
            meta, how = video_date(src)
    except (OSError, ValueError, struct.error, OverflowError):
        meta = None
    fmt = lambda d: d.strftime("%Y-%m-%d %H:%M:%S") if d else ""
    if plausible(meta):
        st = "ok_meta" if (ym is None or near(meta, ym)) else "meta_mismatch"
        return key, st, fmt(meta) + (f" ({how})" if how else ""), fmt(mt), "", ""
    # метаданих немає або вони биті — Google візьме mtime
    nd = name_date(os.path.basename(key))
    if ym is None:
        # папки без рік/місяць: найнадійніша підказка — дата в назві файлу (IMG_20190405_…, Screenshot 2021-…)
        if nd and plausible(nd):
            if abs((mt - nd).total_seconds()) <= 36 * 3600:
                return key, "ok_mtime", "", fmt(mt), "", ""
            return key, "fix", "", fmt(mt), fmt(nd), "name"
        return key, "only_mtime", "", fmt(mt), "", ""
    if near(mt, ym):
        return key, "ok_mtime", "", fmt(mt), "", ""
    if nd and near(nd, ym, 2):
        return key, "fix", "", fmt(mt), fmt(nd), "name"
    if ym:
        return key, "fix", "", fmt(mt), f"{ym[0]:04d}-{ym[1]:02d}-15 12:00:00", "folder"
    return key, "ok_mtime", "", fmt(mt), "", ""


def main():
    rows = [l.rstrip("\n").split("\t") for l in open(os.path.join(STATE, "work.tsv"), encoding="utf-8")]
    rows = [r for r in rows if len(r) >= 4]
    log(f"Перевіряю дати {len(rows)} файлів ...")
    out = []
    with ThreadPoolExecutor(8) as ex:
        for i, res in enumerate(ex.map(check, rows), 1):
            out.append(res)
            if i % 3000 == 0:
                log(f"  {i} / {len(rows)}")
    out.sort()
    with open(os.path.join(STATE, "dates.tsv"), "w", encoding="utf-8") as f:
        for r in out:
            f.write("\t".join(r) + "\n")
    from collections import Counter
    c = Counter(r[1] for r in out)
    log("ГОТОВО: " + ", ".join(f"{k}={v}" for k, v in sorted(c.items())))


def one(key, src):
    """Для run.sh: друкує епоху (unix-час), яку треба виставити копії, або '-'."""
    r = check((key, src, "0", ""))
    with open(os.path.join(STATE, "dates_live.tsv"), "a", encoding="utf-8") as f:
        f.write("\t".join(r) + "\n")
    if r[1] == "fix" and r[4]:
        print(int(time.mktime(time.strptime(r[4], "%Y-%m-%d %H:%M:%S"))))
    else:
        print("-")


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--one":
        one(sys.argv[2], sys.argv[3])
    else:
        main()
