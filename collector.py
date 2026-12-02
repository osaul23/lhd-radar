import os
import json
import re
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


def fetch_html(target_url: str, js_render: bool = True, premium_proxy: bool = True) -> str:
    if ZENROWS_API_KEY:
        params = {
            "url": target_url,
            "apikey": ZENROWS_API_KEY,
        }
        if js_render:
            params["js_render"] = "true"
            params["wait"] = "2500"
        if premium_proxy:
            params["premium_proxy"] = "true"
            params["proxy_country"] = "gb"
        resp = requests.get("https://api.zenrows.com/v1/", params=params, timeout=65)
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


def extract_json_ld_vehicles(soup: BeautifulSoup, platform: str, base_url: str, trusted: bool) -> list[dict]:
    found = []
    for script in soup.select('script[type="application/ld+json"]'):
        try:
            data = json.loads(script.string or "")
        except Exception:
            continue
        nodes = data if isinstance(data, list) else [data]
        for node in nodes:
            items = node.get("itemListElement", []) if isinstance(node, dict) else []
            for entry in items:
                item = entry.get("item", entry) if isinstance(entry, dict) else {}
                if not isinstance(item, dict):
                    continue
                name = str(item.get("name", "")).strip()
                offers = item.get("offers", {})
                price_raw = offers.get("price", 0) if isinstance(offers, dict) else 0
                try:
                    ask = int(float(str(price_raw).replace(",", "")))
                except Exception:
                    ask = 0
                href = str(item.get("url", "")).strip()
                if href.startswith("/"):
                    href = base_url + href
                if name and href and is_valid_lhd(name, ask, trusted_lhd_filter=trusted):
                    found.append(make_item(platform, name, ask, href))
    return found


def scrape_autotrader() -> list[dict]:
    out = []
    for page in range(1, 3):
        url = (
            "https://www.autotrader.co.uk/car-search?"
            f"advertising-location=at_cars&keywords=left%20hand%20drive&page={page}&postcode=UB9%205AA&sort=most-recent"
        )
        try:
            html = fetch_html(url, js_render=True, premium_proxy=True)
            soup = BeautifulSoup(html, "lxml")
            out.extend(extract_json_ld_vehicles(soup, "Autotrader", "https://www.autotrader.co.uk", trusted=True))

            seen = {x["url"] for x in out}
            for a in soup.select("a[href*='/car-details/']"):
                href = a["href"].split("?")[0]
                if href.startswith("/"):
                    href = "https://www.autotrader.co.uk" + href
                if href in seen:
                    continue
                parent = a.find_parent(["li", "article", "section", "div"])
                txt = parent.get_text(" ", strip=True) if parent else a.get_text(" ", strip=True)
                ask = parse_price(txt)
                if is_valid_lhd(txt, ask, trusted_lhd_filter=True):
                    seen.add(href)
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
            # js_render=True + premium_proxy=True avoids the 400 error caused by antibot=true on eBay
            html = fetch_html(url, js_render=True, premium_proxy=True)
            soup = BeautifulSoup(html, "lxml")
            seen = {x["url"] for x in out}
            for a in soup.select("a[href*='/itm/']"):
                href = a["href"].split("?")[0]
                if href in seen:
                    continue
                card = a.find_parent("li") or a.find_parent("div")
                txt = card.get_text(" ", strip=True) if card else a.get_text(" ", strip=True)
                ask = parse_price(txt)
                if is_valid_lhd(txt, ask):
                    seen.add(href)
                    clean_title = re.sub(r"(New listing|Opens in a new window or tab|£[\d,]+.*)", "", txt).strip()
                    out.append(make_item("eBay Motors", clean_title or txt[:92], ask, href))
        except Exception as e:
            print(f"[eBay p.{page}] {e}")
            break
    print(f"eBay Motors captured: {len(out)}")
    return out


def scrape_uk_classifieds() -> list[dict]:
    boards = [
        ("Exchange & Mart", "https://www.exchangeandmart.co.uk/used-cars-for-sale/left-hand-drive", True, False),
        ("FreeAds", "https://www.freeads.co.uk/uk/motors/cars?q=left+hand+drive", False, True),
        ("Friday-Ad", "https://www.friday-ad.co.uk/cars-for-sale?q=left+hand+drive", False, True),
    ]
    out = []
    for platform, url, trusted, use_proxy in boards:
        count = 0
        base = "/".join(url.split("/")[:3])
        try:
            html = fetch_html(url, js_render=True, premium_proxy=use_proxy)
            soup = BeautifulSoup(html, "lxml")
            ld_items = extract_json_ld_vehicles(soup, platform, base, trusted)
            out.extend(ld_items)
            count += len(ld_items)

            seen = {x["url"] for x in out}
            for a in soup.select("a[href]"):
                href = a["href"].split("?")[0]
                if href.startswith("/"):
                    href = base + href
                if not href.startswith("http") or href in seen:
                    continue
                card = a.find_parent(["article", "li", "div"])
                txt = card.get_text(" ", strip=True) if card else ""
                if 20 <= len(txt) <= 380 and "£" in txt:
                    ask = parse_price(txt)
                    if is_valid_lhd(txt, ask, trusted_lhd_filter=trusted):
                        seen.add(href)
                        out.append(make_item(platform, txt[:92], ask, href))
                        count += 1
        except Exception as e:
            print(f"[{platform}] {e}")
        print(f"{platform} captured: {count}")
    return out


def main():
    print(f"ZenRows key loaded: {bool(ZEN
