"""Finds disks and the Linux volumes on them. Everything is opened read-only."""

import os
import struct
import sys
import threading
import uuid
import zlib

from .ext4 import READ_ERRORS, Ext4, FsError

LINUX_MBR = 0x83
EXTENDED = (0x05, 0x0F, 0x85)


class Image:
    """A disk image file (.img, .raw, .dd)."""

    sector = 512

    def __init__(self, path):
        self.name = os.path.basename(path)
        self._file = open(path, "rb")
        self._lock = threading.Lock()
        self.size = self._file.seek(0, 2)

    def read_at(self, offset, size):
        with self._lock:
            self._file.seek(offset)
            return self._file.read(size)

    def close(self):
        self._file.close()


class WindowsDisk:
    """\\\\.\\PhysicalDriveN. Needs administrator rights."""

    def __init__(self, number):
        import ctypes
        from ctypes import wintypes
        self._ct = ctypes
        k = self._k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                  wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD,
                                  wintypes.HANDLE]
        k.CreateFileW.restype = wintypes.HANDLE
        k.CloseHandle.argtypes = [wintypes.HANDLE]
        k.DeviceIoControl.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID,
                                      wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
                                      wintypes.LPVOID, wintypes.LPVOID]
        k.SetFilePointerEx.argtypes = [wintypes.HANDLE, ctypes.c_longlong,
                                       wintypes.LPVOID, wintypes.DWORD]
        k.ReadFile.argtypes = [wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD,
                               wintypes.LPVOID, wintypes.LPVOID]
        self._lock = threading.Lock()
        self.name = "Disk %d" % number
        # GENERIC_READ only; share read+write because Windows itself has it open
        self._handle = k.CreateFileW("\\\\.\\PhysicalDrive%d" % number, 0x80000000, 3,
                                     None, 3, 0, None)
        if self._handle in (None, ctypes.c_void_p(-1).value):
            self._handle = None
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            geometry = self._ioctl(0x700A0, b"", 256)       # DISK_GET_DRIVE_GEOMETRY_EX
            self.sector, self.size = struct.unpack_from("<Iq", geometry, 20)
        except OSError:
            self.close()                                    # e.g. an empty card reader
            raise
        try:
            info = self._ioctl(0x2D1400, bytes(12), 1024)   # STORAGE_QUERY_PROPERTY
            texts = [info[at:].split(b"\0")[0].decode("ascii", "replace").strip()
                     for at in struct.unpack_from("<II", info, 12) if at]
            self.name += " - " + " ".join(t for t in texts if t)
        except OSError:
            pass

    def _ioctl(self, code, request, size):
        ct = self._ct
        out, got = ct.create_string_buffer(size), ct.c_ulong()
        if not self._k.DeviceIoControl(self._handle, code, request or None, len(request),
                                       out, size, ct.byref(got), None):
            raise ct.WinError(ct.get_last_error())
        return out.raw

    def read_at(self, offset, size):
        # raw disks only allow whole-sector reads
        ct = self._ct
        start = offset // self.sector * self.sector
        end = min(-(-(offset + size) // self.sector) * self.sector, self.size)
        if end <= start:
            return b""
        out, got = ct.create_string_buffer(end - start), ct.c_ulong()
        with self._lock:
            if (not self._k.SetFilePointerEx(self._handle, start, None, 0)
                    or not self._k.ReadFile(self._handle, out, end - start,
                                            ct.byref(got), None)):
                raise ct.WinError(ct.get_last_error())
        return out.raw[:got.value][offset - start:offset - start + size]

    def close(self):
        if self._handle is not None:
            self._k.CloseHandle(self._handle)
            self._handle = None


class Volume:
    """One partition. `fs` is set when it's readable, `problem` says why not."""

    def __init__(self, disk, number, start, size):
        self.disk, self.number, self.start, self.size = disk, number, start, size
        self.fs = None
        self.problem = None
        self.kind = identify(self.read_at)
        if self.kind == "ext":
            try:
                self.fs = Ext4(self.read_at)
            except FsError as error:
                self.problem = str(error)
        elif self.kind:
            self.problem = "%s isn't supported, only ext2, ext3 and ext4 are." % self.kind

    def read_at(self, offset, size):
        size = min(size, self.size - offset)
        return self.disk.read_at(self.start + offset, size) if size > 0 else b""

    @property
    def title(self):
        name = "Partition %d" % self.number if self.number else "Whole disk"
        if self.fs and self.fs.label:
            name = "%s (%s)" % (self.fs.label, name.lower())
        return name


def identify(read_at):
    """'ext', the name of another Linux format, or None for anything else."""
    head = read_at(0, 4096)
    if head[1080:1082] == b"\x53\xef":
        return "ext"
    if head[:6] == b"LUKS\xba\xbe":
        return "LUKS encryption"
    if head[:4] == b"XFSB":
        return "XFS"
    if head[1024:1028] == b"\x10\x20\xf5\xf2":
        return "F2FS"
    if any(head[i:i + 8] == b"LABELONE" for i in range(0, 2048, 512)):
        return "LVM"
    if read_at(0x10040, 8) == b"_BHRfS_M":
        return "Btrfs"
    if b"\xfc\x4e\x2b\xa9" in (head[:4], read_at(4096, 4)):
        return "Linux software RAID"
    return None


def _gpt(disk, sector):
    header = disk.read_at(sector, sector)
    if header[:8] != b"EFI PART":
        return None
    size, crc = struct.unpack_from("<II", header, 12)
    if not 92 <= size <= sector:
        return None
    if zlib.crc32(header[:16] + bytes(4) + header[20:size]) != crc:
        return None
    table, count, entry_size = struct.unpack_from("<QII", header, 72)
    if entry_size < 128 or count > 1024 or entry_size > 4096:
        return None
    data = disk.read_at(table * sector, count * entry_size)
    parts = []
    for i in range(len(data) // entry_size):
        entry = data[i * entry_size:(i + 1) * entry_size]
        first, last = struct.unpack_from("<QQ", entry, 32)
        if uuid.UUID(bytes_le=entry[:16]).int and last >= first:
            parts.append((i + 1, first * sector, (last - first + 1) * sector))
    return parts


def _mbr(disk, sector):
    def table(lba):
        data = disk.read_at(lba * sector, sector)
        if data[510:512] != b"\x55\xaa":
            return []
        return [(data[at + 4],) + struct.unpack_from("<II", data, at + 8)
                for at in range(446, 510, 16)]

    parts, logical = [], 5
    for i, (kind, first, count) in enumerate(table(0)):
        if kind in EXTENDED:
            link, seen = first, set()
            while link not in seen and len(seen) < 128:
                seen.add(link)
                following = None
                for kind2, first2, count2 in table(link):
                    if kind2 in EXTENDED:
                        following = first + first2
                    elif kind2 and count2:
                        parts.append((logical, (link + first2) * sector, count2 * sector))
                        logical += 1
                if following is None:
                    break
                link = following
        elif kind and count:
            parts.append((i + 1, first * sector, count * sector))
    return parts


def linux_volumes(disk):
    """The Linux volumes on a disk; Windows ones are left out."""
    if identify(disk.read_at):                 # formatted without a partition table
        return [Volume(disk, 0, 0, disk.size)]
    parts = None
    # an image or a USB dock can present another sector size than the disk had
    for sector in dict.fromkeys((disk.sector, 512, 4096)):
        parts = _gpt(disk, sector)
        if parts is not None:
            break
    if parts is None:
        parts = _mbr(disk, disk.sector)
    volumes = []
    for number, start, size in parts:
        if start < disk.size:
            volume = Volume(disk, number, start, min(size, disk.size - start))
            if volume.kind:
                volumes.append(volume)
    return volumes


def scan():
    """All Linux volumes on this PC, and problems worth showing."""
    volumes, problems = [], []
    if sys.platform != "win32":
        return volumes, problems
    for number in range(64):
        try:
            disk = WindowsDisk(number)
        except PermissionError:
            problems.append("Disk %d: access denied, run as administrator." % number)
            continue
        except OSError:
            continue                           # no such disk, or no medium in it
        try:
            found = linux_volumes(disk)
        except READ_ERRORS as error:
            problems.append("%s: %s" % (disk.name, error))
            found = []
        if not found:
            disk.close()
        volumes += found
    return volumes, problems
