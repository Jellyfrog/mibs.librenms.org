from __future__ import annotations

import re
import time
import urllib.request
from collections import Counter
from pathlib import Path

from .discover import EXTERNAL_DIR, ROOT_DIR
from .model import Module

IANA_URL = "https://www.iana.org/assignments/enterprise-numbers.txt"
ENTERPRISES_OID = "1.3.6.1.4.1"  # IANA private enterprises: the arc below it is a registered vendor number
# Roots worth completing a pasted fragment against, longest first. People paste an OID from the middle of a
# log or a config, and "1.4.1.441" shares its first arcs with the tail of 1.3.6.1.4.1, so it stands for
# 1.3.6.1.4.1.441 and should find what lies under it.
KNOWN_ROOTS = ("1.2.840.10006", "1.3.6.1.2.1", "1.3.6.1.4.1", "1.3.6.1.1", "1.3.6.1.3", "1.3.6.1.5",
               "1.3.6.1.6", "1.0.8802", "1.3.111", "1.3.6.1")
_STANDARDS = [
    ("1.3.6.1.2.", "Standards (IETF)"), ("1.3.6.1.1.", "Standards (IETF)"),
    ("1.3.6.1.3.", "Standards (IETF experimental)"), ("1.3.6.1.5.", "Standards (IETF)"),
    ("1.3.6.1.6.", "Standards (IETF)"), ("1.0.8802.", "Standards (IEEE)"), ("1.3.111.", "Standards (IEEE)"),
    ("1.2.840.10006.", "Standards (IEEE)"), ("0.", "Standards (ITU-T)"),
]


# Display names for the vendors this site names itself, by IANA enterprise number. IANA records the registrant's
# legal name ("HUAWEI Technology Co.,Ltd", "F5 Labs, Inc.", "American Power Conversion Corp."), sometimes with a
# former owner in it ("Nokia (Formerly 'Alcatel-Lucent')"), and it edits those entries from time to time. A slug
# derived from that name both reads badly and moves the page's URL whenever IANA touches the entry, so the
# vendors people search for are named here instead; every other vendor keeps its IANA name. Two numbers may
# share a name on purpose: their MIBs then share one page.
ALIASES: dict[int, str] = {
    2: "IBM",
    9: "Cisco",
    11: "HP",
    43: "3Com",
    52: "Enterasys Networks",
    116: "Hitachi",
    161: "Motorola",
    171: "D-Link",
    193: "Ericsson",
    207: "Allied Telesis",
    232: "Compaq",
    259: "Accton Technology",
    318: "APC",
    476: "Vertiv",
    534: "Eaton",
    562: "Nortel",
    664: "Adtran",
    674: "Dell",
    738: "BATM Advanced Communications",
    789: "NetApp",
    850: "Tripp Lite",
    868: "Transition Networks",
    890: "Zyxel",
    935: "Phoenixtec Power",
    1027: "Mitel",
    1038: "Sagemcom",
    1139: "EMC",
    1271: "Ciena",
    1286: "ECI Telecom",
    1429: "Scientific-Atlanta",
    1588: "Brocade",
    1872: "Alteon Networks",
    1887: "Albis Technologies",
    1916: "Extreme Networks",
    1991: "Brocade (Foundry)",
    2011: "Huawei",
    2021: "UCD-SNMP",
    2272: "Nortel",
    2352: "Ericsson (Redback)",
    2356: "LANCOM Systems",
    2509: "Aviat Networks",
    2544: "ADVA",
    2566: "Rohde & Schwarz",
    2606: "Rittal",
    2620: "Check Point",
    2636: "Juniper Networks",
    3097: "WatchGuard",
    3181: "Microsens",
    3224: "NetScreen",
    3373: "SIAE Microelettronica",
    3375: "F5",
    3570: "Tait Communications",
    3652: "Pan Dacom Direkt",
    3764: "Quantum",
    3902: "ZTE",
    3955: "Linksys",
    4115: "Arris",
    4329: "Siemens",
    4413: "Broadcom",
    4467: "Fibrolan",
    4515: "PacketLight Networks",
    4526: "Netgear",
    4874: "Juniper Networks (Unisphere)",
    4881: "Ruijie Networks",
    5003: "AudioCodes",
    5040: "Wiesemann & Theis",
    5504: "Zhone",
    5951: "Citrix NetScaler",
    6027: "Force10 Networks",
    6296: "DASAN",
    6302: "Vertiv",
    6321: "Calix",
    6486: "Alcatel-Lucent Enterprise",
    6527: "Nokia",
    6574: "Synology",
    6876: "VMware",
    6889: "Avaya",
    7262: "DragonWave",
    7571: "SAF Tehnika",
    7800: "Premier Network",
    8072: "net-snmp",
    8691: "Moxa",
    8708: "Nokia (Lumentis)",
    8741: "SonicWall",
    8744: "Colubris Networks",
    8886: "Raisecom",
    9303: "Waystream",
    9304: "Connection Technology Systems",
    10297: "Advantech",
    10876: "Supermicro",
    11256: "Stormshield",
    11863: "TP-Link",
    12148: "Eltek Energy",
    12356: "Fortinet",
    12394: "Alvarion",
    12740: "EqualLogic",
    13315: "BlueCat Networks",
    13464: "GCOM Technologies",
    13742: "Raritan",
    14179: "Airespace",
    14817: "4RF",
    14823: "Aruba",
    14988: "MikroTik",
    15004: "RuggedCom",
    15397: "Sandvine",
    15983: "Meru Networks",
    16174: "Sensatronics",
    16177: "Westermo",
    17713: "Cambium Networks",
    19046: "Lenovo",
    20916: "AVTECH Software",
    21239: "Geist",
    21296: "Infinera",
    21796: "HW group",
    21839: "ALAXALA Networks",
    22610: "A10 Networks",
    23695: "Peplink",
    25049: "Opengear",
    25053: "Ruckus",
    25461: "Palo Alto Networks",
    25506: "H3C",
    26928: "Aerohive Networks",
    28507: "Gude",
    28557: "Hillstone Networks",
    30065: "Arista Networks",
    30140: "Advantech Czech",
    30826: "SmartOptics",
    34592: "C-Data",
    34774: "Huawei Symantec",
    35265: "Eltex",
    36673: "IP Infusion",
    39406: "Benu Networks",
    40310: "Cumulus Networks",
    41112: "Ubiquiti",
    41916: "Viptela",
    42359: "Versa Networks",
    42397: "Grandstream",
    46262: "Zscaler",
    47196: "HPE",
    48690: "Teltonika",
    49622: "ASRock Rack",
    52642: "FS.com",
}


def parse_enterprise_numbers(text: str) -> dict[int, str]:
    lines = text.splitlines()
    result: dict[int, str] = {}
    for i, line in enumerate(lines[:-1]):
        if line.isdecimal():
            org = lines[i + 1].strip()
            if org:
                result[int(line)] = org
    return result


def load_enterprises(cache_dir: Path, max_age_days: int = 7) -> dict[int, str]:
    cache_dir.mkdir(parents=True, exist_ok=True)
    f = cache_dir / "enterprise-numbers.txt"
    if not f.exists() or time.time() - f.stat().st_mtime > max_age_days * 86400:
        try:
            req = urllib.request.Request(IANA_URL, headers={"User-Agent": "mibsite"})
            with urllib.request.urlopen(req, timeout=60) as r:
                f.write_bytes(r.read())
        except OSError as e:
            print(f"warning: could not download IANA enterprise numbers: {e}")
    return parse_enterprise_numbers(f.read_text(encoding="utf-8", errors="replace")) if f.exists() else {}


def is_standard(vendor: str) -> bool:
    """Whether `classify` gave this MIB one of the standards labels from _STANDARDS. Several parts of the
    build ask this; they must all ask it the same way, or they disagree about the same MIB."""
    return vendor.startswith("Standards (") and vendor.endswith(")")


def credit_rank(m: Module, vendor: str) -> int:
    """Which MIB to credit for a name or an OID that several of them declare: a standards MIB, then one of
    LibreNMS's top-level MIBs, then a vendor's own. Twenty MIBs re-declare `enterprises` at 1.3.6.1.4.1
    because they import it, and the search index, the /oid/ aliases and the object pages must all land on
    the same one or the site contradicts itself about who defines an OID."""
    return 0 if is_standard(vendor) else 1 if m.dir == ROOT_DIR else 2


def credit_key(m: Module, vendor: str, imported_by: dict[str, int] | None = None) -> tuple[int, int]:
    """The order in which MIBs are credited for something several of them declare. `credit_rank` first, then
    the one more MIBs import: 73,963 of the site's names are declared by several MIBs that rank the same,
    among them sysDescr, which RFC1213-MIB and SNMPv2-MIB both define and both as standards MIBs. 147 MIBs
    import SNMPv2-MIB and 5 import RFC1213-MIB, so the one people mean is credited.

    Both the search index and the /oid/ aliases order by this. They must: whoever a search credits for an
    OID is who /oid/<that OID>/ has to open, or the site contradicts itself.
    """
    return (credit_rank(m, vendor), -(imported_by or {}).get(m.id, 0))


# Which of a MIB's objects say where the MIB itself lives. A node or an identity only registers a name in
# the tree, and a MIB may declare dozens of them for other people's subtrees, because SMI gives it no other
# way to write down the path to its own. A notification is no better: IBM-TS3500-MIBv1 hangs its 124
# traps off `{ enterprises 4484 }`, which belongs to Pacific Softworks, while its objects are IBM's. What is
# left is the managed objects, which a MIB does not define anywhere but at home.
_HOME_KINDS = frozenset({"scalar", "column", "table", "row"})


def registration(oid: str) -> str | None:
    """Who the registry says owns `oid`: an IANA private enterprise arc, or a standards subtree."""
    if (n := enterprise_number(oid)) is not None:
        return f"{ENTERPRISES_OID}.{n}"
    for prefix, _ in _STANDARDS:
        if (oid + ".").startswith(prefix):
            return prefix.rstrip(".")
    return None


def _standards_arc(reg: str | None) -> bool:
    return reg is not None and any(reg + "." == prefix for prefix, _ in _STANDARDS)


def _same_authority(a: str | None, b: str | None) -> bool:
    """Whether two registrations answer to the same body. Each enterprise is its own; the standards
    subtrees are one, so a MIB registered in the IETF's experimental arc and defining its objects in a
    standard one has not left IETF space."""
    return a == b or (_standards_arc(a) and _standards_arc(b))


def module_home(m: Module) -> str | None:
    """The registration holding more than half of the MIB's managed objects, if one does -- the part of the
    tree the MIB was written to fill in. It takes a majority and not merely the largest share: short of one,
    a MIB is as likely to be a vendor's own copy of a standard MIB, whose objects are all the standard's."""
    regs = [registration(o.oid) for o in m.objects if o.oid and o.kind in _HOME_KINDS]
    counts = Counter(r for r in regs if r is not None)
    if not counts:
        return None
    reg, n = counts.most_common(1)[0]
    return reg if n * 2 > len(regs) else None


def module_root_oid(m: Module) -> str | None:
    """Where a MIB sits in the OID tree, which decides the vendor it is filed under.

    A MODULE-IDENTITY is the MIB's own word on this, and for most MIBs it is the whole answer. It is not
    always true, though: NETAPP-MIB registers its identity at 1.3.6.1.6.3.789, in the IETF's SNMPv2 arc,
    and puts all 3,203 of its objects under 1.3.6.1.4.1.789, where NetApp's own enterprise arc is. So the
    objects decide which registration -- which authority -- the MIB belongs to, and the identity is taken at
    its word only within that authority.

    Older MIBs often have no identity to ask. The shallowest OID they declare used to stand in for one, but
    an SMIv1 MIB writes out the path to its subtree arc by arc, so that OID is usually a borrowed one on the
    way down from `iso`: JANITZA-MIB declares `system` from RFC 1213 and 98 of its 108 objects under
    1.3.6.1.4.1.34278, and was filed as an IETF standards MIB for it. Keeping to the MIB's own subtree
    answers `janitza`."""
    home = module_home(m)
    identity = next((o.oid for o in m.objects if o.kind == "identity" and o.oid), None)
    if identity and (home is None or _same_authority(registration(identity), home)):
        return identity
    oids = [o.oid for o in m.objects if o.oid and (home is None or (o.oid + ".").startswith(home + "."))]
    return min(oids, key=lambda x: (x.count("."), x)) if oids else None


def enterprise_number(oid: str | None) -> int | None:
    """N for an OID under 1.3.6.1.4.1.N (IANA private enterprises), else None."""
    arcs = (oid or "").split(".")
    if arcs[:6] == ["1", "3", "6", "1", "4", "1"] and len(arcs) > 6 and arcs[6].isdecimal():
        return int(arcs[6])
    return None


def enterprise_name(oid: str | None, enterprises: dict[int, str]) -> str | None:
    """The vendor name for a root OID under 1.3.6.1.4.1.N: this site's name for N, else IANA's."""
    n = enterprise_number(oid)
    if n is None:
        return None
    return ALIASES.get(n) or enterprises.get(n)


def legacy_slugs(modules: list[Module], enterprises: dict[int, str]) -> dict[str, str]:
    """Slug of the IANA name -> slug this site uses, for every renamed vendor among `modules`. The URL the
    page would have had under the IANA name keeps working, as a redirect, and follows IANA's own edits."""
    out: dict[str, str] = {}
    for m in sorted(modules, key=lambda x: x.id):
        n = enterprise_number(module_root_oid(m))
        if n is None or n not in ALIASES or n not in enterprises:
            continue
        old, new = slugify(enterprises[n]), slugify(ALIASES[n])
        # two numbers can share an IANA name; the lowest target wins, so the redirect never flaps
        if old != new and new < out.get(old, new + "z"):
            out[old] = new
    return out


def classify(m: Module, enterprises: dict[int, str]) -> str:
    root = module_root_oid(m)
    if root:
        if name := enterprise_name(root, enterprises):
            return name
        for prefix, label in _STANDARDS:
            if (root + ".").startswith(prefix):
                return label
    if m.dir == EXTERNAL_DIR:
        return "External"
    if m.dir == ROOT_DIR:
        return "Other"
    return m.dir.split("/")[0].replace("-", " ").replace("_", " ").title()


def slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "unknown"
