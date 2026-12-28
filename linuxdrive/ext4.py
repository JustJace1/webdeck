"""A read-only ext2/ext3/ext4 reader. Never writes: there is no code here that could."""

import stat
import struct
from collections import OrderedDict, namedtuple

ROOT_INODE = 2
MAGIC = 0xEF53

# incompat feature bits
COMPRESSION, FILETYPE, RECOVER, JOURNAL_DEV, META_BG = 0x1, 0x2, 0x4, 0x8, 0x10
EXTENTS, BIT64, MMP, FLEX_BG, EA_INODE = 0x40, 0x80, 0x100, 0x200, 0x400
CSUM_SEED, LARGEDIR, INLINE_DATA, ENCRYPT, CASEFOLD = 0x2000, 0x4000, 0x8000, 0x10000, 0x20000
SUPPORTED = (FILETYPE | RECOVER | META_BG | EXTENTS | BIT64 | MMP | FLEX_BG | EA_INODE
             | CSUM_SEED | LARGEDIR | INLINE_DATA | ENCRYPT | CASEFOLD)

# inode flags
F_ENCRYPT, F_EXTENTS, F_INLINE = 0x800, 0x80000, 0x10000000

CHUNK = 1 << 20

Entry = namedtuple("Entry", "name inode")


class FsError(Exception):
    """The filesystem is damaged, or uses something this reader can't handle."""


# everything that reading a damaged filesystem or a failing drive can raise
READ_ERRORS = (FsError, OSError, struct.error)


class Inode:
    def __init__(self, number, raw):
        self.number = number
        self.raw = raw
        self.mode, = struct.unpack_from("<H", raw, 0)
        size_lo, = struct.unpack_from("<I", raw, 4)
        self.mtime, = struct.unpack_from("<i", raw, 16)
        self.flags, = struct.unpack_from("<I", raw, 32)
        self.block = raw[40:100]
        size_hi, = struct.unpack_from("<I", raw, 108)
        self.size = size_lo | size_hi << 32
        if len(raw) >= 140 and struct.unpack_from("<H", raw, 128)[0] >= 12:
            # two spare bits of the nanosecond field extend the date past 2038
            self.mtime += (struct.unpack_from("<I", raw, 136)[0] & 3) << 32

    is_dir = property(lambda self: stat.S_ISDIR(self.mode))
    is_file = property(lambda self: stat.S_ISREG(self.mode))
    is_link = property(lambda self: stat.S_ISLNK(self.mode))


class Ext4:
    """`read_at(offset, size)` returns the volume's bytes, relative to its start."""

    def __init__(self, read_at):
        self.read_at = read_at
        self._cache = OrderedDict()
        self._folders = OrderedDict()
        sb = read_at(1024, 1024)
        if len(sb) < 1024 or struct.unpack_from("<H", sb, 56)[0] != MAGIC:
            raise FsError("This is not an ext2/ext3/ext4 filesystem.")

        def u32(offset):
            return struct.unpack_from("<I", sb, offset)[0]

        self.inode_count = u32(0)
        self.first_data_block = u32(20)
        log_block = u32(24)
        self.blocks_per_group = u32(32)
        self.inodes_per_group = u32(40)
        dynamic = u32(76) >= 1
        self.inode_size = struct.unpack_from("<H", sb, 88)[0] if dynamic else 128
        self.incompat = u32(96) if dynamic else 0
        self.uuid = sb[104:120].hex()
        self.label = sb[120:136].split(b"\0")[0].decode("utf-8", "replace")
        self.first_meta_bg = u32(260)
        self.desc_size = 32
        if self.incompat & BIT64:
            self.desc_size = struct.unpack_from("<H", sb, 254)[0]
        if (log_block > 6 or not self.blocks_per_group or not self.inodes_per_group
                or not 128 <= self.inode_size <= 1024 << log_block
                or not 32 <= self.desc_size <= 1024):
            raise FsError("The filesystem header is damaged.")
        self.block_size = 1024 << log_block
        self.block_count = u32(4) | (u32(336) << 32 if self.incompat & BIT64 else 0)
        self.size = self.block_count * self.block_size
        unknown = self.incompat & ~SUPPORTED
        if unknown:
            raise FsError("This drive uses ext4 features this app can't read (0x%x)." % unknown)
        # set while mounted; still set means it was never cleanly unmounted
        self.dirty = bool(self.incompat & RECOVER)

    # -- blocks and inodes -------------------------------------------------

    def _block(self, number):
        """One metadata block, cached."""
        if number in self._cache:
            self._cache.move_to_end(number)
            return self._cache[number]
        if not 0 <= number < self.block_count:
            raise FsError("Damaged filesystem: block %d is outside the volume." % number)
        data = self._read(number * self.block_size, self.block_size)
        self._cache[number] = data
        if len(self._cache) > 4096:
            self._cache.popitem(last=False)
        return data

    def _read(self, offset, size):
        data = self.read_at(offset, size)
        if len(data) != size:
            raise FsError("The drive returned less data than expected.")
        return data

    def _inode_table(self, group):
        per_block = self.block_size // self.desc_size
        index, slot = divmod(group, per_block)
        if self.incompat & META_BG and index >= self.first_meta_bg:
            # descriptors live in the first group of each meta group, after
            # that group's superblock backup if it has one
            first = index * per_block
            block = self.first_data_block + first * self.blocks_per_group
            block += self._has_super(first)
        else:
            block = self.first_data_block + 1 + index
        desc = self._block(block)
        table, = struct.unpack_from("<I", desc, slot * self.desc_size + 8)
        if self.desc_size >= 64:
            table |= struct.unpack_from("<I", desc, slot * self.desc_size + 40)[0] << 32
        return table

    def _has_super(self, group):
        if group <= 1:
            return True
        with_sparse = struct.unpack("<I", self._read(1024 + 100, 4))[0] & 1
        if not with_sparse:
            return True
        for base in (3, 5, 7):
            power = base
            while power < group:
                power *= base
            if power == group:
                return True
        return False

    def inode(self, number):
        if not 1 <= number <= self.inode_count:
            raise FsError("Damaged filesystem: there is no inode %d." % number)
        group, index = divmod(number - 1, self.inodes_per_group)
        block, offset = divmod(index * self.inode_size, self.block_size)
        data = self._block(self._inode_table(group) + block)
        return Inode(number, data[offset:offset + self.inode_size])

    # -- file contents -----------------------------------------------------

    def _runs(self, inode):
        """(first file block, first disk block, count) in order; holes are left out."""
        if inode.flags & F_EXTENTS:
            return self._extents(inode.block, None)
        return self._mapped(inode)

    def _extents(self, node, parent_depth):
        magic, count, _, depth = struct.unpack_from("<4H", node, 0)
        if (magic != 0xF30A or 12 + count * 12 > len(node) or depth > 5
                or parent_depth is not None and depth != parent_depth - 1):
            raise FsError("Damaged filesystem: bad extent tree.")
        for at in range(12, 12 + count * 12, 12):
            if depth:
                _, low, high = struct.unpack_from("<IIH", node, at)
                yield from self._extents(self._block(low | high << 32), depth)
            else:
                first, length, high, low = struct.unpack_from("<IHHI", node, at)
                if length <= 32768:        # above that: allocated, never written, reads as zeros
                    yield first, low | high << 32, length

    def _mapped(self, inode):
        """ext2/ext3 block lists: 12 direct, then single/double/triple indirect."""
        pointers = struct.unpack("<15I", inode.block)
        per_block = self.block_size // 4
        total = -(-inode.size // self.block_size)

        def walk(pointer, first, depth):
            if first >= total or not pointer:
                return
            if not depth:
                yield first, pointer, 1
                return
            step = per_block ** (depth - 1)
            for i, child in enumerate(struct.unpack("<%dI" % per_block, self._block(pointer))):
                yield from walk(child, first + i * step, depth - 1)

        def every():
            for i in range(12):
                yield from walk(pointers[i], i, 0)
            first = 12
            for depth in (1, 2, 3):
                yield from walk(pointers[11 + depth], first, depth)
                first += per_block ** depth

        run = None
        for first, block, _ in every():
            if run and first == run[0] + run[2] and block == run[1] + run[2]:
                run[2] += 1
            else:
                if run:
                    yield tuple(run)
                run = [first, block, 1]
        if run:
            yield tuple(run)

    def _inline(self, inode):
        """Tiny files kept in the inode: 60 bytes, the rest in the system.data attribute."""
        data = inode.block
        raw = inode.raw
        if inode.size > 60 and len(raw) > 132:
            start = 128 + struct.unpack_from("<H", raw, 128)[0]
            if struct.unpack_from("<I", raw, start)[0] == 0xEA020000:
                at = base = start + 4
                while at + 16 <= len(raw) and raw[at:at + 4] != b"\0\0\0\0":
                    name_len, index, offset, _, size = struct.unpack_from("<BBHII", raw, at)
                    if index == 7 and raw[at + 16:at + 16 + name_len] == b"data":
                        data += raw[base + offset:base + offset + size]
                        break
                    at += 16 + (name_len + 3 & ~3)
        if len(data) < inode.size:
            raise FsError("Damaged filesystem: inline data is cut short.")
        return data[:inode.size]

    def read_file(self, inode):
        """Yields the contents in pieces of at most 1 MiB."""
        if inode.flags & F_ENCRYPT:
            raise FsError("This item is encrypted on the Linux system.")
        if inode.flags & F_INLINE:
            yield self._inline(inode)
            return
        position = 0

        def zeros(until):
            nonlocal position
            while position < until:
                piece = min(CHUNK, until - position)
                yield bytes(piece)
                position += piece

        for first, block, count in self._runs(inode):
            start = first * self.block_size
            if start >= inode.size:
                break
            if start < position or not 0 < block <= self.block_count - count:
                raise FsError("Damaged filesystem: bad block list.")
            yield from zeros(start)
            end = min(start + count * self.block_size, inode.size)
            while position < end:
                piece = min(CHUNK, end - position)
                yield self._read(block * self.block_size + position - start, piece)
                position += piece
        yield from zeros(inode.size)

    def link_target(self, inode):
        if inode.size < 60 and not inode.flags & (F_EXTENTS | F_INLINE | F_ENCRYPT):
            data = inode.block[:inode.size]
        else:
            if inode.size > 65536:
                raise FsError("Damaged filesystem: bad link.")
            data = b"".join(self.read_file(inode))
        return data.decode("utf-8", "replace")

    # -- directories -------------------------------------------------------

    def listdir(self, inode):
        if not inode.is_dir:
            raise FsError("Not a folder.")
        if inode.number in self._folders:
            return self._folders[inode.number]
        if inode.size > 1 << 30:
            raise FsError("Damaged filesystem: impossible folder size.")
        entries = []
        data = b"".join(self.read_file(inode))
        if inode.flags & F_INLINE:
            # 4 bytes of parent inode, then two independent lists of entries
            blocks = [data[4:60], data[60:]]
        else:
            blocks = [data[i:i + self.block_size] for i in range(0, len(data), self.block_size)]
        # Hashed directories need no special care: their index blocks are
        # disguised as empty entries.
        for block in blocks:
            at = 0
            while at + 8 <= len(block):
                number, length, name_len = struct.unpack_from("<IHB", block, at)
                if not self.incompat & FILETYPE:
                    name_len, = struct.unpack_from("<H", block, at + 6)
                if self.block_size == 65536 and length in (0, 65535):
                    length = 65536
                if length < 8 or at + length > len(block) or 8 + name_len > length:
                    if not number and not length:
                        break                                  # unused tail
                    raise FsError("Damaged filesystem: bad folder entry.")
                name = block[at + 8:at + 8 + name_len]
                if number and name not in (b".", b"..", b""):
                    entries.append(Entry(name.decode("utf-8", "replace"), number))
                at += length
        self._folders[inode.number] = entries
        if len(self._folders) > 64:
            self._folders.popitem(last=False)
        return entries

    def lookup(self, path):
        """Follows a path from the root, symlinks included. Returns the inode."""
        return self.resolve([ROOT_INODE], path)[-1]

    def resolve(self, trail, path):
        """Follows `path` from the folder `trail` (inode numbers from the root down).
        Returns the trail's inodes, ending with the target."""
        trail = [self.inode(n) for n in trail]
        todo = path.split("/")[::-1]
        if path.startswith("/"):
            trail = trail[:1]
        links = 0
        while todo:
            part = todo.pop()
            if part in ("", "."):
                continue
            if part == "..":
                if len(trail) > 1:
                    trail.pop()
                continue
            for entry in self.listdir(trail[-1]):
                if entry.name == part:
                    break
            else:
                raise FsError("Not found: %s" % part)
            found = self.inode(entry.inode)
            if found.is_link:
                links += 1
                if links > 40:
                    raise FsError("Too many links.")
                target = self.link_target(found)
                if target.startswith("/"):
                    trail = trail[:1]
                todo.extend(target.split("/")[::-1])
            else:
                trail.append(found)
        return trail
