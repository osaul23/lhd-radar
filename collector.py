import os
import json
import re
import time
import hashlib
from datetime import datetime, timezone
import requests
from bs4 import BeautifulSoup

ZENROWS_API_KEY = os.environ.get("ZENROWS_API_KEY", "").strip()

LHD_POS = re.compile(
    r"\b(lhd|left[\s-]?hand[\s-]?drive|left[\s-]?hand|continental|french\s+reg|spanish\s+reg|german\s+reg|eu\s+spec)\b",
    re.I,
)
LHD_NEG = re.compile(
    r"\b(not\s+lhd|rhd|right[\s-]?hand[\s-]?drive|headlight|headlamp|mirror|wiper|carpet|mat|dash|conversion|breaking)\b",
    re.I,
)
VRM_RE = re.compile(r"\b([A-Z]{2}[0-9]{2}\s?[A-Z]{3})\b")


def fetch_html(target_url: str, js_render: bool = False, antibot: bool = False) -> str:
    """Fetches target_url via ZenRows residential proxy if configured, otherwise direct."""
    if ZENROWS_API_KEY:
        params = {
            "url": target_url,
            "apikey": ZENROWS_API_KEY,
        }
        if js_render:
            params["js_render"] = "true"
        if antibot:
            params["antibot"] = "true"
        resp = requests.get("https://api.zenrows.com/v1/", params=params, timeout=60)
        resp.raise_for_status()
        return resp.text

    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
        "Accept-Language": "en-GB,en;q=0.9",
    }
    resp = requests.get(target_url, headers=headers, timeout=25)
    resp.raise_for_status()
    return resp.text


def is_valid_lhd(text: str, ask: int, trusted_lhd_filter: bool = False) -> bool:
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


def make_item(platform: str, title: str, ask: int, url: str, town: str = "UK Nationwide") -> dict:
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
        "flags": extract_diagnostics(title),
        "notes": title,
        "url": clean_url,
        "phone": "",
    }


def scrape_autotrader() -> list[dict]:
    out = []
    for page in range(1, 4):
        url = (
            "https://www.autotrader.co.uk/car-search?"
            f"advertising-location=at_cars&keywords=left%20hand%20drive&page={page}&postcode=UB9%205AA&sort=most-recent"
        )
        try:
            html = fetch_html(url, js_render=True, antibot=True)
            soup = BeautifulSoup(html, "lxml")
            cards = soup.select("li[data-testid='search-listing'], article")
            if not cards:
                break
            for card in cards:
                txt = card.get_text(" ", strip=True)
                ask = parse_price(txt)
                a_el = card.select_one("a[href*='/car-details/']")
                if a_el and is_valid_lhd(txt, ask, trusted_lhd_filter=True):
                    href = a_el["href"]
                    if href.startswith("/"):
                        href = "https://www.autotrader.co.uk" + href
                    out.append(make_item("Autotrader", txt[:92], ask, href))
        except Exception as e:
            print(f"[Autotrader p.{page}] {e}")
            break
    print(f"Autotrader UK captured: {len(out)}")
    return out


def scrape_ebay_motors() -> list[dict]:
    out = []
    for page in range(1, 4):
        url = f"https://www.ebay.co.uk/sch/9801/i.html?_nkw=left+hand+drive&_sop=10&_ipg=120&_pgn={page}"
        try:
            html = fetch_html(url, js_render=False, antibot=True)
            soup = BeautifulSoup(html, "lxml")
            cards = soup.select("li.s-item, li.s-card")
            if not cards:
                break
            for c in cards:
                t_el = c.select_one(".s-item__title, .s-card__title")
                p_el = c.select_one(".s-item__price, .s-card__price")
                a_el = c.select_one("a[href*='/itm/']")
                if not t_el or not p_el or not a_el:
                    continue
                title = t_el.get_text(" ", strip=True).replace("New listing", "").strip()
                ask = parse_price(p_el.get_text())
                if is_valid_lhd(title, ask):
                    out.append(make_item("eBay Motors", title, ask, a_el["href"]))
        except Exception as e:
            print(f"[eBay p.{page}] {e}")
            break
    print(f"eBay Motors captured: {len(out)}")
    return out


def scrape_uk_classifieds() -> list[dict]:
    boards = [
        ("Exchange & Mart", "https://www.exchangeandmart.co.uk/used-cars-for-sale/left-hand-drive", True),
        ("FreeAds", "https://www.freeads.co.uk/uk/buy-sell/motors/cars/s/left+hand+drive", False),
        ("Friday-Ad", "https://www.friday-ad.co.uk/uk/motors/cars/s/left+hand+drive", False),
    ]
    out = []
    for platform, url, trusted in boards:
        count = 0
        try:
            html = fetch_html(url, js_render=True, antibot=False)
            soup = BeautifulSoup(html, "lxml")
            seen = set()
            for node in soup.select("article, .listing-item, .listing-card, li, div"):
                txt = node.get_text(" ", strip=True)
                if len(txt) < 22 or len(txt) > 360 or "£" not in txt:
                    continue
                ask = parse_price(txt)
                a_el = node.select_one("a[href]")
                if not a_el or not is_valid_lhd(txt, ask, trusted_lhd_filter=trusted):
                    continue
                href = a_el["href"]
                if href.startswith("/"):
                    href = "/".join(url.split("/")[:3]) + href
                if href in seen:
                    continue
                seen.add(href)
                out.append(make_item(platform, txt[:92], ask, href))
                count += 1
        except Exception as e:
            print(f"[{platform}] {e}")
        print(f"{platform} captured: {count}")
    return out


def main():
    print(f"ZenRows key loaded: {bool(ZENROWS_API_KEY)}")
    raw = []
    raw.extend(scrape_autotrader())
    raw.extend(scrape_ebay_motors())
    raw.extend(scrape_uk_classifieds())

    deduped = {}
    for item in raw:
        fp = item["fingerprint"]
        if fp not in deduped:
            deduped[fp] = item
        else:
            existing = deduped[fp]
            for p in item["platforms"]:
                if p not in existing["platforms"]:
                    existing["platforms"].append(p)
            existing["askPrice"] = min(existing["askPrice"], item["askPrice"])

    final = list(deduped.values())
    with open("listings.json", "w", encoding="utf-8") as f:
        json.dump(
            {
                "generatedAt": datetime.now(timezone.utc).isoformat(),
                "totalUnique": len(final),
                "listings": final,
            },
            f,
            indent=2,
        )
    print(f"Total unique UK LHD vehicles written: {len(final)}")


if __name__ == "__main__":
    main()
