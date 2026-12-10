"""Build finals_texturer/data/animations.json: the animation list of the Animation tab section (Poses tab).

    ft_exporter list Discovery/Content/Discovery/Animation/AnimationDatabase | Out-File -Encoding utf8 anims.jsonl
    python dev_tools/build_animations.py anims.jsonl [--keep-1p] [--check]

(In Windows PowerShell 5 a plain `>` writes UTF-16; this script reads that too.)

The list is grouped by folder under Animation/AnimationDatabase (3P/NewBase, Frontend/Emotes, ...); files
directly in the database folder go to ".". Names only, never game assets. The 1P folders (first-person
camera and arms) are left out: they're on other skeletons than the character's body (--keep-1p keeps them).
Blueprints (BP_*, ABP_*) are left out too: they're props / effects / animation graphs, not animations.
Regenerate after game updates.
"""
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "..", "finals_texturer", "data")
ROOT = "Discovery/Content/Discovery/Animation/AnimationDatabase/"


def read_lines(path):
    raw = open(path, "rb").read()
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        text = raw.decode("utf-16")
    else:
        text = raw.decode("utf-8-sig")
    return text.splitlines()


def build(lines, keep_1p=False):
    folders, skipped, blueprints = {}, 0, 0
    for line in lines:
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if ev.get("event") != "file" or not ev.get("path", "").startswith(ROOT):
            continue
        rel = ev["path"][len(ROOT):].rsplit(".", 1)[0]          # drop the extension
        folder, _, name = rel.rpartition("/")
        folder = folder or "."
        if name.startswith(("BP_", "ABP_")):
            blueprints += 1
            continue
        if not keep_1p and folder.split("/")[0] == "1P":
            skipped += 1
            continue
        folders.setdefault(folder, set()).add(name)
    return {k: sorted(v) for k, v in sorted(folders.items())}, skipped, blueprints


def main(path, keep_1p=False, check=False):
    folders, skipped, blueprints = build(read_lines(path), keep_1p)
    n = sum(len(v) for v in folders.values())
    if check:
        for f, v in folders.items():
            print(f"{f:50s} {len(v):5d}   e.g. {v[0]}")
    res = {"version": 1, "generated": time.strftime("%Y-%m-%d"), "root": ROOT.rstrip("/"), "folders": folders}
    if not check:
        with open(os.path.join(DATA, "animations.json"), "w", encoding="utf-8") as fh:
            json.dump(res, fh, separators=(",", ":"))
    print(f"{'checked' if check else 'animations.json'}: {n} animations in {len(folders)} folders "
          f"({skipped} first-person and {blueprints} blueprints skipped)")


if __name__ == "__main__":
    a = [x for x in sys.argv[1:] if not x.startswith("--")]
    if not a:
        sys.exit(__doc__)
    main(a[0], "--keep-1p" in sys.argv, "--check" in sys.argv)
