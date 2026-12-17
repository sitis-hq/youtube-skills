"""What went out is the publications' (ADR-689), and how a step reads them.

Why these tests. The recipes used to upload from inside a run and write a `publish` record of each video;
the readers (the release scan, Planning, Analytics, Recon, Channel Audit) decided from those records.
Now a run only proposes (`enqueue-publications`), the worker acts on what the owner approved, and the
one account of what went out is `list-publications`. Each test holds a place where reading that answer
wrongly would double a post or hide one: an item the platform may hold read as "not out", a set the run
reaches read as another's, a release-moment row the worker cannot read.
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
REFRESH = "44444444-4444-4444-8444-444444444444"
DEST = "55555555-5555-4555-8555-555555555555"


def item(set_key: str = f"release:{SPEC}", role: str = "full-16x9", state: str = "published",
         video: str | None = "aaaaaaaaaa1", reason: str | None = None, visibility: str | None = None,
         fmt: str | None = None, idea: str | None = None, plan: str | None = None) -> dict:
    """One item as `list-publications` answers it (apps/zar/worker/src/agent-verbs/handlers/publishing-reads.ts)."""
    return {"id": "66666666-6666-4666-8666-666666666666", "setKey": set_key, "destinationId": DEST,
            "role": role, "state": state, "fromThisStep": False, "follows": None,
            "source": {"idea": idea, "plan": plan, "format": fmt},
            "metadata": {"title": "Fly High (Official Video)"}, "links": [],
            "timing": {"kind": "instant", "at": "2026-12-18T10:00:00-03:00"}, "timeBinding": "anchored",
            "assetRefs": None, "review": None,
            "needsOwner": None if reason is None else {"reason": reason, "detail": None},
            "platformRef": None if video is None else {"id": video, "url": f"https://youtu.be/{video}"},
            "visibility": visibility, "cancelReason": None, "proposedAt": "2026-12-10T10:00:00Z"}


def answer(*items: dict) -> dict:
    """The CLI's envelope around the verb's data."""
    return {"success": True, "command": "list-publications", "data": {"publications": list(items)}}


def run(*argv: str) -> tuple[int, dict]:
    buf = io.StringIO()
    with redirect_stdout(buf):
        code = records.main(list(argv))
    return code, json.loads(buf.getvalue())


class ReadingTheAnswer(unittest.TestCase):
    def out(self, **kw) -> str:
        return records.publication_facts(answer(item(**kw)))[0]["out"]

    def test_an_item_not_yet_on_the_platform_is_queued(self):
        for state in ("proposed", "changes_requested", "approved"):
            with self.subTest(state=state):
                self.assertEqual(self.out(state=state, video=None), "queued")

    def test_an_act_in_progress_may_already_be_out(self):
        # Never "not out": a crash mid-upload is settled by the worker from the platform (ADR-684).
        for state in ("acting", "settling"):
            with self.subTest(state=state):
                self.assertEqual(self.out(state=state, video=None), "in_flight")

    def test_a_handed_off_youtube_item_is_scheduled(self):
        self.assertEqual(self.out(state="handed_off"), "scheduled")

    def test_a_published_item_reads_by_the_visibility_it_records(self):
        self.assertEqual(self.out(state="published"), "public")
        self.assertEqual(self.out(state="verified"), "public")
        self.assertEqual(self.out(state="verified", visibility="unlisted"), "unlisted")
        self.assertEqual(self.out(state="published", visibility="private"), "private")

    def test_an_imported_or_scanned_item_is_on_the_platform_with_its_visibility_unknown(self):
        # `record-publication` records no texts and no visibility (the census and the scan): the queue
        # knows the video is there, not whether it is public; the channel read tells.
        recorded = {**item(state="verified"), "metadata": None}
        self.assertEqual(records.publication_facts(answer(recorded))[0]["out"], "on_platform")
        self.assertEqual(records.publication_facts(answer({**recorded, "visibility": "unlisted"}))[0]["out"],
                         "unlisted")

    def test_an_unknown_outcome_is_never_read_as_not_out(self):
        self.assertEqual(self.out(state="needs_owner", reason="outcome_unknown", video=None), "unknown")
        # A reason this file does not know is never guessed to be "not out".
        self.assertEqual(self.out(state="needs_owner", reason="some_new_reason", video=None), "unknown")

    def test_a_video_public_early_is_public(self):
        # A re-time read back public (ADR-684, point 10): it is out, early, and held for the owner.
        self.assertEqual(self.out(state="needs_owner", reason="published_early"), "public")

    def test_every_hold_the_queue_knows_is_mapped(self):
        # The queue's reasons, copied from PublicationState.ts NEEDS_OWNER_REASONS: when the queue adds
        # one, add it here and map it on purpose (until then it reads as unknown).
        self.assertEqual(sorted(records.NEEDS_OWNER_OUT), sorted((
            "too_late", "asset_changed", "too_close_to_retime", "published_early", "outcome_unknown",
            "release_changed", "quota_spent", "read_back_defect", "withdraw_at_platform", "retime_not_later",
            "too_close_to_delay", "clock_skew", "not_public", "attempts_exhausted", "handoff_time_passed",
            "link_target_gone")))

    def test_a_hold_on_an_item_the_platform_holds_keeps_it_on_the_platform(self):
        # A video handed off to YouTube goes public at its time on its own, held or not (ADR-692).
        for reason in ("release_changed", "too_close_to_delay", "too_close_to_retime", "retime_not_later",
                       "withdraw_at_platform", "quota_spent", "clock_skew"):
            with self.subTest(reason=reason):
                self.assertEqual(self.out(state="needs_owner", reason=reason), "on_platform")
        for reason in ("read_back_defect", "not_public"):
            self.assertEqual(self.out(state="needs_owner", reason=reason), "on_platform")

    def test_a_hold_before_the_platform_holds_anything_is_queued(self):
        for reason in ("release_changed", "too_late", "asset_changed", "attempts_exhausted", "quota_spent",
                       "clock_skew", "handoff_time_passed", "link_target_gone"):
            with self.subTest(reason=reason):
                self.assertEqual(self.out(state="needs_owner", reason=reason, video=None), "queued")

    def test_a_rejected_or_cancelled_item_is_closed(self):
        self.assertEqual(self.out(state="rejected", video=None), "closed")
        self.assertEqual(self.out(state="cancelled", video=None), "closed")

    def test_an_unknown_state_is_refused_never_guessed(self):
        with self.assertRaises(records.Refusal):
            self.out(state="gone")

    def test_a_fact_names_its_set_role_video_and_what_it_came_from(self):
        fact = records.publication_facts(answer(item(set_key=f"refresh:{REFRESH}:2", role="short-9x16",
                                                     idea="fly-high", plan="plan:2026-12-18:main")))[0]
        self.assertEqual({k: fact[k] for k in ("set_key", "set_kind", "spec", "role", "video_id", "format",
                                               "idea", "plan")},
                         {"set_key": f"refresh:{REFRESH}:2", "set_kind": "refresh", "spec": REFRESH,
                          "role": "short-9x16", "video_id": "aaaaaaaaaa1", "format": "short",
                          "idea": "fly-high", "plan": "plan:2026-12-18:main"})

    def test_the_format_is_the_sources_and_otherwise_the_roles(self):
        facts = records.publication_facts(answer(item(role="full-16x9"), item(role="mix-long"),
                                                 item(role="story-a"), item(role="teaser", fmt="short"),
                                                 item(role="teaser")))
        self.assertEqual([f["format"] for f in facts], ["long", "long", "short", "short", None])

    def test_the_bare_data_is_read_as_the_envelope(self):
        self.assertEqual(len(records.publication_facts({"publications": [item()]})), 1)

    def test_a_refusal_or_another_shape_is_refused_never_read_as_nothing_out(self):
        for doc in ({"success": False, "error": {"message": "PUBLICATION_SET_KEY_INVALID"}},
                    {"success": True, "data": {"items": []}}, [], "publications"):
            with self.subTest(doc=doc), self.assertRaises(records.Refusal):
                records.publication_facts(doc)

    def test_the_command_prints_the_facts(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d, "pubs.json")
            f.write_text(json.dumps(answer(item(), item(state="proposed", video=None))))
            code, out = run("publications", "--file", str(f))
        self.assertEqual(code, 0)
        self.assertEqual([x["out"] for x in out["facts"]], ["public", "queued"])


class ReleaseState(unittest.TestCase):
    R = {"spec": SPEC, "date": "2026-12-04", "status": "committed"}

    def facts(self, *items: dict) -> list[dict]:
        return records.publication_facts(answer(*items))

    def test_released_needs_an_item_of_its_own_set_on_the_platform(self):
        self.assertEqual(records.release_state(self.R, self.facts(item()), "2026-12-05"), "released")
        for it in (item(state="handed_off"), item(state="verified", visibility="unlisted"),
                   item(state="needs_owner", reason="read_back_defect")):
            with self.subTest(state=it["state"]):
                self.assertEqual(records.release_state(self.R, self.facts(it), "2026-12-05"), "released")
        self.assertEqual(records.release_state(self.R, self.facts(item()), "2026-12-03"), "active")

    def test_a_proposal_or_another_sets_video_releases_nothing(self):
        for it in (item(state="approved", video=None), item(state="cancelled", video=None),
                   item(state="needs_owner", reason="outcome_unknown", video=None),
                   item(set_key=f"release:{OTHER}"), item(set_key=f"mix:{MIX}", role="mix-long"),
                   item(set_key=f"refresh:{SPEC}:1")):
            with self.subTest(it=it["setKey"] + it["state"]):
                self.assertEqual(records.release_state(self.R, self.facts(it), "2026-12-05"), "active")

    def test_a_committed_release_past_its_date_is_not_judged_without_the_publications(self):
        code, out = run("state", "--data", json.dumps(self.R), "--today", "2026-12-05")
        self.assertEqual(code, 2, out)
        self.assertIn("--publications", out["error"])
        code, out = run("state", "--data", json.dumps({**self.R, "status": "held"}), "--today", "2026-12-05")
        self.assertEqual((code, out["state"]), (0, "lapsed"))

    def test_the_command_reads_the_publications(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d, "pubs.json")
            f.write_text(json.dumps(answer(item())))
            code, out = run("state", "--data", json.dumps(self.R), "--publications", str(f), "--today", "2026-12-05")
        self.assertEqual((code, out["state"]), (0, "released"))


class RetiredPublish(unittest.TestCase):
    """No recipe writes a `publish` record any more: the publications are the one record (ADR-689)."""

    FIELDS = dict(video_id="dQw4w9WgXcQ", published_at="2026-11-04T10:00:00Z", format="long", title="x",
                  source="Create Music Release")

    def test_writing_or_checking_one_is_refused_and_names_the_verb(self):
        with self.assertRaises(records.Refusal) as e:
            records.build("publish", self.FIELDS)
        self.assertIn("enqueue-publications", str(e.exception))
        code, out = run("check", "publish", "--video-id", "dQw4w9WgXcQ", "--published-at",
                        "2026-11-04T10:00:00Z", "--format", "long", "--title", "x", "--source", "y")
        self.assertEqual(code, 2)
        self.assertIn("retired", out["error"])

    def test_an_old_one_still_validates_for_a_run_that_reads_its_own_history(self):
        data = {**self.FIELDS, "v": 1}
        self.assertEqual(records.validate_stored("publish:dQw4w9WgXcQ", data), "publish")

    def test_the_schema_says_it_is_retired(self):
        self.assertIn("retired", records.schema("publish")["kinds"]["publish"])


class ReleaseAnchor(unittest.TestCase):
    """The one memory row the worker reads (ADR-692). It reads an object of exactly one field, so a `v`
    beside the instant would make the row unreadable and hold every item of the release."""

    def test_the_row_is_the_instant_alone(self):
        key, data = records.build("release_anchor", dict(spec=SPEC, at="2026-12-18T10:00:00-03:00"))
        self.assertEqual(key, f"release_anchor:{SPEC}")
        self.assertEqual(data, {"at": "2026-12-18T10:00:00-03:00"})

    def test_an_instant_without_its_offset_is_refused(self):
        with self.assertRaises(records.Refusal):
            records.build("release_anchor", dict(spec=SPEC, at="2026-12-18T10:00:00"))

    def test_a_stored_row_validates_without_v_and_is_refused_with_it(self):
        self.assertEqual(records.validate_stored(f"release_anchor:{SPEC}", {"at": "2026-12-18T10:00:00-03:00"}),
                         "release_anchor")
        with self.assertRaises(records.Refusal):
            records.validate_stored(f"release_anchor:{SPEC}", {"at": "2026-12-18T10:00:00-03:00", "v": 1})
        # The worker reads exactly one field: a second one, even the key's own, makes the row unreadable.
        with self.assertRaises(records.Refusal):
            records.validate_stored(f"release_anchor:{SPEC}", {"at": "2026-12-18T10:00:00-03:00", "spec": SPEC})

    def test_it_is_written_whole_never_merged(self):
        with self.assertRaises(records.Refusal) as e:
            records.update(f"release_anchor:{SPEC}", ["at=2026-12-25T10:00:00-03:00"], [],
                           {"spec_template_id": SPEC, "spec_id": SPEC}, SPEC, None)
        self.assertIn("write release_anchor", str(e.exception))

    def test_the_moment_is_the_local_hour_in_the_profiles_zone(self):
        self.assertEqual(records.anchor_instant("2026-12-18", "10:00", "America/Argentina/Buenos_Aires"),
                         "2026-12-18T10:00:00-03:00")
        # The same local hour on either side of a daylight-saving change keeps the hour, not the offset.
        self.assertEqual(records.anchor_instant("2027-03-12", "15:00", "America/New_York"),
                         "2027-03-12T15:00:00-05:00")
        self.assertEqual(records.anchor_instant("2027-03-19", "15:00", "America/New_York"),
                         "2027-03-19T15:00:00-04:00")

    def test_an_hour_a_clock_change_skips_or_repeats_is_refused(self):
        for day, hhmm in (("2027-03-14", "02:30"), ("2027-11-07", "01:30")):
            with self.subTest(day=day), self.assertRaises(records.Refusal):
                records.anchor_instant(day, hhmm, "America/New_York")

    def test_the_command_prints_the_instant(self):
        code, out = run("anchor", "--date", "2026-12-18", "--time", "10:00", "--timezone",
                        "America/Argentina/Buenos_Aires")
        self.assertEqual((code, out["at"]), (0, "2026-12-18T10:00:00-03:00"))


if __name__ == "__main__":
    unittest.main()
