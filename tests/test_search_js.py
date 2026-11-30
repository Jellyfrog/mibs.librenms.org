from conftest import needs_node
import json
import subprocess
from pathlib import Path

JS = Path(__file__).parents[1] / "src/mibsite/static/search.js"


@needs_node
def test_js_helpers():
    script = f"""
const s = require({json.dumps(str(JS))});
const rows = [["1.3.6.1.2.1.2.2.1", "ifEntry", 0, false], ["1.3.6.1.2.1.2.2.1.10", "ifInOctets", 0, true]];
const out = {{
  names: s.pickNameShards(["", "i", "if", "ifi", "ip"], "if"),
  namesShort: s.pickNameShards(["", "i", "if", "ifi", "ip"], "i"),
  oids: s.pickOidShards(["", "1.3.6.1", "1.3.6.1.2.1.2", "1.3.6.1.4"], "1.3.6.1.2.1.2.2.1.10.5"),
  partialArc: s.pickOidShards(["1.3.6.1.4.1", "1.3.6.1.4.1.4413", "1.3.6.1.4.1.4413.1", "1.3.6.1.4.1.9"],
                              "1.3.6.1.4.1.441"),
  wholeArc: s.pickOidShards(["1.3.6.1.4.1.9", "1.3.6.1.4.1.9.1", "1.3.6.1.4.1.97", "1.3.6.1.4.1.99"],
                            "1.3.6.1.4.1.9"),
  look: s.oidLookup(rows, "1.3.6.1.2.1.2.2.1.10.5"),
  instance: s.resolve(s.oidLookup(rows, "1.3.6.1.2.1.2.2.1.10.5"), "1.3.6.1.2.1.2.2.1.10.5"),
  belowNode: s.resolve(s.oidLookup([["1.3.6.1.4.1", "enterprises", 0, false]], "1.3.6.1.4.1.2136.2"),
                       "1.3.6.1.4.1.2136.2"),
  oidOrder: ["1.3.6.1.4.1.10", "1.3.6.1.4.1.9"].sort(s.oidCmp),
}};
console.log(JSON.stringify(out));
"""
    res = json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout)
    assert res["names"] == ["if", "ifi"]
    assert res["namesShort"] == ["i", "if", "ip", "ifi"]  # shortest prefixes first
    assert res["oids"] == {"above": ["1.3.6.1.2.1.2", "1.3.6.1", ""], "below": []}
    # a half-typed arc still reaches the shards of every number it starts, shallowest first
    assert res["partialArc"] == {"above": ["1.3.6.1.4.1"],
                                "below": ["1.3.6.1.4.1.4413", "1.3.6.1.4.1.4413.1"]}
    # a descendant of the query comes before a shard that merely starts with the same digits, or a search
    # for Cisco (enterprise 9) answers out of enterprise 97
    assert res["wholeArc"] == {"above": ["1.3.6.1.4.1.9"],
                               "below": ["1.3.6.1.4.1.9.1", "1.3.6.1.4.1.97", "1.3.6.1.4.1.99"]}
    assert res["look"]["anc"][1] == "ifInOctets" and res["look"]["exact"] is None
    assert res["instance"]["row"][1] == "ifInOctets" and res["instance"]["instance"] == "5"
    # nothing is ever read below a node, so 1.3.6.1.4.1.2136.2 is not an instance of `enterprises`
    assert res["belowNode"]["row"] is None and res["belowNode"]["branch"][1] == "enterprises"
    assert res["oidOrder"] == ["1.3.6.1.4.1.9", "1.3.6.1.4.1.10"]  # arc order, not string order


@needs_node
def test_js_decodes_python_index(tmp_path):
    from mibsite.model import Module, Obj
    from mibsite.search_index import write_search_index
    objs = [Obj(f"o{i}", f"1.3.6.1.4.1.9.{i}", "scalar") for i in range(300)] + [Obj("ifInOctets", "1.3.6.1.2.1.2.2.1.10", "column"),
            Obj("noOid", None, "scalar")]
    write_search_index(tmp_path, [Module("BIG-MIB", "acme", "acme/BIG-MIB", "pysmi", objects=objs)], {}, max_bytes=2_000)
    o_prefixes = sorted(p.stem if p.stem != "_" else "" for p in (tmp_path / "o").iterdir())
    script = f"""
const fs = require("fs"), s = require({json.dumps(str(JS))});
const dir = {json.dumps(str(tmp_path))};
const man = JSON.parse(fs.readFileSync(dir + "/manifest.json", "utf8"));
const o = s.frontDecode(man.o), n = s.frontDecode(man.n);
const rows = [];
o.forEach(p => rows.push(...s.parseOids(p, fs.readFileSync(dir + "/o/" + (p || "_") + ".txt", "utf8"))));
const names = [];
n.forEach(p => names.push(...s.parseNames(fs.readFileSync(dir + "/n/" + (p || "_") + ".txt", "utf8"))));
console.log(JSON.stringify({{o, rows, names}}));
"""
    res = json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout)
    assert res["o"] == o_prefixes
    assert sorted(r[0] for r in res["rows"]) == sorted(o.oid for o in objs if o.oid)
    assert ["noOid", None, 0, False] in res["names"]  # an object without OID is not shown as a MIB
    assert ["o42", "1.3.6.1.4.1.9.42", 0, False] in res["names"] and ["BIG-MIB", None, 0, True] in res["names"]


def _engine(tmp_path, *queries):
    """Run the browser's own search engine over an index on disk, with fetch reading files."""
    script = f"""
const fs = require("fs"), path = require("path");
const dir = {json.dumps(str(tmp_path))};
global.fetch = (url) => {{
  const f = path.join(dir, url.replace(/^\\//, ""));
  if (!fs.existsSync(f)) return Promise.resolve({{ ok: false, text: () => Promise.resolve("") }});
  const t = fs.readFileSync(f, "utf8");
  return Promise.resolve({{ ok: true, text: () => Promise.resolve(t), json: () => Promise.resolve(JSON.parse(t)) }});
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
    res, = _engine(tmp_path, "1.3.6.1.4.1.441")
    assert [v["name"] for v in res["vendors"]] == ["Broadcom"]  # 4413 starts with 441
    assert [v["oid"] for v in res["vendors"]] == ["1.3.6.1.4.1.4413"]
    assert sorted(m["name"] for m in res["mibs"]) == ["EdgeSwitch-INVENTORY-MIB", "NETGEAR-INVENTORY-MIB"]
    assert all(m["under"] for m in res["mibs"])  # their root OID begins with the query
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
    assert deep["totals"] == {"vendors": 1, "mibs": 2, "objects": 3}
    # an instance OID still reads as one, because a column can carry an index
    assert inst["best"]["name"] == "ifInOctets" and inst["best"]["instance"] == "5"
    assert inst["best"]["mib"] == "IF-MIB" and inst["branch"] is None
    # a name query reaches the vendor page, which it never used to
    assert [v["name"] for v in name["vendors"]] == ["Broadcom"]
    assert name["mibs"] == [] and name["objects"] == []
