"""Print what a level stores for a few actors of one Blueprint class (their properties and components).

    python actor_probe.py <a sub-level .json or a folder of them> <part of the class name> [how many, default 2]

Example:  python actor_probe.py Sublevels BP_FSM_BK_ExtWall_01_x400z500_A
Only names and numbers are printed; save it with  > probe.txt  and upload that."""
import json
import os
import sys

target, needle = sys.argv[1], sys.argv[2]
count = int(sys.argv[3]) if len(sys.argv) > 3 else 2
files = [os.path.join(d, f) for d, _s, fs in os.walk(target) for f in fs if f.lower().endswith(".json")] \
    if os.path.isdir(target) else [target]
shown = 0
for path in files:
    try:
        with open(path, encoding="utf-8-sig") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        continue
    if not isinstance(data, list):
        continue
    for e in data:
        t = e.get("Type", "")
        if not (t.endswith("_C") and needle in t) or (e.get("Name") or "").startswith("Default__"):
            continue
        name = e.get("Name")
        print("=" * 60)
        print(f"{os.path.basename(path)}: actor {t} '{name}'")
        print("actor properties:", json.dumps(e.get("Properties"))[:1800])
        for c in data:
            o = ((c.get("Outer") or {}).get("ObjectName") or "").rstrip("'")
            if o.endswith(name) and (len(o) == len(name) or o[-len(name) - 1] in ".:'"):
                print(f"  component {c.get('Type')} '{c.get('Name')}':", json.dumps(c.get("Properties"))[:1800])
        shown += 1
        if shown >= count:
            sys.exit(0)
if not shown:
    print("no actor of that class found")
