#!/usr/bin/env python3
"""Each channel's normal: the median views of its latest long-form uploads (or Shorts), and its subscribers.

  channel_baselines.py --serp F [--serp F2 ...] [--top 20] --out baselines.json
  channel_baselines.py --channel-id UC... [--channel-id UC... ...] --out baselines.json
  options: --max-videos 30  --max-pages N  --budget 1000  --refresh  --tab videos|shorts  --videos-out videos.json

A video is a breakout when it beats its own channel's median, not when its view count is large:
400k views is ordinary for a big channel and extraordinary for a channel whose videos get 500. So
niche research (youtube-demand niches.py) needs every ranking channel's median.

Read through the Data API, with the run's YouTube token (the step declares YOUTUBE_REFRESH_TOKEN): one
`channels.list` per 50 channels gives each one's title, subscribers and uploads playlist; then, per
channel, pages of its uploads playlist (`playlistItems.list`, 50 a page) and each page's videos
(`videos.list`, views, length and the player's frame). Cost: 1 unit per 50 channels and 2 units per
page; a channel whose latest 50 uploads hold --max-videos of the format costs 2. YouTube's public pages
are not read (the owner's decision of 2026-12-24).

Long-form or Short is a heuristic, since the API states no format: YouTube makes a Short of a square or
vertical video up to 3 minutes (up to 60 seconds before 2024-10-15, blog.youtube "Tall updates coming to
Shorts"). So a video counts as a Short when it is no longer than that and its frame, read from the
player's embed size, is square or vertical; longer, or horizontal, it is long-form. A short video whose
frame the API does not state is counted under `format_unknown`, in neither median. One second over the
limit still counts (the API's whole seconds can round a 3:00 Short up). A vertical video of under 3
minutes that its channel uploaded as a long one is counted a Short here; a publication's own `format`
(list-publications) is the fact where a reader has one. Live streams, past or scheduled, are counted
apart (`streams`), as the channel's Streams tab keeps them apart from its videos, and videos that are
not public are not read. A video the playlist lists on two pages (its pages can overlap at a boundary,
data_api.py's dry scans) is counted once.

The median is over the latest --max-videos uploads of the format as they are now, without dividing by
age: recent uploads have had less time, which lowers the median a little, so a multiple read against it
errs towards calling more breakouts. A channel with fewer than 5 read has no median a reader should
trust; niches.py skips it. Pages are read until --max-videos of the format are found, the playlist ends
(`complete`) or --max-pages is reached (default twice the pages --max-videos needs).

`--tab shorts` takes the Shorts instead (keep them in their own --out file). `--videos-out` also writes
every video read — channel, video_id, title, views, url, duration, published_at, format — as the flat
list youtube-metrics `swipe.py` takes, so one channel's own outliers can be ranked by its own median.
A channel already in --out without its videos is read again for it.

The output file is written after every channel and read back on the next run: channels already in it
are skipped (unless --refresh), so a run that stops can be continued. The run stops before a page that
would take it over --budget units, and at once when the Data API's quota is spent; it keeps what it has
and says so in `stopped`. A channel the API refuses (other than for the quota) is recorded under
`failed` and the run goes on.

Prints {"ok": true, "out", "wanted", "read", "skipped", "failed", "stopped", "quota"}. A refusal exits 2.
Standard library only: Python 3.11.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import statistics
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parents[3] / "lib"))
# The SERP is parsed exactly as youtube-demand reads it for competition, so both see the same top.
sys.path.insert(0, str(HERE.parents[2] / "youtube-demand" / "scripts"))

import _yt  # noqa: E402
import data_api  # noqa: E402
import yt_competition  # noqa: E402
from ytskills.common import Refusal, parse_datetime, run  # noqa: E402

CHANNEL_ID = re.compile(r"^UC[A-Za-z0-9_-]{22}$")
MIN_VIDEOS_FOR_MEDIAN = 5
SOURCE = "Data API: channels.list, the uploads playlist (playlistItems.list), videos.list"
# A Short's longest length: 3 minutes from 2024-10-15, 60 seconds before (blog.youtube, 2024-10-03).
SHORT_SECONDS, SHORT_SECONDS_BEFORE = 180, 60
THREE_MINUTE_SHORTS = datetime(2024, 10, 15, tzinfo=timezone.utc)
PAGE_UNITS = 2  # one playlistItems.list page and one videos.list call for its ids
ROUNDING_SECONDS = 1  # the API states whole seconds; a 3:00 Short can read PT3M1S


def video_format(row: dict[str, Any]) -> str | None:
    """"long", "short", or None when the API does not say enough (see the module's text: a heuristic)."""
    seconds = row.get("duration_s")
    if seconds is None:
        return None
    limit = SHORT_SECONDS
    if row.get("published_at"):
        try:
            if parse_datetime(row["published_at"]) < THREE_MINUTE_SHORTS:
                limit = SHORT_SECONDS_BEFORE
        except Refusal:
            pass
    if seconds > limit + ROUNDING_SECONDS:
        return "long"
    orientation = row.get("orientation")
    if orientation is None:
        return None
    return "long" if orientation == "horizontal" else "short"


def channels_from_serp(paths: list[str], top: int) -> list[str]:
    seen: dict[str, None] = {}
    for path in paths:
        try:
            tasks = yt_competition.serp_tasks(yt_competition.load_json(path), path)
        except yt_competition.Refusal as e:
            raise Refusal(str(e)) from None
        for task in tasks:
            for v in yt_competition.videos_from_serp(task["items"])[:top]:
                cid = v.get("channel_id")
                # A collaboration shows as "X and 2 more" with no single channel id; it has no baseline.
                if cid and CHANNEL_ID.match(cid):
                    seen.setdefault(cid)
    return list(seen)


class OverBudget(Exception):
    pass


def channel_facts(client: _yt.Client, ids: list[str], budget: int) -> dict[str, dict[str, Any]]:
    facts: dict[str, dict[str, Any]] = {}
    for batch in _yt.batches(ids, 50):
        if client.units + 1 > budget:
            raise OverBudget()
        page = client.data_api("channels", {"part": "snippet,statistics,contentDetails", "id": ",".join(batch),
                                            "maxResults": 50})
        for item in page.get("items", []):
            facts[item["id"]] = data_api.channel_row(item)
    return facts


def baseline(client: _yt.Client, facts: dict[str, Any], max_videos: int, max_pages: int, tab: str,
             budget: int) -> dict[str, Any]:
    want = "short" if tab == "shorts" else "long"
    channel_id, name = facts["channel_id"], facts.get("title")
    playlist = facts.get("uploads_playlist") or "UU" + channel_id[2:]
    videos: list[dict[str, Any]] = []
    counts = {"uploads_read": 0, "other_format": 0, "format_unknown": 0, "streams": 0}
    seen: set[str] = set()
    token, pages, complete = None, 0, False
    while len(videos) < max_videos and pages < max_pages:
        if client.units + PAGE_UNITS > budget:
            raise OverBudget()
        try:
            page = client.data_api("playlistItems", {"part": "contentDetails", "playlistId": playlist,
                                                     "maxResults": 50, "pageToken": token})
        except Refusal as e:
            if not isinstance(e, _yt.QuotaSpent) and "HTTP 404" in str(e):
                return {"error": f"the uploads playlist {playlist} was not found"}
            raise
        pages += 1
        ids = [it.get("contentDetails", {}).get("videoId") for it in page.get("items", [])]
        ids = [i for i in dict.fromkeys(ids) if i and i not in seen]
        seen.update(ids)
        items: dict[str, dict[str, Any]] = {}
        if ids:
            # The player's embed size is stated only when a bound is asked; it keeps the frame's proportions.
            # liveStreamingDetails costs nothing more and tells a past stream from an upload.
            answer = client.data_api("videos", {"part": "snippet,statistics,contentDetails,status,player,"
                                                        "liveStreamingDetails",
                                                "id": ",".join(ids), "maxResults": 50, "maxWidth": 1000})
            items = {it["id"]: it for it in answer.get("items", [])}
        for vid in ids:  # newest first, as the playlist lists them
            item = items.get(vid)
            if item is None:
                continue
            row = data_api.video_row(item)
            if row["privacy"] != "public" or row["live"] in ("live", "upcoming") or row["views"] is None:
                continue
            row.update(data_api.frame_row(item))
            counts["uploads_read"] += 1
            if item.get("liveStreamingDetails"):
                counts["streams"] += 1
                continue
            fmt = video_format(row)
            if fmt is None:
                counts["format_unknown"] += 1
            elif fmt != want:
                counts["other_format"] += 1
            elif len(videos) < max_videos:
                videos.append({"channel": name, "channel_title": name, "channel_id": channel_id,
                               "video_id": vid, "title": row["title"], "views": row["views"],
                               "duration": row["duration_s"], "published_at": row["published_at"],
                               "format": fmt, "orientation": row["orientation"],
                               "url": (f"https://www.youtube.com/shorts/{vid}" if fmt == "short"
                                       else f"https://www.youtube.com/watch?v={vid}")})
        token = page.get("nextPageToken")
        if not token:
            complete = True
            break
    views = [v["views"] for v in videos]
    row: dict[str, Any] = {"title": name, "videos": videos, "subscribers": facts.get("subscribers"),
                           "videos_read": len(views), "median_views": statistics.median(views) if views else None,
                           "views": views, **counts, "pages": pages, "complete": complete}
    notes = []
    if len(views) < MIN_VIDEOS_FOR_MEDIAN:
        notes.append(f"fewer than {MIN_VIDEOS_FOR_MEDIAN} uploads of the format read: no trustworthy median")
    if len(views) < max_videos and not complete:
        notes.append(f"stopped at --max-pages {max_pages} with uploads left")
    if notes:
        row["note"] = "; ".join(notes)
    return row


def load_existing(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        raise Refusal(f"{path} exists but cannot be read back ({e}); move it away or pass another --out") from None
    if not isinstance(doc, dict) or not isinstance(doc.get("channels"), dict):
        raise Refusal(f"{path} is not a channel_baselines output; pass another --out")
    if doc["channels"] and doc.get("source") != SOURCE:
        # A file read from public pages told the format by the page's tab; its rows are not extended.
        raise Refusal(f"{path} was read another way ({doc.get('source')!r}); pass another --out")
    return doc


def main(argv: list[str] | None = None) -> dict[str, Any]:
    p = argparse.ArgumentParser(prog="channel_baselines.py", description=__doc__.split("\n\n")[0],
                                formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    p.add_argument("--serp", action="append", default=[], help="DataForSEO YouTube SERP response (repeatable)")
    p.add_argument("--channel-id", action="append", default=[], help="a channel id UC... (repeatable)")
    p.add_argument("--top", type=int, default=yt_competition.TOP, help="top results read per SERP (default 20)")
    p.add_argument("--max-videos", type=int, default=30, help="latest uploads of the format per channel (default 30)")
    p.add_argument("--max-pages", type=int, help="most pages of 50 uploads read per channel "
                                                 "(default twice the pages --max-videos needs)")
    p.add_argument("--budget", type=int, default=1000, help="most Data API units this run may spend (default 1000)")
    p.add_argument("--out", required=True, help="baselines file; read back and extended on the next run")
    p.add_argument("--refresh", action="store_true", help="read channels already in --out again")
    p.add_argument("--tab", choices=["videos", "shorts"], default="videos",
                   help="the format whose median is taken: long-form videos (default) or Shorts")
    p.add_argument("--videos-out", help="also write every video read, as swipe.py's input list")
    a = p.parse_args(argv)
    if not a.serp and not a.channel_id:
        raise Refusal("pass --serp FILE or --channel-id UC...")
    bad = [c for c in a.channel_id if not CHANNEL_ID.match(c)]
    if bad:
        raise Refusal(f"not channel ids: {bad}")
    max_pages = a.max_pages if a.max_pages is not None else 2 * math.ceil(a.max_videos / 50)
    if a.max_videos < MIN_VIDEOS_FOR_MEDIAN or a.top < 1 or max_pages < 1 or a.budget < 1:
        raise Refusal(f"--max-videos must be at least {MIN_VIDEOS_FOR_MEDIAN}; --top, --max-pages and --budget at least 1")

    wanted = list(dict.fromkeys([*a.channel_id, *channels_from_serp(a.serp, a.top)]))
    out = Path(a.out)
    doc = load_existing(out) or {"channels": {}, "failed": {}}
    if doc.get("tab", "videos") != a.tab and doc.get("channels"):
        raise Refusal(f"{out} holds the {doc.get('tab', 'videos')} tab; pass another --out for {a.tab}")
    doc.update({"max_videos": a.max_videos, "tab": a.tab, "source": SOURCE,
                "format_rule": f"a Short: square or vertical, at most {SHORT_SECONDS} s ({SHORT_SECONDS_BEFORE} s "
                               f"before 2024-10-15), {ROUNDING_SECONDS} s of rounding allowed; live streams "
                               "apart; a heuristic, the API states no format"})
    doc.setdefault("failed", {})
    todo = [cid for cid in wanted
            if a.refresh or cid not in doc["channels"] or (a.videos_out and "videos" not in doc["channels"][cid])]
    skipped = len(wanted) - len(todo)

    def save() -> None:
        try:
            out.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
        except OSError as e:
            raise Refusal(f"cannot write {out}: {e}") from None

    client = _yt.Client()
    read = position = 0
    stopped = None
    try:
        facts = channel_facts(client, todo, a.budget) if todo else {}
        for position, cid in enumerate(todo):
            if cid not in facts:
                doc["failed"][cid] = "channel not found (deleted, terminated or a mistyped id)"
                save()
                continue
            try:
                row = baseline(client, facts[cid], a.max_videos, max_pages, a.tab, a.budget)
            except (OverBudget, _yt.QuotaSpent):
                raise
            except Refusal as e:
                if str(e).startswith("no YouTube token"):
                    raise  # the connection, not this channel: every channel would fail alike
                # One channel the API refuses (a 403 on its playlist, a 5xx) is that channel's failure; a
                # rerun reads it again, the others are kept.
                row = {"error": str(e)[-300:]}
            if "error" in row:
                doc["failed"][cid] = row["error"]
            else:
                row["read_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
                doc["channels"][cid] = row
                doc["failed"].pop(cid, None)
                read += 1
            save()
    except OverBudget:
        stopped = (f"the next page would take this run over --budget {a.budget} units after {read} channel(s); "
                   f"{len(todo) - position} left. Run again with the same "
                   "arguments (and a budget for them), without --refresh: done channels are kept.")
    except _yt.QuotaSpent as e:
        stopped = (f"the Data API quota is spent after {read} channel(s) ({e}). Run again after it resets "
                   "with the same arguments, without --refresh: done channels are kept.")
    if not out.exists():
        save()
    if a.videos_out:
        flat = [v for cid in wanted for v in (doc["channels"].get(cid) or {}).get("videos", [])]
        try:
            Path(a.videos_out).write_text(json.dumps(flat, ensure_ascii=False, indent=1), encoding="utf-8")
        except OSError as e:
            raise Refusal(f"cannot write {a.videos_out}: {e}") from None
    return {"ok": True, "out": str(out), "wanted": len(wanted), "read": read, "skipped": skipped,
            "failed": len(doc["failed"]), "stopped": stopped, "quota": client.quota(),
            "note": "median_views is over the latest uploads of the format as they are now; the format is a "
                    "heuristic (format_rule); channels with fewer than "
                    f"{MIN_VIDEOS_FOR_MEDIAN} uploads carry a note and are skipped by niches.py"}


if __name__ == "__main__":
    sys.exit(run(main))
