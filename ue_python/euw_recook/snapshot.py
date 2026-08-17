"""
In-memory applied layout snapshot + instance index.
Save the “baseline state after the last successful application” for incremental synchronization,
and maintain an in-memory index mapping row_id to live actors.

"""

from __future__ import annotations

from typing import Any, Dict, Optional

import unreal

_applied_rows: Dict[str, Dict[str, Any]] = {}
_instances: Dict[str, Any] = {}

#delete old things
def clear_state() -> None:
    global _applied_rows, _instances
    _applied_rows = {}
    _instances = {}

def has_snapshot() -> bool:
    return bool(_applied_rows)

def get_applied_rows() -> Dict[str, Dict[str, Any]]:
    return dict(_applied_rows)

def get_instance(row_id: str):
    actor = _instances.get(str(row_id))
    if actor is None:
        return None
    try:
        if unreal.SystemLibrary.is_valid(actor):
            return actor
    except Exception:
        pass
    _instances.pop(str(row_id), None)
    return None

def set_instance(row_id: str, actor) -> None:
    _instances[str(row_id)] = actor

def remove_instance(row_id: str) -> None:
    _instances.pop(str(row_id), None)

def all_instance_ids():
    return list(_instances.keys())

def registry_asset_key(row_type: str, cfg: Optional[Dict[str, Any]] = None) -> str:
    if cfg is None:
        from .config import load_config

        cfg = load_config()
    entry = (cfg.get("registry") or {}).get(str(row_type) or "", {}) or {}
    #kind: hda/static mesh
    #asset: /Game/Path/To/Asset
    #forward_axis:+x/+z
    kind = str(entry.get("kind") or "").strip().lower()
    asset = str(entry.get("asset") or "").strip()
    forward_axis = str(entry.get("houdini_forward_axis") or "+x").strip().lower()
    if forward_axis not in ("+x", "+z"):
        forward_axis = "+x"
    return f"{kind}|{asset}|forward={forward_axis}"

def _vec_tuple(v) -> tuple:
    if v is None:
        return (0.0, 0.0, 0.0)
    if hasattr(v, "x"):
        return (float(v.x), float(v.y), float(v.z))
    return (float(v[0]), float(v[1]), float(v[2]))


def _curve_points_sig(row: Dict[str, Any]) -> str:
    pts = row.get("curve_points") or []
    parts = []
    for p in pts:
        if isinstance(p, dict):
            parts.append(
                f"{float(p.get('x', 0)):.2f},{float(p.get('y', 0)):.2f},"
                f"{float(p.get('z', 0)):.2f},{float(p.get('yaw', 0)):.2f}"
            )
        elif hasattr(p, "x"):
            parts.append(f"{float(p.x):.2f},{float(p.y):.2f},{float(p.z):.2f}")
    return ";".join(parts)

def row_to_snapshot(row: Dict[str, Any], cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """
    Used to organize the snapshot structure.

    """
    asset_key = str(row.get("asset_key") or registry_asset_key(str(row.get("type") or ""), cfg))
    placement = str(row.get("placement") or "point")
    return {
        "id": str(row.get("id")),
        "source_id": str(row.get("source_id") or ""),
        "type_local_id": str(row.get("type_local_id") or ""),
        "type": str(row.get("type", "")),
        "placement": placement,
        "row_name": str(row.get("row_name", "")),
        "position": _vec_tuple(row.get("position")),
        "yaw": float(row.get("yaw") or 0.0),
        "length": float(row.get("length") or 0.0),
        "params": str(row.get("params") or ""),
        "curve_sig": _curve_points_sig(row) if placement == "curve" else "",
        "asset_key": asset_key,
        "fingerprint": fingerprint_row(row, asset_key=asset_key),
    }

def fingerprint_row(row: Dict[str, Any], asset_key: str | None = None) -> str:
    """
    Serve for row comparison.
    Use rows from layout reader.

    """
    if asset_key is None:
        asset_key = str(row.get("asset_key") or "")
    placement = str(row.get("placement") or "point")
    px, py, pz = _vec_tuple(row.get("position"))
    yaw = float(row.get("yaw") or 0.0)
    length = float(row.get("length") or 0.0)
    curve_sig = _curve_points_sig(row) if placement == "curve" else ""
    return "|".join(
        [
            str(row.get("type", "")),
            placement,
            f"{px:.3f}",
            f"{py:.3f}",
            f"{pz:.3f}",
            f"{yaw:.3f}",
            f"{length:.4f}",
            curve_sig,
            str(row.get("params") or ""),
            str(asset_key or ""),
        ]
    )

def fingerprint_snapshot(snap: Dict[str, Any]) -> str:
    """
    Serve for snapshot comparison, not for row comparison.
    Use a dictionary that has been normalized and saved in a snapshot
    Fallback for recalculating fingerprints for old snapshots


    """
    px, py, pz = snap.get("position") or (0, 0, 0)
    yaw = float(snap.get("yaw") or 0.0)
    length = float(snap.get("length") or 0.0)
    return "|".join(
        [
            str(snap.get("type", "")),
            str(snap.get("placement") or "point"),
            f"{float(px):.3f}",
            f"{float(py):.3f}",
            f"{float(pz):.3f}",
            f"{yaw:.3f}",
            f"{length:.4f}",
            str(snap.get("curve_sig") or ""),
            str(snap.get("params") or ""),
            str(snap.get("asset_key") or ""),
        ]
    )

def commit_snapshot(rows: list, cfg: Optional[Dict[str, Any]] = None) -> None:
    global _applied_rows
    if cfg is None:
        from .config import load_config

        cfg = load_config()
    _applied_rows = {str(r["id"]): row_to_snapshot(r, cfg) for r in rows}
    unreal.log(f"[euw_recook] snapshot committed: {len(_applied_rows)} rows")

def snapshot_summary() -> str:
    return f"applied_rows={len(_applied_rows)} instances={len(_instances)}"
