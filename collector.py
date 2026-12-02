import os, sys, json, re, hashlib, requests
from datetime import datetime, timezone, timedelta
from bs4 import BeautifulSoup

KEY = os.environ.get("ZENROWS_API_KEY", "").strip()
FAST_MODE = "--fast" in sys.argv
MIN_YEAR = 2005

POS = re.compile(r"\b(lhd|left[\s-]?hand[\s-]?drive|left[\s-]?hand|continental|french\s+reg|spanish\s+reg|german\s+reg|eu\s+spec)\b", re.I)
NEG = re.compile(r"\b(not\s+lhd|rhd|right[\s-]?hand[\s-]?drive|headlight|headlamp|mirror|wiper|carpet|mat|dash|conversion|breaking)\b", re.I)
PREFIX = re.compile(r"^(?:ad\s+)?(?:reserve\s+online\s+)?advert\s+Toggle pictures left\s+Toggle pictures right\s+\d+/\d+\s*", re.I)
NOISE = re.compile(r"(Image not available|Loading\.+|Private seller|Trade seller|Save|Compare|New listing|Opens in a new window or tab|£[\d,]+.*)", re.I)
VRM = re.compile(r"\b([A-Z]{2}[0-9]{2}\s?[A-Z]{3})\b")
YEAR_RE = re.compile(r"\b(19[5-9]\d|20[0-2]\d)\b")
PRE_2005_PLATE = re.compile(r"\b[A-Z]{2}(?:51|02|52|03|53|04|54)\s?[A-Z]{3}\b|\b[A-HJ-NP-TV-Y]\d{1,3}\s?[A-Z]{3}\b")

def get_html(url, js=True, proxy=True, wait=0, gb=False):
    if not KEY:
        return requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=25).text
    p = {"url": url, "apikey": KEY}
    if js: p["js_render"] = "true"
    if wait: p["wait"] = str(wait)
    if proxy: p["premium_proxy"] = "true"
    if gb: p["proxy_country"] = "gb"
    r = requests.get("https://api.zenrows.com/v1/", params=p, timeout=35)
    r.raise_for_status()
    return r.text

def is_2005_plus(txt):
    up = txt.upper()
    if PRE_2005_PLATE.search(up):
        return False
    years = [int(y) for y in YEAR_RE.findall(txt)]
    if years and max(years) < MIN_YEAR:
        return False
    return True

def valid(txt, ask, trusted=False):
    return (1200 <= ask <= 350000) and not NEG.search(txt) and is_2005_plus(txt) and (trusted or bool(POS.search(txt)))

def price(txt):
    m = re.search(r"£\s?([\d,]+)", txt)
    return int(m.group(1).replace(",", "")) if m else 0

def flags_for(txt):
    t, out = txt.lower(), []
    if any(k in t for k in ["no v5", "missing v5", "carte grise", "spanish logbook", "spanish reg", "french reg", "german reg", "portuguese reg", "foreign plate", "unregistered"]):
        out.append({"code": "NO_V5C", "label": "Foreign / No UK V5C", "severity": "amber"})
    if any(k in t for k in ["no coc", "missing coc", "certificate of conformity"]):
        out.append({"code": "NO_COC", "label": "Missing COC", "severity": "amber"})
    if "cat n" in t or "category n" in t:
        out.append({"code": "CAT_N", "label": "Cat N Recorded", "severity": "red"})
    if "cat s" in t or "category s" in t:
        out.append({"code": "CAT_S", "label": "Cat S Structural", "severity": "red"})
    if any(k in t for k in ["no mot", "mot expired", "short mot", "sorn"]):
        out.append({"code": "MOT_LOW", "label": "No / Short MOT", "severity": "amber"})
    return out

def make_item(site, title, full_txt, ask, url, now_iso):
    u = url.split("?")[0]
    clean = PREFIX.sub("", title).strip()
    clean = re.sub(r"\s+", " ", NOISE.sub(" ", clean)).strip()
    if len(clean) < 6:
        fallback = PREFIX.sub("", full_txt).strip()
        clean = re.sub(r"\s+", " ", NOISE.sub(" ", fallback)).strip()[:92]
    years = [int(y) for y in YEAR_RE.findall(full_txt) if int(y) >= MIN_YEAR]
    vm = VRM.search(full_txt.upper())
    vrm = vm.group(1) if vm else "LHD-UK"
    fp = f"VRM-{vrm.replace(' ', '')}" if vrm != "LHD-UK" else "URL-" + hashlib.md5(u.encode()).hexdigest()[:12].upper()
    return {
        "id": hashlib.md5(u.encode()).hexdigest()[:12], "fingerprint": fp, "vrm": vrm,
        "title": clean[:95], "meta": f"{years[0] if years else 2016} · {site}",
        "town": "UK Nationwide", "askPrice": ask, "platforms": [site],
        "flags": flags_for(full_txt), "notes": full_txt[:300], "url": u,
        "firstSeen": now_iso, "lastSeen": now_iso
    }

def parse_ld(soup, site, base, trusted, now_iso):
    out = []
    for s in soup.select('script[type="application/ld+json"]'):
        try:
            data = json.loads(s.string or "")
            for n in (data if isinstance(data, list) else [data]):
                for e in (n.get("itemListElement", []) if isinstance(n, dict) else []):
                    it = e.get("item", e) if isinstance(e, dict) else {}
                    name = str(it.get("name", "")).strip()
                    desc = str(it.get("description", "")).strip()
                    href = str(it.get("url", "")).strip()
                    if href.startswith("/"): href = base + href
                    ask = int(float(str((it.get("offers") or {}).get("price", 0)).replace(",", "") or 0))
                    if name and href and valid(f"{name} {desc}", ask, trusted):
                        out.append(make_item(site, name, f"{name} {desc}", ask, href, now_iso))
        except Exception:
            pass
    return out

def sweep_paginated(site, url_fn, base, selector, now_iso, trusted=False, js=True, proxy=True, wait=0, gb=False, max_len=1800, max_pages=15):
    limit = 1 if FAST_MODE else max_pages
    site_items, seen_urls = [], set()
    for pg in range(1, limit + 1):
        url = url_fn(pg)
        added = 0
        try:
            soup = BeautifulSoup(get_html(url, js=js, proxy=proxy, wait=wait, gb=gb), "lxml")
            for item in parse_ld(soup, site, base, trusted, now_iso):
                if item["url"] not in seen_urls:
                    seen_urls.add(item["url"])
                    site_items.append(item)
                    added += 1
            for a in soup.select(selector):
                href = a["href"].split("?")[0]
                if href.startswith("/"): href = base + href
                if not href.startswith("http") or href in seen_urls or href.rstrip("/") == url.rstrip("/"):
                    continue
                box = a.find_parent(["li", "article", "section"]) or a.find_parent("div")
                txt = box.get_text(" ", strip=True) if box else a.get_text(" ", strip=True)
                ask = price(txt)
                if 18 <= len(txt) <= max_len and valid(txt, ask, trusted):
                    seen_urls.add(href)
                    head = box.select_one("h2, h3, .s-item__title, .s-card__title") if box else None
                    raw_title = head.get_text(" ", strip=True) if head else txt
                    site_items.append(make_item(site, raw_title, txt, ask, href, now_iso))
                    added += 1
        except Exception as e:
            print(f"[{site} p{pg}] {e}")
            break
        if added == 0:
            break
    print(f"{site} captured: {len(site_items)} (mode={'FAST' if FAST_MODE else 'DEEP'}, stopped at p{pg})")
    return site_items

def main():
    print("ZenRows active:", bool(KEY), "| Fast mode:", FAST_MODE, "| Min year:", MIN_YEAR)
    now = datetime.now(timezone.utc)
    now_iso = now.isoformat()
    cutoff = now - timedelta(days=14)

    prev_map = {}
    try:
        with open("listings.json", "r", encoding="utf-8") as f:
            for item in json.load(f).get("listings", []):
                if item.get("fingerprint") and is_2005_plus(f"{item.get('title', '')} {item.get('vrm', '')} {item.get('notes', '')}"):
                    prev_map[item["fingerprint"]] = item
    except Exception:
        pass

    raw = []
    # 1. Autotrader UK (2005+ floor in URL + parser)
    for kw in ("left%20hand%20drive", "lhd"):
        raw += sweep_paginated("Autotrader", lambda pg, k=kw: f"https://www.autotrader.co.uk/car-search?advertising-location=at_cars&keywords={k}&page={pg}&postcode=UB9%205AA&sort=most-recent&year-from={MIN_YEAR}", "https://www.autotrader.co.uk", "a[href*='/car-details/']", now_iso, True, True, True, 2000, True)
    # 2. eBay Motors UK
    for kw in ("left+hand+drive", "lhd"):
        raw += sweep_paginated("eBay Motors", lambda pg, k=kw: f"https://www.ebay.co.uk/sch/9801/i.html?_nkw={k}&_sop=10&_ipg=120&_pgn={pg}", "https://www.ebay.co.uk", "a[href*='/itm/']", now_iso, False, True, True, 0, False)
    # 3. Gumtree UK
    raw += sweep_paginated("Gumtree", lambda pg: "https://www.gumtree.com/cars-vans-motorbikes/cars/uk/srpsearch+left+hand+drive" if pg == 1 else f"https://www.gumtree.com/cars-vans-motorbikes/cars/uk/page{pg}/srpsearch+left+hand+drive", "https://www.gumtree.com", "a[href*='/p/']", now_iso, True, True, True, 1200, True)
    # 4. PistonHeads UK LHD (2005+ floor in URL + parser)
    raw += sweep_paginated("PistonHeads", lambda pg: f"https://www.pistonheads.com/buy/search?lhd=true&page={pg}&year-from={MIN_YEAR}", "https://www.pistonheads.com", "a[href*='/buy/listing/']", now_iso, True, True, True, 1200, True)
    # 5. Car & Classic UK LHD
    raw += sweep_paginated("Car & Classic", lambda pg: f"https://www.carandclassic.com/list/0/lhd/?page={pg}", "https://www.carandclassic.com", "a[href*='/l/'], a[href*='/car/']", now_iso, False, True, True, 1200, True)
    # 6. Exchange & Mart UK LHD
    raw += sweep_paginated("Exchange & Mart", lambda pg: f"https://www.exchangeandmart.co.uk/used-cars-for-sale?keyword=left+hand+drive&page={pg}", "https://www.exchangeandmart.co.uk", "a[href*='/used-cars-for-sale/']", now_iso, True, True, True, 1200, True, max_len=1400)

    dedup = dict(prev_map) if FAST_MODE else {}
    new_count = 0

    for x in raw:
        fp = x["fingerprint"]
        if fp in prev_map:
            x["firstSeen"] = prev_map[fp].get("firstSeen", now_iso)
        else:
            new_count += 1

        if fp not in dedup:
            dedup[fp] = x
        else:
            for p in x["platforms"]:
                if p not in dedup[fp]["platforms"]:
                    dedup[fp]["platforms"].append(p)
            dedup[fp]["askPrice"] = min(dedup[fp]["askPrice"], x["askPrice"])
            dedup[fp]["lastSeen"] = now_iso

    final = []
    for x in dedup.values():
        try:
            fs = datetime.fromisoformat(x["firstSeen"])
            if fs >= cutoff:
                final.append(x)
        except Exception:
            final.append(x)

    final.sort(key=lambda x: x.get("firstSeen", ""), reverse=True)

    if len(final) < 15:
        raise SystemExit(f"Aborting overwrite: suspiciously low count ({len(final)})")

    with open("listings.json", "w", encoding="utf-8") as f:
        json.dump({"generatedAt": now_iso, "totalUnique": len(final), "listings": final}, f, indent=2)
    print(f"Total active 2005+ written: {len(final)} | Brand new arrivals: {new_count}")

if __name__ == "__main__":
    main()