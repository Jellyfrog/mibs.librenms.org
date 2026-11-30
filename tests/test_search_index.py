import json
from mibsite.model import Module, Obj
from mibsite.search_index import (alias_entries, bare_name, boundary_suffixes, text_objects, text_postings, block_line, encode_block, encode_roots, enterprise_vendors,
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
    assert man["v"] == 4 and man["dirs"] == ["_root"]
    assert man["modules"] == [["IF-MIB", 0, 1], ["RFC1213-MIB", 0, 0]] and man["vendors"] == ["", "Standards (IETF)"]
    assert json.loads((tmp_path / "manifest.json").read_text()) == man
    names = (tmp_path / "n" / "0.txt").read_text().splitlines()
    assert "0 ifInOctets\t1.3.6.1.2.1.2.2.1.10\t0,1" in names  # same object in two MIBs = one row
    assert "0 IF-MIB\t\t0" in names
    assert (tmp_path / "o" / "0.txt").read_text() == "0 1.3.6.1.2.1.2.2.1.10\tifInOctets\t0,1\n"
    # the directory holds each block's whole sort key, so a run of rows sharing a searchable key cannot
    # straddle a boundary unnoticed; a tab sorts below every character, so a query still compares as a prefix
    assert man["n"].splitlines() == ["0 if-mib\tIF-MIB\t"]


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
    assert (tmp_path / "o" / "0.txt").read_text() == "0 1.3.6.1.4.1\t-enterprises\t2,1,0\n"


def test_enterprise_vendors_name_an_arc_with_no_mib_under_it():
    cisco = Module("CISCO-SMI", "cisco", "cisco/CISCO-SMI", "pysmi", objects=[Obj("cisco", "1.3.6.1.4.1.9", "node")])
    nine = Module("NINE-MIB", "cisco", "cisco/NINE-MIB", "pysmi", objects=[Obj("x", "1.3.6.1.4.1.9.1", "scalar")])
    plain = Module("P-MIB", "p", "p/P-MIB", "pysmi", objects=[Obj("y", "1.3.6.1.2.1.99", "scalar")])
    vendors = {cisco.id: "Cisco", nine.id: "Cisco", plain.id: "Other"}
    assert enterprise_vendors([cisco, nine, plain], vendors) == {"9": "Cisco"}  # the browser derives the slug
    assert enterprise_vendors([plain], {plain.id: "Other"}) == {}  # no page to offer


def test_module_roots_are_written_in_oid_order(tmp_path):
    a = Module("A-MIB", "_root", "A-MIB", "pysmi", objects=[Obj("a", "1.3.6.1.4.1.10.1", "scalar")])
    b = Module("B-MIB", "_root", "B-MIB", "pysmi", objects=[Obj("b", "1.3.6.1.4.1.9.1", "scalar")])
    c = Module("C-MIB", "_root", "C-MIB", "pysmi", objects=[Obj("c", None, "scalar")])
    roots = module_roots([a, b, c])
    assert roots == [("1.3.6.1.4.1.9.1", 1), ("1.3.6.1.4.1.10.1", 0)]  # arc order, and C-MIB has no OID
    assert encode_roots(roots) == "1.3.6.1.4.1.9.1\t1\n1.3.6.1.4.1.10.1\t0\n"
    write_search_index(tmp_path, [a, b, c], {})
    assert (tmp_path / "roots.txt").read_text() == encode_roots(module_roots([a, b, c]))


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
    write_search_index(tmp_path, [Module("M", "x", "x/M", "pysmi", objects=objs)], {})
    text, prev, oids = (tmp_path / "o" / "0.txt").read_text(), "", []
    for line in text.splitlines():
        shared, rest = line.split(" ", 1)
        prev = prev[: int(shared)] + rest.split("\t")[0]
        oids.append(prev)
    assert oids == ["1.3.6.1.4.1.441", "1.3.6.1.4.1.4413", "1.3.6.1.4.1.442", "1.3.6.1.4.1.9"]


def test_boundary_suffixes_are_the_fragments_people_type():
    """A suffix keeps the name's own capitalisation and comes back with what precedes it, so the index can
    store the name once as the two halves."""
    assert boundary_suffixes("ifInOctets") == [("InOctets", "if"), ("Octets", "ifIn")]
    assert boundary_suffixes("sysDescr") == [("Descr", "sys")]
    # only the last two words: nobody searches for "phydrvstatus"
    assert boundary_suffixes("cpqDaPhyDrvStatus") == [("DrvStatus", "cpqDaPhy"), ("Status", "cpqDaPhyDrv")]
    assert boundary_suffixes("ifIndex") == [("Index", "if")]
    assert boundary_suffixes("a") == [] and boundary_suffixes("FOO") == []  # nothing to split


def test_every_object_is_in_the_substring_index(tmp_path):
    """It used to stop at a byte budget, reaching about half the objects. Storing a name as a key plus what
    precedes it, leaving out the 31-character OID and keeping only trailing words brought all of them in."""
    a = Module("A-MIB", "a", "a/A-MIB", "pysmi", objects=[Obj("ifInOctets", "1.3.6.1.2.1.2.2.1.10", "column")])
    z = Module("Z-MIB", "z", "z/Z-MIB", "pysmi",
               objects=[Obj(f"zzObj{i:04d}Name", f"1.3.6.1.4.1.9.{i}", "scalar") for i in range(50)])
    rows = alias_entries([a, z])
    assert [r[1] for r in rows[:2]] == ["InOctets", "Octets"]
    assert len(rows) == 2 + 50 * 2          # every object of every MIB, under each of its last two words
    write_search_index(tmp_path, [a, z], {})
    text = "".join((tmp_path / "a" / f.name).read_text() for f in sorted((tmp_path / "a").iterdir()))
    assert "ifIn" in text and "zzObj0049" in text   # the obscure MIB is in there too
    assert "1.3.6.1.2.1.2.2.1.10" not in text       # and no OID is stored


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
    row = next(line for line in (tmp_path / "a" / "0.txt").read_text().splitlines() if "sys" in line)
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
    texts = text_objects(mods, lambda m: 0)
    rows, stop = text_postings(texts, stop_share=0.5, stop_min=0)
    posts = {r[0]: r[2].split(",") for r in rows}
    assert "the" in stop and "the" not in posts        # in all 21 descriptions: filters nothing
    assert len(posts["temperature"]) == 1              # the rare word is the whole point
    assert len(posts["octets"]) == 8                   # and a common-ish word keeps every posting
    assert text_postings(texts)[1] == []               # the floor: 21 objects is no sample


def test_a_name_declared_twice_in_one_mib_counts_once(tmp_path):
    """A MIB may assign the same name to two OIDs (Obj.defined_twice). Each produced an identical substring
    entry, so the row listed that module twice and the browser said "also in 1 other MIB" about itself."""
    objs = [Obj("ifInOctets", "1.3.6.1.4.1.9.1", "scalar"), Obj("ifInOctets", "1.3.6.1.4.1.9.2", "scalar")]
    write_search_index(tmp_path, [Module("D-MIB", "d", "d/D-MIB", "pysmi", objects=objs)], {})
    for line in (tmp_path / "a" / "0.txt").read_text().splitlines():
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
    write_search_index(tmp_path, [hub, far], {}, order=lambda m: rank(m.id))
    assert (tmp_path / "t" / "0.txt").read_text().splitlines()[0].startswith("hubThing")
    write_search_index(tmp_path, [hub, far], {})          # the alphabetical fallback
    assert (tmp_path / "t" / "0.txt").read_text().splitlines()[0].startswith("farThing")
