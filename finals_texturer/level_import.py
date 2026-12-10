"""Level import (prototype): the placed meshes and Blueprint actors of a sub-level .json (FModel "Save Properties").

A sub-level lists its actors. A StaticMeshActor names its mesh; a Blueprint actor only gives its class and
where it stands (its root component's RelativeLocation / Rotation / Scale3D), the meshes are in the
Blueprint, which the Objects tab already knows how to read (destructible walls included: their
EmbarkFracturedDestructibleMeshComponent has an ordinary StaticMesh, the destruction itself is ignored).

Each unique Blueprint / mesh is imported once with objects_tab.import_object into its own collection under
"FT Level Templates" (excluded from the view layer); every placed actor is ONE empty that instances that
collection, in a collection named after the sub-level. (Instances = far fewer objects than copying every part:
the Outliner, selection and the depsgraph stay light. "Make Instances Real" turns one into editable objects.) The sub-level's own offset is taken from the map's main file (MP_Arena_01.json, next to the
Sublevels folder) when it's there: Zone_01 sits 1800 cm lower.

Parts a Blueprint's construction script added (the wall trims) are placed too, relative to their actor.

The level's own OverrideMaterials (the wall facade, the wallpaper) are applied to pieces with a single mesh; each
different combination is its own template.

Left out: decals, spawn points, audio, triggers, map-border planes, foliage / instanced components, splines,
engine meshes, and actors attached to other actors (placed unattached).
Export what a level needs first with level_paths.py + ft_exporter.
"""

import collections
import json
import os
import re

import bpy
from bpy.props import BoolProperty, IntProperty, StringProperty

from . import importer
from .ue_assets import Log

SKIP = ("SpawnLocation", "Audio", "Ambience", "Reverb", "Trigger", "Volume", "Decal", "Sponsor", "Dialogue",
        "LevelSequence", "BookMark", "MapBorder", "EnvironmentMask", "Navigation", "Branding", "Debris")
TEMPLATES = "FT Level Templates"


def _game(p):
    p = str(p or "").split(".")[0].strip("/")
    return "Discovery/Content/" + p[len("Game/"):] if p.startswith("Game/") else p


def _asset(v):
    if isinstance(v, dict):
        v = v.get("AssetPathName") or v.get("ObjectPath") or ""
    return str(v or "").split(".")[0]


def _outer_is(c, actor_name):
    """True if the component's Outer is exactly this actor (not one whose name merely contains it)."""
    o = ((c.get("Outer") or {}).get("ObjectName") or "").rstrip("'")
    return o.endswith(actor_name) and (len(o) == len(actor_name) or o[-len(actor_name) - 1] in ".:'")


def _component(by_name, actor_name, ref):
    cname = re.split(r"[.:]", (ref.get("ObjectName") or "").rstrip("'"))[-1]
    cands = by_name.get(cname) or []
    for c in cands:
        if _outer_is(c, actor_name):
            return c
    return cands[0] if len(cands) == 1 else None


def _root_component(by_name, actor_name, root_ref):
    return _component(by_name, actor_name, root_ref)


def _mats(cp):
    """{slot index: material object path} from a component's OverrideMaterials in the level (null = default)."""
    out = {}
    for i, m in enumerate(cp.get("OverrideMaterials") or []):
        path = (m or {}).get("ObjectPath") if isinstance(m, dict) else ""
        if path:
            out[i] = path
    return out


def _extras(by_name, actor_name, p):
    """Meshes a Blueprint's construction script added to this actor (the trims on the walls): serialized in the
    level as BlueprintCreatedComponents / InstanceComponents, placed relative to the actor's root."""
    out = []
    for key in ("BlueprintCreatedComponents", "InstanceComponents"):
        for ref in p.get(key) or []:
            c = _component(by_name, actor_name, ref) if isinstance(ref, dict) else None
            cp = (c or {}).get("Properties") or {}
            mesh = _game(_asset(cp.get("StaticMesh")))
            if mesh and not mesh.startswith("Engine/") and not any(
                    x.lower() in mesh.rsplit("/", 1)[-1].lower() for x in SKIP):
                out.append({"path": mesh, "loc": cp.get("RelativeLocation") or {},
                            "rot": cp.get("RelativeRotation") or {}, "scale": cp.get("RelativeScale3D") or {},
                            "mats": _mats(cp)})
    return out


def read_level(path):
    """([placement], Counter of what was left out). A placement: {"name", "path" (game path of the Blueprint or
    mesh), "loc" / "rot" / "scale" (the game's dicts)}."""
    with open(path, encoding="utf-8-sig") as fh:
        data = json.load(fh)
    by_name = collections.defaultdict(list)
    for e in data:
        by_name[e.get("Name")].append(e)
    out, skipped = [], collections.Counter()
    for e in data:
        t, p, name = e.get("Type", ""), e.get("Properties") or {}, e.get("Name") or ""
        root = p.get("RootComponent") if isinstance(p, dict) else None
        if not isinstance(root, dict) or name.startswith("Default__"):
            continue
        comp = _root_component(by_name, name, root)
        cp = (comp or {}).get("Properties") or {}
        m = re.match(r"BlueprintGeneratedClass'([^']+)'", e.get("Class") or "")
        if m and t.endswith("_C"):
            target = _game(m.group(1))
        elif "StaticMesh" in cp:
            target = _game(_asset(cp.get("StaticMesh")))
        else:
            continue
        if not target or target.startswith("Engine/"):
            skipped["engine meshes"] += 1
            continue
        if any(s.lower() in target.rsplit("/", 1)[-1].lower() for s in SKIP):
            skipped["not needed (decals, spawns, audio ...)"] += 1
            continue
        if cp.get("AttachParent"):
            skipped["attached to another actor (placed unattached)"] += 0     # counted in the log only
        out.append({"name": name, "path": target, "loc": cp.get("RelativeLocation") or {},
                    "rot": cp.get("RelativeRotation") or {}, "scale": cp.get("RelativeScale3D") or {},
                    "mats": _mats(cp), "extras": _extras(by_name, name, p)})
    return out, skipped


def level_offset(path):
    """The sub-level's LevelTransform translation from the map's main file, {} if there's none."""
    stem = os.path.splitext(os.path.basename(path))[0]
    parent = os.path.dirname(os.path.dirname(os.path.abspath(path)))
    main = os.path.join(parent, os.path.basename(parent) + ".json")
    try:
        with open(main, encoding="utf-8-sig") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    for e in data if isinstance(data, list) else []:
        if (e.get("Type") or "").startswith("LevelStreaming"):
            p = e.get("Properties") or {}
            if _asset(p.get("WorldAsset")).rsplit("/", 1)[-1] == stem:
                return (p.get("LevelTransform") or {}).get("Translation") or {}
    return {}


def _template_collection(context):
    """Where the unique pieces live. Excluded from the view layer: collection instances of its children still
    show, the originals themselves cost nothing in the viewport."""
    coll = bpy.data.collections.get(TEMPLATES)
    if coll is None:
        coll = bpy.data.collections.new(TEMPLATES)
        context.scene.collection.children.link(coll)
    lc = context.view_layer.layer_collection.children.get(TEMPLATES)
    if lc is not None:
        lc.exclude = True
    return coll


def _make_template(context, path, tcoll, log, instancing, mats=None):
    """Import a Blueprint / mesh once. Returns (its objects, the collection holding them); with instancing
    the pieces get a collection of their own and lose the holder empty (the placed instance carries the
    transform), so a placed actor is a single object."""
    from . import objects_tab
    name = path.rsplit("/", 1)[-1]
    objs = objects_tab.import_object(context, {"id": path, "name": name, "path": path, "category": "",
                                               "kind": ""}, log)
    if not objs:
        return [], None
    if mats:                                             # the level's OverrideMaterials, for single-mesh pieces
        meshes = [o for o in objs if o.type == "MESH"]
        if len(meshes) == 1:
            importer.apply_to_object(meshes[0], objects_tab._root(context), "NONE", log, slot_overrides=mats)
        else:
            log.info(f"{name}: material overrides not applied (it has {len(meshes)} meshes).")
    old = {c for o in objs for c in o.users_collection}
    target = tcoll
    if instancing:
        target = bpy.data.collections.new("T " + name)
        tcoll.children.link(target)
    for o in objs:
        for c in list(o.users_collection):
            c.objects.unlink(o)
        target.objects.link(o)
    for c in old:                                        # the empty collection import_object made
        if c not in (tcoll, target) and not c.objects and not c.children and c.name in bpy.data.collections:
            bpy.data.collections.remove(c)
    if instancing:
        holder = objs[0]
        for o in objs[1:]:
            if o.parent == holder:
                o.parent = None                          # the holder sits at the origin: local = world
        bpy.data.objects.remove(holder)
        objs = objs[1:]
    return objs, target


def _instance(tpl, name, matrix, coll):
    """A linked copy of a template (same mesh data and materials) at matrix."""
    holder = tpl[0]
    h = bpy.data.objects.new(name, None)
    h.empty_display_type = holder.empty_display_type
    h.empty_display_size = holder.empty_display_size
    h.matrix_world = matrix
    coll.objects.link(h)
    mapping = {holder: h}
    for o in tpl[1:]:
        c = o.copy()
        mapping[o] = c
        coll.objects.link(c)
    for o in tpl[1:]:
        c = mapping[o]
        c.parent = mapping.get(o.parent, h)
        c.parent_type = o.parent_type
        if o.parent_type == "BONE":
            c.parent_bone = o.parent_bone
        for m in c.modifiers:
            if m.type == "ARMATURE" and m.object in mapping:
                m.object = mapping[m.object]
    return h


def import_level(context, path, limit=0, log=None, instances=True):
    """Import a sub-level. Returns (placed, unique templates, Counter of what was left out)."""
    from mathutils import Matrix
    from .weapons import _ue_matrix
    log = log if log is not None else Log()
    placements, skipped = read_level(path)
    if limit:
        placements = placements[:limit]
    unit = importer.import_scale() or 1.0
    base = _ue_matrix(level_offset(path), {}, {}, unit)
    stem = os.path.splitext(os.path.basename(path))[0]
    coll = bpy.data.collections.new(f"Level {stem}")
    context.scene.collection.children.link(coll)
    tcoll = _template_collection(context)
    templates, placed, extras = {}, 0, 0

    def place(path_, name_, matrix_, mats_=None):
        """One piece at matrix_ (a collection instance, or linked copies). False if it isn't exported."""
        key = path_ + "|" + ",".join(f"{i}={m}" for i, m in sorted((mats_ or {}).items()))
        tpl = templates.get(key)
        if tpl is None:
            tpl = templates[key] = _make_template(context, path_, tcoll, log, instances, mats_)
            if not tpl[0]:
                log.warn(f"{path_.rsplit('/', 1)[-1]}: nothing imported (not exported yet? see level_paths.py).")
        if not tpl[0]:
            skipped["not exported / no meshes"] += 1
            return False
        if instances:                                    # one empty per piece, showing the piece's collection
            inst = bpy.data.objects.new(name_, None)
            inst.instance_type = "COLLECTION"
            inst.instance_collection = tpl[1]
            inst.empty_display_size = 0.05
            inst.matrix_world = matrix_
            coll.objects.link(inst)
        else:                                            # real linked copies (heavier)
            _instance(tpl[0], name_, matrix_, coll)
        return True

    wm = context.window_manager
    wm.progress_begin(0, max(len(placements), 1))
    try:
        for i, pl in enumerate(placements):
            wm.progress_update(i)
            matrix = base @ _ue_matrix(pl["loc"], pl["rot"], pl["scale"], unit)
            if place(pl["path"], pl["name"], matrix, pl.get("mats")):
                placed += 1
            for x in pl.get("extras") or []:             # what the construction script added (wall trims ...)
                if place(x["path"], pl["name"] + "_part", matrix @ _ue_matrix(x["loc"], x["rot"], x["scale"], unit),
                         x.get("mats")):
                    extras += 1
    finally:
        wm.progress_end()
    unique = len([t for t in templates.values() if t[0]])
    log.info(f"{stem}: {placed} actors placed (+{extras} added parts such as wall trims), {unique} unique "
             f"Blueprints / meshes; left out: {dict(skipped) or 'nothing'}.")
    return placed, unique, skipped


class FT_OT_level_import(bpy.types.Operator):
    """Import a sub-level's static meshes and Blueprint actors (a .json saved from FModel); the Blueprints
    and meshes have to be exported (level_paths.py lists what they are)"""
    bl_idname = "finals_texturer.level_import"
    bl_label = "Import Level (.json)"
    bl_options = {"REGISTER", "UNDO"}

    filepath: StringProperty(subtype="FILE_PATH")
    filter_glob: StringProperty(default="*.json", options={"HIDDEN"})
    limit: IntProperty(name="Limit (0 = everything)", default=0, min=0, options={"SKIP_SAVE"},
                       description="Only place the first N actors: a quick test before a long import")
    instances: BoolProperty(name="Collection Instances (fast)", default=True, options={"SKIP_SAVE"},
                            description="One object per placed actor, showing the piece's collection (much lighter "
                                        "than copies of every part). Off = real linked copies")

    def invoke(self, context, event):
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        if not os.path.isfile(self.filepath):
            self.report({"ERROR"}, "Pick a sub-level .json")
            return {"CANCELLED"}
        log = Log()
        try:
            placed, unique, skipped = import_level(context, self.filepath, self.limit, log, self.instances)
        except (OSError, ValueError) as e:
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        if log.lines:
            importer.write_log(log)
        msg = f"{placed} actors placed ({unique} unique Blueprints / meshes)"
        if log.warnings:
            first = next(l for l in log.lines if l.startswith("WARNING: "))[len("WARNING: "):]
            self.report({"WARNING"}, f"{msg}. {log.warnings} warning(s), first: {first} (Show Log for all)")
        else:
            self.report({"INFO"}, msg)
        return {"FINISHED"}


def draw(layout, context):
    box = layout.box()
    box.label(text="Level (prototype)", icon="WORLD")
    row = box.row(align=True)
    op = row.operator(FT_OT_level_import.bl_idname, text="Test: first 100 actors", icon="IMPORT")
    op.limit = 100
    op = row.operator(FT_OT_level_import.bl_idname, text="Whole level", icon="IMPORT")
    op.limit = 0


CLASSES = (FT_OT_level_import,)
