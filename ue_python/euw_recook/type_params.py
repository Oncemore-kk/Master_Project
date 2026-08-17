
"""
Component(Type)-level param schema / overrides for Registry.
Focus on Component.

Merge rule (Sync / spawn):
final = {row_params, type_params}   # Type Settings keys win; missing type key = no override

Registry Apply also pushes "type_params" onto every live instance of that type
(so the just-applied registry values win until the next DataTable-driven sync).
The moment click “Apply,” the tool will automatically apply the default parameters for this type.


"""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional, Tuple

import unreal

# Built-in base parameter template for static_mesh
MESH_BASIC_SCHEMA: List[Dict[str, Any]] = [
    {
        "name": "color",
        "kind": "float",
        "size": 3,
        "folder": "Basic",
        "values": [0.55, 0.55, 0.55],
        "ui": {"widget": "color", "kind": "float", "size": 3},
    },
    {
        "name": "scale",
        "kind": "float",
        "size": 1,
        "folder": "Basic",
        "values": [1.0],
        "ui": {
            "widget": "float_slider",
            "kind": "float",
            "min": 0.01,
            "max": 10.0,
            "resolution": 0.01,
        },
    },
]


def child_param_folders(cfg: Optional[dict] = None) -> List[str]:
    if cfg is None:
        from .config import load_config

        cfg = load_config()
    raw = cfg.get("child_param_folders")
    if raw is None:
        return ["EUW"]
    if isinstance(raw, str):
        text = raw.strip()
        return [text] if text else []
    out: List[str] = []
    for x in raw or []:
        s = str(x).strip()
        if s:
            out.append(s)
    return out


def type_params_from_entry(registry_entry: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """
    User overrides only 
    Empty / Missing keys mean do not override.
    
    
    """
    raw = (registry_entry or {}).get("type_params")
    if not isinstance(raw, dict):
        return {}
    out: Dict[str, Any] = {}
    for k, v in raw.items():
        key = str(k).strip()
        if not key:
            continue
        if v is None:
            continue
        if isinstance(v, str) and not v.strip():
            continue
        out[key] = v
    return out


def merge_row_params(
    row_params: Optional[Dict[str, Any]],
    registry_entry: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    DataTable params underlay + type_params overlay.

    Type Settings are explicit user overrides. They must win during spawn/update,
    otherwise newly added instances can diverge from live instances that already
    received Settings Apply.
    
    """
    out = dict(row_params or {})
    out.update(type_params_from_entry(registry_entry))
    return out


def _folder_allowed(folder_path: List[str], folders: List[str]) -> bool:
    if not folders:
        return False
    wanted = {f.lower() for f in folders}
    for label in folder_path or []:
        if str(label).strip().lower() in wanted:
            return True
    return False

# hac: Houdini Asset Component
def _hac_from_actor(actor):
    if actor is None:
        return None
    for cls_name in ("HoudiniAssetComponent", "HoudiniEngineAssetComponent"):
        cls = getattr(unreal, cls_name, None)
        if cls is None:
            continue
        try:
            comp = actor.get_component_by_class(cls)
            if comp is not None:
                return comp
        except Exception:
            pass
    try:
        root = actor.root_component
        if root is not None and "Houdini" in root.get_class().get_name():
            return root
    except Exception:
        pass
    try:
        for c in actor.get_components_by_class(unreal.ActorComponent) or []:
            if c and "HoudiniAssetComponent" in c.get_class().get_name():
                return c
    except Exception:
        pass
    return None


def _hac_from_wrapper_or_actor(wrapper, actor=None):
    if wrapper is not None:
        for meth in ("get_houdini_asset_component", "GetHoudiniAssetComponent"):
            fn = getattr(wrapper, meth, None)
            if not callable(fn):
                continue
            try:
                hac = fn()
                if hac is not None:
                    return hac
            except Exception:
                pass
        for meth in ("get_houdini_asset_actor", "GetHoudiniAssetActor"):
            fn = getattr(wrapper, meth, None)
            if not callable(fn):
                continue
            try:
                act = fn()
                hac = _hac_from_actor(act)
                if hac is not None:
                    return hac
            except Exception:
                pass
    return _hac_from_actor(actor)


def _hac_params_for_component(hac) -> List[Any]:
    """
    Restrict the search window to the HAC Parameters array
    Never ObjectIterator, as whole-editor scan freezes UE
    
    """
    if hac is None:
        return []
    for key in ("parameters", "Parameters"):
        try:
            params = hac.get_editor_property(key)
            if params:
                return list(params)
        except Exception:
            pass
        try:
            params = getattr(hac, key, None)
            if params:
                return list(params)
        except Exception:
            pass
    return []


def _hda_file_path_from_hac(hac) -> Optional[str]:
    from .houdini_params import _try_prop
    import os

    if hac is None:
        return None
    asset = _try_prop(hac, "houdini_asset", "HoudiniAsset")
    if asset is None:
        return None
    path = str(_try_prop(asset, "asset_file_name", "AssetFileName", default="") or "").strip()
    if path and os.path.isfile(path):
        return path
    aid = _try_prop(asset, "asset_import_data", "AssetImportData")
    if aid is not None:
        for meth in ("get_first_filename", "get_source_filename"):
            try:
                fn = str(getattr(aid, meth)() or "").strip()
                if fn and os.path.isfile(fn):
                    return fn
            except Exception:
                pass
    return path if path and os.path.isfile(path) else None


_g_folder_map_cache: Dict[str, Dict[str, List[str]]] = {}


def _folder_map_cache_key(hac) -> str:
    import os

    hda = _hda_file_path_from_hac(hac)
    if hda:
        try:
            return f"file:{hda}:{os.path.getmtime(hda)}"
        except Exception:
            return f"file:{hda}"
    try:
        return f"hac:{hac.get_path_name()}"
    except Exception:
        return f"hac:{id(hac)}"


def _folder_map_for_hac(hac) -> Dict[str, List[str]]:
    """
    parm -> folder labels
    
    """
    import os

    from .houdini_params import (
        _build_hac_index,
        _export_object_text,
        _folder_path_from_metas,
        _folder_path_labels,
        _hac_parm_type_name,
        _parse_folder_map_from_hda_blob,
        _parse_param_metas_from_t3d,
        _try_prop,
    )

    if hac is None:
        return {}

    cache_key = _folder_map_cache_key(hac)
    cached = _g_folder_map_cache.get(cache_key)
    if cached is not None:
        return dict(cached)

    folder_map: Dict[str, List[str]] = {}
    hac_params: List[Any] = []

    hda_path = _hda_file_path_from_hac(hac)
    if hda_path and os.path.isfile(hda_path):
        try:
            with open(hda_path, "rb") as f:
                blob = f.read()
            folder_map = _parse_folder_map_from_hda_blob(blob) or {}
            if any(folder_map.values()):
                _g_folder_map_cache[cache_key] = dict(folder_map)
                return dict(folder_map)
        except Exception as exc:
            unreal.log_warning(f"[euw_recook] component .hda folder parse failed: {exc}")

    hac_params = _hac_params_for_component(hac)
    if hac_params:
        by_id_obj, by_name_obj, _order = _build_hac_index(hac_params)
        matched = 0
        folder_map = {}
        for name_l, obj in by_name_obj.items():
            try:
                if "FOLDER" in _hac_parm_type_name(obj):
                    continue
            except Exception:
                pass
            path = _folder_path_labels(obj, by_id_obj)
            folder_map[name_l] = path
            raw_name = str(_try_prop(obj, "name", "Name") or name_l)
            folder_map[raw_name] = path
            if path:
                matched += 1
        if matched:
            _g_folder_map_cache[cache_key] = dict(folder_map)
            return dict(folder_map)

    try:
        text = _export_object_text(hac)
        metas = _parse_param_metas_from_t3d(text)
    except Exception:
        metas = []
    if metas:
        by_id = {int(m["parm_id"]): m for m in metas if int(m.get("parm_id", -1)) >= 0}
        folder_map = {}
        for m in metas:
            ptype = str(m.get("parm_type") or "").upper()
            if "FOLDER" in ptype:
                continue
            name = str(m.get("name") or "")
            if not name:
                continue
            path = _folder_path_from_metas(m, by_id)
            folder_map[name] = path
            folder_map[name.lower()] = path
        if any(folder_map.values()):
            _g_folder_map_cache[cache_key] = dict(folder_map)
            return dict(folder_map)

    _g_folder_map_cache[cache_key] = {}
    return {}


def _name_matches_folder_prefix(name: str, folders: List[str]) -> bool:
    """
    When the allowed folder names are configured to use EUW, 
    if the actual folder name cannot be retrieved,
    a fallback match using a prefix such as “ewu_” is performed, 
    and the match is case-insensitive.
    
    """
    lower = str(name or "").lower()
    for f in folders:
        fl = str(f).strip().lower()
        if not fl:
            continue
        if lower.startswith(fl + "_") or lower.startswith(fl):
            return True
    return False


def read_schema_from_wrapper(
    wrapper,
    actor=None,
    folders: Optional[List[str]] = None,
) -> List[Dict[str, Any]]:
    """
    Folder-label filter first 
    If that yields nothing, fall back to name prefix (euw_).
    
    """
    from .houdini_params import _normalize_name, _tuple_kind, resolve_ui_spec

    if wrapper is None:
        return []
    folders = list(folders if folders is not None else child_param_folders())
    if not folders:
        return []

    try:
        raw = wrapper.get_parameter_tuples() or {}
    except Exception:
        raw = {}
    if not raw:
        return []

    hac = _hac_from_wrapper_or_actor(wrapper, actor)
    folder_map: Dict[str, List[str]] = {} if hac is None else _folder_map_for_hac(hac)

    def _tuple_values(kind: str, param_tuple) -> List[Any]:
        if kind == "bool":
            return [bool(v) for v in (param_tuple.bool_values or [])]
        if kind == "float":
            return [float(v) for v in (param_tuple.float_values or [])]
        if kind == "int":
            return [int(v) for v in (param_tuple.int32_values or [])]
        if kind == "string":
            return [str(v) for v in (param_tuple.string_values or [])]
        return []

    def _make_entry(name_str: str, kind: str, param_tuple, path: List[str], via: str):
        values = _tuple_values(kind, param_tuple)
        return {
            "name": name_str,
            "kind": kind,
            "size": max(1, len(values)),
            "values": values,
            "folder": path[0] if path else (folders[0] if via == "prefix" else ""),
            "folder_path": path,
            "filter_via": via,
            "ui": resolve_ui_spec(name_str, kind, values or [0]),
        }

    schema: List[Dict[str, Any]] = []
    if folder_map:
        for name, param_tuple in raw.items():
            name_str = _normalize_name(str(name))
            kind = _tuple_kind(param_tuple)
            if kind == "unknown":
                continue
            path = list(folder_map.get(name_str) or folder_map.get(name_str.lower()) or [])
            if not _folder_allowed(path, folders):
                continue
            schema.append(_make_entry(name_str, kind, param_tuple, path, "folder"))

    if not schema:
        for name, param_tuple in raw.items():
            name_str = _normalize_name(str(name))
            kind = _tuple_kind(param_tuple)
            if kind == "unknown":
                continue
            if not _name_matches_folder_prefix(name_str, folders):
                continue
            schema.append(_make_entry(name_str, kind, param_tuple, [folders[0]], "prefix"))

    schema.sort(key=lambda e: (str(e.get("folder") or "").lower(), e["name"].lower()))
    return schema


def schema_for_kind(kind: str, entry: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """
    Schema already on disk, or mesh basics
    HDA without schema -> [].
    
    """
    entry = entry or {}
    stored = entry.get("param_schema")
    if isinstance(stored, list) and stored:
        return list(stored)
    k = str(kind or entry.get("kind") or "hda").strip().lower()
    if k in ("static_mesh", "fbx", "mesh"):
        return [dict(x) for x in MESH_BASIC_SCHEMA]
    return []


def _type_from_actor(actor, managed_tag: str) -> Optional[str]:
    tags = [str(t) for t in (actor.tags or [])]
    if managed_tag and managed_tag not in tags:
        pass
    for t in tags:
        if t.startswith("EUW_TYPE_"):
            return t[len("EUW_TYPE_") :]
    try:
        label = str(actor.get_actor_label() or "")
    except Exception:
        label = ""
    if not label.startswith("EUW_"):
        return None
    rest = label[4:]
    if "_curve_" in rest:
        return rest.split("_curve_", 1)[0]
    parts = rest.split("_", 1)
    return parts[0] if parts else None


def _row_id_from_actor(actor) -> Optional[str]:
    for t in [str(x) for x in (actor.tags or [])]:
        if t.startswith("EUW_ID_"):
            return t[len("EUW_ID_") :]
    try:
        label = str(actor.get_actor_label() or "")
    except Exception:
        label = ""
    if not label.startswith("EUW_"):
        return None
    rest = label[4:]
    idx = rest.find("curve_")
    if idx >= 0:
        return rest[idx:]
    if "_" in rest:
        return rest.split("_", 1)[1]
    return None


def find_instances_of_type(
    type_name: str,
    cfg: Optional[dict] = None,
) -> List[Tuple[str, Any]]:
    """
    Retrieve all instance actors corresponding to "type"
    Along with their row_id.
    
    """
    from . import snapshot as snap_mod

    if cfg is None:
        from .config import load_config

        cfg = load_config()
    managed = str(cfg.get("managed_tag") or "EUW_Managed")
    want = str(type_name)
    want_norm = want.strip().lower()
    found: Dict[str, Any] = {}

    for row_id, row in (snap_mod.get_applied_rows() or {}).items():
        if str(row.get("type") or "").strip().lower() != want_norm:
            continue
        actor = snap_mod.get_instance(row_id)
        if actor is not None:
            found[str(row_id)] = actor

    try:
        subsystem = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
        actors = subsystem.get_all_level_actors() or []
    except Exception:
        actors = []
    for actor in actors:
        try:
            tags = [str(t) for t in (actor.tags or [])]
        except Exception:
            continue
        if managed not in tags and not any(t.startswith("EUW_ID_") for t in tags):
            try:
                label = str(actor.get_actor_label() or "")
            except Exception:
                label = ""
            if not label.startswith("EUW_"):
                continue
        tname = _type_from_actor(actor, managed)
        if str(tname or "").strip().lower() != want_norm:
            continue
        rid = _row_id_from_actor(actor) or f"anon_{id(actor)}"
        found.setdefault(str(rid), actor)

    return [(rid, act) for rid, act in found.items()]


def refresh_schemas_from_scene(cfg: Optional[dict] = None) -> Dict[str, int]:
    """
    For each registry HDA type, sample one live instance -> update "param_schema".
    
    """
    from .config import load_config, save_config
    from .param_applier import get_wrapper_for_row, remember_wrapper

    cfg = load_config() if cfg is None else dict(cfg)
    folders = child_param_folders(cfg)
    reg = cfg.setdefault("registry", {})
    counts: Dict[str, int] = {}

    for type_name, entry in list(reg.items()):
        if str(type_name).startswith("_") or not isinstance(entry, dict):
            continue
        kind = str(entry.get("kind") or "hda").strip().lower()
        if kind in ("static_mesh", "fbx", "mesh"):
            # Directly use built-in MESH_BASIC_SCHEMA
            entry["param_schema"] = [dict(x) for x in MESH_BASIC_SCHEMA]
            counts[str(type_name)] = len(MESH_BASIC_SCHEMA)
            continue
        if kind != "hda":
            continue
        instances = find_instances_of_type(str(type_name), cfg)
        if not instances:
            counts[str(type_name)] = -1
            continue
        row_id, actor = instances[0]
        wrapper = get_wrapper_for_row(row_id)
        if wrapper is None:
            try:
                wrapper = unreal.HoudiniPublicAPIAssetWrapper.create_wrapper(actor)
            except Exception:
                try:
                    wrapper = unreal.HoudiniPublicAPIAssetWrapper.create_wrapper(None, actor)
                except Exception:
                    wrapper = None
            if wrapper is not None:
                remember_wrapper(row_id, wrapper)
        schema = read_schema_from_wrapper(wrapper, actor=actor, folders=folders)
        if schema:
            entry["param_schema"] = schema
            counts[str(type_name)] = len(schema)
        else:
            counts[str(type_name)] = 0

    save_config(cfg)
    return counts


def push_type_params_for_type(
    type_name: str,
    cfg: Optional[dict] = None,
    params: Optional[Dict[str, Any]] = None,
    *,
    recook: bool = False,
) -> Tuple[int, List[str]]:
    """
    Push "type_params" for one registry type.

    Default "recook=False": set parms only, then caller may schedule serial recook.
    Returns "(instance_count, row_ids_needing_recook)".

    """
    from .config import load_config
    from .param_applier import (
        apply_params_to_houdini_wrapper,
        apply_params_to_static_mesh_actor,
        get_wrapper_for_row,
        remember_wrapper,
    )

    cfg = cfg or load_config()
    reg = cfg.get("registry") or {}
    entry = reg.get(str(type_name))
    if not isinstance(entry, dict):
        return 0, []
    use_params = params if params is not None else type_params_from_entry(entry)
    if not use_params:
        return 0, []

    kind = str(entry.get("kind") or "hda").strip().lower()
    n = 0
    need_recook: List[str] = []
    for row_id, actor in find_instances_of_type(str(type_name), cfg):
        try:
            if kind == "hda":
                wrapper = get_wrapper_for_row(row_id)
                if wrapper is None:
                    try:
                        wrapper = unreal.HoudiniPublicAPIAssetWrapper.create_wrapper(
                            actor, actor
                        )
                    except Exception:
                        wrapper = None
                    if wrapper is not None:
                        remember_wrapper(row_id, wrapper)
                if wrapper is None:
                    unreal.log_warning(
                        f"[euw_recook] push type_params: no wrapper for id={row_id}, skipped"
                    )
                    continue
                applied = apply_params_to_houdini_wrapper(
                    wrapper, use_params, entry, recook=False
                )
                if not applied:
                    continue
                if recook:
                    from .cook_serial import recook_and_wait

                    recook_and_wait(
                        wrapper,
                        label=f"type_params {type_name} id={row_id}",
                    )
                else:
                    need_recook.append(str(row_id))
                n += 1
            else:
                apply_params_to_static_mesh_actor(actor, use_params, entry)
                try:
                    from . import snapshot as snap_mod
                    from .instance_manager import _apply_static_mesh_origin_compensation

                    row = (snap_mod.get_applied_rows() or {}).get(row_id)
                    if isinstance(row, dict) and row.get("position") is not None:
                        _apply_static_mesh_origin_compensation(actor, row["position"], entry)
                except Exception:
                    pass
                n += 1
        except Exception as exc:
            unreal.log_warning(
                f"[euw_recook] push type_params failed type={type_name} id={row_id}: {exc}"
            )
    return n, need_recook


def reset_instances_to_row_params(
    type_name: str,
    cfg: Optional[dict] = None,
) -> Tuple[int, List[str]]:
    """
    Clear the "Settings" override and let DataTable params win again.

    For every live instance of "type_name": start from the HDA's recorded
    "param_schema" defaults, then overlay the row's own DataTable "params"
    (Type Settings values are not used here). This is the counterpart to
    "push_type_params_for_type", used by the panel's per-type Reset button.
    Returns "(instance_count, row_ids_needing_recook)".

    """
    from . import snapshot as snap_mod
    from .config import load_config
    from .param_applier import (
        apply_params_to_houdini_wrapper,
        apply_params_to_static_mesh_actor,
        get_wrapper_for_row,
        parse_params,
        remember_wrapper,
    )

    cfg = cfg or load_config()
    reg = cfg.get("registry") or {}
    entry = reg.get(str(type_name))
    if not isinstance(entry, dict):
        return 0, []

    defaults: Dict[str, Any] = {}
    for p in entry.get("param_schema") or []:
        name = str(p.get("name") or "").strip()
        values = p.get("values")
        if name and values:
            defaults[name] = values[0] if len(values) == 1 else list(values)

    kind = str(entry.get("kind") or "hda").strip().lower()
    rows = snap_mod.get_applied_rows() or {}
    n = 0
    need_recook: List[str] = []
    for row_id, actor in find_instances_of_type(str(type_name), cfg):
        row = rows.get(str(row_id)) or {}
        use_params = dict(defaults)
        use_params.update(parse_params(row.get("params")))
        if not use_params:
            continue
        try:
            if kind == "hda":
                wrapper = get_wrapper_for_row(row_id)
                if wrapper is None:
                    try:
                        wrapper = unreal.HoudiniPublicAPIAssetWrapper.create_wrapper(
                            actor, actor
                        )
                    except Exception:
                        wrapper = None
                    if wrapper is not None:
                        remember_wrapper(row_id, wrapper)
                if wrapper is None:
                    unreal.log_warning(
                        f"[euw_recook] reset type_params: no wrapper for id={row_id}, skipped"
                    )
                    continue
                applied = apply_params_to_houdini_wrapper(
                    wrapper, use_params, entry, recook=False
                )
                if not applied:
                    continue
                need_recook.append(str(row_id))
                n += 1
            else:
                apply_params_to_static_mesh_actor(actor, use_params, entry)
                try:
                    from .instance_manager import _apply_static_mesh_origin_compensation

                    if row.get("position") is not None:
                        _apply_static_mesh_origin_compensation(actor, row["position"], entry)
                except Exception:
                    pass
                n += 1
        except Exception as exc:
            unreal.log_warning(
                f"[euw_recook] reset type_params failed type={type_name} id={row_id}: {exc}"
            )
    return n, need_recook


def push_type_params_to_scene(
    cfg: Optional[dict] = None,
    *,
    schedule_recook: bool = True,
    on_done: Optional[Callable[[Dict[str, Any]], None]] = None,
) -> Dict[str, int]:
    """
    Apply each type's "type_params" 
    Optionally serial-recook afterward.
    
    """
    from .config import load_config
    from .cook_serial import is_spawn_queue_busy, start_serial_recook_job

    cfg = cfg or load_config()
    reg = cfg.get("registry") or {}
    pushed: Dict[str, int] = {}
    all_ids: List[str] = []
    for type_name, entry in reg.items():
        if str(type_name).startswith("_") or not isinstance(entry, dict):
            continue
        if not type_params_from_entry(entry):
            continue
        n, ids = push_type_params_for_type(str(type_name), cfg=cfg, recook=False)
        if n:
            pushed[str(type_name)] = n
            all_ids.extend(ids)

    if schedule_recook and all_ids:
        if is_spawn_queue_busy():
            unreal.log_warning(
                "[euw_recook] skip type_params recook - spawn queue busy; parms already set"
            )
            if callable(on_done):
                on_done({"recooked": 0, "skipped": len(all_ids)})
        else:
            start_serial_recook_job(all_ids, cfg=cfg, on_done=on_done)
    elif callable(on_done):
        on_done({"recooked": 0, "skipped": 0})
    return pushed
