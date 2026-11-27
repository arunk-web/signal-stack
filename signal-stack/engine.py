"""
Signal Stack engine.

Pipeline: research -> adaptive interview -> source discovery -> approval ->
polite crawl -> analysis & ranking -> Monday brief -> monthly audit.

Rules this module follows:
- Only public pages that robots.txt allows are fetched; rate limit is 1 request / 2 s per host.
- Nothing is invented. If a source returns nothing, the brief says so.

- Facts (from web pages / documents) are kept separate from interpretation (rule-based analysis).
"""
import csv
import datetime as dt
import hashlib
import io
import json

import os
import re
import sqlite3
import threading

import time
import urllib.parse
import urllib.robotparser

import xml.etree.ElementTree as ET
from collections import Counter
from email.utils import parsedate_to_datetime

import requests
from bs4 import BeautifulSoup

BASE = os.path.dirname(os.path.abspath(__file__))

DB_PATH = os.path.join(BASE, "signal_stack.db")
UA = "SignalStackBot/1.0 (public-source intelligence tool; respects robots.txt; contact: replace-with-your-email@example.com)"
TIMEOUT = 15
MIN_DELAY = 2.0          
MAX_ITEMS = 40           

CATEGORIES = ["customers", "competitors", "market", "internal"]
DEFAULT_SETTINGS = {"brief_day": "Monday", "brief_time": "09:00", "timezone": "Asia/Kolkata", "monitor_hours": 24}

RELIABILITY = {"news.google.com": 0.7, "hn.algolia.com": 0.6, "www.reddit.com": 0.5, "reddit.com": 0.5}

_db_lock = threading.Lock()
_last_hit, _robots = {}, {}
STOP = set("""the and for with that this from your you are our was were have has will can not but all any

its into more about their they them who what when where which while also just than then there here over

under out very make made each other some such only been being would could should onto upon""".split())

SCHEMA = """
CREATE TABLE IF NOT EXISTS companies(
  id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, url TEXT,
  profile TEXT DEFAULT '{}', interview TEXT DEFAULT '{}', settings TEXT DEFAULT '{}', created_at TEXT);
CREATE TABLE IF NOT EXISTS sources(
  id INTEGER PRIMARY KEY AUTOINCREMENT, company_id INTEGER, category TEXT, name TEXT, url TEXT,

  kind TEXT, reason TEXT, approved INTEGER DEFAULT 0, active INTEGER DEFAULT 1,

  reliability REAL DEFAULT 0.5, relevance_hint TEXT DEFAULT '', last_checked TEXT,
  last_status TEXT, failures INTEGER DEFAULT 0, UNIQUE(company_id, url));
CREATE TABLE IF NOT EXISTS records(
  id INTEGER PRIMARY KEY AUTOINCREMENT, company_id INTEGER, source_id INTEGER, category TEXT,

  title TEXT, url TEXT, snippet TEXT, published_at TEXT, discovered_at TEXT, content_hash TEXT,
  relevance REAL, impact REAL, urgency REAL, credibility REAL, recency REAL, novelty REAL, score REAL,
  classification TEXT, verification TEXT, why_it_matters TEXT, interpretation TEXT, action TEXT,

  UNIQUE(company_id, content_hash));
CREATE TABLE IF NOT EXISTS briefs(id INTEGER PRIMARY KEY AUTOINCREMENT, company_id INTEGER, created_at TEXT, content TEXT);
CREATE TABLE IF NOT EXISTS runs(id INTEGER PRIMARY KEY AUTOINCREMENT, company_id INTEGER, job TEXT,
  status TEXT, started_at TEXT, finished_at TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS changes(id INTEGER PRIMARY KEY AUTOINCREMENT, company_id INTEGER, created_at TEXT, change TEXT);
"""



def db():
    c = sqlite3.connect(DB_PATH, check_same_thread=False)
    c.row_factory = sqlite3.Row
    return c


def init_db():
    with _db_lock:
        c = db()

        c.executescript(SCHEMA)
        c.commit()\

        c.close()


def query(sql, args=()):
    with _db_lock:

        c = db()
        try:

            return [dict(r) for r in c.execute(sql, args).fetchall()]
        finally:
            c.close()


def execute(sql, args=()):
    with _db_lock:
        c = db()

        try:
            cur = c.execute(sql, args)
            c.commit()

            return cur.lastrowid
        finally:
            c.close()


def now_iso():
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def get_company(cid):
    rows = query("SELECT * FROM companies WHERE id=?", (cid,))
    if not rows:
        raise KeyError(f"company {cid} not found")
    
    co = rows[0]
    for k in ("profile", "interview", "settings"):

        co[k] = json.loads(co[k] or "{}")
    return co


def save_json(cid, column, value):
    execute(f"UPDATE companies SET {column}=? WHERE id=?", (json.dumps(value), cid))


def mark_setting(cid, key, value):
    s = get_company(cid)["settings"]
    s[key] = value
    save_json(cid, "settings", s)


def log_change(cid, text):
    execute("INSERT INTO changes(company_id,created_at,change) VALUES(?,?,?)", (cid, now_iso(), text))


def start_run(cid, job):
    return execute("INSERT INTO runs(company_id,job,status,started_at) VALUES(?,?,?,?)", (cid, job, "running", now_iso()))


def finish_run(rid, status, summary, detail=None):
    payload = {"summary": summary, **(detail or {})}
    execute("UPDATE runs SET status=?, finished_at=?, detail=? WHERE id=?",
            (status, now_iso(), json.dumps(payload, default=str), rid))


def logged(job):
    """Every scheduled or manual job writes a run row, so failures are visible in the dashboard."""
    def deco(fn):
        def wrapper(cid, *args, **kwargs):
            rid = start_run(cid, job)
            try:
                res = fn(cid, *args, **kwargs)

                if isinstance(res, dict):
                    finish_run(rid, res.get("status", "ok"), res.get("summary", ""), res)
                else:
                    finish_run(rid, "ok", str(res)[:300])

                return res
            except Exception as e:
                finish_run(rid, "failed", str(e)[:300])
                raise
        wrapper.__name__ = fn.__name__
        return wrapper
    return deco



def _robots_ok(url):
    p = urllib.parse.urlparse(url)

    base = f"{p.scheme}://{p.netloc}"
    if base not in _robots:
        rp = urllib.robotparser.RobotFileParser()

        try:
            r = requests.get(base + "/robots.txt", headers={"User-Agent": UA}, timeout=TIMEOUT)
            if r.status_code == 200:
                rp.parse(r.text.splitlines())
            elif r.status_code in (401, 403):
                rp.disallow_all = True
            else:

                rp.parse([])
        except requests.RequestException:
            rp.parse([])
        _robots[base] = rp
    return _robots[base].can_fetch(UA, url)


def polite_get(url, timeout=TIMEOUT):
    if not _robots_ok(url):
        raise PermissionError("blocked by robots.txt (source not crawled)")
    host = urllib.parse.urlparse(url).netloc

    wait = MIN_DELAY - (time.time() - _last_hit.get(host, 0))
    if wait > 0:
        time.sleep(wait)

    _last_hit[host] = time.time()
    r = requests.get(url, headers={"User-Agent": UA,
                                   "Accept": "application/rss+xml, application/atom+xml, application/json, text/html;q=0.9, */*;q=0.5"},
                     timeout=timeout)
    r.raise_for_status()
    return r



INDUSTRY_HINTS = {
    "education": ["student", "university", "college", "course", "learning", "campus", "career", "internship", "education", "school"],
    "events": ["event", "webinar", "conference", "summit", "meetup", "networking", "community", "workshop"],
    "saas": ["software", "platform", "api", "dashboard", "integration", "saas", "subscription", "workflow"],

    "ecommerce": ["shop", "cart", "checkout", "products", "delivery", "order", "store", "buy"],

    "fintech": ["payments", "loan", "bank", "wallet", "investment", "insurance", "credit", "fintech"],
    "healthcare": ["patient", "clinic", "doctor", "health", "hospital", "medicine", "wellness"],
}


def detect_industries(text):
    t = text.lower()
    scores = {k: sum(t.count(w) for w in ws) for k, ws in INDUSTRY_HINTS.items()}

    ranked = [k for k, v in sorted(scores.items(), key=lambda x: -x[1]) if v >= 3]
    return ranked[:2] or ["general"]


def _page_facts(soup):
    title = soup.title.get_text(strip=True) if soup.title else ""
    m = soup.find("meta", attrs={"name": "description"})

    desc = (m.get("content") or "").strip() if m else ""
    heads = [h.get_text(" ", strip=True) for h in soup.find_all(["h1", "h2"])][:12]
    return title, desc, heads


def build_keywords(p):
    text = " ".join([
        p.get("verified_facts", {}).get("page_text_sample", ""),
        " ".join(p.get("answers", {}).values()),
        " ".join(u["text"] for u in p.get("context_updates", [])),
    ])
    words = [w for w in re.findall(r"[a-z]{4,}", text.lower()) if w not in STOP]
    return [w for w, _ in Counter(words).most_common(30)]


def research_company(name, url):
    """Reads the homepage and up to 4 linked product/pricing/about pages. Facts only; nothing guessed here."""
    url = url if url.startswith("http") else "https://" + url

    soup = BeautifulSoup(polite_get(url).text, "html.parser")
    for s in soup(["script", "style", "noscript"]):

        s.decompose()
    title, desc, heads = _page_facts(soup)
    text = soup.get_text(" ", strip=True)
    base = urllib.parse.urlparse(url).netloc
    wanted = ("pric", "product", "feature", "about", "solution", "customer", "course", "service", "program")
    links = []
    for a in soup.select("a[href]"):


        href = urllib.parse.urljoin(url, a["href"]).split("#")[0]
        label = (a.get_text(" ", strip=True) + " " + href).lower()
        if urllib.parse.urlparse(href).netloc == base and any(w in label for w in wanted) and href not in links:
            links.append(href)
    linked = []
    for l in links[:4]:
        try:
            s = BeautifulSoup(polite_get(l).text, "html.parser")
            t, _, h = _page_facts(s)
            linked.append({"url": l, "title": t, "headings": h[:6]})
        except Exception as e:

            linked.append({"url": l, "error": str(e)[:120]})
    inds = detect_industries(text + " " + title + " " + desc)
    profile = {
        "verified_facts": {
            "company_name": name, "website": url, "page_title": title, "meta_description": desc,
            "main_headings": heads, "linked_pages": linked, "page_text_sample": text[:4000],

            "fetched_at": now_iso(),
            "note": "Taken directly from public web pages. Facts only, not independently verified.",
        },
        "assumptions": {

            "industries": inds, "customer_segments": [], "revenue_model": "",
            "note": "Inferred by keyword matching on the website. Confirm or correct in the interview.",
        },
        "answers": {}, "competitors": [], "competitor_profiles": [], "context_updates": [],
    }
    profile["keywords"] = build_keywords(profile)
    return profile



QUESTIONS = [
    ("revenue", "What are {name}'s main business lines or revenue streams today, and which one brings in the most money?{hint}"),
    ("segments", "Which customer segment is most valuable to {name} right now, and what do those customers have in common?"),
    ("problems", "What problems do customers still struggle with or complain about, even after using {name}?"),
    ("why_choose", "Why do customers pick {name} over alternatives? Name the one or two reasons that come up most."),
    ("competitors", "Who do customers compare you with? List competitors, substitutes or manual workarounds, separated by commas."),
    ("market_changes", "What changes in your industry or market have you noticed in the last 6 to 12 months?"),
    ("material_risks", "Which external developments (regulation, pricing changes, platform rules, new technology) could materially affect {name}?"),
    ("growth", "What are {name}'s growth priorities for the next 6 to 12 months?"),
    ("internal", "What internal information should shape decisions: sales calls, CRM notes, support tickets, lost-deal reasons? You can skip this if confidential."),
    ("decisions", "What decisions should this intelligence system help you make each week?"),
]


def ensure_interview(co):
    iv = co["interview"]
    if not iv.get("items"):
        kws = co["profile"].get("keywords", [])[:3]
        hint = f" (your website mentions: {', '.join(kws)})" if kws else ""
        iv = {"done": False, "items": [
            {"key": k, "question": q.format(name=co["name"], hint=hint), "answer": None, "skipped": False, "followup": False}
            for k, q in QUESTIONS]}
        save_json(co["id"], "interview", iv)
    return iv


def interview_view(cid):
    return ensure_interview(get_company(cid))


def next_question(cid):
    iv = ensure_interview(get_company(cid))
    for i, it in enumerate(iv["items"]):
        if it["answer"] is None and not it["skipped"]:
            return {"index": i, "key": it["key"], "question": it["question"], "followup": it["followup"],
                    "core_total": sum(1 for x in iv["items"] if not x["followup"])}
    return {"done": True, "message": "Interview complete. Profile updated."}


def answer_question(cid, idx, text, skip=False, edit=False):
    co = get_company(cid)
    iv = ensure_interview(co)
    it = iv["items"][idx]
    if skip:
        it["skipped"], it["answer"] = True, ""
    else:
        it["answer"], it["skipped"] = text.strip(), False
        short = len(text.split()) < 8
        already = any(x["key"] == it["key"] + "_fu" for x in iv["items"])
        if short and not edit and not it["followup"] and not already:
            iv["items"].insert(idx + 1, {
                "key": it["key"] + "_fu",
                "question": f'You said: "{text.strip()[:80]}". Can you give one concrete example or number that shows this?',
                "answer": None, "skipped": False, "followup": True})
    save_json(cid, "interview", iv)
    sync_profile_from_interview(cid)
    return next_question(cid)


def extract_names(text, company):
    skip = {company.lower(), "we", "our", "the", "customers", "students", "others", "also", "and",
            "many", "some", "they", "their", "main", "top", "people", "companies", "etc"}
    found = []
    for m in re.findall(r"[A-Z][A-Za-z0-9&.+-]{1,}(?:\s[A-Z][A-Za-z0-9&.+-]+)*", text):
        n = m.strip(" .")
        if n.lower() not in skip and n not in found and len(n) > 2:
            found.append(n)
    return found


def sync_profile_from_interview(cid):
    co = get_company(cid)
    p, iv = co["profile"], co["interview"]
    answers = {it["key"]: it["answer"] for it in iv.get("items", []) if it["answer"]}
    p["answers"] = answers
    if "competitors" in answers:
        p["competitors"] = extract_names(answers["competitors"], co["name"])[:10]
    if "segments" in answers:
        p["assumptions"]["customer_segments"] = [answers["segments"]]
    p["assumptions"]["revenue_model"] = answers.get("revenue", p["assumptions"].get("revenue_model", ""))
    p["keywords"] = build_keywords(p)
    save_json(cid, "profile", p)


# ---------------------------------------------------------------- source discovery
def reddit_url(q):
    return f"https://www.reddit.com/search.rss?q={urllib.parse.quote(q)}&sort=new"


def hn_url(q):
    return f"https://hn.algolia.com/api/v1/search_by_date?query={urllib.parse.quote(q)}&tags=story"


def gnews_url(q):
    return f"https://news.google.com/rss/search?q={urllib.parse.quote(q)}&hl=en-IN&gl=IN&ceid=IN:en"


# Industry packs are only search-term templates. Competitors are NEVER hard-coded here:
# they come from the founder's interview answers.
PACKS = {
    "education": {
        "customers": ["students career advice", "college placement help", "internship struggles"],
        "market": ["higher education policy India", "edtech regulation India", "university admission rules India"],
        "competitors": ["online learning platform launch", "career platform alternatives"],
    },
    "events": {
        "customers": ["networking events recommendations", "webinar platform problems"],
        "market": ["virtual events industry news", "conference industry trends"],
        "competitors": ["event platform pricing", "virtual networking app launch"],
    },
    "saas": {
        "customers": ["software alternatives frustrated", "saas tool complaints"],
        "market": ["saas pricing changes", "software regulation news"],
        "competitors": ["saas competitor launch", "software tool pricing change"],
    },
    "ecommerce": {
        "customers": ["online shopping complaints", "delivery problems online store"],
        "market": ["ecommerce policy India", "online retail trends India"],
        "competitors": ["ecommerce platform launch", "marketplace fee changes"],
    },
    "fintech": {
        "customers": ["payment app problems", "loan app complaints"],
        "market": ["fintech regulation India", "RBI digital payments rules"],
        "competitors": ["fintech app launch", "payments company partnership"],
    },
    "healthcare": {
        "customers": ["clinic appointment problems", "telehealth complaints"],
        "market": ["healthcare policy India", "digital health regulation"],
        "competitors": ["telehealth platform launch", "health app pricing"],
    },
    "general": {
        "customers": ["{name} alternatives", "{name} problems"],
        "market": ["{name} industry news"],
        "competitors": ["{name} competitors"],
    },
}


def propose_sources(co):
    name, p = co["name"], co["profile"]
    inds = p.get("assumptions", {}).get("industries") or ["general"]
    out = []
    for ind in inds:
        pack = PACKS.get(ind, PACKS["general"])
        for term in pack["customers"]:
            term = term.format(name=name)
            out.append(dict(category="customers", name=f"Reddit: {term}", url=reddit_url(term), kind="feed", hint=term,
                            
                            reason=f"Public posts where people describe problems related to '{term}'. Gives real customer language, complaints and unmet needs in {name}'s space."))
            out.append(dict(category="customers", name=f"Hacker News: {term}", url=hn_url(term), kind="hn", hint=term,
                            
                            reason=f"Discussion around '{term}' on Hacker News. Useful for expectation and alternative-tool signals."))
        for term in pack["market"]:

            term = term.format(name=name)
            out.append(dict(category="market", name=f"News: {term}", url=gnews_url(term), kind="feed", hint=term,
                            
                            reason=f"Tracks coverage of '{term}' that could change demand, compliance or go-to-market timing for {name}."))
    comps = p.get("competitors", [])[:8]
    for c in comps:
        out.append(dict(category="competitors", name=f"News: {c} launches and pricing", url=gnews_url(f"{c} launch pricing partnership"),
                        kind="feed", hint=c,

                        reason=f"Founder named {c} as a competitor or substitute. Tracks its launches, pricing and partnerships that could affect {name}."))
        out.append(dict(category="competitors", name=f"Reddit: {c} user complaints", url=reddit_url(c), kind="feed", hint=c,
                        
                        reason=f"What users say about {c}. Complaints here show gaps {name} could position against."))
    if not comps:
        for ind in inds:
            for term in PACKS.get(ind, PACKS["general"])["competitors"]:
                term = term.format(name=name)
                out.append(dict(category="competitors", name=f"Competitor scan: {term}", url=gnews_url(term), kind="feed", hint=term,
                                reason="Proposed from the industry pack because no competitors were named yet. Approve only if results show real competitors."))
    return out


def add_source(cid, s, approved=0):
    host = urllib.parse.urlparse(s["url"]).netloc

    rel = s.get("reliability", RELIABILITY.get(host, 0.5))
    try:
        return execute(
            "INSERT INTO sources(company_id,category,name,url,kind,reason,approved,active,reliability,relevance_hint) VALUES(?,?,?,?,?,?,?,1,?,?)",
            (cid, s["category"], s["name"], s["url"], s.get("kind", "feed"), s["reason"], approved, rel, s.get("hint", "")))
    
    except sqlite3.IntegrityError:
        return None 


def discover_sources(cid):
    co = get_company(cid)
    p = co["profile"]


    p["competitor_profiles"] = [
        {"name": c, "why_it_matters": f"Named by the founder as a competitor or substitute. Monitored for launches, pricing, partnerships and user complaints."}
        for c in p.get("competitors", [])[:10]]
    
    save_json(cid, "profile", p)
    return sum(1 for s in propose_sources(co) if add_source(cid, s))


# ---------------------------------------------------------------- fetching items
def parse_date(s):
    if not s:
        return None
    try:
        d = parsedate_to_datetime(s)
    except Exception:


        try:
            d = dt.datetime.fromisoformat(str(s).replace("Z", "+00:00"))
        except Exception:
            return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=dt.timezone.utc)
    return d


def _child(el, *names):
    for ch in el:
        if ch.tag.split("}")[-1] in names:
            return ch
    return None


def _text(s):
    return BeautifulSoup(s or "", "html.parser").get_text(" ", strip=True)[:400]


def fetch_items(src):
    r = polite_get(src["url"])
    items = []
    if src["kind"] == "hn":


        for h in r.json().get("hits", []):
            title = h.get("title") or h.get("story_title") or ""
            link = h.get("url") or f"https://news.ycombinator.com/item?id={h.get('objectID')}"
            items.append({"title": title, "url": link, "snippet": "", "published": h.get("created_at")})
    else:  # RSS or Atom (Google News RSS, Reddit search RSS are Atom)
        root = ET.fromstring(r.content)
        for el in root.iter():
            if el.tag.split("}")[-1] not in ("item", "entry"):


                continue
            t, l = _child(el, "title"), _child(el, "link")
            link = ((l.get("href") or l.text or "") if l is not None else "").strip()
            d = _child(el, "pubDate", "published", "updated")


            s = _child(el, "description", "summary", "content")
            items.append({
                "title": ((t.text or "") if t is not None else "").strip(),
                "url": link,


                "snippet": _text(s.text if s is not None else ""),
                "published": ((d.text or "") if d is not None else "").strip() or None,
            })
    return [i for i in items if i["title"] and i["url"]]


# ---------------------------------------------------------------- analysis engine
POS = ["launch", "partner", "raises", "funding", "expands", "new feature", "looking for", "need", "wish",
       "demand", "growth", "free trial", "integration", "hiring"]

NEG = ["ban", "lawsuit", "outage", "layoff", "shuts", "shutdown", "complaint", "scam", "fraud", "penalty",
       "fine", "price hike", "cancel", "delay", "problem", "struggle", "frustrat", "unhappy"]


IMPACT = ["pricing", "price", "regulat", "policy", "funding", "acquisition", "acquire", "launch", "partnership",
          "ban", "law", "tax", "fee", "subsidy", "deadline", "rules"]
URGENT = ["today", "this week", "deadline", "effective", "breaking", "announced", "from next", "starts", "immediately", "ends"]
INTERP = {

    "customers": 'AI interpretation: customers are discussing "{topic}". If this repeats, it points to an unmet need {name} could address. Treat it as a hypothesis until confirmed in conversations.',
    "competitors": "AI interpretation: a competitor-related development. Check whether it changes {name}'s pricing, positioning or feature gaps.",
    "market": "AI interpretation: a market or policy development. Assess whether it changes demand, compliance or timing for {name}.",
    "internal": "AI interpretation: a pattern in internal records. Confirm with sales or support data before acting on it.",
}
ACTIONS = {
    "opportunity": "Validate this need with 3 to 5 customer conversations before changing the roadmap.",

    "threat": "Compare against your current pricing and feature pages this week and record any gap.",
    "neutral": "No action yet. Keep monitoring.",

    "internal": "Review this pattern in the next sales or support review.",
}
OWNER = {"customers": "Founder / Product", "competitors": "Marketing / Sales", "market": "Founder / Leadership",
         "internal": "Sales / Support lead"}


def analyse_item(co, src, item, keywords):
    text = f"{item['title']} {item.get('snippet', '')}". lower()
    cat = src["category"]

    matched = [k for k in keywords if k in text]
    rel = min(1.0, len(matched) / 3)
    imp_hits = [w for w in IMPACT if w in text]

    impact = min(1.0, len(imp_hits) / 2)
    urg_hits = [w for w in URGENT if w in text]

    urgency = min(1.0, float(len(urg_hits)))
    pos = [w for w in POS if w in text]
    neg = [w for w in NEG if w in text]

    if cat == "internal":

        cls = "internal"
    elif cat == "customers":
        cls = "opportunity" if (pos or neg) else "neutral"        

    elif cat == "competitors":
        cls = "threat" if (pos and not neg) else ("opportunity" if neg else "neutral")  

    else:


        cls = "threat" if (neg and len(neg) >= len(pos)) else ("opportunity" if pos else "neutral")

    d = parse_date(item.get("published"))
    age = (dt.datetime.now(dt.timezone.utc) - d).days if d else None

    recency = 0.5 if age is None else max(0.0, 1 - age / 30)
    cred = src["reliability"]

    novelty = 1.0  
    score = round(0.30 * rel + 0.20 * impact + 0.15 * urgency + 0.10 * cred + 0.15 * recency + 0.10 * novelty, 3)


    verification = "source_reported" if (item.get("url", "").startswith("http") and d) else "unverified"
    if cat == "internal":

        verification = "internal_data"
    why = (f"Matches profile terms: {', '.join(matched)}." if matched else "Weak match with the company profile (low relevance).")
    if imp_hits:


        why += f" Impact signals: {', '.join(imp_hits)}."
    interp = INTERP[cat].format(name=co["name"], topic=", ".join(matched) or "general themes")
    return {"relevance": rel, "impact": impact, "urgency": urgency, "credibility": cred, "recency": recency,

            
            "novelty": novelty, "score": score, "classification": cls, "verification": verification,
            "why_it_matters": why, "interpretation": interp,
            "action": ACTIONS["internal" if cat == "internal" else cls]}



def save_item(co, src, item, keywords):
    h = hashlib.sha1((item["url"] + "|" + item["title"]).encode()).hexdigest()
    if query("SELECT id FROM records WHERE company_id=? AND content_hash=?", (co["id"], h)):
        return False
    
    row = {"company_id": co["id"], "source_id": src["id"], "category": src["category"],
           "title": item["title"][:300], "url": item["url"], "snippet": item.get("snippet", "")[:400],


           "published_at": item.get("published") or "", "discovered_at": now_iso(), "content_hash": h,
           **analyse_item(co, src, item, keywords)}
    execute(f"INSERT INTO records({','.join(row)}) VALUES({','.join('?' * len(row))})", tuple(row.values()))
    return True


@logged("crawl")
def crawl(cid):
    co = get_company(cid)
    srcs = query("SELECT * FROM sources WHERE company_id=? AND approved=1 AND active=1 AND kind!='upload'", (cid,))
    if not srcs:


        return {"status": "failed", "summary": "No approved sources. Approve sources in Source Manager first.", "new_records": 0, "problems": []}
    kws = co["profile"].get("keywords", [])

    new, problems = 0, []
    for s in srcs:

        try:
            items = fetch_items(s)[:MAX_ITEMS]
        except Exception as e:
            msg = str(e)[:200]
            problems.append(f"{s['name']}: {msg}")


            execute("UPDATE sources SET last_checked=?, last_status=?, failures=failures+1 WHERE id=?",
                    (now_iso(), "error: " + msg, s["id"]))
            continue

        execute("UPDATE sources SET last_checked=?, last_status='ok', failures=0 WHERE id=?", (now_iso(), s["id"]))
        for it in items:
            if save_item(co, s, it, kws):

                new += 1
    status = "ok" if not problems else ("partial" if (new or len(problems) < len(srcs)) else "failed")
    mark_setting(cid, "last_crawl_at", now_iso())

    return {"status": status, "summary": f"{new} new records from {len(srcs)} sources; {len(problems)} source errors",
            "new_records": new, "problems": problems}



@logged("upload")
def ingest_upload(cid, filename, data):
    co = get_company(cid)
    low = filename.lower()

    if low.endswith(".csv"):
        rows = list(csv.DictReader(io.StringIO(data.decode("utf-8", "ignore"))))
        chunks = [" | ".join(f"{k}: {v}" for k, v in r.items() if v) for r in rows]
    elif low.endswith((".xlsx", ".xlsm")):

        from openpyxl import load_workbook
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)

        chunks = []
        for ws in wb.worksheets:
            rows = list(ws.iter_rows(values_only=True))
            if not rows:

                continue
            header = [str(h or "") for h in rows[0]]
            for r in rows[1:]:

                chunks.append(" | ".join(f"{h}: {v}" for h, v in zip(header, r) if v not in (None, "")))
    elif low.endswith(".pdf"):
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(data))


        chunks = [(p.extract_text() or "").strip() for p in reader.pages]
    else:
        chunks = [c.strip() for c in data.decode("utf-8", "ignore").split("\n\n") if c.strip()]
    chunks = [c for c in chunks if c]
    if not chunks:
        return {"status": "failed", "summary": "No readable text found in the file.", "new_records": 0}

    
    sid = add_source(cid, {"category": "internal", "name": f"Upload: {filename}", "url": f"upload://{filename}-{now_iso()}",
                           "kind": "upload", "reliability": 0.9, "hint": "internal",
                           "reason": "Internal business data uploaded by the founder. Used for objections, lost-deal reasons and product requests."},
                     approved=1)
    src = query("SELECT * FROM sources WHERE id=?", (sid,))[0]

    kws = co["profile"].get("keywords", [])
    new = 0
    for i, ch in enumerate(chunks[:500]):
        item = {"title": ch[:90], "url": f"{src['url']}#row-{i + 1}", "snippet": ch[:400], "published": None}
        if save_item(co, src, item, kws):
            new += 1
    return {"status": "ok", "summary": f"{new} internal records from {filename}", "new_records": new}


# ---------------------------------------------------------------- Monday brief
def _priority(r):
    return "High" if r["score"] >= 0.6 else ("Medium" if r["score"] >= 0.35 else "Low")


def _clean(s, n=140):

    return str(s or "").replace("|", "/").replace("\n", " ")[:n]


def _lines(recs, empty):
    if not recs:
        return [empty]
    out = []
    for r in recs[:6]:
        out.append(f"- **{r['title']}** ({r['classification']}, relevance {r['relevance']:.2f}, urgency {r['urgency']:.2f})")
        out.append(f"  - Why it matters: {r['why_it_matters']}")
        out.append(f"  - {r['interpretation']}")

        out.append(f"  - Evidence: [{r['source_name']}]({r['url']}) | Verification: {r['verification']}")
    return out


OBJECTIONS = {
    "Price / cost": ["expensive", "costly", "price", "budget"],
    "Missing feature": ["missing", "doesn't have", "does not have", "not support", "no support"],
    "Integration gap": ["integrat", "sync", "api"],
    "Competitor mention": ["competitor", "alternative", "switched", "went with"],
    "Timing / not now": ["later", "next quarter", "not now", "postpone"],
}


def _internal_lines(recs):
    if not recs:
        return ["No internal records uploaded yet. Upload a CSV, Excel, PDF or text file in Runs & Settings to enable this section."]
    lines = []
    for theme, words in OBJECTIONS.items():
        hits = [r for r in recs if any(w in (r["title"] + " " + r["snippet"]).lower() for w in words)]
        if hits:
            lines.append(f"- **{theme}:** mentioned in {len(hits)} record(s). Example evidence: [{_clean(hits[0]['title'], 60)}]({hits[0]['url']})")
    return lines or ["Internal records were uploaded but no recurring objection themes were detected. Review them manually."]


def render_brief(co, recs):
    name = co["name"]
    by = {c: [r for r in recs if r["category"] == c] for c in CATEGORIES}
    L = [f"# Monday Morning Intelligence Brief: {name}",
         f"Generated {now_iso()} | Window: last 7 days | Records analysed: {len(recs)}", "",
         "*Verified = taken from the linked source, which has a publication date. Interpretation = rule-based analysis of that evidence, not established fact.*", "",
         "## 1. Executive Summary"]
    if not recs:
        L.append("No intelligence records exist for the last 7 days. Approve sources and run a crawl. No developments have been created to fill this report.")
    else:
        for i, r in enumerate(recs[:5], 1):
            L.append(f"{i}. **{r['title']}** ({r['category']}, {r['classification']}, score {r['score']}). {r['why_it_matters']} [Evidence]({r['url']})")
    L += ["", "## 2. Customer Signals"] + _lines(by["customers"], "No customer-discussion records this week.")
    L += ["", "## 3. Competitor Intelligence"] + _lines(by["competitors"], "No competitor developments detected this week.")
    L += ["", "## 4. Market Intelligence"] + _lines(by["market"], "No material market or regulatory developments detected this week.")
    L += ["", "## 5. Internal Business Intelligence"] + _internal_lines(by["internal"])
    opp = [r for r in recs if r["classification"] == "opportunity"][:3]
    L += ["", "## 6. Opportunities Identified"]
    if opp:
        for r in opp:
            L.append(f"- **{r['title']}** | Impact {r['impact']:.2f} | Priority: {_priority(r)} | Next step: {r['action']} [Evidence]({r['url']})")
        if len(opp) < 3:
            L.append(f"Only {len(opp)} opportunity record(s) met the evidence threshold this week. No extra opportunities were invented.")
    else:
        L.append("No opportunity records met the evidence threshold this week. Nothing was invented to fill this section.")
    L += ["", "## 7. Risks & Threats"]
    risks = [r for r in recs if r["classification"] == "threat"][:5]
    L += [f"- **{r['title']}** | Urgency {r['urgency']:.2f} | Possible impact: {r['why_it_matters']} [Evidence]({r['url']})" for r in risks] \
        or ["No threat records detected this week."]
    L += ["", "## 8. Recommended Actions for This Week"]
    acts = [r for r in recs if r["classification"] in ("opportunity", "threat")][:5]
    L += [f"- **Owner:** {OWNER[r['category']]}. **Action:** {r['action']} **Reason:** {r['title']}" for r in acts] \
        or ["No actions recommended: no opportunity or threat records this week."]
    L += ["", "## 9. What We Should Watch"]
    watch = [r for r in recs if r["classification"] == "neutral" or r["verification"] == "unverified"][:5]
    L += [f"- {r['title']} ({r['category']}). Keep monitoring; not yet decision-relevant." for r in watch] \
        or ["Nothing additional to watch this week."]
    L += ["", "## 10. Source Appendix",
          "| Source | Link | Published | Discovered | Evidence snippet | Verification | Confidence |",
          "|---|---|---|---|---|---|---|"]
    for r in recs[:25]:
        conf = "High" if r["score"] >= 0.6 else ("Medium" if r["score"] >= 0.35 else "Low")
        L.append(f"| {_clean(r['source_name'], 40)} | {r['url']} | {_clean(r['published_at'], 30) or 'unknown'} | "
                 f"{_clean(r['discovered_at'], 25)} | {_clean(r['snippet'])} | {r['verification']} | {conf} |")
    return "\n".join(L) + "\n"


@logged("brief")
def generate_brief(cid):
    co = get_company(cid)
    since = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=7)).replace(microsecond=0).isoformat()
    recs = query("""SELECT r.*, s.name AS source_name FROM records r LEFT JOIN sources s ON s.id=r.source_id
                    WHERE r.company_id=? AND r.discovered_at>=? ORDER BY r.score DESC""", (cid, since))
    text = render_brief(co, recs)
    bid = execute("INSERT INTO briefs(company_id,created_at,content) VALUES(?,?,?)", (cid, now_iso(), text))
    return {"status": "ok", "summary": f"Brief {bid} generated from {len(recs)} records", "brief_id": bid}


# ---------------------------------------------------------------- monthly audit
@logged("audit")
def monthly_audit(cid):
    co = get_company(cid)
    srcs = query("SELECT * FROM sources WHERE company_id=?", (cid,))
    since30 = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=30)).replace(microsecond=0).isoformat()
    report = {"dead_urls": [], "duplicates": [], "declining_relevance": [], "recommend_remove": [], "newly_discovered": []}
    seen = {}
    for s in srcs:
        u = urllib.parse.urlparse(s["url"])
        key = (u.netloc + u.path + "?" + u.query).lower()
        if key in seen and s["kind"] != "upload":
            report["duplicates"].append(f"{s['name']} duplicates {seen[key]}")
        seen.setdefault(key, s["name"])
        if s["approved"] and s["kind"] != "upload":
            try:
                polite_get(s["url"])
                execute("UPDATE sources SET last_checked=?, last_status='ok', failures=0 WHERE id=?", (now_iso(), s["id"]))
            except Exception as e:
                report["dead_urls"].append(f"{s['name']}: {str(e)[:120]}")
                execute("UPDATE sources SET last_checked=?, last_status=?, failures=failures+1 WHERE id=?",
                        (now_iso(), "dead: " + str(e)[:100], s["id"]))
        recent = query("SELECT relevance FROM records WHERE source_id=? AND discovered_at>=?", (s["id"], since30))
        if len(recent) >= 3:
            avg = sum(r["relevance"] for r in recent) / len(recent)
            if avg < 0.2:
                report["declining_relevance"].append(f"{s['name']} (avg relevance {avg:.2f} over {len(recent)} records)")
                report["recommend_remove"].append(s["name"])
    existing = {s["url"] for s in srcs}
    for prop in propose_sources(co):
        if prop["url"] not in existing:
            report["newly_discovered"].append({"name": prop["name"], "category": prop["category"], "reason": prop["reason"]})
    summary = (f"Audit: {len(report['dead_urls'])} dead, {len(report['duplicates'])} duplicates, "
               f"{len(report['declining_relevance'])} declining, {len(report['newly_discovered'])} new candidates")
    return {"status": "ok", "summary": summary, **report}


# ---------------------------------------------------------------- reassessment after business change
@logged("reassess")
def reassess(cid, context):
    co = get_company(cid)
    p = co["profile"]
    p.setdefault("context_updates", []).append({"at": now_iso(), "text": context})
    old = p.get("assumptions", {}).get("industries", [])
    new = detect_industries((context + " ") * 3 + p["verified_facts"].get("page_text_sample", ""))
    if new != old:
        p["assumptions"]["industries"] = new
        log_change(cid, f"Industry focus changed from {old} to {new} after business context update")
    p["keywords"] = build_keywords(p)
    save_json(cid, "profile", p)
    kws = set(p["keywords"]) | set(re.findall(r"[a-z]{4,}", context.lower()))
    changes = []
    for s in query("SELECT * FROM sources WHERE company_id=? AND kind!='upload'", (cid,)):
        terms = set(re.findall(r"[a-z]{4,}", (s["name"] + " " + s["reason"] + " " + s["relevance_hint"]).lower()))
        if not (terms & kws) and s["active"]:
            execute("UPDATE sources SET active=0 WHERE id=?", (s["id"],))
            changes.append(f"Deactivated '{s['name']}': no longer matches the updated profile")
    for prop in propose_sources(get_company(cid)):
        if add_source(cid, prop):
            changes.append(f"Recommended new source '{prop['name']}' ({prop['category']}), pending your approval")
    for c in changes:
        log_change(cid, c)
    return {"status": "ok", "summary": f"{len(changes)} source changes", "changes": changes, "industries": new}
