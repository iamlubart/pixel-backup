"""table.txt → assets/i18n.json (фрагменти інтерфейсу: uk → 7 мов)."""
import json, os
H = os.path.dirname(os.path.abspath(__file__))
L = ["uk", "en", "pl", "de", "es", "fr", "pt", "it"]
d = {l: {} for l in L[1:]}
for line in open(os.path.join(H, "table.txt"), encoding="utf-8"):
    line = line.rstrip("\n")
    if not line or line.startswith("#"):
        continue
    p = line.split("|"); assert len(p) == 8, line[:60]
    for i, l in enumerate(L[1:], 1):
        d[l][p[0]] = p[i]
out = {"langs": {"uk": "Українська", "en": "English", "pl": "Polski", "de": "Deutsch", "es": "Español",
                 "fr": "Français", "pt": "Português", "it": "Italiano"}, "tr": d}
json.dump(out, open(os.path.join(H, "..", "assets", "i18n.json"), "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
print(len(d["en"]), "фрагментів")
