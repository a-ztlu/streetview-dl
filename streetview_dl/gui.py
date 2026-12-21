"""Minimal Tkinter front-end for streetview-dl."""

import os
import queue
import shlex
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, scrolledtext, ttk
from typing import List

import click
from rich.console import Console

from streetview_dl import __version__, cli
from streetview_dl.auth import load_config, save_config

# Queued by the worker thread so only the Tk thread touches widgets.
DONE = object()


class QueueWriter:
    """File-like object that forwards writes to a queue drained by the UI thread."""

    def __init__(self, q: "queue.Queue[object]") -> None:
        self.q = q

    def write(self, text: str) -> int:
        if text:
            self.q.put(text)
        return len(text)

    def flush(self) -> None:
        pass

    def isatty(self) -> bool:
        return False


class App(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title(f"streetview-dl {__version__}")
        self.geometry("760x640")
        self.minsize(640, 520)

        self.log_queue: "queue.Queue[object]" = queue.Queue()
        writer = QueueWriter(self.log_queue)
        # Windowed (no-console) builds have sys.stdout = None; route everything to the log.
        sys.stdout = writer
        sys.stderr = writer
        cli.console = Console(file=writer, width=100, color_system=None)

        config = load_config()
        self.api_key = tk.StringVar(
            value=os.getenv("GOOGLE_MAPS_API_KEY") or config.get("api_key", "")
        )
        self.out_dir = tk.StringVar(value=str(Path.home() / "Pictures"))
        self.running = False

        self._build_ui()
        self.after(100, self._drain_log)

    def _build_ui(self) -> None:
        pad = {"padx": 6, "pady": 3}

        top = ttk.Frame(self)
        top.pack(fill="x", **pad)
        ttk.Label(top, text="API key").grid(row=0, column=0, sticky="w")
        ttk.Entry(top, textvariable=self.api_key, show="•", width=50).grid(
            row=0, column=1, sticky="ew"
        )
        ttk.Button(top, text="Save", command=self._save_key).grid(row=0, column=2)
        ttk.Label(top, text="Output folder").grid(row=1, column=0, sticky="w")
        ttk.Entry(top, textvariable=self.out_dir).grid(row=1, column=1, sticky="ew")
        ttk.Button(top, text="Browse…", command=self._pick_dir).grid(row=1, column=2)
        top.columnconfigure(1, weight=1)

        tabs = ttk.Notebook(self)
        tabs.pack(fill="x", **pad)
        tabs.add(self._download_tab(tabs), text="Download")
        tabs.add(self._query_tab(tabs), text="Query by coordinates")

        self.log = scrolledtext.ScrolledText(self, height=14, font=("Courier", 9))
        self.log.pack(fill="both", expand=True, **pad)

    def _download_tab(self, parent: ttk.Notebook) -> ttk.Frame:
        f = ttk.Frame(parent, padding=6)
        self.url = tk.StringVar()
        self.batch = tk.StringVar()
        self.quality = tk.StringVar(value="medium")
        self.fmt = tk.StringVar(value="jpg")
        self.fov = tk.StringVar()
        self.filter = tk.StringVar(value="none")
        self.clip = tk.StringVar(value="none")
        self.no_crop = tk.BooleanVar()
        self.metadata = tk.BooleanVar()
        self.historical = tk.StringVar(value="off")
        self.extra = tk.StringVar()

        ttk.Label(f, text="Street View URL").grid(row=0, column=0, sticky="w")
        ttk.Entry(f, textvariable=self.url).grid(row=0, column=1, columnspan=5, sticky="ew")
        ttk.Label(f, text="…or batch file").grid(row=1, column=0, sticky="w")
        ttk.Entry(f, textvariable=self.batch).grid(row=1, column=1, columnspan=4, sticky="ew")
        ttk.Button(f, text="Browse…", command=self._pick_batch).grid(row=1, column=5)

        def combo(row: int, col: int, label: str, var: tk.StringVar, values: List[str]) -> None:
            ttk.Label(f, text=label).grid(row=row, column=col, sticky="w")
            ttk.Combobox(f, textvariable=var, values=values, state="readonly", width=10).grid(
                row=row, column=col + 1, sticky="w"
            )

        combo(2, 0, "Quality", self.quality, ["low", "medium", "high"])
        combo(2, 2, "Format", self.fmt, ["jpg", "png", "webp"])
        combo(2, 4, "Filter", self.filter, ["none", "bw", "sepia", "vintage"])
        combo(3, 0, "Clip", self.clip, ["none", "left", "right"])
        combo(3, 4, "Historical", self.historical, ["off", "list", "download"])
        ttk.Label(f, text="FOV (60-360)").grid(row=3, column=2, sticky="w")
        ttk.Entry(f, textvariable=self.fov, width=12).grid(row=3, column=3, sticky="w")

        ttk.Checkbutton(f, text="Keep full height (no crop)", variable=self.no_crop).grid(
            row=4, column=0, columnspan=2, sticky="w"
        )
        ttk.Checkbutton(f, text="Save metadata JSON", variable=self.metadata).grid(
            row=4, column=2, columnspan=2, sticky="w"
        )
        ttk.Label(f, text="Extra CLI options").grid(row=5, column=0, sticky="w")
        ttk.Entry(f, textvariable=self.extra).grid(row=5, column=1, columnspan=5, sticky="ew")

        self.dl_btn = ttk.Button(f, text="Download", command=self._run_download)
        self.dl_btn.grid(row=6, column=0, columnspan=6, pady=(8, 0))
        for c in (1, 3, 5):
            f.columnconfigure(c, weight=1)
        for child in f.winfo_children():
            child.grid_configure(padx=3, pady=2)
        return f

    def _query_tab(self, parent: ttk.Notebook) -> ttk.Frame:
        f = ttk.Frame(parent, padding=6)
        self.lat = tk.StringVar()
        self.lng = tk.StringVar()
        self.radius = tk.StringVar(value="50")
        self.max_results = tk.StringVar(value="5")

        for i, (label, var) in enumerate(
            [("Latitude", self.lat), ("Longitude", self.lng),
             ("Radius (m)", self.radius), ("Max results", self.max_results)]
        ):
            ttk.Label(f, text=label).grid(row=i // 2, column=(i % 2) * 2, sticky="w", padx=3, pady=2)
            ttk.Entry(f, textvariable=var, width=16).grid(
                row=i // 2, column=(i % 2) * 2 + 1, sticky="w", padx=3, pady=2
            )
        self.q_btn = ttk.Button(f, text="Search", command=self._run_query)
        self.q_btn.grid(row=2, column=0, columnspan=4, pady=(8, 0))
        return f

    def _pick_dir(self) -> None:
        d = filedialog.askdirectory(initialdir=self.out_dir.get() or None)
        if d:
            self.out_dir.set(d)

    def _pick_batch(self) -> None:
        p = filedialog.askopenfilename(filetypes=[("Text files", "*.txt"), ("All files", "*")])
        if p:
            self.batch.set(p)

    def _save_key(self) -> None:
        config = load_config()
        config["api_key"] = self.api_key.get().strip()
        save_config(config)
        messagebox.showinfo("streetview-dl", "API key saved.")

    def _common_args(self) -> List[str]:
        key = self.api_key.get().strip()
        if not key:
            raise ValueError("Enter a Google Maps API key first.")
        return ["--api-key", key]

    def _run_download(self) -> None:
        url, batch = self.url.get().strip(), self.batch.get().strip()
        if not url and not batch:
            messagebox.showerror("streetview-dl", "Enter a URL or choose a batch file.")
            return
        try:
            args = self._common_args()
        except ValueError as e:
            messagebox.showerror("streetview-dl", str(e))
            return
        args += ["--quality", self.quality.get(), "--format", self.fmt.get(),
                 "--filter", self.filter.get(), "--clip", self.clip.get()]
        if self.fov.get().strip():
            args += ["--fov", self.fov.get().strip()]
        if self.no_crop.get():
            args.append("--no-crop")
        if self.metadata.get():
            args.append("--metadata")
        if self.historical.get() == "list":
            args.append("--historical")
        elif self.historical.get() == "download":
            args.append("--historical-download")
        if batch:
            args += ["--batch", batch, "--output-dir", self.out_dir.get()]
        else:
            args.append(url)
        args += shlex.split(self.extra.get(), posix=os.name != "nt")
        self._start(cli.main, args)

    def _run_query(self) -> None:
        try:
            args = self._common_args()
        except ValueError as e:
            messagebox.showerror("streetview-dl", str(e))
            return
        args += ["--lat", self.lat.get().strip(), "--lng", self.lng.get().strip(),
                 "--radius", self.radius.get().strip(),
                 "--max-results", self.max_results.get().strip()]
        self._start(cli.query_command, args)

    def _start(self, command: click.Command, args: List[str]) -> None:
        if self.running:
            return
        out_dir = Path(self.out_dir.get()).expanduser()
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            messagebox.showerror("streetview-dl", f"Cannot use output folder: {e}")
            return
        self._set_running(True)
        self.log.delete("1.0", "end")
        threading.Thread(target=self._worker, args=(command, args, out_dir), daemon=True).start()

    def _worker(self, command: click.Command, args: List[str], out_dir: Path) -> None:
        # The CLI writes relative paths into the working directory.
        os.chdir(out_dir)
        try:
            command.main(args=args, prog_name="streetview-dl", standalone_mode=False)
            print(f"\nDone. Files are in: {out_dir}")
        except click.ClickException as e:
            print(f"Error: {e.format_message()}")
        except SystemExit:
            pass
        except Exception as e:
            print(f"Error: {e}")
        finally:
            self.log_queue.put(DONE)

    def _set_running(self, running: bool) -> None:
        self.running = running
        state = "disabled" if running else "normal"
        self.dl_btn.configure(state=state)
        self.q_btn.configure(state=state)

    def _drain_log(self) -> None:
        chunks = []
        while not self.log_queue.empty():
            item = self.log_queue.get_nowait()
            if item is DONE:
                self._set_running(False)
            else:
                chunks.append(item)
        if chunks:
            self.log.insert("end", "".join(chunks))
            self.log.see("end")
        self.after(100, self._drain_log)


def run() -> None:
    App().mainloop()


if __name__ == "__main__":
    run()
