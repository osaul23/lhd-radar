import os, sys, json, re, time, hashlib, requests
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone, timedelta
from bs4 import BeautifulSoup

KEY = os.environ.get("ZENROWS_API_KEY", "").strip()
DEEP_MODE = "--deep" in sys.argv
MIN_YEAR = 2005
EBAY_YEARS = "%7C".join(str(y) for y in range(MIN_YEAR, 2028))

# eBay caps _sasl at 10 seller IDs; Palm Prestige Ltd is blocked by LH_Private=1 + dealer regex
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

# Hard trader/dealer signals (safe even on marketplaces with promo banners like Autotrader)
HARD_DEALER_RE = re.compile(
    r"(simply[\s_-]*exports?|lhd[\s_-]*van[\s_-]*centre(?:[\s_-]*uk)?|5a[\s_-]*auto|chesham[\s_-]*lhd(?:164)?|"
    r"chesham\s+left\s+hand|aj[\s_-]*vans?|bucks[\s_-]*apex[\s_-]*automotive|the[\s_-]*motoring[\s_-]*team|"
    r"adp1[\s_-]*32|thackray[\s_-]*car[\s_-]*sales|uk[\s_-]*left[\s_-]*hand[\s_-]*drive|palm[\s_-]*prestige|"
    r"prestige[\s.]*lhd|euro\s*uk|lhd\s*place|world\s+of\s+lhd|trans\s*european|"
    r"left\s*hand\s*drive\s*centre|left\s*hand\s*drive\s*specialist|lhd\s*specialist|"
    r"lhd\s*centre|continental\s*cars|european\s*car\s*centre|spanish\s+lhd\s+in\s+spain|"
    r"\b(?:ltd|limited|llp|plc)\b|(?:\.london\b)|"
    r"\b(?:trade\s+seller|seller\s*:\s*trade|business\s+seller|registered\s+as\s+a\s+business|call\s+seller|"
    r"dealership|motor\s+group|motor\s+company|car\s+sales|autosales|auto\s+centre|"
    r"showroom|forecourt|vat\s+qualifying|plus\s+vat|\+\s*vat)\b)",
    re.I,
)

# Full trade-language detector for classifieds descriptions & non-Autotrader cards
DEALER_BLOCK_RE = re.compile(
    HARD_DEALER_RE.pattern + r"|"
    r"\b(?:dealer|in\s+stock|our\s+stock|visit\s+us|open\s+7\s+days|opening\s+hours|"
    r"viewings?\s+by\s+appointment|appointment\s+only|vat\s+inc|"
    r"finance\s+available|low\s+rate\s+finance|hp\s+and\s+pcp|part\s+exchange|px\s+welcome|"
    r"warranty\s+included|months\s+warranty|extendable\s+warranty|delivery\s+available|"
    r"nationwide\s+delivery|card\s+payments|all\s+major\s+cards|admin\s+fee)\b",
    re.I,
)

PRIVATE_RE = re.compile(
    r"\b(private\s+seller|private\s+sale|private\s+owner|my\s+car|owned\s+by\s+me|reluctant\s+sale|genuine\s+reason\s+for\s+sale)\b",
    re.I,
)

def is_private_seller(txt, site):
    if site == "Autotrader":
        # Autotrader URL already enforces seller-type=private; reject only hard trade signals
        if HARD_DEALER_RE.search(txt) or re.search(r"\b(?:trade\s+advert|dealer\s+rating|dealer\s+website)\b", txt, re.I):
            return False
        return True
    if DEALER_BLOCK_RE.search(txt):
        return False
    if PRIVATE_RE.search(txt):
        return True
    # Detail-verified or URL-filtered private sources pass card stage and get verified downstream
    if site in ("Gumtree", "eBay Motors", "Preloved", "PistonHeads", "Car & Classic"):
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

def get_html(url, js=True, proxy=True, wait=0, wait_for="", gb=False, timeout=55):
    if not KEY:
        r = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=timeout)
        r.raise_for_status()
        return r.text
    p = {"url": url, "apikey": KEY}
    if js: p["js_render"] = "true"
    if wait_for:
        p["wait_for"] = wait_for
    elif wait:
        p["wait"] = str(wait)
    if proxy: p["premium_proxy"] = "true"
    if gb: p["proxy_country"] = "gb"

    for attempt in range(2):
        try:
            r = requests.get("https://api.zenrows.com/v1/", params=p, timeout=timeout)
            if r.status_code == 422 and wait_for:
                # Selector didn't appear (e.g. zero results or layout tweak); retry once with fixed wait
                p.pop("wait_for", None)
                p["wait"] = str(wait or 4500)
                wait_for = ""
                continue
            r.raise_for_status()
            return r.text
        except (requests.exceptions.ReadTimeout, requests.exceptions.ConnectionError):
            if attempt == 0:
                time.sleep(2.5)
                continue
            raise

def verify_detail_seller(item):
    site = (item.get("platforms") or [""])[0]
    if site in ("Autotrader", "eBay Motors"):
        return True
    try:
        html = get_html(item["url"], js=True, proxy=True, wait=1200, gb=True, timeout=40)
        soup = BeautifulSoup(html, "lxml")
        for tag in soup(["script", "style", "header", "footer", "nav", "aside"]):
            tag.decompose()
        page_txt = soup.get_text(" ", strip=True)
        low = page_txt.lower()
        if DEALER_BLOCK_RE.search(page_txt):
            print(f"[BLOCKED TRADER] {site}: {item['title'][:55]}")
            return False
        if site == "Gumtree" and "send seller a message" not in low and "posting for" not in low:
            print(f"[UNVERIFIED GUMTREE SHELL] {item['url']}")
            return False
        if site == "Car & Classic":
            if "private seller" not in low:
                print(f"[BLOCKED NON-PRIVATE C&C] {item['title'][:55]}")
                return False
            if not any(k in low for k in ("united kingdom", "england", "scotland", "wales", "northern ireland", "£")):
                print(f"[BLOCKED NON-UK C&C] {item['title'][:55]}")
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

def parse_autotrader_next(soup, now_iso):
    out = []
    script = soup.select_one("script#__NEXT_DATA__")
    if not script or not script.string:
        return out
    try:
        root = json.loads(script.string)
    except Exception:
        return out

    seen = set()
    stack = [root]
    while stack:
        node = stack.pop()
        if isinstance(node, list):
            stack.extend(node)
        elif isinstance(node, dict):
            adv_id = str(node.get("advertId") or node.get("id") or "").strip()
            title = str(node.get("title") or node.get("heading") or "").strip()
            raw_price = node.get("price") or node.get("priceText") or node.get("advertPrice")
            if adv_id.isdigit() and len(adv_id) >= 12 and title and raw_price:
                seller = node.get("seller") if isinstance(node.get("seller"), dict) else {}
                seller_type = str(node.get("sellerType") or seller.get("type") or seller.get("sellerType") or "").upper()
                if seller_type and "PRIVATE" not in seller_type:
                    continue
                if isinstance(raw_price, (int, float)):
                    ask = int(raw_price)
                elif isinstance(raw_price, dict):
                    ask = int(float(str(raw_price.get("amount") or raw_price.get("value") or 0).replace(",", "") or 0))
                else:
                    ask = price(str(raw_price))
                sub = str(node.get("subTitle") or node.get("attentionGrabber") or "").strip()
                year_val = str(node.get("year") or node.get("registration") or "").strip()
                blob = f"{year_val} {title} {sub} Private seller".strip()
                href = f"https://www.autotrader.co.uk/car-details/{adv_id}"
                imgs = node.get("images") or node.get("imageUrls") or []
                img = str(node.get("image") or node.get("imageUrl") or (imgs[0] if isinstance(imgs, list) and imgs else "") or "").strip()
                if href not in seen and valid(blob, ask, "Autotrader", trusted=True):
                    seen.add(href)
                    out.append(make_item("Autotrader", f"{year_val} {title}".strip(), blob, ask, href, now_iso, img))
                continue
            stack.extend(node.values())
    return out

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
    site, url_fn, base, selector, trusted, js, proxy, wait, wait_for, gb, max_len, max_pages, stagger = cfg
    if stagger:
        time.sleep(stagger)
    limit = max_pages if DEEP_MODE else 1
    site_items, seen_urls = [], set()
    stopped_pg = 1
    had_error = False

    for pg in range(1, limit + 1):
        stopped_pg = pg
        url = url_fn(pg)
        before = len(seen_urls)
        try:
            html = get_html(url, js=js, proxy=proxy, wait=wait, wait_for=wait_for, gb=gb, timeout=65)
            soup = BeautifulSoup(html, "lxml")

            if site == "Autotrader":
                for item in parse_autotrader_next(soup, now_iso):
                    if item["url"] not in seen_urls:
                        seen_urls.add(item["url"])
                        site_items.append(item)

            for item in parse_ld(soup, site, base, trusted, now_iso):
                if item["url"] not in seen_urls:
                    seen_urls.add(item["url"])
                    site_items.append(item)

            for a in soup.select(selector):
                href = a["href"].split("?")[0]
                if href.startswith("/"): href = base + href
                if not href.startswith("http") or href in seen_urls or href.rstrip("/") == url.rstrip("/"):
                    continue
                box = a.find_parent(["li", "article"]) or a.find_parent("div")
                txt = box.get_text(" ", strip=True) if box else a.get_text(" ", strip=True)
                ask = price(txt)
                if 18 <= len(txt) <= max_len and valid(txt, ask, site, trusted):
                    seen_urls.add(href)
                    raw_title = pick_heading(box, a, txt)
                    img_url = extract_img(box, base)
                    site_items.append(make_item(site, raw_title, txt, ask, href, now_iso, img_url))
        except requests.exceptions.HTTPError as e:
            status = getattr(e.response, "status_code", None)
            if pg > 1 and status == 404:
                break
            had_error = True
            print(f"[{site} p{pg}] {e}")
            break
        except Exception as e:
            had_error = True
            print(f"[{site} p{pg}] {e}")
            break
        if len(seen_urls) == before:
            break

    print(f"{site} private captured: {len(site_items)} (mode={'DEEP' if DEEP_MODE else 'FAST'}, stopped p{stopped_pg}, err={had_error})")
    return site, site_items, had_error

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

    # (site, url_fn, base, selector, trusted, js, proxy, wait, wait_for, gb, max_len, max_pages, stagger)
    sources = [
        ("Autotrader", lambda pg: f"https://www.autotrader.co.uk/car-search?advertising-location=at_cars&channel=cars&keywords=left%20hand%20drive&page={pg}&postcode=UB9%205AA&seller-type=private&sort=most-recent&year-from={MIN_YEAR}", "https://www.autotrader.co.uk", "a[href*='/car-details/']", True, True, True, 4500, "a[href*='/car-details/'], [data-testid='no-results']", True, 3500, 5, 0.0),
        ("Autotrader", lambda pg: f"https://www.autotrader.co.uk/car-search?advertising-location=at_cars&channel=cars&keywords=lhd&page={pg}&postcode=UB9%205AA&seller-type=private&sort=most-recent&year-from={MIN_YEAR}", "https://www.autotrader.co.uk", "a[href*='/car-details/']", True, True, True, 4500, "a[href*='/car-details/'], [data-testid='no-results']", True, 3500, 5, 3.0),
        ("eBay Motors", lambda pg: f"https://www.ebay.co.uk/sch/9801/i.html?_nkw=left+hand+drive&LH_Private=1&LH_SpecificSeller=1&_fss=1&_saslop=2&_sasl={BLOCKED_EBAY_SELLERS}&Model%2520Year={EBAY_YEARS}&_sop=10&_ipg=60&_pgn={pg}", "https://www.ebay.co.uk", "a[href*='/itm/']", False, True, True, 0, "", False, 2200, 3, 0.0),
        ("eBay Motors", lambda pg: f"https://www.ebay.co.uk/sch/9801/i.html?_nkw=lhd&LH_Private=1&LH_SpecificSeller=1&_fss=1&_saslop=2&_sasl={BLOCKED_EBAY_SELLERS}&Model%2520Year={EBAY_YEARS}&_sop=10&_ipg=60&_pgn={pg}", "https://www.ebay.co.uk", "a[href*='/itm/']", False, True, True, 0, "", False, 2200, 3, 2.0),
        ("Gumtree", lambda pg: f"https://www.gumtree.com/cars-vans-motorbikes/cars/uk/srpsearch+left+hand+drive?seller_type=private" if pg == 1 else f"https://www.gumtree.com/cars-vans-motorbikes/cars/uk/page{pg}/srpsearch+left+hand+drive?seller_type=private", "https://www.gumtree.com", "a[href*='/p/']", True, True, True, 1200, "", True, 2200, 2, 0.0),
        ("Gumtree", lambda pg: f"https://www.gumtree.com/cars-vans-motorbikes/cars/uk/srpsearch+lhd?seller_type=private" if pg == 1 else f"https://www.gumtree.com/cars-vans-motorbikes/cars/uk/page{pg}/srpsearch+lhd?seller_type=private", "https://www.gumtree.com", "a[href*='/p/']", True, True, True, 1200, "", True, 2200, 2, 1.5),
        ("PistonHeads", lambda pg: f"https://www.pistonheads.com/buy/search?lhd=true&seller-type=private&page={pg}&year-from={MIN_YEAR}", "https://www.pistonheads.com", "a[href*='/buy/listing/']", True, True, True, 1500, "", True, 2200, 3, 0.0),
        ("Car & Classic", lambda pg: f"https://www.carandclassic.com/search?country%5B0%5D=GB&min_year={MIN_YEAR}&keywords=lhd&page={pg}", "https://www.carandclassic.com", "a[href*='/l/'], a[href*='/car/'], a[href*='/auctions/']", True, True, True, 2500, "", True, 2200, 2, 0.0),
        ("Car & Classic", lambda pg: f"https://www.carandclassic.com/search?country%5B0%5D=GB&min_year={MIN_YEAR}&keywords=left%20hand%20drive&page={pg}", "https://www.carandclassic.com", "a[href*='/l/'], a[href*='/car/'], a[href*='/auctions/']", True, True, True, 2500, "", True, 2200, 2, 2.0),
        ("Preloved", lambda pg: f"https://www.preloved.co.uk/classifieds/motoring/cars?keyword=left+hand+drive&page={pg}", "https://www.preloved.co.uk", "a[href*='/adverts/show/']", True, True, True, 1200, "", True, 2200, 3, 0.0),
    ]

    raw = []
    site_counts = {}
    site_errors = {}
    with ThreadPoolExecutor(max_workers=5) as pool:
        futures = [pool.submit(sweep_source, cfg, now_iso) for cfg in sources]
        for fut in as_completed(futures):
            site_name, items, had_err = fut.result()
            site_counts[site_name] = site_counts.get(site_name, 0) + len(items)
            site_errors[site_name] = site_errors.get(site_name, False) or had_err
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

    # Only purge stale cached ads for a site if every query for that site ran cleanly and returned results
    clean_refreshed_sites = {
        s for s, cnt in site_counts.items()
        if cnt > 0 and not site_errors.get(s, False)
    }

    dedup = {}
    for fp, item in prev_map.items():
        primary_site = (item.get("platforms") or [""])[0]
        if not DEEP_MODE or primary_site not in clean_refreshed_sites:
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

    breakdown = {}
    for x in final:
        s = (x.get("platforms") or ["Unknown"])[0]
        breakdown[s] = breakdown.get(s, 0) + 1
    summary = " | ".join(f"{k}={v}" for k, v in sorted(breakdown.items()))

    tmp_path = "listings.json.tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump({"generatedAt": now_iso, "totalUnique": len(final), "listings": final}, f, indent=2)
    os.replace(tmp_path, "listings.json")

    print(f"Source breakdown: {summary}")
    print(f"Total active 2005+ strict private written: {len(final)} | Brand new arrivals: {new_count}")

if __name__ == "__main__":
    main()