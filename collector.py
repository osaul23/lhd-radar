import os, sys, json, re, time, hashlib, requests
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone, timedelta
from bs4 import BeautifulSoup

KEY = os.environ.get("ZENROWS_API_KEY", "").strip()
DEEP_MODE = "--deep" in sys.argv
MIN_YEAR = 2005
EBAY_YEARS = "%7C".join(str(y) for y in range(MIN_YEAR, 2028))

# eBay caps _sasl at 10 seller IDs; Palm Prestige Ltd is blocked by LH_Private=1 + DEALER_BLOCK_RE
BLOCKED_EBAY_SELLERS = ",".join([
    "lhdvancentreuk",
    "5a_auto",
    "cheshamlhd164",
    "ajvans",
    "bucks-apex-automotive",
    "the_motoring_team",
    "adp1_32",
    "thackraycarsales",
    "uklefthanddrive",
    "simplyexports",
])

POS = re.compile(r"\b(lhd|left[\s-]?hand[\s-]?drive|left[\s-]?hand|continental|french\s+reg|spanish\s+reg|german\s+reg|belgian\s+reg|eu\s+reg|eu\s+spec)\b", re.I)
NEG = re.compile(r"\b(not\s+lhd|rhd|right[\s-]?hand[\s-]?drive|headlight|headlamp|mirror|wiper|carpet|mat|dash|conversion|breaking)\b", re.I)
PREFIX = re.compile(r"^(?:ad\s+)?(?:reserve\s+online\s+)?advert\s+Toggle pictures left\s+Toggle pictures right\s+\d+/\d+\s*|^\d+\s*/\s*\d+\s*", re.I)
NOISE = re.compile(r"(Image not available|Loading\.+|Navigate left|Navigate right|Toggle pictures left|Toggle pictures right|PistonHeads Private Left-Hand Drive|Private seller|Trade seller|Save|Compare|New listing|Opens in a new window or tab|£\s?[\d,]+(?:\.\d{2})?)", re.I)
VRM = re.compile(r"\b([A-Z]{2}[0-9]{2}\s?[A-Z]{3})\b")
YEAR_RE = re.compile(r"\b(19[5-9]\d|20[0-2]\d)\b")
PRE_2005_PLATE = re.compile(
    r"\b[A-Z]{2}(?:51|02|52|03|53|04|54)\s?[A-Z]{3}\b|"
    r"\b[A-HJ-NP-TV-Y]\d{1,3}\s?[A-Z]{3}\b|"
    r"\b[A-Z]{3}\s?\d{1,3}[A-HJ-NP-TV-Y]\b"
)
NON_YEAR_NUMS_RE = re.compile(
    r"£\s?[\d,]+(?:\.\d{2})?|"
    r"\b\d{4}\s*(?:\(?\s*cc\s*\)?|cm3|miles?|mi|km|kms|bhp|ps|hp|kw)\b|"
    r"\b(?:mot|tax|until|till|exp(?:ires|iry)?|serviced)\s*(?:to|until|in)?\s*(?:[a-z]{3,9}\s+)?20[2-3]\d\b",
    re.I,
)

DEALER_BLOCK_RE = re.compile(
    r"(simply[\s_-]*exports?|lhd[\s_-]*van[\s_-]*centre(?:[\s_-]*uk)?|5a[\s_-]*auto|chesham[\s_-]*lhd(?:164)?|"
    r"chesham\s+left\s+hand|aj[\s_-]*vans?|bucks[\s_-]*apex[\s_-]*automotive|the[\s_-]*motoring[\s_-]*team|"
    r"adp1[\s_-]*32|thackray[\s_-]*car[\s_-]*sales|uk[\s_-]*left[\s_-]*hand[\s_-]*drive|palm[\s_-]*prestige|"
    r"prestige[\s.]*lhd|euro\s*uk|lhd\s*place|world\s+of\s+lhd|trans\s*european|"
    r"left\s*hand\s*drive\s*centre|left\s*hand\s*drive\s*specialist|lhd\s*specialist|"
    r"lhd\s*centre|continental\s*cars|european\s*car\s*centre|spanish\s+lhd\s+in\s+spain|"
    r"\b(?:ltd|limited|llp|plc)\b|(?:\.london\b)|"
    r"\b(?:trade\s+seller|seller\s*:\s*trade|business\s+seller|registered\s+as\s+a\s+business|call\s+seller|"
    r"dealer|dealership|motor\s+group|motors|car\s+sales|autosales|auto\s+centre|"
    r"showroom|forecourt|in\s+stock|our\s+stock|visit\s+us|open\s+7\s+days|opening\s+hours|"
    r"viewings?\s+by\s+appointment|appointment\s+only|vat\s+inc|plus\s+vat|\+\s*vat|vat\s+qualifying|"
    r"finance\s+available|low\s+rate\s+finance|hp\s+and\s+pcp|part\s+exchange|px\s+welcome|"
    r"warranty\s+included|months\s+warranty|extendable\s+warranty|delivery\s+available|"
    r"nationwide\s+delivery|card\s+payments|all\s+major\s+cards|admin\s+fee)\b)",
    re.I,
)

PRIVATE_RE = re.compile(
    r"\b(private\s+seller|private\s+sale|private\s+owner|my\s+car|owned\s+by\s+me|reluctant\s+sale|genuine\s+reason\s+for\s+sale)\b",
    re.I,
)

def is_private_seller(txt, site):
    if DEALER_BLOCK_RE.search(txt):
        return False
    if site == "Autotrader":
        return bool(re.search(r"\bprivate\s+seller\b", txt, re.I))
    if PRIVATE_RE.search(txt):
        return True
    if site in ("Gumtree", "eBay Motors", "Preloved"):
        return True
    return False

def extract_img(box, base):
    if not box:
        return ""
    for img in box.select("img"):
        src = (
            img.get("src")
            or img.get("data-src")
            or img.get("data-lazy-src")
            or img.get("data-oi-src")
            or ""
        ).strip()
        if not src and img.get("srcset"):
            src = img.get("srcset").split(",")[0].strip().split(" ")[0].strip()
        if not src or src.startswith("data:") or any(bad in src.lower() for bad in ("placeholder", "blank", "spacer", "s_1x2", "logo", "icon")):
            continue
        if src.startswith("//"):
            src = "https:" + src
        elif src.startswith("/"):
            src = base + src
        if src.startswith("http"):
            return src
    return ""

def get_html(url, js=True, proxy=True, wait=0, gb=False, timeout=35):
    if not KEY:
        return requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=timeout).text
    p = {"url": url, "apikey": KEY}
    if js: p["js_render"] = "true"
    if wait: p["wait"] = str(wait)
    if proxy: p["premium_proxy"] = "true"
    if gb: p["proxy_country"] = "gb"
    for attempt in range(2):
        try:
            r = requests.get("https://api.zenrows.com/v1/", params=p, timeout=timeout)
            r.raise_for_status()
            return r.text
        except (requests.exceptions.ReadTimeout, requests.exceptions.ConnectionError):
            if attempt == 0:
                time.sleep(1.5)
                continue
            raise

def verify_detail_seller(item):
    site = (item.get("platforms") or [""])[0]
    if site in ("Autotrader", "eBay Motors"):
        return True
    try:
        html = get_html(item["url"], js=True, proxy=True, wait=1000, gb=True, timeout=30)
        soup = BeautifulSoup(html, "lxml")
        for tag in soup(["script", "style", "footer", "nav"]):
            tag.decompose()
        page_txt = soup.get_text(" ", strip=True)
        if DEALER_BLOCK_RE.search(page_txt):
            print(f"[BLOCKED TRADER] {site}: {item['title'][:55]}")
            return False
        if site == "Gumtree" and "send seller a message" not in page_txt.lower() and "posting for" not in page_txt.lower():
            print(f"[UNVERIFIED GUMTREE SHELL] {item['url']}")
            return False
        return True
    except Exception as e:
        print(f"[Detail check failed - rejected] {item['url']}: {e}")
        return False

def extract_years(txt):
    cleaned = NON_YEAR_NUMS_RE.sub(" ", txt)
    return [int(y) for y in YEAR_RE.findall(cleaned)]

def is_2005_plus(txt):
    if PRE_2005_PLATE.search(txt.upper()):
        return False
    years = extract_years(txt)
    return not (years and min(years) < MIN_YEAR)

def valid(txt, ask, site, trusted=False):
    return (
        (1200 <= ask <= 350000)
        and not NEG.search(txt)
        and is_2005_plus(txt)
        and (trusted or bool(POS.search(txt)))
        and is_private_seller(txt, site)
    )

def price(txt):
    m = re.search(r"£\s?([\d,]+)", txt)
    return int(m.group(1).replace(",", "")) if m else 0

def flags_for(txt):
    t, out = txt.lower(), []
    if any(k in t for k in [
        "no v5", "missing v5", "carte grise", "spanish logbook", "spanish reg",
        "french reg", "german reg", "portuguese reg", "belgian reg", "belgium",
        "eu reg", "foreign plate", "unregistered"
    ]):
        out.append({"code": "NO_V5C", "label": "Foreign / No UK V5C", "severity": "amber"})
    if any(k in t for k in ["no coc", "missing coc", "without coc", "certificate of conformity"]):
        out.append({"code": "NO_COC", "label": "Missing COC", "severity": "amber"})
    if "cat n" in t or "category n" in t:
        out.append({"code": "CAT_N", "label": "Cat N Recorded", "severity": "red"})
    if "cat s" in t or "category s" in t:
        out.append({"code": "CAT_S", "label": "Cat S Structural", "severity": "red"})
    if any(k in t for k in ["no mot", "mot expired", "short mot", "sorn"]):
        out.append({"code": "MOT_LOW", "label": "No / Short MOT", "severity": "amber"})
    return out

def clean_title_str(raw, fallback=""):
    c = re.sub(r"\s+", " ", NOISE.sub(" ", PREFIX.sub("", raw).strip())).strip()
    if len(c) < 6 and fallback:
        c = re.sub(r"\s+", " ", NOISE.sub(" ", PREFIX.sub("", fallback).strip())).strip()[:92]
    return c[:95]

def make_item(site, title, full_txt, ask, url, now_iso, image=""):
    u = url.split("?")[0]
    clean = clean_title_str(title, full_txt)
    years = [y for y in extract_years(full_txt) if y >= MIN_YEAR]
    vm = VRM.search(full_txt.upper())
    vrm = vm.group(1) if vm else "LHD-UK"
    fp = f"VRM-{vrm.replace(' ', '')}" if vrm != "LHD-UK" else "URL-" + hashlib.md5(u.encode()).hexdigest()[:12].upper()
    return {
        "id": hashlib.md5(u.encode()).hexdigest()[:12], "fingerprint": fp, "vrm": vrm,
        "title": clean, "meta": f"{years[0] if years else 2016} · {site}",
        "town": "UK Nationwide", "askPrice": ask, "platforms": [site],
        "sellerType": "private",
        "sellerVerified": (site in ("Autotrader", "eBay Motors")),
        "image": image,
        "flags": flags_for(full_txt), "notes": clean_title_str(full_txt, full_txt)[:300], "url": u,
        "firstSeen": now_iso, "lastSeen": now_iso
    }

def parse_ld(soup, site, base, trusted, now_iso):
    if site == "PistonHeads":
        return []
    out = []
    for s in soup.select('script[type="application/ld+json"]'):
        try:
            data = json.loads(s.string or "")
            for n in (data if isinstance(data, list) else [data]):
                for e in (n.get("itemListElement", []) if isinstance(n, dict) else []):
                    it = e.get("item", e) if isinstance(e, dict) else {}
                    name = str(it.get("name", "")).strip()
                    desc = str(it.get("description", "")).strip()
                    seller_name = str((it.get("seller") or {}).get("name", "")).strip() if isinstance(it.get("seller"), dict) else ""
                    href = str(it.get("url", "")).strip()
                    img = it.get("image", "")
                    if isinstance(img, list):
                        img = img[0] if img else ""
                    if isinstance(img, dict):
                        img = img.get("url", "")
                    img_str = str(img or "").strip()
                    if href.startswith("/"): href = base + href
                    if img_str.startswith("//"): img_str = "https:" + img_str
                    elif img_str.startswith("/"): img_str = base + img_str
                    ask = int(float(str((it.get("offers") or {}).get("price", 0)).replace(",", "") or 0))
                    blob = f"{name} {desc} {seller_name}"
                    if name and href and valid(blob, ask, site, trusted):
                        out.append(make_item(site, name, blob, ask, href, now_iso, img_str))
        except Exception:
            pass
    return out

def pick_heading(box, a_tag, fallback):
    if a_tag:
        a_cand = clean_title_str(a_tag.get_text(" ", strip=True))
        if len(a_cand) >= 6:
            return a_cand
    if box:
        for h in box.select("h2, h3, .s-item__title, .s-card__title"):
            cand = clean_title_str(h.get_text(" ", strip=True))
            if len(cand) >= 6:
                return cand
    return fallback

def sweep_source(cfg, now_iso):
    site, url_fn, base, selector, trusted, js, proxy, wait, gb, max_len, max_pages = cfg
    limit = max_pages if DEEP_MODE else 1
    site_items, seen_urls = [], set()
    stopped_pg = 1
    for pg in range(1, limit + 1):
        stopped_pg = pg
        url = url_fn(pg)
        before = len(seen_urls)
        try:
            soup = BeautifulSoup(get_html(url, js=js, proxy=proxy, wait=wait, gb=gb, timeout=45), "lxml")
            for item in parse_ld(soup, site, base, trusted, now_iso):
                if item["url"] not in seen_urls:
                    seen_urls.add(item["url"])
                    site_items.append(item)
            for a in soup.select(selector):
                href = a["href"].split("?")[0]
                if href.startswith("/"): href = base + href
                if not href.startswith("http") or href in seen_urls or href.rstrip("/") == url.rstrip("/"):
                    continue
                box = a.find_parent(["li", "article", "section"]) or a.find_parent("div")
                txt = box.get_text(" ", strip=True) if box else a.get_text(" ", strip=True)
                ask = price(txt)
                if 18 <= len(txt) <= max_len and valid(txt, ask, site, trusted):
                    seen_urls.add(href)
                    raw_title = pick_heading(box, a, txt)
                    img_url = extract_img(box, base)
                    site_items.append(make_item(site, raw_title, txt, ask, href, now_iso, img_url))
        except Exception as e:
            print(f"[{site} p{pg}] {e}")
            break
        if len(seen_urls) == before:
            break
    print(f"{site} private captured: {len(site_items)} (mode={'DEEP' if DEEP_MODE else 'FAST'}, stopped p{stopped_pg})")
    return site, site_items

def main():
    print("ZenRows active:", bool(KEY), "| Mode:", "DEEP" if DEEP_MODE else "FAST", "| Filter: STRICT PRIVATE ONLY | Min year:", MIN_YEAR)
    now = datetime.now(timezone.utc)
    now_iso = now.isoformat()
    cutoff = now - timedelta(days=14)

    prev_map = {}
    try:
        with open("listings.json", "r", encoding="utf-8") as f:
            for item in json.load(f).get("listings", []):
                combo = f"{item.get('title', '')} {item.get('vrm', '')} {item.get('notes', '')}"
                site = (item.get("platforms") or [""])[0]
                if (
                    item.get("fingerprint")
                    and item.get("sellerType") == "private"
                    and item.get("sellerVerified") is True
                    and is_2005_plus(combo)
                    and is_private_seller(combo, site)
                    and "pistonheads private left-hand drive" not in item.get("title", "").lower()
                ):
                    item["title"] = clean_title_str(item.get("title", ""), item.get("notes", ""))
                    prev_map[item["fingerprint"]] = item
    except Exception:
        pass

    sources = [
        ("Autotrader", lambda pg: f"https://www.autotrader.co.uk/car-search?advertising-location=at_cars&keywords=left%20hand%20drive&page={pg}&postcode=UB9%205AA&seller-type=private&sort=most-recent&year-from={MIN_YEAR}", "https://www.autotrader.co.uk", "a[href*='/car-details/']", True, True, True, 3500, True, 1800, 5),
        ("Autotrader", lambda pg: f"https://www.autotrader.co.uk/car-search?advertising-location=at_cars&keywords=lhd&page={pg}&postcode=UB9%205AA&seller-type=private&sort=most-recent&year-from={MIN_YEAR}", "https://www.autotrader.co.uk", "a[href*='/car-details/']", True, True, True, 3500, True, 1800, 5),
        ("eBay Motors", lambda pg: f"https://www.ebay.co.uk/sch/9801/i.html?_nkw=left+hand+drive&LH_Private=1&LH_SpecificSeller=1&_fss=1&_saslop=2&_sasl={BLOCKED_EBAY_SELLERS}&Model%2520Year={EBAY_YEARS}&_sop=10&_ipg=120&_pgn={pg}", "https://www.ebay.co.uk", "a[href*='/itm/']", False, True, True, 0, False, 1800, 3),
        ("eBay Motors", lambda pg: f"https://www.ebay.co.uk/sch/9801/i.html?_nkw=lhd&LH_Private=1&LH_SpecificSeller=1&_fss=1&_saslop=2&_sasl={BLOCKED_EBAY_SELLERS}&Model%2520Year={EBAY_YEARS}&_sop=10&_ipg=120&_pgn={pg}", "https://www.ebay.co.uk", "a[href*='/itm/']", False, True, True, 0, False, 1800, 2),
        ("Gumtree", lambda pg: f"https://www.gumtree.com/cars-vans-motorbikes/cars/uk/srpsearch+left+hand+drive?seller_type=private" if pg == 1 else f"https://www.gumtree.com/cars-vans-motorbikes/cars/uk/page{pg}/srpsearch+left+hand+drive?seller_type=private", "https://www.gumtree.com", "a[href*='/p/']", True, True, True, 1000, True, 1800, 2),
        ("Gumtree", lambda pg: f"https://www.gumtree.com/cars-vans-motorbikes/cars/uk/srpsearch+lhd?seller_type=private" if pg == 1 else f"https://www.gumtree.com/cars-vans-motorbikes/cars/uk/page{pg}/srpsearch+lhd?seller_type=private", "https://www.gumtree.com", "a[href*='/p/']", True, True, True, 1000, True, 1800, 2),
        ("PistonHeads", lambda pg: f"https://www.pistonheads.com/buy/search?lhd=true&seller-type=private&page={pg}&year-from={MIN_YEAR}", "https://www.pistonheads.com", "a[href*='/buy/listing/']", True, True, True, 1200, True, 1800, 3),
        ("Car & Classic", lambda pg: f"https://www.carandclassic.com/list/0/lhd/?page={pg}", "https://www.carandclassic.com", "a[href*='/l/'], a[href*='/car/'], a[href*='/auctions/']", False, True, True, 2500, True, 1800, 3),
        ("Preloved", lambda pg: f"https://www.preloved.co.uk/classifieds/motoring/cars?keyword=left+hand+drive&page={pg}", "https://www.preloved.co.uk", "a[href*='/adverts/show/']", True, True, True, 1000, True, 1800, 3),
    ]

    raw = []
    site_counts = {}
    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = [pool.submit(sweep_source, cfg, now_iso) for cfg in sources]
        for fut in as_completed(futures):
            site_name, items = fut.result()
            site_counts[site_name] = site_counts.get(site_name, 0) + len(items)
            raw.extend(items)

    verified_raw = []
    unverified_by_fp = {}
    for x in raw:
        fp = x["fingerprint"]
        if fp in prev_map or x.get("sellerVerified") is True:
            x["sellerVerified"] = True
            verified_raw.append(x)
        elif fp not in unverified_by_fp:
            unverified_by_fp[fp] = x

    if unverified_by_fp:
        with ThreadPoolExecutor(max_workers=5) as pool:
            fut_map = {pool.submit(verify_detail_seller, x): x for x in unverified_by_fp.values()}
            for fut in as_completed(fut_map):
                item = fut_map[fut]
                if fut.result():
                    item["sellerVerified"] = True
                    verified_raw.append(item)

    succeeded_sites = {s for s, cnt in site_counts.items() if cnt > 0}
    dedup = {}
    for fp, item in prev_map.items():
        primary_site = (item.get("platforms") or [""])[0]
        if not DEEP_MODE or primary_site not in succeeded_sites:
            copied = dict(item)
            copied["platforms"] = list(item.get("platforms") or [])
            dedup[fp] = copied

    new_count = 0
    for x in verified_raw:
        fp = x["fingerprint"]
        if fp in prev_map:
            x["firstSeen"] = prev_map[fp].get("firstSeen", now_iso)
            if not x.get("image"):
                x["image"] = prev_map[fp].get("image", "")
        else:
            new_count += 1

        if fp not in dedup:
            dedup[fp] = x
        else:
            for p in x["platforms"]:
                if p not in dedup[fp]["platforms"]:
                    dedup[fp]["platforms"].append(p)
            if not dedup[fp].get("image") and x.get("image"):
                dedup[fp]["image"] = x["image"]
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

    if len(final) < 3:
        raise SystemExit(f"Aborting overwrite: suspiciously low private count ({len(final)})")

    with open("listings.json", "w", encoding="utf-8") as f:
        json.dump({"generatedAt": now_iso, "totalUnique": len(final), "listings": final}, f, indent=2)
    print(f"Total active 2005+ strict private written: {len(final)} | Brand new arrivals: {new_count}")

if __name__ == "__main__":
    main()