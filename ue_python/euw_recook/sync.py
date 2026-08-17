"""
Scene Execution and State Submission Layer

Execute diff ops and commit snapshot on success.

Determine whether to perform a full rebuild or an incremental sync,
translate the differences into executable operations,
and maintain the snapshot and instance tracking status after successful execution.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

import unreal

from . import snapshot as snap_mod
from .config import load_config
from .diff_engine import DiffOp, diff_rows, summarize_ops
from .instance_manager import (
    destroy_actor,
    destroy_managed_actors,
    id_tag,
    spawn_from_row,
)
from .layout_reader import read_layout_rows
from .layout_source import describe_source


def _registry_entry(cfg: Dict[str, Any], row_type: str) -> Optional[Dict[str, Any]]:
    return (cfg.get("registry") or {}).get(row_type)


def _destroy_instance(row_id: str, cfg: Dict[str, Any]) -> bool:
    """
    Destroy by row_id:
    including
    - snapshot (snap_mod)
    - live actor (if any)
    - forget wrapper

    """
    from .param_applier import forget_wrapper

    actor = snap_mod.get_instance(row_id)
    if actor is None:
        actor = _find_actor_by_id(row_id, cfg)
    if actor is None:
        snap_mod.remove_instance(row_id)
        forget_wrapper(row_id)
        return False
    destroy_actor(actor)
    snap_mod.remove_instance(row_id)
    forget_wrapper(row_id)
    return True


def _find_actor_by_id(row_id: str, cfg: Dict[str, Any]):
    """
    3 tags are created on managed actors(in instance_manager.py):
    - managed_tag: managed by this tool.(default : EUW_Managed)
    - id_tag: row_id of the Actor in the DataTable.
    - type_tag: type of the Actor

    """

    tag = id_tag(row_id)
    managed = cfg.get("managed_tag", "EUW_Managed")
    subsystem = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    for actor in subsystem.get_all_level_actors():
        tags = [str(t) for t in actor.tags]
        if managed in tags and tag in tags:
            return actor
    return None


def _spawn_tracked(row: Dict[str, Any], cfg: Dict[str, Any]):
    entry = _registry_entry(cfg, row.get("type", ""))
    if not entry:
        unreal.log_warning(
            f"[euw_recook] no registry for type={row.get('type')} id={row.get('id')}"
        )
        return None
    actor = spawn_from_row(row, entry, cfg)
    if actor:
        snap_mod.set_instance(str(row["id"]), actor)
    return actor


def execute_ops(
    ops: List[DiffOp],
    cfg: Dict[str, Any] | None = None,
    *,
    defer_spawns: bool = False,
    defer_hda_param_updates: bool = False,
) -> Dict[str, Any]:
    """
    
    Execute the diff ops:
    -remove
    -replace
    -update_transform
    -update_params
    -add
    -noop

    """
    from .cook_serial import recook_and_wait, serial_cook_enabled

    cfg = cfg or load_config()
    serial = serial_cook_enabled(cfg)
    result = {
        "add": 0,
        "remove": 0,
        "replace": 0,
        "update_transform": 0,
        "update_params": 0,
        "noop": 0,
        "errors": 0,
        "pending_spawns": [],
        "pending_hda_param_rows": [],
    }

    removes = [o for o in ops if o.op in ("remove",)]
    replaces = [o for o in ops if o.op == "replace"]
    updates_t = [o for o in ops if o.op == "update_transform"]
    updates_p = [o for o in ops if o.op == "update_params"]
    adds = [o for o in ops if o.op == "add"]
    noops = [o for o in ops if o.op == "noop"]

    pending_hda_param_rows: List[Dict[str, Any]] = []
    if defer_hda_param_updates:
        immediate_updates_p: List[DiffOp] = []
        for op in updates_p:
            row = op.row or {}
            entry = _registry_entry(cfg, row.get("type", "")) or {}
            kind = str(entry.get("kind") or "").lower()
            if kind in ("hda", "houdini", "houdini_asset"):
                pending_hda_param_rows.append(row)
            else:
                immediate_updates_p.append(op)
        updates_p = immediate_updates_p

    def _recook_wrapper(wrapper, label: str) -> None:
        if wrapper is None:
            return
        if serial:
            recook_and_wait(wrapper, label=label)
            return
        try:
            wrapper.recook(True)
        except TypeError:
            try:
                wrapper.recook()
            except Exception:
                pass
        except Exception:
            pass

    for op in removes:
        try:
            if _destroy_instance(op.row_id, cfg):
                result["remove"] += 1
        except Exception as exc:
            result["errors"] += 1
            unreal.log_error(f"[euw_recook] remove failed id={op.row_id}: {exc}")

    pending_spawns: List[Dict[str, Any]] = []

    for op in replaces:
        try:
            _destroy_instance(op.row_id, cfg)
            if not op.row:
                result["errors"] += 1
            elif defer_spawns:
                pending_spawns.append(op.row)
                result["replace"] += 1
            elif _spawn_tracked(op.row, cfg):
                result["replace"] += 1
            else:
                result["errors"] += 1
        except Exception as exc:
            result["errors"] += 1
            unreal.log_error(f"[euw_recook] replace failed id={op.row_id}: {exc}")

    for op in updates_t:
        try:
            actor = snap_mod.get_instance(op.row_id) or _find_actor_by_id(op.row_id, cfg)
            if actor is None and op.row:
                if _spawn_tracked(op.row, cfg):
                    result["add"] += 1
                else:
                    result["errors"] += 1
                continue
            if actor and op.row:
                entry = _registry_entry(cfg, op.row.get("type", ""))
                from .instance_manager import (
                    _is_length_param_build,
                    apply_line_pose,
                    compute_line_pose,
                    merge_line_params,
                    update_actor_from_row,
                )
                from .param_applier import (
                    apply_params_to_houdini_wrapper,
                    ensure_line_hda_params_after_cook,
                    get_wrapper_for_row,
                )

                placement = str(op.row.get("placement") or "point")
                if placement == "curve":
                    update_actor_from_row(actor, op.row, entry, cfg)
                elif placement == "line" and _is_length_param_build(entry):
                    _loc, _r, _s, _L, length_h = compute_line_pose(op.row, entry, cfg)
                    params = merge_line_params(op.row, length_h, entry)
                    wrapper = get_wrapper_for_row(op.row_id)
                    apply_line_pose(actor, op.row, entry, cfg)
                    if wrapper is not None:
                        apply_params_to_houdini_wrapper(wrapper, params, entry, recook=False)
                        _recook_wrapper(wrapper, f"update_transform line id={op.row_id}")
                        if not serial:
                            ensure_line_hda_params_after_cook(
                                wrapper, actor, op.row, entry, cfg, params
                            )
                        else:
                            apply_params_to_houdini_wrapper(
                                wrapper, params, entry, recook=False
                            )
                            apply_line_pose(actor, op.row, entry, cfg)
                            _recook_wrapper(
                                wrapper, f"update_transform line-ensure id={op.row_id}"
                            )
                    else:
                        unreal.log_warning(
                            f"[euw_recook] line update_transform: no wrapper id={op.row_id}, pose only"
                        )
                else:
                    update_actor_from_row(actor, op.row, entry, cfg)
                snap_mod.set_instance(op.row_id, actor)
                result["update_transform"] += 1
        except Exception as exc:
            result["errors"] += 1
            unreal.log_error(f"[euw_recook] update_transform failed id={op.row_id}: {exc}")

    for op in updates_p:
        try:
            from .param_applier import apply_params_to_actor

            actor = snap_mod.get_instance(op.row_id) or _find_actor_by_id(op.row_id, cfg)
            if actor is None and op.row:
                if _spawn_tracked(op.row, cfg):
                    result["add"] += 1
                else:
                    result["errors"] += 1
                continue
            if actor and op.row:
                entry = _registry_entry(cfg, op.row.get("type", ""))
                from .instance_manager import (
                    _is_length_param_build,
                    apply_line_pose,
                    compute_line_pose,
                    merge_line_params,
                )
                from .param_applier import (
                    apply_params_to_actor,
                    apply_params_to_houdini_wrapper,
                    ensure_point_hda_params_after_cook,
                    get_wrapper_for_row,
                )

                placement = str(op.row.get("placement") or "point")
                if placement == "curve":
                    from .instance_manager import update_actor_from_row

                    update_actor_from_row(actor, op.row, entry, cfg)
                elif placement == "line":
                    if _is_length_param_build(entry):
                        _loc, _r, _s, _L, length_h = compute_line_pose(op.row, entry, cfg)
                        params = merge_line_params(op.row, length_h, entry)
                        wrapper = get_wrapper_for_row(op.row_id)
                        if wrapper is not None:
                            apply_params_to_houdini_wrapper(
                                wrapper, params, entry, recook=False
                            )
                            _recook_wrapper(wrapper, f"update_params line id={op.row_id}")
                        else:
                            apply_params_to_actor(actor, op.row, entry)
                    else:
                        apply_params_to_actor(actor, op.row, entry)
                    apply_line_pose(actor, op.row, entry, cfg)
                else:
                    if str(entry.get("kind") or "").lower() in (
                        "hda", "houdini", "houdini_asset"
                    ):
                        from .param_applier import parse_params
                        from .type_params import merge_row_params

                        params = merge_row_params(parse_params(op.row.get("params")), entry)
                        wrapper = get_wrapper_for_row(op.row_id)
                        if wrapper is not None and params:
                            apply_params_to_houdini_wrapper(
                                wrapper, params, entry, recook=False
                            )
                            ensure_point_hda_params_after_cook(
                                wrapper, op.row, entry, params
                            )
                            _recook_wrapper(wrapper, f"update_params point id={op.row_id}")
                        else:
                            apply_params_to_actor(actor, op.row, entry)
                    else:
                        apply_params_to_actor(actor, op.row, entry)
                snap_mod.set_instance(op.row_id, actor)
                result["update_params"] += 1
        except Exception as exc:
            result["errors"] += 1
            unreal.log_error(f"[euw_recook] update_params failed id={op.row_id}: {exc}")

    for op in adds:
        try:
            if not op.row:
                result["errors"] += 1
            elif defer_spawns:
                pending_spawns.append(op.row)
                result["add"] += 1
            elif _spawn_tracked(op.row, cfg):
                result["add"] += 1
            else:
                result["errors"] += 1
        except Exception as exc:
            result["errors"] += 1
            unreal.log_error(f"[euw_recook] add failed id={op.row_id}: {exc}")

    result["noop"] = len(noops)
    for op in noops:
        if snap_mod.get_instance(op.row_id) is None:
            actor = _find_actor_by_id(op.row_id, cfg)
            if actor:
                snap_mod.set_instance(op.row_id, actor)

    result["pending_spawns"] = pending_spawns
    result["pending_hda_param_rows"] = pending_hda_param_rows
    return result

# Main Entry------------------------------------------------------------------
# if not suitable for incremental sync, will call rebuild_full() instead.
def sync_from_layout(
    data_table_path: str | None = None,
    force_full: bool = False,
    on_done=None,
) -> Dict[str, Any]:
    """
    Incremental sync (default). 
    If no snapshot or force_full, do full rebuild path.

    "on_done(summary)" is called when work finishes. 
    For paced full rebuild thismay be on a later Slate tick (return value will have "async=True").
    
    """
    from .layout_source import invalidate_wrapper

    cfg = load_config()
    invalidate_wrapper()
    unreal.log(
        f"[euw_recook] sync source: {describe_source()} snapshot=({snap_mod.snapshot_summary()})"
    )

    try:
        rows = read_layout_rows(data_table_path=data_table_path)
    except Exception as exc:
        snap_mod.clear_state()
        unreal.log_warning(f"[euw_recook] read layout failed, snapshot cleared: {exc}")
        raise RuntimeError(
            f"无法读取 DataTable（已清除旧快照，下次成功读表将按全量处理）：{exc}"
        ) from exc

    if force_full or not snap_mod.has_snapshot():
        unreal.log("[euw_recook] sync -> full rebuild (no snapshot or forced)")
        return rebuild_full(rows=rows, cfg=cfg, on_done=on_done)

    if not _any_tracked_actor_alive(cfg):
        unreal.log_warning(
            "[euw_recook] snapshot exists but no live instances -> clear + full rebuild"
        )
        snap_mod.clear_state()
        return rebuild_full(rows=rows, cfg=cfg, on_done=on_done)

    ops = diff_rows(rows, cfg=cfg)
    counts = summarize_ops(ops)
    unreal.log(f"[euw_recook] diff: {counts}")
    from .diff_engine import log_diff_detail

    detail_lines = log_diff_detail(ops)

    from .cook_serial import serial_cook_enabled, start_paced_spawn_job

    paced = serial_cook_enabled(cfg)
    spawn_ops = sum(1 for o in ops if o.op in ("add", "replace"))
    defer = paced and spawn_ops > 0
    exec_result = execute_ops(
        ops,
        cfg,
        defer_spawns=defer,
        defer_hda_param_updates=paced,
    )
    pending = list(exec_result.get("pending_spawns") or [])
    pending_hda_params = list(exec_result.get("pending_hda_param_rows") or [])

    def _complete_sync() -> Dict[str, Any]:
        if exec_result.get("errors", 0) == 0:
            snap_mod.commit_snapshot(rows, cfg=cfg)
        else:
            unreal.log_warning(
                f"[euw_recook] snapshot NOT committed due to {exec_result['errors']} errors"
            )
        summary = {
            "mode": "incremental",
            "async": False,
            "rows": len(rows),
            "diff": counts,
            "detail": detail_lines,
            "exec": exec_result,
            "snapshot": snap_mod.snapshot_summary(),
            "data_table": rows[0].get("data_table") if rows else "",
            "source": describe_source(),
        }
        unreal.log(f"[euw_recook] sync done: {summary}")
        if callable(on_done):
            try:
                on_done(summary)
            except Exception as exc:
                unreal.log_error(f"[euw_recook] sync on_done failed: {exc}")
        return summary

    def _start_hda_param_updates() -> Optional[Dict[str, Any]]:
        if not pending_hda_params:
            return None

        from .cook_serial import start_serial_hda_param_job
        from .instance_manager import (
            _is_length_param_build,
            apply_line_pose,
            compute_line_pose,
            merge_line_params,
        )
        from .param_applier import (
            apply_curve_input_to_wrapper,
            apply_params_to_actor,
            apply_params_to_houdini_wrapper,
            curve_params_for_hda,
            ensure_curve_hda_after_cook,
            ensure_point_hda_params_after_cook,
            get_wrapper_for_row,
            parse_params,
        )
        from .type_params import merge_row_params

        def _prepare_hda_update(row: Dict[str, Any], _cfg: Dict[str, Any]):
            row_id = str(row.get("id") or "")
            actor = snap_mod.get_instance(row_id) or _find_actor_by_id(row_id, _cfg)
            entry = _registry_entry(_cfg, row.get("type", ""))
            if actor is None or entry is None:
                raise RuntimeError(f"HDA update missing actor or registry id={row_id}")

            wrapper = get_wrapper_for_row(row_id)
            placement = str(row.get("placement") or "point")
            if wrapper is None:
                apply_params_to_actor(actor, row, entry)
                snap_mod.set_instance(row_id, actor)
                return actor

            if placement == "curve":
                apply_curve_input_to_wrapper(wrapper, row, entry)
                params = curve_params_for_hda(row, entry)
                if params:
                    apply_params_to_houdini_wrapper(wrapper, params, entry, recook=False)
                ensure_curve_hda_after_cook(wrapper, row, entry)
            elif placement == "line" and _is_length_param_build(entry):
                _loc, _rot, _scale, _length, length_h = compute_line_pose(row, entry, _cfg)
                params = merge_line_params(row, length_h, entry)
                apply_params_to_houdini_wrapper(wrapper, params, entry, recook=False)
                apply_line_pose(actor, row, entry, _cfg)
            else:
                params = merge_row_params(parse_params(row.get("params")), entry)
                if not params:
                    apply_params_to_actor(actor, row, entry)
                    snap_mod.set_instance(row_id, actor)
                    return actor
                apply_params_to_houdini_wrapper(wrapper, params, entry, recook=False)
                if placement == "point":
                    ensure_point_hda_params_after_cook(wrapper, row, entry, params)
            snap_mod.set_instance(row_id, actor)
            return actor

        def _hda_done(stats: Dict[str, Any]):
            exec_result["update_params"] += int(stats.get("spawned") or 0)
            skipped = int(stats.get("skipped") or 0)
            if skipped:
                exec_result["errors"] += skipped
                unreal.log_error(
                    f"[euw_recook] HDA param queue skipped {skipped} update(s)"
                )
            exec_result["hda_param_serial"] = {
                "settled": int(stats.get("spawned") or 0),
                "skipped": skipped,
                "recooked": int(stats.get("recooked") or 0),
            }
            _complete_sync()

        return start_serial_hda_param_job(
            pending_hda_params,
            cfg,
            _prepare_hda_update,
            on_done=_hda_done,
        )

    if pending:

        def _spawn_one(row, c):
            return _spawn_tracked(row, c)

        def _finish(stats: Dict[str, Any]):
            exec_result["paced_spawned"] = int(stats.get("spawned") or 0)
            exec_result["paced_skipped"] = int(stats.get("skipped") or 0)
            exec_result["verified"] = int(stats.get("verified") or 0)
            exec_result["recooked"] = int(stats.get("recooked") or 0)
            if _start_hda_param_updates() is None:
                _complete_sync()

        from .cook_serial import destroy_cooldown_ticks

        stub = start_paced_spawn_job(
            pending,
            cfg,
            _spawn_one,
            on_done=_finish,
            cooldown_ticks=destroy_cooldown_ticks(cfg),
        )
        stub.update(
            {
                "mode": "incremental_async",
                "rows": len(rows),
                "diff": counts,
                "detail": detail_lines,
                "exec": exec_result,
                "source": describe_source(),
            }
        )
        return stub

    hda_param_stub = _start_hda_param_updates()
    if hda_param_stub is not None:
        hda_param_stub.update(
            {
                "mode": "incremental_hda_params_async",
                "rows": len(rows),
                "diff": counts,
                "detail": detail_lines,
                "exec": exec_result,
                "source": describe_source(),
            }
        )
        return hda_param_stub
    return _complete_sync()


def _any_tracked_actor_alive(cfg: Dict[str, Any]) -> bool:
    for row_id in snap_mod.all_instance_ids():
        if snap_mod.get_instance(row_id) is not None:
            return True
        if _find_actor_by_id(row_id, cfg) is not None:
            return True
    managed = cfg.get("managed_tag", "EUW_Managed")
    try:
        subsystem = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
        for actor in subsystem.get_all_level_actors():
            if managed in [str(t) for t in actor.tags]:
                return True
    except Exception:
        pass
    return False


def rebuild_full(
    rows: List[Dict[str, Any]] | None = None,
    cfg: Dict[str, Any] | None = None,
    on_done=None,
) -> Dict[str, Any]:
    """
    Destroy all managed actors, spawn all rows, commit snapshot.

    When "hda_serial_cook" is true (default), spawns are paced on Slate ticks
    (gap + short cook wait). Returns immediately with ``async=True``;
    
    "on_done"receives the final summary later.

    """
    from .cook_serial import (
        cook_wait_ticks,
        destroy_cooldown_ticks,
        serial_cook_enabled,
        spawn_gap_ticks,
        start_paced_spawn_job,
        try_process_heu,
        verify_pass_enabled,
    )

    cfg = cfg or load_config()
    if rows is None:
        rows = read_layout_rows()

    snap_mod.clear_state()
    removed = destroy_managed_actors(cfg.get("managed_tag"))
    paced = serial_cook_enabled(cfg)
    unreal.log(
        f"[euw_recook] full rebuild removed {removed}; "
        f"spawning {len(rows)} rows paced={paced} "
        f"serial=1 gap_ticks={spawn_gap_ticks(cfg)} "
        f"cook_wait_ticks={cook_wait_ticks(cfg)} verify={verify_pass_enabled(cfg)}"
    )

    if paced and rows:

        def _spawn_one(row, c):
            return _spawn_tracked(row, c)

        def _finish(stats: Dict[str, Any]):
            snap_mod.commit_snapshot(rows, cfg=cfg)
            summary = {
                "mode": "full",
                "async": False,
                "rows": len(rows),
                "removed": removed,
                "spawned": int(stats.get("spawned") or 0),
                "skipped": int(stats.get("skipped") or 0),
                "verified": int(stats.get("verified") or 0),
                "recooked": int(stats.get("recooked") or 0),
                "serial_cook": True,
                "paced": True,
                "snapshot": snap_mod.snapshot_summary(),
                "data_table": rows[0].get("data_table") if rows else "",
                "source": describe_source(),
            }
            unreal.log(f"[euw_recook] full rebuild done: {summary}")
            if callable(on_done):
                try:
                    on_done(summary)
                except Exception as exc:
                    unreal.log_error(f"[euw_recook] rebuild on_done failed: {exc}")

        base_cool = destroy_cooldown_ticks(cfg)
        cool = max(base_cool, min(24, 6 + int(removed) // 2)) if removed else base_cool
        stub = start_paced_spawn_job(
            rows, cfg, _spawn_one, on_done=_finish, cooldown_ticks=cool
        )
        stub.update(
            {
                "removed": removed,
                "rows": len(rows),
                "serial_cook": True,
                "paced": True,
                "data_table": rows[0].get("data_table") if rows else "",
                "source": describe_source(),
            }
        )
        return stub

    spawned = 0
    skipped = 0
    for i, row in enumerate(rows):
        try:
            if _spawn_tracked(row, cfg):
                spawned += 1
            else:
                skipped += 1
        except Exception as exc:
            skipped += 1
            unreal.log_error(f"[euw_recook] spawn failed id={row.get('id')}: {exc}")
        if (i + 1) % 3 == 0:
            try_process_heu()

    try_process_heu()
    snap_mod.commit_snapshot(rows, cfg=cfg)
    summary = {
        "mode": "full",
        "async": False,
        "rows": len(rows),
        "removed": removed,
        "spawned": spawned,
        "skipped": skipped,
        "serial_cook": False,
        "paced": False,
        "snapshot": snap_mod.snapshot_summary(),
        "data_table": rows[0].get("data_table") if rows else "",
        "source": describe_source(),
    }
    unreal.log(f"[euw_recook] full rebuild done: {summary}")
    if callable(on_done):
        try:
            on_done(summary)
        except Exception as exc:
            unreal.log_error(f"[euw_recook] rebuild on_done failed: {exc}")
    return summary
