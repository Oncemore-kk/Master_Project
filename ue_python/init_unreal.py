"""Editor startup hook — auto-register EUW Recook menu so you don't need console each time.

Copy this file next to your project's ``Content/Python/euw_recook/`` package
(i.e. ``Content/Python/init_unreal.py``). UE loads it when Python Editor Script Plugin is on.
"""

from __future__ import annotations

def _startup():
    try:
        import unreal
        from euw_recook.install import install_tool_menu

        install_tool_menu()
        unreal.log("[euw_recook] startup: menu registered (Window / Tools → EUW Recook Tool)")
    except Exception as exc:
        try:
            import unreal

            unreal.log_warning(f"[euw_recook] startup menu install failed: {exc}")
        except Exception:
            print(f"[euw_recook] startup menu install failed: {exc}")

_startup()
