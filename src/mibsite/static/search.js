(function () {
  "use strict";
  var ROOT = typeof document !== "undefined" ? (document.documentElement.dataset.root || "") : "";
  var BASE = ROOT + "/data/search/";
  // Every index URL carries the manifest's content hash. A search row names its MIB by position in that
  // manifest, so a shard left in a cache by an earlier build must never be read against a newer manifest:
  // with the hash in the URL the two are different files and can never be mixed.
  var INDEX_V = typeof document !== "undefined" ? (document.documentElement.dataset.index || "") : "";
  function url(p) { return BASE + p + (INDEX_V ? "?v=" + INDEX_V : ""); }
  var ENTERPRISES = "1.3.6.1.4.1";  // overwritten from the manifest, which the build writes
  var ROOT_DIR = "_root";           // LibreNMS's top-level mibs/ folder, likewise
  var MAX_BLOCKS = 6;      // blocks one query may fetch; a block is one fetch of at most 50 KB
  var ANCESTOR_PROBES = 3; // blocks probed for the object an instance OID hangs off
  var COMPLETIONS = 2;     // readings tried for a fragment that resolves to nothing on its own
  var MIN_SUBSTRING = 3;   // below this a fragment matches too much to be worth the fetch
  var SUBSTR_WINDOW = 8;   // how much of a fragment a substring key holds; the manifest says for certain
  var RESOLVED = 40;       // matches resolved per index per query: each needs a row of the object table
  var TABLE_BLOCKS = 12;   // table blocks fetched to resolve them; they hold 4 KB each, not 50
  var MIN_OVERLAP = 2;     // one arc in common means nothing: every root ends in some small number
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

  // The directory holds the search key each block starts at, so block i covers the keys from first[i] up to
  // first[i+1]. The keys that begin with q are a run of their own, and a block is wanted when its range
  // overlaps that run: it may start before q and end inside it, start inside it, or -- when one key holds
  // more rows than a block -- share its first key with the blocks either side of it.
  function pickBlocks(first, q) {
    var upper = q + "\uffff", out = [], i;
    for (i = 0; i < first.length && first[i] < upper; i++) {
      // the block starts inside the run, or the run can begin in its tail
      if (first[i].indexOf(q) === 0 || i + 1 === first.length || first[i + 1] > q) out.push(i);
    }
    return out;
  }

  // The OIDs above q, deepest first: an instance OID hangs off one of them. Each is a string prefix of q, so
  // a deep one shares q's block and a shallow one needs a probe of its own.
  function ancestors(q) {
    var arcs = q.split("."), out = [], i;
    for (i = arcs.length - 1; i > 0; i--) out.push(arcs.slice(0, i).join("."));
    return out;
  }

  function isArcPrefix(p, q) { return p === "" || q === p || q.indexOf(p + ".") === 0; }

  // A numeric query also matches an OID that merely starts with it, so a half-typed arc still finds its
  // branch: 1.3.6.1.4.1.441 reaches 1.3.6.1.4.1.4413 and everything below it.
  function isStrPrefix(p, q) { return p.indexOf(q) === 0; }

  // What a block's rows say about q: the object registered at q itself, the closest object above it, and
  // the objects whose OID starts with q — each marked `under` when it is genuinely below q in the tree
  // rather than merely beginning with the same digits.
  function oidLookup(rows, q) {
    var exact = null, anc = null, children = [];
    rows.forEach(function (r) {
      if (r[0] === q) { if (!exact) exact = r; }                                   // rows list the best MIB first
      else if (isArcPrefix(r[0], q)) { if (!anc || r[0].length > anc[0].length) anc = r; }
      else if (isStrPrefix(r[0], q)) children.push({ row: r, under: isArcPrefix(q, r[0]) });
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

  // ---- index format v4 decoding (see search_index.py) ----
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
  // A block line is "<shared with the key before it> <rest of the key>\t<payload>".
  function blockRows(text) {
    var out = [], prev = "";
    text.split("\n").forEach(function (line) {
      if (!line) return;
      var sp = line.indexOf(" "), tab = line.indexOf("\t", sp);
      prev = prev.slice(0, +line.slice(0, sp)) + line.slice(sp + 1, tab);
      out.push([prev, line.slice(tab + 1)]);
    });
    return out;
  }
  function expand(payload, fn) {
    var t = payload.indexOf("\t"), head = payload.slice(0, t), out = [];
    payload.slice(t + 1).split(",").forEach(function (i) { out.push(fn(head, +i)); });
    return out;
  }
  // name block -> rows [name, oid|null, modIdx, isMib]; the OID field is "" for a MIB and "-" for an object
  // whose OID this parse tier could not resolve
  function parseNames(text) {
    var out = [];
    blockRows(text).forEach(function (r) {
      out.push.apply(out, expand(r[1], function (oid, i) {
        return [r[0], oid && oid !== "-" ? oid : null, i, oid === ""];
      }));
    });
    return out;
  }
  // OID block -> rows [oid, name, modIdx, canHoldInstance]; a name marked "-" is never read below
  function parseOids(text) {
    var out = [];
    blockRows(text).forEach(function (r) {
      out.push.apply(out, expand(r[1], function (nm, i) {
        var can = nm.charAt(0) !== "-";
        return [r[0], can ? nm : nm.slice(1), i, can];
      }));
    });
    return out;
  }
  // posting block -> rows [key, [object ids]], for both indexes that answer in ids: a word of a
  // description, a window of a name. Ids are stored as the gaps between them, so the numbers stay small;
  // they rise with how little an object is looked up, so the smallest are the best matches.
  function parsePostings(text) {
    return blockRows(text).map(function (r) {
      var ids = [], at = 0;
      r[1].split(",").forEach(function (gap) { at += +gap; ids.push(at); });
      return [r[0], ids];
    });
  }
  // object table block -> rows [name, oid, modIdx], in id order. A row's id is its position, so the block
  // stores none: the directory gives the id this block starts at.
  function parseTable(text) {
    var out = [];
    text.split("\n").forEach(function (line) {
      if (!line) return;
      var f = line.split("\t");
      out.push([f[0], f[1], +f[2]]);
    });
    return out;
  }
  // roots.txt -> {list: [[oid, modIdx]] in arc order, rootOf: {modIdx: its root OID}}. Both are pure
  // functions of the file, so they are built once when it is parsed rather than on every keystroke.
  function parseRoots(text) {
    var list = [], rootOf = {};
    text.split("\n").forEach(function (line) {
      if (!line) return;
      var f = line.split("\t"), mod = +f[1];
      list.push([f[0], mod]);
      if (rootOf[mod] === undefined) rootOf[mod] = f[0];
    });
    return { list: list, rootOf: rootOf };
  }

  // ---- loading ----
  var manifest = null, loading = null, rootsLoading = null, parsed = {};
  function getText(url) { return fetch(url).then(function (r) { return r.ok ? r.text() : ""; }).catch(function () { return ""; }); }
  function loadManifest() {
    if (!loading) loading = fetch(url("manifest.json")).then(function (r) { return r.json(); }).then(function (m) {
      if (m.ent) ENTERPRISES = m.ent;
      if (m.root) ROOT_DIR = m.root;
      if (m.aw) SUBSTR_WINDOW = m.aw;
      manifest = { modules: m.modules, dirs: m.dirs, vendors: m.vendors, e: m.e || {}, oids: m.oids || [],
                   t: m.t || [], n: frontDecode(m.n), o: frontDecode(m.o), a: frontDecode(m.a),
                   w: frontDecode(m.w), stop: {} };
      (m.stop || []).forEach(function (w) { manifest.stop[w] = true; });
    });
    return loading;
  }
  // only a numeric query needs these, so they are a file of their own
  function loadRoots() {
    if (!rootsLoading) rootsLoading = getText(url("roots.txt")).then(parseRoots);
    return rootsLoading;
  }
  // parsed rows are cached per block, so typing more characters never re-parses one
  function nameBlock(i) {
    return parsed["n" + i] || (parsed["n" + i] = getText(url("n/" + i + ".txt")).then(function (t) {
      return parseNames(t).map(function (r) { r.push(r[0].toLowerCase()); return r; }); // r[4] = lowercased name
    }));
  }
  function wordBlock(i) {
    return parsed["w" + i] || (parsed["w" + i] = getText(url("w/" + i + ".txt")).then(parsePostings));
  }
  function tableBlock(i) {
    return parsed["t" + i] || (parsed["t" + i] = getText(url("t/" + i + ".txt")).then(parseTable));
  }
  function oidBlock(i) {
    return parsed["o" + i] || (parsed["o" + i] = getText(url("o/" + i + ".txt")).then(parseOids));
  }
  // the substring index stores postings, exactly as the full text does, so it is read the same way
  function fragmentBlock(i) {
    return parsed["a" + i] || (parsed["a" + i] = getText(url("a/" + i + ".txt")).then(parsePostings));
  }

  // One result per distinct key; every later row with the same key only bumps `also`, which is how a MIB
  // object that twenty MIBs declare stays one row that says so.
  function dedupe(rows, key, make) {
    var seen = {}, out = [];
    rows.forEach(function (r) {
      var k = key(r);
      if (seen[k] === undefined) { seen[k] = out.length; out.push(make(r)); }
      else out[seen[k]].also++;
    });
    return out;
  }

  // ---- result objects ----
  function mibOf(modIdx) {
    var m = manifest.modules[modIdx], dir = manifest.dirs[m[1]];
    return { kind: "mib", name: m[0], vendor: manifest.vendors[m[2]],
             href: ROOT + "/mib/" + (dir === ROOT_DIR ? "" : dir + "/") + m[0] + "/" };
  }
  function object(modIdx, name, oid, instance) {
    var m = mibOf(modIdx), r = { kind: "object", name: name || m.name, oid: oid || null, instance: instance || "",
                                 mib: m.name, vendor: m.vendor, also: 0, href: m.href };
    if (name && name !== m.name) r.href = m.href + "#" + encodeURIComponent(name);
    return r;
  }
  // The slug is derived here rather than shipped: it is `slugify(name)` for every vendor, and the manifest
  // is the one file every first search fetches.
  function slugify(name) {
    return name.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "") || "unknown";
  }
  function vendor(num, name) {
    return { kind: "vendor", name: name, num: num, oid: ENTERPRISES + "." + num,
             href: ROOT + "/vendors/" + slugify(name) + "/" };
  }
  function isOid(q) { return /^\.?[\d.]+$/.test(q); }

  // A numeric query pasted out of the middle of an OID. If it resolves to nothing on its own, complete it
  // against the roots the build knows: "1.4.1.441" shares its leading arcs with the tail of 1.3.6.1.4.1, so
  // it stands for 1.3.6.1.4.1.441, and a bare number stands for its own enterprise arc.
  function completions(q) {
    var qa = q.split("."), found = [], out = [];
    (manifest.oids || []).forEach(function (root) {
      var ra = root.split("."), k;
      for (k = Math.min(ra.length, qa.length); k >= MIN_OVERLAP; k--) {
        if (ra.slice(ra.length - k).join(".") === qa.slice(0, k).join(".")) {
          found.push([k, root + (qa.length > k ? "." + qa.slice(k).join(".") : "")]);
          return;   // the longest overlap with this root is the only one worth trying
        }
      }
    });
    found.sort(function (a, b) { return b[0] - a[0]; });   // the longest overlap is the likeliest reading
    found.forEach(function (f) { if (f[1] !== q && out.indexOf(f[1]) < 0) out.push(f[1]); });
    if (qa.length === 1) out.push(ENTERPRISES + "." + q);  // a bare number: an enterprise, most likely
    return out;
  }
  function empty(res) {
    return !res.best && !res.branch && !res.objects.length && !res.mibs.length && !res.vendors.length;
  }

  // ---- OID queries ----
  // The arc after 1.3.6.1.4.1 is an IANA private enterprise number. `whole` means the query goes deeper than
  // the number, so the number is complete; otherwise the digits typed so far stand for every number they
  // start. For the query 1.3.6.1.4.1 itself the number is "", which every number starts with.
  function enterpriseArc(q) {
    if (q !== ENTERPRISES && q.indexOf(ENTERPRISES + ".") !== 0) return null;
    var rest = q === ENTERPRISES ? "" : q.slice(ENTERPRISES.length + 1), n = rest.split(".")[0];
    return { num: n, oid: ENTERPRISES + "." + n, whole: rest.indexOf(".") >= 0 };
  }
  // The vendors that arc points at: 1.3.6.1.4.1.441 offers 4413 (Broadcom) among any other number it starts.
  function oidVendors(arc) {
    if (!arc) return [];
    return Object.keys(manifest.e).filter(function (k) {
      return arc.whole ? k === arc.num : k.indexOf(arc.num) === 0;
    }).map(function (k) { return vendor(k, manifest.e[k]); })
      .sort(function (a, b) { return +a.num - +b.num; });
  }

  // The MIBs an OID query concerns: those rooted at or under it (from roots.txt, which is exact even for a
  // branch too broad to read), then those declaring the objects that were found. Returns index records in
  // display order; only the ones actually shown are turned into results, since a broad arc matches thousands.
  function oidMibs(roots, q, rows) {
    var rec = {}, out = [];
    function of(i) {
      if (!rec[i]) { rec[i] = { mod: i, hits: 0, under: false }; out.push(rec[i]); }
      return rec[i];
    }
    // A MIB is reached as text, because that is how a half-typed arc gets anywhere: "1.3.6.1.4.1.441" has
    // to reach the MIBs rooted at 4413. It is `under` only by arc, because 1.3.6.1.4.1.9 is not an ancestor
    // of 1.3.6.1.4.1.9694 -- comparing as text claimed 1,201 MIBs under IBM's 1.3.6.1.4.1.2 where 54
    // belong, and 502 under 1.3.6.1.4.1.4 where none do, every one of them sorted above what had matched.
    roots.list.forEach(function (r) {
      if (isArcPrefix(q, r[0])) of(r[1]).under = true;
      else if (isStrPrefix(r[0], q)) of(r[1]);
    });
    rows.forEach(function (r) { of(r[2]).hits++; });
    out.forEach(function (e) { e.oid = roots.rootOf[e.mod] || null; });
    // roots.list is in arc order and the sort is stable, so equal ranks keep it
    return out.sort(function (a, b) { return (b.under - a.under) || (b.hits - a.hits); });
  }
  function mibResult(e) {
    var m = mibOf(e.mod);
    m.oid = e.oid; m.hits = e.hits; m.under = e.under;
    return m;
  }

  function findOid(q) {
    q = q.replace(/^\./, "").replace(/\.$/, "");
    var blocks = pickBlocks(manifest.o, q), take = blocks.slice(0, MAX_BLOCKS);
    var roots = loadRoots();   // independent of every block fetch, so it rides alongside them
    var children = [], partial = blocks.length > take.length;
    var found = { exact: null, anc: null };

    function read(rows) {
      var r = oidLookup(rows, q);
      if (r.exact && !found.exact) found.exact = r.exact;   // rows list the best MIB first
      if (r.anc && (!found.anc || r.anc[0].length > found.anc[0].length)) found.anc = r.anc;
      children = children.concat(r.children);
    }
    // One binary search finds q, what lies below it and, because every ancestor is a string prefix of q,
    // usually the object an instance hangs off as well: it sorts just before q.
    function scan(i) {
      if (i >= take.length) return Promise.resolve();
      if (children.length >= MAX_RESULTS) { partial = true; return Promise.resolve(); }
      return oidBlock(take[i]).then(function (rows) { read(rows); return scan(i + 1); });
    }
    // A shallow ancestor sorts far from q, since everything under 1.3.6.1.4.1 lies between it and
    // 1.3.6.1.4.1.2136.2. When q's own blocks carried none, probe the block each ancestor falls in.
    function probe(list, i) {
      if (found.exact || found.anc || i >= list.length || i >= ANCESTOR_PROBES) return Promise.resolve();
      var at = pickBlocks(manifest.o, list[i]);
      if (!at.length) return probe(list, i + 1);
      return oidBlock(at[0]).then(function (rows) { read(rows); return probe(list, i + 1); });
    }
    return scan(0).then(function () { return probe(ancestors(q), 0); }).then(function () {
      return roots.then(function (roots) {
        var res = resolve(found, q);
        children.sort(function (a, b) { return oidCmp(a.row[0], b.row[0]) || cmp(a.row[1], b.row[1]); });
        var objects = dedupe(children, function (c) { return c.row[0]; }, function (c) {
          var o = object(c.row[2], c.row[1], c.row[0]);
          o.under = c.under;
          return o;
        });
        var rows = children.map(function (c) { return c.row; });
        if (res.row) rows.push(res.row);  // the MIB that defines the match belongs in the MIBs section too
        var arc = enterpriseArc(q), vendors = oidVendors(arc), mibs = oidMibs(roots, q, rows);
        return {
          oid: true, query: q,
          best: res.row ? object(res.row[2], res.row[1], res.row[0], res.instance) : null,
          branch: res.branch ? object(res.branch[2], res.branch[1], res.branch[0]) : null,
          enterprise: arc,
          allUnder: objects.every(function (o) { return o.under; }),
          text: [], 
          vendors: vendors, mibs: mibs.slice(0, MAX_RESULTS).map(mibResult),
          objects: objects.slice(0, MAX_RESULTS),
          totals: { vendors: vendors.length, mibs: mibs.length, objects: objects.length, text: 0 },
          partial: partial || objects.length > MAX_RESULTS
        };
      });
    });
  }

  // ---- name queries ----
  function nameVendors(lq) {
    var hits = Object.keys(manifest.e).filter(function (k) {
      return manifest.e[k].toLowerCase().indexOf(lq) === 0;
    }).map(function (k) { return vendor(k, manifest.e[k]); });
    hits.sort(function (a, b) { return (a.name.length - b.name.length) || cmp(a.name, b.name); });
    // two enterprise numbers can share a vendor page on purpose; it is one result
    return dedupe(hits, function (v) { return v.href; }, function (v) { return v; });
  }

  // The ids a key reaches, out of one of the two posting indexes: every posting of every row the key
  // begins. A word of a query is matched as a prefix so "temp" reaches "temperature", and a fragment
  // shorter than the window likewise spans a run of keys -- two blocks for three characters, measured over
  // the corpus, and eleven at worst; a fragment of exactly the window length is one key in one block.
  function postingsFor(dir, block, key) {
    var blocks = pickBlocks(dir, key);
    if (!blocks.length) return Promise.resolve({});
    return Promise.all(blocks.slice(0, MAX_BLOCKS).map(block)).then(function (loaded) {
      var ids = {};
      [].concat.apply([], loaded).forEach(function (row) {
        if (row[0].indexOf(key) === 0) row[1].forEach(function (id) { ids[id] = true; });
      });
      return ids;
    });
  }

  // The ids in every one of these sets. The walk starts from the smallest, which is what makes a query
  // with one rare word and one common one cost the rare one.
  function intersect(sets) {
    var sizes = sets.map(function (set) { return Object.keys(set).length; });
    var base = sets[sizes.indexOf(Math.min.apply(null, sizes))];
    return Object.keys(base).filter(function (id) {
      return sets.every(function (set) { return set[id]; });
    }).map(Number);
  }

  // The objects a set of ids names, read out of the object table: the ids that matter are the smallest, and
  // the smallest sit together at its front, so this is a couple of fetches rather than one per result.
  function fromTable(ids) {
    ids = ids.slice().sort(function (a, b) { return a - b; }).slice(0, RESOLVED);
    if (!ids.length) return Promise.resolve([]);
    var want = {};
    ids.forEach(function (id) {
      var at = tableAt(id);
      (want[at.block] = want[at.block] || []).push([id, at.row]);
    });
    var blocks = Object.keys(want).slice(0, TABLE_BLOCKS);
    return Promise.all(blocks.map(function (b) { return tableBlock(+b); })).then(function (loaded) {
      var out = [];
      blocks.forEach(function (b, i) {
        want[b].forEach(function (pair) {
          var row = loaded[i][pair[1]];
          if (row) { var o = object(row[2], row[0], row[1]); o.id = pair[0]; out.push(o); }
        });
      });
      return out.sort(function (a, b) { return a.id - b.id; });
    });
  }

  // Whether a fragment reaches more of the index than one query may read, so that what came back is the
  // alphabetically first slice of its key-run rather than all of it. Only a fragment shorter than the
  // window can: a longer one is cut into whole keys, and a whole key is one block.
  function fragmentPartial(lq) {
    return lq.length >= MIN_SUBSTRING &&
      pickBlocks(manifest.a, lq.slice(0, SUBSTR_WINDOW)).length > MAX_BLOCKS;
  }

  // Objects whose name merely contains the query: "octets" rather than "ifin", or "trolLast" out of the
  // middle of ctDiscoveryControlLastDeleteTime. A fragment longer than the window is cut into windows that
  // must all match, the last one ending at the fragment's end so none of it goes unchecked. Position is not
  // checked, so that is a filter and not a proof: the names it finds are read and tested for the fragment.
  function findSubstring(lq) {
    if (lq.length < MIN_SUBSTRING || !manifest.a.length) return Promise.resolve([]);
    // A run wider than the budget cannot be answered from the part of it we could read: those are the
    // alphabetically first continuations of the fragment, so "sta" would answer out of "stabilityIndex"
    // and never reach "status". The prefix search has those names anyway, and `partial` says the list is
    // short. Measured over the corpus this is the widest twentieth of three-character fragments and
    // nothing longer.
    if (fragmentPartial(lq)) return Promise.resolve([]);
    var keys = [], p;
    for (p = 0; p < lq.length; p += SUBSTR_WINDOW) {
      var key = lq.slice(Math.min(p, Math.max(0, lq.length - SUBSTR_WINDOW)), p + SUBSTR_WINDOW);
      if (keys.indexOf(key) < 0) keys.push(key);
    }
    return Promise.all(keys.map(function (k) { return postingsFor(manifest.a, fragmentBlock, k); }))
      .then(function (sets) {
        return fromTable(intersect(sets));
      }).then(function (found) {
        return found.filter(function (o) { return o.name.toLowerCase().indexOf(lq) >= 0; });
      });
  }

  // What to show first, given a query matches some names at the start and others part way in. The MIB
  // decides before the match position does: "descr" matches fourteen vendor objects called `description`
  // at their start, and none of them is the sysDescr that was being looked for.
  // Sorting 13,000 results to show 200 is the per-keystroke cost floor, so the three things the order asks
  // about are decided once per row rather than twice per comparison.
  function rankBy(forms, rows) {
    rows.forEach(function (o) {
      var n = o.name.toLowerCase();
      o.rank = (isStandard(o) ? 0 : 2) +
        (forms.some(function (f) { return n.indexOf(f) === 0; }) ? 0 : 1);
    });
    return rows.sort(function (a, b) {
      return (a.rank - b.rank) || (a.name.length - b.name.length) || cmp(a.name, b.name);
    });
  }
  function isStandard(r) { return (r.vendor || "").indexOf("Standards (") === 0; }

  // Which object-table block holds an id, and where in it: the directory gives each block's first id.
  function tableAt(id) {
    var t = manifest.t, lo = 0, hi = t.length - 1, at = 0;
    while (lo <= hi) {
      var mid = (lo + hi) >> 1;
      if (t[mid] <= id) { at = mid; lo = mid + 1; } else hi = mid - 1;
    }
    return { block: at, row: id - t[at] };
  }

  // Full-text search over what the descriptions say. Every word of the query must appear, each matched as a
  // prefix so "temp" reaches "temperature"; the ids that satisfy all of them are the answer, smallest first,
  // and resolving them is a couple of fetches because the smallest ids sit together at the front.
  function findText(lq) {
    var terms = lq.split(/[^a-z0-9]+/).filter(function (t) {
      // a word the index left out as too common filters nothing, so it is not a reason to find nothing
      // A word the index cannot hold filters nothing, so it is not a reason to find nothing either -- the
      // same reasoning as for a word left out as too common. The index takes a word as [a-z][a-z0-9]{2,}
      // (search_index.TEXT_WORD), so "802" out of "802.1D bridge" is in no row, and intersecting it would
      // empty a result set that "bridge" had filled.
      return t.length >= MIN_SUBSTRING && /^[a-z]/.test(t) && !manifest.stop[t];
    });
    if (!terms.length || !manifest.w.length) return Promise.resolve([]);
    return Promise.all(terms.map(function (t) { return postingsFor(manifest.w, wordBlock, t); }))
      .then(function (sets) {
        return fromTable(intersect(sets));   // every word of the query, not just one
      });
  }

  // An identifier holds no spaces, so "power supply" is a name only once the gap is closed: the name and
  // substring indexes are asked for "powersupply" as well, while the full text keeps the words apart.
  function nameForms(lq) {
    var squashed = lq.replace(/[^a-z0-9]+/g, ""), out = [];
    // The closed-up form is not the only one that can match. A hyphen is in the keys -- almost every MIB
    // name has one, and IF-MIB is filed under "if-mib" -- so the query as typed is a form too, or searching
    // a MIB by its own name finds nothing. Whitespace is in no key, so a query holding it is looked up
    // closed up only, rather than reading a block and scanning a couple of thousand rows to keep none.
    // The full text still sees the words apart -- it splits the query itself.
    if (lq && lq !== squashed && !/\s/.test(lq)) out.push(lq);
    if (squashed) out.push(squashed);
    return out;
  }

  function findName(q, want) {
    var lq = q.toLowerCase().replace(/^.*::/, ""), forms = nameForms(lq);
    var blocks = [], partial = false;
    forms.forEach(function (f) {
      var b = pickBlocks(manifest.n, f);
      partial = partial || b.length > MAX_BLOCKS || fragmentPartial(f);
      b.slice(0, MAX_BLOCKS).forEach(function (i) { if (blocks.indexOf(i) < 0) blocks.push(i); });
    });
    return Promise.all(blocks.map(nameBlock)).then(function (loaded) {
      var rows = [].concat.apply([], loaded).filter(function (r) {
        return forms.some(function (f) { return r[4].indexOf(f) === 0; });
      });
      rows.sort(function (a, b) { return (a[0].length - b[0].length) || cmp(a[0], b[0]); });
      var objects = dedupe(rows.filter(function (r) { return !r[3]; }),
                           function (r) { return r[0] + "\t" + (r[1] || ""); },
                           function (r) { return object(r[2], r[0], r[1]); });
      var mibRows = rows.filter(function (r) { return r[3]; }), vendors = nameVendors(lq);
      var wanted = lq.length >= MIN_SUBSTRING;
      var fragments = wanted ? Promise.all(forms.map(findSubstring)).then(function (sets) {
        return [].concat.apply([], sets);
      }) : Promise.resolve([]);
      return Promise.all([fragments, wanted && want.text ? findText(lq) : []])
        .then(function (both) {
          var inside = both[0], described = both[1];
          // by name and MIB, not by OID: the same name reached by prefix and by fragment is one result,
          // and a MIB that declares a name at two OIDs has one row in the name index and two ids here
          var key = function (o) { return o.name + "\t" + o.mib; };
          var seen = {};
          objects.forEach(function (o) { seen[key(o)] = true; });
          var extra = inside.filter(function (o) {   // and an object both query forms reach is one result
            if (seen[key(o)]) return false;
            seen[key(o)] = true;
            return true;
          });
          var all = rankBy(forms, objects.concat(extra));
          // a description match whose name already matched is not a second result
          var text = described.filter(function (o) { return !seen[key(o)]; });
          return { oid: false, query: q, best: null, branch: null, enterprise: null, allUnder: true,
                   inside: extra.length,   // how many were found by substring rather than by prefix
                   vendors: vendors.slice(0, MAX_RESULTS),
                   mibs: mibRows.slice(0, MAX_RESULTS).map(function (r) { return mibOf(r[2]); }),
                   objects: all.slice(0, MAX_RESULTS), text: text,
                   totals: { vendors: vendors.length, mibs: mibRows.length, objects: all.length,
                             text: text.length },
                   partial: partial };
        });
    });
  }

  // `text` is what the caller does with the description index: the results page shows it as a section of
  // its own, the live dropdown has nowhere to put it, and reading it costs blocks either way.
  function find(q, opts) {
    var want = { text: !opts || opts.text !== false };
    return loadManifest().then(function () {
      if (!isOid(q)) return findName(q, want);
      return findOid(q).then(function (res) {
        if (!empty(res)) return res;   // a query that resolves is never reinterpreted
        var alts = completions(q).slice(0, COMPLETIONS);
        function tryNext(i) {
          if (i >= alts.length) return Promise.resolve(res);
          return findOid(alts[i]).then(function (alt) {
            if (empty(alt)) return tryNext(i + 1);
            alt.completed = q;   // the page says which query this answers
            return alt;
          });
        }
        return tryNext(0);
      });
    });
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
    module.exports = { pickBlocks: pickBlocks, ancestors: ancestors, oidLookup: oidLookup, blockRows: blockRows,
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
    // What the card at the top of the page says: the object itself, an instance of it, a branch with
    // nothing registered at the query, or nothing at all.
    var unregistered = function (res) {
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
      return p;
    };
    var lead = function (res) {
      if (res.best) {
        return "<h2>" + (res.best.instance ? "Instance of" : "Best result") + "</h2><ol class=\"res\">" +
          li(res.best) + "</ol>" + (res.best.instance ? "<p class=\"hint\">" + code(res.best.oid) +
            " is the object; " + code(res.best.instance) + " is the instance read from a device.</p>" : "");
      }
      if (!res.oid) return "";
      if (res.vendors.length || res.mibs.length || res.objects.length) {
        return "<p>Nothing is registered at " + code(res.query) +
          " itself. These are the vendors, MIBs and objects whose OID begins with it.</p>";
      }
      return unregistered(res);
    };
    var render = function (res) {
      var top = lead(res), html = "";
      if (res.completed) {
        html += "<section class=\"card\"><p>Nothing is registered at " + code(res.completed) +
          ". Read as " + code(res.query) + ", a fragment of a longer OID.</p></section>";
      }
      html += top ? "<section class=\"card\">" + top + "</section>" : "";
      html += section("Vendors", res.vendors, res.totals.vendors);
      html += section("MIBs", res.mibs, res.totals.mibs);
      // a string match is not always a descendant: 1.3.6.1.2.1.2.2.1.1 also begins 1.3.6.1.2.1.2.2.1.10
      html += section("Objects", res.objects, res.totals.objects, res.oid && res.objects.length
        ? "<p class=\"hint\">Objects " + (res.allUnder ? "at or below " : "whose OID begins with ") +
          code(res.query) + ".</p>"
        : res.inside ? "<p class=\"hint\">" + res.inside.toLocaleString() + " of these have " +
          code(res.query) + " inside the name rather than at the start.</p>" : "");
      html += section("Mentioned in a description", res.text, res.totals.text, res.text.length
        ? "<p class=\"hint\">Objects whose description uses " + code(res.query) +
          ", though the name does not.</p>" : "");
      // a name query sets `partial` too, and telling someone who typed a name to add OID arcs is no help
      if (res.partial) html += res.oid
        ? "<p class=\"hint\">This OID covers more of the tree than one search can read. " +
          "Type more arcs, or browse <a href=\"" + ROOT + "/oid/\">the OID tree</a>.</p>"
        : "<p class=\"hint\">This query matches more names than one search can read. " +
          "Type more of the name.</p>";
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
      // the dropdown shows names; asking for descriptions would fetch blocks it cannot display
      find(q, { text: false }).then(function (res) { if (my === seq && box.value.trim() === q) show(q, res); });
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
