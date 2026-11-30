from pathlib import Path
import shutil

import pytest

needs_netsnmp = pytest.mark.skipif(not shutil.which("snmptranslate"), reason="net-snmp not installed")
needs_node = pytest.mark.skipif(not shutil.which("node"), reason="node not installed")


@pytest.fixture
def fixtures_dir() -> Path:
    return Path(__file__).parent / "fixtures"


from html import escape as _esc
from html.parser import HTMLParser


class _Canon(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.out = []

    def handle_starttag(self, tag, attrs):
        a = "".join(f' {k}' if v is None else f' {k}="{_esc(v, quote=True)}"' for k, v in sorted(attrs))
        self.out.append(f"<{tag}{a}>")

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        self.out.append(f"</{tag}>")

    def handle_data(self, data):
        self.out.append(data)

    def handle_entityref(self, name):
        self.out.append(f"&{name};")

    def handle_charref(self, name):
        self.out.append(f"&#{name};")


def canon(html: str) -> str:
    """Pages are minified (unquoted, reordered attributes); compare against this canonical form instead:
    every start tag re-serialized with sorted, double-quoted attributes."""
    p = _Canon()
    p.feed(html)
    p.close()
    return "".join(p.out)


def read_packed(path, root):
    """Every block of a packed index, in order, as (first key, block text) -- the inverse of
    search_index.pack, used to check what the writer actually laid down."""
    import gzip
    from mibsite.search_index import PAGE_BLOCKS  # noqa: F401  (the layout's page size)
    data = path.read_bytes()
    spans, out = root["p"], []
    for i in range(0, len(spans), 2):
        page = gzip.decompress(data[spans[i]:spans[i] + spans[i + 1]]).decode()
        prev = ""          # each page front-codes from scratch, so that it can be read on its own
        for line in page.split("\n"):
            off, length, key_part = line.split("\t", 2)
            shared, _, rest = key_part.partition(" ")
            prev = prev[:int(shared)] + rest
            out.append((prev, gzip.decompress(data[int(off):int(off) + int(length)]).decode()))
    return out


def packed_text(path, root):
    """Every block of a packed index joined, for assertions about what is or is not stored."""
    return "".join(text for _, text in read_packed(path, root))
