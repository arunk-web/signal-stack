# Signal Stack: Company Intelligence & Executive Briefing Engine

A working prototype. You enter a company name and website, it researches the public site, runs a 10-question adaptive interview, discovers and proposes intelligence sources with reasons, crawls approved sources, analyses what it finds, and produces a Monday Morning Brief. It also runs a weekly scheduler and a monthly source-health audit.

Stack: Python (FastAPI + SQLite), requests + BeautifulSoup for crawling, plain HTML/JS dashboard. No paid APIs.

## Files

```
signal-stack/
├── server.py            FastAPI REST API, background scheduler
├── engine.py            research, interview, discovery, crawler, analysis, ranking, brief, audit, reassess, uploads
├── static/index.html    dashboard (all 8 screens)
├── requirements.txt
└── README.md
```

The SQLite database `signal_stack.db` is created automatically next to `server.py`.

## Setup (local)

```bash
cd signal-stack
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

Before running, open `engine.py` and replace the contact address inside `UA` with your own email. Crawlers should identify themselves.

```bash
python server.py
```

Open http://127.0.0.1:8000. To run without the automatic scheduler: `NO_SCHEDULER=1 python server.py`.

## Demo flow (MeetUniversity)

1. **Company Setup:** name `MeetUniversity`, URL `https://www.meetuniversity.com`. The app reads the homepage and up to four linked pages (products, pricing, about, etc.). It saves the facts as "verified facts from website" and keeps industry guesses as "assumptions".
2. **Profile:** review the facts and assumptions. Edit industries or competitors if needed.
3. **AI Interview:** the 10 questions are built from the website text (for example, the revenue question quotes the terms found on the site). Answer one at a time. Short answers trigger a follow-up. You can skip or edit answers later. Question 5 (competitors) feeds the competitor list.
4. **Signal Stack / Source Manager:** the app proposes sources in four categories:
   - Customers: Reddit and Hacker News searches for the problems the company solves.
   - Competitors: one news search and one Reddit complaints search per competitor you named. If you named none, it uses industry-pack search terms and marks them as weak candidates.
   - Market: news searches on regulation, policy and industry developments for the detected industry.
   - Internal: created when you upload CSV, Excel, PDF or text files.
   Each source has a reason. Click **Approve** on the sources you want monitored.
5. **Crawl:** click "Crawl approved sources now". Each approved source is checked against robots.txt, rate-limited to one request every 2 seconds per host, parsed (RSS, Atom or HN JSON), de-duplicated by URL and title hash, analysed, and stored with its evidence link.
6. **Intelligence Feed:** filter by category, classification, verification, relevance and date.
7. **Monday Brief:** click "Generate brief now" (or "Run brief now", which crawls first). The brief has all 10 required sections. Sections with no evidence say so, and nothing is invented.
8. **Runs & Settings:** see the run log (failures in red), profile change log, scheduler settings, reassess, and upload.

Testing a second company or a business change: create another company with a different website. Use **Reassess** to describe a change (for example, "we launched a paid corporate training product"). The app recomputes industries and keywords, deactivates sources that no longer match, and recommends new ones.

## How each requirement is met

| Requirement | Where |
|---|---|
| Company setup and research, facts vs assumptions | `engine.research_company`, Profile tab |
| Adaptive 10-question interview, one at a time, follow-ups, skip, edit | `engine.QUESTIONS`, `ensure_interview`, `answer_question`, Interview tab |
| Profile updated from answers, competitors extracted | `sync_profile_from_interview`, `extract_names` |
| Source discovery with reasons (no hard-coded competitor list) | `engine.propose_sources`, `PACKS` (search templates only) |
| Source approval, add/remove, health, duplicates | Source Manager tab, `/api/sources/*`, `monthly_audit` |
| Four signal categories | Signal Stack tab, `CATEGORIES` |
| Real crawling with robots.txt, rate limit, dedupe | `polite_get`, `fetch_items`, `crawl` |
| Analysis: relevance, impact, urgency, classification, why it matters, action | `analyse_item` |
| Ranking: relevance, impact, urgency, credibility, recency, novelty | weighted `score` in `analyse_item` |
| Verified vs interpretation kept separate | `verification` field and `interpretation` field (always labelled "AI interpretation") |
| Monday brief with required structure and source appendix | `render_brief` |
| Weekly scheduler, monitoring crawl, monthly audit, failure logging | `server._tick`, `logged` decorator, `runs` table |
| Manual trigger | "Run brief now" button, `/api/companies/{id}/brief` |
| Internal uploads (CSV, Excel, PDF, text) | `ingest_upload`, objection themes in brief |
| Business context change and reassessment | `reassess`, Runs & Settings tab |
| Monthly source-health audit | `monthly_audit`: dead URLs, duplicates, declining relevance, new candidates |

## Analysis method (what it actually does)

Analysis is rule-based and deterministic, so you can explain every score. It is not an LLM.

- **Relevance:** how many of the company's profile keywords appear in the item (keywords come from the website text and interview answers).
- **Impact:** count of business-impact terms (pricing, regulation, funding, launch, policy, and so on).
- **Urgency:** time-sensitive terms (today, deadline, effective, announced, and so on).
- **Classification:** depends on category. Customer complaints = opportunity (unmet need). Competitor launch = threat. Competitor complaints = opportunity. Market negative = threat, market positive = opportunity.
- **Score:** 0.30 relevance + 0.20 impact + 0.15 urgency + 0.10 source credibility + 0.15 recency + 0.10 novelty.
- **Verification:** `source_reported` when the item has a direct link and a publication date. `unverified` otherwise. `internal_data` for uploads.

A high score means "likely worth reading", not "true". Every item keeps its link so the reader can check it.

## Limitations (please read before submitting)

- **Live crawling was not tested here.** I wrote and syntax-checked the code, but the development environment cannot reach meetuniversity.com, Reddit, Hacker News or Google News. You must run the app on a machine with internet access and generate the MeetUniversity demo data yourself. Do not submit sample briefs that were not produced by this app.
- **robots.txt may block some sources.** If Google News or Reddit disallow the requested path, the run log shows "blocked by robots.txt" for that source. The app will not bypass it. Replace that source with a permitted one, such as an RSS feed that the site publishes.
- **Competitor names come from the interview.** The app extracts capitalised names from the competitor answer. Check them in Profile and correct any mistakes.
- **Keyword-based relevance is approximate.** It can under-rank good items that use different vocabulary, and over-rank items that repeat common words.
- **Interpretation is templated.** It is labelled as AI interpretation, but it is not a language-model judgement. An optional local LLM (for example, Ollama) could replace the templates, but it is not included.
- **Action tracking is minimal.** Each item has a suggested action. A full owner/status tracker is not implemented.
- **Email delivery is not implemented.** The brief can be generated, saved, viewed, and downloaded as Markdown.
- **Single user, no login.** Suitable for a demo, not for multi-user production use.
- **Scheduler runs only while `server.py` is running.** Stopping the process stops the automatic jobs. Free hosting platforms may sleep, so the manual trigger is the reliable demo path.
- **PDF parsing** works for text-based PDFs only. Scanned PDFs need OCR, which is not included.

## Cost statement

All components are free and open source: Python, FastAPI, SQLite, requests, BeautifulSoup, pypdf, openpyxl. Data sources are public RSS/Atom feeds (Google News, Reddit search), the public Hacker News Algolia API, and the target websites. No paid APIs, paid scraping services or paid AI services are used.

## Suggested test evidence to capture

1. Screenshot of the Company Setup and Profile (verified facts section).
2. Interview screen with at least one follow-up and one skipped question.
3. Source Manager with approved sources and their reasons.
4. Run log showing crawl results, including any robots.txt blocks.
5. Intelligence Feed with evidence links.
6. Generated Monday Brief (save as `.md`).
7. Reassess change log after changing the business context.
8. Monthly audit summary.
