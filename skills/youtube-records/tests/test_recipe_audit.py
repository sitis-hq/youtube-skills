"""`records.py audit-recipe`: the contract checked against a recipe's text, before and after a revision.

Why these tests. The recipes live only in the box's database, so a revision is drafted as files and
checked as files: the export of the current revisions must turn red where an issue is still open,
and the draft must turn green for the rules it covers. Each test holds one rule on a template small
enough to read: what the old text did (red) and what the revised text does (green). A rule that
stays green on the old text, or red on the new, would let a revision ship that still uploads with
the run's token, still reads a retired record, or still asks the owner before a proposal.
"""

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import recipe_audit  # noqa: E402
import records  # noqa: E402

CMR = recipe_audit.CMR_ID
MIX = recipe_audit.MIX_ID
REFRESH = recipe_audit.REFRESH_ID


def template(name: str, steps: list[dict] | None = None, design: str = "", requirements: str = "",
             reads: list[str] | None = None, tid: str = "99999999-9999-4999-8999-999999999999") -> dict:
    """One template as the box export writes it: the row, its steps in order, its reads."""
    names = {CMR: "Create Music Release", MIX: "Create Music Release Mix", REFRESH: "Refresh Music Release"}
    return {
        "template": {"id": tid, "name": name, "description": "", "design_md": design,
                     "requirements_md": requirements, "current_revision_id": "rev-1"},
        "tasks": [{"id": f"t{i}", "name": s.get("name", f"Step {i}"), "order_index": i,
                   "description": s.get("description", ""), "subtasks": s.get("subtasks", []),
                   "validator_rubric": s.get("rubric", "")} for i, s in enumerate(steps or [])],
        "reads": [{"producer_spec_template_id": r, "producer_name": names.get(r, r)} for r in (reads or [])],
    }


def rules_hit(result: dict) -> set[str]:
    return {f["rule"] for f in result["findings"]}


GOOD_PROPOSE = [
    "1 State each item's metadata.generativeAi (visuals stylised_stills or realistic_stills, vocals and "
    "instrumental generated, ADR-1103); it never sends containsSyntheticMedia; on PUBLICATION_SOUND_FACT_DIFFERS "
    "stop and name the item",
    "2 Propose with ai-integration enqueue-publications --set-key <its own set> --items-file items.json, "
    "each item's metadata naming the channel's playlists it joins (metadata.playlists); on "
    "PUBLICATION_TITLE_DUPLICATES_PUBLIC_POST recompose the title once, on PUBLICATION_FILE_ALREADY_POSTED stop",
    "3 The proposal is this step's last act: say in one line how many items were proposed and that they "
    "wait for the owner in Publishing",
]
PLANNING_PROPOSE = [
    "1 Per video: ai-integration propose-post-edit --destination-id <id> --platform-id <video> --title-file t.txt "
    "--thumbnail-run-id <run> --thumbnail-s3-key <key>, with --test-ends-at <its end> when a Studio test runs; "
    "on PUBLICATION_TITLE_DUPLICATES_PUBLIC_POST or PUBLICATION_TITLE_VERSION_LABEL_ONLY recompose the title once, "
    "on PUBLICATION_POST_EDIT_ALREADY_OPEN or PUBLICATION_POST_EDIT_NOT_PROPOSABLE name it and go on",
    "2 Channel: ai-integration propose-channel-change --destination-id <id> --description-file d.txt; on "
    "PUBLICATION_CHANNEL_CHANGE_ALREADY_OPEN say an earlier change waits",
    "3 The proposals are this step's last act: one line with how many wait for the owner in Publishing",
]
TITLES = ("Long videos: <Artist> - <Song> (Official Music Video), (Official Lyric Video) or (Official Visualizer); "
          "a new version <Artist> - <Song> (<Year> Version) [Official Lyric Video]. "
          "Shorts: <Song> — <the angle of this cut>.")


class Loading(unittest.TestCase):
    def test_export_lines_revision_content_and_a_verb_answer_read_alike(self):
        row = template("Create Music Release", [{"name": "A", "subtasks": ["x"]}], tid=CMR)
        content = {"name": "Create Music Release", "description": None, "requirementsMd": "r",
                   "designMd": "d", "reads": [{"producerSpecTemplateId": MIX}],
                   "taskTemplates": [{"id": "t0", "name": "A", "orderIndex": 0, "description": None,
                                      "subtasks": ["x"], "validatorRubric": None}]}
        with tempfile.TemporaryDirectory() as d:
            jl = Path(d) / "export.jsonl"
            jl.write_text(json.dumps(row) + "\n" + json.dumps(row) + "\n")
            rv = Path(d) / "rev.json"
            rv.write_text(json.dumps({"success": True, "data": {"id": "rev-9", "specTemplateId": CMR,
                                                                 "content": content}}))
            got = recipe_audit.load([str(jl), str(rv)])
        self.assertEqual([t.name for t in got], ["Create Music Release"] * 3)
        self.assertEqual(got[2].steps[0].subtasks, ["x"])
        self.assertEqual(got[2].read_ids, {MIX})
        self.assertEqual(got[2].id, CMR)

    def test_a_file_that_is_no_template_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "x.json"
            p.write_text(json.dumps({"hello": 1}))
            with self.assertRaises(recipe_audit.Unreadable):
                recipe_audit.load([str(p)])
            buf = io.StringIO()
            with redirect_stdout(buf):
                code = records.main(["audit-recipe", str(p)])
        self.assertEqual(code, 2)
        self.assertFalse(json.loads(buf.getvalue())["ok"])


class RunToken(unittest.TestCase):
    """#590, #571, #625: no step uploads or writes YouTube with the run's own token."""

    def test_an_upload_script_and_an_upload_intent_are_red(self):
        t = template("Create Music Release", [{"subtasks": [
            "Upload with youtube-studio: scripts/upload_video.py --file v.mp4",
            "Claim it with intent.py key upload --video v"]}])
        res = recipe_audit.audit(recipe_audit.normalize([t]))
        self.assertIn("run-token-upload", rules_hit(res))
        self.assertEqual(sum(f["rule"] == "run-token-upload" for f in res["findings"]), 2)

    def test_apply_scripts_are_red_unless_they_only_diff(self):
        red = template("YouTube Planning", [{"subtasks": [
            "Apply with youtube-metadata: scripts/apply_video.py metadata --desired d.json",
            "Set the banner with apply_channel.py banner --image b.png"]}])
        green = template("YouTube Planning", [{"subtasks": [
            "Diff only: youtube-metadata: scripts/apply_video.py metadata --desired d.json --dry-run"]}])
        self.assertEqual(sum(f["rule"] == "run-token-write" for f in recipe_audit.audit(
            recipe_audit.normalize([red]))["findings"]), 2)
        self.assertNotIn("run-token-write", rules_hit(recipe_audit.audit(recipe_audit.normalize([green]))))

    def test_a_comment_reply_is_a_write(self):
        t = template("YouTube Community", [{"subtasks": ["Answer with comments.py reply --comment-id c"]}])
        self.assertIn("run-token-write", rules_hit(recipe_audit.audit(recipe_audit.normalize([t]))))

    def test_the_issue_named_is_the_templates_own(self):
        t = template("YouTube Planning", [{"subtasks": ["apply_video.py thumbnail --image x.png"]}])
        f = [f for f in recipe_audit.audit(recipe_audit.normalize([t]))["findings"]
             if f["rule"] == "run-token-write"][0]
        self.assertEqual(f["issue"], "#625")


class Origin(unittest.TestCase):
    """#590, ADR-897: a recorded post is imported; the scan's old record list is gone."""

    def test_origin_scan_and_the_scans_record_list_are_red(self):
        t = template("Create Music Release", [{"subtasks": [
            "confirm → in a run a person started: cmr.py await --offer <youtube.confirm.offer> --per-subject"]}],
            design="It records it with `record-publication --origin scan` once the owner says so.")
        res = recipe_audit.audit(recipe_audit.normalize([t]))
        self.assertEqual(sum(f["rule"] == "origin-scan" for f in res["findings"]), 2)
        self.assertEqual({f["where"] for f in res["findings"] if f["rule"] == "origin-scan"},
                         {"design.md", "step 1 'Step 0' subtask 1"})

    def test_an_imported_link_is_green(self):
        t = template("Create Music Release", [{"subtasks": [
            "record each verified link with record-publication --origin imported --outcome verified",
            "run each publication_records entry scan links returns as ai-integration record-publication <entry>"]}])
        self.assertNotIn("origin-scan", rules_hit(recipe_audit.audit(recipe_audit.normalize([t]))))


class Proposing(unittest.TestCase):
    """#590 and the owner's decision of 2026-12-18: no approval in the chat around a proposal."""

    def test_a_button_before_the_proposal_is_red(self):
        t = template("Create Music Release Mix", [{"name": "Propose the mix", "subtasks": [
            "Send the texts with Approve and Change buttons, ai-integration await-reply --timeout 600",
            *GOOD_PROPOSE]}], reads=[CMR, REFRESH], tid=MIX)
        res = recipe_audit.audit(recipe_audit.normalize([t]))
        self.assertEqual([f["where"] for f in res["findings"] if f["rule"] == "approval-around-proposal"],
                         ["step 1 'Propose the mix' subtask 1"])

    def test_a_wait_after_the_proposal_is_red_too(self):
        t = template("Create Music Release Mix", [{"subtasks": [
            *GOOD_PROPOSE, "4 Wait up to 60 minutes for the owner's word"]}], reads=[CMR, REFRESH], tid=MIX)
        self.assertIn("approval-around-proposal", rules_hit(recipe_audit.audit(recipe_audit.normalize([t]))))

    def test_the_links_question_the_release_date_and_a_missing_setting_may_ask(self):
        t = template("Create Music Release", [{"subtasks": [
            "0 in a run a person started: cmr.py scan end, cmr.py await --offer <links.offer> --per-subject",
            "0a a new date moves it with records.py update --key release:<Spec id> --set date=<new>; ask again "
            "when the date is taken",
            *GOOD_PROPOSE]}], design=TITLES, reads=[MIX, REFRESH], tid=CMR)
        self.assertNotIn("approval-around-proposal",
                         rules_hit(recipe_audit.audit(recipe_audit.normalize([t]))))

    def test_a_proposing_step_says_the_proposal_is_its_last_act_and_names_playlists(self):
        t = template("Create Music Release Mix", [{"subtasks": [
            "Propose with ai-integration enqueue-publications --set-key mix:<Spec id> --items-file items.json"]}],
            reads=[CMR, REFRESH], tid=MIX)
        self.assertTrue({"proposal-last-act", "playlists-in-metadata"} <= rules_hit(
            recipe_audit.audit(recipe_audit.normalize([t]))))
        ok = template("Create Music Release Mix", [{"subtasks": GOOD_PROPOSE}], reads=[CMR, REFRESH], tid=MIX)
        self.assertEqual(rules_hit(recipe_audit.audit(recipe_audit.normalize([ok]), issues={"#590", "#726"})),
                         set())


class Titles(unittest.TestCase):
    """The owner's title template (2026-12-24) for a release's own videos."""

    def test_the_old_pattern_is_red_and_the_template_green(self):
        old = template("Create Music Release", [{"subtasks": GOOD_PROPOSE}], reads=[MIX, REFRESH], tid=CMR,
                       design="Format: `[Artist] – [Song Title] (Format) [SubGenre]`; preview `(Preview)`.")
        res = recipe_audit.audit(recipe_audit.normalize([old]))
        self.assertIn("title-template", rules_hit(res))
        new = template("Create Music Release", [{"subtasks": GOOD_PROPOSE}], reads=[MIX, REFRESH], tid=CMR,
                       design=TITLES)
        self.assertNotIn("title-template", rules_hit(recipe_audit.audit(recipe_audit.normalize([new]))))

    def test_the_recipes_square_bracket_placeholders_state_the_template_too(self):
        t = template("Create Music Release", [{"subtasks": GOOD_PROPOSE}], reads=[MIX, REFRESH], tid=CMR,
                     design="`[Artist] - [Song Title] (Official Lyric Video)`, `(Official Music Video)`, "
                            "`(Official Visualizer)`; a new version `([Year] Version) [Official Lyric Video]`; "
                            "a Short `[Song Title] — [angle]`.")
        self.assertNotIn("title-template", rules_hit(recipe_audit.audit(recipe_audit.normalize([t]))))

    def test_a_version_number_in_a_title_is_red(self):
        t = template("Create Music Release", [{"subtasks": GOOD_PROPOSE}], reads=[MIX, REFRESH], tid=CMR,
                     design=TITLES + " A second version is titled <Song> (Official Music Video) v2.")
        self.assertIn("title-template", rules_hit(recipe_audit.audit(recipe_audit.normalize([t]))))


class TitlesOfDecember(unittest.TestCase):
    """The owner's decision of 2026-12-24 after the titling research: the artist leads a long title."""

    def hit(self, design: str) -> set[str]:
        t = template("Create Music Release", [{"subtasks": GOOD_PROPOSE}], reads=[MIX, REFRESH], tid=CMR, design=design)
        return rules_hit(recipe_audit.audit(recipe_audit.normalize([t])))

    def test_keeping_the_artist_out_of_a_title_is_red(self):
        for old in (" A title carries the song, never the artist or the subgenre.",
                    " A title SHALL NOT carry the artist.",
                    " A bare <Song> (Visualizer) for an icons video.",
                    " A new version is <Song> ([Type] – [what differs])."):
            with self.subTest(old):
                self.assertIn("title-template", self.hit(TITLES + old))

    def test_an_optional_artist_on_a_short_and_no_subgenre_is_green(self):
        self.assertNotIn("title-template", self.hit(
            TITLES + " A Short may end with · <Artist> when room allows; never the subgenre in a title."))

    def test_the_old_template_without_the_artist_is_red(self):
        self.assertIn("title-template", self.hit(
            "Long videos: <Song> (Official Music Video), (Official Lyric Video), (Official Visualizer); "
            "a new version (<Year> Version). Shorts: <Song> — <the angle>."))


class AiUse(unittest.TestCase):
    """#734: an item states what AI made; the platform derives every flag and declaration."""

    def hit(self, subtasks: list[str], name="Create Music Release", tid=CMR, distrokid: str | None = None) -> set[str]:
        steps = [{"subtasks": subtasks}] + ([{"name": "Distribute single to DistroKid", "subtasks": [distrokid]}]
                                           if distrokid else [])
        t = template(name, steps, reads=[MIX, REFRESH], tid=tid, design=TITLES)
        return rules_hit(recipe_audit.audit(recipe_audit.normalize([t])))

    def test_setting_the_flag_from_a_config_key_is_red(self):
        old = ["1 Read MUSIC_AI_GENERATED and set each item's metadata.containsSyntheticMedia to it"] + GOOD_PROPOSE[1:]
        self.assertIn("ai-use", self.hit(old))
        self.assertIn("ai-use", self.hit(old, "Create Music Release Mix", MIX))

    def test_a_design_that_still_sets_the_flag_is_red(self):
        t = template("Create Music Release", [{"subtasks": GOOD_PROPOSE}], reads=[MIX, REFRESH], tid=CMR,
                     design=TITLES + " Each item: privacy public, `containsSyntheticMedia` from MUSIC_AI_GENERATED.")
        self.assertIn("ai-use", rules_hit(recipe_audit.audit(recipe_audit.normalize([t]))))
        ok = template("Create Music Release", [{"subtasks": GOOD_PROPOSE}], reads=[MIX, REFRESH], tid=CMR,
                      design=TITLES + " The platform derives YouTube's `containsSyntheticMedia` from it.")
        self.assertNotIn("ai-use", rules_hit(recipe_audit.audit(recipe_audit.normalize([ok]))))

    def test_stating_generative_ai_is_green(self):
        self.assertNotIn("ai-use", self.hit(GOOD_PROPOSE))

    def test_the_placeholder_or_a_release_deaf_to_the_sound_refusal_is_red(self):
        old = ["1 State each item's AI use (metadata.aiUse, #734: a placeholder name): visuals, vocals, instrumental; "
               "it never sends containsSyntheticMedia; on PUBLICATION_SOUND_FACT_DIFFERS stop"] + GOOD_PROPOSE[1:]
        self.assertIn("ai-use", self.hit(old))
        deaf = [GOOD_PROPOSE[0].replace("; on PUBLICATION_SOUND_FACT_DIFFERS stop and name the item", "")] + GOOD_PROPOSE[1:]
        self.assertIn("ai-use", self.hit(deaf))
        self.assertNotIn("ai-use", self.hit(deaf, "Create Music Release Mix", MIX))

    def test_a_distrokid_gen_ai_click_from_no_derived_value_is_red(self):
        dk = "19. Click AI-generated radio Yes, tick ai_music and full audio"
        self.assertIn("ai-use", self.hit(GOOD_PROPOSE, distrokid=dk))
        self.assertNotIn("ai-use", self.hit(GOOD_PROPOSE, distrokid=dk + ", as ai-integration ai-disclosure answers"))


class Probes(unittest.TestCase):
    """Texts an independent review wrote to slip past the first rules: each must be red, and the
    owner's own wording of the rules must stay green."""

    def hit(self, t: dict) -> set[str]:
        return rules_hit(recipe_audit.audit(recipe_audit.normalize([t])))

    def cmr(self, subtasks: list[str], design: str = TITLES) -> dict:
        return template("Create Music Release", [{"subtasks": subtasks}], design=design, reads=[MIX, REFRESH],
                        tid=CMR)

    def test_an_old_form_beside_the_new_ones_is_red(self):
        for old in ("Use `[Artist] — [Song Title] (Official Music Video) [SubGenre]`.",
                    "A story Short is `[Song Title] (Story) [SubGenre]`."):
            with self.subTest(old):
                self.assertIn("title-template", self.hit(self.cmr(GOOD_PROPOSE, TITLES + " " + old)))

    def test_the_owners_never_v2_is_green(self):
        self.assertNotIn("title-template", self.hit(self.cmr(
            GOOD_PROPOSE, TITLES + ' A new version names what differs, never "v2".')))

    def test_playlists_mentioned_but_not_chosen_or_created_are_red(self):
        for sub in ("2 Propose with ai-integration enqueue-publications --items-file items.json; never name playlists",
                    "2 Propose with ai-integration enqueue-publications --items-file items.json, metadata.playlists "
                    "chosen; when none fits, create a playlist for the song"):
            with self.subTest(sub):
                self.assertIn("playlists-in-metadata", self.hit(self.cmr([GOOD_PROPOSE[0], sub, GOOD_PROPOSE[2]])))

    def test_never_creating_a_playlist_is_green(self):
        sub = GOOD_PROPOSE[1] + "; never create one"
        self.assertNotIn("playlists-in-metadata", self.hit(self.cmr([GOOD_PROPOSE[0], sub, GOOD_PROPOSE[2]])))

    def test_a_confirmation_asked_in_a_message_is_an_approval(self):
        sub = "1a send-message asking the owner to confirm the times and the titles, and wait for his reply"
        self.assertIn("approval-around-proposal", self.hit(self.cmr([sub, *GOOD_PROPOSE])))

    def test_the_distributors_entry_question_is_no_approval(self):
        sub = ("6.00a cmr.py scan begin; cmr.py scan distrokid; questions (a distributor entry) go to the owner as "
               "buttons and are awaited with cmr.py await --per-subject")
        self.assertNotIn("approval-around-proposal", self.hit(self.cmr([sub, *GOOD_PROPOSE])))
        self.assertIn("approval-around-proposal", self.hit(self.cmr([sub.replace("cmr.py scan distrokid; ", ""),
                                                                     *GOOD_PROPOSE])))

    def test_the_new_version_question_is_no_approval(self):
        sub = ("6.00a0 ask the owner with buttons whether this release is a new version of a song already out, and "
               "which, then pass it to cmr.py scan publications")
        self.assertNotIn("approval-around-proposal", self.hit(self.cmr([sub, *GOOD_PROPOSE])))

    def test_a_comment_proposal_is_held_like_any_proposal(self):
        t = template("YouTube Community", [{"subtasks": [
            "6.2 ai-integration propose-comment-actions --destination-id <id> --actions-file a.json",
            "6.3 then ask the owner to approve the replies in the chat with buttons"]}])
        hit = rules_hit(recipe_audit.audit(recipe_audit.normalize([t])))
        self.assertIn("approval-around-proposal", hit)
        self.assertIn("proposal-last-act", hit)

    def test_saying_the_chat_approves_nothing_is_green(self):
        sub = GOOD_PROPOSE[2] + " (never asking him to approve the texts in the chat)"
        self.assertNotIn("approval-around-proposal", self.hit(self.cmr([*GOOD_PROPOSE[:2], sub])))

    def test_a_last_act_that_is_denied_or_comes_before_the_proposal_is_red(self):
        for subs in ([GOOD_PROPOSE[0], GOOD_PROPOSE[1], "3 The proposal is not the last act; after it ask again"],
                     ["0 The proposal will be the last act", GOOD_PROPOSE[0], GOOD_PROPOSE[1]],
                     [*GOOD_PROPOSE, "4 Then send the owner Approve and Change buttons"]):
            with self.subTest(subs[-1]):
                self.assertIn("proposal-last-act", self.hit(self.cmr(subs)))


class TitleGuard(unittest.TestCase):
    """ADR-1094: a proposal the queue refuses for its title or its file is acted on by name."""

    def test_a_proposing_step_that_names_neither_refusal_is_red(self):
        t = template("Create Music Release Mix", [{"subtasks": [
            GOOD_PROPOSE[0], "2 Propose with ai-integration enqueue-publications --items-file items.json "
            "(metadata.playlists); report a refusal as it came", GOOD_PROPOSE[2]]}], reads=[CMR, REFRESH], tid=MIX)
        res = recipe_audit.audit(recipe_audit.normalize([t]))
        self.assertEqual(len([f for f in res["findings"] if f["rule"] == "title-guard-refusals"]), 2)
        ok = template("Create Music Release Mix", [{"subtasks": GOOD_PROPOSE}], reads=[CMR, REFRESH], tid=MIX)
        self.assertNotIn("title-guard-refusals", rules_hit(recipe_audit.audit(recipe_audit.normalize([ok]))))


class Readers(unittest.TestCase):
    """#590, ADR-109: a reader of what went out declares every set writer, and reads no `publish:`."""

    def test_a_reader_missing_a_set_writer_is_red(self):
        t = template("YouTube Recon", [{"subtasks": ["ai-integration list-publications with no filter"]}],
                     reads=[CMR, MIX])
        f = [f for f in recipe_audit.audit(recipe_audit.normalize([t]))["findings"]
             if f["rule"] == "readers-declare-set-writers"]
        self.assertEqual(len(f), 1)
        self.assertIn("Refresh Music Release", f[0]["text"])

    def test_a_set_writer_need_not_declare_itself(self):
        t = template("Create Music Release", [{"subtasks": ["ai-integration list-publications"]}],
                     reads=[MIX, REFRESH], tid=CMR)
        self.assertNotIn("readers-declare-set-writers",
                         rules_hit(recipe_audit.audit(recipe_audit.normalize([t]))))

    def test_a_publish_query_is_red_and_saying_none_is_read_is_not(self):
        red = template("YouTube Analytics", [{"subtasks": [
            "query-template-records --key-prefix publish: for each creation recipe"]}])
        green = template("YouTube Analytics", [{"subtasks": [
            "publish: records are never read to decide anything; Create Music Release's "
            "publish:distrokid:<Spec id> is its own state"]}])
        self.assertIn("publish-records", rules_hit(recipe_audit.audit(recipe_audit.normalize([red]))))
        self.assertNotIn("publish-records", rules_hit(recipe_audit.audit(recipe_audit.normalize([green]))))


class Statistics(unittest.TestCase):
    """#614: numbers come from the verbs; Recon alone keeps competitor velocity."""

    def test_reporting_and_own_velocity_and_studio_records_are_red(self):
        t = template("YouTube Analytics", [{"subtasks": [
            "Read Daily Data's velocity: and studio: records", "Run youtube-data: scripts/reporting.py reach"]}])
        self.assertTrue({"reporting-api", "velocity-outside-recon", "studio-records", "retired-templates"}
                        <= rules_hit(recipe_audit.audit(recipe_audit.normalize([t]))))

    def test_the_youtube_studio_skill_is_no_studio_record(self):
        t = template("YouTube Community", [{"subtasks": ["Claim it with youtube-studio: scripts/intent.py claim"]}])
        self.assertNotIn("studio-records", rules_hit(recipe_audit.audit(recipe_audit.normalize([t]))))

    def test_recon_may_write_and_read_its_own_velocity(self):
        t = template("YouTube Recon", [{"subtasks": [
            "youtube-metrics: scripts/velocity.py over the watch: videos, then records.py write velocity"]}])
        self.assertNotIn("velocity-outside-recon", rules_hit(recipe_audit.audit(recipe_audit.normalize([t]))))

    def test_a_retired_template_in_the_set_or_a_read_of_it_is_red(self):
        gone = template("Dry scan (read-only)", tid="01a25ce7-ca2b-72ce-9eab-2951616236fe")
        reader = template("YouTube Planning", reads=["01a2082c-c4ed-721d-be07-8633bb44a16d"])
        res = recipe_audit.audit(recipe_audit.normalize([gone, reader]))
        self.assertEqual(sorted(f["template"] for f in res["findings"] if f["rule"] == "retired-templates"),
                         ["Dry scan (read-only)", "YouTube Planning"])


class Calendar(unittest.TestCase):
    """#644: the content plan is the calendar's."""

    def test_plan_records_are_red(self):
        t = template("YouTube Planning", [{"name": "Build the calendar", "subtasks": [
            "Write the plan records with youtube-records: scripts/records.py write plan"],
            "rubric": "A plan record exists for each new slot."}])
        res = recipe_audit.audit(recipe_audit.normalize([t]))
        self.assertTrue({"plan-records", "calendar-writer"} <= rules_hit(res))

    def test_the_calendar_writer_is_green_on_the_upsert_answers(self):
        t = template("YouTube Planning", [{"name": "Build the calendar", "subtasks": [
            "Write the month with ai-integration upsert-content-plan-events --events-file plan.json; "
            "CALENDAR_KEY_OF_ANOTHER_INSTANCE leaves that slot as it is, CALENDAR_PERSON_EDITED keeps the person's edit"],
            "rubric": "Every slot has an entry, shown by the upsert-content-plan-events answer "
                      "(created, updated or unchanged)."}])
        res = recipe_audit.audit(recipe_audit.normalize([t]), issues={"#644"})
        self.assertNotIn("calendar-writer", rules_hit(res))
        self.assertNotIn("plan-records", rules_hit(res))

    def test_a_calendar_key_is_no_plan_record(self):
        # ADR-1095: an entry's key is plan:<date>:<slot>; only a record of it is the retired kind.
        green = template("YouTube Recon", [{"subtasks": [
            "ai-integration list-calendar-events; an entry keyed plan:<date>:<slot> with plan.status planned",
            "no records.py write plan is made"]}])
        red = template("YouTube Recon", [{"subtasks": ["read the plan:<date>:<slot> records of Planning"]}])
        self.assertNotIn("plan-records", rules_hit(recipe_audit.audit(recipe_audit.normalize([green]))))
        self.assertIn("plan-records", rules_hit(recipe_audit.audit(recipe_audit.normalize([red]))))

    def test_a_reader_of_the_content_plan_reads_the_calendar(self):
        t = template("YouTube Recon", [{"subtasks": ["Read Planning's plans"]}])
        self.assertIn("calendar-readers", rules_hit(recipe_audit.audit(recipe_audit.normalize([t]))))


class PlanningProposes(unittest.TestCase):
    """#625: Planning proposes its changes; it neither applies nor asks."""

    def test_planning_without_the_proposal_verbs_is_red(self):
        t = template("YouTube Planning", [{"name": "Owner approval", "subtasks": ["await-reply"]}])
        self.assertIn("planning-proposes", rules_hit(recipe_audit.audit(recipe_audit.normalize([t]))))

    def test_planning_that_proposes_without_asking_is_green(self):
        t = template("YouTube Planning", [{"name": "Propose the changes", "subtasks": PLANNING_PROPOSE}])
        res = recipe_audit.audit(recipe_audit.normalize([t]), issues={"#625", "#729"})
        self.assertEqual(rules_hit(res) - {"calendar-writer"}, set())

    def test_the_old_operation_verb_alone_is_not_enough(self):
        # ADR-1097: an edit of any channel video goes by its id; propose-post-edit routes a carried one.
        t = template("YouTube Planning", [{"name": "Propose the changes", "subtasks": [
            "ai-integration propose-publication-operation --publication-id <id> --title-file t.txt",
            "ai-integration propose-channel-change --destination-id <id> --description-file d.txt"]}])
        self.assertIn("planning-proposes", rules_hit(recipe_audit.audit(recipe_audit.normalize([t]))))

    def test_planning_that_claims_an_intent_or_asks_in_the_chat_is_red(self):
        for sub in ("Apply it under youtube-studio: scripts/intent.py claim",
                    "Send the calendar with Approve and Change buttons and await-reply --timeout 600"):
            with self.subTest(sub):
                t = template("YouTube Planning", [{"name": "Propose the changes", "subtasks": [*PLANNING_PROPOSE, sub]}])
                self.assertIn("planning-proposes", rules_hit(recipe_audit.audit(recipe_audit.normalize([t]))))

    def test_a_setting_asked_once_is_no_approval(self):
        t = template("YouTube Planning", [{"name": "Propose the changes", "subtasks": [
            "YOUTUBE_PUBLISH_TIME missing in a person's run: ask once and save it with "
            "ai-integration update-project-credentials --kind config", *PLANNING_PROPOSE]}])
        self.assertNotIn("planning-proposes", rules_hit(recipe_audit.audit(recipe_audit.normalize([t]))))


class PostEdits(unittest.TestCase):
    """#729, ADR-1097 and ADR-1094: an edit of a channel video is proposed by its id and acted on by name."""

    def hit(self, subs: list[str]) -> set[str]:
        t = template("YouTube Planning", [{"name": "Propose the changes", "subtasks": subs}])
        return rules_hit(recipe_audit.audit(recipe_audit.normalize([t])))

    def test_a_post_edit_that_names_its_refusals_and_the_test_end_is_green(self):
        self.assertNotIn("post-edit-guard", self.hit(PLANNING_PROPOSE))

    def test_a_post_edit_silent_on_a_refusal_or_on_a_studio_test_is_red(self):
        bare = ["ai-integration propose-post-edit --destination-id <id> --platform-id <video> --title-file t.txt",
                PLANNING_PROPOSE[1], PLANNING_PROPOSE[2]]
        self.assertIn("post-edit-guard", self.hit(bare))
        no_test = [PLANNING_PROPOSE[0].replace("--test-ends-at", "the test's end"), *PLANNING_PROPOSE[1:]]
        self.assertIn("post-edit-guard", self.hit(no_test))

    def test_a_bare_version_label_is_red_and_the_owners_never_v2_green(self):
        self.assertIn("post-edit-guard", self.hit([*PLANNING_PROPOSE[:2], "2a A re-cut is titled <Song> v2",
                                                   PLANNING_PROPOSE[2]]))
        self.assertNotIn("post-edit-guard", self.hit([*PLANNING_PROPOSE[:2],
                                                      '2a A new version names what differs, never "v2"',
                                                      PLANNING_PROPOSE[2]]))


class ByHand(unittest.TestCase):
    """ADR-1090, ADR-683: the avatar and Studio's thumbnail tests are the owner's, done by hand."""

    def hit(self, name: str, sub: str) -> set[str]:
        return rules_hit(recipe_audit.audit(recipe_audit.normalize([template(name, [{"subtasks": [sub]}])])))

    def test_a_run_that_starts_a_test_or_sets_the_avatar_is_red(self):
        for name, sub in (("YouTube Planning", "Start each approved test, one per browser lifetime"),
                          ("YouTube Planning", "build the key with intent.py key ab --video-id <id>"),
                          ("YouTube Onboarding", "Set the avatar in Studio under intent.py claim, part avatar")):
            with self.subTest(sub):
                self.assertIn("by-hand-only", self.hit(name, sub))

    def test_a_studio_act_claimed_and_done_in_the_browser_is_red(self):
        t = template("YouTube Community", [{"subtasks": [
            "Pin the comment in Studio with mcp__playwright-yt-studio__click under youtube-studio: scripts/intent.py claim"]}])
        self.assertIn("by-hand-only", rules_hit(recipe_audit.audit(recipe_audit.normalize([t]))))
        ok = template("YouTube Community", [{"subtasks": [
            "Read the comment in Studio with mcp__playwright-yt-studio__snapshot; claim no intent"]}])
        self.assertNotIn("by-hand-only", rules_hit(recipe_audit.audit(recipe_audit.normalize([ok]))))

    def test_a_write_the_text_forbids_is_green(self):
        t = template("YouTube Community", [{"subtasks": ["Take no action: never comments.py reply or hide"]}])
        self.assertNotIn("run-token-write", rules_hit(recipe_audit.audit(recipe_audit.normalize([t]))))

    def test_naming_them_for_the_owner_and_reading_a_result_is_green(self):
        for name, sub in (("YouTube Planning", "Name each suggested test for the owner, who starts it in Studio by hand"),
                          ("YouTube Planning", "Read each running test's end and the finished tests' results in Studio"),
                          ("YouTube Onboarding", "The avatar has no API: name the chosen file for the owner to set by hand")):
            with self.subTest(sub):
                self.assertNotIn("by-hand-only", self.hit(name, sub))


class ChannelCard(unittest.TestCase):
    """ADR-951, ADR-1090: every channel setting with an API is one card in Publishing."""

    GOOD = ("ai-integration propose-channel-change --destination-id <id> --description-file d.txt "
            "--banner-run-id <run> --banner-s3-key <key> --watermark-run-id <run> --watermark-s3-key <key> "
            "--playlists-file playlists.json; on PUBLICATION_CHANNEL_CHANGE_ALREADY_OPEN say an earlier change waits "
            "and propose nothing; this proposal is the step's last act")

    def hit(self, name: str, subs: list[str]) -> set[str]:
        return rules_hit(recipe_audit.audit(recipe_audit.normalize([template(name, [{"subtasks": subs}])])))

    def test_a_card_with_its_watermark_and_playlists_is_green(self):
        self.assertNotIn("channel-change-card", self.hit("YouTube Planning", [self.GOOD]))
        onboarding = self.GOOD.replace(" --playlists-file playlists.json", "")
        self.assertNotIn("channel-change-card", self.hit("YouTube Onboarding", [onboarding]))

    def test_a_watermark_or_playlists_left_out_or_an_open_card_not_acted_on_is_red(self):
        # Playlists are Planning's alone (playlist-owner), so only Planning's card must carry them.
        for name, bad in (("YouTube Onboarding", self.GOOD.replace("--watermark-run-id <run> --watermark-s3-key <key> ", "")
                           + "; the watermark is set later"),
                          ("YouTube Planning", self.GOOD.replace("--playlists-file playlists.json", "")
                           + "; create the planned playlists"),
                          ("YouTube Onboarding", self.GOOD.replace("PUBLICATION_CHANNEL_CHANGE_ALREADY_OPEN", "an open change"))):
            with self.subTest(bad[-80:]):
                self.assertIn("channel-change-card", self.hit(name, [bad]))

    def test_onboarding_without_the_card_and_a_guard_on_planning_intents_are_red(self):
        self.assertIn("channel-change-card", self.hit("YouTube Onboarding", ["Apply nothing"]))
        self.assertIn("channel-change-card", self.hit("YouTube Onboarding", [
            self.GOOD, "Skip when Planning's memory holds a committed claim:settings: intent"]))


class MetaReels(unittest.TestCase):
    """#732: a release's vertical cuts go to Instagram and Facebook in the same set."""

    def test_a_release_proposing_its_shorts_to_youtube_alone_is_red(self):
        t = template("Create Music Release", [{"subtasks": [
            GOOD_PROPOSE[0], GOOD_PROPOSE[1] + ": full-16x9 and short-9x16", GOOD_PROPOSE[2]]}],
            design=TITLES, reads=[MIX, REFRESH], tid=CMR)
        self.assertIn("meta-reels", rules_hit(recipe_audit.audit(recipe_audit.normalize([t]))))

    def test_the_same_set_with_meta_reels_and_their_captions_is_green(self):
        t = template("Create Music Release", [{"subtasks": [
            GOOD_PROPOSE[0], GOOD_PROPOSE[1] + ": full-16x9 and short-9x16 on YouTube, and short-9x16 on each "
            "Instagram and Facebook destination with its metadata.caption; no Instagram or Facebook destination → "
            "YouTube alone, said so", GOOD_PROPOSE[2]]}], design=TITLES, reads=[MIX, REFRESH], tid=CMR)
        self.assertNotIn("meta-reels", rules_hit(recipe_audit.audit(recipe_audit.normalize([t]))))


class PlaylistOwner(unittest.TestCase):
    """The owner's decision of 2026-12-24: Planning alone creates and renames the channel's playlists."""

    def test_a_playlist_card_outside_planning_is_red(self):
        for name in ("YouTube Onboarding", "Create Music Release"):
            with self.subTest(name):
                t = template(name, [{"subtasks": ["ai-integration propose-channel-change --playlists-file p.json"]}],
                             tid=CMR if name == "Create Music Release" else "99999999-9999-4999-8999-999999999999")
                self.assertIn("playlist-owner", rules_hit(recipe_audit.audit(recipe_audit.normalize([t]))))

    def test_planning_proposes_them_from_its_numbers_with_reasons(self):
        ok = template("YouTube Planning", [{"subtasks": [
            "read data_api.py playlists --mine and list-publication-stats; write playlists.json and "
            "playlists-reasons.md, each playlist with its reason", "propose-channel-change --playlists-file playlists.json"]}])
        self.assertNotIn("playlist-owner", rules_hit(recipe_audit.audit(recipe_audit.normalize([ok]))))
        bare = template("YouTube Planning", [{"subtasks": ["propose-channel-change --description-file d.txt"]}])
        self.assertIn("playlist-owner", rules_hit(recipe_audit.audit(recipe_audit.normalize([bare]))))


class ChannelScan(unittest.TestCase):
    """The owner's decision of 2026-12-24: a release's posts come from the queue and his links, never from
    a match of the channel's uploads."""

    def test_the_old_scan_of_the_channel_is_red(self):
        for sub in ("youtube-data: scripts/data_api.py uploads --mine --max 5000 --with-stats into a file",
                    "cmr.py scan youtube --profile-template-id <id> --publications-file p.json",
                    "cmr.py scan publications --uploads-file u.json",
                    "name the part's lookalikes in the step's summary",
                    "the offer lists the nearby_unmatched uploads",
                    "youtube-records: scripts/records.py match-uploads --title <t>"):
            for name, tid in (("Create Music Release", CMR), ("Create Music Release Mix", MIX)):
                with self.subTest(sub=sub, name=name):
                    t = template(name, [{"subtasks": [sub]}], tid=tid)
                    self.assertIn("no-channel-scan", rules_hit(recipe_audit.audit(recipe_audit.normalize([t]))))

    def test_the_queue_and_the_owners_links_are_green(self):
        t = template("Create Music Release", [{"subtasks": [
            "save the unfiltered ai-integration list-publications answer and run cmr.py scan publications "
            "--publications-file p.json; an old release's posts only from cmr.py scan links; never uploads --mine, "
            "never cmr.py scan youtube"]}], tid=CMR)
        self.assertNotIn("no-channel-scan", rules_hit(recipe_audit.audit(recipe_audit.normalize([t]))))

    def test_the_uploads_list_outside_the_set_writers_is_green(self):
        t = template("YouTube Channel Audit", [{"subtasks": [
            "youtube-data: scripts/data_api.py uploads --mine --max 500 into a file, the channel's own shape"]}])
        self.assertNotIn("no-channel-scan", rules_hit(recipe_audit.audit(recipe_audit.normalize([t]))))
        bad = template("YouTube Channel Audit", [{"subtasks": ["records.py match-uploads --title <t>"]}])
        self.assertIn("no-channel-scan", rules_hit(recipe_audit.audit(recipe_audit.normalize([bad]))))

class OldPostsLinks(unittest.TestCase):
    """The owner's decision of 2026-12-24: the release's run asks for the old posts' links, never relying on
    him to remember them."""

    ASK = ("3.0a1 When the release is not new, before anything of it is composed or proposed, ask the owner in "
           "this step's chat for the link of every post of it already out on YouTube, Instagram and Facebook; "
           "record them with cmr.py scan links and each entry as ai-integration record-publication, then go on")

    def test_a_release_without_the_question_is_red(self):
        for sub in ("record each link the owner happens to post with cmr.py scan links and record-publication",
                    "ask for the YouTube links before composing; cmr.py scan links; record-publication"):
            with self.subTest(sub=sub):
                t = template("Create Music Release", [{"subtasks": [sub]}], tid=CMR)
                self.assertIn("old-posts-links", rules_hit(recipe_audit.audit(recipe_audit.normalize([t]))))

    def test_the_question_in_a_subtask_is_green(self):
        t = template("Create Music Release", [{"subtasks": [self.ASK]}], tid=CMR)
        self.assertNotIn("old-posts-links", rules_hit(recipe_audit.audit(recipe_audit.normalize([t]))))

    def test_the_question_only_in_the_design_is_red(self):
        t = template("Create Music Release", [{"subtasks": ["3.0 Read the set"]}], design=self.ASK, tid=CMR)
        self.assertIn("old-posts-links", rules_hit(recipe_audit.audit(recipe_audit.normalize([t]))))

    def test_other_recipes_are_not_held_to_it(self):
        t = template("Create Music Release Mix", [{"subtasks": ["propose the mix"]}], tid=MIX)
        self.assertNotIn("old-posts-links", rules_hit(recipe_audit.audit(recipe_audit.normalize([t]))))

class PlaylistPurpose(unittest.TestCase):
    """#736: a rename carries the playlist's description, and Planning states the purpose on each one."""

    def test_a_rename_without_its_description_is_red(self):
        for design in ('playlists.json: [{"kind": "rename", "playlistId", "fromTitle", "title"}]',
                       "a rename keeps its description, as propose-channel-change says"):
            with self.subTest(design=design):
                t = template("YouTube Planning", [{"subtasks": ["plan"]}], design=design)
                self.assertIn("playlist-purpose", rules_hit(recipe_audit.audit(recipe_audit.normalize([t]))))

    def test_a_rename_with_its_purpose_is_green(self):
        t = template("YouTube Planning", [{"subtasks": ["plan"]}],
                     design='[{"kind": "rename", "playlistId", "fromTitle", "title", "description"}]; a rename '
                            "never keeps its description by null")
        self.assertNotIn("playlist-purpose", rules_hit(recipe_audit.audit(recipe_audit.normalize([t]))))

class Census(unittest.TestCase):
    """ADR-1099: no census; an old post is recorded only from the owner's link in a release's run."""

    def test_map_posts_anywhere_and_a_record_outside_the_release_are_red(self):
        for name, tid in (("YouTube Planning", "99999999-9999-4999-8999-999999999999"), ("Create Music Release", CMR)):
            with self.subTest(name):
                t = template(name, [{"subtasks": ["ai-integration map-posts --items-file places.json"]}], tid=tid)
                self.assertIn("no-census", rules_hit(recipe_audit.audit(recipe_audit.normalize([t]))))
        t = template("YouTube Analytics", [{"subtasks": ["ai-integration record-publication --origin imported"]}])
        self.assertIn("no-census", rules_hit(recipe_audit.audit(recipe_audit.normalize([t]))))

    def test_the_release_recording_its_owners_link_is_green(self):
        t = template("Create Music Release", [{"subtasks": [
            "record each verified link with ai-integration record-publication --origin imported; never map-posts"]}],
            tid=CMR)
        self.assertNotIn("no-census", rules_hit(recipe_audit.audit(recipe_audit.normalize([t]))))


class OwnNumbers(unittest.TestCase):
    """#614: the channel's own posts' numbers come from list-publication-stats; Recon keeps its watch."""

    def test_a_reader_without_the_stats_verb_is_red(self):
        t = template("YouTube Channel Audit", [{"subtasks": ["Rank the videos by data_api.py uploads"]}])
        self.assertIn("stats-readers", rules_hit(recipe_audit.audit(recipe_audit.normalize([t]))))
        ok = template("YouTube Channel Audit", [{"subtasks": ["ai-integration list-publication-stats > stats.json"]}])
        self.assertNotIn("stats-readers", rules_hit(recipe_audit.audit(recipe_audit.normalize([ok]))))

    def test_recon_takes_its_own_watch_numbers(self):
        red = template("YouTube Recon", [{"subtasks": ["Read the velocity: records Daily Data wrote"]}])
        self.assertIn("recon-velocity", rules_hit(recipe_audit.audit(recipe_audit.normalize([red]))))
        ok = template("YouTube Recon", [{"subtasks": [
            "youtube-data: scripts/data_api.py videos --id <watch ids> > snap.json, then youtube-metrics: "
            "scripts/velocity.py over it and the previous snapshot, then records.py write velocity per watch: video"]}])
        self.assertNotIn("recon-velocity", rules_hit(recipe_audit.audit(recipe_audit.normalize([ok]))))

    def test_a_genre_from_the_title_alone_is_red(self):
        red = template("YouTube Recon", [{"subtasks": ["a song's genre read from its full video's title"]}])
        self.assertIn("genre-reader", rules_hit(recipe_audit.audit(recipe_audit.normalize([red]))))
        ok = template("YouTube Recon", [{"subtasks": [
            "a song's genre: the words after the title's last bracket, else the video's first tag (tags[0])"]}])
        self.assertNotIn("genre-reader", rules_hit(recipe_audit.audit(recipe_audit.normalize([ok]))))


class NoPublicPages(unittest.TestCase):
    """#733, the owner's decision of 2026-12-24: YouTube is read through its API (and DataForSEO, a vendor
    with its own contract), never through its public pages, by yt-dlp or a browser (ADR-683's reasoning)."""

    def hit(self, t: dict) -> list[dict]:
        return [f for f in recipe_audit.audit(recipe_audit.normalize([t]))["findings"] if f["rule"] == "no-public-pages"]

    def test_yt_dlp_and_public_page_reads_are_red(self):
        for text in [
            "Resolve the link to the channel's UC id with `yt-dlp --print channel_id --playlist-items 1 <link>`.",
            "Read each ranking channel's normal reach with channel_baselines.py. It reads public pages through yt-dlp.",
            "Measure each ranking channel's normal reach from its public pages.",
            "read the public channel page (`youtube.com/channel/<id>` and its `/videos`, `/about` tabs) via "
            "`window.ytInitialData`",
            "Read both tabs with `youtube-data: scripts/channel_baselines.py --channel-id <id>`: once with the "
            "default tab and once with `--tab shorts`",
            "read the Shorts tab with `youtube-data: scripts/channel_baselines.py --tab shorts`; a video on it is a Short",
            "attach the yt_dlp CLI from the shelf",
            "1. Read the channel's current banner and avatar first (public channel page, per Verify before acting)",
            "these steps are not given one: read the public channel page for the About text",
            "then look at the watch page once, or download it",
            "Open https://www.youtube.com/channel/<id> in the browser and read the video count",
            "It needs no token: yt-dlp reads the Videos tab",
            "If the API has no answer, use yt-dlp",
            "read the channel's videos tab with channel_baselines.py",
        ]:
            with self.subTest(text[:40]):
                found = self.hit(template("YouTube Onboarding", [{"subtasks": [text]}]))
                self.assertTrue(found)
                self.assertEqual(found[0]["issue"], "#733")

    def test_the_api_routes_and_prohibitions_are_green(self):
        for text in [
            "Read each ranking channel's normal with `youtube-data: scripts/channel_baselines.py --serp <files> "
            "--out baselines.json` (Data API, about 3 units a channel); `--tab shorts` into its own --out",
            "`youtube-data: scripts/transcript.py --id <id> --lang en --out <id>.srt` (DataForSEO, $0.006 a video)",
            "never read YouTube's public pages, and never yt-dlp",
            # DistroKid's sign-in wall: a prohibition of a public page, not a read of YouTube's.
            "while it waits the step acts on nothing (no partial data read from a public page, no retry)",
            # Studio's signed-out state, described: no read.
            "is signed out (a sign-in form, a redirect to an auth host, or a public page where a private one was "
            "expected)",
            "Download the thumbnails with `youtube-data: scripts/thumbnails.py --ids-file <file>`",
            "In YouTube Studio, open the Content page's Shorts tab and export it",
            "Read the artist's public Spotify page for the monthly listeners",
            "Never read the Shorts tab; use channel_baselines.py --tab shorts",
            "Open https://studio.youtube.com/channel/<id>/videos and run the session check",
            "the About links: https://www.youtube.com/@brand and the website",
        ]:
            with self.subTest(text[:40]):
                self.assertEqual(self.hit(template("YouTube Recon", [{"subtasks": [text]}])), [])

    def test_one_line_is_one_finding(self):
        t = template("YouTube Recon", design="It reads public pages through yt-dlp and needs no token.")
        self.assertEqual(len(self.hit(t)), 1)

    def test_the_rule_reads_the_design_too(self):
        t = template("YouTube Planning", design="gets drafted ones: `transcript.py --id ...` (needs\n`yt-dlp`), then")
        self.assertEqual(self.hit(t)[0]["where"], "design.md")


class CommandLine(unittest.TestCase):
    def run_cli(self, rows: list[dict], *extra: str) -> tuple[int, dict]:
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "export.jsonl"
            p.write_text("".join(json.dumps(r) + "\n" for r in rows))
            buf = io.StringIO()
            with redirect_stdout(buf):
                code = records.main(["audit-recipe", str(p), *extra])
        return code, json.loads(buf.getvalue())

    def test_red_exits_1_with_each_finding_naming_its_rule_and_issue(self):
        code, out = self.run_cli([template("YouTube Analytics", [{"subtasks": ["reporting.py reach"]}])])
        self.assertEqual(code, 1)
        self.assertTrue(out["red"])
        f = out["findings"][0]
        self.assertEqual((f["rule"], f["issue"], f["template"]), ("reporting-api", "#614", "YouTube Analytics"))
        self.assertEqual(out["rules"]["reporting-api"]["findings"], 1)

    def test_issue_filter_and_green_exit_0(self):
        code, out = self.run_cli([template("YouTube Analytics", [{"subtasks": ["reporting.py reach"]}])],
                                 "--issue", "590")
        self.assertEqual(code, 0)
        self.assertFalse(out["red"])
        self.assertTrue(out["rules"])
        self.assertTrue(all("#590" in r["issues"] for r in out["rules"].values()))


if __name__ == "__main__":
    unittest.main()
