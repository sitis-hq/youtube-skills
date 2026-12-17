"""`records.py match-uploads`: which of the channel's uploads are a release's videos.

Why these tests. A release made before the records can be public with no record of it, so a step reads
the channel; what it reads must not mistake another song, a mix or a cut-down Short for the release's
full video. Each rule of the match is a way the earlier reading went wrong: a title that only contains
the song's words inside longer words, an id a mix or another release already owns, and a length that
cannot tell a full video from a Short.
"""

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import records  # noqa: E402

SPEC = "11111111-1111-4111-8111-111111111111"
OTHER = "22222222-2222-4222-8222-222222222222"
MIX = "33333333-3333-4333-8333-333333333333"
NOW = "2026-12-09T12:00:00Z"
AUDIO = 200.0


def video(vid: str, title: str, seconds: float | None, privacy: str = "public", publish_at: str | None = None,
          published_at: str = "2026-02-27T15:00:00Z") -> dict:
    return {"video_id": vid, "title": title, "duration_s": seconds, "privacy": privacy,
            "upload_status": "processed", "publish_at": publish_at, "published_at": published_at}


def match(videos: list[dict], recs: list[dict] | None = None, publications: list[dict] | None = None,
          **kw) -> dict:
    return records.match_uploads(title="Fly High", videos=videos, audio_seconds=AUDIO, release=SPEC,
                                 records_list=recs or [], performer="Neon Hearts", now=NOW,
                                 publications=records.publication_facts({"publications": publications or []}),
                                 **kw)


def ids(out: dict, cls: str | None = None) -> list[str]:
    return [c["video_id"] for c in out["candidates"] if cls is None or c["class"] == cls]


class WholeTokens(unittest.TestCase):
    def test_the_songs_words_must_be_a_contiguous_run_of_whole_words(self):
        out = match([video("aaaaaaaaaa1", "Neon Hearts – Fly High 🤠 (Official Music Video)", 199),
                     video("aaaaaaaaaa2", "Fly high, old friend, fly high", 198),
                     video("aaaaaaaaaa3", "Fly Highway (Official Video)", 199),
                     video("aaaaaaaaaa4", "Butterfly High", 199),
                     video("aaaaaaaaaa5", "High to Fly", 199),
                     video("aaaaaaaaaa6", "Fly Higher", 199)])
        self.assertEqual(ids(out), ["aaaaaaaaaa1", "aaaaaaaaaa2"])

    def test_punctuation_case_and_the_ignored_words_do_not_break_a_run(self):
        out = match([video("aaaaaaaaaa1", "FLY—HIGH!", 199),
                     video("aaaaaaaaaa2", "Fly (Official Video) High", 199)])
        self.assertEqual(ids(out), ["aaaaaaaaaa1", "aaaaaaaaaa2"])

    def test_a_song_whose_title_holds_an_ignored_word_keeps_it(self):
        out = records.match_uploads(title="Music Box", videos=[video("aaaaaaaaaa1", "Music Box (Visualizer)", 199),
                                                               video("aaaaaaaaaa2", "Box", 199)],
                                    audio_seconds=AUDIO, release=SPEC, records_list=[], publications=[], now=NOW)
        self.assertEqual(ids(out), ["aaaaaaaaaa1"])

    def test_a_genre_word_given_to_ignore_is_ignored_beside_the_title(self):
        out = match([video("aaaaaaaaaa1", "Fly High | Outlaw", 199), video("aaaaaaaaaa2", "Fly High (Outlaw Country)", 199)],
                    ignore=["outlaw", "country"])
        self.assertEqual({c["video_id"]: c["class"] for c in out["candidates"]},
                         {"aaaaaaaaaa1": "full", "aaaaaaaaaa2": "full"})

    def test_an_ignored_word_inside_the_title_breaks_the_run(self):
        self.assertEqual(ids(match([video("aaaaaaaaaa1", "Fly Outlaw High", 199)], ignore=["outlaw"])), [])


class WholeTitle(unittest.TestCase):
    """Every song runs three or four minutes, so length cannot tell two songs apart: the title must be the
    song's own, whole. "Fly High Again" is another song until the owner says otherwise."""

    def test_a_title_with_words_beyond_the_songs_is_asked_and_names_them(self):
        out = match([video("aaaaaaaaaa1", "Fly High Again (Official Video)", 199),
                     video("aaaaaaaaaa2", "Fly High (Official Video)", 199),
                     video("aaaaaaaaaa3", "Fly High - Lyric Video", 199),
                     video("aaaaaaaaaa4", "Neon Hearts - Fly High", 199)])
        got = {c["video_id"]: c["class"] for c in out["candidates"]}
        self.assertEqual(got, {"aaaaaaaaaa1": "ask", "aaaaaaaaaa2": "full", "aaaaaaaaaa3": "full",
                               "aaaaaaaaaa4": "full"})
        self.assertEqual(out["candidates"][0]["extra_words"], ["again"])

    # A noise word counts only in a block beside the title: a bracket, a tag, or a part after a separator.
    # Inside the title's own words it is a word of another song (review 3, H3): "Love Story" is not "Love".
    def song(self, title: str, *videos: dict) -> dict:
        out = records.match_uploads(title=title, videos=list(videos), audio_seconds=190, release=SPEC,
                                    records_list=[], publications=[], performer="Neon Hearts", now=NOW)
        return {c["video_id"]: (c["class"], c.get("extra_words")) for c in out["candidates"]}

    def test_a_noise_word_inside_the_title_is_another_songs_word(self):
        self.assertEqual(self.song("Love", video("aaaaaaaaaa1", "Love Story (Official Video)", 200)),
                         {"aaaaaaaaaa1": ("ask", ["story"])})
        self.assertEqual(self.song("Midnight", video("aaaaaaaaaa1", "Midnight Music", 195)),
                         {"aaaaaaaaaa1": ("ask", ["music"])})
        self.assertEqual(self.song("Games", video("aaaaaaaaaa1", "Video Games", 195)),
                         {"aaaaaaaaaa1": ("ask", ["video"])})

    def test_noise_in_a_bracket_a_tag_or_after_a_separator_is_dropped(self):
        got = self.song("Love", video("aaaaaaaaaa1", "Love (Official Music Video)", 195),
                        video("aaaaaaaaaa2", "Love | Lyrics", 195), video("aaaaaaaaaa3", "Love - Official Audio", 195),
                        video("aaaaaaaaaa4", "Neon Hearts – Love [4K]", 195), video("aaaaaaaaaa5", "Love #shorts", 40),
                        video("aaaaaaaaaa6", "Neon Hearts Love", 195))
        self.assertEqual({k: v[0] for k, v in got.items()}, {"aaaaaaaaaa1": "full", "aaaaaaaaaa2": "full",
                         "aaaaaaaaaa3": "full", "aaaaaaaaaa4": "full", "aaaaaaaaaa5": "short", "aaaaaaaaaa6": "full"})

    def test_a_word_beside_the_title_that_is_not_noise_is_still_asked(self):
        self.assertEqual(self.song("Love", video("aaaaaaaaaa1", "Love (Acoustic)", 195)),
                         {"aaaaaaaaaa1": ("ask", ["acoustic"])})

    def test_the_songs_words_split_by_a_separator_are_still_found_and_asked(self):
        # Never "not found" on a split: a missed upload would read as "not out".
        out = records.match_uploads(title="Fly High", videos=[video("aaaaaaaaaa1", "Fly - High", 195)],
                                    audio_seconds=190, release=SPEC, records_list=[], publications=[], now=NOW)
        self.assertEqual([(c["class"], c.get("split_by_separator")) for c in out["candidates"]], [("ask", True)])

    def test_a_song_whose_title_holds_a_separator_keeps_it(self):
        self.assertEqual(self.song("Love: Part 2", video("aaaaaaaaaa1", "Love: Part 2 (Official Video)", 195)),
                         {"aaaaaaaaaa1": ("full", None)})

    def test_a_short_with_more_words_is_asked_too(self):
        out = match([video("aaaaaaaaaa1", "Fly High Home", 40), video("aaaaaaaaaa2", "Fly High #shorts", 40)])
        self.assertEqual({c["video_id"]: c["class"] for c in out["candidates"]},
                         {"aaaaaaaaaa1": "ask", "aaaaaaaaaa2": "short"})


class Length(unittest.TestCase):
    def test_full_short_and_between_are_told_by_the_songs_own_length(self):
        out = match([video("aaaaaaaaaa1", "Fly High", 160),   # 80 %: full
                     video("aaaaaaaaaa2", "Fly High", 59),    # short and under half
                     video("aaaaaaaaaa3", "Fly High", 120),   # between: asked
                     video("aaaaaaaaaa4", "Fly High", None)])  # unknown: asked
        self.assertEqual({c["video_id"]: c["class"] for c in out["candidates"]},
                         {"aaaaaaaaaa1": "full", "aaaaaaaaaa2": "short", "aaaaaaaaaa3": "ask", "aaaaaaaaaa4": "ask"})

    def test_a_short_song_never_makes_a_long_short(self):
        # A 100 s song: a 70 s clip is over half of it, so it is asked, not taken as a Short.
        out = records.match_uploads(title="Fly High", videos=[video("aaaaaaaaaa1", "Fly High", 70)],
                                    audio_seconds=100, release=SPEC, records_list=[], publications=[], now=NOW)
        self.assertEqual(out["candidates"][0]["class"], "ask")

    def test_the_story_marker_is_reported(self):
        out = match([video("aaaaaaaaaa1", "Fly High (Story)", 40), video("aaaaaaaaaa2", "Fly High", 40)])
        self.assertEqual({c["video_id"]: c["story"] for c in out["candidates"]},
                         {"aaaaaaaaaa1": True, "aaaaaaaaaa2": False})


class Status(unittest.TestCase):
    def test_public_scheduled_private_and_unlisted_are_told_apart(self):
        out = match([video("aaaaaaaaaa1", "Fly High", 199),
                     video("aaaaaaaaaa2", "Fly High", 199, "private", "2026-12-20T00:00:00Z"),
                     video("aaaaaaaaaa3", "Fly High", 199, "private", "2026-12-01T00:00:00Z"),
                     video("aaaaaaaaaa4", "Fly High", 199, "private"),
                     video("aaaaaaaaaa5", "Fly High", 199, "unlisted")])
        self.assertEqual({c["video_id"]: c["status"] for c in out["candidates"]},
                         {"aaaaaaaaaa1": "public", "aaaaaaaaaa2": "scheduled", "aaaaaaaaaa3": "private",
                          "aaaaaaaaaa4": "private", "aaaaaaaaaa5": "unlisted"})


def pub(vid: str, set_key: str = f"release:{SPEC}", role: str = "full-16x9", fmt: str | None = None,
        state: str = "published") -> dict:
    """One item of a `list-publications` answer that the platform holds as `vid`."""
    return {"id": f"pub-{vid}", "setKey": set_key, "destinationId": "dest", "role": role, "state": state,
            "source": {"idea": None, "plan": None, "format": fmt}, "needsOwner": None, "metadata": {"title": "t"},
            "platformRef": {"id": vid, "url": None}, "visibility": None, "timing": {"kind": "on_approval"}}


class Excluded(unittest.TestCase):
    """Only an id a publication gives to another set, or a mix record to another release, is excluded.

    What went out is the publications' (ADR-689): an id this release's own set holds is its whatever
    the title says, and an id another set holds (another release, the Mix, a refresh of this song) is
    that set's. An old upload claim, a `youtube:` row or a `publish` record owns nothing any more: such
    a video is a plain candidate, matched by its title, and the owner settles it.
    """

    def test_ids_other_sets_hold_are_excluded_and_this_sets_own_are_kept(self):
        pubs = [pub("bbbbbbbbbb1", f"release:{OTHER}"),
                pub("bbbbbbbbbb3", role="short-9x16"),
                pub("bbbbbbbbbb5", f"mix:{MIX}", "mix-long"),
                pub("bbbbbbbbbb9", f"refresh:{MIX}:1"),
                pub("bbbbbbbbbc2", state="handed_off")]
        recs = [
            {"key": f"mix:{MIX}", "data": {"spec": MIX, "songs": [
                {"release": SPEC, "title": "Fly High", "duration": 199, "video_id": "bbbbbbbbbb6"},
                {"release": OTHER, "title": "Fly High Home", "duration": 199, "video_id": "bbbbbbbbbb7"}]}},
            # Old rows of the uploading recipes own nothing now.
            {"key": "publish:bbbbbbbbbb2", "data": {"video_id": "bbbbbbbbbb2", "release": OTHER}},
            {"key": "claim:upload:video:abcdef123456", "data": {"result": {"video_id": "bbbbbbbbbb8"}}},
            {"key": f"youtube:{OTHER}:long", "data": {"video_id": "bbbbbbbbbb4"}},
            {"key": f"release:{OTHER}", "data": {"spec": OTHER, "video_id": "bbbbbbbbbc0"}},
            {"key": "studio:bbbbbbbbbc1", "data": {"video_id": "bbbbbbbbbc1"}},
        ]
        vids = [video(f"bbbbbbbbb{n}", "Fly High (Official Music Video)", 199)
                for n in ("b1", "b2", "b3", "b4", "b5", "b6", "b7", "b8", "b9", "c0", "c1", "c2")]
        out = match(vids, recs, publications=pubs)
        self.assertEqual(ids(out), ["bbbbbbbbbb2", "bbbbbbbbbb3", "bbbbbbbbbb4", "bbbbbbbbbb6", "bbbbbbbbbb8",
                                    "bbbbbbbbbc0", "bbbbbbbbbc1", "bbbbbbbbbc2"])
        self.assertEqual({e["video_id"]: e["owned_by"] for e in out["excluded"]},
                         {"bbbbbbbbbb1": f"publication:release:{OTHER}:full-16x9",
                          "bbbbbbbbbb5": f"publication:mix:{MIX}:mix-long",
                          "bbbbbbbbbb7": f"mix:{MIX}",
                          "bbbbbbbbbb9": f"publication:refresh:{MIX}:1:full-16x9"})
        by_id = {c["video_id"]: c for c in out["candidates"]}
        self.assertEqual(by_id["bbbbbbbbbb3"]["publication"],
                         {"id": "pub-bbbbbbbbbb3", "set_key": f"release:{SPEC}", "role": "short-9x16",
                          "state": "published", "out": "public"})
        self.assertEqual(by_id["bbbbbbbbbc2"]["publication"]["out"], "scheduled")
        self.assertEqual(by_id["bbbbbbbbbb6"]["recorded"], f"mix:{MIX}")
        for vid in ("bbbbbbbbbb2", "bbbbbbbbbb4", "bbbbbbbbbb8", "bbbbbbbbbc0", "bbbbbbbbbc1"):
            self.assertIsNone(by_id[vid]["publication"], vid)
            self.assertIsNone(by_id[vid]["recorded"], vid)
            self.assertNotIn("owned_by_unattributed", by_id[vid], vid)

    def test_a_video_this_set_holds_is_its_whatever_its_title_says(self):
        # The dry scan of 2026-12-09: a release's preview was titled with the song's name cut short (its
        # first word left out), so the title match never saw it.
        out = match([video("dddddddddd1", "Neon Hearts – High drops Sat", 31),
                     video("dddddddddd2", "Neon Hearts – High drops Sat", 31)],
                    publications=[pub("dddddddddd1", role="preview-9x16", fmt="short")])
        self.assertEqual(ids(out), ["dddddddddd1"])  # the twin the queue does not hold is still no candidate
        got = out["candidates"][0]
        self.assertEqual((got["publication"]["role"], got["class"], got["status"], got.get("title_without_song")),
                         ("preview-9x16", "short", "public", True))

    def test_a_video_another_set_holds_stays_out_whatever_its_title(self):
        out = match([video("dddddddddd3", "Neon Hearts – High drops Sat", 31)],
                    publications=[pub("dddddddddd3", f"mix:{MIX}", "mix-long")])
        self.assertEqual((ids(out), out["excluded"]), ([], []))

    def test_a_held_video_titled_as_another_release_is_asked(self):
        # The set holding it is stronger than a title, but a recorded scan answer can be wrong: a title
        # that names another release of the recipe is the two disagreeing, which the owner settles.
        recs = [{"key": f"release:{OTHER}", "data": {"spec": OTHER, "title": "Paper Moon"}}]
        out = match([video("dddddddddd1", "Neon Hearts – Paper Moon (Official Video)", 199)], recs,
                    publications=[pub("dddddddddd1")])
        got = out["candidates"][0]
        self.assertEqual((got["class"], got.get("names_another_release")), ("ask", "Paper Moon"))

    def test_a_video_two_sets_hold_is_asked(self):
        pubs = [pub("dddddddddd1"), pub("dddddddddd1", f"mix:{MIX}", "mix-long")]
        for title in ("Neon Hearts – Fly High (Official Video)", "Neon Hearts – High drops Sat"):
            out = match([video("dddddddddd1", title, 199)], publications=pubs)
            got = out["candidates"][0]
            self.assertEqual((got["class"], got.get("also_recorded_by")),
                             ("ask", [f"publication:mix:{MIX}:mix-long"]), title)

    def test_a_set_owns_its_video_whatever_the_items_state(self):
        # A scheduled video dropped by a re-plan closes as cancelled and stays private on the channel
        # (ADR-694); an act being settled may already have made its video. Either is still that set's.
        for state in ("cancelled", "settling", "needs_owner"):
            with self.subTest(state=state):
                out = match([video("dddddddddd4", "Fly High (Official Video)", 199, "private")],
                            publications=[pub("dddddddddd4", f"release:{OTHER}", state=state)])
                self.assertEqual([e["video_id"] for e in out["excluded"]], ["dddddddddd4"])

    def test_a_video_the_queue_does_not_hold_is_a_plain_candidate(self):
        # An upload the old recipe made and never recorded, or one posted by hand: no publication holds it,
        # so the step matches it by title and the owner says whose it is before anything is recorded.
        out = match([video("cccccccccc1", "Fly High (Official Music Video)", 199, "private",
                           "2027-02-12T19:00:00Z")])
        self.assertEqual(out["excluded"], [])
        self.assertEqual([(c["video_id"], c["class"], c["status"], c["publication"]) for c in out["candidates"]],
                         [("cccccccccc1", "full", "scheduled", None)])


class MixLength(unittest.TestCase):
    """A full video is the song's own length: a mix or any much longer upload is never one."""

    def test_a_mix_length_upload_with_the_songs_name_is_asked(self):
        out = match([video("dddddddddd1", "Country Mix: Fly High, Paper Moon and more", 3600),
                     video("dddddddddd2", "Fly High (Extended)", 1.3 * AUDIO),
                     video("dddddddddd3", "Fly High", 1.25 * AUDIO)])
        self.assertEqual({c["video_id"]: c["class"] for c in out["candidates"]},
                         {"dddddddddd1": "ask", "dddddddddd2": "ask", "dddddddddd3": "full"})


class Cli(unittest.TestCase):
    def run_cli(self, *argv: str) -> tuple[int, dict]:
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = records.main(list(argv))
        return code, json.loads(buf.getvalue())

    def files(self, videos: list[dict], publications: list[dict] | None = None) -> Path:
        d = Path(tempfile.mkdtemp())
        (d / "uploads.json").write_text(json.dumps({"ok": True, "channel_id": "UC" + "a" * 22, "items": [],
                                                    "videos": videos}))
        (d / "pubs.json").write_text(json.dumps({"success": True, "command": "list-publications",
                                                 "data": {"publications": publications or []}}))
        return d

    def test_the_command_reads_the_uploads_the_publications_and_the_records(self):
        d = self.files([video("aaaaaaaaaa1", "Fly High", 199), video("aaaaaaaaaa2", "Fly High", 199)],
                       [pub("aaaaaaaaaa2", f"mix:{MIX}", "mix-long")])
        (d / "records.json").write_text(json.dumps([]))
        code, out = self.run_cli("match-uploads", "--title", "Fly High", "--audio-seconds", "200",
                                 "--uploads-file", str(d / "uploads.json"), "--publications-file", str(d / "pubs.json"),
                                 "--records-file", str(d / "records.json"), "--release", SPEC, "--now", NOW)
        self.assertEqual((code, ids(out, "full"), [e["video_id"] for e in out["excluded"]]),
                         (0, ["aaaaaaaaaa1"], ["aaaaaaaaaa2"]))

    def test_without_the_publications_the_scan_is_refused(self):
        # Read without them, every video the queue holds for another set would look like this release's
        # or like nobody's: the scan would propose again what is already out.
        d = self.files([video("aaaaaaaaaa1", "Fly High", 199)])
        code, out = self.run_cli("match-uploads", "--title", "Fly High", "--audio-seconds", "200",
                                 "--uploads-file", str(d / "uploads.json"), "--release", SPEC)
        self.assertEqual(code, 2)
        (d / "bad.json").write_text(json.dumps({"success": False, "error": {"message": "refused"}}))
        code, out = self.run_cli("match-uploads", "--title", "Fly High", "--audio-seconds", "200",
                                 "--uploads-file", str(d / "uploads.json"), "--publications-file", str(d / "bad.json"),
                                 "--release", SPEC)
        self.assertEqual(code, 2, out)

    def test_the_answer_names_the_exact_files_it_was_made_from(self):
        # The scan checks these against the files it is given, so a match made from another list, or
        # without the records, cannot be passed off as this one.
        import hashlib
        d = self.files([video("aaaaaaaaaa1", "Fly High", 199)], [pub("aaaaaaaaaa9")])
        rec = d / "records.json"
        rec.write_text(json.dumps([{"key": f"release:{OTHER}", "data": {"spec": OTHER, "title": "Paper Moon"}}]))
        up, pubs = d / "uploads.json", d / "pubs.json"
        code, out = self.run_cli("match-uploads", "--title", "Fly High", "--audio-seconds", "200",
                                 "--uploads-file", str(up), "--publications-file", str(pubs),
                                 "--records-file", str(rec), "--release", SPEC)
        self.assertEqual(code, 0, out)
        self.assertEqual(out["uploads_sha256"], hashlib.sha256(up.read_bytes()).hexdigest())
        self.assertEqual(out["publications_sha256"], hashlib.sha256(pubs.read_bytes()).hexdigest())
        self.assertEqual(out["publications_count"], 1)
        self.assertEqual(out["records_sha256"], hashlib.sha256(rec.read_bytes()).hexdigest())
        self.assertEqual(out["records_count"], 1)
        code, out = self.run_cli("match-uploads", "--title", "Fly High", "--audio-seconds", "200",
                                 "--uploads-file", str(up), "--publications-file", str(pubs), "--release", SPEC)
        self.assertIsNone(out["records_sha256"])

    def test_a_records_file_of_an_unknown_shape_is_refused_never_read_as_empty(self):
        d = self.files([video("aaaaaaaaaa1", "Fly High", 199)])
        for shape in ({"items": [{"key": "mix:x", "data": {}}]}, "records", [{"data": {}}], 5):
            (d / "records.json").write_text(json.dumps(shape))
            code, out = self.run_cli("match-uploads", "--title", "Fly High", "--audio-seconds", "200",
                                     "--uploads-file", str(d / "uploads.json"),
                                     "--publications-file", str(d / "pubs.json"),
                                     "--records-file", str(d / "records.json"), "--release", SPEC)
            self.assertEqual(code, 2, (shape, out))
            self.assertIn("records file", out["error"])

    def test_uploads_without_their_status_are_refused(self):
        d = self.files([])
        (d / "uploads.json").write_text(json.dumps({"ok": True, "items": [{"video_id": "aaaaaaaaaa1"}]}))
        code, out = self.run_cli("match-uploads", "--title", "Fly High", "--audio-seconds", "200",
                                 "--uploads-file", str(d / "uploads.json"), "--publications-file", str(d / "pubs.json"),
                                 "--release", SPEC)
        self.assertEqual(code, 2)
        self.assertIn("--with-stats", out["error"])

    def test_an_empty_title_or_a_length_of_zero_is_refused(self):
        d = self.files([])
        for title, seconds in (("!!", "200"), ("Fly High", "0")):
            code, _ = self.run_cli("match-uploads", "--title", title, "--audio-seconds", seconds,
                                   "--uploads-file", str(d / "uploads.json"),
                                   "--publications-file", str(d / "pubs.json"), "--release", SPEC)
            self.assertEqual(code, 2, (title, seconds))


# The shapes of the released songs the scan read as having no full video: a song of two to three minutes,
# its full video a second or two longer, titled the way the release recipe builds titles,
# `Artist – Song (format) SubGenre` (song's seconds, video's seconds, subgenre).
SHORT_SONGS = ((149.2, 150, "Melodic Emo-Trap"), (125.6, 126, "Melodic Trap"), (146.96, 148, "Melodic Trap"),
               (165.0, 166, "Melodic Trap"), (155.0, 156, "Melodic Trap"), (160.96, 162, "Melodic Trap"),
               (123.6, 124, "Club Trap"))


def night_bus(videos: list[dict], pubs: list[dict] | None = None, seconds: float = 149.2, **kw) -> dict:
    return records.match_uploads(title="Night Bus", videos=videos, audio_seconds=seconds, release=SPEC,
                                 records_list=[], performer="Test Artist", now=NOW,
                                 publications=records.publication_facts({"publications": pubs or []}), **kw)


class Format(unittest.TestCase):
    """Each candidate's format, long or short, the one a step counts a full video by.

    A recorded full video under three minutes was read as a Short: the format was guessed from YouTube's
    180-second Short limit wherever the class was `ask`, and a subgenre after the title makes the class
    `ask`. The scan then saw no full video for a public song and answered "upload". A publication of this
    release's set names its format (its source's, or its role's), and that is what the release
    published; without one, the format is measured against the song's own length, never against 180 s
    alone.
    """

    def by_id(self, out: dict) -> dict:
        return {c["video_id"]: (c["format"], c["format_from"]) for c in out["candidates"]}

    def test_a_full_video_of_this_set_is_long_whatever_its_length_or_its_title(self):
        for song, seconds, sub in SHORT_SONGS:
            with self.subTest(sub=sub, seconds=seconds):
                out = night_bus([video("aaaaaaaaaa1", f"Test Artist – Night Bus (Official Music Video) {sub}",
                                       seconds)], [pub("aaaaaaaaaa1")], song)
                self.assertEqual(self.by_id(out), {"aaaaaaaaaa1": ("long", "publication")})

    def test_a_short_of_this_set_stays_short(self):
        out = night_bus([video("aaaaaaaaaa1", "Test Artist – Night Bus (Visualizer) Melodic Trap", 61)],
                        [pub("aaaaaaaaaa1", role="short-9x16")])
        self.assertEqual(self.by_id(out), {"aaaaaaaaaa1": ("short", "publication")})

    def test_the_source_format_names_it_before_the_role(self):
        # The census hands an old post's format in its source, and gives a second post of one role
        # `<role>-2` (ADR-814): the role's format holds for it too.
        out = night_bus([video("aaaaaaaaaa1", "Night Bus", 61), video("aaaaaaaaaa2", "Night Bus", 31),
                         video("aaaaaaaaaa3", "Night Bus", 61)],
                        [pub("aaaaaaaaaa1", role="short-9x16", fmt="long"),
                         pub("aaaaaaaaaa2", role="preview-9x16-2"),
                         pub("aaaaaaaaaa3", role="teaser")])
        self.assertEqual(self.by_id(out), {"aaaaaaaaaa1": ("long", "publication"),
                                           "aaaaaaaaaa2": ("short", "publication"),
                                           "aaaaaaaaaa3": ("short", "length")})

    def test_a_short_publication_never_makes_a_full_length_video_short(self):
        # An owner's "is the song" on a short song's full video could be recorded `short` by mistake: a
        # measured length outweighs it, so it cannot hide the full video. With no length, its `short` stands.
        out = night_bus([video("aaaaaaaaaa1", "Night Bus", 150), video("aaaaaaaaaa2", "Night Bus", None)],
                        [pub("aaaaaaaaaa1", role="short-9x16"), pub("aaaaaaaaaa2", role="short-9x16")])
        self.assertEqual(self.by_id(out), {"aaaaaaaaaa1": ("long", "length"),
                                           "aaaaaaaaaa2": ("short", "publication")})

    def test_an_unrecorded_video_is_measured_against_the_songs_length(self):
        out = night_bus([video("aaaaaaaaaa1", "Test Artist – Night Bus (Official Music Video) Melodic Trap", 150),
                         video("aaaaaaaaaa2", "Night Bus #shorts", 60),
                         video("aaaaaaaaaa3", "Night Bus (Preview)", 30),
                         video("aaaaaaaaaa4", "Night Bus", 120)])  # 80 % of the song: its full video
        self.assertEqual(self.by_id(out), {"aaaaaaaaaa1": ("long", "length"), "aaaaaaaaaa2": ("short", "length"),
                                           "aaaaaaaaaa3": ("short", "length"), "aaaaaaaaaa4": ("long", "length")})

    def test_an_upload_over_three_minutes_is_never_a_short(self):
        out = night_bus([video("aaaaaaaaaa1", "Night Bus (Live)", 190)], seconds=400)
        self.assertEqual(self.by_id(out), {"aaaaaaaaaa1": ("long", "length")})

    def test_a_video_of_unknown_length_counts_as_long(self):
        # In doubt the upload is refused ("already out"), never doubled.
        out = night_bus([video("aaaaaaaaaa1", "Night Bus", None)])
        self.assertEqual(self.by_id(out), {"aaaaaaaaaa1": ("long", "length")})

    def test_another_sets_publication_gives_this_release_no_format(self):
        out = night_bus([video("aaaaaaaaaa1", "Night Bus", 61)], [pub("aaaaaaaaaa1", f"refresh:{MIX}:1")])
        self.assertEqual(out["candidates"], [])


class SubgenreSuffix(unittest.TestCase):
    """The release recipe titles a video `Artist – Song (format) SubGenre`: the subgenre, given as the
    words to ignore, is the channel's tag after the format's bracket, not a word of another song."""

    def classes(self, title: str, ignore: list[str], seconds: float = 150) -> dict:
        out = night_bus([video("aaaaaaaaaa1", title, seconds)], ignore=ignore)
        return {c["video_id"]: (c["class"], c.get("extra_words")) for c in out["candidates"]}

    def test_the_subgenre_after_the_formats_bracket_is_dropped(self):
        for _, seconds, sub in SHORT_SONGS:
            with self.subTest(sub=sub):
                self.assertEqual(self.classes(f"Test Artist – Night Bus (Official Music Video) {sub}", [sub], seconds),
                                 {"aaaaaaaaaa1": ("full", None)})

    def test_a_subgenre_written_as_one_word_is_dropped_too(self):
        self.assertEqual(self.classes("Test Artist – Night Bus (Official Music Video) [MelodicTrap]",
                                      ["Melodic Trap"]), {"aaaaaaaaaa1": ("full", None)})

    def test_without_the_subgenre_given_the_suffix_is_still_asked(self):
        self.assertEqual(self.classes("Test Artist – Night Bus (Official Music Video) Club Trap", []),
                         {"aaaaaaaaaa1": ("ask", ["club", "trap"])})

    def test_another_word_after_the_bracket_is_still_asked(self):
        self.assertEqual(self.classes("Test Artist – Night Bus (Official Music Video) Club Trap Remix",
                                      ["Club Trap"]), {"aaaaaaaaaa1": ("ask", ["remix"])})

    def test_a_word_between_the_song_and_the_bracket_is_still_asked(self):
        self.assertEqual(self.classes("Test Artist – Night Bus Again (Official Music Video) Club Trap",
                                      ["Club Trap"]), {"aaaaaaaaaa1": ("ask", ["again"])})

    def test_the_subgenre_inside_the_titles_own_words_is_still_another_songs(self):
        self.assertEqual(self.classes("Night Bus Club Trap", ["Club Trap"]),
                         {"aaaaaaaaaa1": ("ask", ["club", "trap"])})

    def test_a_bracket_in_another_segment_drops_nothing_from_the_songs(self):
        # The title's own "Trap" sits in the song's segment; the bracket and its tag are the performer's.
        self.assertEqual(self.classes("Night Bus Trap – Test Artist (Official Video) Trap", ["Trap"]),
                         {"aaaaaaaaaa1": ("ask", ["trap"])})
        self.assertEqual(self.classes("Night Bus Club | Test Artist (Official Video) Club", ["Club Trap"]),
                         {"aaaaaaaaaa1": ("ask", ["club"])})

    def test_a_subgenre_sharing_a_word_with_the_song_is_dropped_whole(self):
        out = records.match_uploads(title="Trap Love", videos=[video("aaaaaaaaaa1",
                                    "Test Artist – Trap Love (Official Video) Melodic Trap", 150)],
                                    audio_seconds=149.2, release=SPEC, records_list=[], publications=[], performer="Test Artist",
                                    now=NOW, ignore=["Melodic Trap"])
        self.assertEqual([(c["class"], c.get("extra_words")) for c in out["candidates"]], [("full", None)])

    def test_a_noise_word_after_a_bracket_is_left_to_the_title(self):
        # Only the given subgenre is dropped there: "Love (Official Video) Story" stays "Love Story".
        out = records.match_uploads(title="Love", videos=[video("aaaaaaaaaa1", "Love (Official Video) Story", 195)],
                                    audio_seconds=190, release=SPEC, records_list=[], publications=[], now=NOW, ignore=["Trap"])
        self.assertEqual([(c["class"], c.get("extra_words")) for c in out["candidates"]], [("ask", ["story"])])


if __name__ == "__main__":
    unittest.main()
