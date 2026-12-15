"""Pure functions that turn raw Codeforces data into insights (no I/O)."""
from collections import defaultdict
from datetime import datetime, timedelta, timezone

# Verdicts that are not a real failed attempt
NON_ATTEMPT = {None, "TESTING", "SKIPPED", "REJECTED"}
GYM_MIN_ID = 100000


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def is_fail(verdict) -> bool:
    return verdict != "OK" and verdict not in NON_ATTEMPT


def problem_key(sub: dict) -> str:
    p = sub.get("problem", {})
    return f"{p.get('contestId')}{p.get('index')}"


def day_str(ts: int, tz_offset_min: int = 0) -> str:
    return (datetime.fromtimestamp(ts, timezone.utc).replace(tzinfo=None)
            + timedelta(minutes=tz_offset_min)).strftime("%Y-%m-%d")


def daily_buckets(subs: list, dates: set, tz_offset_min: int = 0) -> dict:
    """{date: {"ac": set(problem ids), "wa": int, "ratings": [..]}} for the wanted dates.
    Average difficulty only counts rated problems (consistent everywhere)."""
    out = {d: {"ac": set(), "wa": 0, "ratings": []} for d in dates}
    for s in subs:
        d = day_str(s.get("creationTimeSeconds", 0), tz_offset_min)
        b = out.get(d)
        if b is None:
            continue
        v = s.get("verdict")
        pid = problem_key(s)
        if v == "OK":
            if pid not in b["ac"]:
                b["ac"].add(pid)
                r = s.get("problem", {}).get("rating")
                if r:
                    b["ratings"].append(r)
        elif is_fail(v):
            b["wa"] += 1
    return out


def avg(xs):
    return round(sum(xs) / len(xs), 1) if xs else 0.0


def rating_summary(history: list) -> dict:
    if not history:
        return {"contests": 0, "points": []}
    # A user's first contest has oldRating 0 (provisional start); exclude it from delta stats
    scored = [h for h in history if h["oldRating"] > 0] or history
    deltas = [h["newRating"] - h["oldRating"] for h in scored]
    best = max(scored, key=lambda h: h["newRating"] - h["oldRating"])
    worst = min(scored, key=lambda h: h["newRating"] - h["oldRating"])
    last = history[-1]
    recent = deltas[-5:]
    return {
        "contests": len(history),
        "points": [{"t": h["ratingUpdateTimeSeconds"], "r": h["newRating"], "c": h["contestName"],
                    "d": h["newRating"] - h["oldRating"], "rank": h["rank"]} for h in history],
        "peak": max(h["newRating"] for h in history),
        "lowest": min(h["newRating"] for h in history),
        "last_delta": deltas[-1],
        "last_contest": last["contestName"],
        "avg_delta_last5": round(sum(recent) / len(recent), 1),
        "best_gain": {"delta": best["newRating"] - best["oldRating"], "contest": best["contestName"]},
        "worst_loss": {"delta": worst["newRating"] - worst["oldRating"], "contest": worst["contestName"]},
        "best_rank": min(h["rank"] for h in history),
        "positive_rate": round(100 * sum(1 for d in deltas if d > 0) / len(deltas)),
    }


def streaks(active_days: set, today: str) -> dict:
    """Current and longest streak of consecutive days with at least one AC."""
    if not active_days:
        return {"current": 0, "longest": 0}
    days = sorted(datetime.strptime(d, "%Y-%m-%d").date() for d in active_days)
    longest = run = 1
    for a, b in zip(days, days[1:]):
        run = run + 1 if (b - a).days == 1 else 1
        longest = max(longest, run)
    t = datetime.strptime(today, "%Y-%m-%d").date()
    cur_day = t if t in set(days) else t - timedelta(days=1)  # streak is alive until the day ends
    cur, ds = 0, set(days)
    while cur_day in ds:
        cur += 1
        cur_day -= timedelta(days=1)
    return {"current": cur, "longest": longest}


def build_insights(subs: list, rating_hist: list, problemset: dict, user: dict,
                   tz_offset_min: int = 0) -> dict:
    now_ts = int(utcnow().replace(tzinfo=timezone.utc).timestamp())
    today = day_str(now_ts, tz_offset_min)
    cur_rating = user.get("rating", 0) or 0

    # Per-problem aggregation (skip gym submissions)
    probs: dict = {}
    for s in sorted(subs, key=lambda s: s.get("creationTimeSeconds", 0)):
        p = s.get("problem", {})
        if (p.get("contestId") or 0) >= GYM_MIN_ID or not p.get("contestId"):
            continue
        k = problem_key(s)
        e = probs.setdefault(k, {"id": k, "name": p.get("name"), "rating": p.get("rating"),
                                 "tags": p.get("tags", []), "contestId": p.get("contestId"),
                                 "index": p.get("index"), "fails": 0, "tries": 0,
                                 "solved": False, "first_ac_ts": None, "last_ts": 0,
                                 "solved_in_contest": False})
        v = s.get("verdict")
        ts = s.get("creationTimeSeconds", 0)
        e["last_ts"] = max(e["last_ts"], ts)
        if v == "OK":
            if not e["solved"]:
                e["solved"] = True
                e["first_ac_ts"] = ts
                e["solved_in_contest"] = s.get("author", {}).get("participantType") == "CONTESTANT"
        elif is_fail(v) and not e["solved"]:
            e["fails"] += 1
        if v not in NON_ATTEMPT:
            e["tries"] += 1

    solved = [p for p in probs.values() if p["solved"]]
    stuck = sorted((p for p in probs.values() if not p["solved"]), key=lambda p: -p["last_ts"])

    # Rating buckets
    buckets = defaultdict(int)
    for p in solved:
        buckets[p["rating"] or 0] += 1
    rating_dist = [{"rating": r, "count": c} for r, c in sorted(buckets.items()) if r]
    unrated_solved = buckets.get(0, 0)

    # Tag stats (problem level)
    tags = defaultdict(lambda: {"attempted": 0, "solved": 0, "ratings": [], "fails": 0})
    for p in probs.values():
        for t in p["tags"]:
            e = tags[t]
            e["attempted"] += 1
            e["fails"] += p["fails"]
            if p["solved"]:
                e["solved"] += 1
                if p["rating"]:
                    e["ratings"].append(p["rating"])
    tag_rows = [{"tag": t, "attempted": e["attempted"], "solved": e["solved"],
                 "solve_rate": round(100 * e["solved"] / e["attempted"]),
                 "avg_rating": round(sum(e["ratings"]) / len(e["ratings"])) if e["ratings"] else 0,
                 "fails": e["fails"]} for t, e in tags.items()]
    tag_rows.sort(key=lambda r: -r["solved"])
    # Weak tags: enough attempts, lowest solve rate
    weak = sorted((r for r in tag_rows if r["attempted"] >= 5), key=lambda r: (r["solve_rate"], -r["attempted"]))[:5]
    weak_names = {r["tag"] for r in weak}

    # Verdicts / languages / participation
    verdicts, langs = defaultdict(int), defaultdict(int)
    part = defaultdict(int)
    hours, weekdays = [0] * 24, [0] * 7
    ac_days = defaultdict(int)
    for s in subs:
        v = s.get("verdict")
        if v in NON_ATTEMPT:
            continue
        verdicts[v] += 1
        langs[s.get("programmingLanguage", "?")] += 1
        ts = s.get("creationTimeSeconds", 0)
        local = datetime.fromtimestamp(ts, timezone.utc).replace(tzinfo=None) + timedelta(minutes=tz_offset_min)
        hours[local.hour] += 1
        weekdays[local.weekday()] += 1
        if v == "OK":
            ac_days[local.strftime("%Y-%m-%d")] += 1
            part[s.get("author", {}).get("participantType", "?")] += 1
    top_langs = sorted(langs.items(), key=lambda x: -x[1])[:5]

    # Heatmap: last 26 weeks of AC submissions per day
    t0 = datetime.strptime(today, "%Y-%m-%d").date()
    heat = [{"date": (t0 - timedelta(days=i)).isoformat(),
             "ac": ac_days.get((t0 - timedelta(days=i)).isoformat(), 0)} for i in range(181, -1, -1)]

    # Weekly trend (last 12 weeks): unique problems first-solved + avg rating
    weekly = []
    for w in range(11, -1, -1):
        start, end = t0 - timedelta(days=7 * w + 6), t0 - timedelta(days=7 * w)
        ps = [p for p in solved if p["first_ac_ts"] and
              start <= datetime.strptime(day_str(p["first_ac_ts"], tz_offset_min), "%Y-%m-%d").date() <= end]
        rs = [p["rating"] for p in ps if p["rating"]]
        weekly.append({"week_start": start.isoformat(), "solved": len(ps), "avg_rating": avg(rs)})

    last30 = [p for p in solved if p["first_ac_ts"] and now_ts - p["first_ac_ts"] <= 30 * 86400]
    hardest = max((p for p in solved if p["rating"]), key=lambda p: p["rating"], default=None)

    # Recommendations: unsolved, in the growth zone, biased to weak tags, popular first
    attempted_ids = set(probs)
    stats = {(s.get("contestId"), s.get("index")): s.get("solvedCount", 0)
             for s in problemset.get("problemStatistics", [])}
    lo, hi = (cur_rating or 800), (cur_rating or 800) + 300
    cands = []
    for p in problemset.get("problems", []):
        r = p.get("rating")
        if not r or not (lo <= r <= hi) or (p.get("contestId") or 0) >= GYM_MIN_ID:
            continue
        pid = f"{p.get('contestId')}{p.get('index')}"
        if pid in attempted_ids or "*special" in p.get("tags", []):
            continue
        sc = stats.get((p.get("contestId"), p.get("index")), 0)
        weak_hit = len(weak_names & set(p.get("tags", [])))
        cands.append((weak_hit, sc, p))
    cands.sort(key=lambda c: (-c[0], -c[1]))
    recs = [{"id": f"{p['contestId']}{p['index']}", "contestId": p["contestId"], "index": p["index"],
             "name": p["name"], "rating": p["rating"], "tags": p.get("tags", []),
             "solved_by": sc, "targets_weak": bool(wh)} for wh, sc, p in cands[:10]]

    total_attempts = sum(verdicts.values())
    return {
        "handle": user.get("handle"),
        "today": today,
        "totals": {
            "solved": len(solved),
            "attempted_unsolved": len(stuck),
            "submissions": total_attempts,
            "ac_rate": round(100 * verdicts.get("OK", 0) / total_attempts) if total_attempts else 0,
            "solved_last_30d": len(last30),
            "avg_rating_last_30d": avg([p["rating"] for p in last30 if p["rating"]]),
            "avg_rating_all": avg([p["rating"] for p in solved if p["rating"]]),
            "first_try_rate": round(100 * sum(1 for p in solved if p["fails"] == 0) / len(solved)) if solved else 0,
            "solved_in_contest": sum(1 for p in solved if p["solved_in_contest"]),
            "unrated_solved": unrated_solved,
            "hardest": {"id": hardest["id"], "name": hardest["name"], "rating": hardest["rating"]} if hardest else None,
            "history_truncated": False,
        },
        "streak": streaks(set(ac_days), today),
        "rating": rating_summary(rating_hist),
        "rating_dist": rating_dist,
        "tags": tag_rows[:25],
        "weak_tags": weak,
        "verdicts": sorted(({"verdict": k, "count": v} for k, v in verdicts.items()), key=lambda x: -x["count"])[:8],
        "languages": [{"lang": k, "count": v} for k, v in top_langs],
        "participation": dict(part),
        "hours": hours,
        "weekdays": weekdays,
        "heatmap": heat,
        "weekly": weekly,
        "stuck": [{"id": p["id"], "name": p["name"], "rating": p["rating"], "tries": p["tries"],
                   "contestId": p["contestId"], "index": p["index"], "tags": p["tags"]} for p in stuck[:15]],
        "recommended": recs,
        "grind_zone": {"min": lo, "max": hi},
    }
