"""
Read / write Layout HDA parameters via Houdini API.

"""

from __future__ import annotations

import gzip
import os
import re
import tempfile
from typing import Any, Callable, Dict, List, Optional

import unreal

from .config import load_config
from .layout_source import get_layout_actor, get_wrapper, set_layout_auto, set_layout_from_selection

# Keep cook callback refs alive.
_g_cook_callbacks: List[Any] = []


_g_range_cache_key: Optional[str] = None
_g_range_cache: Dict[str, Dict[str, float]] = {}

def _filter_cfg() -> Dict[str, Any]:
    cfg = load_config()
    return cfg.get("param_filter") or {}

def _normalize_name(name: str) -> str:
    return str(name).strip()

def _try_prop(obj: Any, *names: str, default: Any = None) -> Any:
    """
    2 ways to try to read a UPROPERTY
    Data retrieval isn't that stable.

    """
    if obj is None:
        return default
    for name in names:
        try:
            # get from ue editor property
            return obj.get_editor_property(name)
        except Exception:
            pass
        try:
            # get from attribute
            return getattr(obj, name)
        except Exception:
            pass
    return default

def _layout_hac() -> Optional[Any]:
    """
    Find the HoudiniAssetComponent corresponding to the currently bound Layout/Base HDA
    
    """
    try:
        wrapper = get_wrapper()
        if wrapper is not None:
            hac = wrapper.get_houdini_asset_component()
            if hac and unreal.SystemLibrary.is_valid(hac):
                return hac
    except Exception:
        pass

    actor = get_layout_actor()
    if actor is None:
        return None
    try:
        cls = unreal.HoudiniAssetComponent
        comp = actor.get_component_by_class(cls)
        if comp and unreal.SystemLibrary.is_valid(comp):
            return comp
    except Exception:
        pass
    try:
        for c in actor.get_components_by_class(unreal.ActorComponent):
            if c and "HoudiniAssetComponent" in c.get_class().get_name():
                return c
    except Exception:
        pass
    return None

def _export_object_text(obj: Any) -> str:
    """
    Export a UObject to T3D/text. 
    
    """
    if obj is None:
        return ""
    path = os.path.join(tempfile.gettempdir(), "euw_heu_param_export.t3d")
    try:
        if os.path.isfile(path):
            os.remove(path)
    except Exception:
        pass

    try:
        task = unreal.AssetExportTask()
        task.object = obj
        task.filename = path
        task.automated = True
        task.prompt = False
        task.replace_identical = True
        try:
            task.exporter = None
        except Exception:
            pass
        ok = bool(unreal.Exporter.run_asset_export_task(task))
        if (not ok or not os.path.isfile(path)) and hasattr(unreal, "ObjectExporterT3D"):
            try:
                task.exporter = unreal.ObjectExporterT3D()
                ok = bool(unreal.Exporter.run_asset_export_task(task))
            except Exception:
                ok = False
        if not os.path.isfile(path):
            return ""
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            return f.read()
    except Exception as exc:
        unreal.log_warning(f"[euw_recook] export_object_text failed: {exc}")
        return ""

_RE_BEGIN_PARAM = re.compile(
    r"Begin\s+Object[^\n]*Class=/Script/HoudiniEngineRuntime\.HoudiniParameter(Float|Int)\b[^\n]*",
    re.IGNORECASE,
)
# how to automatically identify parameter names and UIMin/UIMax/Min/Max
# Known bt test
_RE_NAME = re.compile(r'^\s*Name\s*=\s*"([^"]+)"', re.MULTILINE)
# Slider's Min
_RE_UIMIN = re.compile(r"^\s*UIMin\s*=\s*([-+0-9.eE]+)", re.MULTILINE)
_RE_UIMAX = re.compile(r"^\s*UIMax\s*=\s*([-+0-9.eE]+)", re.MULTILINE)
# True value's Min
_RE_MIN = re.compile(r"^\s*Min\s*=\s*([-+0-9.eE]+)", re.MULTILINE)
_RE_MAX = re.compile(r"^\s*Max\s*=\s*([-+0-9.eE]+)", re.MULTILINE)
_RE_END = re.compile(r"^\s*End\s+Object\b", re.MULTILINE | re.IGNORECASE)

def _parse_ranges_from_t3d(text: str) -> Dict[str, Dict[str, float]]:
    """
    t3d: Text Serialization Export Formats for Unreal Objects.
    Parse UIMin/UIMax (or Min/Max) out of exported HoudiniParameterFloat/Int blocks.
    
    """
    if not text:
        return {}
    out: Dict[str, Dict[str, float]] = {}
    for m in _RE_BEGIN_PARAM.finditer(text):
        kind = m.group(1).lower()  
        start = m.end()
        end_m = _RE_END.search(text, start)
        block = text[start : end_m.start()] if end_m else text[start : start + 4000]

        name_m = _RE_NAME.search(block)
        if not name_m:
            continue
        name = _normalize_name(name_m.group(1))
        if not name:
            continue

        lo_m = _RE_UIMIN.search(block) or _RE_MIN.search(block)
        hi_m = _RE_UIMAX.search(block) or _RE_MAX.search(block)
        if not lo_m and not hi_m:
            continue

        rng: Dict[str, float] = {}
        try:
            if lo_m:
                lo = float(lo_m.group(1))
                rng["min"] = float(int(lo)) if kind == "int" else lo
            if hi_m:
                hi = float(hi_m.group(1))
                rng["max"] = float(int(hi)) if kind == "int" else hi
        except Exception:
            continue
        if not rng:
            continue
        out[name] = rng
        out[name.lower()] = rng
    return out

_RE_HDA_PARM = re.compile(r"parm\s*\{(?P<body>(?:[^{}]|\{[^{}]*\})*)\}", re.IGNORECASE | re.DOTALL,)
_RE_HDA_NAME = re.compile(r'\bname\s+(?:"([^"]+)"|([^\s\{\}]+))', re.IGNORECASE)
_RE_HDA_RANGE = re.compile(r"\brange\s*\{\s*([-+0-9.eE]+)\s+([-+0-9.eE]+)\s*\}",re.IGNORECASE,)

def _parse_ranges_from_hda_blob(data: bytes) -> Dict[str, Dict[str, float]]:
    """
    Implement parm { ... range { a b } } -> name -> {min,max}
    
    
    """
    if not data:
        return {}
    if data[:2] == b"\x1f\x8b":
        try:
            data = gzip.decompress(data)
        except Exception:
            pass
    
    try:
        text = data.decode("utf-8", errors="ignore")
    except Exception:
        # Prefer latin-1 so binary CPIO still yields ASCII DialogScript fragments
        text = data.decode("latin-1", errors="ignore")

    out: Dict[str, Dict[str, float]] = {}
    for m in _RE_HDA_PARM.finditer(text):
        body = m.group("body")
        nm = _RE_HDA_NAME.search(body)
        rm = _RE_HDA_RANGE.search(body)
        if not nm or not rm:
            continue
        name = _normalize_name(nm.group(1) or nm.group(2) or "")
        if not name:
            continue
        try:
            lo = float(rm.group(1))
            hi = float(rm.group(2))
        except Exception:
            continue
        rng = {"min": lo, "max": hi}
        out[name] = rng
        out[name.lower()] = rng
    return out

def _layout_hda_file_path() -> Optional[str]:
    """
    Resolve source .hda path from the Layout asset.
    
    
    """
    hac = _layout_hac()
    if hac is None:
        return None
    asset = _try_prop(hac, "houdini_asset", "HoudiniAsset")
    if asset is None:
        return None

    path = _try_prop(asset, "asset_file_name", "AssetFileName", default="") or ""
    path = str(path).strip()
    if path and os.path.isfile(path):
        return path

    # AssetImportData often still points at the original file
    aid = _try_prop(asset, "asset_import_data", "AssetImportData")
    if aid is not None:
        for meth in ("get_first_filename", "get_source_filename"):
            try:
                fn = getattr(aid, meth)()
                fn = str(fn or "").strip()
                if fn and os.path.isfile(fn):
                    return fn
            except Exception:
                pass
        try:
            sources = aid.get_editor_property("source_data")
            # UAssetImportData structures vary by engine version
            if sources is not None:
                for s in list(sources) if hasattr(sources, "__iter__") else [sources]:
                    for key in ("source_file_path", "relative_filename", "file_path"):
                        try:
                            fn = str(s.get_editor_property(key) or "").strip()
                            if fn and os.path.isfile(fn):
                                return fn
                        except Exception:
                            pass
        except Exception:
            pass
    return path if path else None

def collect_hda_param_ranges(force_refresh: bool = False) -> Dict[str, Dict[str, float]]:
    """
    Map parameter name -> {min,max} for the bound Layout HDA.

    HEU stores ranges on "UHoudiniParameterFloat/Int" as seems like protected UPROPERTY
    (UIMin/UIMax) 
    ->   get_editor_property cannot read them 
    that is why earlier attempts reported "hda = MISSING" while UE Details still showed 0.1 - 4.

    Instead:
      1) export the hac actor to T3D text ( Let all things be exported)
      2) parse the source ".hda" DialogScript "range { min max }" blocks.

    """
    global _g_range_cache_key, _g_range_cache

    hac = _layout_hac()
    actor = get_layout_actor()
    cache_key = ""
    try:
        if hac is not None:
            cache_key = str(hac.get_path_name())
        elif actor is not None:
            cache_key = str(actor.get_path_name())
    except Exception:
        cache_key = ""

    # The same HDA + already been resolved -> don't repeat the process, just return the cached result.
    if not force_refresh and cache_key and cache_key == _g_range_cache_key and _g_range_cache:
        return dict(_g_range_cache)

    out: Dict[str, Dict[str, float]] = {}

    # 1) T3D export of HAC (preferred, live)
    if hac is not None:
        text = _export_object_text(hac)
        out = _parse_ranges_from_t3d(text)
        if not out and actor is not None:
            text = _export_object_text(actor)
            out = _parse_ranges_from_t3d(text)

        
        if not out:
            try:
                classes = []
                for cname in ("HoudiniParameterFloat", "HoudiniParameterInt"):
                    try:
                        classes.append(getattr(unreal, cname))
                    except Exception:
                        pass
                merged = ""
                for cls in classes:
                    for obj in unreal.ObjectIterator(cls):
                        try:
                            if obj.get_outer() != hac:
                                continue
                        except Exception:
                            continue
                        chunk = _export_object_text(obj)
                        if chunk:
                            merged += "\n" + chunk
                if merged:
                    out = _parse_ranges_from_t3d(merged)
            except Exception as exc:
                unreal.log_warning(f"[euw_recook] per-param export failed: {exc}")

    # 2) Fallback: parse source HDA on disk
    if not out:
        hda_path = _layout_hda_file_path()
        if hda_path and os.path.isfile(hda_path):
            try:
                with open(hda_path, "rb") as f:
                    blob = f.read()
                out = _parse_ranges_from_hda_blob(blob)
                if out:
                    unreal.log(f"[euw_recook] param ranges from HDA file: {hda_path} ({len(out)} keys)")
            except Exception as exc:
                unreal.log_warning(f"[euw_recook] failed reading HDA '{hda_path}': {exc}")
        elif hda_path:
            unreal.log_warning(f"[euw_recook] Layout HDA file missing: {hda_path}")

    if not out:
        unreal.log_warning(
            "[euw_recook] collect_hda_param_ranges: could not read UIMin/UIMax "
            "(HEU fields are protected; T3D export / HDA parse both failed)"
        )
    else:
        unreal.log(f"[euw_recook] collect_hda_param_ranges: loaded {len(out)} map keys")

    _g_range_cache_key = cache_key
    _g_range_cache = dict(out)
    return dict(out)

def is_param_allowed(name: str) -> bool:
    """
    Allowlist / prefix policy from registry.json ``param_filter``.
    Current contract only supports ``mode=allowlist``.
    
    """
    name = _normalize_name(name)
    lower = name.lower()
    fcfg = _filter_cfg()
    mode = str(fcfg.get("mode", "allowlist")).lower()

    allow_prefixes = [str(x).lower() for x in (fcfg.get("allow_prefixes") or [])]
    deny_prefixes = [str(x).lower() for x in (fcfg.get("deny_prefixes") or [])]
    if any(lower.startswith(p) for p in deny_prefixes):
        return False

    if mode != "allowlist":
        unreal.log_warning(
            f"[euw_recook] unsupported param_filter.mode={mode!r}; fallback to allowlist"
        )
    return any(lower.startswith(p) for p in allow_prefixes)

def resolve_ui_spec(
    name: str,
    kind: str,
    values: List[Any],
    hda_range: Optional[Dict[str, float]] = None,
) -> Dict[str, Any]:
    """
    create UI Specification
    
    """
    ui: Dict[str, Any] = {}
    if hda_range:
        if "min" in hda_range:
            ui["min"] = hda_range["min"]
        if "max" in hda_range:
            ui["max"] = hda_range["max"]

    lower_name = name.lower()
    out_kind = kind
    widget = ""

    # Color float3/4
    if kind == "float" and len(values) >= 3 and "color" in lower_name:
        widget = "color"

    # Bool / 0-1 toggle
    if not widget and kind == "bool":
        widget = "bool"
    if not widget and kind == "int":
        lo = ui.get("min")
        hi = ui.get("max")
        if lo is not None and hi is not None and int(lo) == 0 and int(hi) == 1:
            widget = "bool_int"
        elif values and all(int(v) in (0, 1) for v in values) and lower_name in {
            "display",
            "tdisplay",
            "renderable",
            "picking",
            "caching",
            "pathorient",
        }:
            widget = "bool_int"

    if not widget:
        if out_kind == "float":
            widget = "float_slider"
        elif out_kind == "int":
            widget = "int_slider"
        elif out_kind == "bool":
            widget = "bool"
        else:
            widget = "string"

    cur = values[0] if values else 0
    if widget == "color":
        ui.update({"widget": "color", "kind": "float", "size": max(len(values), 3)})
    elif widget == "float_slider":
        # Match Details defaults when HDA has no range: 0..10
        lo = float(ui["min"]) if "min" in ui else 0.0
        hi = float(ui["max"]) if "max" in ui else 10.0
        if lo > hi:
            lo, hi = hi, lo
        span = abs(hi - lo)
        if span <= 0:
            hi = lo + 1.0
            span = 1.0
        if span < 1.0:
            step = max(span / 100.0, 0.01)
        elif span <= 20.0:
            step = 0.1
        else:
            step = 0.5
        ui.update({"widget": widget, "kind": "float", "min": lo, "max": hi, "step": step})
    elif widget == "int_slider":
        lo = int(ui["min"]) if "min" in ui else 0
        hi = int(ui["max"]) if "max" in ui else max(int(cur) + 10, 10)
        if lo > hi:
            lo, hi = hi, lo
        ui.update({"widget": widget, "kind": "int", "min": lo, "max": hi, "step": 1})
    elif widget in ("bool", "bool_int", "checkbox"):
        ui.update(
            {
                "widget": "bool_int" if out_kind == "int" else "bool",
                "kind": out_kind,
                "min": 0,
                "max": 1,
            }
        )
    else:
        ui.update({"widget": widget, "kind": out_kind})
    return ui

def _tuple_kind(param_tuple: unreal.HoudiniParameterTuple) -> str:
    try:
        if param_tuple.bool_values and len(param_tuple.bool_values) > 0:
            return "bool"
    except Exception:
        pass
    try:
        if param_tuple.float_values and len(param_tuple.float_values) > 0:
            return "float"
    except Exception:
        pass
    try:
        if param_tuple.int32_values and len(param_tuple.int32_values) > 0:
            return "int"
    except Exception:
        pass
    try:
        if param_tuple.string_values and len(param_tuple.string_values) > 0:
            return "string"
    except Exception:
        pass
    return "unknown"

def list_parameters(include_hidden: bool = False) -> List[Dict[str, Any]]:
    """
    Return param descriptors. 

    include_hidden for debug
    
    """
    # Console / panel may call this before Bind -> try selection then Auto
    ensure_layout_bound(prefer_selection=True)
    wrapper = get_wrapper()
    if wrapper is None:
        raise RuntimeError("No Layout HDA bound. Select one and call set_layout_from_selection().")

    raw = wrapper.get_parameter_tuples()
    if not raw:
        return []

    hda_ranges = collect_hda_param_ranges()

    result: List[Dict[str, Any]] = []
    for name, param_tuple in raw.items():
        name_str = _normalize_name(str(name))
        if not include_hidden and not is_param_allowed(name_str):
            continue
        # when include_hidden=True we still skip completely empty/unknown
        kind = _tuple_kind(param_tuple)
        if kind == "unknown":
            continue
        entry: Dict[str, Any] = {"name": name_str, "kind": kind, "size": 1, "values": []}
        if kind == "bool":
            entry["values"] = [bool(v) for v in param_tuple.bool_values]
        elif kind == "float":
            entry["values"] = [float(v) for v in param_tuple.float_values]
        elif kind == "int":
            entry["values"] = [int(v) for v in param_tuple.int32_values]
        elif kind == "string":
            entry["values"] = [str(v) for v in param_tuple.string_values]
        entry["size"] = len(entry["values"])
        rng = hda_ranges.get(name_str) or hda_ranges.get(name_str.lower())
        entry["ui"] = resolve_ui_spec(name_str, kind, entry["values"], hda_range=rng)
        result.append(entry)

    result.sort(key=lambda e: e["name"].lower())
    return result

def _hac_parameter_list() -> List[Any]:
    """
    Raw ``UHoudiniParameter`` objects from the bound Layout HAC.

    Parameters seems to be  a protected UPROPERTY -> get_editor_property usually fails.
    Fall back to ObjectIterator over parameter subclasses.

    """
    hac = _layout_hac()
    if hac is None:
        return []

    # 1) direct property (works only if reflection allows)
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

    # 2) ObjectIterator by subclass (outer == HAC)
    class_names = (
        "HoudiniParameter",
        "HoudiniParameterFloat",
        "HoudiniParameterInt",
        "HoudiniParameterString",
        "HoudiniParameterToggle",
        "HoudiniParameterColor",
        "HoudiniParameterChoice",
        "HoudiniParameterFolder",
        "HoudiniParameterFolderList",
        "HoudiniParameterButton",
        "HoudiniParameterLabel",
        "HoudiniParameterMultiParm",
        "HoudiniParameterSeparator",
        "HoudiniParameterFile",
        "HoudiniParameterRamp",
    )
    found: List[Any] = []
    seen: set[int] = set()
    for cname in class_names:
        cls = getattr(unreal, cname, None)
        if cls is None:
            continue
        try:
            for obj in unreal.ObjectIterator(cls):
                try:
                    if obj.get_outer() != hac:
                        continue
                except Exception:
                    continue
                oid = id(obj)
                if oid in seen:
                    continue
                seen.add(oid)
                found.append(obj)
        except Exception:
            continue

    if found:
        unreal.log(f"[euw_recook] HAC params via ObjectIterator: {len(found)}")
    else:
        unreal.log_warning(
            "[euw_recook] HAC Parameters unreadable (protected UPROPERTY / empty iterator)"
        )
    return found

def _build_hac_index(
    hac_params: List[Any],
) -> tuple[Dict[int, Any], Dict[str, Any], Dict[str, int]]:
    """
    parm_id -> object, 
    lower(name) -> object, 
    lower(name) -> flat array index.
    
    """
    by_id: Dict[int, Any] = {}
    by_name: Dict[str, Any] = {}
    order: Dict[str, int] = {}
    for i, p in enumerate(hac_params):
        pid = _try_prop(p, "parm_id", "ParmId")
        if pid is not None:
            try:
                by_id[int(pid)] = p
            except (TypeError, ValueError):
                pass
        name = str(_try_prop(p, "name", "Name") or "").strip()
        if name:
            by_name[name.lower()] = p
            order[name.lower()] = i
    return by_id, by_name, order

def _hac_parm_type_name(param_obj: Any) -> str:
    pt = _try_prop(param_obj, "parm_type", "ParmType")
    if pt is not None:
        try:
            return str(pt).split(".")[-1].upper()
        except Exception:
            pass
    cls = param_obj.get_class().get_name().upper()
    if "FOLDERLIST" in cls:
        return "FOLDERLIST"
    if "PARAMETERFOLDER" in cls or cls.endswith("FOLDER"):
        return "FOLDER"
    return cls

def _folder_path_labels(param_obj: Any, by_id: Dict[int, Any]) -> List[str]:
    """
    Reconstruct the list of folder path labels where this parameter is located.
    
    """
    labels: List[str] = []
    parent_id = _try_prop(param_obj, "parent_parm_id", "ParentParmId", default=-1)
    try:
        parent_id = int(parent_id)
    except (TypeError, ValueError):
        parent_id = -1

    seen: set[int] = set()
    while parent_id >= 0 and parent_id not in seen:
        seen.add(parent_id)
        parent = by_id.get(parent_id)
        if parent is None:
            break
        ptype = _hac_parm_type_name(parent)
        if "FOLDER" in ptype and "FOLDERLIST" not in ptype:
            label = str(_try_prop(parent, "label", "Label") or "").strip()
            if not label:
                label = str(_try_prop(parent, "name", "Name") or "").strip()
            if label:
                labels.append(label)
        nxt = _try_prop(parent, "parent_parm_id", "ParentParmId", default=-1)
        try:
            parent_id = int(nxt)
        except (TypeError, ValueError):
            parent_id = -1

    labels.reverse()
    return labels

_RE_T3D_PARAM_OBJ = re.compile(
    r"Begin\s+Object[^\n]*Class=/Script/HoudiniEngineRuntime\.HoudiniParameter"
    r"(?P<cls>\w+)[^\n]*\n(?P<body>.*?)(?:^\s*End\s+Object\b)",
    re.IGNORECASE | re.MULTILINE | re.DOTALL,
)
_RE_T3D_FIELD = {
    "name": re.compile(r'^\s*Name\s*=\s*"([^"]*)"', re.MULTILINE),
    "label": re.compile(r'^\s*Label\s*=\s*"([^"]*)"', re.MULTILINE),
    "parm_id": re.compile(r"^\s*ParmId\s*=\s*(-?\d+)", re.MULTILINE),
    "parent_id": re.compile(r"^\s*ParentParmId\s*=\s*(-?\d+)", re.MULTILINE),
    "child_index": re.compile(r"^\s*ChildIndex\s*=\s*(-?\d+)", re.MULTILINE),
    "parm_type": re.compile(r"^\s*ParmType\s*=\s*([^\s\n]+)", re.MULTILINE),
}

def _parse_param_metas_from_t3d(text: str) -> List[Dict[str, Any]]:
    """
    Parse Name / Label / ParmId / ParentParmId / ParmType from T3D export.
    
    """
    if not text:
        return []
    out: List[Dict[str, Any]] = []
    for m in _RE_T3D_PARAM_OBJ.finditer(text):
        cls = m.group("cls")
        body = m.group("body")
        name_m = _RE_T3D_FIELD["name"].search(body)
        if not name_m:
            continue
        name = _normalize_name(name_m.group(1))
        label_m = _RE_T3D_FIELD["label"].search(body)
        pid_m = _RE_T3D_FIELD["parm_id"].search(body)
        parent_m = _RE_T3D_FIELD["parent_id"].search(body)
        child_m = _RE_T3D_FIELD["child_index"].search(body)
        type_m = _RE_T3D_FIELD["parm_type"].search(body)
        ptype = ""
        if type_m:
            ptype = str(type_m.group(1)).split("::")[-1].upper()
        if not ptype:
            ptype = cls.upper()
            if ptype.endswith("FOLDERLIST"):
                ptype = "FOLDERLIST"
            elif ptype.endswith("FOLDER"):
                ptype = "FOLDER"
        meta = {
            "name": name,
            "label": (label_m.group(1).strip() if label_m else name),
            "parm_id": int(pid_m.group(1)) if pid_m else -1,
            "parent_id": int(parent_m.group(1)) if parent_m else -1,
            "child_index": int(child_m.group(1)) if child_m else 0,
            "parm_type": ptype,
            "index": len(out),
        }
        out.append(meta)
    return out

def _hac_param_metas_via_t3d() -> List[Dict[str, Any]]:
    """
    Export HAC (or its parameter objects) to T3D to read protected folder fields.
    
    """
    hac = _layout_hac()
    if hac is None:
        return []

    text = _export_object_text(hac)
    metas = _parse_param_metas_from_t3d(text)
    if metas:
        unreal.log(f"[euw_recook] HAC param metas from HAC T3D: {len(metas)}")
        return metas

    # Per-object export (HAC dump sometimes omits nested instanced UObjects)
    merged = ""
    objs = _hac_parameter_list()
    for obj in objs:
        chunk = _export_object_text(obj)
        if chunk:
            merged += "\n" + chunk
    metas = _parse_param_metas_from_t3d(merged)
    if metas:
        unreal.log(f"[euw_recook] HAC param metas from per-param T3D: {len(metas)}")
    return metas

def _folder_path_from_metas(
    meta: Dict[str, Any],
    by_id: Dict[int, Dict[str, Any]],
) -> List[str]:
    labels: List[str] = []
    parent_id = int(meta.get("parent_id", -1))
    seen: set[int] = set()
    while parent_id >= 0 and parent_id not in seen:
        seen.add(parent_id)
        parent = by_id.get(parent_id)
        if parent is None:
            break
        ptype = str(parent.get("parm_type") or "").upper()
        if "FOLDER" in ptype and "FOLDERLIST" not in ptype:
            label = str(parent.get("label") or parent.get("name") or "").strip()
            if label:
                labels.append(label)
        parent_id = int(parent.get("parent_id", -1))
    labels.reverse()
    return labels

def _extract_braced(text: str, open_idx: int) -> tuple[str, int]:
    """
    Starting from a {,
    find the matching } and extract the complete content in between.
    
    """
    depth = 0
    for i in range(open_idx, len(text)):
        ch = text[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[open_idx + 1 : i], i + 1
    return text[open_idx + 1 :], len(text)

def _parse_dialog_groups(body: str, path: Optional[List[str]] = None) -> Dict[str, List[str]]:
    """
    Walk DialogScript group { label ... parm { name ... } } -> parm -> folder path.
    
    """
    path = list(path or [])
    out: Dict[str, List[str]] = {}
    i = 0
    while True:
        m = re.search(r"\b(group|parm)\s*\{", body[i:], re.IGNORECASE)
        if not m:
            break
        kind = m.group(1).lower()
        brace_at = i + m.end() - 1
        inner, next_i = _extract_braced(body, brace_at)
        if kind == "group":
            label_m = re.search(r'\blabel\s+"([^"]+)"', inner, re.IGNORECASE)
            if not label_m:
                label_m = re.search(r"\blabel\s+([^\s\{\}]+)", inner, re.IGNORECASE)
            name_m = re.search(r'\bname\s+"([^"]+)"', inner, re.IGNORECASE)
            if not name_m:
                name_m = re.search(r"\bname\s+([^\s\{\}]+)", inner, re.IGNORECASE)
            label = ""
            if label_m:
                label = label_m.group(1).strip()
            elif name_m:
                label = name_m.group(1).strip()
            if not label:
                label = "Group"
            out.update(_parse_dialog_groups(inner, path + [label]))
        else:
            name_m = re.search(r'\bname\s+"([^"]+)"', inner, re.IGNORECASE)
            if not name_m:
                name_m = re.search(r"\bname\s+([^\s\{\}]+)", inner, re.IGNORECASE)
            if name_m:
                pname = _normalize_name(name_m.group(1))
                if pname:
                    out[pname] = list(path)
                    out[pname.lower()] = list(path)
        i = next_i
    return out

def _parse_folder_map_from_hda_blob(data: bytes) -> Dict[str, List[str]]:
    if not data:
        return {}
    if data[:2] == b"\x1f\x8b":
        try:
            data = gzip.decompress(data)
        except Exception:
            pass
    try:
        text = data.decode("utf-8", errors="ignore")
    except Exception:
        text = data.decode("latin-1", errors="ignore")
    return _parse_dialog_groups(text)

def collect_folder_map() -> Dict[str, List[str]]:
    """
    Map parameter name to folder label path.

    Priority:
      1) HAC T3D (ParentParmId tree) 
      2) source ".hda" DialogScript "group { label ... }" 
       
    same as Type Properties
    """
    # 1) HAC T3D
    metas = _hac_param_metas_via_t3d()
    if metas:
        by_id = {int(m["parm_id"]): m for m in metas if int(m.get("parm_id", -1)) >= 0}
        folder_map: Dict[str, List[str]] = {}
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
            unreal.log(
                f"[euw_recook] folder map from HAC T3D: "
                f"{sum(1 for k,v in folder_map.items() if k == k.lower() and v)} with folders"
            )
            return folder_map

    # Try live UObject ParentParmId if reflection works
    hac_params = _hac_parameter_list()
    if hac_params:
        by_id_obj, by_name_obj, _order = _build_hac_index(hac_params)
        folder_map = {}
        matched_folder = 0
        for name_l, obj in by_name_obj.items():
            path = _folder_path_labels(obj, by_id_obj)
            folder_map[name_l] = path
            raw_name = str(_try_prop(obj, "name", "Name") or name_l)
            folder_map[raw_name] = path
            if path:
                matched_folder += 1
        if matched_folder:
            unreal.log(f"[euw_recook] folder map from HAC objects: {matched_folder} with folders")
            return folder_map

    # 2) .hda DialogScript groups
    hda_path = _layout_hda_file_path()
    if hda_path and os.path.isfile(hda_path):
        try:
            with open(hda_path, "rb") as f:
                blob = f.read()
            folder_map = _parse_folder_map_from_hda_blob(blob)
            if folder_map:
                n = sum(1 for k, v in folder_map.items() if k == k.lower() and v)
                unreal.log(f"[euw_recook] folder map from HDA file: {hda_path} ({n} with folders)")
                return folder_map
        except Exception as exc:
            unreal.log_warning(f"[euw_recook] folder parse from HDA failed: {exc}")

    return {}

def _attach_folder_layout(
    entries: List[Dict[str, Any]],
    folder_map: Dict[str, List[str]],
    hac_order: Optional[Dict[str, int]] = None,
) -> bool:
    """
    Add the folder paths, tab names, and sort indices for each item in the list that was read earlier.
    folder_path/ folder_tab/ hac_index``.
    
    """
    if not entries:
        return False
    if not folder_map:
        for entry in entries:
            entry["folder_path"] = []
            entry["folder_tab"] = "General"
            entry["hac_index"] = 999999
            entry["child_index"] = 0
        return False

    matched = 0
    for i, entry in enumerate(entries):
        key = entry["name"]
        path = folder_map.get(key) or folder_map.get(key.lower()) or []
        if path:
            matched += 1
        entry["folder_path"] = list(path)
        entry["folder_tab"] = path[0] if path else "General"
        if hac_order is not None:
            entry["hac_index"] = hac_order.get(key.lower(), 999999)
        else:
            # preserve DialogScript / list order via first-seen index in folder_map keys
            entry["hac_index"] = i
        entry["child_index"] = i
    return matched > 0

def list_parameters_grouped(include_hidden: bool = False) -> Dict[str, Any]:
    """
    Organize the parameters currently allowed to be displayed in the Layout HDA 
    into panel tabs based on Houdini folders, 
    creating a data structure that can be used directly.

    """
    flat = list_parameters(include_hidden=include_hidden)
    if not flat:
        return {"groups": [], "flat": [], "hac_available": False}

    folder_map = collect_folder_map()
    _, _, hac_order = _build_hac_index(_hac_parameter_list())
    hac_ok = _attach_folder_layout(flat, folder_map, hac_order=hac_order or None)

    tab_map: Dict[str, Dict[str, Any]] = {}
    tab_order: Dict[str, int] = {}

    for entry in flat:
        tab = str(entry.get("folder_tab") or "General")
        if tab not in tab_map:
            tab_map[tab] = {
                "tab": tab,
                "folder_path": list(entry.get("folder_path") or [])[:1],
                "params": [],
            }
            tab_order[tab] = int(entry.get("hac_index", 999999))
        else:
            tab_order[tab] = min(tab_order[tab], int(entry.get("hac_index", 999999)))
        tab_map[tab]["params"].append(entry)

    for group in tab_map.values():
        group["params"].sort(
            key=lambda e: (
                tuple(e.get("folder_path") or ()),
                int(e.get("child_index", 0)),
                int(e.get("hac_index", 999999)),
                e["name"].lower(),
            )
        )

    groups = sorted(tab_map.values(), key=lambda g: (tab_order.get(g["tab"], 999999), g["tab"].lower()))

    if not hac_ok:
        unreal.log_warning(
            "[euw_recook] list_parameters_grouped: no folder info; "
            "showing flat list in one tab (check Layout HDA groups / reimport)"
        )
    else:
        unreal.log("[euw_recook] param groups: "+ ", ".join(f"{g['tab']}({len(g['params'])})" for g in groups))

    return {"groups": groups, "flat": flat, "hac_available": hac_ok}

def dump_parameters(include_hidden: bool = False, name_filter: str | None = None) -> List[Dict[str, Any]]:
    """Log parameter names/values (for debugging HEU vs Houdini naming)."""
    grouped = list_parameters_grouped(include_hidden=include_hidden)
    params = grouped.get("flat") or []
    if name_filter:
        nf = name_filter.lower()
        params = [p for p in params if nf in p["name"].lower()]
    hda_ranges = collect_hda_param_ranges(force_refresh=True)
    unreal.log(
        f"[euw_recook] dump_parameters count={len(params)} filter={name_filter!r} "
        f"hda_ranges={len(hda_ranges)} hac={grouped.get('hac_available')}"
    )
    for p in params:
        ui = p.get("ui") or {}
        src = hda_ranges.get(p["name"]) or hda_ranges.get(p["name"].lower())
        src_s = f" hda={src}" if src else " hda=MISSING"
        rng = ""
        if "min" in ui or "max" in ui:
            rng = f" range=[{ui.get('min')},{ui.get('max')}]"
        folder = p.get("folder_path") or []
        folder_s = f" folder={folder}" if folder else ""
        unreal.log(
            f"  {p['name']} kind={p['kind']} values={p['values']} "
            f"ui={ui.get('widget')}{rng}{folder_s}{src_s}"
        )
    if not params and not include_hidden:
        unreal.log_warning(
            "[euw_recook] no allowlisted params. Try: euw_recook.dump_parameters(include_hidden=True, name_filter='grid')"
        )
    return params

def set_parameter_value(name: str, value: Any, index: int = 0, recook: bool = False) -> bool:
    """
    Set one parameter.
    
    """
    wrapper = get_wrapper()
    if wrapper is None:
        raise RuntimeError("No Layout HDA bound.")

    # Resolve actual tuple name (case-insensitive)
    tuples = wrapper.get_parameter_tuples() or {}
    actual_name = None
    pt = None
    for k, v in tuples.items():
        if str(k) == name or str(k).lower() == str(name).lower():
            actual_name = str(k)
            pt = v
            break
    if actual_name is None:
        raise RuntimeError(f"Parameter not found: {name}")

    fname = unreal.Name(actual_name)
    kind = _tuple_kind(pt)
    ui = resolve_ui_spec(actual_name, kind, [])
    ui_kind = ui.get("widget")

    if ui_kind == "bool_int" or (kind == "int" and isinstance(value, bool)):
        value = 1 if bool(value) else 0
        kind = "int"

    ok = False
    if kind == "float":
        n = len(pt.float_values) if pt.float_values else 1
        # value is [r,g,b,(a)]
        if isinstance(value, (list, tuple)):
            ok = True
            for i, v in enumerate(value):
                if i >= n:
                    break
                ok = bool(wrapper.set_float_parameter_value(fname, float(v), i, True)) and ok
            unreal.log(f"[euw_recook] set float tuple {actual_name} = {list(value)[:n]}")
        elif index != 0 or n <= 1:
            ok = bool(wrapper.set_float_parameter_value(fname, float(value), index, True))
        else:
            # only one value settle -> set all tuple values to the same float
            ok = True
            for i in range(n):
                ok = bool(wrapper.set_float_parameter_value(fname, float(value), i, True)) and ok
            unreal.log(f"[euw_recook] set float tuple {actual_name}[{n}] = {value}")
    elif kind == "int":
        ok = bool(wrapper.set_int_parameter_value(fname, int(value), index, True))
    elif kind == "bool":
        ok = bool(wrapper.set_bool_parameter_value(fname, bool(value), index, True))
    elif kind == "string":
        ok = bool(wrapper.set_string_parameter_value(fname, str(value), index, True))
    else:
        raise RuntimeError(f"Unsupported parameter kind '{kind}' for {actual_name}")

    # if recook == True
    if ok and recook:
        recook_layout()
    return ok

def recook_layout() -> None:
    wrapper = get_wrapper()
    if wrapper is None:
        raise RuntimeError("No Layout HDA bound.")
    try:
        wrapper.recook(True)
    except TypeError:
        wrapper.recook()

def run_after_cook(callback: Callable[[], None], also_rebuild_log: bool = True) -> None:
    """
    Fire callback once on Layout hda post-processing (after outputs exist).
    
    """
    from .layout_source import invalidate_wrapper

    wrapper = get_wrapper()
    if wrapper is None:
        raise RuntimeError("No Layout HDA bound.")

    def _handler(in_wrapper):
        try:
            wrapper.on_post_processing_delegate.remove_callable(_handler)
        except Exception:
            pass
        try:
            # Force re-wrap so new Temp DataTable path is visible
            invalidate_wrapper()
            if also_rebuild_log:
                unreal.log("[euw_recook] cook finished → running post-cook callback")
            callback()
        except Exception as exc:
            unreal.log_error(f"[euw_recook] post-cook callback failed: {exc}")

    wrapper.on_post_processing_delegate.add_callable(_handler)
    _g_cook_callbacks.append(_handler)

def apply_parameters(updates: Dict[str, Any], then_rebuild: bool = True) -> None:
    """
    Apply only provided params, recook once, then optionally rebuild instances after cook.
    
    """
    if not updates:
        unreal.log_warning("[euw_recook] apply_parameters: nothing to update")
        return

    for name, value in updates.items():
        set_parameter_value(name, value, recook=False)
        unreal.log(f"[euw_recook] set {name} = {value!r}")

    def _after():
        if then_rebuild:
            from .rebuild import sync_layout

            summary = sync_layout()
            unreal.log(f"[euw_recook] post-cook sync: {summary}")
        else:
            unreal.log("[euw_recook] post-cook: skip sync")

    run_after_cook(_after)
    recook_layout()

def ensure_layout_bound(prefer_selection: bool = True) -> Any:
    actor = get_layout_actor()
    if actor is not None:
        return actor
    if prefer_selection:
        try:
            return set_layout_from_selection()
        except Exception:
            pass
    return set_layout_auto()
