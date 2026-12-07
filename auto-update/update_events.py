#!/usr/bin/env python3
"""
Multi Fest AI - automatic event collector.

Reads sources.json, collects upcoming Andhra Pradesh college events, validates and
de-duplicates them, then writes events.json (the page loads it every 15 minutes) and,
if SUPABASE_URL / SUPABASE_SERVICE_KEY are set, upserts the same rows into the
`events` table the page already reads.

Python 3.9+, standard library only.

  python update_events.py --out ../events.json          # normal run
  python update_events.py --dry-run                     # print what it would write
  python update_events.py --selftest                    # offline tests, no network

Optional environment variables
  ANTHROPIC_API_KEY      turns on text extraction for news and social captions
  EVENT_LLM_MODEL        model id for that extraction (default claude-haiku-5-5)
  IG_USER_ID, IG_TOKEN   Instagram Graph API (business discovery) for public
                         business or creator accounts listed in sources.json
  FB_TOKEN               Facebook Graph API token for Page events
  SUPABASE_URL, SUPABASE_SERVICE_KEY   also write to Supabase
"""
import argparse, datetime as dt, hashlib, html, json, os, re, sys, time
import urllib.parse, urllib.request, urllib.error
import xml.etree.ElementTree as ET

UA = "MultiFestAI-Collector/1.0 (student events aggregator; polite, rate-limited)"
HERE = os.path.dirname(os.path.abspath(__file__))

# ---------------------------------------------------------------- geography
DISTRICTS = {
    "Alluri Sitharama Raju": (18.08, 82.67), "Anakapalli": (17.69, 83.0), "Ananthapuramu": (14.68, 77.6),
    "Annamayya": (14.05, 78.75), "Bapatla": (15.9, 80.47), "Chittoor": (13.22, 79.1), "Konaseema": (16.58, 82.01),
    "East Godavari": (17.0, 81.78), "Eluru": (16.71, 81.1), "Guntur": (16.31, 80.44), "Kakinada": (16.99, 82.25),
    "Krishna": (16.19, 81.14), "Kurnool": (15.83, 78.04), "Nandyal": (15.48, 78.48), "NTR": (16.51, 80.65),
    "Palnadu": (16.24, 80.05), "Parvathipuram Manyam": (18.78, 83.43), "Prakasam": (15.5, 80.05),
    "Nellore": (14.44, 79.99), "Sri Sathya Sai": (14.17, 77.81), "Srikakulam": (18.3, 83.9), "Tirupati": (13.63, 79.42),
    "Visakhapatnam": (17.69, 83.22), "Vizianagaram": (18.11, 83.4), "West Godavari": (16.54, 81.52),
    "YSR Kadapa": (14.47, 78.82),
}
# lower-case place keyword -> (district, city label)
PLACES = {
    "vijayawada": ("NTR", "Vijayawada"), "kanuru": ("NTR", "Kanuru"), "nandigama": ("NTR", "Nandigama"),
    "gannavaram": ("Krishna", "Gannavaram"), "machilipatnam": ("Krishna", "Machilipatnam"), "gudivada": ("Krishna", "Gudivada"),
    "guntur": ("Guntur", "Guntur"), "amaravati": ("Guntur", "Amaravati"), "amaravathi": ("Guntur", "Amaravati"),
    "mangalagiri": ("Guntur", "Mangalagiri"), "vaddeswaram": ("Guntur", "Vaddeswaram"), "vadlamudi": ("Guntur", "Vadlamudi"),
    "tenali": ("Guntur", "Tenali"), "narasaraopet": ("Palnadu", "Narasaraopet"), "narasaraopeta": ("Palnadu", "Narasaraopet"),
    "bapatla": ("Bapatla", "Bapatla"), "chirala": ("Bapatla", "Chirala"), "ongole": ("Prakasam", "Ongole"),
    "kandukur": ("Prakasam", "Kandukur"), "nellore": ("Nellore", "Nellore"), "kavali": ("Nellore", "Kavali"),
    "tirupati": ("Tirupati", "Tirupati"), "tirupathi": ("Tirupati", "Tirupati"), "tirumala": ("Tirupati", "Tirumala"),
    "sri city": ("Tirupati", "Sri City"), "srikalahasti": ("Tirupati", "Srikalahasti"), "chittoor": ("Chittoor", "Chittoor"),
    "madanapalle": ("Annamayya", "Madanapalle"), "rajampet": ("Annamayya", "Rajampet"), "kadapa": ("YSR Kadapa", "Kadapa"),
    "proddatur": ("YSR Kadapa", "Proddatur"), "kurnool": ("Kurnool", "Kurnool"), "nandyal": ("Nandyal", "Nandyal"),
    "anantapur": ("Ananthapuramu", "Ananthapuramu"), "ananthapuramu": ("Ananthapuramu", "Ananthapuramu"),
    "puttaparthi": ("Sri Sathya Sai", "Puttaparthi"), "hindupur": ("Sri Sathya Sai", "Hindupur"),
    "visakhapatnam": ("Visakhapatnam", "Visakhapatnam"), "vishakhapatnam": ("Visakhapatnam", "Visakhapatnam"),
    "vizag": ("Visakhapatnam", "Visakhapatnam"), "gambheeram": ("Visakhapatnam", "Gambheeram"),
    "rushikonda": ("Visakhapatnam", "Visakhapatnam"), "anakapalle": ("Anakapalli", "Anakapalle"),
    "vizianagaram": ("Vizianagaram", "Vizianagaram"), "srikakulam": ("Srikakulam", "Srikakulam"),
    "etcherla": ("Srikakulam", "Etcherla"), "tekkali": ("Srikakulam", "Tekkali"), "kakinada": ("Kakinada", "Kakinada"),
    "surampalem": ("Kakinada", "Surampalem"), "rajahmundry": ("East Godavari", "Rajamahendravaram"),
    "rajamahendravaram": ("East Godavari", "Rajamahendravaram"), "amalapuram": ("Konaseema", "Amalapuram"),
    "eluru": ("Eluru", "Eluru"), "bhimavaram": ("West Godavari", "Bhimavaram"),
    "tadepalligudem": ("West Godavari", "Tadepalligudem"), "narsapur": ("West Godavari", "Narsapur"),
}
AP_HINTS = ("andhra pradesh", " a.p.", ", ap ", "andhra")

def find_place(text):
    t = " " + (text or "").lower() + " "
    best = None
    for k, v in PLACES.items():
        i = t.find(k)
        if i >= 0 and (best is None or i < best[0]):
            best = (i, v)
    return best[1] if best else None

# ------------------------------------------------------------ classification
SPORT = re.compile(r"\b(tournament|championship|sports?|kabaddi|cricket|kho[- ]?kho|volleyball|basketball|football|badminton|athletics|marathon|chess|table tennis|mallakhamb)\b", re.I)
TECH = re.compile(r"\b(hackathon|tech|technical|technology|symposium|conference|workshop|summit|robotic|coding|ai|ml|engineering|innovation|tedx|conclave|startup|ideathon|datathon|science)\b", re.I)
CULT = re.compile(r"\b(cultural|culture|dance|music|utsav|utsavam|mahotsav|literary|drama|art|fest|festival|youth festival|talent|fashion|theatre)\b", re.I)
EVENTISH = re.compile(r"\b(fest|festival|utsav|mahotsav|hackathon|symposium|conference|workshop|summit|tournament|championship|competition|conclave|tedx|meet|expo|ideathon|datathon|techno|cultural)\b", re.I)
COLLEGEISH = re.compile(r"\b(college|university|institute|iit|iim|iiit|nit|campus|engineering|polytechnic|school of)\b", re.I)

def classify(text):
    if SPORT.search(text): return "sports"
    tech, cult = bool(TECH.search(text)), bool(CULT.search(text))
    if cult and not tech: return "cultural"
    if tech: return "tech"
    return "cultural" if cult else "tech"

# -------------------------------------------------------------------- http
def http_get(url, timeout=25, retries=2, headers=None, data=None):
    h = {"User-Agent": UA, "Accept": "*/*"}
    h.update(headers or {})
    err = None
    for i in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers=h, data=data)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read(6_000_000)
                cs = r.headers.get_content_charset() or "utf-8"
                return raw.decode(cs, errors="replace")
        except Exception as e:  # noqa
            err = e
            time.sleep(1.5 * (i + 1))
    raise RuntimeError(f"{type(err).__name__}: {err}")

# ----------------------------------------------------------------- parsers
def parse_ical(text):
    text = re.sub(r"\r?\n[ \t]", "", text)           # unfold
    out = []
    for blk in re.findall(r"BEGIN:VEVENT(.*?)END:VEVENT", text, re.S):
        f = {}
        for line in blk.strip().splitlines():
            if ":" not in line: continue
            k, v = line.split(":", 1)
            f[k.split(";")[0].upper()] = v.strip()
        def d(x):
            m = re.match(r"(\d{4})(\d{2})(\d{2})", x or "")
            return f"{m[1]}-{m[2]}-{m[3]}" if m else None
        start, end = d(f.get("DTSTART")), d(f.get("DTEND"))
        # all-day DTEND is exclusive
        if end and f.get("DTEND", "").isdigit() and end != start:
            end = (dt.date.fromisoformat(end) - dt.timedelta(days=1)).isoformat()
        if not start: continue
        unesc = lambda s: html.unescape(s.replace("\\,", ",").replace("\\n", " ").replace("\\;", ";"))
        out.append({"name": unesc(f.get("SUMMARY", "")), "start": start, "end": end or start,
                    "url": f.get("URL", ""), "location": unesc(f.get("LOCATION", "")),
                    "description": unesc(f.get("DESCRIPTION", ""))[:600]})
    return out

def _walk_ld(node, acc):
    if isinstance(node, list):
        for n in node: _walk_ld(n, acc)
    elif isinstance(node, dict):
        t = node.get("@type")
        ts = t if isinstance(t, list) else [t]
        if any(isinstance(x, str) and x.endswith("Event") for x in ts):
            acc.append(node)
        for v in node.values():
            if isinstance(v, (dict, list)): _walk_ld(v, acc)

def parse_jsonld(page, page_url=""):
    acc = []
    for m in re.finditer(r"<script[^>]+application/ld\+json[^>]*>(.*?)</script>", page, re.S | re.I):
        try: _walk_ld(json.loads(m.group(1).strip()), acc)
        except Exception: continue
    # some pages print the JSON-LD as plain text (e.g. rendered markdown copies)
    for m in re.finditer(r'\{"name":"[^{}]*?"startDate":"[^{}]*?\}(?:\})?', page):
        try:
            j = json.loads(m.group(0) if m.group(0).count("{") == m.group(0).count("}") else m.group(0) + "}")
            acc.append(j)
        except Exception: pass
    out = []
    for e in acc:
        loc = e.get("location") or {}
        if isinstance(loc, list): loc = loc[0] if loc else {}
        addr = loc.get("address") if isinstance(loc, dict) else ""
        loctxt = " ".join(str(x) for x in ([loc.get("name")] if isinstance(loc, dict) else [loc]) +
                          ([addr] if isinstance(addr, str) else list((addr or {}).values()))) if loc else ""
        org = e.get("organizer"); org = org.get("name") if isinstance(org, dict) else (org or "")
        s, en = str(e.get("startDate", ""))[:10], str(e.get("endDate", e.get("startDate", "")))[:10]
        if not re.match(r"\d{4}-\d{2}-\d{2}$", s): continue
        out.append({"name": html.unescape(str(e.get("name", ""))), "start": s, "end": en if re.match(r"\d{4}-\d{2}-\d{2}$", en) else s,
                    "url": e.get("url") or page_url, "location": loctxt, "organizer": str(org or ""),
                    "description": html.unescape(str(e.get("description", "")))[:600]})
    return out

def parse_feed(xml_text):
    items = []
    try: root = ET.fromstring(xml_text)
    except ET.ParseError: return items
    ns = {"a": "http://www.w3.org/2005/Atom"}
    for it in list(root.iter("item")) + list(root.iter("{http://www.w3.org/2005/Atom}entry")):
        def tx(tag):
            e = it.find(tag) if "}" not in tag else it.find(tag)
            return (e.text or "").strip() if e is not None and e.text else ""
        link = tx("link") or (it.find("a:link", ns).get("href") if it.find("a:link", ns) is not None else "")
        title = tx("title") or tx("{http://www.w3.org/2005/Atom}title")
        desc = tx("description") or tx("{http://www.w3.org/2005/Atom}summary")
        items.append({"title": html.unescape(title), "link": link, "description": html.unescape(re.sub(r"<[^>]+>", " ", desc))})
    return items

MONTHS = {m: i + 1 for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split())}
_MON = r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
_D = r"(?<!\d)(\d{1,2})(?:st|nd|rd|th)?\b"

def find_dates(text, today):
    """Return (start, end) ISO strings for the first explicit date range in text, or None.
    Handles '18-20 December', 'December 18-20', 'Dec 18 to 20', '18 Dec', 'January 10, 2027'."""
    t = re.sub(r"\s+", " ", text)
    pats = [
        (rf"{_D}\s*(?:-|–|to|and)\s*{_D}\s+{_MON}\.?(?:,?\s+(\d{{4}}))?", "d1d2m"),
        (rf"{_MON}\.?\s+{_D}\s*(?:-|–|to|and)\s*{_D}(?:,?\s+(\d{{4}}))?", "md1d2"),
        (rf"{_D}\s+{_MON}\.?(?:,?\s+(\d{{4}}))?\s*(?:-|–|to)\s*{_D}\s+{_MON}\.?(?:,?\s+(\d{{4}}))?", "d1m1d2m2"),
        (rf"{_MON}\.?\s+{_D}(?:,?\s+(\d{{4}}))?\s*(?:-|–|to)\s*{_MON}\.?\s+{_D}(?:,?\s+(\d{{4}}))?", "m1d1m2d2"),
        (rf"{_MON}\.?\s+{_D}(?:,?\s+(\d{{4}}))?", "md"),
        (rf"{_D}\s+{_MON}\.?(?:,?\s+(\d{{4}}))?", "dm"),
    ]
    def mk(d, m, y):
        y = int(y) if y else None
        d, m = int(d), MONTHS[m[:3].lower()]
        if y is None:
            y = today.year
            try:
                if dt.date(y, m, d) < today - dt.timedelta(days=30): y += 1
            except ValueError: return None
        try: return dt.date(y, m, d)
        except ValueError: return None
    for p, kind in pats:
        m = re.search(p, t, re.I)
        if not m: continue
        g = m.groups()
        if kind == "d1d2m": a, b = mk(g[0], g[2], g[3]), mk(g[1], g[2], g[3])
        elif kind == "md1d2": a, b = mk(g[1], g[0], g[3]), mk(g[2], g[0], g[3])
        elif kind == "d1m1d2m2": a, b = mk(g[0], g[1], g[2] or g[5]), mk(g[3], g[4], g[5])
        elif kind == "m1d1m2d2": a, b = mk(g[1], g[0], g[2] or g[5]), mk(g[4], g[3], g[5])
        elif kind == "md": a = b = mk(g[1], g[0], g[2])
        else: a = b = mk(g[0], g[1], g[2])
        if a and b and a <= b: return a.isoformat(), b.isoformat()
    return None

# ------------------------------------------------------------ LLM extraction
def llm_extract(text, url, today):
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key: return None
    prompt = (
        f"Today is {today.isoformat()}. From the text below, list every upcoming COLLEGE or UNIVERSITY event "
        "(fest, hackathon, symposium, conference, tournament, workshop) located in Andhra Pradesh, India. "
        "Use only facts stated in the text. Never guess a date, venue or college. If the year is missing, assume the next "
        "occurrence on or after today. Respond with ONLY a JSON array (no prose). Each item: "
        '{"name":str,"college":str,"city":str,"start":"YYYY-MM-DD","end":"YYYY-MM-DD","type":str}. '
        "Return [] if there is no such event.\n\nTEXT:\n" + text[:6000])
    body = json.dumps({"model": os.environ.get("EVENT_LLM_MODEL", "claude-haiku-5-5"), "max_tokens": 1200,
                       "messages": [{"role": "user", "content": prompt}]}).encode()
    try:
        r = http_get("https://api.anthropic.com/v1/messages", data=body, retries=1, headers={
            "content-type": "application/json", "x-api-key": key, "anthropic-version": "2023-06-01"})
        txt = "".join(b.get("text", "") for b in json.loads(r).get("content", []))
        txt = re.sub(r"^```(?:json)?|```$", "", txt.strip(), flags=re.M).strip()
        arr = json.loads(txt)
        return [dict(a, url=url) for a in arr if isinstance(a, dict)]
    except Exception as e:  # noqa
        print(f"  llm_extract failed: {e}", file=sys.stderr)
        return None

def guess_college(text):
    m = re.search(r"((?:[A-Z][\w.&’'-]*\s+){1,6}(?:College|University|Institute|Vidyalayam|Academy)(?:\s+of\s+(?:[A-Z][\w&-]*\s*){1,4})?)", text)
    if m: return re.sub(r"\s+", " ", m.group(1)).strip()
    m = re.search(r"\b(IIT|IIM|IIIT|NIT)\s+[A-Z][a-z]+(?:\s+[A-Z][a-z]+)?", text)
    return m.group(0) if m else ""

def extract_from_text(text, url, today, default_college=""):
    """LLM when available, otherwise a strict regex heuristic."""
    got = llm_extract(text, url, today)
    if got is not None:
        return got
    if not (EVENTISH.search(text) and COLLEGEISH.search(text)): return []
    d = find_dates(text, today)
    if not d: return []
    name = re.split(r"\s[-–|:]\s", text.strip())[0][:140]
    return [{"name": name, "start": d[0], "end": d[1], "url": url, "college": default_college or guess_college(text), "location": text}]

# ------------------------------------------------------------- normalising
NOT_AN_EVENT = re.compile(r"\b(convocation|admissions?|holidays?|examinations?|exams?|faculty development|fdp|orientation|value[- ]added course|internship|virtual seminar|webinar|guest lecture|placement drive|results?)\b", re.I)

def make_event(raw, src, today, verified):
    name = re.sub(r"\s+", " ", raw.get("name", "")).strip(" -–|")
    if not (4 <= len(name) <= 160) or NOT_AN_EVENT.search(name): return None
    try:
        s, e = dt.date.fromisoformat(raw["start"]), dt.date.fromisoformat(raw.get("end") or raw["start"])
    except Exception: return None
    if e < s or e < today or (e - s).days > 14 or s > today + dt.timedelta(days=400): return None
    url = raw.get("url") or src.get("url", "")
    if not str(url).startswith("https://"): url = src.get("url", "") if str(src.get("url", "")).startswith("https://") else ""
    if not url: return None
    blob = " ".join([name, raw.get("location", ""), raw.get("city", ""), raw.get("description", ""), raw.get("college", ""), raw.get("organizer", "")])
    place = find_place(raw.get("city", "")) or find_place(raw.get("location", "")) or find_place(blob) \
        or (find_place(src.get("city", "")) if src.get("city") else None)
    if not place: return None                       # cannot place it in Andhra Pradesh: skip rather than guess
    # reject events that clearly name another state
    if re.search(r"\b(telangana|hyderabad|chennai|bengaluru|bangalore|tamil nadu|karnataka|kerala)\b", raw.get("location", "") + " " + raw.get("city", ""), re.I) and not any(h in blob.lower() for h in AP_HINTS):
        return None
    college = (raw.get("college") or raw.get("organizer") or src.get("college") or "").strip()
    if not college: return None
    if not verified and not COLLEGEISH.search(college + " " + name): return None   # news/social items must clearly be about a college
    district, city = place
    lat, lng = raw.get("lat") or DISTRICTS[district][0], raw.get("lng") or DISTRICTS[district][1]
    typ = (raw.get("type") or "").strip() or {"sports": "Sports event", "cultural": "Cultural fest", "tech": "Technical event"}[classify(name + " " + raw.get("description", ""))]
    cat = classify(name + " " + typ)
    key = _norm(name) + "|" + s.isoformat()
    host = urllib.parse.urlparse(url).hostname or ""
    return {"id": hashlib.sha1(key.encode()).hexdigest()[:12], "cat": cat, "name": name, "type": typ[:60], "college": college[:120],
            "city": raw.get("city") or city, "district": district, "start": s.isoformat(), "end": e.isoformat(), "url": url,
            "src": f"{host.replace('www.', '')} · {src['name']}"[:100], "lat": round(float(lat), 4), "lng": round(float(lng), 4),
            "verified": bool(verified)}

def _norm(s): return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()

# ----------------------------------------------------------------- sources
class Skip(Exception):
    pass

def run_source(src, today, env):
    typ, out, verified = src["type"], [], bool(src.get("verified"))
    mk = lambda raw: make_event(raw, src, today, verified)
    if typ == "ical":
        out = [mk(r) for r in parse_ical(http_get(src["url"]))]
    elif typ == "jsonld_pages":
        for p in src["pages"]:
            try:
                for r in parse_jsonld(http_get(p["url"]), p["url"]):
                    r.setdefault("college", p.get("college")); r["college"] = r.get("college") or p.get("college")
                    r["city"] = p.get("city", ""); r["url"] = p.get("register_url") or r.get("url") or p["url"]
                    out.append(mk(r))
            except Exception as e: print(f"  page failed {p['url']}: {e}", file=sys.stderr)
            time.sleep(1)
    elif typ == "rss_pages":      # a feed whose items link to event pages with structured data
        for it in parse_feed(http_get(src["url"]))[: src.get("max_pages", 30)]:
            if not find_place(it["title"] + " " + it["description"]): continue
            try:
                for r in parse_jsonld(http_get(it["link"]), it["link"]):
                    r["location"] = (r.get("location", "") + " " + it["title"] + " " + it["description"]).strip()
                    out.append(mk(r))
            except Exception as e: print(f"  item failed {it['link']}: {e}", file=sys.stderr)
            time.sleep(1)
    elif typ == "news_rss":
        for it in parse_feed(http_get(src["url"]))[: src.get("max_items", 40)]:
            text = f"{it['title']}. {it['description']}"
            for r in extract_from_text(text, it["link"], today):
                r.setdefault("location", text)
                out.append(mk(r))
    elif typ == "instagram_business_discovery":
        if not (env.get("IG_USER_ID") and env.get("IG_TOKEN")): raise Skip("IG_USER_ID / IG_TOKEN not set")
        for h in src["handles"]:
            q = urllib.parse.quote(f"business_discovery.username({h}){{media.limit(12){{caption,permalink,timestamp}}}}", safe="")
            j = json.loads(http_get(f"https://graph.facebook.com/v21.0/{env['IG_USER_ID']}?fields={q}&access_token={env['IG_TOKEN']}"))
            for m in (j.get("business_discovery", {}).get("media", {}).get("data", [])):
                cap = m.get("caption") or ""
                for r in extract_from_text(cap, m.get("permalink", ""), today, src.get("handle_colleges", {}).get(h, "")):
                    r["college"] = r.get("college") or src.get("handle_colleges", {}).get(h, "")
                    r.setdefault("location", cap)
                    out.append(mk(r))
    elif typ == "facebook_events":
        if not env.get("FB_TOKEN"): raise Skip("FB_TOKEN not set")
        for pg in src["pages"]:
            j = json.loads(http_get(f"https://graph.facebook.com/v21.0/{pg['id']}/events?time_filter=upcoming&fields=name,start_time,end_time,place,id&access_token={env['FB_TOKEN']}"))
            for e in j.get("data", []):
                out.append(mk({"name": e.get("name", ""), "start": e.get("start_time", "")[:10], "end": (e.get("end_time") or e.get("start_time", ""))[:10],
                               "url": f"https://www.facebook.com/events/{e['id']}", "college": pg.get("college"),
                               "location": json.dumps(e.get("place", {}))}))
    else:
        raise RuntimeError(f"unknown source type {typ}")
    return [e for e in out if e]

# ------------------------------------------------------------------ merging
def similar(a, b):
    """Same start date and near-identical names ('SHORE fest' vs 'SHORE fest 2026')."""
    if a["start"] != b["start"]: return False
    x, y = _norm(a["name"]), _norm(b["name"])
    short = min(x, y, key=len)
    if x == y or (len(short) >= 6 and (x in y or y in x)): return True
    X, Y = {w for w in x.split() if len(w) > 2}, {w for w in y.split() if len(w) > 2}
    return bool(X and Y) and len(X & Y) / min(len(X), len(Y)) >= 0.6

def dedupe(events):
    out = []
    for e in events:
        for i, o in enumerate(out):
            if similar(e, o):
                if e["verified"] and not o["verified"]: out[i] = e     # prefer the verified record
                break
        else:
            out.append(e)
    return out

def collect(cfg, today, prev, env):
    events, status = [], []
    for src in cfg["sources"]:
        t0 = time.time()
        try:
            got = run_source(src, today, env)
            status.append({"name": src["name"], "type": src["type"], "ok": True, "count": len(got), "secs": round(time.time() - t0, 1)})
            events += got
        except Skip as e:
            status.append({"name": src["name"], "type": src["type"], "ok": False, "skipped": True, "count": 0, "error": "skipped: " + str(e)})
            continue
        except Exception as e:  # noqa
            status.append({"name": src["name"], "type": src["type"], "ok": False, "count": 0, "error": str(e)[:200]})
            print(f"[{src['name']}] FAILED: {e}", file=sys.stderr)
            # keep what this source gave us last time, so a short outage never empties the site
            events += [p for p in prev if p.get("src_name") == src["name"] and p["end"] >= today.isoformat()]
    for e in events: e.setdefault("src_name", e["src"].split(" · ", 1)[-1])
    events = dedupe(events)
    events.sort(key=lambda e: (e["start"], e["name"]))
    return events, status

def write_supabase(events, today, env):
    base, key = env["SUPABASE_URL"].rstrip("/"), env["SUPABASE_SERVICE_KEY"]
    h = {"apikey": key, "Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    rows = [{"ext_id": e["id"], "name": e["name"], "college": e["college"], "cat": e["cat"], "district": e["district"], "city": e["city"],
             "start_date": e["start"], "end_date": e["end"], "reg_url": e["url"], "source_url": e["url"], "approved": True,
             "auto": True, "verified": e["verified"], "lat": e["lat"], "lng": e["lng"]} for e in events]
    if rows:
        http_get(f"{base}/rest/v1/events?on_conflict=ext_id", data=json.dumps(rows).encode(), retries=1,
                 headers=dict(h, Prefer="resolution=merge-duplicates,return=minimal"))
    cutoff = (today - dt.timedelta(days=2)).isoformat()
    req = urllib.request.Request(f"{base}/rest/v1/events?auto=eq.true&end_date=lt.{cutoff}", headers=h, method="DELETE")
    urllib.request.urlopen(req, timeout=25).read()

# ---------------------------------------------------------------- self test
def selftest():
    today = dt.date(2026, 12, 7)
    ical = ("BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nSUMMARY:Green Hydrogen Summit 2026\r\nDTSTART;VALUE=DATE:20261217\r\n"
            "DTEND;VALUE=DATE:20261219\r\nURL:https://events.srmap.edu.in/event/green-hydrogen-summit-2026/\r\n"
            "LOCATION:SRM University-AP\\, Amaravati\r\nEND:VEVENT\r\nEND:VCALENDAR")
    ev = parse_ical(ical)
    assert ev[0]["start"] == "2026-12-17" and ev[0]["end"] == "2026-12-18", ev       # exclusive end fixed
    src = {"name": "SRM test", "college": "SRM University-AP", "city": "Amaravati", "url": "https://events.srmap.edu.in/"}
    e = make_event(ev[0], src, today, True)
    assert e and e["district"] == "Guntur" and e["verified"] and e["cat"] == "tech", e

    page = '<script type="application/ld+json">{"@context":"https://schema.org","@type":"Event","name":"SHORE fest","startDate":"2026-12-18","endDate":"2026-12-20","location":{"name":"GITAM Visakhapatnam Campus","address":{"addressLocality":"Visakhapatnam","addressRegion":"Andhra Pradesh"}}}</script>'
    j = parse_jsonld(page, "https://shore.gitam.edu/")
    assert j and j[0]["start"] == "2026-12-18", j
    e = make_event(dict(j[0], college="GITAM", city="Visakhapatnam"), {"name": "pages", "url": "https://shore.gitam.edu/"}, today, True)
    assert e and e["district"] == "Visakhapatnam" and e["end"] == "2026-12-20", e

    assert find_dates("fest will be held from 18-20 December at GITAM", today) == ("2026-12-18", "2026-12-20")
    assert find_dates("Hackathon on January 10 at IIM Visakhapatnam", today) == ("2027-01-10", "2027-01-10")
    assert find_dates("Techfest 12 Dec to 14 Dec 2026", today) == ("2026-12-12", "2026-12-14")
    assert find_dates("held on 5th March 2027", today) == ("2027-03-05", "2027-03-05")
    assert find_dates("Jan 29 – Jan 30", today) == ("2027-01-29", "2027-01-30")
    assert find_dates("from 14 January to 17 January 2027", today) == ("2027-01-14", "2027-01-17")
    assert find_dates("no dates here", today) is None

    rss = "<rss><channel><item><title>Andhra Loyola College to host intercollegiate cultural fest Feb 12-14</title><link>https://example.com/a</link><description>Vijayawada: The college fest...</description></item></channel></rss>"
    it = parse_feed(rss)[0]
    got = extract_from_text(it["title"] + ". " + it["description"], it["link"], today)
    assert got and got[0]["start"] == "2027-02-12", got
    e = make_event(dict(got[0], location=it["title"] + it["description"], college="Andhra Loyola College"), {"name": "news", "url": it["link"]}, today, False)
    assert e and e["district"] == "NTR" and not e["verified"], e

    # rejections: past event, no AP location, over 14 days long
    assert make_event({"name": "Old fest at Guntur college", "start": "2026-11-01", "end": "2026-11-02", "url": "https://x.org", "college": "X College", "location": "Guntur"}, src, today, True) is None
    assert make_event({"name": "Mumbai college fest", "start": "2027-01-10", "end": "2027-01-11", "url": "https://x.org", "college": "Mumbai College", "location": "Mumbai"}, {"name": "n", "url": "https://x.org"}, today, True) is None
    assert make_event({"name": "Long certificate course", "start": "2027-01-10", "end": "2027-03-27", "url": "https://x.org", "college": "VIT-AP University", "location": "Amaravati"}, src, today, True) is None
    # dedupe prefers verified
    a = {"name": "Test Fest", "start": "2027-01-10", "verified": False}; b = {"name": "TEST  fest", "start": "2027-01-10", "verified": True}
    assert dedupe([a, b]) == [b]
    assert len(dedupe([{"name": "SHORE fest", "start": "2026-12-18", "verified": True}, {"name": "SHORE fest 2026", "start": "2026-12-18", "verified": True}])) == 1
    assert len(dedupe([{"name": "SHORE fest", "start": "2026-12-18", "verified": True}, {"name": "SHORE fest", "start": "2026-12-19", "verified": True}])) == 2
    assert make_event({"name": "6th Convocation of SRM University-AP", "start": "2026-12-08", "end": "2026-12-08", "url": "https://x.org", "location": "Amaravati"}, src, today, True) is None
    assert guess_college("Andhra Loyola College to host intercollegiate cultural fest") == "Andhra Loyola College"
    print("selftest: all checks passed")

# --------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sources", default=os.path.join(HERE, "sources.json"))
    ap.add_argument("--out", default=os.path.join(HERE, "..", "events.json"))
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--today")
    a = ap.parse_args()
    if a.selftest: return selftest()
    today = dt.date.fromisoformat(a.today) if a.today else dt.datetime.now(dt.timezone(dt.timedelta(hours=5, minutes=30))).date()
    cfg = json.load(open(a.sources, encoding="utf-8"))
    prev = []
    try: prev = json.load(open(a.out, encoding="utf-8")).get("events", [])
    except Exception: pass
    events, status = collect(cfg, today, prev, os.environ)
    out = {"generated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "count": len(events), "sources": status, "events": events}
    live = [s for s in status if not s.get("skipped")]
    print(f"{len(events)} events from {sum(s['ok'] for s in live)}/{len(live)} active sources")
    for s in status: print(f"  {'skip' if s.get('skipped') else 'ok ' if s['ok'] else 'ERR'} {s['name']}: {s['count']} {s.get('error', '')}")
    if a.dry_run: print(json.dumps(out, indent=1, ensure_ascii=False)[:3000]); return
    if live and not any(s["ok"] for s in live) and prev:
        print("every source failed; keeping the previous events.json", file=sys.stderr); sys.exit(1)
    with open(a.out, "w", encoding="utf-8") as f: json.dump(out, f, ensure_ascii=False, indent=1)
    if os.environ.get("SUPABASE_URL") and os.environ.get("SUPABASE_SERVICE_KEY"):
        try: write_supabase(events, today, os.environ); print("supabase: upserted", len(events))
        except Exception as e: print(f"supabase write failed: {e}", file=sys.stderr)

if __name__ == "__main__":
    main()
