"""Щохвилини записує нагрів телефона і швидкість вивантаження в thermal.tsv (лише читає телефон).
Замінює thermal_log.sh — працює і на macOS, і на Windows."""
import os
import re
import subprocess
import sys
import time

ADB = os.environ.get("PB_ADB", "adb")
STATE = os.environ.get("PB_STATE") or os.path.expanduser("~/Library/Application Support/Pixel Backup")
OUT = os.path.join(STATE, "thermal.tsv")
HEAD = "час\tбатарея°C\tпам'ять°C\tCPU макс°C\tстатус(0-6)\tчастота CPU МГц\tвідправка КБ/с\n"
CMD = ('dumpsys battery | grep temperature; '
       'dumpsys thermalservice | sed -n "/Current temperatures from HAL/,/cooling devices/p"; '
       'cat /proc/net/dev; '
       'cat /sys/devices/system/cpu/cpu2/cpufreq/scaling_cur_freq /sys/devices/system/cpu/cpu2/cpufreq/scaling_max_freq 2>/dev/null; '
       'dumpsys thermalservice | grep -m1 "Thermal Status:"')
FLAGS = 0x08000000 if sys.platform.startswith("win") else 0


def shell():
    try:
        return subprocess.run([ADB, "shell", CMD], capture_output=True, text=True, timeout=40,
                              encoding="utf-8", errors="replace", creationflags=FLAGS).stdout
    except Exception:
        return ""


def main():
    if not os.path.exists(OUT):
        with open(OUT, "w", encoding="utf-8") as f:
            f.write(HEAD)
    prev = prevt = None
    while True:
        d = shell()
        now = time.time()
        m = re.search(r"temperature:\s*(\d+)", d)
        bat = f"{int(m.group(1)) / 10:.1f}" if m else ""
        m = re.search(r"mValue=([\d.]+), mType=3", d)
        emmc = m.group(1) if m else ""
        cpus = [float(x) for x in re.findall(r"mValue=([\d.]+), mType=0", d)]
        cpu = str(max(cpus)) if cpus else ""
        m = re.search(r"Thermal Status:\s*(\d+)", d)
        st = m.group(1) if m else ""
        freqs = re.findall(r"^\s*(\d{6,7})\s*$", d, re.M)
        maxf = int(freqs[-1]) // 1000 if freqs else 0
        m = re.search(r"wlan0:\s*(.*)", d)
        tx = None
        if m:
            f = m.group(1).split()
            if len(f) > 8 and f[8].isdigit():
                tx = int(f[8])
        rate = ""
        if prev is not None and tx is not None and tx >= prev and now > prevt:
            rate = str(int((tx - prev) / (now - prevt) / 1000))
        prev, prevt = tx, now
        if d:
            with open(OUT, "a", encoding="utf-8") as f:
                f.write("\t".join([time.strftime("%H:%M"), bat, emmc, cpu, st, str(maxf), rate]) + "\n")
        time.sleep(60)


if __name__ == "__main__":
    main()
