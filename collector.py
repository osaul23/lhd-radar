import os, json, re, hashlib, requests
from datetime import datetime, timezone
from bs4 import BeautifulSoup

KEY = os.environ.get("ZENROWS_API_KEY", "").strip()
POS = re.compile(r"\b(lhd|left[\s-]?hand[\s-]?drive|left[\s-]?hand|continental|french\s+reg|spanish\s+reg|german\s+reg|eu\s+spec)\b", re.I)
NEG = re.compile(r"\b(not\s+lhd|rhd|right[\s-]?hand[\s-]?drive|headlight|headlamp|mirror|wiper|carpet|mat|dash|conversion|breaking)\b", re.I)
PREFIX = re.compile(r"^(?:ad\s+)?(?:reserve\s+online\s+)?advert\s+Toggle pictures left\s+Toggle pictures right\s+\d+/\d+\s*", re.I)
NOISE = re.compile(r"(Image not available|Loading\.+|Private seller|Trade seller|Save|Compare|New listing|Opens in a new window or tab|£[\d,]+.*)", re.I)
VRM = re.compile(r"\b([A-Z]{2}[0-9]{2}\s?[A-Z]{3})\b")

def get_html(url, js=True, proxy=True, wait=0, gb=False):
    if not KEY:
        return requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=25).text
    p = {"url": url, "apikey": KEY}
    if js:
        p["js_render"] = "true"
    if wait:
        p["wait"] = str(wait)
    if proxy:
        p["premium_proxy"] = "true"
    if gb:
        p["proxy_country"] = "gb"
    r = requests.get("https://api.zenrows.com/v1/", params=p, timeout=35)
    r.raise_for_status()
    return r.text

def valid(txt, ask, trusted=False):
    return (1200 <= ask <= 350000) and not NEG.search(txt) and (trusted or bool(POS.search(txt)))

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

def make_item(site, title, full_txt, ask, url):
    u = url.split("?")[0]
    clean = PREFIX.sub("", title).strip()
    clean = re.sub(r"\s+", " ", NOISE.sub(" ", clean)).strip()
    if len(clean) < 6:
        fallback = PREFIX.sub("", full_txt).strip()
        clean = re.sub(r"\s+", " ", NOISE.sub(" ", fallback)).strip()[:92]
    ym = re.search(r"\b(199\d|20[0-2]\d)\b", full_txt)
    vm = VRM.search(full_txt.upper())
    vrm = vm.group(1) if vm else "LHD-UK"
    fp = f"VRM-{vrm.replace(' ', '')}" if vrm != "LHD-UK" else "URL-" + hashlib.md5(u.encode()).hexdigest()[:12].upper()
    return {
        "id": hashlib.md5(u.encode()).hexdigest()[:12], "fingerprint": fp, "vrm": vrm,
        "title": clean[:95], "meta": f"{int(ym.group(1)) if ym else 2016} · {site}",
        "town": "UK Nationwide", "askPrice": ask, "platforms": [site],
        "flags": flags_for(full_txt), "notes": full_txt[:300], "url": u
    }

def parse_ld(soup, site, base, trusted):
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
                    if href.startswith("/"):
                        href = base + href
                    ask = int(float(str((it.get("offers") or {}).get("price", 0)).replace(",", "") or 0))
                    if name and href and valid(f"{name} {desc}", ask, trusted):
                        out.append(make_item(site, name, f"{name} {desc}", ask, href))
        except Exception:
            pass
    return out

def sweep_site(site, url, base, selector, trusted=False, js=True, proxy=True, wait=0, gb=False, max_len=1800):
    out = []
    try:
        soup = BeautifulSoup(get_html(url, js=js, proxy=proxy, wait=wait, gb=gb), "lxml")
        out.extend(parse_ld(soup, site, base, trusted))
        seen = {x["url"] for x in out}
        for a in soup.select(selector):
            href = a["href"].split("?")[0]
            if href.startswith("/"):
                href = base + href
            if not href.startswith("http") or href in seen or href.rstrip("/") == url.rstrip("/"):
                continue
            box = a.find_parent(["li", "article", "section"]) or a.find_parent("div")
            txt = box.get_text(" ", strip=True) if box else a.get_text(" ", strip=True)
            ask = price(txt)
            if 18 <= len(txt) <= max_len and valid(txt, ask, trusted):
                seen.add(href)
                head = box.select_one("h2, h3, .s-item__title, .s-card__title") if box else None
                raw_title = head.get_text(" ", strip=True) if head else txt
                out.append(make_item(site, raw_title, txt, ask, href))
    except Exception as e:
        print(f"[{site}] {e}")
    print(f"{site} captured: {len(out)}")
    return out

def main():
    print("ZenRows active:", bool(KEY))
    raw = []
    # 1. Autotrader UK
    for pg in (1, 2):
        raw += sweep_site("Autotrader", f"https://www.autotrader.co.uk/car-search?advertising-location=at_cars&keywords=left%20hand%20drive&page={pg}&postcode=UB9%205AA&sort=most-recent", "https://www.autotrader.co.uk", "a[href*='/car-details/']", True, True, True, 2500, True)
    # 2. eBay Motors UK
    raw += sweep_site("eBay Motors", "https://www.ebay.co.uk/sch/9801/i.html?_nkw=left+hand+drive&_sop=10&_ipg=120", "https://www.ebay.co.uk", "a[href*='/itm/']", False, True, True, 0, False)
    # 3. Gumtree UK
    raw += sweep_site("Gumtree", "https://www.gumtree.com/cars-vans-motorbikes/cars/uk/srpsearch+left+hand+drive", "https://www.gumtree.com", "a[href*='/p/']", True, True, True, 1500, True)
    # 4. PistonHeads UK LHD
    raw += sweep_site("PistonHeads", "https://www.pistonheads.com/buy/search?lhd=true", "https://www.pistonheads.com", "a[href*='/buy/listing/']", True, True, True, 1500, True)
    # 5. Car & Classic UK LHD (verified /list/0/lhd/ with /l/ and /car/ advert links)
    raw += sweep_site("Car & Classic", "https://www.carandclassic.com/list/0/lhd/", "https://www.carandclassic.com", "a[href*='/l/'], a[href*='/car/']", False, True, True, 1500, True)
    # 6. Exchange & Mart UK LHD (GB residential proxy + JSON-LD fallback)
    raw += sweep_site("Exchange & Mart", "https://www.exchangeandmart.co.uk/used-cars-for-sale/left-hand-drive", "https://www.exchangeandmart.co.uk", "a[href*='/used-cars-for-sale/']", True, True, True, 1500, True, max_len=1400)

    dedup = {}
    for x in raw:
        fp = x["fingerprint"]
        if fp not in dedup:
            dedup[fp] = x
        else:
            for p in x["platforms"]:
                if p not in dedup[fp]["platforms"]:
                    dedup[fp]["platforms"].append(p)
            dedup[fp]["askPrice"] = min(dedup[fp]["askPrice"], x["askPrice"])

    final = list(dedup.values())
    with open("listings.json", "w", encoding="utf-8") as f:
        json.dump({"generatedAt": datetime.now(timezone.utc).isoformat(), "totalUnique": len(final), "listings": final}, f, indent=2)
    print("Total unique UK LHD vehicles written:", len(final))

if __name__ == "__main__":
    main()