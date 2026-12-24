"""channel_baselines.py against a fake Data API: no test touches the network or starts a program.

Why these tests. The baselines decide which videos are breakouts (youtube-demand niches.py) and a
channel's own outliers (swipe.py), so the median must be over the format asked for, read from the
API's facts; a Short counted among long videos, or the other way round, moves every multiple. The
reads cost quota from the project's 10,000 units a day, so the cost is asserted, and a spent quota
or budget must stop the run with what it read kept.
"""

import io
import json
import sys
import tempfile
import unittest
import urllib.parse
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[0] / "scripts"))
import _yt  # noqa: E402
import channel_baselines as cb  # noqa: E402

A = "UC" + "a" * 22
B = "UC" + "b" * 22
C = "UC" + "c" * 22


def serp(channel_ids: list) -> dict:
    items = [{"type": "youtube_video", "rank_absolute": i + 1, "video_id": f"v{i}", "channel_id": cid,
              "views_count": 100, "title": "t"} for i, cid in enumerate(channel_ids)]
    return {"status_code": 20000, "tasks": [{"id": "t", "status_code": 20000, "data": {"keyword": "k"},
                                              "result": [{"keyword": "k", "items": items}]}]}


def video(vid: str, views: int, seconds: int, w: int = 1000, h: int = 563, published: str = "2026-11-01T10:00:00Z",
          privacy: str = "public", live: str = "none", channel: str = A, stream: bool = False) -> dict:
    """One videos.list item as the API answers it with part=snippet,statistics,contentDetails,status,player."""
    return {"id": vid,
            "snippet": {"channelId": channel, "channelTitle": "Some channel", "title": f"title {vid}",
                        "publishedAt": published, "liveBroadcastContent": live},
            "statistics": {"viewCount": str(views)},
            "contentDetails": {"duration": f"PT{seconds // 60}M{seconds % 60}S"},
            "status": {"privacyStatus": privacy, "uploadStatus": "processed"},
            "player": {"embedWidth": str(w), "embedHeight": str(h)} if w and h else {},
            **({"liveStreamingDetails": {"actualStartTime": published, "actualEndTime": published}} if stream else {})}


def long(vid: str, views: int, **kw) -> dict:
    return video(vid, views, 600, **kw)


def short(vid: str, views: int, **kw) -> dict:
    return video(vid, views, 40, w=316, h=562, **kw)


class FakeApi:
    """The Data API by path: channels, each channel's uploads playlist in pages of 50, videos by id."""

    def __init__(self):
        self.channels: dict[str, dict] = {}
        self.uploads: dict[str, list[dict]] = {}   # channel id -> videos, newest first
        self.calls: list[tuple[str, dict]] = []
        self.spent_after: int | None = None        # answer quotaExceeded once this many calls were made
        self.overlap = 0                           # each later page restarts this many items back
        self.forbidden: set[str] = set()           # channels whose playlist answers 403

    def add(self, cid: str, videos: list[dict], subs: int | None = 1000, hidden: bool = False):
        self.channels[cid] = {"id": cid, "snippet": {"title": f"channel {cid[2:5]}"},
                              "statistics": {"subscriberCount": str(subs) if subs is not None else None,
                                             "hiddenSubscriberCount": hidden, "videoCount": str(len(videos))},
                              "contentDetails": {"relatedPlaylists": {"uploads": "UU" + cid[2:]}}}
        self.uploads[cid] = videos

    def http(self, method, url, headers, body=None):
        parts = urllib.parse.urlsplit(url)
        params = dict(urllib.parse.parse_qsl(parts.query))
        resource = parts.path.rsplit("/", 1)[-1]
        self.calls.append((resource, params))
        if self.spent_after is not None and len(self.calls) > self.spent_after:
            return 403, json.dumps({"error": {"errors": [{"reason": "quotaExceeded"}], "message": "spent"}}).encode()
        if resource == "channels":
            items = [self.channels[c] for c in params["id"].split(",") if c in self.channels]
            return 200, json.dumps({"items": items}).encode()
        if resource == "playlistItems":
            cid = "UC" + params["playlistId"][2:]
            if cid not in self.uploads:
                return 404, json.dumps({"error": {"errors": [{"reason": "playlistNotFound"}], "message": "no"}}).encode()
            if cid in self.forbidden:
                return 403, json.dumps({"error": {"errors": [{"reason": "playlistItemsNotAccessible"}],
                                                  "message": "no"}}).encode()
            start = int(params.get("pageToken") or 0)
            page = self.uploads[cid][max(0, start - self.overlap if start else 0):start + 50]
            doc = {"items": [{"contentDetails": {"videoId": v["id"],
                                                 "videoPublishedAt": v["snippet"]["publishedAt"]}} for v in page]}
            if start + 50 < len(self.uploads[cid]):
                doc["nextPageToken"] = str(start + 50)
            return 200, json.dumps(doc).encode()
        if resource == "videos":
            every = {v["id"]: v for vs in self.uploads.values() for v in vs}
            return 200, json.dumps({"items": [every[i] for i in params["id"].split(",") if i in every]}).encode()
        return 404, b"{}"

    def asked(self, resource: str) -> list[dict]:
        return [p for r, p in self.calls if r == resource]


class Baselines(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.out = str(Path(self.dir.name) / "baselines.json")
        self.api = FakeApi()
        saved = (_yt.http_request, _yt.run_command)
        _yt.http_request = self.api.http
        _yt.run_command = lambda argv: (0, "ya29.token\n", "")
        self.addCleanup(lambda: setattr(_yt, "http_request", saved[0]) or setattr(_yt, "run_command", saved[1]))

    def file(self, doc: dict) -> str:
        path = Path(self.dir.name) / f"serp{len(list(Path(self.dir.name).iterdir()))}.json"
        path.write_text(json.dumps(doc), encoding="utf-8")
        return str(path)

    def call(self, *argv: str) -> tuple[int, dict]:
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            code = cb.run(cb.main, [*argv, "--out", self.out])
        return code, json.loads(out.getvalue())

    def saved(self) -> dict:
        return json.loads(Path(self.out).read_text())

    def five_long(self, cid: str, views=(10, 20, 30, 40, 50)):
        self.api.add(cid, [long(f"{cid[2]}{i:010d}", v, channel=cid) for i, v in enumerate(views)])

    def test_each_channel_of_the_top_is_read_once_and_collaborations_are_skipped(self):
        self.five_long(A)
        self.five_long(B)
        code, doc = self.call("--serp", self.file(serp([A, B, A, None, "not-an-id"])))
        self.assertEqual(code, 0)
        self.assertEqual(doc["read"], 2)
        # One channels.list for both: channels are asked 50 to a call.
        self.assertEqual([p["id"] for p in self.api.asked("channels")], [f"{A},{B}"])
        self.assertEqual([p["playlistId"] for p in self.api.asked("playlistItems")], ["UU" + A[2:], "UU" + B[2:]])

    def test_the_long_form_median_and_the_subscribers_are_recorded(self):
        vids = [long(f"a{i:010d}", v) for i, v in enumerate([75, 81, 78, 240, 287, 531, 89000])]
        vids.insert(2, short("ashort00001", 5_000_000))
        self.api.add(A, vids, subs=1850)
        self.call("--channel-id", A)
        row = self.saved()["channels"][A]
        self.assertEqual((row["subscribers"], row["videos_read"], row["median_views"]), (1850, 7, 240))
        self.assertEqual(row["other_format"], 1)
        self.assertNotIn("note", row)

    def test_a_hidden_subscriber_count_is_absent_not_zero(self):
        self.api.add(A, [long(f"a{i:010d}", 10) for i in range(5)], subs=None, hidden=True)
        self.call("--channel-id", A)
        self.assertIsNone(self.saved()["channels"][A]["subscribers"])

    def test_a_channel_with_few_uploads_carries_a_note(self):
        self.five_long(A, views=(5, 6))
        self.call("--channel-id", A)
        self.assertIn("fewer than 5", self.saved()["channels"][A]["note"])

    def test_videos_out_is_the_list_swipe_reads(self):
        self.five_long(A, views=(75, 81, 78, 240, 287))
        vids = str(Path(self.dir.name) / "videos.json")
        self.call("--channel-id", A, "--videos-out", vids)
        flat = json.loads(Path(vids).read_text())
        self.assertEqual([v["views"] for v in flat], [75, 81, 78, 240, 287])
        self.assertEqual(flat[0]["url"], "https://www.youtube.com/watch?v=a0000000000")
        self.assertEqual({v["channel_id"] for v in flat}, {A})
        self.assertEqual((flat[0]["duration"], flat[0]["format"]), (600, "long"))

    def test_the_shorts_are_read_and_kept_apart(self):
        self.api.add(A, [short(f"s{i:010d}", i + 1) for i in range(5)] + [long("l0000000001", 9)])
        vids = str(Path(self.dir.name) / "shorts.json")
        self.call("--channel-id", A, "--tab", "shorts", "--videos-out", vids)
        flat = json.loads(Path(vids).read_text())
        self.assertEqual(len(flat), 5)
        self.assertTrue(flat[0]["url"].startswith("https://www.youtube.com/shorts/"))
        code, doc = self.call("--channel-id", A, "--tab", "videos")
        self.assertEqual(code, 2)
        self.assertIn("another --out", doc["error"])

    def test_the_format_is_told_by_length_and_frame_and_the_date_shorts_grew_to_three_minutes(self):
        cases = {
            "horiz120sec": (video("horiz120sec", 1, 120), "long"),      # horizontal: a long video
            "vert150new1": (video("vert150new1", 1, 150, w=316, h=562), "short"),
            # Before 2024-10-15 a Short ran at most 60 seconds: a vertical 150 s video then was long.
            "vert150old1": (video("vert150old1", 1, 150, w=316, h=562, published="2023-05-01T00:00:00Z"), "long"),
            "square45sec": (video("square45sec", 1, 45, w=480, h=480), "short"),
            "vert200sec1": (video("vert200sec1", 1, 200, w=316, h=562), "long"),  # over three minutes
            "noframe0050": (video("noframe0050", 1, 50, w=0, h=0), None),        # no frame stated: unknown
        }
        for vid, (item, want) in cases.items():
            with self.subTest(vid):
                row = cb.data_api.video_row(item)
                row.update(cb.data_api.frame_row(item))
                self.assertEqual(cb.video_format(row), want)

    def test_one_second_of_rounding_over_three_minutes_is_still_a_short(self):
        for seconds, want in ((181, "short"), (182, "long")):
            item = video("vert0000181", 1, seconds, w=316, h=562)
            row = cb.data_api.video_row(item)
            row.update(cb.data_api.frame_row(item))
            self.assertEqual(cb.video_format(row), want)

    def test_a_video_on_two_overlapping_pages_is_counted_once(self):
        self.api.overlap = 3
        self.api.add(A, [short(f"s{i:010d}", 1) for i in range(48)] + [long(f"l{i:010d}", 10 * (i + 1)) for i in range(6)])
        vids = str(Path(self.dir.name) / "videos.json")
        self.call("--channel-id", A, "--max-videos", "6", "--videos-out", vids)
        ids = [v["video_id"] for v in json.loads(Path(vids).read_text())]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(self.saved()["channels"][A]["videos_read"], 6)

    def test_past_streams_are_counted_apart_from_the_videos(self):
        vids = [long(f"a{i:010d}", 10) for i in range(5)] + [long("stream00001", 10_000, stream=True)]
        self.api.add(A, vids)
        self.call("--channel-id", A)
        row = self.saved()["channels"][A]
        self.assertEqual((row["videos_read"], row["streams"], row["median_views"]), (5, 1, 10))

    def test_a_channel_the_api_refuses_is_recorded_and_the_run_goes_on(self):
        self.five_long(A)
        self.five_long(B)
        self.api.forbidden.add(A)
        code, doc = self.call("--channel-id", A, "--channel-id", B)
        self.assertEqual(code, 0)
        self.assertIn("403", self.saved()["failed"][A])
        self.assertIn(B, self.saved()["channels"])

    def test_a_missing_uploads_playlist_is_recorded(self):
        self.five_long(A)
        del self.api.uploads[A]
        self.api.uploads["UCx"] = []
        code, doc = self.call("--channel-id", A)
        self.assertIn("not found", self.saved()["failed"][A])

    def test_an_unknown_format_is_counted_apart_not_guessed(self):
        self.api.add(A, [long(f"a{i:010d}", 10) for i in range(5)] + [video("noframe0050", 1, 50, w=0, h=0)])
        self.call("--channel-id", A)
        row = self.saved()["channels"][A]
        self.assertEqual((row["videos_read"], row["format_unknown"]), (5, 1))

    def test_live_scheduled_and_private_items_are_not_uploads_of_the_format(self):
        vids = [long(f"a{i:010d}", 10) for i in range(5)]
        vids += [long("upcoming001", 0, live="upcoming"), long("private0001", 99, privacy="private")]
        self.api.add(A, vids)
        self.call("--channel-id", A)
        row = self.saved()["channels"][A]
        self.assertEqual(row["videos_read"], 5)
        self.assertNotIn("upcoming001", [v["video_id"] for v in row["videos"]])

    def test_pages_are_read_until_enough_of_the_format_or_the_page_cap(self):
        # 60 Shorts then 10 long videos: the first page holds no long video, the second holds them.
        self.api.add(A, [short(f"s{i:010d}", 1) for i in range(60)] + [long(f"l{i:010d}", 5) for i in range(10)])
        code, doc = self.call("--channel-id", A, "--max-videos", "5")
        row = self.saved()["channels"][A]
        self.assertEqual((row["videos_read"], row["pages"]), (5, 2))
        self.assertEqual(doc["quota"]["data_api_units"], 1 + 2 * 2)
        self.call("--channel-id", A, "--max-videos", "5", "--max-pages", "1", "--refresh")
        row = self.saved()["channels"][A]
        self.assertEqual((row["videos_read"], row["pages"], row["complete"]), (0, 1, False))
        self.assertIn("--max-pages", row["note"])

    def test_the_cost_is_one_unit_per_50_channels_and_two_per_page(self):
        for cid in (A, B, C):
            self.five_long(cid)
        code, doc = self.call("--channel-id", A, "--channel-id", B, "--channel-id", C)
        self.assertEqual(doc["quota"]["data_api_units"], 1 + 3 * 2)
        self.assertEqual(doc["quota"]["search_calls"], 0)

    def test_a_second_run_reads_only_what_the_first_did_not(self):
        self.five_long(A)
        self.five_long(B)
        self.call("--channel-id", A)
        self.api.calls.clear()
        code, doc = self.call("--channel-id", A, "--channel-id", B)
        self.assertEqual([p["id"] for p in self.api.asked("channels")], [B])
        self.assertEqual(doc["skipped"], 1)
        self.assertEqual(set(self.saved()["channels"]), {A, B})

    def test_a_spent_quota_stops_the_run_and_keeps_what_was_read(self):
        for cid in (A, B, C):
            self.five_long(cid)
        self.api.spent_after = 3  # channels, then A's page and videos; B's page is refused
        code, doc = self.call("--channel-id", A, "--channel-id", B, "--channel-id", C)
        self.assertEqual(code, 0)
        self.assertIn("quota", doc["stopped"])
        self.assertEqual(set(self.saved()["channels"]), {A})

    def test_the_budget_stops_before_a_page_it_cannot_pay(self):
        for cid in (A, B, C):
            self.five_long(cid)
        code, doc = self.call("--channel-id", A, "--channel-id", B, "--channel-id", C, "--budget", "5")
        self.assertEqual(code, 0)
        self.assertIn("--budget 5", doc["stopped"])
        self.assertEqual(set(self.saved()["channels"]), {A, B})
        self.assertLessEqual(doc["quota"]["data_api_units"], 5)

    def test_a_channel_not_found_is_recorded_and_the_run_goes_on(self):
        self.five_long(B)
        code, doc = self.call("--channel-id", A, "--channel-id", B)
        self.assertEqual(doc["failed"], 1)
        self.assertIn("not found", self.saved()["failed"][A])
        self.assertIn(B, self.saved()["channels"])

    def test_no_token_is_a_refusal_that_names_the_credential(self):
        _yt.run_command = lambda argv: (1, json.dumps({"error": {"message": "credential not given"}}), "")
        code, doc = self.call("--channel-id", A)
        self.assertEqual(code, 2)
        self.assertIn("YOUTUBE_REFRESH_TOKEN", doc["error"])
        self.assertEqual(self.api.calls, [])

    def test_a_bad_channel_id_is_refused(self):
        code, doc = self.call("--channel-id", "@handle")
        self.assertEqual(code, 2)

    def test_an_out_file_of_another_kind_is_not_overwritten(self):
        Path(self.out).write_text('{"rows": []}')
        code, doc = self.call("--channel-id", A)
        self.assertEqual(code, 2)
        self.assertEqual(Path(self.out).read_text(), '{"rows": []}')

    def test_a_file_read_from_public_pages_is_not_extended(self):
        old = {"channels": {B: {"median_views": 3, "videos_read": 5}}, "failed": {}, "tab": "videos",
               "source": "yt-dlp, the channel's public Videos tab"}
        Path(self.out).write_text(json.dumps(old))
        code, doc = self.call("--channel-id", A)
        self.assertEqual(code, 2)
        self.assertIn("another --out", doc["error"])


if __name__ == "__main__":
    unittest.main()
