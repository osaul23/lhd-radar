import json
import re
import time
import hashlib
from datetime import datetime, timezone
import requests
from bs4 import BeautifulSoup

HEADERS = {
    "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1",
    "Accept-Language": "en-GB,en;q=0.9",
}

LHD_POSITIVE = re.compile(r"\b(lhd|left[\s-]?hand[\s-]?drive|continental|french\s+reg|spanish\s+reg|german\s+reg|eu\s+spec)\b", re.I)
LHD_NEGATIVE = re.compile(r"\b(not\s+lhd|rhd|right[\s-]?hand[\s-]?drive|lhd\s+headlights?\s+only)\b", re.I)
VRM_REGEX = re.compile(r"\b([A-Z]{2}[0-9]{2}\s?[A-Z]{3})\b")


def is_true_lhd(text: str) -> bool:
    if not text:
        return False
    if LHD_NEGATIVE.search(text):
        return False
    return bool(LHD_POSITIVE.search(text))


def canonical_fingerprint(vrm: str, title: str, year: int, mileage: int) -> str:
    clean_vrm = re.sub(r"\s+", "", (vrm or "").upper())
    if clean_vrm and clean_vrm != "FOREIGN":
        return f"VRM-{clean_vrm}"
    slug = re.sub(r"[^a-z0-9]", "", title.lower())[:18]
    bucket_miles = round((mileage or 0) / 500) * 500
    raw = f"{slug}-{year}-{bucket_miles}"
    return "FP-" + hashlib.sha1(raw.encode()).hexdigest()[:10].upper()


def extract_diagnostics(text: str) -> list[dict]:
    t = text.lower()
    flags = []
    if "no v5" in t or "missing v5" in t or "french carte grise" in t or "spanish logbook" in t:
        flags.append({"code": "NO_V5C", "label": "No UK V5C", "cost": 450, "severity": "amber"})
    if "no coc" in t or "missing coc" in t or "no certificate of conformity" in t:
        flags.append({"code": "NO_COC", "label": "Missing COC", "cost": 250, "severity": "amber"})
    if "cat n" in t or "category n" in t:
        flags.append({"code": "CAT_N", "label": "Cat N Recorded", "cost": 1200, "severity": "red"})
    if "cat s" in t or "category s" in t:
        flags.append({"code": "CAT_S", "label": "Cat S Structural", "cost": 2200, "severity": "red"})
    if "no mot" in t or "mot expired" in t or "short mot" in t:
        flags.append({"code": "MOT_LOW", "label": "No / Short MOT", "cost": 350, "severity": "amber"})
    return flags


def fetch_ebay_motors_uk() -> list[dict]:
    """Queries eBay Motors UK Cars category for Left-Hand Drive listings nationwide."""
    results = []
    for page in range(1, 6):
        url = f"https://www.ebay.co.uk/sch/9801/i.html?_nkw=left+hand+drive&_sop=10&_ipg=60&_pgn={page}"
        try:
            resp = requests.get(url, headers=HEADERS, timeout=20)
            soup = BeautifulSoup(resp.text, "html.parser")
            items = soup.select(".s-item")
            if not items:
                break
            for item in items:
                title_el = item.select_one(".s-item__title")
                price_el = item.select_one(".s-item__price")
                link_el = item.select_one(".s-item__link")
                loc_el = item.select_one(".s-item__location")
                if not title_el or not price_el or not link_el:
                    continue
                title = title_el.get_text(strip=True)
                if "Shop on eBay" in title or not is_true_lhd(title):
                    continue
                price_nums = re.findall(r"[\d,]+", price_el.get_text())
                if not price_nums:
                    continue
                ask = int(price_nums[0].replace(",", ""))
                if ask < 1000 or ask > 250000:
                    continue
                year_match = re.search(r"\b(199\d|20[0-2]\d)\b", title)
                year = int(year_match.group(1)) if year_match else 2016
                vrm_match = VRM_REGEX.search(title.upper())
                vrm = vrm_match.group(1) if vrm_match else "FOREIGN"
                town = loc_el.get_text(strip=True).replace("from ", "") if loc_el else "UK Nationwide"

                # Conservative benchmark model (override with live EU comp table if connected)
                trade_exit = round(ask * 1.18 / 50) * 50
                eu_exit = round(ask * 1.29 / 50) * 50

                results.append({
                    "id": hashlib.md5(link_el["href"].encode()).hexdigest()[:12],
                    "fingerprint": canonical_fingerprint(vrm, title, year, 65000),
                    "title": title,
                    "year": year,
                    "vrm": vrm,
                    "mileage": 65000,
                    "fuel": "Petrol / Diesel",
                    "transmission": "Automatic",
                    "sellerType": "Private",
                    "town": town,
                    "postcode": "UK",
                    "askPrice": ask,
                    "tradeExit": trade_exit,
                    "euExit": eu_exit,
                    "daysListed": 1,
                    "isNewToday": True,
                    "platforms": [{"name": "eBay Motors", "price": ask, "url": link_el["href"]}],
                    "flags": extract_diagnostics(title),
                    "notes": f"Captured via nationwide sweep: {title}",
                    "phone": ""
                })
            time.sleep(1.5)
        except Exception as exc:
            print(f"[eBay page {page}] error: {exc}")
            break
    return results


def fetch_classified_board(platform_name: str, search_url: str, card_sel: str, title_sel: str, price_sel: str) -> list[dict]:
    """Generic parser for Exchange & Mart, FreeAds, and Friday-Ad LHD boards."""
    results = []
    try:
        resp = requests.get(search_url, headers=HEADERS, timeout=20)
        soup = BeautifulSoup(resp.text, "html.parser")
        for card in soup.select(card_sel):
            t_el = card.select_one(title_sel)
            p_el = card.select_one(price_sel)
            a_el = card.select_one("a[href]")
            if not t_el or not p_el or not a_el:
                continue
            title = t_el.get_text(" ", strip=True)
            if not is_true_lhd(title):
                continue
            nums = re.findall(r"[\d,]+", p_el.get_text())
            if not nums:
                continue
            ask = int(nums[0].replace(",", ""))
            if ask < 1000:
                continue
            year_match = re.search(r"\b(199\d|20[0-2]\d)\b", title)
            year = int(year_match.group(1)) if year_match else 2015
            vrm_match = VRM_REGEX.search(title.upper())
            vrm = vrm_match.group(1) if vrm_match else "FOREIGN"
            href = a_el["href"]
            if href.startswith("/"):
                base = "/".join(search_url.split("/")[:3])
                href = base + href

            results.append({
                "id": hashlib.md5(href.encode()).hexdigest()[:12],
                "fingerprint": canonical_fingerprint(vrm, title, year, 70000),
                "title": title,
                "year": year,
                "vrm": vrm,
                "mileage": 70000,
                "fuel": "Unspecified",
                "transmission": "Manual / Auto",
                "sellerType": "Private",
                "town": "UK Nationwide",
                "postcode": "UK",
                "askPrice": ask,
                "tradeExit": round(ask * 1.19 / 50) * 50,
                "euExit": round(ask * 1.30 / 50) * 50,
                "daysListed": 1,
                "isNewToday": True,
                "platforms": [{"name": platform_name, "price": ask, "url": href}],
                "flags": extract_diagnostics(title),
                "notes": title,
                "phone": ""
            })
    except Exception as exc:
        print(f"[{platform_name}] error: {exc}")
    return results


def deduplicate(listings: list[dict]) -> list[dict]:
    merged = {}
    for item in listings:
        fp = item["fingerprint"]
        if fp not in merged:
            merged[fp] = item
        else:
            existing = merged[fp]
            known_sources = {p["name"] for p in existing["platforms"]}
            for p in item["platforms"]:
                if p["name"] not in known_sources:
                    existing["platforms"].append(p)
            existing["askPrice"] = min(existing["askPrice"], item["askPrice"])
    return list(merged.values())


def main():
    raw = []
    raw.extend(fetch_ebay_motors_uk())
    raw.extend(fetch_classified_board("Exchange & Mart", "https://www.exchangeandmart.co.uk/used-cars-for-sale/left-hand-drive", "article, .listing-item", "h2, h3", ".price"))
    raw.extend(fetch_classified_board("FreeAds", "https://www.freeads.co.uk/uk/buy-sell/motors/cars/s/left+hand+drive", ".listing-card, article", "h2, .title", ".price"))
    raw.extend(fetch_classified_board("Friday-Ad", "https://www.friday-ad.co.uk/uk/motors/cars/s/left+hand+drive", ".listing-card, article", "h2, .title", ".price"))

    deduped = deduplicate(raw)
    payload = {
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "totalRaw": len(raw),
        "totalUnique": len(deduped),
        "listings": deduped,
    }
    with open("listings.json", "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
    print(f"Saved {len(deduped)} deduplicated UK LHD listings.")


if __name__ == "__main__":
    main()
