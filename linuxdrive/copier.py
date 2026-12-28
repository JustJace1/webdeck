"""Copies files and folders from a Linux volume to a Windows folder."""

import os
import re
import sys

from .ext4 import READ_ERRORS

RESERVED = re.compile(r"^(con|prn|aux|nul|com[0-9]|lpt[0-9])\s*(\.|$)", re.I)


class Cancelled(Exception):
    pass


def windows_name(name):
    """Linux allows names that Windows refuses."""
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name)
    name = re.sub(r"[. ]+$", lambda m: "_" * len(m.group()), name)
    if RESERVED.match(name):
        name = "_" + name
    return name or "_"


def _long(path):
    path = os.path.abspath(path)
    if sys.platform != "win32" or path.startswith("\\\\?\\"):
        return path
    if path.startswith("\\\\"):
        return "\\\\?\\UNC\\" + path[2:]
    return "\\\\?\\" + path


class Copier:
    def __init__(self, fs, progress=lambda name, done: None, cancelled=lambda: False):
        self.fs, self.progress, self.cancelled = fs, progress, cancelled
        self.files = self.bytes = 0
        self.skipped = []                      # (path on the drive, reason)

    def copy(self, trail, entry, destination, shown="", top=True):
        """Copies `entry`, found in the folder `trail` (inode numbers from the root).
        Never overwrites: a name that's taken gets " (2)"."""
        shown = shown + "/" + entry.name
        if self.cancelled():
            raise Cancelled
        try:
            inode = self.fs.inode(entry.inode)
            if inode.is_link:
                trail = [i.number for i in self.fs.resolve(trail, self.fs.link_target(inode))]
                inode = self.fs.inode(trail.pop())
                if inode.is_dir and not top:
                    # following these can go round in circles
                    self.skipped.append((shown, "link to a folder"))
                    return
            if inode.is_dir:
                children = self.fs.listdir(inode)
            elif not inode.is_file:
                self.skipped.append((shown, "not a regular file"))
                return
        except READ_ERRORS as error:
            self.skipped.append((shown, str(error)))
            return

        target = self._free(destination, windows_name(entry.name))
        if inode.is_dir:
            if inode.number in trail:
                self.skipped.append((shown, "folder contains itself"))
                return
            os.mkdir(target)
            for child in children:
                self.copy(trail + [inode.number], child, target, shown, top=False)
        else:
            self._file(inode, target, shown)
        try:
            os.utime(target, (inode.mtime, inode.mtime))
        except (OSError, OverflowError, ValueError):
            pass                               # a date Windows can't store

    def _file(self, inode, target, shown):
        done = False
        try:
            with open(target, "xb") as out:
                pieces = self.fs.read_file(inode)
                while True:
                    if self.cancelled():
                        raise Cancelled
                    try:
                        piece = next(pieces, None)
                    except READ_ERRORS as error:
                        # reading failed: skip this file. Failing to write is
                        # different (disk full), and stops the whole copy.
                        self.skipped.append((shown, str(error)))
                        return
                    if piece is None:
                        break
                    out.write(piece)
                    self.bytes += len(piece)
                    self.progress(shown, self.bytes)
            done = True
            self.files += 1
        finally:
            if not done and os.path.exists(target):
                os.remove(target)              # no half-copied files left behind

    @staticmethod
    def _free(folder, name):
        folder = _long(folder)
        stem, extension = os.path.splitext(name)
        target, n = os.path.join(folder, name), 2
        while os.path.lexists(target):
            target = os.path.join(folder, "%s (%d)%s" % (stem, n, extension))
            n += 1
        return target
