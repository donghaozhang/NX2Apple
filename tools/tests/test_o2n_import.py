"""Offline tests for the split plain RomFS importer, using only a tiny synthetic image."""
import importlib
import io
import struct
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
O = importlib.import_module('o2n_import')

END = 0xffffffff
DATA = 0x200
DIRS = DATA + 48 + 12
FILES = DIRS + 80 + 12


def fixture():
    # Root children in source order: empty z, a (contains q then b), and file m.
    dirs = (struct.pack('<6I', 0, END, 24, 0, END, 0)
            + struct.pack('<6I4s', 0, 52, END, END, END, 1, b'z')
            + struct.pack('<6I4s', 0, END, END, 36, 24, 1, b'a'))
    files = (struct.pack('<IIQQII4s', 0, END, 0, 8, END, 1, b'm')
             + struct.pack('<IIQQII4s', 52, 72, 16, 3, 0, 1, b'q')
             + struct.pack('<IIQQII4s', 52, END, 32, 4, END, 1, b'b'))
    header = struct.pack('<10Q', 0x50, DIRS - 12, 12, DIRS, len(dirs),
                         FILES - 12, 12, FILES, len(files), DATA)
    return bytearray(header.ljust(DATA, b'\0') + struct.pack('<16s16s16s', b'abcdefgh', b'xyz', b'0123')
                     + struct.pack('<3I', 0, 52, END) + dirs + struct.pack('<3I', 36, END, 72) + files)


class ImportTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.output = self.root / 'RomFS.img'

    def parts(self, image):
        # Five consecutive parts. The boundary at 516 bisects file m.
        paths = []
        for i, start in enumerate(range(0, len(image), 172)):
            path = self.root / str(i)
            path.write_bytes(image[start:start + 172])
            paths.append(path)
        return paths

    def test_sorted_breadth_first_and_empty_directory(self):
        self.assertEqual(O.parse_image(io.BytesIO(fixture())), [
            [b'', None, True, 1, 3], [b'a', None, True, 4, 2],
            [b'm', None, False, DATA, 8], [b'z', None, True, 6, 0],
            [b'b', None, False, DATA + 32, 4], [b'q', None, False, DATA + 16, 3]])

    def test_split_payload_and_native_index(self):
        image = fixture()
        paths = self.parts(image)
        O.convert_parts(paths, self.output)
        self.assertEqual(b''.join(p.read_bytes() for p in paths), image)
        raw = self.output.read_bytes()
        magic, offset, size, count = struct.unpack_from('<8sQQQ', raw)
        self.assertEqual((magic, offset + size, count), (b'DMROMFS1', len(raw), 6))
        pool = offset + count * 24
        entries = []
        for k in range(count):
            a, b, n, length, kind, flags = struct.unpack_from('<QQIHBB', raw, offset + k * 24)
            self.assertEqual(flags, 0)
            entries.append((raw[pool+n:pool+n+length], raw[a:a+b] if kind else (a, b)))
        self.assertEqual(entries, [(b'', (1, 3)), (b'a', (4, 2)), (b'm', b'abcdefgh'),
                                   (b'z', (6, 0)), (b'b', b'0123'), (b'q', b'xyz')])

    def test_rejects_bad_tables_links_names_and_ranges(self):
        for reason, start, fmt, value in [
                ('wrong header', 0, 'Q', 0), ('table past EOF', 56, 'Q', 9999),
                ('bad sibling', DIRS + 24 + 4, 'I', END - 1), ('cycle', FILES + 36 + 4, 'I', 36),
                ('wrong parent', FILES + 36, 'I', 0), ('duplicate', FILES + 32, 'c', b'a'),
                ('separator', DIRS + 24 + 24, 'c', b'/'), ('truncated name', FILES + 72 + 28, 'I', 10),
                ('payload in metadata', FILES + 8, 'Q', 48), ('oversize', FILES + 16, 'Q', 2**64 - 1)]:
            with self.subTest(reason):
                image = fixture()
                struct.pack_into('<' + fmt, image, start, value)
                with self.assertRaises(ValueError):
                    O.parse_image(io.BytesIO(image))

    def test_missing_part_or_truncation_leaves_no_output(self):
        paths = self.parts(fixture())
        # The bytes are still complete. Only the numbering should make this fail.
        paths[-1] = paths[-1].rename(self.root / '5')
        with self.assertRaises(ValueError):
            O.convert_parts(paths, self.output)
        self.assertFalse(self.output.exists())
        paths[-1].unlink()
        with self.assertRaises(ValueError):
            O.convert_parts(self.parts(fixture()[:-1]), self.output)
        self.assertFalse(self.output.exists())

    def test_never_overwrites(self):
        self.output.write_bytes(b'keep')
        with self.assertRaises(FileExistsError):
            O.convert_parts(self.parts(fixture()), self.output)
        self.assertEqual(self.output.read_bytes(), b'keep')

    def archive(self, corrupt=False):
        import zipfile
        archive = self.root / 'sample.zip'
        with zipfile.ZipFile(archive, 'w', compression=zipfile.ZIP_DEFLATED) as z:
            folder = 'switch/ounce2nx/games/demo/updates/123/'
            for path in reversed(self.parts(fixture())):
                if not corrupt or path.name != '2':
                    z.write(path, folder + 'romfs.o2n-image/' + path.name)
            z.writestr(folder + 'exefs/main.npdm', b'META')
            z.writestr(folder + 'exefs/main', b'NSO0demo')
            z.writestr(folder + 'exefs/../../unrelated', b'not a module')
            z.writestr('forwarder.nsp', b'ignored')
        return archive

    def test_zip_only_the_selected_module_and_data(self):
        target = self.root / 'build'
        archive = self.archive()
        with self.assertRaises(ValueError):
            O.import_zip(archive, target, 'other')
        self.assertEqual(O.import_zip(archive, target, 'demo'), 6)
        dst = target / 'extract/v123'
        self.assertEqual((dst / 'ExeFS/main').read_bytes(), b'NSO0demo')
        self.assertEqual((dst / 'RomFS.img').read_bytes()[:8], b'DMROMFS1')
        self.assertEqual(sorted(f.name for f in target.rglob('*') if f.is_file()),
                         ['RomFS.img', 'main', 'main.npdm'])
        with self.assertRaises(FileExistsError):
            O.import_zip(archive, target)

    def test_bad_zip_keeps_no_partial_tree(self):
        target = self.root / 'build'
        with self.assertRaises(ValueError):
            O.import_zip(self.archive(corrupt=True), target)
        self.assertFalse(target.exists())
