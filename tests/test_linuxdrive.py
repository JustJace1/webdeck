"""Linux Drive Reader: real ext filesystems made by mkfs, read back and compared."""

import hashlib
import os
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import unittest
import uuid
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from linuxdrive import disks                         # noqa: E402
from linuxdrive.copier import Cancelled, Copier, windows_name   # noqa: E402
from linuxdrive.ext4 import INLINE_DATA, ROOT_INODE, Ext4, FsError   # noqa: E402

MKFS = shutil.which("mkfs.ext4") or shutil.which("mkfs.ext4", path="/sbin:/usr/sbin")
MIB = 1 << 20

LAYOUTS = {
    "ext4": ["-t", "ext4"],
    "ext4 1k": ["-t", "ext4", "-b", "1024"],
    "ext4 32-bit": ["-t", "ext4", "-O", "^64bit,^metadata_csum"],
    "ext4 inline": ["-t", "ext4", "-O", "inline_data", "-I", "256"],
    "ext4 meta_bg": ["-t", "ext4", "-b", "1024", "-O", "meta_bg,^resize_inode"],
    "ext3": ["-t", "ext3"],
    "ext2 1k": ["-t", "ext2", "-b", "1024", "-I", "128"],
}


def make_tree(root):
    os.makedirs(os.path.join(root, "docs", "deep", "er"))
    os.makedirs(os.path.join(root, "many"))
    os.makedirs(os.path.join(root, "few"))

    def write(name, data):
        with open(os.path.join(root, name), "wb") as f:
            f.write(data)
    write("hello.txt", b"hello from linux\n")
    write("empty", b"")
    write("tiny100.bin", bytes(range(100)))
    write("docs/deep/er/end.txt", b"bottom")
    write("caf\u00e9.txt", b"unicode")
    # past the single- and double-indirect limits of a 1 KiB block ext2
    write("big.bin", b"".join(hashlib.sha256(b"%d" % i).digest() for i in range(70 * MIB // 32)))
    for i in range(1500):
        write("many/file-with-a-longish-name-%04d" % i, b"%d" % i)
    for i in range(6):
        write("few/%d" % i, b"x")
    with open(os.path.join(root, "sparse.bin"), "wb") as f:
        f.seek(5 * MIB)
        f.write(b"middle")
        f.truncate(9 * MIB + 5)
    os.symlink("docs/deep", os.path.join(root, "shortcut"))
    os.symlink("/hello.txt", os.path.join(root, "docs", "abs"))
    os.symlink("../" * 30 + "hello.txt", os.path.join(root, "docs", "longlink"))
    os.symlink("nowhere", os.path.join(root, "broken"))


def make_image(path, tree, options, size=160):
    subprocess.run([MKFS, "-q", "-F", "-L", "MyLinux"] + options + ["-d", tree, path, "%dM" % size],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)


def gpt_disk(path, filesystem, sector=512):
    """Wraps a filesystem image in a GPT disk, after a non-Linux partition."""
    size = os.path.getsize(filesystem)
    first = MIB // sector * 2
    entries = b""
    for kind, start, end in (
            ("ebd0a0a2-b9e5-4433-87c0-68b6b72699c7", MIB // sector, first - 1),
            ("0fc63daf-8483-4772-8e79-3d69d8477de4", first, first + size // sector - 1)):
        entries += (uuid.UUID(kind).bytes_le + uuid.uuid4().bytes_le
                    + struct.pack("<QQQ", start, end, 0) + bytes(72))
    entries += bytes(128 * 128 - len(entries))
    total = first * sector + size + MIB

    def header(crc):
        return (b"EFI PART" + struct.pack("<IIII", 0x10000, 92, crc, 0)
                + struct.pack("<QQQQ", 1, total // sector - 1, 34, total // sector - 34)
                + uuid.uuid5(uuid.NAMESPACE_DNS, "disk").bytes_le
                + struct.pack("<QIII", 2, 128, 128, zlib.crc32(entries)))
    with open(path, "wb") as out:
        out.write(bytes(446) + struct.pack("<8BII", 0, 0, 0, 0, 0xEE, 0, 0, 0, 1,
                                           total // sector - 1) + bytes(48) + b"\x55\xaa")
        out.seek(sector)
        out.write(header(zlib.crc32(header(0))))
        out.seek(2 * sector)
        out.write(entries)
        out.seek(first * sector)
        with open(filesystem, "rb") as f:
            shutil.copyfileobj(f, out)
        out.truncate(total)


@unittest.skipUnless(MKFS and sys.platform != "win32", "needs mkfs.ext4")
class TestFilesystems(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp()
        cls.addClassCleanup(shutil.rmtree, cls.dir)
        cls.tree = os.path.join(cls.dir, "tree")
        os.mkdir(cls.tree)
        make_tree(cls.tree)
        cls.image = os.path.join(cls.dir, "plain.img")
        make_image(cls.image, cls.tree, LAYOUTS["ext4"])

    def open(self, path):
        disk = disks.Image(path)
        self.addCleanup(disk.close)
        volumes = disks.linux_volumes(disk)
        self.assertEqual(len(volumes), 1)
        self.assertIsNone(volumes[0].problem)
        return volumes[0]

    def compare(self, fs, folder, inode):
        entries = {e.name: e.inode for e in fs.listdir(inode)}
        entries.pop("lost+found", None)
        self.assertEqual(sorted(entries), sorted(os.listdir(folder)))
        for name, number in entries.items():
            path, child = os.path.join(folder, name), fs.inode(number)
            info = os.lstat(path)
            self.assertEqual(stat.S_IFMT(child.mode), stat.S_IFMT(info.st_mode), path)
            if child.is_link:
                self.assertEqual(fs.link_target(child), os.readlink(path))
            elif child.is_dir:
                self.compare(fs, path, child)
            else:
                self.assertEqual(child.mtime, int(info.st_mtime))
                if name == "sparse.bin" and fs.incompat & INLINE_DATA:
                    continue        # mkfs 1.47.0 itself drops the trailing hole here
                got = hashlib.sha256()
                for piece in fs.read_file(child):
                    got.update(piece)
                with open(path, "rb") as f:
                    self.assertEqual(got.hexdigest(), hashlib.sha256(f.read()).hexdigest(), path)

    def test_every_layout_reads_back_identical(self):
        for name, options in LAYOUTS.items():
            with self.subTest(name):
                path = os.path.join(self.dir, "layout.img")
                make_image(path, self.tree, options)
                volume = self.open(path)
                self.assertEqual(volume.fs.label, "MyLinux")
                self.assertFalse(volume.fs.dirty)
                self.compare(volume.fs, self.tree, volume.fs.inode(ROOT_INODE))
                os.remove(path)

    def test_hashed_directories(self):
        e2fsck = shutil.which("e2fsck", path=os.path.dirname(MKFS) + os.pathsep + "/sbin")
        if not e2fsck:
            self.skipTest("needs e2fsck")
        path = os.path.join(self.dir, "htree.img")
        make_image(path, self.tree, ["-t", "ext4", "-b", "1024"])
        subprocess.run([e2fsck, "-fyD", path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        fs = self.open(path).fs
        self.assertTrue(fs.lookup("/many").flags & 0x1000)
        self.compare(fs, self.tree, fs.inode(ROOT_INODE))

    def test_gpt(self):
        for sector in (512, 4096):
            path = os.path.join(self.dir, "gpt.img")
            gpt_disk(path, self.image, sector)
            volume = self.open(path)
            self.assertEqual((volume.number, volume.start), (2, 2 * MIB))
            self.assertEqual(len(volume.fs.listdir(volume.fs.lookup("/many"))), 1500)

    def test_mbr_logical_partition(self):
        path = os.path.join(self.dir, "mbr.img")

        def table(*entries):
            data = b"".join(struct.pack("<8BII", 0, 0, 0, 0, kind, 0, 0, 0, a, b)
                            for kind, a, b in entries)
            return bytes(446) + data.ljust(64, b"\0") + b"\x55\xaa"
        count = os.path.getsize(self.image) // 512
        with open(path, "wb") as out:
            out.write(table((7, 64, 64), (5, 2048, count + 4096)))
            out.seek(2048 * 512)
            out.write(table((0x83, 2048, count)))
            out.seek(4096 * 512)
            with open(self.image, "rb") as f:
                shutil.copyfileobj(f, out)
        volume = self.open(path)
        self.assertEqual(volume.number, 5)
        self.assertEqual(b"".join(volume.fs.read_file(volume.fs.lookup("docs/abs"))),
                         b"hello from linux\n")

    def test_links(self):
        fs = self.open(self.image).fs
        self.assertEqual(b"".join(fs.read_file(fs.lookup("/shortcut/er/end.txt"))), b"bottom")
        self.assertEqual(fs.lookup("docs/longlink").size, 17)
        with self.assertRaises(FsError):
            fs.lookup("broken")

    def test_copy(self):
        fs = self.open(self.image).fs
        entries = {e.name: e for e in fs.listdir(fs.inode(ROOT_INODE))}
        out = tempfile.mkdtemp(dir=self.dir)
        copier = Copier(fs)
        for name in ("docs", "big.bin", "hello.txt", "hello.txt", "broken", "shortcut"):
            copier.copy([ROOT_INODE], entries[name], out)
        self.assertEqual(sorted(os.listdir(out)),
                         ["big.bin", "docs", "hello (2).txt", "hello.txt", "shortcut"])
        for name in ("big.bin", "docs/deep/er/end.txt", "docs/abs"):
            source = "hello.txt" if name == "docs/abs" else name
            with open(os.path.join(out, name), "rb") as a, \
                    open(os.path.join(self.tree, source), "rb") as b:
                self.assertEqual(a.read(), b.read())
        self.assertEqual([path for path, _ in copier.skipped], ["/broken"])

    def test_cancel_leaves_no_partial_file(self):
        fs = self.open(self.image).fs
        entry = next(e for e in fs.listdir(fs.inode(ROOT_INODE)) if e.name == "big.bin")
        out = tempfile.mkdtemp(dir=self.dir)
        copier = Copier(fs, cancelled=lambda: copier.bytes > 3 * MIB)
        with self.assertRaises(Cancelled):
            copier.copy([ROOT_INODE], entry, out)
        self.assertEqual(os.listdir(out), [])

    def test_damage_is_reported_not_crashed_on(self):
        import random
        with open(self.image, "rb") as f:
            good = f.read(2 * MIB)
        rng = random.Random(1)
        for _ in range(60):
            bad = bytearray(good)
            for _ in range(200):
                bad[rng.randrange(1024, len(bad))] = rng.randrange(256)
            bad[1080:1082] = b"\x53\xef"
            with open(self.image, "rb") as f:
                def read_at(offset, size):
                    if offset + size <= len(bad):
                        return bytes(bad[offset:offset + size])
                    f.seek(offset)
                    return f.read(size)
                try:
                    fs = Ext4(read_at)
                    for entry in fs.listdir(fs.inode(ROOT_INODE)):
                        inode = fs.inode(entry.inode)
                        if inode.is_file and inode.size < 100 * MIB:
                            for _ in fs.read_file(inode):
                                pass
                except (FsError, struct.error):
                    pass


class TestNames(unittest.TestCase):
    def test_names_windows_refuses(self):
        for name, expected in (("a:b?.txt", "a_b_.txt"), ("con", "_con"), ("NUL.txt", "_NUL.txt"),
                               ("dots..", "dots__"), ("..\\up", ".._up"), ("console", "console"),
                               (".bashrc", ".bashrc")):
            self.assertEqual(windows_name(name), expected)

    def test_unsupported_formats_are_named(self):
        for at, magic, name in ((0, b"LUKS\xba\xbe", "LUKS"), (0, b"XFSB", "XFS"),
                                (512, b"LABELONE", "LVM"), (0x10040, b"_BHRfS_M", "Btrfs")):
            data = bytes(at) + magic + bytes(70000)
            self.assertIn(name, disks.identify(lambda o, n: data[o:o + n]))


@unittest.skipUnless(os.environ.get("LINUXDRIVE_TEST_DISK"), "needs an attached test disk")
class TestRealWindowsDisk(unittest.TestCase):
    """CI attaches a virtual disk to Windows and reads it as \\\\.\\PhysicalDriveN."""

    def test_scan_finds_it_and_copies(self):
        volumes, problems = disks.scan()
        self.assertEqual(problems, [])
        volume = next(v for v in volumes if v.fs and v.fs.label == "MyLinux")
        print("found:", volume.disk.name, "/", volume.title)
        fs = volume.fs
        out = tempfile.mkdtemp()
        copier = Copier(fs)
        for entry in fs.listdir(fs.inode(ROOT_INODE)):
            copier.copy([ROOT_INODE], entry, out)
        self.assertEqual(copier.skipped, [("/broken", "Not found: nowhere")])
        digest = hashlib.sha256()
        for i in range(70 * MIB // 32):
            digest.update(hashlib.sha256(b"%d" % i).digest())
        with open(os.path.join(out, "big.bin"), "rb") as f:
            self.assertEqual(hashlib.sha256(f.read()).hexdigest(), digest.hexdigest())
        self.assertEqual(len(os.listdir(os.path.join(out, "many"))), 1500)
        self.assertTrue(os.path.exists(os.path.join(out, "caf\u00e9.txt")))
        for v in volumes:
            v.disk.close()


if __name__ == "__main__":
    unittest.main()
