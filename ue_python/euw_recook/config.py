"""
Load / save registry.json 

registry.json is the runtime config for EUW Recook (not compiled into UE).

Key contracts：
- position_scale m -> cm.
- axis_conversion: houdini_to_ue matches  Y-up -> Z-up.
- child_param_folders: global Houdini folder labels for child HDA type-param UI.
- registry[type]: {kind, asset, type_params?, param_schema?, ...}


Author Default Mapping:
- default_registry_entry()

"""

from __future__ import annotations

import json
import os
from typing import Any, Dict, Optional

_PACKAGE_DIR = os.path.dirname(os.path.abspath(__file__))
_DEFAULT_CONFIG_PATH = os.path.join(_PACKAGE_DIR, "registry.json")
#----------------------------------------------------------------------
#-----------default-------------------------------------
# Paced spawn (Slate ticks). HDA instantiate is always one-at-a-time.
BATCHING_ENABLED = True
# Compat only. HDA path forces serial spawning for HAPI stability.
BATCH_SIZE = 1
# Idle ticks after one HDA settles before spawning the next
GAP_TICKS = 2
# Max tick ceiling while polling cook settle
COOK_WAIT_TICKS = 45
# After managed actor destruction, wait before first spawn
DESTROY_COOLDOWN_TICKS = 8



def config_path() -> str:
    return _DEFAULT_CONFIG_PATH


def load_config(path: str | None = None) -> Dict[str, Any]:
    cfg_path = path or _DEFAULT_CONFIG_PATH
    with open(cfg_path, "r", encoding="utf-8-sig") as f:
        data = json.load(f)
    if "registry" not in data:
        raise ValueError(f"Invalid registry config (missing registry): {cfg_path}")
    data.setdefault("data_table_path", "")
    data.setdefault("data_table_old_path", "")
    data.setdefault("registry", {})
    data.setdefault("child_param_folders", ["EUW"])
    data.setdefault("hda_serial_cook", BATCHING_ENABLED)
    data.setdefault("hda_spawn_batch_size", BATCH_SIZE)
    data.setdefault("hda_spawn_gap_ticks", GAP_TICKS)
    data.setdefault("hda_cook_wait_ticks", COOK_WAIT_TICKS)
    data.setdefault("hda_destroy_cooldown_ticks", DESTROY_COOLDOWN_TICKS)
    data.setdefault("hda_verify_pass", True)
    data.setdefault("hda_cook_timeout", 90.0)
    return data


def save_config(data: Dict[str, Any], path: str | None = None) -> str:
    """
    Write full config JSON. Preserve keys such as _comment / _fields/ _example.
    
    """
    cfg_path = path or _DEFAULT_CONFIG_PATH
    if "registry" not in data:
        raise ValueError("Cannot save config without 'registry' key")
    with open(cfg_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    return cfg_path


def get_registry_map(path: str | None = None) -> Dict[str, Dict[str, Any]]:
    """
    Return type -> entry map. 
    Skips documentation keys (names starting with _， e.g._example).

    """
    cfg = load_config(path)
    raw = cfg.get("registry") or {}
    out: Dict[str, Dict[str, Any]] = {}
    for k, v in raw.items():
        name = str(k)
        if name.startswith("_"):
            continue
        out[name] = dict(v) if isinstance(v, dict) else {"asset": str(v)}
    return out


def set_registry_entry(
    type_name: str,
    *,
    kind: Optional[str] = None,
    asset: Optional[str] = None,
    extra: Optional[Dict[str, Any]] = None,
    path: str | None = None,
) -> Dict[str, Any]:
    """
    Update one type mapping and persist.
    
    """
    cfg = load_config(path)
    reg = cfg.setdefault("registry", {})
    entry = dict(reg.get(type_name) or {})
    if kind is not None:
        kind_text = str(kind).strip()
        if kind_text:
            entry["kind"] = kind_text
        else:
            entry["kind"] = entry.get("kind", "hda")
    if asset is not None:
        entry["asset"] = str(asset).strip()
    if extra:
        for k, v in extra.items():
            if k in ("kind", "asset"):
                continue
            entry[k] = v
    if not entry.get("asset"):
        raise ValueError(f"registry entry '{type_name}' needs asset path")
    entry.setdefault("kind", "hda")
    reg[str(type_name)] = entry
    save_config(cfg, path)
    return cfg


def default_registry_entry(type_name: str) -> Dict[str, Any]:
    """
    Placeholder row for a Layout type waiting for Pick 
    Registry asset may be empty
    
    """
    entry: Dict[str, Any] = {"kind": "hda", "asset": ""}
    name = str(type_name).strip().lower()
    if name == "pole":
        entry["curve_input_index"] = 0
        entry["param_map"] = {
            "height": "euw_height",
            "density": "euw_density",
            "scale": "euw_total_scale",
            "total_scale": "euw_total_scale",
        }
    return entry


def finalize_registry_entry(
    type_name: str, entry: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """
    Merge type defaults (curve_input_index , param_map etc.) without wiping asset/kind.
    Priority: user customizations take precedence and will not override user-defined data.

    """
    out = dict(entry or {})
    defaults = default_registry_entry(type_name)
    for k, v in defaults.items():
        if k in ("kind", "asset"):
            continue
        if k == "param_map" and isinstance(v, dict):
            pm = dict(out.get("param_map") or {})
            for ak, av in v.items():
                pm.setdefault(str(ak), av)
            out["param_map"] = pm
        else:
            out.setdefault(k, v)
    return out


def ensure_registry_type_stubs(
    type_names: list[str] | tuple[str, ...] | None,
    path: str | None = None,
) -> Dict[str, Any]:
    """
    Ensure each DataTable type exists under "registry".

    Based on the types that appear in the DataTable, 
    ensure that there is at least one corresponding placeholder entry in the registry.
    
    
    """
    cfg = load_config(path)
    reg = cfg.setdefault("registry", {})
    if not isinstance(reg, dict):
        reg = {}
        cfg["registry"] = reg
    changed = False
    for raw in type_names or ():
        name = str(raw or "").strip()
        if not name or name.startswith("_"):
            continue
        if name in reg and isinstance(reg[name], dict):
            continue
        if name in reg and not isinstance(reg[name], dict):
            continue
        reg[name] = default_registry_entry(name)
        changed = True
    if changed:
        save_config(cfg, path)
    return cfg


def reset_registry_from_types(
    type_names: list[str] | tuple[str, ...] | None,
    path: str | None = None,
) -> Dict[str, Any]:
    """
    Wipe registry and recreate stubs from DataTable types 
    All assets are cleared
    
    """
    cfg = load_config(path)
    new_reg: Dict[str, Any] = {}
    for raw in type_names or ():
        name = str(raw or "").strip()
        if not name or name.startswith("_"):
            continue
        new_reg[name] = default_registry_entry(name)
    cfg["registry"] = new_reg
    save_config(cfg, path)
    return cfg


def replace_registry_map(
    mapping: Dict[str, Dict[str, Any]],
    path: str | None = None,
    *,
    allow_empty_asset: bool = False,
) -> Dict[str, Any]:
    """
    Replace registry type ->{kind, asset,...} from panel Apply.

    rewrites the registry for the entire batch when click "Apply" in the Panel.
    
    """
    #read old registry
    cfg = load_config(path)
    old = cfg.get("registry") or {}

    # read new mapping each type
    new_reg: Dict[str, Any] = {}
    for type_name, patch in mapping.items():
        name = str(type_name).strip()
        if not name or name.startswith("_"):
            continue
        #use previous entry as base
        prev = dict(old.get(name) or {})
        old_asset = str(prev.get("asset") or "").strip()
        kind = str(patch.get("kind") or prev.get("kind"  ) or "hda").strip()
        asset = str(patch.get("asset") or prev.get("asset") or "").strip()
        if not asset and not allow_empty_asset:
            raise ValueError(f"type '{name}' missing asset path")
        prev["kind"] = kind
        prev["asset"] = asset
        if asset != old_asset:
            prev.pop("param_schema", None)
            prev["type_params"] = {}
            prev["houdini_forward_axis"] = "+x"
        for k, v in patch.items():
            if k in ("kind", "asset"):
                continue
            if k == "houdini_forward_axis" and asset != old_asset:
                continue
            if k == "type_params":
                prev["type_params"] = dict(v) if isinstance(v, dict) else {}
                continue
            if k == "param_schema":
                if isinstance(v, list):
                    prev["param_schema"] = list(v)
                continue
            if v is not None and str(v).strip() != "":
                prev[k] = v
        new_reg[name] = finalize_registry_entry(name, prev)
    cfg["registry"] = new_reg
    save_config(cfg, path)
    return cfg
