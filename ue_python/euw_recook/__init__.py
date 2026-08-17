"""
EUW Recook toolkit.

Start:
    import euw_recook
    euw_recook.reload_modules()
    euw_recook.open_panel()

Sync:
    # incremental (id diff)
    euw_recook.sync_layout()
    
    # force full + reset snapshot
    euw_recook.rebuild_from_layout()   
"""
"""
Declaration of Generative AI Use

Throughout the project, generative AI tools were used as development aids. 
Their primary contributions included: assisting with the implementation of Unreal Engine panel code; 
identifying potential causes of errors based on code and runtime logs; proposing debugging strategies;
and helping to explore the behavior of the Houdini engine API. 
AI assistance was also utilized during the development of the serial cooking system, 
particularly when investigating available callback signals, runtime states, and possible parameter names.

The author defined the project objectives, workflow requirements, system architecture, 
interface design, data structures, and the expected behavior of the tool. The author reviewed, 
modified, integrated, and repeatedly tested the AI-generated suggestions and code within Unreal
Engine and Houdini. Technical decisions—including the separation of layouts and sub-assets, 
snapshot-based incremental synchronization, type-level control, and the final serialization
preprocessing and validation strategies—were made based on the author’s testing and evaluation results. 
Consequently, generative AI was used as an implementation and debugging assistant, rather than as an 
autonomous designer or evaluator for this project.


"""
#params
from .houdini_params import dump_parameters

#install
from .install import install_all, install_euw_asset, install_tool_menu
from .layout_source import (
    describe_source,
    diagnose_layout_outputs,
    list_layout_candidates,
    set_layout_actor,
    set_layout_auto,
    set_layout_from_selection,
)
from .panel import open_panel
from .rebuild import dump_layout, rebuild_from_layout, reload_modules, sync_layout
from . import snapshot as snapshot_mod

__all__ = [
    "dump_layout",
    "dump_parameters",
    "rebuild_from_layout",
    "sync_layout",
    "reload_modules",
    "set_layout_from_selection",
    "set_layout_auto",
    "set_layout_actor",
    "list_layout_candidates",
    "describe_source",
    "diagnose_layout_outputs",
    "open_panel",
    "install_all",
    "install_tool_menu",
    "install_euw_asset",
    "snapshot_mod",
]
