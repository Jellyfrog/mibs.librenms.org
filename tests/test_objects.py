from mibsite.model import Module, Obj
from mibsite.objects import object_url, select
from mibsite.usage import Usage


def _mib(name, dir="_root", kinds=(("a", "scalar"), ("b", "column"))):
    objs = [Obj(n, f"1.3.6.1.4.1.{abs(hash(name)) % 900 + 1}.{i}", k) for i, (n, k) in enumerate(kinds, 1)]
    return Module(name, dir, f"{dir}/{name}", "pysmi", objects=objs)


def test_select_takes_polled_objects_first():
    polled, std, plain = _mib("POLLED-MIB"), _mib("STD-MIB"), _mib("PLAIN-MIB")
    mods = [polled, std, plain]
    vendors = {std.id: "Standards (IETF)", polled.id: "Acme", plain.id: "Acme"}
    usage = Usage(objects={polled.id: {"a"}}, by_ref={polled.id})
    assert select(mods, vendors, usage, {}, cap=1) == {polled.id: {"a"}}
    # then every object of a standard MIB, before anything of a plain vendor MIB
    assert select(mods, vendors, usage, {}, cap=3) == {polled.id: {"a"}, std.id: {"a", "b"}}
    picked = select(mods, vendors, usage, {}, cap=99)
    assert picked == {polled.id: {"a", "b"}, std.id: {"a", "b"}, plain.id: {"a", "b"}}


def test_select_counts_examples_before_the_rest():
    a, b = _mib("A-MIB"), _mib("B-MIB")
    examples = {b.id: {"b": [{"v": "1"}]}}
    assert select([a, b], {}, Usage(), examples, cap=1) == {b.id: {"b"}}


def test_select_skips_what_has_no_page_to_link_to(monkeypatch):
    import mibsite.model as model
    nodes = _mib("NODE-MIB", kinds=(("n", "node"), ("i", "identity"), ("g", "group")))
    assert select([nodes], {}, Usage(), {}, cap=99) == {}  # branches and paperwork, nothing to look up
    no_oid = Module("NO-OID", "_root", "NO-OID", "raw", objects=[Obj("x", None, "scalar")])
    assert select([no_oid], {}, Usage(), {}, cap=99) == {}
    monkeypatch.setattr(model, "MAX_PAGE_OBJECTS", 1)
    big = _mib("BIG-MIB")
    assert select([big], {}, Usage(), {}, cap=99) == {}  # its MIB page shows no objects, so neither do we


def test_select_keeps_the_top_of_the_tree_when_it_runs_out():
    m = Module("T-MIB", "_root", "T-MIB", "pysmi", objects=[
        Obj("deep", "1.3.6.1.4.1.9.1.1.1", "column"), Obj("shallow", "1.3.6.1.4.1.9.1", "table")])
    assert select([m], {}, Usage(), {}, cap=1) == {m.id: {"shallow"}}


def test_object_url_follows_the_mib_label():
    assert object_url(_mib("IF-MIB"), "ifInOctets") == "/object/IF-MIB/ifInOctets/"
    assert object_url(_mib("C-MIB", "cisco"), "cName") == "/object/cisco/C-MIB/cName/"


def test_select_reaches_the_mibs_that_matter_before_the_cap():
    """The cap cuts the last tier off mid-list, so the order MIBs are reached in decides what is covered."""
    big = Module("APPLETALK-MIB", "_root", "_root/APPLETALK-MIB", "pysmi",
                 objects=[Obj(f"at{i}", f"1.3.6.1.2.1.13.{i}", "scalar") for i in range(10)])
    hub = Module("IF-MIB", "_root", "_root/IF-MIB", "pysmi",
                 objects=[Obj(f"if{i}", f"1.3.6.1.2.1.2.{i}", "scalar") for i in range(10)])
    mods = [big, hub]  # APPLETALK-MIB sorts first alphabetically
    vendors = {m.id: "Standards (IETF)" for m in mods}
    assert select(mods, vendors, Usage(), {}, cap=10) == {big.id: {f"at{i}" for i in range(10)}}
    # 1,400 MIBs import IF-MIB and none imports APPLETALK-MIB, so IF-MIB is covered first
    picked = select(mods, vendors, Usage(), {}, cap=10, imported_by={hub.id: 1400})
    assert picked == {hub.id: {f"if{i}" for i in range(10)}}
