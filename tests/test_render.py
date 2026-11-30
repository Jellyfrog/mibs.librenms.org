from mibsite.model import Module, Obj
from mibsite.usage import Usage
from conftest import canon
from mibsite.render import SiteConfig, render_site
from mibsite.symbols import SymbolTable


def test_render_site(tmp_path):
    good = Module("GOOD-MIB", "_root", "GOOD-MIB", "pysmi", imports={"SNMPv2-SMI": ["enterprises"]},
                  identity={"organization": "Example Org", "contact": "noc", "description": "A <test> MIB.",
                            "last_updated": "202601010000Z", "revisions": [{"date": "2026-01-01 00:00", "description": "Init"}]},
                  objects=[Obj("goodMIB", "1.3.6.1.4.1.99999", "identity"),
                           Obj("goodName", "1.3.6.1.4.1.99999.1", "scalar", "DisplayString", "read-only", "current",
                               description="The name.")])
    smi = Module("SNMPv2-SMI", "_root", "SNMPv2-SMI", "netsnmp", objects=[Obj("enterprises", "1.3.6.1.4.1", "node")])
    raw = Module("NOT-A-MIB", "acme", "acme/NOT-A-MIB", "raw", errors=["No ASN.1 module definition"])
    mods = [good, smi, raw]
    table = SymbolTable(mods)
    vendors = {"_root/GOOD-MIB": "Example", "_root/SNMPv2-SMI": "Standards (IETF)", "acme/NOT-A-MIB": "Acme"}
    examples = {"_root/GOOD-MIB": {"goodName": [{"v": "w", "t": "OCTET STRING", "i": "0", "f": "acme"}]}}
    cfg = SiteConfig("https://mibs.example.org", "abc1234def", "2026-11-14")
    pages = render_site(tmp_path, mods, table, vendors, examples, cfg, jobs=1,
                        usage=Usage(objects={"_root/GOOD-MIB": {"goodName"}}, by_ref={"_root/GOOD-MIB"}))
    stats_page = canon((tmp_path / "stats/index.html").read_text())
    assert "<th>MIBs LibreNMS uses<td>1" in stats_page.replace("</th>", "")
    assert "1 of 1" in stats_page  # the referenced MIB has example values
    assert 'href="/mib/SNMPv2-SMI/">SNMPv2-SMI</a><td>1 MIBs' in stats_page.replace("</td>", "")  # imported by GOOD-MIB

    page = canon((tmp_path / "mib/GOOD-MIB/index.html").read_text())
    assert "<title>GOOD-MIB" in page
    assert 'href="https://mibs.example.org/mib/GOOD-MIB/" rel="canonical"' in page
    assert 'id="goodName"' in page and "1.3.6.1.4.1.99999.1" in page
    assert '<table class="tt">' in page
    assert "<th>Example" in page and '<td class="exv"><code title="OCTET STRING · instance .0 · acme">w' in page  # first example inline
    assert 'data-d="0" data-k="identity" id="goodMIB"' in page and 'data-d="1" data-k="scalar" id="goodName"' in page
    assert '<tr class="r br" data-d="0" data-k="identity" id="goodMIB"><td class="tn"><a href="#goodMIB">goodMIB</a><td class="o">1.3.6.1.4.1.99999<tr' in page  # no badge element, no empty trailing cells
    assert page.count('<tr class="dr" hidden>') == 1  # only goodName has details; goodMIB has none
    assert page.count("Example values from LibreNMS test devices") == 1  # table only for objects with examples
    assert 'href="https://github.com/librenms/librenms/blob/abc1234def/tests/snmpsim/acme.snmprec"' in page
    assert "A &lt;test&gt; MIB." in page
    assert 'href="/mib/SNMPv2-SMI/"' in page
    assert '"@type":"BreadcrumbList"' in page.replace(" ", "")
    assert "github.com/librenms/librenms/blob/abc1234def/mibs/GOOD-MIB" in page
    raw_page = canon((tmp_path / "mib/acme/NOT-A-MIB/index.html").read_text())
    assert "No ASN.1 module definition" not in raw_page  # parse status is not shown to users
    assert "cannot show an OID tree" in raw_page
    assert "Show full MIB" in page and "Fully parsed" not in page
    assert "Statistics" in page
    letters = canon((tmp_path / "mibs/index.html").read_text())
    assert 'id="letter-G"' in letters and "GOOD-MIB" in letters
    vendors_page = canon((tmp_path / "vendors/index.html").read_text())
    assert "Example" in vendors_page
    assert 'id="letter-E"' in vendors_page and 'id="letter-S"' in vendors_page
    assert vendors_page.index('id="letter-A"') < vendors_page.index('id="letter-E"')
    assert (tmp_path / "vendors/example/index.html").exists()
    assert "https://mibs.example.org/sitemap-mibs.xml" in (tmp_path / "sitemap.xml").read_text()
    assert "https://mibs.example.org/mib/GOOD-MIB/" in (tmp_path / "sitemap-mibs.xml").read_text()
    assert "Sitemap: https://mibs.example.org/sitemap.xml" in (tmp_path / "robots.txt").read_text()
    assert (tmp_path / "CNAME").read_text().strip() == "mibs.example.org"
    assert (tmp_path / "assets/style.css").exists() and (tmp_path / "404.html").exists()
    assert "/mib/GOOD-MIB/" in pages


def test_render_under_subpath(tmp_path):
    import re
    good = Module("GOOD-MIB", "_root", "GOOD-MIB", "pysmi", imports={"SNMPv2-SMI": ["enterprises"]},
                  objects=[Obj("goodMIB", "1.3.6.1.4.1.99999", "identity")])
    smi = Module("SNMPv2-SMI", "_root", "SNMPv2-SMI", "netsnmp", objects=[Obj("enterprises", "1.3.6.1.4.1", "node")])
    mods = [good, smi]
    cfg = SiteConfig("https://user.github.io/mibs.example.org", "abc", "2026-11-14")
    render_site(tmp_path, mods, SymbolTable(mods), {}, {}, cfg, jobs=1)
    for f in tmp_path.rglob("*.html"):
        bad = [u for u in re.findall(r'(?:href|src|action)="(/[^"]*)"', canon(f.read_text()))
               if not u.startswith("/mibs.example.org/")]
        assert bad == [], f"{f}: {bad}"
    page = canon((tmp_path / "mib/GOOD-MIB/index.html").read_text())
    assert 'href="/mibs.example.org/mib/SNMPv2-SMI/"' in page
    assert 'data-root="/mibs.example.org"' in page
    assert 'href="https://user.github.io/mibs.example.org/mib/GOOD-MIB/" rel="canonical"' in page
    assert not (tmp_path / "CNAME").exists()


def test_huge_mib_gets_page_without_tree(tmp_path, monkeypatch):
    import mibsite.model as model
    monkeypatch.setattr(model, "MAX_PAGE_OBJECTS", 1)
    big = Module("BIG-MIB", "acme", "acme/BIG-MIB", "regex",
                 objects=[Obj("a", "1.3.6.1.4.1.9", "node"), Obj("b", "1.3.6.1.4.1.9.1", "scalar")])
    render_site(tmp_path, [big], SymbolTable([big]), {}, {}, SiteConfig("https://x.test", "abc", "2026-11-14"), jobs=1)
    page = canon((tmp_path / "mib/acme/BIG-MIB/index.html").read_text())
    assert "does not show the OID tree" in page and '<table class="tt">' not in page


def test_vendor_names_differing_in_case_share_one_page(tmp_path):
    a = Module("A-MIB", "nokia", "nokia/A-MIB", "pysmi")
    b = Module("B-MIB", "nokia", "nokia/B-MIB", "pysmi")
    vendors = {a.id: "Nokia (formerly 'Alcatel-Lucent')", b.id: "Nokia (Formerly 'Alcatel-Lucent')"}
    render_site(tmp_path, [a, b], SymbolTable([a, b]), vendors, {}, SiteConfig("https://x.test", "abc", "2026-11-14"), jobs=1)
    page = canon((tmp_path / "vendors/nokia-formerly-alcatel-lucent/index.html").read_text())
    assert "A-MIB" in page and "B-MIB" in page


def test_enum_label():
    from mibsite.render import enum_label
    assert enum_label("1", {"up": 1, "down": 2}) == "up(1)"
    assert enum_label("7", {"up": 1}) == "7" and enum_label("x", None) == "x"


def test_syntax_hint():
    from mibsite.model import TextualConvention
    from mibsite.render import syntax_hint
    tcs = {"InterfaceIndex": TextualConvention("InterfaceIndex", "Integer32 (1..2147483647)", display_hint="d")}
    assert syntax_hint(Obj("ifIndex", "1.1", "column", "InterfaceIndex"), tcs) == "InterfaceIndex: Integer32 (1..2147483647), display hint d"
    assert syntax_hint(Obj("st", "1.2", "column", "INTEGER", enums={"down": 2, "up": 1}), {}) == "up(1), down(2)"
    many = syntax_hint(Obj("t", "1.3", "column", "INTEGER", enums={f"v{i}": i for i in range(100)}), {})
    assert many.endswith("… 60 more")
    assert syntax_hint(Obj("n", "1.4", "scalar", "Integer32"), {}) == ""


def test_top_level_mibs_leave_a_redirect_at_the_old_url(tmp_path):
    m = Module("TOP-MIB", "_root", "TOP-MIB", "pysmi", objects=[Obj("t", "1.3.6.1.4.1.9", "node")])
    render_site(tmp_path, [m], SymbolTable([m]), {}, {}, SiteConfig("https://x.test/p", "abc", "d"), jobs=1)
    assert (tmp_path / "mib/TOP-MIB/index.html").exists()
    old = (tmp_path / "mib/_root/TOP-MIB/index.html").read_text()
    assert 'url=/p/mib/TOP-MIB/' in old and 'location.replace("/p/mib/TOP-MIB/" + location.hash)' in old


def test_imports_table_and_type_links(tmp_path):
    from mibsite.model import TextualConvention
    tc_mib = Module("TC-MIB", "_root", "TC-MIB", "pysmi", objects=[Obj("tcRoot", "1.3.6.1.4.1.5", "node")],
                    tcs=[TextualConvention("InterfaceIndexOrZero", "Integer32 (0..2147483647)")])
    user = Module("USER-MIB", "_root", "USER-MIB", "pysmi", imports={"TC-MIB": ["InterfaceIndexOrZero", "nope"]},
                  objects=[Obj("u", "1.3.6.1.4.1.6", "scalar", "InterfaceIndexOrZero")])
    mods = [tc_mib, user]
    render_site(tmp_path, mods, SymbolTable(mods), {}, {}, SiteConfig("https://x.test", "abc", "d"), jobs=1)
    page = canon((tmp_path / "mib/USER-MIB/index.html").read_text())
    assert '<a href="/mib/TC-MIB/#InterfaceIndexOrZero">InterfaceIndexOrZero</a>' in page  # imports table + Type column
    assert page.count('href="/mib/TC-MIB/#InterfaceIndexOrZero"') == 2
    assert "#nope" not in page  # not defined in TC-MIB: no link
    tc_page = canon((tmp_path / "mib/TC-MIB/index.html").read_text())
    assert 'id="InterfaceIndexOrZero"' in tc_page


def test_smi_date():
    from mibsite.render import smi_date
    assert smi_date("200006140000Z") == ("2000-06-14T00:00Z", "2000-06-14")
    assert smi_date("9809281000Z") == ("1998-09-28T10:00Z", "1998-09-28")
    assert smi_date("garbage") is None and smi_date("201313010000Z") is None


def test_seo_titles_descriptions_and_lastmod(tmp_path):
    import json
    import re
    long_desc = "The MIB module for managing widgets. " * 10
    good = Module("GOOD-MIB", "_root", "GOOD-MIB", "pysmi", identity={"description": long_desc},
                  objects=[Obj("goodMIB", "1.3.6.1.4.1.99999", "identity")])
    bare = Module("BARE-MIB", "acme", "acme/BARE-MIB", "pysmi", objects=[Obj("b", "1.3.6.1.4.1.5", "node")])
    mods = [good, bare]
    pages = render_site(tmp_path, mods, SymbolTable(mods), {good.id: "Example"}, {},
                        SiteConfig("https://x.test", "abc", "d"), jobs=1, modified={good.id: "2025-03-04"})
    page = canon((tmp_path / "mib/GOOD-MIB/index.html").read_text())
    assert "<title>GOOD-MIB – SNMP MIB (1.3.6.1.4.1.99999) | LibreNMS</title>" in page
    desc = re.search(r'<meta content="([^"]*)" name="description"', page).group(1)
    assert desc.startswith("GOOD-MIB: The MIB module for managing widgets.") and desc.endswith("…") and len(desc) <= 160
    article = [json.loads(j) for j in re.findall(r'<script type="application/ld\+json">(.*?)</script>', page)][1]
    assert article["dateModified"] == "2025-03-04" and article["publisher"] == {"@id": "https://www.librenms.org/#org"}
    bare_page = canon((tmp_path / "mib/acme/BARE-MIB/index.html").read_text())
    assert "<title>BARE-MIB – SNMP MIB (1.3.6.1.4.1.5) | LibreNMS</title>" in bare_page
    assert 'content="BARE-MIB is an SNMP MIB under OID 1.3.6.1.4.1.5. It defines 1 object." name="description"' in bare_page
    assert "dateModified" not in bare_page
    sitemap = (tmp_path / "sitemap-mibs.xml").read_text()
    assert "<loc>https://x.test/mib/GOOD-MIB/</loc><lastmod>2025-03-04</lastmod></url>" in sitemap
    assert "<loc>https://x.test/mib/acme/BARE-MIB/</loc></url>" in sitemap
    descriptions = set()
    for p in pages:
        if p.startswith("/mib/"):
            continue
        html = canon((tmp_path / p.strip("/") / "index.html").read_text())
        descriptions.add(re.search(r'<meta content="([^"]*)" name="description"', html).group(1))
    assert len(descriptions) == len([p for p in pages if not p.startswith("/mib/")])  # no two pages share one
    assert any(d.startswith("All 2 SNMP MIBs") for d in descriptions)


def test_clip():
    from mibsite.render import clip
    assert clip("short  text") == "short text"
    assert clip("one two three four", 12) == "one two…"
    assert clip("x" * 20, 10) == "x" * 9 + "…"


def test_home_page_has_popular_mibs_and_about_text(tmp_path):
    import re
    good = Module("GOOD-MIB", "_root", "GOOD-MIB", "pysmi",
                  identity={"description": "Widgets on a device. Copyright (c) 2009 IETF Trust and others."},
                  objects=[Obj("goodMIB", "1.3.6.1.4.1.99999", "identity")])
    render_site(tmp_path, [good], SymbolTable([good]), {}, {}, SiteConfig("https://x.test", "abc", "d"), jobs=1,
                usage=Usage(objects={good.id: {"goodMIB"}}))
    home = canon((tmp_path / "index.html").read_text())
    assert "Popular MIBs" in home and '<a href="/mib/GOOD-MIB/">GOOD-MIB</a>' in home
    assert "Widgets on a device." in home and "Copyright" not in home
    assert "What a MIB is" in home and 'href="/about/"' in home
    about = canon((tmp_path / "about/index.html").read_text())
    assert "About the LibreNMS MIB Browser" in about and "Where the content comes from" in about
    text = re.sub(r"<[^>]+>", " ", home.split("<main>")[1].split("</main>")[0])
    assert len(text.split()) >= 250


def test_home_meta_description_length(tmp_path):
    import re
    m = Module("GOOD-MIB", "_root", "GOOD-MIB", "pysmi", objects=[Obj("goodMIB", "1.3.6.1.4.1.99999", "identity")])
    render_site(tmp_path, [m], SymbolTable([m]), {}, {}, SiteConfig("https://x.test", "abc", "d"), jobs=1)
    desc = re.search(r'<meta content="([^"]*)" name="description"', canon((tmp_path / "index.html").read_text())).group(1)
    assert desc.startswith("Browse all 1 SNMP MIBs in LibreNMS from 1 vendors:") and 140 <= len(desc) <= 160


def test_json_ld(tmp_path):
    import json
    import re
    good = Module("GOOD-MIB", "_root", "GOOD-MIB", "pysmi", identity={"description": "Has </script> in it."},
                  objects=[Obj("goodMIB", "1.3.6.1.4.1.99999", "identity")])
    render_site(tmp_path, [good], SymbolTable([good]), {good.id: "Example"}, {},
                SiteConfig("https://x.test", "abc", "d"), jobs=1, modified={good.id: "2025-01-02"})

    def blocks(path):
        html = (tmp_path / path).read_text()
        return [json.loads(j) for j in re.findall(r'<script type="?application/ld\+json"?>(.*?)</script>', html, re.S)]

    graph = blocks("index.html")[0]["@graph"]
    site = next(x for x in graph if x["@type"] == "WebSite")
    assert site["@id"] == "https://x.test/#website" and site["description"].startswith("Browse all 1 SNMP MIBs")
    assert site["potentialAction"]["target"] == "https://x.test/search/?q={search_term_string}"
    assert any(x["@type"] == "Organization" for x in graph)
    mib = blocks("mib/GOOD-MIB/index.html")
    assert [b["@type"] for b in mib] == ["BreadcrumbList", "TechArticle"]
    assert mib[1]["isPartOf"] == {"@id": "https://x.test/#website"} and mib[1]["dateModified"] == "2025-01-02"
    assert "</script>" in mib[1]["description"]  # escaped in the HTML, intact as JSON
    vendor = blocks("vendors/example/index.html")
    assert vendor[0]["@type"] == "CollectionPage" and vendor[0]["mainEntity"]["numberOfItems"] == 1
    assert vendor[0]["mainEntity"]["itemListElement"][0]["url"] == "https://x.test/mib/GOOD-MIB/"
    assert vendor[1]["itemListElement"][-1]["item"] == "https://x.test/vendors/example/"
    assert blocks("mibs/index.html")[0]["@type"] == "CollectionPage"
    assert blocks("vendors/index.html")[0]["@type"] == "CollectionPage"


def test_short_description_gets_a_full_stop_before_the_facts():
    from mibsite.render import _meta_description
    m = Module("S-MIB", "s", "s/S-MIB", "pysmi", identity={"description": "Enterprise-subtree for Stulz devices"})
    assert _meta_description(m, "Stulz") == "S-MIB: Enterprise-subtree for Stulz devices. 0 objects with OIDs, types and descriptions."
    about = "S-MIB is an SNMP MIB from Stulz. It defines 3 objects."
    assert _meta_description(m, "Stulz", about) == "S-MIB: Enterprise-subtree for Stulz devices. It defines 3 objects."
    m.identity["description"] = "Done."
    assert _meta_description(m, "Stulz").startswith("S-MIB: Done. 0 objects")


def test_rows_leave_out_only_trailing_empty_cells(tmp_path):
    m = Module("R-MIB", "_root", "R-MIB", "pysmi", objects=[
        Obj("rRoot", "1.3.6.1.4.1.7", "node"),
        Obj("rAcc", "1.3.6.1.4.1.7.1", "scalar", "Integer32", "read-only", "current"),
        Obj("rOld", "1.3.6.1.4.1.7.2", "scalar", "Integer32", None, "deprecated")])
    render_site(tmp_path, [m], SymbolTable([m]), {}, {}, SiteConfig("https://x.test", "abc", "d"), jobs=1,
                object_cap=0)  # no object pages, so no detail row follows a row
    page = canon((tmp_path / "mib/R-MIB/index.html").read_text())
    assert '<td class="o">1.3.6.1.4.1.7.1<td class="syn">Integer32<td><span class="acc">RO</span><tr' in page
    assert '<td class="o">1.3.6.1.4.1.7.2<td class="syn">Integer32<td><td><span class="st">deprecated</span></table>' in page


def test_intro_related_and_list_lastmod(tmp_path):
    objs = [Obj("ups", "1.3.6.1.4.1.318", "node"), Obj("upsTable", "1.3.6.1.4.1.318.1", "table"),
            Obj("upsEntry", "1.3.6.1.4.1.318.1.1", "row"), Obj("upsA", "1.3.6.1.4.1.318.1.1.1", "column"),
            Obj("upsB", "1.3.6.1.4.1.318.1.1.2", "column"), Obj("smallTable", "1.3.6.1.4.1.318.2", "table"),
            Obj("smallEntry", "1.3.6.1.4.1.318.2.1", "row"), Obj("smallA", "1.3.6.1.4.1.318.2.1.1", "column"),
            Obj("upsName", "1.3.6.1.4.1.318.3", "scalar"), Obj("upsTrap", "1.3.6.1.4.1.318.0.1", "notification")]
    main = Module("APC-MIB", "apc", "apc/APC-MIB", "pysmi", objects=objs)
    others = [Module(f"APC{i:02d}-MIB", "apc", f"apc/APC{i:02d}-MIB", "pysmi", imports={"APC-MIB": ["ups"]})
              for i in range(20)]
    loner = Module("LONE-MIB", "_root", "LONE-MIB", "pysmi", objects=[Obj("l", "1.3.6.1.4.1.9", "node")])
    mods = [main, *others, loner]
    vendors = {m.id: "APC" for m in [main, *others]}
    examples = {main.id: {"upsName": [{"v": "x", "t": "OCTET STRING", "i": "0", "f": "apc_a"},
                                      {"v": "y", "t": "OCTET STRING", "i": "0", "f": "apc_b"}]}}
    render_site(tmp_path, mods, SymbolTable(mods), vendors, examples, SiteConfig("https://x.test", "abc", "d"), jobs=1,
                usage=Usage(objects={main.id: {"upsName", "upsA"}}),
                modified={main.id: "2025-01-01", others[3].id: "2025-06-01", loner.id: "2024-01-01"})
    page = canon((tmp_path / "mib/apc/APC-MIB/index.html").read_text())
    intro = page.split('<p class="intro">')[1].split('<div class="summary-grid">')[0].removesuffix("</p>")
    assert intro == ("APC-MIB is an SNMP MIB from APC under OID 1.3.6.1.4.1.318. It defines 10 objects, including 2 tables, "
                     '1 scalar and 1 notification. Main tables: <a href="#upsTable">upsTable</a>, <a href="#smallTable">'
                     "smallTable</a>. 20 other MIBs import it. LibreNMS uses 2 of its objects to monitor devices. "
                     "Example values come from 2 LibreNMS test devices.")
    related = page.split("More MIBs from APC</h2>")[1].split("</section>")[0]
    assert related.count("<li>") == 12 and "APC00-MIB" in related and "APC19-MIB" in related and "APC-MIB<" not in related
    assert 'href="/vendors/apc/">All 21 MIBs from APC' in related
    assert "More MIBs from" not in canon((tmp_path / "mib/LONE-MIB/index.html").read_text())  # vendor "Other"
    small = canon((tmp_path / "mib/apc/APC05-MIB/index.html").read_text())
    assert "1 other MIB imports" not in small and "LibreNMS uses" not in small
    sitemap = (tmp_path / "sitemap-vendors.xml").read_text()
    assert "<loc>https://x.test/vendors/apc/</loc><lastmod>2025-06-01</lastmod>" in sitemap
    assert "<loc>https://x.test/</loc><lastmod>2025-06-01</lastmod>" in (tmp_path / "sitemap-core.xml").read_text()
    assert "<loc>https://x.test/stats/</loc></url>" in (tmp_path / "sitemap-core.xml").read_text()
    old = (tmp_path / "mib/_root/LONE-MIB/index.html").read_text()
    assert "noindex" not in old and 'rel="canonical"' in old
    assert "<h1>Find SNMP MIBs, objects and OIDs</h1>" in canon((tmp_path / "search/index.html").read_text())


def test_intro_textual_conventions():
    from mibsite.model import TextualConvention
    from mibsite.render import intro, intro_text
    tcs = [TextualConvention("A"), TextualConvention("B")]
    only_tcs = Module("TC-MIB", "_root", "TC-MIB", "pysmi", tcs=tcs)
    assert intro_text(intro(only_tcs, "Other", None, 0, None, 0)) == "TC-MIB is an SNMP MIB. It defines 2 textual conventions."
    both = Module("B-MIB", "_root", "B-MIB", "pysmi", objects=[Obj("b", "1.3.6.1.4.1.9.1", "scalar")], tcs=tcs)
    assert "It defines 1 object, including 1 scalar. It also defines 2 textual conventions." in intro_text(
        intro(both, "Standards (IETF)", "1.3.6.1.4.1.9", 1, None, 0))


def _if_mib():
    return Module("IF-MIB", "_root", "IF-MIB", "pysmi", objects=[
        Obj("ifTable", "1.3.6.1.2.1.2.2", "table"),
        Obj("ifEntry", "1.3.6.1.2.1.2.2.1", "row", indexes=["ifIndex"]),
        Obj("ifIndex", "1.3.6.1.2.1.2.2.1.1", "column", "InterfaceIndex", "read-only", "current"),
        Obj("ifOperStatus", "1.3.6.1.2.1.2.2.1.8", "column", "INTEGER", "read-only", "current",
            enums={"up": 1, "down": 2}),
        Obj("ifInOctets", "1.3.6.1.2.1.2.2.1.10", "column", "Counter32", "read-only", "current",
            units="octets", description="The total number of octets received on the interface."),
    ])


def test_object_page(tmp_path):
    import json
    import re
    m = _if_mib()
    examples = {m.id: {"ifInOctets": [{"v": "4210", "t": "Counter32", "i": "5", "f": "cisco-asr"}]}}
    pages = render_site(tmp_path, [m], SymbolTable([m]), {m.id: "Standards (IETF)"}, examples,
                        SiteConfig("https://x.test", "sha123", "d"), jobs=1, modified={m.id: "2025-07-08"},
                        usage=Usage(objects={m.id: {"ifInOctets"}}, by_ref={m.id}))
    page = canon((tmp_path / "object/IF-MIB/ifInOctets/index.html").read_text())
    assert "<title>ifInOctets – 1.3.6.1.2.1.2.2.1.10 – IF-MIB | LibreNMS</title>" in page
    assert 'href="https://x.test/object/IF-MIB/ifInOctets/" rel="canonical"' in page
    assert ("ifInOctets is a read-only Counter32 table column of ifEntry in the IF-MIB SNMP MIB "
            "(IETF standard). Its OID is 1.3.6.1.2.1.2.2.1.10. Its values are in octets. "
            "LibreNMS polls this object.") in page
    assert "The total number of octets received on the interface." in page
    desc = re.search(r'<meta content="([^"]*)" name="description"', page).group(1)
    assert desc == ("ifInOctets (1.3.6.1.2.1.2.2.1.10) in IF-MIB: The total number of octets received on "
                    "the interface.")
    assert "snmpwalk -v2c -c &lt;community> &lt;host> IF-MIB::ifInOctets" in page  # minified entities
    assert "snmptranslate -Td IF-MIB::ifInOctets" in page
    assert '<a href="/object/IF-MIB/ifEntry/">ifEntry</a>' in page  # parent
    assert '<a href="/object/IF-MIB/ifIndex/">ifIndex</a>' in page  # sibling
    assert '<a href="/mib/IF-MIB/#ifInOctets">in the OID tree</a>' in page
    assert "<code>4210</code>" in page and "sha123/tests/snmpsim/cisco-asr.snmprec\" rel=\"nofollow\">cisco-asr" in page
    assert '<time datetime="2025-07-08">' in page
    ld = [json.loads(j) for j in re.findall(r'<script type="application/ld\+json">(.*?)</script>', page)]
    assert [b["@type"] for b in ld] == ["BreadcrumbList", "DefinedTerm"]
    assert ld[1]["inDefinedTermSet"] == {"@type": "DefinedTermSet", "name": "IF-MIB",
                                         "url": "https://x.test/mib/IF-MIB/"}
    assert [c["name"] for c in ld[0]["itemListElement"]] == ["MIBs", "Standards (IETF)", "IF-MIB", "ifInOctets"]
    # a table row lists its columns; an enumeration lists its values
    row = canon((tmp_path / "object/IF-MIB/ifEntry/index.html").read_text())
    assert "<h2>Columns</h2>" in row and '<a href="/object/IF-MIB/ifInOctets/">ifInOctets</a>' in row
    assert "ifEntry is a table row of ifTable in the IF-MIB SNMP MIB" in row
    status = canon((tmp_path / "object/IF-MIB/ifOperStatus/index.html").read_text())
    assert "<h2>Values</h2>" in status and "<code>1</code> up" in status
    # the OID tree links to the page, and the OID alias redirects to it
    mib_page = canon((tmp_path / "mib/IF-MIB/index.html").read_text())
    assert '<a href="/object/IF-MIB/ifInOctets/">ifInOctets page</a>' in mib_page
    alias = (tmp_path / "oid/1.3.6.1.2.1.2.2.1.10/index.html").read_text()
    assert "url=/object/IF-MIB/ifInOctets/" in alias and 'rel="canonical"' in alias
    assert "/object/IF-MIB/ifInOctets/" in pages
    assert "<loc>https://x.test/object/IF-MIB/ifInOctets/</loc><lastmod>2025-07-08</lastmod>" in \
        (tmp_path / "sitemap-objects.xml").read_text()
    assert "/oid/1.3.6.1.2.1.2.2.1.10/" not in pages  # an alias, not a page of its own


def test_object_pages_can_be_turned_off(tmp_path):
    m = _if_mib()
    pages = render_site(tmp_path, [m], SymbolTable([m]), {}, {}, SiteConfig("https://x.test", "a", "d"),
                        jobs=1, object_cap=0)
    assert not (tmp_path / "object").exists() and not (tmp_path / "oid/1.3.6.1.2.1.2.2.1.10").exists()
    assert not any(p.startswith("/object/") for p in pages)
    assert "ifInOctets page" not in canon((tmp_path / "mib/IF-MIB/index.html").read_text())


def test_oid_alias_prefers_the_standard_mib(tmp_path):
    std = Module("IF-MIB", "_root", "IF-MIB", "pysmi",
                 objects=[Obj("ifInOctets", "1.3.6.1.2.1.2.2.1.10", "column", "Counter32")])
    copy = Module("VENDOR-MIB", "acme", "acme/VENDOR-MIB", "pysmi",
                  objects=[Obj("vIfInOctets", "1.3.6.1.2.1.2.2.1.10", "column", "Counter32")])
    mods = [copy, std]  # the vendor MIB sorts first by name, so only the standards rule can decide this
    render_site(tmp_path, mods, SymbolTable(mods), {std.id: "Standards (IETF)", copy.id: "Acme"}, {},
                SiteConfig("https://x.test", "a", "d"), jobs=1)
    assert "url=/object/IF-MIB/ifInOctets/" in (tmp_path / "oid/1.3.6.1.2.1.2.2.1.10/index.html").read_text()


def test_vendor_page_shows_enterprise_oid_usage_and_oses(tmp_path):
    a = Module("CISCO-A-MIB", "cisco", "cisco/CISCO-A-MIB", "pysmi",
               objects=[Obj("aRoot", "1.3.6.1.4.1.9.9.1", "identity"), Obj("aVal", "1.3.6.1.4.1.9.9.1.1", "scalar")])
    b = Module("CISCO-B-MIB", "cisco", "cisco/CISCO-B-MIB", "pysmi",
               objects=[Obj("bRoot", "1.3.6.1.4.1.9.9.2", "identity")])
    mods = [a, b]
    usage = Usage(objects={a.id: {"aVal"}}, by_ref={a.id},
                  os_dirs={"ios": {"cisco"}, "nxos": {"cisco"}, "junos": {"juniper"}})
    render_site(tmp_path, mods, SymbolTable(mods), {a.id: "Cisco", b.id: "Cisco"}, {a.id: {"aVal": [{"v": "1", "t": "Gauge32", "i": "0", "f": "sw1"}]}},
                SiteConfig("https://x.test", "a", "d"), jobs=1, usage=usage)
    page = canon((tmp_path / "vendors/cisco/index.html").read_text())
    assert "<title>Cisco SNMP MIBs and OIDs | LibreNMS</title>" in page
    assert ("Cisco has 2 SNMP MIBs in LibreNMS, under the IANA private enterprise OID 1.3.6.1.4.1.9. "
            "LibreNMS polls 1 of them. 2 LibreNMS device OSes read MIBs from this folder. "
            "1 has example values recorded from test devices.") in page
    assert "<code>ios</code>" in page and "<code>nxos</code>" in page and "junos" not in page
    assert "Most used by LibreNMS" in page and '<a href="/mib/cisco/CISCO-A-MIB/">CISCO-A-MIB</a>' in page


def test_vendor_rename_leaves_a_redirect_and_is_listed(tmp_path):
    import json
    m = Module("C-MIB", "cisco", "cisco/C-MIB", "pysmi", objects=[Obj("c", "1.3.6.1.4.1.9.1", "node")])
    render_site(tmp_path, [m], SymbolTable([m]), {m.id: "Cisco"}, {}, SiteConfig("https://x.test", "a", "d"),
                jobs=1, vendor_redirects={"ciscosystems": "cisco", "nothing": "nowhere"})
    old = (tmp_path / "vendors/ciscosystems/index.html").read_text()
    assert "url=/vendors/cisco/" in old and '<link rel="canonical" href="https://x.test/vendors/cisco/">' in old
    assert not (tmp_path / "vendors/nowhere").exists()  # no such vendor page, so no redirect to it
    listed = json.loads((tmp_path / "redirects.json").read_text())["redirects"]
    assert {"from": "/vendors/ciscosystems/", "to": "/vendors/cisco/"} in listed


def test_guides_about_and_oid_browser(tmp_path):
    m = Module("IF-MIB", "_root", "IF-MIB", "pysmi", objects=[Obj("ifMIB", "1.3.6.1.2.1.31", "identity")])
    v = Module("C-MIB", "cisco", "cisco/C-MIB", "pysmi", objects=[Obj("c", "1.3.6.1.4.1.9.9", "identity")])
    mods = [m, v]
    pages = render_site(tmp_path, mods, SymbolTable(mods), {m.id: "Standards (IETF)", v.id: "Cisco"}, {},
                        SiteConfig("https://x.test", "a", "d"), jobs=1)
    for p in ("/snmp/", "/snmp/oids/", "/snmp/mib-objects/", "/snmp/net-snmp/", "/snmp/librenms/", "/about/",
              "/oid/", "/oid/1.3.6.1.2.1/", "/oid/1.3.6.1.4.1/", "/changes/"):
        assert p in pages, p
        assert (tmp_path / p.strip("/") / "index.html").exists(), p
    oids = canon((tmp_path / "oid/1.3.6.1.2.1/index.html").read_text())
    assert "<h1><code class=\"oid\">1.3.6.1.2.1</code>" in oids and "mib-2" in oids
    assert '<a href="/mib/IF-MIB/">IF-MIB</a>' in oids
    ent = canon((tmp_path / "oid/1.3.6.1.4.1/index.html").read_text())
    assert '<a class="vcard" href="/vendors/cisco/">' in ent and "1 MIB" in ent
    guide = canon((tmp_path / "snmp/oids/index.html").read_text())
    assert "<h1>How to read an SNMP OID</h1>" in guide and "1.3.6.1.4.1" in guide
    assert 'href="/snmp/net-snmp/"' in guide  # the guides link to each other
    assert 'href="/about/"' in canon((tmp_path / "index.html").read_text())  # footer and home text
    assert "Where the content comes from" in canon((tmp_path / "about/index.html").read_text())


def test_changes_page_and_atom_feed(tmp_path):
    a = Module("A-MIB", "_root", "A-MIB", "pysmi", identity={"description": "The A MIB."},
               objects=[Obj("a", "1.3.6.1.4.1.9.1", "node")])
    b = Module("B-MIB", "_root", "B-MIB", "pysmi", objects=[Obj("b", "1.3.6.1.4.1.9.2", "node")])
    mods = [a, b]
    render_site(tmp_path, mods, SymbolTable(mods), {}, {}, SiteConfig("https://x.test", "sha", "d"), jobs=1,
                modified={a.id: "2026-02-03", b.id: "2025-01-01"})
    page = canon((tmp_path / "changes/index.html").read_text())
    assert page.index("2026-02-03") < page.index("2025-01-01")  # newest first
    assert '<a href="/mib/A-MIB/">A-MIB</a>' in page and "The A MIB." in page
    assert 'href="/feed.xml"' in page
    feed = (tmp_path / "feed.xml").read_text()
    import xml.etree.ElementTree as ET
    root = ET.fromstring(feed)
    ns = {"a": "http://www.w3.org/2005/Atom"}
    assert root.findtext("a:updated", namespaces=ns) == "2026-02-03T00:00:00Z"
    titles = [e.findtext("a:title", namespaces=ns) for e in root.findall("a:entry", ns)]
    assert titles == ["A-MIB", "B-MIB"]
    assert root.findall("a:entry/a:link", ns)[0].get("href") == "https://x.test/mib/A-MIB/"
    assert 'type="application/atom+xml"' in canon((tmp_path / "index.html").read_text())


def test_sitemap_index_covers_every_section(tmp_path):
    import xml.etree.ElementTree as ET
    m = _if_mib()
    pages = render_site(tmp_path, [m], SymbolTable([m]), {m.id: "Standards (IETF)"}, {},
                        SiteConfig("https://x.test", "a", "d"), jobs=1)
    sm = "{http://www.sitemaps.org/schemas/sitemap/0.9}"
    index = ET.fromstring((tmp_path / "sitemap.xml").read_text())
    files = [e.findtext(f"{sm}loc").rsplit("/", 1)[1] for e in index.findall(f"{sm}sitemap")]
    assert files == ["sitemap-core.xml", "sitemap-mibs.xml", "sitemap-vendors.xml", "sitemap-objects.xml"]
    listed = set()
    for f in files:
        for u in ET.fromstring((tmp_path / f).read_text()).findall(f"{sm}url"):
            listed.add(u.findtext(f"{sm}loc").replace("https://x.test", ""))
    assert listed == set(pages)
    assert "Sitemap: https://x.test/sitemap.xml" in (tmp_path / "robots.txt").read_text()


def test_sitemaps_are_split_when_a_section_is_long(tmp_path):
    from mibsite.render import write_sitemaps
    cfg = SiteConfig("https://x.test", "a", "d")
    files = write_sitemaps(tmp_path, cfg, [("objects", [f"/object/M/o{i}/" for i in range(5)])],
                           {"/object/M/o1/": "2026-01-01"}, chunk=2)
    assert files == ["sitemap-objects-1.xml", "sitemap-objects-2.xml", "sitemap-objects-3.xml"]
    assert "<lastmod>2026-01-01</lastmod>" in (tmp_path / "sitemap-objects-1.xml").read_text()
    index = (tmp_path / "sitemap.xml").read_text()
    assert index.count("<sitemap>") == 3 and "sitemap-objects-3.xml</loc></sitemap>" in index


def test_a_description_cannot_make_the_feed_unparseable():
    """Three MIB descriptions in LibreNMS hold a character XML 1.0 forbids (a backspace, a 0x06), and
    str.split() leaves them: it treats only whitespace as whitespace. One in a feed summary would make
    feed.xml unparseable for every reader."""
    from mibsite.render import clip
    assert clip("speed\x08 of\x06 the fan") == "speed of the fan"
    assert clip("a\x00b") == "ab"
    assert clip("tab\there") == "tab here"   # real whitespace still collapses
