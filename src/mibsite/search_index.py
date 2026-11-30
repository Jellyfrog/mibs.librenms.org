"""Range-read static search index (format v5).

Layout under data/search/:
  manifest.json  {"v":5, "dirs":[...], "vendors":[...], "modules":[[name, dirIdx, vendorIdx]],
                  "n": root of the name index, "o": the OIDs, "a": the substrings, "w": the full text,
                  "t": the object table  -- each {"r": front-coded first key of each directory page,
                                                  "p": [offset, length, ...] of each page in the file},
                  "aw": the substring key's window, "idw": the table key's padding,
                  "stop": [words too common to index],
                  "e": {enterprise number: index into "vendors"}, "ent": enterprises OID,
                  "root": root dir,
                  "oids": [roots a pasted fragment is completed against],
                  "mr": front-coded root OID of each module, in the order of "modules"}
  <x>.bin        one file per index: every block, then every directory page, each gzipped on its own.
                 A page's line is  offset TAB length TAB <shared> <rest of the block's first key>.
    n.bin  name block:      <shared> <rest of name> TAB oid-or-empty TAB modIdx[,modIdx...]
    o.bin  OID block:       <shared> <rest of OID>  TAB name         TAB modIdx[,modIdx...]
    a.bin  substring block: <shared> <rest of key>  TAB gaps between the ids whose name holds it
    w.bin  full-text block: <shared> <rest of word> TAB gaps between the ids whose text uses it
    t.bin  object table, in id order, one line each: name TAB oid TAB modIdx

Every key is sorted once and the run is cut into blocks of at most BLOCK_BYTES. A query binary-searches the
root the manifest carries, reads the one directory page that can hold its key, and from that page reads the
block -- or, for a prefix that runs through several, reads them in one range.

The previous format sharded by prefix: a shard held every key starting with P and split when its file grew
past the budget, emitting one child per next character or arc however small it was. That left 32,537 files
whose median OID shard was 42 bytes, and the manifest had to name every one: 188 KB of shard prefixes
downloaded before the first result. The same rows pack into 1,538 blocks with a 216 KB manifest, and take
17 MB less room, because a line front-codes against the line before it rather than against one prefix
shared by a whole shard.

OIDs are stored in string order, not arc order. A query matches an OID that starts with it, so that a
half-typed arc still finds its branch (1.3.6.1.4.1.441 reaches 4413), and only string order makes those
matches contiguous. It also orders a descendant before a look-alike, since "." sorts before every digit:
1.3.6.1.4.1.9.1 comes before 1.3.6.1.4.1.97, so a query for Cisco is answered out of Cisco. Arc order is
restored in the browser, which sorts results for display.

"mr" answers "which MIBs live under this OID" exactly and at once, which the blocks cannot for a branch
whose subtree outruns what one search may read, and "what is this MIB rooted at" for a MIB that merely
declares an object under the query -- which is every MIB a query for a leaf OID finds.

Two things in the OID index keep a search honest about what it found. A name is prefixed with "-" when the
object cannot carry an instance, so a query below it is reported as an unregistered subtree rather than as
an instance of it: 1.3.6.1.4.1.2136.2 is not `enterprises.2136.2`. And the module indexes on a row are
ordered best first, so the OID that twenty MIBs re-declare is credited to the one people mean.
"""
from __future__ import annotations

import gzip
import json
import re
from array import array
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator
from pathlib import Path

from .model import ROOT_DIR, Module, Obj
from .vendors import ENTERPRISES_OID, KNOWN_ROOTS, credit_key, enterprise_number, module_root_oid


# A block is one fetch, so its size is what a query pays. 50 KB was the size when the manifest held one
# flat directory entry per block and every visitor downloaded all of them: the block had to be big to keep
# that list short. Measured on the real corpus, the substring index then fetched 20,470 gzipped bytes to
# use 68 of them -- the row for the key -- and the five directories came to 98 KB gzipped before a key was
# pressed. A directory in two levels unties the two: the manifest holds one key per page, a page is read
# from the file like any other chunk and only when a query needs it, and a block can be small.
BLOCK_BYTES = 4_000
PAGE_BLOCKS = 64  # blocks one directory page covers
ID_DIGITS = 9     # width of a zero-padded object-table row number
# The object table is read by position, not scanned by prefix, so a block only has to hold the rows one
# query resolves: 40 ids, a median of one block apart.
TABLE_BYTES = 4_000

# Prefix search finds ifInOctets from "ifin"; it cannot find it from "octets", which is what people type when
# they remember the counter and not the MIB. So a name is filed under every fragment of it as well.
#
# Every fragment, not every fragment that starts a word. This index used to hold the suffixes beginning at
# the last two camelCase boundaries -- cpqDaPhyDrvStatus under "drvstatus" and "status" -- on the reasoning
# that a mid-word fragment is a query nobody types. People do type them: they paste what is on the screen in
# front of them, and "qDaP" or "trolLast" found nothing.
#
# What makes all 20.9 million positions affordable is that a row stopped carrying the answer. A boundary row
# held the fragment and the name before it, so a hit needed no second lookup; that is 54 MB for 1.7 million
# keys and would be 619 MB for 19 million. Here a key is a fixed-length window of the fragment and the row
# is the ids of the objects whose name has it, gap-encoded -- the same shape the full text stores a word in,
# resolved through the same object table. 2.6 million keys in 88 MB, and the block directory every visitor
# downloads shrinks from 23 KB to 15 KB, because short windows front-code better than long suffixes.
#
# The window is what a query is answered from. Anything shorter matches a run of keys: measured over the
# corpus a three-character fragment spans two blocks and at worst eleven, four characters one and at worst
# eight, and five or more almost always one. Anything longer is cut into windows that must all match, which
# is a filter and not a proof, so a resolved name is checked for the whole fragment before it is shown.
SUBSTR_WINDOW = 8   # how much of a fragment a key holds
MIN_SUBSTR = 3      # shorter than this a fragment matches too much to be worth the fetch; the browser
                    # will not ask for less either (search.js MIN_SUBSTRING), and the two must agree
SUBSTR_POSTINGS = 8_000  # as for the full text: the ids kept are the most looked-up objects


def shared_prefix(a: str, b: str) -> int:
    k = 0
    while k < min(len(a), len(b)) and a[k] == b[k]:
        k += 1
    return k


def block_line(key: str, prev: str, payload: str) -> str:
    """A row, with its key given as what it shares with the key before it plus the rest."""
    k = shared_prefix(key, prev)
    return f"{k} {key[k:]}\t{payload}\n"


def pack_blocks(rows: list[tuple[str, str, str]], max_bytes: int = BLOCK_BYTES) -> list[list[tuple[str, str, str]]]:
    """Cut sorted (search key, stored key, payload) rows into blocks of at most max_bytes once encoded.

    A row too long for the budget gets a block of its own rather than being dropped.
    """
    out: list[list[tuple[str, str, str]]] = []
    cur: list[tuple[str, str, str]] = []
    size, prev = 0, ""
    for row in rows:
        n = len(block_line(row[1], prev, row[2]).encode())
        if cur and size + n > max_bytes:
            out.append(cur)
            cur, size, prev = [], 0, ""
            n = len(block_line(row[1], prev, row[2]).encode())
        cur.append(row)
        size += n
        prev = row[1]
    if cur:
        out.append(cur)
    return out


def encode_block(rows: list[tuple[str, str, str]]) -> str:
    out, prev = [], ""
    for _, key, payload in rows:
        out.append(block_line(key, prev, payload))
        prev = key
    return "".join(out)


def front_code(items: list[str]) -> str:
    out, prev = [], ""
    for s in items:
        k = 0
        while k < min(len(s), len(prev)) and s[k] == prev[k]:
            k += 1
        out.append(f"{k} {s[k:]}")
        prev = s
    return "\n".join(out)


# Kinds of object an instance OID can be built on: a scalar takes .0, a table column takes a row index.
# A node, table, row, notification or group is a branch or paperwork — nothing is ever read at an OID below
# it, so arcs below one mean an unregistered subtree, not an instance.
INSTANCE_KINDS = frozenset({"scalar", "column"})
NO_INSTANCE = "-"  # marks such a name in the OID index


def oid_name(name: str, kind: str) -> str:
    return name if kind in INSTANCE_KINDS else NO_INSTANCE + name


def bare_name(marked: str) -> str:
    """The name without its marker. Rows are ordered by this, not by the stored name: "-" sorts before every
    letter, so ordering by the marked name would put a marked row first at every OID two MIBs disagree
    about, and the browser credits the first row."""
    return marked[1:] if marked.startswith(NO_INSTANCE) else marked


def substring_keys(name: str, window: int = SUBSTR_WINDOW, minimum: int = MIN_SUBSTR) -> set[str]:
    """The key of every fragment of `name`: at each position, the next `window` characters, lowercased.

    A set, because a name can hold the same window twice and one object is one posting either way. The last
    key is the final `minimum` characters, so every fragment a query may hold begins some key.
    """
    low = name.lower()
    return {low[p:p + window] for p in range(max(0, len(low) - minimum + 1))}


def substring_postings(objects: list[tuple[int, Obj]], window: int = SUBSTR_WINDOW,
                       minimum: int = MIN_SUBSTR,
                       cap: int = SUBSTR_POSTINGS) -> list[tuple[str, str, str]]:
    """A row per key: the ids of the objects whose name has that fragment, as the gaps between them.

    Ids arrive in order, so a key that has reached `cap` can stop collecting: what it keeps are the most
    looked-up objects holding the fragment, which is what a query shows. An array holds the ids because
    20.9 million of them in Python lists is most of a machine.
    """
    by_key: dict[str, array] = defaultdict(lambda: array("i"))
    for i, (_, o) in enumerate(objects):
        for key in substring_keys(o.name, window, minimum):
            ids = by_key[key]
            if len(ids) < cap:
                ids.append(i)
    return [(key, key, gap_encode(by_key[key])) for key in sorted(by_key)]


def gap_encode(ids: Iterable[int]) -> str:
    """Ascending ids as the gaps between them, so the numbers written down stay small."""
    out, prev = [], 0
    for i in ids:
        out.append(str(i - prev))
        prev = i
    return ",".join(out)


# Full-text search over what an object's DESCRIPTION says, which no other index covers. Someone looking for
# a temperature reading does not know it is called cpqHeTemperatureCelsius; they know the word "temperature".
# 822,541 objects carry 79 MB of prose between them, in a vocabulary of 142,320 words of which only "the"
# and "this" appear in more than a fifth of objects, so a word is usually a sharp filter.
#
# Objects are numbered in the order the object-page budget reaches them, so the lowest id is the most looked
# up. That one choice does three jobs: the best matches are the smallest ids, so ranking is a numeric sort;
# they sit together at the front of the object table, so reading them is one fetch rather than fifty; and
# capping a word's postings keeps its best objects rather than an arbitrary slice.
TEXT_WORD = re.compile(r"[a-z][a-z0-9]{2,}")
# Two limits on the full text, measured over the real corpus of 927,117 described objects.
#
# Words in more than STOP_SHARE of descriptions are left out: they filter nothing ("the" is in 58% of
# descriptions, "this" 27%) and six of them carry 14% of all postings. The browser is told which went, so a
# query containing one ignores that word rather than finding nothing. The floor matters because a share is
# meaningless on a small corpus: at 10% of a 300-object build every word looks common.
#
# Every other word keeps its first MAX_POSTINGS ids. Postings are built in importance order, so those are
# the most looked-up objects that use the word, and the UI shows 40 of them. The depth is what two-word
# queries spend: fan+speed intersects to 276 objects at 2,000 and 0 at 128, so it cannot be small. But it
# need not be unbounded -- with the stop words gone the index is 13.8 MB in 277 blocks at 2,000, 19.2 MB in
# 385 at 8,000, and 24.8 MB in 497 uncapped. Block count is what a query fetches, so the last of those
# doubles the cost of every common term to keep postings ranked below 8,000 that nothing will display.
STOP_SHARE = 0.10
STOP_MIN = 1_000
MAX_POSTINGS = 8_000


def text_words(description: str | None) -> set[str]:
    return set(TEXT_WORD.findall((description or "").lower()))


def indexed_objects(mods: list[Module], order) -> list[tuple[int, Obj]]:
    """(module index, object) for every object a result can link to, numbered by importance: id = position.

    One numbering for both indexes that answer in ids. The full text used to number only the objects with a
    description, which is 833,005 of the 991,758; a fragment of a name has to reach the rest.
    """
    idx_of = {m.id: i for i, m in enumerate(mods)}
    out = []
    for m in sorted(mods, key=order):
        if not m.shows_objects:
            continue  # its page lists no objects, so a result could not link to one
        for o in m.objects:
            if o.oid:
                out.append((idx_of[m.id], o))
    return out


def object_table(objects: list[tuple[int, Obj]]) -> Iterator[tuple[str, str, str]]:
    """The object table, in id order: what a posting means. An id is a position, so no row stores one: the
    directory gives each block's first id and the rest follow. A generator, because 991,758 of these rows is
    170 MB held only to be written out in order."""
    return (("", f"{o.name}\t{o.oid}", str(idx)) for idx, o in objects)


def text_postings(objects: list[tuple[int, Obj]], stop_share: float = STOP_SHARE,
                  stop_min: int = STOP_MIN,
                  cap: int = MAX_POSTINGS) -> tuple[list[tuple[str, str, str]], list[str]]:
    """(rows, the words left out). A row is word -> the ids of the objects whose description uses it, as the
    gaps between ids so the numbers stay small. Words common enough to filter nothing are left out and
    returned; the rest keep their first `cap` ids, which are the most looked-up objects that use them."""
    by_word: dict[str, list[int]] = defaultdict(list)
    described = 0
    for i, (_, o) in enumerate(objects):
        words = text_words(o.description)
        described += bool(words)
        for w in words:
            by_word[w].append(i)
    # a share of the objects that have words, not of every object: the ids now number the 991,758 objects a
    # fragment can reach, and measuring "the" against those would make every word look 16% rarer
    limit = max(described * stop_share, stop_min)
    stop = sorted(w for w, ids in by_word.items() if len(ids) > limit)
    rows = [(w, w, gap_encode(by_word[w][:cap])) for w in sorted(by_word) if len(by_word[w]) <= limit]
    return rows, stop


def module_roots(mods: list[Module]) -> list[str]:
    """Each module's root OID, in manifest order, empty where it has none.

    This was a file of its own, read in full by every numeric query, because it answers two questions that
    no other index does: which MIBs live under an OID, and what the root of a MIB is. Both are over the same
    4,918 OIDs, and front coding them costs 13 KB -- less than half what the file cost per query -- so they
    go in the manifest and are answered without a fetch.
    """
    return [module_root_oid(m) or "" for m in mods]


def enterprise_vendors(mods: list[Module], vendors: dict[str, str],
                       roots: list[str] | None = None) -> dict[str, str]:
    """IANA enterprise number -> vendor, for the vendors with a page here. An OID under 1.3.6.1.4.1.N that no
    MIB on this site defines can still be placed: the number says whose arc it is. The browser derives the
    page slug, which is `slugify(vendor)` for every one of them.

    `roots` is each module's root OID if the caller has them already: finding one walks every object of the
    module, and the manifest needs the same list.
    """
    counts: dict[int, Counter] = defaultdict(Counter)
    found = roots if roots is not None else [module_root_oid(m) or "" for m in mods]
    for m, root in zip(mods, found):
        n = enterprise_number(root)
        if n is not None:
            counts[n][vendors.get(m.id, "")] += 1
    out: dict[str, str] = {}
    for n, names in sorted(counts.items()):
        name = names.most_common(1)[0][0]  # a number can hold MIBs of more than one name; the common one wins
        if name and name != "Other":
            out[str(n)] = name
    return out


def _rows(entries: list[tuple[str, str, str, int]], rank: list[tuple[int, int]]) -> list[tuple[str, str, str]]:
    """Merge entries that agree on (key, payload) into one row listing every module index, best first, and
    return them sorted and ready to pack. An object twenty MIBs declare is one row that names all twenty.

    An entry is (sort key, stored key, payload, module index). The sort key differs from the stored key
    wherever the stored one must not decide the order: a name carrying the no-instance marker, or an OID
    whose ties are broken by a name that is not stored beside it.

    `rank` orders the rows and the modules on them, but takes no part in what a row *is*: putting it in the
    merge key would give `enterprises` at 1.3.6.1.4.1 one row per MIB that declares it instead of one row
    naming them all.
    """
    entries.sort(key=lambda e: (e[0], rank[e[3]], e[3]))
    # a MIB that declares a name twice is still one MIB, so the index list is a dict used as an ordered set
    merged: dict[tuple[str, str, str], dict[int, None]] = {}
    for sort_key, key, payload, idx in entries:
        merged.setdefault((sort_key, key, payload), {})[idx] = None
    # entries were sorted first, so the rows come out sorted and each names its MIBs best first
    return [(sk, key, f"{payload}\t{','.join(map(str, idxs))}")
            for (sk, key, payload), idxs in merged.items()]


def _write_rows(path: Path, rows: Iterable[tuple[str, str, str]], max_bytes: int) -> dict:
    """Pack rows in order, cut into blocks of at most max_bytes, keyed by each block's first row number.

    For the object table, whose key is a row's position rather than anything written down.
    """
    chunks: list[str] = []
    keys: list[str] = []
    cur: list[str] = []
    size, n = 0, 0

    def flush() -> None:
        chunks.append("".join(cur))
        # zero-padded, so that the one directory the browser has compares row numbers correctly as text:
        # "100" sorts before "99" otherwise. Front coding makes the padding almost free.
        keys.append(f"{n - len(cur):0{ID_DIGITS}d}")

    for _, payload, extra in rows:
        line = f"{payload}\t{extra}\n"
        if cur and size + len(line.encode()) > max_bytes:
            flush()
            cur, size = [], 0
        cur.append(line)
        size += len(line.encode())
        n += 1
    if cur:
        flush()
    return pack(path, chunks, keys)


def pack(path: Path, chunks: list[str], keys: list[str]) -> dict:
    """Write one file holding every block of an index, then its directory pages, each chunk gzipped on its
    own, and return the root for the manifest: {"r": front-coded first key of each page, "p": [offset,
    length, ...] of each page}.

    One file rather than small files, because of what a short query matches: a fragment shorter than the
    window, or a prefix like "sta", runs through a run of keys whose size is fixed by the corpus and not by
    the blocks, and small files would cut that run into one fetch each where consecutive blocks in a file
    are one range. Why the blocks are small, and the directory therefore in two levels, is on BLOCK_BYTES.

    Blocks come first because a page records where its blocks are, so their offsets must be known before a
    page can be written. Each chunk is gzipped alone, so a range read is useful on its own; the browser
    inflates it with DecompressionStream rather than relying on the host to serve an encoding for a range.
    """
    body, spans = bytearray(), []
    for text in chunks:
        data = gzip.compress(text.encode(), 6, mtime=0)
        spans.append((len(body), len(data)))
        body += data
    root_keys, root_spans = [], []
    for p in range(0, len(chunks), PAGE_BLOCKS):
        lines = front_code(keys[p:p + PAGE_BLOCKS]).split("\n")
        # offset and length first: a sort key holds tabs of its own, so it has to be the last field
        page = "\n".join(f"{off}\t{ln}\t{line}" for line, (off, ln) in zip(lines, spans[p:p + PAGE_BLOCKS]))
        data = gzip.compress(page.encode(), 6, mtime=0)
        root_spans.append((len(body), len(data)))
        body += data
        root_keys.append(keys[p])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(body)
    return {"r": front_code(root_keys), "p": [n for span in root_spans for n in span]}


def _write(path: Path, blocks: list[list[tuple[str, str, str]]]) -> dict:
    """Pack an index: one chunk per block, keyed by the whole sort key the block starts at.

    The whole key, not just the part a query compares against. Rows are ordered by the key's later fields
    too, so a run of rows sharing a searchable key can straddle a block boundary; every field is separated
    by a tab, which sorts below every character a key can hold, so a query still compares as their prefix.
    """
    return pack(path, [encode_block(rows) for rows in blocks], [rows[0][0] for rows in blocks])


def write_search_index(out_dir: Path, modules: list[Module], vendors: dict[str, str],
                       max_bytes: int = BLOCK_BYTES, imported_by: dict[str, int] | None = None,
                       order=None) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    mods = sorted(modules, key=lambda m: (m.name.lower(), m.id))
    # Which MIB a row credits: the better-credited one, then the one more MIBs import. Five MIBs declare
    # sysDescr and `classify` calls JANITZA-MIB a standards MIB, because the shortest OID it declares is a
    # mib-2 one, so credit alone ties it with SNMPv2-MIB and the alphabet hands the tie to Janitza.
    weight = imported_by or {}
    rank = [credit_key(m, vendors.get(m.id, ""), weight) for m in mods]
    name_entries: list[tuple[str, str, str, int]] = []
    oid_entries: list[tuple[str, str, str, int]] = []
    for idx, m in enumerate(mods):
        name_entries.append((f"{m.name.lower()}\t{m.name}\t", m.name, "", idx))  # a MIB: no OID field
        if not m.shows_objects:
            continue  # its page shows no objects, so object links would lead nowhere
        for o in m.objects:
            name_entries.append((f"{o.name.lower()}\t{o.name}\t{o.oid or '-'}", o.name, o.oid or "-", idx))
            if o.oid:
                marked = oid_name(o.name, o.kind)
                oid_entries.append((f"{o.oid}\t{bare_name(marked)}", o.oid, marked, idx))

    dirs = sorted({m.dir for m in mods})
    vendor_names = sorted({vendors.get(m.id, "") for m in mods})
    d_idx = {d: i for i, d in enumerate(dirs)}
    v_idx = {v: i for i, v in enumerate(vendor_names)}
    n_root = _write(out_dir / "n.bin", pack_blocks(_rows(name_entries, rank), max_bytes))
    o_root = _write(out_dir / "o.bin", pack_blocks(_rows(oid_entries, rank), max_bytes))
    # The two indexes that answer in ids: fragments of a name, words of a description. Both are resolved
    # through the one object table, so both number the objects the same way.
    objects = indexed_objects(mods, order or (lambda m: (m.name.lower(), m.id)))
    fragments = substring_postings(objects)
    a_root = _write(out_dir / "a.bin", pack_blocks(fragments, max_bytes))
    # counted now and dropped: holding 2.6 million rows alive for a line of output is hundreds of
    # megabytes through the two phases after this, which are the heaviest in the build
    n_fragments = len(fragments)
    del fragments
    postings, stop = text_postings(objects)
    w_root = _write(out_dir / "w.bin", pack_blocks(postings, max_bytes))
    del postings
    t_root = _write_rows(out_dir / "t.bin", object_table(objects), TABLE_BYTES)
    roots = module_roots(mods)
    manifest = {
        "v": 5,
        "dirs": dirs,
        "vendors": vendor_names,
        "modules": [[m.name, d_idx[m.dir], v_idx[vendors.get(m.id, "")]] for m in mods],
        "n": n_root,
        "w": w_root,
        "stop": stop,  # words left out of the full text: a query ignores them rather than finding nothing
        "t": t_root,
        "a": a_root,
        "aw": SUBSTR_WINDOW,  # a query longer than this is cut into windows, so the browser must know it
        "o": o_root,
        "idw": ID_DIGITS,  # width an object id is padded to in the table's directory
        # the vendor as its index in "vendors", not its name: 453 numbers name 450 vendors that are all in
        # that list already, and writing them out again cost 3.5 KB gzipped of the manifest
        "e": {n: v_idx[name] for n, name in enterprise_vendors(mods, vendors, roots).items()},
        "ent": ENTERPRISES_OID,  # the browser links /oid/<ent>/ and reads the arc below it
        "mr": front_code(roots),  # each MIB's root OID, in this manifest's module order
        "oids": list(KNOWN_ROOTS),  # roots a pasted OID fragment is completed against
        "root": ROOT_DIR,
    }
    def blocks_of(root: dict) -> int:
        return len(root["p"]) // 2

    print(f"  {n_fragments:,} substring keys in {blocks_of(a_root):,} pages over {len(objects):,} objects")
    print(f"  {blocks_of(w_root):,} full-text pages, {blocks_of(t_root):,} table pages, "
          f"{len(stop)} words too common to index")
    (out_dir / "manifest.json").write_text(json.dumps(manifest, separators=(",", ":"), ensure_ascii=False))
    return manifest
