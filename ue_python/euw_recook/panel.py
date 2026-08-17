"""
Tool panel (Tk) for Layout HDA control + rebuild.


    import euw_recook
    euw_recook.reload_modules()
    euw_recook.open_panel()

Note: Tk inside UE's Slate tick is fragile on multi-monitor / mixed-DPI.
We pause message pumping while the window geometry is changing.
"""

from __future__ import annotations

import json
import time
import traceback
from datetime import datetime
from typing import Any, Dict, List, Optional

import unreal

_g_root = None
_g_tick_handle = None
_g_app: Optional["RecookPanelApp"] = None

# Multi-monitor / drag safety (Tk + UE Slate)
_g_last_geom: Optional[str] = None
_g_pause_pump_until: float = 0.0
_g_tick_counter: int = 0
_g_pump_every_n: int = 3
_g_drag_pause_sec: float = 0.6

_LOG_BG = "#0d1117"
_LOG_FG = "#c9d1d9"
_LOG_COLORS = {
    "time": "#58a6ff",
    "info": "#c9d1d9",
    "ok": "#3fb950",
    "warn": "#d29922",
    "error": "#f85149",
}

def _now() -> str:
    return datetime.now().strftime("%H:%M:%S")

def _short_path(path: str, max_len: int = 56) -> str:
    text = str(path or "").strip()
    if not text:
        return ""
    if len(text) <= max_len:
        return text
    return "…" + text[-(max_len - 1) :]

def _rgb_to_hex(rgb: List[float]) -> str:
    def clamp01(x: float) -> int:
        return max(0, min(255, int(round(float(x) * 255.0))))

    r, g, b = (rgb + [0, 0, 0])[:3]
    return f"#{clamp01(r):02x}{clamp01(g):02x}{clamp01(b):02x}"

# Logical panel size at 100% scale; multiplied by display scale at open
_PANEL_W = 880
_PANEL_H = 680
_PANEL_MIN_W = 720
_PANEL_MIN_H = 520
_BTN_FONT = ("Segoe UI", 9)
_BTN_PAD_X = 14  # at 100% scale
_BTN_PAD_Y = 6
_BTN_MIN_W = 52
_BTN_MIN_H = 26

class _ColorVar:
    """Minimal .get()/.set() holder for RGB float triples (0–1)."""

    def __init__(self, rgb: List[float]):
        vals = [float(x) for x in (rgb or [0, 0, 0])[:3]]
        while len(vals) < 3:
            vals.append(0.0)
        self._rgb = vals[:3]

    def get(self) -> List[float]:
        return list(self._rgb)

    def set(self, rgb: List[float]):
        vals = [float(x) for x in rgb[:3]]
        while len(vals) < 3:
            vals.append(0.0)
        self._rgb = vals[:3]

class RecookPanelApp:
    def __init__(self, root):
        import tkinter as tk
        from tkinter import ttk

        self.tk = tk
        self.ttk = ttk
        self.root = root
        self.root.title("EUW Recook")
        # Same scale as open_panel / tk scaling — layout slots must match widget draw scale
        self._ui_scale = float(getattr(root, "_euw_ui_scale", 1.0) or 1.0)
        self._ui_scale = max(1.0, min(self._ui_scale, 2.5))
        self.root.minsize(self._s(_PANEL_MIN_W), self._s(_PANEL_MIN_H))
        try:
            from tkinter import font as tkfont

            # Create AFTER tk scaling is applied so measure() matches drawn glyphs
            self._btn_font = tkfont.Font(root=self.root, family=_BTN_FONT[0], size=_BTN_FONT[1])
        except Exception:
            self._btn_font = None

        self._param_vars: Dict[str, Any] = {}
        self._param_meta: Dict[str, Dict[str, Any]] = {}
        self._param_baseline: Dict[str, Any] = {}
        self._building_params = False
        self._busy = False
        self._row_by_iid: Dict[str, Dict[str, Any]] = {}
        self._quiet_refresh = False
        self._registry_vars: Dict[str, Dict[str, Any]] = {}
        self._registry_baseline: Dict[str, Dict[str, str]] = {}

        self._configure_tree_style()
        self._build_chrome()
        self._startup_bind()
        self.refresh_all()

    def _normalize_houdini_forward_axis(self, value: Any) -> str:
        text = str(value or "+x").strip().lower()
        if text in ("+z", "z"):
            return "+z"
        return "+x"

    def _normalize_static_mesh_origin_mode(self, value: Any) -> str:
        text = str(value or "bottom_center").strip().lower()
        if text in ("asset_origin", "as_is", "none", "off", "false", "0"):
            return "asset_origin"
        return "bottom_center"

    def _s(self, px: float) -> int:
        """Scale a 100%-design pixel length to current display scale."""
        return max(1, int(round(float(px) * self._ui_scale)))

    def _configure_tree_style(self):
        """Treeview rowheight must be scaled — default stays ~20px and clips at 150%+."""
        try:
            style = self.ttk.Style(self.root)
            if self._btn_font is not None:
                line = int(self._btn_font.metrics("linespace"))
            else:
                line = self._s(16)
            # text line + small vertical pad (heading + body rows)
            row_h = max(self._s(22), line + self._s(8))
            style.configure("Treeview", rowheight=row_h)
            style.configure("Treeview.Heading", font=_BTN_FONT)
        except Exception:
            pass

    def _estimate_btn_px(self, text: str) -> tuple:
        """Button slot size = text metrics (already DPI-aware) + scaled padding."""
        label = str(text or "")
        if self._btn_font is not None:
            try:
                tw = int(self._btn_font.measure(label))
                th = int(self._btn_font.metrics("linespace"))
            except Exception:
                tw, th = self._s(max(len(label), 1) * 8), self._s(16)
        else:
            tw = 0
            for ch in label:
                tw += self._s(14 if ord(ch) > 0x7F else 8)
            th = self._s(16)
        w = max(self._s(_BTN_MIN_W), tw + self._s(_BTN_PAD_X) * 2)
        h = max(self._s(_BTN_MIN_H), th + self._s(_BTN_PAD_Y) * 2)
        return w, h

    def _btn(self, parent, text: str, command, side=None, padx: int = 2, pady: int = 0):
        """Fixed-size button; slot scales with display so it matches glyph scale."""
        tk = self.tk
        ttk = self.ttk
        if side is None:
            side = tk.LEFT
        w, h = self._estimate_btn_px(text)
        wrap = ttk.Frame(parent, width=w, height=h)
        wrap.pack_propagate(False)
        wrap.pack(side=side, padx=self._s(padx), pady=self._s(pady))
        btn = ttk.Button(wrap, text=text, command=command)
        btn.place(x=0, y=0, width=w, height=h)
        return btn

    def _build_chrome(self):
        tk = self.tk
        ttk = self.ttk

        main = ttk.Frame(self.root, padding=self._s(10))
        main.pack(fill=tk.BOTH, expand=True)
        self._main_frame = main

        # Layout bind row
        bind = ttk.Frame(main)
        bind.pack(fill=tk.X)

        ttk.Label(bind, text="Layout", width=8).pack(side=tk.LEFT)
        self.status_var = tk.StringVar(value="—")
        self.status_label = ttk.Label(bind, textvariable=self.status_var, font=("Segoe UI", 10, "bold"))
        self.status_label.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, self._s(8)))

        self._btn(bind, "Bind", self.on_bind_selection)

        self.source_var = tk.StringVar(value="")
        ttk.Label(main, textvariable=self.source_var, foreground="#666666").pack(
            anchor=tk.W, pady=(self._s(2), self._s(8))
        )

        ttk.Separator(main, orient=tk.HORIZONTAL).pack(fill=tk.X, pady=(0, self._s(8)))

        # Params toolbar
        bar = ttk.Frame(main)
        bar.pack(fill=tk.X, pady=(0, self._s(6)))
        ttk.Label(bar, text="Params").pack(side=tk.LEFT)
        self._btn(bar, "Apply", self.apply_dirty_and_rebuild, side=tk.RIGHT)
        self._btn(bar, "Delete All", self.on_delete_all_instances, side=tk.RIGHT)

        params_box = ttk.Frame(main)
        params_box.pack(fill=tk.BOTH, expand=True)

        self.params_notebook = ttk.Notebook(params_box)
        self.params_notebook.pack(fill=tk.BOTH, expand=True)
        self._params_placeholder = ttk.Frame(self.params_notebook, padding=self._s(4))
        self.params_notebook.add(self._params_placeholder, text="Params")
        self.params_inner = self._params_placeholder

        # Bottom tabs — Registry first (default) so user picks assets before Sync
        bottom = ttk.Notebook(self.root)
        bottom.pack(fill=tk.BOTH, expand=True, padx=self._s(10), pady=(0, self._s(10)))
        self._bottom_nb = bottom

        reg_tab = ttk.Frame(bottom, padding=6)
        data_tab = ttk.Frame(bottom, padding=6)
        log_tab = ttk.Frame(bottom, padding=4)
        bottom.add(reg_tab, text="Registry")
        bottom.add(data_tab, text="Data Table")
        bottom.add(log_tab, text="Logs")

        reg_bar = ttk.Frame(reg_tab)
        reg_bar.pack(fill=tk.X, pady=(0, 6))
        self._btn(reg_bar, "Apply", self.on_apply_registry)
        self._btn(reg_bar, "Reset", self.on_reset_registry)
        self.registry_path_var = tk.StringVar(value="")
        ttk.Label(reg_bar, textvariable=self.registry_path_var, foreground="#666666").pack(
            side=tk.LEFT, padx=8
        )

        ttk.Label(
            reg_tab,
            #text="绑定写入 registry.json（下次沿用）。打开面板会按 DataTable 补新 type。Reset=清空后按表重生。Apply=写盘+Sync",
            text="Reset = delete regiestry.json; Apply = write registry + Sync",
            foreground="#666666",
        ).pack(anchor=tk.W, pady=(0, 4))

        self.registry_inner = ttk.Frame(reg_tab)
        self.registry_inner.pack(fill=tk.BOTH, expand=True)

        add_row = ttk.Frame(reg_tab)
        add_row.pack(fill=tk.X, pady=(8, 0))
        ttk.Label(add_row, text="Add type").pack(side=tk.LEFT)
        self._new_type_var = tk.StringVar(value="")
        ttk.Entry(add_row, textvariable=self._new_type_var, width=16).pack(side=tk.LEFT, padx=4)
        self._btn(add_row, "Add", self.on_add_registry_type)

        data_bar = ttk.Frame(data_tab)
        data_bar.pack(fill=tk.X, pady=(0, 4))
        self._btn(data_bar, "Refresh", self.refresh_data)
        self.data_info_var = tk.StringVar(value="")
        ttk.Label(data_bar, textvariable=self.data_info_var).pack(side=tk.LEFT, padx=8)

        data_paned = ttk.Panedwindow(data_tab, orient=tk.VERTICAL)
        data_paned.pack(fill=tk.BOTH, expand=True)

        tree_frame = ttk.Frame(data_paned)
        detail_frame = ttk.Frame(data_paned)
        data_paned.add(tree_frame, weight=3)
        data_paned.add(detail_frame, weight=1)

        columns = ("id", "type", "place", "pos", "yaw", "length", "params")
        self.data_tree = ttk.Treeview(tree_frame, columns=columns, show="headings", height=8)
        for col, text, w in (
            ("id", "id", 40),
            ("type", "type", 70),
            ("place", "placement", 70),
            ("pos", "position", 130),
            ("yaw", "yaw", 60),
            ("length", "length", 70),
            ("params", "params", 220),
        ):
            self.data_tree.heading(col, text=text)
            self.data_tree.column(col, width=self._s(w), minwidth=self._s(max(24, w // 2)), anchor=tk.W)
        data_scroll = ttk.Scrollbar(tree_frame, orient=tk.VERTICAL, command=self.data_tree.yview)
        self.data_tree.configure(yscrollcommand=data_scroll.set)
        self.data_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        data_scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.data_tree.bind("<<TreeviewSelect>>", self._on_data_select)

        self.detail_text = tk.Text(detail_frame, height=5, wrap=tk.WORD, font=("Consolas", 10))
        self.detail_text.pack(fill=tk.BOTH, expand=True, pady=(4, 0))
        self.detail_text.configure(state=tk.DISABLED)

        log_bar = ttk.Frame(log_tab)
        log_bar.pack(fill=tk.X, pady=(0, 4))
        self._btn(log_bar, "Clear", self.clear_log)

        self.log_text = tk.Text(
            log_tab,
            height=10,
            wrap=tk.WORD,
            font=("Consolas", 10),
            bg=_LOG_BG,
            fg=_LOG_FG,
            insertbackground=_LOG_FG,
            selectbackground="#264f78",
            selectforeground="#ffffff",
            relief=tk.FLAT,
            borderwidth=0,
            padx=8,
            pady=6,
        )
        log_scroll = ttk.Scrollbar(log_tab, orient=tk.VERTICAL, command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=log_scroll.set)
        self.log_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        log_scroll.pack(side=tk.RIGHT, fill=tk.Y)

        for name, color in _LOG_COLORS.items():
            if name == "time":
                self.log_text.tag_configure("time", foreground=color)
            else:
                self.log_text.tag_configure(name, foreground=color)
        self.log_text.configure(state=tk.DISABLED)

    # ── logging ─────────────────────────────────────────────────────────

    def log(self, msg: str, level: str = "info", also_unreal: bool = True):
        level = (level or "info").lower()
        if level not in ("info", "ok", "warn", "error"):
            level = "info"

        stamp = f"[{_now()}] "
        body = f"{msg}\n"

        self.log_text.configure(state=self.tk.NORMAL)
        self.log_text.insert(self.tk.END, stamp, "time")
        self.log_text.insert(self.tk.END, body, level)
        self.log_text.see(self.tk.END)
        self.log_text.configure(state=self.tk.DISABLED)

        if also_unreal:
            line = f"[euw_recook.panel] {msg}"
            if level == "error":
                unreal.log_error(line)
            elif level == "warn":
                unreal.log_warning(line)
            else:
                unreal.log(line)

    def clear_log(self):
        self.log_text.configure(state=self.tk.NORMAL)
        self.log_text.delete("1.0", self.tk.END)
        self.log_text.configure(state=self.tk.DISABLED)

    def _show_logs_tab(self):
        try:
            # Registry=0, Data Table=1, Logs=2
            self._bottom_nb.select(2)
        except Exception:
            pass

    def _show_registry_tab(self):
        try:
            self._bottom_nb.select(0)
        except Exception:
            pass

    def _layout_types(self) -> List[str]:
        """Unique type names from Layout DataTable (UI cache, else live read)."""
        types: set = set()
        for packed in self._row_by_iid.values():
            # refresh_data stores {"row": row, "parsed": ...}
            row = packed.get("row") if isinstance(packed, dict) else None
            if not isinstance(row, dict):
                continue
            t = str(row.get("type") or "").strip()
            if t:
                types.add(t)
        if types:
            return sorted(types)
        try:
            from .layout_reader import read_layout_rows

            for row in read_layout_rows():
                t = str((row or {}).get("type") or "").strip()
                if t:
                    types.add(t)
        except Exception:
            pass
        return sorted(types)

    def _seed_registry_from_layout(self):
        """Ensure Registry UI + disk stubs for every Layout DataTable type (asset may be empty)."""
        from .config import default_registry_entry, ensure_registry_type_stubs

        types = self._layout_types()
        if not types:
            return
        ensure_registry_type_stubs(types)
        for type_name in types:
            if type_name in self._registry_vars:
                continue
            # Empty list / placeholder label → rebuild header once
            if not self._registry_vars:
                for child in self.registry_inner.winfo_children():
                    child.destroy()
                header = self.ttk.Frame(self.registry_inner)
                header.pack(fill=self.tk.X, pady=(0, 4))
                self.ttk.Label(header, text="type", width=12).pack(side=self.tk.LEFT)
                self.ttk.Label(header, text="kind", width=14).pack(side=self.tk.LEFT)
                self.ttk.Label(header, text="asset").pack(side=self.tk.LEFT)
            self._add_registry_row(type_name, default_registry_entry(type_name))

    def _missing_asset_types(self) -> List[str]:
        """Layout types (or registry rows) that still need an asset path."""
        from .config import get_registry_map

        mapping = get_registry_map()
        check = self._layout_types() or sorted(self._registry_vars.keys()) or sorted(mapping.keys())
        missing: List[str] = []
        for t in check:
            asset = ""
            if t in self._registry_vars:
                asset = (self._registry_vars[t]["asset"].get() or "").strip()
            if not asset:
                asset = str((mapping.get(t) or {}).get("asset") or "").strip()
            if not asset:
                missing.append(t)
        return missing

    def _prompt_if_assets_missing(self, *, block: bool = False) -> bool:
        """Warn and jump to Registry when assets are missing. block=True → caller should abort."""
        missing = self._missing_asset_types()
        if not missing and self._layout_types():
            return True
        if not missing and not self._layout_types() and not self._registry_vars:
            self._show_registry_tab()
            self.log("Registry is empty: Please bind the layout first, then select an asset", "warn")
            return not block
        if missing:
            self._show_registry_tab()
            self.log(f"Please select an asset by type first:{', '.join(missing)}(Registry → Pick → Apply)", "warn")
            return not block
        return True

    # -- startup / bind ---------------------------------------------------------

    def _startup_bind(self):
        from .layout_source import get_layout_actor, try_bind_from_selection

        if get_layout_actor() is not None:
            return
        actor = try_bind_from_selection()
        if actor is not None:
            self.log(f"bound: {actor.get_actor_label()}", "ok")

    def refresh_status(self):
        from .layout_source import find_datatable_on_actor, get_layout_actor

        actor = get_layout_actor()
        if actor is None:
            self.status_var.set("Not Bound")
            self.source_var.set("")
            return

        self.status_var.set(actor.get_actor_label())
        try:
            dt, _diag = find_datatable_on_actor(actor)
            path = dt.get_path_name() if dt else ""
            self.source_var.set(_short_path(path) if path else "")
        except Exception:
            self.source_var.set("")

    def on_bind_selection(self):
        try:
            from .layout_source import remember_current_layout_datatable, set_layout_from_selection

            actor = set_layout_from_selection()
            remember_current_layout_datatable(actor, refresh_wrapper=True)
            self.log(f"bound: {actor.get_actor_label()}", "ok")
            self.refresh_all()
        except Exception as exc:
            self._show_logs_tab()
            self.log(str(exc), "error")
            unreal.log_error(traceback.format_exc())

    def refresh_params(self):
        from .houdini_params import list_parameters_grouped

        tk = self.tk
        ttk = self.ttk

        for tab_id in self.params_notebook.tabs():
            self.params_notebook.forget(tab_id)
        self._param_vars.clear()
        self._param_meta.clear()
        self._param_baseline.clear()

        try:
            grouped = list_parameters_grouped(include_hidden=False)
        except Exception as exc:
            frame = ttk.Frame(self.params_notebook, padding=4)
            self.params_notebook.add(frame, text="Params")
            self.params_inner = frame
            ttk.Label(frame, text=str(exc)).pack(anchor="w")
            if not self._quiet_refresh:
                self.log(str(exc), "error")
            return

        groups = grouped.get("groups") or []
        if not groups:
            frame = ttk.Frame(self.params_notebook, padding=4)
            self.params_notebook.add(frame, text="Params")
            self.params_inner = frame
            ttk.Label(frame, text="No parameters").pack(anchor="w")
            return

        self._building_params = True
        try:
            for group in groups:
                tab_frame = ttk.Frame(self.params_notebook, padding=4)
                self.params_notebook.add(tab_frame, text=str(group.get("tab") or "General"))

                sections: Dict[tuple, list] = {}
                for p in group.get("params") or []:
                    path = tuple(p.get("folder_path") or ())
                    sub_key = path[1:] if len(path) > 1 else ()
                    sections.setdefault(sub_key, []).append(p)

                for sub_key in sorted(sections.keys(), key=lambda k: (len(k), k)):
                    params = sections[sub_key]
                    container = tab_frame
                    if sub_key:
                        container = ttk.LabelFrame(tab_frame, text=str(sub_key[-1]), padding=4)
                        container.pack(fill=tk.X, anchor=tk.W, pady=(0, 6))
                    for p in params:
                        self._add_param_row(p, parent=container)

            self.params_inner = tab_frame
        finally:
            self._building_params = False

    def _add_param_row(self, param: Dict[str, Any], parent=None):
        tk = self.tk
        ttk = self.ttk
        name = param["name"]
        values = param.get("values") or [0]
        ui = param.get("ui") or {}
        widget = str(ui.get("widget", "string"))
        host = parent if parent is not None else self.params_inner
        row = ttk.Frame(host, padding=(0, 3))
        row.pack(fill=tk.X, anchor="w")
        ttk.Label(row, text=name, width=22).pack(side=tk.LEFT)

        self._param_meta[name] = param
        cur = values[0]

        if widget in ("bool", "bool_int", "checkbox"):
            var = tk.BooleanVar(value=bool(int(cur)) if widget == "bool_int" else bool(cur))
            self._param_vars[name] = var
            self._param_baseline[name] = bool(var.get())
            ttk.Checkbutton(row, variable=var).pack(side=tk.LEFT)
        elif widget == "color":
            rgb = [float(v) for v in values[:3]]
            while len(rgb) < 3:
                rgb.append(0.0)
            var = _ColorVar(rgb)
            self._param_vars[name] = var
            self._param_baseline[name] = var.get()
            swatch = tk.Button(
                row,
                text="  ",
                width=4,
                relief=tk.GROOVE,
                bg=_rgb_to_hex(rgb),
                activebackground=_rgb_to_hex(rgb),
                command=lambda n=name: self._pick_color(n),
            )
            swatch.pack(side=tk.LEFT, padx=(0, 6))
            label = ttk.Label(row, text=_rgb_to_hex(rgb))
            label.pack(side=tk.LEFT)
            self._param_meta[name]["_swatch"] = swatch
            self._param_meta[name]["_hex_label"] = label
        elif widget == "float_slider":
            var = tk.DoubleVar(value=float(cur))
            self._param_vars[name] = var
            self._param_baseline[name] = float(cur)
            lo = float(ui.get("min", 0.0))
            hi = float(ui.get("max", 100.0))
            step = float(ui.get("step", 0.1))
            tk.Scale(
                row,
                from_=lo,
                to=hi,
                resolution=step,
                orient=tk.HORIZONTAL,
                length=self._s(380),
                variable=var,
                showvalue=0,
            ).pack(side=tk.LEFT, padx=(0, 4))
            ttk.Entry(row, textvariable=var, width=10).pack(side=tk.LEFT, padx=4)
        elif widget == "int_slider":
            var = tk.IntVar(value=int(cur))
            self._param_vars[name] = var
            self._param_baseline[name] = int(cur)
            lo = int(ui.get("min", 0))
            hi = int(ui.get("max", 10))
            tk.Scale(
                row,
                from_=lo,
                to=hi,
                resolution=1,
                orient=tk.HORIZONTAL,
                length=self._s(380),
                variable=var,
                showvalue=0,
            ).pack(side=tk.LEFT, padx=(0, 4))
            ttk.Entry(row, textvariable=var, width=10).pack(side=tk.LEFT, padx=4)
        else:
            var = tk.StringVar(value=str(cur))
            self._param_vars[name] = var
            self._param_baseline[name] = str(cur)
            ttk.Entry(row, textvariable=var, width=48).pack(side=tk.LEFT, fill=tk.X, expand=True)

    def _pick_color(self, name: str):
        from tkinter import colorchooser

        var = self._param_vars.get(name)
        if not isinstance(var, _ColorVar):
            return
        cur = var.get()
        initial = _rgb_to_hex(cur)
        picked = colorchooser.askcolor(color=initial, title=name, parent=self.root)
        if not picked or not picked[0]:
            return
        r255, g255, b255 = picked[0]
        rgb = [r255 / 255.0, g255 / 255.0, b255 / 255.0]
        var.set(rgb)
        meta = self._param_meta.get(name) or {}
        swatch = meta.get("_swatch")
        hex_label = meta.get("_hex_label")
        hx = _rgb_to_hex(rgb)
        if swatch is not None:
            try:
                swatch.configure(bg=hx, activebackground=hx)
            except Exception:
                pass
        if hex_label is not None:
            try:
                hex_label.configure(text=hx)
            except Exception:
                pass

    def _collect_dirty(self) -> Dict[str, Any]:
        dirty: Dict[str, Any] = {}
        for name, var in self._param_vars.items():
            meta = self._param_meta.get(name) or {}
            ui = meta.get("ui") or {}
            widget = str(ui.get("widget", ""))
            value = var.get()
            if widget == "bool_int":
                value = 1 if bool(value) else 0
            baseline = self._param_baseline.get(name)
            if widget == "color" or (isinstance(value, list) and isinstance(baseline, list)):
                try:
                    changed = len(value) != len(baseline) or any(
                        abs(float(a) - float(b)) > 1e-5 for a, b in zip(value, baseline)
                    )
                except Exception:
                    changed = value != baseline
            elif isinstance(value, float) or isinstance(baseline, float):
                try:
                    changed = abs(float(value) - float(baseline)) > 1e-6
                except Exception:
                    changed = value != baseline
            else:
                changed = value != baseline
            if changed:
                dirty[name] = value
        return dirty

    def apply_dirty_and_rebuild(self):
        """Write dirty Layout params (if any) then sync_layout (auto Full when no snapshot)."""
        if self._busy:
            self.log("busy", "warn")
            return

        from .houdini_params import recook_layout, run_after_cook, set_parameter_value
        from .layout_source import remember_current_layout_datatable
        from .rebuild import sync_layout

        if self._registry_ui_dirty():
            self.log(
                "There are unapplied changes to asset bindings → Go to Registry click Apply",
                "warn",
            )
            self._show_registry_tab()
            return

        self._seed_registry_from_layout()
        # Top Apply should still allow Layout recook + table update even when some
        # types are not bound yet. Sync will simply skip rows whose registry asset
        # is empty (see instance_manager.spawn_from_row) ->     
        if not self._prompt_if_assets_missing(block=False):
            return

        dirty = self._collect_dirty()
        self._busy = True

        try:
            if dirty:
                self.log(f"apply {dirty}", "info")
                for name, value in dirty.items():
                    set_parameter_value(name, value, recook=False)

                def _after():
                    def _after_sync(summary: Dict[str, Any]):
                        try:
                            self._log_sync_summary(summary or {})
                        except Exception as exc:
                            self._show_logs_tab()
                            self.log(str(exc), "error")
                            unreal.log_error(traceback.format_exc())
                        finally:
                            for k, v in dirty.items():
                                if isinstance(self._param_vars.get(k), self.tk.BooleanVar):
                                    self._param_baseline[k] = bool(v)
                                elif isinstance(v, list):
                                    self._param_baseline[k] = list(v)
                                else:
                                    self._param_baseline[k] = v
                            self._busy = False
                            try:
                                self.root.after(
                                    0, lambda: (self.refresh_status(), self.refresh_data())
                                )
                            except Exception:
                                self.refresh_status()
                                self.refresh_data()

                    try:
                        remember_current_layout_datatable(refresh_wrapper=True)
                        summary = sync_layout(on_done=_after_sync)
                        if summary.get("async"):
                            self.log(
                                f"paced spawn loading… pending={summary.get('pending')}",
                                "info",
                            )
                    except Exception as exc:
                        self._busy = False
                        self._show_logs_tab()
                        self.log(str(exc), "error")
                        unreal.log_error(traceback.format_exc())

                run_after_cook(_after)
                recook_layout()
            else:
                self.log("Apply → Sync(No parameter changes; automatically sets to “Full” when no snapshot exists)", "info")
                def _after_sync(summary: Dict[str, Any]):
                    try:
                        self._log_sync_summary(summary or {})
                        self.refresh_data()
                        self.refresh_status()
                    except Exception as exc:
                        self._show_logs_tab()
                        self.log(str(exc), "error")
                        unreal.log_error(traceback.format_exc())
                    finally:
                        self._busy = False

                try:
                    remember_current_layout_datatable(refresh_wrapper=True)
                    summary = sync_layout(on_done=_after_sync)
                    if summary.get("async"):
                        self.log(
                            f"paced spawn working… pending={summary.get('pending')}",
                            "info",
                        )
                except Exception as exc:
                    self._busy = False
                    self._show_logs_tab()
                    self.log(str(exc), "error")
                    unreal.log_error(traceback.format_exc())
        except Exception as exc:
            self._busy = False
            self._show_logs_tab()
            self.log(str(exc), "error")
            unreal.log_error(traceback.format_exc())

    def on_delete_all_instances(self):
        """Destroy all currently managed spawned instances and clear snapshot state."""
        from . import snapshot as snap_mod
        from .cook_serial import cancel_spawn_queue, is_spawn_queue_busy
        from .instance_manager import destroy_managed_actors

        try:
            from tkinter import messagebox
        except Exception:
            messagebox = None

        msg = (
            "Delete all instances currently spawned by EUW Recook in the scene?\n"
            "This will clear the snapshot and instance index.\n"
            "The next Apply will run a full rebuild because no snapshot remains."
        )
        if messagebox is not None:
            if not messagebox.askyesno("Delete All Spawned Instances", msg, parent=self.root):
                return

        try:
            queue_busy = is_spawn_queue_busy()
        except Exception:
            queue_busy = False

        try:
            if queue_busy:
                cancel_spawn_queue()
                self.log("paced spawn queue cancelled", "warn")
            removed = destroy_managed_actors()
            snap_mod.clear_state()
            self._busy = False
            self.log(
                f"Delete All -> removed={removed}; next Apply will auto-run full rebuild",
                "warn",
            )
            self.refresh_status()
            self.refresh_data()
            self.refresh_registry()
        except Exception as exc:
            self._busy = False
            self._show_logs_tab()
            self.log(str(exc), "error")
            unreal.log_error(traceback.format_exc())

    def _log_sync_summary(self, summary: Dict[str, Any]):
        mode = summary.get("mode", "?")
        diff = summary.get("diff") or {}
        self.log(f"sync [{mode}] {diff}", "ok")
        for line in summary.get("detail") or []:
            level = "info"
            if " pass" in line:
                level = "info"
            elif "update_" in line or "add" in line or "replace" in line or "remove" in line:
                level = "ok"
            self.log(line, level, also_unreal=False)

    def refresh_data(self):
        from .layout_reader import read_layout_rows
        from .param_applier import parse_params

        for item in self.data_tree.get_children():
            self.data_tree.delete(item)
        self._row_by_iid.clear()
        self._set_detail_text("")

        try:
            rows = read_layout_rows()
        except Exception as exc:
            self.data_info_var.set("")
            if not self._quiet_refresh:
                self.log(str(exc), "error")
            return

        for row in rows:
            pos = row["position"]
            placement = str(row.get("placement") or "point")
            parsed = parse_params(row.get("params"))
            raw = str(row.get("params") or "")
            preview = raw if len(raw) <= 72 else raw[:69] + "…"
            yaw_s = f"{float(row.get('yaw') or 0.0):.1f}"
            len_s = f"{float(row.get('length') or 0.0):.2f}" if placement == "line" else ""

            iid = self.data_tree.insert(
                "",
                self.tk.END,
                values=(
                    row.get("id"),
                    row.get("type"),
                    placement,
                    f"({pos.x:.1f},{pos.y:.1f},{pos.z:.1f})",
                    yaw_s,
                    len_s,
                    preview,
                ),
            )
            self._row_by_iid[iid] = {"row": row, "parsed": parsed}

        src = rows[0].get("data_table") if rows else ""
        self.data_info_var.set(f"{len(rows)}  ·  {_short_path(str(src), 48)}" if rows else "0")
        if src:
            self.source_var.set(_short_path(str(src)))

    @staticmethod
    def _fmt_num(v: Any) -> str:
        if v is None or v == "":
            return ""
        try:
            return f"{float(v):g}"
        except (TypeError, ValueError):
            return str(v)

    def _set_detail_text(self, text: str):
        self.detail_text.configure(state=self.tk.NORMAL)
        self.detail_text.delete("1.0", self.tk.END)
        if text:
            self.detail_text.insert("1.0", text)
        self.detail_text.configure(state=self.tk.DISABLED)

    def _on_data_select(self, _event=None):
        sel = self.data_tree.selection()
        if not sel:
            return
        packed = self._row_by_iid.get(sel[0])
        if not packed:
            return
        row = packed["row"]
        parsed = packed["parsed"]
        pos = row["position"]
        lines = [
            f"id={row.get('id')}  type={row.get('type')}  placement={row.get('placement')}  row={row.get('row_name')}",
            f"position=({pos.x:.3f}, {pos.y:.3f}, {pos.z:.3f})",
            f"yaw={float(row.get('yaw') or 0.0):.3f}",
        ]
        if str(row.get("placement") or "") == "line":
            lines.append(f"length={float(row.get('length') or 0.0):.4f}")
        lines.append(json.dumps(parsed, ensure_ascii=False, indent=2) if parsed else "{}")
        self._set_detail_text("\n".join(lines) + "\n")

    # ── registry ────────────────────────────────────────────────────────

    def refresh_registry(self):
        from .config import (
            config_path,
            default_registry_entry,
            ensure_registry_type_stubs,
            get_registry_map,
        )

        for child in self.registry_inner.winfo_children():
            child.destroy()
        self._registry_vars.clear()

        try:
            layout_types = self._layout_types()
            if layout_types:
                ensure_registry_type_stubs(layout_types)
            mapping = get_registry_map()
            for t in layout_types:
                mapping.setdefault(t, default_registry_entry(t))
        except Exception as exc:
            self.ttk.Label(self.registry_inner, text=str(exc)).pack(anchor="w")
            if not self._quiet_refresh:
                self.log(str(exc), "error")
            return

        self.registry_path_var.set(_short_path(config_path(), 64))
        header = self.ttk.Frame(self.registry_inner)
        header.pack(fill=self.tk.X, pady=(0, 4))
        self.ttk.Label(header, text="type", width=12).pack(side=self.tk.LEFT)
        self.ttk.Label(header, text="kind", width=14).pack(side=self.tk.LEFT)
        self.ttk.Label(header, text="asset").pack(side=self.tk.LEFT)

        if not mapping:
            self.ttk.Label(
                self.registry_inner,
                text="(No type yet) Please bind the layout first; once bound, the components to be bound will be listed in a DataTable.",
            ).pack(anchor="w")
            self._registry_baseline = {}
            return

        pending = [t for t, e in mapping.items() if not str((e or {}).get("asset") or "").strip()]
        for type_name in sorted(mapping.keys()):
            self._add_registry_row(type_name, mapping[type_name])
        self._registry_baseline = self._collect_registry_mapping_loose()
        if pending and not self._quiet_refresh:
            self.log(f"Assets to be linked:{', '.join(sorted(pending))}", "warn")

    def _collect_registry_mapping_loose(self) -> Dict[str, Dict[str, Any]]:
        """Current UI values; empty asset allowed (for dirty detect)."""
        out: Dict[str, Dict[str, Any]] = {}
        for type_name, vars_ in self._registry_vars.items():
            kind = (vars_["kind"].get() or "hda").strip()
            entry = {
                "kind": kind,
                "asset": (vars_["asset"].get() or "").strip(),
                "houdini_forward_axis": self._normalize_houdini_forward_axis(
                    vars_.get("houdini_forward_axis").get() if vars_.get("houdini_forward_axis") else "+x"
                ),
                "type_params": self._collect_type_params_for(type_name),
            }
            if kind.lower() in ("static_mesh", "fbx", "mesh"):
                entry["static_mesh_origin_mode"] = self._normalize_static_mesh_origin_mode(
                    vars_.get("static_mesh_origin_mode").get()
                    if vars_.get("static_mesh_origin_mode")
                    else "bottom_center"
                )
            out[type_name] = entry
        return out

    def _collect_type_params_for(self, type_name: str) -> Dict[str, Any]:
        vars_ = self._registry_vars.get(type_name) or {}
        slots = vars_.get("type_param_slots") or {}
        out: Dict[str, Any] = {}
        for name, slot in slots.items():
            enabled = slot.get("enabled")
            if enabled is None or not bool(enabled.get()):
                continue
            var = slot.get("var")
            if var is None:
                continue
            if isinstance(var, _ColorVar):
                out[name] = var.get()
            else:
                try:
                    out[name] = var.get()
                except Exception:
                    continue
        if out:
            return out
        stored = vars_.get("stored_type_params")
        return dict(stored) if isinstance(stored, dict) else {}

    def _registry_ui_dirty(self) -> bool:
        cur = self._collect_registry_mapping_loose()
        base = self._registry_baseline or {}
        if set(cur.keys()) != set(base.keys()):
            return True
        for k, v in cur.items():
            b = base.get(k) or {}
            if v.get("kind") != b.get("kind") or v.get("asset") != b.get("asset"):
                return True
            if v.get("houdini_forward_axis") != b.get("houdini_forward_axis"):
                return True
            if v.get("static_mesh_origin_mode") != b.get("static_mesh_origin_mode"):
                return True
            if (v.get("type_params") or {}) != (b.get("type_params") or {}):
                return True
        return False

    def _add_registry_row(self, type_name: str, entry: Dict[str, Any]):
        from .type_params import schema_for_kind

        tk = self.tk
        ttk = self.ttk
        block = ttk.Frame(self.registry_inner, padding=(0, 4))
        block.pack(fill=tk.X, anchor="w")

        row = ttk.Frame(block)
        row.pack(fill=tk.X, anchor="w")

        ttk.Label(row, text=type_name, width=12).pack(side=tk.LEFT)
        kind_var = tk.StringVar(value=str(entry.get("kind") or "hda"))
        kind_box = ttk.Combobox(
            row,
            textvariable=kind_var,
            values=("hda", "static_mesh", "fbx"),
            width=12,
            state="readonly",
        )
        kind_box.pack(side=tk.LEFT, padx=(0, 6))

        asset_var = tk.StringVar(value=str(entry.get("asset") or ""))
        ttk.Entry(row, textvariable=asset_var).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 4))
        self._btn(row, "Pick", lambda t=type_name: self.on_pick_registry_asset(t))
        self._btn(row, "Settings", lambda t=type_name: self.on_registry_type_settings(t))
        self._btn(row, "Del", lambda t=type_name: self.on_remove_registry_type(t))

        stored_tp = entry.get("type_params") if isinstance(entry.get("type_params"), dict) else {}
        forward_axis_var = tk.StringVar(
            value=self._normalize_houdini_forward_axis(entry.get("houdini_forward_axis"))
        )
        mesh_origin_var = tk.StringVar(
            value=self._normalize_static_mesh_origin_mode(entry.get("static_mesh_origin_mode"))
        )
        schema = schema_for_kind(kind_var.get(), entry)
        n_override = len(stored_tp or {})
        tip = f"{len(schema)} item" + (f" / {n_override} overwrite" if n_override else "")
        ttk.Label(row, text=tip, foreground="#888888").pack(side=tk.LEFT, padx=(6, 0))

        self._registry_vars[type_name] = {
            "kind": kind_var,
            "asset": asset_var,
            "houdini_forward_axis": forward_axis_var,
            "static_mesh_origin_mode": mesh_origin_var,
            "type_param_slots": {},
            "param_schema": list(schema),
            "stored_type_params": dict(stored_tp or {}),
            "params_built": False,
            "block": block,
        }

    def on_registry_type_settings(self, type_name: str):
        """Independent popup: edit / apply type_params for this type only."""
        from .config import load_config, save_config
        from .type_params import (
            push_type_params_for_type,
            reset_instances_to_row_params,
            schema_for_kind,
        )

        tk = self.tk
        ttk = self.ttk
        vars_ = self._registry_vars.get(type_name)
        if not vars_:
            return

        kind = (vars_["kind"].get() or "hda").strip()
        entry = {
            "kind": kind,
            "asset": (vars_["asset"].get() or "").strip(),
            "houdini_forward_axis": self._normalize_houdini_forward_axis(
                vars_.get("houdini_forward_axis").get() if vars_.get("houdini_forward_axis") else "+x"
            ),
            "static_mesh_origin_mode": self._normalize_static_mesh_origin_mode(
                vars_.get("static_mesh_origin_mode").get()
                if vars_.get("static_mesh_origin_mode")
                else "bottom_center"
            ),
            "param_schema": list(vars_.get("param_schema") or []),
            "type_params": dict(vars_.get("stored_type_params") or {}),
        }
        try:
            disk = (load_config().get("registry") or {}).get(type_name) or {}
            if isinstance(disk.get("param_schema"), list) and disk["param_schema"]:
                entry["param_schema"] = list(disk["param_schema"])
            if isinstance(disk.get("type_params"), dict):
                entry["type_params"] = dict(disk["type_params"])
                vars_["stored_type_params"] = dict(disk["type_params"])
            if disk.get("houdini_forward_axis") is not None:
                axis_disk = self._normalize_houdini_forward_axis(disk.get("houdini_forward_axis"))
                entry["houdini_forward_axis"] = axis_disk
                if vars_.get("houdini_forward_axis") is not None:
                    vars_["houdini_forward_axis"].set(axis_disk)
            if disk.get("static_mesh_origin_mode") is not None:
                origin_disk = self._normalize_static_mesh_origin_mode(
                    disk.get("static_mesh_origin_mode")
                )
                entry["static_mesh_origin_mode"] = origin_disk
                if vars_.get("static_mesh_origin_mode") is not None:
                    vars_["static_mesh_origin_mode"].set(origin_disk)
        except Exception:
            pass

        schema = schema_for_kind(kind, entry)
        stored_tp = entry.get("type_params") or {}

        win = tk.Toplevel(self.root)
        win.title(f"Settings - {type_name}")
        win.transient(self.root)
        win.geometry(f"{self._s(520)}x{self._s(420)}")
        win.minsize(self._s(400), self._s(280))

        ttk.Label(
            win,
            text=f"Only change type「{type_name}」's Coverage Parameters; Check the box to save. “Apply” pushes only instances of this type.",
            wraplength=self._s(480),
            foreground="#666666",
        ).pack(anchor=tk.W, padx=10, pady=(8, 4))

        axis_box = ttk.LabelFrame(win, text="Houdini Asset Forward Axis", padding=10)
        axis_box.pack(fill=tk.X, padx=10, pady=(0, 4))
        axis_var = tk.StringVar(
            value=self._normalize_houdini_forward_axis(entry.get("houdini_forward_axis"))
        )
        ttk.Label(
            axis_box,
            text="Choose the authored forward direction of this child asset in Houdini.",
            foreground="#666666",
        ).pack(anchor=tk.W, pady=(0, 4))
        ttk.Radiobutton(axis_box, text="Houdini +X", value="+x", variable=axis_var).pack(
            anchor=tk.W
        )
        ttk.Radiobutton(axis_box, text="Houdini +Z", value="+z", variable=axis_var).pack(
            anchor=tk.W
        )

        mesh_origin_var = tk.StringVar(
            value=self._normalize_static_mesh_origin_mode(entry.get("static_mesh_origin_mode"))
        )
        if kind.lower() in ("static_mesh", "fbx", "mesh"):
            mesh_origin_box = ttk.LabelFrame(win, text="Static Mesh Origin", padding=10)
            mesh_origin_box.pack(fill=tk.X, padx=10, pady=(0, 4))
            ttk.Label(
                mesh_origin_box,
                text="Choose how point placement handles the mesh asset origin. (This will not change your file.)",
                foreground="#666666",
            ).pack(anchor=tk.W, pady=(0, 4))
            ttk.Radiobutton(
                mesh_origin_box,
                text="Move spawn pivot to bottom center",
                value="bottom_center",
                variable=mesh_origin_var,
            ).pack(anchor=tk.W)
            ttk.Radiobutton(
                mesh_origin_box,
                text="Use asset original pivot",
                value="asset_origin",
                variable=mesh_origin_var,
            ).pack(anchor=tk.W)

        inner = ttk.Frame(win, padding=10)
        inner.pack(fill=tk.BOTH, expand=True)

        slots: Dict[str, Dict[str, Any]] = {}
        if not schema:
            ttk.Label(
                inner,
                text="No parameter list is available yet. After binding assets and running “Registry Apply” once, the scene instance will be refreshed.",
                foreground="#888888",
            ).pack(anchor=tk.W)
        else:
            for param in schema:
                name = str(param.get("name") or "")
                if not name:
                    continue
                slot = self._add_type_param_slot(
                    inner,
                    type_name,
                    param,
                    override_value=stored_tp.get(name),
                    slots_host=slots,
                )
                if slot:
                    slots[name] = slot

        status = tk.StringVar(value="")
        ttk.Label(win, textvariable=status, foreground="#666666").pack(anchor=tk.W, padx=10)

        def _collect() -> Dict[str, Any]:
            out: Dict[str, Any] = {}
            for name, slot in slots.items():
                enabled = slot.get("enabled")
                if enabled is None or not bool(enabled.get()):
                    continue
                var = slot.get("var")
                if var is None:
                    continue
                if isinstance(var, _ColorVar):
                    out[name] = var.get()
                else:
                    try:
                        out[name] = var.get()
                    except Exception:
                        continue
            return out

        def on_apply():
            params = _collect()
            try:
                cfg = load_config()
                reg = cfg.setdefault("registry", {})
                e = dict(reg.get(type_name) or {})
                e["kind"] = kind
                e["asset"] = (vars_["asset"].get() or "").strip()
                e["houdini_forward_axis"] = self._normalize_houdini_forward_axis(axis_var.get())
                if kind.lower() in ("static_mesh", "fbx", "mesh"):
                    e["static_mesh_origin_mode"] = self._normalize_static_mesh_origin_mode(
                        mesh_origin_var.get()
                    )
                else:
                    e.pop("static_mesh_origin_mode", None)
                if entry.get("param_schema"):
                    e["param_schema"] = list(entry["param_schema"])
                e["type_params"] = params
                reg[type_name] = e
                save_config(cfg)
                if vars_.get("houdini_forward_axis") is not None:
                    vars_["houdini_forward_axis"].set(e["houdini_forward_axis"])
                if (
                    kind.lower() in ("static_mesh", "fbx", "mesh")
                    and vars_.get("static_mesh_origin_mode") is not None
                ):
                    vars_["static_mesh_origin_mode"].set(e["static_mesh_origin_mode"])
                vars_["stored_type_params"] = dict(params)
                vars_["param_schema"] = list(entry.get("param_schema") or [])
                if not params:
                    status.set("Saved; parameters not selected, instance not pushed")
                    self.log(f"Settings {type_name}: no checked type_params", "warn")
                    self._registry_baseline = self._collect_registry_mapping_loose()
                    return
                self._registry_baseline = self._collect_registry_mapping_loose()
                from .cook_serial import start_serial_recook_job

                n, ids = push_type_params_for_type(
                    type_name, cfg=cfg, params=params, recook=False
                )
                if ids:
                    status.set(f"Saved; serial recook for {len(ids)} instances...")
                    self.log(
                        f"Settings {type_name}: type_params={list(params)} -> {n} (serial recook)",
                        "ok",
                    )

                    def _done(stats, _s=status):
                        _s.set(f"Finish; recooked={stats.get('recooked')}")

                    start_serial_recook_job(ids, cfg=cfg, on_done=_done)
                else:
                    status.set(f"Saved; applied to {n} instances")
                    self.log(
                        f"Settings {type_name}: type_params={list(params)} -> {n} instances",
                        "ok",
                    )
            except Exception as exc:
                status.set(str(exc))
                self.log(f"Settings apply failed: {exc}", "error")

        def on_reset():
            for slot in slots.values():
                enabled = slot.get("enabled")
                if enabled is not None:
                    enabled.set(False)
                var = slot.get("var")
                meta = slot.get("meta") or {}
                default = meta.get("values")
                if var is None or not default:
                    continue
                try:
                    if isinstance(var, _ColorVar):
                        rgb = list(default)[:3]
                        var.set(rgb)
                        hx = _rgb_to_hex(rgb)
                        swatch = meta.get("_swatch")
                        hex_label = meta.get("_hex_label")
                        if swatch is not None:
                            swatch.configure(bg=hx, activebackground=hx)
                        if hex_label is not None:
                            hex_label.configure(text=hx)
                    else:
                        var.set(default[0])
                except Exception:
                    pass
            try:
                cfg = load_config()
                reg = cfg.setdefault("registry", {})
                e = dict(reg.get(type_name) or {})
                e["type_params"] = {}
                reg[type_name] = e
                save_config(cfg)
                vars_["stored_type_params"] = {}
                self._registry_baseline = self._collect_registry_mapping_loose()

                n, ids = reset_instances_to_row_params(type_name, cfg=cfg)
                if ids:
                    from .cook_serial import start_serial_recook_job

                    status.set(f"Reset; serial recook for {len(ids)} instances...")
                    self.log(f"Settings {type_name}: reset to DataTable params -> {n} instances", "ok")

                    def _done(stats, _s=status):
                        _s.set(f"Finish; recooked={stats.get('recooked')}")

                    start_serial_recook_job(ids, cfg=cfg, on_done=_done)
                else:
                    status.set(f"Reset; applied to {n} instances")
                    self.log(f"Settings {type_name}: reset to DataTable params -> {n} instances", "ok")
            except Exception as exc:
                status.set(str(exc))
                self.log(f"Settings reset failed: {exc}", "error")

        btn_row = ttk.Frame(win, padding=10)
        btn_row.pack(fill=tk.X)
        self._btn(btn_row, "Close", win.destroy, side=tk.RIGHT)
        self._btn(btn_row, "Apply", on_apply, side=tk.RIGHT)
        self._btn(btn_row, "Reset", on_reset, side=tk.LEFT)

    def _add_type_param_slot(
        self,
        parent,
        type_name: str,
        param: Dict[str, Any],
        override_value: Any = None,
        slots_host: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> Optional[Dict[str, Any]]:
        """One registry type-param row: [override?] name widget."""
        tk = self.tk
        ttk = self.ttk
        name = str(param.get("name") or "")
        values = list(param.get("values") or [0])
        ui = param.get("ui") or {}
        widget = str(ui.get("widget", "string"))
        enabled = tk.BooleanVar(value=override_value is not None)

        row = ttk.Frame(parent, padding=(0, 2))
        row.pack(fill=tk.X, anchor="w")
        ttk.Checkbutton(row, variable=enabled, width=2).pack(side=tk.LEFT)
        ttk.Label(row, text=name, width=18).pack(side=tk.LEFT)

        if override_value is not None:
            if widget == "color":
                if isinstance(override_value, (list, tuple)):
                    values = list(override_value) + [0, 0, 0]
                else:
                    values = [override_value, override_value, override_value]
            else:
                values = [override_value]

        cur = values[0] if values else 0
        meta: Dict[str, Any] = dict(param)
        var: Any = None

        if widget in ("bool", "bool_int", "checkbox"):
            var = tk.BooleanVar(value=bool(int(cur)) if widget == "bool_int" else bool(cur))
            ttk.Checkbutton(row, variable=var).pack(side=tk.LEFT)
        elif widget == "color":
            rgb = [float(v) for v in values[:3]]
            while len(rgb) < 3:
                rgb.append(0.0)
            var = _ColorVar(rgb)
            swatch = tk.Button(
                row,
                text="  ",
                width=4,
                relief=tk.GROOVE,
                bg=_rgb_to_hex(rgb),
                activebackground=_rgb_to_hex(rgb),
                command=lambda t=type_name, n=name, h=slots_host: self._pick_type_param_color(
                    t, n, slots_host=h
                ),
            )
            swatch.pack(side=tk.LEFT, padx=(0, 6))
            hex_label = ttk.Label(row, text=_rgb_to_hex(rgb))
            hex_label.pack(side=tk.LEFT)
            meta["_swatch"] = swatch
            meta["_hex_label"] = hex_label
        elif widget == "float_slider":
            var = tk.DoubleVar(value=float(cur))
            lo = float(ui.get("min", 0.0))
            hi = float(ui.get("max", 100.0))
            step = float(ui.get("step", ui.get("resolution", 0.1)))
            tk.Scale(
                row,
                from_=lo,
                to=hi,
                resolution=step,
                orient=tk.HORIZONTAL,
                length=self._s(220),
                variable=var,
                showvalue=0,
            ).pack(side=tk.LEFT, padx=(0, 4))
            ttk.Entry(row, textvariable=var, width=8).pack(side=tk.LEFT)
        elif widget == "int_slider":
            var = tk.IntVar(value=int(cur))
            lo = int(ui.get("min", 0))
            hi = int(ui.get("max", 10))
            tk.Scale(
                row,
                from_=lo,
                to=hi,
                resolution=1,
                orient=tk.HORIZONTAL,
                length=self._s(220),
                variable=var,
                showvalue=0,
            ).pack(side=tk.LEFT, padx=(0, 4))
            ttk.Entry(row, textvariable=var, width=8).pack(side=tk.LEFT)
        else:
            var = tk.StringVar(value=str(cur))
            ttk.Entry(row, textvariable=var, width=28).pack(side=tk.LEFT, fill=tk.X, expand=True)

        return {"enabled": enabled, "var": var, "meta": meta, "widget": widget}

    def _pick_type_param_color(
        self,
        type_name: str,
        name: str,
        slots_host: Optional[Dict[str, Dict[str, Any]]] = None,
    ):
        from tkinter import colorchooser

        if slots_host is not None:
            slot = slots_host.get(name) or {}
        else:
            vars_ = self._registry_vars.get(type_name) or {}
            slot = (vars_.get("type_param_slots") or {}).get(name) or {}
        var = slot.get("var")
        if not isinstance(var, _ColorVar):
            return
        cur = var.get()
        picked = colorchooser.askcolor(color=_rgb_to_hex(cur), title=name, parent=self.root)
        if not picked or not picked[0]:
            return
        r255, g255, b255 = picked[0]
        rgb = [r255 / 255.0, g255 / 255.0, b255 / 255.0]
        var.set(rgb)
        meta = slot.get("meta") or {}
        hx = _rgb_to_hex(rgb)
        swatch = meta.get("_swatch")
        hex_label = meta.get("_hex_label")
        if swatch is not None:
            try:
                swatch.configure(bg=hx, activebackground=hx)
            except Exception:
                pass
        if hex_label is not None:
            try:
                hex_label.configure(text=hx)
            except Exception:
                pass
        en = slot.get("enabled")
        if en is not None:
            en.set(True)

    def on_pick_registry_asset(self, type_name: str):
        """Open searchable asset list for a registry type row."""
        from .asset_browser import list_project_assets

        tk = self.tk
        ttk = self.ttk
        vars_ = self._registry_vars.get(type_name)
        if not vars_:
            return

        win = tk.Toplevel(self.root)
        win.title(f"Pick asset — {type_name}")
        win.transient(self.root)
        win.geometry(f"{self._s(560)}x{self._s(400)}")
        win.minsize(self._s(420), self._s(280))

        kind_filter = tk.StringVar(value="hda")
        query = tk.StringVar(value="")
        status = tk.StringVar(value="")

        top = ttk.Frame(win, padding=8)
        top.pack(fill=tk.X)
        ttk.Label(top, text="Search").pack(side=tk.LEFT)
        ent = ttk.Entry(top, textvariable=query, width=28)
        ent.pack(side=tk.LEFT, padx=4)
        ttk.Combobox(
            top,
            textvariable=kind_filter,
            values=("hda", "static_mesh", "all"),
            width=12,
            state="readonly",
        ).pack(side=tk.LEFT, padx=4)
        self._btn(top, "Scan", lambda: refresh_list())

        ttk.Label(win, textvariable=status, foreground="#666666").pack(anchor=tk.W, padx=8)

        list_frame = ttk.Frame(win, padding=(8, 0))
        list_frame.pack(fill=tk.BOTH, expand=True)
        lb = tk.Listbox(list_frame, font=("Consolas", 10))
        sb = ttk.Scrollbar(list_frame, orient=tk.VERTICAL, command=lb.yview)
        lb.configure(yscrollcommand=sb.set)
        lb.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sb.pack(side=tk.RIGHT, fill=tk.Y)

        cache: List[Dict[str, Any]] = []

        def refresh_list():
            nonlocal cache
            lb.delete(0, tk.END)
            kf = kind_filter.get()
            kinds = ["hda", "static_mesh"] if kf == "all" else [kf]
            try:
                cache = list_project_assets(kinds=kinds, name_filter=query.get(), limit=400)
            except Exception as exc:
                status.set(str(exc))
                self.log(f"asset scan failed: {exc}", "error")
                return
            for item in cache:
                lb.insert(tk.END, f"[{item['kind']}]  {item['name']}    {item['path']}")
            status.set(f"{len(cache)} assets")

        def apply_selection(_event=None):
            sel = lb.curselection()
            if not sel:
                return
            item = cache[int(sel[0])]
            vars_["asset"].set(item["path"])
            vars_["kind"].set(item["kind"])
            if vars_.get("houdini_forward_axis") is not None:
                vars_["houdini_forward_axis"].set("+x")
            self.log(f"registry {type_name} ← {item['path']} ({item['kind']})", "ok")
            win.destroy()

        btn_row = ttk.Frame(win, padding=8)
        btn_row.pack(fill=tk.X)
        self._btn(btn_row, "Cancel", win.destroy, side=tk.RIGHT)
        self._btn(btn_row, "OK", apply_selection, side=tk.RIGHT)

        lb.bind("<Double-Button-1>", apply_selection)
        query.trace_add("write", lambda *_: refresh_list())
        ent.focus_set()
        refresh_list()

    def on_add_registry_type(self):
        name = (self._new_type_var.get() or "").strip()
        if not name:
            self.log("type is empty", "warn")
            return
        if name in self._registry_vars:
            self.log(f"type 已存在: {name}", "warn")
            return
        from .config import default_registry_entry

        entry = default_registry_entry(name)
        self._add_registry_row(name, entry)
        self._new_type_var.set("")
        self.log(f"added type row: {name} - Please select an asset and then click Apply", "info")

    def on_remove_registry_type(self, type_name: str):
        if type_name in self._registry_vars:
            del self._registry_vars[type_name]
        from .config import get_registry_map

        disk = {}
        try:
            disk = get_registry_map()
        except Exception:
            disk = {}
        snapshot: Dict[str, Dict[str, Any]] = {}
        for t, v in self._registry_vars.items():
            entry = dict(disk.get(t) or {})
            entry["kind"] = v["kind"].get()
            entry["asset"] = v["asset"].get()
            if v.get("houdini_forward_axis") is not None:
                entry["houdini_forward_axis"] = self._normalize_houdini_forward_axis(
                    v["houdini_forward_axis"].get()
                )
            if v.get("static_mesh_origin_mode") is not None:
                entry["static_mesh_origin_mode"] = self._normalize_static_mesh_origin_mode(
                    v["static_mesh_origin_mode"].get()
                )
            entry["type_params"] = self._collect_type_params_for(t)
            if v.get("param_schema"):
                entry["param_schema"] = list(v["param_schema"])
            snapshot[t] = entry
        for child in self.registry_inner.winfo_children():
            child.destroy()
        self._registry_vars.clear()
        header = self.ttk.Frame(self.registry_inner)
        header.pack(fill=self.tk.X, pady=(0, 4))
        self.ttk.Label(header, text="type", width=12).pack(side=self.tk.LEFT)
        self.ttk.Label(header, text="kind", width=14).pack(side=self.tk.LEFT)
        self.ttk.Label(header, text="asset").pack(side=self.tk.LEFT)
        for t in sorted(snapshot.keys()):
            self._add_registry_row(t, snapshot[t])
        self.log(f"removed type row: {type_name} (not saved until Apply)", "warn")

    def _collect_registry_mapping(self) -> Dict[str, Dict[str, Any]]:
        """UI → save payload. Includes type_params."""
        out: Dict[str, Dict[str, Any]] = {}
        for type_name, vars_ in self._registry_vars.items():
            asset = (vars_["asset"].get() or "").strip()
            kind = (vars_["kind"].get() or "hda").strip()
            if not asset:
                raise ValueError(f"type '{type_name}' missing asset path")
            entry = {
                "kind": kind,
                "asset": asset,
                "houdini_forward_axis": self._normalize_houdini_forward_axis(
                    vars_.get("houdini_forward_axis").get() if vars_.get("houdini_forward_axis") else "+x"
                ),
                "type_params": self._collect_type_params_for(type_name),
            }
            if kind.lower() in ("static_mesh", "fbx", "mesh"):
                entry["static_mesh_origin_mode"] = self._normalize_static_mesh_origin_mode(
                    vars_.get("static_mesh_origin_mode").get()
                    if vars_.get("static_mesh_origin_mode")
                    else "bottom_center"
                )
            out[type_name] = entry
        return out

    def _persist_registry(self) -> bool:
        """Write current Registry UI to disk (used by Apply)."""
        from .config import config_path, replace_registry_map

        try:
            mapping = self._collect_registry_mapping()
            replace_registry_map(mapping)
            self._registry_baseline = self._collect_registry_mapping_loose()
            self.log(f"registry written → {config_path()}", "ok")
            for t, e in sorted(mapping.items()):
                tp = e.get("type_params") or {}
                tip = f" type_params={list(tp)}" if tp else ""
                self.log(f"  {t}: {e['kind']}  {e['asset']}{tip}", "info", also_unreal=False)
            return True
        except Exception as exc:
            self._show_logs_tab()
            self.log(str(exc), "error")
            unreal.log_error(traceback.format_exc())
            return False

    def on_apply_registry(self):
        """Persist bindings → Sync → refresh param_schema → push type_params."""
        if self._busy:
            self.log("busy", "warn")
            return
        from .rebuild import sync_layout
        from .type_params import push_type_params_to_scene, refresh_schemas_from_scene

        if not self._persist_registry():
            return

        self._busy = True
        self.log("registry Apply -> Sync (large batches are paced and won't block the main thread)", "info")

        def _finish_ui():
            try:
                self.refresh_data()
                self.refresh_status()
                self.refresh_registry()
            finally:
                self._busy = False

        def _after(summary: Dict[str, Any]):
            try:
                self._log_sync_summary(summary or {})
                schema_counts = refresh_schemas_from_scene()
                for t, n in sorted(schema_counts.items()):
                    if n < 0:
                        self.log(f"schema {t}: no live instances in the scene; keeping previous schema", "warn", also_unreal=False)
                    elif n == 0:
                        self.log(
                            f"schema {t}: 0 item (check child_param_folders / Houdini folder label)",
                            "warn",
                        )
                    else:
                        self.log(f"schema {t}: {n} item", "ok", also_unreal=False)

                def _after_push(stats: Dict[str, Any]):
                    if stats and int(stats.get("recooked") or 0):
                        self.log(f"type_params serial recook done: {stats}", "ok")
                    _finish_ui()

                pushed = push_type_params_to_scene(
                    schedule_recook=False, on_done=_after_push
                )
                if pushed:
                    self.log(f"type_params applied (second recook skipped): {pushed}", "ok")
            except Exception as exc:
                self._show_logs_tab()
                self.log(str(exc), "error")
                unreal.log_error(traceback.format_exc())
                self._busy = False

        try:
            summary = sync_layout(on_done=_after)
            if summary.get("async"):
                self.log(
                    f"paced spawn working... pending={summary.get('pending')} "
                    f"serial=1 gap_ticks={summary.get('gap_ticks')} "
                    f"cook_wait_ticks={summary.get('cook_wait_ticks')} "
                    f"cooldown={summary.get('destroy_cooldown_ticks')} "
                    f"verify={summary.get('verify_pass')}",
                    "info",
                )
        except Exception as exc:
            self._busy = False
            self._show_logs_tab()
            self.log(str(exc), "error")
            unreal.log_error(traceback.format_exc())

    def on_reset_registry(self):
        """Clear all bindings and recreate stubs from current DataTable types."""
        from .config import reset_registry_from_types

        types = self._layout_types()
        if not types:
            self.log("Cannot reset: bind the Layout first and make sure DataTable types are available", "warn")
            self._show_registry_tab()
            return
        try:
            from tkinter import messagebox
        except Exception:
            messagebox = None
        msg = (
            "Clear all asset bindings and regenerate pending type stubs from the current DataTable?\n"
            f"Types to rebuild: {', '.join(types)}\n"
            "This change will be written to disk immediately and cannot be undone."
        )
        if messagebox is not None:
            if not messagebox.askyesno("Reset Registry", msg, parent=self.root):
                return
        try:
            reset_registry_from_types(types)
            self.refresh_registry()
            self.log(f"registry Reset → rebuilt type stubs from current DataTable: {', '.join(types)}", "warn")
        except Exception as exc:
            self._show_logs_tab()
            self.log(str(exc), "error")
            unreal.log_error(traceback.format_exc())

    def refresh_all(self):
        self._quiet_refresh = True
        try:
            self.refresh_status()
            try:
                self.refresh_params()
            except Exception as exc:
                self.log(str(exc), "error")
            try:
                self.refresh_data()
            except Exception as exc:
                self.log(str(exc), "error")
            try:
                self.refresh_registry()
            except Exception as exc:
                self.log(str(exc), "error")
            try:
                self._seed_registry_from_layout()
            except Exception:
                pass
        finally:
            self._quiet_refresh = False
        try:
            self._prompt_if_assets_missing(block=False)
        except Exception:
            pass

def _system_ui_scale() -> float:
    """Windows display scale (1.0=100%, 1.5=150%, 2.0=200%)."""
    try:
        import ctypes

        get_sf = getattr(ctypes.windll.shcore, "GetScaleFactorForDevice", None)
        if get_sf is not None:
            factor = int(get_sf(0))  # DEVICE_PRIMARY
            if factor >= 100:
                return max(factor / 100.0, 1.0)
    except Exception:
        pass
    try:
        import ctypes

        get_dpi = getattr(ctypes.windll.user32, "GetDpiForSystem", None)
        if get_dpi is not None:
            dpi = float(get_dpi())
            if dpi >= 48:
                return max(dpi / 96.0, 1.0)
    except Exception:
        pass
    return 1.0

def _apply_display_scale(root, shell_scale: float) -> float:
    """Align Tk layout+fonts with Windows display scale (same coordinate space).

    ``tk scaling`` is pixels-per-point (= 96*scale/72), NOT the raw scale factor.
    Layout pads / button slots / window size all use the same ``shell_scale``.
    """
    scale = max(1.0, min(float(shell_scale or 1.0), 2.5))
    pp = (96.0 * scale) / 72.0
    try:
        root.tk.call("tk", "scaling", pp)
    except Exception:
        pass
    try:
        root._euw_ui_scale = scale  # type: ignore[attr-defined]
        root._euw_tk_pp = pp  # type: ignore[attr-defined]
    except Exception:
        pass
    return scale

def _pause_tk_pump(sec: float | None = None) -> None:
    """Pause Tk pumping briefly while Windows reports geometry changes."""
    global _g_pause_pump_until
    hold = float(_g_drag_pause_sec if sec is None else sec)
    _g_pause_pump_until = max(_g_pause_pump_until, time.monotonic() + max(0.05, hold))

def _on_tick(_delta: float):
    """Pump Tk from Slate tick; skip while window geometry is changing."""
    global _g_root, _g_last_geom, _g_pause_pump_until, _g_tick_counter

    if _g_root is None:
        return

    _g_tick_counter += 1
    if _g_tick_counter % max(1, _g_pump_every_n) != 0:
        return

    now = time.monotonic()
    try:
        geom = _g_root.winfo_geometry()
    except Exception:
        _shutdown_panel()
        return

    if _g_last_geom is not None and geom != _g_last_geom:
        _g_last_geom = geom
        _pause_tk_pump(_g_drag_pause_sec)
        return
    _g_last_geom = geom

    if now < _g_pause_pump_until:
        return

    try:
        # Full update is needed for clicks; never call during geometry-change pause.
        _g_root.update()
    except Exception as exc:
        msg = str(exc).lower()
        if "application has been destroyed" in msg or "invalid command name" in msg:
            _shutdown_panel()

def _shutdown_panel():
    global _g_root, _g_tick_handle, _g_app, _g_last_geom, _g_pause_pump_until
    if _g_tick_handle is not None:
        try:
            unreal.unregister_slate_post_tick_callback(_g_tick_handle)
        except Exception:
            pass
        _g_tick_handle = None
    if _g_root is not None:
        try:
            _g_root.destroy()
        except Exception:
            pass
    _g_root = None
    _g_app = None
    _g_last_geom = None
    _g_pause_pump_until = 0.0
    unreal.log("[euw_recook] panel closed")

def open_panel():
    global _g_root, _g_tick_handle, _g_app, _g_last_geom, _g_pause_pump_until, _g_tick_counter
    import tkinter as tk

    if _g_root is not None:
        try:
            _g_root.lift()
            _g_root.focus_force()
            if _g_app:
                _g_app._startup_bind()
                _g_app.refresh_all()
            return _g_app
        except Exception:
            _shutdown_panel()

    # Kill orphan default root (left behind after reload without shutdown)
    try:
        orphan = getattr(tk, "_default_root", None)
        if orphan is not None:
            try:
                orphan.destroy()
            except Exception:
                pass
    except Exception:
        pass

    # Match Windows display scale so layout slots and widget draw share one space
    scale = _system_ui_scale()
    root = tk.Tk()
    try:
        root.withdraw()
    except Exception:
        pass
    scale = _apply_display_scale(root, scale)

    root.protocol("WM_DELETE_WINDOW", _shutdown_panel)

    _g_root = root
    _g_last_geom = None
    _g_tick_counter = 0
    _g_pause_pump_until = time.monotonic() + 0.25
    _g_app = RecookPanelApp(root)

    try:
        w = int(_PANEL_W * scale)
        h = int(_PANEL_H * scale)
        root.geometry(f"{w}x{h}+80+80")
        root.deiconify()
        root.lift()
    except Exception:
        try:
            root.deiconify()
        except Exception:
            pass

    if _g_tick_handle is None:
        _g_tick_handle = unreal.register_slate_post_tick_callback(_on_tick)

    try:
        pp = float(getattr(root, "_euw_tk_pp", (96.0 * scale) / 72.0))
        _g_app.log(
            f"display scale ×{scale:.2f}; tk scaling={pp:.3f}px/pt; window {int(_PANEL_W * scale)}×{int(_PANEL_H * scale)}",
            "warn",
            also_unreal=False,
        )
    except Exception:
        pass

    return _g_app
