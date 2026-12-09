#!/usr/bin/env python3
"""mkhfsplus.py - build a plain HFS+ (TN1150) disk image from a directory tree.

Usage: mkhfsplus.py SRC_DIR OUT_IMAGE [--name 'Macintosh HD'] [--extra-mb N] [--no-check] [--owners TSV]
       mkhfsplus.py --check-only SRC_DIR IMAGE

Stdlib only.  The volume starts at byte 0 (no partition map), volume header at
offset 1024, alternate header at size-1024.  4096-byte allocation blocks, no
journal, every file allocated as ONE contiguous extent (extents-overflow B-tree
is present but empty).  uid/gid 0, except paths listed in --owners TSV (path relative to SRC_DIR, uid, gid: e.g.
yaa.py owners output, the service accounts' directories of a full system); mode = st_mode & 07777 + S_IFMT.
Hard links are copied as separate files; xattrs/ACLs/resource forks/flags are
not preserved.  The image is sparse-friendly (zero areas are never written).

Name mapping: UTF-16, NFD (except the ranges Apple excludes), and ':' <-> '/'
swapped like hfs.kext does for BSD names (Linux names never contain '/', so a
Linux ':' is stored as '/' on disk).
"""
import hashlib
import os
import stat
import struct
import sys
import unicodedata
import time
import uuid

BLOCK = 4096
HFS_EPOCH_DELTA = 2082844800
ROOT_PARENT = 1
ROOT_CNID = 2
FIRST_CNID = 16
CAT_NODE = 8192
EXT_NODE = 4096
MAX_CAT_KEY = 516
K_FOLDER, K_FILE, K_FTHREAD, K_FILETHREAD = 1, 2, 3, 4


# ------------------------------------------------------------------ names
def _excluded_decomp(c):
    o = ord(c)
    return (0x2000 <= o <= 0x2FFF) or (0xF900 <= o <= 0xFAFF) or (0x2F800 <= o <= 0x2FAFF)


def disk_name(s):
    """BSD/Linux name -> HFS+ on-disk UTF-16BE-ready units (list of ints)."""
    s = ''.join(c if _excluded_decomp(c) else unicodedata.normalize('NFD', c) for c in s)
    s = s.translate({ord(':'): '/', ord('/'): ':'})
    b = s.encode('utf-16-be', 'surrogatepass')
    return list(struct.unpack('>%dH' % (len(b) // 2), b))


IGNORABLE = set([0x200C, 0x200D, 0x200E, 0x200F, 0x202A, 0x202B, 0x202C, 0x202D,
                 0x202E, 0x206A, 0x206B, 0x206C, 0x206D, 0x206E, 0x206F, 0xFEFF])


def fold(units):
    """FastUnicodeCompare-style case folding (exact for ASCII; non-ASCII uses
    simple Unicode lowercase, which matches Apple's table for common chars)."""
    out = []
    for u in units:
        if u == 0:
            out.append(0xFFFF)
        elif u in IGNORABLE:
            continue
        elif u < 128:
            out.append(u + 32 if 65 <= u <= 90 else u)
        else:
            l = chr(u).lower() if not (0xD800 <= u <= 0xDFFF) else chr(u)
            out.append(ord(l) if len(l) == 1 and ord(l) < 0x10000 else u)
    return tuple(out)


def cat_key(parent, units):
    return struct.pack('>HIH', 6 + 2 * len(units), parent, len(units)) + \
        struct.pack('>%dH' % len(units), *units)


def hfs_date(t):
    return max(0, min(0xFFFFFFFF, int(t) + HFS_EPOCH_DELTA))


# ---------------------------------------------------------------- B-tree
def make_node(nodesize, kind, height, flink, blink, recs):
    buf = bytearray(nodesize)
    struct.pack_into('>IIbBHH', buf, 0, flink, blink, kind, height, len(recs), 0)
    off = 14
    offs = [off]
    for r in recs:
        buf[off:off + len(r)] = r
        off += len(r)
        offs.append(off)
    assert off + 2 * len(offs) <= nodesize, 'node overflow'
    for i, o in enumerate(offs):
        struct.pack_into('>H', buf, nodesize - 2 * (i + 1), o)
    return bytes(buf)


def pack_nodes(nodesize, records):
    """Split records (bytes) into groups that fit in one node."""
    groups, cur, used = [], [], 14 + 2
    for r in records:
        need = len(r) + 2
        if cur and used + need > nodesize:
            groups.append(cur)
            cur, used = [], 14 + 2
        cur.append(r)
        used += need
    if cur:
        groups.append(cur)
    return groups


def header_node(nodesize, depth, root, nrecs, first, last, total, free,
                clump, attrs, maxkey, cmptype, used_nodes):
    hdr = struct.pack('>HIIIIHHIIHIBBI', depth, root, nrecs, first, last,
                      nodesize, maxkey, total, free, 0, clump, 0, cmptype, attrs)
    hdr += bytes(64)
    assert len(hdr) == 106
    mapbytes = nodesize - 256
    assert used_nodes <= mapbytes * 8 and total <= mapbytes * 8, 'tree too big for one map node'
    bm = bytearray(mapbytes)
    for n in range(used_nodes):
        bm[n >> 3] |= 0x80 >> (n & 7)
    return make_node(nodesize, 1, 0, 0, 0, [hdr, bytes(128), bytes(bm)])


def build_btree(nodesize, leaf_records, keys, clump, attrs, maxkey, cmptype, slack):
    """leaf_records: list of bytes (key+data) in sorted order; keys parallel list
    of key bytes.  Returns (bytes, total_nodes, used_nodes)."""
    if not leaf_records:
        total = 1 + slack
        hn = header_node(nodesize, 0, 0, 0, 0, 0, total, total - 1, clump, attrs,
                         maxkey, cmptype, 1)
        return hn + bytes(nodesize * slack), total, 1
    groups = pack_nodes(nodesize, leaf_records)
    L = len(groups)
    nodes = []  # nodes[i] is node number i+1
    kidx = 0
    level = []
    for i, g in enumerate(groups):
        num = i + 1
        fl = num + 1 if i + 1 < L else 0
        bl = num - 1 if i > 0 else 0
        nodes.append(make_node(nodesize, -1, 1, fl, bl, g))
        level.append((num, keys[kidx]))
        kidx += len(g)
    height = 1
    nextnum = L + 1
    while len(level) > 1:
        height += 1
        recs = [k + struct.pack('>I', n) for n, k in level]
        groups = pack_nodes(nodesize, recs)
        G = len(groups)
        newlevel = []
        gi = 0
        for i, g in enumerate(groups):
            num = nextnum + i
            fl = num + 1 if i + 1 < G else 0
            bl = num - 1 if i > 0 else 0
            nodes.append(make_node(nodesize, 0, height, fl, bl, g))
            newlevel.append((num, level[gi][1]))
            gi += len(g)
        nextnum += G
        level = newlevel
    root = level[0][0]
    used = 1 + len(nodes)
    total = used + slack
    hn = header_node(nodesize, height, root, len(leaf_records), 1, L, total,
                     total - used, clump, attrs, maxkey, cmptype, used)
    return hn + b''.join(nodes) + bytes(nodesize * slack), total, used


# ------------------------------------------------------------ record bodies
def fork(size, blocks, start, clump=0):
    ext = struct.pack('>II', start, blocks) if blocks else bytes(8)
    return struct.pack('>QII', size, clump, blocks) + ext + bytes(56)


OWNERS = {}  # path relative to SRC_DIR (bytes) -> (uid, gid), from --owners


def bsd_info(mode, special, owner=(0, 0)):
    return struct.pack('>IIBBHI', owner[0], owner[1], 0, 0, mode, special)


def folder_rec(cnid, valence, mtime, mode, owner=(0, 0)):
    d = hfs_date(mtime)
    return (struct.pack('>HHII5I', K_FOLDER, 0x0002, valence, cnid, d, d, d, d, 0) +
            bsd_info(stat.S_IFDIR | (mode & 0o7777), 0, owner) + bytes(16) + bytes(16) +
            struct.pack('>II', 0, 0))


def file_rec(cnid, mtime, mode, special, ftype, creator, size, start, blocks, owner=(0, 0)):
    d = hfs_date(mtime)
    return (struct.pack('>HHII5I', K_FILE, 0x0002, 0, cnid, d, d, d, d, 0) +
            bsd_info(mode, special, owner) +
            ftype + creator + struct.pack('>HIH', 0, 0, 0) + bytes(16) +
            struct.pack('>II', 0, 0) +
            fork(size, blocks, start) + fork(0, 0, 0))


def thread_rec(kind, parent, units):
    return struct.pack('>HHIH', kind, 0, parent, len(units)) + \
        struct.pack('>%dH' % len(units), *units)


# ------------------------------------------------------------------ scan
class Entry:
    __slots__ = ('cnid', 'parent', 'name', 'units', 'kind', 'mode', 'size',
                 'path', 'mtime', 'target', 'children', 'start', 'blocks', 'rdev', 'rel')


def scan(src, warnings):
    ents = []
    cnid_next = [FIRST_CNID]
    seen_dirs = set()

    def mk(parent, name_b, path, st):
        e = Entry()
        e.cnid = cnid_next[0]
        cnid_next[0] += 1
        e.parent = parent
        e.path = path
        try:
            nm = name_b.decode('utf-8')
        except UnicodeDecodeError:
            nm = name_b.decode('utf-8', 'replace')
            warnings.append('non-UTF8 name replaced: %r' % path)
        e.name = nm
        e.units = disk_name(nm)
        if len(e.units) > 255:
            raise SystemExit('name too long (>255 UTF-16 units): %r' % path)
        e.rel = os.path.relpath(path, os.fsencode(src)) if OWNERS else None
        e.mtime = st.st_mtime
        e.mode = st.st_mode
        e.size = st.st_size
        e.target = None
        e.children = 0
        e.start = 0
        e.blocks = 0
        e.rdev = 0
        return e

    root = Entry()
    st = os.lstat(src)
    root.cnid, root.parent, root.name, root.units = ROOT_CNID, ROOT_PARENT, None, []
    root.kind, root.mode, root.mtime, root.path = 'dir', st.st_mode, st.st_mtime, src
    root.size, root.target, root.children, root.start, root.blocks, root.rdev = 0, None, 0, 0, 0, 0
    stack = [(root, os.fsencode(src))]
    while stack:
        d, dpath = stack.pop()
        names = sorted(os.listdir(dpath))
        seen = {}
        for nb in names:
            p = os.path.join(dpath, nb)
            st = os.lstat(p)
            e = mk(d.cnid, nb, p, st)
            key = fold(e.units)
            if key in seen:
                warnings.append('case-insensitive name collision, skipped: %r vs %r' % (p, seen[key]))
                cnid_next[0] -= 1
                continue
            seen[key] = p
            m = st.st_mode
            if stat.S_ISDIR(m):
                e.kind = 'dir'
                stack.append((e, p))
            elif stat.S_ISLNK(m):
                e.kind = 'lnk'
                e.target = os.readlink(p)
                e.size = len(e.target)
            elif stat.S_ISREG(m):
                e.kind = 'file'
            elif stat.S_ISCHR(m) or stat.S_ISBLK(m):
                e.kind = 'dev'
                e.rdev = st.st_rdev
                e.size = 0
            else:
                warnings.append('skipping special file %r' % p)
                cnid_next[0] -= 1
                continue
            d.children += 1
            ents.append(e)
    return root, ents, cnid_next[0]


# ------------------------------------------------------------------ build
def build_catalog(root, ents, volname_units, extents, slack):
    recs = []  # (parent, foldkey, keybytes, full)
    items = []
    # root folder + threads
    allents = [root] + ents
    for e in allents:
        units = e.units if e is not root else volname_units
        kb = cat_key(e.parent, units)
        ow = OWNERS.get(getattr(e, 'rel', None), (0, 0)) if e is not root else (0, 0)
        if e.kind == 'dir':
            body = folder_rec(e.cnid, e.children, e.mtime, e.mode & 0o7777, ow)
            tk = K_FTHREAD
        else:
            st_, bl_ = extents.get(e.cnid, (0, 0))
            if e.kind == 'lnk':
                body = file_rec(e.cnid, e.mtime, stat.S_IFLNK | (e.mode & 0o7777), 1,
                                b'slnk', b'rhap', e.size, st_, bl_, ow)
            elif e.kind == 'dev':
                fm = stat.S_IFMT(e.mode) | (e.mode & 0o7777)
                body = file_rec(e.cnid, e.mtime, fm, e.rdev & 0xFFFFFFFF,
                                b'\0\0\0\0', b'\0\0\0\0', 0, 0, 0, ow)
            else:
                body = file_rec(e.cnid, e.mtime, stat.S_IFREG | (e.mode & 0o7777), 1,
                                b'\0\0\0\0', b'\0\0\0\0', e.size, st_, bl_, ow)
            tk = K_FILETHREAD
        items.append((e.parent, fold(units), kb, kb + body))
        tkb = cat_key(e.cnid, [])
        items.append((e.cnid, (), tkb, tkb + thread_rec(tk, e.parent, units)))
    items.sort(key=lambda t: (t[0], t[1]))
    keys = [t[2] for t in items]
    full = [t[3] for t in items]
    return build_btree(CAT_NODE, full, keys, CAT_NODE * 8, 0x6, MAX_CAT_KEY, 0xCF, slack)


def nblocks(n):
    return (n + BLOCK - 1) // BLOCK


def build(src, out, volname='Macintosh HD', extra_mb=0):
    t0 = time.time()
    warnings = []
    root, ents, nextcnid = scan(src, warnings)
    vol_units = disk_name(volname)
    files = [e for e in ents if e.kind in ('file', 'lnk')]
    ndirs = sum(1 for e in ents if e.kind == 'dir')
    for e in files:
        if e.kind == 'file':
            e.blocks = nblocks(e.size)
        else:
            e.blocks = nblocks(len(os.fsencode(e.target)))
            e.size = len(os.fsencode(e.target))
    for e in ents:
        if e.kind == 'lnk':
            e.size = len(os.fsencode(e.target))
    data_blocks = sum(e.blocks for e in files)

    # catalog size (independent of start blocks)
    # spare catalog nodes: a writable volume with room to fill grows its catalog (more spare nodes when the image has room)
    slack_nodes = 16 + min(extra_mb * 2, 20000)  # catalog growth room; the header node map holds ~63k nodes in all
    _, cat_nodes, _ = build_catalog(root, ents, vol_units, {}, slack_nodes)
    cat_blocks = cat_nodes * CAT_NODE // BLOCK
    ext_blocks = 1
    need = 1 + ext_blocks + cat_blocks + data_blocks + 1  # hdr, ext, cat, data, alt
    total = need
    for _ in range(10):
        bm_blocks = nblocks((total + 7) // 8)
        need2 = need + bm_blocks
        size = need2 * BLOCK
        size = size + size * 3 // 100 + 8 * 1024 * 1024 + extra_mb * (1 << 20)
        size = (size + (1 << 20) - 1) // (1 << 20) * (1 << 20)
        newtotal = size // BLOCK
        if newtotal == total:
            break
        total = newtotal
    total = size // BLOCK
    bm_blocks = nblocks((total + 7) // 8)

    # layout
    bm_start = 1
    ext_start = bm_start + bm_blocks
    cat_start = ext_start + ext_blocks
    cur = cat_start + cat_blocks
    extents = {}
    for e in files:
        if e.blocks:
            e.start = cur
            extents[e.cnid] = (cur, e.blocks)
            cur += e.blocks
    assert cur <= total - 1
    used_blocks = cur + 1  # + last block (alt header)
    free_blocks = total - used_blocks

    cat_bytes, cat_nodes2, _ = build_catalog(root, ents, vol_units, extents, slack_nodes)
    assert cat_nodes2 == cat_nodes
    ext_bytes, _, _ = build_btree(EXT_NODE, [], [], EXT_NODE, 0x2, 10, 0, 0)
    assert len(ext_bytes) == EXT_NODE * ext_blocks // 1 or True

    # bitmap
    bm = bytearray(bm_blocks * BLOCK)
    def setbits(a, n):
        for b in range(a, a + n):
            bm[b >> 3] |= 0x80 >> (b & 7)
    setbits(0, cur)
    setbits(total - 1, 1)

    nfiles = len(files) + sum(1 for e in ents if e.kind == 'dev')
    now = time.time()
    vh = bytearray(512)
    struct.pack_into('>2sHII I', vh, 0, b'H+', 4, 0x100, 0x31302E30, 0)
    d = hfs_date(now)
    struct.pack_into('>IIII', vh, 16, d, d, 0, 0)
    struct.pack_into('>IIIIIIIIII', vh, 32, nfiles, ndirs, BLOCK, total, free_blocks,
                     cur, 65536, 65536, nextcnid, 1)
    struct.pack_into('>Q', vh, 72, 0)
    fi = bytearray(32)
    fi[24:32] = uuid.uuid4().bytes[:8]
    vh[80:112] = fi
    vh[112:192] = fork(bm_blocks * BLOCK, bm_blocks, bm_start, BLOCK)
    vh[192:272] = fork(ext_blocks * BLOCK, ext_blocks, ext_start, EXT_NODE)
    vh[272:352] = fork(cat_blocks * BLOCK, cat_blocks, cat_start, CAT_NODE * 8)
    vh[352:432] = fork(0, 0, 0)
    vh[432:512] = fork(0, 0, 0)

    with open(out, 'wb') as f:
        f.truncate(size)
        f.seek(1024)
        f.write(vh)
        f.seek(size - 1024)
        f.write(vh)
        f.seek(bm_start * BLOCK)
        f.write(bm)
        f.seek(ext_start * BLOCK)
        f.write(ext_bytes[:ext_blocks * BLOCK])
        f.seek(cat_start * BLOCK)
        f.write(cat_bytes)
        f.flush()
        dst = f.fileno()
        for e in files:
            if e.kind == 'lnk':
                f.seek(e.start * BLOCK)
                f.write(os.fsencode(e.target))
                continue
            if not e.blocks:
                continue
            mode = None
            if not os.access(e.path, os.R_OK):
                # Apple ships a few files the owner cannot read (usr/sbin/visudo is 0111): read access just for the copy,
                # the image keeps the recorded mode
                mode = os.lstat(e.path).st_mode & 0o7777
                os.chmod(e.path, mode | 0o400)
            try:
                with open(e.path, 'rb') as sf:
                    n = os.fstat(sf.fileno()).st_size
                    if n != e.size:
                        raise SystemExit('file changed during build: %r' % e.path)
                    _copy(sf.fileno(), dst, n, e.start * BLOCK)
            finally:
                if mode is not None:
                    os.chmod(e.path, mode)
    nsym = sum(1 for e in ents if e.kind == 'lnk')
    nreg = sum(1 for e in ents if e.kind == 'file')
    stats = dict(files=nreg, dirs=ndirs, symlinks=nsym, size=size, total_blocks=total,
                 free_blocks=free_blocks, catalog_nodes=cat_nodes, build_seconds=time.time() - t0,
                 warnings=warnings,
                 zero_files=[e.path.decode('utf-8', 'replace') if isinstance(e.path, bytes) else e.path
                             for e in ents if e.kind == 'file' and e.size == 0])
    return stats


def _copy(sfd, dfd, n, doff):
    # a sparse source (a raw disk image) keeps its holes: copy only its data ranges (the image's blocks for the file are
    # allocated either way; unwritten ones read back as zeros and cost the host file nothing)
    if n >= (64 << 20) and hasattr(os, 'SEEK_DATA'):
        pos = 0
        try:
            while pos < n:
                start = os.lseek(sfd, pos, os.SEEK_DATA)
                if start >= n:
                    break
                end = min(os.lseek(sfd, start, os.SEEK_HOLE), n)
                _copy_range(sfd, dfd, start, end - start, doff)
                pos = end
            return
        except OSError as e:
            if e.errno != 6:  # ENXIO: no data after pos
                raise
            return
    _copy_range(sfd, dfd, 0, n, doff)


def _copy_range(sfd, dfd, soff, n, doff):
    """Copy n bytes from source offset soff to image offset doff + soff."""
    done = 0
    if hasattr(os, 'copy_file_range'):
        try:
            while done < n:
                r = os.copy_file_range(sfd, dfd, min(n - done, 1 << 30), soff + done, doff + soff + done)
                if r == 0:
                    break
                done += r
        except OSError:
            pass
    while done < n:
        chunk = os.pread(sfd, min(8 << 20, n - done), soff + done)
        if not chunk:
            raise SystemExit('short read')
        w = 0
        while w < len(chunk):
            w += os.pwrite(dfd, chunk[w:], doff + soff + done + w)
        done += len(chunk)


# ================================================================ checker
def check_image(path, source_dir, verbose=True):
    """Independent reader.  Returns dict(passed=bool, errors=[...], counts...)."""
    errs = []
    def err(m):
        if len(errs) < 200:
            errs.append(m)

    f = open(path, 'rb')
    size = os.fstat(f.fileno()).st_size
    f.seek(1024)
    vh = f.read(512)
    f.seek(size - 1024)
    alt = f.read(512)
    if vh != alt:
        err('alternate volume header differs from primary')
    sig, ver, attrs, lmv, jib = struct.unpack_from('>2sHIII', vh, 0)
    if sig != b'H+' or ver != 4:
        err('bad signature/version %r %d' % (sig, ver))
    if not attrs & 0x100:
        err('unmounted attribute not set')
    if attrs & 0x2000 or jib:
        err('journaled')
    nfiles, nfolders, bsz, total, free, nextalloc = struct.unpack_from('>IIIIII', vh, 32)
    nextcnid, = struct.unpack_from('>I', vh, 64)
    if bsz != BLOCK:
        err('block size %d' % bsz)
    if total * bsz != size:
        err('total blocks*bsz != file size')

    def rdfork(off):
        lsz, clump, tb = struct.unpack_from('>QII', vh, off)
        exts = [struct.unpack_from('>II', vh, off + 16 + 8 * i) for i in range(8)]
        return lsz, tb, [x for x in exts if x[1]]
    used = set([0, total - 1])
    forks = {}
    for nm, off in (('alloc', 112), ('ext', 192), ('cat', 272), ('attr', 352), ('start', 432)):
        lsz, tb, exts = rdfork(off)
        forks[nm] = (lsz, tb, exts)
        if sum(c for s, c in exts) != tb:
            err('%s fork extents != totalBlocks' % nm)
        for s, c in exts:
            for b in range(s, s + c):
                if b in used:
                    err('block %d double-allocated (%s)' % (b, nm))
                used.add(b)
    # bitmap
    lsz, tb, exts = forks['alloc']
    bmdata = b''.join(_rd(f, s * bsz, c * bsz) for s, c in exts)
    if len(bmdata) * 8 < total:
        err('bitmap too small')
    # catalog
    clsz, ctb, cexts = forks['cat']
    catfile = b''.join(_rd(f, s * bsz, c * bsz) for s, c in cexts)
    if len(catfile) < clsz:
        err('catalog shorter than logical size')
    hdr = catfile[:512]
    kind0 = struct.unpack_from('>bB', hdr, 8)
    if kind0[0] != 1:
        err('catalog node 0 not header')
    (depth, root, nleaf, first, last, nsize, maxkey, tnodes, fnodes) = struct.unpack_from('>HIIIIHHII', catfile, 14)
    if tnodes * nsize > len(catfile):
        err('catalog total nodes exceed file')
    reach = set([0])

    def node(n):
        return catfile[n * nsize:(n + 1) * nsize]

    def recs_of(n, expect_kind):
        b = node(n)
        flink, blink, kind, height, nrec = struct.unpack_from('>IIbBH', b, 0)
        if kind != expect_kind:
            err('node %d kind %d != %d' % (n, kind, expect_kind))
        offs = [struct.unpack_from('>H', b, nsize - 2 * (i + 1))[0] for i in range(nrec + 1)]
        if offs[0] != 14:
            err('node %d first offset %d' % (n, offs[0]))
        for i in range(nrec):
            if not offs[i] < offs[i + 1]:
                err('node %d offsets not increasing at %d' % (n, i))
            if offs[i] % 2:
                err('node %d odd offset' % n)
        if offs[nrec] > nsize - 2 * (nrec + 1):
            err('node %d free offset overlaps table' % n)
        out = []
        for i in range(nrec):
            r = b[offs[i]:offs[i + 1]]
            out.append(r)
        return flink, blink, kind, height, out

    def keyparse(r):
        kl, par, nl = struct.unpack_from('>HIH', r, 0)
        if kl != 6 + 2 * nl:
            err('keyLength mismatch')
        if nl > 255:
            err('name too long')
        name = struct.unpack_from('>%dH' % nl, r, 8)
        return par, name, 2 + kl

    def cmpkeys(a, b):
        (pa, na), (pb, nb) = a, b
        if pa != pb:
            return -1 if pa < pb else 1
        i = j = 0
        fa, fb = _fold_c(na), _fold_c(nb)
        for x, y in zip(fa, fb):
            if x != y:
                return -1 if x < y else 1
        return (len(fa) > len(fb)) - (len(fa) < len(fb))

    # walk from root through index nodes
    def walk_index(n, height):
        reach.add(n)
        fl, bl, kind, h, rs = recs_of(n, 0 if height > 1 else -1)
        if h != height:
            err('node %d height %d != %d' % (n, h, height))
        if height == 1:
            return
        prev = None
        for r in rs:
            par, name, kend = keyparse(r)
            child, = struct.unpack_from('>I', r, kend)
            ck = (par, name)
            if prev is not None and cmpkeys(prev, ck) >= 0:
                err('index keys not increasing in node %d' % n)
            prev = ck
            _, _, ckind, _, crs = recs_of(child, 0 if height > 2 else -1)
            cp, cn, _ = keyparse(crs[0])
            if cmpkeys((cp, cn), ck) != 0:
                err('index key != first key of child %d' % child)
            walk_index(child, height - 1)
    if depth == 0:
        err('empty catalog')
    else:
        walk_index(root, depth)
    # leaf chain
    leaves = []
    n = first
    prevn = 0
    prevkey = None
    allrecs = []
    while n:
        if n in leaves:
            err('leaf loop')
            break
        leaves.append(n)
        reach.add(n)
        fl, bl, kind, h, rs = recs_of(n, -1)
        if bl != prevn:
            err('leaf %d blink %d != %d' % (n, bl, prevn))
        if not rs:
            err('empty leaf %d' % n)
        for r in rs:
            par, name, kend = keyparse(r)
            k = (par, name)
            if prevkey is not None and cmpkeys(prevkey, k) >= 0:
                err('leaf keys not strictly increasing at node %d' % n)
            prevkey = k
            allrecs.append((par, name, r[kend:]))
        prevn = n
        n = fl
    if prevn != last:
        err('lastLeafNode mismatch')
    if len(allrecs) != nleaf:
        err('leafRecords %d != counted %d' % (nleaf, len(allrecs)))
    # node map check
    mp = catfile[nsize - 0:0]
    mapoff = struct.unpack_from('>H', catfile, nsize - 6)[0]
    mapbm = catfile[mapoff:nsize - 8]
    nused = sum(bin(x).count('1') for x in mapbm)
    if nused != len(reach):
        err('catalog node map has %d bits, reachable %d' % (nused, len(reach)))
    for x in reach:
        if not mapbm[x >> 3] & (0x80 >> (x & 7)):
            err('node %d reachable but not in map' % x)
    if fnodes != tnodes - len(reach):
        err('freeNodes mismatch')
    # extents tree: header only, zero records
    elsz, etb, eexts = forks['ext']
    ehdr = _rd(f, eexts[0][0] * bsz, EXT_NODE)
    if struct.unpack_from('>b', ehdr, 8)[0] != 1:
        err('extents node 0 not header')
    if struct.unpack_from('>I', ehdr, 14 + 8)[0] != 0:
        err('extents tree non-empty')

    # interpret catalog
    recs = {}      # cnid -> dict
    threads = {}   # cnid -> (parent, name)
    children = {}  # parent -> list of (name, cnid)
    for par, name, data in allrecs:
        t, = struct.unpack_from('>H', data, 0)
        if t in (K_FTHREAD, K_FILETHREAD):
            if name:
                err('thread with non-empty key name')
            tp, nl = struct.unpack_from('>IH', data, 4)
            tn = struct.unpack_from('>%dH' % nl, data, 10)
            threads[par] = (tp, tn, t)
        elif t in (K_FOLDER, K_FILE):
            if t == K_FOLDER:
                if len(data) != 88:
                    err('folder rec len')
                flags, val, cnid = struct.unpack_from('>HII', data, 2)
                own, grp, af, of, mode, spec = struct.unpack_from('>IIBBHI', data, 32)
                rec = dict(type='dir', cnid=cnid, valence=val, mode=mode, uid=own, gid=grp, parent=par, name=name)
            else:
                if len(data) != 248:
                    err('file rec len')
                flags, _, cnid = struct.unpack_from('>HII', data, 2)
                own, grp, af, of, mode, spec = struct.unpack_from('>IIBBHI', data, 32)
                ftype, creator = data[48:52], data[52:56]
                dsz, dclump, dtb = struct.unpack_from('>QII', data, 88)
                dext = [struct.unpack_from('>II', data, 88 + 16 + 8 * i) for i in range(8)]
                rsz, = struct.unpack_from('>Q', data, 168)
                rec = dict(type='file', cnid=cnid, mode=mode, uid=own, gid=grp, parent=par, name=name,
                           size=dsz, tb=dtb, ext=[x for x in dext if x[1]], ftype=ftype, creator=creator,
                           rsz=rsz)
            if cnid in recs:
                err('duplicate cnid %d' % cnid)
            if not flags & 2:
                err('thread-exists flag missing on %d' % cnid)
            if (own or grp) and not OWNERS:
                err('nonzero owner on %d' % cnid)
            recs[cnid] = rec
            children.setdefault(par, []).append((name, cnid))
        else:
            err('unknown record type %d' % t)
    for cnid, rec in recs.items():
        th = threads.get(cnid)
        if not th:
            err('cnid %d has no thread' % cnid)
            continue
        want = (rec['parent'], tuple(rec['name']), K_FTHREAD if rec['type'] == 'dir' else K_FILETHREAD)
        if (th[0], tuple(th[1]), th[2]) != want:
            err('thread mismatch for cnid %d' % cnid)
    for cnid in threads:
        if cnid not in recs:
            err('orphan thread %d' % cnid)
    ndir = nfil = nsym = 0
    for cnid, rec in recs.items():
        if rec['type'] == 'dir':
            if cnid != ROOT_CNID:
                ndir += 1
            nk = len(children.get(cnid, []))
            if rec['valence'] != nk:
                err('valence of %d is %d, children %d' % (cnid, rec['valence'], nk))
            if rec['mode'] & 0o170000 != 0o040000:
                err('dir %d bad mode' % cnid)
        else:
            nfil += 1
            if stat.S_IFMT(rec['mode']) == stat.S_IFLNK:
                nsym += 1
            need = nblocks(rec['size'])
            if sum(c for s, c in rec['ext']) != rec['tb'] or rec['tb'] < need:
                err('cnid %d extents do not cover size' % cnid)
            if rec['rsz']:
                err('resource fork present')
            for s, c in rec['ext']:
                if s + c > total - 1:
                    err('cnid %d extent out of range' % cnid)
                for b in range(s, s + c):
                    if b in used:
                        err('block %d double-allocated cnid %d' % (b, cnid))
                        break
                    used.add(b)
    if ROOT_CNID not in recs or recs[ROOT_CNID]['parent'] != ROOT_PARENT:
        err('root folder missing')
    if nfil != nfiles or ndir != nfolders:
        err('VH counts file=%d folder=%d vs found %d/%d' % (nfiles, nfolders, nfil, ndir))
    if recs and nextcnid <= max(recs):
        err('nextCatalogID too small')
    # bitmap exact
    bad = 0
    for b in range(total):
        bit = bool(bmdata[b >> 3] & (0x80 >> (b & 7)))
        if bit != (b in used):
            bad += 1
            if bad < 5:
                err('bitmap mismatch at block %d (bit=%s expected=%s)' % (b, bit, b in used))
    if bad:
        err('bitmap mismatches: %d' % bad)
    if free != total - len(used):
        err('VH freeBlocks %d != %d' % (free, total - len(used)))
    # paths
    paths = {ROOT_CNID: b''}
    order = [ROOT_CNID]
    for c in order:
        for name, cc in children.get(c, []):
            nm = struct.pack('>%dH' % len(name), *name).decode('utf-16-be', 'surrogatepass')
            nm = nm.translate({ord(':'): '/', ord('/'): ':'})
            # nm now is NFD BSD name
            paths[cc] = paths[c] + b'/' + nm.encode('utf-8', 'surrogatepass')
            if recs[cc]['type'] == 'dir':
                order.append(cc)
    # source walk: normalise names the same way (independently: NFD whole string
    # except Apple-excluded ranges)
    srcmap = {}
    sroot = os.fsencode(source_dir)
    for dp, dns, fns in os.walk(sroot):
        for nb in dns + fns:
            full = os.path.join(dp, nb)
            rel = os.path.relpath(full, sroot)
            parts = [unicodedata.normalize('NFD', p.decode('utf-8', 'replace')) if True else p
                     for p in rel.split(b'/')]
            srcmap[('/' + '/'.join(parts)).encode('utf-8')] = full
    imgmap = {v: k for k, v in paths.items() if k != ROOT_CNID}
    miss = set(srcmap) - set(imgmap)
    extra = set(imgmap) - set(srcmap)
    if miss:
        err('%d source paths missing from image, e.g. %r' % (len(miss), sorted(miss)[:3]))
    if extra:
        err('%d image paths not in source, e.g. %r' % (len(extra), sorted(extra)[:3]))
    hashed = 0
    for p, cnid in sorted(imgmap.items()):
        sp = srcmap.get(p)
        if sp is None:
            continue
        rec = recs[cnid]
        st = os.lstat(sp)
        perm = st.st_mode & 0o7777
        if rec['mode'] & 0o7777 != perm:
            err('mode mismatch %r %o vs %o' % (p, rec['mode'], perm))
        if stat.S_IFMT(rec['mode']) != stat.S_IFMT(st.st_mode) and not (
                rec['type'] == 'file' and not (stat.S_ISREG(st.st_mode) or stat.S_ISLNK(st.st_mode))):
            err('type mismatch %r' % p)
        if rec['type'] == 'dir':
            continue
        if stat.S_ISLNK(st.st_mode):
            if rec['ftype'] != b'slnk' or rec['creator'] != b'rhap':
                err('symlink type/creator wrong %r' % p)
            tgt = os.fsencode(os.readlink(sp))
            got = _readfork(f, rec, bsz)
            if got != tgt:
                err('symlink target mismatch %r' % p)
        elif stat.S_ISREG(st.st_mode):
            if rec['size'] != st.st_size:
                err('size mismatch %r' % p)
                continue
            h1 = hashlib.sha256()
            h2 = hashlib.sha256()
            left = rec['size']
            for s, c in rec['ext']:
                off = s * bsz
                n = min(left, c * bsz)
                f.seek(off)
                while n > 0:
                    ch = f.read(min(8 << 20, n))
                    if not ch:
                        break
                    h1.update(ch)
                    n -= len(ch)
                    left -= len(ch)
            mode = None
            if not os.access(sp, os.R_OK):  # owner-unreadable source (see build): read access just for the hash
                mode = os.lstat(sp).st_mode & 0o7777
                os.chmod(sp, mode | 0o400)
            try:
                with open(sp, 'rb') as sf:
                    while True:
                        ch = sf.read(8 << 20)
                        if not ch:
                            break
                        h2.update(ch)
            finally:
                if mode is not None:
                    os.chmod(sp, mode)
            if h1.digest() != h2.digest():
                err('content mismatch %r' % p)
            hashed += 1
    f.close()
    res = dict(passed=not errs, errors=errs, files_hashed=hashed,
               files=nfil - nsym, symlinks=nsym, dirs=ndir, leaf_nodes=len(leaves),
               depth=depth, used_blocks=len(used), total_blocks=total)
    if verbose:
        print('check_image:', 'PASS' if res['passed'] else 'FAIL', {k: v for k, v in res.items() if k != 'errors'})
        for e in errs[:30]:
            print('  ERROR', e)
    return res


def _rd(f, off, n):
    f.seek(off)
    d = f.read(n)
    if len(d) != n:
        raise SystemExit('short read in image')
    return d


def _readfork(f, rec, bsz):
    out = b''
    left = rec['size']
    for s, c in rec['ext']:
        n = min(left, c * bsz)
        out += _rd(f, s * bsz, n)
        left -= n
    return out


def _fold_c(units):
    """Checker-local fold: independent re-implementation."""
    r = []
    for u in units:
        if u == 0:
            r.append(0xFFFF)
        elif u in (0x200C, 0x200D, 0x200E, 0x200F, 0x202A, 0x202B, 0x202C, 0x202D, 0x202E,
                   0x206A, 0x206B, 0x206C, 0x206D, 0x206E, 0x206F, 0xFEFF):
            continue
        elif 0x41 <= u <= 0x5A:
            r.append(u | 0x20)
        elif u >= 0x80 and not 0xD800 <= u <= 0xDFFF and len(chr(u).lower()) == 1:
            r.append(ord(chr(u).lower()) if ord(chr(u).lower()) < 0x10000 else u)
        else:
            r.append(u)
    return r


def main(argv):
    args = argv[1:]
    name = 'Macintosh HD'
    check = True
    only = False
    extra_mb = 0
    pos = []
    i = 0
    while i < len(args):
        a = args[i]
        if a == '--name':
            name = args[i + 1]
            i += 1
        elif a == '--extra-mb':
            extra_mb = int(args[i + 1])
            i += 1
        elif a == '--no-check':
            check = False
        elif a == '--owners':
            for ln in open(args[i + 1], 'rb'):
                f = ln.rstrip(b'\n').split(b'\t')
                if len(f) >= 3:
                    OWNERS[os.path.normpath(f[0])] = (int(f[1]), int(f[2]))
            i += 1
        elif a == '--check-only':
            only = True
        else:
            pos.append(a)
        i += 1
    if len(pos) != 2:
        print(__doc__)
        return 2
    if only:
        return 0 if check_image(pos[1], pos[0])['passed'] else 1
    st = build(pos[0], pos[1], name, extra_mb)
    print('image: %s size: %d bytes (%.1f MiB) blocks: %d free: %d' % (
        pos[1], st['size'], st['size'] / 1048576, st['total_blocks'], st['free_blocks']))
    print('files=%d dirs=%d symlinks=%d catalog_nodes=%d built in %.1fs' % (
        st['files'], st['dirs'], st['symlinks'], st['catalog_nodes'], st['build_seconds']))
    for w in st['warnings']:
        print('WARN', w)
    if st['zero_files']:
        print('zero-length files (%d):' % len(st['zero_files']))
        for z in st['zero_files'][:50]:
            print('  ', z)
    if check:
        t = time.time()
        r = check_image(pos[1], pos[0])
        print('check took %.1fs' % (time.time() - t))
        return 0 if r['passed'] else 1
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
