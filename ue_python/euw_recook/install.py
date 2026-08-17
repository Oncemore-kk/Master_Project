"""
Register Tool Menu entry and optionally create a launcher EUW asset.

"""

from __future__ import annotations

import unreal

_MENU_OWNER = "EUWRecookTool"
_EUW_PATH = "/Game/EUW/EUW_RecookTool"

def _run_open_panel():
    import euw_recook

    euw_recook.open_panel()

def install_tool_menu() -> None:
    """
    Add Window → EUW Recook Tool menu item (persists for this editor session).
    
    """
    menus = unreal.ToolMenus.get()
    # Common editor window menu
    menu_name = "LevelEditor.MainMenu.Window"
    menu = menus.find_menu(menu_name)
    if menu is None:
        # Fallback section under Tools
        menu_name = "LevelEditor.MainMenu.Tools"
        menu = menus.find_menu(menu_name)
    if menu is None:
        unreal.log_warning("[euw_recook] could not find Window/Tools menu to register")
        return

    section = "EUWRecook"
    menu.add_section(section, "EUW Recook")

    entry = unreal.ToolMenuEntry(
        name="OpenEUWRecookPanel",
        type=unreal.MultiBlockType.MENU_ENTRY,
    )
    entry.set_label("EUW Recook Tool")
    entry.set_tool_tip("Open Layout HDA control panel (params / DataTable / rebuild)")
    entry.set_string_command(
        unreal.ToolMenuStringCommandType.PYTHON,
        "EUWRecook",
        "import euw_recook; euw_recook.open_panel()",
    )
    menu.add_menu_entry(section, entry)
    menus.refresh_all_widgets()
    unreal.log(f"[euw_recook] Tool Menu installed under {menu_name} → EUW Recook Tool")

def install_euw_asset() -> str:
    """
    Create /Game/EUW/EUW_RecookTool Editor Utility Widget if missing.

    The widget is a thin launcher: On Construct / button should call open_panel().
    We also write a sibling Python snippet asset note in the log.
    """
    if unreal.EditorAssetLibrary.does_asset_exist(_EUW_PATH):
        unreal.log(f"[euw_recook] EUW already exists: {_EUW_PATH}")
        return _EUW_PATH

    unreal.EditorAssetLibrary.make_directory("/Game/EUW")
    factory = unreal.EditorUtilityWidgetBlueprintFactory()
    # Parent class EditorUtilityWidget
    try:
        factory.set_editor_property("parent_class", unreal.EditorUtilityWidget)
    except Exception:
        pass

    asset_tools = unreal.AssetToolsHelpers.get_asset_tools()
    asset = asset_tools.create_asset(
        "EUW_RecookTool",
        "/Game/EUW",
        unreal.EditorUtilityWidgetBlueprint,
        factory,
    )
    if not asset:
        raise RuntimeError("Failed to create EUW_RecookTool asset")

    unreal.EditorAssetLibrary.save_asset(_EUW_PATH)
    unreal.log(
        f"[euw_recook] Created {_EUW_PATH}. Open it, add a Button OnClicked → "
        f"Execute Python Command: import euw_recook; euw_recook.open_panel()"
    )
    return _EUW_PATH

def install_all() -> None:
    install_tool_menu()
    try:
        install_euw_asset()
    except Exception as exc:
        unreal.log_warning(f"[euw_recook] EUW asset create skipped/failed: {exc}")
    unreal.log("[euw_recook] install_all done — use Window menu or euw_recook.open_panel()")
