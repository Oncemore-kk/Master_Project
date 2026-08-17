"""
Cook pacing for mass spawn / sync.

Aim: Layout DataTable -> independent Component instances, incremental
by id. 

Problem: HAPI is unstable, and Its stability depends heavily on computer performance. 
    When I tested it on my laptop and had a friend test it on a desktop computer, 
    we got completely different results.
    A desktop computer can successfully cook all 10 hdas in a batch. 
    However, even with a batch of just 2, the 4060 laptop always fails to complete the process.

HAPI Reality: only one instantiate/cook at a time is safe for everyone. 

Rules (hard):
- Never "time.sleep" / busy-wait on the game thread.
- Spawn one HDA at a time; next spawn only after current cook has settled.
- Settle signal = post-cook callback and/or (busy -> idle + non-logo mesh).
  Soft timeouts without real geo are forbidden (they re-introduce concurrency).
- API PostCook callback signature is (wrapper, bSuccess: bool) - never put
  the job dict in a positional default (bool would overwrite it).
- After mass destroy, cool down before first spawn (HAPI async teardown).
- End-of-queue health pass: recook only empty / HE-logo leftovers.

I've kept the old logic that allows controlling multiple batches, 
but it's now hard-coded to enforce one batch at a time.

For issues related to speed, refer to this python.
But everything is lower than quality.

AI helped to find the names. In UE Documenys, they are always in C++ Style.
"""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional

import unreal

# Keep delegate callables alive
_g_handlers: List[Any] = []

_g_tick_handle = None

# The total context for the current serial spawn/recook task
_g_job: Optional[Dict[str, Any]] = None


def serial_cook_enabled(cfg: Optional[dict] = None) -> bool:
    """
    True: use serial cook.

    """
    if cfg is None:
        from .config import load_config

        cfg = load_config()
    v = cfg.get("hda_serial_cook", True)
    if isinstance(v, str):
        return v.strip().lower() not in ("0", "false", "no", "off")
    return bool(v)


def spawn_gap_ticks(cfg: Optional[dict] = None) -> int:
    """
    Idle Slate ticks between settled spawns.

    Default 2
    
    """
    if cfg is None:
        from .config import load_config

        cfg = load_config()
    try:
        return max(0, int(cfg.get("hda_spawn_gap_ticks", 2)))
    except Exception:
        return 2


def cook_wait_ticks(cfg: Optional[dict] = None) -> int:
    """
    Max ticks to wait for one HDA to settle 
    Default 45， polling usually finishes sooner
    
    """
    if cfg is None:
        from .config import load_config

        cfg = load_config()
    try:
        return max(1, int(cfg.get("hda_cook_wait_ticks", 45)))
    except Exception:
        return 45


def cook_idle_ticks(cfg: Optional[dict] = None) -> int:
    """
    Consecutive not-busy ticks with real mesh required before settling.
    Default 2; raise this if HAPI still drops a param update under load.

    """
    if cfg is None:
        from .config import load_config

        cfg = load_config()
    try:
        return max(1, int(cfg.get("hda_cook_idle_ticks", 2)))
    except Exception:
        return 2


def spawn_batch_size(cfg: Optional[dict] = None) -> int:
    """
    Kept for config compat 
    HDA spawn is always serial (effective size = 1).
    
    """
    if cfg is None:
        from .config import load_config

        cfg = load_config()
    try:
        n = max(1, int(cfg.get("hda_spawn_batch_size", 1)))
    except Exception:
        n = 1
    return n


def destroy_cooldown_ticks(cfg: Optional[dict] = None) -> int:
    """
    Ticks to wait after destroy before first spawn 
    HAPI has async teardown

    """
    if cfg is None:
        from .config import load_config

        cfg = load_config()
    try:
        return max(0, int(cfg.get("hda_destroy_cooldown_ticks", 8)))
    except Exception:
        return 8


def verify_pass_enabled(cfg: Optional[dict] = None) -> bool:
    """
    Health pass after paced spawn 
    Only empty / HE-logo leftovers.
    
    """
    if cfg is None:
        from .config import load_config

        cfg = load_config()
    v = cfg.get("hda_verify_pass", True)
    if isinstance(v, str):
        return v.strip().lower() not in ("0", "false", "no", "off")
    return bool(v)


def _mesh_looks_like_houdini_logo(mesh) -> bool:
    """
    Strict default-logo detect.

    If the cook fails, the scene will contain the Houdini logo mesh.

    Do NOT treat "/Game/HoudiniEngine/Temp/..." cooked meshes as logo 
    that path is normal HEU output and falsely triggered verify 30/30 in production logs

    """
    if mesh is None:
        return False
    try:
        name = str(mesh.get_name() or "").lower()
        path = str(mesh.get_path_name() or "").lower()
    except Exception:
        return False
    blob = (name + " " + path).replace(" ", "").replace("_", "")
    if "helogo" in blob or "houdinilogo" in blob:
        return True
    # Explicit default placeholder names only
    if "default" in name and "houdini" in name and "logo" in name:
        return True
    return False


def _wrapper_busy(wrapper) -> bool:
    if wrapper is None:
        return False
    for meth in ("is_cooking", "IsCooking", "is_instantiating", "IsInstantiating"):
        fn = getattr(wrapper, meth, None)
        if callable(fn):
            try:
                if bool(fn()):
                    return True
            except Exception:
                pass
    # Public API asset state (string/enum)，treat post-cook states as idle
    for meth in ("get_houdini_asset_state", "GetHoudiniAssetState", "get_asset_state"):
        fn = getattr(wrapper, meth, None)
        if not callable(fn):
            continue
        try:
            st = fn()
            name = str(getattr(st, "name", st) or "").lower()
            if any(x in name for x in ("cooking", "instantiating", "loading", "processing")):
                return True
            if any(x in name for x in ("none", "pre_cook", "need_cook", "post_cook", "ready")):
                return False
        except Exception:
            pass
    return False


def _wrapper_output_count(wrapper) -> int:
    if wrapper is None:
        return -1
    for meth in (
        "get_number_of_outputs",
        "GetNumberOfOutputs",
        "get_output_count",
        "GetOutputCount",
        "get_num_outputs",
        "GetNumOutputs",
    ):
        fn = getattr(wrapper, meth, None)
        if not callable(fn):
            continue
        try:
            return int(fn())
        except Exception:
            continue
    return -1


def hda_needs_recook(actor, wrapper=None) -> bool:
    """
    Only for empty / HE-logo leftovers. 
    Busy wrappers are skipped.
    
    """
    if actor is None:
        return False
    try:
        if not unreal.SystemLibrary.is_valid(actor):
            return False
    except Exception:
        return False

    if wrapper is not None:
        try:
            if not unreal.SystemLibrary.is_valid(wrapper):
                return False
        except Exception:
            return False
        if _wrapper_busy(wrapper):
            return False  # still working,do not pile another recook

    # Healthy if we have real cooked geo 
    # Because components like "HoudiniStaticMeshComponent" often do not have an easily readable .static_mesh attribute.
    if _actor_has_real_geo({"active_actor": actor, "wrapper": wrapper, "active_row": {}}):
        return False

    out_n = _wrapper_output_count(wrapper)
    if out_n > 0:
        return False
    if out_n == 0:
        return True
    # No output API and no detectable geo
    return True


def try_process_heu() -> None:
    """Best-effort non-blocking HEU/session tick (never sleep)."""
    for path in (
        ("HoudiniEngine", "get_default_object"),
        ("HoudiniEngineRuntime", "get_default_object"),
    ):
        try:
            cls = getattr(unreal, path[0], None)
            if cls is None:
                continue
            getter = getattr(cls, path[1], None)
            obj = getter() if callable(getter) else None
            if obj is None:
                continue
            for meth in ("process", "Process", "tick", "Tick"):
                fn = getattr(obj, meth, None)
                if callable(fn):
                    try:
                        fn()
                        return
                    except TypeError:
                        try:
                            fn(0.0)
                            return
                        except Exception:
                            pass
                    except Exception:
                        pass
        except Exception:
            pass


def wait_for_cook(wrapper, *, timeout: float = 90.0, label: str = "") -> bool:
    """
    No-op wait (compat). Never blocks the game thread.
    
    This toolkit no longer allows:

    Using sleep in the game thread
    Directly synchronizing or blocking cook, etc.
    
    """
    del wrapper, timeout, label
    try_process_heu()
    return True


def recook_and_wait(
    wrapper,
    *,
    label: str = "",
) -> bool:
    """
    Fire recook without blocking. 
    Batch tasks should prioritize the use of paced queues.
    
    """
    if wrapper is None:
        return False
    try:
        wrapper.recook(True)
    except TypeError:
        try:
            wrapper.recook()
        except Exception as exc:
            unreal.log_warning(f"[euw_recook] recook failed ({label}): {exc}")
            return False
    except Exception as exc:
        unreal.log_warning(f"[euw_recook] recook failed ({label}): {exc}")
        return False
    try_process_heu()
    return True


def try_set_auto_cook(wrapper, enabled: bool) -> None:
    for name in ("set_enable_auto_cook", "set_auto_cook", "SetEnableAutoCook"):
        fn = getattr(wrapper, name, None)
        if callable(fn):
            try:
                fn(bool(enabled))
                return
            except TypeError:
                try:
                    fn(bool(enabled), True)
                    return
                except Exception:
                    pass
            except Exception:
                pass


def is_spawn_queue_busy() -> bool:
    return _g_job is not None


def cancel_spawn_queue() -> None:
    """
    Stop paced job (reload / shutdown). 
    Does not destroy already spawned actors.
    
    """
    global _g_job, _g_tick_handle
    job = _g_job
    _g_job = None
    if job:
        _unbind_active(job)
    if _g_tick_handle is not None:
        try:
            unreal.unregister_slate_post_tick_callback(_g_tick_handle)
        except Exception:
            pass
        _g_tick_handle = None


def _unbind_active(job: Dict[str, Any]) -> None:
    wrapper = job.get("wrapper")
    handler = job.get("handler")
    attrs = []
    one = job.get("handler_attr")
    if one:
        attrs = [str(one)]
    else:
        attrs = (
            "on_post_processing_delegate",
            "on_post_cook_delegate",
            "on_cooked_delegate",
        )
    if wrapper is not None and handler is not None:
        for attr in attrs:
            try:
                delg = getattr(wrapper, attr, None)
                if delg is not None and hasattr(delg, "remove_callable"):
                    delg.remove_callable(handler)
            except Exception:
                pass
    job["wrapper"] = None
    job["handler"] = None
    job["handler_attr"] = None


def _ensure_spawn_tick() -> None:
    global _g_tick_handle
    if _g_tick_handle is None:
        _g_tick_handle = unreal.register_slate_post_tick_callback(_on_spawn_tick)


def _posts_needed_for_row(row: Dict[str, Any]) -> int:
    """Account for the post-cook ensure pass used by parameterized point HDAs."""
    if str(row.get("placement") or "") == "curve":
        return 2
    if str(row.get("placement") or "") == "point" and row.get("params"):
        return 2
    return 1


def _fire_recook(wrapper, label: str = "") -> None:
    if wrapper is None:
        return
    try:
        wrapper.recook(True)
    except TypeError:
        try:
            wrapper.recook()
        except Exception as exc:
            unreal.log_warning(f"[euw_recook] recook failed ({label}): {exc}")
    except Exception as exc:
        unreal.log_warning(f"[euw_recook] recook failed ({label}): {exc}")
    try_process_heu()


def start_paced_spawn_job(
    rows: List[Dict[str, Any]],
    cfg: Dict[str, Any],
    spawn_fn: Callable[[Dict[str, Any], Dict[str, Any]], Any],
    on_done: Optional[Callable[[Dict[str, Any]], None]] = None,
    *,
    cooldown_ticks: Optional[int] = None,
    verify: Optional[bool] = None,
    kind: str = "spawn",
    fire_wrapper: Optional[Callable[[Any, str], None]] = None,
) -> Dict[str, Any]:
    """
    Spawn rows on Slate ticks, then optional verify pass.
    
    """
    global _g_job

    if _g_job is not None:
        unreal.log_warning("[euw_recook] cancelling previous paced spawn job")
        cancel_spawn_queue()

    gap = spawn_gap_ticks(cfg)
    wait_t = cook_wait_ticks(cfg)
    batch_cfg = spawn_batch_size(cfg)
    verify = verify_pass_enabled(cfg) if verify is None else bool(verify)
    cool = destroy_cooldown_ticks(cfg) if cooldown_ticks is None else max(0, int(cooldown_ticks))
    if batch_cfg > 1:
        unreal.log_warning(
            f"[euw_recook] hda_spawn_batch_size={batch_cfg} ignored for HDA safety; "
            f"spawning one-at-a-time (HAPI invalid-task under concurrency)"
        )

    _g_job = {
        "kind": str(kind),
        "rows": list(rows),
        "cfg": cfg,
        "spawn_fn": spawn_fn,
        "fire_wrapper": fire_wrapper,
        "on_done": on_done,
        "i": 0,
        "spawned": 0,
        "skipped": 0,
        "verified": 0,
        "recooked": 0,
        "spawned_ids": [],
        "phase": "cooldown" if cool > 0 else "spawn_one",
        "cool_left": cool,
        "gap_left": 0,
        "wait_left": 0,
        "posts_needed": 1,
        "posts_got": 0,
        "settled": False,
        "wrapper": None,
        "handler": None,
        "active_row": None,
        "gap": gap,
        "wait_max": wait_t,
        "verify": verify,
        "verify_ids": [],
        "verify_i": 0,
    }
    _ensure_spawn_tick()
    unreal.log(
        f"[euw_recook] paced spawn start: {len(rows)} rows serial=1 "
        f"cooldown={cool} gap_ticks={gap} cook_wait_ticks={wait_t} verify={verify}"
    )
    return {
        "mode": "full_async",
        "async": True,
        "pending": len(rows),
        "batch_size": 1,
        "gap_ticks": gap,
        "cook_wait_ticks": wait_t,
        "verify_pass": verify,
        "destroy_cooldown_ticks": cool,
    }


def start_serial_hda_param_job(
    rows: List[Dict[str, Any]],
    cfg: Dict[str, Any],
    prepare_fn: Callable[[Dict[str, Any], Dict[str, Any]], Any],
    on_done: Optional[Callable[[Dict[str, Any]], None]] = None,
) -> Dict[str, Any]:
    """Apply HDA params and settle the required cook passes one instance at a time."""
    return start_paced_spawn_job(
        rows,
        cfg,
        prepare_fn,
        on_done=on_done,
        cooldown_ticks=0,
        verify=False,
        kind="hda_param",
        fire_wrapper=_fire_recook,
    )


def start_serial_point_param_job(
    rows: List[Dict[str, Any]],
    cfg: Dict[str, Any],
    prepare_fn: Callable[[Dict[str, Any], Dict[str, Any]], Any],
    on_done: Optional[Callable[[Dict[str, Any]], None]] = None,
) -> Dict[str, Any]:
    """Compatibility alias for callers that only update point HDAs."""
    return start_serial_hda_param_job(rows, cfg, prepare_fn, on_done=on_done)


def start_serial_recook_job(
    row_ids: List[str],
    cfg: Optional[Dict[str, Any]] = None,
    on_done: Optional[Callable[[Dict[str, Any]], None]] = None,
    *,
    posts_needed: int = 1,
) -> Dict[str, Any]:
    """
    Recook existing wrappers one by one
    
    """
    global _g_job
    from .config import load_config

    cfg = cfg or load_config()
    if _g_job is not None:
        unreal.log_warning("[euw_recook] cancelling previous paced job for serial recook")
        cancel_spawn_queue()

    wait_t = cook_wait_ticks(cfg)
    gap = max(1, spawn_gap_ticks(cfg))
    _g_job = {
        "kind": "recook",
        "cfg": cfg,
        "on_done": on_done,
        "recook_ids": [str(x) for x in row_ids],
        "verify_i": 0,
        "recooked": 0,
        "spawned": 0,
        "skipped": 0,
        "verified": len(row_ids),
        "spawned_ids": [],
        "phase": "verify_recook",
        "gap_left": 0,
        "wait_left": 0,
        "posts_needed": max(1, int(posts_needed)),
        "posts_got": 0,
        "settled": False,
        "wrapper": None,
        "handler": None,
        "gap": gap,
        "wait_max": wait_t,
        "verify": False,
        "rows": [],
        "i": 0,
    }
    _ensure_spawn_tick()
    unreal.log(f"[euw_recook] serial recook start: {len(row_ids)} ids")
    return {"async": True, "pending": len(row_ids), "mode": "recook_async"}


def _finish_spawn_job() -> None:
    global _g_job, _g_tick_handle
    job = _g_job
    _g_job = None
    if job:
        _unbind_active(job)
    if _g_tick_handle is not None:
        try:
            unreal.unregister_slate_post_tick_callback(_g_tick_handle)
        except Exception:
            pass
        _g_tick_handle = None

    if not job:
        return
    stats = {
        "spawned": int(job.get("spawned") or 0),
        "skipped": int(job.get("skipped") or 0),
        "rows": len(job.get("rows") or []),
        "verified": int(job.get("verified") or 0),
        "recooked": int(job.get("recooked") or 0),
        "pending_ensure": list(job.get("pending_ensure_ids") or []),
    }
    unreal.log(f"[euw_recook] paced job done: {stats}")
    cb = job.get("on_done")
    if callable(cb):
        try:
            cb(stats)
        except Exception as exc:
            unreal.log_error(f"[euw_recook] paced job on_done failed: {exc}")


def _resolve_active_actor(job_or_row_id):
    from . import snapshot as snap_mod

    actor = None
    rid = ""
    if isinstance(job_or_row_id, dict):
        actor = job_or_row_id.get("active_actor")
        ar = job_or_row_id.get("active_row") or {}
        rid = str(ar.get("id") or "") if isinstance(ar, dict) else ""
    else:
        rid = str(job_or_row_id or "")
    if actor is None and rid:
        actor = snap_mod.get_instance(rid)
    return actor


def _iter_mesh_components(actor):
    if actor is None:
        return
    seen = set()
    classes = [unreal.StaticMeshComponent]
    for cls_name in ("InstancedStaticMeshComponent", "HoudiniStaticMeshComponent"):
        cls = getattr(unreal, cls_name, None)
        if cls is not None:
            classes.append(cls)
    for cls in classes:
        try:
            comps = list(actor.get_components_by_class(cls) or [])
        except Exception:
            comps = []
        for c in comps:
            try:
                key = c.get_path_name()
            except Exception:
                key = id(c)
            if key in seen:
                continue
            seen.add(key)
            yield c


def _collect_actor_meshes(actor) -> List[Any]:
    meshes: List[Any] = []
    for c in _iter_mesh_components(actor):
        for attr in ("static_mesh", "houdini_static_mesh", "mesh"):
            try:
                m = getattr(c, attr, None)
            except Exception:
                m = None
            if m is not None:
                meshes.append(m)
                break
            # Some builds expose getters instead of properties
            for meth in ("get_static_mesh", "GetStaticMesh"):
                fn = getattr(c, meth, None)
                if not callable(fn):
                    continue
                try:
                    m = fn()
                except Exception:
                    m = None
                if m is not None:
                    meshes.append(m)
                    break
            if meshes and meshes[-1] is not None:
                break
    return meshes


def _component_looks_cooked(comp) -> bool:
    """
    HoudiniStaticMeshComponent often has no StaticMesh UProperty after cook.
    
    """
    if comp is None:
        return False
    try:
        cname = str(comp.get_class().get_name() or "")
    except Exception:
        cname = ""
    if "HoudiniStaticMesh" not in cname:
        return False
    for meth in (
        "get_vertex_count",
        "GetVertexCount",
        "get_num_triangles",
        "GetNumTriangles",
    ):
        fn = getattr(comp, meth, None)
        if callable(fn):
            try:
                if int(fn()) > 0:
                    return True
            except Exception:
                pass
    # HE logo uses default StaticMeshComponent; HSMC appearing means CreateHoudiniStaticMesh ran
    return True


def _actor_has_real_geo(job_or_row_id) -> bool:
    """True when actor shows cooked non-placeholder geometry."""
    actor = _resolve_active_actor(job_or_row_id)
    wrapper = None
    if isinstance(job_or_row_id, dict):
        wrapper = job_or_row_id.get("wrapper")

    meshes = _collect_actor_meshes(actor)
    if any(not _mesh_looks_like_houdini_logo(m) for m in meshes):
        return True
    # Logo-only static meshes -> not real
    if meshes and all(_mesh_looks_like_houdini_logo(m) for m in meshes):
        return False

    for c in _iter_mesh_components(actor):
        if _component_looks_cooked(c):
            return True

    out_n = _wrapper_output_count(wrapper)
    if out_n > 0:
        return True
    return False


def _poll_settle(job: Dict[str, Any]) -> bool:
    """
    True when the current HDA is done， next spawn is safe.

    Priority:
    1. post-cook posts_got >= posts_needed
    2. not busy + real cooked geo (HSMC / outputs / nonlogo mesh)

    """
    if bool(job.get("settled")):
        return True
    wrapper = job.get("wrapper")
    if wrapper is None:
        job["settled"] = True
        return True

    posts_got = int(job.get("posts_got") or 0)
    posts_needed = int(job.get("posts_needed") or 1)
    if posts_got >= posts_needed:
        job["settled"] = True
        return True

    has_real = _actor_has_real_geo(job)
    busy = _wrapper_busy(wrapper)
    if busy:
        job["saw_busy"] = True
        job["idle_streak"] = 0
        return False

    job["idle_streak"] = int(job.get("idle_streak") or 0) + 1

    # Flat idle gap before trusting "mesh present" as done. If geometry
    # already existed before this cook was fired, also require one confirmed
    # busy sighting — otherwise this settles before HAPI even starts the new
    # cook, letting recooks fire concurrently .
    if job.get("had_real_at_start") and not job.get("saw_busy"):
        return False
    if has_real and job["idle_streak"] >= cook_idle_ticks(job.get("cfg")):
        job["settled"] = True
        return True

    return False


def _try_bind_delegate(wrapper, handler) -> Optional[str]:
    """
    Bind one cook-finished delegate. 
    Do NOT use hasattr(add_callable) ： 
    UE multicast often exposes it via __getattr__ only (hasattr is False, call works).
    Prefer post_processing (param_applier proven); PostCook is (wrapper, bool).

    """
    for attr in (
        "on_post_processing_delegate",
        "on_post_cook_delegate",
        "on_cooked_delegate",
    ):
        try:
            delg = getattr(wrapper, attr, None)
        except Exception:
            delg = None
        if delg is None:
            continue
        for meth in ("add_callable", "Add"):
            fn = getattr(delg, meth, None)
            if not callable(fn):
                # UE: hasattr false but attribute access may still work
                try:
                    fn = getattr(delg, meth)
                except Exception:
                    fn = None
            if not callable(fn):
                continue
            try:
                fn(handler)
                return attr
            except Exception:
                continue
        # Direct call like param_applier
        try:
            delg.add_callable(handler)
            return attr
        except Exception:
            pass
    return None


def _bind_wait(job: Dict[str, Any], wrapper, posts_needed: int) -> None:
    """
    Arm wait for cook settle. Delegate + poll 
    both must be signature-safe

    """
    job["settled"] = False
    job["posts_got"] = 0
    job["posts_needed"] = max(1, int(posts_needed))
    job["wait_left"] = int(job.get("wait_max") or 45)
    job["phase"] = "wait_settle"
    job["wrapper"] = wrapper
    job["saw_busy"] = False
    job["idle_streak"] = 0
    job["cook_failed"] = False
    job["_wait_extended"] = False
    job["handler_attr"] = None

    if wrapper is None:
        job["settled"] = True
        return

    # If the actor already has real geometry before this cook fires (recook of
    # an existing instance), "mesh present" can't prove the NEW cook finished
    # — HAPI needs to actually pick up the request first, or back-to-back
    # recooks race and HAPI aborts some with fatal errors.
    job["had_real_at_start"] = _actor_has_real_geo(job)

    
    def _on(*args):
        success = True
        for a in args:
            if isinstance(a, bool):
                success = a
                break
        if not success:
            job["cook_failed"] = True
        job["posts_got"] = int(job.get("posts_got") or 0) + 1
        if int(job["posts_got"]) >= int(job.get("posts_needed") or 1):
            job["settled"] = True

    job["handler"] = _on
    _g_handlers.append(_on)
    bound_attr = _try_bind_delegate(wrapper, _on)
    job["handler_attr"] = bound_attr
    if not bound_attr:
        # One-line once per job to avoid spam; poll settle still works with HSMC detect
        if not job.get("_warned_no_delegate"):
            job["_warned_no_delegate"] = True
            unreal.log_warning(
                "[euw_recook] cook delegate bind failed; using poll settle (HSMC/outputs)"
            )
    try_process_heu()


def _collect_verify_ids(job: Dict[str, Any]) -> List[str]:
    from . import snapshot as snap_mod
    from .param_applier import get_wrapper_for_row

    need: List[str] = []
    forced = {str(x) for x in (job.get("force_health_ids") or [])}
    pending = {str(x) for x in (job.get("pending_ensure_ids") or [])}
    for rid in job.get("spawned_ids") or []:
        rid = str(rid)
        actor = snap_mod.get_instance(rid)
        wrapper = get_wrapper_for_row(rid)
        if rid in pending or hda_needs_recook(actor, wrapper):
            need.append(rid)
        elif rid in forced and not _actor_has_real_geo(
            {"active_actor": actor, "wrapper": wrapper, "active_row": {"id": rid}}
        ):
            need.append(rid)
    return need


def _begin_verify_recook_one(job: Dict[str, Any]) -> None:
    from .param_applier import get_wrapper_for_row
    from . import snapshot as snap_mod

    ids = job.get("verify_ids") or job.get("recook_ids") or []
    vi = int(job.get("verify_i") or 0)
    if vi >= len(ids):
        job["phase"] = "done"
        return

    rid = ids[vi]
    job["verify_i"] = vi + 1
    wrapper = get_wrapper_for_row(rid)
    actor = snap_mod.get_instance(rid)
    job["active_row"] = {"id": rid}
    job["active_actor"] = actor

    # Verify pass (spawn kind): skip if already healthy. Explicit recook jobs always fire.
    pending = {str(x) for x in (job.get("pending_ensure_ids") or [])}
    if (
        job.get("kind") == "spawn"
        and str(rid) not in pending
        and not hda_needs_recook(actor, wrapper)
    ):
        job["phase"] = "gap_verify"
        job["gap_left"] = max(1, int(job.get("gap") or 1))
        return

    if wrapper is None:
        if job.get("kind") == "recook":
            unreal.log_warning(f"[euw_recook] recook skipped, no wrapper id={rid}")
        job["phase"] = "gap_verify"
        job["gap_left"] = max(1, int(job.get("gap") or 1))
        return

    job["recooked"] = int(job.get("recooked") or 0) + 1
    _fire_recook(wrapper, label=f"verify id={rid}")
    _bind_wait(job, wrapper, posts_needed=1)


def _on_spawn_tick(_delta: float) -> None:
    job = _g_job
    if job is None:
        return

    phase = job.get("phase") or "spawn_one"
    gap = int(job.get("gap") or 0)

    if phase == "cooldown":
        job["cool_left"] = int(job.get("cool_left") or 0) - 1
        if job["cool_left"] > 0:
            try_process_heu()
            return
        job["phase"] = "spawn_one"
        phase = "spawn_one"

    if phase == "gap":
        job["gap_left"] = int(job.get("gap_left") or 0) - 1
        if job["gap_left"] > 0:
            return
        if int(job.get("i") or 0) >= len(job.get("rows") or []):
            job["phase"] = "verify" if job.get("verify") else "done"
        else:
            job["phase"] = "spawn_one"
        phase = job["phase"]

    if phase == "gap_verify":
        job["gap_left"] = int(job.get("gap_left") or 0) - 1
        if job["gap_left"] > 0:
            return
        job["phase"] = "verify_recook"
        phase = "verify_recook"

    if phase == "wait_settle":
        job["wait_left"] = int(job.get("wait_left") or 0) - 1
        try_process_heu()
        settled = _poll_settle(job)
        timed_out = job["wait_left"] <= 0
        if timed_out and not settled:

            # Never break serial while API still cooking extend once.
            w = job.get("wrapper")
            if _wrapper_busy(w) and not job.get("_wait_extended"):
                job["_wait_extended"] = True
                job["wait_left"] = max(15, int(job.get("wait_max") or 45) // 2)
                return
            rid = None
            ar = job.get("active_row") or {}
            rid = ar.get("id") if isinstance(ar, dict) else None
            unreal.log_warning(
                f"[euw_recook] cook wait timeout id={rid} "
                f"posts={job.get('posts_got')}/{job.get('posts_needed')} "
                f"saw_busy={job.get('saw_busy')} idle={job.get('idle_streak')} "
                f"real_geo={_actor_has_real_geo(job)} failed={job.get('cook_failed')}"
            )
            if int(job.get("posts_needed") or 1) > int(job.get("posts_got") or 0):
                rid = str((job.get("active_row") or {}).get("id") or "")
                if rid:
                    pending = job.setdefault("pending_ensure_ids", [])
                    if rid not in pending:
                        pending.append(rid)
                    unreal.log_warning(
                        f"[euw_recook] ensure cook timed out; deferred id={rid}"
                    )
            # Mark for health pass even if verify heuristics miss briefly
            if rid and not _actor_has_real_geo(job):
                job.setdefault("force_health_ids", []).append(str(rid))
            settled = True  # move on only after logging; health may repair
        if settled:
            job.pop("_wait_extended", None)
            _unbind_active(job)

            # After spawn settle -> gap -> next; after verify settle -> gap_verify
            if job.get("kind") == "recook" or job.get("_from_verify"):
                job["_from_verify"] = False
                if gap > 0:
                    job["phase"] = "gap_verify"
                    job["gap_left"] = max(1, gap)
                else:
                    job["phase"] = "verify_recook"
            else:
                if gap > 0:
                    job["phase"] = "gap"
                    job["gap_left"] = gap
                elif int(job.get("i") or 0) >= len(job.get("rows") or []):
                    job["phase"] = "verify" if job.get("verify") else "done"
                else:
                    job["phase"] = "spawn_one"
        return

    if phase == "done":
        _finish_spawn_job()
        return

    if phase == "verify":
        need = _collect_verify_ids(job)
        job["verified"] = len(job.get("spawned_ids") or [])
        job["verify_ids"] = need
        job["verify_i"] = 0
        unreal.log(
            f"[euw_recook] verify pass: {len(need)}/{job['verified']} need recook "
            f"(logo/empty only; busy skipped)"
        )
        if not need:
            _finish_spawn_job()
            return
        job["phase"] = "verify_recook"
        phase = "verify_recook"

    if phase == "verify_recook":
        ids = job.get("verify_ids") if job.get("kind") != "recook" else job.get("recook_ids")
        ids = ids or []
        vi = int(job.get("verify_i") or 0)
        if vi >= len(ids):
            _finish_spawn_job()
            return
        job["_from_verify"] = True
        _begin_verify_recook_one(job)
        return

    rows = job.get("rows") or []
    i = int(job.get("i") or 0)
    if i >= len(rows):
        job["phase"] = "verify" if job.get("verify") else "done"
        return

    row = rows[i]
    job["i"] = i + 1
    job["active_row"] = row
    job["active_actor"] = None
    spawn_fn = job.get("spawn_fn")
    actor = None
    try:
        actor = spawn_fn(row, job["cfg"]) if callable(spawn_fn) else None
        job["active_actor"] = actor
        if actor is not None:
            job["spawned"] = int(job.get("spawned") or 0) + 1
            rid = str(row.get("id"))
            job.setdefault("spawned_ids", []).append(rid)
        else:
            job["skipped"] = int(job.get("skipped") or 0) + 1
    except Exception as exc:
        job["skipped"] = int(job.get("skipped") or 0) + 1
        unreal.log_error(f"[euw_recook] paced spawn failed id={row.get('id')}: {exc}")

    wrapper = None
    try:
        from .param_applier import get_wrapper_for_row

        wrapper = get_wrapper_for_row(str(row.get("id")))
    except Exception:
        wrapper = None

    try_process_heu()

    if wrapper is not None:
        # Wait via poll settle. Do not early settle
        # on "not busy" alone. Instantiation starts after Python returns.
        _bind_wait(job, wrapper, _posts_needed_for_row(row))
        fire_wrapper = job.get("fire_wrapper")
        if callable(fire_wrapper):
            fire_wrapper(wrapper, f"{job.get('kind')} id={row.get('id')}")
        return

    # Static mesh use short gap only
    if gap > 0:
        job["phase"] = "gap"
        job["gap_left"] = gap
    else:
        job["phase"] = "spawn_one"
