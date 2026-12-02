import os, sys, json, re, hashlib, requests
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone, timedelta
from bs4 import BeautifulSoup

KEY = os.environ.get("ZENROWS_API_KEY", "").strip()
TG_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
TG_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
DEEP_MODE = "--deep" in sys.argv
MIN_YEAR = 2005

POS = re.compile(r"\b(lhd|left[\s-]?hand[\s-]?drive|left[\s-]?hand|continental|french\s+reg|spanish\s+reg|german\s+reg|eu\s+spec)\b", re.I)
NEG = re.compile(r"\b(not\s+lhd|rhd|right[\s-]?hand[\s-]?drive|headlight|headlamp|mirror|wiper|carpet|mat|dash|conversion|breaking)\b", re.I)
PREFIX = re.compile(r"^(?:ad\s+)?(?:reserve\s+online\s+)?advert\s+Toggle pictures left\s+Toggle pictures right\s+\d+/\d+\s*", re.I)
NOISE = re.compile(r"(Image not available|Loading\.+|Private seller|Trade seller|Save|Compare|New listing|Opens in a new window or tab|£[\d,]+.*)", re.I)
VRM = re.compile(r"\b([A-Z]{2}[0-9]{2}\s?[A-Z]{3})\b")
YEAR_RE = re.compile(r"\b(19[5-9]\d|20[0-2]\d)\b")
PRE_2005_PLATE = re.compile(r"\b[A-Z]{2}(?:51|02|52|03|53|04|54)\s?[A-Z]{3}\b|\b[A-HJ-NP-TV-Y]\d{1,3}\s?[A-Z]{3}\b")
TRADE_RE = re.compile(r"\b(trade\s+seller|dealer|dealership|motor\s+group|motors|car\s+sales|vat\s+inc|plus\s+vat|finance\s+available|part\s+exchange|warranty\s+included)\b", re.I)
PRIVATE_RE = re.compile(r"\b(private\s+seller|private\s+sale|my\s+car|owned\s+by\s+me|reluctant\s+sale)\b", re.I)

def detect_seller_type(txt, site):
    if PRIVATE_RE.search(txt) and not TRADE_RE.search(txt):
        return "private"
    if TRADE_RE.search(txt):
        return "trade"
    if site in ("Gumtree", "eBay Motors"):
        return "private"
    return "trade"

def extract_img(box, base):
    if not box:
        return ""
    for img in box.select("img"):
        src = (img.get("src") or img.get("data-src") or img.get("data-lazy-src") or "").strip()
        if not src or src.startswith("data:") or "placeholder" in src.lower() or "blank" in src.lower():
            continue
        if src.startswith("//"):
            src = "https:" + src
        elif src.startswith("/"):
            src = base + src
        if src.startswith("http"):
            return src
    return ""

def send_tg_private_alert(item):
    if not TG_TOKEN or not TG_CHAT_ID:
        return
    site = item["platforms"][0] if item.get("platforms") else "UK"
    flags = ", ".join(f["label"] for f in item.get("flags", [])) or "Clean"
    caption = (
        f"🆕 PRIVATE LHD: {item['title'][:80]}\n"
        f"£{item['askPrice']:,} · {site} · {item.get('vrm', 'LHD-UK')}\n"
        f"Checks: {flags}\n"
        f"{item['url']}"
    )
    try:
        img_url = item.get("image", "")
        if img_url:
            r = requests.post(
                f"https://api.telegram.org/bot{TG_TOKEN}/sendPhoto",
                data={"chat_id": TG_CHAT_ID, "photo": img_url, "caption": caption[:1024]},
                timeout=12
            )
            if r.ok:
                return
        requests.post(
            f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
            data={"chat_id": TG_CHAT_ID, "text": caption, "disable_web_page_preview": "false"},
            timeout=12
        )
    except Exception as e:
        print(f"[tg] {e}")

def get_html(url, js=True, proxy=True, wait=0, gb=False):
    if not KEY:
        return requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=20).text
    p = {"url": url, "apikey": KEY}
    if js: p["js_render"] = "true"
    if wait: p["wait"] = str(wait)
    if proxy: p["premium_proxy"] = "true"
    if gb: p["proxy_country"] = "gb"
    r = requests.get("https://api.zenrows.com/v1/", params=p, timeout=30)
    r.raise_for_status()
    return r.text

def is_2005_plus(txt):
    if PRE_2005_PLATE.search(txt.upper()):
        return False
    years = [int(y) for y in YEAR_RE.findall(txt)]
    return not (years and max(years) < MIN_YEAR)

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

def make_item(site, title, full_txt, ask, url, now_iso, image=""):
    u = url.split("?")[0]
    clean = re.sub(r"\s+", " ", NOISE.sub(" ", PREFIX.sub("", title).strip())).strip()
    if len(clean) < 6:
        clean = re.sub(r"\s+", " ", NOISE.sub(" ", PREFIX.sub("", full_txt).strip())).strip()[:92]
    years = [int(y) for y in YEAR_RE.findall(full_txt) if int(y) >= MIN_YEAR]
    vm = VRM.search(full_txt.upper())
    vrm = vm.group(1) if vm else "LHD-UK"
    fp = f"VRM-{vrm.replace(' ', '')}" if vrm != "LHD-UK" else "URL-" + hashlib.md5(u.encode()).hexdigest()[:12].upper()
    return {
        "id": hashlib.md5(u.encode()).hexdigest()[:12], "fingerprint": fp, "vrm": vrm,
        "title": clean[:95], "meta": f"{years[0] if years else 2016} · {site}",
        "town": "UK Nationwide", "askPrice": ask, "platforms": [site],
        "sellerType": detect_seller_type(full_txt, site),
        "image": image,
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
                    img = it.get("image", "")
                    if isinstance(img, list):
                        img = img[0] if img else ""
                    if isinstance(img, dict):
                        img = img.get("url", "")
                    img_str = str(img or "").strip()
                    if href.startswith("/"): href = base + href
                    if img_str.startswith("/"): img_str = base + img_str
                    ask = int(float(str((it.get("offers") or {}).get("price", 0)).replace(",", "") or 0))
                    if name and href and valid(f"{name} {desc}", ask, trusted):
                        out.append(make_item(site, name, f"{name} {desc}", ask, href, now_iso, img_str))
        except Exception:
            pass
    return out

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
            soup = BeautifulSoup(get_html(url, js=js, proxy=proxy, wait=wait, gb=gb), "lxml")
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
                if 18 <= len(txt) <= max_len and valid(txt, ask, trusted):
                    seen_urls.add(href)
                    head = box.select_one("h2, h3, .s-item__title, .s-card__title") if box else None
                    raw_title = head.get_text(" ", strip=True) if head else txt
                    img_url = extract_img(box, base)
                    site_items.append(make_item(site, raw_title, txt, ask, href, now_iso, img_url))
        except Exception as e:
            print(f"[{site} p{pg}] {e}")
            break
        if len(seen_urls) == before:
            break
    print(f"{site} captured: {len(site_items)} (mode={'DEEP' if DEEP_MODE else 'FAST'}, stopped p{stopped_pg})")
    return site_items

def main():
    print("ZenRows active:", bool(KEY), "| Mode:", "DEEP" if DEEP_MODE else "FAST", "| Min year:", MIN_YEAR)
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

    sources = [
        ("Autotrader", lambda pg: f"https://www.autotrader.co.uk/car-search?advertising-location=at_cars&keywords=left%20hand%20drive&page={pg}&postcode=UB9%205AA&sort=most-recent&year-from={MIN_YEAR}", "https://www.autotrader.co.uk", "a[href*='/car-details/']", True, True, True, 1800, True, 1800, 12),
        ("Autotrader", lambda pg: f"https://www.autotrader.co.uk/car-search?advertising-location=at_cars&keywords=lhd&page={pg}&postcode=UB9%205AA&sort=most-recent&year-from={MIN_YEAR}", "https://www.autotrader.co.uk", "a[href*='/car-details/']", True, True, True, 1800, True, 1800, 12),
        ("eBay Motors", lambda pg: f"https://www.ebay.co.uk/sch/9801/i.html?_nkw=left+hand+drive&_sop=10&_ipg=120&_pgn={pg}", "https://www.ebay.co.uk", "a[href*='/itm/']", False, True, True, 0, False, 1800, 4),
        ("eBay Motors", lambda pg: f"https://www.ebay.co.uk/sch/9801/i.html?_nkw=lhd&_sop=10&_ipg=120&_pgn={pg}", "https://www.ebay.co.uk", "a[href*='/itm/']", False, True, True, 0, False, 1800, 3),
        ("Gumtree", lambda pg: "https://www.gumtree.com/cars-vans-motorbikes/cars/uk/srpsearch+left+hand+drive" if pg == 1 else f"https://www.gumtree.com/cars-vans-motorbikes/cars/uk/page{pg}/srpsearch+left+hand+drive", "https://www.gumtree.com", "a[href*='/p/']", True, True, True, 1000, True, 1800, 6),
        ("PistonHeads", lambda pg: f"https://www.pistonheads.com/buy/search?lhd=true&page={pg}&year-from={MIN_YEAR}", "https://www.pistonheads.com", "a[href*='/buy/listing/']", True, True, True, 1000, True, 1800, 5),
        ("Car & Classic", lambda pg: f"https://www.carandclassic.com/list/0/lhd/?page={pg}", "https://www.carandclassic.com", "a[href*='/l/'], a[href*='/car/']", False, True, True, 1000, True, 1800, 5),
        ("Exchange & Mart", lambda pg: f"https://www.exchangeandmart.co.uk/used-cars-for-sale?keyword=left+hand+drive&page={pg}", "https://www.exchangeandmart.co.uk", "a[href*='/used-cars-for-sale/']", True, True, True, 1000, True, 1400, 3),
    ]

    raw = []
    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = [pool.submit(sweep_source, cfg, now_iso) for cfg in sources]
        for fut in as_completed(futures):
            raw.extend(fut.result())

    dedup = dict(prev_map) if not DEEP_MODE else {}
    new_private = []

    for x in raw:
        fp = x["fingerprint"]
        if fp in prev_map:
            x["firstSeen"] = prev_map[fp].get("firstSeen", now_iso)
            if not x.get("image"):
                x["image"] = prev_map[fp].get("image", "")
        else:
            if x.get("sellerType") == "private":
                new_private.append(x)

        if fp not in dedup:
            dedup[fp] = x
        else:
            for p in x["platforms"]:
                if p not in dedup[fp]["platforms"]:
                    dedup[fp]["platforms"].append(p)
            if not dedup[fp].get("image") and x.get("image"):
                dedup[fp]["image"] = x["image"]
            if x.get("sellerType") == "private":
                dedup[fp]["sellerType"] = "private"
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
    print(f"Total active 2005+ written: {len(final)} | New private alerts: {len(new_private)}")

    if prev_map and new_private:
        for item in new_private[:8]:
            send_tg_private_alert(item)

if __name__ == "__main__":
    main()