"""
How  to get datatable

Resolve Layout HDA in the level -> its cooked DataTable output.
In the event of a failure, 
perform a rollback according to the established sequence.

resolve_datatable(prefer_layout=True, fallback_config_path=True, refresh_wrapper=False)
"""

from __future__ import annotations

from typing import Any, List, Optional, Tuple

import unreal

from .config import load_config, save_config

# Keep wrapper alive (Public API does not manage GC for you).
_g_layout_actor: Optional[unreal.Actor] = None
_g_wrapper: Optional[unreal.HoudiniPublicAPIAssetWrapper] = None

def _remember_old_datatable_path(path: str) -> None:
    """
    Persist the last successfully resolved Layout DataTable path.
    
    """
    text = str(path or "").strip()
    if not text:
        return
    try:
        cfg = load_config()
        if str(cfg.get("data_table_old_path") or "").strip() == text:
            return
        cfg["data_table_old_path"] = text
        save_config(cfg)
    except Exception as exc:
        unreal.log_warning(f"[euw_recook] failed to persist data_table_old_path: {exc}")

def remember_current_layout_datatable(
    actor: Optional[unreal.Actor] = None, refresh_wrapper: bool = True
) -> Optional[str]:
    """
    Persist the current bound Layout actor's DataTable path into
    "data_table_old_path".

    - only use the current actor output chain
    - allow rowstruct→datatable path correction inside that chain
    (when I test, the outlog said it found a Rowstruct instead of a DataTable)
    - if still unresolved, stop here and let the normal caller enter the next
      fallback layer
    """
    actor = actor or get_layout_actor()
    if actor is None:
        return None
    try:
        dt, _diag = find_datatable_on_actor(actor, refresh_wrapper=refresh_wrapper)
    except Exception as exc:
        unreal.log_warning(f"[euw_recook] remember_current_layout_datatable failed: {exc}")
        return None
    if dt is None:
        return None
    path = dt.get_path_name()
    _remember_old_datatable_path(path)
    return path

def _is_houdini_actor(actor: unreal.Actor) -> bool:
    if actor is None:
        return False
    name = actor.get_class().get_name()
    return "HoudiniAssetActor" in name or name.startswith("Houdini")

def list_layout_candidates() -> List[unreal.Actor]:
    subsystem = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    found: List[unreal.Actor] = []
    for actor in subsystem.get_all_level_actors():
        if _is_houdini_actor(actor):
            found.append(actor)
    return found

def get_layout_actor() -> Optional[unreal.Actor]:
    global _g_layout_actor
    # Verify that this UE object has not yet expired or been deleted
    if _g_layout_actor and unreal.SystemLibrary.is_valid(_g_layout_actor):
        return _g_layout_actor
    return None

def invalidate_wrapper() -> None:
    """
    After cook/rebuild, clear the cached HEU Public API wrapper to force it to be recreated next time
    
    """
    global _g_wrapper
    _g_wrapper = None

#------------------------------------------bind---------------------------------

def set_layout_actor(actor: unreal.Actor) -> unreal.Actor:
    """
    Bind a specific Houdini Asset Actor as the Layout source.
    
    """
    global _g_layout_actor, _g_wrapper
    if not _is_houdini_actor(actor):
        raise RuntimeError(f"Not a Houdini asset actor: {actor.get_name()} ({actor.get_class().get_name()})")
    _g_layout_actor = actor
    _g_wrapper = None
    unreal.log(f"[euw_recook] layout actor set: {actor.get_actor_label()} ({actor.get_path_name()})")
    return actor

def set_layout_from_selection() -> unreal.Actor:
    """
    Use the currently selected actor in the editor as Layout HDA.
    
    """
    subsystem = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    selected = list(subsystem.get_selected_level_actors())
    if not selected:
        raise RuntimeError("No actor selected. Select the Layout HoudiniAssetActor in the level.")
    actor = selected[0]
    return set_layout_actor(actor)

def try_bind_from_selection() -> Optional[unreal.Actor]:
    """
    If a HoudiniAssetActor is selected, bind it; 
    otherwise return None (no raise).
    
    """
    subsystem = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    selected = list(subsystem.get_selected_level_actors())
    for actor in selected:
        if _is_houdini_actor(actor):
            return set_layout_actor(actor)
    return None

def set_layout_auto() -> unreal.Actor:
    """
    If select don't work, try to auto bind from the level.
    If exactly one Houdini actor exists in the level, bind it; 
    else require selection.
    
    """
    candidates = list_layout_candidates()
    if len(candidates) == 1:
        return set_layout_actor(candidates[0])
    if not candidates:
        raise RuntimeError("No HoudiniAssetActor found in the level.")
    labels = [f"{a.get_actor_label()} [{a.get_name()}]" for a in candidates]
    raise RuntimeError(
        "Multiple Houdini actors found; select one and call set_layout_from_selection(). "
        f"Candidates: {labels}"
    )

def _ensure_wrapper(actor: unreal.Actor) -> unreal.HoudiniPublicAPIAssetWrapper:
    global _g_wrapper
    if _g_wrapper is not None and unreal.SystemLibrary.is_valid(_g_wrapper):
        # Re-wrap if actor changed
        try:
            wrapped = _g_wrapper.get_houdini_asset_actor()
            if wrapped == actor:
                return _g_wrapper
        except Exception:
            pass

    outer = unreal.EditorLevelLibrary.get_editor_world() if hasattr(unreal, "EditorLevelLibrary") else actor
    try:
        wrapper = unreal.HoudiniPublicAPIAssetWrapper.create_wrapper(outer, actor)
    except Exception:
        wrapper = unreal.HoudiniPublicAPIAssetWrapper.create_wrapper(actor, actor)
    if not wrapper:
        raise RuntimeError(f"CreateWrapper failed for {actor.get_actor_label()}")
    _g_wrapper = wrapper
    return wrapper

def _output_type_is_datatable(output_type: Any) -> bool:
    text = str(output_type).upper()
    if "DATATABLE" in text or "DATA_TABLE" in text:
        return True
    try:
        return output_type == unreal.HoudiniOutputType.DATA_TABLE
    except Exception:
        return False

def find_datatable_on_actor(
    actor: unreal.Actor, refresh_wrapper: bool = False
) -> Tuple[Optional[unreal.DataTable], List[str]]:
    """Inspect Public API outputs. Returns (datatable_or_none, diagnostic_lines)."""
    if refresh_wrapper:
        invalidate_wrapper()

    #Ensure that the current actor has an available wrapper
    wrapper = _ensure_wrapper(actor)

    num_outputs = int(wrapper.get_num_outputs())
    unreal.log(f"[euw_recook] layout '{actor.get_actor_label()}' num_outputs={num_outputs}")

    found: List[unreal.DataTable] = []
    diag: List[str] = [f"num_outputs={num_outputs}"]
    for output_idx in range(num_outputs):
        output_type = wrapper.get_output_type_at(output_idx)
        identifiers = wrapper.get_output_identifiers_at(output_idx)
        type_txt = str(output_type)
        n_obj = len(identifiers) if identifiers else 0
        unreal.log(f"  output[{output_idx}] type={output_type} objects={n_obj}")
        diag.append(f"output[{output_idx}] type={type_txt} objects={n_obj}")
        if not identifiers:
            continue
        for identifier in identifiers:
            obj = wrapper.get_output_object_at(output_idx, identifier)
            if obj is None:
                continue
            unreal.log(f"    -> {obj.get_class().get_name()} {obj.get_path_name()}")
            diag.append(f"  obj={obj.get_class().get_name()}")
            if isinstance(obj, unreal.DataTable):
                found.append(obj)
                continue
            #DataTable output sometimes give Rowstruct, anyway make sure to load the right thing.
            if _output_type_is_datatable(output_type):
                path = obj.get_path_name()
                loaded = _try_load_datatable(path)
                if loaded is not None:
                    found.append(loaded)

    if not found:
        return None, diag
    if len(found) > 1:
        unreal.log_warning(f"[euw_recook] multiple DataTables on layout; using first: {found[0].get_path_name()}")
    return found[0], diag

def diagnose_layout_outputs(actor: Optional[unreal.Actor] = None) -> str:
    """
    Readable why DataTable is missing (for panel / Output Log).

    """
    actor = actor or get_layout_actor()
    if actor is None:
        #return "未绑定 Layout HDA"
        return "Layout HDA Not Bound"

    _dt, diag = find_datatable_on_actor(actor, refresh_wrapper=True)
    joined = "; ".join(diag)
    has_mesh = any("MESH" in d.upper() for d in diag)
    has_table = any("DATATABLE" in d.upper() or "DATA_TABLE" in d.upper() for d in diag)
    if _dt is not None:
        return f"OK DataTable={_dt.get_path_name()} | {joined}"
    if has_mesh and not has_table:
        #return (
        #    "HDA 当前只有 MESH 输出，没有 DataTable。"
        #    "请检查：1. output 是否接了带 unreal_data_table_* 的 wrangle 分支；"
        #    "2. Cook 是否报错（FinishedCooking with errors）；"
        #    "3. Save Node Type 后 UE 里 Rebuild Asset。"
        #    f" 详情: {joined}"
        #)
        return (
            "Current HDA only has MESH output, there is no DataTable."
            "Please Check: 1. Whether `output` is connected to a `wrangle` branch containing `unreal_data_table_*`;"
            "2.Did Cook return an error (an error occurred in FinishedCooking)?;"
            "3.After saving the node type, click “Rebuild Asset” in UE."
            f" Details: {joined}"
        )
    #return f"未找到 DataTable。详情: {joined}"
    return f"DataTable not found. Details:{joined}"

def _try_load_datatable(path: str) -> Optional[unreal.DataTable]:
    """
    Load path if it is a live DataTable; never raise on stale/missing assets.
    Candidate path -> Real DataTable

    """
    if not path:
        return None
    # UE list_assets sometimes returns Class'SoftPath.AssetName'
    clean = path
    if clean.endswith("'"):
        clean = clean.rstrip("'").split(".")[-1] if "." in clean else clean
    # Give priority to object paths that do not contain duplicate suffixesx
    candidates = [path]
    if "." in path and not path.startswith("/"):
        pass
    base = path.split(".")[0] if "/Game/" in path and path.count(".") >= 1 else path
    if base not in candidates:
        candidates.append(base)
    # It sometimes yields a UserDefinedStruct row-struct path under the DataTable output slot
    # Try the equivalent *_datatable asset path.
    if "_rowstruct" in path.lower():
        fixed = path.replace("_rowstruct", "_datatable")
        fixed_base = fixed.split(".")[0] if "/Game/" in fixed and fixed.count(".") >= 1 else fixed
        if fixed not in candidates:
            candidates.append(fixed)
        if fixed_base not in candidates:
            candidates.append(fixed_base)

    for cand in candidates:
        asset = None
        try:
            asset = unreal.EditorAssetLibrary.load_asset(cand)
        except Exception:
            asset = None
        if asset is None:
            try:
                asset = unreal.load_asset(cand)
            except Exception:
                asset = None
        if isinstance(asset, unreal.DataTable):
            return asset
        if asset is not None:
            unreal.log_warning(
                f"[euw_recook] path is not a DataTable (skip): {cand} ({asset.get_class().get_name()})"
            )
            return None
    unreal.log_warning(f"[euw_recook] DataTable path missing/stale (skip): {path}")
    return None

def _find_temp_datatables(name_hint: str = "") -> List[unreal.DataTable]:
    """
    Last-resort scan under /Game/HoudiniEngine/Temp for DataTable assets.
    
    """
    roots = ["/Game/HoudiniEngine/Temp", "/Game/HoudiniEngine"]
    found: List[unreal.DataTable] = []
    hint = (name_hint or "").lower().replace(" ", "_")
    for root in roots:
        try:
            if not unreal.EditorAssetLibrary.does_directory_exist(root):
                continue
            paths = unreal.EditorAssetLibrary.list_assets(root, recursive=True, include_folder=False) or []
        except Exception as exc:
            unreal.log_warning(f"[euw_recook] temp scan failed under {root}: {exc}")
            continue
        for p in paths:
            pl = str(p).lower()
            if "datatable" not in pl and "data_table" not in pl:
                continue
            # strip Class"..." wrapper if present
            path = str(p)
            if "'" in path:
                # e.g. DataTable"/Game/.../Foo.Foo"
                inner = path.split("'")[1] if path.count("'") >= 2 else path
                path = inner.split(".")[0] if "." in inner else inner
            elif "." in path:
                path = path.rsplit(".", 1)[0]
            dt = _try_load_datatable(path)
            if dt is None:
                continue
            if hint and hint not in dt.get_path_name().lower() and hint not in dt.get_name().lower():
                continue
            found.append(dt)
        if found:
            break
    return found

def resolve_datatable(
    prefer_layout: bool = True,
    fallback_config_path: bool = True,
    refresh_wrapper: bool = False,
) -> Tuple[unreal.DataTable, str]:
    """
    Resolve the active DataTable.

    Priority:
      1) Bound / auto Layout HDA actor outputs (desired workflow)
      2) registry.json data_table_old_path (last successful Layout output path)
      3) registry.json data_table_path (only if still a valid DataTable)
      4) recent /Game/HoudiniEngine/Temp DataTable (last resort)

    Stale config paths never hard-fail — skipped with a warning.
    """
    cfg = load_config()
    actor = None

    if prefer_layout:
        actor = get_layout_actor()
        if actor is None:
            try:
                actor = set_layout_auto()
            except Exception as exc:
                unreal.log_warning(f"[euw_recook] auto layout bind skipped: {exc}")
                actor = None
        if actor is not None:
            dt, _diag = find_datatable_on_actor(actor, refresh_wrapper=refresh_wrapper)
            if dt is None and not refresh_wrapper:
                # When cook has just finished, the cache wrapper may still contain the old output.
                dt, _diag = find_datatable_on_actor(actor, refresh_wrapper=True)
            if dt is not None:
                _remember_old_datatable_path(dt.get_path_name())
                return dt, dt.get_path_name()
            unreal.log_warning(
                "[euw_recook] Layout HDA has no DataTable output yet. "
                "Will try config / Temp fallback."
            )

    if fallback_config_path:
        old_path = str(cfg.get("data_table_old_path") or "").strip()
        if old_path:
            dt = _try_load_datatable(old_path)
            if dt is not None:
                unreal.log_warning(f"[euw_recook] falling back to data_table_old_path: {old_path}")
                return dt, old_path
            unreal.log_warning(
                f"[euw_recook] ignore stale data_table_old_path (asset gone or not DataTable): {old_path}"
            )

        path = str(cfg.get("data_table_path") or "").strip()
        if path:
            dt = _try_load_datatable(path)
            if dt is not None:
                unreal.log_warning(f"[euw_recook] falling back to config data_table_path: {path}")
                return dt, path
            unreal.log_warning(
                f"[euw_recook] ignore stale data_table_path (asset gone or not DataTable): {path}"
            )

    hint = ""
    if actor is not None:
        try:
            hint = actor.get_actor_label()
        except Exception:
            hint = ""
    temp_tables = _find_temp_datatables(name_hint=hint)
    if not temp_tables and hint:
        temp_tables = _find_temp_datatables(name_hint="")
    if len(temp_tables) == 1:
        dt = temp_tables[0]
        unreal.log_warning(f"[euw_recook] using Temp DataTable: {dt.get_path_name()}")
        return dt, dt.get_path_name()
    if len(temp_tables) > 1:
        # Prefer the one that looks newest by path length/hash folder — use last listed
        dt = temp_tables[-1]
        unreal.log_warning(
            f"[euw_recook] multiple Temp DataTables ({len(temp_tables)}); using: {dt.get_path_name()}"
        )
        return dt, dt.get_path_name()

    detail = diagnose_layout_outputs(actor)
    raise RuntimeError(detail)

def get_wrapper() -> Optional[unreal.HoudiniPublicAPIAssetWrapper]:
    """Return Public API wrapper for the bound Layout actor (create if needed)."""
    actor = get_layout_actor()
    if actor is None:
        return None
    return _ensure_wrapper(actor)

def describe_source() -> str:
    actor = get_layout_actor()
    if actor and unreal.SystemLibrary.is_valid(actor):
        return f"layout_actor={actor.get_actor_label()} path={actor.get_path_name()}"
    return "layout_actor=<not set>; will try auto / config fallback"
