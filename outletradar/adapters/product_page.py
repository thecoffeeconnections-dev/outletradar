"""Generic adapter for outlet/sale listings whose product pages carry price meta tags.

Discovers product links on listing pages (link_pattern, {page} placeholder), then
reads each product page:
  price:    <meta property="product:price:amount"> (or og:price:amount), else schema.org JSON-LD
  regular:  regex `regular_rx` on the page text (e.g. "Ord. pris 66,00 kr"), else JSON-LD ListPrice
  title:    h1, else og:title;  image: og:image
Only what the store prints is used: no regular price on the page means no discount is shown.
"""
from __future__ import annotations

import re
from typing import Iterator

from .base import Adapter, register
from . import dom
from .jsonld import extract_products, links_from_listing
from ..normalize import parse_price


def meta_price(value):
    """Meta/JSON prices are machine format ('240.000000'): '.' is always the decimal point."""
    if value is None:
        return None
    v = str(value).strip().replace(",", ".") if str(value).strip().count(",") == 1 and "." not in str(value) else str(value).strip()
    try:
        return float(v)
    except ValueError:
        return parse_price(value)


def _meta(root, *names):
    for m in root.find_all("meta"):
        k = m.attrs.get("property") or m.attrs.get("name") or ""
        if k in names and m.attrs.get("content"):
            return m.attrs["content"].strip()
    return None


def _find_image(root, base_url: str, pattern: str | None):
    """First product photo whose URL matches `pattern` (used when og:image is only the shop logo)."""
    if not pattern:
        return None
    from urllib.parse import urljoin
    rx = re.compile(pattern)
    for tag in root.find_all("img") + root.find_all("source") + root.find_all("a") + root.find_all("link"):
        for attr in ("src", "data-src", "data-lazy-src", "srcset", "data-srcset", "href"):
            v = tag.attrs.get(attr)
            if not v:
                continue
            for cand in (c.strip().split(" ")[0] for c in v.split(",")):
                if cand and rx.search(cand):
                    return urljoin(base_url, cand)
    return None


def parse_product_page(html: str, url: str, cfg: dict) -> dict | None:
    root = dom.parse(html)
    ld = next(iter(extract_products(html, url)), {})
    price = meta_price(_meta(root, "product:price:amount", "og:price:amount")) or parse_price(ld.get("price"))
    if price is None and cfg.get("price_rx"):
        for x in root.find_all("script") + root.find_all("style"):
            x.children = []
        m = re.search(cfg["price_rx"], root.get_text(" "), re.I)
        price = parse_price(m.group(1)) if m else None
    if price is None:
        return None
    for s in root.find_all("script") + root.find_all("style"):
        s.children = []
    text = root.get_text(" ")
    h1 = next(iter(root.find_all("h1")), None)
    title = (h1.get_text(" ").strip() if h1 else "") or _meta(root, "og:title") or ld.get("title") or ""
    title = re.sub(r"\s+", " ", re.sub(r"\s*[|]\s*[^|]+$", "", title)).strip()
    if not title:
        return None
    regular = None
    if cfg.get("regular_rx"):
        m = re.search(cfg["regular_rx"], text, re.I)
        if m:
            regular = parse_price(m.group(1))
    regular = regular or parse_price(ld.get("regular_price"))
    stock = re.search(cfg["stock_rx"], text, re.I) if cfg.get("stock_rx") else None
    cond = re.search(cfg["condition_rx"], text, re.I | re.S) if cfg.get("condition_rx") else None
    return {
        "title": title,
        "price": price,
        "regular_price": regular if regular and regular > price else None,
        "currency": _meta(root, "product:price:currency") or ld.get("currency") or cfg.get("currency", "SEK"),
        "condition_text": (cond.group(1).strip() if cond else None) or cfg.get("condition_text"),
        "category": cfg.get("category"),
        "url": url,
        "image_url": (_find_image(root, url, cfg["image_pattern"]) if cfg.get("image_pattern")
                      else _meta(root, "og:image") or ld.get("image_url")),
        "brand": ld.get("brand"),
        "availability_text": stock.group(0) if stock else None,
    }


@register("product_page")
class ProductPageAdapter(Adapter):
    def discover(self) -> list[str]:
        pat = self.cfg["link_pattern"]
        urls: list[str] = []
        for lu in self.cfg.get("listing_urls", []):
            for i in range(1, self.cfg.get("pages", 1) + 1):
                u = lu.format(page=i)
                try:
                    html = self.fetcher.get(u)
                except Exception as e:
                    print(f"  [debug] listing {u} failed: {e}")
                    break
                found = links_from_listing(html, u, pat)
                if not found:
                    sample = [a.attrs.get("href") for a in dom.parse(html).find_all("a") if a.attrs.get("href")][:12]
                    print(f"  [debug] {u}: {len(html)} bytes, 0 links match {pat!r}; sample hrefs: {sample}")
                    break
                urls += found
                if "{page}" not in lu:
                    break
        return list(dict.fromkeys(urls))[: self.cfg.get("max_products", 400)]

    def records(self) -> Iterator[dict]:
        for url in self.rotate(self.discover()):
            self.attempted += 1
            try:
                rec = parse_product_page(self.fetcher.get(url), url, self.cfg)
            except Exception as e:
                yield {"_error": f"{url}: {e}"}
                continue
            if rec and self.cfg.get("image_pattern") and not rec.get("image_url") and not getattr(self, "_img_debugged", False):
                self._img_debugged = True
                imgs = [i.attrs.get("src") or i.attrs.get("data-src") or i.attrs.get("srcset") for i in dom.parse(self.fetcher.get(url)).find_all("img")]
                print(f"  [debug] no image matching {self.cfg['image_pattern']!r} on {url}; img attrs: {imgs[:12]}")
            if rec:
                yield rec
            elif not getattr(self, "_debugged", False):
                self._debugged = True
                html = self.fetcher.get(url)
                metas = [(m.attrs.get("property") or m.attrs.get("name")) for m in dom.parse(html).find_all("meta")]
                print(f"  [debug] no price on {url}: {len(html)} bytes, ld+json={'ld+json' in html}, metas={[m for m in metas if m][:25]}")
                import re as _re
                types = _re.findall(r'"@type"\s*:\s*"([^"]+)"', html)[:15]
                root = dom.parse(html)
                for x in root.find_all("script") + root.find_all("style"):
                    x.children = []
                txt = root.get_text(" ")
                prices = [txt[max(0, m.start()-60):m.end()+20].replace("\n", " ") for m in _re.finditer(r"(?:\d[\d\s\u00a0.,]*\s?(?:kr|SEK|:-)|SEK\s?\d[\d\s,.]*)", txt)][:4]
                print(f"  [debug] ld types={types}; price texts={prices}")
