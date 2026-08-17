"""
Apply row "params" to StaticMeshActor or Component HDA (Public API wrapper in UE).

ref: https://www.sidefx.com/docs/houdini/unreal/apihda.html
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Tuple

import unreal

_DBL_QUOTE = re.compile(r'""')

_NAMED_COLORS = {
    "gray": (0.55, 0.55, 0.55),
    "grey": (0.55, 0.55, 0.55),
    "yellow": (0.95, 0.85, 0.15),
    "green": (0.25, 0.75, 0.3),
    "red": (0.9, 0.2, 0.15),
    "blue": (0.2, 0.4, 0.95),
    "white": (0.95, 0.95, 0.95),
    "black": (0.05, 0.05, 0.05),
}

_BASIC_SHAPE_MAT = "/Engine/BasicShapes/BasicShapeMaterial"
_BASIC_SHAPE_MAT_SEC = "/Engine/EngineMaterials/DefaultMaterial"

# Store the wrapper corresponding to Component HDA in a global Python variable so that it isn't garbage collected.
# This Public API wrapper for Houdini does not automatically guarantee that Python references will remain stable.
_g_component_wrappers: Dict[str, Any] = {}

def parse_params(raw: Any) -> Dict[str, Any]:
    if raw is None:
        return {}
    text = str(raw).strip()
    if not text or text in ("None", "null", '""'):
        return {}
    if '""' in text:
        text = _DBL_QUOTE.sub('"', text)
    if text.startswith('"') and text.endswith('"'):
        text = text[1:-1]
        text = _DBL_QUOTE.sub('"', text)
    try:
        data = json.loads(text)
    except Exception as exc:
        unreal.log_warning(f"[euw_recook] params JSON parse failed: {text!r} ({exc})")
        return {}
    return data if isinstance(data, dict) else {}

def normalize_color(color: Any):
    """
    Artist may use "red", [255,0,0], [1.0,1.0,0] in params for color.
    
    """
    if color is None:
        return None
    if isinstance(color, str):
        return _NAMED_COLORS.get(color.strip().lower())
    if isinstance(color, (list, tuple)) and len(color) >= 3:
        try:
            r, g, b = float(color[0]), float(color[1]), float(color[2])
            if max(r, g, b) > 1.5:
                r, g, b = r / 255.0, g / 255.0, b / 255.0
            return (max(0.0, min(1.0, r)), max(0.0, min(1.0, g)), max(0.0, min(1.0, b)))
        except Exception:
            return None
    return None

def _param_target(value: Any) -> Any:
    if isinstance(value, (list, tuple)):
        result = []
        for v in value:
            if str(v).strip():
                result.append(str(v))
        return tuple(result)
    return str(value)

def _target_candidates(json_key: Any, mapped_target: Any = None) -> Any:
    key = str(json_key).strip()
    candidates = []
    if key:
        if not key.lower().startswith("euw_"):
            # scale -> euw_scale
            candidates.append(f"euw_{key}")
    if mapped_target is not None:
        mapped = _param_target(mapped_target)
        if isinstance(mapped, (list, tuple)):
            candidates.extend(str(v) for v in mapped if str(v).strip())
        elif str(mapped).strip():
            candidates.append(str(mapped))
    if key:
        # Same-name fallback is last, because bare names can collide with built-in HDA parms.
        candidates.append(key)

    out = []
    seen = set()
    for name in candidates:
        lowered = str(name).lower()
        if not lowered or lowered in seen:
            continue
        seen.add(lowered)
        out.append(str(name))
    if not out:
        return str(json_key)
    return tuple(out) if len(out) > 1 else out[0]

def _target_mentions_color(target: Any) -> bool:
    # if has a list/tuple of params
    if isinstance(target, (list, tuple)):
        return any(str(t).lower() == "color" for t in target)
    # if a single param name
    return str(target).lower() == "color"

def resolve_parm_targets(
    params: Dict[str, Any],
    registry_entry: Optional[Dict[str, Any]] = None,
) -> Dict[Any, Any]:
    """
    JSON key -> value to set on HDA.

    Default candidates: euw_<key>, registry param_map, then JSON key.

    """
    aliases = {}
    if registry_entry and isinstance(registry_entry.get("param_map"), dict):
        aliases = {str(k): _param_target(v) for k, v in registry_entry["param_map"].items()}

    out: Dict[Any, Any] = {}
    for json_key, value in params.items():
        if isinstance(json_key, (list, tuple)):
            parm_name = tuple(str(k) for k in json_key if str(k).strip())
        else:
            parm_name = _target_candidates(json_key, aliases.get(str(json_key)))
        # color-like values -> float RGB list for Color/float3 parms
        if str(json_key).lower() == "color" or _target_mentions_color(parm_name):
            rgb = normalize_color(value)
            if rgb is None:
                continue
            value = list(rgb)
        elif isinstance(value, (list, tuple)) and len(value) >= 3:
            rgb = normalize_color(value)
            if rgb is not None:
                value = list(rgb)
        out[parm_name] = value
    return out

def remember_wrapper(row_id: str, wrapper) -> None:
    _g_component_wrappers[str(row_id)] = wrapper

def forget_wrapper(row_id: str) -> None:
    _g_component_wrappers.pop(str(row_id), None)

def get_wrapper_for_row(row_id: str):
    w = _g_component_wrappers.get(str(row_id))
    if w is None:
        return None
    try:
        if unreal.SystemLibrary.is_valid(w):
            return w
    except Exception:
        pass
    forget_wrapper(row_id)
    return None

def clear_component_wrappers() -> None:
    _g_component_wrappers.clear()
    clear_component_cook_callbacks()

# Keep Component post-cook callbacks alive 
_g_component_cook_callbacks: List[Any] = []

def clear_component_cook_callbacks() -> None:
    _g_component_cook_callbacks.clear()

def run_after_component_cook(wrapper, callback, *, once: bool = True) -> None:
    """
    Fire "callback(wrapper)" after Component HDA post-processing.
    ref: https://www.sidefx.com/docs/houdini/unreal/publicapi.html
    
    """
    if wrapper is None or callback is None:
        return

    def _handler(in_wrapper):
        if once:
            try:
                wrapper.on_post_processing_delegate.remove_callable(_handler)
            except Exception:
                pass
        try:
            callback(in_wrapper)
        except Exception as exc:
            unreal.log_error(f"[euw_recook] component post-cook callback failed: {exc}")

    try:
        wrapper.on_post_processing_delegate.add_callable(_handler)
        _g_component_cook_callbacks.append(_handler)
    except Exception as exc:
        unreal.log_warning(f"[euw_recook] could not bind component post-cook: {exc}")
        try:
            callback(wrapper)
        except Exception:
            pass

def _find_parm_tuple(wrapper, name: Any):
    """Look up a parm by candidate name(s); returns (actual_name, tuple) or (None, None)."""
    tuples = wrapper.get_parameter_tuples() or {}
    names = name if isinstance(name, (list, tuple)) else (name,)
    for candidate in names:
        wanted = str(candidate)
        for k, v in tuples.items():
            if str(k) == wanted or str(k).lower() == wanted.lower():
                return str(k), v
    return None, None


def _parm_kind(pt) -> str:
    try:
        if pt.float_values is not None and len(pt.float_values) > 0:
            return "float"
        if pt.int32_values is not None and len(pt.int32_values) > 0:
            return "int"
        if pt.bool_values is not None and len(pt.bool_values) > 0:
            return "bool"
        if pt.string_values is not None and len(pt.string_values) > 0:
            return "string"
    except Exception:
        pass
    return "unknown"


def _parm_value_matches(pt, kind: str, value: Any) -> bool:
    """True when the wrapper's current parm value already equals "value"."""
    try:
        if kind == "float":
            current = list(pt.float_values or [0.0])
            want = list(value) if isinstance(value, (list, tuple)) else [value] * len(current)
            for i in range(min(len(current), len(want))):
                if abs(float(current[i]) - float(want[i])) > 1e-6:
                    return False
            return True
        if kind == "int":
            return int((pt.int32_values or [0])[0]) == int(value)
        if kind == "bool":
            return bool((pt.bool_values or [False])[0]) == bool(value)
        if kind == "string":
            return str((pt.string_values or [""])[0]) == str(value)
    except Exception:
        return False
    return False


def apply_params_to_houdini_wrapper(
    wrapper,
    params: Dict[str, Any],
    registry_entry: Optional[Dict[str, Any]] = None,
    recook: bool = True,
) -> List[str]:
    """
    registry_entry: Optional registry entry for param_map.

    Apply row params to Component HDA by same-name match. 
    Returns applied parm names.
    
    """
    if not wrapper or not params:
        return []

    targets = resolve_parm_targets(params, registry_entry)
    applied: List[str] = []
    skipped: List[str] = []
    unchanged: List[str] = []
    for parm_name, value in targets.items():
        actual_name, pt = _find_parm_tuple(wrapper, parm_name)
        if actual_name is not None and _parm_value_matches(pt, _parm_kind(pt), value):
            unchanged.append(str(parm_name))
            continue
        if set_parameter_on_wrapper(wrapper, parm_name, value, quiet_missing=True):
            applied.append(str(parm_name))
        else:
            skipped.append(str(parm_name))

    if applied:
        unreal.log(f"[euw_recook] component parms set: {applied}")
    if skipped:
        unreal.log(f"[euw_recook] component parms skipped (no match): {skipped}")
    if unchanged:
        unreal.log(f"[euw_recook] component parms unchanged (skip recook): {unchanged}")

    if recook and applied:
        try:
            wrapper.recook(True)
        except TypeError:
            try:
                wrapper.recook()
            except Exception as exc:
                unreal.log_warning(f"[euw_recook] component recook failed: {exc}")
        except Exception as exc:
            unreal.log_warning(f"[euw_recook] component recook failed: {exc}")
    return applied

def ensure_line_hda_params_after_cook(
    wrapper,
    actor,
    row: Dict[str, Any],
    registry_entry: Optional[Dict[str, Any]],
    cfg: Dict[str, Any],
    params: Dict[str, Any],
) -> None:
    """
    After cook: re-apply length/params + pose.

    Mass spawn / endpoint moves often cook with stale "length" if we only
    update the actor transform. Guard against stale callbacks after destroy/rebind.
    """
    from .instance_manager import apply_line_pose

    row_id = str(row.get("id") or "")
    state = {"pass": 0}

    def _still_mine() -> bool:
        try:
            if actor is None or not unreal.SystemLibrary.is_valid(actor):
                return False
            if wrapper is None or not unreal.SystemLibrary.is_valid(wrapper):
                return False
            if row_id and get_wrapper_for_row(row_id) is not wrapper:
                return False
        except Exception:
            return False
        return True

    def _on_post(_w):
        if not _still_mine():
            try:
                # Unlink
                wrapper.on_post_processing_delegate.remove_callable(_handler)
            except Exception:
                pass
            return
        apply_line_pose(actor, row, registry_entry, cfg)
        if state["pass"] >= 1:
            try:
                wrapper.on_post_processing_delegate.remove_callable(_handler)
            except Exception:
                pass
            return
        state["pass"] = 1
        applied = apply_params_to_houdini_wrapper(wrapper, params, registry_entry, recook=False)
        try:
            wrapper.recook(True)
        except TypeError:
            try:
                wrapper.recook()
            except Exception as exc:
                unreal.log_warning(f"[euw_recook] line HDA ensure recook failed: {exc}")
        unreal.log(
            f"[euw_recook] line HDA post-cook ensure id={row.get('id')} "
            f"reapplied={applied} length={params.get('length')}"
        )

    def _handler(in_wrapper):
        try:
            _on_post(in_wrapper)
        except Exception as exc:
            unreal.log_error(f"[euw_recook] line HDA post-cook failed: {exc}")

    try:
        wrapper.on_post_processing_delegate.add_callable(_handler)
        #  When a delegate calls a callback, it passes in one parameter.(in_wrapper)
        _g_component_cook_callbacks.append(_handler)
    except Exception as exc:
        unreal.log_warning(f"[euw_recook] line HDA post-cook bind failed: {exc}")
        apply_params_to_houdini_wrapper(wrapper, params, registry_entry, recook=True)
        apply_line_pose(actor, row, registry_entry, cfg)


def ensure_point_hda_params_after_cook(
    wrapper,
    row: Dict[str, Any],
    registry_entry: Optional[Dict[str, Any]],
    params: Dict[str, Any],
) -> None:
    """Re-apply point HDA parameters after the first cook, then cook once more."""
    row_id = str(row.get("id") or "")
    state = {"pass": 0}

    def _still_mine() -> bool:
        try:
            if wrapper is None or not unreal.SystemLibrary.is_valid(wrapper):
                return False
            if row_id and get_wrapper_for_row(row_id) is not wrapper:
                return False
        except Exception:
            return False
        return True

    def _on_post(_w):
        if not _still_mine():
            try:
                wrapper.on_post_processing_delegate.remove_callable(_handler)
            except Exception:
                pass
            return
        if state["pass"] >= 1:
            try:
                wrapper.on_post_processing_delegate.remove_callable(_handler)
            except Exception:
                pass
            return
        state["pass"] = 1
        applied = apply_params_to_houdini_wrapper(
            wrapper, params, registry_entry, recook=False
        )
        try:
            wrapper.recook(True)
        except TypeError:
            try:
                wrapper.recook()
            except Exception as exc:
                unreal.log_warning(f"[euw_recook] point HDA ensure recook failed: {exc}")
        except Exception as exc:
            unreal.log_warning(f"[euw_recook] point HDA ensure recook failed: {exc}")
        unreal.log(
            f"[euw_recook] point HDA post-cook ensure id={row.get('id')} "
            f"reapplied={applied}"
        )

    def _handler(in_wrapper):
        try:
            _on_post(in_wrapper)
        except Exception as exc:
            unreal.log_error(f"[euw_recook] point HDA post-cook failed: {exc}")

    try:
        wrapper.on_post_processing_delegate.add_callable(_handler)
        _g_component_cook_callbacks.append(_handler)
    except Exception as exc:
        unreal.log_warning(f"[euw_recook] point HDA post-cook bind failed: {exc}")
        apply_params_to_houdini_wrapper(wrapper, params, registry_entry, recook=True)


def ensure_curve_hda_after_cook(
    wrapper,
    row: Dict[str, Any],
    registry_entry: Optional[Dict[str, Any]] = None,
) -> None:
    """
    Re-bind curve input + params after the first cook, then cook again.
    
    -After the first round of cooking, certain curve HDAs enter a more stable state 
     where input and parameters can continue to be written.
    -At this point, rewrite the curve input and related parameters once more.
    -Then cook again to ensure the final result is correct.
    """
    row_id = str(row.get("id") or "")
    state = {"pass": 0}

    def _still_mine() -> bool:
        try:
            if wrapper is None or not unreal.SystemLibrary.is_valid(wrapper):
                return False
            if row_id and get_wrapper_for_row(row_id) is not wrapper:
                return False
        except Exception:
            return False
        return True

    def _on_post(_w):
        if not _still_mine():
            try:
                wrapper.on_post_processing_delegate.remove_callable(_handler)
            except Exception:
                pass
            return
        if state["pass"] >= 1:
            try:
                wrapper.on_post_processing_delegate.remove_callable(_handler)
            except Exception:
                pass
            return
        state["pass"] = 1
        ok = apply_curve_input_to_wrapper(wrapper, row, registry_entry)
        params = curve_params_for_hda(row, registry_entry)
        applied = []
        if params:
            applied = apply_params_to_houdini_wrapper(
                wrapper, params, registry_entry, recook=False
            )
        try:
            wrapper.recook(True)
        except TypeError:
            try:
                wrapper.recook()
            except Exception as exc:
                unreal.log_warning(f"[euw_recook] curve ensure recook failed: {exc}")
        unreal.log(
            f"[euw_recook] curve HDA post-cook ensure id={row.get('id')} "
            f"ok={ok} params={applied}"
        )

    def _handler(in_wrapper):
        try:
            _on_post(in_wrapper)
        except Exception as exc:
            unreal.log_error(f"[euw_recook] curve HDA post-cook failed: {exc}")

    try:
        wrapper.on_post_processing_delegate.add_callable(_handler)
        _g_component_cook_callbacks.append(_handler)
    except Exception as exc:
        unreal.log_warning(f"[euw_recook] curve HDA post-cook bind failed: {exc}")
        apply_curve_input_to_wrapper(wrapper, row, registry_entry)
        params = curve_params_for_hda(row, registry_entry)
        if params:
            apply_params_to_houdini_wrapper(wrapper, params, registry_entry, recook=True)


def curve_params_for_hda(
    row: Dict[str, Any],
    registry_entry: Optional[Dict[str, Any]] = None,
) -> Dict[Any, Any]:
    """
    Params for curve HDA: drop layout-only markers and try common candidates.
    
    """
    from .type_params import type_params_from_entry

    skip = {"point_type", "curve_id", "points"}
    #this is able to be changed into the param_map
    aliases = {
        "height": ("height", "euw_height"),
        "density": ("density", "euw_density"),
        "scale": ("scale", "euw_scale", "euw_total_scale"),
        "total_scale": ("total_scale", "euw_total_scale"),
    }
    if registry_entry and isinstance(registry_entry.get("param_map"), dict):
        for k, v in registry_entry["param_map"].items():
            aliases[str(k)] = _target_candidates(k, v)

    def _alias_map(src: Dict[str, Any]) -> Dict[Any, Any]:
        out: Dict[Any, Any] = {}
        for k, v in (src or {}).items():
            key = str(k)
            if key in skip:
                continue
            out[aliases.get(key, key)] = v
        return out

    out = _alias_map(parse_params(row.get("params")))
    out.update(_alias_map(type_params_from_entry(registry_entry)))
    return out


def apply_curve_input_to_wrapper(
    wrapper,
    row: Dict[str, Any],
    registry_entry: Optional[Dict[str, Any]] = None,
) -> bool:
    """
    Bind Layout polyline as “HoudiniPublicAPICurveInput” on the HDA.
    
    """
    if wrapper is None:
        return False
    pts = row.get("curve_points") or []
    if not pts:
        unreal.log_warning(f"[euw_recook] curve id={row.get('id')} has no curve_points")
        return False

    entry = registry_entry or {}
    input_index = int(entry.get("curve_input_index", 0))

    curve_input = None
    try:
        api = unreal.HoudiniPublicAPIBlueprintLib.get_api()
        curve_input = api.create_empty_input(unreal.HoudiniPublicAPICurveInput)
    except Exception as exc:
        unreal.log_warning(f"[euw_recook] api.create_empty_input failed ({exc}), try wrapper")
    if curve_input is None:
        try:
            curve_input = wrapper.create_empty_input(unreal.HoudiniPublicAPICurveInput)
        except Exception as exc:
            unreal.log_error(f"[euw_recook] create curve input failed: {exc}")
            return False

    try:
        curve_object = unreal.HoudiniPublicAPICurveInputObject(curve_input)
    except Exception as exc:
        unreal.log_error(f"[euw_recook] curve input object failed: {exc}")
        return False

    try:
        ctype = unreal.HoudiniPublicAPICurveType
        for name in ("POLYGON", "Polygon", "LINEAR", "Linear", "NURBS", "Nurbs"):
            if hasattr(ctype, name):
                curve_object.set_curve_type(getattr(ctype, name))
                break
    except Exception:
        pass

    transforms = []
    for p in pts:
        if isinstance(p, dict):
            loc = unreal.Vector(float(p["x"]), float(p["y"]), float(p["z"]))
            yaw = float(p.get("yaw") or 0.0)
        else:
            loc = unreal.Vector(float(p.x), float(p.y), float(p.z))
            yaw = 0.0
        rot = unreal.Rotator()
        rot.roll = 0.0
        rot.pitch = 0.0
        rot.yaw = yaw
        transforms.append(unreal.Transform(loc, rot, unreal.Vector(1.0, 1.0, 1.0)))

    try:
        curve_object.set_curve_points(transforms)
    except Exception as exc:
        unreal.log_error(f"[euw_recook] set_curve_points failed: {exc}")
        return False

    try:
        curve_input.set_input_objects((curve_object,))
    except TypeError:
        try:
            curve_input.set_input_objects([curve_object])
        except Exception as exc:
            unreal.log_error(f"[euw_recook] set_input_objects failed: {exc}")
            return False

    try:
        wrapper.set_input_at_index(input_index, curve_input)
    except Exception as exc:
        unreal.log_error(
            f"[euw_recook] set_input_at_index({input_index}) failed: {exc}"
        )
        return False

    unreal.log(
        f"[euw_recook] curve input[{input_index}] ← {len(transforms)} points "
        f"id={row.get('id')}"
    )
    return True


def set_parameter_on_wrapper(wrapper, name: Any, value: Any, *, quiet_missing: bool = False) -> bool:
    """
    Set one parameter on any Public API wrapper (Layout or Component).
    
    """
    if wrapper is None:
        return False
    tuples = wrapper.get_parameter_tuples() or {}
    # Find parameter by candidate name(s).
    names = name if isinstance(name, (list, tuple)) else (name,)
    actual_name = None
    pt = None
    for candidate in names:
        wanted = str(candidate)
        for k, v in tuples.items():
            if str(k) == wanted or str(k).lower() == wanted.lower():
                actual_name = str(k)
                pt = v
                break
        if actual_name is not None:
            break
    if actual_name is None:
        if not quiet_missing:
            unreal.log_warning(f"[euw_recook] component parm not found: {name}")
        return False

    fname = unreal.Name(actual_name)
    kind = "unknown"
    try:
        if pt.float_values is not None and len(pt.float_values) > 0:
            kind = "float"
        elif pt.int32_values is not None and len(pt.int32_values) > 0:
            kind = "int"
        elif pt.bool_values is not None and len(pt.bool_values) > 0:
            kind = "bool"
        elif pt.string_values is not None and len(pt.string_values) > 0:
            kind = "string"
    except Exception:
        pass

    ok = False
    if kind == "float":
        n = len(pt.float_values) if pt.float_values else 1
        if isinstance(value, (list, tuple)):
            ok = True
            for i, v in enumerate(value):
                if i >= n:
                    break
                ok = bool(wrapper.set_float_parameter_value(fname, float(v), i, True)) and ok
        elif n > 1:
            ok = True
            for i in range(n):
                ok = bool(wrapper.set_float_parameter_value(fname, float(value), i, True)) and ok
        else:
            ok = bool(wrapper.set_float_parameter_value(fname, float(value), 0, True))
    elif kind == "int":
        ok = bool(wrapper.set_int_parameter_value(fname, int(value), 0, True))
    elif kind == "bool":
        ok = bool(wrapper.set_bool_parameter_value(fname, bool(value), 0, True))
    elif kind == "string":
        ok = bool(wrapper.set_string_parameter_value(fname, str(value), 0, True))
    return bool(ok)

def _get_static_mesh_component(actor):
    comp = getattr(actor, "static_mesh_component", None)
    if comp is not None:
        return comp
    try:
        return actor.get_component_by_class(unreal.StaticMeshComponent)
    except Exception:
        return None

def _load_tintable_material():
    
    for path in (_BASIC_SHAPE_MAT, _BASIC_SHAPE_MAT_SEC):
        try:
            mat = unreal.EditorAssetLibrary.load_asset(path) or unreal.load_asset(path)
        except Exception:
            mat = None
        if mat is not None:
            return mat
    return None

def _apply_mesh_color(actor, rgb: Tuple[float, float, float]) -> bool:
    comp = _get_static_mesh_component(actor)
    if comp is None:
        return False
    parent = _load_tintable_material()
    if parent is None:
        return False
    mid = None
    try:
        mid = unreal.MaterialLibrary.create_dynamic_material_instance(actor, parent)
    except Exception:
        try:
            mid = unreal.MaterialEditingLibrary.create_dynamic_material_instance(actor, parent)
        except Exception as exc:
            unreal.log_warning(f"[euw_recook] create MID failed: {exc}")
            return False
    if mid is None:
        return False
    linear = unreal.LinearColor(float(rgb[0]), float(rgb[1]), float(rgb[2]), 1.0)
    for pname in ("Color", "BaseColor", "Tint"):
        try:
            mid.set_vector_parameter_value(pname, linear)
            break
        except Exception:
            try:
                mid.set_vector_parameter_value(unreal.Name(pname), linear)
                break
            except Exception:
                continue
    try:
        comp.set_material(0, mid)
    except Exception:
        return False
    unreal.log(
        f"[euw_recook] tint {actor.get_actor_label()} "
        f"rgb=({rgb[0]:.3f},{rgb[1]:.3f},{rgb[2]:.3f})"
    )
    return True

def apply_params_to_static_mesh_actor(
    actor, params: Dict[str, Any], registry_entry: Optional[Dict[str, Any]] = None
) -> None:
    """
    This section is used to configure static mesh parameters. 
    It is completely independent of the logic used to locate HDA-related properties, 
    so there is no cross-contamination between the two.

    """
    if not actor or not params:
        return

    base = [1.0, 1.0, 1.0]
    if registry_entry and registry_entry.get("scale"):
        base = [float(x) for x in registry_entry["scale"]]

    scl = params.get("scale")
    if scl is not None:
        try:
            s = float(scl)
            base = [s, s, s]
        except Exception:
            pass

    height = params.get("height")
    if height is not None:
        try:
            h = float(height)
            base[2] = max(h * 0.15, 0.1)
        except Exception:
            pass

    actor.set_actor_scale3d(unreal.Vector(base[0], base[1], base[2]))

    rgb = normalize_color(params.get("color"))
    if rgb is not None:
        _apply_mesh_color(actor, rgb)
        tag = f"EUW_COLOR_{rgb[0]:.3f}_{rgb[1]:.3f}_{rgb[2]:.3f}"
        tags = [str(t) for t in actor.tags]
        tags = [t for t in tags if not t.startswith("EUW_COLOR_")]
        tags.append(tag)
        actor.tags = tags

def apply_params_to_actor(
    actor,
    row: Dict[str, Any],
    registry_entry: Optional[Dict[str, Any]] = None,
) -> None:
    """
    Dispatch params apply by registry kind.
    static mesh or HDA

    """
    from .type_params import merge_row_params

    params = merge_row_params(parse_params(row.get("params")), registry_entry)
    if not params:
        return
    kind = (registry_entry or {}).get("kind", "static_mesh")
    if kind == "hda":
        wrapper = get_wrapper_for_row(str(row.get("id")))
        if wrapper is None:
            # recover wrapper from actor
            try:
                wrapper = unreal.HoudiniPublicAPIAssetWrapper.create_wrapper(actor, actor)
                remember_wrapper(str(row.get("id")), wrapper)
            except Exception:
                wrapper = None
        if wrapper is not None:
            apply_params_to_houdini_wrapper(wrapper, params, registry_entry, recook=True)
        return
    apply_params_to_static_mesh_actor(actor, params, registry_entry)
    try:
        from .instance_manager import _apply_static_mesh_origin_compensation

        _apply_static_mesh_origin_compensation(actor, row["position"], registry_entry)
    except Exception:
        pass
