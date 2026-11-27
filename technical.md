# Signal Stack: Technical Documentation

**Project:** Signal Stack, Company Intelligence & Executive Briefing Engine
**Assignment:** EDXSO AI Engineer Intern, Assignment 1
**Repository:** `<add your GitHub link>`
**Deployment:** Not deployed. Runs locally (see README).

---

## 1. Overview

Signal Stack takes a company name and website and produces a continuously refreshed intelligence briefing. The workflow is:

1. Research the company's public website and separate verified facts from assumptions.
2. Run a 10-question interview built from that research, with follow-ups.
3. Propose intelligence sources in four categories (Customers, Competitors, Market, Internal), each with a stated reason.
4. The founder approves sources.
5. Crawl approved sources politely, analyse new items, and store them with evidence links.
6. Rank signals and generate a Monday Morning Brief.
7. Run a weekly brief job, a periodic monitoring crawl, and a monthly source-health audit.

The system is a Python backend (FastAPI, SQLite) with a single-page HTML/JavaScript dashboard. No paid APIs or paid AI services are used.

## 2. Architecture

```
┌──────────────────────────┐        ┌────────────────────────────────────┐
│ static/index.html        │  HTTP  │ server.py (FastAPI)                │
│ Dashboard: 8 screens     │ ─────▶ │ REST endpoints, startup thread     │
└──────────────────────────┘  JSON  │ scheduler (checks every 60 s)      │
                                    └───────────────┬────────────────────┘
                                                    │ function calls
                                    ┌───────────────▼────────────────────┐
                                    │ engine.py                          │
                                    │ research · interview · discovery   │
                                    │ polite fetch · parse · analyse     │
                                    │ brief · audit · reassess · upload  │
                                    └───────────────┬────────────────────┘
                                                    │ SQL
                                    ┌───────────────▼────────────────────┐
                                    │ signal_stack.db (SQLite)           │
                                    │ companies · sources · records      │
                                    │ briefs · runs · changes            │
                                    └────────────────────────────────────┘
                                                    ▲
                        public web: company site, RSS/Atom feeds,
                        Hacker News API (only via polite_get, robots.txt checked)
```

**Why these choices**

- **FastAPI + SQLite:** one process, zero external services, easy to run on a laptop and to explain in a demo. SQLite is enough for a single-user prototype.
- **Plain HTML/JS dashboard:** no build step, so it runs from the same server. All screens call the same REST API the scheduler uses.
- **Rule-based analysis:** deterministic, so every score can be explained. A language model could replace the templates later without changing the database or API.

## 3. Data model

| Table | Purpose |
|---|---|
| `companies` | Name, URL, JSON profile (verified facts, assumptions, answers, competitors, keywords), JSON interview state, JSON settings |
| `sources` | Category, name, URL, kind (`feed`, `hn`, `upload`), reason for inclusion, approved and active flags, reliability, health (last check, status, failure count) |
| `records` | One collected item: title, URL, snippet, published and discovered times, content hash, all score components, classification, verification, why it matters, interpretation, suggested action |
| `briefs` | Generated Markdown briefs with creation time |
| `runs` | Every crawl, brief, audit, upload and reassessment, with status (`ok`, `partial`, `failed`), timings and summary |
| `changes` | Log of profile edits, source additions, deactivations and industry changes |

Uniqueness constraints prevent duplicate sources per company (`company_id, url`) and duplicate records (`company_id, content_hash`).

## 4. Company research and profile

`research_company` fetches the homepage and up to four linked pages whose link text or URL contains terms such as pricing, product, feature, about, solution, course or service. It extracts the page title, meta description, first-level headings and a text sample.

The profile separates two kinds of information:

- **Verified facts:** taken directly from the pages, with a fetch timestamp and a note that they are not independently verified.
- **Assumptions:** inferred industries (keyword counts against industry hint lists), customer segments and revenue model. These are marked as needing confirmation.

Industry detection uses keyword counts for six groups (education, events, SaaS, e-commerce, fintech, healthcare). Up to two industries are kept, otherwise the profile falls back to "general".

## 5. Adaptive interview

The interview has ten questions. Each question is written from a template with the company name, and the revenue question includes the top keywords found on the website. The keywords change per company, so two companies do not get the same wording.

Questions cover: revenue streams, valuable customer segment, customer problems, reasons customers choose the company, competitors and substitutes, market changes, material external risks, growth priorities, internal data, and the decisions the system should support.

Behaviour:

- One question is returned at a time (`GET /interview/next`).
- An answer shorter than eight words triggers one follow-up question asking for a concrete example. Follow-ups are inserted after the question they belong to and do not trigger further follow-ups.
- A question can be skipped (marked as confidential).
- Any answer can be edited later (`PATCH /interview/{index}`).
- After each answer, the profile is recomputed: competitors are extracted from question 5, segments and revenue model are copied, and keywords are rebuilt.

Competitor extraction takes capitalised phrases from the answer and removes common words. It is approximate, so the founder can correct the list in the Profile tab.

## 6. Source discovery

Discovery is driven by three inputs: the detected industries, the founder's competitor list, and the internal uploads. No competitor names are hard-coded.

For each industry, a search-term pack gives:

- **Customers:** two search terms, each turned into a Reddit search feed and a Hacker News search. These sources show how customers describe problems.
- **Market:** three news-search terms on regulation, policy and industry news.
- **Competitors:** for each named competitor, one news search (launches, pricing, partnerships) and one Reddit search (user complaints). If no competitors were named, industry-pack competitor searches are proposed and marked as weak candidates.

Every proposed source gets a reason sentence that names the company and the purpose, for example: "Tracks coverage of 'higher education policy India' that could change demand, compliance or go-to-market timing for MeetUniversity."

Proposed sources start as **pending**. Nothing is crawled until the founder approves it. Approve, unapprove, deactivate, remove and manual add are all available in the Source Manager.

Each competitor also gets a profile entry with a "why it matters" statement.

## 7. Crawling

`crawl` processes approved, active, non-upload sources. For each source:

1. **robots.txt check.** The robots file for the host is fetched once and cached. If it returns 401 or 403, the host is treated as disallowed. If it is missing, access is allowed. A URL that robots.txt disallows is not fetched and the run log records "blocked by robots.txt".
2. **Rate limit.** At most one request every 2 seconds to the same host.
3. **Fetch and parse.** RSS and Atom feeds are parsed with the standard XML library, reading `item` and `entry` elements. Hacker News results come from the Algolia JSON API.
4. **Limit.** At most 40 items per source per crawl.
5. **De-duplication.** A SHA-1 hash of URL and title identifies each item. Existing hashes are skipped.
6. **Analysis and storage.** Each new item is analysed and stored with its evidence link and publication date.
7. **Health update.** Success resets the failure count. An error increments it and stores the message in `last_status`.

The crawl returns a status: `ok` (no errors), `partial` (some sources failed), or `failed` (nothing succeeded or no sources were approved). Every crawl is recorded in the run log.

Uploaded internal data (CSV, Excel, PDF or text) follows a separate path: each row or paragraph becomes one record with a `upload://` evidence reference.

## 8. Analysis engine

For each item, the engine computes:

| Field | Method |
|---|---|
| Relevance | Profile keywords found in title and snippet, divided by 3, capped at 1 |
| Impact | Business-impact terms found (pricing, regulation, funding, launch, policy and similar), divided by 2, capped at 1 |
| Urgency | Time-sensitive terms found (today, deadline, effective, announced and similar), capped at 1 |
| Credibility | Reliability value for the source (news 0.7, Hacker News 0.6, Reddit 0.5, internal uploads 0.9, default 0.5) |
| Recency | 1 minus age in days divided by 30, floored at 0. Unknown date gives 0.5 |
| Novelty | 1 for items seen for the first time |

**Classification** depends on the category:

- Customers: complaints or needs are an **opportunity** (unmet need). Otherwise neutral.
- Competitors: a launch or pricing move is a **threat**. Complaints about a competitor are an **opportunity**. Otherwise neutral.
- Market: negative terms outweighing positive ones are a **threat**. Positive terms are an **opportunity**. Otherwise neutral.
- Internal: classified as **internal**, then grouped into objection themes in the brief.

**Score** = 0.30 × relevance + 0.20 × impact + 0.15 × urgency + 0.10 × credibility + 0.15 × recency + 0.10 × novelty.

**Separation of facts and interpretation:**

- `verification` describes the evidence: `source_reported` (direct link and date), `unverified` (missing link or date), or `internal_data`.
- `interpretation` is always prefixed "AI interpretation" and is a template filled with the company name and matched topic.
- `why_it_matters` lists the matched profile terms and impact signals, so the reader can see what triggered the score.

A high score means the item is likely worth reading. It does not mean the item is true. The source link is kept so the reader can check.

## 9. Monday Morning Brief

`render_brief` uses records discovered in the last seven days, ordered by score. It produces the required structure:

1. Executive summary: top five records.
2. Customer signals.
3. Competitor intelligence.
4. Market intelligence.
5. Internal business intelligence: objection themes (price, missing feature, integration gap, competitor mention, timing) with counts and example evidence.
6. Opportunities: up to three. If fewer exist, the brief says so.
7. Risks and threats.
8. Recommended actions: owner by category, action and reason.
9. What we should watch: neutral or unverified items.
10. Source appendix table: source, link, publication date, discovery date, snippet, verification and confidence.

When a section has no evidence, the brief says so in words. It does not fill the section with invented items. If there are no records at all, the executive summary says that and asks the user to approve sources and crawl.

Briefs are stored in the database. The dashboard shows the history and can download the latest as Markdown.

## 10. Scheduling and automation

`server.py` starts a daemon thread at launch. Every 60 seconds it checks each company:

- **Weekly brief:** on the configured day and time (default Monday 09:00, time zone Asia/Kolkata). It runs a crawl, then generates a brief. The date of the last run is saved so it runs once per day.
- **Monitoring crawl:** runs when the time since the last crawl is at least the configured interval (default 24 hours).
- **Monthly audit:** runs on the first day of each month at the configured time.

Each job is wrapped by a `logged` decorator, which writes a row to `runs` with status `running`, then `ok`, `partial` or `failed`. Exceptions are recorded with their message. Failed runs appear in red in the Runs & Settings tab.

The manual trigger "Run brief now" performs a crawl followed by brief generation.

Set `NO_SCHEDULER=1` to disable the background thread.

## 11. Monthly source-health audit

`monthly_audit` performs five checks:

1. **Dead URLs:** every approved source is requested once. Failures are recorded and the failure count increases.
2. **Duplicates:** sources with the same host and path (ignoring scheme) are flagged.
3. **Declining relevance:** sources with at least three records in the last 30 days and an average relevance below 0.2 are flagged and recommended for removal.
4. **Newly discovered candidates:** the discovery pack is run again. Candidate URLs not already in the stack are listed as recommendations.
5. **Report:** the summary and details are stored in the run log.

The audit recommends. It does not remove anything automatically. The founder decides in the Source Manager.

## 12. Reassessment after a business change

`reassess` takes a free-text description of the change and:

1. Adds it to the profile's context history.
2. Recomputes industries from the new text and the stored website sample. If the industries change, the change is logged.
3. Rebuilds profile keywords.
4. Deactivates approved or pending sources whose name, reason and hint share no words with the updated keywords. Each deactivation is logged.
5. Runs discovery again and adds new candidate sources, which stay pending until approved.

The change log in the Runs & Settings tab shows every change.

**Known limitation:** word overlap is a rough test. Some generic words can keep an irrelevant source active, and some relevant sources can be deactivated if their wording differs.

## 13. Internal intelligence uploads

Supported formats: CSV, Excel (`.xlsx`, `.xlsm`), PDF (text-based), and plain text (paragraphs separated by blank lines).

- CSV and Excel rows become one record each, formatted as "column: value" pairs.
- PDF pages with extractable text become one record each.
- Text files are split at blank lines.

Each upload creates an internal source (approved, reliability 0.9). Records are analysed with the same engine and grouped into objection themes in the brief. Scanned PDFs without a text layer will not produce records.

## 14. Reliability

| Concern | How it is handled |
|---|---|
| Blocked or slow sites | Timeouts (15 s), per-source error capture, partial-run status |
| Rate limits | 2-second minimum gap per host |
| Respecting access rules | robots.txt checked and cached per host; blocked URLs are not fetched; no login or protection bypass |
| Duplicates | Content hash per company; duplicate-source check in audit |
| Failures visible | Run log with status and message, source health columns, red status in dashboard |
| Concurrent access | Database lock inside the process; each operation opens its own connection |
| Data loss | Records and briefs are kept as history; removing a source keeps its records |
| Fabricated data | Not generated anywhere. Empty results lead to explicit "no development" text |

## 15. Testing status

- Python files compile without syntax errors. The dashboard JavaScript passes a syntax check.
- The development environment could not reach the target websites or public feeds, so **live crawling, the scheduler and the brief on real data were not verified there.**
- Testing evidence for the submission must be produced by running the app locally. Use the checklist below.

**Test evidence (fill in after running):**

| Check | Result | Screenshot / note |
|---|---|---|
| Company research for MeetUniversity | | |
| Interview: 10 questions, one follow-up, one skip, one edit | | |
| Sources proposed per category and approved | | |
| Crawl run log (including any robots.txt blocks) | | |
| Records stored (target: 30 or more across all demos) | | |
| Feed with evidence links | | |
| Monday Brief generated for MeetUniversity | | |
| Second and third company (different industries) | | |
| Reassess after a business change, with change log | | |
| Monthly audit output | | |

## 16. Known limitations

- Analysis is rule-based. Interpretations are templates, not model reasoning.
- Competitor names come from free-text answers and may need correction.
- Keyword relevance can miss items that use different words.
- Action tracking is limited to suggested actions. There is no owner or status workflow.
- Email delivery is not implemented. Briefs are viewed in the dashboard or downloaded.
- Single user, no authentication.
- The scheduler runs only while the server process runs.
- Scanned PDFs need OCR, which is not included.
- Some sources (for example Reddit or Google News search feeds) may be restricted by robots.txt for certain paths. In that case the source is reported as blocked and is not fetched.

## 17. Future work

- Local language-model analysis (for example, through Ollama) to replace templated interpretations.
- Email or Slack delivery for the weekly brief.
- Action tracker with owner, status and due date.
- Stronger relevance scoring using embeddings from a free local model.
- Hosting with a persistent database.
