"""Outline for cel-shaded characters: the game draws OutlineColor as a separate pass around the skin; here it
is the usual inverted hull: a Solidify modifier (flipped normals, pushed outwards) on the skin faces only,
shown with a backface-culled emission material.

Called at the end of importer.apply_to_object. Only materials the cel builder marked ("ft_cel_outline" = the
outline colour: the skin slots, not eyes, hair or teeth) get one. It makes a vertex group "FT Outline", one
extra material slot and a modifier "FT Outline": change the thickness in the modifier, the colour in the
"FT Cel Outline" material, or delete the modifier to switch it off.
"""

import bpy

MOD = "FT Outline"
GROUP = "FT Outline"
THICKNESS_CM = 0.4          # game cm; the modifier's Thickness shows it in Blender units


def _material(color):
    key = "FT Cel Outline " + "".join(f"{int(max(0.0, min(1.0, c)) * 255):02X}" for c in color[:3])
    mat = bpy.data.materials.get(key)
    if mat is None:
        mat = bpy.data.materials.new(key)
        mat.use_nodes = True
        nodes, links = mat.node_tree.nodes, mat.node_tree.links
        nodes.clear()
        em = nodes.new("ShaderNodeEmission")
        em.inputs["Color"].default_value = (color[0], color[1], color[2], 1.0)
        out = nodes.new("ShaderNodeOutputMaterial")
        links.new(em.outputs["Emission"], out.inputs["Surface"])
        mat.use_backface_culling = True
        mat["ft_outline_material"] = True
    return mat


def remove(obj):
    m = obj.modifiers.get(MOD)
    if m is not None:
        obj.modifiers.remove(m)
    g = obj.vertex_groups.get(GROUP)
    if g is not None:
        obj.vertex_groups.remove(g)


def apply(obj, log, cm_per_unit=100.0):
    """Give the object's cel skin faces an outline (or take it away if it has none)."""
    if obj.type != "MESH":
        return
    skin = {i: list(s.material["ft_cel_outline"]) for i, s in enumerate(obj.material_slots)
            if s.material and "ft_cel_outline" in s.material}
    if not skin:
        remove(obj)
        return
    color = next(iter(skin.values()))
    mat = _material(color)
    slots = [s.material for s in obj.material_slots]
    if mat in slots:
        idx = slots.index(mat)
    else:
        obj.data.materials.append(mat)
        idx = len(obj.data.materials) - 1
    verts = {v for poly in obj.data.polygons if poly.material_index in skin for v in poly.vertices}
    g = obj.vertex_groups.get(GROUP) or obj.vertex_groups.new(name=GROUP)
    g.remove(range(len(obj.data.vertices)))
    g.add(sorted(verts), 1.0, "REPLACE")
    mod = obj.modifiers.get(MOD) or obj.modifiers.new(MOD, "SOLIDIFY")
    mod.thickness = THICKNESS_CM / max(cm_per_unit, 1e-6)
    mod.offset = 1.0
    mod.use_flip_normals = True
    mod.use_rim = False
    mod.vertex_group = GROUP
    mod.material_offset = idx          # every shell face gets an index past the last slot: the outline material
    log.info(f"{obj.name}: outline on {len(skin)} skin slot(s) (modifier '{MOD}').")
