import json
from mibsite.model import Module, Obj
from mibsite.search_index import (bare_name, build_shards, encode_roots, enterprise_vendors, extend_arcs, extend_chars,
                                  module_roots, oid_name, shard_filename, write_search_index)
from mibsite.vendors import credit_rank


def test_extend():
    assert extend_chars("ifindex", "if") == "ifi"
    assert extend_chars("if", "if") is None
    assert extend_arcs("1.3.6.1", "") == "1"
    assert extend_arcs("1.3.6.1", "1.3") == "1.3.6"
    assert extend_arcs("1.3", "1.3") is None


def test_build_shards_splits_and_covers_all():
    entries = [(k, [k], len(k) + 1) for k in [f"if{i:04d}" for i in range(2000)] + ["ip", "i"]]
    shards = build_shards(entries, extend_chars, max_bytes=2000)
    assert all(sum(len(r[0]) + 1 for r in v) <= 2000 for k, v in shards.items() if len(k) < 24)
    rows = sorted(r[0] for v in shards.values() for r in v)
    assert rows == sorted(k for k, _, _ in entries)
    assert ["i"] in shards["i"]
    for prefix, rows_ in shards.items():
        assert all(r[0].startswith(prefix) for r in rows_)


def test_shard_filename():
    assert shard_filename("") == "_" and shard_filename("1.3.6") == "1.3.6" and shard_filename("if") == "if"


def test_front_code_round_trip():
    from mibsite.search_index import front_code
    items = ["", "1", "1.3", "1.3.6.1.2", "1.3.6.1.4", "if", "ifi"]
    assert front_code(items).split("\n")[:4] == ["0 ", "0 1", "1 .3", "3 .6.1.2"]


def test_write_search_index(tmp_path):
    a = Module("IF-MIB", "_root", "IF-MIB", "pysmi", objects=[Obj("ifInOctets", "1.3.6.1.2.1.2.2.1.10", "column")])
    b = Module("RFC1213-MIB", "_root", "RFC1213-MIB", "pysmi", objects=[Obj("ifInOctets", "1.3.6.1.2.1.2.2.1.10", "column")])
    man = write_search_index(tmp_path, [a, b], {"_root/IF-MIB": "Standards (IETF)"}, max_bytes=50_000)
    assert man["v"] == 3 and man["dirs"] == ["_root"]
    assert man["modules"] == [["IF-MIB", 0, 1], ["RFC1213-MIB", 0, 0]] and man["vendors"] == ["", "Standards (IETF)"]
    assert json.loads((tmp_path / "manifest.json").read_text()) == man
    names = (tmp_path / "n" / "_.txt").read_text().splitlines()
    assert "ifInOctets\t1.3.6.1.2.1.2.2.1.10\t0,1" in names  # same object in two MIBs = one row
    assert "IF-MIB\t\t0" in names
    assert (tmp_path / "o" / "_.txt").read_text() == "1.3.6.1.2.1.2.2.1.10\tifInOctets\t0,1\n"


def test_oid_shards_store_relative_oids(tmp_path):
    objs = [Obj(f"o{i}", f"1.3.6.1.4.1.9.{i}", "scalar") for i in range(400)]
    write_search_index(tmp_path, [Module("BIG-MIB", "x", "x/BIG-MIB", "pysmi", objects=objs)], {}, max_bytes=2_000)
    sub = [f for f in (tmp_path / "o").iterdir() if f.stem.startswith("1.3.6.1.4.1.9")]
    assert sub, "expected deeper OID shards"
    for f in sub:
        for line in f.read_text().splitlines():
            assert not line.startswith("1.3.6"), line  # stored relative to the shard prefix


def test_shards_respect_the_byte_budget(tmp_path):
    objs = [Obj(f"obj{i:05d}Name", f"1.3.6.1.4.1.9.{i // 50}.{i % 50}", "scalar") for i in range(6000)]
    objs.append(Obj("nineNode", "1.3.6.1.4.1.9", "node"))
    budget = 4_000
    write_search_index(tmp_path, [Module("BIG-MIB", "acme", "acme/BIG-MIB", "pysmi", objects=objs)], {}, max_bytes=budget)
    for sub in ("n", "o"):
        files = list((tmp_path / sub).iterdir())
        assert len(files) > 5
        for f in files:
            assert len(f.read_text().encode()) <= budget, f.name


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
    assert (tmp_path / "o" / "_.txt").read_text() == "1.3.6.1.4.1\t-enterprises\t2,1,0\n"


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


def test_the_marker_does_not_decide_which_name_leads_an_oid():
    """LibreNMS's RFC1213-MIB puts a node called ifSpecific on 1.3.6.1.2.1.2.2.1.1, where IF-MIB has the
    column ifIndex. Ordering by the stored name would put "-ifSpecific" first, because "-" sorts before
    every letter, and the browser credits the first row."""
    assert bare_name("-ifSpecific") == "ifSpecific" and bare_name("ifIndex") == "ifIndex"
    rfc = Module("RFC1213-MIB", "_root", "RFC1213-MIB", "pysmi",
                 objects=[Obj("ifSpecific", "1.3.6.1.2.1.2.2.1.1", "node")])
    ifmib = Module("IF-MIB", "_root", "IF-MIB", "pysmi",
                   objects=[Obj("ifIndex", "1.3.6.1.2.1.2.2.1.1", "column")])
    import tempfile
    from pathlib import Path as P
    with tempfile.TemporaryDirectory() as d:
        write_search_index(P(d), [ifmib, rfc], {m.id: "Standards (IETF)" for m in (ifmib, rfc)})
        rows = (P(d) / "o" / "_.txt").read_text().splitlines()
    assert rows[0].split("\t")[1] == "ifIndex", rows
