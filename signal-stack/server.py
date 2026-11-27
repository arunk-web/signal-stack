import datetime as dt
import json
import os

import threading
import time

from typing import Optional
from zoneinfo import ZoneInfo

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, PlainTextResponse


from pydantic import BaseModel

import engine as E

BASE = os.path.dirname(os.path.abspath(__file__))


app = FastAPI(title="Signal Stack")
E.init_db()


# ---------------------------------------------------------------- request models
class NewCompany(BaseModel):

    name: str
    url: str


class AnswerIn(BaseModel):

    answer: str = ""
    skip: bool = False


class ProfileIn(BaseModel):
    competitors: Optional[list[str]] = None


    industries: Optional[list[str]] = None

    revenue_model: Optional[str] = None
    customer_segments: Optional[list[str]] = None


class SourceIn(BaseModel):
    category: str
    name: str
    url: str

    kind: str = "feed"
    reason: str


class SourcePatch(BaseModel):
    approved: Optional[bool] = None
    active: Optional[bool] = None



class ContextIn(BaseModel):
    text: str


class SettingsIn(BaseModel):
    brief_day: str = "Monday"

    brief_time: str = "09:00"
    timezone: str = "Asia/Kolkata"

    monitor_hours: int = 24


def _co(cid):
    try:
        return E.get_company(cid)
    except KeyError as e:
        raise HTTPException(404, str(e))



@app.get("/")
def index():

    return FileResponse(os.path.join(BASE, "static", "index.html"))


@app.get("/api/health")
def health():

    return {"ok": True, "time": E.now_iso()}


@app.get("/api/companies")
def list_companies():

    return E.query("SELECT id, name, url, created_at FROM companies ORDER BY id DESC")


@app.post("/api/companies")
def create_company(body: NewCompany):
    try:
        profile = E.research_company(body.name.strip(), body.url.strip())
    except Exception as e:

        raise HTTPException(400, f"Website could not be researched: {e}")
    cid = E.execute("INSERT INTO companies(name,url,profile,settings,created_at) VALUES(?,?,?,?,?)",
                    
                    (body.name.strip(), profile["verified_facts"]["website"], json.dumps(profile), "{}", E.now_iso()))
    added = E.discover_sources(cid)


    E.log_change(cid, "Company created and initial research completed")
    return {"company": E.get_company(cid), "sources_proposed": added}


@app.get("/api/companies/{cid}")
def company_detail(cid: int):


    return _co(cid)


@app.patch("/api/companies/{cid}/profile")

def patch_profile(cid: int, body: ProfileIn):
    co = _co(cid)
    p = co["profile"]

    if body.competitors is not None:
        p["competitors"] = [c.strip() for c in body.competitors if c.strip()][:10]
    if body.industries is not None:
        p["assumptions"]["industries"] = [i.strip() for i in body.industries if i.strip()][:3] or ["general"]
    if body.revenue_model is not None:

        p["assumptions"]["revenue_model"] = body.revenue_model
    if body.customer_segments is not None:
        p["assumptions"]["customer_segments"] = body.customer_segments
    p["keywords"] = E.build_keywords(p)


    E.save_json(cid, "profile", p)
    E.log_change(cid, "Profile edited by founder")
    return E.get_company(cid)["profile"]


@app.get("/api/companies/{cid}/interview")
def interview_all(cid: int):
    _co(cid)


    return E.interview_view(cid)


@app.get("/api/companies/{cid}/interview/next")


def interview_next(cid: int):
    _co(cid)
    return E.next_question(cid)


@app.post("/api/companies/{cid}/interview/{idx}")
def interview_answer(cid: int, idx: int, body: AnswerIn):
    _co(cid)

    if not body.skip and not body.answer.strip():
        raise HTTPException(400, "Write an answer or choose skip.")
    
    try:
        return E.answer_question(cid, idx, body.answer, body.skip)
    except IndexError:
        raise HTTPException(404, "question not found")


@app.patch("/api/companies/{cid}/interview/{idx}")
def interview_edit(cid: int, idx: int, body: AnswerIn):
    _co(cid)

    try:
        return E.answer_question(cid, idx, body.answer, False, edit=True)
    except IndexError:
        raise HTTPException(404, "question not found")
    


@app.post("/api/companies/{cid}/discover")
def discover(cid: int):
    _co(cid)

    return {"added": E.discover_sources(cid)}


@app.get("/api/companies/{cid}/sources")
def list_sources(cid: int):

    _co(cid)
    return E.query("SELECT * FROM sources WHERE company_id=? ORDER BY category, id", (cid,))


@app.post("/api/companies/{cid}/sources")
def add_source(cid: int, body: SourceIn):
    _co(cid)
    sid = E.add_source(cid, {**dict(body), "hint": body.name}, approved=1)
    if not sid:

        raise HTTPException(409, "This URL is already in the Signal Stack.")
    E.log_change(cid, f"Source added by founder: {body.name}")
    return {"id": sid}


@app.post("/api/companies/{cid}/sources/approve-all")
def approve_all(cid: int):
    _co(cid)
    E.execute("UPDATE sources SET approved=1 WHERE company_id=? AND kind!='upload'", (cid,))
    return {"ok": True}


@app.patch("/api/sources/{sid}")
def patch_source(sid: int, body: SourcePatch):
    upd = {k: int(v) for k, v in dict(body).items() if v is not None}
    if not upd:
        raise HTTPException(400, "nothing to update")
    sets = ",".join(f"{k}=?" for k in upd)
    E.execute(f"UPDATE sources SET {sets} WHERE id=?", (*upd.values(), sid))
    return {"ok": True}


@app.delete("/api/sources/{sid}")
def delete_source(sid: int):
    E.execute("DELETE FROM sources WHERE id=? AND kind!='upload'", (sid,))
    return {"ok": True}


# ---------------------------------------------------------------- monitoring, uploads, briefs
@app.post("/api/companies/{cid}/crawl")
def crawl(cid: int):
    _co(cid)
    return E.crawl(cid)


@app.post("/api/companies/{cid}/upload")


async def upload(cid: int, file: UploadFile = File(...)):
    _co(cid)
    return E.ingest_upload(cid, file.filename, await file.read())


@app.get("/api/companies/{cid}/feed")
def feed(cid: int, category: Optional[str] = None, classification: Optional[str] = None,
         verification: Optional[str] = None, min_relevance: float = 0.0, days: int = 30):
    
    since = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)).replace(microsecond=0).isoformat()
    sql = """SELECT r.*, s.name AS source_name FROM records r LEFT JOIN sources s ON s.id=r.source_id
             WHERE r.company_id=? AND r.discovered_at>=? AND r.relevance>=?"""
    
    args = [cid, since, min_relevance]
    for col, val in (("r.category", category), ("r.classification", classification), ("r.verification", verification)):
        if val:
            sql += f" AND {col}=?"
            args.append(val)

    sql += " ORDER BY r.score DESC LIMIT 300"
    return E.query(sql, args)


@app.post("/api/companies/{cid}/brief")

def brief(cid: int):
    _co(cid)
    return E.generate_brief(cid)


@app.get("/api/companies/{cid}/briefs")
def briefs(cid: int):
    return E.query("SELECT id, created_at FROM briefs WHERE company_id=? ORDER BY id DESC", (cid,))


@app.get("/api/briefs/{bid}", response_class=PlainTextResponse)
def brief_text(bid: int):
    rows = E.query("SELECT content FROM briefs WHERE id=?", (bid,))

    if not rows:
        raise HTTPException(404, "brief not found")
    return rows[0]["content"]



@app.get("/api/companies/{cid}/runs")
def runs(cid: int):

    return E.query("SELECT id, job, status, started_at, finished_at, detail FROM runs WHERE company_id=? ORDER BY id DESC LIMIT 50", (cid,))


@app.get("/api/companies/{cid}/changes")
def changes(cid: int):

    return E.query("SELECT * FROM changes WHERE company_id=? ORDER BY id DESC LIMIT 100", (cid,))


@app.get("/api/companies/{cid}/settings")
def get_settings(cid: int):

    return {**E.DEFAULT_SETTINGS, **_co(cid)["settings"]}


@app.put("/api/companies/{cid}/settings")
def put_settings(cid: int, body: SettingsIn):
    co = _co(cid)

    s = co["settings"]
    s.update(dict(body))
    E.save_json(cid, "settings", s)

    return {**E.DEFAULT_SETTINGS, **s}


@app.post("/api/companies/{cid}/audit")
def audit(cid: int):
    _co(cid)

    return E.monthly_audit(cid)


@app.post("/api/companies/{cid}/reassess")
def reassess(cid: int, body: ContextIn):
    _co(cid)

    return E.reassess(cid, body.text)


def _tick():
    """Runs every minute. Weekly brief, periodic monitoring crawl, monthly audit."""
    for row in E.query("SELECT id FROM companies"):
        cid = row["id"]
        try:
            s = {**E.DEFAULT_SETTINGS, **E.get_company(cid)["settings"]}
            local = dt.datetime.now(ZoneInfo(s["timezone"]))

            today, hhmm = local.date().isoformat(), local.strftime("%H:%M")
            last_crawl = E.get_company(cid)["settings"].get("last_crawl_at")
            due_crawl = (not last_crawl or
                         
                         (dt.datetime.now(dt.timezone.utc) - dt.datetime.fromisoformat(last_crawl)).total_seconds() >= s["monitor_hours"] * 3600)
            if local.strftime("%A") == s["brief_day"] and hhmm >= s["brief_time"] and s.get("last_brief") != today:
                E.crawl(cid)
                E.generate_brief(cid)

                E.mark_setting(cid, "last_brief", today)
            elif due_crawl:

                E.crawl(cid)
            if local.day == 1 and hhmm >= s["brief_time"] and s.get("last_audit") != today:
                E.monthly_audit(cid)
                E.mark_setting(cid, "last_audit", today)
        except Exception as e:  

            print(f"[scheduler] company {cid}: {e}")


def _loop():
    while True:
        try:
            _tick()

        except Exception as e:
            print(f"[scheduler] error: {e}")

        time.sleep(60)


@app.on_event("startup")
def start_scheduler():

    if os.environ.get("NO_SCHEDULER") != "1":

        threading.Thread(target=_loop, daemon=True).start()


if __name__ == "__main__":
    import uvicorn
    
    uvicorn.run("server:app", host="127.0.0.1", port=8000)
