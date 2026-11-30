from __future__ import annotations

import hashlib
import json
import re

import minify_html
import shutil
from collections import ChainMap, Counter, defaultdict
from dataclasses import dataclass
from multiprocessing import Pool
from pathlib import Path
from urllib.parse import urlparse
from xml.sax.saxutils import escape

from jinja2 import Environment, PackageLoader, select_autoescape
from markupsafe import Markup, escape as html_escape

from . import jsonld
from .discover import EXTERNAL_DIR, ROOT_DIR
from .model import Module, Obj, TextualConvention
from .objects import MAX_PAGES, object_url, oid_url, select
from .parse_pysmi import BASE_MIBS
from .progress import Progress
from .symbols import SymbolTable, build_tree, oid_key
from .usage import Usage
from .vendors import ENTERPRISES_OID, credit_key, enterprise_number, is_standard, module_root_oid, slugify

STATIC = Path(__file__).parent / "static"
ACCESS_ABBR = {"read-only": "RO", "read-write": "RW", "read-create": "RC", "not-accessible": "NA",
               "accessible-for-notify": "AN", "write-only": "WO"}
TIER_LABEL = {"pysmi": "Fully parsed", "netsnmp": "Parsed by net-snmp", "regex": "Partially parsed", "raw": "Unparsed"}
EXTRA_REPO = "https://github.com/librenms/mibs.librenms.org/blob/master/extra-mibs/"


@dataclass
class SiteConfig:
    base_url: str
    librenms_sha: str
    build_date: str
    index_v: str = ""  # content hash of the search manifest; see build.py


def site_root(cfg: SiteConfig) -> str:
    """URL path the site is served under: "" for a domain root, "/repo" for a GitHub project page."""
    return urlparse(cfg.base_url).path.rstrip("/")


def asset_version() -> str:
    """Cache-busting token for /assets: changes whenever any static file changes (a date would pair a cached
    old search.js with a new site.js after a same-day redeploy)."""
    h = hashlib.sha256()
    for f in sorted(STATIC.iterdir()):
        h.update(f.name.encode() + b"\0" + f.read_bytes())
    return h.hexdigest()[:10]


def enum_label(value: str, enums: dict[str, int] | None) -> str:
    """Show an enumerated example value with its name from the MIB: "1" -> "up(1)"."""
    for name, num in (enums or {}).items():
        if str(num) == value:
            return f"{name}({value})"
    return value


def type_link(syntax: str, links: dict[str, str], base: str = "") -> Markup:
    """Syntax text with its leading type name linked to the type's definition when known. `base` prefixes a
    link to a type defined in the MIB itself ("#Tc"), for pages other than that MIB's own."""
    ty = syntax.split(" ")[0]
    if ty not in links:
        return html_escape(syntax)
    href = links[ty]
    return Markup('<a href="{}">{}</a>{}').format(base + href if base and href.startswith("#") else href,
                                                  ty, syntax[len(ty):])


def smi_date(value: str) -> tuple[str, str] | None:
    """SMI ExtUTCTime (LAST-UPDATED/REVISION) -> (ISO 8601 for <time datetime>, YYYY-MM-DD to show).
    Forms: YYMMDDHHMMZ (19YY) and YYYYMMDDHHMMZ."""
    v = (value or "").strip().rstrip("Zz")
    if not v.isdecimal() or len(v) not in (10, 12):
        return None
    if len(v) == 10:
        v = "19" + v
    y, mo, d, h, mi = v[:4], v[4:6], v[6:8], v[8:10], v[10:12]
    if not ("01" <= mo <= "12" and "01" <= d <= "31" and h <= "23" and mi <= "59"):
        return None
    return f"{y}-{mo}-{d}T{h}:{mi}Z", f"{y}-{mo}-{d}"


def make_env(root: str = "", index_v: str = "") -> Environment:
    env = Environment(loader=PackageLoader("mibsite", "templates"), autoescape=select_autoescape(["j2", "html"]),
                      trim_blocks=True, lstrip_blocks=True)
    env.globals.update(jsonld=jsonld, ACCESS_ABBR=ACCESS_ABBR, KIND_LABEL=KIND_LABEL, TIER_LABEL=TIER_LABEL, root=root,
                       asset_v=asset_version(), index_v=index_v)
    env.filters["slug"] = slugify
    env.filters["enum_label"] = enum_label
    env.filters["type_link"] = type_link
    env.filters["smi_date"] = smi_date
    return env


def source_url(m: Module, cfg: SiteConfig) -> str:
    if m.dir == EXTERNAL_DIR:
        return EXTRA_REPO + m.file
    return f"https://github.com/librenms/librenms/blob/{cfg.librenms_sha}/mibs/{m.file}"


META_DESCRIPTION_MAX = 160  # search results show about this much


# Characters XML 1.0 forbids outright. Three MIB descriptions in LibreNMS carry one (a backspace, a 0x06),
# and str.split() does not drop them: it treats only whitespace as whitespace. They would make feed.xml
# unparseable for every reader, so they go where text enters a description.
_FORBIDDEN = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def clip(text: str, limit: int = META_DESCRIPTION_MAX) -> str:
    """Whitespace collapsed, cut at a word boundary to at most `limit` characters ("…" marks a cut)."""
    text = " ".join(_FORBIDDEN.sub("", text).split())
    if len(text) <= limit:
        return text
    cut = text[:limit - 1]
    return (cut.rsplit(" ", 1)[0] if " " in cut else cut).rstrip(" ,;:.-") + "…"


_COPYRIGHT = re.compile(r"\s*\bCopyright\b.*", re.I | re.S)


def summary(m: Module) -> str:
    """The MIB's own description on one line, without the copyright notice many MIBs end it with."""
    return " ".join(_COPYRIGHT.sub("", (m.identity or {}).get("description") or "").split())


def count(n: int, word: str, plural: str | None = None) -> str:
    return f"{n:,} {word if n == 1 else plural or word + 's'}"


def _series(parts: list[str]) -> str:
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]


MAIN_TABLES = 5


def intro(m: Module, vendor: str, root_oid: str | None, imported_by: int, used_objects: int | None,
          example_devices: int) -> dict:
    """A short generated introduction for a MIB page, from facts the build already has (many MIBs describe
    themselves in a few words or not at all). Sentences are plain text; "tables" names the largest tables,
    which the page links to."""
    org = " ".join(((m.identity or {}).get("organization") or "").split())
    if is_standard(vendor):
        who = f"a standard SNMP MIB ({vendor[len('Standards ('):-1]})"
    elif vendor != "Other":
        who = f"an SNMP MIB from {vendor}"
    elif org and len(org) <= 60:
        who = f"an SNMP MIB from {org}"
    else:
        who = "an SNMP MIB"
    sentences = [f"{m.name} is {who}" + (f" under OID {root_oid}." if root_oid else ".")]
    kinds = Counter(o.kind for o in m.objects)
    parts = [count(kinds[k], w) for k, w in (("table", "table"), ("scalar", "scalar"), ("notification", "notification"))
             if kinds[k]]
    if m.objects:
        sentences.append(f"It defines {count(len(m.objects), 'object')}"
                         + (f", including {_series(parts)}" if parts else "") + ".")
    if m.tcs:
        sentences.append(f"It {'also ' if m.objects else ''}defines {count(len(m.tcs), 'textual convention')}.")
    # largest tables first: a column's OID is its table's OID + ".1.N"
    columns = Counter(o.oid.rsplit(".", 2)[0] for o in m.objects if o.kind == "column" and o.oid and o.oid.count(".") > 2)
    tables = sorted((o for o in m.objects if o.kind == "table" and o.oid), key=lambda o: (-columns[o.oid], o.oid))
    after = []
    if imported_by:
        after.append(f"{count(imported_by, 'other MIB')} import{'s' if imported_by == 1 else ''} it.")
    if used_objects:
        after.append(f"LibreNMS uses {used_objects:,} of its objects to monitor devices.")
    elif used_objects == 0:
        after.append("LibreNMS uses this MIB to monitor devices.")
    if example_devices:
        after.append(f"Example values come from {count(example_devices, 'LibreNMS test device')}.")
    return {"sentences": sentences, "tables": [t.name for t in tables[:MAIN_TABLES]], "after": after}


def intro_text(i: dict) -> str:
    tables = [f"Main tables: {', '.join(i['tables'])}."] if i["tables"] else []
    return " ".join(i["sentences"] + tables + i["after"])


def _meta_description(m: Module, vendor: str, about: str = "") -> str:
    """The MIB's own description first (what a searcher wants to read). A short one is followed by the
    generated introduction (without its first sentence, which repeats the name); a missing one is replaced by it."""
    desc = summary(m)
    if not desc:
        return clip(about or f"{m.name} SNMP MIB: {count(len(m.objects), 'object')} with OIDs, types and descriptions.")
    if len(desc) < 80:
        rest = about.split(". ", 1)[1] if ". " in about else f"{count(len(m.objects), 'object')} with OIDs, types and descriptions."
        desc = (desc if desc[-1] in ".!?" else desc + ".") + " " + rest
    return clip(f"{m.name}: {desc}")


MAX_HINT_VALUES = 40  # enumerations listed in a Type tooltip (IANAifType alone has ~280)


def syntax_hint(o: Obj, tcs: dict[str, TextualConvention]) -> str:
    """Tooltip text for the Type cell: the textual convention behind the syntax and the allowed values."""
    lines = []
    tc = tcs.get((o.syntax or "").split(" ")[0])
    if tc:
        lines.append(f"{tc.name}: {tc.syntax or '?'}" + (f", display hint {tc.display_hint}" if tc.display_hint else ""))
    enums = o.enums or (tc.enums if tc else None)
    if enums:
        values = [f"{k}({v})" for k, v in sorted(enums.items(), key=lambda kv: kv[1])]
        if len(values) > MAX_HINT_VALUES:
            values = values[:MAX_HINT_VALUES] + [f"… {len(values) - MAX_HINT_VALUES} more"]
        lines.append(", ".join(values))
    return "\n".join(lines)


def visible_tcs(m: Module, table: SymbolTable, all_tcs: dict[str, TextualConvention]) -> ChainMap:
    """TCs by name as seen from module m: its own first, then those of the modules it imports, then any.
    A ChainMap, so the ~all-TCs dict is shared rather than copied per module."""
    layers = [{t.name: t for t in m.tcs}]
    for modname in m.imports:
        src = table.resolve_module(m, modname)
        if src is not None and src.tcs:
            layers.append({t.name: t for t in src.tcs})
    return ChainMap(*layers, all_tcs)


_DEFINED: dict[str, frozenset[str]] = {}


def defined_names_of(m: Module) -> frozenset[str]:
    """Names a module defines (objects and textual conventions), computed once per module per build:
    a widely imported MIB (SNMPv2-TC, HUAWEI-MIB) is looked up from thousands of pages."""
    if m.id not in _DEFINED:
        _DEFINED[m.id] = frozenset(x.name for x in [*m.objects, *m.tcs])
    return _DEFINED[m.id]


def mib_context(m: Module, table: SymbolTable, vendor: str, examples: dict[str, list], cfg: SiteConfig,
                all_tcs: dict[str, TextualConvention] | None = None, modified: str | None = None,
                used_objects: int | None = None, related: dict | None = None,
                page_objects: set[str] | None = None, used_names: frozenset[str] = frozenset()) -> dict:
    """Template context of a MIB page. used_objects: how many of its objects LibreNMS uses (0: it uses the MIB
    by name only; None: not at all). related: {"mods": [{name, url}], "count": MIBs of the vendor} for the
    "More MIBs from" links. page_objects: names that get a page of their own (objects.select); used_names: the
    object names LibreNMS polls, which those pages mention."""
    root = site_root(cfg)
    imports, defined_in = [], {}  # defined_in: imported symbol -> link to its definition
    for modname, syms in m.imports.items():
        target = table.resolve_module(m, modname)
        names = defined_names_of(target) if target else frozenset()
        links = [(s, f"{root}{target.url}#{s}" if s in names else None) for s in syms]
        defined_in.update((s, h) for s, h in links if h)
        imports.append({"name": modname, "url": target.url if target else None, "symbols": links})
    imported_by = sorted((table.modules[i] for i in table.imported_by.get(m.id, [])), key=lambda x: x.name)
    objs = m.objects if m.shows_objects else []
    tcs = visible_tcs(m, table, all_tcs or {})
    hints = {o.name: h for o in objs if (h := syntax_hint(o, tcs))}
    # Type column: a textual convention links to its definition, here or in the MIB it is imported from
    own_tcs = {t.name for t in m.tcs}
    type_links = {}
    for ty in {(o.syntax or "").split(" ")[0] for o in objs} | {(t.syntax or "").split(" ")[0] for t in m.tcs}:
        if ty in own_tcs:
            type_links[ty] = f"#{ty}"
        elif ty in defined_in:
            type_links[ty] = defined_in[ty]
    root_oid = module_root_oid(m)
    about = intro(m, vendor, root_oid, len(imported_by), used_objects,
                  len({e["f"] for values in examples.values() for e in values}))
    return {
        "m": m, "vendor": vendor, "intro": about, "related": related, "vendor_slug": slugify(vendor), "too_large": not m.shows_objects,
        "tree": build_tree(objs), "unresolved": [o for o in objs if not o.oid], "imports": imports,
        # only what the template shows: whole Modules here would pickle most of the dataset per hub MIB
        "imported_by": [{"name": x.name, "url": x.url, "dir": x.dir} for x in imported_by],
        "notifications": [o for o in objs if o.kind == "notification"],
        "groups": [o for o in objs if o.kind in ("group", "compliance")],
        "examples": examples, "hints": hints, "type_links": type_links, "root_oid": root_oid, "source_url": source_url(m, cfg),
        "description": _meta_description(m, vendor, intro_text(about)), "modified": modified,
        "object_pages": {n: object_url(m, n) for n in sorted(page_objects or ())}, "used_names": used_names,
    }


KIND_LABEL = {"scalar": "Scalar", "column": "Table column", "table": "Table", "row": "Table row",
              "notification": "Notification", "node": "Node", "identity": "Module identity",
              "group": "Object group", "compliance": "Compliance statement"}
_KIND_WORD = {"scalar": "scalar object", "column": "table column", "table": "table", "row": "table row",
              "notification": "notification (trap)"}


def _relations(objs: list[Obj]) -> tuple[dict[str, Obj], dict[str, list[Obj]]]:
    """name -> its parent object, and name -> its direct children, by OID. Only objects of this MIB: the arcs
    above its root belong to other MIBs."""
    by_oid: dict[str, Obj] = {}
    for o in objs:
        if o.oid:
            by_oid.setdefault(o.oid, o)
    parent: dict[str, Obj] = {}
    children: dict[str, list[Obj]] = defaultdict(list)
    for o in sorted((o for o in objs if o.oid), key=lambda o: oid_key(o.oid)):
        arcs = o.oid.split(".")
        for i in range(len(arcs) - 1, 0, -1):
            p = by_oid.get(".".join(arcs[:i]))
            if p is not None and p is not o:
                parent[o.name] = p
                children[p.name].append(o)
                break
    return parent, children


def object_intro(o: Obj, m: Module, vendor: str, parent: Obj | None, used: bool) -> str:
    """A sentence or two about one object, from what the MIB says about it. Many objects have no DESCRIPTION
    at all, and the ones that do rarely open by saying what kind of object they are."""
    words = " ".join(x for x in [o.access if o.kind in ("scalar", "column") else None,
                                 (o.syntax or "").split(" ")[0] or None,
                                 _KIND_WORD.get(o.kind, "object")] if x)
    parts = [f"{o.name} is", ("an " if words[0].lower() in "aeiou" else "a ") + words]
    if parent is not None and o.kind in ("column", "row"):
        parts.append(f"of {parent.name}")
    parts.append(f"in the {m.name} SNMP MIB")
    if is_standard(vendor):
        parts.append(f"({vendor[len('Standards ('):-1]} standard)")
    elif vendor not in ("Other", "External"):
        parts.append(f"from {vendor}")
    out = [" ".join(parts) + (f". Its OID is {o.oid}." if o.oid else ".")]
    if o.status in ("deprecated", "obsolete"):
        out.append(f"The MIB marks it {o.status}.")
    if o.units:
        out.append(f"Its values are in {o.units}.")
    if used:
        out.append("LibreNMS polls this object.")
    return " ".join(out)


def object_commands(o: Obj, m: Module) -> list[str]:
    """net-snmp commands for this object, ready to paste."""
    ref = f"{m.name}::{o.name}"
    if o.kind == "scalar":
        return [f"snmpget -v2c -c <community> <host> {ref}.0", f"snmptranslate -Td {ref}"]
    if o.kind in ("column", "table", "row"):
        return [f"snmpwalk -v2c -c <community> <host> {ref}", f"snmptranslate -Td {ref}"]
    return [f"snmptranslate -Td {ref}"]


def object_description(o: Obj, m: Module, intro: str) -> str:
    """Meta description: what the MIB says about the object, else the generated introduction."""
    desc = " ".join((o.description or "").split())
    head = f"{o.name} ({o.oid}) in {m.name}" if o.oid else f"{o.name} in {m.name}"
    return clip(f"{head}: {desc}" if desc else intro)


MAX_CHILDREN = 24  # listed on an object page; the MIB's OID tree has them all
MAX_SIBLINGS = 6   # kept small on purpose: a few neighbours link the pages together, and 40,000 pages
                   # each carrying a full sibling list would cost more disk than the OID trees do


def object_contexts(ctx: dict, cfg: SiteConfig, root: str):
    """(URL path, template context) for each object page of the MIB whose page context is `ctx`. Built here,
    in the worker that renders the MIB page, because everything an object page needs is in that context."""
    m, pages = ctx["m"], ctx["object_pages"]
    if not pages:
        return
    parents, children = _relations(m.objects)
    defined = defined_names_of(m)
    used = ctx.get("used_names") or frozenset()

    def link(name: str) -> Markup:
        if name in pages:
            return Markup('<a href="{}">{}</a>').format(root + pages[name], name)
        if name in defined:
            return Markup('<a href="{}#{}">{}</a>').format(root + m.url, name, name)
        return Markup("<code>{}</code>").format(name)

    seen = set()
    for o in m.objects:
        if o.name not in pages or o.name in seen:  # a MIB can define one name twice, with different OIDs
            continue
        seen.add(o.name)
        parent = parents.get(o.name)
        kids = children.get(o.name, [])
        sibs = [s for s in children.get(parent.name, []) if s is not o] if parent is not None else []
        hint = (ctx["hints"].get(o.name) or "").split("\n")[0]
        intro = object_intro(o, m, ctx["vendor"], parent, o.name in used)
        yield pages[o.name], {
            "o": o, "m": m, "vendor": ctx["vendor"], "vendor_slug": ctx["vendor_slug"], "parent": parent,
            "children": kids[:MAX_CHILDREN], "more_children": len(kids) if len(kids) > MAX_CHILDREN else 0,
            "siblings": sibs[:MAX_SIBLINGS], "more_siblings": len(sibs) if len(sibs) > MAX_SIBLINGS else 0,
            "examples": ctx["examples"].get(o.name),
            "type_links": ctx["type_links"], "type_note": f"Textual convention {hint}" if hint else "",
            "commands": object_commands(o, m), "intro": intro, "link": link,
            "description": object_description(o, m, intro), "modified": ctx["modified"],
            "snmprec": f"https://github.com/librenms/librenms/blob/{cfg.librenms_sha}/tests/snmpsim/",
        }


def minify(html: str) -> str:
    """Minify a rendered page (~12% smaller); the DOM is unchanged, so scripts and tests see the same tree."""
    return minify_html.minify(html, minify_css=True, minify_js=True, keep_closing_tags=False)


_WORKER: dict = {}


def _init(cfg, out):
    _WORKER.update(env=make_env(site_root(cfg), cfg.index_v), cfg=cfg, out=out)


def _render_mib(ctx: dict) -> tuple[str, list[str], list[tuple[str, str]]]:
    """Render one MIB page and the pages of its objects. Returns (MIB page, object pages, [(OID, its page)]);
    the OID aliases are written by the parent, which can see when two MIBs define the same OID."""
    env, out, cfg = _WORKER["env"], _WORKER["out"], _WORKER["cfg"]
    mib_page = _page(env, out, ctx["m"].url, "mib.html.j2", cfg, **ctx)
    pages, oids = [], []
    for path, octx in object_contexts(ctx, cfg, site_root(cfg)):
        pages.append(_page(env, out, path, "object.html.j2", cfg, **octx))
        if octx["o"].oid:
            oids.append((octx["o"].oid, path))
    return mib_page, pages, oids


def _page(env, out: Path, path: str, template: str, cfg: SiteConfig, **ctx) -> str:
    """Render `template` to the file serving URL `path` ("/x/" -> x/index.html, "/404.html" -> 404.html)."""
    dest = out / path.strip("/") if path.endswith(".html") else out / path.strip("/") / "index.html"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(minify(env.get_template(template).render(cfg=cfg, path=path, **ctx)))
    return path


def _letter(name: str) -> str:
    c = name[:1].upper()
    return c if c.isalpha() else "0-9"


def group_by_date(items: list[dict]) -> list[tuple[str, list]]:
    """[(date, items)] keeping the order the items come in (newest date first)."""
    groups: dict[str, list] = defaultdict(list)
    for it in items:
        groups[it["date"]].append(it)
    return sorted(groups.items(), reverse=True)


def group_by_letter(items, name) -> list[tuple[str, list]]:
    """[(letter, items)] with letters A–Z first and "0-9" last; item order kept within a letter."""
    groups: dict[str, list] = defaultdict(list)
    for it in items:
        groups[_letter(name(it))].append(it)
    return sorted(groups.items(), key=lambda kv: (kv[0] == "0-9", kv[0]))


def vendor_oid(mods: list[Module]) -> str | None:
    """The enterprise OID (1.3.6.1.4.1.N) most of a vendor's MIBs live under, if any."""
    counts = Counter(n for n in (enterprise_number(module_root_oid(m)) for m in mods) if n is not None)
    return f"1.3.6.1.4.1.{counts.most_common(1)[0][0]}" if counts else None


RELATED = 12  # "More MIBs from <vendor>" links on a MIB page


def related_mibs(m: Module, vendor: str, vendor_mods: list[Module]) -> dict | None:
    """MIBs listed under "More MIBs from <vendor>": the ones next to m in the vendor's A–Z list (all of them
    for a small vendor), so every MIB is linked from its neighbours. None for "Other" (no common vendor)."""
    if len(vendor_mods) < 2 or vendor == "Other":
        return None
    i = vendor_mods.index(m)
    others = vendor_mods[i + 1:] + vendor_mods[:i]  # wraps around: the last MIBs link to the first
    if len(others) > RELATED:
        others = others[-RELATED // 2:] + others[:RELATED // 2]
    picked = sorted(others, key=lambda x: (x.name.lower(), x.id))
    return {"mods": [{"name": x.name, "url": x.url} for x in picked], "count": len(vendor_mods)}


def write_redirect(out: Path, cfg: SiteConfig, path: str, target: str, label: str,
                   keep_hash: bool = True) -> tuple[str, str]:
    """A page at URL path `path` that sends visitors and search engines on to `target` (also a URL path).
    No noindex: with the canonical link and the instant refresh, search engines move the old URL's standing
    to the new one. GitHub Pages cannot serve a 301, so the redirect is in the page; see docs/redirects.md
    for the Cloudflare rules that make them real 301s. Returns the pair for redirects.json.

    keep_hash adds the script that carries an #anchor across, and a line to read if neither the refresh nor
    the script runs. The OID aliases pass False: there are tens of thousands of them, an OID URL has no
    anchor to keep, and 200 bytes each is 8 MB of the site."""
    to = escape(site_root(cfg) + target)
    dest = out / path.strip("/") / "index.html"
    dest.parent.mkdir(parents=True, exist_ok=True)
    tail = (f'<script>location.replace("{to}" + location.hash)</script>'
            f'<p>Moved to <a href="{to}">{to}</a>.</p>' if keep_hash else f'<a href="{to}">{to}</a>')
    dest.write_text(
        f'<!doctype html><meta charset="utf-8"><title>{escape(label)} has moved</title>'
        f'<link rel="canonical" href="{escape(cfg.base_url + target)}">'
        f'<meta http-equiv="refresh" content="0; url={to}">' + tail + "\n")
    return path, target


def write_moved_pages(out: Path, mods: list[Module], cfg: SiteConfig) -> list[tuple[str, str]]:
    """Top-level MIBs moved from /mib/_root/NAME/ to /mib/NAME/."""
    return [write_redirect(out, cfg, f"/mib/{ROOT_DIR}/{m.name}/", m.url, m.name) for m in mods]


def usage_stats(mods: list[Module], table: SymbolTable, examples: dict, usage: Usage | None, top: int = 15) -> dict:
    """Numbers for the statistics page: what LibreNMS uses, what other MIBs import, what has test data."""
    usage = usage or Usage()
    by_id = {m.id: m for m in mods}
    used = {i for i in usage.modules if i in by_id}
    objects = {i: s for i, s in usage.objects.items() if i in by_id}
    imported = [(by_id[i], len(src)) for i, src in table.imported_by.items() if i in by_id]
    return {
        "used_mibs": len(used),
        "used_objects": sum(len(s) for s in objects.values()),
        "by_ref": len(usage.by_ref & used), "by_name": len(usage.by_name & used), "by_oid": len(usage.by_oid & used),
        "by_object": len(usage.by_object & used),
        "used_with_examples": sum(1 for i in used if i in examples),
        "top_used": sorted(((by_id[i], len(s)) for i, s in objects.items()), key=lambda x: (-x[1], x[0].name))[:top],
        "top_imported": sorted(imported, key=lambda x: (-x[1], x[0].name))[:top],
        "example_mibs": len(examples),
        "example_objects": sum(len(v) for v in examples.values()),
    }


# OIDs everyone meets: the arcs above every MIB, named as the SMI names them. The /oid/ pages explain them.
OID_NAMES = {
    "1": "iso", "1.0": "standard", "1.2": "member-body", "1.3": "identified-organization", "1.3.6": "dod",
    "1.3.6.1": "internet", "1.3.6.1.1": "directory", "1.3.6.1.2": "mgmt", "1.3.6.1.2.1": "mib-2",
    "1.3.6.1.3": "experimental", "1.3.6.1.4": "private", "1.3.6.1.4.1": "enterprises",
    "1.3.6.1.5": "security", "1.3.6.1.6": "snmpV2", "1.0.8802": "ieee802", "1.3.111": "ieee",
    "1.2.840": "us", "1.2.840.10006": "ieee802dot3",
}
# branch pages, each with the MIBs (or, under enterprises, the vendors) rooted below it
OID_BRANCHES = ["1.3.6.1.2.1", "1.3.6.1.3", "1.3.6.1.4.1", "1.3.6.1.5", "1.3.6.1.6", "1.0.8802", "1.3.111",
                "1.2.840.10006"]
ENTERPRISES = ENTERPRISES_OID
_NUMERIC_OID = re.compile(r"\d+(?:\.\d+)*")
GUIDES = [
    ("/snmp/oids/", "guide_oids.html.j2", "How to read an SNMP OID",
     "What the arcs of an OID such as 1.3.6.1.2.1.2.2.1.10.5 mean, where a vendor's own numbers start, and "
     "how an instance is added to an object's OID."),
    ("/snmp/mib-objects/", "guide_objects.html.j2", "Scalars, tables and traps in a MIB",
     "The kinds of object a MIB defines: scalars, tables with their rows and columns, notifications (traps), "
     "textual conventions, groups and compliance statements."),
    ("/snmp/net-snmp/", "guide_netsnmp.html.j2", "Query a MIB with net-snmp",
     "snmpwalk, snmpget, snmptranslate and snmptable against the MIBs on this site, with the options that "
     "matter and what to do when a name does not resolve."),
    ("/snmp/librenms/", "guide_librenms.html.j2", "How LibreNMS uses MIBs",
     "Why LibreNMS ships thousands of MIB files, what it does and does not read them for, and what adding a "
     "MIB to LibreNMS does and does not change."),
]


def vendor_context(vendor: str, slug: str, vmods: list[Module], usage: Usage, examples: dict,
                   top: int = 10) -> dict:
    """What a vendor page shows beyond the MIB list: its enterprise OID, what LibreNMS polls from it, and the
    LibreNMS device OSes that read its MIBs."""
    oid = vendor_oid(vmods)
    dirs = {m.dir for m in vmods} - {ROOT_DIR, EXTERNAL_DIR}
    oses = sorted(os for os, od in usage.os_dirs.items() if od & dirs)
    used = sorted(((m, len(usage.objects[m.id])) for m in vmods if m.id in usage.objects),
                  key=lambda x: (-x[1], x[0].name))
    n_used = len({m.id for m in vmods if m.id in usage.modules})
    with_examples = sum(1 for m in vmods if m.id in examples)
    sentences = [f"{vendor} has {count(len(vmods), 'SNMP MIB')} in LibreNMS"
                 + (f", under the IANA private enterprise OID {oid}." if oid else ".")]
    if n_used:
        sentences.append(f"LibreNMS polls {n_used} of them.")
    if oses:
        sentences.append(f"{count(len(oses), 'LibreNMS device OS', 'LibreNMS device OSes')} "
                         f"read{'s' if len(oses) == 1 else ''} MIBs from this folder.")
    if with_examples:
        sentences.append(f"{with_examples} {'has' if with_examples == 1 else 'have'} "
                         "example values recorded from test devices.")
    return {"vendor": vendor, "mods": vmods, "oid": oid, "oses": oses[:60], "top_used": used[:top],
            "intro": " ".join(sentences), "groups": group_by_letter(vmods, lambda m: m.name)}


TOP_ENTERPRISES = 150  # vendors listed on /oid/1.3.6.1.4.1/; /vendors/ is the complete index


def oid_branches(mods: list[Module], vendors: dict[str, str]) -> dict[str, dict]:
    """Per branch page: the MIBs rooted under it, or (under enterprises) the vendors, biggest first. The
    enterprises page lists only the largest subtrees, so that it stays a view on the OID tree rather than a
    second copy of /vendors/."""
    roots = [(m, module_root_oid(m)) for m in mods]
    out = {}
    for branch in OID_BRANCHES:
        under = [(m, oid) for m, oid in roots if oid and (oid + ".").startswith(branch + ".")]
        vend: dict[str, list] = defaultdict(list)
        for m, oid in under:
            vend[vendors.get(m.id, "Other")].append(m)
        out[branch] = {
            "oid": branch, "name": OID_NAMES.get(branch, ""), "count": len(under),
            "mibs": sorted(({"name": m.name, "url": m.url, "oid": oid} for m, oid in under),
                           key=lambda x: oid_key(x["oid"])) if branch != ENTERPRISES else [],
            "vendors": sorted(({"name": v, "slug": slugify(v), "count": len(vm),
                                "oid": vendor_oid(vm)} for v, vm in vend.items()),
                              key=lambda x: (-x["count"], x["name"]))[:TOP_ENTERPRISES]
                       if branch == ENTERPRISES else [],
            "more_vendors": max(0, len(vend) - TOP_ENTERPRISES) if branch == ENTERPRISES else 0,
            "parents": [(o, OID_NAMES[o]) for o in OID_NAMES if branch.startswith(o + ".")],
        }
    return out


def changes(mods: list[Module], modified: dict[str, str], vendors: dict[str, str], limit: int = 250) -> list[dict]:
    """The MIB files that changed most recently, newest first: what a reader (or a crawler) sees as new."""
    items = [{"name": m.label, "url": m.url, "date": modified[m.id], "vendor": vendors.get(m.id, "Other"),
              "desc": clip(summary(m), 140)} for m in mods if m.id in modified]
    items.sort(key=lambda x: (x["date"], x["name"]), reverse=True)
    return items[:limit]


FEED_ENTRIES = 50  # a feed reader wants the latest few; /changes/ shows the longer list


def write_feed(out: Path, cfg: SiteConfig, items: list[dict], limit: int = FEED_ENTRIES) -> None:
    """Atom feed of the MIBs that changed most recently."""
    items = items[:limit]
    def entry(x: dict) -> str:
        url = cfg.base_url + x["url"]
        return (f"<entry><title>{escape(x['name'])}</title><link href=\"{escape(url)}\"/>"
                f"<id>{escape(url)}</id><updated>{x['date']}T00:00:00Z</updated>"
                f"<summary>{escape(x['desc'] or x['name'])}</summary></entry>")
    updated = (items[0]["date"] if items else cfg.build_date) + "T00:00:00Z"
    (out / "feed.xml").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<feed xmlns="http://www.w3.org/2005/Atom">'
        '<title>LibreNMS MIB Browser - recently changed MIBs</title>'
        f'<link href="{escape(cfg.base_url)}/feed.xml" rel="self"/>'
        f'<link href="{escape(cfg.base_url)}/changes/"/>'
        f'<id>{escape(cfg.base_url)}/feed.xml</id><updated>{updated}</updated>'
        '<author><name>LibreNMS</name></author>'
        + "".join(entry(x) for x in items) + "</feed>\n")


SITEMAP_CHUNK = 40_000  # URLs per sitemap file (the format allows 50,000)


def write_sitemaps(out: Path, cfg: SiteConfig, sections: list[tuple[str, list[str]]],
                   lastmod: dict[str, str], chunk: int = SITEMAP_CHUNK) -> list[str]:
    """One sitemap file per section, split into chunks, with /sitemap.xml as the index over them."""
    def urlset(paths: list[str]) -> str:
        return ('<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                + "".join(f"<url><loc>{escape(cfg.base_url + p)}</loc>"
                          + (f"<lastmod>{lastmod[p]}</lastmod>" if p in lastmod else "") + "</url>"
                          for p in paths) + "</urlset>\n")
    files = []
    for name, paths in sections:
        parts = [paths[i:i + chunk] for i in range(0, len(paths), chunk)]
        for n, part in enumerate(parts, 1):
            f = f"sitemap-{name}.xml" if len(parts) == 1 else f"sitemap-{name}-{n}.xml"
            (out / f).write_text(urlset(part))
            dates = [lastmod[p] for p in part if p in lastmod]
            files.append((f, max(dates) if dates else ""))
    (out / "sitemap.xml").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        + "".join(f"<sitemap><loc>{escape(cfg.base_url)}/{f}</loc>"
                  + (f"<lastmod>{d}</lastmod>" if d else "") + "</sitemap>" for f, d in files)
        + "</sitemapindex>\n")
    return [f for f, _ in files]


def write_oid_aliases(out: Path, cfg: SiteConfig, oids: list[tuple[str, str, tuple[int, int]]]) -> int:
    """/oid/<OID>/ -> the page of the object with that OID. Several MIBs define the same OID (a vendor copy of
    a standard table, two revisions of one MIB); the best-credited MIB wins (vendors.credit_key, the same
    order the search index gives such a row), then the first by path, so the alias does not move between
    builds and search and /oid/ never disagree about who defines an OID."""
    best: dict[str, str] = {}
    for oid, path, rank in sorted(oids, key=lambda x: (x[2], x[1])):
        if _NUMERIC_OID.fullmatch(oid):  # a lenient parse can leave something that is no OID; not a URL
            best.setdefault(oid, path)
    for oid, path in best.items():
        write_redirect(out, cfg, oid_url(oid), path, oid, keep_hash=False)
    return len(best)

def render_site(out: Path, modules: list[Module], table: SymbolTable, vendors: dict[str, str], examples: dict,
                cfg: SiteConfig, jobs: int, usage: Usage | None = None,
                modified: dict[str, str] | None = None, vendor_redirects: dict[str, str] | None = None,
                object_cap: int = MAX_PAGES) -> list[str]:
    """Write the site to `out`; returns the page paths that belong in the sitemap. modified: module id -> date
    (YYYY-MM-DD) its MIB file last changed, for <lastmod>, the pages' dateModified and /changes/.
    vendor_redirects: slug a vendor page had before -> its slug now (vendors.legacy_slugs).
    object_cap: how many objects may get a page of their own (see objects.select)."""
    modified = modified or {}
    out.mkdir(parents=True, exist_ok=True)
    (out / ".mibsite-output").write_text("generated by mibsite\n")
    assets = out / "assets"
    assets.mkdir(exist_ok=True)
    for f in STATIC.iterdir():
        shutil.copy2(f, assets / f.name)

    mods = sorted(modules, key=lambda m: (m.name.lower(), m.id))
    all_tcs = {t.name: t for m in mods for t in m.tcs}
    # keyed by slug, the page path: IANA names that differ only in case (6527/7483 "Nokia (formerly/Formerly
    # 'Alcatel-Lucent')") share one page, shown under the first of their names
    by_vendor: dict[str, list[Module]] = defaultdict(list)
    vendor_name: dict[str, str] = {}
    for m in mods:
        name = vendors.get(m.id, "Other")
        slug = slugify(name)
        by_vendor[slug].append(m)
        vendor_name[slug] = min(vendor_name.get(slug, name), name)
    usage = usage or Usage()

    def used_objects(m: Module) -> int | None:
        return len(usage.objects[m.id]) if m.id in usage.objects else 0 if m.id in usage.modules else None

    weight = table.import_counts()
    selected = select(mods, vendors, usage, examples, object_cap, weight)
    contexts = [mib_context(m, table, vendors.get(m.id, "Other"), examples.get(m.id, {}), cfg, all_tcs,
                            modified.get(m.id), used_objects(m), related_mibs(m, vendors.get(m.id, "Other"),
                                         by_vendor[slugify(vendors.get(m.id, "Other"))]),
                            selected.get(m.id), frozenset(usage.objects.get(m.id, ())))
                for m in mods]
    mib_pages, object_pages, oids = [], [], []
    object_dates: dict[str, str] = {}  # an object page is as old as the MIB file that defines it
    with Pool(jobs or None, initializer=_init, initargs=(cfg, out)) as pool:
        progress = Progress("MIB pages", len(contexts))
        for ctx, (mib_page, objs, mib_oids) in zip(contexts, pool.imap(_render_mib, contexts, chunksize=8)):
            mib_pages.append(mib_page)
            object_pages.extend(objs)
            if date := modified.get(ctx["m"].id):
                object_dates.update(dict.fromkeys(objs, date))
            rank = credit_key(ctx["m"], vendors.get(ctx["m"].id, ""), weight)
            oids.extend((oid, path, rank) for oid, path in mib_oids)
            progress.step()
        progress.close()
    print(f"  {len(object_pages):,} object pages, {write_oid_aliases(out, cfg, oids):,} OID aliases")

    env = make_env(site_root(cfg), cfg.index_v)
    mib_groups = group_by_letter(mods, lambda m: m.name)
    letters = [letter for letter, _ in mib_groups]
    stats = {"modules": len(mods), "objects": sum(len(m.objects) for m in mods), "vendors": len(by_vendor),
             "tiers": dict(Counter(m.tier for m in mods)), "examples": len(examples),
             "object_pages": len(object_pages)}
    vendor_list = sorted(((vendor_name[s], s, vm) for s, vm in by_vendor.items()), key=lambda v: v[0].lower())

    vendor_cards = [{"name": v, "slug": s, "count": len(vm), "oid": vendor_oid(vm)} for v, s, vm in vendor_list]
    top_vendors = sorted((c for c in vendor_cards if c["name"] != "Other"), key=lambda c: -c["count"])[:20]

    used = usage_stats(mods, table, examples, usage, top=12)
    popular = [{"m": m, "vendor": vendors.get(m.id, "Other"),
                "desc": clip(summary(m), 110)} for m, _ in used["top_used"]]
    recent = changes(mods, modified, vendors)
    core = [_page(env, out, "/", "home.html.j2", cfg, stats=stats, letters=letters, top_vendors=top_vendors,
                  popular=popular, used_mibs=used["used_mibs"], guides=GUIDES),
            _page(env, out, "/mibs/", "letters.html.j2", cfg, groups=mib_groups, vendors=vendors),
            _page(env, out, "/vendors/", "vendors.html.j2", cfg,
                  groups=group_by_letter(vendor_cards, lambda c: c["name"])),
            _page(env, out, "/search/", "search.html.j2", cfg),
            _page(env, out, "/about/", "about.html.j2", cfg, stats=stats, guides=GUIDES),
            _page(env, out, "/snmp/", "guides.html.j2", cfg, guides=GUIDES),
            _page(env, out, "/oid/", "oid_index.html.j2", cfg, names=OID_NAMES, branches=OID_BRANCHES),
            _page(env, out, "/changes/", "changes.html.j2", cfg, items=recent,
                  groups=group_by_date(recent))]
    for path, template, title, description in GUIDES:
        core.append(_page(env, out, path, template, cfg, heading=title, summary_text=description, guides=GUIDES))
    branches = oid_branches(mods, vendors)
    for branch in OID_BRANCHES:
        core.append(_page(env, out, oid_url(branch), "oid_branch.html.j2", cfg, b=branches[branch]))
    problem = [m for m in mods if m.tier != "pysmi" and m.name not in BASE_MIBS]  # base MIBs: net-snmp by design
    core.append(_page(env, out, "/stats/", "stats.html.j2", cfg, stats=stats, problem=problem,
                      usage=usage_stats(mods, table, examples, usage)))
    vendor_paths = [_page(env, out, f"/vendors/{slug}/", "vendor.html.j2", cfg,
                          **vendor_context(vendor, slug, vmods, usage, examples))
                    for vendor, slug, vmods in vendor_list]
    _page(env, out, "/404.html", "404.html.j2", cfg)
    write_feed(out, cfg, recent)

    redirects = write_moved_pages(out, [m for m in mods if m.dir == ROOT_DIR], cfg)
    for old, new in sorted((vendor_redirects or {}).items()):
        if new in by_vendor and old not in by_vendor:  # a live page never gets a redirect written over it
            redirects.append(write_redirect(out, cfg, f"/vendors/{old}/", f"/vendors/{new}/", vendor_name[new]))
    (out / "redirects.json").write_text(json.dumps(
        {"note": "URL paths this site redirects, oldest first. docs/redirects.md turns them into real 301s.",
         "redirects": [{"from": a, "to": b} for a, b in redirects]}, indent=1) + "\n")

    host = urlparse(cfg.base_url).hostname or ""
    if not site_root(cfg):  # a custom domain serves from "/"; project pages need no CNAME file
        (out / "CNAME").write_text(host + "\n")
    (out / "robots.txt").write_text(f"User-agent: *\nAllow: /\nSitemap: {cfg.base_url}/sitemap.xml\n")
    lastmod = {m.url: modified[m.id] for m in mods if m.id in modified} | object_dates
    for _, slug, vmods in vendor_list:  # a list page changes when one of its MIBs does
        if dates := [modified[m.id] for m in vmods if m.id in modified]:
            lastmod[f"/vendors/{slug}/"] = max(dates)
    if modified:
        lastmod.update(dict.fromkeys(("/", "/mibs/", "/vendors/", "/changes/"), max(modified.values())))
    write_sitemaps(out, cfg, [("core", core), ("mibs", mib_pages), ("vendors", vendor_paths),
                              ("objects", object_pages)], lastmod)
    return [*core, *mib_pages, *vendor_paths, *object_pages]
