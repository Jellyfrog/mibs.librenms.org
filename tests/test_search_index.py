import json
from conftest import packed_text, read_packed
from mibsite.model import Module, Obj
from mibsite.search_index import (PAGE_BLOCKS, bare_name, indexed_objects, substring_keys, substring_postings,
                                  text_postings, block_line, encode_block, enterprise_vendors,
                                  module_roots, oid_name, pack_blocks, write_search_index)
from mibsite.vendors import credit_rank


def test_front_code_round_trip():
    from mibsite.search_index import front_code
    items = ["", "1", "1.3", "1.3.6.1.2", "1.3.6.1.4", "if", "ifi"]
    assert front_code(items).split("\n")[:4] == ["0 ", "0 1", "1 .3", "3 .6.1.2"]


def test_write_search_index(tmp_path):
    a = Module("IF-MIB", "_root", "IF-MIB", "pysmi", objects=[Obj("ifInOctets", "1.3.6.1.2.1.2.2.1.10", "column")])
    b = Module("RFC1213-MIB", "_root", "RFC1213-MIB", "pysmi", objects=[Obj("ifInOctets", "1.3.6.1.2.1.2.2.1.10", "column")])
    man = write_search_index(tmp_path, [a, b], {"_root/IF-MIB": "Standards (IETF)"}, max_bytes=50_000)
    assert man["v"] == 5 and man["dirs"] == ["_root"]
    assert man["modules"] == [["IF-MIB", 0, 1], ["RFC1213-MIB", 0, 0]] and man["vendors"] == ["", "Standards (IETF)"]
    assert json.loads((tmp_path / "manifest.json").read_text()) == man
    names = read_packed(tmp_path / "n.bin", man["n"])[0][1].splitlines()
    assert "0 ifInOctets\t1.3.6.1.2.1.2.2.1.10\t0,1" in names  # same object in two MIBs = one row
    assert "0 IF-MIB\t\t0" in names
    assert read_packed(tmp_path / "o.bin", man["o"])[0][1] == "0 1.3.6.1.2.1.2.2.1.10\tifInOctets\t0,1\n"
    # the directory holds each block's whole sort key, so a run of rows sharing a searchable key cannot
    # straddle a boundary unnoticed; a tab sorts below every character, so a query still compares as a prefix
    assert man["n"]["r"].splitlines() == ["0 if-mib\tIF-MIB\t"]  # the root: one key per directory page


def test_oid_names_mark_what_cannot_hold_an_instance():
    assert oid_name("ifInOctets", "column") == "ifInOctets"  # a row index goes below it
    assert oid_name("sysDescr", "scalar") == "sysDescr"       # .0 goes below it
    for kind in ("node", "table", "row", "notification", "group", "identity", "compliance"):
        assert oid_name("x", kind) == "-x", kind


def test_credit_rank_puts_the_mib_people_mean_first(tmp_path):
    """Everything that imports `enterprises` re-declares it at 1.3.6.1.4.1. The row has to credit the
    standards MIB, not whichever vendor MIB sorts first, or a search for that OID answers at random."""
    ent = Obj("enterprises", "1.3.6.1.4.1", "node")
    acme = Module("ACME-MIB", "acme", "acme/ACME-MIB", "pysmi", objects=[ent])
    smi = Module("SNMPv2-SMI", "_root", "SNMPv2-SMI", "pysmi", objects=[ent])
    local = Module("LOCAL-MIB", "_root", "LOCAL-MIB", "pysmi", objects=[ent])
    vendors = {smi.id: "Standards (IETF)", acme.id: "Acme", local.id: "Other"}
    assert credit_rank(smi, vendors[smi.id]) == 0
    assert credit_rank(local, vendors[local.id]) == 1  # a top-level MIB beats a vendor's own
    assert credit_rank(acme, vendors[acme.id]) == 2
    man = write_search_index(tmp_path, [acme, local, smi], vendors)
    assert man["modules"][2][0] == "SNMPv2-SMI"
    # the standards MIB (module index 2) leads the row, so the browser's first match is the right one
    assert read_packed(tmp_path / "o.bin", man["o"])[0][1] == "0 1.3.6.1.4.1\t-enterprises\t2,1,0\n"


def test_enterprise_vendors_name_an_arc_with_no_mib_under_it():
    cisco = Module("CISCO-SMI", "cisco", "cisco/CISCO-SMI", "pysmi", objects=[Obj("cisco", "1.3.6.1.4.1.9", "node")])
    nine = Module("NINE-MIB", "cisco", "cisco/NINE-MIB", "pysmi", objects=[Obj("x", "1.3.6.1.4.1.9.1", "scalar")])
    plain = Module("P-MIB", "p", "p/P-MIB", "pysmi", objects=[Obj("y", "1.3.6.1.2.1.99", "scalar")])
    vendors = {cisco.id: "Cisco", nine.id: "Cisco", plain.id: "Other"}
    assert enterprise_vendors([cisco, nine, plain], vendors) == {"9": "Cisco"}  # the browser derives the slug
    assert enterprise_vendors([plain], {plain.id: "Other"}) == {}  # no page to offer


def test_an_enterprise_names_its_vendor_by_index(tmp_path):
    """453 enterprise numbers name 450 vendors, every one of which is in the manifest's vendor list
    already. Writing the names out again beside the numbers cost 3.5 KB gzipped."""
    cisco = Module("C-MIB", "cisco", "cisco/C-MIB", "pysmi", objects=[Obj("c", "1.3.6.1.4.1.9.1", "node")])
    acme = Module("A-MIB", "acme", "acme/A-MIB", "pysmi", objects=[Obj("a", "1.3.6.1.4.1.777.1", "node")])
    man = write_search_index(tmp_path, [acme, cisco], {cisco.id: "Cisco", acme.id: "Acme"})
    assert man["vendors"] == ["Acme", "Cisco"]
    assert man["e"] == {"9": 1, "777": 0}          # the position in that list, not the name
    assert man["modules"][0] == ["A-MIB", 0, 0]    # as the module table has always named its vendor


def test_every_modules_root_is_in_the_manifest(tmp_path):
    """A numeric query needs every root -- to say which MIBs live under an OID, and what a MIB that merely
    declares an object there is rooted at. It was a 27 KB file read in full by every such query; front
    coded it is 13 KB, so it rides in the manifest and is answered without a fetch."""
    a = Module("A-MIB", "_root", "A-MIB", "pysmi", objects=[Obj("a", "1.3.6.1.4.1.10.1", "scalar")])
    b = Module("B-MIB", "_root", "B-MIB", "pysmi", objects=[Obj("b", "1.3.6.1.4.1.9.1", "scalar")])
    c = Module("C-MIB", "_root", "C-MIB", "pysmi", objects=[Obj("c", None, "scalar")])
    assert module_roots([a, b, c]) == ["1.3.6.1.4.1.10.1", "1.3.6.1.4.1.9.1", ""]   # C-MIB has no OID
    man = write_search_index(tmp_path, [a, b, c], {})
    # in the order of man["modules"], so the browser indexes it by module; front coded against the line
    # before, which is what makes 4,918 of them affordable in a file everyone downloads
    assert man["mr"].splitlines() == ["0 1.3.6.1.4.1.10.1", "12 9.1", "0 "]
    assert not (tmp_path / "roots.txt").exists()


def test_blocks_pack_to_the_budget_and_front_code_against_the_line_before():
    rows = [(f"obj{i:04d}", f"obj{i:04d}", f"1.3.6.1.4.1.9.{i}\t0") for i in range(500)]
    blocks = pack_blocks(rows, max_bytes=400)
    assert len(blocks) > 5
    for b in blocks:
        assert len(encode_block(b).encode()) <= 400
    assert sum(len(b) for b in blocks) == 500                      # every row kept
    assert [r[0] for b in blocks for r in b] == [r[0] for r in rows]  # and in order
    # a row too big for the budget still gets written, in a block of its own
    assert len(pack_blocks([("k", "k", "x" * 900)], max_bytes=400)) == 1


def test_block_lines_shorten_against_the_previous_key():
    assert block_line("ifInOctets", "", "p") == "0 ifInOctets\tp\n"
    assert block_line("ifInOctets", "ifIndex", "p") == "4 Octets\tp\n"   # shares "ifIn"
    assert encode_block([("", "ifIndex", "a"), ("", "ifInOctets", "b")]) == "0 ifIndex\ta\n4 Octets\tb\n"


def test_oids_are_stored_in_string_order(tmp_path):
    """A query matches an OID that starts with it, so 1.3.6.1.4.1.441 must reach 4413. Only string order
    puts those matches next to each other; arc order scatters them behind 442, 443 and the rest."""
    objs = [Obj("a", "1.3.6.1.4.1.441", "scalar"), Obj("b", "1.3.6.1.4.1.4413", "scalar"),
            Obj("c", "1.3.6.1.4.1.442", "scalar"), Obj("d", "1.3.6.1.4.1.9", "scalar")]
    man = write_search_index(tmp_path, [Module("M", "x", "x/M", "pysmi", objects=objs)], {})
    text, prev, oids = packed_text(tmp_path / "o.bin", man["o"]), "", []
    for line in text.splitlines():
        shared, rest = line.split(" ", 1)
        prev = prev[: int(shared)] + rest.split("\t")[0]
        oids.append(prev)
    assert oids == ["1.3.6.1.4.1.441", "1.3.6.1.4.1.4413", "1.3.6.1.4.1.442", "1.3.6.1.4.1.9"]


def test_substring_keys_are_every_fragment_of_a_name():
    """Every position, not every word boundary. The index used to hold the suffixes starting at the last two
    boundaries, so cpqDaPhyDrvStatus could be found from "drvstatus" but not from "qDaP", which is what
    someone pastes off a screen."""
    assert sorted(substring_keys("ifInOctets", window=4)) == [
        "ctet", "ets", "fino", "ifin", "inoc", "noct", "octe", "tets"]
    assert "trollast" in substring_keys("ctDiscoveryControlLastDeleteTime")
    assert "qdap" in {k[:4] for k in substring_keys("cpqDaPhyDrvStatus")}
    # the last key is the final MIN_SUBSTR characters, so no fragment a query may hold is left without one
    assert substring_keys("abc") == {"abc"} and substring_keys("ab") == set()
    # one object is one posting however often its name repeats a window
    assert substring_keys("abab", window=2) == {"ab", "ba"}


def test_every_object_is_in_the_substring_index(tmp_path):
    """Every object of every MIB, by any fragment of its name. What makes that affordable is that a row no
    longer carries the answer: it carries ids, which the object table resolves."""
    a = Module("A-MIB", "a", "a/A-MIB", "pysmi", objects=[Obj("ifInOctets", "1.3.6.1.2.1.2.2.1.10", "column")])
    z = Module("Z-MIB", "z", "z/Z-MIB", "pysmi",
               objects=[Obj(f"zzObj{i:04d}Name", f"1.3.6.1.4.1.9.{i}", "scalar") for i in range(50)])
    objects = indexed_objects([a, z], lambda m: m.name)
    rows = {key: payload for key, _, payload in substring_postings(objects)}
    assert rows["inoctets"] == "0"                    # A-MIB's one object is id 0
    assert rows["zzobj004"] == "41,1,1,1,1,1,1,1,1,1"  # zzObj0040-0049 are ids 41-50, as the gaps between
    assert "1.3.6.1" not in "".join(rows)             # no OID and no name is stored twice over
    man = write_search_index(tmp_path, [a, z], {})
    blocks = read_packed(tmp_path / "a.bin", man["a"])
    assert sum(len(text.splitlines()) for _, text in blocks) == len(rows)   # every key, one row each
    # the manifest holds one key per page of 64 blocks, not one per block
    assert len(man["a"]["r"].splitlines()) == -(-len(blocks) // PAGE_BLOCKS)
    assert man["aw"] == 8                             # and the window the browser must cut a query into


def test_credit_ties_go_to_the_mib_everything_imports(tmp_path):
    """Five MIBs declare sysDescr, and `classify` labels JANITZA-MIB a standards MIB because the shortest
    OID it declares is a mib-2 one. Credit alone therefore ties it with SNMPv2-MIB, and the alphabet handed
    the tie to Janitza, so the site said sysDescr came from a Janitza power meter."""
    obj = Obj("sysDescr", "1.3.6.1.2.1.1.1", "scalar")
    janitza = Module("JANITZA-MIB", "janitza", "janitza/JANITZA-MIB", "pysmi", objects=[obj])
    snmpv2 = Module("SNMPv2-MIB", "_root", "SNMPv2-MIB", "pysmi", objects=[obj])
    vendors = {m.id: "Standards (IETF)" for m in (janitza, snmpv2)}   # as classify really labels them
    man = write_search_index(tmp_path, [janitza, snmpv2], vendors,
                             imported_by={snmpv2.id: 1400, janitza.id: 0})
    mods = [m[0] for m in man["modules"]]
    row = next(line for line in packed_text(tmp_path / "n.bin", man["n"]).splitlines() if "sysDescr" in line)
    first = int(row.rsplit("\t", 1)[1].split(",")[0])
    assert mods[first] == "SNMPv2-MIB", row


def test_only_the_words_that_filter_nothing_are_left_out():
    """A cap on postings per word lost the words the index exists for -- 79% of "temperature", 90% of
    "power", 92% of "alarm" -- to save 3 MB compressed. Words common enough to filter nothing go instead,
    and the browser is told which, so a query containing one ignores it rather than finding nothing."""
    objs = [Obj(f"o{i}", f"1.3.6.1.4.1.9.{i}", "scalar",
                description="The octets counted." if i < 8 else "The thing.")
            for i in range(20)]
    objs.append(Obj("hot", "1.3.6.1.4.1.9.99", "scalar", description="The temperature."))
    mods = [Module("M", "_root", "M", "pysmi", objects=objs)]
    texts = indexed_objects(mods, lambda m: 0)
    rows, stop = text_postings(texts, stop_share=0.5, stop_min=0)
    posts = {r[0]: r[2].split(",") for r in rows}
    assert "the" in stop and "the" not in posts        # in all 21 descriptions: filters nothing
    assert len(posts["temperature"]) == 1              # the rare word is the whole point
    assert len(posts["octets"]) == 8                   # and a common-ish word keeps every posting
    assert text_postings(texts)[1] == []               # the floor: 21 objects is no sample


def test_a_name_declared_twice_in_one_mib_counts_once(tmp_path):
    """A MIB may assign the same name to two OIDs (Obj.defined_twice). Two entries agreeing on everything a
    row is made of must not list that module twice, or the browser says "also in 1 other MIB" about it."""
    objs = [Obj("ifInOctets", "1.3.6.1.4.1.9.1", "scalar"), Obj("ifInOctets", "1.3.6.1.4.1.9.2", "scalar")]
    man = write_search_index(tmp_path, [Module("D-MIB", "d", "d/D-MIB", "pysmi", objects=objs)], {})
    for line in packed_text(tmp_path / "n.bin", man["n"]).splitlines():
        assert line.rsplit("\t", 1)[1] == "0", line


def test_ids_follow_the_order_the_caller_gives(tmp_path):
    """Full-text ranking, fetch locality and the id of every object all come from this order, so it is
    worth pinning: the build passes objects.importance, and nothing else may decide it."""
    hub = Module("HUB-MIB", "_root", "HUB-MIB", "pysmi",
                 objects=[Obj("hubThing", "1.3.6.1.2.1.99.1", "scalar", description="A counter.")])
    far = Module("A-FAR-MIB", "far", "far/A-FAR-MIB", "pysmi",
                 objects=[Obj("farThing", "1.3.6.1.4.1.9.1", "scalar", description="A counter.")])
    # alphabetically A-FAR-MIB leads; by importance the MIB everything imports does
    rank = {hub.id: 0, far.id: 1}.get
    man = write_search_index(tmp_path, [hub, far], {}, order=lambda m: rank(m.id))
    assert packed_text(tmp_path / "t.bin", man["t"]).splitlines()[0].startswith("hubThing")
    man = write_search_index(tmp_path, [hub, far], {})          # the alphabetical fallback
    assert packed_text(tmp_path / "t.bin", man["t"]).splitlines()[0].startswith("farThing")


def test_a_directory_page_can_be_read_on_its_own(tmp_path):
    """Each page front-codes its keys from scratch and carries its blocks' offsets, so a query reads the one
    page its key falls in and nothing before it. A page that coded against the page before would need them
    all."""
    from mibsite.search_index import pack
    chunks = [f"row {i}\n" for i in range(PAGE_BLOCKS + 5)]
    keys = [f"key{i:04d}" for i in range(len(chunks))]
    root = pack(tmp_path / "x.bin", chunks, keys)
    assert root["r"].splitlines() == ["0 key0000", "5 64"]        # two pages, their first keys front-coded
    assert len(root["p"]) == 4                                     # offset and length of each
    assert [k for k, _ in read_packed(tmp_path / "x.bin", root)] == keys
    assert [t for _, t in read_packed(tmp_path / "x.bin", root)] == chunks
