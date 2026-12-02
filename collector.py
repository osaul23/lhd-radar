import os, json, re, hashlib, requests
from datetime import datetime, timezone
from bs4 import BeautifulSoup

KEY = os.environ.get("ZENROWS_API_KEY", "").strip()
POS = re.compile(r"\b(lhd|left[\s-]?hand[\s-]?drive|left[\s-]?hand|continental|french\s+reg|spanish\s+reg|german\s+reg|eu\s+spec)\b", re.I)
NEG = re.compile(r"\b(not\s+lhd|rhd|right[\s-]?hand[\s-]?drive|headlight|headlamp|mirror|wiper|carpet|mat|dash|conversion|breaking)\b", re.I)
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
    r = requests.get("https://api.zenrows.com/v1/", params=p, timeout=65)
    r.raise_for_status()
    return r.text

def valid(txt, ask, trusted=False):
    return (1200 <= ask <= 350000) and not NEG.search(txt) and (trusted or bool(POS.search(txt)))

def price(txt):
    m = re.search(r"£\s?([\d,]+)", txt)
    return int(m.group(1).replace(",", "")) if m else 0

def flags_for(txt):
    t, out = txt.lower(), []
    if any(k in t for k in ["no v5", "missing v5", "carte grise", "spanish logbook", "foreign plate"]):
        out.append({"code": "NO_V5C", "label": "No UK V5C", "cost": 450, "severity": "amber"})
    if any(k in t for k in ["no coc", "missing coc"]):
        out.append({"code": "NO_COC", "label": "Missing COC", "cost": 250, "severity": "amber"})
    if "cat n" in t or "category n" in t:
        out.append({"code": "CAT_N", "label": "Cat N Recorded", "cost": 1200, "severity": "red"})
    if "cat s" in t or "category s" in t:
        out.append({"code": "CAT_S", "label": "Cat S Structural", "cost": 2200, "severity": "red"})
    if any(k in t for k in ["no mot", "mot expired", "short mot", "sorn"]):
        out.append({"code": "MOT_LOW", "label": "No / Short MOT", "cost": 350, "severity": "amber"})
    return out

def item(site, title, ask, url):
    u = url.split("?")[0]
    ym = re.search(r"\b(199\d|20[0-2]\d)\b", title)
    vm = VRM.search(title.upper())
    vrm = vm.group(1) if vm else "LHD-UK"
    fp = f"VRM-{vrm.replace(' ', '')}" if vrm != "LHD-UK" else "URL-" + hashlib.md5(u.encode()).hexdigest()[:12].upper()
    return {
        "id": hashlib.md5(u.encode()).hexdigest()[:12], "fingerprint": fp, "vrm": vrm,
        "title": title[:95], "meta": f"{int(ym.group(1)) if ym else 2016} · {site}",
        "town": "UK Nationwide", "askPrice": ask,
        "tradeExit": round(ask * 1.18 / 50) * 50, "euExit": round(ask * 1.29 / 50) * 50,
        "platforms": [site], "flags": flags_for(title), "notes": title, "url": u, "phone": ""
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
                    href = str(it.get("url", "")).strip()
                    if href.startswith("/"):
                        href = base + href
                    ask = int(float(str((it.get("offers") or {}).get("price", 0)).replace(",", "") or 0))
                    if name and href and valid(name, ask, trusted):
                        out.append(item(site, name, ask, href))
        except Exception:
            pass
    return out

def sweep_site(site, url, base, selector, trusted=False, js=True, proxy=True, wait=0, gb=False):
    out = []
    try:
        soup = BeautifulSoup(get_html(url, js=js, proxy=proxy, wait=wait, gb=gb), "lxml")
        out.extend(parse_ld(soup, site, base, trusted))
        seen = {x["url"] for x in out}
        for a in soup.select(selector):
            href = a["href"].split("?")[0]
            if href.startswith("/"):
                href = base + href
            if not href.startswith("http") or href in seen:
                continue
            box = a.find_parent(["li", "article", "section", "div"])
            txt = box.get_text(" ", strip=True) if box else a.get_text(" ", strip=True)
            ask = price(txt)
            if 18 <= len(txt) <= 850 and valid(txt, ask, trusted):
                seen.add(href)
                clean = re.sub(r"(New listing|Opens in a new window or tab|£[\d,]+.*)", "", txt).strip()
                out.append(item(site, clean or txt[:92], ask, href))
    except Exception as e:
        print(f"[{site}] {e}")
    print(f"{site} captured: {len(out)}")
    return out

def main():
    print("ZenRows active:", bool(KEY))
    raw = []
    # 1. Autotrader UK (exact 15:06 config that captured 20 cars + page 2)
    raw += sweep_site("Autotrader", "https://www.autotrader.co.uk/car-search?advertising-location=at_cars&keywords=left%20hand%20drive&postcode=UB9%205AA&sort=most-recent", "https://www.autotrader.co.uk", "a[href*='/car-details/']", True, True, True, 2500, True)
    raw += sweep_site("Autotrader", "https://www.autotrader.co.uk/car-search?advertising-location=at_cars&keywords=left%20hand%20drive&page=2&postcode=UB9%205AA&sort=most-recent", "https://www.autotrader.co.uk", "a[href*='/car-details/']", True, True, True, 2500, True)
    # 2. eBay Motors UK (200 OK with js=True, proxy=True, wait=0, and relaxed card length)
    raw += sweep_site("eBay Motors", "https://www.ebay.co.uk/sch/9801/i.html?_nkw=left+hand+drive&_sop=10&_ipg=120", "https://www.ebay.co.uk", "a[href*='/itm/']", False, True, True, 0, False)
    raw += sweep_site("eBay Motors", "https://www.ebay.co.uk/sch/9801/i.html?_nkw=LHD&_sop=10&_ipg=120", "https://www.ebay.co.uk", "a[href*='/itm/']", False, True, True, 0, False)
    # 3. Exchange & Mart (exact config that captured 10 cars without JS consent wall)
    raw += sweep_site("Exchange & Mart", "https://www.exchangeandmart.co.uk/used-cars-for-sale/left-hand-drive", "https://www.exchangeandmart.co.uk", "a[href]", True, False, False, 0, False)
    # 4 & 5. FreeAds & Friday-Ad UK Motors category roots filtered by LHD
    raw += sweep_site("FreeAds", "https://www.freeads.co.uk/uk/buy-sell/motors/", "https://www.freeads.co.uk", "a[href]", False, False, True, 0, False)
    raw += sweep_site("Friday-Ad", "https://www.friday-ad.co.uk/", "https://www.friday-ad.co.uk", "a[href]", False, False, True, 0, False)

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