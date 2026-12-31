#!/usr/bin/env python3
"""Import one plain split Ounce2NX RomFS and its matching ExeFS into a new NX2Apple build.

    python3 tools/o2n_import.py input.zip /external/new_build

Only copies the standard data in updates/<version>/{romfs.o2n-image,exefs}.
Does not run archive contents or import any OS-specific loaders, overlays or patches.
Requires the checkout's synced engine. The original archive is read-only.
"""
import argparse
import importlib
import os
from pathlib import Path
import re
import shutil
import struct
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
HEADER = struct.Struct('<10Q')
DIRECTORY = struct.Struct('<6I')
FILE = struct.Struct('<IIQQII')
END = 0xffffffff
MAX_ENTRIES = 2_000_000
MAX_IMAGE = 128 << 30


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _header(data, total):
    _require(len(data) == HEADER.size, 'Truncated RomFS header')
    h = HEADER.unpack(data)
    _require(h[0] == HEADER.size and HEADER.size <= h[9] <= h[1], 'Expected a plain 0x50 RomFS')
    prev = h[1]
    for offset, size in zip(h[1:9:2], h[2:9:2]):
        _require(offset >= prev and offset % 4 == 0 and size % 4 == 0, 'Invalid RomFS table ordering')
        prev = offset + size
    _require(prev == total and total <= MAX_IMAGE, 'Image length does not match RomFS header')
    _require(h[4] + h[8] <= 256 << 20, 'Metadata too large')
    return h


def _records(buf, record):
    # Index real record starts before following pointers into the variable-length tables.
    table = {}
    pos = 0
    while pos < len(buf):
        _require(len(table) < MAX_ENTRIES and len(buf) - pos >= record.size, 'Truncated or oversized table')
        fields = record.unpack_from(buf, pos)
        start, length = pos + record.size, fields[-1]
        _require(length <= 0xffff and start + length <= len(buf), 'Invalid entry name size')
        name = buf[start:start + length]
        if pos or record is FILE:
            _require(name not in (b'', b'.', b'..') and not any(c in name for c in (b'/', b'\\', b'\0')),
                     'Invalid file or directory name')
            name.decode('utf-8')
        table[pos] = (fields, name)
        pos = (start + length + 3) & ~3
    return table


def parse_image(f):
    """Return the native packer's breadth-first rows with absolute offsets into plain data."""
    total = f.seek(0, os.SEEK_END)
    f.seek(0)
    h = _header(f.read(HEADER.size), total)
    f.seek(h[3])
    dirs = _records(f.read(h[4]), DIRECTORY)
    f.seek(h[7])
    files = _records(f.read(h[8]), FILE)
    _require(0 in dirs and len(dirs) + len(files) <= MAX_ENTRIES, 'Invalid directory count')
    root, name = dirs[0]
    _require(not name and root[0] in (0, END) and root[1] == END, 'Invalid root')
    rows = [[b'', None, True, 0, 0]]
    todo = [(0, 0)]
    visited = {0}
    for parent, index in todo:
        fields, _ = dirs[parent]
        children = {}
        for isdir, table, pos in ((True, dirs, fields[2]), (False, files, fields[3])):
            while pos != END:
                _require(pos in table, 'Invalid link or file cycle')
                info, name = table[pos]
                _require(info[0] == parent and name not in children, 'Bad parent or duplicate name')
                if isdir:
                    _require(pos not in visited, 'Directory cycle')
                    visited.add(pos)
                    children[name] = (pos, 0, 0)
                else:
                    del files[pos]
                    off, length = h[9] + info[2], info[3]
                    _require(off <= h[1] and length <= h[1] - off, 'File outside data area')
                    children[name] = (None, off, length)
                pos = info[1]
        rows[index][3:] = [len(rows), len(children)]
        for name, (directory, off, length) in sorted(children.items()):
            if directory is not None:
                todo.append((directory, len(rows)))
            rows.append([name, None, directory is not None, off, length])
    _require(len(visited) == len(dirs) and not files, 'Unreachable RomFS records')
    return rows


def _native_modules():
    path = ROOT / 'engine/dm/tools'
    if not (path / 'romfs_image.py').is_file():
        raise RuntimeError('Run python3 tools/engine.py sync first')
    sys.path.insert(0, str(path))
    try:
        return importlib.import_module('romfs_image'), importlib.import_module('romfs')
    finally:
        sys.path.pop(0)


def _index_temporary_copy(tmp):
    # Only called on a private scratch file. The game data already has the right
    # offsets. Replace metadata at the end instead of copying all the data again.
    packer, reader = _native_modules()
    with tmp.open('r+b') as f:
        rows = parse_image(f)
        f.seek(0)
        data_end = HEADER.unpack(f.read(HEADER.size))[1]
        head, index = packer.layout(rows, data_end)
        f.seek(data_end)
        f.write(index)
        f.truncate()
        f.seek(0)
        f.write(head)
        f.flush()
        os.fsync(f.fileno())
    reader.Image(tmp)
    return len(rows)


def _write(parts, output, opener, size):
    if os.path.lexists(output):
        raise FileExistsError(output)
    _require(parts and [p.name for p in parts] == [str(i) for i in range(len(parts))],
             'Expected consecutive parts starting at 0')
    sizes = [size(p) for p in parts]
    _require(min(sizes) > 0 and sum(sizes) <= MAX_IMAGE, 'Invalid total size')
    with tempfile.TemporaryDirectory(dir=output.parent, prefix='.o2n-') as staging:
        tmp = Path(staging) / 'romfs.tmp'
        with tmp.open('xb') as dst:
            for part, expected in zip(parts, sizes):
                start = dst.tell()
                with opener(part) as src:
                    shutil.copyfileobj(src, dst, length=8 << 20)
                _require(dst.tell() - start == expected, 'Part changed during import')
                print(f'Part {part.name} read: {dst.tell()} bytes total', flush=True)
        count = _index_temporary_copy(tmp)
        os.link(tmp, output)  # publish only a validated image, no overwrite
    return count


def convert_parts(parts, output):
    """Convert a sequence of numbered files to a new DMROMFS1 file."""
    return _write(list(parts), Path(output), lambda p: p.open('rb'), lambda p: p.stat().st_size)


def import_zip(archive, output, game=None):
    output = Path(output).absolute()
    if output.resolve() == ROOT or ROOT in output.resolve().parents:
        raise ValueError('Choose a destination outside the checkout')
    if os.path.lexists(output):
        raise FileExistsError(output)
    with zipfile.ZipFile(archive) as z:
        names = [item.filename for item in z.infolist() if not item.is_dir()]
        _require(len(names) == len(set(names)), 'Duplicate ZIP entries')
        pattern = re.compile(r'(?:.*/)?games/([^/]+)/updates/([0-9]+)/romfs\.o2n-image/0')
        choices = [m for n in names if (m := pattern.fullmatch(n)) and (not game or m[1] == game)]
        _require(len(choices) == 1, 'Need one split update image. Use --game to select its folder.')
        match = choices[0]
        prefix = match[0][:-1]
        base = prefix.removesuffix('romfs.o2n-image/')
        version = int(match[2])
        parts = [Path(n) for n in names if n.startswith(prefix) and n[len(prefix):].isascii()
                 and n[len(prefix):].isdigit()]
        parts.sort(key=lambda p: int(p.name))
        _require(all(str(p) in names for p in parts), 'Invalid ZIP member name')
        modules = [n.removeprefix(base + 'exefs/') for n in names if n.startswith(base + 'exefs/')]
        modules = sorted(n for n in modules if re.fullmatch(r'main(?:\.npdm)?|rtld|sdk|subsdk[0-9]+', n))
        _require({'main', 'main.npdm'} <= set(modules), 'Missing matching ExeFS')
        output.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=output.parent, prefix='.import-') as staging:
            dst = Path(staging) / 'extract' / f'v{version}'
            exefs = dst / 'ExeFS'
            exefs.mkdir(parents=True)
            for name in modules:
                info = z.getinfo(base + 'exefs/' + name)
                _require(0 < info.file_size <= 1 << 30, 'Bad module length')
                with z.open(info) as src, (exefs / name).open('xb') as out:
                    magic = src.read(4)
                    _require(magic == (b'META' if name == 'main.npdm' else b'NSO0'), 'Unexpected ExeFS header')
                    out.write(magic)
                    shutil.copyfileobj(src, out, length=4 << 20)
            count = _write(parts, dst / 'RomFS.img', lambda p: z.open(str(p)),
                           lambda p: z.getinfo(str(p)).file_size)
            output.mkdir()
            (Path(staging) / 'extract').rename(output / 'extract')
        print(f'Validated {count} entries in {output}/extract/v{version}')
        return count


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--game', help='Folder name directly under games/')
    args = parser.parse_args()
    try:
        import_zip(args.archive, args.output, args.game)
    except (ValueError, OSError, RuntimeError, zipfile.BadZipFile) as exc:
        parser.exit(1, f'Import failed: {exc}\n')
