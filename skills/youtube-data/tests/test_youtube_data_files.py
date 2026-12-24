"""transcript.py and thumbnails.py with the network replaced."""

import json
import os
import re
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parents[1] / "scripts"))
sys.path.insert(0, str(HERE.parents[3] / "lib"))

import thumbnails  # noqa: E402
import transcript  # noqa: E402
from ytskills.common import Refusal  # noqa: E402

VID = "abcdefghijk"
AUTO_VTT = """WEBVTT
Kind: captions
Language: en

00:00:00.000 --> 00:00:02.000 align:start position:0%
<SP>
so<00:00:00.500><c> today</c>

00:00:02.000 --> 00:00:04.000 align:start position:0%
so today
we<00:00:02.500><c> talk</c>
""".replace("<SP>", " ")


def subtitles_answer(items, task_code=20000, origin="en", translate="en", cost=0.006, code=20000):
    """A DataForSEO video_subtitles live/advanced answer in the documented shape (docs read 2026-12-24)."""
    task = {"id": "t1", "status_code": task_code, "status_message": "Ok." if task_code == 20000 else "No Search Results.",
            "cost": cost, "result_count": 1 if items is not None else 0,
            "data": {"se_type": "video_subtitles", "video_id": VID},
            "result": None if items is None else [{
                "video_id": VID, "title": "t", "origin_language": origin, "translate_language": translate,
                "subtitles_count": len(items), "items_count": len(items),
                "items": [{"type": "youtube_subtitles", "rank_group": i + 1, "rank_absolute": i + 1, "text": t,
                           "start_time": s, "end_time": e, "duration_time": round(e - s, 3)}
                          for i, (s, e, t) in enumerate(items)]}]}
    return {"version": "0.1", "status_code": code, "status_message": "Ok." if code == 20000 else "Payment Required.",
            "cost": cost, "tasks_count": 1, "tasks_error": 0 if task_code == 20000 else 1, "tasks": [task]}


SPOKEN = [(1.12, 6.0, "so today &amp; tomorrow"), (6.0, 9.5, "we talk"), (9.5, 9.5, "  ")]


class Transcript(unittest.TestCase):
    """transcript.py takes a video's subtitles from DataForSEO through youtube-demand's dfs.py, never
    from YouTube's pages; dfs.call is the network and is replaced."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.sent = []
        self.real_call = transcript.dfs.call
        self.addCleanup(setattr, transcript.dfs, "call", self.real_call)
        self.answer(subtitles_answer(SPOKEN))

    def answer(self, doc, http=200):
        def call(method, path, tasks):
            self.sent.append((method, path, tasks))
            return http, json.dumps(doc).encode()
        transcript.dfs.call = call

    def path(self, name):
        return str(Path(self.dir.name) / name)

    def test_subtitles_come_from_dataforseo_with_timings_and_the_answer_is_kept(self):
        res = transcript.main(["--id", VID, "--lang", "en", "--location", "Germany", "--out", self.path("t.srt")])
        self.assertEqual(self.sent, [("POST", "/v3/serp/youtube/video_subtitles/live/advanced",
                                      [{"video_id": VID, "location_name": "Germany", "language_code": "en",
                                        "subtitles_translate_language": "en"}])])
        srt = Path(self.path("t.srt")).read_text()
        self.assertIn("00:00:01,120 --> 00:00:06,000\nso today & tomorrow", srt)
        self.assertEqual((res["cues"], res["words"], res["cost_usd"]), (2, 6, 0.006))
        self.assertEqual(res["response"], self.path("t.srt.dataforseo.json"))
        self.assertTrue(Path(res["response"]).exists())
        self.assertIsNone(res["auto"])
        self.assertFalse(res["translated"])

    def test_a_location_code_is_sent_as_a_code(self):
        transcript.main(["--id", VID, "--location", "2840", "--out", self.path("t.txt"), "--format", "txt"])
        self.assertEqual(self.sent[0][2][0]["location_code"], 2840)
        self.assertEqual(Path(self.path("t.txt")).read_text(), "so today & tomorrow\nwe talk\n")

    def test_a_translation_is_said_to_be_one(self):
        self.answer(subtitles_answer(SPOKEN, origin="es", translate="en"))
        res = transcript.main(["--id", VID, "--lang", "en", "--out", self.path("t.srt")])
        self.assertTrue(res["translated"])
        self.assertEqual(res["origin_language"], "es")

    def test_no_subtitles_is_reported_not_refused(self):
        for doc in (subtitles_answer([]), subtitles_answer(None, task_code=40102)):
            with self.subTest(doc["tasks"][0]["status_code"]):
                for f in Path(self.dir.name).iterdir():
                    f.unlink()
                self.answer(doc)
                res = transcript.main(["--id", VID, "--out", self.path("t.srt")])
                self.assertFalse(res["available"])
                self.assertFalse(Path(self.path("t.srt")).exists())
                self.assertEqual(res["cost_usd"], 0.006)

    def test_a_failed_task_and_an_account_error_are_refusals(self):
        self.answer(subtitles_answer(None, task_code=40501))
        with self.assertRaises(Refusal) as e:
            transcript.main(["--id", VID, "--out", self.path("a.srt")])
        self.assertIn("40501", str(e.exception))
        self.answer(subtitles_answer(None, code=40200), http=402)
        with self.assertRaises(Refusal) as e:
            transcript.main(["--id", VID, "--out", self.path("b.srt")])
        self.assertIn("40200", str(e.exception))

    def test_a_saved_answer_is_not_bought_twice_and_converts_from_file_at_no_cost(self):
        transcript.main(["--id", VID, "--out", self.path("t.srt")])
        with self.assertRaises(Refusal) as e:
            transcript.main(["--id", VID, "--out", self.path("t.srt")])
        self.assertIn("--from-file", str(e.exception))
        self.assertEqual(len(self.sent), 1)
        # Whatever the saved file is named, it is read as the answer it is, and adds nothing to the spend.
        Path(self.path("t.srt.dataforseo.json")).rename(self.path("answer.txt"))
        res = transcript.main(["--from-file", self.path("answer.txt"), "--out", self.path("again.srt")])
        self.assertEqual((res["cues"], res["video_id"]), (2, VID))
        self.assertEqual((res["cost_usd"], res["cost_usd_paid_earlier"]), (0, 0.006))
        self.assertEqual(len(self.sent), 1)

    def test_a_saved_answer_without_subtitles_converts_to_none_available(self):
        self.answer(subtitles_answer(None, task_code=40102))
        transcript.main(["--id", VID, "--out", self.path("t.srt")])
        res = transcript.main(["--from-file", self.path("t.srt.dataforseo.json"), "--out", self.path("o.srt")])
        self.assertFalse(res["available"])
        self.assertEqual(res["cost_usd"], 0)

    def test_a_saved_failed_task_is_named_for_a_retry_not_for_conversion(self):
        self.answer(subtitles_answer(None, task_code=40501))
        with self.assertRaises(Refusal):
            transcript.main(["--id", VID, "--out", self.path("t.srt")])
        with self.assertRaises(Refusal) as e:
            transcript.main(["--id", VID, "--out", self.path("t.srt")])
        self.assertIn("failed subtitles task (40501)", str(e.exception))
        self.assertEqual(len(self.sent), 1)

    def test_an_unsupported_language_is_said_so(self):
        doc = subtitles_answer([])
        doc["tasks"][0]["result"][0]["unsupported_language"] = True
        self.answer(doc)
        res = transcript.main(["--id", VID, "--lang", "xx", "--out", self.path("t.srt")])
        self.assertFalse(res["available"])
        self.assertIn("does not support the language", res["reason"])

    def test_missing_credentials_are_named_before_anything_is_spent(self):
        transcript.dfs.call = self.real_call  # the real one, which reads the environment
        env = {k: v for k, v in os.environ.items() if not k.startswith("DATAFORSEO_")}
        with mock.patch.dict(os.environ, env, clear=True):
            with mock.patch.object(transcript.dfs.urllib.request, "urlopen") as net:
                with self.assertRaises(Refusal) as e:
                    transcript.main(["--id", VID, "--out", self.path("t.srt")])
        net.assert_not_called()
        self.assertIn("DATAFORSEO_LOGIN", str(e.exception))

    def test_from_file(self):
        src = Path(self.path("a.vtt"))
        src.write_text(AUTO_VTT)
        res = transcript.main(["--from-file", str(src), "--out", self.path("o.srt")])
        self.assertEqual((res["cues"], res["words"]), (2, 4))
        self.assertEqual(self.sent, [])


class NoPublicPages(unittest.TestCase):
    """The owner's decision of 2026-12-24 (#733): no script reads YouTube's public pages or starts
    yt-dlp; the Data API and DataForSEO are the routes."""

    def test_no_script_or_library_names_yt_dlp(self):
        root = HERE.parents[3]
        # recipe_audit.py names it to turn a recipe that names it red.
        allowed = {root / "skills/youtube-records/scripts/recipe_audit.py"}
        offenders = [str(p.relative_to(root)) for p in [*root.glob("skills/*/scripts/*.py"), *root.glob("lib/**/*.py")]
                     if p not in allowed and re.search(r"yt[-_]dlp", p.read_text(encoding="utf-8"), re.I)]
        self.assertEqual(offenders, [])


def jpeg(w: int, h: int) -> bytes:
    app0 = b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\x00" + b"\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    sof = b"\xff\xc0" + struct.pack(">HBHHB", 17, 8, h, w, 3) + b"\x00" * 9
    return b"\xff\xd8" + app0 + sof + b"\xff\xd9"


def webp_vp8x(w: int, h: int) -> bytes:
    body = b"VP8X" + struct.pack("<I", 10) + b"\x00\x00\x00\x00" + (w - 1).to_bytes(3, "little") \
        + (h - 1).to_bytes(3, "little")
    return b"RIFF" + struct.pack("<I", len(body) + 4) + b"WEBP" + body


class Thumbnails(unittest.TestCase):
    def serve(self, files):
        asked = []

        def get(url):
            asked.append(url)
            return (200, files[url]) if url in files else (404, b"")
        saved = thumbnails.http_get
        thumbnails.http_get = get
        self.addCleanup(setattr, thumbnails, "http_get", saved)
        return asked

    def test_image_sizes_are_read_from_bytes(self):
        self.assertEqual(thumbnails.image_info(jpeg(1280, 720)), ("jpg", 1280, 720))
        self.assertEqual(thumbnails.image_info(webp_vp8x(1280, 720)), ("webp", 1280, 720))
        self.assertIsNone(thumbnails.image_info(b"<html>"))

    def test_falls_back_past_missing_maxres_and_placeholder(self):
        base = f"https://i.ytimg.com/vi/{VID}/"
        asked = self.serve({base + "maxresdefault.jpg": jpeg(120, 90), base + "sddefault.jpg": jpeg(640, 480)})
        with tempfile.TemporaryDirectory() as d:
            res = thumbnails.main(["--id", VID, "--out-dir", d])
            t = res["thumbnails"][0]
            self.assertTrue(Path(t["path"]).exists())
        self.assertEqual((t["width"], t["format"]), (640, "jpg"))
        self.assertEqual(len(asked), 3)

    def test_webp_keeps_its_extension(self):
        self.serve({f"https://i.ytimg.com/vi_webp/{VID}/maxresdefault.webp": webp_vp8x(1280, 720)})
        with tempfile.TemporaryDirectory() as d:
            t = thumbnails.main(["--id", VID, "--out-dir", d])["thumbnails"][0]
        self.assertTrue(t["path"].endswith(f"{VID}.webp"))

    def test_nothing_found_is_reported_per_video(self):
        self.serve({})
        with tempfile.TemporaryDirectory() as d:
            res = thumbnails.main(["--id", VID, "--out-dir", d])
        self.assertEqual((res["downloaded"], res["failed"]), (0, 1))
        self.assertEqual(len(res["thumbnails"][0]["tried"]), 6)


if __name__ == "__main__":
    unittest.main()
