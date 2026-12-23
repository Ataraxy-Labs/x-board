"""Refresh the board from free public sources; no X API key or login needed.

Each run reads each account's last week of tweets from fxtwitter's timeline
(x.com no longer shows tweets to signed-out visitors), remembers every id it has ever seen in data/tweets.json, refreshes the stats of
the tweets from the last 7 days through api.fxtwitter.com, and writes
site/board.json for the page.
"""

import json, time, urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).parent
ACCOUNTS = json.loads((ROOT / "accounts.json").read_text())
TWEETS = ROOT / "data/tweets.json"
HISTORY = ROOT / "data/history.json"
BOARD = ROOT / "site/board.json"
WEEK = 7 * 86400
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"


def get(url, tries=3):
    for attempt in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            body = urllib.request.urlopen(req, timeout=25).read().decode()
            return json.loads(body)
        except Exception as e:
            err = e
            time.sleep(min(2 * (attempt + 1), 6))
    print(f"  failed {url[:90]}: {err}", flush=True)
    return None


def posted_at(tweet_id):
    return ((int(tweet_id) >> 22) + 1288834974657) / 1000


def load(path, default):
    return json.loads(path.read_text()) if path.exists() else default


def timeline(h, now):
    """The account's own tweets from the last week, or None if any page could not be read."""
    mine, cursor = [], ""
    for _ in range(15):
        # this endpoint fails at random, often for minutes, so keep asking until the deadline
        page = None
        while not (page and page.get("results")):
            if time.time() > now + 480:
                return None
            page = get(f"https://api.fxtwitter.com/2/profile/{h}/statuses" + (f"?cursor={quote(cursor)}" if cursor else ""), tries=1)
        own = [t for t in page["results"] if t["author"]["screen_name"].lower() == h.lower()]
        mine += own
        cursor = (page.get("cursor") or {}).get("bottom")
        if not cursor or (own and now - posted_at(own[-1]["id"]) > WEEK):
            break
    return mine


def main():
    now = time.time()
    tweets = load(TWEETS, {})
    history = load(HISTORY, [])
    profiles = {}

    handles = [a["handle"] for a in ACCOUNTS]
    with ThreadPoolExecutor(4) as pool:
        found = dict(zip(handles, pool.map(lambda h: timeline(h, now), handles)))
    # one stale account would make the race unfair, so keep the last good board instead
    missing = [h for h in handles if not found[h]]
    if missing:
        raise SystemExit(f"could not read the timeline of {', '.join(missing)}; board left as it was")

    for h in handles:
        ids = {t["id"] for t in found[h]}
        new = [i for i in ids if i not in tweets]
        for i in ids:
            tweets.setdefault(i, {"handle": h})
        print(f"{h}: {len(ids)} on timeline, {len(new)} new")
        a = found[h][0]["author"]
        profiles[h] = {"name": a.get("name"), "avatar": a.get("avatar_url"), "followers": a.get("followers")}

    recent = [i for i in tweets if now - posted_at(i) < WEEK]

    def refresh(i):
        t = (get(f"https://api.fxtwitter.com/{tweets[i]['handle']}/status/{i}") or {}).get("tweet")
        if t:
            tweets[i].update(
                likes=t.get("likes") or 0, reposts=t.get("retweets") or 0,
                replies=t.get("replies") or 0, quotes=t.get("quotes") or 0,
                bookmarks=t.get("bookmarks") or 0, views=t.get("views") or 0,
                text=(t.get("text") or "")[:140], checked=int(now))

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(refresh, recent))

    before = {r["handle"]: r for r in load(BOARD, {}).get("rows", [])}
    rows = []
    for acct in ACCOUNTS:
        h = acct["handle"]
        mine = [(i, tweets[i]) for i in recent if tweets[i]["handle"] == h and "likes" in tweets[i]]
        eng = lambda t: t["likes"] + t["reposts"] + t["replies"] + t["quotes"] + t["bookmarks"]
        days = [0] * 7
        for i, t in mine:
            days[min(6, int((now - posted_at(i)) // 86400))] += eng(t)
        total = sum(eng(t) for _, t in mine)
        views = sum(t["views"] for _, t in mine)
        best = max(mine, key=lambda x: eng(x[1]), default=None)
        # a profile source that fails must not blank the photo: keep what the board showed last time
        p = profiles.get(h) or {}
        was = before.get(h, {})
        rows.append({
            "handle": h,
            "name": p.get("name") or acct.get("name") or was.get("name") or h,
            "avatar": (p.get("avatar") or "").replace("_normal", "_400x400") or was.get("avatar") or acct.get("avatar", ""),
            "followers": p.get("followers") if p.get("followers") is not None else was.get("followers"),
            "engagements": total, "impressions": views, "posts": len(mine),
            "rate": round(100 * total / views, 2) if views else 0,
            "days": days[::-1],
            "best": {"id": best[0], "engagements": eng(best[1]), "text": best[1].get("text", "")} if best else None,
        })

    rows.sort(key=lambda r: -r["engagements"])
    ranks = {r["handle"]: n + 1 for n, r in enumerate(rows)}

    # Rank change against the snapshot taken about a day ago.
    day_ago = [s for s in history if now - s["t"] >= 86400]
    before = day_ago[-1]["ranks"] if day_ago else {}
    for r in rows:
        r["rank"] = ranks[r["handle"]]
        r["move"] = (before.get(r["handle"], r["rank"]) - r["rank"]) if before else 0

    history.append({"t": int(now), "ranks": ranks, "eng": {r["handle"]: r["engagements"] for r in rows}})
    history = [s for s in history if now - s["t"] < 8 * 86400]

    # Forget tweets older than 30 days so the file stays small.
    tweets = {i: t for i, t in tweets.items() if now - posted_at(i) < 30 * 86400}

    TWEETS.write_text(json.dumps(tweets, indent=1, sort_keys=True))
    HISTORY.write_text(json.dumps(history))
    BOARD.write_text(json.dumps({"updated": int(now), "rows": rows}, indent=1))
    for r in rows:
        print(f"#{r['rank']} {r['handle']}: {r['engagements']} eng, {r['impressions']} views, {r['posts']} posts")


if __name__ == "__main__":
    main()
