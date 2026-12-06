#!/usr/bin/env python3
"""Convert extract.py's XML output into a StarDict dictionary (.ifo/.idx/.dict/.syn/.css).

Usage: to_stardict.py INPUT.xml OUTPUT_DIR BASENAME [--bookname NAME] [--ids REGEX]
                      [--pron ipa|respell] [--keep-headword]

--ids keeps only entries whose id matches REGEX, e.g. to split a bilingual dictionary
by direction ('^f_' for French->English, '^e_' for English->French in Apple's French - English).

Writes OUTPUT_DIR/BASENAME/BASENAME.{ifo,idx,dict.dz,syn,css}. For a plain .dict, run
`gzip -dk -S .dz BASENAME.dict.dz`. The HTML uses real <b>/<i>/<div>
tags so it reads well on renderers that ignore CSS (e.g. CrossPoint); the .css file adds
spacing for readers that load it (e.g. KOReader).

If INPUT.keys.tsv exists (written by extract.py), Dictionary.app's own lookup keys
(inflections, conjugations, phrases) are added to the .syn file too.

Each entry starts with its pronunciation and grammar rather than repeating the headword,
which readers already show as the entry's title; a homograph number stays as a superscript.
Pass --keep-headword to keep the headword line as Apple prints it.

Uses only the Python standard library.
"""
import argparse
import html
import itertools
import os
import re
import struct
import tempfile
import unicodedata
import zlib
from datetime import date
from html.parser import HTMLParser
from multiprocessing import Pool
from pathlib import Path
from urllib.parse import unquote

ENTRY_RE = re.compile(r'<d:entry\b[^>]*?id="([^"]*)"[^>]*?d:title="([^"]*)"[^>]*>(.*?)</d:entry>', re.S)
# x-dictionary:r:<id>[:<bundle-id>[:<headword>]]  ->  bword://<headword>
LINK_RE = re.compile(r'href="x-dictionary:r:([^:"]*)(?::[^:"]*)?(?::([^"]*))?"')
# x-dictionary:d:<url-encoded word>[:<bundle-id>] looks the word up directly
DLINK_RE = re.compile(r'href="x-dictionary:d:([^:"]*)(?::[^"]*)?"')
BWORD_RE = re.compile(r'href="bword://([^"]*)"')
# Hebrew points/cantillation and Arabic harakat (incl. dagger alif); letters themselves are untouched
KANA_RE = re.compile('[぀-ヿー]+')
READING = 'reading'  # marks a kana-reading form (vs None = plain form, str = French ending base)
POINTS_RE = re.compile('[֑-ׇֽֿׁׂًׅׄ-ٰٟ]')
# Empty Apple marker tags such as <d:def></d:def>, and any leftover d: attributes/namespaces
DTAG_RE = re.compile(r'</?d:[a-z]+[^>]*>')
DATTR_RE = re.compile(r'\s(?:d:[a-z]+|xmlns(?::d)?)="[^"]*"')
# Attributes nothing downstream uses
JUNK_ATTRS = ('id', 'role', 'dialect', 'media', 'soundfile', 'prlexid', 'lexid', 'manifest', 'hm')

# Element classes -> tag. Matched against the element's class list, first hit wins.
# Monolingual (NOAD, French) and bilingual (Oxford-Hachette) dictionaries use different class names.
DROP = {'syl_txt'}  # the headword again, with syllable dots
# NOAD gives two pronunciations, an IPA one and a US respelling; --pron picks which to keep.
# Where a dictionary has only one (Italian uses respelling only: pe·sa·tù·ra), it always stays.
PRON = {'ipa': ('t_respell', 't_IPA'), 'respell': ('t_IPA', 't_respell')}
BLOCK = {'hg', 'sg', 'se1', 'se2', 'subEntryBlock', 'subEntry', 'etym',
         'hwg', 'gramb', 'semb', 'exg', 'csec',
         'thesBlock', 'synBlock', 'note', 'pronBlock', 'synList', 'antList'}
# ty_label/t_label mark section labels (sense numbers, PHRASES, ANTONYMS, SYNONYME); the same tg_*
# class without them is just punctuation
BOLD = {'hw', 'sn', 'l', 'f', 'v', 'x_xoLblBlk', 'hv', 'cw', 'bold', 'ty_label', 't_label'}
ITALIC = {'pos', 'ex', 'reg', 'ge', 'sj', 'ps', 'tgr', 'gr', 'ind', 'lev', 'fld', 'italic'}

# Alternate forms that get .syn entries pointing at their headword:
# inflections/feminines (inf), variants (v, hv), derivatives and phrases (l, frm)
SYN_CLASSES = ('inf', 'v', 'l', 'hv', 'frm')
# The French dictionary often gives these as endings only ("généreux, euse")
ENDING_CLASSES = {'t_feminineForm', 't_pluralForm'}

# Spacing only: one text size and colour throughout, so the page reads like the rest of the book
CSS = """\
.hg, .hwg { margin-bottom: 0.3em; }
.se1, .gramb { margin-top: 0.5em; }
.se2, .semb { margin-top: 0.25em; }
.msDict { margin-left: 1.2em; }
.se2 > .msDict.t_first { margin-left: 0; }
.semb, .exg { margin-left: 1.2em; }
.subEntryBlock, .etym { margin-top: 0.6em; }
.subEntry { margin-left: 1.2em; margin-top: 0.2em; }
.csec, .note, .synBlock { margin-top: 0.4em; }
.synList, .antList { margin-left: 1.2em; margin-top: 0.15em; }
"""


# ---------------------------------------------------------------------------
# A small element tree on the standard library's HTMLParser (what lxml.html did before)

VOID = {'br', 'img', 'hr', 'wbr', 'meta', 'link', 'input', 'source'}


class El:
    __slots__ = ('tag', 'attrs', 'children', 'parent')

    def __init__(self, tag, attrs, parent=None):
        self.tag, self.attrs, self.children, self.parent = tag, attrs, [], parent

    def get(self, name, default=None):
        return self.attrs.get(name, default)

    def classes(self):
        return set((self.attrs.get('class') or '').split())

    def iter(self):
        yield self
        for c in self.children:
            if isinstance(c, El):
                yield from c.iter()

    def elements(self):
        return [c for c in self.children if isinstance(c, El)]

    def sibling(self, step):
        """The previous (step=-1) or next (step=1) element sibling, skipping text."""
        if self.parent is None:
            return None
        sibs = self.parent.elements()
        i = sibs.index(self) + step
        return sibs[i] if 0 <= i < len(sibs) else None

    def drop_tree(self):
        self.parent.children.remove(self)
        self.parent = None

    def drop_tag(self):
        i = self.parent.children.index(self)
        for c in self.children:
            if isinstance(c, El):
                c.parent = self.parent
        self.parent.children[i:i + 1] = self.children
        self.parent = None

    def attached(self, root):
        el = self
        while el.parent is not None:
            el = el.parent
        return el is root


class TreeBuilder(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = El('div', {})
        self.stack = [self.root]

    def handle_starttag(self, tag, attrs):
        el = El(tag, dict(attrs), self.stack[-1])
        self.stack[-1].children.append(el)
        if tag not in VOID:
            self.stack.append(el)

    def handle_startendtag(self, tag, attrs):
        self.stack[-1].children.append(El(tag, dict(attrs), self.stack[-1]))

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                return

    def handle_data(self, data):
        self.stack[-1].children.append(data)


def parse(fragment):
    t = TreeBuilder()
    t.feed(fragment)
    t.close()
    return t.root


def serialize(node):
    if isinstance(node, str):
        return html.escape(node, quote=False)
    attrs = ''.join(f' {k}="{html.escape(v or "", quote=True)}"' for k, v in node.attrs.items())
    if node.tag in VOID:
        return f'<{node.tag}{attrs}>'
    return f'<{node.tag}{attrs}>' + ''.join(serialize(c) for c in node.children) + f'</{node.tag}>'


def text_content(el):
    return ''.join(c if isinstance(c, str) else text_content(c) for c in el.children)


def find_class(root, cls):
    return [e for e in root.iter() if cls in e.classes()]
# ---------------------------------------------------------------------------


def matter_name(entry_id):
    # Front/back matter (e.g. ref_CountriesOfTheWorld) has no headword; name it from the id
    return re.sub(r'(?<=[a-z])(?=[A-Z])', ' ', entry_id.split('_', 1)[-1])


def has_sibling_class(el, cls):
    parent = el.parent
    return parent is not None and any(cls in s.classes() for s in parent.elements() if s is not el)


def text_of(el):
    return re.sub(r'\s+', ' ', text_content(el)).strip()


def link_target(m, titles):
    entry_id, word = m.groups()
    # Links may point at a sub-sense id like m_en_gbus0000850.004; fall back to the entry id
    word = word or titles.get(entry_id) or titles.get(entry_id.split('.')[0]) or matter_name(entry_id)
    return 'href="bword://%s"' % word


def same_word(a, b):
    # Headwords carry display marks the title lacks: syllable dots, stress marks, Hebrew points,
    # and right-to-left embedding characters (Arabic)
    def norm(s):
        s = re.sub('[‎‏‪-‮⁦-⁩]', '', s)
        s = s.strip().strip(',;:').strip()  # "abîme, " before an alternate spelling
        s = POINTS_RE.sub('', re.sub(r'[\s·ˈˌ‧]+|\d+$', '', s))
        return fold(s)
    return norm(a) == norm(b)


def first_text(el):
    """The first non-blank text node under el, with the element holding it."""
    for c in el.children:
        if isinstance(c, str):
            if c.strip():
                return el, c
        elif c.tag != 'sup':  # a homograph number sits before the rest of the line
            found = first_text(c)
            if found:
                return found
    return None


def strip_headword(root, title):
    """Drop the headword from the entry's first line (readers show it as the title already),
    keeping what follows it there: pronunciation, plural, variant spellings. A homograph number
    (être 1, être 2) is kept as a superscript; the line goes if nothing else is on it.
    Other headwords on the line (alternate spellings, a Japanese kana reading) stay."""
    header = next((e for e in root.iter() if e.classes() & {'hg', 'hwg'}), None)
    if header is None:
        return
    for hw in [e for e in header.iter() if 'hw' in e.classes()]:
        nums = [e for e in hw.iter() if 'ty_hom' in e.classes()]
        word = text_of(hw)[:len(text_of(hw)) - len(''.join(text_of(n) for n in nums))]
        if not hw.attached(root) or not same_word(word, title):
            continue
        # Endings after the headword attach to it, so it has to stay: a stem divider
        # (неужи́вчивост|ь и) or a declension like "Lụftbefeuchter -s, -"
        line = text_of(header)
        after = line[line.find(text_of(hw)) + len(text_of(hw)):].lstrip(' ,;')
        if '|' in word or after.startswith(('-', '‑', '–')):
            continue
        keep = []
        for num in [e for e in hw.iter() if 'ty_hom' in e.classes() and text_of(e)]:
            sup = El('sup', {}, hw.parent)
            sup.children = [text_of(num)]
            keep += [sup, ' ']
        i = hw.parent.children.index(hw)
        hw.parent.children[i:i + 1] = keep
    # The ", " that joined the headword to what followed it (cheval, chevaux). Repeated, since
    # removing an alternate spelling identical to the headword exposes the next one's comma.
    while True:
        found = first_text(header)
        if not (found and found[1].strip()[:1] in (',', ';')):
            break
        holder, text = found
        rest = text.strip()[1:].strip()
        if rest:
            holder.children[holder.children.index(text)] = rest + ' '
        else:
            holder.children.remove(text)
            # remove the now-empty punctuation span(s) around it
            while holder is not header and holder.parent is not None and not text_of(holder):
                parent = holder.parent
                holder.drop_tree()
                holder = parent
    if not text_of(header):
        header.drop_tree()


def convert(body, titles, pron='ipa', keep_headword=False, title=''):
    """Return (html, alternate_forms) for one entry body. titles maps entry id -> headword."""
    body = LINK_RE.sub(lambda m: link_target(m, titles), body)
    body = DLINK_RE.sub(lambda m: 'href="bword://%s"' % html.escape(unquote(m.group(1)), quote=True), body)
    body = DATTR_RE.sub('', DTAG_RE.sub('', body))
    drop_pron, keep_pron = PRON[pron]

    root = parse(body)
    forms = []
    for el in list(root.iter())[1:]:
        if not el.attached(root):
            continue  # inside something already dropped
        for a in JUNK_ATTRS:
            el.attrs.pop(a, None)
        classes = el.classes()
        # Traditional Chinese puts a linked Zhuyin reading over each headword character (ruby).
        # The links search by pronunciation, which StarDict can't do, and flattened inline they
        # jumble the headword (女ㄋㄩˇ壻ㄒㄩˋ); the full reading is shown separately anyway.
        if el.tag == 'rt' and any(c.tag == 'a' and c.get('type') == 'bopomofo' for c in el.elements()):
            el.drop_tree()
            continue
        if el.tag == 'a' and el.get('type') == 'bopomofo':
            el.drop_tag()
            continue
        # Extra lookup terms added by prep_apple_dictionary.py: index them, don't display them
        if 'alias' in classes:
            forms.append((text_of(el), None))
            el.drop_tree()
            continue
        if classes & DROP or (drop_pron in classes and has_sibling_class(el, keep_pron)):
            el.drop_tree()
            continue
        # "-en, er": once one form in a group is a hyphenated ending, the rest are endings too
        ending_group = 'inf' in classes and any(
            text_of(s).startswith('-') for s in el.parent.elements() if 'inf' in s.classes())
        # Japanese headwords are kanji (麻疹) with the kana reading (はしか) only in the hw element;
        # books often write the word in kana, so index the reading too
        if 'hw' in classes and KANA_RE.fullmatch(text_of(el).replace(' ', '')):
            forms.append((text_of(el).replace(' ', ''), READING))
        if classes & set(SYN_CLASSES) and not ending_group:
            # Endings attach to the displayed headword, which can differ from the title
            # ("adjectif ou adjectival, ale, aux" is titled "adjectif")
            base = None
            if classes & ENDING_CLASSES:
                header = find_class(root, 'hg')
                heads = [e for e in header[0].iter() if {'hw', 'v'} & e.classes()] if header else []
                base = re.sub(r'\s*\d+$', '', text_of(heads[-1])) if heads else ''
            forms.append((text_of(el), base))
        # Only the unnumbered-first sense of a numbered group stays inline, after its number.
        # A bilingual translation group that follows example lines starts its own line too.
        prev = el.sibling(-1)
        after_block = prev is not None and prev.tag == 'div'
        if (classes & BLOCK or ('msDict' in classes and 't_first' not in classes)
                or (classes & {'trgg', 'trg'} and after_block)):
            el.tag = 'div'
        elif classes & BOLD or {'syn', 't_core'} <= classes:  # thesaurus: the sense's core synonym
            el.tag = 'b'
        elif classes & ITALIC:
            el.tag = 'i'
        # Adjacent labels with no separator ("finances" "informatique") rely on Apple's CSS for
        # spacing; give them a real space so they don't run together
        sibs = el.parent.children
        i = sibs.index(el)
        nxt = sibs[i + 1] if i + 1 < len(sibs) else None
        if (el.tag in ('i', 'b') and isinstance(nxt, El)
                and nxt.get('class') == el.get('class')):
            sibs.insert(i + 1, ' ')

    if not keep_headword:
        strip_headword(root, title)
    out = ''.join(serialize(c) for c in root.children)
    # Link targets may arrive percent-encoded (accélérer -> acc%C3%A9l%C3%A9rer); readers look up
    # bword targets literally, so decode them
    out = BWORD_RE.sub(lambda m: 'href="bword://%s"' % unquote(m.group(1)).replace('"', '&quot;'), out)
    return out, forms


def write_dictzip(path, src, chunk_len=58315):
    """Compress the file src into a dictzip file: gzip with independently-inflatable chunks and
    an 'RA' header listing their compressed sizes, so readers can seek without decompressing it
    all. Streams through a temporary file, so memory use stays small for any dictionary."""
    total = os.path.getsize(src)
    comp = zlib.compressobj(9, zlib.DEFLATED, -zlib.MAX_WBITS)
    sizes, crc = [], 0
    with open(src, 'rb') as fin, tempfile.TemporaryFile() as body:
        while True:
            chunk = fin.read(chunk_len)
            if not chunk:
                break
            crc = zlib.crc32(chunk, crc)
            block = comp.compress(chunk) + comp.flush(zlib.Z_FULL_FLUSH)
            sizes.append(len(block))
            body.write(block)
        tail = comp.flush(zlib.Z_FINISH)
        extra = b'RA' + struct.pack('<HHHH', 6 + 2 * len(sizes), 1, chunk_len, len(sizes))
        extra += struct.pack('<%dH' % len(sizes), *sizes)
        body.seek(0)
        with open(path, 'wb') as f:
            # magic, CM=deflate, FLG=FEXTRA, MTIME=0, XFL=2 (max compression), OS=3 (Unix)
            f.write(b'\x1f\x8b\x08\x04' + struct.pack('<I', 0) + b'\x02\x03')
            f.write(struct.pack('<H', len(extra)) + extra)
            while True:
                b = body.read(1 << 20)
                if not b:
                    break
                f.write(b)
            f.write(tail)
            f.write(struct.pack('<II', crc & 0xFFFFFFFF, total & 0xFFFFFFFF))


_WORKER = {}


def _init_worker(titles, pron, keep_headword):
    _WORKER.update(titles=titles, pron=pron, keep_headword=keep_headword)


def _convert_one(item):
    entry_id, body = item
    w = _WORKER
    out, forms = convert(body, w['titles'], w['pron'], w['keep_headword'], w['titles'][entry_id])
    # Kept as UTF-8 bytes: far smaller than a Python string for non-Latin text
    return entry_id, out.encode('utf-8'), forms


def iter_entries(path):
    """Yield (id, title, body) for each <d:entry>, reading the file a line at a time so even
    the largest dictionaries (Duden's XML is close to 1 GB) never sit in memory whole."""
    buf = []
    with open(path, encoding='utf-8') as f:
        for line in f:
            buf.append(line)
            if '</d:entry>' in line:
                yield from ENTRY_RE.findall(''.join(buf))
                buf = []
    if buf:
        yield from ENTRY_RE.findall(''.join(buf))


def sort_key(word):
    # StarDict's ordering: g_ascii_strcasecmp, then strcmp, on UTF-8 bytes
    b = word.encode('utf-8')
    return (b.lower(), b)


def fold(s):
    return ''.join(c for c in unicodedata.normalize('NFD', s) if not unicodedata.combining(c)).lower()


def expand_ending(headword, form):
    """Turn a French dictionary ending into full words: généreux + "euse" -> généreuse,
    cheval + "als ou aux" -> chevals, chevaux. The ending replaces the headword from the last
    occurrence (ignoring accents) of its first letter; anything that looks like a full word is kept."""
    out = []
    for f in re.split(r'\s+ou\s+|,\s*', form):
        f = f.strip(' .;:()')
        if not f:
            continue
        i = fold(headword).rfind(fold(f[0]))
        # Full words start like the headword and are about as long (belle/beau, chevaux/cheval);
        # endings can share the start too (anglican + "ane", défendeur + "deresse") but are shorter
        full = fold(f[:2]) == fold(headword[:2]) and len(f) >= len(headword) - 1
        if i <= 0 and ' ' in headword and ' ' not in f and not full:
            # Multi-word headword whose last word changes: self-made man + "woman"
            out.append(headword.rsplit(' ', 1)[0] + ' ' + f)
        elif i <= 0 and not full and len(f) <= 3:
            continue  # an ending that can't be attached ("aux") isn't a word on its own
        elif full or ' ' in f or i <= 0:
            out.append(f)
        else:
            out.append(headword[:i] + f)
    return out


def clean_form(form):
    # Russian dictionaries mark stress with combining accents (обда́м); books don't, so strip them
    form = form.replace('́', '').replace('̀', '').strip(' ,;:.()')
    # Skip fragments like "going on for —", empty labels, bare symbols, and hyphenated endings
    # ("-t, -e" in Danish, "-uvši" in Croatian) whose attachment rules differ per language
    if not form or '—' in form or '/' in form or form.startswith('-') or not any(c.isalpha() for c in form):
        return None
    # Phrase fragments ("ce…") and headword placeholders ("i ~", "a ~") aren't lookup-able words
    if '…' in form or '~' in form or '―' in form:  # ― is the Japanese headword placeholder
        return None
    return form


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('input', type=Path)
    ap.add_argument('outdir', type=Path)
    ap.add_argument('basename')
    ap.add_argument('--bookname', help='display name (default: input file name)')
    ap.add_argument('--ids', help='only keep entries whose id matches this regex')
    ap.add_argument('--unmark', default='',
                    help='combining marks used only as pronunciation hints in headwords (e.g. stress '
                         'accents); every headword and form is also indexed without them')
    ap.add_argument('--pron', choices=sorted(PRON), default='ipa',
                    help='which pronunciation to keep where an entry gives both IPA and a US respelling '
                         '(NOAD); default ipa')
    ap.add_argument('--jobs', type=int, default=os.cpu_count() or 1,
                    help='entries are converted in parallel on this many processes (default: all cores)')
    ap.add_argument('--keep-headword', action='store_true',
                    help="keep the headword at the top of each entry (readers already show it as the title)")
    args = ap.parse_args()
    bookname = args.bookname or args.input.stem
    outdir = args.outdir / args.basename
    outdir.mkdir(parents=True, exist_ok=True)
    base = outdir / args.basename
    keep = re.compile(args.ids) if args.ids else None

    # Built from every entry, so links still resolve when --ids keeps only part of the file
    titles = {entry_id: html.unescape(title).strip() or matter_name(entry_id)
              for entry_id, title, _ in iter_entries(args.input)}
    # Dictionary.app's own lookup keys from extract.py: entry id -> keys
    keys = {}
    keyfile = args.input.with_suffix('.keys.tsv')
    if keyfile.exists():
        for line in keyfile.read_text(encoding='utf-8').splitlines():
            entry_id, _, key = line.partition('\t')
            keys.setdefault(entry_id, []).append(key)

    entries = []
    wanted = ((entry_id, body) for entry_id, _, body in iter_entries(args.input)
              if not keep or keep.search(entry_id))
    # In batches: Pool.imap would read the whole file ahead into memory
    with Pool(max(1, args.jobs), _init_worker, (titles, args.pron, args.keep_headword)) as pool:
        while True:
            batch = list(itertools.islice(wanted, 10000))
            if not batch:
                break
            for entry_id, data, forms in pool.imap(_convert_one, batch, chunksize=100):
                entries.append((titles[entry_id], data, forms, keys.pop(entry_id, [])))
            print(f'  converted {len(entries):,} entries...', flush=True)
    print(f'Parsed {len(entries):,} entries')

    entries.sort(key=lambda e: sort_key(e[0]))

    idx = bytearray()
    offset = 0
    first_index = {}
    with tempfile.NamedTemporaryFile(delete=False) as plain:
        for i, (word, data, _, _) in enumerate(entries):
            idx += word.encode('utf-8') + b'\0' + struct.pack('>II', offset, len(data))
            plain.write(data)
            offset += len(data)
            first_index.setdefault(word, i)
            entries[i] = (word, None) + entries[i][2:]  # the HTML is on disk now
    try:
        write_dictzip(f'{base}.dict.dz', plain.name)
    finally:
        os.remove(plain.name)
    Path(f'{base}.idx').write_bytes(idx)

    syns = {}
    readings = set()
    looked_up = set()
    for i, (word, _, forms, entry_keys) in enumerate(entries):
        expanded = [f for text, base in forms if base is not READING
                    for f in (expand_ending(base or word, text) if base is not None else [text])]
        for form in filter(None, map(clean_form, expanded)):
            # A form that is already a headword is found directly; first entry wins otherwise
            if form not in first_index and form not in syns:
                syns[form] = first_index[word]
        # Kana readings are shared by many words (はし: 橋, 箸, 端), so each points at every entry
        readings |= {(text, i) for text, base in forms if base is READING and text not in first_index}
        # Dictionary.app's lookup keys (went -> go, suis -> suivre and être): each points at the
        # entry Apple opens for it, so a key shared by several entries points at all of them
        looked_up |= {(k, i) for k in filter(None, map(clean_form, entry_keys)) if k not in first_index}
    # Hebrew and Arabic dictionaries write vowel points (גְּלוּיָה); books mostly don't (גלויה),
    # so also index every headword and form without them. Unpointed spellings are ambiguous
    # (שלום: שָׁלוֹם peace, שִׁלּוּם payment), so one may point at several entries; StarDict allows
    # repeated .syn words and readers list every match.
    pairs = set(syns.items()) | readings | looked_up
    for form, i in [(e[0], i) for i, e in enumerate(entries)] + list(syns.items()):
        bare = POINTS_RE.sub('', form)
        if args.unmark:
            # Stress hints like "abstráctor" (English→Korean) or "Ạnschluss" (PONS German)
            bare = unicodedata.normalize('NFC', ''.join(
                c for c in unicodedata.normalize('NFD', bare) if c not in args.unmark))
        if bare != form and bare not in first_index:
            pairs.add((bare, i))
    syn = bytearray()
    for form, i in sorted(pairs, key=lambda p: (sort_key(p[0]), p[1])):
        syn += form.encode('utf-8') + b'\0' + struct.pack('>I', i)
    Path(f'{base}.syn').write_bytes(syn)

    ifo = (
        "StarDict's dict ifo file\n"
        'version=2.4.2\n'
        f'bookname={bookname}\n'
        f'wordcount={len(entries)}\n'
        f'synwordcount={len(pairs)}\n'
        f'idxfilesize={len(idx)}\n'
        'sametypesequence=h\n'
        f'date={date.today().isoformat()}\n'
        'description=Converted from macOS Dictionary.app with apple-dictionaries-to-stardict\n'
    )
    Path(f'{base}.ifo').write_text(ifo, encoding='utf-8')
    Path(f'{base}.css').write_text(CSS, encoding='utf-8')
    print(f'Wrote {outdir}/: {len(entries):,} entries, {len(pairs):,} synonyms, '
          f'{offset / 1e6:.1f} MB of definitions')


if __name__ == '__main__':
    main()
