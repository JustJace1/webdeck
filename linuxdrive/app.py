"""The window."""

import os
import queue
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from . import disks
from .copier import Cancelled, Copier
from .ext4 import READ_ERRORS, ROOT_INODE, FsError

TITLE = "Linux Drive Reader"


def human(size):
    for unit in ("bytes", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return "%d %s" % (size, unit) if unit == "bytes" else "%.1f %s" % (size, unit)
        size /= 1024


def date(timestamp):
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(timestamp))
    except (OSError, OverflowError, ValueError):
        return ""


class Row:
    def __init__(self, fs, trail, entry):
        self.entry = entry
        self.is_dir = False
        self.size = self.mtime = 0
        self.kind = "File"
        try:
            inode = fs.inode(entry.inode)
            link = inode.is_link
            if link:
                self.kind = "Broken link"
                inode = fs.resolve(trail, fs.link_target(inode))[-1]
            self.is_dir = inode.is_dir
            self.size, self.mtime = inode.size, inode.mtime
            self.kind = "Folder" if inode.is_dir else "File" if inode.is_file else "Special"
            if link:
                self.kind += " (link)"
        except READ_ERRORS:
            if self.kind == "File":
                self.kind = "Unreadable"


class App:
    def __init__(self, root):
        self.root = root
        self.jobs, self.results = queue.Queue(), queue.Queue()
        self.busy = False
        self.cancel = threading.Event()
        self.volumes = {}                      # drive list item -> Volume
        self.images = []
        self.volume = None
        self.path = []                         # [(name, inode number)] below the root
        self.rows = {}
        self.order = ("name", False)
        self._build()
        # one worker does all the disk access, so a slow drive never freezes the window
        threading.Thread(target=self._work, daemon=True).start()
        self.root.after(50, self._poll)
        self.refresh()

    def _build(self):
        root = self.root
        root.title(TITLE)
        root.geometry("980x600")
        root.minsize(700, 400)
        style = ttk.Style(root)
        style.configure("Treeview", rowheight=int(root.tk.call("tk", "scaling") * 18))

        bar = ttk.Frame(root, padding=8)
        bar.pack(fill="x")
        self.up_button = ttk.Button(bar, text="↑ Up", width=7, command=self.up)
        self.up_button.pack(side="left")
        self.where = tk.StringVar()
        ttk.Entry(bar, textvariable=self.where, state="readonly").pack(
            side="left", fill="x", expand=True, padx=8)
        self.copy_button = ttk.Button(bar, text="Copy to PC…", command=self.copy)
        self.copy_button.pack(side="left")

        # packed before the panes so a small window never pushes it out
        foot = ttk.Frame(root, padding=8)
        foot.pack(side="bottom", fill="x")
        self.status = tk.StringVar()
        ttk.Label(foot, textvariable=self.status).pack(side="left", fill="x", expand=True)
        self.cancel_button = ttk.Button(foot, text="Cancel", command=self.cancel.set)
        self.spinner = ttk.Progressbar(foot, mode="indeterminate", length=140)

        panes = ttk.PanedWindow(root, orient="horizontal")
        panes.pack(fill="both", expand=True, padx=8)
        left = ttk.Frame(panes)
        panes.add(left, weight=1)
        ttk.Label(left, text="Linux drives").pack(anchor="w", pady=(0, 4))
        buttons = ttk.Frame(left)
        buttons.pack(side="bottom", fill="x", pady=(6, 0))
        self.refresh_button = ttk.Button(buttons, text="Refresh", command=self.refresh)
        self.refresh_button.pack(side="left")
        self.image_button = ttk.Button(buttons, text="Open image…", command=self.open_image)
        self.image_button.pack(side="left", padx=6)
        self.drives = ttk.Treeview(left, show="tree", selectmode="browse")
        self.drives.column("#0", width=270)
        self.drives.pack(fill="both", expand=True)
        self.drives.bind("<<TreeviewSelect>>", self._drive_picked)

        right = ttk.Frame(panes)
        panes.add(right, weight=3)
        self.list = ttk.Treeview(right, columns=("size", "kind", "mtime"), selectmode="extended")
        for column, text, width, anchor in (("#0", "Name", 320, "w"), ("size", "Size", 90, "e"),
                                            ("kind", "Type", 100, "w"),
                                            ("mtime", "Modified", 140, "w")):
            key = "name" if column == "#0" else column
            self.list.heading(column, text=text, anchor=anchor,
                              command=lambda key=key: self._sort(key))
            self.list.column(column, width=width, anchor=anchor, stretch=column == "#0")
        scroll = ttk.Scrollbar(right, command=self.list.yview)
        self.list.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.list.pack(fill="both", expand=True)
        self.list.bind("<Double-1>", self._double)
        self.list.bind("<Return>", lambda event: self.open_selected())
        self.list.bind("<BackSpace>", lambda event: self.up())
        self.list.bind("<Control-a>", lambda event: self.list.selection_set(self.list.get_children()))
        self.list.bind("<<TreeviewSelect>>", lambda event: self._buttons())

    # -- background work ---------------------------------------------------

    def _work(self):
        while True:
            job, done = self.jobs.get()
            try:
                self.results.put((done, job(), None))
            except Exception as error:         # shown to the user by _poll
                self.results.put((done, None, error))

    def _run(self, text, job, done, cancellable=False):
        if self.busy:
            return
        self.busy = True
        self.cancel.clear()
        self.status.set(text)
        self.spinner.pack(side="right")
        self.spinner.start()
        if cancellable:
            self.cancel_button.pack(side="right", padx=8)
        self._buttons()
        self.jobs.put((job, done))

    def _poll(self):
        latest = None
        while True:
            try:
                done, value, error = self.results.get_nowait()
            except queue.Empty:
                break
            if done is None:
                latest = value                 # progress text
                continue
            latest = None
            self.busy = False
            self.spinner.stop()
            self.spinner.pack_forget()
            self.cancel_button.pack_forget()
            self.status.set("")
            if error is not None:
                self._show_drive()
                messagebox.showerror(TITLE, str(error) or type(error).__name__)
            else:
                done(value)
            self._buttons()
        if latest:
            self.status.set(latest)
        self.root.after(50, self._poll)

    def _buttons(self):
        def enable(button, on):
            button.state(["!disabled" if on and not self.busy else "disabled"])
        enable(self.up_button, self.path)
        enable(self.copy_button, self.list.selection())
        enable(self.refresh_button, True)
        enable(self.image_button, True)

    # -- drives ------------------------------------------------------------

    def refresh(self):
        if self.busy:
            return
        old = {volume.disk for volume in self.volumes.values()} - set(self.images)

        def job():
            for disk in old:
                disk.close()
            volumes, problems = disks.scan()
            for image in self.images:
                volumes += disks.linux_volumes(image)
            return volumes, problems
        self._leave()
        self._run("Looking for Linux drives…", job, self._found)

    def open_image(self):
        path = filedialog.askopenfilename(title="Open a disk image", filetypes=[
            ("Disk images", "*.img *.raw *.dd *.ext4 *.bin"), ("All files", "*.*")])
        if path:
            self.add_image(path)

    def add_image(self, path):
        def job():
            image = disks.Image(path)
            volumes = disks.linux_volumes(image)
            if not volumes:
                image.close()
                raise FsError("There is no Linux drive in this file.")
            return image, volumes

        def done(result):
            image, volumes = result
            self.images.append(image)
            self._found((list(self.volumes.values()) + volumes, []))
        self._run("Opening the image…", job, done)

    def _leave(self):
        self.volume, self.path = None, []
        self.volumes = {}
        self.drives.delete(*self.drives.get_children())
        self._fill([])

    def _found(self, result):
        volumes, problems = result
        current = self.volume
        self.volumes = {}
        self.drives.delete(*self.drives.get_children())
        parents = {}
        for volume in volumes:
            if volume.disk not in parents:
                parents[volume.disk] = self.drives.insert("", "end", text=volume.disk.name, open=True)
            item = self.drives.insert(parents[volume.disk], "end", text="%s, %s" % (
                volume.title, human(volume.size) if volume.fs else volume.kind))
            self.volumes[item] = volume
        self._show_drive(current)
        if problems:
            self.status.set("  ".join(problems))
        elif not volumes:
            self.status.set("No Linux drives found. Plug one in and press Refresh.")
        elif not current:
            self.status.set("Pick a drive on the left.")

    def _show_drive(self, volume=None):
        """Points the drive list at the volume that's actually open."""
        volume = volume or self.volume
        items = [item for item, v in self.volumes.items() if v is volume]
        self.drives.selection_set(items)

    def _drive_picked(self, event):
        picked = self.drives.selection()
        volume = self.volumes.get(picked[0]) if picked else None
        if volume is None or volume is self.volume:
            return
        if self.busy:
            self._show_drive()
        elif volume.fs is None:
            self._show_drive()
            messagebox.showinfo(TITLE, "This drive can't be opened.\n\n" + volume.problem)
        else:
            self._go(volume, [])

    # -- folders -----------------------------------------------------------

    @staticmethod
    def _trail(path):
        return [ROOT_INODE] + [number for _, number in path]

    def _go(self, volume, path):
        def job():
            trail = self._trail(path)
            return [Row(volume.fs, trail, entry)
                    for entry in volume.fs.listdir(volume.fs.inode(trail[-1]))]

        def done(rows):
            fresh = volume is not self.volume
            self.volume, self.path = volume, path
            self._show_drive()
            self._fill(rows)
            if fresh and volume.fs.dirty:
                messagebox.showwarning(TITLE, (
                    "This drive wasn't cleanly unmounted in Linux, so the newest changes "
                    "may be missing or look damaged.\n\nYou can still copy files off. To fix "
                    "it, start Linux, and shut it down normally."))
        self._run("Reading the folder…", job, done)

    def _fill(self, rows):
        self.list.delete(*self.list.get_children())
        self.rows = {}
        for row in self._sorted(rows):
            item = self.list.insert("", "end", text=("📁 " if row.is_dir else "📄 ") + row.entry.name,
                                    values=("" if row.is_dir else human(row.size), row.kind,
                                            date(row.mtime) if row.mtime else ""))
            self.rows[item] = row
        self.list.yview_moveto(0)
        self.where.set("/" + "/".join(name for name, _ in self.path) if self.volume else "")
        if self.volume:
            self.status.set("%d item%s" % (len(rows), "" if len(rows) == 1 else "s"))
        self._buttons()

    def _sorted(self, rows):
        key, reverse = self.order
        rows = sorted(rows, key=lambda r: r.entry.name.lower())
        if key != "name":
            rows.sort(key=lambda r: getattr(r, key), reverse=reverse)
        elif reverse:
            rows.reverse()
        return sorted(rows, key=lambda r: not r.is_dir)        # folders first

    def _sort(self, key):
        self.order = (key, self.order[0] == key and not self.order[1])
        self._fill(list(self.rows.values()))

    def up(self):
        if self.path and not self.busy:
            self._go(self.volume, self.path[:-1])

    def _double(self, event):
        if self.list.identify_row(event.y):
            self.open_selected()

    def open_selected(self):
        picked = [self.rows[item] for item in self.list.selection()]
        if len(picked) != 1 or self.busy:
            return
        row = picked[0]
        if not row.is_dir:
            self.copy()
            return
        fs, volume, path = self.volume.fs, self.volume, self.path
        if "link" not in row.kind:
            self._go(volume, path + [(row.entry.name, row.entry.inode)])
            return

        def job():                             # a link: land in the real folder
            trail = fs.resolve(self._trail(path), fs.link_target(fs.inode(row.entry.inode)))
            real = []
            for parent, child in zip(trail, trail[1:]):
                name = next(e.name for e in fs.listdir(parent) if e.inode == child.number)
                real.append((name, child.number))
            return real
        self._run("Following the link…", job, lambda real: self._go(volume, real))

    # -- copying -----------------------------------------------------------

    def copy(self):
        entries = [self.rows[item].entry for item in self.list.selection()]
        if not entries or self.busy:
            return
        folder = filedialog.askdirectory(title="Copy to which folder?", mustexist=True)
        if folder:
            self.copy_to(entries, folder)

    def copy_to(self, entries, folder):
        fs, trail = self.volume.fs, self._trail(self.path)
        last = [0.0]

        def progress(name, done):
            if time.monotonic() - last[0] > 0.1:
                last[0] = time.monotonic()
                short = name if len(name) < 60 else "…" + name[-59:]
                self.results.put((None, "Copied %s   %s" % (human(done), short), None))

        def job():
            copier = Copier(fs, progress, self.cancel.is_set)
            try:
                for entry in entries:
                    copier.copy(trail, entry, folder)
            except Cancelled:
                return copier, True
            return copier, False

        def done(result):
            copier, cancelled = result
            text = "%s %d file%s (%s) to %s" % (
                "Cancelled after copying" if cancelled else "Copied", copier.files,
                "" if copier.files == 1 else "s", human(copier.bytes), folder)
            self.status.set(text)
            if copier.skipped:
                lines = ["%s: %s" % item for item in copier.skipped[:15]]
                if len(copier.skipped) > 15:
                    lines.append("…and %d more" % (len(copier.skipped) - 15))
                messagebox.showwarning(TITLE, "%s\n\nNot copied:\n%s" % (text, "\n".join(lines)))
        self._run("Copying…", job, done, cancellable=True)


def elevate():
    """Raw disks need administrator rights. True when this process should stop
    because an elevated copy has taken over."""
    import ctypes
    import subprocess
    if ctypes.windll.shell32.IsUserAnAdmin():
        return False
    arguments = sys.argv[1:]
    if not getattr(sys, "frozen", False):
        arguments = [os.path.abspath(sys.argv[0])] + arguments
    started = ctypes.windll.shell32.ShellExecuteW(
        None, "runas", sys.executable, subprocess.list2cmdline(arguments), None, 1)
    return started > 32                        # else: declined, images still work


def main():
    if sys.platform == "win32":
        import ctypes
        if elevate():
            return
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)      # crisp text
        except (AttributeError, OSError):
            pass
    root = tk.Tk()
    app = App(root)
    images = sys.argv[1:]

    def next_image():
        if images and app.busy:
            root.after(100, next_image)
        elif images:
            app.add_image(images.pop(0))
            root.after(100, next_image)
    next_image()
    root.mainloop()
