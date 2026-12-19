from fastapi import FastAPI, Depends, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import func, or_
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session
from datetime import datetime, timedelta
from concurrent.futures import ThreadPoolExecutor
from collections import defaultdict
import logging
import os
import re
import time
from typing import Optional

from database import engine, Base, get_db
import models, schemas, cf_client
from insights import (utcnow, is_fail, daily_buckets, avg, build_insights, problem_key,
                      day_str, GYM_MIN_ID)

logger = logging.getLogger(__name__)

# Best-effort table creation (never crash a serverless cold start over it)
try:
    Base.metadata.create_all(bind=engine)
except Exception as e:  # pragma: no cover
    logger.warning("create_all skipped: %s", e)

app = FastAPI(title="Codeforces Progress Monitor")

# Cooldown for contest.list -> DB sync. Per-process; on Vercel each warm instance has its own.
_last_contest_sync = 0.0
CONTEST_SYNC_COOLDOWN = 300  # 5 minutes
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# Wildcard origin cannot be combined with credentials; the app uses no cookies.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ---------------------------------------------------------------- helpers

def cf_call(fn, *args, **kwargs):
    """Run a Codeforces call, mapping client errors to proper HTTP errors."""
    try:
        return fn(*args, **kwargs)
    except cf_client.CFNotFound as e:
        raise HTTPException(status_code=404, detail=str(e))
    except cf_client.CFError as e:
        raise HTTPException(status_code=502, detail=f"Codeforces API unavailable: {e}")


def valid_date(d: str) -> str:
    if not DATE_RE.match(d):
        raise HTTPException(status_code=400, detail="Date must be YYYY-MM-DD")
    try:
        datetime.strptime(d, "%Y-%m-%d")
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid date")
    return d


def save_stats(db: Session, handle: str, date: str, bucket: dict):
    """Upsert a DailyStats row (safe against concurrent backfills)."""
    row = db.query(models.DailyStats).filter(models.DailyStats.handle == handle,
                                             models.DailyStats.date == date).first()
    if not row:
        row = models.DailyStats(handle=handle, date=date)
        db.add(row)
    row.accepted_count = len(bucket["ac"])
    row.wa_count = bucket["wa"]
    row.average_difficulty = avg(bucket["ratings"])


def commit_safely(db: Session):
    try:
        db.commit()
    except IntegrityError:
        db.rollback()  # someone else inserted the same row concurrently; their data is equivalent


def fetch_covering(handle: str, earliest_date: str, start_count: int = 200, cap: int = 4000):
    """Fetch recent submissions, growing the window until it reaches `earliest_date`.
    Returns (subs, covered). `covered` is False if history was cut off before that date,
    in which case zero-days must NOT be cached as truth."""
    count = start_count
    earliest_ts = datetime.strptime(earliest_date, "%Y-%m-%d").timestamp()
    while True:
        subs = cf_call(cf_client.get_user_status, handle, count)
        exhausted = len(subs) < count            # user has fewer submissions than asked for
        oldest = min((s.get("creationTimeSeconds", 0) for s in subs), default=0)
        if exhausted or (subs and oldest <= earliest_ts - 86400):
            return subs, True
        if count >= cap:
            return subs, False
        count = min(count * 3, cap)


# -------------------------------------------------------------- dashboard

@app.get("/api/dashboard")
def get_dashboard(handle: str = Query("Gavy0037"), tz: int = Query(0, ge=-840, le=840, description="Minutes offset from UTC"),
                  db: Session = Depends(get_db)):
    with ThreadPoolExecutor(max_workers=2) as ex:
        f_user = ex.submit(cf_client.get_user_info, handle)
        f_subs = ex.submit(cf_client.get_user_status, handle, 150)
        cf_user = cf_call(f_user.result)
        submissions = cf_call(f_subs.result)

    if not cf_user:
        raise HTTPException(status_code=404, detail=f"Codeforces handle '{handle}' not found.")

    handle = cf_user.get("handle", handle)  # canonical casing / renamed handles
    current_rating = cf_user.get("rating", 0)
    max_rating = cf_user.get("maxRating", 0)

    # Daily numbers. Cached history is UTC-based; "today" on the dashboard follows the browser tz.
    today_local = day_str(int(time.time()), tz)
    bucket = daily_buckets(submissions, {today_local}, tz)[today_local]
    avg_difficulty = avg(bucket["ratings"])

    try:  # the cache DB is optional: the dashboard still works if it is unreachable
        db_profile = db.query(models.UserProfile).filter(models.UserProfile.cf_handle == handle).first()
        if not db_profile:
            db_profile = models.UserProfile(cf_handle=handle)
            db.add(db_profile)
        db_profile.current_rating = current_rating
        db_profile.max_rating = max_rating
        db_profile.last_fetched = utcnow()
        if tz == 0:  # only persist when it matches the UTC key used by History
            save_stats(db, handle, today_local, bucket)
        commit_safely(db)
    except SQLAlchemyError as e:
        db.rollback()
        logger.warning("DB unavailable, skipping cache write: %s", type(e).__name__)

    week_cut = time.time() - 7 * 86400
    week_ac = {problem_key(s) for s in submissions if s.get("verdict") == "OK" and s.get("creationTimeSeconds", 0) >= week_cut}

    return {
        "cf_handle": handle,
        "rating": current_rating,
        "max_rating": max_rating,
        "rank": cf_user.get("rank", "unrated"),
        "max_rank": cf_user.get("maxRank", ""),
        "avatar": cf_user.get("titlePhoto") or cf_user.get("avatar"),
        "country": cf_user.get("country"),
        "organization": cf_user.get("organization"),
        "contribution": cf_user.get("contribution", 0),
        "friend_of": cf_user.get("friendOfCount", 0),
        "registered": cf_user.get("registrationTimeSeconds"),
        "accepted_today": len(bucket["ac"]),
        "wa_today": bucket["wa"],
        "average_difficulty_today": avg_difficulty,
        "solved_last_7d": len(week_ac),
        "today": today_local,
        "recent_submissions": submissions[:30],
    }


# ---------------------------------------------------------------- history

@app.get("/api/backfill/{handle}")
def backfill_history(handle: str, db: Session = Depends(get_db)):
    """Fill daily_stats for every missing day since the last successful backfill."""
    today = utcnow().date()
    today_str = today.strftime("%Y-%m-%d")

    profile = db.query(models.UserProfile).filter(models.UserProfile.cf_handle == handle).first()
    if profile and profile.last_backfill_date:
        gap_days = (today - datetime.strptime(profile.last_backfill_date, "%Y-%m-%d").date()).days
    else:
        gap_days = 5  # first-time users

    if gap_days <= 0:
        return {"handle": handle, "message": "Already up to date.", "backfilled_dates": [], "summary": []}
    gap_days = min(gap_days, 30)

    target_dates = [(today - timedelta(days=i)).strftime("%Y-%m-%d") for i in range(1, gap_days + 1)]
    existing = {r.date for r in db.query(models.DailyStats.date).filter(
        models.DailyStats.handle == handle, models.DailyStats.date.in_(target_dates)).all()}
    missing = [d for d in target_dates if d not in existing]

    if not missing:
        if profile:
            profile.last_backfill_date = today_str
            commit_safely(db)
        return {"handle": handle, "message": "All recent days already backfilled.", "backfilled_dates": [], "summary": []}

    subs, covered = fetch_covering(handle, min(missing), start_count=min(gap_days * 40, 1000))
    if not subs:
        return {"handle": handle, "message": "No submissions found.", "backfilled_dates": [], "summary": []}

    buckets = daily_buckets(subs, set(missing))
    oldest = day_str(min(s.get("creationTimeSeconds", 0) for s in subs))
    # Never persist zeros for days the fetched window did not reach
    writable = [d for d in missing if covered or d > oldest]
    for d in writable:
        save_stats(db, handle, d, buckets[d])
    if profile and covered:
        profile.last_backfill_date = today_str
    commit_safely(db)

    return {
        "handle": handle,
        "backfilled_dates": writable,
        "summary": [{"date": d, "ac": len(buckets[d]["ac"]), "wa": buckets[d]["wa"],
                     "avg_difficulty": avg(buckets[d]["ratings"])} for d in writable],
    }


@app.exception_handler(SQLAlchemyError)
def db_unavailable(request, exc):
    logger.error("database error: %s", type(exc).__name__)
    return JSONResponse(status_code=503, content={"detail": "Database unavailable. History and logs need DATABASE_URL to point at a working database."})


@app.get("/api/history")
def get_history(handle: str, db: Session = Depends(get_db)):
    try:
        backfill_history(handle, db)
    except Exception as e:
        db.rollback()  # leave the session usable for the query below
        logger.warning("backfill skipped for %s: %s", handle, e)

    return db.query(models.DailyStats).filter(models.DailyStats.handle == handle) \
             .order_by(models.DailyStats.date.desc()).all()


@app.get("/api/history/{date}")
def get_history_detail(date: str, handle: str, db: Session = Depends(get_db)):
    valid_date(date)
    if date > utcnow().strftime("%Y-%m-%d"):
        raise HTTPException(status_code=400, detail="Date is in the future")

    stats = db.query(models.DailyStats).filter(models.DailyStats.date == date,
                                               models.DailyStats.handle == handle).first()
    solved = []
    try:
        subs, covered = fetch_covering(handle, date, start_count=300)
        b = daily_buckets(subs, {date})[date]
        if not stats and covered:
            save_stats(db, handle, date, b)
            commit_safely(db)
            stats = db.query(models.DailyStats).filter(models.DailyStats.date == date,
                                                       models.DailyStats.handle == handle).first()
        seen = set()
        for s in sorted(subs, key=lambda s: s.get("creationTimeSeconds", 0)):
            if day_str(s.get("creationTimeSeconds", 0)) != date or s.get("verdict") != "OK":
                continue
            k = problem_key(s)
            if k in seen:
                continue
            seen.add(k)
            p = s.get("problem", {})
            solved.append({"id": k, "name": p.get("name"), "rating": p.get("rating"), "tags": p.get("tags", [])})
    except HTTPException:
        pass  # keep whatever is cached; the UI still shows logs

    logs = db.query(models.ProblemLog).filter(models.ProblemLog.solved_date == date,
                                              models.ProblemLog.handle == handle).all()
    return {"date": date, "stats": stats, "logs": logs, "solved_problems": solved}


@app.post("/api/logs", response_model=schemas.ProblemLogResponse)
def create_problem_log(log_in: schemas.ProblemLogCreate, db: Session = Depends(get_db)):
    valid_date(log_in.solved_date)
    db_log = models.ProblemLog(**log_in.model_dump())
    db.add(db_log)
    db.commit()
    db.refresh(db_log)
    return db_log


# --------------------------------------------------------------- insights

@app.get("/api/insights")
def get_insights(handle: str, tz: int = Query(0, ge=-840, le=840), db: Session = Depends(get_db)):
    """Deep analytics: rating trajectory, tag strengths/weaknesses, streaks, heatmap,
    stuck problems, recommendations and your own mistake-log breakdown."""
    HIST_CAP = 10000
    with ThreadPoolExecutor(max_workers=4) as ex:
        f_user = ex.submit(cf_client.get_user_info, handle)
        f_subs = ex.submit(cf_client.get_all_submissions, handle, HIST_CAP)
        f_rat = ex.submit(cf_client.get_user_rating, handle)
        f_set = ex.submit(cf_client.get_problemset)
        user = cf_call(f_user.result)
        if not user:
            raise HTTPException(status_code=404, detail=f"Codeforces handle '{handle}' not found.")
        subs = cf_call(f_subs.result)
        try:
            rating_hist = f_rat.result()
        except cf_client.CFError:
            rating_hist = []
        try:
            problemset = f_set.result()
        except cf_client.CFError:
            problemset = {"problems": [], "problemStatistics": []}

    data = build_insights(subs, rating_hist, problemset, user, tz)
    data["totals"]["history_truncated"] = len(subs) >= HIST_CAP

    canon = user.get("handle", handle)
    cats = defaultdict(int)
    try:
        for log in db.query(models.ProblemLog).filter(models.ProblemLog.handle.in_({handle, canon})).all():
            cats[log.mistake_category or "NONE"] += 1
    except SQLAlchemyError as e:
        db.rollback()
        logger.warning("DB unavailable, mistake breakdown skipped: %s", type(e).__name__)
    data["mistake_categories"] = sorted(({"category": k, "count": v} for k, v in cats.items()),
                                        key=lambda x: -x["count"])
    return data


# ---------------------------------------------------------------- revisit

REVISIT_FROM_DAYS = 5   # a problem becomes due this many days after it was added...
REVISIT_UNTIL_DAYS = 7  # ...and stays due until this many days after
_CYRILLIC_RE = re.compile(r"[\u0400-\u04FF]")

_GROUP_PROBLEM_URL_RE = re.compile(
    r"^(?:https?://)?(?:(?:www|m\d*)\.)?codeforces\.com/"
    r"group/([A-Za-z0-9]+)/contest/(\d+)/problem/([A-Za-z][A-Za-z0-9]{0,2})(?:/?(?:[?#]|$))",
    re.IGNORECASE,
)
_PROBLEM_URL_RES = [
    re.compile(
        r"^(?:https?://)?(?:(?:www|m\d*)\.)?codeforces\.com/"
        r"(?:contest|gym)/(\d+)/problem/([A-Za-z][A-Za-z0-9]{0,2})(?:/?(?:[?#]|$))",
        re.IGNORECASE,
    ),
    re.compile(
        r"^(?:https?://)?(?:(?:www|m\d*)\.)?codeforces\.com/"
        r"problemset/problem/(\d+)/([A-Za-z][A-Za-z0-9]{0,2})(?:/?(?:[?#]|$))",
        re.IGNORECASE,
    ),
]


def _is_group_url(url: Optional[str]) -> bool:
    return bool(url and url.startswith("https://codeforces.com/group/"))


def normalize_revisit_handle(handle: str) -> str:
    h = (handle or "").strip().lower()
    if not h:
        raise HTTPException(status_code=400, detail="Handle is required.")
    return h


def parse_problem_url(url: str):
    """Returns (contest_id, index, canonical_url) from a Codeforces problem link, or None."""
    s = (url or "").strip()
    m = _GROUP_PROBLEM_URL_RE.match(s)
    if m:
        gid, cid, idx = m.group(1), int(m.group(2)), m.group(3).upper()
        if cid <= 0:
            return None
        return cid, idx, f"https://codeforces.com/group/{gid}/contest/{cid}/problem/{idx}"
    for rx in _PROBLEM_URL_RES:
        m = rx.match(s)
        if m:
            cid, idx = int(m.group(1)), m.group(2).upper()
            if cid <= 0:
                return None
            if cid >= GYM_MIN_ID:
                canon_url = f"https://codeforces.com/gym/{cid}/problem/{idx}"
            else:
                canon_url = f"https://codeforces.com/problemset/problem/{cid}/{idx}"
            return cid, idx, canon_url
    return None


def _find_active_revisit(db: Session, norm_handle: str, pid: str, canon_url: str,
                         exclude_id: Optional[int] = None) -> Optional[models.RevisitProblem]:
    q = db.query(models.RevisitProblem).filter(
        func.lower(models.RevisitProblem.handle) == norm_handle,
        models.RevisitProblem.done.is_not(True),
    )
    if _is_group_url(canon_url):
        q = q.filter(models.RevisitProblem.url == canon_url)
    else:
        q = q.filter(
            models.RevisitProblem.problem_id == pid,
            or_(
                models.RevisitProblem.url.is_(None),
                ~models.RevisitProblem.url.startswith("https://codeforces.com/group/"),
            ),
        )
    if exclude_id is not None:
        q = q.filter(models.RevisitProblem.id != exclude_id)
    return q.first()


def revisit_view(row: models.RevisitProblem, today: str) -> dict:
    added = datetime.strptime(row.added_date, "%Y-%m-%d").date()
    age = (datetime.strptime(today, "%Y-%m-%d").date() - added).days
    if row.done:
        state = "done"
    elif age < REVISIT_FROM_DAYS:
        state = "upcoming"
    elif age <= REVISIT_UNTIL_DAYS:
        state = "due"
    else:
        state = "missed"
    return {
        "id": row.id, "problem_id": row.problem_id, "contest_id": row.contest_id, "index": row.problem_index,
        "name": row.name or row.problem_id, "rating": row.rating,
        "tags": [t for t in (row.tags or "").split(",") if t], "url": row.url, "note": row.note,
        "added_date": row.added_date, "age_days": age, "state": state,
        "due_from": (added + timedelta(days=REVISIT_FROM_DAYS)).isoformat(),
        "due_until": (added + timedelta(days=REVISIT_UNTIL_DAYS)).isoformat(),
        "days_left": REVISIT_UNTIL_DAYS - age, "done_date": row.done_date,
    }


@app.post("/api/revisit")
def add_revisit(body: schemas.RevisitCreate, db: Session = Depends(get_db)):
    norm_handle = normalize_revisit_handle(body.handle)
    parsed = parse_problem_url(body.url)
    if not parsed:
        raise HTTPException(status_code=400, detail="That doesn't look like a Codeforces problem link "
                            "(e.g. https://codeforces.com/problemset/problem/1800/C).")
    cid, idx, canon_url = parsed
    pid = f"{cid}{idx}"
    today = day_str(int(time.time()), body.tz)

    existing = _find_active_revisit(db, norm_handle, pid, canon_url)
    if existing:
        raise HTTPException(status_code=409, detail=f"{pid} is already in your revisit list (added {existing.added_date}).")

    name = rating = tags = None
    if not _is_group_url(canon_url) and cid < GYM_MIN_ID:
        try:  # best-effort enrichment; the link alone is enough
            for p in cf_client.get_problemset().get("problems", []):
                if p.get("contestId") == cid and (p.get("index") or "").upper() == idx:
                    name, rating, tags = p.get("name"), p.get("rating"), ",".join(p.get("tags", []))
                    break
        except cf_client.CFError:
            pass

    note = (body.note or "").strip() or None
    row = models.RevisitProblem(
        handle=norm_handle, problem_id=pid, contest_id=cid, problem_index=idx, name=name, rating=rating, tags=tags,
        url=canon_url, note=note, added_date=today, done=False)
    db.add(row)
    db.commit()
    db.refresh(row)
    return revisit_view(row, today)


def _repair_non_english_revisits(db: Session, rows: list):
    """Refresh stored official revisit rows whose title was previously saved in Cyrillic."""
    stale = [
        r for r in rows
        if r.name and _CYRILLIC_RE.search(r.name)
        and not _is_group_url(r.url) and (r.contest_id or 0) < GYM_MIN_ID
    ]
    if not stale:
        return
    try:
        problems = cf_client.get_problemset().get("problems", [])
    except cf_client.CFError:
        return
    by_key = {
        (p.get("contestId"), (p.get("index") or "").upper()): p
        for p in problems
    }
    changed = False
    for r in stale:
        p = by_key.get((r.contest_id, (r.problem_index or "").upper()))
        if not p:
            continue
        eng_name = p.get("name")
        if eng_name and not _CYRILLIC_RE.search(eng_name):
            r.name = eng_name
            if r.rating is None and p.get("rating") is not None:
                r.rating = p.get("rating")
            if not r.tags and p.get("tags"):
                r.tags = ",".join(p.get("tags", []))
            changed = True
    if changed:
        try:
            db.commit()
        except SQLAlchemyError:
            db.rollback()


@app.get("/api/revisit")
def list_revisit(handle: str, tz: int = Query(0, ge=-840, le=840), db: Session = Depends(get_db)):
    norm_handle = normalize_revisit_handle(handle)
    today = day_str(int(time.time()), tz)
    rows = db.query(models.RevisitProblem).filter(
        func.lower(models.RevisitProblem.handle) == norm_handle
    ).order_by(models.RevisitProblem.added_date.asc(), models.RevisitProblem.id.asc()).all()
    _repair_non_english_revisits(db, rows)
    groups = {"due": [], "upcoming": [], "missed": [], "done": []}
    for r in rows:
        v = revisit_view(r, today)
        groups[v["state"]].append(v)
    groups["due"].sort(key=lambda v: (v["days_left"], v["added_date"], v["id"]))  # most urgent first
    groups["missed"].reverse()
    groups["done"].sort(key=lambda v: (v["done_date"] or "", v["id"]), reverse=True)
    groups["done"] = groups["done"][:20]
    groups["counts"] = {k: len(groups[k]) for k in ("due", "upcoming", "missed", "done")}
    groups["window"] = {"from": REVISIT_FROM_DAYS, "until": REVISIT_UNTIL_DAYS}
    return groups


def _own_revisit(db: Session, rid: int, handle: str) -> models.RevisitProblem:
    norm_handle = normalize_revisit_handle(handle)
    row = db.query(models.RevisitProblem).filter(
        models.RevisitProblem.id == rid,
        func.lower(models.RevisitProblem.handle) == norm_handle,
    ).first()
    if not row:
        raise HTTPException(status_code=404, detail="Not found")
    return row


@app.post("/api/revisit/{rid}/done")
def finish_revisit(rid: int, handle: str, tz: int = Query(0, ge=-840, le=840), db: Session = Depends(get_db)):
    row = _own_revisit(db, rid, handle)
    if not row.done or not row.done_date:
        row.done = True
        row.done_date = day_str(int(time.time()), tz)
        db.commit()
    return revisit_view(row, row.done_date)


@app.post("/api/revisit/{rid}/reopen")
def reopen_revisit(rid: int, handle: str, tz: int = Query(0, ge=-840, le=840), db: Session = Depends(get_db)):
    """Restart the 5-7 day window from today (use for a missed or re-failed problem)."""
    norm_handle = normalize_revisit_handle(handle)
    row = _own_revisit(db, rid, norm_handle)
    if row.done:
        existing = _find_active_revisit(db, norm_handle, row.problem_id, row.url, exclude_id=row.id)
        if existing:
            raise HTTPException(status_code=409, detail=f"{row.problem_id} is already in your active revisit list (added {existing.added_date}).")
    row.done, row.done_date = False, None
    row.added_date = day_str(int(time.time()), tz)
    db.commit()
    return revisit_view(row, row.added_date)


@app.delete("/api/revisit/{rid}")
def delete_revisit(rid: int, handle: str, db: Session = Depends(get_db)):
    db.delete(_own_revisit(db, rid, handle))
    db.commit()
    return {"deleted": rid}


# --------------------------------------------------------------- contests

def sync_contests(db: Session):
    """Store recent finished official rounds (Div1/2/3/4, Educational, Global...). Runs inline:
    background tasks are unreliable on serverless once the response is sent."""
    global _last_contest_sync
    try:
        contests = cf_client.get_contest_list(gym=False)
        now = time.time()
        finished = [c for c in contests
                    if c.get("phase") == "FINISHED" and c.get("type") in ("CF", "ICPC")
                    and c.get("startTimeSeconds", 0) < now][:20]
        known = {r.id for r in db.query(models.CodeforcesContest.id).filter(
            models.CodeforcesContest.id.in_([c["id"] for c in finished])).all()}
        for c in finished:
            if c["id"] not in known:
                db.add(models.CodeforcesContest(id=c["id"], name=c["name"],
                                                start_time_seconds=c.get("startTimeSeconds", 0),
                                                phase=c.get("phase")))
        commit_safely(db)
        _last_contest_sync = now
    except Exception as e:
        db.rollback()
        logger.warning("contest sync failed: %s", e)


@app.get("/api/contests/tracker")
def get_contest_tracker(handle: str = Query("Gavy0037"), limit: int = Query(8, ge=1, le=30),
                        db: Session = Depends(get_db)):
    try:
        has_rows = db.query(models.CodeforcesContest.id).first() is not None
        if not has_rows or time.time() - _last_contest_sync > CONTEST_SYNC_COOLDOWN:
            sync_contests(db)
        latest = db.query(models.CodeforcesContest).order_by(
            models.CodeforcesContest.start_time_seconds.desc()).limit(limit).all()
    except SQLAlchemyError as e:  # DB down: use Codeforces' (cached) contest list directly
        db.rollback()
        logger.warning("DB unavailable, tracker using live contest list: %s", type(e).__name__)
        now = time.time()
        live = [c for c in cf_call(cf_client.get_contest_list, False)
                if c.get("phase") == "FINISHED" and c.get("type") in ("CF", "ICPC") and c.get("startTimeSeconds", 0) < now][:limit]
        latest = [models.CodeforcesContest(id=c["id"], name=c["name"], start_time_seconds=c.get("startTimeSeconds", 0),
                                           phase=c.get("phase")) for c in live]
    submissions = cf_call(cf_client.get_all_submissions, handle, 10000)
    try:
        problemset = cf_client.get_problemset()
    except cf_client.CFError:
        problemset = {"problems": []}

    by_contest = defaultdict(dict)  # contestId -> index -> rating
    for p in problemset.get("problems", []):
        by_contest[p.get("contestId")][p.get("index")] = p.get("rating")

    wanted = {c.id for c in latest}
    info = {c.id: {"subs": defaultdict(lambda: {"ok": False, "ok_live": False}), "types": set()} for c in latest}
    for s in submissions:
        cid = s.get("contestId")
        if cid not in wanted:
            continue
        idx = s.get("problem", {}).get("index", "")
        ptype = s.get("author", {}).get("participantType", "")
        e = info[cid]["subs"][idx]
        info[cid]["types"].add(ptype)
        if s.get("verdict") == "OK":
            e["ok"] = True
            if ptype == "CONTESTANT":
                e["ok_live"] = True

    results = []
    for c in latest:
        d = info[c.id]
        subs_by_idx = d["subs"]
        if "CONTESTANT" in d["types"]:
            part = "REAL"
        elif "VIRTUAL" in d["types"]:
            part = "VIRTUAL"
        elif subs_by_idx:
            part = "PRACTICE"
        else:
            part = "UNATTEMPTED"

        # Focus problem: C (or C1/C2 split)
        c_idx = [i for i in subs_by_idx if re.fullmatch(r"C\d*", i)]
        c_attempted = bool(c_idx)
        c_solved = c_attempted and all(subs_by_idx[i]["ok"] for i in c_idx)
        # C1 solved but C2 never submitted still counts as unsolved when the split exists
        if c_attempted and any(re.fullmatch(r"C\d", i) for i in c_idx) and "C1" in c_idx and "C2" not in c_idx:
            c_solved = False
        if c_solved:
            status = "Solved" if all(subs_by_idx[i]["ok_live"] for i in c_idx) else "Upsolved"
        elif c_attempted:
            status = "Attempted but Failed"
        else:
            status = "Not Attempted"

        ratings = by_contest.get(c.id, {})
        indexes = sorted(set(ratings) | set(subs_by_idx))
        problems = [{"index": i, "rating": ratings.get(i),
                     "status": ("SOLVED_LIVE" if subs_by_idx[i]["ok_live"] else "SOLVED" if subs_by_idx[i]["ok"]
                                else "ATTEMPTED") if i in subs_by_idx else "UNTOUCHED"} for i in indexes]
        results.append({
            "contest_id": c.id,
            "contest_name": c.name,
            "start_time": c.start_time_seconds,
            "submitted_problems": sorted(subs_by_idx),
            "problems": problems,
            "solved_count": sum(1 for p in problems if p["status"].startswith("SOLVED")),
            "total_problems": len(indexes) if ratings else None,
            "c_status": status,
            "c_solved": c_solved,
            "participation_type": part,
        })
    return results


# Serve Frontend static files
frontend_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "frontend")
if os.path.exists(frontend_path):
    app.mount("/", StaticFiles(directory=frontend_path, html=True), name="frontend")
