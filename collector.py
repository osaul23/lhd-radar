import json
import re
import time
import hashlib
from datetime import datetime, timezone
from curl_cffi import requests
from bs4 import BeautifulSoup

LHD_POS = re.compile(
    r"\b(lhd|left[\s-]?hand[\s-]?drive|left[\s-]?hand|continental|french\s+reg|spanish\s+reg|german\s+reg|eu\s+spec|km/h)\b",
    re.I,
)
LHD_NEG = re.compile(
    r"\b(not\s+lhd|rhd|right[\s-]?hand[\s-]?drive|headlight|headlamp|mirror|wiper|carpet|mat|dash|conversion|for\s+parts|breaking)\b",
    re.I,
)
VRM_RE = re.compile(r"\b([A-Z]{2}[0-9]{2}\s?[A-Z]{3})\b")


def is_valid_lhd_vehicle(text: str, ask: int, trusted_lhd_filter: bool = False) -> bool:
    if ask < 1200 or ask > 350000:
        return False
    if LHD_NEG.search(text):
        return False
    if trusted_lhd_filter:
        return True
    return bool(LHD_POS.search(text))


def extract_diagnostics(text: str) -> list[dict]:
    t = text.lower()
    flags = []
    if any(k in t for k in ["no v5", "missing v5", "carte grise", "spanish logbook", "foreign plate", "unregistered"]):
        flags.append({"code": "NO_V5C", "label": "No UK V5C", "cost": 450, "severity": "amber"})
    if any(k in t for k in ["no coc", "missing coc", "no certificate of conformity"]):
        flags.append({"code": "NO_COC", "label": "Missing COC", "cost": 250, "severity": "amber"})
    if "cat n" in t or "category n" in t:
        flags.append({"code": "CAT_N", "label": "Cat N Recorded", "cost": 1200, "severity": "red"})
    if "cat s" in t or "category s" in t:
        flags.append({"code": "CAT_S", "label": "Cat S Structural", "cost": 2200, "severity": "red"})
    if any(k in t for k in ["no mot", "mot expired", "short mot", "sorn"]):
        flags.append({"code": "MOT_LOW", "label": "No / Short MOT", "cost": 350, "severity": "amber"})
    return flags


def parse_price(text: str) -> int:
    m = re.search(r"£\s?([\d,]+)", text)
    return int(m.group(1).replace(",", "")) if m else 0


def make_item(platform: str, title: str, ask: int, url: str, town: str = "UK Nationwide", notes: str = "") -> dict:
    clean_url = url.split("?")[0]
    ym = re.search(r"\b(199\d|20[0-2]\d)\b", title)
    year = int(ym.group(1)) if ym else 2016
    vm = VRM_RE.search(title.upper())
    vrm = vm.group(1) if vm else "LHD-UK"
    fp = (
        f"VRM-{vrm.replace(' ', '')}"
        if vrm != "LHD-UK"
        else "URL-" + hashlib.md5(clean_url.encode()).hexdigest()[:12].upper()
    )

    return {
        "id": hashlib.md5(clean_url.encode()).hexdigest()[:12],
        "fingerprint": fp,
        "vrm": vrm,
        "title": title[:95],
        "meta": f"{year} · {platform}",
        "town": town or "UK Nationwide",
        "askPrice": ask,
        "tradeExit": round(ask * 1.18 / 50) * 50,
        "euExit": round(ask * 1.29 / 50) * 50,
        "platforms": [platform],
        "flags": extract_diagnostics(f"{title} {notes}"),
        "notes": notes or title,
        "url": clean_url,
        "phone": "",
    }


def scrape_ebay_motors(session) -> list[dict]:
    """Queries eBay UK Cars (9801) using both the official LHD Steering aspect filter and keyword sweeps."""
    out = []
    endpoints = [
        ("https://www.ebay.co.uk/b/Left-Hand-Drive-Cars/9801/bn_7116415153?_sop=10&_pgn={}", True, 8),
        ("https://www.ebay.co.uk/sch/9801/i.html?_nkw=left+hand+drive&_sop=10&_ipg=120&_pgn={}", False, 6),
        ("https://www.ebay.co.uk/sch/9801/i.html?_nkw=LHD&_sop=10&_ipg=120&_pgn={}", False, 5),
        ("https://www.ebay.co.uk/sch/9801/i.html?_nkw=continental+left+hand&_sop=10&_ipg=120&_pgn={}", False, 3),
    ]

    for template, trusted, max_pages in endpoints:
        for page in range(1, max_pages + 1):
            try:
                r = session.get(template.format(page), timeout=25)
                soup = BeautifulSoup(r.text, "lxml")
                cards = soup.select("li.s-item, li.s-card, li.brwrvr__item-card")
                if not cards:
                    break
                added_on_page = 0
                for c in cards:
                    t_el = c.select_one(".s-item__title, .s-card__title, h3")
                    p_el = c.select_one(".s-item__price, .s-card__price, .textual-display")
                    a_el = c.select_one("a[href*='/itm/']")
                    loc_el = c.select_one(".s-item__location, .s-card__location")
                    if not t_el or not p_el or not a_el:
                        continue
                    title = t_el.get_text(" ", strip=True).replace("New listing", "").strip()
                    if "Shop on eBay" in title:
                        continue
                    ask = parse_price(p_el.get_text())
                    if is_valid_lhd_vehicle(title, ask, trusted_lhd_filter=trusted):
                        town = loc_el.get_text(strip=True).replace("from ", "") if loc_el else "UK Nationwide"
                        out.append(make_item("eBay Motors", title, ask, a_el["href"], town))
                        added_on_page += 1
                if added_on_page == 0:
                    break
                time.sleep(1.0)
            except Exception as e:
                print(f"[eBay] error: {e}")
                break
    print(f"eBay Motors raw captured: {len(out)}")
    return out


def scrape_uk_classifieds(session) -> list[dict]:
    """Scrapes Exchange & Mart, FreeAds, Friday-Ad, PistonHeads, and Car & Classic."""
    sources = [
        ("Exchange & Mart", "https://www.exchangeandmart.co.uk/used-cars-for-sale/left-hand-drive?page={}", 4, True),
        ("FreeAds", "https://www.freeads.co.uk/uk/buy-sell/motors/cars/s/left+hand+drive?page={}", 4, False),
        ("Friday-Ad", "https://www.friday-ad.co.uk/uk/motors/cars/s/left+hand+drive?page={}", 4, False),
        ("PistonHeads", "https://www.pistonheads.com/buy/search?keywords=left%20hand%20drive&page={}", 3, False),
        ("Car & Classic", "https://www.carandclassic.com/list/lhd/?page={}", 4, True),
    ]
    out = []
    for platform, template, max_pages, trusted in sources:
        count = 0
        for page in range(1, max_pages + 1):
            try:
                url = template.format(page)
                r = session.get(url, timeout=25)
                soup = BeautifulSoup(r.text, "lxml")
                seen_page = set()
                for card in soup.select("article, .listing-item, .listing-card, li, div"):
                    txt = card.get_text(" ", strip=True)
                    if len(txt) < 22 or len(txt) > 360 or "£" not in txt:
                        continue
                    ask = parse_price(txt)
                    a_el = card.select_one("a[href]")
                    if not a_el or not is_valid_lhd_vehicle(txt, ask, trusted_lhd_filter=trusted):
                        continue
                    href = a_el["href"]
                    if href.startswith("/"):
                        href = "/".join(url.split("/")[:3]) + href
                    if href in seen_page:
                        continue
                    seen_page.add(href)
                    out.append(make_item(platform, txt[:92], ask, href))
                    count += 1
                if not seen_page:
                    break
                time.sleep(0.9)
            except Exception as e:
                print(f"[{platform} p.{page}] error: {e}")
                break
        print(f"{platform} captured: {count}")
    return out


def scrape_autotrader(session) -> list[dict]:
    """Queries Autotrader UK LHD search via Chrome TLS session."""
    out = []
    for page_num in range(1, 6):
        url = (
            "https://www.autotrader.co.uk/car-search?"
            f"advertising-location=at_cars&keywords=left%20hand%20drive&page={page_num}&postcode=UB9%205AA&sort=most-recent"
        )
        try:
            r = session.get(url, timeout=25)
            soup = BeautifulSoup(r.text, "lxml")
            cards = soup.select("li[data-testid='search-listing'], article")
            for card in cards:
                txt = card.get_text(" ", strip=True)
                ask = parse_price(txt)
                a_el = card.select_one("a[href*='/car-details/']")
                if a_el and is_valid_lhd_vehicle(txt, ask, trusted_lhd_filter=True):
                    href = a_el["href"]
                    if href.startswith("/"):
                        href = "https://www.autotrader.co.uk" + href
                    out.append(make_item("Autotrader", txt[:92], ask, href))
        except Exception as e:
            print(f"[Autotrader p.{page_num}] {e}")
            break
    print(f"Autotrader UK captured: {len(out)}")
    return out


def main():
    session = requests.Session(impersonate="chrome124")
    raw = []
    raw.extend(scrape_ebay_motors(session))
    raw.extend(scrape_uk_classifieds(session))
    raw.extend
