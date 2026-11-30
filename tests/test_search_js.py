from conftest import needs_node, read_packed
import json
import subprocess
from pathlib import Path

JS = Path(__file__).parents[1] / "src/mibsite/static/search.js"


@needs_node
def test_js_helpers():
    script = f"""
const s = require({json.dumps(str(JS))});
const dir = ["aa", "ifi", "ifindex", "ip", "zz"];           // a block directory: each block's first key
const rows = [["1.3.6.1.2.1.2.2.1", "ifEntry", 0, false], ["1.3.6.1.2.1.2.2.1.10", "ifInOctets", 0, true]];
const out = {{
  mid: s.pickBlocks(dir, "ifindex"),       // the block starting at the key itself
  spans: s.pickBlocks(dir, "if"),          // a prefix whose matches run across two blocks
  before: s.pickBlocks(dir, "a"),          // sorts before every block's first key
  after: s.pickBlocks(dir, "zzz"),         // the last block may still hold it
  ancestors: s.ancestors("1.3.6.1.2.1.2.2.1.10.5"),
  look: s.oidLookup(rows, "1.3.6.1.2.1.2.2.1.10.5"),
  instance: s.resolve(s.oidLookup(rows, "1.3.6.1.2.1.2.2.1.10.5"), "1.3.6.1.2.1.2.2.1.10.5"),
  belowNode: s.resolve(s.oidLookup([["1.3.6.1.4.1", "enterprises", 0, false]], "1.3.6.1.4.1.2136.2"),
                       "1.3.6.1.4.1.2136.2"),
  oidOrder: ["1.3.6.1.4.1.10", "1.3.6.1.4.1.9"].sort(s.oidCmp),
}};
console.log(JSON.stringify(out));
"""
    res = json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout)
    assert res["mid"] == [2]
    assert res["spans"] == [0, 1, 2]        # "aa" may hold if* at its tail; "ifi" and "ifindex" both begin with "if"
    assert res["before"] == [0]             # block 0 can still hold keys that begin with "a"
    assert res["after"] == [4]
    assert res["ancestors"][:2] == ["1.3.6.1.2.1.2.2.1.10", "1.3.6.1.2.1.2.2.1"]  # deepest first
    assert res["look"]["anc"][1] == "ifInOctets" and res["look"]["exact"] is None
    assert res["instance"]["row"][1] == "ifInOctets" and res["instance"]["instance"] == "5"
    # nothing is ever read below a node, so 1.3.6.1.4.1.2136.2 is not an instance of `enterprises`
    assert res["belowNode"]["row"] is None and res["belowNode"]["branch"][1] == "enterprises"
    assert res["oidOrder"] == ["1.3.6.1.4.1.9", "1.3.6.1.4.1.10"]  # arc order, not string order


@needs_node
def test_js_decodes_python_index(tmp_path):
    from mibsite.model import Module, Obj
    from mibsite.search_index import write_search_index
    objs = [Obj(f"o{i}", f"1.3.6.1.4.1.9.{i}", "scalar") for i in range(300)] + [
        Obj("ifInOctets", "1.3.6.1.2.1.2.2.1.10", "column"), Obj("noOid", None, "scalar")]
    man = write_search_index(tmp_path, [Module("BIG-MIB", "acme", "acme/BIG-MIB", "pysmi", objects=objs)],
                             {}, max_bytes=2_000)
    oid_blocks = [text for _, text in read_packed(tmp_path / "o.bin", man["o"])]
    name_blocks = [text for _, text in read_packed(tmp_path / "n.bin", man["n"])]
    assert len(oid_blocks) > 1 and len(name_blocks) > 1   # several blocks, so the directory is exercised
    script = f"""
const s = require({json.dumps(str(JS))});
const rows = [], names = [];
{json.dumps(oid_blocks)}.forEach(t => rows.push(...s.parseOids(t)));
{json.dumps(name_blocks)}.forEach(t => names.push(...s.parseNames(t)));
console.log(JSON.stringify({{n: s.frontDecode({json.dumps(man["n"]["r"])}),
                             o: s.frontDecode({json.dumps(man["o"]["r"])}), rows, names}}));
"""
    res = json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout)
    assert sorted(r[0] for r in res["rows"]) == sorted(o.oid for o in objs if o.oid)
    assert ["noOid", None, 0, False] in res["names"]  # an object without OID is not shown as a MIB
    assert ["o42", "1.3.6.1.4.1.9.42", 0, False] in res["names"] and ["BIG-MIB", None, 0, True] in res["names"]
    # the root is sorted, which is what makes the binary search legal
    assert res["o"] == sorted(res["o"]) and res["n"] == sorted(res["n"])


def _engine(tmp_path, *queries):
    """Run the browser's own search engine over an index on disk, with fetch reading files."""
    script = f"""
const fs = require("fs"), path = require("path");
const dir = {json.dumps(str(tmp_path))};
global.fetch = (url, opts) => {{
  const f = path.join(dir, url.replace(/^\\//, "").replace(/\\?.*$/, ""));
  if (!fs.existsSync(f)) return Promise.resolve({{ ok: false, status: 404, text: () => Promise.resolve("") }});
  const buf = fs.readFileSync(f);
  const range = opts && opts.headers && opts.headers.Range;   // as the host serves it: a 206 of raw bytes
  if (range) {{
    const m = /bytes=(\\d+)-(\\d+)/.exec(range);
    const part = new Uint8Array(buf.subarray(+m[1], +m[2] + 1));
    return Promise.resolve({{ ok: true, status: 206, arrayBuffer: () => Promise.resolve(part.buffer) }});
  }}
  const t = buf.toString("utf8");
  return Promise.resolve({{ ok: true, status: 200, text: () => Promise.resolve(t),
                           json: () => Promise.resolve(JSON.parse(t)) }});
}};
const s = require({json.dumps(str(JS))});
(async () => {{
  const out = [];
  for (const q of {json.dumps(list(queries))}) out.push(await s.find(q));
  console.log(JSON.stringify(out));
}})();
"""
    res = subprocess.run(["node", "-e", script], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


def _index(tmp_path):
    """Write an index where the engine looks for it: /data/search/, as on the site."""
    from mibsite.model import Module, Obj
    from mibsite.search_index import write_search_index
    ent = Obj("enterprises", "1.3.6.1.4.1", "node")
    smi = Module("SNMPv2-SMI", "_root", "SNMPv2-SMI", "pysmi", objects=[ent])
    bktel = Module("BKTEL-MIB", "bktel", "bktel/BKTEL-MIB", "pysmi", objects=[ent])
    ifmib = Module("IF-MIB", "_root", "IF-MIB", "pysmi", objects=[
        Obj("ifTable", "1.3.6.1.2.1.2.2", "table"), Obj("ifInOctets", "1.3.6.1.2.1.2.2.1.10", "column")])
    inv = [Obj("fastPathInventory", "1.3.6.1.4.1.4413.1.1.13", "node"),
           Obj("agentInventoryTraps", "1.3.6.1.4.1.4413.1.1.13.0", "node"),
           Obj("agentInventoryCardMismatch", "1.3.6.1.4.1.4413.1.1.13.0.1", "notification"),
           Obj("agentInventorySlotUp", "1.3.6.1.4.1.4413.1.1.13.1", "scalar")]
    edge = Module("EdgeSwitch-INVENTORY-MIB", "edgeswitch", "edgeswitch/EdgeSwitch-INVENTORY-MIB", "pysmi", objects=inv)
    netgear = Module("NETGEAR-INVENTORY-MIB", "quanta", "quanta/NETGEAR-INVENTORY-MIB", "pysmi", objects=inv)
    mods = [bktel, edge, ifmib, netgear, smi]
    vendors = {smi.id: "Standards (IETF)", ifmib.id: "Standards (IETF)", bktel.id: "Bktel",
               edge.id: "Broadcom", netgear.id: "Broadcom"}
    write_search_index(tmp_path / "data" / "search", mods, vendors)
    return mods


@needs_node
def test_an_unregistered_subtree_is_not_an_instance(tmp_path):
    """1.3.6.1.4.1.2136.2 used to come back as `enterprises` with instance 2136.2, from whichever of the
    MIBs that re-declare `enterprises` happened to sort first."""
    _index(tmp_path)
    res, = _engine(tmp_path, ".1.3.6.1.4.1.2136.2")
    assert res["best"] is None
    assert res["branch"]["name"] == "enterprises" and res["branch"]["oid"] == "1.3.6.1.4.1"
    assert res["enterprise"] == {"num": "2136", "oid": "1.3.6.1.4.1.2136", "whole": True}
    assert res["vendors"] == [] and res["objects"] == []


@needs_node
def test_an_oid_many_mibs_declare_credits_the_standards_mib(tmp_path):
    _index(tmp_path)
    res, = _engine(tmp_path, "1.3.6.1.4.1")
    assert res["best"]["name"] == "enterprises" and res["best"]["mib"] == "SNMPv2-SMI"
    assert res["best"]["instance"] == ""
    assert "Broadcom" in [v["name"] for v in res["vendors"]]  # the arcs below it, by enterprise number


@needs_node
def test_a_half_typed_arc_finds_the_numbers_it_starts(tmp_path):
    _index(tmp_path)
    res, whole, lookalike = _engine(tmp_path, "1.3.6.1.4.1.441", "1.3.6.1.4.1.4413", "1.3.6.1.4.1.4")
    assert [v["name"] for v in res["vendors"]] == ["Broadcom"]  # 4413 starts with 441
    assert [v["oid"] for v in res["vendors"]] == ["1.3.6.1.4.1.4413"]
    assert sorted(m["name"] for m in res["mibs"]) == ["EdgeSwitch-INVENTORY-MIB", "NETGEAR-INVENTORY-MIB"]
    # 441 is a string prefix of 4413, which is how a half-typed arc finds it at all, but it is not an
    # ancestor: those MIBs are here because their objects matched, not because they are rooted under 441
    assert not any(m["under"] for m in res["mibs"])
    assert all(m["under"] for m in whole["mibs"])          # the whole arc does contain them
    # and a look-alike arc claims nothing: comparing roots as text put every MIB under 4413, 43 and 4526
    # below 1.3.6.1.4.1.4, sorted above whatever had really matched
    assert not any(m["under"] for m in lookalike["mibs"])
    assert [o["oid"] for o in res["objects"]][:2] == ["1.3.6.1.4.1.4413.1.1.13", "1.3.6.1.4.1.4413.1.1.13.0"]
    assert all(o["also"] == 1 for o in res["objects"])  # each declared by both MIBs, listed once


@needs_node
def test_sections_split_vendors_mibs_and_objects(tmp_path):
    _index(tmp_path)
    deep, inst, name = _engine(tmp_path, "1.3.6.1.4.1.4413.1.1.13", "1.3.6.1.2.1.2.2.1.10.5", "broad")
    assert deep["best"]["name"] == "fastPathInventory"
    assert [v["name"] for v in deep["vendors"]] == ["Broadcom"]
    assert sorted(m["name"] for m in deep["mibs"]) == ["EdgeSwitch-INVENTORY-MIB", "NETGEAR-INVENTORY-MIB"]
    assert [o["name"] for o in deep["objects"]] == ["agentInventoryTraps", "agentInventoryCardMismatch",
                                                    "agentInventorySlotUp"]
    assert deep["totals"] == {"vendors": 1, "mibs": 2, "objects": 3, "text": 0}
    # an instance OID still reads as one, because a column can carry an index
    assert inst["best"]["name"] == "ifInOctets" and inst["best"]["instance"] == "5"
    assert inst["best"]["mib"] == "IF-MIB" and inst["branch"] is None
    # a name query reaches the vendor page, which it never used to
    assert [v["name"] for v in name["vendors"]] == ["Broadcom"]
    assert name["mibs"] == [] and name["objects"] == []


@needs_node
def test_a_pasted_fragment_is_completed_against_a_known_root(tmp_path):
    """People paste an OID out of a log, missing its head. "1.4.1.441" shares its leading arcs with the tail
    of 1.3.6.1.4.1, so it stands for 1.3.6.1.4.1.441; a bare number stands for an enterprise arc."""
    from mibsite.model import Module, Obj
    from mibsite.search_index import write_search_index
    objs = [Obj("broadcom", "1.3.6.1.4.1.4413", "node"), Obj("fastPath", "1.3.6.1.4.1.4413.1", "scalar"),
            Obj("ifIndex", "1.3.6.1.2.1.2.2.1.1", "column")]
    mods = [Module("REF-MIB", "edgeswitch", "edgeswitch/REF-MIB", "pysmi", objects=objs)]
    write_search_index(tmp_path / "data" / "search", mods, {mods[0].id: "Broadcom"})
    frag, bare, plain, miss = _engine(tmp_path, "1.4.1.441", "4413", "1.3.6.1.4.1.4413", "2.2.1.1")
    assert frag["completed"] == "1.4.1.441" and frag["query"] == "1.3.6.1.4.1.441"
    assert [m["name"] for m in frag["mibs"]] == ["REF-MIB"]
    assert bare["completed"] == "4413" and bare["best"]["name"] == "broadcom"
    assert "completed" not in plain and plain["best"]["name"] == "broadcom"  # a whole OID is left alone
    # a fragment that overlaps no root by two arcs is not guessed at
    assert "completed" not in miss and miss["best"] is None and not miss["objects"]


@needs_node
def test_block_choice_covers_a_key_that_straddles_a_boundary():
    """The run of rows sharing a searchable key can start inside one block and continue into the next, so
    both must be read. With only the searchable part in the directory this was invisible: the block holding
    `octets` + `ifIn` and the one holding `octets` + `sapEgQosPlcy` both looked like they began at "octets",
    and a search for "octets" never found ifInOctets."""
    script = f"""
const s = require({json.dumps(str(JS))});
const dir = ["aa\\tx", "octets\\tifIn", "octets\\tsapEgQosPlcy", "octs\\ty"];
console.log(JSON.stringify({{
  run: s.pickBlocks(dir, "octets"),
  past: s.pickBlocks(dir, "octs"),
  before: s.pickBlocks(dir, "a"),
  none: s.pickBlocks(dir, "zz"),
}}));
"""
    res = json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout)
    assert res["run"] == [0, 1, 2]   # block 0's tail may hold the start of the run; 1 and 2 hold the rest
    assert res["past"] == [2, 3]
    assert res["before"] == [0]
    assert res["none"] == [3]        # the last block is the only one that could hold it


@needs_node
def test_full_text_finds_an_object_by_what_its_description_says(tmp_path):
    """Nothing indexed the DESCRIPTION prose, so a word that appears only there found nothing at all."""
    from mibsite.model import Module, Obj
    from mibsite.search_index import write_search_index
    objs = [Obj("cpqHeTemperatureCelsius", "1.3.6.1.4.1.232.6.2.6.8.1.4", "column",
                description="The current reading in degrees Celsius, sampled hourly."),
            Obj("sysUpTime", "1.3.6.1.2.1.1.3", "scalar",
                description="Time since the system was last re-initialized."),
            Obj("ifInOctets", "1.3.6.1.2.1.2.2.1.10", "column",
                description="The total number of octets received on the interface.")]
    mods = [Module("T-MIB", "_root", "T-MIB", "pysmi", objects=objs)]
    write_search_index(tmp_path / "data" / "search", mods, {mods[0].id: "Standards (IETF)"})
    prose, prefix, two, miss, named = _engine(
        tmp_path, "sampled", "hour", "degrees sampled", "degrees nonsense", "octets")
    # a word only the description uses, resolved through the object table to a full result
    assert [o["name"] for o in prose["text"]] == ["cpqHeTemperatureCelsius"]
    assert [o["oid"] for o in prose["text"]] == ["1.3.6.1.4.1.232.6.2.6.8.1.4"]
    assert prose["objects"] == []                      # the name says nothing about sampling
    assert [o["name"] for o in prefix["text"]] == ["cpqHeTemperatureCelsius"]   # "hour" reaches "hourly"
    assert [o["name"] for o in two["text"]] == ["cpqHeTemperatureCelsius"]      # both words must appear
    assert miss["text"] == []                          # and one of them does not
    # an object the name search already found is not repeated as a description hit
    assert [o["name"] for o in named["objects"]] == ["ifInOctets"] and named["text"] == []


@needs_node
def test_a_typed_space_still_finds_the_identifier(tmp_path):
    """An identifier holds no spaces, so "power supply" matched no name at all and the objects called
    powerSupplyName came back only as description hits."""
    from mibsite.model import Module, Obj
    from mibsite.search_index import write_search_index
    objs = [Obj("powerSupplyName", "1.3.6.1.4.1.9.1.1", "column", description="Name of the unit."),
            Obj("fanState", "1.3.6.1.4.1.9.1.2", "column", description="State of the power supply fan.")]
    mods = [Module("P-MIB", "_root", "P-MIB", "pysmi", objects=objs)]
    write_search_index(tmp_path / "data" / "search", mods, {mods[0].id: "Standards (IETF)"})
    spaced, joined = _engine(tmp_path, "power supply", "powersupply")
    assert [o["name"] for o in spaced["objects"]] == ["powerSupplyName"]   # the gap is closed for names
    assert [o["name"] for o in spaced["text"]] == ["fanState"]            # and kept apart for the prose
    assert [o["name"] for o in joined["objects"]] == ["powerSupplyName"]  # unchanged with no space typed


@needs_node
def test_a_fragment_from_the_middle_of_a_name_is_found(tmp_path):
    """The substring index held only the suffixes starting at a name's last two word boundaries, so
    ctDiscoveryControlLastDeleteTime answered to "DeleteTime" and not to "trolLast", "ControlLast" or
    "LastDeleteTime". People paste what is in front of them; every fragment is indexed now."""
    from mibsite.model import Module, Obj
    from mibsite.search_index import write_search_index
    objs = [Obj("ctDiscoveryControlLastDeleteTime", "1.3.6.1.4.1.52.4.3.2.20.2.1.9", "column"),
            Obj("cpqDaPhyDrvStatus", "1.3.6.1.4.1.232.3.2.5.1.1.6", "column"),
            Obj("ifInOctets", "1.3.6.1.2.1.2.2.1.10", "column"),
            # contrived, to make a query whose every window the name holds but the whole of which it does not
            Obj("abcdefghAbcdefgh", "1.3.6.1.4.1.52.1", "scalar")]
    mods = [Module("CTRMONXT-MIB", "enterasys", "enterasys/CTRMONXT-MIB", "pysmi", objects=objs)]
    write_search_index(tmp_path / "data" / "search", mods, {mods[0].id: "Enterasys Networks"})
    mid, boundary, long, whole, qdap, octets, absent, unchecked = _engine(
        tmp_path, "trolLast", "DeleteTime", "ControlLastDelete", "ctDiscoveryControlLastDeleteTime",
        "qDaP", "octets", "trolXast", "defghabcdefghabc")
    target = "ctDiscoveryControlLastDeleteTime"
    for res in (mid, boundary, long, whole):
        assert [o["name"] for o in res["objects"]] == [target], res["query"]
    # the result carries the OID, which the old self-contained row had no room for
    assert mid["objects"][0]["oid"] == "1.3.6.1.4.1.52.4.3.2.20.2.1.9"
    assert mid["inside"] == 1 and whole["inside"] == 0   # the whole name is a prefix hit, not a fragment
    assert [o["name"] for o in qdap["objects"]] == ["cpqDaPhyDrvStatus"]
    assert [o["name"] for o in octets["objects"]] == ["ifInOctets"]
    assert absent["objects"] == []                       # a fragment no name holds
    # A fragment longer than the window is cut into windows that must all match, which says nothing about
    # where in the name they match. "defghabcdefghabc" is two windows of "defghabc", which abcdefghAbcdefgh
    # holds -- once. So the resolved name is checked for the whole fragment, and this one is dropped.
    assert unchecked["objects"] == []


@needs_node
def test_a_mib_is_found_by_its_own_hyphenated_name(tmp_path):
    """A query was reduced to its letters and digits before being looked up, on the reasoning that no key in
    the name index holds a separator. Hyphens are in the keys -- almost every MIB name has one, and IF-MIB
    is filed under "if-mib" -- so searching a MIB by its own name found nothing at all."""
    _index(tmp_path)
    full, part, spaced = _engine(tmp_path, "IF-MIB", "NETGEAR-INVENTORY", "power supply")
    assert [m["name"] for m in full["mibs"]] == ["IF-MIB"]
    assert [m["name"] for m in part["mibs"]] == ["NETGEAR-INVENTORY-MIB"]
    # a space is still closed up, since no key holds one: "power supply" must not read a block to keep none
    assert spaced["mibs"] == [] and spaced["objects"] == []


@needs_node
def test_a_word_the_index_cannot_hold_is_not_a_reason_to_find_nothing(tmp_path):
    """The full text stores words as [a-z][a-z0-9]{2,}, so a query word starting with a digit is in no row.
    Intersecting it emptied the whole result set: "802.1D bridge" found nothing where "bridge" found the
    object, which is the same mistake the stop words were given their own list to avoid."""
    from mibsite.model import Module, Obj
    from mibsite.search_index import write_search_index
    objs = [Obj("dot1dBasePort", "1.3.6.1.2.1.17.1.4.1.1", "column",
                description="The port number of the IEEE 802.1D bridge port."),
            Obj("ifSpeed", "1.3.6.1.2.1.2.2.1.5", "column",
                description="An estimate of the interface 10BaseT bandwidth in bits per second.")]
    mods = [Module("BRIDGE-MIB", "_root", "BRIDGE-MIB", "pysmi", objects=objs)]
    write_search_index(tmp_path / "data" / "search", mods, {mods[0].id: "Standards (IETF)"})
    arc, base, plain, miss = _engine(tmp_path, "802.1D bridge", "10baseT bandwidth", "bridge", "802 nonsense")
    assert [o["name"] for o in arc["text"]] == ["dot1dBasePort"] == [o["name"] for o in plain["text"]]
    assert [o["name"] for o in base["text"]] == ["ifSpeed"]
    assert miss["text"] == []   # the words that can be held still all have to appear


def _corpus(tmp_path):
    """A small index with one of everything a query can reach: a hyphenated MIB name, camelCase object
    names, a vendor arc, descriptions, and an object whose name only matches part way in."""
    from mibsite.model import Module, Obj
    from mibsite.search_index import write_search_index
    ifmib = Module("IF-MIB", "_root", "IF-MIB", "pysmi", objects=[
        Obj("ifTable", "1.3.6.1.2.1.2.2", "table", description="A list of interface entries."),
        Obj("ifInOctets", "1.3.6.1.2.1.2.2.1.10", "column",
            description="The total number of octets received on the interface.")])
    cpq = Module("CPQIDA-MIB", "hp", "hp/CPQIDA-MIB", "pysmi", objects=[
        Obj("cpqDaPhyDrvStatus", "1.3.6.1.4.1.232.3.2.5.1.1.6", "column",
            description="Physical drive status, sampled hourly in degrees Celsius.")])
    ctron = Module("CTRMONXT-MIB", "enterasys", "enterasys/CTRMONXT-MIB", "pysmi", objects=[
        Obj("ctDiscoveryControlLastDeleteTime", "1.3.6.1.4.1.52.4.3.2.20.2.1.9", "column",
            description="When the row was last deleted.")])
    mods = [cpq, ctron, ifmib]
    write_search_index(tmp_path / "data" / "search", mods,
                       {ifmib.id: "Standards (IETF)", cpq.id: "HP", ctron.id: "Enterasys Networks"})
    return mods


# Every shape of query the site answers, and the result it must reach. Two "found nothing at all" bugs got
# in -- a MIB could not be found by its own name, and a word the full text cannot hold emptied the result
# set -- and both were one query shape silently returning an empty section while the others still worked.
FINDS = [
    ("IF-MIB", "mibs", "IF-MIB"),                                   # a MIB by its whole hyphenated name
    ("if-mib", "mibs", "IF-MIB"),                                   # and in the case nobody types
    ("CPQIDA", "mibs", "CPQIDA-MIB"),                               # by the start of it
    ("ifInOctets", "objects", "ifInOctets"),                        # an object by its whole name
    ("ifinoct", "objects", "ifInOctets"),                           # by a prefix, case-folded
    ("Octets", "objects", "ifInOctets"),                            # by a fragment at a word boundary
    ("qDaP", "objects", "cpqDaPhyDrvStatus"),                       # by a fragment inside a word
    ("trolLast", "objects", "ctDiscoveryControlLastDeleteTime"),    # and one further in than that
    ("ControlLastDelete", "objects", "ctDiscoveryControlLastDeleteTime"),  # longer than the key window
    ("octets received", "text", "ifInOctets"),                      # words of a description
    ("degrees celsius", "text", "cpqDaPhyDrvStatus"),               # words no name holds
    # an OID in full answers in `best`, not `objects`: what lies below a leaf is nothing
    ("1.3.6.1.2.1.2.2.1.10", "best", "ifInOctets"),
    (".1.3.6.1.2.1.2.2.1.10", "best", "ifInOctets"),                # with the leading dot people paste
    ("1.3.6.1.2.1.2.2.1.10.5", "best", "ifInOctets"),               # an instance of one
    ("1.3.6.1.4.1.232", "objects", "cpqDaPhyDrvStatus"),            # a vendor's arc
    ("1.4.1.232.3", "objects", "cpqDaPhyDrvStatus"),                # pasted out of the middle of one
    ("Enterasys", "vendors", "Enterasys Networks"),                 # a vendor by name
]


@needs_node
def test_every_kind_of_query_finds_something(tmp_path):
    _corpus(tmp_path)
    results = _engine(tmp_path, *[q for q, _, _ in FINDS])
    missing = []
    for (q, section, want), res in zip(FINDS, results):
        found = res[section]
        names = [found["name"]] if section == "best" else [r["name"] for r in found]
        if want not in names:
            missing.append(f"{q!r} -> {section}: {names or 'nothing'}")
    assert not missing, "queries that stopped finding what they should:\n  " + "\n  ".join(missing)
