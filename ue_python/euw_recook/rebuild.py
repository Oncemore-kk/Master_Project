"""
The door for EUW Recook toolkit.

Main entry point for EUW Recook toolkit.
Public entry points: dump / full rebuild / incremental sync.
"""

from __future__ import annotations

import importlib
import sys
from typing import Any, Dict, List

import unreal

from .layout_reader import read_layout_rows
from .layout_source import describe_source
from .sync import rebuild_full, sync_from_layout


def reload_modules() -> None:
    """
    Before reloading the module, close the old panel first.
    Otherwise, even though the references in Python have been cleared,
    the old window itself in Windows will still be open.
    """
    mod = sys.modules.get("euw_recook.panel")
    if mod is not None:
        shutdown = getattr(mod, "_shutdown_panel", None)
        if callable(shutdown):
            try:
                shutdown()
            except Exception:
                pass

    cook_mod = sys.modules.get("euw_recook.cook_serial")
    if cook_mod is not None:
        cancel = getattr(cook_mod, "cancel_spawn_queue", None)
        if callable(cancel):
            try:
                cancel()
            except Exception:
                pass

    names = [
        "euw_recook.config",
        "euw_recook.asset_browser",
        "euw_recook.cook_serial",
        "euw_recook.type_params",
        "euw_recook.layout_reader",
        "euw_recook.layout_source",
        "euw_recook.houdini_params",
        "euw_recook.param_applier",
        "euw_recook.instance_manager",
        "euw_recook.snapshot",
        "euw_recook.diff_engine",
        "euw_recook.sync",
        "euw_recook.panel",
        "euw_recook.install",
        "euw_recook.rebuild",
        "euw_recook",
    ]
    for name in names:
        mod = sys.modules.get(name)
        if mod is not None:
            importlib.reload(mod)
    unreal.log("[euw_recook] modules reloaded")


def dump_layout(data_table_path: str | None = None) -> List[Dict[str, Any]]:
    """
    Read the DataTable output from the currently bound Layout HDA
    and print the key information for each row to the UE log.

    """
    unreal.log(f"[euw_recook] source: {describe_source()}")
    rows = read_layout_rows(data_table_path=data_table_path)
    scale = rows[0]["position_scale"] if rows else 1.0
    unreal.log(
        f"[euw_recook] dump_layout: {len(rows)} rows "
        f"(position_scale={scale} axis={rows[0].get('axis_conversion') if rows else ''})"
    )
    for row in rows:
        pos = row["position"]
        unreal.log(
            f"  id={row['id']} type={row['type']} "
            f"pos=({pos.x:.3f},{pos.y:.3f},{pos.z:.3f}) "
            f"params={row.get('params')!r} row={row['row_name']}"
        )
    return rows


def rebuild_from_layout(data_table_path: str | None = None, on_done=None) -> Dict[str, Any]:
    """
    Force full rebuild + commit snapshot (fallback / first populate).
    
    """
    unreal.log(f"[euw_recook] source: {describe_source()}")
    rows = read_layout_rows(data_table_path=data_table_path)
    return rebuild_full(rows=rows, on_done=on_done)


def sync_layout(
    data_table_path: str | None = None,
    force_full: bool = False,
    on_done=None,
) -> Dict[str, Any]:
    """Incremental sync by id (default). Use force_full=True for full rebuild."""
    return sync_from_layout(
        data_table_path=data_table_path, force_full=force_full, on_done=on_done
    )
