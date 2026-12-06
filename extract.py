#!/usr/bin/env python3
"""Extract the dictionaries that ship with macOS into XML for to_stardict.py.

Usage: extract.py [-d NAME ...] [--out DIR] [--list] [--root DIR]

Reads each installed Dictionary.app bundle directly, with only the Python standard library:

- Body.data holds the entries: zlib-compressed chunks of length-prefixed XML records
  (<d:entry id="..." d:title="...">...</d:entry>). Written to DIR/NAME.xml.
- KeyText.data holds every lookup key Dictionary.app searches: inflections and conjugations
  (went -> go, allé -> aller), phrases and unaccented spellings. Each key points at the record
  it opens. Written to DIR/NAME.keys.tsv as "entry id <TAB> key" lines; to_stardict.py adds
  them to the .syn file.

With no -d, every installed dictionary is extracted.
"""
import argparse
import re
import struct
import sys
import zlib
from pathlib import Path

ROOT = Path('/System/Library/AssetsV2/com_apple_MobileAsset_DictionaryServices_dictionaryOSX')
ID_RE = re.compile(r'\sid="([^"]*)"')


def bundles(roots):
    """{name: path} for every bundle with a Body.data, e.g. 'French - English'."""
    found = {}
    for root in roots:
        for b in sorted(Path(root).glob('**/*.dictionary')):
            if find_resource(b, 'Body.data'):
                found.setdefault(b.stem, b)
    return found


def find_resource(bundle, name):
    for p in (bundle / 'Contents' / 'Resources' / name, bundle / 'Contents' / name):
        if p.exists():
            return p
    return None


def data_limit(data):
    # The 0x40-byte header ends with the length of the data that follows it
    return 0x40 + struct.unpack_from('<I', data, 0x40)[0]


def read_body(path):
    """Yield (address, xml) per entry. Body.data from 0x60 is a run of chunks:
    u32 chunk length | u32 compressed length | u32 uncompressed length | zlib stream,
    and each chunk holds records of u32 length | UTF-8 XML. The address (chunk offset - 0x40,
    record offset in chunk) is how KeyText.data refers to an entry."""
    data = path.read_bytes()
    limit, pos = data_limit(data), 0x60
    while pos < limit:
        size, = struct.unpack_from('<I', data, pos)
        chunk = zlib.decompress(data[pos + 12:pos + 4 + size])
        p = 0
        while p + 4 <= len(chunk):
            n, = struct.unpack_from('<I', chunk, p)
            yield (pos - 0x40, p), chunk[p + 4:p + 4 + n].decode('utf-8')
            p += 4 + n
        pos += 4 + size


def keytext_blocks(data):
    """KeyText.data is a run of blocks (u32 length | u32 uncompressed length | zlib stream)
    padded to page boundaries. Find each stream and check it against its header."""
    limit, search = data_limit(data), 0x48
    while True:
        z = data.find(b'\x78', search, limit)
        if z < 0:
            return
        hdr = z - 8
        ok = hdr >= 0x44 and z + 1 < limit and data[z + 1] in (0x01, 0x5e, 0x9c, 0xda)
        if ok:
            size, usize = struct.unpack_from('<II', data, hdr)
            ok = 8 < size and hdr + 4 + size <= limit and usize < 1 << 24
        if ok:
            try:
                raw = zlib.decompress(data[z:hdr + 4 + size])
                ok = len(raw) == usize
            except zlib.error:
                ok = False
        if not ok:
            search = z + 1
            continue
        yield raw
        search = hdr + 4 + size


def read_keys(path):
    """Yield (entry address, key) for every lookup key. Records are
    u32 length | u32 count | count x (u16 length | u32 record offset in chunk |
    u32 chunk offset | u16 flags | UTF-16LE strings, each u16 length-prefixed:
    key, display form, parent headword, anchor)."""
    raw = b''.join(keytext_blocks(path.read_bytes()))
    p = 0
    while p + 4 <= len(raw):
        size, = struct.unpack_from('<I', raw, p)
        rec = raw[p + 4:p + 4 + size]
        p += 4 + size
        if len(rec) < 4:
            continue
        count, = struct.unpack_from('<I', rec, 0)
        q = 4
        for _ in range(count):
            if q + 2 > len(rec):
                break
            n, = struct.unpack_from('<H', rec, q)
            sub = rec[q + 2:q + 2 + n]
            q += 2 + n
            if len(sub) < 10:
                continue
            inner, chunk = struct.unpack_from('<II', sub, 0)
            r, strings = 10, []
            while r + 2 <= len(sub):
                m, = struct.unpack_from('<H', sub, r)
                strings.append(sub[r + 2:r + 2 + m].decode('utf-16le', 'replace'))
                r += 2 + m
            # The key and its display form; phrase keys come wrapped in quotes ('chambres d'hôte')
            for s in strings[:2]:
                s = s.strip()
                if len(s) >= 2 and s[0] in "'‘" and s[-1] in "'’":
                    s = s[1:-1].strip()
                if s:
                    yield (chunk, inner), s


def extract(name, bundle, out):
    ids = {}
    with open(out / f'{name}.xml', 'w', encoding='utf-8') as f:
        f.write('<d:dictionary xmlns="http://www.w3.org/1999/xhtml" '
                'xmlns:d="http://www.apple.com/DTDs/DictionaryService-1.0.rng">\n')
        for addr, xml in read_body(find_resource(bundle, 'Body.data')):
            m = ID_RE.search(xml[:500])
            if m:
                ids[addr] = m.group(1)
            f.write(xml.replace('\n', ' ') + '\n')
        f.write('</d:dictionary>\n')
    nkeys = 0
    keytext = find_resource(bundle, 'KeyText.data')
    if keytext:
        seen = set()
        with open(out / f'{name}.keys.tsv', 'w', encoding='utf-8') as f:
            for addr, key in read_keys(keytext):
                entry_id = ids.get(addr)
                key = re.sub(r'\s+', ' ', key)
                if entry_id and (entry_id, key) not in seen:
                    seen.add((entry_id, key))
                    f.write(f'{entry_id}\t{key}\n')
        nkeys = len(seen)
    return len(ids), nkeys


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('-d', '--dictionary', action='append', default=[], metavar='NAME',
                    help='dictionary to extract (repeatable); default: all')
    ap.add_argument('--out', type=Path, default=Path(__file__).parent / 'output')
    ap.add_argument('--list', action='store_true', help='list installed dictionaries and exit')
    ap.add_argument('--root', action='append', type=Path,
                    help='folder to search for .dictionary bundles (repeatable); default: '
                         'the macOS system dictionaries, /Library/Dictionaries and ~/Library/Dictionaries')
    args = ap.parse_args()
    roots = args.root or [ROOT, Path('/Library/Dictionaries'), Path.home() / 'Library/Dictionaries']
    found = bundles(r for r in roots if Path(r).exists())
    if args.list or not found:
        print('\n'.join(found) if found else 'No dictionaries found. Install them in Dictionary → Settings.')
        return
    missing = [n for n in args.dictionary if n not in found]
    if missing:
        sys.exit(f'Not installed (or misspelled): {", ".join(missing)}. '
                 f'Tick it in Dictionary → Settings, or run with --list to see the names.')
    args.out.mkdir(parents=True, exist_ok=True)
    for name in args.dictionary or found:
        entries, keys = extract(name, found[name], args.out)
        print(f'{name}: {entries:,} entries, {keys:,} lookup keys', flush=True)


if __name__ == '__main__':
    main()
