"""Summarise level (.umap) JSONs saved from FModel, so you don't have to send the files.

    python umap_summary.py <a level .json> [--all]   one level (a map's main file lists its sub-levels;
                                                      --all lists every one of them)
    python umap_summary.py <a folder>             every .json under it that is a level, added together

Prints: what kinds of things are in it, the sub-levels it streams in (and which of those are exported next to
it), the most used static meshes with instance counts, how many different meshes and materials it refers to,
and a sample component with its transform. Only names and counts: send me the printed text."""
import collections
import json
import os
import re
import sys


def load(path):
    try:
        with open(path, encoding="utf-8-sig") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, list) else [data]


def exports_root(path):
    p = os.path.abspath(path).replace("\\", "/")
    i = p.find("/Discovery/Content/")
    return p[:i] if i >= 0 else ""


def asset_of(p):
    """Game path (no extension) of a soft or hard object reference."""
    if isinstance(p, dict):
        p = p.get("AssetPathName") or p.get("ObjectPath") or ""
    return str(p).split(".")[0] if p else ""


def summarise(files, show_levels):
    types, meshes, mats = collections.Counter(), collections.Counter(), set()
    inst_total, samples, levels, n_levels = 0, [], [], 0
    classes, destructible, no_mesh = collections.Counter(), [], 0
    root0 = exports_root(files[0]) if files else ""
    for f in files:
        data = load(f)
        if not data or not any(e.get("Type") == "Level" for e in data):
            continue
        n_levels += 1
        for e in data:
            t = e.get("Type", "?")
            types[t] += 1
            p = e.get("Properties") or {}
            if t.startswith("LevelStreaming"):
                levels.append((e.get("Name"), t, p))
            m = re.match(r"BlueprintGeneratedClass'([^']+)'", e.get("Class") or "")
            if m and t.endswith("_C") and not (e.get("Name") or "").startswith("Default__"):
                classes[m.group(1).split(".")[0]] += 1            # an actor of a Blueprint class
            if "Destructible" in t and len(destructible) < 2:
                destructible.append({"type": t, "keys": sorted(p.keys())[:25],
                                     "refs": sorted({asset_of(v) for v in p.values() if isinstance(v, dict) and (v.get("ObjectPath") or v.get("AssetPathName"))})[:8]})
            if "StaticMeshComponent" not in t and "InstancedStaticMesh" not in t:
                continue
            sm = asset_of(p.get("StaticMesh"))
            if not sm:
                no_mesh += 1                # a Blueprint's component: its mesh is in the Blueprint
                continue
            n = len(p.get("PerInstanceSMData") or []) or 1
            meshes[sm.rsplit("/", 1)[-1]] += n
            inst_total += n
            for m in p.get("OverrideMaterials") or []:
                if m:
                    mats.add(asset_of(m).rsplit("/", 1)[-1])
            if len(samples) < 3 and any(k in p for k in ("RelativeLocation", "PerInstanceSMData")):
                samples.append({"component": e.get("Name"), "type": t, "mesh": sm.rsplit("/", 1)[-1],
                                "RelativeLocation": p.get("RelativeLocation"),
                                "RelativeRotation": p.get("RelativeRotation"),
                                "RelativeScale3D": p.get("RelativeScale3D"),
                                "first instance": (p.get("PerInstanceSMData") or [None])[0]})
    print("=" * 60)
    print(f"{n_levels} level file(s)")
    for t, n in types.most_common(25):
        print(f"  {n:6d}  {t}")
    if levels and show_levels:
        root = exports_root(files[0])
        print(f"\n{len(levels)} streamed sub-levels listed. Keys of the first one:", sorted(levels[0][2].keys()))
        have = 0
        for name, t, p in levels:
            a = asset_of(p.get("WorldAsset") or p.get("PackageNameToLoad") or "")
            if a.startswith("/Game/"):
                a = "Discovery/Content/" + a[len("/Game/"):]
            if root and os.path.isfile(os.path.join(root, *a.split("/")) + ".json"):
                have += 1
        print(f"{have} of them are already exported as .json under {root or '?'}")
        show = len(levels) if "--all" in sys.argv else 8
        for name, t, p in levels[:show]:
            tr = p.get("LevelTransform") or {}
            print(f"  {t[14:]:14s} {asset_of(p.get('WorldAsset') or p.get('PackageNameToLoad') or name)}"
                  f"  at {tr.get('Translation')}")
        if len(levels) > show:
            print(f"  ... and {len(levels) - show} more (add --all to list them all)")
        layers = collections.Counter(asset_of(p.get("WorldAsset") or p.get("PackageNameToLoad") or name)
                                     .rsplit("/", 1)[-1].split("_", 5)[-1] for name, t, p in levels)
        print("sub-levels by kind (the name after the zone number):")
        for k, n in layers.most_common(20):
            print(f"  {n:4d}  {k}")
    print(f"\n{inst_total} placed meshes with their own mesh, {len(meshes)} different meshes, {len(mats)} override "
          f"materials; {no_mesh} mesh components without one (the Blueprint has it)")
    print(f"\nBlueprint actors: {sum(classes.values())} placed, {len(classes)} different classes")
    have = 0
    for c in classes:
        g = c if not c.startswith("/Game/") else "Discovery/Content/" + c[len("/Game/"):]
        have += bool(root0 and os.path.isfile(os.path.join(root0, *g.split("/")) + ".json"))
    print(f"  {have} of those classes are exported (their .json exists)")
    for c, n in classes.most_common(25):
        print(f"  {n:5d}  {c.rsplit('/', 1)[-1]}")
    if destructible:
        print("\ndestructible mesh components (what they refer to):")
        for d in destructible:
            print(" ", json.dumps(d)[:700])
    print("most used meshes:")
    for m, n in meshes.most_common(20):
        print(f"  {n:6d}  {m}")
    print("\nsample components:")
    for s in samples:
        print(json.dumps(s)[:600])
    other = sorted(t for t in types if any(k in t for k in ("Landscape", "Foliage", "Spline", "Geometry", "Decal",
                                                           "Destruct", "Blueprint", "BP_")))
    print("\nother things in it:", other[:30] or "none of landscape / foliage / spline / geometry collection / decal")
    print("=" * 60)


target = next(a for a in sys.argv[1:] if not a.startswith("--"))
if os.path.isdir(target):
    files = [os.path.join(d, f) for d, _s, fs in os.walk(target) for f in fs if f.lower().endswith(".json")]
    summarise(files, False)
else:
    summarise([target], True)
