"""Read Layout DataTable rows into plain dicts."""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional

import unreal

from .config import load_config

POINT_SCALE = 1.0
_POS_RE = re.compile(
    r"X\s*=\s*([+-]?\d+(?:\.\d+)?)\s*,\s*Y\s*=\s*([+-]?\d+(?:\.\d+)?)\s*,\s*Z\s*=\s*([+-]?\d+(?:\.\d+)?)",
    re.IGNORECASE,
)


def parse_raw_xyz(value: Any) -> tuple[float, float, float]:
    """
    Extract Houdini-space XYZ from DataTable cell (no axis/unit convert).
    from the “position” column of a DataTable
    Type candidates:
    - unreal.Vector
    - Actor has .x/ .y/ .z
    - string: "X=,Y=,Z="
    Read number
    """
    if isinstance(value, unreal.Vector):
        return float(value.x), float(value.y), float(value.z)
    if value is None:
        return 0.0, 0.0, 0.0
    if hasattr(value, "x") and hasattr(value, "y") and hasattr(value, "z"):
        try:
            return float(value.x), float(value.y), float(value.z)
        except Exception:
            return 0.0, 0.0, 0.0
    text = str(value)
    match = _POS_RE.search(text)
    if not match:
        if text.strip() in ("", "0", "None"):
            return 0.0, 0.0, 0.0
        unreal.log_warning(f"[euw_recook] cannot parse position: {text!r}")
        return 0.0, 0.0, 0.0
    return float(match.group(1)), float(match.group(2)), float(match.group(3))


def houdini_position_to_unreal(
    hx: float,
    hy: float,
    hz: float,
    scale: float = 100.0,
    axis_conversion: str | None = "houdini_to_ue",
) -> unreal.Vector:
    """
    Houdini to UE: Y-up to Z-up, m to cm.
    
    """
    if axis_conversion == "houdini_to_ue":
        return unreal.Vector(hx * scale, hz * scale, hy * scale)
    return unreal.Vector(hx * scale, hy * scale, hz * scale)


def parse_position(
    value: Any,
    scale: float = 100.0,
    axis_conversion: str | None = "houdini_to_ue",
) -> unreal.Vector:
    hx, hy, hz = parse_raw_xyz(value)
    return houdini_position_to_unreal(hx, hy, hz, scale=scale, axis_conversion=axis_conversion)

#-----------------------------------------------------------------------------------------------------------
def _world_from_layout_transform(
    local_position: unreal.Vector,
    layout_transform: Any = None,
    layout_offset: Any = None,
) -> unreal.Vector:
    """
    Layout Actor: Base hda.
    Convert Layout-local UE-space position to world-space using the bound actor transform.
    
    """
    if layout_transform is not None:
        for meth in ("transform_location", "transform_position"):
            try:
                return getattr(layout_transform, meth)(local_position)
            except Exception:
                pass

    # however,when I test, I found that this doesn't work,
    # I'm not sure the percent,so:
    # at least, mke the position right
    if layout_offset is not None:
        try:
            return unreal.Vector(
                float(local_position.x) + float(layout_offset.x),
                float(local_position.y) + float(layout_offset.y),
                float(local_position.z) + float(layout_offset.z),
            )
        except Exception:
            pass
    return local_position


def parse_float_cell(value: Any, default: float = 0.0) -> float:
    """
    Make sure the value is a float, or return default.
    Wash DataTable.

    """
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().strip('"')
    if not text or text.lower() in ("none", "null"):
        return default
    try:
        return float(text)
    except Exception:
        unreal.log_warning(f"[euw_recook] cannot parse float: {value!r}")
        return default


def _load_datatable(path: str) -> unreal.DataTable:
    asset = unreal.EditorAssetLibrary.load_asset(path)
    if not asset:
        asset = unreal.load_asset(path)
    if not asset:
        raise RuntimeError(f"DataTable asset not found: {path}")
    if not isinstance(asset, unreal.DataTable):
        raise RuntimeError(f"Asset is not a DataTable: {path} ({type(asset)})")
    return asset


def _columns_as_strings(data_table: unreal.DataTable, column: str) -> Optional[List[str]]:
    try:
        values = unreal.DataTableFunctionLibrary.get_data_table_column_as_string(
            data_table, column
        )
        return [str(v) for v in values]
    except Exception as exc:
        unreal.log_warning(f"[euw_recook] column '{column}' read failed: {exc}")
        return None


def _cell(col: Optional[List[str]], i: int, default: str = "") -> str:
    """
    Prevent situations where, in the current DataTable, 
    a particular column does not have consistent values for certain rows, 
    or where the entire column was not read correctly in the first place.

    """
    if col is None or i >= len(col):
        return default
    return col[i]


def normalize_placement(raw: str, row_type: str = "") -> str:
    """
    Consolidate various possible notations into a unified “placement” semantics.
    
    """
    p = str(raw or "").strip().strip('"').lower()
    if p in ("curve",):
        return "curve"
    if p in ("line", "segment", "edge", "spline"):
        return "line"
    if p in ("point", "pt", "vertex"):
        return "point"
    t = str(row_type).strip().strip('"').lower()
    if t == "road":
        return "line"
    if "pole" in t:
        return "line"
    return "point"


def _params_dict(raw: Any) -> Dict[str, Any]:
    from .param_applier import parse_params

    return parse_params(raw)


def _embedded_points(params: Dict[str, Any]) -> Optional[List[Any]]:
    """
    Set Curve Specifications
    
    """
    pts = params.get("points")
    if isinstance(pts, list) and pts:
        return pts
    return None


def _houdini_dict_to_ue_point(
    pt: Any,
    *,
    scale: float,
    axis_conversion: str,
    default_yaw: float = 0.0,
    layout_transform: Any = None,
    layout_offset: Any = None,
) -> Dict[str, float]:
    if isinstance(pt, dict):
        hx = float(pt.get("x", 0.0) or 0.0)
        hy = float(pt.get("y", 0.0) or 0.0)
        hz = float(pt.get("z", 0.0) or 0.0)
        yaw = float(pt.get("yaw") if pt.get("yaw") is not None else default_yaw)
    elif hasattr(pt, "x"):
        hx, hy, hz = float(pt.x), float(pt.y), float(pt.z)
        yaw = default_yaw
    else:
        hx = hy = hz = 0.0
        yaw = default_yaw
    local = houdini_position_to_unreal(hx, hy, hz, scale=scale, axis_conversion=axis_conversion)
    v = _world_from_layout_transform(local, layout_transform, layout_offset)
    return {"x": float(v.x), "y": float(v.y), "z": float(v.z), "yaw": float(yaw)}


def _is_curve_control_row(row: Dict[str, Any]) -> bool:
    """
    For the old logic, we consider a row to be a curve control point if:

    """
    if str(row.get("placement") or "") != "line":
        return False
    params = _params_dict(row.get("params"))
    if _embedded_points(params) is not None:
        #This means it is a curve row(new logic),not a control point(old logic)
        return False
    if "point_type" in params:
        #point_type: start/end
        return True
    return float(row.get("length") or 0.0) <= 1e-8


def _make_curve_row(
    base: Dict[str, Any],
    *,
    curve_id: str,
    curve_points: List[Dict[str, float]],
    point_ids: List[str],
    params_out: Dict[str, Any],
    row_name: Optional[str] = None,
) -> Dict[str, Any]:
    return {
        "row_name": row_name or str(base.get("row_name") or ""),
        "id": curve_id,
        "type": base.get("type"),
        "placement": "curve",
        "position": base["position"],
        "position_local": base.get("position_local"), #already has func transform position_local to position. but just keep
        "yaw": float(base.get("yaw") or 0.0),
        "length": 0.0,
        "position_raw": base.get("position_raw"),
        "position_scale": base.get("position_scale"),
        "axis_conversion": base.get("axis_conversion"),
        "params": json.dumps(params_out, ensure_ascii=False),
        "data_table": base.get("data_table"),
        "curve_points": curve_points,
        "point_ids": point_ids,
    }


def _curve_id_from_params(
    params: Dict[str, Any],
    row_type: Any,
    counters: Dict[str, int],
) -> str:
    """
    Prefer explicit ids;
    otherwise use a type-local index stable across other types.
    
    """
    for key in ("curve_id", "line_id", "group_id", "stable_id"):
        value = params.get(key)
        if value not in ("", None):
            return str(value)
    t = str(row_type or "unknown")
    idx = counters.get(t, 0)
    counters[t] = idx + 1
    return f"curve_{t}_{idx}"


def fold_curve_groups(
    rows: List[Dict[str, Any]],
    layout_transform: Any = None,
    layout_offset: Any = None,
) -> List[Dict[str, Any]]:
    """
    Normalize line/curve rows into "placement=curve".
    
    """
    out: List[Dict[str, Any]] = []

    #pole_01,pole_02
    curve_counters: Dict[str, int] = {}
    i = 0
    n = len(rows)
    while i < n:
        row = rows[i]
        params0 = _params_dict(row.get("params"))
        embedded = _embedded_points(params0) if str(row.get("placement") or "") == "line" else None

        if embedded is not None:
            scale = float(row.get("position_scale") or 100.0)
            axis = str(row.get("axis_conversion") or "houdini_to_ue")
            yaw0 = float(row.get("yaw") or 0.0)
            curve_points = [
                _houdini_dict_to_ue_point(
                    p,
                    scale=scale,
                    axis_conversion=axis,
                    default_yaw=yaw0,
                    layout_transform=layout_transform,
                    layout_offset=layout_offset,
                )
                for p in embedded
            ]
            merged = {k: v for k, v in params0.items() if k not in ("points", "point_type")}
            curve_id = _curve_id_from_params(params0, row.get("type"), curve_counters)
            out.append(
                _make_curve_row(
                    row,
                    curve_id=curve_id,
                    curve_points=curve_points,
                    point_ids=[str(row.get("id"))],
                    params_out=merged,
                )
            )
            i += 1
            continue
        #---------------The following is the old logic, but since some artists do this, we’ve kept it here.
        # A lot of point lines to create a curve,start with a point with point_type = start, end when end
        if not _is_curve_control_row(row):
            out.append(row)
            i += 1
            continue

        pt0 = str(params0.get("point_type") or "").strip().lower()
        if pt0 != "start":
            unreal.log_warning(
                f"[euw_recook] curve CV without start skipped id={row.get('id')} "
                f"type={row.get('type')} point_type={pt0!r}"
            )
            i += 1
            continue

        group = [row]
        i += 1
        closed = False
        while i < n:
            nxt = rows[i]
            if str(nxt.get("type") or "") != str(row.get("type") or ""):
                break
            if _embedded_points(_params_dict(nxt.get("params"))) is not None:
                break
            if not _is_curve_control_row(nxt):
                break
            group.append(nxt)
            pt = str(_params_dict(nxt.get("params")).get("point_type") or "").strip().lower()
            i += 1
            if pt == "end":
                closed = True
                break

        if not closed:
            unreal.log_warning(
                f"[euw_recook] curve group type={row.get('type')} start={row.get('id')} "
                f"missing end — skipped ({len(group)} points)"
            )
            continue

        start = group[0]
        end = group[-1]

        merged = dict(params0)
        for g in group[1:]:
            for k, v in _params_dict(g.get("params")).items():
                if k in ("point_type", "points"):
                    continue
                if k not in merged or merged.get(k) in ("", None):
                    merged[k] = v
        merged.pop("point_type", None)
        merged.pop("points", None)
        curve_id = _curve_id_from_params(merged, start.get("type"), curve_counters)

        curve_points = []
        point_ids = []
        for g in group:
            pos = g["position"]
            curve_points.append(
                {
                    "x": float(pos.x),
                    "y": float(pos.y),
                    "z": float(pos.z),
                    "yaw": float(g.get("yaw") or 0.0),
                }
            )
            point_ids.append(str(g.get("id")))

        out.append(
            _make_curve_row(
                start,
                curve_id=curve_id,
                curve_points=curve_points,
                point_ids=point_ids,
                params_out=merged,
                row_name=f"{start.get('row_name')}..{end.get('row_name')}",
            )
        )
    return out


def normalize_ids_by_type(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Assign stable per-type identities so global DataTable row shifts do not churn diff."""
    counters: Dict[str, int] = {}
    out: List[Dict[str, Any]] = []
    for row in rows:
        row_type = str(row.get("type") or "unknown").strip() or "unknown"
        idx = counters.get(row_type, 0) + 1
        counters[row_type] = idx
        item = dict(row)
        item["source_id"] = str(row.get("id") or "")
        item["type_local_id"] = str(idx)
        item["id"] = f"{row_type}_{idx}"
        out.append(item)
    return out


def read_layout_rows(
    data_table_path: str | None = None,
    data_table: unreal.DataTable | None = None,
    use_layout_actor: bool = True,
) -> List[Dict[str, Any]]:
    """
    Read Layout DataTable into tool rows.
    this output -> sync.py - > snapshot.py -> row
    
    """
    cfg = load_config()
    pos_scale = float(cfg.get("position_scale", 100.0))
    axis_conversion = str(cfg.get("axis_conversion", "houdini_to_ue"))
    layout_actor = None
    layout_transform = None
    layout_offset = unreal.Vector(0.0, 0.0, 0.0)
    layout_yaw_offset = 0.0

    source_label = ""
    if data_table is not None:
        source_label = data_table.get_path_name()
    elif data_table_path:
        data_table = _load_datatable(data_table_path)
        source_label = data_table_path
    elif use_layout_actor:
        from .layout_source import get_layout_actor, resolve_datatable

        data_table, source_label = resolve_datatable(prefer_layout=True, fallback_config_path=True)
        layout_actor = get_layout_actor()
    else:
        path = cfg["data_table_path"]
        data_table = _load_datatable(path)
        source_label = path

    if layout_actor is not None:
        try:
            layout_transform = layout_actor.get_actor_transform()
        except Exception:
            layout_transform = None
        try:
            layout_offset = layout_actor.get_actor_location()
        except Exception:
            layout_offset = unreal.Vector(0.0, 0.0, 0.0)
        try:
            layout_yaw_offset = float(layout_actor.get_actor_rotation().yaw)
        except Exception:
            layout_yaw_offset = 0.0

    row_names = [str(n) for n in unreal.DataTableFunctionLibrary.get_data_table_row_names(data_table)]
    if not row_names:
        unreal.log_warning(f"[euw_recook] DataTable has no rows: {source_label}")
        return []

    unreal.log(
        f"[euw_recook] reading DataTable: {source_label} ({len(row_names)} rows) "
        f"scale={pos_scale} axis={axis_conversion}"
    )
    if layout_actor is not None:
        unreal.log(
            "[euw_recook] layout world transform: "
            f"actor={layout_actor.get_actor_label()} "
            f"loc=({layout_offset.x:.3f},{layout_offset.y:.3f},{layout_offset.z:.3f}) "
            f"yaw={layout_yaw_offset:.3f}"
        )

    types = _columns_as_strings(data_table, "type") or []
    ids = _columns_as_strings(data_table, "id") or []
    positions = _columns_as_strings(data_table, "position") or []
    placements = _columns_as_strings(data_table, "placement")
    yaws = _columns_as_strings(data_table, "yaw")
    lengths = _columns_as_strings(data_table, "length")
    params_col = _columns_as_strings(data_table, "params")

    #-------------Created Local List------------------------------------------
    rows: List[Dict[str, Any]] = []
    for i, row_name in enumerate(row_names):
        row_type = str(_cell(types, i)).strip('"')
        row_id = str(_cell(ids, i, str(i))).strip('"')
        placement = normalize_placement(_cell(placements, i), row_type)

        pos_raw = _cell(positions, i)
        params_raw = _cell(params_col, i) if params_col is not None else ""
        local_position = parse_position(pos_raw, pos_scale, axis_conversion)
        position = _world_from_layout_transform(local_position, layout_transform, layout_offset)
        yaw = parse_float_cell(_cell(yaws, i), 0.0) + layout_yaw_offset
        length_h = parse_float_cell(_cell(lengths, i), 0.0)

        row = {
            "row_name": row_name,
            "id": row_id,
            "type": row_type,
            "placement": placement,
            "position": position,
            "position_local": local_position,
            "yaw": float(yaw),
            "length": float(length_h),
            "position_raw": pos_raw,
            "position_scale": pos_scale,
            "axis_conversion": axis_conversion,
            "params": params_raw,
            "data_table": source_label,
        }

        if (
            placement == "line"
            and length_h <= 1e-8
            and "point_type" not in _params_dict(params_raw)
            and _embedded_points(_params_dict(params_raw)) is None
        ):
            unreal.log_warning(f"[euw_recook] line id={row_id} length missing/zero")
        rows.append(row)

    folded = normalize_ids_by_type(
        fold_curve_groups(rows, layout_transform=layout_transform, layout_offset=layout_offset)
    )
    n_curve = sum(1 for r in folded if r.get("placement") == "curve")
    if n_curve:
        unreal.log(f"[euw_recook] layout curves: {len(rows)} raw → {len(folded)} rows ({n_curve} curves)")
    return folded
