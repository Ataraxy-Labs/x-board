"""Refresh the board from free public sources; no X API key or login needed.

Each run reads the latest tweet ids from each account's signed-out x.com page,
remembers every id it has ever seen in data/tweets.json, refreshes the stats of
the tweets from the last 7 days through api.fxtwitter.com, and writes
site/board.json for the page.
"""

import json, re, time, urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).parent
ACCOUNTS = json.loads((ROOT / "accounts.json").read_text())
TWEETS = ROOT / "data/tweets.json"
HISTORY = ROOT / "data/history.json"
BOARD = ROOT / "site/board.json"
WEEK = 7 * 86400
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"


def get(url, as_json=True):
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            body = urllib.request.urlopen(req, timeout=25).read().decode()
            return json.loads(body) if as_json else body
        except Exception as e:
            err = e
            time.sleep(2 * (attempt + 1))
    print(f"  failed {url}: {err}")
    return None


def posted_at(tweet_id):
    return ((int(tweet_id) >> 22) + 1288834974657) / 1000


def load(path, default):
    return json.loads(path.read_text()) if path.exists() else default


def profile(h):
    """Name, photo and followers from fxtwitter, or vxtwitter if that fails ({} when both do)."""
    u = (get(f"https://api.fxtwitter.com/{h}") or {}).get("user") or {}
    if u.get("avatar_url"):
        return {"name": u.get("name"), "avatar": u["avatar_url"], "followers": u.get("followers")}
    v = get(f"https://api.vxtwitter.com/{h}") or {}
    if v.get("profile_image_url"):
        return {"name": v.get("name"), "avatar": v["profile_image_url"], "followers": v.get("followers_count")}
    return {}


def main():
    now = time.time()
    tweets = load(TWEETS, {})
    history = load(HISTORY, [])
    profiles = {}

    for acct in ACCOUNTS:
        h = acct["handle"]
        page = get(f"https://x.com/{h}", as_json=False) or ""
        ids = set(re.findall(rf"/{h}/status/(\d{{15,20}})", page, re.I))
        new = [i for i in ids if i not in tweets]
        for i in ids:
            tweets.setdefault(i, {"handle": h})
        print(f"{h}: {len(ids)} on page, {len(new)} new")
        profiles[h] = profile(h)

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
