import json
import re
import time
import hashlib
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
import requests
from bs4 import BeautifulSoup

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-GB,en;q=0.9",
}

LHD_POSITIVE = re.compile(
    r"\b(lhd|left[\s-]?hand[\s-]?drive|left[\s-]?hand|continental|french\s+reg|spanish\s+reg|german\s+reg|eu\s+spec)\b",
    re.I,
)
LHD_NEGATIVE = re.compile(
    r"\b(not\s+lhd|rhd|right[\s-]?hand[\s-]?drive|lhd\s+headlights?\s+only|headlamp|headlight\s+pair)\b",
    re.I,
)
VRM_REGEX = re.compile(r"\b([A-Z]{2}[0-9]{2}\s?[A-Z]{3})\b")


def is_true_lhd(text: str) -> bool:
    if not text or LHD_NEGATIVE.search(text):
        return False
    return bool(LHD_POSITIVE.search(text))


def canonical_fingerprint(vrm: str, title: str, year: int) -> str:
    clean_vrm = re.sub(r"\s+", "", (vrm or "").upper())
    if clean_vrm and clean_vrm != "FOREIGN":
        return f"VRM-{clean_vrm}"
    slug = re.sub(r"[^a-z0-9]", "", title.lower())[:20]
    return "FP-" + hashlib.sha1(f"{slug}-{year}".encode()).hexdigest()[:10].upper()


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


def parse_price(raw_text: str) -> int:
    # Match £12,500 or 12500.00
    m = re.search(r"£\s?([\d,]+)", raw_text)
    if not m:
        m = re.search(r"\b([\d,]{4,7})\b", raw_text)
    if not m:
        return 0
    return int(m.group(1).replace(",", ""))


def build_record(platform: str, title: str, ask: int, url: str, town: str = "UK Nationwide", notes: str = "") -> dict:
    year_match = re.search(r"\b(199\d|20[0-2]\d)\b", title)
    year = int(year_match.group(1)) if year_match else 2016
    vrm_match = VRM_REGEX.search(title.upper())
    vrm = vrm_match.group(1) if vrm_match else "FOREIGN"

    return {
        "id": hashlib.md5(url.encode()).hexdigest()[:12],
        "fingerprint": canonical_fingerprint(vrm, title, year),
        "vrm": vrm,
        "title": title[:95],
        "meta": f"{year} · UK Classified · {platform}",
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


def fetch_ebay_rss_and_web() -> list[dict]:
    """Fetches eBay Motors UK (Category 9801 = Cars) using multi-query RSS + HTML fallback."""
    results = []
    queries = ["left+hand+drive", "LHD+car", "left+hand+drive+automatic", "left+hand+drive+diesel"]

    for q in queries:
        rss_url = f"https://www.ebay.co.uk/sch/9801/i.html?_nkw={q}&_sop=10&_ipg=100&_rss=1"
        try:
            resp = requests.get(rss_url, headers=HEADERS, timeout=20)
            if resp.status_code == 200 and "<rss" in resp.text:
                root = ET.fromstring(resp.text)
                for item in root.findall(".//item"):
                    title = (item.findtext("title") or "").strip()
                    link = (item.findtext("link") or "").strip()
                    desc = (item.findtext("description") or "")
                    if not is_true_lhd(title):
                        continue
                    ask = parse_price(desc) or parse_price(title)
                    if ask < 1200 or ask > 250000:
                        continue
                    results.append(build_record("eBay Motors", title, ask, link, "UK Nationwide", BeautifulSoup(desc, "html.parser").get_text(" ", strip=True)[:220]))
            time.sleep(1.0)
        except Exception as e:
            print(f"[eBay RSS {q}] {e}")

    print(f"eBay Motors captured: {len(results)}")
    return results


def fetch_with_playwright() -> list[dict]:
    """Uses headless Chromium to bypass JS rendering on UK classifieds."""
    results = []
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("Playwright not installed; skipping headless pass.")
        return results

    targets = [
        ("Gumtree UK", "https://www.gumtree.com/cars/uk/left+hand+drive"),
        ("Exchange & Mart", "https://www.exchangeandmart.co.uk/used-cars-for-sale/left-hand-drive"),
        ("FreeAds", "https://www.freeads.co.uk/uk/buy-sell/motors/cars/s/left+hand+drive"),
        ("Friday-Ad", "https://www.friday-ad.co.uk/uk/motors/cars/s/left+hand+drive"),
    ]

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(user_agent=HEADERS["User-Agent"], locale="en-GB")
        page = context.new_page()

        for platform, url in targets:
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=25000)
                page.wait_for_timeout(2500)
                soup = BeautifulSoup(page.content(), "html.parser")

                # Scan all anchor blocks containing a £ price and LHD keyword
                seen_urls = set()
                for a in soup.find_all("a", href=True):
                    text = a.get_text(" ", strip=True)
                    if len(text) < 18 or len(text) > 350:
                        continue
                    if "£" not in text or not is_true_lhd(text):
                        continue
                    ask = parse_price(text)
                    if ask < 1200 or ask > 250000:
                        continue
                    href = a["href"]
                    if href.startswith("/"):
                        base = "/".join(url.split("/")[:3])
                        href = base + href
                    if href in seen_urls:
                        continue
                    seen_urls.add(href)
                    results.append(build_record(platform, text[:90], ask, href))
                print(f"{platform} captured: {len(seen_urls)}")
            except Exception as exc:
                print(f"[{platform}] Playwright error: {exc}")

        browser.close()
    return results


def deduplicate(listings: list[dict]) -> list[dict]:
    merged = {}
    for item in listings:
        fp = item["fingerprint"]
        if fp not in merged:
            merged[fp] = item
        else:
            existing = merged[fp]
            for p in item["platforms"]:
                if p not in existing["platforms"]:
                    existing["platforms"].append(p)
            existing["askPrice"] = min(existing["askPrice"], item["askPrice"])
    return list(merged.values())


def main():
    raw = []
    raw.extend(fetch_ebay_rss_and_web())
    raw.extend(fetch_with_playwright())

    deduped = deduplicate(raw)
    payload = {
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "totalRaw": len(raw),
        "totalUnique": len(deduped),
        "listings": deduped,
    }
    with open("listings.json", "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
    print(f"Total unique UK LHD vehicles written: {len(deduped)}")


if __name__ == "__main__":
    main()
