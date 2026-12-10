"""Animation import: a game .psa as real keyframes on the character's body rig (Posing tab).

Reuses the Posing tab's maths (posing._worlds / body_scale), so it works on exactly the same rig the poses do
(the raw game rig, with the body's own bone names and the add-on's import size / class scale) and does not
need the PSK/PSA importer's bone matching: bones the PSA has and the body lacks (ik_*, weapon_*, camera*,
AuxRoot ...) only take part in the hierarchy maths, and bones the body has and the PSA lacks stay at rest.

Per frame: world delta D = pose @ rest^-1 (scaled to the body, as posing.deltas), target armature-space
matrix = D @ bone.matrix_local, and from it the bone's matrix_basis (the value a keyframe stores):

    matrix_basis = (parent_target @ parent_rest^-1 @ rest)^-1 @ target

That is computed directly, parents first, so no depsgraph update per bone is needed.

Props: the animation's own .json (written next to the .psa by Export Now) lists the props the game spawns
for it (AnimNotifyState_DiscoverySpawnProp: Blueprint, attach socket, relative transform, start and
length). Each prop Blueprint is imported with the Objects tab's importer and animated as one empty: on a
socket (prop_01, weapon_root ...) it follows that bone's track from the .psa, without one it sits at its
relative transform on the character. It is visible only while its notify is active.

Weapon: a weapon in the character's hand (Posing tab) or a selected weapon (Weapons tab) follows the
psa's weapon_root bone, like a prop on a socket.
"""

import json
import os
import re
import struct

import bpy
from bpy.props import BoolProperty, EnumProperty, FloatProperty, StringProperty
from mathutils import Matrix, Quaternion, Vector

from . import posing
from .ue_assets import Log

WEAPON_SOCKET = "weapon_root"
LOC_EPS = 1e-5          # location channels that never move further than this (Blender units) aren't keyed


# ─────────────────────────────────────────────────────────────────────────────
# Reading
# ─────────────────────────────────────────────────────────────────────────────

def read_animation(path):
    """Every sequence of a .psa: (names, parents, rest rotations, rest locations, [sequence]), where a
    sequence is {"name", "fps", "frames": [(key rotations, key locations) per frame]}. Same raw values and
    conventions as posing.read_psa (rotations as (w, x, y, z) quaternions)."""
    with open(path, "rb") as fh:
        data = fh.read()
    pos, chunks = 0, {}
    while pos + 32 <= len(data):
        cid = data[pos:pos + 20].split(b"\0", 1)[0].decode("latin-1")
        _flags, size, count = struct.unpack_from("<3i", data, pos + 20)
        pos += 32
        chunks[cid] = (pos, size, count)
        pos += size * count
    if "BONENAMES" not in chunks or "ANIMKEYS" not in chunks:
        raise ValueError(f"{os.path.basename(path)} is not a PSA animation")
    names, parents, rrot, rloc = [], [], [], []
    p, size, count = chunks["BONENAMES"]
    for i in range(count):
        o = p + i * size
        names.append(data[o:o + 64].split(b"\0", 1)[0].decode("latin-1"))
        _fl, _nc, parent = struct.unpack_from("<Iii", data, o + 64)
        x, y, z, w, lx, ly, lz = struct.unpack_from("<7f", data, o + 76)
        parents.append(parent)
        rrot.append(Quaternion((w, x, y, z)))
        rloc.append(Vector((lx, ly, lz)))
    nb = len(names)
    kp, ksize, kcount = chunks["ANIMKEYS"]

    infos = []                                   # (name, fps, first frame, frame count)
    if "ANIMINFO" in chunks:
        p, size, count = chunks["ANIMINFO"]
        for i in range(count):
            o = p + i * size
            name = data[o:o + 64].split(b"\0", 1)[0].decode("latin-1")
            fps = struct.unpack_from("<f", data, o + 152)[0]
            first, nframes = struct.unpack_from("<2i", data, o + 160)
            infos.append((name, fps or 30.0, first, nframes))
    else:
        infos.append((os.path.splitext(os.path.basename(path))[0], 30.0, 0, kcount // max(nb, 1)))

    seqs = []
    for name, fps, first, nframes in infos:
        frames = []
        for f in range(nframes):
            krot, kloc = [], []
            for i in range(nb):
                o = kp + ((first + f) * nb + i) * ksize
                lx, ly, lz, x, y, z, w = struct.unpack_from("<7f", data, o)
                krot.append(Quaternion((w, x, y, z)))
                kloc.append(Vector((lx, ly, lz)))
            frames.append((krot, kloc))
        seqs.append({"name": name, "fps": fps, "frames": frames})
    return names, parents, rrot, rloc, seqs


# ─────────────────────────────────────────────────────────────────────────────
# Retargeting
# ─────────────────────────────────────────────────────────────────────────────

def _bone_order(arm):
    """Bones parents first, with each bone's rest matrix relative to its parent."""
    order = []

    def walk(b):
        order.append(b)
        for c in b.children:
            walk(c)

    for b in arm.data.bones:
        if b.parent is None:
            walk(b)
    rel = {b.name: (b.parent.matrix_local.inverted() @ b.matrix_local) if b.parent else b.matrix_local.copy()
           for b in order}
    return order, rel


def retarget(body, names, parents, rrot, rloc, frames, sockets=None, k=None):
    """(per frame {bone name: (location, quaternion)} of the body's pose bones (matrix_basis values), body
    scale k). sockets = {name: []}: for each of those psa bones the list gets, per frame, the bone's
    armature-space matrix with the translation scaled to the body (where a prop attached there sits).
    k = the scale game cm -> Blender units; by default it is worked out from the body's bones."""
    rrot = [Quaternion((q.w, q.x, -q.y, q.z)) for q in rrot]       # psa rest isn't mirrored like the keys
    rloc = [Vector((v.x, -v.y, v.z)) for v in rloc]
    rest = posing._worlds(parents, rrot, rloc)
    rest_inv = [m.inverted() for m in rest]
    if k is None:
        k = posing.body_scale(body, {n: (rest[i], rest[i]) for i, n in enumerate(names)})
    S, Si = Matrix.Scale(k, 4), Matrix.Scale(1.0 / k, 4)
    order, rel = _bone_order(body)
    index = {n: i for i, n in enumerate(names)}
    sock_index = {n: index[n] for n in (sockets or {}) if n in index}

    out = []
    for krot, kloc in frames:
        pose = posing._worlds(parents, krot, kloc)
        for n, i in sock_index.items():
            g = pose[i].copy()
            g.translation = g.translation * k
            sockets[n].append(g)
        target, frame = {}, {}
        for b in order:
            i = index.get(b.name)
            base = (target[b.parent.name] @ rel[b.name]) if b.parent else b.matrix_local
            if i is None:
                target[b.name] = base                              # not in the psa: stays at rest
                continue
            m = S @ (pose[i] @ rest_inv[i]) @ Si @ b.matrix_local
            target[b.name] = m
            basis = base.inverted() @ m
            frame[b.name] = (basis.to_translation(), basis.to_quaternion())
        out.append(frame)
    return out, k


# ─────────────────────────────────────────────────────────────────────────────
# Writing keyframes
# ─────────────────────────────────────────────────────────────────────────────

def _make_action(body, name, baked, start, reuse=False):
    """New action with a rotation key per bone and frame (and a location key on bones that move);
    reuse = key into the action the object already has (a weapon's object keys and its bones share one)."""
    ad = body.animation_data_create()
    if reuse and ad.action is not None:
        act = ad.action
    else:
        act = bpy.data.actions.new(name)
        ad.action = act
    for pb in body.pose.bones:
        pb.rotation_mode = "QUATERNION"
    bones = [n for n in baked[0] if n in body.pose.bones] if baked else []
    for n in bones:
        pb = body.pose.bones[n]
        moves = any(fr[n][0].length > LOC_EPS for fr in baked)
        prev = None
        for i, fr in enumerate(baked):
            loc, rot = fr[n]
            rot = rot.copy()
            if prev is not None and prev.dot(rot) < 0.0:             # stay in one hemisphere: no flips
                rot.negate()
            prev = rot
            pb.rotation_quaternion = rot
            pb.keyframe_insert("rotation_quaternion", frame=start + i, group=n)
            if moves:
                pb.location = loc
                pb.keyframe_insert("location", frame=start + i, group=n)
    return act


# ─────────────────────────────────────────────────────────────────────────────
# Props the animation spawns
# ─────────────────────────────────────────────────────────────────────────────

_MIRROR = Matrix.Diagonal((1.0, -1.0, 1.0, 1.0))      # game (left-handed) <-> the psk / psa space
_props_cache = {}


def read_props(json_path):
    """Props an animation spawns, from its .json (AnimNotifyState_DiscoverySpawnProp):
    [{"bp": game path, "socket": bone or "", "rel": RelativeTransform dict, "char_scale": bool,
      "start": seconds, "length": seconds or None (= the whole animation),
      "fall": it's let go and simulated at the end, "fall_time": seconds, "force": {X, Y, Z}}].
    [] if there's no file."""
    try:
        key = (json_path, os.path.getmtime(json_path))
    except OSError:
        return []
    hit = _props_cache.get(key)
    if hit is not None:
        return hit
    try:
        with open(json_path, encoding="utf-8-sig") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    timing = {}                                    # notify state object name -> (start, length)
    for e in data:
        if e.get("Type") == "AnimSequence":
            for n in (e.get("Properties") or {}).get("Notifies") or []:
                m = re.search(r":([^:']+)'$", (n.get("NotifyStateClass") or {}).get("ObjectName") or "")
                if m:
                    timing[m.group(1)] = (float(n.get("TriggerTimeOffset") or 0.0), float(n.get("Duration") or 0.0))
    out = []
    for e in data:
        if e.get("Type") != "AnimNotifyState_DiscoverySpawnProp":
            continue
        p = e.get("Properties") or {}
        bp = game_path((p.get("PropActor") or {}).get("ObjectPath") or "")
        if not bp:
            continue
        start, length = timing.get(e.get("Name"), (0.0, None))
        phys = p.get("PhysicallySimulateBehavior") or {}
        out.append({"bp": bp, "socket": p.get("AttachedSocket") or "", "rel": p.get("RelativeTransform") or {},
                    "char_scale": bool(p.get("bUseCharacterScale")), "start": start, "length": length,
                    "fall": "DetachAndPhysicallySimulate" in (p.get("PropNotifyEndBehavior") or ""),
                    "fall_time": float(phys.get("Lifetime") or 1.0), "force": phys.get("Force") or {}})
    _props_cache.clear()
    _props_cache[key] = out
    return out


def _ue_rel(rel, k):
    """A game RelativeTransform (quaternion Rotation, Translation, Scale3D; cm) as a matrix in the psk /
    psa space, translation scaled by k."""
    t, r, sc = rel.get("Translation") or {}, rel.get("Rotation") or {}, rel.get("Scale3D") or {}
    m = Matrix.LocRotScale(Vector((t.get("X", 0.0), t.get("Y", 0.0), t.get("Z", 0.0))) * k,
                           Quaternion((r.get("W", 1.0), r.get("X", 0.0), r.get("Y", 0.0), r.get("Z", 0.0))),
                           Vector((sc.get("X", 1.0), sc.get("Y", 1.0), sc.get("Z", 1.0))))
    return _MIRROR @ m @ _MIRROR


def clear_props(body):
    """Remove the props an earlier animation import put on this body."""
    scene_coll = bpy.context.scene.collection
    for ob in list(body.children):
        if not ob.get("ft_anim_prop"):
            continue
        colls = list(ob.users_collection)
        for ch in list(ob.children_recursive):
            bpy.data.objects.remove(ch, do_unlink=True)
        bpy.data.objects.remove(ob, do_unlink=True)
        for c in colls:
            if c != scene_coll and not c.objects and not c.children and c.name in bpy.data.collections:
                bpy.data.collections.remove(c)


_json_cache = {}


def _cached(path, fn):
    """fn(parsed json) for a json file, cached by modification time; None if there's no such file."""
    try:
        key = (path, fn.__name__, os.path.getmtime(path))
    except OSError:
        return None
    if key not in _json_cache:
        try:
            with open(path, encoding="utf-8-sig") as fh:
                _json_cache[key] = fn(json.load(fh))
        except (OSError, ValueError):
            return None
    return _json_cache[key]


def _anim_classes(data):
    """Animation Blueprints (game paths) of a prop Blueprint's skeletal mesh components."""
    out = []
    for e in data if isinstance(data, list) else []:
        if e.get("Type") == "SkeletalMeshComponent":
            ac = ((e.get("Properties") or {}).get("AnimClass") or {}).get("ObjectPath")
            if ac and game_path(ac) not in out:
                out.append(game_path(ac))
    return out


def _sequences_in(data):
    """Every AnimSequence an animation Blueprint refers to (game paths), wherever in its data."""
    found = []

    def walk(v):
        if isinstance(v, dict):
            on = v.get("ObjectName")
            if isinstance(on, str) and on.startswith("AnimSequence'") and v.get("ObjectPath"):
                gp = game_path(v["ObjectPath"])
                if gp and gp not in found:
                    found.append(gp)
            for x in v.values():
                walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)

    walk(data)
    return found


def prop_animations(root, bp):
    """For an animated prop Blueprint (a skeletal mesh played by an animation Blueprint, like the laptops):
    ([.psa files exported], [game paths still to export]). Needs the Blueprint's json, then its animation
    Blueprint's json (Export Now writes both), then the sequences it plays."""
    files, missing = [], []
    for abp in _cached(os.path.join(root, *bp.split("/")) + ".json", _anim_classes) or []:
        seqs = _cached(os.path.join(root, *abp.split("/")) + ".json", _sequences_in)
        if seqs is None:
            missing.append(abp)
            continue
        for sq in seqs:
            f = os.path.join(root, *sq.split("/")) + ".psa"
            if os.path.isfile(f):
                files.append(f)
            else:
                missing.append(sq)
    return files, missing


def _animate_armatures(arms, files, start_frame, nframes, k, log):
    """Apply the prop's own animation to its armature(s): of the exported sequences whose bones fit, the one
    closest in length to the character's animation, starting when the prop appears."""
    cands = []
    for f in files:
        try:
            cands.append(read_animation(f))
        except (ValueError, OSError, struct.error) as e:
            log.warn(f"{os.path.basename(f)}: {e}")
    done = 0
    for arm in arms:
        bones = {b.name for b in arm.data.bones}
        fit = [c for c in cands if bones and len(bones & set(c[0])) >= max(1, len(bones) // 2)]
        if not fit:
            log.warn(f"No exported animation fits '{arm.name}' (bones: {', '.join(sorted(bones)[:6])}).")
            continue
        names, parents, rrot, rloc, seqs = min(fit, key=lambda c: abs(len(c[4][0]["frames"]) - nframes))
        seq = seqs[0]
        baked, _k = retarget(arm, names, parents, rrot, rloc, seq["frames"], None, k)
        _make_action(arm, seq["name"], baked, start_frame)
        log.info(f"{arm.name}: animated with {seq['name']} ({len(baked)} frames).")
        done += 1
    return done


def _hide_invisible(objs):
    """Parts the game gives M_Invisible (collision stand-ins) are left out of view and render."""
    for o in objs:
        if o.type == "MESH" and any(m is not None and "invisible" in m.name.lower() for m in o.data.materials):
            o.hide_viewport = True
            o.hide_render = True


def _launch(last, before, fps, force, k, throw):
    """Let go of a prop: it keeps the velocity (and spin) it had over its last two frames, plus the game's
    Force as an extra velocity (cm/s -> Blender units, Y mirrored) times the throw strength, and tumbles
    a little around the axis that is across the throw. A guess at the game's physics, not a copy."""
    loc, rot, _sca = last
    vel, spin = Vector((0.0, 0.0, 0.0)), Vector((0.0, 0.0, 0.0))
    if before is not None:
        vel = (loc - before[0]) * fps
        axis, ang = (rot @ before[1].inverted()).to_axis_angle()
        spin = axis * (ang * fps)
    f = Vector((force.get("X", 0.0), -force.get("Y", 0.0), force.get("Z", 0.0))) * (k * throw)
    vel = vel + f
    if f.length > 1e-9:
        tumble = f.cross(Vector((0.0, 0.0, 1.0)))
        if tumble.length > 1e-9:
            spin = spin + tumble.normalized() * (4.0 * min(throw, 1.0))
    if vel.length > 800.0 * k:                       # a fast hand must not fire it away
        vel = vel.normalized() * (800.0 * k)
    return {"loc": loc.copy(), "vel": vel, "rot": rot.copy(), "spin": spin}


def _step(st, dt, g, floor=None):
    """One frame of the fall: gravity, a bouncy floor at z = floor (the character's feet) if given."""
    n = 4
    h = dt / n
    for _ in range(n):
        st["vel"] = st["vel"] + g * h
        st["loc"] = st["loc"] + st["vel"] * h
        if floor is not None and st["loc"].z < floor:
            st["loc"].z = floor
            v = st["vel"]
            st["vel"] = Vector((v.x * 0.6, v.y * 0.6, -v.z * 0.3))
            st["spin"] = st["spin"] * 0.6
        ang = st["spin"].length * h
        if ang > 1e-9:
            st["rot"] = Quaternion(st["spin"].normalized(), ang) @ st["rot"]


def _import_props(context, body, plist, socks, k, nframes, fps, log):
    """Import each prop Blueprint (Objects tab importer) and key its holder empty for every frame:
    G (socket bone track, or identity) @ relative transform @ character scale; scale 0 while the notify
    isn't active. Returns how many props came in."""
    from . import importer, objects_tab, poses_tab
    root = poses_tab._root(context)
    unit = importer.import_scale() or 1.0
    throw = getattr(context.scene, "ft_anim_throw", 1.0)
    down = body.matrix_world.to_3x3().inverted() @ Vector((0.0, 0.0, -1.0))   # gravity in the body's space
    down = down.normalized() if down.length > 1e-9 else Vector((0.0, 0.0, -1.0))
    g = down * (980.0 * k)
    floor = 0.0 if abs(down.z + 1.0) < 1e-3 else None        # only with an upright character
    done = 0
    for p in plist:
        name = p["bp"].rsplit("/", 1)[-1]
        objs = objects_tab.import_object(context, {"id": p["bp"], "name": name, "path": p["bp"],
                                                   "category": "", "kind": ""}, log)
        if not objs:
            if os.path.isfile(os.path.join(root, *p["bp"].split("/")) + ".json"):
                log.info(f"{name}: no meshes (an effect?), skipped.")
            else:
                log.warn(f"{name} isn't exported: use Export Now for the props.")
            continue
        holder = objs[0]
        _hide_invisible(objs[1:])
        arms = [o for o in objs[1:] if o.type == "ARMATURE"]
        if arms:
            files, _missing = prop_animations(root, p["bp"])
            if files:
                _animate_armatures(arms, files, 1 + int(round(p["start"] * fps)), nframes, unit, log)
            else:
                log.warn(f"{name}: its own animation isn't exported (Export Now), it stays in its rest pose.")
        holder.parent = body
        holder.matrix_parent_inverse = Matrix.Identity(4)
        holder["ft_anim_prop"] = p["bp"]
        holder.rotation_mode = "QUATERNION"
        sock = socks.get(p["socket"]) if p["socket"] else None
        if p["socket"] and (not sock or len(sock) < nframes):
            log.warn(f"{name}: attach bone '{p['socket']}' isn't in the animation; it stays on the character.")
            sock = None
        scale_k = k if p["char_scale"] else unit
        rel = _ue_rel(p["rel"], scale_k)
        S = Matrix.Scale(k / unit if p["char_scale"] else 1.0, 4)
        start = p["start"]
        end = start + p["length"] if p["length"] is not None else float("inf")
        prev = None
        last = before = fall = None                   # last two frames on the bone, the fall once it's let go
        end_fall = end + p["fall_time"] if p["fall"] else None
        for i in range(nframes):
            t = i / fps
            m = (sock[i] if sock else Matrix.Identity(4)) @ rel @ S
            loc, rot, sca = m.decompose()
            if start - 1e-4 <= t <= end + 1e-4:
                before, last = last, (loc.copy(), rot.copy(), sca.copy())
            elif end_fall is not None and last is not None and t <= end_fall + 1e-4:
                if fall is None:
                    fall = _launch(last, before, fps, p["force"], k, throw)
                _step(fall, 1.0 / fps, g, floor)
                loc, rot, sca = fall["loc"], fall["rot"], last[2]
            else:
                sca = Vector((0.0, 0.0, 0.0))
            if prev is not None and prev.dot(rot) < 0.0:
                rot.negate()
            prev = rot.copy()
            holder.location, holder.rotation_quaternion, holder.scale = loc, rot, sca
            for prop in ("location", "rotation_quaternion", "scale"):
                holder.keyframe_insert(prop, frame=1 + i)
        done += 1
    return done


def retarget_weapon(arm, names, parents, rrot, rloc, frames, k, root=WEAPON_SOCKET):
    """Per frame {bone: (location, quaternion)} for a weapon's own armature (magazine, casings, belt bones ...):
    the bones it shares with the animation move relative to the weapon_root bone, because the weapon object
    itself already follows weapon_root. With Gr = the root bone's pose and Db / Dr = how far bone / root moved
    from rest, a bone's pose in the weapon's space is Gr0^-1 (Dr^-1 Db) Gr0 @ its rest matrix."""
    if root not in names:
        return []
    rrot = [Quaternion((q.w, q.x, -q.y, q.z)) for q in rrot]
    rloc = [Vector((v.x, -v.y, v.z)) for v in rloc]
    rest = posing._worlds(parents, rrot, rloc)
    idx = {n: i for i, n in enumerate(names)}
    ri = idx[root]
    if not [b for b in arm.data.bones if b.name in idx and b.name != root]:
        return []
    S, Si = Matrix.Scale(k, 4), Matrix.Scale(1.0 / k, 4)
    g0 = S @ rest[ri] @ Si
    g0_inv = g0.inverted()
    rest_inv = [m.inverted() for m in rest]
    order, rel = _bone_order(arm)
    out = []
    for krot, kloc in frames:
        pose = posing._worlds(parents, krot, kloc)
        dr_inv = (pose[ri] @ rest_inv[ri]).inverted()
        target, frame = {}, {}
        for b in order:
            base = (target[b.parent.name] @ rel[b.name]) if b.parent else b.matrix_local
            i = idx.get(b.name)
            if i is None or b.name == root:
                target[b.name] = base
                continue
            m = g0_inv @ (S @ (dr_inv @ (pose[i] @ rest_inv[i])) @ Si) @ g0 @ b.matrix_local
            target[b.name] = m
            basis = base.inverted() @ m
            frame[b.name] = (basis.to_translation(), basis.to_quaternion())
        out.append(frame)
    return out


def _weapon_objects(context, body):
    """Top objects of the weapons to move with the animation: the ones in the character's hand and the
    selected ones (weapon parts are stamped ft_weapon by the Weapons tab)."""
    tops = [o for objs in posing.attached_weapons(body).values() for o in objs]
    for o in context.selected_objects:
        if o.get("ft_weapon"):
            while o.parent is not None and o.parent.get("ft_weapon"):
                o = o.parent
            if o not in tops:
                tops.append(o)
    return tops


def _animate_weapon(body, tops, track, nframes, anim=None, log=None):
    """Key each weapon (parented to the body object) to the weapon_root track, as the Posing tab places it
    for one frame: the bone's matrix, translation scaled to the body, no scale. anim = (names, parents,
    rrot, rloc, frames, scale): the weapon's own armature then also gets the bones it shares with the
    animation (magazine, belt bones with the casings ...)."""
    for o in tops:
        mw = o.matrix_world.copy()
        if o.animation_data:
            o.animation_data_clear()
        o.parent = body
        o.parent_type = "OBJECT"
        o.matrix_parent_inverse = Matrix.Identity(4)
        o.rotation_mode = "QUATERNION"
        o["ft_anim_weapon"] = True
        prev = None
        for i in range(nframes):
            loc, rot, _sca = track[i].decompose()
            if prev is not None and prev.dot(rot) < 0.0:
                rot.negate()
            prev = rot.copy()
            o.location, o.rotation_quaternion, o.scale = loc, rot, Vector((1.0, 1.0, 1.0))
            for prop in ("location", "rotation_quaternion", "scale"):
                o.keyframe_insert(prop, frame=1 + i)
        if anim is not None and o.type == "ARMATURE":
            names, parents, rrot, rloc, frames, k = anim
            baked = retarget_weapon(o, names, parents, rrot, rloc, frames, k)
            if baked:
                _make_action(o, o.name, baked, 1, reuse=True)
                if log is not None:
                    log.info(f"{o.name}: bones moved with the animation: {', '.join(sorted(baked[0]))}.")
            elif log is not None:
                log.info(f"{o.name}: no bones in common with the animation besides weapon_root.")


# ─────────────────────────────────────────────────────────────────────────────
# Import
# ─────────────────────────────────────────────────────────────────────────────

def import_psa(context, body, path, set_scene=True, props=True, weapon=True, log=None):
    """Import every sequence of the .psa as an action on the body (the first one is assigned) and, with
    props, the props its .json says the game spawns, and with weapon, the held / selected weapon moved
    with the weapon_root bone. Returns {"made": [(action, frames, fps)], "props": number of props
    imported, "weapons": number of weapons moved, "log"}."""
    names, parents, rrot, rloc, seqs = read_animation(path)
    if not seqs or not seqs[0]["frames"]:
        raise ValueError("The animation has no frames")
    log = log if log is not None else Log()
    plist = read_props(os.path.splitext(path)[0] + ".json") if props else []
    socks = {p["socket"]: [] for p in plist if p["socket"]}
    wtops = _weapon_objects(context, body) if weapon else []
    if wtops:
        socks.setdefault(WEAPON_SOCKET, [])
    for pb in body.pose.bones:
        pb.matrix_basis = Matrix.Identity(4)
    first_assigned, made, k0 = None, [], 1.0
    for s in seqs:
        if not s["frames"]:
            continue
        baked, k = retarget(body, names, parents, rrot, rloc, s["frames"], socks if not made else None)
        if not made:
            k0 = k
        act = _make_action(body, s["name"], baked, 1)
        made.append((act, len(baked), s["fps"]))
        if first_assigned is None:
            first_assigned = act
        else:
            act.use_fake_user = True                  # keep the others until the user assigns them
            body.animation_data.action = first_assigned
    body.animation_data.action = first_assigned
    for key in (posing.POSE_PROP, posing.WEAPON_PROP):
        if key in body:                               # the single-frame pose is gone: don't reapply it
            del body[key]
    if set_scene:
        _, nframes, fps = made[0]
        context.scene.render.fps = int(round(fps))
        context.scene.render.fps_base = 1.0
        context.scene.frame_start = 1
        context.scene.frame_end = nframes
        context.scene.frame_set(1)
    nweap = 0
    if wtops:
        _, nframes, _fps = made[0]
        track = socks.get(WEAPON_SOCKET) or []
        if len(track) >= nframes:
            from . import importer
            parts = getattr(context.scene, "ft_anim_weapon_parts", True)
            _animate_weapon(body, wtops, track, nframes,
                            (names, parents, rrot, rloc, seqs[0]["frames"], importer.import_scale() or 1.0)
                            if parts else None, log)
            nweap = len(wtops)
        else:
            log.warn(f"The animation has no '{WEAPON_SOCKET}' bone: the weapon stays where it is.")
    n = 0
    if props:
        clear_props(body)
        if plist:
            _, nframes, fps = made[0]
            n = _import_props(context, body, plist, socks, k0, nframes, fps or 30.0, log)
    return {"made": made, "props": n, "weapons": nweap, "log": log}


# ─────────────────────────────────────────────────────────────────────────────
# Paths
# ─────────────────────────────────────────────────────────────────────────────

def game_path(text):
    """What the user typed or pasted -> game path as the exporter and the Exports folder use it
    ("Discovery/Content/..." without extension), or "" for nothing / a file system path.
    Accepts FModel's Copy Path forms (/Game/Discovery/X/Y.Y), the Exports-relative form, a trailing
    .uasset / .psa / .json, and backslashes."""
    t = text.strip().strip('"').replace("\\", "/")
    if not t or re.match(r"^[A-Za-z]:/", t) or t.startswith("//"):
        return ""
    t = t.split(".")[0].strip("/")
    if t.startswith("Game/"):
        t = "Discovery/Content/" + t[len("Game/"):]
    return t


def psa_file(root, text):
    """The .psa to import for what the user typed: an absolute .psa path as it is, else the exported file
    in the Exports folder ("" if there's neither)."""
    t = text.strip().strip('"')
    if re.match(r"^([A-Za-z]:[\\/]|\\\\)", t) and t.lower().endswith(".psa"):
        return t
    gp = game_path(t)
    return os.path.join(root, *gp.split("/")) + ".psa" if root and gp else ""


# ─────────────────────────────────────────────────────────────────────────────
# Operators / UI
# ─────────────────────────────────────────────────────────────────────────────

def _run(op, context, path, set_scene, props=True, weapon=True):
    body, rig = posing.find_target(context)
    if body is None:
        op.report({"ERROR"}, "Select a character first: its body, head or clothing")
        return {"CANCELLED"}
    if rig is not None:
        op.report({"ERROR"}, "This character is driven by an Auto-Rig Pro rig; animation import "
                             "only supports the game rig")
        return {"CANCELLED"}
    if not path or not os.path.isfile(path):
        op.report({"ERROR"}, "This animation isn't exported yet: use Export Now")
        return {"CANCELLED"}
    if context.mode != "OBJECT":
        bpy.ops.object.mode_set(mode="OBJECT")
    try:
        res = import_psa(context, body, path, set_scene, props, weapon)
    except (ValueError, OSError, struct.error) as e:
        op.report({"ERROR"}, str(e))
        return {"CANCELLED"}
    made, log = res["made"], res["log"]
    act, n, fps = made[0]
    extra = f" (+{len(made) - 1} more actions, fake-user)" if len(made) > 1 else ""
    msg = f"'{act.name}': {n} frames at {fps:g} fps on '{body.name}'{extra}"
    if res["props"]:
        msg += f"; {res['props']} prop(s)"
    if res["weapons"]:
        msg += f"; weapon follows"
    if log.lines:
        from . import importer
        importer.write_log(log)                       # prop import details -> Show Log
    if log.warnings:
        first = next(l for l in log.lines if l.startswith("WARNING: "))[len("WARNING: "):]
        op.report({"WARNING"}, f"{msg}. {log.warnings} warning(s), first: {first} (Show Log for all)")
    else:
        op.report({"INFO"}, msg)
    return {"FINISHED"}


class FT_OT_anim_import(bpy.types.Operator):
    """Import the animation named in the Path box (a game path, or a .psa file) as keyframes on the
    selected character's game rig"""
    bl_idname = "finals_texturer.anim_import"
    bl_label = "Import Animation"
    bl_options = {"REGISTER", "UNDO"}

    set_scene: BoolProperty(name="Set Scene Frame Rate And Range", default=True,
                            description="Use the animation's frame rate and length for the scene")

    def execute(self, context):
        from . import poses_tab
        f = psa_file(poses_tab._root(context), context.scene.ft_anim_path)
        return _run(self, context, f, self.set_scene, context.scene.ft_anim_props, context.scene.ft_anim_weapon)


class FT_OT_anim_browse(bpy.types.Operator):
    """Pick a .psa file from disk (e.g. one saved with FModel) and import it as keyframes on the selected
    character's game rig"""
    bl_idname = "finals_texturer.anim_browse"
    bl_label = "Browse .psa"
    bl_options = {"REGISTER", "UNDO"}

    filepath: StringProperty(subtype="FILE_PATH")
    filter_glob: StringProperty(default="*.psa", options={"HIDDEN"})
    set_scene: BoolProperty(name="Set Scene Frame Rate And Range", default=True,
                            description="Use the animation's frame rate and length for the scene")

    def invoke(self, context, event):
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

    import_props: BoolProperty(name="Import Props", default=True,
                                description="Import the props the game spawns with this animation (needs its .json next to the .psa)")

    def execute(self, context):
        return _run(self, context, self.filepath, self.set_scene, self.import_props, context.scene.ft_anim_weapon)


# ─────────────────────────────────────────────────────────────────────────────
# Animation list (data/animations.json, built by dev_tools/build_animations.py)
# ─────────────────────────────────────────────────────────────────────────────

ROOT = "Discovery/Content/Discovery/Animation/AnimationDatabase"
MAX_RESULTS = 300
_FILE = os.path.join(os.path.dirname(__file__), "data", "animations.json")
_cat = {"view": None}
_items_cache = {}
_items_keep = []


def catalog():
    """{folder: [(name, label)]}; label = name without the words every animation of the folder starts with.
    Empty when data/animations.json isn't there."""
    if _cat["view"] is None:
        view = {}
        try:
            with open(_FILE, encoding="utf-8") as fh:
                data = json.load(fh)
            for folder, stems in data.get("folders", {}).items():
                cut = 0
                if len(stems) > 1:
                    cut = os.path.commonprefix(stems).rfind("_") + 1
                view[folder] = [(s, s[cut:] or s) for s in stems]
        except (OSError, ValueError, AttributeError):
            pass
        _cat["view"] = view
    return _cat["view"]


def clear_cache():
    _cat["view"] = None
    _items_cache.clear()


def _rel(folder, name):
    return name if folder == "." else f"{folder}/{name}"


def _keep(items):
    _items_keep.append(items)
    del _items_keep[:-16]                     # Blender needs the strings alive while the menu is open
    return items


def _folder_items(self, context):
    items = _items_cache.get("folders")
    if items is None:
        items = [(f, f"{f if f != '.' else '(top level)'} ({len(v)})", "", "FILE_FOLDER", i)
                 for i, (f, v) in enumerate(sorted(catalog().items()))]
        items = _keep(items or [("NONE", "No animation list", "", "ERROR", 0)])
        _items_cache["folders"] = items
    return items


def _anim_items(self, context):
    sc = (context or bpy.context).scene
    q = sc.ft_anim_search.strip().lower()
    folder = sc.ft_anim_folder
    key = (q, "" if q else folder)
    hit = _items_cache.get(key)
    if hit is not None:
        return hit
    items = []
    if q:                                      # search over every folder; description = its folder
        terms = q.split()
        for f, entries in sorted(catalog().items()):
            for name, _label in entries:
                if all(t in f"{f} {name}".lower() for t in terms):
                    items.append((_rel(f, name), name, f, "ACTION", len(items)))
                    if len(items) >= MAX_RESULTS:
                        break
            if len(items) >= MAX_RESULTS:
                break
    else:
        items = [(_rel(folder, name), label, name, "ACTION", i)
                 for i, (name, label) in enumerate(catalog().get(folder, []))]
    items = _keep(items or [("NONE", "No animations", "", "ERROR", 0)])
    if len(_items_cache) > 40:
        _items_cache.clear()
    _items_cache[key] = items
    return items


def _first(context):
    """Select the first animation of the current list (after the category or search changed)."""
    try:
        context.scene.ft_anim = _anim_items(None, context)[0][0]
    except (TypeError, IndexError):
        pass


def _on_folder(self, context):
    _first(context)


def _on_search(self, context):
    _first(context)


def _on_anim(self, context):
    a = context.scene.ft_anim
    if a and a != "NONE":
        context.scene.ft_anim_path = f"{ROOT}/{a}"


# ─────────────────────────────────────────────────────────────────────────────
# Panel
# ─────────────────────────────────────────────────────────────────────────────

def draw(layout, context):
    from . import poses_tab, ui
    sc = context.scene
    root = poses_tab._root(context)
    box = layout.box()
    box.label(text="Animation", icon="ACTION")
    if catalog():
        box.prop(sc, "ft_anim_search", text="", icon="VIEWZOOM")
        col = box.column(align=True)
        if not sc.ft_anim_search.strip():
            col.prop(sc, "ft_anim_folder", text="Category")
        col.prop(sc, "ft_anim", text="Animation")
    box.prop(sc, "ft_anim_path", text="Path")
    gp = game_path(sc.ft_anim_path)
    f = psa_file(root, sc.ft_anim_path)
    if gp and root:
        ok = os.path.isfile(f)
        ui.draw_status(box, 2 if ok else 0, "Exported" if ok else "Animation not exported",
                       export=[gp + ".uasset"], what=gp.rsplit("/", 1)[-1])
        if not ok:
            from . import exporter
            st = exporter.check() if exporter.bundled() else {}
            if st.get("ok") and st.get("natives") is False:
                box.label(text="Animations need FModel to have run once (CUE4Parse-Natives)", icon="INFO")
    elif not gp and not f:
        box.label(text="Pick an animation, or paste a game path / .psa file path", icon="INFO")
    plist = read_props(os.path.splitext(f)[0] + ".json") if f and os.path.isfile(f) else []
    if plist:
        box.prop(sc, "ft_anim_props", text=f"Import Props ({len(plist)} in this animation)")
        missing = set()
        for bp in {p["bp"] for p in plist} if root else ():
            if not os.path.isfile(os.path.join(root, *bp.split("/")) + ".json"):
                missing.add(bp)
            else:
                missing.update(prop_animations(root, bp)[1])        # animated props: their animation too
        missing = sorted(missing)
        if sc.ft_anim_props and any(p["fall"] for p in plist):
            box.prop(sc, "ft_anim_throw")
        if sc.ft_anim_props and missing:
            ui.draw_status(box, 0, f"{len(missing)} prop file(s) not exported", export=[m + ".uasset" for m in missing],
                           what="emote props")
    box.prop(sc, "ft_anim_weapon")
    if sc.ft_anim_weapon:
        box.prop(sc, "ft_anim_weapon_parts")
    row = box.row(align=True)
    row.scale_y = 1.2
    row.operator(FT_OT_anim_import.bl_idname, icon="IMPORT")
    row.operator(FT_OT_anim_browse.bl_idname, icon="FILEBROWSER")


CLASSES = (FT_OT_anim_import, FT_OT_anim_browse)


def register_props():
    bpy.types.Scene.ft_anim_path = StringProperty(
        name="Animation Path",
        description="Game path of an animation (FModel: right-click > Copy Path > Path to Clipboard), or the "
                    "path of a .psa file. Picking from the list fills it in. Export Now fetches it into the "
                    "Exports folder")
    bpy.types.Scene.ft_anim_props = BoolProperty(
        name="Import Props", default=True,
        description="Also import the props the game spawns with the animation (a chair, a computer, a drink ...) "
                    "and animate them with it")
    bpy.types.Scene.ft_anim_throw = FloatProperty(
        name="Throw Strength", default=1.0, min=0.0, soft_max=3.0,
        description="Props the game lets go and simulates at the end (a thrown mouse or drink) fall in an arc: "
                    "they keep the hand's speed and get the game's force times this. 0 = just drop")
    bpy.types.Scene.ft_anim_weapon_parts = BoolProperty(
        name="Move Weapon Parts (magazine, casings)", default=True,
        description="Also move the weapon's own bones the animation shares (magazine, belt / casing bones) "
                    "relative to the weapon. Off = the gun moves as one piece")
    bpy.types.Scene.ft_anim_weapon = BoolProperty(
        name="Weapon Follows Animation", default=True,
        description="Move the weapon in the character's hand, or the selected weapon (Weapons tab), with the "
                    "animation's weapon_root bone")
    bpy.types.Scene.ft_anim_search = StringProperty(
        name="Search Animations", options={"TEXTEDIT_UPDATE"}, update=_on_search,
        description="Words in the animation's name or folder (e.g. 'emote voila', 'loco rifle'); empty = "
                    "browse by category")
    bpy.types.Scene.ft_anim_folder = EnumProperty(
        name="Category", items=_folder_items, update=_on_folder,
        description="Folder under Animation/AnimationDatabase")
    bpy.types.Scene.ft_anim = EnumProperty(
        name="Animation", items=_anim_items, update=_on_anim,
        description="Pick one, then Export Now (if it isn't exported yet) and Import Animation")


def unregister_props():
    del bpy.types.Scene.ft_anim
    del bpy.types.Scene.ft_anim_folder
    del bpy.types.Scene.ft_anim_search
    del bpy.types.Scene.ft_anim_weapon
    del bpy.types.Scene.ft_anim_weapon_parts
    del bpy.types.Scene.ft_anim_throw
    del bpy.types.Scene.ft_anim_props
    del bpy.types.Scene.ft_anim_path
