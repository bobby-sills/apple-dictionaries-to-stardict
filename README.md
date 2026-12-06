# Apple Dictionaries → StarDict

Convert the dictionaries that ship with macOS (Dictionary.app) into
[StarDict](https://stardict-4.sourceforge.net/StarDictFileFormat) format for e-readers such as
[KOReader](https://koreader.rocks/) and [CrossPoint](https://github.com/crosspoint-reader/crosspoint-reader).

It reads Apple's dictionary files directly and needs nothing but Python: no packages to install.

This repo contains only the conversion scripts. **No dictionary content is included.** The
dictionaries are licensed to you through macOS by their publishers (Oxford University Press,
Duden, PONS, Larousse and others), so convert your own copies for personal use and don't
redistribute the output.

## What you get

Each dictionary becomes a folder of standard StarDict files:

| File | Contents |
|---|---|
| `NAME.ifo` | Metadata (display name, counts) |
| `NAME.idx` | Sorted headword index |
| `NAME.dict.dz` | Definitions as HTML, dictzip-compressed |
| `NAME.syn` | Alternate forms that lead to a headword (see below) |
| `NAME.css` | Spacing for readers that load it (KOReader) |

`build_all.py` covers 76 of the 78 dictionaries Apple offers for macOS 15 (not TTY Abbreviations
or Cantonese - English). Bilingual dictionaries are split into one dictionary per direction
(e.g. `ES-EN` Spanish → English and `EN-ES` English → Spanish), giving 117 StarDict dictionaries
in total.

What the converter does beyond a straight dump:

- **Readable without CSS.** Senses, examples and sections get real `<div>`, `<b>` and `<i>`
  tags, so entries are laid out properly on readers that ignore CSS (CrossPoint). The `.css`
  file only adds spacing, so text stays one size throughout.
- **No repeated headword.** Readers already show the word as the entry's title, so each entry
  starts with its pronunciation and grammar instead (*cheval* opens on "chevaux"). Homograph
  numbers stay as superscripts (*être*¹ the verb, *être*² the noun). Headwords that endings
  attach to (Russian *неужи́вчивост|ь и*, German *Lụftbefeuchter -s, -*) are kept.
- **Word forms in `.syn`.** Looking up an inflected or variant form finds the entry:
  *mice → mouse*, *went → go*, *chevaux → cheval*, *généreuse → généreux* (French endings like
  "généreux, *euse*" are expanded to full words). Every lookup key Dictionary.app itself uses
  is included too, which covers full verb conjugations: *allé → aller*, *suis → suivre, être*.
- **Lookups match how words are printed in books:**
  - Hebrew and Arabic: headwords are written with vowel points that ordinary text omits, so
    unpointed spellings are indexed too. Ambiguous ones point at every match.
  - Japanese: kana readings lead to kanji headwords (はし → 橋, 箸, 端 …).
  - Russian: stress marks are stripped from word forms.
  - PONS German and English→Korean: stress hints on headwords (*Ạnschluss*, *abstráctor*) are
    indexed without them.
- **Working cross-references.** Apple's `x-dictionary:` links become StarDict `bword://` links.

## Requirements

- macOS with the dictionaries you want installed: open **Dictionary**, go to
  **Dictionary → Settings**, and tick them.
- Python 3.8 or later. The `python3` that comes with Xcode's command line tools works; nothing
  else needs installing.

## Setup

```sh
git clone https://github.com/bobby-sills/apple-dictionaries-to-stardict.git
cd apple-dictionaries-to-stardict
```

## Quick start

Most people only want an English dictionary, plus maybe a thesaurus or one other language.
Each recipe is two commands: extract with `extract.py`, then convert with `build_all.py`. The
result is a folder in `stardict/` to copy to your reader (see
[Installing on a reader](#installing-on-a-reader)).

### American English dictionary

```sh
python3 extract.py -d "New Oxford American Dictionary"
python3 build_all.py NOAD
```

→ `stardict/NOAD/`. Takes under a minute.

### British English dictionary

```sh
python3 extract.py -d "Oxford Dictionary of English"
python3 build_all.py ODE
```

→ `stardict/ODE/`

### Add a thesaurus

The two thesauri are the same book in American and British spelling, so pick one:

```sh
# American spelling (color, analyze)
python3 extract.py -d "Oxford American Writer's Thesaurus"
python3 build_all.py OAWT

# British spelling (colour, analyse)
python3 extract.py -d "Oxford Thesaurus of English"
python3 build_all.py OTE
```

### All four English dictionaries at once

```sh
python3 extract.py -d "New Oxford American Dictionary" -d "Oxford Dictionary of English" \
    -d "Oxford American Writer's Thesaurus" -d "Oxford Thesaurus of English"
python3 build_all.py NOAD ODE OAWT OTE
```

### Add another language

Bilingual dictionaries become two StarDict dictionaries, one per direction. For example, Spanish:

```sh
python3 extract.py -d "Spanish - English"
python3 build_all.py ES-EN EN-ES     # Spanish → English and English → Spanish
```

For definitions written in the language itself (a Spanish dictionary in Spanish), add the
single-language dictionary:

```sh
python3 extract.py -d "Spanish"
python3 build_all.py ES
```

Common languages:

| Language | Extract with `-d` | Build names |
|---|---|---|
| Spanish | `"Spanish - English"`, `"Spanish"` | `ES-EN EN-ES`, `ES` |
| French | `"French - English"`, `"French"` | `FR-EN EN-FR`, `FR` |
| German | `"German - English"`, `"Duden Dictionary Data Set I"` | `DE-EN EN-DE`, `DE` |
| Italian | `"Italian - English"`, `"Italian"` | `IT-EN EN-IT`, `IT` |
| Portuguese | `"Portuguese - English"`, `"Portuguese"` | `PT-EN EN-PT`, `PT` |
| Japanese | `"Sanseido The WISDOM English-Japanese Japanese-English Dictionary"`, `"Sanseido Super Daijirin"` | `JA-EN EN-JA`, `JA` |
| Chinese (Simplified) | `"Simplified Chinese - English"`, `"The Standard Dictionary of Contemporary Chinese"` | `ZHS-EN EN-ZHS`, `ZHS` |

Every other language follows the same pattern. The full list of build names, with the matching
dictionary names, is in `build_all.py`.

> **"Not installed (or misspelled)"** means the dictionary isn't installed or the name is
> misspelled. `python3 extract.py --list` shows every installed name. Tick missing ones in
> **Dictionary → Settings** and run the command again.

### Copy to your reader

Volume names vary by device. Check yours under `/Volumes/`.

```sh
# KOReader on a Kobo
cp -R stardict/NOAD /Volumes/KOBOeReader/.adds/koreader/data/dict/

# CrossPoint (SD card)
cp -R stardict/NOAD "/Volumes/YOUR_SD_CARD/dictionaries/"
```

## Usage

The full reference for each step.

### 1. Extract the dictionaries to XML

`extract.py` reads each dictionary bundle and writes two files per dictionary to `output/`:

- `NAME.xml`: every entry, from the bundle's `Body.data`
- `NAME.keys.tsv`: every lookup key Dictionary.app searches (inflections, conjugations,
  phrases), from `KeyText.data`

```sh
# See which dictionaries are installed
python3 extract.py --list

# Extract specific ones (repeat -d), or omit -d to extract everything
python3 extract.py -d "New Oxford American Dictionary" -d "French - English"
```

Extracting everything takes a few minutes and several GB of disk space.

The **Apple Dictionary** (Apple product terms) has no `Body.data`. Prepare it separately:

```sh
python3 prep_apple_dictionary.py
```

### 2. Convert to StarDict

Build every dictionary listed in `build_all.py` (about 40 minutes for all 117):

```sh
python3 build_all.py
```

Or only the ones you want, by the folder names listed in `build_all.py`:

```sh
python3 build_all.py NOAD FR-EN EN-FR
```

Results go to `stardict/<NAME>/`. `build_all.py` reports an error for any dictionary whose
XML hasn't been extracted.

To convert a single file by hand:

```sh
python3 to_stardict.py "output/French - English.xml" stardict FR-EN \
    --bookname "French → English" --ids '^f_'
```

| Option | Purpose |
|---|---|
| `--bookname` | Name shown in the reader |
| `--ids REGEX` | Keep only entries whose id matches, used to split bilingual dictionaries by direction. In Apple's files the letter before `_` is the source language (`e_` = English). |
| `--unmark CHARS` | Combining marks that are only pronunciation hints in headwords; headwords are also indexed without them |
| `--pron ipa\|respell` | Where an entry gives both IPA and a US respelling (NOAD), which to keep. Default `ipa`; `build_all.py` uses `respell` for NOAD, as Dictionary.app does |
| `--keep-headword` | Keep the headword at the top of each entry |

### 3. Check the output (optional)

```sh
python3 check_stardict.py              # every dictionary
python3 check_stardict.py stardict FR  # just one
```

This verifies file integrity and link resolution, reports layout coverage and suspicious word
forms, and prints a sample entry.

## Installing on a reader

Copy the dictionary folders you want:

- **KOReader:** into `koreader/data/dict/` (on Kobo: `.adds/koreader/data/dict/`). KOReader
  picks up `NAME.css` automatically.
- **CrossPoint (1.6 or later):** into `/dictionaries/` on the SD card, then choose one under
  **Settings → Reader → Dictionary**. Version 1.5 doesn't support HTML definitions or `.syn` files.

## Known limitations

- **Very long entries on CrossPoint.** CrossPoint shows entries it can't lay out in memory as
  plain text. That's about 5% of Duden entries and a few hundred in the large English↔X
  dictionaries. If you get "Not enough memory" errors, decompress the definitions:
  `gzip -dk -S .dz NAME.dict.dz`.
- **Few inflected forms for some languages.** The Finnish, Hungarian, Swedish, Norwegian and
  Slovak → English dictionaries list few inflections, so inflected words from those languages
  often won't be found. Look up the base form instead.
- **Chinese, Japanese and Thai** need a reader that can find word boundaries in text without
  spaces. KOReader can for some of these languages.
- **Right-to-left scripts** (Arabic, Hebrew, Urdu) may not display correctly on every reader.
- **A few stray word forms.** A handful per dictionary, e.g. grammar labels like "irr", are
  indexed as words. Stricter filtering would also drop real short words.

## How it works

- `extract.py`: reads Apple's binary format. `Body.data` is a run of zlib-compressed chunks of
  length-prefixed XML records. `KeyText.data` is a similar run of compressed blocks whose records
  hold UTF-16 lookup keys, each with the address (chunk offset, record offset) of the entry it
  opens.
- `build_all.py`: the list of dictionaries, with display names, direction splits and unmark
  settings. It runs `to_stardict.py` for each.
- `to_stardict.py`: parses entries with Python's built-in HTML parser, maps Apple's CSS classes
  to block, bold and italic tags, rewrites links, drops the repeated headword, collects word
  forms, and writes the `.ifo`, `.idx`, `.syn` and `.css` files plus a dictzip `.dict.dz`
  (written directly, so `dictzip` isn't required).
- `prep_apple_dictionary.py`: reshapes the Apple Dictionary's bundled source XML into
  `extract.py`'s format.
- `check_stardict.py`: validates the output.

## License

The scripts are under the [MIT License](LICENSE). The license covers this code only, not the
dictionaries it converts, which remain their publishers' copyrighted works.

Credit to Joseph Gentle's
[write-up on the Apple dictionary format](https://josephg.com/blog/reverse-engineering-apple-dictionaries),
and to [apple-peeler](https://pypi.org/project/apple-peeler/), which earlier versions used for
extraction.
