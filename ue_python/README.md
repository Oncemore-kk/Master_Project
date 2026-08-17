# S5814691 Xingyue.Jin 
# EUW Recook: A Houdini Procedural Asset Synchronization Tool for Unreal Engine

EUW Recook is a procedural asset management tool that runs within the Unreal Editor. It automatically deploys HDAs and Static Meshes based on layout data from Layout HDA, and performs incremental synchronization and controlled recooking of scene instances.

## Shortcut
For How to Customize Registry Settings, see [`registry_guide.md`](./registry_guide.md).


## Installation

### 1. Copy the Runtime Files

Copy the following repository content into the target project:

```text
repository/ue_python/init_unreal.py  -> <YourProject>/Content/Python/init_unreal.py
repository/ue_python/euw_recook/     -> <YourProject>/Content/Python/euw_recook/
```

`README.md`, `USAGE.md`, and `DATA_CONTRACT.md` are documentation files and are not required at runtime. They may be copied with the package if desired.

### 2. Enable Plugins and Restart

Enable the three plugins listed above and reopen the project. The tool should then be available from **Window -> EUW Recook Tool**. In some Unreal Editor menu layouts, the entry appears under **Tools** instead.

### 3. First Start

Copy this in the Unreal Editor Python Console or Output Log:

```python
import euw_recook
euw_recook.reload_modules()
euw_recook.install_all()
euw_recook.open_panel()
```

On subsequent project launches, `init_unreal.py` registers the entry automatically.

### 4. Long-term use
Find the Tool in Window, or copy this in Python Console:
```python
    import euw_recook
    euw_recook.reload_modules()
    euw_recook.open_panel()
```

## Usage

EUW Recook reads the DataTable output of a Layout HDA inside Unreal Editor, binds each `type` in the table to an HDA or Static Mesh in the project, and generates, updates, and manages the corresponding scene instances.

### First-Time Setup

1. Copy the runtime files from `ue_python/` into the Unreal project's `Content/Python/` directory. See "Installation" below for the required structure.
2. Enable the required plugins and restart Unreal Editor.
3. Place the Layout HDA in the level and let it finish cooking. Confirm that it produces a DataTable output.
4. Open **Window -> EUW Recook Tool**. If the entry is not available under Window, check the **Tools** menu or use the manual startup command below.
5. Select the Layout Houdini Asset Actor in the level and click **Bind**. The tool will refresh the Layout parameters, DataTable, and Registry types after binding.
6. Open the **Registry** tab. The tool automatically creates an unbound entry for every `type` found in the DataTable.
7. Choose `hda` or `static_mesh` for each `type`, click **Pick** to select an asset from the Content Browser, and then click **Apply** in the Registry tab.
8. The first Apply generates all instances. Subsequent Apply operations compare the current layout with the last successfully applied state and process only instances that were added, removed, replaced, transformed, or given new parameters.

### Regular Workflow

![UI](./Image/UI.png)

| Action | Purpose |
|---|---|
| **Bind** | Use the currently selected Houdini Asset Actor as the Layout data source |
| Top **Apply** | Write modified Layout parameters, wait for the Layout cook to finish, and synchronize the scene |
| **Delete All** | Delete all tool-managed instances and clear the snapshot; the next Apply performs a full generation |
| Registry **Pick** | Select an HDA or Static Mesh asset for a `type` |
| Registry **Apply** | Save asset bindings and synchronize the scene; changing a binding replaces only the affected type |
| Registry **Reset** | Clear existing bindings and rebuild the unbound type list from the current DataTable |
| **Settings** | Configure shared parameters, HDA forward axis, or Static Mesh origin handling for one type |

The panel also provides two supporting tabs:

- **Data Table** displays the currently loaded layout rows and parameters.
- **Logs** displays binding, diff, spawn, cook, recook, and error messages.

### Update Behaviour

The tool tracks instances using the stable `id` values in the DataTable. During normal synchronization, it automatically selects the required operation:

- A new row creates a new instance; a removed row deletes its corresponding instance.
- A change to `type`, placement, or asset binding replaces the instance.
- A position or orientation change reuses the existing Actor and updates its transform.
- A parameter-only change reuses the instance and performs a controlled recook only for the affected HDA.
- An unchanged instance is skipped.

A full generation is used automatically on the first run, when no valid snapshot exists, when managed instances can no longer be found in the scene, or after **Delete All** has been used.

## Runtime Environment

| Item | Requirement |
|---|---|
| Operating system | Windows (currently verified environment) |
| Unreal Engine | 5.4 or later;|
| Houdini | HDAs must load correctly through Houdini Engine for Unreal; Houdini API plugin versions must match the UE and Houdini environment |
| Python | Uses the Python environment built into Unreal Editor; no separate Python environment or pip packages are required |
| Runtime scope | Runs only inside Unreal Editor and is not intended for packaged game runtime use |

## Required Plugins

Enable the following plugins under **Edit -> Plugins** in Unreal Editor:

- **Houdini Engine for Unreal**
- **Python Editor Script Plugin**
- **Editor Scripting Utilities**

Restart Unreal Editor after enabling or updating the plugins.

## Runtime Location

The distributable runtime is located in the repository's `ue_python/` directory. After installation, the files must use this structure inside the Unreal project:

```text
<YourProject>/Content/Python/
|-- init_unreal.py
`-- euw_recook/
```

`init_unreal.py` and `euw_recook/` must be at the same level. Do not rename the `euw_recook` package. Unreal Editor executes `init_unreal.py` at startup to register the menu entry.


## Layout and Asset Requirements

### Layout HDA

The Layout HDA must provide at least the following:

- A DataTable output that Unreal can read.
- A stable and unique `id` for every layout object.
- A `type` value that identifies the asset binding to use from the Registry.
- A `placement` value that describes point, line, or curve placement.
- Layout parameters intended for the top control area should use an `EUW_`, `euw_`, `ctrl_`, or `user_` prefix.

The baseline DataTable fields are:

```text
id | type | placement | position | yaw | params
```



### Child Assets

- Registry entries can bind HDAs or Static Meshes, including Static Mesh assets created by importing FBX files.
- HDA parameters are matched against keys in `params` by default. A Registry `param_map` can map keys to parameters with different names.
- HDA parameters intended for the type Settings window should be placed in a Houdini folder named `EUW`.
- Each HDA type can specify whether its authored forward axis in Houdini is `+X` or `+Z`.
- Static Mesh types can use the original asset pivot or align the bottom centre of the asset bounds to the layout point.

## Repository Structure

```text
.
|-- README.md                   # Installation and user guide
|-- ue_python/                  # Runtime content copied into an Unreal project
|   |-- init_unreal.py          # Unreal Editor startup entry point
|   |-- README.md               # Additional delivery package notes
|   |-- USAGE.md                # Additional panel instructions
|   |-- DATA_CONTRACT.md        # DataTable, Registry, and coordinate conventions
|   `-- euw_recook/             # Tool Python package
|       |-- panel.py            # User interface
|       |-- registry.json       # Persistent type-to-asset bindings and runtime settings
|       |-- layout_source.py    # Layout Actor and DataTable source resolution
|       |-- layout_reader.py    # DataTable loading and normalization
|       |-- instance_manager.py # HDA and Static Mesh instance management
|       |-- diff_engine.py      # Incremental change detection
|       |-- sync.py             # Incremental synchronization and full generation
|       |-- cook_serial.py      # Serial HDA cooking, waiting, and verification
|       `-- type_params.py      # Shared type-level parameters

```

## Troubleshooting

| Issue | What to Check |
|---|---|
| The menu entry is missing | Confirm that the Python plugin is enabled and the files are installed in the correct location, then run the manual registration command |
| No DataTable is found after Bind | Confirm that the Layout HDA has finished cooking and produces a DataTable; do not hard-code a Houdini Engine Temp path |
| No types appear in Registry | Select the Layout Actor and click Bind again, then verify that the DataTable `type` column contains values |
| Apply does not generate one asset type | Confirm that the type has a picked asset and that its asset path and kind are correct |
| HDA parameters do not take effect | Check the parameter names or `param_map`; unmatched parameters are skipped and reported in Logs |
| The panel becomes unstable on a secondary display | The current Tk interface may be unstable with unusual DPI settings or on a secondary display; use it on the primary display |
| Instance state becomes inconsistent | Click Delete All, wait for deletion to complete, and click Apply again to perform a full generation |

