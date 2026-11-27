# Cost Statement: Signal Stack

**Total cost to build and run: ₹0 / $0.**

No paid APIs, paid scraping platforms or paid AI services are used. Every component below is free and open source, and the data sources are public.

## 1. Software components

| Component | Licence | Use in this project | Cost |
|---|---|---|---|
| Python 3 | PSF (open source) | Backend and crawler | Free |
| FastAPI | MIT | REST API | Free |
| Uvicorn | BSD | Local web server | Free |
| SQLite (standard library) | Public domain | Database | Free |
| requests | Apache 2.0 | HTTP fetching and robots.txt | Free |
| BeautifulSoup4 | MIT | HTML parsing | Free |
| pypdf | BSD | PDF text extraction (uploads) | Free |
| openpyxl | MIT | Excel reading (uploads) | Free |
| python-multipart | Apache 2.0 | File upload handling | Free |
| tzdata | Apache 2.0 | Time zone data | Free |
| HTML, CSS, JavaScript | Web standards | Dashboard (no framework, no build step) | Free |
| Git and GitHub | Free tier | Source control and repository hosting | Free |
| VS Code | MIT (free) | Development editor | Free |

## 2. Data sources

| Source | Access method | Cost | Notes |
|---|---|---|---|
| Target company websites (for example, meetuniversity.com) | Public HTML pages | Free | Only pages allowed by robots.txt are read |
| Google News RSS search | Public RSS feed | Free | Subject to robots.txt and Google's terms for automated access |
| Reddit search | Public RSS search feed | Free | Subject to robots.txt and Reddit's terms |
| Hacker News | Public Algolia search API | Free | No API key needed |

No account, API key or paid subscription is needed for any of these.

## 3. Runtime and hosting

| Item | Cost | Notes |
|---|---|---|
| Local run on a personal computer | Free | Used for the submission demo |
| Hosting (not used) | Free | Not deployed. If deployed later, a free tier such as Render's would be enough, but it sleeps when idle and its file system may reset, so the database would need to be persistent. |

## 4. AI and analysis

Analysis is rule-based code with no model call. Interpretations are templates. This means there is no per-request AI cost, and no paid model or token billing applies.

## 5. Free-tier and service limitations

| Limitation | Effect | Mitigation in the code |
|---|---|---|
| Public feeds may throttle or block automated requests | Some crawls may fail or return partial results | 2-second gap per host, timeouts, failure counts, clear error messages in the run log |
| robots.txt restrictions | Some paths may be disallowed | Disallowed URLs are not fetched; run log records the block; the founder replaces the source |
| Search feeds return limited recent items | Fewer records per crawl | Up to 40 items per source; scheduled crawls build history over time |
| Local SQLite database | Single-user, one machine | Adequate for a demo; not designed for many simultaneous users |
| Scheduler runs only while the process is running | Automatic jobs pause if the computer is off | Manual "Run brief now" button |
| Free hosting sleep (if deployed) | First request after idle is slow | Open the app before a demo |
| Scanned PDFs have no extractable text | Those uploads produce no records | Text-based PDFs or CSV/Excel should be used |

## 6. Summary

Signal Stack can be built, run and demonstrated without spending money. The only real constraints are the rate limits and robots.txt rules of the public sources, which the code respects, and the limits of a local single-user setup, which are documented in the README and the technical documentation.
