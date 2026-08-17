"""
use in ue python log

"""

from euw_recook.houdini_params import _layout_hac, _export_object_text

hac = _layout_hac()
text = _export_object_text(hac)

for line in text.splitlines():
    if "UIMin" in line or "UIMax" in line:
        print(line)

"""
Outcome:

LogPython:       bHasUIMin=True
LogPython:       bHasUIMax=True
LogPython:       UIMin=1
LogPython:       UIMax=10
LogPython:       bHasUIMin=True
LogPython:       bHasUIMax=True
LogPython:       UIMin=1
LogPython:       UIMax=10
LogPython:       bHasUIMin=True
LogPython:       bHasUIMax=True
LogPython:       UIMin=1
LogPython:       UIMax=30
LogPython:       bHasUIMin=True
LogPython:       bHasUIMax=True
etc.

"""

#------------------------------------------------------------------------

import euw_recook
from euw_recook import houdini_params as hp

euw_recook.set_layout_from_selection()   
print("layout actor:", euw_recook.describe_source())

path = hp._layout_hda_file_path()
print("source .hda path:", path)

#-------------------------------------------------------------------

import euw_recook
from euw_recook import houdini_params as hp

euw_recook.set_layout_from_selection()

hac = hp._layout_hac()
print("HAC:", hac)
if hac:
    try:
        asset = hp._try_prop(hac, "houdini_asset", "HoudiniAsset")
        print("houdini_asset:", asset)
        if asset:
            print("AssetFileName:", hp._try_prop(asset, "asset_file_name", "AssetFileName", default=""))
            aid = hp._try_prop(asset, "asset_import_data", "AssetImportData")
            print("AssetImportData:", aid)
            if aid:
                for meth in ("get_first_filename", "get_source_filename"):
                    fn = getattr(aid, meth, None)
                    if callable(fn):
                        try:
                            print(meth, "=>", fn())
                        except Exception as e:
                            print(meth, "failed:", e)
    except Exception as e:
        print("inspect failed:", e)

print("resolved path:", hp._layout_hda_file_path())

"""
Outcome
LogPython: [euw_recook] layout actor set: sop_city_base_edition2222 (/Game/NewMap2.NewMap2:PersistentLevel.HoudiniAssetActor_UAID_183D2D0B08DD34F502_1080885367)
LogPython: [euw_recook] param ranges from HDA file: C:/Users/Lenovo/Desktop/HDA/sop_city_base_edition2222.hda (4 keys)
LogPython: [euw_recook] collect_hda_param_ranges: loaded 4 map keys
LogPython: range count: 4
LogPython: euw_grass_density => {'min': 60.0, 'max': 1500.0}
LogPython: euw_grass_range => {'min': 3.0, 'max': 20.0}
LogPython: model_size_x => {'min': 0.0, 'max': 1.0}
LogPython: model_size_z => {'min': 0.0, 'max': 1.0}

"""



#----------------------------------------------------------------------




