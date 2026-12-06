import hashlib
import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone

import requests
from bs4 import BeautifulSoup

KEY = os.environ.get("ZENROWS_API_KEY", "").strip()
DEEP_MODE = "--deep" in sys.argv
MIN_YEAR = 2005
SCHEMA_VERSION = 6
EBAY_YEARS = "%7C".join(str(y) for y in range(MIN_YEAR, 2028))

WA_PHONE = os.environ.get("WHATSAPP_PHONE", "").strip()
TEXTMEBOT_KEY = os.environ.get("TEXTMEBOT_API_KEY", "").strip()
CALLMEBOT_KEY = os.environ.get("CALLMEBOT_API_KEY", "").strip()
TWILIO_SID = os.environ.get("TWILIO_ACCOUNT_SID", "").strip()
TWILIO_TOKEN = os.environ.get("TWILIO_AUTH_TOKEN", "").strip()
TWILIO_FROM = os.environ.get("TWILIO_WHATSAPP_FROM", "").strip()
APP_URL = os.environ.get("LHD_RADAR_URL", "").strip()

DEFAULT_CONFIG = {
    "fastSources": ["Autotrader", "eBay Motors"],
    "blockPhrases": [],
    "criteria": {
        "minYear": 2005,
        "maxPrice": 300000,
        "transmissions": [],
        "cleanOnly": True,
        "keywords": [],
        "excludeKeywords": ["spares", "non runner", "gearbox fault", "engine fault"],
    },
    "alerts": {
        "alertOnNewMatches": True,
        "alertOnAllNewClean": False,
        "minPriceDropAlert": 250,
        "maxAlertsPerRun": 6,
    },
}

BLOCKED_EBAY_SELLERS = ",".join([
    "online_vehicle_solutions",
    "lhdvancentreuk",
    "5a_auto",
    "cheshamlhd164",
    "ajvans",
    "bucks-apex-automotive",
    "the_motoring_team",
    "adp1_32",
    "thackraycarsales",
    "uklefthanddrive",
])

POS = re.compile(
    r"\b(lhd|left[\s-]?hand[\s-]?drive|left[\s-]?hand|continental\s+(?:spec|reg|model|drive)|"
    r"french\s+reg|spanish\s+reg|german\s+reg|belgian\s+reg|polish\s+reg|dutch\s+reg|italian\s+reg|"
    r"portuguese\s+reg|eu\s+reg|eu\s+spec|european\s+spec)\b",
    re.I,
)
NEG = re.compile(
    r"\b(not\s+lhd|rhd|right[\s-]?hand[\s-]?drive|"
    r"country\s+(?:it\s+is\s+)?destined\s+for\s+is\s+left[\s-]?hand|"
    r"unfortunately[^.!?]{0,60}left[\s-]?hand[\s-]?drive|"
    r"need(?:s|ed)?\s+(?:a\s+)?left[\s-]?hand[\s-]?drive|"
    r"headlight|headlamp|mirror|wiper|carpet|mat|dash|"
    r"conversion|breaking|motorbike|motorcycle|scooter|moped|speed\s+twin|static\s+caravan)\b",
    re.I,
)
SIMILAR_SPLIT_RE = re.compile(
    r"\b(?:similar\s+ads|you\s+may\s+also\s+like|related\s+listings|more\s+from\s+this\s+seller|sponsored\s+links)\b",
    re.I,
)
ADVERT_LEAD_RE = re.compile(
    r"^(?:ad\s+|advert\s+)+(?:reserve\s+online\s+)?(?:advert\s+)?"
    r"(?:Toggle\s+pictures\s+(?:left|right)\s+)*\d+(?:\s*/\s*\d+|\s+\d{1,3})?\s+",
    re.I,
)
NOISE = re.compile(
    r"(Image not available|Loading\.+|Navigate left|Navigate right|Toggle pictures left|"
    r"Toggle pictures right|PistonHeads Private Left-Hand Drive|Private seller|Trade seller|"
    r"Save|Compare|New listing|Opens in a new window or tab|£\s?[\d,]+(?:\.\d{2})?)",
    re.I,
)
LHD_LABEL_RE = re.compile(
    r"(?:^|[\s•|/,\-–—(\[])(?:left[\s-]?hand[\s-]?drive|left[\s-]?hand|lhd)(?:[\s•|/,\-–—)\]]|$)",
    re.I,
)
GUMTREE_TAIL_RE = re.compile(
    r"\s+(?:19|20)\d{2}\s+[\d,]+\s+miles?\s+(?:Privat\w*|Trade\w*).*$",
    re.I,
)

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

MILEAGE_RE = re.compile(r"\b(\d{1,3}(?:,\d{3})+|\d{2,3}k|\d{4,6})\s*(miles?|mi|kms?|kilomet(?:re|er)s?)\b", re.I)
TRANS_AUTO_RE = re.compile(r"\b(automatic|auto|dsg|s[\s-]?tronic|tiptronic|steptronic|pdk|cvt|eat[68]|dct|multitronic|semi[\s-]?auto)\b", re.I)
TRANS_MAN_RE = re.compile(r"\b(manual|[56][\s-]?speed\s+manual)\b", re.I)
UK_LOC_RE = re.compile(
    r"\b(London|West London|North London|South London|East London|Central London|Greater London|"
    r"Middlesex|Surrey|Kent|Essex|Hertfordshire|Buckinghamshire|Berkshire|Sussex|Hampshire|Oxfordshire|"
    r"Cambridgeshire|Bedfordshire|Suffolk|Norfolk|Dorset|Devon|Cornwall|Somerset|Wiltshire|Gloucestershire|"
    r"Warwickshire|Worcestershire|Staffordshire|Leicestershire|Nottinghamshire|Derbyshire|Yorkshire|"
    r"Northamptonshire|Lincolnshire|Shropshire|Herefordshire|Rutland|"
    r"Lancashire|Cheshire|Merseyside|Cumbria|Northumberland|Durham|Scotland|Wales|Northern Ireland|"
    r"Manchester|Birmingham|Liverpool|Leeds|Sheffield|Bristol|Cardiff|Edinburgh|Glasgow|Belfast|"
    r"Newcastle|Southampton|Portsmouth|Brighton|Reading|Slough|Uxbridge|Hayes|Watford|Guildford|"
    r"Woking|Croydon|Bromley|Romford|Chelmsford|Colchester|Southend|Cambridge|Oxford|Milton Keynes|"
    r"Luton|St Albans|High Wycombe|Maidenhead|Windsor|Bracknell|Basingstoke|Farnborough|Bournemouth|"
    r"Exeter|Plymouth|Bath|Swindon|Cheltenham|Coventry|Leicester|Nottingham|Derby|Stoke|Wolverhampton|"
    r"Preston|Blackpool|Bolton|Warrington|Chester|York|Hull|Bradford|Doncaster|Middlesbrough|Sunderland|"
    r"Swansea|Newport|Aberdeen|Dundee|Inverness|Norwich|Ipswich|Peterborough|Northampton|Canterbury|Maidstone)\b",
    re.I,
)
DIST_LOC_RE = re.compile(r"\b(\d{1,3}\s*mi(?:les?)?\s+from\s+[A-Z]{1,2}\d[A-Z\d]?\s?\d?[A-Z]{0,2})\b", re.I)
DEALER_PIPE_RE = re.compile(r"\|[^|]{2,35}\|[^|]{2,35}\|")

NAMED_DEALERS_PATTERN = (
    r"online[\s_-]*vehicle[\s_-]*solutions|vehicle[\s_-]*solutions|"
    r"simply[\s_-]*exports?|lhd[\s_-]*van[\s_-]*centre(?:[\s_-]*uk)?|5a[\s_-]*auto|chesham[\s_-]*lhd(?:164)?|"
    r"chesham\s+left\s+hand|aj[\s_-]*vans?|bucks[\s_-]*apex[\s_-]*automotive|the[\s_-]*motoring[\s_-]*team|"
    r"adp1[\s_-]*32|thackray[\s_-]*car[\s_-]*sales|uk[\s_-]*left[\s_-]*hand[\s_-]*drive|palm[\s_-]*prestige|"
    r"prestige[\s.]*lhd|euro\s*uk|lhd\s*place|world\s+of\s+lhd|trans\s*european|"
    r"left\s*hand\s*drive\s*centre|left\s*hand\s*drive\s*specialist|lhd\s*specialist|"
    r"lhd\s*centre|continental\s*cars|european\s*car\s*centre|spanish\s+lhd\s+in\s+spain"
)

HARD_DEALER_RE = re.compile(
    r"(" + NAMED_DEALERS_PATTERN + r"|"
    r"\b(?:ltd|limited|llp|plc)\b|(?:\.london\b)|"
    r"\b(?:trade\s+seller|seller\s*:\s*trade|business\s+seller(?:\s+information)?|registered\s+as\s+a\s+business|"
    r"company\s+registration\s+number|vat\s+number|call\s+seller|"
    r"dealership|motor\s+group|motor\s+company|car\s+sales|autosales|auto\s+centre|"
    r"showroom|forecourt|vat\s+qualifying|plus\s+vat|\+\s*vat)\b)",
    re.I,
)

DEALER_BLOCK_RE = re.compile(
    HARD_DEALER_RE.pattern + r"|"
    r"\b(?:dealer|in\s+stock|our\s+stock|vehicle\s+in\s+stock|visit\s+us|open\s+7\s+days|opening\s+hours|"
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

ACRONYMS = {
    "BMW", "VW", "AMG", "GTI", "GTD", "GTE", "RS", "S3", "S4", "S5", "S6", "S8",
    "A1", "A3", "A4", "A5", "A6", "A7", "A8", "Q2", "Q3", "Q5", "Q7", "Q8", "TT",
    "X1", "X2", "X3", "X4", "X5", "X6", "X7", "M2", "M3", "M4", "M5", "M6", "Z4",
    "GLA", "GLB", "GLC", "GLE", "GLS", "CLA", "CLS", "CLK", "SLK", "SL", "ML",
    "EQA", "EQB", "EQC", "EQE", "EQS", "TDI", "TSI", "TFSI", "CDI", "DCI", "HDI",
    "TDCI", "CRDI", "V6", "V8", "V10", "V12", "W12", "4X4", "4WD", "AWD", "FWD",
    "RWD", "DSG", "PDK", "CVT", "DCT", "SUV", "MPV", "SE", "SR", "GT", "ST", "GT3",
    "UK", "EU", "MOT", "FSH", "ULEZ", "PHEV", "MHEV", "EV", "CC", "GMC", "RAM",
    "CR-V", "HR-V", "RAV4", "MX-5", "RX", "NX", "LX", "XC40", "XC60", "XC90",
}

ACTIVE_BLOCK_PHRASES = []


def load_config():
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    try:
        with open("config.json", "r", encoding="utf-8") as f:
            user_cfg = json.load(f)
        if isinstance(user_cfg.get("fastSources"), list) and user_cfg["fastSources"]:
            cfg["fastSources"] = user_cfg["fastSources"]
        if isinstance(user_cfg.get("blockPhrases"), list):
            cfg["blockPhrases"] = [str(p).strip().lower() for p in user_cfg["blockPhrases"] if str(p).strip()]
        if isinstance(user_cfg.get("criteria"), dict):
            cfg["criteria"].update(user_cfg["criteria"])
        if isinstance(user_cfg.get("alerts"), dict):
            cfg["alerts"].update(user_cfg["alerts"])
    except FileNotFoundError:
        pass
    except Exception as e:
        print(f"[config.json warning - using defaults] {e}")
    return cfg


def is_blocked_phrase(txt):
    if not ACTIVE_BLOCK_PHRASES:
        return False
    low = txt.lower()
    return any(p in low for p in ACTIVE_BLOCK_PHRASES)


def evaluate_criteria(item, cfg):
    c = cfg["criteria"]
    ask = item.get("askPrice") or 0
    year = item.get("year")
    flags = item.get("flags") or []
    blob = f"{item.get('title', '')} {item.get('notes', '')} {item.get('town', '')}".lower()

    if c.get("cleanOnly") and flags:
        return False
    if c.get("maxPrice") and ask > c["maxPrice"]:
        return False
    if c.get("minYear") and year and year < c["minYear"]:
        return False

    trans_list = [t.lower() for t in (c.get("transmissions") or []) if t]
    if trans_list and (item.get("transmission") or "").lower() not in trans_list:
        return False

    excludes = [k.lower() for k in (c.get("excludeKeywords") or []) if k]
    if any(k in blob for k in excludes):
        return False

    keywords = [k.lower() for k in (c.get("keywords") or []) if k]
    if keywords and not any(k in blob for k in keywords):
        return False

    return True


def is_private_seller(txt, site):
    if site == "Autotrader":
        if HARD_DEALER_RE.search(txt) or re.search(r"\b(?:trade\s+advert|dealer\s+rating|dealer\s+website)\b", txt, re.I):
            return False
        return True
    if site == "eBay Motors" and DEALER_PIPE_RE.search(txt):
        return False
    if DEALER_BLOCK_RE.search(txt):
        return False
    if PRIVATE_RE.search(txt):
        return True
    if site in ("Gumtree", "eBay Motors", "Preloved", "PistonHeads", "Car & Classic"):
        return True
    return False


def extract_mileage(txt):
    m = MILEAGE_RE.search(txt)
    if not m:
        return 0, ""
    raw_num, unit = m.group(1).lower().replace(",", ""), m.group(2).lower()
    try:
        val = int(float(raw_num[:-1]) * 1000) if raw_num.endswith("k") else int(raw_num)
    except ValueError:
        return 0, ""
    if val < 500 or val > 450000:
        return 0, ""
    suffix = "km" if unit.startswith("k") else "mi"
    return val, f"{val:,} {suffix}"


def extract_transmission(txt):
    if TRANS_AUTO_RE.search(txt):
        return "Auto"
    if TRANS_MAN_RE.search(txt):
        return "Manual"
    return ""


def extract_fuel(txt):
    t = txt.lower()
    if any(k in t for k in ("plug-in hybrid", "phev", "hybrid", "mhev", "hev")):
        return "Hybrid"
    if any(k in t for k in ("electric", "ev ", "kwh", "tesla")):
        return "Electric"
    if any(k in t for k in ("diesel", "tdi", "cdi", "dci", "hdi", "tdci", "bluehdi", "crdi", "d-4d")):
        return "Diesel"
    if any(k in t for k in ("petrol", "tsi", "tfsi", "vti", "gdi", "ecoboost", "puretech", "v8", "v6", "v12")):
        return "Petrol"
    return ""


def extract_town(txt, fallback="UK Nationwide"):
    dm = DIST_LOC_RE.search(txt)
    if dm:
        return dm.group(1).strip()
    lm = UK_LOC_RE.search(txt)
    if lm:
        return lm.group(1).strip().title()
    return fallback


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
    if js:
        p["js_render"] = "true"
    if wait_for:
        p["wait_for"] = wait_for
    elif wait:
        p["wait"] = str(wait)
    if proxy:
        p["premium_proxy"] = "true"
    if gb:
        p["proxy_country"] = "gb"

    for attempt in range(3):
        try:
            r = requests.get("https://api.zenrows.com/v1/", params=p, timeout=timeout)
            if r.status_code == 422 and wait_for:
                p.pop("wait_for", None)
                p["wait"] = str(wait or 4500)
                wait_for = ""
                continue
            if r.status_code in (429, 502, 503, 504) and attempt < 2:
                time.sleep(2.5 * (attempt + 1))
                continue
            r.raise_for_status()
            return r.text
        except (requests.exceptions.ReadTimeout, requests.exceptions.ConnectionError, requests.exceptions.ChunkedEncodingError):
            if attempt < 2:
                time.sleep(2.5 * (attempt + 1))
                continue
            raise


def main_listing_body(page_txt):
    return SIMILAR_SPLIT_RE.split(page_txt, maxsplit=1)[0][:6500]


def verify_detail_seller(item):
    site = (item.get("platforms") or [""])[0]
    if site in ("Autotrader", "eBay Motors"):
        return "pass"

    time.sleep(0.5)
    try:
        html = get_html(item["url"], js=True, proxy=True, wait=1200, gb=True, timeout=45)
        soup = BeautifulSoup(html, "lxml")
        for tag in soup(["script", "style", "nav", "footer"]):
            tag.decompose()
        page_txt = soup.get_text(" ", strip=True)
        body_txt = main_listing_body(page_txt)
        low = body_txt.lower()
        m_dealer = DEALER_BLOCK_RE.search(body_txt)
        if m_dealer:
            print(f"[BLOCKED TRADER] {site} (matched='{m_dealer.group(0)}'): {item['title'][:55]}")
            return "reject"
        if NEG.search(body_txt) or is_blocked_phrase(body_txt):
            print(f"[BLOCKED NON-LHD] {site}: {item['title'][:55]}")
            return "reject"
        if site == "Gumtree" and "send seller a message" not in low and "posting for" not in low:
            print(f"[UNVERIFIED GUMTREE SHELL] {item['url']}")
            return "error"
        if site in ("Gumtree", "Preloved", "Car & Classic"):
            if not POS.search(body_txt) or NEG.search(item["title"]):
                print(f"[BLOCKED NON-LHD] {site}: {item['title'][:55]}")
                return "reject"
        if site == "Car & Classic":
            if "private seller" not in low:
                print(f"[BLOCKED NON-PRIVATE C&C] {item['title'][:55]}")
                return "reject"
            if not any(k in low for k in ("united kingdom", "england", "scotland", "wales", "northern ireland", "£")):
                print(f"[BLOCKED NON-UK C&C] {item['title'][:55]}")
                return "reject"
        if not item.get("mileage"):
            mv, ml = extract_mileage(body_txt)
            if mv:
                item["mileageNum"], item["mileage"] = mv, ml
        if not item.get("transmission"):
            item["transmission"] = extract_transmission(body_txt)
        if not item.get("fuel"):
            item["fuel"] = extract_fuel(body_txt)
        if item.get("town") == "UK Nationwide":
            item["town"] = extract_town(body_txt)
        return "pass"
    except Exception as e:
        print(f"[Detail check failed - retry next run] {item['url']}: {e}")
        return "error"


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
        and not is_blocked_phrase(txt)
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


def normalize_caps(s):
    letters = [ch for ch in s if ch.isalpha()]
    if len(letters) < 8:
        return s
    upper_ratio = sum(1 for ch in letters if ch.isupper()) / len(letters)
    if upper_ratio < 0.72:
        return s
    words = []
    for w in s.split():
        bare = re.sub(r"^[^A-Za-z0-9]+|[^A-Za-z0-9]+$", "", w).upper()
        if bare in ACRONYMS or re.fullmatch(r"\d+(?:\.\d+)?[A-Z]{1,3}", bare):
            words.append(w.upper())
        elif bare.endswith("DR") and bare[:-2].isdigit():
            words.append(w.lower())
        else:
            words.append(w.capitalize())
    return " ".join(words)


def trim_words(s, max_len=86):
    if len(s) <= max_len:
        return s
    cut = s[:max_len].rsplit(" ", 1)[0].rstrip(" •|/-–—,:")
    return cut if len(cut) >= 12 else s[:max_len].rstrip(" •|/-–—,:")


def clean_title_str(raw, fallback="", strip_lhd=True):
    def _clean(val):
        s = NOISE.sub(" ", val.strip())
        s = ADVERT_LEAD_RE.sub("", s)
        s = GUMTREE_TAIL_RE.sub("", s)
        if strip_lhd:
            stripped = LHD_LABEL_RE.sub(" ", s)
            stripped = re.sub(r"[\s•|/,\-–—]+", " ", stripped).strip(" •|/-–—,:()")
            if len(stripped) >= 6:
                s = stripped
        s = ADVERT_LEAD_RE.sub("", s)
        s = re.sub(r"\s+", " ", s).strip(" •|/-–—,:")
        return normalize_caps(s)

    c = _clean(raw)
    if len(c) < 6 and fallback:
        c = _clean(fallback)
    return trim_words(c, 86)


def make_item(site, title, full_txt, ask, url, now_iso, image="", town_override=""):
    u = url.split("?")[0]
    clean = clean_title_str(title, full_txt, strip_lhd=True)
    years = [y for y in extract_years(full_txt) if y >= MIN_YEAR]
    year_val = years[0] if years else None
    vm = VRM.search(full_txt.upper())
    vrm = vm.group(1) if vm else "LHD-UK"
    fp = f"VRM-{vrm.replace(' ', '')}" if vrm != "LHD-UK" else "URL-" + hashlib.md5(u.encode()).hexdigest()[:12].upper()
    mile_num, mile_lbl = extract_mileage(full_txt)
    town = town_override.strip() if town_override else extract_town(full_txt)
    return {
        "id": hashlib.md5(u.encode()).hexdigest()[:12],
        "fingerprint": fp,
        "vrm": vrm,
        "year": year_val,
        "title": clean,
        "meta": f"{year_val or '2005+'} · {site}",
        "town": town or "UK Nationwide",
        "mileage": mile_lbl,
        "mileageNum": mile_num,
        "transmission": extract_transmission(full_txt),
        "fuel": extract_fuel(full_txt),
        "askPrice": ask,
        "initialPrice": ask,
        "priceDrop": 0,
        "priceDroppedAt": "",
        "platforms": [site],
        "sellerType": "private",
        "sellerVerified": (site in ("Autotrader", "eBay Motors")),
        "detailCheckV3": (site in ("Autotrader", "eBay Motors")),
        "matchedCriteria": False,
        "image": image,
        "flags": flags_for(full_txt),
        "notes": clean_title_str(full_txt, full_txt, strip_lhd=False)[:300],
        "url": u,
        "firstSeen": now_iso,
        "lastSeen": now_iso,
        "alerted": False,
        "lastAlertedPrice": ask,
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
                specs = " ".join(str(x) for x in (node.get("specs") or node.get("keySpecs") or []) if isinstance(x, (str, int, float)))
                loc = node.get("location") if isinstance(node.get("location"), dict) else {}
                town_val = str(loc.get("town") or loc.get("name") or seller.get("town") or node.get("town") or "").strip()
                dist_val = loc.get("distance") or node.get("distance")
                if town_val and dist_val:
                    town_str = f"{town_val.title()} ({dist_val} mi)"
                elif town_val:
                    town_str = town_val.title()
                else:
                    town_str = ""
                blob = f"{year_val} {title} {sub} {specs} Private seller".strip()
                href = f"https://www.autotrader.co.uk/car-details/{adv_id}"
                imgs = node.get("images") or node.get("imageUrls") or []
                img = str(node.get("image") or node.get("imageUrl") or (imgs[0] if isinstance(imgs, list) and imgs else "") or "").strip()
                if href not in seen and valid(blob, ask, "Autotrader", trusted=True):
                    seen.add(href)
                    out.append(make_item("Autotrader", f"{year_val} {title}".strip(), blob, ask, href, now_iso, img, town_str))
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
                    if href.startswith("/"):
                        href = base + href
                    if img_str.startswith("//"):
                        img_str = "https:" + img_str
                    elif img_str.startswith("/"):
                        img_str = base + img_str
                    ask = int(float(str((it.get("offers") or {}).get("price", 0)).replace(",", "") or 0))
                    blob = f"{name} {desc} {seller_name}"
                    if name and href and valid(blob, ask, site, trusted):
                        out.append(make_item(site, name, blob, ask, href, now_iso, img_str))
        except Exception:
            pass
    return out


def pick_heading(box, a_tag, fallback):
    if box:
        for h in box.select("h2, h3, [data-q='tile-title'], .s-item__title, .s-card__title"):
            cand = clean_title_str(h.get_text(" ", strip=True), strip_lhd=True)
            if len(cand) >= 6:
                return cand
    if a_tag:
        a_cand = clean_title_str(a_tag.get_text(" ", strip=True), strip_lhd=True)
        if len(a_cand) >= 6:
            return a_cand
    return fallback


def sweep_source(cfg, now_iso):
    site, url_fn, base, selector, trusted, js, proxy, wait, wait_for, gb, max_len, max_pages, stagger = cfg
    if stagger:
        time.sleep(stagger)
    limit = max_pages if DEEP_MODE else 1
    site_items, seen_urls = [], set()
    stopped_pg = 1
    had_error = False

    def _parse_page(url):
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
            href = (a.get("href") or "").split("?")[0]
            if href.startswith("/"):
                href = base + href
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

    for pg in range(1, limit + 1):
        stopped_pg = pg
        url = url_fn(pg)
        before = len(seen_urls)
        try:
            _parse_page(url)
            if pg == 1 and len(seen_urls) == 0 and site in ("eBay Motors", "Autotrader") and DEEP_MODE:
                time.sleep(3.0)
                _parse_page(url)
                if len(seen_urls) == 0:
                    had_error = True
                    break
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


def send_whatsapp_message(body):
    if not WA_PHONE:
        return False
    phone = WA_PHONE if WA_PHONE.startswith("+") else f"+{WA_PHONE}"
    try:
        if TEXTMEBOT_KEY:
            r = requests.post(
                "https://api.textmebot.com/send.php",
                json={"recipient": phone, "apikey": TEXTMEBOT_KEY, "text": body},
                timeout=25,
            )
            r.raise_for_status()
            print("WhatsApp alert sent via TextMeBot.")
            return True
        if CALLMEBOT_KEY:
            r = requests.get(
                "https://api.callmebot.com/whatsapp.php",
                params={"phone": phone, "apikey": CALLMEBOT_KEY, "text": body},
                timeout=25,
            )
            r.raise_for_status()
            print("WhatsApp alert sent via CallMeBot.")
            return True
        if TWILIO_SID and TWILIO_TOKEN and TWILIO_FROM:
            from_num = TWILIO_FROM if TWILIO_FROM.startswith("whatsapp:") else f"whatsapp:{TWILIO_FROM}"
            r = requests.post(
                f"https://api.twilio.com/2010-04-01/Accounts/{TWILIO_SID}/Messages.json",
                auth=(TWILIO_SID, TWILIO_TOKEN),
                data={"From": from_num, "To": f"whatsapp:{phone}", "Body": body},
                timeout=25,
            )
            r.raise_for_status()
            print("WhatsApp alert sent via Twilio.")
            return True
    except Exception as e:
        print(f"[WhatsApp alert error - non-fatal] {e}")
    return False


def dispatch_whatsapp_alerts(final_listings, had_prev_cache, cfg):
    if not WA_PHONE or not (TEXTMEBOT_KEY or CALLMEBOT_KEY or (TWILIO_SID and TWILIO_TOKEN and TWILIO_FROM)):
        return

    a_cfg = cfg["alerts"]
    min_drop = int(a_cfg.get("minPriceDropAlert", 250))
    max_per_run = int(a_cfg.get("maxAlertsPerRun", 6))

    new_matches = [
        x for x in final_listings
        if not x.get("alerted") and x.get("matchedCriteria")
    ] if a_cfg.get("alertOnNewMatches", True) else []

    new_clean = [
        x for x in final_listings
        if not x.get("alerted") and not x.get("matchedCriteria") and len(x.get("flags") or []) == 0
    ] if a_cfg.get("alertOnAllNewClean", False) else []

    new_drops = [
        x for x in final_listings
        if x.get("alerted")
        and x.get("askPrice", 0) <= (x.get("lastAlertedPrice") or x.get("initialPrice") or x.get("askPrice", 0)) - min_drop
    ]

    if not new_matches and not new_clean and not new_drops:
        print("WhatsApp: no new criteria matches or qualifying price drops.")
        return

    lines = ["*LHD Radar — Private UK Alert*"]

    if not had_prev_cache or (len(new_matches) + len(new_clean)) > 20:
        lines.append(f"Bulk sync: {len(new_matches)} criteria matches added.")
        if APP_URL:
            lines.append(APP_URL)
        if send_whatsapp_message("\n".join(lines)):
            for x in new_matches + new_clean + new_drops:
                x["alerted"] = True
                x["lastAlertedPrice"] = x["askPrice"]
        return

    arrivals = new_matches + new_clean
    if arrivals:
        lines.append(f"\n*New Arrivals ({len(arrivals)}):*")
        for x in arrivals[:max_per_run]:
            tag = "[MATCH] " if x.get("matchedCriteria") else ""
            specs = " · ".join(p for p in [x.get("mileage"), x.get("transmission"), x.get("town")] if p and p != "UK Nationwide")
            plat = (x.get("platforms") or [""])[0]
            lines.append(f"• {tag}*£{x['askPrice']:,}* — {x['title'][:56]}")
            lines.append(f"  {plat}{(' · ' + specs) if specs else ''}")
            lines.append(f"  {x['url']}")
        if len(arrivals) > max_per_run:
            lines.append(f"  +{len(arrivals) - max_per_run} more in LHD Radar")

    if new_drops:
        lines.append(f"\n*Price Drops ({len(new_drops)}):*")
        for x in new_drops[:4]:
            old_p = x.get("lastAlertedPrice") or x.get("initialPrice") or x["askPrice"]
            cut = old_p - x["askPrice"]
            lines.append(f"• *-£{cut:,}* → *£{x['askPrice']:,}* (was £{old_p:,}) — {x['title'][:50]}")
            lines.append(f"  {x['url']}")

    if APP_URL:
        lines.append(f"\nOpen Radar: {APP_URL}")

    if send_whatsapp_message("\n".join(lines)):
        for x in arrivals + new_drops:
            x["alerted"] = True
            x["lastAlertedPrice"] = x["askPrice"]


def main():
    global ACTIVE_BLOCK_PHRASES
    cfg = load_config()
    ACTIVE_BLOCK_PHRASES = cfg.get("blockPhrases", [])
    print(
        "ZenRows active:", bool(KEY),
        "| Mode:", "DEEP" if DEEP_MODE else "FAST",
        "| Fast sources:", ",".join(cfg["fastSources"]),
        "| Min year:", MIN_YEAR,
    )
    now = datetime.now(timezone.utc)
    now_iso = now.isoformat()
    cutoff = now - timedelta(days=14)
    block_cutoff = now - timedelta(days=30)

    prev_map = {}
    blocked_urls = {}
    first_seen_history = {}
    purged_rhd_cache = 0
    try:
        with open("listings.json", "r", encoding="utf-8") as f:
            payload = json.load(f)
            for u, ts in (payload.get("blockedUrls") or {}).items():
                try:
                    if datetime.fromisoformat(ts) >= block_cutoff:
                        blocked_urls[u] = ts
                except Exception:
                    pass
            for u, ts in (payload.get("firstSeenHistory") or {}).items():
                try:
                    if datetime.fromisoformat(ts) >= block_cutoff:
                        first_seen_history[u] = ts
                except Exception:
                    pass
            for item in payload.get("listings", []):
                if item.get("url") and item.get("firstSeen"):
                    first_seen_history.setdefault(item["url"], item["firstSeen"])
                vrm_real = "" if item.get("vrm") == "LHD-UK" else (item.get("vrm") or "")
                combo = f"{item.get('title', '')} {vrm_real} {item.get('notes', '')} {item.get('url', '')}"
                site = (item.get("platforms") or [""])[0]
                if NEG.search(combo) or is_blocked_phrase(combo):
                    purged_rhd_cache += 1
                    continue
                if site in ("Gumtree", "Preloved") and not POS.search(combo):
                    purged_rhd_cache += 1
                    continue
                if (
                    item.get("fingerprint")
                    and item.get("url") not in blocked_urls
                    and item.get("sellerType") == "private"
                    and item.get("sellerVerified") is True
                    and is_2005_plus(combo)
                    and is_private_seller(combo, site)
                    and "pistonheads private left-hand drive" not in item.get("title", "").lower()
                ):
                    item["title"] = clean_title_str(item.get("title", ""), item.get("notes", ""), strip_lhd=True)
                    item.setdefault("initialPrice", item.get("askPrice", 0))
                    item.setdefault("priceDrop", max(0, item["initialPrice"] - item.get("askPrice", 0)))
                    item.setdefault("priceDroppedAt", "")
                    item.setdefault("alerted", True)
                    item.setdefault("lastAlertedPrice", item.get("askPrice", 0))
                    if site in ("Autotrader", "eBay Motors"):
                        item["detailCheckV3"] = True
                    if not item.get("mileage"):
                        mv, ml = extract_mileage(combo)
                        item["mileageNum"], item["mileage"] = mv, ml
                    if not item.get("transmission"):
                        item["transmission"] = extract_transmission(combo)
                    if not item.get("fuel"):
                        item["fuel"] = extract_fuel(combo)
                    if not item.get("town") or item.get("town") == "UK Nationwide":
                        item["town"] = extract_town(combo)
                    prev_map[item["fingerprint"]] = item
    except Exception:
        pass

    if purged_rhd_cache:
        print(f"Purged {purged_rhd_cache} cached non-LHD/blocked listings before sweep")

    had_prev_cache = len(prev_map) > 0

    all_sources = [
        ("Autotrader", lambda pg: f"https://www.autotrader.co.uk/car-search?advertising-location=at_cars&channel=cars&keywords=left%20hand%20drive&page={pg}&postcode=UB9%205AA&seller-type=private&sort=most-recent&year-from={MIN_YEAR}", "https://www.autotrader.co.uk", "a[href*='/car-details/']", True, True, True, 4500, "a[href*='/car-details/'], [data-testid='no-results']", True, 3500, 5, 0.0),
        ("eBay Motors", lambda pg: f"https://www.ebay.co.uk/sch/9801/i.html?_nkw=left+hand+drive&LH_Private=1&LH_SpecificSeller=1&_fss=1&_saslop=2&_sasl={BLOCKED_EBAY_SELLERS}&Model%2520Year={EBAY_YEARS}&_sop=10&_ipg=60&_pgn={pg}", "https://www.ebay.co.uk", "a[href*='/itm/']", False, True, True, 0, "", False, 2200, 3, 0.0),
        ("eBay Motors", lambda pg: f"https://www.ebay.co.uk/sch/9801/i.html?_nkw=lhd&LH_Private=1&LH_SpecificSeller=1&_fss=1&_saslop=2&_sasl={BLOCKED_EBAY_SELLERS}&Model%2520Year={EBAY_YEARS}&_sop=10&_ipg=60&_pgn={pg}", "https://www.ebay.co.uk", "a[href*='/itm/']", False, True, True, 0, "", False, 2200, 3, 2.0),
        ("Gumtree", lambda pg: f"https://www.gumtree.com/cars-vans-motorbikes/cars/uk/srpsearch+left+hand+drive?seller_type=private" if pg == 1 else f"https://www.gumtree.com/cars-vans-motorbikes/cars/uk/page{pg}/srpsearch+left+hand+drive?seller_type=private", "https://www.gumtree.com", "a[href*='/p/']", False, True, True, 1200, "", True, 2200, 2, 0.0),
        ("Gumtree", lambda pg: f"https://www.gumtree.com/cars-vans-motorbikes/cars/uk/srpsearch+lhd?seller_type=private" if pg == 1 else f"https://www.gumtree.com/cars-vans-motorbikes/cars/uk/page{pg}/srpsearch+lhd?seller_type=private", "https://www.gumtree.com", "a[href*='/p/']", False, True, True, 1200, "", True, 2200, 2, 1.5),
        ("PistonHeads", lambda pg: f"https://www.pistonheads.com/buy/search?lhd=true&seller-type=private&page={pg}&year-from={MIN_YEAR}", "https://www.pistonheads.com", "a[href*='/buy/listing/']", True, True, True, 1500, "", True, 2200, 3, 0.0),
        ("Car & Classic", lambda pg: f"https://www.carandclassic.com/search?country%5B0%5D=GB&min_year={MIN_YEAR}&q=lhd&page={pg}", "https://www.carandclassic.com", "a[href*='/l/'], a[href*='/car/'], a[href*='/auctions/']", True, True, True, 2500, "", True, 2200, 2, 0.0),
        ("Car & Classic", lambda pg: f"https://www.carandclassic.com/search?country%5B0%5D=GB&min_year={MIN_YEAR}&q=left+hand+drive&page={pg}", "https://www.carandclassic.com", "a[href*='/l/'], a[href*='/car/'], a[href*='/auctions/']", True, True, True, 2500, "", True, 2200, 2, 2.0),
        ("Preloved", lambda pg: f"https://www.preloved.co.uk/classifieds/motoring/cars?keyword=left+hand+drive&page={pg}", "https://www.preloved.co.uk", "a[href*='/adverts/show/']", False, True, True, 1200, "", True, 2200, 3, 0.0),
    ]

    fast_set = set(cfg["fastSources"])
    if DEEP_MODE:
        sources = all_sources
    else:
        sources = [
            s for s in all_sources
            if s[0] in fast_set and "q=lhd" not in s[1](1) and "_nkw=lhd&" not in s[1](1)
        ]

    raw = []
    site_counts = {}
    site_errors = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(sweep_source, s_cfg, now_iso) for s_cfg in sources]
        for fut in as_completed(futures):
            site_name, items, had_err = fut.result()
            site_counts[site_name] = site_counts.get(site_name, 0) + len(items)
            site_errors[site_name] = site_errors.get(site_name, False) or had_err
            raw.extend(items)

    verified_raw = []
    unverified_by_fp = {}
    skipped_cached_traders = 0

    for x in raw:
        if x["url"] in blocked_urls:
            skipped_cached_traders += 1
            continue
        fp = x["fingerprint"]
        site = (x.get("platforms") or [""])[0]
        prev = prev_map.get(fp)

        if site in ("Autotrader", "eBay Motors") or (prev and prev.get("detailCheckV3") is True):
            x["sellerVerified"] = True
            x["detailCheckV3"] = True
            verified_raw.append(x)
        elif fp not in unverified_by_fp:
            unverified_by_fp[fp] = x

    if DEEP_MODE:
        for fp, prev in list(prev_map.items()):
            site = (prev.get("platforms") or [""])[0]
            if site in ("Gumtree", "Preloved", "Car & Classic", "PistonHeads") and prev.get("detailCheckV3") is not True and fp not in unverified_by_fp:
                unverified_by_fp[fp] = dict(prev)

    if skipped_cached_traders:
        print(f"Skipped {skipped_cached_traders} previously blocked trader/non-LHD URLs (0 ZenRows credits used)")

    if unverified_by_fp:
        with ThreadPoolExecutor(max_workers=3) as pool:
            fut_map = {pool.submit(verify_detail_seller, x): x for x in unverified_by_fp.values()}
            for fut in as_completed(fut_map):
                item = fut_map[fut]
                verdict = fut.result()
                if verdict == "pass":
                    item["sellerVerified"] = True
                    item["detailCheckV3"] = True
                    verified_raw.append(item)
                elif verdict == "reject":
                    blocked_urls[item["url"]] = now_iso
                    prev_map.pop(item["fingerprint"], None)

    curr_map = {}
    for x in verified_raw:
        fp = x["fingerprint"]
        if fp not in curr_map:
            curr_map[fp] = x
        else:
            cur = curr_map[fp]
            for p in x["platforms"]:
                if p not in cur["platforms"]:
                    cur["platforms"].append(p)
            if not cur.get("image") and x.get("image"):
                cur["image"] = x["image"]
            if not cur.get("mileage") and x.get("mileage"):
                cur["mileage"], cur["mileageNum"] = x["mileage"], x["mileageNum"]
            if not cur.get("transmission") and x.get("transmission"):
                cur["transmission"] = x["transmission"]
            if not cur.get("fuel") and x.get("fuel"):
                cur["fuel"] = x["fuel"]
            if cur.get("town") == "UK Nationwide" and x.get("town") != "UK Nationwide":
                cur["town"] = x["town"]
            cur["detailCheckV3"] = bool(cur.get("detailCheckV3") or x.get("detailCheckV3"))
            cur["askPrice"] = min(cur["askPrice"], x["askPrice"])
            cur["initialPrice"] = cur["askPrice"]

    clean_refreshed_sites = {
        s for s, cnt in site_counts.items()
        if cnt > 0 and not site_errors.get(s, False)
    }

    dedup = {}
    for fp, item in prev_map.items():
        if item.get("url") in blocked_urls:
            continue
        primary_site = (item.get("platforms") or [""])[0]
        if not DEEP_MODE or primary_site not in clean_refreshed_sites:
            copied = dict(item)
            copied["platforms"] = list(item.get("platforms") or [])
            dedup[fp] = copied

    new_count = 0
    for fp, x in curr_map.items():
        if x.get("url") in blocked_urls:
            continue
        if fp in prev_map:
            prev = prev_map[fp]
            x["firstSeen"] = prev.get("firstSeen", now_iso)
            x["lastSeen"] = now_iso
            prev_init = prev.get("initialPrice") or prev.get("askPrice") or x["askPrice"]
            prev_ask = prev.get("askPrice") or x["askPrice"]
            x["initialPrice"] = max(prev_init, x["askPrice"]) if x["askPrice"] > prev_init else prev_init
            x["priceDrop"] = max(0, x["initialPrice"] - x["askPrice"])
            if x["askPrice"] <= prev_ask - 100:
                x["priceDroppedAt"] = now_iso
            else:
                x["priceDroppedAt"] = prev.get("priceDroppedAt", "")
            x["alerted"] = prev.get("alerted", True)
            x["lastAlertedPrice"] = prev.get("lastAlertedPrice", prev_ask)
            if not x.get("image"):
                x["image"] = prev.get("image", "")
            if not x.get("mileage") and prev.get("mileage"):
                x["mileage"], x["mileageNum"] = prev["mileage"], prev.get("mileageNum", 0)
            if not x.get("transmission") and prev.get("transmission"):
                x["transmission"] = prev["transmission"]
            if not x.get("fuel") and prev.get("fuel"):
                x["fuel"] = prev["fuel"]
            if x.get("town") == "UK Nationwide" and prev.get("town") != "UK Nationwide":
                x["town"] = prev["town"]
            for p in prev.get("platforms") or []:
                if p not in x["platforms"]:
                    x["platforms"].append(p)
        else:
            orig_fs = first_seen_history.get(x["url"])
            if orig_fs:
                x["firstSeen"] = orig_fs
            else:
                new_count += 1
                x["firstSeen"] = now_iso
            x["lastSeen"] = now_iso
            x["initialPrice"] = x["askPrice"]
            x["priceDrop"] = 0
            x["priceDroppedAt"] = ""
            x["alerted"] = bool(orig_fs)
            x["lastAlertedPrice"] = x["askPrice"]
        first_seen_history[x["url"]] = x["firstSeen"]
        dedup[fp] = x

    final = []
    for x in dedup.values():
        if x.get("url") in blocked_urls:
            continue
        x["matchedCriteria"] = evaluate_criteria(x, cfg)
        try:
            fs = datetime.fromisoformat(x["firstSeen"])
            if fs >= cutoff:
                final.append(x)
        except Exception:
            final.append(x)

    final.sort(
        key=lambda x: (x.get("firstSeen", ""), x.get("lastSeen", "")),
        reverse=True,
    )

    if len(final) < 3:
        raise SystemExit(f"Aborting overwrite: suspiciously low private count ({len(final)})")

    dispatch_whatsapp_alerts(final, had_prev_cache, cfg)

    breakdown = {}
    for x in final:
        s = (x.get("platforms") or ["Unknown"])[0]
        breakdown[s] = breakdown.get(s, 0) + 1
    summary = " | ".join(f"{k}={v}" for k, v in sorted(breakdown.items()))

    tmp_path = "listings.json.tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(
            {
                "schemaVersion": SCHEMA_VERSION,
                "generatedAt": now_iso,
                "totalUnique": len(final),
                "matchedCount": sum(1 for x in final if x.get("matchedCriteria")),
                "blockedUrls": blocked_urls,
                "firstSeenHistory": first_seen_history,
                "listings": final,
            },
            f,
            indent=2,
        )
    os.replace(tmp_path, "listings.json")

    drops_count = sum(1 for x in final if (x.get("priceDrop") or 0) >= 100)
    matches_count = sum(1 for x in final if x.get("matchedCriteria"))
    print(f"Source breakdown: {summary}")
    print(f"Total active 2005+ strict private written: {len(final)} | Criteria matches: {matches_count} | Brand new: {new_count} | Price drops: {drops_count}")


if __name__ == "__main__":
    main()