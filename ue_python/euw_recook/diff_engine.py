"""
Diff current layout rows against applied snapshot (by id).

"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from . import snapshot as snap_mod

@dataclass
class DiffOp:
    op: str  # add | remove | replace | update_transform | update_params | noop
    row_id: str
    row: Dict[str, Any] | None = None
    old: Dict[str, Any] | None = None

def diff_rows(current_rows: List[Dict[str, Any]], cfg: Optional[Dict[str, Any]] = None) -> List[DiffOp]:
    """
    Compare current DataTable rows to last-applied snapshot.

    Registry asset binding is part of identity — rebinding Building_A -> B
    yields "replace" even when layout type/params are unchanged.
    
    """
    from .config import load_config

    cfg = cfg or load_config()
    current_map = {str(r["id"]): r for r in current_rows}
    applied = snap_mod.get_applied_rows()

    ops: List[DiffOp] = []

    for row_id, old in applied.items():
        if row_id not in current_map:
            ops.append(DiffOp(op="remove", row_id=row_id, old=old))

    for row_id, row in current_map.items():
        old = applied.get(row_id)
        new_asset = snap_mod.registry_asset_key(str(row.get("type") or ""), cfg)
        row = dict(row)
        row["asset_key"] = new_asset

        if old is None:
            ops.append(DiffOp(op="add", row_id=row_id, row=row))
            continue

        if str(old.get("type")) != str(row.get("type")):
            ops.append(DiffOp(op="replace", row_id=row_id, row=row, old=old))
            continue

        old_asset = str(old.get("asset_key") or "")
        if old_asset != new_asset:
            ops.append(DiffOp(op="replace", row_id=row_id, row=row, old=old))
            continue

        new_fp = snap_mod.fingerprint_row(row, asset_key=new_asset)
        old_fp = old.get("fingerprint") or snap_mod.fingerprint_snapshot(old)
        if new_fp == old_fp:
            ops.append(DiffOp(op="noop", row_id=row_id, row=row, old=old))
            continue

        placement = str(row.get("placement") or "point")
        old_placement = str(old.get("placement") or "point")
        if placement != old_placement:
            ops.append(DiffOp(op="replace", row_id=row_id, row=row, old=old))
            continue

        old_pos = tuple(old.get("position") or (0, 0, 0))
        pos = row["position"]
        new_pos = (float(pos.x), float(pos.y), float(pos.z))
        pos_changed = any(abs(a - b) > 1e-3 for a, b in zip(old_pos, new_pos))

        if placement == "line":
            old_yaw = float(old.get("yaw") or 0.0)
            new_yaw = float(row.get("yaw") or 0.0)
            old_len = float(old.get("length") or 0.0)
            new_len = float(row.get("length") or 0.0)
            pose_changed = abs(old_yaw - new_yaw) > 1e-3 or abs(old_len - new_len) > 1e-4
            pos_changed = pos_changed or pose_changed
        elif placement == "curve":
            from .snapshot import _curve_points_sig

            old_sig = str(old.get("curve_sig") or "")
            new_sig = _curve_points_sig(row)
            pos_changed = pos_changed or (old_sig != new_sig)

        params_changed = str(old.get("params") or "") != str(row.get("params") or "")

        if pos_changed:
            ops.append(DiffOp(op="update_transform", row_id=row_id, row=row, old=old))
        if params_changed:
            ops.append(DiffOp(op="update_params", row_id=row_id, row=row, old=old))
        if not pos_changed and not params_changed:
            ops.append(DiffOp(op="noop", row_id=row_id, row=row, old=old))

    return ops

def summarize_ops(ops: List[DiffOp]) -> Dict[str, int]:
    counts: Dict[str, int] = {}
    for op in ops:
        counts[op.op] = counts.get(op.op, 0) + 1
    return counts

def _parse_params_loose(raw: Any) -> Dict[str, Any]:
    """
    {"height": 10, "color": [1,0,0]}

    """
    text = str(raw or "").strip()
    if not text:
        return {}
    if '""' in text:
        text = text.replace('""', '"')
    if text.startswith('"') and text.endswith('"'):
        text = text[1:-1]
    try:
        data = json.loads(text)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}

def _fmt_val(v: Any) -> str:
    """
    color: [1.000,0.000,0.000] → [0.200,0.500,1.000]

    """
    if isinstance(v, float):
        return f"{v:g}"
    if isinstance(v, (list, tuple)):
        try:
            return "[" + ",".join(f"{float(x):.3f}" for x in v[:4]) + "]"
        except Exception:
            return str(v)
    return str(v)

def _params_delta(old_raw: Any, new_raw: Any) -> str:
    old_p = _parse_params_loose(old_raw)
    new_p = _parse_params_loose(new_raw)
    keys = sorted(set(old_p) | set(new_p))
    parts: List[str] = []
    for k in keys:
        a, b = old_p.get(k), new_p.get(k)
        if a != b:
            parts.append(f"{k} {_fmt_val(a)}→{_fmt_val(b)}")
    if parts:
        return ", ".join(parts)
    # JSON text changed but keys equal
    return "params text changed"

def _pos_tuple(row_or_snap: Optional[Dict[str, Any]], prefer_row: bool = True) -> Tuple[float, float, float]:
    if not row_or_snap:
        return (0.0, 0.0, 0.0)
    pos = row_or_snap.get("position")
    if pos is None:
        return (0.0, 0.0, 0.0)
    if hasattr(pos, "x"):
        return (float(pos.x), float(pos.y), float(pos.z))
    try:
        return (float(pos[0]), float(pos[1]), float(pos[2]))
    except Exception:
        return (0.0, 0.0, 0.0)

def describe_op(op: DiffOp) -> str:
    """
    One-line description for a single DiffOp.
    
    """
    typ = ""
    if op.row:
        typ = str(op.row.get("type") or "")
    elif op.old:
        typ = str(op.old.get("type") or "")
    head = f"id={op.row_id}" + (f" {typ}" if typ else "")

    if op.op == "noop":
        return f"{head}  pass"
    if op.op == "add":
        return f"{head}  add (spawn)"
    if op.op == "remove":
        return f"{head}  remove"
    if op.op == "replace":
        old_t = str((op.old or {}).get("type") or "")
        old_a = str((op.old or {}).get("asset_key") or "")
        new_a = str((op.row or {}).get("asset_key") or "")
        if old_t != typ:
            return f"{head}  replace type {old_t}→{typ}"
        if old_a != new_a:
            return f"{head}  replace asset {old_a}→{new_a}"
        return f"{head}  replace"
    if op.op == "update_transform":
        if str((op.row or {}).get("placement") or "") == "line":
            old_p = _pos_tuple(op.old)
            new_p = _pos_tuple(op.row)
            oy = float((op.old or {}).get("yaw") or 0.0)
            ny = float((op.row or {}).get("yaw") or 0.0)
            ol = float((op.old or {}).get("length") or 0.0)
            nl = float((op.row or {}).get("length") or 0.0)
            return (
                f"{head}  update_transform(line)  "
                f"pos=({old_p[0]:.1f},{old_p[1]:.1f},{old_p[2]:.1f}) yaw={oy:.1f} L={ol:.2f} ⇒ "
                f"pos=({new_p[0]:.1f},{new_p[1]:.1f},{new_p[2]:.1f}) yaw={ny:.1f} L={nl:.2f}"
            )
        old_p = _pos_tuple(op.old)
        new_p = _pos_tuple(op.row)
        return (
            f"{head}  update_transform  "
            f"({old_p[0]:.1f},{old_p[1]:.1f},{old_p[2]:.1f})→"
            f"({new_p[0]:.1f},{new_p[1]:.1f},{new_p[2]:.1f})"
        )
    if op.op == "update_params":
        delta = _params_delta((op.old or {}).get("params"), (op.row or {}).get("params"))
        return f"{head}  update_params  {delta}"
    return f"{head}  {op.op}"

def format_diff_lines(ops: List[DiffOp]) -> List[str]:
    """
    Stable order: removes first; ids compared as strings (curve_* vs numeric).
    
    """
    def sort_key(op: DiffOp):
        return (0 if op.op == "remove" else 1, str(op.row_id))

    return [describe_op(op) for op in sorted(ops, key=sort_key)]

def log_diff_detail(ops: List[DiffOp], log_fn=None) -> List[str]:
    """
    Print one line per op. 
    log_fn(msg) defaults to unreal.log.

    """
    import unreal

    lines = format_diff_lines(ops)
    emit = log_fn or (lambda m: unreal.log(f"[euw_recook] {m}"))
    emit(f"diff detail ({len(lines)} ops):")
    for line in lines:
        emit(f"  {line}")
    return lines
