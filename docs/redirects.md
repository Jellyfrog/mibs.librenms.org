# Redirects

GitHub Pages serves static files and has no way to return a `301 Moved Permanently`. Where a URL on this site
has moved, the build writes a small HTML page at the old address instead: it carries
`<link rel="canonical">` to the new address, a `<meta http-equiv="refresh">` and a `location.replace()` that
keeps any `#anchor`.

That works. Browsers land on the right page, and search engines treat a canonical plus an instant refresh as
a move and pass the old URL's standing to the new one. A real 301 is still better: it is unambiguous, it
costs no round trip and no render, and it never risks a crawler indexing the stub itself.

Cloudflare sits in front of this site, so the redirects can be made real there without changing the build.
The stubs stay in place as a fallback, and nothing breaks if the rules are removed.

## What the build emits

Every build writes `redirects.json` at the site root:

```json
{
  "note": "URL paths this site redirects, oldest first. docs/redirects.md turns them into real 301s.",
  "redirects": [
    {"from": "/mib/_root/IF-MIB/", "to": "/mib/IF-MIB/"},
    {"from": "/vendors/ciscosystems/", "to": "/vendors/cisco/"}
  ]
}
```

Two kinds of entry appear in it.

- **`/mib/_root/<NAME>/` → `/mib/<NAME>/`.** Top-level MIBs used to live under a `_root` segment. One rule
  covers all of them, so there is no need to list them.
- **`/vendors/<old>/` → `/vendors/<new>/`.** A vendor page is served under the name this site gives the
  vendor (`src/mibsite/vendors.py`, `ALIASES`), not under IANA's registered name, because IANA edits those
  entries and the URL must not move when it does. The old slug is derived from the IANA name, so this list
  changes whenever an alias is added or IANA renames an entry. It is finite and short, a few dozen entries.

`/oid/<OID>/` pages are *not* in the list. They are aliases that exist on purpose, pointing at the page of
the object with that OID, and there are over twenty thousand of them. Leave those as the generated stubs,
which are leaner than the ones above: an OID URL carries no `#anchor`, so they need no script.

## Rule 1: the `_root` MIB pages (one wildcard rule)

In the Cloudflare dashboard for the zone: **Rules → Redirect Rules → Create rule**, matching with a wildcard
pattern.

| Field | Value |
| --- | --- |
| Request URL | `https://mibs.librenms.org/mib/_root/*` |
| Target URL | `https://mibs.librenms.org/mib/${1}` |
| Status code | 301 |
| Preserve query string | on |

The equivalent as a filter expression, if you prefer editing the expression directly:

```
starts_with(http.request.uri.path, "/mib/_root/")
```

with a dynamic target of:

```
concat("https://mibs.librenms.org/mib/", substring(http.request.uri.path, 11))
```

A fragment (`#ifInOctets`) is never sent to the server, so the browser keeps it across the redirect by
itself. That is also why the stubs re-apply `location.hash` rather than relying on the refresh alone.

## Rule 2: the renamed vendor pages (a bulk redirect list)

These are individual URL pairs, so they belong in a list rather than a rule:
**Account Home → Bulk Redirects → Create a list**, then upload a CSV and attach the list to a Bulk Redirect
rule for the zone. The free plan's allowance is far more than this site needs; check the current limits in
Cloudflare's documentation.

Build the CSV from `redirects.json` (the `/mib/_root/` entries are dropped, because rule 1 already covers
them):

```bash
curl -s https://mibs.librenms.org/redirects.json \
  | jq -r '["source","destination","status_code"],
           (.redirects[] | select(.from | startswith("/mib/_root/") | not)
            | ["https://mibs.librenms.org" + .from, "https://mibs.librenms.org" + .to, 301])
           | @csv' > vendor-redirects.csv
```

Set **Preserve path suffix** off and **Include subdomains** off; these are exact paths.

## When this needs attention

Re-export the CSV after any build that changes `redirects.json`, which happens when a vendor alias is added
or when IANA renames an entry that this site aliases. Nothing is urgent: until the list is updated, the old
URL still redirects through its stub, one round trip slower.
