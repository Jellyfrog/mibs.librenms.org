import json
from mibsite.model import Module, Obj
from mibsite.search_index import (bare_name, block_line, encode_block, encode_roots, enterprise_vendors,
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
    assert man["n"].splitlines() == ["0 if-mib"]  # the directory holds what a search compares against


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
