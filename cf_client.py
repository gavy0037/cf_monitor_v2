"""Thin, polite client for the Codeforces API (https://codeforces.com/api).

Design notes
- Codeforces asks for at most ~1 request / 2s. We serialise calls through a
  small throttle, retry on "call limit"/5xx with backoff, and cache responses
  in memory with per-method TTLs so a dashboard load costs few real calls.
- Errors are typed: CFNotFound (bad handle/contest) vs CFUnavailable (API
  down / rate limited) so callers never confuse "API is down" with "no data".
- Set MOCK_CF_API=true for offline load testing (see locustfile.py).
"""
import json
import logging
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

logger = logging.getLogger(__name__)

API_ROOT = "https://codeforces.com/api/"
MIN_INTERVAL = 0.3     # seconds between real requests (CF guideline is 2s; caching + few calls per page cover it; kept low for serverless time limits)
MAX_RETRIES = 3
GYM_MIN_ID = 100000    # contest ids >= this are gym contests

# method -> cache TTL seconds
TTL = {
    "user.info": 300,
    "user.status": 60,
    "user.rating": 600,
    "contest.list": 600,
    "problemset.problems": 6 * 3600,
}


class CFError(Exception):
    pass


class CFNotFound(CFError):
    pass


class CFUnavailable(CFError):
    pass


_lock = threading.Lock()
_last_call = 0.0
_cache: dict = {}
_cache_lock = threading.Lock()


def _throttle():
    global _last_call
    with _lock:
        wait = MIN_INTERVAL - (time.monotonic() - _last_call)
        if wait > 0:
            time.sleep(wait)
        _last_call = time.monotonic()


def _mock(method: str, params: dict):
    now = int(time.time())
    if method == "user.info":
        return [{"handle": params.get("handles", "mock_user").split(";")[0], "rating": 1500,
                 "maxRating": 1600, "rank": "specialist", "maxRank": "expert"}]
    if method == "user.status":
        subs = []
        for i in range(20):
            subs.append({
                "id": i, "creationTimeSeconds": now - (i // 2) * 86400,
                "problem": {"contestId": 123, "index": "AB"[i % 2], "name": f"Mock {i % 2}",
                            "rating": 800 + 200 * (i % 2), "tags": ["math", "greedy"]},
                "verdict": "OK" if i % 2 == 0 else "WRONG_ANSWER",
                "programmingLanguage": "C++20", "author": {"participantType": "CONTESTANT"},
                "contestId": 123, "relativeTimeSeconds": 600,
            })
        return subs
    if method == "user.rating":
        return [{"contestId": 123, "contestName": "Mock Contest 1", "rank": 100, "oldRating": 1400,
                 "newRating": 1500, "ratingUpdateTimeSeconds": now - 86400}]
    if method == "contest.list":
        return [{"id": 123, "name": "Mock Contest 1", "startTimeSeconds": now - 86400,
                 "phase": "FINISHED", "type": "CF"}]
    if method == "problemset.problems":
        return {"problems": [], "problemStatistics": []}
    raise CFUnavailable(f"mock not implemented for {method}")


def call(method: str, **params):
    """Call a Codeforces API method and return its `result` (cached)."""
    params = {k: v for k, v in params.items() if v is not None}
    params.setdefault("lang", "en")
    key = (method, tuple(sorted(params.items())))
    ttl = TTL.get(method, 60)
    with _cache_lock:
        hit = _cache.get(key)
        if hit and time.time() - hit[0] < ttl:
            return hit[1]

    if os.environ.get("MOCK_CF_API") == "true":
        time.sleep(0.05)
        result = _mock(method, params)
    else:
        result = _fetch(method, params)

    with _cache_lock:
        _cache[key] = (time.time(), result)
        if len(_cache) > 500:  # crude bound
            for k in sorted(_cache, key=lambda k: _cache[k][0])[:100]:
                _cache.pop(k, None)
    return result


def _fetch(method: str, params: dict):
    url = API_ROOT + method + ("?" + urllib.parse.urlencode(params) if params else "")
    last_err = "unknown error"
    for attempt in range(MAX_RETRIES):
        _throttle()
        try:
            req = urllib.request.Request(
                url,
                headers={
                    "User-Agent": "cf-monitor/1.0",
                    "Accept-Language": "en-US,en;q=0.9",
                },
            )
            with urllib.request.urlopen(req, timeout=20) as resp:
                body = json.loads(resp.read().decode())
        except urllib.error.HTTPError as e:
            # CF returns JSON with a "comment" even on HTTP 400 (e.g. handle not found)
            try:
                body = json.loads(e.read().decode())
            except Exception:
                last_err = f"HTTP {e.code}"
                if e.code in (429, 502, 503, 504):
                    time.sleep(1.5 * (attempt + 1))
                    continue
                raise CFUnavailable(last_err)
        except Exception as e:  # network, timeout, bad JSON
            last_err = str(e)
            logger.warning("CF API %s attempt %d failed: %s", method, attempt + 1, e)
            time.sleep(1.0 * (attempt + 1))
            continue

        if body.get("status") == "OK":
            return body.get("result")
        comment = body.get("comment", "")
        if "limit exceeded" in comment.lower():
            last_err = comment
            time.sleep(2.0 * (attempt + 1))
            continue
        if "not found" in comment.lower() or "should contain" in comment.lower():
            raise CFNotFound(comment)
        raise CFUnavailable(comment or "Codeforces API returned FAILED")
    raise CFUnavailable(last_err)


# ---- Convenience wrappers -------------------------------------------------

def fetch_cf_api(endpoint: str) -> dict:
    """Backward-compatible wrapper: returns {"status", "result"|"comment"}."""
    method, _, qs = endpoint.partition("?")
    params = dict(urllib.parse.parse_qsl(qs))
    try:
        return {"status": "OK", "result": call(method, **params)}
    except CFError as e:
        return {"status": "FAILED", "comment": str(e)}


def get_user_info(handle: str) -> dict:
    """Returns the User object, or {} if the handle does not exist.
    Raises CFUnavailable if the API itself is down."""
    try:
        res = call("user.info", handles=handle, checkHistoricHandles="true")
    except CFNotFound:
        return {}
    return res[0] if res else {}


def get_user_status(handle: str, count: int = 100, start: int = 1) -> list:
    """Raises CFError on failure (so callers never cache empty data by mistake)."""
    return call("user.status", handle=handle, **{"from": start}, count=count) or []


def get_all_submissions(handle: str, max_count: int = 20000) -> list:
    """Full submission history, newest first (one call; CF has no hard page cap)."""
    return call("user.status", handle=handle, **{"from": 1}, count=max_count) or []


def get_user_rating(handle: str) -> list:
    return call("user.rating", handle=handle) or []


def get_contest_list(gym: bool = False) -> list:
    return call("contest.list", gym="true" if gym else "false") or []


def get_problemset() -> dict:
    """{"problems": [...], "problemStatistics": [...]}"""
    return call("problemset.problems") or {"problems": [], "problemStatistics": []}
