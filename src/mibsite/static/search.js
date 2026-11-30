(function () {
  "use strict";
  var ROOT = typeof document !== "undefined" ? (document.documentElement.dataset.root || "") : "";
  var BASE = ROOT + "/data/search/";
  var ENTERPRISES = "1.3.6.1.4.1";
  var MAX_SHARDS = 8;     // shard files one query may fetch looking for the OID itself
  var CHILD_SHARDS = 4;   // and while collecting what lies below it
  var MAX_RESULTS = 200;  // rows kept per section
  var SHOWN = 50;         // rows shown per section on the results page
  var LIVE_RESULTS = 8;

  function cmp(a, b) { return a < b ? -1 : a > b ? 1 : 0; } // plain code-point order, as the index is sorted

  // Arc order, not string order: 1.3.6.1.4.1.9 comes before 1.3.6.1.4.1.10.
  function oidCmp(a, b) {
    var x = a.split("."), y = b.split("."), i;
    for (i = 0; i < x.length && i < y.length; i++) if (+x[i] !== +y[i]) return +x[i] < +y[i] ? -1 : 1;
    return x.length - y.length;
  }

  // All shards that can hold names starting with q: the longest shard prefix of q, then every deeper shard,
  // shortest prefixes first (they hold the shortest, best-ranked names). Callers load at most MAX_SHARDS.
  function pickNameShards(prefixes, q) {
    var longest = null, below = [];
    prefixes.forEach(function (p) {
      if (q.indexOf(p) === 0 && (longest === null || p.length > longest.length)) longest = p;
      if (p.length > q.length && p.indexOf(q) === 0) below.push(p);
    });
    below.sort(function (a, b) { return (a.length - b.length) || cmp(a, b); });
    return (longest !== null ? [longest] : []).concat(below); // longest is never longer than q, below always is
  }

  function isArcPrefix(p, q) { return p === "" || q === p || q.indexOf(p + ".") === 0; }

  // A numeric query also matches an OID that merely starts with it, so a half-typed arc still finds its
  // branch: 1.3.6.1.4.1.441 reaches 1.3.6.1.4.1.4413 and everything below it.
  function isStrPrefix(p, q) { return p.indexOf(q) === 0; }

  // {above}: shards holding q or an OID above it, deepest first (the deepest holds q itself).
  // {below}: shards holding OIDs that start with q, shortest first. A branch's contents are spread over the
  // shards underneath it once its subtree outgrows one file, so they have to be fetched separately.
  function pickOidShards(prefixes, q) {
    var above = [], below = [];
    prefixes.forEach(function (p) {
      if (isArcPrefix(p, q)) above.push(p);
      else if (isStrPrefix(p, q)) below.push(p);
    });
    above.sort(function (a, b) { return b.length - a.length; });
    below.sort(function (a, b) { return (a.length - b.length) || cmp(a, b); });
    return { above: above, below: below };
  }

  // What one shard's rows say about q: the object registered at q itself, the closest object above it, and
  // the objects whose OID starts with q.
  function oidLookup(rows, q) {
    var exact = null, anc = null, children = [];
    rows.forEach(function (r) {
      if (r[0] === q) { if (!exact) exact = r; }                                   // rows list the best MIB first
      else if (isArcPrefix(r[0], q)) { if (!anc || r[0].length > anc[0].length) anc = r; }
      else if (isStrPrefix(r[0], q)) children.push(r);
    });
    return { exact: exact, anc: anc, children: children };
  }

  // An OID below an object is an instance of it only if something can be read there: a scalar takes .0, a
  // table column takes a row index. Below a node, table, row or notification there is nothing to read, so
  // 1.3.6.1.4.1.2136.2 is an unregistered subtree, not `enterprises.2136.2`.
  function resolve(found, q) {
    if (found.exact) return { row: found.exact, instance: "", branch: null };
    if (found.anc && found.anc[3]) return { row: found.anc, instance: q.slice(found.anc[0].length + 1), branch: null };
    return { row: null, instance: "", branch: found.anc };
  }

  // ---- index format v3 decoding (see search_index.py) ----
  function frontDecode(s) {
    var out = [], prev = "";
    if (!s) return out;
    s.split("\n").forEach(function (line) {
      var sp = line.indexOf(" ");
      prev = prev.slice(0, +line.slice(0, sp)) + line.slice(sp + 1);
      out.push(prev);
    });
    return out;
  }
  function lines(text, fn) {
    var out = [];
    text.split("\n").forEach(function (line) {
      if (!line) return;
      var f = line.split("\t");
      f[2].split(",").forEach(function (idx) { out.push(fn(f, +idx)); });
    });
    return out;
  }
  // name shard -> rows [name, oid|null, modIdx, isMib]; OID field "" = a MIB, "-" = an object with no known OID
  function parseNames(text) {
    return lines(text, function (f, i) { return [f[0], f[1] && f[1] !== "-" ? f[1] : null, i, f[1] === ""]; });
  }
  // OID shard -> rows [oid, name, modIdx, canHoldInstance]; OIDs are stored relative to the shard prefix, and
  // a name marked "-" is an object nothing is ever read below
  function parseOids(prefix, text) {
    return lines(text, function (f, i) {
      var nm = f[1], can = nm.charAt(0) !== "-";
      return [f[0] ? (prefix ? prefix + "." + f[0] : f[0]) : prefix, can ? nm : nm.slice(1), i, can];
    });
  }
  function parseRoots(text) {
    var out = [];
    text.split("\n").forEach(function (line) {
      if (!line) return;
      var f = line.split("\t");
      out.push([f[0], +f[1]]);
    });
    return out;
  }

  // ---- loading ----
  var manifest = null, loading = null, rootsLoading = null, parsed = {};
  function getText(url) { return fetch(url).then(function (r) { return r.ok ? r.text() : ""; }).catch(function () { return ""; }); }
  function loadManifest() {
    if (!loading) loading = fetch(BASE + "manifest.json").then(function (r) { return r.json(); }).then(function (m) {
      manifest = { modules: m.modules, dirs: m.dirs, vendors: m.vendors, e: m.e || {},
                   n: frontDecode(m.n), o: frontDecode(m.o) };
    });
    return loading;
  }
  // only a numeric query needs these, so they are a file of their own
  function loadRoots() {
    if (!rootsLoading) rootsLoading = getText(BASE + "roots.txt").then(parseRoots);
    return rootsLoading;
  }
  function file(p) { return (p === "" ? "_" : p) + ".txt"; }
  // parsed rows are cached per shard, so typing more characters never re-parses a shard
  function nameShard(p) {
    return parsed["n" + p] || (parsed["n" + p] = getText(BASE + "n/" + file(p)).then(function (t) {
      return parseNames(t).map(function (r) { r.push(r[0].toLowerCase()); return r; }); // r[4] = lowercased name
    }));
  }
  function oidShard(p) { return parsed["o" + p] || (parsed["o" + p] = getText(BASE + "o/" + file(p)).then(function (t) { return parseOids(p, t); })); }

  // ---- result objects ----
  function mibOf(modIdx) {
    var m = manifest.modules[modIdx], dir = manifest.dirs[m[1]];
    return { kind: "mib", name: m[0], mib: m[0], dir: dir, vendor: manifest.vendors[m[2]],
             href: ROOT + "/mib/" + (dir === "_root" ? "" : dir + "/") + m[0] + "/" };
  }
  function object(modIdx, name, oid, opt) {
    opt = opt || {};
    var m = mibOf(modIdx), r = { kind: "object", name: name || m.name, oid: oid || null, instance: opt.instance || "",
                                 mib: m.name, vendor: m.vendor, also: opt.also || 0, href: m.href };
    if (name && name !== m.name) r.href = m.href + "#" + encodeURIComponent(name);
    return r;
  }
  function vendor(num, pair) {
    return { kind: "vendor", name: pair[0], num: num, oid: ENTERPRISES + "." + num,
             href: ROOT + "/vendors/" + pair[1] + "/" };
  }
  function isOid(q) { return /^\.?[\d.]+$/.test(q); }

  // ---- OID queries ----
  // The vendors an OID points at. The arc after 1.3.6.1.4.1 is an IANA enterprise number, and a half-typed
  // one stands for every number it starts, so 1.3.6.1.4.1.441 offers 4413 (Broadcom) among the rest.
  function oidVendors(q) {
    var out = [];
    if (q !== ENTERPRISES && q.indexOf(ENTERPRISES + ".") !== 0) return out;
    var rest = q === ENTERPRISES ? "" : q.slice(ENTERPRISES.length + 1);
    var n = rest.split(".")[0], whole = rest.indexOf(".") >= 0; // the query itself: every vendor is below it
    Object.keys(manifest.e).forEach(function (k) {
      if (whole ? k === n : k.indexOf(n) === 0) out.push(vendor(k, manifest.e[k]));
    });
    out.sort(function (a, b) { return +a.num - +b.num; });
    return out;
  }
  // The arc of the enterprise number itself, for the note shown when no vendor here owns it.
  function enterpriseArc(q) {
    if (q.indexOf(ENTERPRISES + ".") !== 0) return null;
    var rest = q.slice(ENTERPRISES.length + 1), n = rest.split(".")[0];
    return { num: n, oid: ENTERPRISES + "." + n, whole: rest.indexOf(".") >= 0 };
  }

  // The MIBs an OID query concerns: those rooted at or under it (from roots.txt, which is exact even for a
  // branch too broad to read), then those declaring the objects that were found.
  function oidMibs(roots, q, rows) {
    var hits = {}, order = [], under = {}, rootOf = {};
    roots.forEach(function (r) {
      if (rootOf[r[1]] === undefined) rootOf[r[1]] = r[0];
      if (isStrPrefix(r[0], q)) { under[r[1]] = true; if (hits[r[1]] === undefined) { hits[r[1]] = 0; order.push(r[1]); } }
    });
    rows.forEach(function (r) {
      if (hits[r[2]] === undefined) { hits[r[2]] = 0; order.push(r[2]); }
      hits[r[2]]++;
    });
    return order.map(function (i) {
      var m = mibOf(i);
      m.oid = rootOf[i] || null; m.hits = hits[i]; m.under = !!under[i];
      return m;
    }).sort(function (a, b) {
      return (b.under - a.under) || (b.hits - a.hits) || (a.oid && b.oid ? oidCmp(a.oid, b.oid) : 0) || cmp(a.name, b.name);
    });
  }

  function findOid(q) {
    q = q.replace(/^\./, "").replace(/\.$/, "");
    var picked = pickOidShards(manifest.o, q);
    var above = picked.above.slice(0, MAX_SHARDS), below = picked.below.slice(0, CHILD_SHARDS);
    var found = { exact: null, anc: null, children: [] }, partial = picked.below.length > below.length;

    function take(rows) {
      var r = oidLookup(rows, q);
      if (r.exact && !found.exact) found.exact = r.exact;
      if (r.anc && (!found.anc || r.anc[0].length > found.anc[0].length)) found.anc = r.anc;
      found.children = found.children.concat(r.children);
    }
    // the deepest shard holds q, so the walk up stops at the first hit: usually one fetch
    function walk(i) {
      if (i >= above.length || found.exact || found.anc) return Promise.resolve();
      return oidShard(above[i]).then(function (rows) { take(rows); return walk(i + 1); });
    }
    function kids(i) {
      if (i >= below.length || found.children.length >= MAX_RESULTS) {
        partial = partial || i < below.length;
        return Promise.resolve();
      }
      return oidShard(below[i]).then(function (rows) { take(rows); return kids(i + 1); });
    }
    return walk(0).then(function () { return kids(0); }).then(loadRoots).then(function (roots) {
      var res = resolve(found, q), rows = found.children.slice();
      if (res.row) rows.push(res.row); // the MIB that defines the match belongs in the MIBs section too
      found.children.sort(function (a, b) { return oidCmp(a[0], b[0]) || cmp(a[1], b[1]); });
      var seen = {}, objects = [];
      found.children.forEach(function (r) {
        if (seen[r[0]] === undefined) { seen[r[0]] = objects.length; objects.push(object(r[2], r[1], r[0])); }
        else objects[seen[r[0]]].also++;  // the same OID declared in another MIB
      });
      var arc = enterpriseArc(q), vendors = oidVendors(q), mibs = oidMibs(roots, q, rows);
      return {
        oid: true, query: q,
        best: res.row ? object(res.row[2], res.row[1], res.row[0], { instance: res.instance }) : null,
        branch: res.branch ? object(res.branch[2], res.branch[1], res.branch[0]) : null,
        enterprise: arc && !vendors.length ? arc : null,
        vendors: vendors.slice(0, MAX_RESULTS), mibs: mibs.slice(0, MAX_RESULTS),
        objects: objects.slice(0, MAX_RESULTS),
        totals: { vendors: vendors.length, mibs: mibs.length, objects: objects.length },
        partial: partial || objects.length > MAX_RESULTS
      };
    });
  }

  // ---- name queries ----
  function nameVendors(lq) {
    var out = [];
    Object.keys(manifest.e).forEach(function (k) {
      var pair = manifest.e[k];
      if (pair[0].toLowerCase().indexOf(lq) === 0 || pair[1].indexOf(lq) === 0) out.push(vendor(k, pair));
    });
    out.sort(function (a, b) { return (a.name.length - b.name.length) || cmp(a.name, b.name); });
    return out.filter(function (v, i, all) {  // two numbers can share a vendor page
      return all.findIndex(function (x) { return x.href === v.href; }) === i;
    });
  }

  function findName(q) {
    var lq = q.toLowerCase().replace(/^.*::/, "");
    var all = pickNameShards(manifest.n, lq), partial = all.length > MAX_SHARDS;
    return Promise.all(all.slice(0, MAX_SHARDS).map(nameShard)).then(function (shards) {
      var rows = [].concat.apply([], shards).filter(function (r) { return r[4].indexOf(lq) === 0; });
      rows.sort(function (a, b) { return (a[0].length - b[0].length) || cmp(a[0], b[0]); });
      var mibs = [], objects = [], seen = {};
      rows.forEach(function (r) {
        if (r[3]) return mibs.push(mibOf(r[2]));
        var key = r[0] + "\t" + (r[1] || "");
        if (seen[key] === undefined) {
          if (objects.length >= MAX_RESULTS) return;
          seen[key] = objects.length;
          objects.push(object(r[2], r[0], r[1]));
        } else objects[seen[key]].also++;   // the same object, declared in another MIB
      });
      var vendors = nameVendors(lq);
      return { oid: false, query: q, best: null, branch: null, enterprise: null,
               vendors: vendors.slice(0, MAX_RESULTS), mibs: mibs.slice(0, MAX_RESULTS), objects: objects,
               totals: { vendors: vendors.length, mibs: mibs.length, objects: objects.length },
               partial: partial };
    });
  }

  function find(q) {
    return loadManifest().then(function () { return isOid(q) ? findOid(q) : findName(q); });
  }

  // ---- rendering ----
  function esc(s) { return String(s).replace(/[&<>"]/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]; }); }
  function code(s) { return "<code>" + esc(s) + "</code>"; }
  function meta(r) {
    if (r.kind === "vendor") return code(r.oid) + " <small>enterprise " + esc(r.num) + "</small>";
    if (r.kind === "mib") {
      return (r.oid ? code(r.oid) + " " : "") + "<small>" + esc(r.vendor || "") +
        (r.hits ? " · " + r.hits + " matching object" + (r.hits === 1 ? "" : "s") : "") + "</small>";
    }
    return (r.oid ? code(r.oid + (r.instance ? "." + r.instance : "")) + " " : "") +
      "<small>" + esc(r.mib) + (r.vendor ? " · " + esc(r.vendor) : "") +
      (r.also ? " · also in " + r.also + " other MIB" + (r.also === 1 ? "" : "s") : "") + "</small>";
  }
  function li(r) { return "<li><a href=\"" + esc(r.href) + "\"><b>" + esc(r.name) + "</b></a> " + meta(r) + "</li>"; }
  function section(title, items, total, note) {
    if (!items.length) return "";
    total = total || items.length;
    var more = total > SHOWN ? "<p class=\"hint\">" + (total - SHOWN).toLocaleString() +
      " more are not shown. Type more of the name or OID.</p>" : "";
    return "<section class=\"card\"><h2>" + esc(title) + " <span class=\"muted\">" + total.toLocaleString() +
      "</span></h2>" + (note || "") + "<ol class=\"res\">" + items.slice(0, SHOWN).map(li).join("") + "</ol>" + more + "</section>";
  }

  if (typeof module !== "undefined" && module.exports) { // node (tests): the engine, over a fetch shim
    module.exports = { pickNameShards: pickNameShards, pickOidShards: pickOidShards, oidLookup: oidLookup,
      resolve: resolve, frontDecode: frontDecode, parseNames: parseNames, parseOids: parseOids,
      parseRoots: parseRoots, oidCmp: oidCmp, find: find, meta: meta, li: li, section: section };
  }
  if (typeof document === "undefined") return; // no page to wire up

  // shared with site.js (loaded after this file on every page)
  window.MibSite = { ROOT: ROOT, esc: esc };

  // ---- full results page (/search/) ----
  var input = document.getElementById("q"), out = document.getElementById("results");
  if (input && out) {
    var timer, seq = 0;
    var render = function (res) {
      var html = "";
      if (res.best) {
        html += "<section class=\"card\"><h2>" + (res.best.instance ? "Instance of" : "Best result") + "</h2><ol class=\"res\">" +
          li(res.best) + "</ol>" +
          (res.best.instance ? "<p class=\"hint\">" + code(res.best.oid) + " is the object; " +
            code(res.best.instance) + " is the instance read from a device.</p>" : "") + "</section>";
      } else if (res.oid && (res.vendors.length || res.mibs.length || res.objects.length)) {
        // a half-typed arc registers nothing itself, but what lies under it is the answer
        html += "<section class=\"card\"><p>Nothing is registered at " + code(res.query) +
          " itself. These are the vendors, MIBs and objects whose OID begins with it.</p></section>";
      } else if (res.oid) {
        var p = "<p>No MIB on this site registers " + code(res.query) + ".";
        if (res.branch) p += " The closest it knows is " + code(res.branch.oid) + " (<b>" + esc(res.branch.name) +
          "</b>), a branch: nothing is read at an OID below one.";
        p += "</p>";
        if (res.enterprise) {
          p += "<p>" + (res.enterprise.whole
            ? code(res.enterprise.oid) + " is IANA private enterprise number " + esc(res.enterprise.num) +
              ", and no MIB here belongs to it."
            : "No vendor here has a private enterprise number starting " + code(res.enterprise.num) + ".") +
            " <a href=\"" + ROOT + "/oid/" + ENTERPRISES + "/\">Browse the vendors under " +
            code(ENTERPRISES) + "</a>.</p>";
        }
        html += "<section class=\"card\">" + p + "</section>";
      }
      html += section("Vendors", res.vendors, res.totals.vendors);
      html += section("MIBs", res.mibs, res.totals.mibs);
      html += section("Objects", res.objects, res.totals.objects,
        res.oid && res.objects.length ? "<p class=\"hint\">Objects at or below " + code(res.query) + ".</p>" : "");
      if (res.partial) html += "<p class=\"hint\">This OID covers more of the tree than one search can read. " +
        "Type more arcs, or browse <a href=\"" + ROOT + "/oid/\">the OID tree</a>.</p>";
      out.innerHTML = html || "<p>No results.</p>";
    };
    var run = function () {
      var q = input.value.trim(), my = ++seq;
      history.replaceState(null, "", q ? "?q=" + encodeURIComponent(q) : location.pathname);
      if (q.length < 2) { out.innerHTML = "<p class=\"hint\">Type 2 or more characters.</p>"; return; }
      find(q).then(function (res) { if (my === seq) render(res); });
    };
    input.addEventListener("input", function () { clearTimeout(timer); timer = setTimeout(run, 150); });
    var initial = new URLSearchParams(location.search).get("q");
    if (initial) { input.value = initial; run(); }
  }

  // ---- live results under the header and home search boxes ----
  document.querySelectorAll("input[data-live]").forEach(function (box, n) {
    var form = box.form, list = document.createElement("ul"), seq = 0, timer, items = [], active = -1;
    list.className = "live-list"; list.id = "live-" + n; list.setAttribute("role", "listbox"); list.hidden = true;
    form.appendChild(list);
    box.setAttribute("role", "combobox"); box.setAttribute("aria-controls", list.id);
    box.setAttribute("aria-expanded", "false"); box.setAttribute("aria-autocomplete", "list");

    function close() { list.hidden = true; active = -1; box.setAttribute("aria-expanded", "false"); box.removeAttribute("aria-activedescendant"); }
    function mark(i) {
      var opts = list.querySelectorAll("[role=option]");
      if (!opts.length) return;
      active = (i + opts.length) % opts.length;
      opts.forEach(function (o, j) { o.setAttribute("aria-selected", String(j === active)); });
      box.setAttribute("aria-activedescendant", opts[active].id);
    }
    function show(q, res) {
      items = (res.best ? [res.best] : []).concat(res.vendors, res.mibs, res.objects).slice(0, LIVE_RESULTS);
      var all = "<li class=\"live-all\"><a href=\"" + esc(form.action + "?q=" + encodeURIComponent(q)) + "\">See all results for <b>" + esc(q) + "</b></a></li>";
      list.innerHTML = (items.length ? items.map(function (r, i) {
        return "<li role=\"option\" id=\"" + list.id + "-" + i + "\" aria-selected=\"false\"><a href=\"" + esc(r.href) + "\"><b>" + esc(r.name) + "</b> " + meta(r) + "</a></li>";
      }).join("") : "<li class=\"live-none\">No results.</li>") + all;
      list.hidden = false; active = -1; box.setAttribute("aria-expanded", "true");
    }
    function run() {
      var q = box.value.trim(), my = ++seq;
      if (q.length < 2) { close(); return; }
      find(q).then(function (res) { if (my === seq && box.value.trim() === q) show(q, res); });
    }
    box.addEventListener("input", function () { clearTimeout(timer); timer = setTimeout(run, 120); });
    box.addEventListener("focus", function () { loadManifest(); if (box.value.trim().length >= 2 && list.innerHTML) { list.hidden = false; box.setAttribute("aria-expanded", "true"); } });
    box.addEventListener("keydown", function (e) {
      if (list.hidden) return;
      if (e.key === "ArrowDown") { e.preventDefault(); mark(active + 1); }
      else if (e.key === "ArrowUp") { e.preventDefault(); mark(active - 1); }
      else if (e.key === "Escape") { close(); }
      else if (e.key === "Enter" && active >= 0 && items[active]) { e.preventDefault(); location.href = items[active].href; }
    });
    document.addEventListener("click", function (e) { if (!form.contains(e.target)) close(); });
  });
})();
