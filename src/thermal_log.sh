#!/bin/bash
# Щохвилини записує нагрів телефона і швидкість вивантаження в thermal.tsv (лише читає телефон).
ADB="${PB_ADB:-adb}"
OUT="${PB_STATE:-$HOME/Library/Application Support/Pixel Backup}/thermal.tsv"
[ -f "$OUT" ] || printf "час\tбатарея°C\tпам'ять°C\tCPU макс°C\tстатус(0-6)\tчастота CPU МГц\tвідправка КБ/с\n" > "$OUT"
prev=""; prevt=""
while true; do
  d=$("$ADB" shell 'dumpsys battery | grep temperature; dumpsys thermalservice | sed -n "/Current temperatures from HAL/,/cooling devices/p"; cat /proc/net/dev; cat /sys/devices/system/cpu/cpu2/cpufreq/scaling_cur_freq /sys/devices/system/cpu/cpu2/cpufreq/scaling_max_freq 2>/dev/null' 2>/dev/null)
  now=$(date +%s)
  bat=$(echo "$d" | awk '/temperature:/{printf "%.1f", $2/10; exit}')
  emmc=$(echo "$d" | grep -m1 -oE 'mValue=[0-9.]+, mType=3' | grep -oE '[0-9.]+' | head -1)
  cpu=$(echo "$d" | grep 'mType=0' | grep -oE 'mValue=[0-9.]+' | cut -d= -f2 | sort -n | tail -1)
  st=$("$ADB" shell 'dumpsys thermalservice | grep -m1 "Thermal Status:"' 2>/dev/null | grep -oE '[0-9]+')
  maxf=$(echo "$d" | grep -E '^[0-9]{6,7}$' | tail -1)
  tx=$(echo "$d" | awk '/wlan0:/{sub(/.*wlan0:/,""); print $9}')
  rate=""
  if [ -n "$prev" ] && [ -n "$tx" ] && [ "$tx" -ge "$prev" ]; then rate=$(( (tx - prev) / (now - prevt) / 1000 )); fi
  prev=$tx; prevt=$now
  printf "%s\t%s\t%s\t%s\t%s\t%s\t%s\n" "$(date '+%H:%M')" "$bat" "$emmc" "$cpu" "$st" "$(( ${maxf:-0} / 1000 ))" "$rate" >> "$OUT"
  sleep 60
done
