import json
import re
import time
import hashlib
from datetime import datetime, timezone
from curl_cffi import requests
from bs4 import BeautifulSoup

LHD_POS = re.compile(
    r"\b(lhd|left[\s-]?hand[\s-]?drive|left[\s-]?hand|continental|french\s+reg|spanish\s+reg|german\s+reg|eu\s+spec)\b",
    re.I,
)
LHD_NEG = re.compile(
    r"\b(not\s+lhd|rhd|right[\s-]?hand[\s-]?drive|headlight|headlamp|mirror|wiper|carpet|mat|dash|conversion)\b",
    re.I,
)
VRM_RE = re.compile(r"\b([A-Z]{2}[0-9]{2}\s?[A-Z]{3})\b")


def is_car_lhd(text: str, ask: int) -> bool:
    if ask < 1500 or ask > 350000:
        return False
    if LHD_NEG.search(text):
        return False
    return bool(LHD_POS.search(text))


def extract_diagnostics(text: str) -> list[dict]:
    t = text.lower()
    flags = []
    if any(k in t for k in ["no v5", "missing v5", "carte grise", "spanish logbook", "foreign plate"]):
        flags.append({"code": "NO_V5C", "label": "No UK V5C", "cost": 450, "severity": "amber"})
    if any(k in t for k in ["no coc", "missing coc", "no certificate of conformity"]):
        flags.append({"code": "NO_COC", "label": "Missing COC", "cost": 250, "severity": "amber"})
    if "cat n" in t or "category n" in t:
        flags.append({"code": "CAT_N", "label": "Cat N Recorded", "cost": 1200, "severity": "red"})
    if "cat s" in t or "category s" in t:
        flags.append({"code": "CAT_S", "label": "Cat S Structural", "cost": 2200, "severity": "red"})
    if any(k in t for k in ["no mot", "mot expired", "short mot"]):
        flags.append({"code": "MOT_LOW", "label": "No / Short MOT", "cost": 350, "severity": "amber"})
    return flags


def parse_price(text: str) -> int:
    m = re.search(r"£\s?([\d,]+)", text)
    return int(m.group(1).replace(",", "")) if m else 0


def make_item(platform: str, title: str, ask: int, url: str, town: str = "UK Nationwide", notes: str = "") -> dict:
    ym = re.search(r"\b(199\d|20[0-2]\d)\b", title)
    year = int(ym.group(1)) if ym else 2016
    vm = VRM_RE.search(title.upper())
    vrm = vm.group(1) if vm else "LHD-UK"
    fp = (
        f"VRM-{vrm.replace(' ', '')}"
        if vrm != "LHD-UK"
        else "FP-" + hashlib.sha1(title.lower().encode()).hexdigest()[:10].upper()
    )

    return {
        "id": hashlib.md5(url.encode()).hexdigest()[:12],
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
        "url": url,
        "phone": "",
    }


def scrape_ebay_motors(session) -> list[dict]:
    out = []
    for page in range(1, 8):
        url = f"https://www.ebay.co.uk/sch/9801/i.html?_nkw=left+hand+drive&_sop=10&_ipg=120&_pgn={page}"
        r = session.get(url, timeout=25)
        soup = BeautifulSoup(r.text, "lxml")
        cards = soup.select("li.s-item, li.s-card")
        if not cards:
            break
        for c in cards:
            t_el = c.select_one(".s-item__title, .s-card__title")
            p_el = c.select_one(".s-item__price, .s-card__price")
            a_el = c.select_one("a[href*='/itm/']")
            loc_el = c.select_one(".s-item__location, .s-card__location")
            if not t_el or not p_el or not a_el:
                continue
            title = t_el.get_text(" ", strip=True).replace("New listing", "").strip()
            ask = parse_price(p_el.get_text())
            if is_car_lhd(title, ask):
                town = loc_el.get_text(strip=True).replace("from ", "") if loc_el else "UK Nationwide"
                out.append(make_item("eBay Motors", title, ask, a_el["href"].split("?")[0], town))
        time.sleep(1.2)
    print(f"eBay Motors captured: {len(out)}")
    return out


def scrape_classified_boards(session) -> list[dict]:
    """Scrapes Exchange & Mart, FreeAds, and Friday-Ad via Chrome TLS session."""
    boards = [
        ("Exchange & Mart", "https://www.exchangeandmart.co.uk/used-cars-for-sale/left-hand-drive"),
        ("FreeAds", "https://www.freeads.co.uk/uk/buy-sell/motors/cars/s/left+hand+drive"),
        ("Friday-Ad", "https://www.friday-ad.co.uk/uk/motors/cars/s/left+hand+drive"),
    ]
    out = []
    for platform, url in boards:
        count = 0
        try:
            r = session.get(url, timeout=25)
            soup = BeautifulSoup(r.text, "lxml")
            seen = set()
            for container in soup.select("article, .listing-item, .listing-card, li, div"):
                txt = container.get_text(" ", strip=True)
                if len(txt) < 25 or len(txt) > 380 or "£" not in txt:
                    continue
                if not is_car_lhd(txt, 5000):
                    continue
                ask = parse_price(txt)
                a_el = container.select_one("a[href]")
                if not a_el or not is_car_lhd(txt, ask):
                    continue
                href = a_el["href"]
                if href.startswith("/"):
                    href = "/".join(url.split("/")[:3]) + href
                if href in seen:
                    continue
                seen.add(href)
                out.append(make_item(platform, txt[:90], ask, href))
                count += 1
        except Exception as e:
            print(f"[{platform}] error: {e}")
        print(f"{platform} captured: {count}")
        time.sleep(1.0)
    return out


def scrape_autotrader_playwright() -> list[dict]:
    """Uses headless Chromium to load Autotrader UK LHD search results."""
    out = []
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("Playwright not installed; skipping Autotrader browser pass.")
        return out

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
            locale="en-GB",
        )
        page = context.new_page()
        for page_num in range(1, 6):
            url = f"https://www.autotrader.co.uk/car-search?advertising-location=at_cars&keywords=left%20hand%20drive&page={page_num}&postcode=UB9%205AA&sort=most-recent"
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=30000)
                page.wait_for_timeout(3000)
                soup = BeautifulSoup(page.content(), "lxml")
                cards = soup.select("li[data-testid='search-listing'], article")
                if not cards:
                    break
                for card in cards:
                    txt = card.get_text(" ", strip=True)
                    ask = parse_price(txt)
                    a_el = card.select_one("a[href*='/car-details/']")
                    if not a_el or not is_car_lhd(txt, ask):
                        continue
                    href = a_el["href"]
                    if href.startswith("/"):
                        href = "https://www.autotrader.co.uk" + href
                    out.append(make_item("Autotrader", txt[:90], ask, href.split("?")[0]))
            except Exception as e:
                print(f"[Autotrader p.{page_num}] error: {e}")
                break
        browser.close()
    print(f"Autotrader UK captured: {len(out)}")
    return out


def main():
    session = requests.Session(impersonate="chrome124")
    raw = []
    raw.extend(scrape_ebay_motors(session))
    raw.extend(scrape_classified_boards(session))
    raw.extend(scrape_autotrader_playwright())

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
