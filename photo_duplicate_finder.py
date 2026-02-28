#!/usr/bin/env python3
"""
Photo Duplicate Finder
======================
Portable application to find and manage duplicate photos across multiple folders.
Works on Windows, Linux and macOS.

Dependencies: Pillow, imagehash
Install: pip install -r requirements.txt
"""

import tkinter as tk
from tkinter import ttk, filedialog, messagebox
import threading
import os
import hashlib
import queue
import time
from pathlib import Path
from collections import defaultdict

try:
    from PIL import Image, ImageTk, ImageOps
    import imagehash
except ImportError:
    import subprocess, sys
    subprocess.check_call([sys.executable, "-m", "pip", "install", "Pillow", "imagehash"])
    from PIL import Image, ImageTk, ImageOps
    import imagehash

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

IMAGE_EXTENSIONS = {
    ".jpg", ".jpeg", ".png", ".gif", ".bmp",
    ".tiff", ".tif", ".webp", ".ico",
}

PREVIEW_SIZE = (400, 400)
THUMB_SIZE   = (64, 64)

# Palette de couleurs
CLR_BG       = "#1e1e2e"
CLR_PANEL    = "#2a2a3e"
CLR_ACCENT   = "#7c6af7"
CLR_DANGER   = "#f38ba8"
CLR_SUCCESS  = "#a6e3a1"
CLR_TEXT     = "#cdd6f4"
CLR_SUBTEXT  = "#6c7086"
CLR_SEL      = "#313244"
CLR_GROUP_A  = "#2a2a3e"
CLR_GROUP_B  = "#252535"

# ---------------------------------------------------------------------------
# Scanner (background logic)
# ---------------------------------------------------------------------------

class ImageScanner:
    """Finds duplicate images using MD5 hash + optional perceptual hash."""

    SUPPORTED_EXT = IMAGE_EXTENSIONS

    def __init__(self, use_phash: bool = True, phash_threshold: int = 8):
        self.use_phash = use_phash
        self.phash_threshold = phash_threshold

    # --- helpers -----------------------------------------------------------

    @staticmethod
    def _md5(path: Path) -> str | None:
        h = hashlib.md5()
        try:
            with open(path, "rb") as f:
                for chunk in iter(lambda: f.read(65536), b""):
                    h.update(chunk)
            return h.hexdigest()
        except OSError:
            return None

    @staticmethod
    def _phash(path: Path):
        try:
            with Image.open(path) as img:
                img = img.convert("RGB")
                return imagehash.phash(img)
        except Exception:
            return None

    @staticmethod
    def _collect_images(folders: list[str]) -> list[Path]:
        seen = set()
        result = []
        for folder in folders:
            p = Path(folder)
            if not p.is_dir():
                continue
            for child in p.rglob("*"):
                if child.suffix.lower() in IMAGE_EXTENSIONS and child.is_file():
                    resolved = child.resolve()
                    if resolved not in seen:
                        seen.add(resolved)
                        result.append(child)
        return result

    # --- main scan ---------------------------------------------------------

    def scan(
        self,
        folders: list[str],
        progress_cb=None,   # fn(current, total, path_str)
        cancel_event: threading.Event | None = None,
    ) -> list[list[str]]:
        """Return list of duplicate groups (each group = list of file paths)."""

        files = self._collect_images(folders)
        total = len(files)
        if total == 0:
            return []

        # Pass 1 – MD5 exact hash
        md5_map: dict[str, list[str]] = defaultdict(list)
        ungrouped: list[tuple[str, Path]] = []  # (md5, path) for unique md5 files

        md5_of: dict[str, str] = {}  # path_str -> md5

        for i, path in enumerate(files):
            if cancel_event and cancel_event.is_set():
                return []
            if progress_cb:
                progress_cb(i + 1, total, str(path))
            h = self._md5(path)
            if h:
                md5_map[h].append(str(path))
                md5_of[str(path)] = h

        exact_groups = [paths for paths in md5_map.values() if len(paths) > 1]
        already_grouped = {p for g in exact_groups for p in g}

        if not self.use_phash:
            return exact_groups

        # Pass 2 – perceptual hash for near-duplicates among ungrouped files
        ungrouped_files = [p for p in files if str(p) not in already_grouped]
        if not ungrouped_files:
            return exact_groups

        phash_data: list[tuple[str, object]] = []
        offset = len(files) - len(ungrouped_files)
        for i, path in enumerate(ungrouped_files):
            if cancel_event and cancel_event.is_set():
                return exact_groups
            if progress_cb:
                progress_cb(offset + i + 1, total, f"[phash] {path}")
            ph = self._phash(path)
            if ph is not None:
                phash_data.append((str(path), ph))

        # Cluster by perceptual hash distance
        processed = set()
        near_groups = []
        for i, (p1, h1) in enumerate(phash_data):
            if p1 in processed:
                continue
            group = [p1]
            processed.add(p1)
            for p2, h2 in phash_data[i + 1:]:
                if p2 in processed:
                    continue
                if (h1 - h2) <= self.phash_threshold:
                    group.append(p2)
                    processed.add(p2)
            if len(group) > 1:
                near_groups.append(group)

        return exact_groups + near_groups


# ---------------------------------------------------------------------------
# Thumbnail cache
# ---------------------------------------------------------------------------

class ThumbnailCache:
    def __init__(self, size=THUMB_SIZE):
        self._cache: dict[str, ImageTk.PhotoImage] = {}
        self.size = size

    def get(self, path: str) -> ImageTk.PhotoImage | None:
        if path in self._cache:
            return self._cache[path]
        try:
            with Image.open(path) as img:
                img = ImageOps.exif_transpose(img)
                img.thumbnail(self.size, Image.LANCZOS)
                # Pad to square
                sq = Image.new("RGB", self.size, (40, 40, 60))
                offset = ((self.size[0] - img.width) // 2, (self.size[1] - img.height) // 2)
                sq.paste(img, offset)
                tk_img = ImageTk.PhotoImage(sq)
                self._cache[path] = tk_img
                return tk_img
        except Exception:
            return None

    def clear(self):
        self._cache.clear()


# ---------------------------------------------------------------------------
# Main Application
# ---------------------------------------------------------------------------

class PhotoDuplicateApp:

    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("Photo Duplicate Finder")
        self.root.geometry("1280x820")
        self.root.minsize(900, 600)
        self.root.configure(bg=CLR_BG)

        # State
        self.folders: list[str] = []
        self.groups: list[list[str]] = []          # duplicate groups from scanner
        self.checked_vars: dict[str, tk.BooleanVar] = {}   # path -> BooleanVar
        self.cancel_event = threading.Event()
        self.scan_queue: queue.Queue = queue.Queue()
        self.thumb_cache = ThumbnailCache()
        self.preview_photo = None   # keep reference

        # Scanner options
        self.var_phash = tk.BooleanVar(value=True)
        self.var_threshold = tk.IntVar(value=8)
        self.var_recursive = tk.BooleanVar(value=True)

        self._build_ui()
        self._poll_scan_queue()

    # -----------------------------------------------------------------------
    # UI construction
    # -----------------------------------------------------------------------

    def _build_ui(self):
        self._build_toolbar()

        # Main PanedWindow (horizontal)
        paned = tk.PanedWindow(self.root, orient=tk.HORIZONTAL,
                               bg=CLR_BG, sashwidth=5, sashrelief=tk.FLAT)
        paned.pack(fill=tk.BOTH, expand=True, padx=6, pady=(0, 6))

        left  = self._build_left_panel(paned)
        center = self._build_center_panel(paned)
        right  = self._build_right_panel(paned)

        paned.add(left,   minsize=220, width=240)
        paned.add(center, minsize=380)
        paned.add(right,  minsize=260, width=380)

        self._build_statusbar()

    # --- Toolbar -----------------------------------------------------------

    def _build_toolbar(self):
        bar = tk.Frame(self.root, bg=CLR_PANEL, height=52)
        bar.pack(fill=tk.X, padx=0, pady=0)

        # Logo / title
        tk.Label(bar, text="🔍 Photo Duplicate Finder", bg=CLR_PANEL, fg=CLR_TEXT,
                 font=("Segoe UI", 13, "bold")).pack(side=tk.LEFT, padx=14, pady=10)

        # Separator
        tk.Frame(bar, bg=CLR_SUBTEXT, width=1).pack(side=tk.LEFT, fill=tk.Y, pady=8, padx=4)

        # Options
        chk_ph = tk.Checkbutton(bar, text="Hachage perceptuel",
                                variable=self.var_phash,
                                bg=CLR_PANEL, fg=CLR_TEXT,
                                selectcolor=CLR_BG,
                                activebackground=CLR_PANEL,
                                font=("Segoe UI", 9))
        chk_ph.pack(side=tk.LEFT, padx=(10, 2))

        tk.Label(bar, text="Seuil:", bg=CLR_PANEL, fg=CLR_SUBTEXT,
                 font=("Segoe UI", 9)).pack(side=tk.LEFT)
        tk.Spinbox(bar, from_=0, to=20, textvariable=self.var_threshold,
                   width=4, bg=CLR_BG, fg=CLR_TEXT,
                   buttonbackground=CLR_PANEL,
                   relief=tk.FLAT).pack(side=tk.LEFT, padx=(2, 12))

        # Buttons (right side)
        self.btn_scan = tk.Button(bar, text="▶  Lancer l'analyse",
                                  command=self._start_scan,
                                  bg=CLR_ACCENT, fg="white",
                                  relief=tk.FLAT, cursor="hand2",
                                  font=("Segoe UI", 9, "bold"), padx=10)
        self.btn_scan.pack(side=tk.RIGHT, padx=6, pady=10)

        self.btn_cancel = tk.Button(bar, text="■  Annuler",
                                    command=self._cancel_scan,
                                    bg=CLR_SUBTEXT, fg="white",
                                    relief=tk.FLAT, cursor="hand2",
                                    font=("Segoe UI", 9), padx=10,
                                    state=tk.DISABLED)
        self.btn_cancel.pack(side=tk.RIGHT, padx=(0, 2), pady=10)

    # --- Left panel : folder list ------------------------------------------

    def _build_left_panel(self, parent) -> tk.Frame:
        frame = tk.Frame(parent, bg=CLR_PANEL)

        tk.Label(frame, text="DOSSIERS", bg=CLR_PANEL, fg=CLR_SUBTEXT,
                 font=("Segoe UI", 8, "bold")).pack(anchor=tk.W, padx=10, pady=(10, 4))

        # Listbox + scrollbar
        lb_frame = tk.Frame(frame, bg=CLR_PANEL)
        lb_frame.pack(fill=tk.BOTH, expand=True, padx=6)

        self.lb_folders = tk.Listbox(lb_frame, bg=CLR_BG, fg=CLR_TEXT,
                                     selectbackground=CLR_ACCENT,
                                     borderwidth=0, relief=tk.FLAT,
                                     activestyle="none",
                                     font=("Segoe UI", 9))
        sb = tk.Scrollbar(lb_frame, command=self.lb_folders.yview,
                          bg=CLR_PANEL, troughcolor=CLR_BG)
        self.lb_folders.configure(yscrollcommand=sb.set)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        self.lb_folders.pack(fill=tk.BOTH, expand=True)

        # Buttons
        btn_frame = tk.Frame(frame, bg=CLR_PANEL)
        btn_frame.pack(fill=tk.X, padx=6, pady=6)
        tk.Button(btn_frame, text="+ Ajouter",
                  command=self._add_folder,
                  bg=CLR_ACCENT, fg="white", relief=tk.FLAT,
                  cursor="hand2", font=("Segoe UI", 9),
                  width=10).pack(side=tk.LEFT, padx=(0, 4))
        tk.Button(btn_frame, text="✕ Retirer",
                  command=self._remove_folder,
                  bg=CLR_BG, fg=CLR_TEXT, relief=tk.FLAT,
                  cursor="hand2", font=("Segoe UI", 9),
                  width=10).pack(side=tk.LEFT)

        return frame

    # --- Center panel : results tree ---------------------------------------

    def _build_center_panel(self, parent) -> tk.Frame:
        frame = tk.Frame(parent, bg=CLR_BG)

        header = tk.Frame(frame, bg=CLR_BG)
        header.pack(fill=tk.X, padx=8, pady=(8, 4))

        tk.Label(header, text="DOUBLONS TROUVÉS", bg=CLR_BG, fg=CLR_SUBTEXT,
                 font=("Segoe UI", 8, "bold")).pack(side=tk.LEFT)

        # Quick actions
        tk.Button(header, text="Tout sélectionner",
                  command=self._select_all,
                  bg=CLR_BG, fg=CLR_SUBTEXT, relief=tk.FLAT,
                  cursor="hand2", font=("Segoe UI", 8)).pack(side=tk.RIGHT)
        tk.Button(header, text="Tout désélectionner",
                  command=self._deselect_all,
                  bg=CLR_BG, fg=CLR_SUBTEXT, relief=tk.FLAT,
                  cursor="hand2", font=("Segoe UI", 8)).pack(side=tk.RIGHT, padx=4)

        # Canvas + scrollbar (to host checkboxes)
        self.tree_canvas = tk.Canvas(frame, bg=CLR_BG, borderwidth=0,
                                     highlightthickness=0)
        self.tree_scroll = tk.Scrollbar(frame, orient=tk.VERTICAL,
                                        command=self.tree_canvas.yview,
                                        bg=CLR_PANEL, troughcolor=CLR_BG)
        self.tree_canvas.configure(yscrollcommand=self.tree_scroll.set)
        self.tree_scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.tree_canvas.pack(fill=tk.BOTH, expand=True, padx=(8, 0), pady=(0, 8))

        self.tree_inner = tk.Frame(self.tree_canvas, bg=CLR_BG)
        self.canvas_window = self.tree_canvas.create_window(
            (0, 0), window=self.tree_inner, anchor=tk.NW)

        self.tree_inner.bind("<Configure>", self._on_tree_configure)
        self.tree_canvas.bind("<Configure>", self._on_canvas_configure)
        # Mouse wheel
        self.tree_canvas.bind_all("<MouseWheel>", self._on_mousewheel)

        # Empty state label
        self.lbl_empty = tk.Label(self.tree_inner,
                                  text="Ajoutez des dossiers puis lancez l'analyse.",
                                  bg=CLR_BG, fg=CLR_SUBTEXT,
                                  font=("Segoe UI", 10))
        self.lbl_empty.pack(pady=40)

        # Bottom action bar
        action_bar = tk.Frame(frame, bg=CLR_PANEL, height=46)
        action_bar.pack(fill=tk.X)
        action_bar.pack_propagate(False)

        self.btn_delete = tk.Button(action_bar, text="🗑  Supprimer la sélection",
                                    command=self._delete_selected,
                                    bg=CLR_DANGER, fg="white", relief=tk.FLAT,
                                    cursor="hand2", font=("Segoe UI", 9, "bold"),
                                    padx=14, state=tk.DISABLED)
        self.btn_delete.pack(side=tk.RIGHT, padx=10, pady=8)

        self.lbl_selection = tk.Label(action_bar, text="",
                                      bg=CLR_PANEL, fg=CLR_SUBTEXT,
                                      font=("Segoe UI", 9))
        self.lbl_selection.pack(side=tk.LEFT, padx=10)

        return frame

    # --- Right panel : preview ---------------------------------------------

    def _build_right_panel(self, parent) -> tk.Frame:
        frame = tk.Frame(parent, bg=CLR_PANEL)

        tk.Label(frame, text="APERÇU", bg=CLR_PANEL, fg=CLR_SUBTEXT,
                 font=("Segoe UI", 8, "bold")).pack(anchor=tk.W, padx=10, pady=(10, 4))

        # Preview image
        self.lbl_preview = tk.Label(frame, bg=CLR_BG, cursor="hand2")
        self.lbl_preview.pack(fill=tk.BOTH, expand=True, padx=6, pady=(0, 6))
        self.lbl_preview.bind("<Button-1>", self._open_in_explorer)

        # Info area
        info_frame = tk.Frame(frame, bg=CLR_PANEL)
        info_frame.pack(fill=tk.X, padx=6, pady=(0, 6))

        self.lbl_info_name = tk.Label(info_frame, text="",
                                      bg=CLR_PANEL, fg=CLR_TEXT,
                                      font=("Segoe UI", 9, "bold"),
                                      wraplength=340, justify=tk.LEFT)
        self.lbl_info_name.pack(anchor=tk.W)

        self.lbl_info_path = tk.Label(info_frame, text="",
                                      bg=CLR_PANEL, fg=CLR_SUBTEXT,
                                      font=("Segoe UI", 8),
                                      wraplength=340, justify=tk.LEFT)
        self.lbl_info_path.pack(anchor=tk.W)

        self.lbl_info_meta = tk.Label(info_frame, text="",
                                      bg=CLR_PANEL, fg=CLR_SUBTEXT,
                                      font=("Segoe UI", 8))
        self.lbl_info_meta.pack(anchor=tk.W, pady=(2, 0))

        return frame

    # --- Status bar --------------------------------------------------------

    def _build_statusbar(self):
        bar = tk.Frame(self.root, bg=CLR_PANEL, height=28)
        bar.pack(fill=tk.X, side=tk.BOTTOM)
        bar.pack_propagate(False)

        self.lbl_status = tk.Label(bar, text="Prêt", bg=CLR_PANEL,
                                   fg=CLR_SUBTEXT, font=("Segoe UI", 8))
        self.lbl_status.pack(side=tk.LEFT, padx=10)

        self.progress_bar = ttk.Progressbar(bar, mode="determinate",
                                             length=200)
        self.progress_bar.pack(side=tk.RIGHT, padx=10, pady=4)

    # -----------------------------------------------------------------------
    # Folder management
    # -----------------------------------------------------------------------

    def _add_folder(self):
        path = filedialog.askdirectory(title="Sélectionner un dossier")
        if path and path not in self.folders:
            self.folders.append(path)
            # Show shortened path
            display = Path(path).name or path
            self.lb_folders.insert(tk.END, path)
            self._set_status(f"{len(self.folders)} dossier(s) sélectionné(s)")

    def _remove_folder(self):
        sel = self.lb_folders.curselection()
        if not sel:
            return
        idx = sel[0]
        self.lb_folders.delete(idx)
        self.folders.pop(idx)
        self._set_status(f"{len(self.folders)} dossier(s) sélectionné(s)")

    # -----------------------------------------------------------------------
    # Scan
    # -----------------------------------------------------------------------

    def _start_scan(self):
        if not self.folders:
            messagebox.showwarning("Aucun dossier",
                                   "Veuillez ajouter au moins un dossier à analyser.")
            return

        self.cancel_event.clear()
        self.btn_scan.config(state=tk.DISABLED)
        self.btn_cancel.config(state=tk.NORMAL)
        self.btn_delete.config(state=tk.DISABLED)
        self.progress_bar["value"] = 0
        self._set_status("Analyse en cours…")
        self._clear_results()

        scanner = ImageScanner(
            use_phash=self.var_phash.get(),
            phash_threshold=self.var_threshold.get(),
        )
        folders = list(self.folders)

        def run():
            try:
                groups = scanner.scan(
                    folders,
                    progress_cb=lambda cur, tot, path: self.scan_queue.put(("progress", cur, tot, path)),
                    cancel_event=self.cancel_event,
                )
                self.scan_queue.put(("done", groups))
            except Exception as e:
                self.scan_queue.put(("error", str(e)))

        threading.Thread(target=run, daemon=True).start()

    def _cancel_scan(self):
        self.cancel_event.set()
        self._set_status("Annulation…")

    def _poll_scan_queue(self):
        try:
            while True:
                msg = self.scan_queue.get_nowait()
                if msg[0] == "progress":
                    _, cur, tot, path = msg
                    pct = int(cur / tot * 100) if tot else 0
                    self.progress_bar["value"] = pct
                    short = Path(path).name
                    self._set_status(f"Analyse : {cur}/{tot} — {short}")
                elif msg[0] == "done":
                    self._on_scan_done(msg[1])
                elif msg[0] == "error":
                    messagebox.showerror("Erreur", f"Erreur lors de l'analyse :\n{msg[1]}")
                    self._scan_finished()
        except queue.Empty:
            pass
        self.root.after(100, self._poll_scan_queue)

    def _on_scan_done(self, groups: list[list[str]]):
        self.groups = groups
        self._render_results()
        self._scan_finished()
        n_groups = len(groups)
        n_files = sum(len(g) for g in groups)
        self._set_status(
            f"Analyse terminée — {n_groups} groupe(s) de doublons, {n_files} fichier(s) concerné(s)"
        )
        self.progress_bar["value"] = 100

    def _scan_finished(self):
        self.btn_scan.config(state=tk.NORMAL)
        self.btn_cancel.config(state=tk.DISABLED)

    # -----------------------------------------------------------------------
    # Result rendering
    # -----------------------------------------------------------------------

    def _clear_results(self):
        for w in self.tree_inner.winfo_children():
            w.destroy()
        self.checked_vars.clear()
        self.thumb_cache.clear()
        self.preview_photo = None
        self.lbl_preview.config(image="", text="")
        self.lbl_info_name.config(text="")
        self.lbl_info_path.config(text="")
        self.lbl_info_meta.config(text="")

    def _render_results(self):
        self._clear_results()

        if not self.groups:
            tk.Label(self.tree_inner, text="✓  Aucun doublon trouvé.",
                     bg=CLR_BG, fg=CLR_SUCCESS,
                     font=("Segoe UI", 11)).pack(pady=40)
            return

        for g_idx, group in enumerate(self.groups):
            self._render_group(g_idx, group)

        self._update_selection_label()
        self.btn_delete.config(state=tk.NORMAL)

    def _render_group(self, g_idx: int, paths: list[str]):
        group_bg = CLR_GROUP_A if g_idx % 2 == 0 else CLR_GROUP_B

        # Group header
        header_frame = tk.Frame(self.tree_inner, bg=CLR_PANEL)
        header_frame.pack(fill=tk.X, padx=4, pady=(6, 0))

        tk.Label(header_frame,
                 text=f"  Groupe {g_idx + 1}  —  {len(paths)} fichiers",
                 bg=CLR_PANEL, fg=CLR_TEXT,
                 font=("Segoe UI", 9, "bold")).pack(side=tk.LEFT, pady=4)

        # "Keep one" button
        def keep_first(gidx=g_idx):
            grp = self.groups[gidx]
            for i, p in enumerate(grp):
                if p in self.checked_vars:
                    self.checked_vars[p].set(i != 0)   # keep first unchecked
            self._update_selection_label()

        tk.Button(header_frame, text="Garder le premier",
                  command=keep_first,
                  bg=CLR_PANEL, fg=CLR_SUBTEXT, relief=tk.FLAT,
                  cursor="hand2", font=("Segoe UI", 8)).pack(side=tk.RIGHT, padx=6)

        # Rows for each file
        rows_frame = tk.Frame(self.tree_inner, bg=group_bg)
        rows_frame.pack(fill=tk.X, padx=4, pady=(0, 2))

        for path in paths:
            self._render_file_row(rows_frame, path, group_bg)

    def _render_file_row(self, parent: tk.Frame, path: str, bg: str):
        var = tk.BooleanVar(value=False)
        self.checked_vars[path] = var

        row = tk.Frame(parent, bg=bg, cursor="hand2")
        row.pack(fill=tk.X, padx=4, pady=2)

        # Checkbox
        chk = tk.Checkbutton(row, variable=var, bg=bg,
                              activebackground=bg,
                              selectcolor=CLR_BG,
                              command=self._update_selection_label)
        chk.pack(side=tk.LEFT, padx=(4, 2))

        # Thumbnail (loaded lazily in after())
        thumb_lbl = tk.Label(row, bg=bg, width=THUMB_SIZE[0], height=THUMB_SIZE[1])
        thumb_lbl.pack(side=tk.LEFT, padx=4, pady=2)

        # Bind click to preview
        def on_click(event, p=path):
            self._show_preview(p)
        for widget in (row, thumb_lbl):
            widget.bind("<Button-1>", on_click)

        # Text info
        text_frame = tk.Frame(row, bg=bg)
        text_frame.pack(side=tk.LEFT, fill=tk.X, expand=True)
        text_frame.bind("<Button-1>", on_click)

        p = Path(path)
        tk.Label(text_frame, text=p.name, bg=bg, fg=CLR_TEXT,
                 font=("Segoe UI", 9, "bold"), anchor=tk.W).pack(fill=tk.X)
        tk.Label(text_frame, text=str(p.parent), bg=bg, fg=CLR_SUBTEXT,
                 font=("Segoe UI", 8), anchor=tk.W).pack(fill=tk.X)

        try:
            size = p.stat().st_size
            size_str = self._fmt_size(size)
        except OSError:
            size_str = "?"

        tk.Label(text_frame, text=size_str, bg=bg, fg=CLR_SUBTEXT,
                 font=("Segoe UI", 8), anchor=tk.W).pack(fill=tk.X)

        # Lazy thumbnail load
        self.root.after(50, lambda lbl=thumb_lbl, p=path: self._load_thumb(lbl, p))

    def _load_thumb(self, label: tk.Label, path: str):
        try:
            img = self.thumb_cache.get(path)
            if img:
                label.config(image=img)
                label._img_ref = img
        except Exception:
            pass

    # -----------------------------------------------------------------------
    # Preview
    # -----------------------------------------------------------------------

    def _show_preview(self, path: str):
        self.current_preview_path = path
        p = Path(path)

        try:
            with Image.open(path) as img:
                img = ImageOps.exif_transpose(img)
                # Fit into preview area
                w, h = PREVIEW_SIZE
                img.thumbnail((w, h), Image.LANCZOS)
                self.preview_photo = ImageTk.PhotoImage(img)
                self.lbl_preview.config(image=self.preview_photo, text="")

                # Meta info
                try:
                    size = p.stat().st_size
                    mtime = p.stat().st_mtime
                    import datetime
                    dt = datetime.datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %H:%M")
                    meta = f"{img.size[0]}×{img.size[1]} px  •  {self._fmt_size(size)}  •  {dt}"
                except Exception:
                    meta = ""

                self.lbl_info_name.config(text=p.name)
                self.lbl_info_path.config(text=str(p.parent))
                self.lbl_info_meta.config(text=meta)
        except Exception as e:
            self.lbl_preview.config(image="", text=f"Impossible\nd'ouvrir l'image\n\n{e}",
                                    fg=CLR_DANGER, font=("Segoe UI", 9))
            self.lbl_info_name.config(text=p.name)
            self.lbl_info_path.config(text=str(p.parent))
            self.lbl_info_meta.config(text="")

    def _open_in_explorer(self, _event=None):
        if not self.current_preview_path:
            return
        p = Path(self.current_preview_path)
        import platform, subprocess
        system = platform.system()
        try:
            if system == "Windows":
                subprocess.run(["explorer", "/select,", str(p)], check=False)
            elif system == "Darwin":
                subprocess.run(["open", "-R", str(p)], check=False)
            else:
                subprocess.run(["xdg-open", str(p.parent)], check=False)
        except Exception:
            pass

    # -----------------------------------------------------------------------
    # Selection & deletion
    # -----------------------------------------------------------------------

    def _select_all(self):
        for var in self.checked_vars.values():
            var.set(True)
        self._update_selection_label()

    def _deselect_all(self):
        for var in self.checked_vars.values():
            var.set(False)
        self._update_selection_label()

    def _update_selection_label(self):
        n = sum(1 for v in self.checked_vars.values() if v.get())
        if n == 0:
            self.lbl_selection.config(text="")
        else:
            self.lbl_selection.config(text=f"{n} fichier(s) sélectionné(s)")

    def _delete_selected(self):
        to_delete = [p for p, v in self.checked_vars.items() if v.get()]
        if not to_delete:
            messagebox.showinfo("Aucune sélection", "Veuillez sélectionner des fichiers à supprimer.")
            return

        answer = messagebox.askyesno(
            "Confirmer la suppression",
            f"Êtes-vous sûr de vouloir supprimer définitivement\n{len(to_delete)} fichier(s) ?\n\n"
            "Cette action est irréversible.",
            icon="warning",
        )
        if not answer:
            return

        errors = []
        deleted = 0
        for path in to_delete:
            try:
                Path(path).unlink()
                deleted += 1
            except OSError as e:
                errors.append(f"{path}: {e}")

        if errors:
            messagebox.showerror("Erreurs", f"{len(errors)} fichier(s) non supprimé(s) :\n\n"
                                            + "\n".join(errors[:5]))

        self._set_status(f"{deleted} fichier(s) supprimé(s).")

        # Refresh results: remove deleted files from groups
        new_groups = []
        deleted_set = set(to_delete) - set(errors)
        for group in self.groups:
            new_group = [p for p in group if p not in deleted_set]
            if len(new_group) > 1:
                new_groups.append(new_group)
        self.groups = new_groups
        self._render_results()

    # -----------------------------------------------------------------------
    # Canvas / scrolling helpers
    # -----------------------------------------------------------------------

    def _on_tree_configure(self, event):
        self.tree_canvas.configure(scrollregion=self.tree_canvas.bbox("all"))

    def _on_canvas_configure(self, event):
        self.tree_canvas.itemconfig(self.canvas_window, width=event.width)

    def _on_mousewheel(self, event):
        # Only scroll if cursor is over the tree canvas
        widget_under = self.root.winfo_containing(event.x_root, event.y_root)
        if widget_under and (
            widget_under == self.tree_canvas or
            str(widget_under).startswith(str(self.tree_inner))
        ):
            self.tree_canvas.yview_scroll(-1 * (event.delta // 120), "units")

    # -----------------------------------------------------------------------
    # Utilities
    # -----------------------------------------------------------------------

    def _set_status(self, text: str):
        self.lbl_status.config(text=text)
        self.root.update_idletasks()

    @staticmethod
    def _fmt_size(n: int) -> str:
        for unit in ("o", "Ko", "Mo", "Go"):
            if n < 1024:
                return f"{n:.0f} {unit}"
            n /= 1024
        return f"{n:.1f} To"


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main():
    root = tk.Tk()
    # Icon (ignore error on systems without it)
    try:
        root.iconbitmap(default="")
    except Exception:
        pass
    app = PhotoDuplicateApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
