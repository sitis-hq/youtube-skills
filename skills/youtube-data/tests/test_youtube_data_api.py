"""data_api.py, analytics.py and reporting.py against a fake transport: no test touches the network."""

import contextlib
import csv
import io
import json
import sys
import tempfile
import unittest
import urllib.parse
from pathlib import Path

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parents[1] / "scripts"))
sys.path.insert(0, str(HERE.parents[3] / "lib"))
sys.path.insert(0, str(HERE.parents[2] / "youtube-records" / "scripts"))

import _yt  # noqa: E402
import analytics  # noqa: E402
import data_api  # noqa: E402
import records  # noqa: E402
import reporting  # noqa: E402
from ytskills.common import Refusal, run  # noqa: E402

TOKEN = "ya29.SECRET-TOKEN-VALUE"


def vid(n: int) -> str:
    return f"vid{n:08d}"


class Fake:
    """Answers requests by path; records every call, and the Authorization it carried."""

    def __init__(self, handler, statuses=None):
        self.handler = handler
        self.calls = []
        self.statuses = list(statuses or [])
        self.token_calls = 0

    def http(self, method, url, headers, body=None):
        parts = urllib.parse.urlsplit(url)
        params = dict(urllib.parse.parse_qsl(parts.query))
        self.calls.append((method, parts.path, params, headers.get("Authorization")))
        if self.statuses:
            status = self.statuses.pop(0)
            if status != 200:
                return status, json.dumps({"error": {"errors": [{"reason": "x"}], "message": "m"}}).encode()
        out = self.handler(method, parts.path, params, body)
        if isinstance(out, tuple):
            return out
        return 200, out if isinstance(out, bytes) else json.dumps(out).encode()

    def token(self, argv):
        """The verb as the worker ships it since ADR-732 (sitis, 2026-12-16): the token alone on
        stdout for `--field accessToken`; without it, JSON that carries no token at all."""
        self.token_calls += 1
        if argv[-2:] == ["--field", "accessToken"]:
            return 0, f"{TOKEN}-{self.token_calls}\n", ""
        return 0, json.dumps({"success": True, "command": "oauth-token",
                              "data": {"expiresAt": "2026-11-04T12:00:00Z",
                                       "token": "(not printed: use --field accessToken)"}}) + "\n", ""


class Patched(unittest.TestCase):
    def use(self, fake):
        self._saved = (_yt.http_request, _yt.run_command)
        _yt.http_request, _yt.run_command = fake.http, fake.token
        self.addCleanup(self._restore)
        return fake

    def _restore(self):
        _yt.http_request, _yt.run_command = self._saved

    def run_main(self, main, argv):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = run(main, argv)
        return code, buf.getvalue()


def video_item(i, views=100):
    return {"id": i, "snippet": {"channelId": "UC" + "a" * 22, "channelTitle": "Ch", "title": f"T {i}",
                                 "publishedAt": "2026-10-01T00:00:00Z", "liveBroadcastContent": "none"},
            "statistics": {"viewCount": str(views), "commentCount": "3"},
            "contentDetails": {"duration": "PT4M13S"},
            "status": {"privacyStatus": "public", "uploadStatus": "processed"}}


class Token(Patched):
    def test_token_comes_from_ai_integration_and_is_never_printed(self):
        fake = self.use(Fake(lambda m, p, q, b: {"items": [video_item(vid(1))]}))
        code, out = self.run_main(data_api.main, ["videos", "--id", vid(1)])
        self.assertEqual(code, 0)
        self.assertNotIn(TOKEN, out)
        self.assertEqual(fake.calls[0][3], f"Bearer {TOKEN}-1")

    def test_token_is_asked_for_by_field_with_the_least_ttl(self):
        fake = self.use(Fake(lambda m, p, q, b: {"items": []}))
        seen = []
        token = fake.token
        fake.token = lambda argv: (seen.append(argv), token(argv))[1]
        _yt.run_command = fake.token
        self.assertEqual(_yt.access_token(600), f"{TOKEN}-1")
        self.assertEqual(seen[0][1:], ["oauth-token", "--connection", "YOUTUBE", "--min-ttl", "600",
                                       "--field", "accessToken"])

    def test_refused_token_names_the_cause(self):
        def refuse(argv):
            return 1, json.dumps({"success": False, "command": "oauth-token",
                                  "error": {"type": "X", "message": "connection YOUTUBE not given"}}), ""
        _saved = _yt.run_command
        _yt.run_command = refuse
        self.addCleanup(setattr, _yt, "run_command", _saved)
        with self.assertRaises(Refusal) as e:
            _yt.access_token()
        self.assertIn("not given", str(e.exception))
        self.assertIn("YOUTUBE_REFRESH_TOKEN", str(e.exception))

    def test_401_renews_the_token_once(self):
        fake = self.use(Fake(lambda m, p, q, b: {"items": []}, statuses=[401, 200]))
        c = _yt.Client()
        c.data_api("videos", {"id": vid(1)})
        self.assertEqual(fake.token_calls, 2)
        self.assertEqual(fake.calls[1][3], f"Bearer {TOKEN}-2")

    def test_quota_exhaustion_is_a_refusal(self):
        def handler(m, p, q, b):
            return 403, json.dumps({"error": {"errors": [{"reason": "quotaExceeded"}], "message": "q"}}).encode()
        self.use(Fake(handler))
        code, out = self.run_main(data_api.main, ["videos", "--id", vid(1)])
        self.assertEqual(code, 2)
        self.assertIn("quota", json.loads(out)["error"])


class Videos(Patched):
    def test_batches_of_fifty_and_units(self):
        fake = self.use(Fake(lambda m, p, q, b: {"items": [video_item(i) for i in q["id"].split(",")
                                                           if i != vid(7)]}))
        ids = [vid(i) for i in range(120)]
        out = data_api.main(["videos", "--id", ",".join(ids)])
        self.assertEqual([len(c[2]["id"].split(",")) for c in fake.calls], [50, 50, 20])
        self.assertEqual(out["quota"]["data_api_units"], 3)
        self.assertEqual(out["missing"], [vid(7)])
        row = out["videos"][0]
        self.assertEqual((row["duration_s"], row["views"], row["likes"]), (253, 100, None))
        self.assertEqual((row["privacy"], row["upload_status"], row["publish_at"]), ("public", "processed", None))
        self.assertIn("status", fake.calls[0][2]["part"])
        self.assertRegex(out["as_of"], r"^\d{4}-\d{2}-\d{2}$")

    def test_with_files_states_each_videos_frame_and_its_orientation_after_rotation(self):
        own = "UC" + "a" * 22
        streams = {vid(1): {"widthPixels": 1080, "heightPixels": 1920, "rotation": "none"},
                   vid(2): {"widthPixels": 1920, "heightPixels": 1080, "rotation": "clockwise"},
                   vid(3): {"widthPixels": 1920, "heightPixels": 1080},
                   vid(4): {"widthPixels": 1080, "heightPixels": 1080, "rotation": "none"},
                   vid(5): {"widthPixels": 1080, "heightPixels": 1920, "rotation": "other"}}
        foreign = {vid(8)}  # another channel's video: an art track a music.youtube.com link names

        def answer(m, p, q, b):
            if p.endswith("/channels"):
                return {"items": [{"id": own}]}
            asked = q["id"].split(",")
            if "fileDetails" in q["part"]:
                # The owner's only: asked for another channel's video, the whole call is refused.
                if foreign & set(asked):
                    return 403, json.dumps({"error": {"errors": [{"reason": "forbidden"}], "message": "m"}}).encode()
                return {"items": [{"id": i, "fileDetails": {"videoStreams": [streams[i]]} if i in streams else {}}
                                  for i in asked]}
            items = []
            for i in asked:
                item = video_item(i)
                if i in foreign:
                    item["snippet"]["channelId"] = "UC" + "z" * 22
                if "player" in q["part"] and q.get("maxWidth") and i in (vid(5), vid(7), vid(8)):
                    item["player"] = {"embedWidth": "562", "embedHeight": "1000"}
                items.append(item)
            return {"items": items}
        fake = self.use(Fake(answer))
        out = data_api.main(["videos", "--id", ",".join(vid(i) for i in range(1, 9)), "--with-files"])
        self.assertNotIn("fileDetails", fake.calls[0][2]["part"])
        [details] = [c for c in fake.calls if "fileDetails" in c[2].get("part", "")]
        self.assertNotIn(vid(8), details[2]["id"])
        rows = {r["video_id"]: r for r in out["videos"]}
        self.assertEqual((rows[vid(1)]["width"], rows[vid(1)]["height"], rows[vid(1)]["orientation"]),
                         (1080, 1920, "vertical"))
        self.assertEqual(rows[vid(1)]["orientation_from"], "file")
        # A stream YouTube stores turned a quarter is shown the other way up.
        self.assertEqual(rows[vid(2)]["orientation"], "vertical")
        self.assertEqual(rows[vid(3)]["orientation"], "horizontal")
        self.assertEqual(rows[vid(4)]["orientation"], "square")
        # A rotation YouTube calls "other", a video with no stream, another channel's: the player's size.
        self.assertEqual((rows[vid(5)]["orientation"], rows[vid(5)]["orientation_from"]), ("vertical", "player"))
        self.assertEqual((rows[vid(6)]["width"], rows[vid(6)]["orientation"]), (None, None))
        self.assertEqual((rows[vid(7)]["orientation"], rows[vid(7)]["orientation_from"]), ("vertical", "player"))
        self.assertEqual((rows[vid(8)]["orientation"], rows[vid(8)]["channel_id"]), ("vertical", "UC" + "z" * 22))
        self.assertEqual(out["quota"]["data_api_units"], 3)

    def test_without_with_files_no_frame_is_asked_or_stated(self):
        fake = self.use(Fake(lambda m, p, q, b: {"items": [video_item(vid(1))]}))
        out = data_api.main(["videos", "--id", vid(1)])
        self.assertNotIn("fileDetails", fake.calls[0][2]["part"])
        self.assertNotIn("orientation", out["videos"][0])

    def test_ids_file_reads_records_and_drops_repeats(self):
        doc = {"data": [{"key": f"watch:{vid(1)}", "data": {"video_id": vid(1)}},
                        {"key": f"watch:{vid(2)}"}]}
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
            json.dump(doc, fh)
        self.addCleanup(Path(fh.name).unlink)
        self.assertEqual(data_api.collect_ids([vid(3)], fh.name), [vid(3), vid(1), vid(2)])

    def test_bad_id_refused(self):
        with self.assertRaises(Refusal):
            data_api.collect_ids(["short"], None)


class Uploads(Patched):
    def test_uploads_playlist_is_derived_and_since_stops_paging(self):
        def handler(m, path, q, b):
            self.assertEqual(q["playlistId"], "UU" + "b" * 22)
            return {"items": [{"contentDetails": {"videoId": vid(1), "videoPublishedAt": "2026-10-20T00:00:00Z"}},
                              {"contentDetails": {"videoId": vid(2), "videoPublishedAt": "2026-09-01T00:00:00Z"}}],
                    "nextPageToken": "more"}
        fake = self.use(Fake(handler))
        out = data_api.main(["uploads", "--channel-id", "UC" + "b" * 22, "--since", "2026-10-01"])
        self.assertEqual([i["video_id"] for i in out["items"]], [vid(1)])
        self.assertEqual(len(fake.calls), 1)
        self.assertEqual(out["quota"]["data_api_units"], 1)
        # Stopped by --since: the list is not the whole channel, and says so.
        self.assertTrue(out["truncated"])

    def test_a_list_cut_at_max_says_it_is_truncated_and_a_whole_one_says_it_is_not(self):
        def handler(m, path, q, b):
            if path.endswith("/channels"):
                return {"items": [{"id": "UC" + "b" * 22, "statistics": {"videoCount": "150"}}]}
            if path.endswith("/videos"):
                return {"items": [{"id": i, "snippet": {"channelId": "UC" + "b" * 22},
                                   "status": {"privacyStatus": "public"}} for i in q["id"].split(",")]}
            page = int(q.get("pageToken") or 0)
            items = [{"contentDetails": {"videoId": vid(page * 50 + i), "videoPublishedAt": "2026-10-20T00:00:00Z"}}
                     for i in range(50)]
            return {"items": items, **({"nextPageToken": str(page + 1)} if page < 2 else {})}
        self.use(Fake(handler))
        cut = data_api.main(["uploads", "--channel-id", "UC" + "b" * 22, "--max", "60"])
        self.assertEqual((len(cut["items"]), cut["truncated"], cut["max"]), (60, True, 60))
        self.use(Fake(handler))
        cut = data_api.main(["uploads", "--channel-id", "UC" + "b" * 22, "--max", "100"])
        self.assertEqual((len(cut["items"]), cut["truncated"]), (100, True))  # a third page was left
        self.use(Fake(handler))
        whole = data_api.main(["uploads", "--channel-id", "UC" + "b" * 22, "--max", "5000"])
        self.assertEqual((len(whole["items"]), whole["truncated"], whole["public"], whole["stated_public"]),
                         (150, False, 150, 150))

    # The dry scans of 2026-12-09 and 2026-12-10: on both channels page 2 of the uploads playlist began with
    # a video page 1 already held, 3 to 5 places back, and one public video was on neither page (the owner
    # opened it signed out); reads with other page sizes, unioned, did not find it either. The model is
    # structural: the same request answers the same way on every read.
    def structural(self, n: int = 55, unlisted: tuple[str, ...] = (), search_misses: tuple[str, ...] = (),
                   private: tuple[str, ...] = (), stated: int | None = None, search_extra: tuple[str, ...] = (),
                   search_quota_spent: bool = False):
        """The uploads playlist of `n` videos, newest first. A page after the first restarts 3–5 places back:
        its first item repeats one already listed and the item at the boundary is on no page. The channel
        states its public videos (all but `private`). The owner's search (forMine) lists every video but
        `search_misses`, plus `search_extra` (ids videos.list does not answer: gone). The `unlisted` are on
        the channel by id and on no page or search; vid(777) is another channel's, and the owner's search
        lists it too. `stated` overrides the channel's count (YouTube caches it); with
        `search_quota_spent` the search's bucket is spent."""
        state = {"videos": [vid(i) for i in range(n)]}
        mine = "UC" + "b" * 22

        def handler(m, path, q, b):
            if path.endswith("/channels"):
                return {"items": [{"id": mine, "contentDetails": {"relatedPlaylists": {"uploads": "UU" + "b" * 22}},
                                   "statistics": {"videoCount": str(n - len(private) if stated is None else stated)}}]}
            if path.endswith("/videos"):
                return {"items": [{"id": i, "snippet": {"channelId": "UC" + ("b" if i != vid(777) else "c") * 22,
                                                        "title": "t", "publishedAt": "2026-01-01T00:00:00Z"},
                                   "status": {"privacyStatus": "private" if i in private else "public"},
                                   "contentDetails": {"duration": "PT3M"}}
                                  for i in q["id"].split(",") if i in state["videos"] or i in unlisted or i == vid(777)]}
            if path.endswith("/search"):
                if search_quota_spent:
                    return 403, json.dumps({"error": {"errors": [{"reason": "quotaExceeded"}],
                                                      "message": "quota"}}).encode()
                found = [i for i in state["videos"] if i not in search_misses] + [vid(777)] + list(search_extra)
                at = int(q.get("pageToken") or 0)
                page = found[at:at + int(q["maxResults"])]
                return {"items": [{"id": {"kind": "youtube#video", "videoId": i},
                                   "snippet": {"channelId": mine, "publishedAt": "2026-01-01T00:00:00Z"}} for i in page],
                        **({"nextPageToken": str(at + 50)} if at + 50 < len(found) else {})}
            size, start = int(q["maxResults"]), int(q.get("pageToken") or 0)
            if start == 0:
                page = state["videos"][:size]
            else:
                back = 3 + start % 3
                page = [state["videos"][start - back]] + state["videos"][start + 1:start + size]
            end = start + size
            items = [{"contentDetails": {"videoId": i, "videoPublishedAt": f"2026-10-{30 - state['videos'].index(i) // 2:02d}T00:00:00Z"}}
                     for i in page]
            return {"items": items, **({"nextPageToken": str(end)} if end < len(state["videos"]) else {})}
        return handler, state

    def paths(self, fake):
        return [c[1].rsplit("/", 1)[1] for c in fake.calls]

    def test_a_short_list_is_completed_by_the_owners_search_and_each_added_video_confirmed(self):
        handler, state = self.structural()
        fake = self.use(Fake(handler))
        out = data_api.main(["uploads", "--mine", "--max", "5000"])
        got = [i["video_id"] for i in out["items"]]
        self.assertEqual(sorted(got), sorted(state["videos"]))  # the video at the boundary, found by search
        self.assertEqual(len(got), len(set(got)))
        self.assertEqual([i for i in out["items"] if i.get("found_by") == "search"],
                         [{"video_id": vid(50), "published_at": "2026-01-01T00:00:00Z", "found_by": "search"}])
        self.assertEqual((out["truncated"], out["public"], out["stated_public"]), (False, 55, 55))
        self.assertEqual(out["sources"]["playlist"], {"pages": 2, "units": 2, "listed": 55, "repeated": 1, "distinct": 54})
        # Another channel's video in the answer is confirmed and left out, never added.
        self.assertEqual(out["sources"]["search"], {"calls": 2, "listed": 56, "added": [vid(50)],
                                                    "other_channel": [vid(777)], "gone": []})
        searches = [c[2] for c in fake.calls if c[1].endswith("/search")]
        self.assertEqual({(q["forMine"], q["type"], q["maxResults"], q["part"]) for q in searches},
                         {("true", "video", "50", "snippet")})
        # One playlist read at one page size: no read with another size.
        self.assertEqual({c[2]["maxResults"] for c in fake.calls if c[1].endswith("/playlistItems")}, {"50"})
        self.assertNotIn("PAGE_SIZES", dir(data_api))
        # Units: channels 1, playlist 2, the 54 listed's statuses 2, the search's 2 new ids 1; search: 2 calls.
        self.assertEqual((out["quota"]["data_api_units"], out["quota"]["search_calls"]), (6, 2))

    # Review 6, R6-3: YouTube caches videoCount, and this recipe's scheduled uploads turn public around
    # the scans; with one fresh public video and a stale count the playlist's skip met the count. So the
    # owner's search runs on every whole --mine read, and the count is a check on top.
    def test_the_owners_search_runs_even_when_a_stale_count_is_met(self):
        handler, state = self.structural(stated=54)
        fake = self.use(Fake(handler))
        out = data_api.main(["uploads", "--mine", "--max", "5000"])
        self.assertIn("search", self.paths(fake))
        self.assertIn(vid(50), [i["video_id"] for i in out["items"]])
        self.assertEqual((out["truncated"], out["public"], out["stated_public"]), (False, 55, 54))

    def test_a_short_whole_list_is_searched_too(self):
        handler, state = self.structural(n=40)
        fake = self.use(Fake(handler))
        out = data_api.main(["uploads", "--mine", "--max", "5000"])
        self.assertEqual(self.paths(fake).count("search"), 1)
        self.assertEqual((out["truncated"], out["public"], out["stated_public"], len(out["items"])),
                         (False, 40, 40, 40))
        self.assertEqual(out["sources"]["search"]["added"], [])

    def test_a_search_id_videos_list_does_not_answer_is_gone_and_not_added(self):
        handler, state = self.structural(search_extra=(vid(901),))
        self.use(Fake(handler))
        out = data_api.main(["uploads", "--mine", "--max", "5000"])
        self.assertEqual(out["sources"]["search"]["gone"], [vid(901)])
        self.assertNotIn(vid(901), [i["video_id"] for i in out["items"]])

    def test_a_private_video_the_search_adds_is_listed_but_not_counted_public(self):
        handler, state = self.structural(private=(vid(50),))
        self.use(Fake(handler))
        out = data_api.main(["uploads", "--mine", "--max", "5000"])
        self.assertIn(vid(50), [i["video_id"] for i in out["items"]])
        self.assertEqual((out["public"], out["stated_public"], out["truncated"]), (54, 54, False))

    def test_a_spent_search_bucket_keeps_the_playlist_as_a_truncated_list_and_says_why(self):
        handler, state = self.structural(search_quota_spent=True)
        self.use(Fake(handler))
        out = data_api.main(["uploads", "--mine", "--max", "5000"])
        self.assertEqual((out["truncated"], len(out["items"])), (True, 54))
        self.assertIn("search.list's own", out["truncated_reason"])
        self.assertIn("100 calls a day", out["truncated_reason"])
        self.assertEqual(out["sources"]["search"]["error"], "quotaExceeded")

    def test_private_videos_the_playlist_lists_do_not_count_toward_the_public_bound(self):
        handler, state = self.structural(private=(vid(3),))
        fake = self.use(Fake(handler))
        out = data_api.main(["uploads", "--mine", "--max", "5000"])
        # 54 listed, one of them private: 53 public of 54 stated, so the search runs and finds vid(50).
        self.assertIn("search", self.paths(fake))
        self.assertEqual((out["truncated"], out["public"], out["stated_public"]), (False, 54, 54))

    def test_a_list_still_short_after_the_search_is_truncated_with_the_reason(self):
        handler, state = self.structural(search_misses=(vid(50),))
        self.use(Fake(handler))
        out = data_api.main(["uploads", "--mine", "--max", "5000"])
        self.assertEqual((out["truncated"], out["public"], out["stated_public"]), (True, 54, 55))
        self.assertIn("54 public of the 55", out["truncated_reason"])

    def test_another_channels_short_list_is_truncated_since_only_the_owner_can_search_his_own(self):
        handler, state = self.structural()
        fake = self.use(Fake(handler))
        out = data_api.main(["uploads", "--channel-id", "UC" + "b" * 22, "--max", "5000"])
        self.assertNotIn("search", self.paths(fake))
        self.assertTrue(out["truncated"])
        self.assertIn("--mine", out["truncated_reason"])

    def test_a_search_longer_than_its_budget_stops_and_says_so(self):
        handler, state = self.structural()
        fake = self.use(Fake(handler))
        out = data_api.main(["uploads", "--mine", "--max", "5000", "--search-budget", "1"])
        self.assertEqual(self.paths(fake).count("search"), 1)
        self.assertTrue(out["truncated"])
        self.assertIn("--search-budget 1", out["truncated_reason"])

    def test_a_list_cut_by_max_or_since_is_neither_counted_nor_searched(self):
        handler, state = self.structural()
        fake = self.use(Fake(handler))
        out = data_api.main(["uploads", "--mine", "--max", "20"])
        self.assertEqual(self.paths(fake), ["channels", "playlistItems"])
        self.assertTrue(out["truncated"])

    def test_recorded_ids_missing_from_both_sources_are_asked_by_id(self):
        hidden = vid(500)
        handler, state = self.structural(unlisted=(hidden,))
        self.use(Fake(handler))
        out = data_api.main(["uploads", "--mine", "--max", "5000", "--with-stats",
                             "--require-ids", f"{hidden},{vid(777)},{vid(888)},{vid(0)},{vid(50)}"])
        # vid(0) and vid(50) are listed by the playlist and the search, so they are not asked.
        self.assertEqual(out["required"], {"asked": [hidden, vid(777), vid(888)], "added": [hidden],
                                           "other_channel": [vid(777)], "gone": [vid(888)]})
        added = [i for i in out["items"] if i["video_id"] == hidden]
        self.assertEqual(added, [{"video_id": hidden, "published_at": "2026-01-01T00:00:00Z", "found_by": "id"}])
        self.assertIn(hidden, {v["video_id"] for v in out["videos"]})
        self.assertFalse(out["truncated"])


class Search(Patched):
    # The quota cost page (updated 2026-12-03): search.list has its own bucket of 100 calls a day, 1 per
    # call, apart from the 10,000 units of every other read.
    def test_budget_refuses_before_any_call(self):
        fake = self.use(Fake(lambda *a: {}))
        code, out = self.run_main(data_api.main, ["search", "--q", "lofi", "--pages", "3"])
        self.assertEqual(code, 2)
        self.assertIn("100 a day", json.loads(out)["error"])
        self.assertEqual(fake.calls, [])

    def test_a_page_is_one_call_from_searchs_own_bucket(self):
        self.use(Fake(lambda m, p, q, b: {"items": [{"id": {"videoId": vid(1)}, "snippet": {"title": "x"}}]}))
        out = data_api.main(["search", "--q", "lofi", "--published-after", "2026-10-01"])
        self.assertEqual((out["quota"]["data_api_units"], out["quota"]["search_calls"]), (0, 1))
        self.assertEqual(out["results"][0]["video_id"], vid(1))


def retention_rows(q):
    rows = [[round(i / 100, 2), 1.0 - i / 200, 0.5] for i in range(1, 101)]
    return {"columnHeaders": [{"name": "elapsedVideoTimeRatio"}, {"name": "audienceWatchRatio"},
                              {"name": "relativeRetentionPerformance"}], "rows": rows}


class Analytics(Patched):
    def test_metrics_that_do_not_exist_are_refused(self):
        fake = self.use(Fake(lambda *a: {}))
        for m in ("impressions", "impressionClickThroughRate"):
            code, out = self.run_main(analytics.main, ["query", "--metrics", f"views,{m}", "--days", "7"])
            self.assertEqual(code, 2)
            self.assertIn(m, json.loads(out)["error"])
        self.assertEqual(fake.calls, [])

    def test_retention_csv_is_in_percent_for_retention_py(self):
        fake = self.use(Fake(lambda m, p, q, b: retention_rows(q)))
        with tempfile.TemporaryDirectory() as d:
            path = str(Path(d) / "r.csv")
            out = analytics.main(["retention", "--id", vid(1), "--start", "2026-10-01", "--end",
                                  "2026-11-01", "--duration", "PT10M", "--csv", path])
            with open(path) as fh:
                rows = list(csv.reader(fh))
        self.assertEqual(rows[0], ["position_percent", "watching_percent"])
        self.assertEqual(rows[1], ["1.0", "99.5"])
        self.assertEqual(rows[50], ["50.0", "75.0"])
        self.assertEqual(out["duration_s"], 600)
        self.assertIn("--axis percent --duration 600", out["next"])
        q = fake.calls[0][2]
        self.assertEqual((q["dimensions"], q["filters"], q["ids"]),
                         ("elapsedVideoTimeRatio", f"video=={vid(1)}", "channel==MINE"))

    def test_the_csv_reads_back_in_retention_py(self):
        sys.path.insert(0, str(HERE.parents[2] / "youtube-metrics" / "scripts"))
        import retention
        with tempfile.TemporaryDirectory() as d:
            path = str(Path(d) / "r.csv")
            # The API's shape, with a 10-point cliff at the middle of a 600 s video.
            api_rows = [{"elapsedVideoTimeRatio": x, "audienceWatchRatio": y - (0.1 if x > 0.5 else 0)}
                        for x, y, _ in retention_rows({})["rows"]]
            analytics.retention_csv(api_rows, path)
            out = retention.main([path, "--axis", "percent", "--duration", "600"])
        self.assertEqual(out["cliffs"][0]["at_seconds"], 300.0)

    def test_retention_without_data_is_not_an_error(self):
        self.use(Fake(lambda *a: {"columnHeaders": [], "rows": []}))
        out = analytics.main(["retention", "--id", vid(1), "--days", "7", "--duration", "60",
                              "--csv", "/nonexistent/x.csv"])
        self.assertFalse(out["available"])

    def test_video_metrics_rows_and_absent_videos(self):
        def handler(m, p, q, b):
            return {"columnHeaders": [{"name": "video"}, {"name": "views"}], "rows": [[vid(1), 10]]}
        fake = self.use(Fake(handler))
        out = analytics.main(["video-metrics", "--id", f"{vid(1)},{vid(2)}", "--days", "28"])
        self.assertEqual(out["videos"], [{"video": vid(1), "views": 10}])
        self.assertEqual(out["no_rows"], [vid(2)])
        self.assertEqual(fake.calls[0][2]["sort"], "-views")
        self.assertEqual(out["quota"]["data_api_units"], 0)


REACH_CSV = ("date,channel_id,video_id,video_thumbnail_impressions,video_thumbnail_impressions_ctr\n"
             f"20261101,UC{'a' * 22},{vid(1)},1000,4.5\n"
             f"20261101,UC{'a' * 22},{vid(1)},3000,1.5\n"
             f"20261102,UC{'a' * 22},{vid(1)},500,2.0\n")


class Reporting(Patched):
    def handler(self, m, path, q, b):
        if path.endswith("/jobs"):
            return {"jobs": [{"id": "J1", "reportTypeId": reporting.REACH}]}
        if path.endswith("/reports"):
            return {"reports": [
                {"id": "r1", "startTime": "2026-11-01T07:00:00Z", "createTime": "2026-11-03T00:00:00Z",
                 "downloadUrl": "https://youtubereporting.googleapis.com/v1/media/old"},
                {"id": "r2", "startTime": "2026-11-01T07:00:00Z", "createTime": "2026-11-05T00:00:00Z",
                 "downloadUrl": "https://youtubereporting.googleapis.com/v1/media/new"}]}
        if path.endswith("/media/new"):
            return REACH_CSV.encode()
        raise AssertionError(f"the superseded report was downloaded: {path}")

    def test_reach_gives_studio_records_with_fraction_ctr(self):
        self.use(Fake(self.handler))
        out = reporting.main(["reach", "--ctr-scale", "percent", "--id", f"{vid(1)},{vid(2)}", "--all-days"])
        recs = out["records"]
        first = recs[0]
        # 1000 at 4.5 % and 3000 at 1.5 %: 90 clicks of 4000, not the mean of the two rates.
        self.assertEqual((first["as_of"], first["impressions"], first["ctr"]), ("2026-11-01", 4000, 0.0225))
        absent = [r for r in recs if r["video_id"] == vid(2)][0]
        self.assertFalse(absent["available"])
        for r in recs:
            records.build("studio", r)  # every element is a valid studio record as it comes

    def test_newest_day_only_by_default(self):
        self.use(Fake(self.handler))
        out = reporting.main(["reach", "--ctr-scale", "percent"])
        self.assertEqual([(r["as_of"], r["ctr"]) for r in out["records"]], [("2026-11-02", 0.02)])

    def test_an_unknown_scale_keeps_impressions_and_leaves_ctr_out(self):
        self.use(Fake(self.handler))
        out = reporting.main(["reach", "--ctr-scale", "unknown", "--all-days"])
        first = out["records"][0]
        self.assertEqual(first["impressions"], 4000)
        self.assertNotIn("ctr", first)
        # The raw values are 4.5 and 1.5: above 1, so the file holds percent.
        self.assertEqual(out["ctr_raw_max"], 4.5)
        for r in out["records"]:
            records.build("studio", r)

    def test_a_scale_the_file_contradicts_is_refused(self):
        with self.assertRaises(Refusal):
            reporting.parse_reach_csv(REACH_CSV, "fraction")



COMBINED_CSV = ("date,channel_id,video_id,traffic_source_type,traffic_source_detail,operating_system,device_type,"
                "video_thumbnail_impressions,video_thumbnail_impressions_ctr\n"
                f"20261101,UC{'a' * 22},{vid(1)},3,SUBSCRIPTIONS,1,104,1000,6.0\n"
                f"20261101,UC{'a' * 22},{vid(1)},3,SUBSCRIPTIONS,2,101,1000,2.0\n"
                f"20261101,UC{'a' * 22},{vid(1)},3,WHAT_TO_WATCH,1,104,2000,3.0\n"
                f"20261102,UC{'a' * 22},{vid(1)},5,,1,104,500,10.0\n"
                f"20261102,UC{'a' * 22},{vid(2)},7,,1,104,100,1.0\n")


class ReportingJobs(Patched):
    def test_ensure_job_creates_only_the_missing_one(self):
        def handler(m, path, q, b):
            if m == "GET" and path.endswith("/jobs"):
                return {"jobs": [{"id": "J1", "reportTypeId": reporting.REACH}]}
            if m == "POST" and path.endswith("/jobs"):
                return {"id": "J2", "reportTypeId": json.loads(b)["reportTypeId"]}
            raise AssertionError(path)
        fake = self.use(Fake(handler))
        out = reporting.main(["ensure-job"])
        self.assertEqual(out["created"], [reporting.COMBINED])
        self.assertEqual(sorted(out["jobs"]), sorted([reporting.REACH, reporting.COMBINED]))
        self.assertEqual(sum(1 for c in fake.calls if c[0] == "POST"), 1)

    def test_ensure_job_with_both_present_creates_nothing(self):
        def handler(m, path, q, b):
            if m == "GET":
                return {"jobs": [{"id": "J1", "reportTypeId": reporting.REACH},
                                 {"id": "J2", "reportTypeId": reporting.COMBINED}]}
            raise AssertionError("nothing to create")
        self.use(Fake(handler))
        self.assertEqual(reporting.main(["ensure-job"])["created"], [])


class ReportingSources(Patched):
    def handler(self, m, path, q, b):
        if path.endswith("/jobs"):
            return {"jobs": [{"id": "J2", "reportTypeId": reporting.COMBINED}]}
        if path.endswith("/reports"):
            return {"reports": [{"id": "r1", "startTime": "2026-11-01T07:00:00Z", "createTime": "2026-11-03T00:00:00Z",
                                 "downloadUrl": "https://youtubereporting.googleapis.com/v1/media/c"}]}
        return COMBINED_CSV.encode()

    def test_sums_devices_and_splits_browse_by_detail(self):
        self.use(Fake(self.handler))
        out = reporting.main(["sources", "--ctr-scale", "percent", "--id", vid(1)])
        by = {r["traffic_source"]: r for r in out["rows"]}
        # Two devices of the subscriptions feed: 60 + 20 clicks of 2000 impressions.
        self.assertEqual((by["browse features: SUBSCRIPTIONS"]["impressions"],
                          by["browse features: SUBSCRIPTIONS"]["ctr"]), (2000, 0.04))
        self.assertEqual(by["browse features: WHAT_TO_WATCH"]["ctr"], 0.03)
        self.assertEqual(by["YouTube search"]["ctr"], 0.1)
        self.assertNotIn(vid(2), {r["video_id"] for r in out["rows"]})
        self.assertEqual(out["period"], ["2026-11-01", "2026-11-02"])

    def test_unknown_scale_keeps_impressions_only(self):
        self.use(Fake(self.handler))
        out = reporting.main(["sources", "--ctr-scale", "unknown"])
        self.assertTrue(all("ctr" not in r for r in out["rows"]))
        self.assertEqual(out["ctr_raw_max"], 10.0)

    def test_first_days_compare_videos_of_different_ages(self):
        self.use(Fake(self.handler))
        pub = Path(tempfile.mkdtemp()) / "pub.json"
        pub.write_text(json.dumps([{"video_id": vid(1), "published_at": "2026-11-01T10:00:00Z"},
                                   {"video_id": vid(2), "published_at": "2026-10-01T10:00:00Z"}]))
        out = reporting.main(["sources", "--ctr-scale", "percent", "--published", str(pub), "--first-days", "1"])
        sources = {(r["video_id"], r["traffic_source"]) for r in out["rows"]}
        # vid(1)'s first day is 2026-11-01 only: its search row of 11-02 is out; vid(2) is long past day 1.
        self.assertNotIn((vid(1), "YouTube search"), sources)
        self.assertNotIn(vid(2), {v for v, _ in sources})
        self.assertFalse([r for r in out["rows"] if r["video_id"] == vid(1)][0]["partial"])

    def test_a_percent_scale_on_fraction_values_is_flagged(self):
        frac = COMBINED_CSV.replace(",6.0\n", ",0.06\n").replace(",2.0\n", ",0.02\n").replace(
            ",3.0\n", ",0.03\n").replace(",10.0\n", ",0.1\n").replace(",1.0\n", ",0.01\n")
        extra = "".join(f"20261102,UC{'a' * 22},{vid(3)},{t},,1,104,100,0.05\n" for t in (0, 4, 8))
        self.use(Fake(lambda m, p, q, b: self.handler(m, p, q, b) if not p.endswith("/c") else (frac + extra).encode()))
        out = reporting.main(["sources", "--ctr-scale", "percent"])
        self.assertIn("scale_warning", out)

    def test_without_the_combined_job_it_says_how_to_make_it(self):
        self.use(Fake(lambda m, p, q, b: {"jobs": []}))
        with self.assertRaises(Refusal) as e:
            reporting.main(["sources", "--ctr-scale", "percent"])
        self.assertIn("ensure-job", str(e.exception))


if __name__ == "__main__":
    unittest.main()


class Playlists(Patched):
    """`playlists --mine`: the channel's own playlists, so a proposal can name the ones a video joins
    by their YouTube ids (ADR-1090). A run only reads them: creating one is a channel change."""

    def playlist(self, n, privacy="public", count=3):
        return {"id": f"PL{n:032d}", "snippet": {"title": f"List {n}", "description": "d"},
                "status": {"privacyStatus": privacy}, "contentDetails": {"itemCount": count}}

    def test_every_page_is_read_and_each_playlist_named_by_id_title_and_privacy(self):
        def handler(m, p, q, b):
            self.assertEqual((m, p.rsplit("/", 1)[-1]), ("GET", "playlists"))
            self.assertEqual(q["mine"], "true")
            if q.get("pageToken") == "p2":
                return {"items": [self.playlist(3, "unlisted", 0)]}
            return {"items": [self.playlist(1), self.playlist(2, "private")], "nextPageToken": "p2"}
        fake = self.use(Fake(handler))
        code, out = self.run_main(data_api.main, ["playlists", "--mine"])
        self.assertEqual(code, 0)
        doc = json.loads(out)
        self.assertEqual([(p["id"][-1], p["title"], p["privacy"], p["item_count"]) for p in doc["playlists"]],
                         [("1", "List 1", "public", 3), ("2", "List 2", "private", 3), ("3", "List 3", "unlisted", 0)])
        self.assertEqual({p["description"] for p in doc["playlists"]}, {"d"})
        self.assertEqual(len(fake.calls), 2)
        self.assertEqual(doc["quota"]["data_api_units"], 2)
        self.assertTrue(all(c[0] == "GET" for c in fake.calls))

    def test_only_the_connected_channels_own_playlists(self):
        self.use(Fake(lambda m, p, q, b: {"items": []}))
        code, out = self.run_main(data_api.main, ["playlists"])
        self.assertEqual(code, 2)
        self.assertIn("--mine", json.loads(out)["error"])


class ChannelRowShowsWhatIsLive(unittest.TestCase):
    """#733: a step reuses the channel's live art and copy from `channels --mine`, not its public page."""

    def test_the_about_text_keywords_language_banner_and_avatar_are_printed(self):
        row = data_api.channel_row({"id": "UC" + "a" * 22, "snippet": {
            "title": "T", "description": "About", "thumbnails": {"default": {"url": "d"}, "high": {"url": "h"}}},
            "brandingSettings": {"channel": {"keywords": "a b", "defaultLanguage": "en"},
                                 "image": {"bannerExternalUrl": "b"}}})
        self.assertEqual((row["description"], row["keywords"], row["default_language"], row["banner_url"],
                          row["avatar_url"]), ("About", "a b", "en", "b", "h"))

    def test_a_channel_without_them_prints_none(self):
        row = data_api.channel_row({"id": "UC" + "a" * 22, "snippet": {"title": "T"}})
        self.assertEqual([row[k] for k in ("description", "keywords", "default_language", "banner_url",
                                           "avatar_url")], [None] * 5)
