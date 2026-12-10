"""Make the list of game paths a level needs exported, from its sub-level .json files.

    python level_paths.py <folder with the sub-level jsons> [--all]

Collects every Blueprint class placed in the levels and every static mesh they name directly, leaves out the
things you don't need for posing (see SKIP: spawn points, audio, triggers, decals ...), and skips what is
already exported (--all keeps those too). Writes level_paths.txt (one path per line) and prints the commands
to export them with the same ft_exporter you used for `list`. Only names are written, never game assets."""
import json
import os
import re
import sys

SKIP = ("SpawnLocation", "Audio", "Ambience", "Reverb", "Trigger", "Volume", "Decal", "Sponsor", "Dialogue",
        "LevelSequence", "BookMark", "MapBorder", "EnvironmentMask", "Navigation", "Branding", "Debris")
MESH_EXT = (".pskx", ".psk")


def game_path(p):
    p = str(p).split(".")[0].strip("/")
    return "Discovery/Content/" + p[len("Game/"):] if p.startswith("Game/") else p


target = next(a for a in sys.argv[1:] if not a.startswith("--"))
every = "--all" in sys.argv
abs_t = os.path.abspath(target).replace("\\", "/")
i = abs_t.find("/Discovery/Content/")
root = abs_t[:i] if i >= 0 else ""

bps, meshes = set(), set()
files = [os.path.join(d, f) for d, _s, fs in os.walk(target) for f in fs if f.lower().endswith(".json")] \
    if os.path.isdir(target) else [target]
n_levels = 0
for f in files:
    try:
        with open(f, encoding="utf-8-sig") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        continue
    if not isinstance(data, list) or not any(e.get("Type") == "Level" for e in data):
        continue
    n_levels += 1
    for e in data:
        t, p = e.get("Type", ""), e.get("Properties") or {}
        m = re.match(r"BlueprintGeneratedClass'([^']+)'", e.get("Class") or "")
        if m and t.endswith("_C") and not (e.get("Name") or "").startswith("Default__"):
            bps.add(game_path(m.group(1)))
        sm = p.get("StaticMesh") if isinstance(p, dict) else None
        if isinstance(sm, dict) and sm.get("ObjectPath"):
            meshes.add(game_path(sm["ObjectPath"]))


def keep(path):
    return not any(s.lower() in path.rsplit("/", 1)[-1].lower() for s in SKIP)


def exported(path, kind):
    base = os.path.join(root, *path.split("/")) if root else ""
    if not base:
        return False
    return os.path.isfile(base + ".json") if kind == "bp" else any(os.path.isfile(base + x) for x in MESH_EXT)


todo = sorted({p for p in bps if keep(p) and (every or not exported(p, "bp"))} |
              {p for p in meshes if keep(p) and (every or not exported(p, "mesh"))})
print(f"{n_levels} level file(s): {len(bps)} Blueprint classes and {len(meshes)} directly placed meshes; "
      f"{len(todo)} to export (skipped: {', '.join(SKIP)}, and what is already exported)")
out = "level_paths.txt"
with open(out, "w", encoding="utf-8") as fh:
    fh.write("\n".join(todo) + "\n")
print(f"wrote {out}\n")
print("PowerShell (run it the way you ran `ft_exporter list`; 50 paths per call keeps the command short):")
print(f'  $out = "{root or "<your Exports folder>"}"')
print('  $paths = Get-Content .\\level_paths.txt')
print('  for ($i = 0; $i -lt $paths.Count; $i += 50) {')
print('      ft_exporter export --out $out $paths[$i..([Math]::Min($i + 49, $paths.Count - 1))]')
print('  }')
