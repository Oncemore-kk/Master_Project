"""
Scan Content for spawnable assets (HoudiniAsset / StaticMesh)

"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

import unreal

def _asset_data_path(data) -> str:
    try:
        # UE5 AssetData
        pkg = str(data.package_name)
        if pkg.startswith("/"):
            return pkg
    except Exception:
        pass
    try:
        op = str(data.object_path)
        if "." in op:
            return op.rsplit(".", 1)[0]
        return op
    except Exception:
        pass
    try:
        soft = data.to_soft_object_path()
        return str(soft.get_asset_path_string()).rsplit(".", 1)[0]
    except Exception:
        return ""

def _asset_data_name(data) -> str:
    try:
        return str(data.asset_name)
    except Exception:
        p = _asset_data_path(data)
        return p.rstrip("/").split("/")[-1] if p else ""

def _asset_data_class(data) -> str:
    for attr in ("asset_class_path", "asset_class"):
        try:
            val = getattr(data, attr)
            if val is None:
                continue
            # SoftClassPath / Name
            s = str(val)
            if "." in s:
                s = s.rsplit(".", 1)[-1]
            if s:
                return s
        except Exception:
            continue
    try:
        return str(data.get_class().get_name())
    except Exception:
        return ""

def _guess_kind(class_name: str) -> str:
    c = (class_name or "").lower()
    if "houdini" in c:
        return "hda"
    if "staticmesh" in c:
        return "static_mesh"
    return "hda"

def list_project_assets(
    *,
    kinds: Optional[List[str]] = None,
    package_roots: Optional[List[str]] = None,
    name_filter: str = "",
    limit: int = 500,
) -> List[Dict[str, Any]]:
    """
    List assets under /Game suitable for Registry binding.

    Returns dicts: {path, name, class_name, kind}
    """
    kinds = [k.lower() for k in (kinds or ["hda", "static_mesh"])]
    roots = package_roots or ["/Game"]
    needle = (name_filter or "").strip().lower()

    want_hda = "hda" in kinds or "houdini" in kinds
    want_mesh = "static_mesh" in kinds or "mesh" in kinds or "fbx" in kinds

    registry = unreal.AssetRegistryHelpers.get_asset_registry()
    try:
        registry.search_all_assets(True)
    except Exception:
        pass

    collected: List[Dict[str, Any]] = []
    seen = set()

    def _consume(data_list):
        for data in data_list or []:
            path = _asset_data_path(data)
            if not path or path in seen:
                continue
            # skip engine / temp cook outputs
            if path.startswith("/Engine/") or "/HoudiniEngine/Temp" in path:
                continue
            cname = _asset_data_class(data)
            kind = _guess_kind(cname)
            if kind == "hda" and not want_hda:
                continue
            if kind == "static_mesh" and not want_mesh:
                continue
            if kind not in ("hda", "static_mesh"):
                continue
            name = _asset_data_name(data)
            if needle and needle not in name.lower() and needle not in path.lower():
                continue
            seen.add(path)
            collected.append(
                {
                    "path": path,
                    "name": name,
                    "class_name": cname,
                    "kind": kind,
                }
            )

    # Prefer class filter when available
    class_queries = []
    if want_hda:
        class_queries += ["HoudiniAsset", "/Script/HoudiniEngineRuntime.HoudiniAsset"]
    if want_mesh:
        class_queries += ["StaticMesh", "/Script/Engine.StaticMesh"]

    for root in roots:
        for cls in class_queries:
            try:
                filt = unreal.ARFilter(
                    class_names=[cls] if "/" not in cls else [],
                    class_paths=[cls] if "/" in cls else [],
                    package_paths=[root],
                    recursive_paths=True,
                )
                _consume(registry.get_assets(filt))
            except TypeError:
                try:
                    filt = unreal.ARFilter(
                        class_names=[cls.split(".")[-1]],
                        package_paths=[root],
                        recursive_paths=True,
                    )
                    _consume(registry.get_assets(filt))
                except Exception:
                    pass
            except Exception:
                pass

        
        if len(collected) < 3:
            try:
                _consume(registry.get_assets_by_path(root, recursive=True, include_only_on_disk_assets=False))
            except TypeError:
                try:
                    _consume(registry.get_assets_by_path(root, True))
                except Exception:
                    pass
            except Exception:
                pass

    collected.sort(key=lambda x: (x["kind"], x["name"].lower(), x["path"]))
    if limit and len(collected) > limit:
        collected = collected[:limit]
    return collected
