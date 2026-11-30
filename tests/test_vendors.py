from mibsite.model import Module, Obj
from mibsite.vendors import (ALIASES, classify, legacy_slugs, module_home, module_root_oid,
                             parse_enterprise_numbers, slugify)

IANA = """PRIVATE ENTERPRISE NUMBERS

Decimal
| Organization
| | Contact
| | | Email
| | | |
0
  Reserved
    Internet Assigned Numbers Authority
      iana&iana.org
9
  ciscoSystems
    Dave Jones
      davej&cisco.com
2636
  Juniper Networks, Inc.
    Juniper
      x&juniper.net
"""


def test_parse():
    e = parse_enterprise_numbers(IANA)
    assert e[9] == "ciscoSystems" and e[2636] == "Juniper Networks, Inc." and e[0] == "Reserved"


def _m(dir, objs, name="X-MIB"):
    return Module(name, dir, f"{dir}/{name}", "pysmi", objects=objs)


def test_classify():
    e = parse_enterprise_numbers(IANA)
    # 2636 is aliased: the site names the vendor itself, IANA's legal name is not used
    assert classify(_m("juniper/junos", [Obj("r", "1.3.6.1.4.1.2636.3", "identity")]), e) == "Juniper Networks"
    assert classify(_m("x", [Obj("r", "1.3.6.1.4.1.424242.1", "identity")]), e) == "X"  # unknown number, no IANA entry
    assert classify(_m("_root", [Obj("ifMIB", "1.3.6.1.2.1.31", "identity")]), e) == "Standards (IETF)"
    assert classify(_m("_root", [Obj("lldp", "1.0.8802.1.1.2", "identity")]), e) == "Standards (IEEE)"
    assert classify(_m("hp", []), e) == "Hp"
    assert classify(_m("_root", []), e) == "Other"
    assert classify(_m("_external", []), e) == "External"
    assert classify(_m("acme", [Obj("r", "1.3.6.1.4.1.424242", "node")]), e) == "Acme"


def test_root_oid_prefers_identity():
    m = _m("x", [Obj("a", "1.3.6.1.4.1.9.9", "node"), Obj("id", "1.3.6.1.4.1.9.9.1", "identity")])
    assert module_root_oid(m) == "1.3.6.1.4.1.9.9.1"


def _cols(root, n, kind="column"):
    return [Obj(f"c{i}", f"{root}.{i}", kind) for i in range(n)]


def test_root_oid_follows_the_objects_not_the_borrowed_arcs():
    # JANITZA-MIB: SMIv1, no MODULE-IDENTITY, writes out the path to its own subtree arc by arc and copies
    # RFC 1213's system group. The shallowest OID it declares is the borrowed one.
    m = _m("janitza", [Obj("iso", "1", "node"), Obj("org", "1.3", "node"), Obj("system", "1.3.6.1.2.1.1", "node"),
                       Obj("janitza", "1.3.6.1.4.1.34278", "node"),
                       *_cols("1.3.6.1.2.1.1", 3, "scalar"), *_cols("1.3.6.1.4.1.34278.1", 20, "scalar")])
    assert module_root_oid(m) == "1.3.6.1.4.1.34278"
    assert module_home(m) == "1.3.6.1.4.1.34278"


def test_root_oid_overrides_an_identity_in_another_authoritys_arc():
    # NETAPP-MIB registers its identity under the IETF's SNMPv2 arc and defines everything under its own.
    m = _m("netapp", [Obj("id", "1.3.6.1.6.3.789", "identity"), Obj("netapp", "1.3.6.1.4.1.789", "node"),
                      *_cols("1.3.6.1.4.1.789.1.1", 9)])
    assert module_root_oid(m) == "1.3.6.1.4.1.789"


def test_root_oid_keeps_an_identity_within_one_authority():
    # IPV6-TCP-MIB is registered in the IETF's experimental arc and augments the standard tcp group. Its
    # objects say nothing about ownership that its own identity does not, so the identity stands.
    m = _m("_root", [Obj("id", "1.3.6.1.3.86", "identity"), Obj("t", "1.3.6.1.2.1.6.16", "table"),
                     Obj("e", "1.3.6.1.2.1.6.16.1", "row"), *_cols("1.3.6.1.2.1.6.16.1", 6)])
    assert module_root_oid(m) == "1.3.6.1.3.86"


def test_root_oid_leaves_a_vendored_copy_of_a_standard_mib_alone():
    # Half the MIBs that sit in a vendor's directory under a standards label belong there: the vendor ships
    # its own copy of the standard MIB, and every object in it is the standard's.
    m = _m("quanta", [Obj("id", "1.3.6.1.2.1.82", "identity"), *_cols("1.3.6.1.2.1.82.1.1", 12)])
    assert module_root_oid(m) == "1.3.6.1.2.1.82"


def test_a_registry_of_names_has_no_home():
    # NETGEAR-REF-MIB and its like declare nothing but nodes, for several vendors' subtrees. There is no
    # object to judge them by, so they keep the answer the shallowest declaration gives.
    m = _m("netgear", [Obj("broadcom", "1.3.6.1.4.1.4413", "identity"), *_cols("1.3.6.1.4.1.4526", 40, "node")])
    assert module_home(m) is None
    assert module_root_oid(m) == "1.3.6.1.4.1.4413"


def test_no_home_without_a_majority():
    m = _m("x", [*_cols("1.3.6.1.4.1.1.1", 5), *_cols("1.3.6.1.4.1.2.1", 5)])
    assert module_home(m) is None


def test_slugify():
    assert slugify("Juniper Networks, Inc.") == "juniper-networks-inc"
    assert slugify("Standards (IETF)") == "standards-ietf"


def test_aliases_are_sane():
    assert len(ALIASES) == len({(n, name) for n, name in ALIASES.items()})
    for n, name in ALIASES.items():
        assert isinstance(n, int) and n > 0
        assert name == name.strip() and slugify(name), name


def test_legacy_slugs_follow_the_iana_name():
    e = parse_enterprise_numbers(IANA)
    mods = [_m("juniper", [Obj("r", "1.3.6.1.4.1.2636.3", "identity")]),
            _m("cisco", [Obj("r", "1.3.6.1.4.1.9.1", "identity")]),
            _m("_root", [Obj("r", "1.3.6.1.2.1.31", "identity")])]
    # "Juniper Networks, Inc." -> juniper-networks-inc, the slug the page had before it was named "Juniper Networks"
    assert legacy_slugs(mods, e) == {"juniper-networks-inc": "juniper-networks", "ciscosystems": "cisco"}
    assert legacy_slugs(mods, {}) == {}  # no IANA names, so no page ever had those slugs
