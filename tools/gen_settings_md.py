"""Regenerate the settings table in README.md from the schema."""
import re, sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from magicpad import config as C
B = chr(96)
rows = []
cur = None
for o in C.S:
    if o.section != cur:
        cur = o.section
        rows.append(f"\n**[{cur}]**\n\n| setting | default | range / choices | what it does |\n|---|---|---|---|")
    rng = " / ".join(o.choices) if o.choices else (f"{o.lo:g} - {o.hi:g}" if o.lo is not None else "")
    rows.append(f"| {B}{o.key}{B} | {B}{C.fmt_value(o.default)}{B} | {rng} | {o.help.replace('|', '/')} |")
table = "\n".join(rows)
p = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "README.md")
s = open(p).read()
s = re.sub(r"(<!-- settings:begin -->).*(<!-- settings:end -->)", lambda m: m.group(1) + "\n" + table + "\n" + m.group(2), s, flags=re.S)
open(p, "w").write(s)
print("settings rows:", len(rows))
