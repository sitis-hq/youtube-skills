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
        self.token_calls += 1
        return 0, json.dumps({"success": True, "command": "oauth-token",
                              "data": {"accessToken": f"{TOKEN}-{self.token_calls}",
                                       "expiresAt": "2026-11-04T12:00:00Z"}}) + "\n", ""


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
        self.assertEqual((len(whole["items"]), whole["truncated"]), (150, False))

    # The dry scan of 2026-12-09: on two channels the uploads playlist's second page began with a video
    # the first page already held, and one video was on neither page. The pages were asked with the
    # tokens YouTube gave, so the playlist's order moved between the two requests: a pass that repeats
    # an id has skipped one, and only a pass without repeats is the whole channel.
    def shifting(self, passes_with_repeat: int):
        """Two pages of 50 + 5; the first `passes_with_repeat` passes show the playlist's order moving."""
        ids = [vid(i) for i in range(55)]
        state = {"pass": 0}

        def handler(m, path, q, b):
            if not q.get("pageToken"):
                state["pass"] += 1
                return {"items": [{"contentDetails": {"videoId": i, "videoPublishedAt": "2026-10-20T00:00:00Z"}}
                                  for i in ids[:50]], "nextPageToken": f"p{state['pass']}"}
            self.assertEqual(q["pageToken"], f"p{state['pass']}")  # the token YouTube gave, as given
            second = ids[50:]
            if state["pass"] <= passes_with_repeat:
                second = [ids[47]] + ids[51:]  # page 2 starts one back: ids[47] again, ids[50] on no page
            return {"items": [{"contentDetails": {"videoId": i, "videoPublishedAt": "2026-10-01T00:00:00Z"}}
                              for i in second]}
        return handler, ids, state

    def test_a_pass_that_repeats_an_id_is_read_again(self):
        handler, ids, state = self.shifting(1)
        fake = self.use(Fake(handler))
        out = data_api.main(["uploads", "--channel-id", "UC" + "b" * 22, "--max", "5000"])
        self.assertEqual(([i["video_id"] for i in out["items"]], out["truncated"]), (ids, False))
        self.assertEqual((state["pass"], len(fake.calls)), (2, 4))

    def test_a_channel_whose_every_pass_repeats_an_id_is_truncated_with_the_reason(self):
        handler, ids, state = self.shifting(99)
        self.use(Fake(handler))
        out = data_api.main(["uploads", "--channel-id", "UC" + "b" * 22, "--max", "5000"])
        self.assertEqual((out["truncated"], state["pass"]), (True, data_api.UPLOAD_READS))
        self.assertEqual(out["repeated"], [ids[47]])
        self.assertIn(ids[47], out["truncated_reason"])
        got = [i["video_id"] for i in out["items"]]
        self.assertEqual(len(got), len(set(got)))  # each id once: the repeat is said, not listed twice


class Search(Patched):
    def test_budget_refuses_before_any_call(self):
        fake = self.use(Fake(lambda *a: {}))
        code, out = self.run_main(data_api.main, ["search", "--q", "lofi", "--pages", "3"])
        self.assertEqual(code, 2)
        self.assertIn("100 units", json.loads(out)["error"])
        self.assertEqual(fake.calls, [])

    def test_one_page_costs_100(self):
        self.use(Fake(lambda m, p, q, b: {"items": [{"id": {"videoId": vid(1)}, "snippet": {"title": "x"}}]}))
        out = data_api.main(["search", "--q", "lofi", "--published-after", "2026-10-01"])
        self.assertEqual(out["quota"]["data_api_units"], 100)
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
