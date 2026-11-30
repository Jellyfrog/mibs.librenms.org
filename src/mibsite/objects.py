"""Pages for single MIB objects (/object/<MIB>/<name>/) and the OID aliases that point at them.

People search for an object name ("ifInOctets") or a numeric OID ("1.3.6.1.2.1.2.2.1.10"), not for the MIB
that defines it. A MIB page answers both, but only inside a table row that a search engine cannot show as a
result, so each object worth finding also gets a page of its own.

Not every object can: the MIBs hold over a million, and GitHub Pages caps the site at 1 GB. `select()` picks
them in order of how likely someone is to look one up, and stops at MAX_PAGES.
"""
from __future__ import annotations

from collections import defaultdict

from .model import Module
from .symbols import oid_key
from .usage import Usage
from .vendors import is_standard

# How many objects get a page. The budget is GitHub Pages' 1 GB, and the MIB pages and the search index
# already use about 700 MB of it, so this is what is left rather than what would be nice: an object page and
# its OID alias cost ~7.5 KB together, which puts 22,000 of them at ~165 MB. The build prints the total
# against the budget; `mibsite build --object-pages N` overrides this.
MAX_PAGES = 22_000
# kinds that hold or describe data; a plain node or an identity is a branch of the tree, not something to look up
PAGE_KINDS = ("scalar", "column", "table", "row", "notification")


def importance(usage: Usage, imported_by: dict[str, int] | None = None):
    """Sort key for "which MIBs does a budget reach first": most imported, then the ones LibreNMS polls most,
    then the smallest. A MIB that half the tree imports is one people look up, and a small MIB is covered
    completely for the same budget that a 500-object MIB would spend on one subtree.

    Both of the site's budgets order by this, so object pages and substring search cover the same MIBs.
    """
    weight = imported_by or {}

    def key(m: Module) -> tuple:
        return (-weight.get(m.id, 0), -len(usage.objects.get(m.id, ())), len(m.objects), m.name.lower(), m.id)
    return key


def select(mods: list[Module], vendors: dict[str, str], usage: Usage, examples: dict,
           cap: int = MAX_PAGES, imported_by: dict[str, int] | None = None) -> dict[str, set[str]]:
    """Module id -> names of its objects that get a page, in priority order until `cap` is reached:

    1. objects LibreNMS polls (the ones its users see in graphs, and look up by name),
    2. every object of a standard MIB (IF-MIB, ENTITY-MIB, the RFC MIBs: the most searched names there are),
    3. objects with an example value recorded from a test device (the page can show real data),
    4. tables, rows and notifications of the MIBs LibreNMS uses, then of every MIB (the entry points people
       walk a subtree from),
    5. whatever is left, MIB by MIB.

    Which MIBs a tier reaches before the cap matters more than the tiers themselves, because the cap cuts
    the last one off in the middle. `importance` decides that order; passing `imported_by` (module id ->
    how many MIBs import it) is what makes it meaningful, so render_site hands over the symbol table's count.
    """
    rank = importance(usage, imported_by)
    by_id = {m.id: m for m in mods}
    kinds = {m.id: {o.name: o.kind for o in m.objects if o.oid and o.kind in PAGE_KINDS}
             for m in mods if m.shows_objects}
    picked: dict[str, set[str]] = defaultdict(set)
    budget = cap

    def take(mid: str, names) -> None:
        nonlocal budget
        allowed = kinds.get(mid) or {}
        for name in names:
            if budget <= 0:
                return
            if name in allowed and name not in picked[mid]:
                picked[mid].add(name)
                budget -= 1

    def by_oid(mid: str, names) -> list[str]:
        """A MIB's objects in tree order, so a cut-off mid-MIB keeps the top of the tree."""
        order = {o.name: oid_key(o.oid) for o in by_id[mid].objects if o.oid}
        return sorted(names, key=lambda n: (order.get(n, ()), n))

    for mid in sorted(usage.objects, key=lambda i: (-len(usage.objects[i]), i)):
        if mid in by_id:
            take(mid, by_oid(mid, usage.objects[mid]))
    for m in sorted((m for m in mods if is_standard(vendors.get(m.id, ""))), key=rank):
        take(m.id, by_oid(m.id, kinds.get(m.id, {})))
    for mid, values in sorted(examples.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        if mid in by_id:
            take(mid, by_oid(mid, values))
    for group in (usage.modules, {m.id for m in mods}):
        for m in sorted((by_id[i] for i in group if i in by_id), key=rank):
            take(m.id, by_oid(m.id, [n for n, k in (kinds.get(m.id) or {}).items()
                                     if k in ("table", "row", "notification")]))
    for m in sorted(mods, key=rank):
        take(m.id, by_oid(m.id, kinds.get(m.id, {})))
    return {mid: names for mid, names in picked.items() if names}


def object_url(m: Module, name: str) -> str:
    return f"/object/{m.label}/{name}/"


def oid_url(oid: str) -> str:
    return f"/oid/{oid}/"


def pages_of(m: Module, names: set[str]) -> dict[str, str]:
    """Object name -> its page's URL path, for the objects of `m` that have one."""
    return {name: object_url(m, name) for name in names}
