"""Cel-shaded (anime) character shaders: M_Charachter_CelShaded (sic) for body, head, teeth and hair,
M_Character_CelShaded_Eye for the eyes. (The eyeshell master, M_Character_CelShadedEyes, is a translucent
shadow shell and is left invisible, see defaults.py.)

Both masters are cooked without their node graphs, so these builders come from the parameters of their
instances and from the game's store image of the face, not from the compiled shader (SHADER_PIPELINE.md
describes how to get that). They are approximations:

CEL: colour = BaseColorTexture / BaseColor (the face texture is BaseColor-pink with eye holes and blush: it is
detail around 1), x the cel ramp (LightingGradientTexture is a vertical ramp: cream when lit, a thin peach
strip, salmon in shade; sampled with a half-Lambert factor from a fixed light direction) x LightColor. The light direction
is exposed in the Parameters frame (the game lights its frontend scene from the character's top left).
It is shown mostly emissive (EmissiveMixFrontEnd, 0.9), so it looks the same under any Blender lighting and
in Cycles as well as EEVEE. The outline is cel_outline.py. Not built: ShadowColor and the spawn dissolve.

CEL_EYE: the instance has no textures (the iris is inside the master), so the eye is drawn procedurally:
white sclera, an amber iris disc around UV (0.5, 0.5) with a dark pupil, rim and a lighter lower half, tinted by
IrisHueTint (what the Eyes body cosmetics set), a white highlight at FakeHighlightPosition when
bFakeHighligt is on. The iris size and UV centre are guesses: change IRIS_RADIUS.
"""

import re

from ..ue_assets import asset_name
from .common import _alpha_is_empty, _col

LIGHT_DIR = (0.45, -0.65, 0.6)        # towards the light in Blender's world: the character faces -Y, light from its top left (+X)
IRIS_RADIUS = 0.2                     # iris disc radius in eye UV units (guess)
IRIS_BASE = (0.80, 0.50, 0.10, 1.0)   # amber iris, before IrisHueTint (procedural iris)
IRIS_TEX_TINT = (1.0, 0.72, 0.28, 1.0)  # the face's eye texture is sepia / cream; the game shows it golden
SCLERA = (0.82, 0.82, 0.85, 1.0)


def _light_factor(ctx):
    """0 (dark side) .. 1 (lit) from a fixed light direction; the three parts are editable nodes."""
    nb = ctx.nb
    prev = ctx.section("Cel lighting")
    d = [ctx.param_value(f"Light direction {a}", v) for a, v in zip("XYZ", LIGHT_DIR)]
    ldir = nb.vmath("NORMALIZE", nb.combine(*d), label="Light direction")
    normal = nb.node("ShaderNodeNewGeometry").outputs["Normal"]
    ndl = nb.vmath("DOT_PRODUCT", normal, ldir, label="N . L")
    half = nb.math("ADD", nb.mul(ndl, 0.5), 0.5, label="Half-Lambert")
    fac = nb.math("ADD", half, ctx.param_value("Light bias (+ = less shadow)", 0.0), clamp=True,
                  label="Light (0 dark .. 1 lit)")
    ctx.section(prev)
    return fac


def _ramp(ctx, path, fac):
    """The vertical cel ramp at height fac (1 = top = lit). Colour socket, or None if it isn't exported."""
    t = ctx.tex(path, data=False, label="Cel ramp (LightingGradientTexture)",
                vector=ctx.nb.combine(0.5, fac, 0.0), extension="EXTEND")
    return t.outputs["Color"] if t is not None else None


def build_cel(ctx):
    p, nb = ctx.p, ctx.nb
    bsdf = ctx.bsdf()
    tint = ctx.param_color("BaseColor", _col(p.v("BaseColor", (1, 1, 1, 1))))
    color, alpha = tint, None
    t = ctx.tex(p.t("BaseColorTexture"), data=False, label="BaseColorTexture")
    if t is not None:
        if p.sw("bUseBaseColorTexture"):
            # the face texture is BaseColor-pink with black eye holes and blush: detail around 1, not a colour
            color = nb.mix(t.outputs["Color"], tint, 1.0, "DIVIDE", label="Texture / BaseColor")
        else:
            color = nb.mix(t.outputs["Color"], tint, 1.0, "MULTIPLY", label="Texture x BaseColor")
        if p.s("bUseHandMask", 0.0) > 0.5:
            # The body's UVs have the arms and hands in the tile U 1..2, but the texture only paints the torso
            # and legs (its black patches are the underwear, collar...): there the repeated texture put black
            # patches on the arms. No texture on that tile = plain skin.
            u = nb.separate(ctx.uv(), label="UV")[0]
            hands = nb.math("GREATER_THAN", u, 1.0, label="Arms/hands tile (U > 1)")
            use_tex = ctx.param_value("Arms/hands use the texture (0/1)", 0.0)
            hands = nb.mul(hands, nb.sub(1.0, use_tex), clamp=True)
            color = nb.mix(color, (1.0, 1.0, 1.0, 1.0), hands, label="Arms/hands: plain skin (bUseHandMask)")
        if p.blend_mode in ("BLEND_Masked", "BLEND_Translucent") and not _alpha_is_empty(t.image):
            alpha = t.outputs["Alpha"]
    fac = _light_factor(ctx)
    gpath = p.t("LightingGradientTexture")
    ramp = _ramp(ctx, gpath, fac) if gpath else None
    if ramp is None:                    # ramp texture not exported: two soft steps
        step = nb.map_range(fac, 0.35, 0.55, 0.72, 1.0, mode="SMOOTHSTEP", label="Cel steps (no ramp texture)")
        ramp = nb.combine(step, step, step)
    light = ctx.param_color("LightColor", _col(p.v("LightColor", (1, 1, 1, 1))))
    shade = nb.mix(ramp, light, 1.0, "MULTIPLY", label="x LightColor")
    toon = nb.mix(color, shade, 1.0, "MULTIPLY", label="Colour x cel lighting")
    bright = ctx.param_value("Brightness", 1.08)
    toon = nb.mix(toon, nb.combine(bright, bright, bright), 1.0, "MULTIPLY", label="x Brightness")
    emit = max(0.0, min(1.0, p.s("EmissiveMixFrontEnd", 0.9)))
    nb.feed(bsdf.inputs["Base Color"], nb.mix(toon, (1.0 - emit,) * 3 + (1.0,), 1.0, "MULTIPLY",
                                              label="Lit share"))
    nb.feed(bsdf.inputs["Emission Color"], toon)
    nb.feed(bsdf.inputs["Emission Strength"], emit)
    nb.feed(bsdf.inputs["Roughness"], 1.0)
    nb.feed(bsdf.inputs["Specular IOR Level"], 0.0)
    if alpha is not None:
        nb.feed(bsdf.inputs["Alpha"], alpha)
    if t is not None and p.sw("bUseBaseColorTexture"):         # skin: gets the outline (cel_outline.py)
        ctx.mat["ft_cel_outline"] = [float(c) for c in _col(p.v("OutlineColor", (0.25, 0.19, 0.19, 1.0)))]
    ctx.log.info("  Cel-shaded: toon ramp from LightingGradientTexture, fixed light direction (see "
                 "'Cel lighting').")
    ctx.finish(two_sided=bool(p.two_sided))


def _saturated(v, power=4.0):
    """A tint pushed to a vivid colour of the same hue (the game's red eyes are crimson, not the dusky
    IrisHueTint itself), brightest channel 1."""
    r = [max(c, 1e-4) ** power for c in v[:3]]
    m = max(r)
    return tuple(c / m for c in r) + (1.0,)


def _eye_texture(ctx):
    """Object path of the face's eye texture (T_Face_NN_Eye_Base_C): an eye texture among the parameters,
    else the one named after the face in the material's name."""
    for path in ctx.p.textures.values():
        if path and "eye" in asset_name(path).lower():
            return path
    m = re.search(r"(Face_\d+)", ctx.p.name or "")
    if m:
        f = m.group(1)
        return f"/Game/Discovery/Characters/Heads/{f}/Base/Textures/T_{f}_Eye_Base_C.T_{f}_Eye_Base_C"
    return ""


def build_cel_eye(ctx):
    p, nb = ctx.p, ctx.nb
    bsdf = ctx.bsdf()
    radius = max(p.s("IrisUVRadius", IRIS_RADIUS), 0.01)
    uv = ctx.uv()
    centred = nb.vmath("SUBTRACT", uv, (0.5, 0.5, 0.0), label="UV around centre")
    dist = nb.vmath("LENGTH", centred, label="Distance from centre")
    rel = nb.math("DIVIDE", dist, radius, label="0 centre .. 1 iris edge")
    iris_mask = nb.map_range(rel, 0.92, 1.0, 1.0, 0.0, mode="SMOOTHSTEP", label="Iris disc")

    tint = ctx.param_color("IrisHueTint", _col(p.v("IrisHueTint", (1, 1, 1, 1))))
    iris_uv = nb.vmath("ADD", nb.vmath("SCALE", centred, scale=0.5 / radius), (0.5, 0.5, 0.0), label="Iris UV")
    tex = ctx.tex(_eye_texture(ctx), data=False, label="Eye texture", vector=iris_uv, extension="EXTEND")
    if tex is not None:
        # the face's own iris (pupil, dotted arc, cream lower half)
        tv = p.v("IrisHueTint", (1, 1, 1, 1))
        sat = (max(tv[:3]) - min(tv[:3])) / max(max(tv[:3]), 1e-4)
        if sat >= 0.35:
            # a colour cosmetic (red, blue ...): the texture's light and dark in the vivid tint colour
            grey = nb.node("ShaderNodeRGBToBW", "Eye texture luminance")
            nb.feed(grey.inputs[0], tex.outputs["Color"])
            g = grey.outputs[0]
            vivid = ctx.param_color("Iris colour (IrisHueTint, vivid)", _col(tuple(c * 1.4 for c in _saturated(tv)[:3]) + (1.0,)))
            iris_c = nb.mix(nb.combine(g, g, g), vivid, 1.0, "MULTIPLY", label="Luminance x vivid tint")
        else:
            iris = nb.mix(tex.outputs["Color"], IRIS_TEX_TINT, 1.0, "MULTIPLY", label="Eye texture x gold")
            iris_c = nb.mix(iris, tint, 1.0, "MULTIPLY", label="x IrisHueTint")
        ctx.log.info("  Cel eye: iris from the face's eye texture.")
    else:
        iris = nb.mix(IRIS_BASE, tint, 1.0, "MULTIPLY", label="Iris x IrisHueTint")
        core = nb.map_range(rel, 0.0, 0.8, 0.35, 1.0, mode="SMOOTHSTEP", label="Darker centre")
        low = nb.map_range(nb.separate(centred)[1], radius, -radius, 0.0, 1.0, label="Lighter lower half")
        bright = nb.math("ADD", core, nb.mul(low, 0.5), label="Iris brightness")
        iris_c = nb.mix(iris, nb.combine(bright, bright, bright), 1.0, "MULTIPLY", label="Iris shading")
        rim = nb.map_range(rel, 0.78, 1.0, 0.0, 0.7, mode="SMOOTHSTEP", label="Rim")
        iris_c = nb.mix(iris_c, (0.03, 0.02, 0.01, 1.0), rim, label="Dark rim")
        pupil = nb.map_range(rel, 0.30, 0.38, 1.0, 0.0, mode="SMOOTHSTEP", label="Pupil")
        iris_c = nb.mix(iris_c, (0.01, 0.008, 0.005, 1.0), pupil, label="Pupil")
    color = nb.mix(SCLERA, iris_c, iris_mask, label="Sclera / iris")

    if p.sw("bFakeHighligt"):
        # in game a soft white glow at the bottom centre of the iris (the eyeshell material draws it; its x
        # differs per eye in the game, so only the height is taken from FakeHighlightPosition)
        hy = p.v("FakeHighlightPosition", (0.0, -0.43, 0.0, 1.0))[1]
        spot_uv = nb.vmath("SUBTRACT", uv, (0.5, 0.5 + hy * radius * 1.5, 0.0), label="UV around highlight")
        spot = nb.map_range(nb.vmath("LENGTH", spot_uv), radius * 0.16, radius * 0.30, 1.0, 0.0,
                            mode="SMOOTHSTEP", label="Highlight")
        color = nb.mix(color, (2.5, 2.5, 2.5, 1.0), spot, label="Fake highlight")

    glow = p.s("IrisEmissiveIntensity", 1.0)          # glowing lenses (eye cosmetics)
    emission = color
    if glow > 1.0:
        boosted = nb.mix(color, (glow, glow, glow, 1.0), 1.0, "MULTIPLY", label="Iris glow")
        emission = nb.mix(color, boosted, iris_mask, label="Glow in the iris only")
    emit = 0.8
    nb.feed(bsdf.inputs["Base Color"], nb.mix(color, (1.0 - emit,) * 3 + (1.0,), 1.0, "MULTIPLY",
                                              label="Lit share"))
    nb.feed(bsdf.inputs["Emission Color"], emission)
    nb.feed(bsdf.inputs["Emission Strength"], emit)
    nb.feed(bsdf.inputs["Roughness"], 0.3)
    nb.feed(bsdf.inputs["Specular IOR Level"], 0.0)
    if tex is None:
        ctx.log.info("  Cel eye: procedural iris (the face's eye texture isn't exported); IrisHueTint applies, "
                     "iris size / centre are guesses.")
    ctx.finish(two_sided=False)
