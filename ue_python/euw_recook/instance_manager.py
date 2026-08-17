"""
Spawn / destroy / transform managed module actors (static mesh + HDA).
Truly turning a row into an actor in a UE scene

4 Aims:
1. Destroy
2. Update
3. Process Details
4. Spawn


"""

from __future__ import annotations

import math
from typing import Any, Dict, Optional

import unreal

from .config import load_config


def _editor_actors() -> unreal.EditorActorSubsystem:
    return unreal.get_editor_subsystem(unreal.EditorActorSubsystem)


def id_tag(row_id: str) -> str:
    return f"EUW_ID_{row_id}"

#---------------------------destroy-----------------------------------------
def destroy_managed_actors(tag: str | None = None) -> int:
    """
    Destroy EUW-managed instances.
    
    """
    from .param_applier import clear_component_wrappers, get_wrapper_for_row

    cfg = load_config()
    managed_tag = tag or cfg.get("managed_tag", "EUW_Managed")
    folder = str(cfg.get("instance_folder") or "EUW_Instances")
    subsystem = _editor_actors()
    to_destroy = []
    seen = set()

    def _queue(actor):
        if actor is None:
            return
        try:
            key = int(actor.get_unique_id())
        except Exception:
            key = id(actor)
        if key in seen:
            return
        seen.add(key)
        to_destroy.append(actor)

    try:
        from . import snapshot as snap_mod

        for row_id in list(snap_mod.all_instance_ids()):
            w = get_wrapper_for_row(row_id)
            if w is not None:
                try:
                    _queue(w.get_houdini_asset_actor())
                except Exception:
                    pass
            _queue(snap_mod.get_instance(row_id))
    except Exception:
        pass

    for actor in list(subsystem.get_all_level_actors()):
        try:
            tags = [str(t) for t in actor.tags]
        except Exception:
            tags = []
        hit = managed_tag in tags or any(t.startswith("EUW_ID_") for t in tags)
        if not hit:
            try:
                fp = str(actor.get_folder_path() or "")
                if fp == folder or fp.endswith("/" + folder) or folder in fp.split("/"):
                    hit = True
            except Exception:
                pass
        if not hit:
            try:
                label = str(actor.get_actor_label() or "")
                if label.startswith("EUW_"):
                    hit = True
            except Exception:
                pass
        if hit:
            _queue(actor)

    removed = 0
    for actor in to_destroy:
        try:
            subsystem.destroy_actor(actor)
            removed += 1
        except Exception as exc:
            unreal.log_warning(f"[euw_recook] destroy failed: {exc}")
    clear_component_wrappers()
    return removed


def destroy_actor(actor) -> None:
    if actor is None:
        return
    subsystem = _editor_actors()
    subsystem.destroy_actor(actor)

#--------------------------------------------------------------------------

#-------------------------update---------------------------------------
def update_actor_transform(actor, location) -> None:
    try:
        actor.set_actor_location(location, False, False)
    except TypeError:
        try:
            actor.set_actor_location(location, False, True)
        except Exception:
            tr = actor.get_actor_transform()
            tr.translation = location
            actor.set_actor_transform(tr, False, False)


def _parse_width(params_raw, default: float = 0.4) -> float:
    from .param_applier import parse_params

    p = parse_params(params_raw)
    try:
        return max(float(p.get("width", default)), 0.05)
    except Exception:
        return default


def _line_build_mode(entry: Optional[Dict[str, Any]]) -> str:
    return str((entry or {}).get("line_build") or "stretch").lower()


def _is_length_param_build(entry: Optional[Dict[str, Any]]) -> bool:
    return _line_build_mode(entry) in (
        "length_param",
        "hda_length",
        "zebra",
        "parametric",
        "spline_hda",
    )


def _rotator_yaw(yaw_deg: float) -> unreal.Rotator:
    """
    Horizontal facing around Z.

    """
    rot = unreal.Rotator()
    rot.roll = 0.0
    rot.pitch = 0.0
    rot.yaw = float(yaw_deg)
    return rot


def _houdini_forward_axis(entry: Optional[Dict[str, Any]] = None) -> str:
    raw = str((entry or {}).get("houdini_forward_axis") or "+x").strip().lower()
    if raw in ("+z", "z"):
        return "+z"
    return "+x"

# helped by AI
# I found that most of the fbxs I download,its pivot is at the center. This needs to be changed
def _static_mesh_origin_mode(entry: Optional[Dict[str, Any]] = None) -> str:
    raw = str((entry or {}).get("static_mesh_origin_mode") or "bottom_center").strip().lower()
    if raw in ("asset_origin", "as_is", "none", "off", "false", "0"):
        return "asset_origin"
    return "bottom_center"


def _is_static_mesh_kind(entry: Optional[Dict[str, Any]] = None) -> bool:
    return str((entry or {}).get("kind") or "").strip().lower() in (
        "static_mesh",
        "fbx",
        "mesh",
    )


def _location_z(value: Any) -> Optional[float]:
    if value is None:
        return None
    if hasattr(value, "z"):
        return float(value.z)
    if isinstance(value, dict):
        return float(value.get("z", 0.0))
    return float(value[2])


def _apply_static_mesh_origin_compensation(actor, target_location, registry_entry) -> None:
    if not actor or _static_mesh_origin_mode(registry_entry) != "bottom_center":
        return
    try:
        origin, extent = actor.get_actor_bounds(False, False)
    except TypeError:
        try:
            origin, extent = actor.get_actor_bounds(False)
        except Exception:
            return
    except Exception:
        return

    try:
        bottom_z = float(origin.z) - float(extent.z)
        desired_z = _location_z(target_location)
        if desired_z is None:
            return
        delta_z = desired_z - bottom_z
        if abs(delta_z) < 1e-4:
            return
        current = actor.get_actor_location()
        adjusted = unreal.Vector(float(current.x), float(current.y), float(current.z) + delta_z)
        actor.set_actor_location(adjusted, False, False)
    except Exception:
        return


def _effective_yaw(row: Dict[str, Any], registry_entry: Optional[Dict[str, Any]] = None) -> float:
    yaw = float(row.get("yaw") or 0.0)
    # Layout yaw is authored against a +X-facing Houdini asset by default.
    # If the child asset was authored facing +Z in Houdini, rotate it back by 90 deg.
    if _houdini_forward_axis(registry_entry) == "+z":
        yaw -= 90.0
    return yaw


def compute_line_pose(
    row: Dict[str, Any],
    registry_entry: Optional[Dict[str, Any]] = None,
    cfg: Optional[Dict[str, Any]] = None,
):
    """
    Pose for a line instance from Layout position + yaw + length.
    
    """
    cfg = cfg or load_config()
    entry = registry_entry or {}
    pos = row["position"]
    pos_v = unreal.Vector(float(pos.x), float(pos.y), float(pos.z))
    yaw = _effective_yaw(row, entry)
    length_h = float(row.get("length") or 0.0)
    if length_h < 1e-6:
        length_h = 1e-6

    rot = _rotator_yaw(yaw)
    pos_scale = float(cfg.get("position_scale", 100.0))
    length_ue = length_h * max(pos_scale, 1e-6)

    if _is_length_param_build(entry):
        sc = entry.get("scale") or [1.0, 1.0, 1.0]
        scale = unreal.Vector(float(sc[0]), float(sc[1]), float(sc[2]))
        return pos_v, rot, scale, length_ue, length_h

    rad = math.radians(yaw)
    half = length_ue * 0.5
    mid = unreal.Vector(
        float(pos_v.x) + math.cos(rad) * half,
        float(pos_v.y) + math.sin(rad) * half,
        float(pos_v.z),
    )
    unit = float(entry.get("line_mesh_length", pos_scale))
    if unit < 1e-6:
        unit = 100.0
    sx = length_ue / unit
    kind = str(entry.get("kind") or "").lower()
    if kind in ("hda", "houdini", "houdini_asset"):
        scale = unreal.Vector(sx, 1.0, 1.0)
    else:
        width = _parse_width(row.get("params"), float(entry.get("default_width", 0.4)))
        sz = float(entry.get("line_height_scale", max(width * 0.25, 0.05)))
        scale = unreal.Vector(sx, width, sz)

    return mid, rot, scale, length_ue, length_h


def merge_line_params(
    row: Dict[str, Any],
    length_h: float,
    registry_entry: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Inject Houdini-space length; keep Layout params.
    
    """
    from .param_applier import parse_params
    from .type_params import merge_row_params

    params = merge_row_params(parse_params(row.get("params")), registry_entry)
    params["length"] = float(length_h)
    return params


def apply_point_pose(
    actor, row: Dict[str, Any], registry_entry: Optional[Dict[str, Any]] = None
) -> None:
    pos = row["position"]
    yaw = _effective_yaw(row, registry_entry)
    try:
        actor.set_actor_location(pos, False, False)
    except Exception:
        update_actor_transform(actor, pos)
    try:
        actor.set_actor_rotation(_rotator_yaw(yaw), False)
    except TypeError:
        try:
            actor.set_actor_rotation(_rotator_yaw(yaw))
        except Exception:
            pass


def apply_line_pose(
    actor, row: Dict[str, Any], registry_entry: Optional[Dict[str, Any]] = None, cfg=None
) -> None:
    mid, rot, scale, _length, _length_h = compute_line_pose(row, registry_entry, cfg)
    try:
        actor.set_actor_location(mid, False, False)
    except Exception:
        update_actor_transform(actor, mid)
    try:
        actor.set_actor_rotation(rot, False)
    except TypeError:
        try:
            actor.set_actor_rotation(rot)
        except Exception:
            pass
    try:
        actor.set_actor_scale3d(scale)
    except Exception:
        pass


def update_actor_from_row(
    actor, row: Dict[str, Any], registry_entry: Optional[Dict[str, Any]] = None, cfg=None
) -> None:
    from .config import finalize_registry_entry

    registry_entry = finalize_registry_entry(str(row.get("type") or ""), registry_entry)
    placement = str(row.get("placement") or "point")
    if placement == "line":
        apply_line_pose(actor, row, registry_entry, cfg)
    elif placement == "curve":
        try:
            actor.set_actor_location(unreal.Vector(0, 0, 0), False, False)
        except Exception:
            update_actor_transform(actor, unreal.Vector(0, 0, 0))
        from .cook_serial import recook_and_wait, serial_cook_enabled
        from .param_applier import (
            apply_curve_input_to_wrapper,
            apply_params_to_houdini_wrapper,
            curve_params_for_hda,
            ensure_curve_hda_after_cook,
            get_wrapper_for_row,
        )

        wrapper = get_wrapper_for_row(str(row.get("id")))
        if wrapper is not None:
            apply_curve_input_to_wrapper(wrapper, row, registry_entry)
            params = curve_params_for_hda(row, registry_entry)
            if params:
                apply_params_to_houdini_wrapper(wrapper, params, registry_entry, recook=False)
            ensure_curve_hda_after_cook(wrapper, row, registry_entry)
            if serial_cook_enabled(cfg):
                recook_and_wait(
                    wrapper,
                    label=f"update curve id={row.get('id')}",
                )
            else:
                try:
                    wrapper.recook(True)
                except TypeError:
                    try:
                        wrapper.recook()
                    except Exception:
                        pass
    else:
        apply_point_pose(actor, row, registry_entry)
        if _is_static_mesh_kind(registry_entry):
            _apply_static_mesh_origin_compensation(actor, row["position"], registry_entry)

#--------------------------------------------------------------------------

def _normalize_asset_path(asset_path: str) -> str:
    path = asset_path.strip()
    if path.count(".") == 1 and path.rsplit(".", 1)[0].startswith("/"):
        package, name = path.rsplit(".", 1)
        if package.rstrip("/").split("/")[-1] == name:
            return package
    return path


def _load_static_mesh(asset_path: str) -> unreal.StaticMesh:
    path = _normalize_asset_path(asset_path)
    mesh = unreal.load_asset(path)
    if not mesh:
        mesh = unreal.EditorAssetLibrary.load_asset(path)
    if isinstance(mesh, unreal.Object) and not isinstance(mesh, unreal.StaticMesh):
        object_path = f"{path}.{path.rstrip('/').split('/')[-1]}"
        mesh = unreal.load_object(None, object_path)
    if not mesh or not isinstance(mesh, unreal.StaticMesh):
        raise RuntimeError(f"Failed to load StaticMesh: {asset_path} (tried {path})")
    return mesh


def _load_houdini_asset(asset_path: str):
    path = _normalize_asset_path(asset_path)
    asset = unreal.load_asset(path) or unreal.EditorAssetLibrary.load_asset(path)
    if asset is None:
        raise RuntimeError(f"Failed to load HoudiniAsset: {asset_path}")
    cname = asset.get_class().get_name()
    if "Houdini" not in cname:
        unreal.log_warning(f"[euw_recook] asset class is {cname}, expected HoudiniAsset: {path}")
    return asset


def _get_public_api():
    try:
        return unreal.HoudiniPublicAPIBlueprintLib.get_api()
    except Exception:
        pass
    try:
        return unreal.HoudiniPublicAPIBlueprintLib.get_default_object().get_api()
    except Exception:
        pass
    raise RuntimeError("Houdini Public API unavailable (is HoudiniEngine enabled?)")


def _tag_and_label(actor, row: Dict[str, Any], cfg: Dict[str, Any]) -> None:
    managed_tag = cfg.get("managed_tag", "EUW_Managed")
    type_tag = f"EUW_TYPE_{row.get('type', 'unknown')}"
    tags = [str(t) for t in actor.tags]
    for t in (managed_tag, id_tag(str(row.get("id"))), type_tag):
        if t not in tags:
            tags.append(t)
    actor.tags = tags

    folder = cfg.get("instance_folder", "EUW_Instances")
    try:
        actor.set_folder_path(folder)
    except Exception:
        pass

    label = f"EUW_{row.get('type', 'unknown')}_{row.get('id', '?')}"
    try:
        actor.set_actor_label(label, force=True)
    except TypeError:
        actor.set_actor_label(label)

#--------------------------------------------------------------------------------------
#-------------------------------spawn-------------------------------------------

def _spawn_static_mesh(row: Dict[str, Any], registry_entry: Dict[str, Any], cfg: Dict[str, Any]):
    mesh = _load_static_mesh(registry_entry["asset"])
    placement = str(row.get("placement") or "point")
    if placement == "line":
        mid, rot, scale, _length, _length_h = compute_line_pose(row, registry_entry, cfg)
        location, rotation, actor_scale = mid, rot, scale
    else:
        location = row["position"]
        rotation = _rotator_yaw(_effective_yaw(row, registry_entry))
        sc = registry_entry.get("scale", [1.0, 1.0, 1.0])
        actor_scale = (
            unreal.Vector(float(sc[0]), float(sc[1]), float(sc[2]))
            if sc
            else unreal.Vector(1, 1, 1)
        )

    subsystem = _editor_actors()
    actor = subsystem.spawn_actor_from_class(unreal.StaticMeshActor, location)
    if not actor:
        raise RuntimeError(f"Spawn failed for id={row.get('id')}")

    smc = actor.static_mesh_component
    smc.set_static_mesh(mesh)
    if not smc.static_mesh:
        subsystem.destroy_actor(actor)
        raise RuntimeError(
            f"StaticMeshComponent has no mesh after set: {registry_entry.get('asset')}"
        )

    try:
        actor.set_actor_rotation(rotation, False)
    except TypeError:
        actor.set_actor_rotation(rotation)
    actor.set_actor_scale3d(actor_scale)

    _tag_and_label(actor, row, cfg)

    from .param_applier import apply_params_to_static_mesh_actor, parse_params
    from .type_params import merge_row_params

    merged = merge_row_params(parse_params(row.get("params")), registry_entry)
    if placement != "line":
        apply_params_to_static_mesh_actor(actor, merged, registry_entry)
        _apply_static_mesh_origin_compensation(actor, row["position"], registry_entry)
    else:
        if merged.get("color") is not None:
            apply_params_to_static_mesh_actor(
                actor, {"color": merged.get("color")}, registry_entry
            )
    return actor


def _spawn_hda(row: Dict[str, Any], registry_entry: Dict[str, Any], cfg: Dict[str, Any]):
    from .cook_serial import (
        recook_and_wait,
        serial_cook_enabled,
        try_set_auto_cook,
    )
    from .param_applier import (
        apply_curve_input_to_wrapper,
        apply_params_to_houdini_wrapper,
        curve_params_for_hda,
        ensure_curve_hda_after_cook,
        ensure_point_hda_params_after_cook,
        parse_params,
        remember_wrapper,
    )

    hda_asset = _load_houdini_asset(registry_entry["asset"])
    placement = str(row.get("placement") or "point")
    length_h = 1.0
    label = f"id={row.get('id')} type={row.get('type')}"
    serial = serial_cook_enabled(cfg)

    if placement == "line":
        mid, rot, scale, _length, length_h = compute_line_pose(row, registry_entry, cfg)
        transform = unreal.Transform(mid, rot, scale)
        location = mid
    elif placement == "curve":
        #Since the base HDA transformation has already been baked into "curve_points",
        #the actor itself no need to perform the transformation again.
        location = unreal.Vector(0.0, 0.0, 0.0)
        transform = unreal.Transform(location, unreal.Rotator(0, 0, 0), unreal.Vector(1, 1, 1))
    else:
        location = row["position"]
        transform = unreal.Transform(
            unreal.Vector(float(location.x), float(location.y), float(location.z)),
            _rotator_yaw(_effective_yaw(row, registry_entry)),
            unreal.Vector(1, 1, 1),
        )

    api = _get_public_api()
    wrapper = None
    try:
        wrapper = api.instantiate_asset(hda_asset, transform, enable_auto_cook=False)
    except TypeError:
        try:
            world = unreal.EditorLevelLibrary.get_editor_world()
            wrapper = api.instantiate_asset(hda_asset, transform, world, None)
        except Exception:
            try:
                wrapper = api.instantiate_asset(hda_asset, transform)
            except Exception as exc:
                raise RuntimeError(f"instantiate_asset failed: {exc}") from exc
    except Exception:
        try:
            wrapper = api.instantiate_asset(hda_asset, transform)
        except Exception as exc:
            raise RuntimeError(f"instantiate_asset failed: {exc}") from exc

    if wrapper is None:
        raise RuntimeError(f"instantiate_asset returned None for {registry_entry.get('asset')}")

    try_set_auto_cook(wrapper, False)

    actor = None
    try:
        actor = wrapper.get_houdini_asset_actor()
    except Exception:
        actor = None
    if actor is None:
        raise RuntimeError("HDA instantiated but no actor returned")

    if placement == "line":
        apply_line_pose(actor, row, registry_entry, cfg)
    elif placement == "curve":
        try:
            actor.set_actor_location(location, False, False)
        except Exception:
            update_actor_transform(actor, location)
    else:
        apply_point_pose(actor, row, registry_entry)

    _tag_and_label(actor, row, cfg)
    remember_wrapper(str(row.get("id")), wrapper)

    if placement == "curve":
        ok = apply_curve_input_to_wrapper(wrapper, row, registry_entry)
        params = curve_params_for_hda(row, registry_entry)
        if params:
            apply_params_to_houdini_wrapper(wrapper, params, registry_entry, recook=False)
        ensure_curve_hda_after_cook(wrapper, row, registry_entry)
        if serial:
            recook_and_wait(wrapper, label=f"{label} curve")
        else:
            try:
                wrapper.recook(True)
            except TypeError:
                try:
                    wrapper.recook()
                except Exception:
                    pass
        try:
            act = wrapper.get_houdini_asset_actor()
        except Exception:
            act = actor
        if act is not None:
            _tag_and_label(act, row, cfg)
        unreal.log(
            f"[euw_recook] spawned curve HDA {label} ok={ok} "
            f"points={len(row.get('curve_points') or [])} serial={serial} "
            f"asset={registry_entry.get('asset')}"
        )
        return actor

    from .type_params import merge_row_params

    if placement == "line" and _is_length_param_build(registry_entry):
        params = merge_line_params(row, length_h, registry_entry)
    else:
        params = merge_row_params(parse_params(row.get("params")), registry_entry)

    # Point / line: set everything first, then cook once.
    if params:
        apply_params_to_houdini_wrapper(wrapper, params, registry_entry, recook=False)
    if placement == "point" and params:
        ensure_point_hda_params_after_cook(wrapper, row, registry_entry, params)
    if placement == "line":
        apply_line_pose(actor, row, registry_entry, cfg)

    if serial:
        recook_and_wait(wrapper, label=label)
    else:
        try:
            wrapper.recook(True)
        except TypeError:
            try:
                wrapper.recook()
            except Exception:
                pass

    try:
        act = wrapper.get_houdini_asset_actor()
    except Exception:
        act = actor
    if act is not None:
        _tag_and_label(act, row, cfg)

    unreal.log(
        f"[euw_recook] spawned HDA {label} placement={placement} "
        f"serial={serial} cooks={'2 (point ensure)' if placement == 'point' and params else '1'} "
        f"asset={registry_entry.get('asset')}"
    )
    return actor


def spawn_from_row(
    row: Dict[str, Any], registry_entry: Dict[str, Any], cfg: Dict[str, Any]
) -> Optional[unreal.Actor]:
    from .config import finalize_registry_entry

    if not str(registry_entry.get("asset") or "").strip():
        unreal.log_warning(
            f"[euw_recook] registry type={row.get('type')} has empty asset; skip id={row.get('id')}"
        )
        return None
    registry_entry = finalize_registry_entry(str(row.get("type") or ""), registry_entry)
    kind = str(registry_entry.get("kind", "static_mesh")).lower()
    if kind in ("static_mesh", "fbx", "mesh"):
        return _spawn_static_mesh(row, registry_entry, cfg)
    if kind in ("hda", "houdini", "houdini_asset"):
        return _spawn_hda(row, registry_entry, cfg)
    unreal.log_warning(f"[euw_recook] kind '{kind}' not implemented; skip id={row.get('id')}")
    return None
