"""The contract checked against the text of the set's recipes: `records.py audit-recipe FILE…`.

A recipe lives only in the box's database, so a revision is drafted as files and checked as files.
This reads what a template's runs are given (its prose, its steps' descriptions, subtasks and rubrics)
and its declared reads, and names every place where the text breaks a rule of CONTRACT.md that a
board issue is closing. It is run three times for a revision: on the export of the current revisions
(red where the issue is open), on the draft (green for the rules it covers) and on the minted
revision read back with `get-template-revision` (green).

Input: JSON files, each one template or JSON Lines of them, in any of three shapes:
- the box export: {"template": {...snake_case row...}, "tasks": [...], "reads": [...]};
- a revision's content: {"name", "requirementsMd", "designMd", "taskTemplates", "reads"};
- the answer of `ai-integration get-template-revision`: {"data": {"specTemplateId", "content"}}.

What a rule cannot read is not checked: a rule matches words a run is given, never what a run did,
so a live check (a 403 on a write, a velocity record in Recon's memory) stays the issue's own.
Each rule names the issue that closes it; `--issue` keeps only those rules.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable



class Unreadable(Exception):
    """A file that holds no template. records.py answers it as its own refusal (exit 2); it is not
    imported from there, since records.py runs as __main__ and a second import would be a second class."""

# The set writers and readers by id: names can be renamed in the UI, ids cannot. A name is the
# fallback for a revision content that carries none.
CMR_ID = "cc14d807-9299-41a5-8ed0-4a822fd26123"
MIX_ID = "01a2142c-c595-748d-a867-12c3513df34d"
REFRESH_ID = "01a264bf-29e2-733b-a9f7-c7204a6c2589"
SET_WRITERS = {CMR_ID: "Create Music Release", MIX_ID: "Create Music Release Mix",
               REFRESH_ID: "Refresh Music Release"}
RELEASE_WRITERS = {CMR_ID, REFRESH_ID}
RETIRED = {"01a2082c-c4ed-721d-be07-8633bb44a16d": "YouTube Daily Data",
           "01a25ce7-ca2b-72ce-9eab-2951616236fe": "Dry scan (read-only)",
           "01a2841e-1c09-72bc-aca8-103209ce8ed7": "Reach reports archive (read-only)"}
RECON, PLANNING = "YouTube Recon", "YouTube Planning"
ONBOARDING, COMMUNITY = "YouTube Onboarding", "YouTube Community"
ANALYTICS, CHANNEL_AUDIT = "YouTube Analytics", "YouTube Channel Audit"
CALENDAR_READERS = {RECON, ANALYTICS, CHANNEL_AUDIT, "Create Music Release Mix"}
# The readers of the channel's own posts' numbers: since #614 they come from the verb (ADR-813, ADR-1051).
STATS_READERS = {PLANNING, RECON, ANALYTICS, CHANNEL_AUDIT}
# Who proposes edits of the channel's videos (ADR-1097) and its settings (ADR-951, ADR-1090).
CHANNEL_CHANGERS = {PLANNING, ONBOARDING}


@dataclass
class Step:
    index: int
    name: str
    description: str
    subtasks: list[str]
    rubric: str

    def label(self) -> str:
        return f"step {self.index + 1} '{self.name}'"

    def text(self) -> str:
        return "\n".join([self.description, *self.subtasks, self.rubric])


@dataclass
class Template:
    id: str | None
    name: str
    description: str
    requirements: str
    design: str
    steps: list[Step]
    read_ids: set[str]
    read_names: set[str]
    source: str
    revision_id: str | None = None

    def units(self) -> list[tuple[str, str]]:
        """Every text a run is given, each with where it sits."""
        out = [("description", self.description), ("requirements.md", self.requirements),
               ("design.md", self.design)]
        for s in self.steps:
            out.append((f"{s.label()} description", s.description))
            out += [(f"{s.label()} subtask {i + 1}", t) for i, t in enumerate(s.subtasks)]
            out.append((f"{s.label()} rubric", s.rubric))
        return [(w, t) for w, t in out if t]

    def all_text(self) -> str:
        return "\n".join(t for _, t in self.units())

    def is_(self, tid: str) -> bool:
        return self.id == tid or (self.id is None and self.name == SET_WRITERS.get(tid, RETIRED.get(tid)))


def _s(v: Any) -> str:
    return v if isinstance(v, str) else ""


def _template(doc: dict[str, Any], source: str) -> Template:
    if isinstance(doc.get("data"), dict):  # a verb's answer
        doc = doc["data"]
    if isinstance(doc.get("content"), dict):  # a revision row
        content, tid, rev = doc["content"], doc.get("specTemplateId") or doc.get("spec_template_id"), doc.get("id")
        doc = {"content": content, "id": tid, "revision": rev}
    if isinstance(doc.get("template"), dict):
        row = doc["template"]
        tasks = doc.get("tasks") or []
        steps = [Step(i, _s(t.get("name")), _s(t.get("description")), [_s(x) for x in t.get("subtasks") or []],
                      _s(t.get("validator_rubric") or t.get("validatorRubric")))
                 for i, t in enumerate(sorted(tasks, key=lambda t: t.get("order_index", t.get("orderIndex", 0))))]
        reads = doc.get("reads") or []
        return Template(row.get("id"), _s(row.get("name")), _s(row.get("description")),
                        _s(row.get("requirements_md")), _s(row.get("design_md")), steps,
                        {r.get("producer_spec_template_id") or r.get("producerSpecTemplateId") for r in reads} - {None},
                        {_s(r.get("producer_name") or r.get("producerName") or r.get("name")) for r in reads} - {""},
                        source, row.get("current_revision_id"))
    content = doc.get("content") if isinstance(doc.get("content"), dict) else doc
    if "taskTemplates" in content or "designMd" in content:
        tasks = content.get("taskTemplates") or []
        steps = [Step(i, _s(t.get("name")), _s(t.get("description")), [_s(x) for x in t.get("subtasks") or []],
                      _s(t.get("validatorRubric")))
                 for i, t in enumerate(sorted(tasks, key=lambda t: t.get("orderIndex", 0)))]
        reads = content.get("reads") or []
        return Template(doc.get("id"), _s(content.get("name")), _s(content.get("description")),
                        _s(content.get("requirementsMd")), _s(content.get("designMd")), steps,
                        {r.get("producerSpecTemplateId") for r in reads} - {None},
                        {_s(r.get("producerName") or r.get("name")) for r in reads} - {""},
                        source, doc.get("revision"))
    raise Unreadable(f"{source}: not a template (an export row, a revision's content, or get-template-revision's answer)")


def normalize(docs: list[dict[str, Any]], source: str = "<given>") -> list[Template]:
    return [_template(d, source) for d in docs]


def load(paths: list[str]) -> list[Template]:
    out: list[Template] = []
    for p in paths:
        try:
            text = Path(p).read_text(encoding="utf-8")
        except OSError as e:
            raise Unreadable(f"cannot read {p}: {e.strerror}") from None
        try:
            docs = [json.loads(text)]
        except json.JSONDecodeError:
            try:
                docs = [json.loads(ln) for ln in text.splitlines() if ln.strip()]
            except json.JSONDecodeError as e:
                raise Unreadable(f"{p}: neither JSON nor JSON Lines: {e}") from None
        docs = [d for doc in docs for d in (doc if isinstance(doc, list) else [doc])]
        if not docs or not all(isinstance(d, dict) for d in docs):
            raise Unreadable(f"{p}: holds no template")
        out += [_template(d, p) for d in docs]
    return out


# ── the rules ──────────────────────────────────────────────────────────────────────────────────


@dataclass
class Rule:
    name: str
    issues: list[str]
    says: str
    check: Callable[[Template, list[Template]], list[dict[str, Any]]] = field(repr=False)


def _hits(t: Template, patterns: list[re.Pattern[str]], keep: Callable[[str, re.Match[str]], bool] | None = None,
          units: list[tuple[str, str]] | None = None) -> list[dict[str, Any]]:
    found = []
    for where, text in units if units is not None else t.units():
        for pat in patterns:
            for m in pat.finditer(text):
                if keep and not keep(text, m):
                    continue
                line = text.count("\n", 0, m.start()) + 1
                a, b = max(0, m.start() - 80), min(len(text), m.end() + 80)
                f: dict[str, Any] = {"where": where, "text": " ".join(text[a:b].split())}
                if where.endswith(".md"):
                    f["line"] = line
                found.append(f)
    return found


def _clause(text: str, m: re.Match[str]) -> str:
    """The rest of the instruction a match sits in: up to the next ';', sentence end or line end."""
    tail = text[m.end():m.end() + 300]
    stop = re.search(r";|\.\s|\n", tail)
    return text[m.start():m.end() + (stop.start() if stop else len(tail))]


UPLOAD = [re.compile(r"\bupload_video\.py\b"), re.compile(r"\bapply_video\.py\s+schedule\b"),
          re.compile(r"\bintent\.py\s+key\s+(?:upload|schedule)\b"), re.compile(r"\bvideos\.insert\b")]
WRITE = [re.compile(r"\bapply_video\.py\b(?!\s+schedule)"), re.compile(r"\bapply_channel\.py\b"),
         re.compile(r"\bcomments\.py\s+(?:reply|hide)\b")]


def r_upload(t: Template, _: list[Template]) -> list[dict[str, Any]]:
    return _hits(t, UPLOAD)


def r_write(t: Template, _: list[Template]) -> list[dict[str, Any]]:
    issue = "#625" if t.name == PLANNING else "#726" if t.name == ONBOARDING else "#571"
    return [{**f, "issue": issue} for f in _hits(t, WRITE, keep=lambda s, m: "--dry-run" not in _clause(s, m)
                                                    and not _negated(s, m))]


def r_origin(t: Template, _: list[Template]) -> list[dict[str, Any]]:
    # The old scan asked "is this the song's video?" per upload (`youtube.confirm.offer`) and recorded
    # the answer with origin scan. Its successor, `scan links`, also answers `publication_records`, but
    # each of them is imported, so that name alone says nothing.
    return _hits(t, [re.compile(r"--origin[ =]+[`\"']?scan\b"), re.compile(r"\bconfirm\.offer\b")])


ENQUEUE = re.compile(r"\benqueue-publications\b")
# Every verb by which a run proposes posts or changes the owner approves in Publishing: a step that
# calls one asks nothing around it and ends on it (the owner's decision of 2026-12-18). Not
# move-publication-set: it moves the release's own date (ADR-692), which the chat may still confirm.
PROPOSE = re.compile(r"\b(?:enqueue-publications|propose-post-edit|propose-channel-change|"
                     r"propose-publication-operation|propose-comment-actions)\b")
NEGATED = re.compile(r"\b(?:never|not|no|nor|without|nothing)\b[^.;]{0,60}$", re.I)


def _negated(text: str, m: re.Match[str]) -> bool:
    """The match sits in a prohibition ("never asking him to approve", "never \"v2\"")."""
    return bool(NEGATED.search(text[max(0, m.start() - 90):m.start()]))


ASKS = re.compile(r"await-reply|\b[Bb]uttons?\b|\b[Ww]ait(?:s|ing)? (?:up to|for (?:his|the owner's|a) "
                  r"(?:reply|answer|approval|word))\b|\b[Aa]pprov(?:e|al)\b[^.;]{0,30}\bin the chat\b|\bApprove\b|"
                  r"\b[Cc]onfirm(?:s|ed)?\b[^.;]{0,30}\b(?:times?|texts?|metadata|titles?|thumbnails?)\b")
# A question that is no approval: the owner's links (ADR-897), the release's own date (ADR-692), a
# project setting asked once and saved, and the distributor's read asking which entry is the song (the
# scan's own question; once the links left the scan subtask, it stood there alone), and whether the
# release is a new version of a song already out (the owner's decision of 2026-12-24: a fact of the
# release the scan needs, asked once, not an approval of a post).
MAY_ASK = re.compile(r"update-project-credentials|--set date=|links\.offer|\bscan links\b|\bscan distrokid\b|"
                     r"\bnew version of a song already out\b")


def _enqueuing(t: Template) -> list[Step]:
    return [s for s in t.steps if ENQUEUE.search(s.text())]


def _proposing(t: Template) -> list[Step]:
    """Steps that propose: a prohibition ("never propose-post-edit") does not make one."""
    return [s for s in t.steps if any(not _negated(x, m) for x in [s.description, *s.subtasks, s.rubric]
                                      for m in PROPOSE.finditer(x))]


def _issue_of(t: Template) -> str:
    return "#625" if t.name == PLANNING else "#571" if t.name in (ONBOARDING, COMMUNITY) else "#590"


def _asks(sub: str) -> bool:
    """The subtask asks the owner or waits for him, and not for one of the questions that are no approval."""
    return any(not _negated(sub, m) for m in ASKS.finditer(sub)) and not MAY_ASK.search(sub)


def r_approval(t: Template, _: list[Template]) -> list[dict[str, Any]]:
    # Only the proposing steps' subtasks are read: the design's prose is one text for every step, and an
    # approval there may belong to a step that proposes nothing (covers, scenes).
    return [{"where": f"{s.label()} subtask {i + 1}", "text": " ".join(sub.split())[:240], "issue": _issue_of(t)}
            for s in _proposing(t) for i, sub in enumerate(s.subtasks) if _asks(sub)]


LAST_ACT = re.compile(r"\blast act\b")


def r_last_act(t: Template, _: list[Template]) -> list[dict[str, Any]]:
    out = []
    for s in _proposing(t):
        first = next((i for i, sub in enumerate(s.subtasks)
                      if any(not _negated(sub, m) for m in PROPOSE.finditer(sub))), None)
        said = [i for i, sub in enumerate(s.subtasks)
                if any(not _negated(sub, m) for m in LAST_ACT.finditer(sub))]
        if first is None or not [i for i in said if i >= first]:
            out.append({"where": s.label(), "text": "no subtask at or after the proposal says it is the step's last act",
                        "issue": _issue_of(t)})
            continue
        out += [{"where": f"{s.label()} subtask {i + 1}", "text": "asks or waits after the proposal: "
                 + " ".join(sub.split())[:200], "issue": _issue_of(t)}
                for i, sub in enumerate(s.subtasks) if i > first and _asks(sub)]
    return out


PLAYLIST_CREATE = re.compile(r"\b(?:create|add|make)s?\s+(?:a\s+|the\s+|new\s+)*playlists?\b|\bplaylists?\.insert\b", re.I)
# "never name playlists" is a prohibition the rule must still see: it is the one negation that is wrong.
PLAYLIST_NONE = re.compile(r"\b(?:never|do not|don't)\s+name\s+(?:any\s+)?playlists?\b", re.I)


def r_playlists(t: Template, _: list[Template]) -> list[dict[str, Any]]:
    out = [{"where": s.label(), "text": "a proposing step does not choose its items' metadata.playlists"}
           for s in _enqueuing(t) if not re.search(r"\bmetadata\.playlists\b", s.text())]
    units = [(f"{s.label()} subtask {i + 1}", sub) for s in _enqueuing(t) for i, sub in enumerate(s.subtasks)]
    out += _hits(t, [PLAYLIST_CREATE], keep=lambda s, m: not _negated(s, m), units=units)
    return out + _hits(t, [PLAYLIST_NONE], units=units)


# The old forms: a title carrying the subgenre, a bare "(Visualizer)", a new version named by "what
# differs" or by a number, and a rule that keeps the artist out of a title (the owner's decision of
# 2026-12-24, after the titling research: the artist leads every long title, and a Short may carry
# it). A bare "(Story)" is not matched: older Shorts on the channel still carry it.
OLD_TITLES = [re.compile(r"\[SubGenre\]"), re.compile(r"artist-song-format-subgenre"), re.compile(r"\bv2\b"),
              re.compile(r"\(Visualizer\)"), re.compile(r"[<\[]Type[>\]] – [<\[]what differs"),
              re.compile(r"\b(?:never|no|not|neither|nor)\b(?: carry)?(?: the)? artist\b", re.I)]
# The template's forms, in either notation a recipe writes a placeholder in (<Song> or [Song Title]).
NEW_TITLES = {"<Artist> - <Song> (<Type>)": re.compile(r"[<\[]Artist[>\]] - [<\[]Song(?: Title)?[>\]] \("),
              "(Official Music Video)": re.compile(r"\(Official Music Video\)"),
              "(Official Lyric Video)": re.compile(r"\(Official Lyric Video\)"),
              "(Official Visualizer)": re.compile(r"\(Official Visualizer\)"),
              "a new version's (<Year> Version)": re.compile(r"\([<\[]Year[>\]] Version\)"),
              "<Song> — <angle>": re.compile(r"[<\[]Song(?: Title)?[>\]] — [<\[]")}


def r_titles(t: Template, _: list[Template]) -> list[dict[str, Any]]:
    if not (any(t.is_(i) for i in RELEASE_WRITERS) and _enqueuing(t)):
        return []
    # "never \"v2\"" states the owner's rule; any other v2 or old form is a title still made the old way.
    # The artist rule is itself a negation ("never the artist"), so it is matched as it stands.
    out = _hits(t, OLD_TITLES[:-1], keep=lambda s, m: not _negated(s, m))
    out += _hits(t, OLD_TITLES[-1:], keep=lambda s, m: re.search(r"\btitle", s[max(0, m.start() - 60):m.end() + 60]) is not None)
    text = t.all_text()
    out += [{"where": "template", "text": f"the title template does not state {form}"}
            for form, pat in NEW_TITLES.items() if not pat.search(text)]
    return out


# ADR-1094: the queue refuses a title equal to a public post's, one that says nothing beyond the song,
# one over 100 characters, and a file already sent. A proposing step that does not name the two it
# must act on differently (recompose; stop) reports them "as they came" and leaves the owner to guess.
GUARD_CODES = ("PUBLICATION_TITLE_DUPLICATES_PUBLIC_POST", "PUBLICATION_FILE_ALREADY_POSTED")


def r_title_guard(t: Template, _: list[Template]) -> list[dict[str, Any]]:
    if not any(t.is_(i) for i in RELEASE_WRITERS | {MIX_ID}):
        return []
    return [{"where": s.label(), "text": f"a proposing step does not say what it does on {code}"}
            for s in _enqueuing(t) for code in GUARD_CODES if code not in s.text()]


PUBLISH_QUERY = [re.compile(r"--key-prefix[ =]+[`\"']?publish:(?!distrokid)"),
                 re.compile(r"\brecords\.py\s+(?:write|check|update)\s+publish\b"),
                 re.compile(r"--key[ =]+[`\"']?publish:(?!distrokid)")]


def r_publish(t: Template, _: list[Template]) -> list[dict[str, Any]]:
    return _hits(t, PUBLISH_QUERY)


def r_readers(t: Template, _: list[Template]) -> list[dict[str, Any]]:
    if not re.search(r"\blist-publications\b", t.all_text()):
        return []
    missing = [name for tid, name in SET_WRITERS.items()
               if not t.is_(tid) and tid not in t.read_ids and name not in t.read_names]
    return [{"where": "reads", "text": f"reads what went out without declaring {name}"} for name in missing]


def r_reporting(t: Template, _: list[Template]) -> list[dict[str, Any]]:
    return _hits(t, [re.compile(r"\breporting\.py\b")])


VELOCITY = [re.compile(r"(?<![\w-])velocity:"), re.compile(r"\bvelocity records?\b"),
            re.compile(r"\brecords\.py\s+(?:write|check|update)\s+velocity\b"), re.compile(r"\bvelocity\.py\b")]


def r_velocity(t: Template, _: list[Template]) -> list[dict[str, Any]]:
    return [] if t.name == RECON else _hits(t, VELOCITY)


def r_studio(t: Template, _: list[Template]) -> list[dict[str, Any]]:
    # Not "youtube-studio:", the skill that names its scripts so.
    return _hits(t, [re.compile(r"(?<![\w-])studio:"), re.compile(r"\bstudio records?\b"),
                     re.compile(r"\brecords\.py\s+(?:write|check|update)\s+studio\b")])


RETIRED_NAMES = [re.compile(r"\bDaily Data\b", re.I), re.compile(r"\bDry scan\b", re.I),
                 re.compile(r"\bReach reports archive\b", re.I), re.compile(r"\bdry_scan\.py\b"),
                 # Daily Data's click-through scale: the collector settles it now (ADR-988).
                 re.compile(r"\bctr-scale-check\.md\b")]


def r_retired(t: Template, _: list[Template]) -> list[dict[str, Any]]:
    if any(t.is_(i) for i in RETIRED) or t.name in RETIRED.values():
        return [{"where": "template", "text": f"{t.name} is still in the set"}]
    out = [{"where": "reads", "text": f"declares a read of {name}"} for tid, name in RETIRED.items()
           if tid in t.read_ids or name in t.read_names]
    return out + _hits(t, RETIRED_NAMES)


PLAN_RECORDS = [re.compile(r"\brecords\.py\s+(?:write|check|update)\s+plan\b"),
                # A content-plan entry's key is `plan:<date>:<slot>` too (ADR-848, ADR-1095): only a
                # record of that key, or a memory query of it, is the retired kind.
                re.compile(r"--key-prefix[ =]+[`\"']?plan:"), re.compile(r"\bplan:<[^>\s]*>(?::<[^>\s]*>)?`?\s+records?\b"),
                re.compile(r"\bplan records?\b", re.I), re.compile(r"`plan:?` records?\b")]


def r_plan(t: Template, _: list[Template]) -> list[dict[str, Any]]:
    return _hits(t, PLAN_RECORDS, keep=lambda s, m: not _negated(s, m))


def r_calendar_writer(t: Template, _: list[Template]) -> list[dict[str, Any]]:
    if t.name != PLANNING:
        return []
    steps = [s for s in t.steps if "calendar" in s.name.lower()]
    if not steps:
        return [{"where": "template", "text": "no step builds the calendar"}]
    out = []
    for s in steps:
        if "upsert-content-plan-events" not in s.text():
            out.append({"where": s.label(), "text": "builds the calendar without upsert-content-plan-events"})
        if not (re.search(r"upsert-content-plan-events", s.rubric)
                and re.search(r"\bcreated\b.*\bupdated\b.*\bunchanged\b", s.rubric, re.S)):
            out.append({"where": f"{s.label()} rubric",
                        "text": "the rubric does not judge the slots by the upsert's answers"})
        # ADR-1096 and ADR-848: a slot another instance planned, and an entry the person edited, are
        # left as they are; a step that does not name them retries or overwrites.
        for code in ("CALENDAR_KEY_OF_ANOTHER_INSTANCE", "CALENDAR_PERSON_EDITED"):
            if code not in s.text():
                out.append({"where": s.label(), "text": f"does not say what it does on {code}"})
        # The calendar needs no approval (the verb's help): the person edits it in the calendar.
        out += [{"where": f"{s.label()} subtask {i + 1}", "text": "asks the owner about the calendar in the chat: "
                 + " ".join(sub.split())[:200]} for i, sub in enumerate(s.subtasks) if _asks(sub)]
    return out


def r_calendar_readers(t: Template, _: list[Template]) -> list[dict[str, Any]]:
    if t.name in CALENDAR_READERS and "list-calendar-events" not in t.all_text():
        return [{"where": "template", "text": "reads the content plan without list-calendar-events"}]
    return []


def r_planning(t: Template, _: list[Template]) -> list[dict[str, Any]]:
    if t.name != PLANNING:
        return []
    text = t.all_text()
    # ADR-1097: an edit of any channel video is proposed by its video id; the verb itself turns one a
    # publication carries into that publication's operations.
    out = [{"where": "template", "text": f"Planning does not call {verb}"}
           for verb in ("propose-post-edit", "propose-channel-change") if verb not in text]
    # Nothing of Planning's is approved in the chat any more: not a change, not the calendar. A setting
    # asked once and saved stays a question.
    out += [{"where": f"{s.label()} subtask {i + 1}", "text": "asks the owner in the chat: " + " ".join(sub.split())[:200]}
            for s in t.steps for i, sub in enumerate(s.subtasks) if _asks(sub)]
    # Every act on the channel is a proposal now, so Planning claims no intent of its own.
    out += _hits(t, [re.compile(r"\bintent\.py\b")], keep=lambda s, m: not _negated(s, m))
    return out


POST_EDIT = re.compile(r"\bpropose-post-edit\b")
# ADR-1094 as ADR-1097 applies it to a new title of a video already out, and ADR-1097's own refusals.
POST_EDIT_CODES = ("PUBLICATION_TITLE_DUPLICATES_PUBLIC_POST", "PUBLICATION_TITLE_VERSION_LABEL_ONLY",
                   "PUBLICATION_POST_EDIT_ALREADY_OPEN", "PUBLICATION_POST_EDIT_NOT_PROPOSABLE")
# A title that names a version by its number alone: refused by the queue (ADR-1094 point 3), and never
# what the owner's template writes (2026-12-24). A prohibition ("never v2") is the rule itself.
VERSION_ONLY = re.compile(r"\b(?:v\s?\d+|ver\.?\s?\d+|version\s+(?:\d+|two|three))\b", re.I)


def r_post_edit(t: Template, _: list[Template]) -> list[dict[str, Any]]:
    out = []
    for s in t.steps:
        if not any(not _negated(x, m) for x in [s.description, *s.subtasks] for m in POST_EDIT.finditer(x)):
            continue
        text = s.text()
        out += [{"where": s.label(), "text": f"proposes a post edit without saying what it does on {code}"}
                for code in POST_EDIT_CODES if code not in text]
        # A Studio Test & compare is stopped by a write (ADR-1097): the run that read one names its end.
        if "--test-ends-at" not in text:
            out.append({"where": s.label(), "text": "proposes a post edit without naming a running Studio test's end (--test-ends-at)"})
    units = [(f"{s.label()} subtask {i + 1}", sub) for s in _proposing(t) for i, sub in enumerate(s.subtasks)]
    if t.name in CHANNEL_CHANGERS:
        units += [(w, x) for w, x in t.units() if w.endswith(".md")]
    return out + _hits(t, [VERSION_ONLY], keep=lambda s, m: not _negated(s, m) and _titled(s, m), units=units)


def _titled(text: str, m: re.Match[str]) -> bool:
    """The label sits in a title ("<Song> v2", "titled ... v2"), not in an API's name ("Data API v3")."""
    before = text[max(0, m.start() - 60):m.start()]
    return bool(re.search(r"\btitle|[>\])]\s*$", before, re.I)) and not re.search(r"\bAPI\s*$|/$", before)


# ADR-1090 and ADR-683: what has no API (the avatar, Studio's thumbnail tests) is the owner's, done by
# hand in Studio; a run names it and never does it, through its browser or otherwise.
BY_HAND = [re.compile(r"\bintent\.py\s+key\s+ab\b"), re.compile(r"\bclaim:ab:"),
           re.compile(r"\b[Ss]et the avatar\b"), re.compile(r"\bpart\s+`?avatar\b"),
           re.compile(r"\b[Ss]tart(?:s|ing)?\s+(?:each|the|an?|one)?\s*(?:approved\s+)?(?:thumbnail\s+)?"
                      r"(?:A/B\s+)?tests?\b(?!\s+(?:result|outcome))"),
           re.compile(r"\bupload the current\s+thumbnail first\b")]


def r_by_hand(t: Template, _: list[Template]) -> list[dict[str, Any]]:
    out = _hits(t, BY_HAND, keep=lambda s, m: not _negated(s, m) and not _owners(s, m))
    # A Studio act claimed as an intent and done through the run's browser is a browser write
    # (ADR-683): pins, hearts, home sections, upload defaults. Reading Studio claims nothing.
    for s in t.steps:
        text = s.text()
        if re.search(r"mcp__playwright", text) and any(not _negated(text, m) for m in
                                                     re.finditer(r"\bintent\.py\s+(?:claim|key)\b", text)):
            out.append({"where": s.label(), "text": "claims an intent for a Studio act done in the run's browser"})
    return [{**f, "issue": "#625" if t.name == PLANNING else "#571"} for f in out]


def _owners(text: str, m: re.Match[str]) -> bool:
    """The match is what the owner does: "the owner starts the test in Studio", "named for the owner"."""
    near = text[max(0, m.start() - 80):m.end() + 80]
    return bool(re.search(r"\b(?:the owner|he|him|his own|by hand)\b", near, re.I))


# ADR-951, ADR-1090: every channel setting with an API is one card in Publishing, with one open change
# per channel; a step that proposes one says what it does when one is already open.
def r_channel_card(t: Template, _: list[Template]) -> list[dict[str, Any]]:
    out = []
    if t.name in CHANNEL_CHANGERS and "propose-channel-change" not in t.all_text():
        out.append({"where": "template", "text": "changes the channel's settings without propose-channel-change"})
    for s in t.steps:
        text = s.text()
        if "propose-channel-change" not in text:
            continue
        if "PUBLICATION_CHANNEL_CHANGE_ALREADY_OPEN" not in text:
            out.append({"where": s.label(), "text": "proposes a channel change without saying what it does on "
                                                     "PUBLICATION_CHANNEL_CHANGE_ALREADY_OPEN"})
        if re.search(r"\bwatermark\b", text, re.I) and not re.search(r"--watermark-(?:run-id|unset)\b", text):
            out.append({"where": s.label(), "text": "names a watermark but does not propose it (--watermark-run-id)"})
        # Only Planning proposes playlists (playlist-owner); elsewhere a mention is no proposal.
        if t.name == PLANNING and re.search(r"\bplaylists?\b", text, re.I) and "--playlists-file" not in text:
            out.append({"where": s.label(), "text": "names playlists but does not propose them (--playlists-file)"})
    # Onboarding's old guard read Planning's intents, which Planning no longer writes (it fails open).
    out += _hits(t, [re.compile(r"\bclaim:(?:settings|metadata|branding):")])
    return [{**f, "issue": "#625" if t.name == PLANNING else "#571"} for f in out]


# ADR-1099: no run takes a census. A post is recorded only from the owner's link in Create Music
# Release (or Refresh, the same release's run), and nothing proposes places from a listing.
def r_census(t: Template, _: list[Template]) -> list[dict[str, Any]]:
    out = _hits(t, [re.compile(r"\bmap-posts\b")], keep=lambda s, m: not _negated(s, m))
    if not any(t.is_(i) for i in RELEASE_WRITERS):
        out += _hits(t, [re.compile(r"\brecord-publication\b")], keep=lambda s, m: not _negated(s, m))
    return out


# The owner's decision of 2026-12-24: a release's posts are never found on the channel. A new release's
# are the queue's (list-publications; the worker records each post's platform id), an old release's are
# only the owner's links in the release's run (ADR-897, ADR-1099). Matching the channel's uploads to a
# release guessed the song from a title and a length, and a guess is what no record may rest on.
CHANNEL_MATCH = [re.compile(r"\bcmr\.py\s+scan\s+youtube\b"), re.compile(r"\bmatch-uploads\b"),
                 re.compile(r"\bnearby_unmatched\b"), re.compile(r"\blookalikes?\b")]
# The uploads list itself is a set writer's matter only: Channel Audit and Recon read it for the
# channel's own shape, not for a release's posts.
UPLOADS_LIST = [re.compile(r"\buploads\s+--mine\b"), re.compile(r"--uploads-file\b")]


def r_channel_scan(t: Template, _: list[Template]) -> list[dict[str, Any]]:
    out = _hits(t, CHANNEL_MATCH, keep=lambda s, m: not _negated(s, m))
    if any(t.is_(i) for i in SET_WRITERS):
        out += _hits(t, UPLOADS_LIST, keep=lambda s, m: not _negated(s, m))
    return out

# The owner's decision of 2026-12-24: a release's run asks for its old posts' links itself. With no
# channel read, a post made before the queue is known only from his link, and a run that waits for him
# to remember gives none: so a release writer holds one numbered subtask that, for a release that is
# not new, asks for the link of every post already out on each platform and records it before anything
# is composed or proposed.
LINKS_ASKED = [re.compile(r"\blinks?\b", re.I), re.compile(r"\bInstagram\b"), re.compile(r"\bFacebook\b"),
               re.compile(r"\bscan links\b"), re.compile(r"\brecord-publication\b"),
               re.compile(r"\b[Aa]sks?\b"), re.compile(r"\bbefore\b[^.;]{0,40}\b(?:compos|propos)", re.I)]


def r_old_links(t: Template, _: list[Template]) -> list[dict[str, Any]]:
    if not t.is_(CMR_ID):
        return []
    if any(all(p.search(sub) for p in LINKS_ASKED) for s in t.steps for sub in s.subtasks):
        return []
    return [{"where": "steps", "text": "no subtask asks the owner, for a release that is not new, for the links of "
             "its posts already out on YouTube, Instagram and Facebook and records them (scan links, "
             "record-publication) before anything is composed or proposed"}]

# The owner's decision of 2026-12-24: the channel's playlists have one owner, Planning, which creates
# and renames them through its channel card from the channel's own numbers and measured terms, each
# with its reason; every other recipe places its videos into the playlists that exist.
PLAYLIST_WRITE = [re.compile(r"--playlists-file\b"), re.compile(r"\bapply_channel\.py\s+playlist\b"),
                  re.compile(r"\"kind\":\s*\"(?:create|rename)\"")]


def r_playlist_owner(t: Template, _: list[Template]) -> list[dict[str, Any]]:
    if t.name != PLANNING:
        return _hits(t, PLAYLIST_WRITE, keep=lambda s, m: not _negated(s, m))
    text = t.all_text()
    need = {"--playlists-file": r"--playlists-file\b", "data_api.py playlists --mine": r"\bplaylists\s+--mine\b",
            "list-publication-stats": r"\blist-publication-stats\b", "a reason per playlist": r"\breasons?\b[^.]{0,80}playlist|playlists?-reasons"}
    return [{"where": "template", "text": f"Planning owns the playlists but its text lacks {what}"}
            for what, pat in need.items() if not re.search(pat, text)]


# #732 (owner, 2026-12-24): a release goes out on Instagram and Facebook too. A release writer's step
# that proposes vertical cuts proposes them to the project's Meta destinations in the same set, with
# the caption rule, and says what it does when the project has none.
VERTICAL = re.compile(r"\b(?:short-9x16|preview-9x16|story-a|story-b)\b")


# #736 (2afca4014): a playlist rename carries `description` (null keeps it, "" clears it), so Planning
# states the purpose a new video is placed by on every create and every rename; a rename that keeps
# whatever description stood would leave a playlist no creation recipe can match.
RENAME_ENTRY = re.compile(r"\"kind\":\s*\"rename\"[^}\]]{0,160}")
KEPT_DESCRIPTION = re.compile(r"\brename\b[^.;]{0,40}\b(?:keeps (?:its|the) (?:old )?description|carries none)\b")


def r_playlist_purpose(t: Template, _: list[Template]) -> list[dict[str, Any]]:
    if t.name != PLANNING:
        return []
    out = _hits(t, [RENAME_ENTRY], keep=lambda s, m: "description" not in m.group(0))
    return out + _hits(t, [KEPT_DESCRIPTION], keep=lambda s, m: not _negated(s, m)
                       and not re.search(r"\b(?:never|not|no)\b", m.group(0)))

def r_meta(t: Template, _: list[Template]) -> list[dict[str, Any]]:
    if not any(t.is_(i) for i in RELEASE_WRITERS):
        return []
    out = []
    for s in _enqueuing(t):
        text = s.text()
        if not VERTICAL.search(text):
            continue
        need = {"Instagram": r"\bInstagram\b", "Facebook": r"\bFacebook\b", "metadata.caption": r"\bcaption\b",
                "a project without Meta destinations": r"\bno (?:Instagram|Facebook|Meta)\b[^.;]{0,30}\bdestinations?\b"}
        out += [{"where": s.label(), "text": f"proposes vertical cuts without {what}"}
                for what, pat in need.items() if not re.search(pat, text)]
    return out


# ADR-1103 (#734): an item states `metadata.generativeAi` {visuals, vocals, instrumental}, from what its
# step used; the platform derives YouTube's flag, Meta's label and the distributor's answer, and the
# queue refuses `containsSyntheticMedia`. A release's posts state one origin of the song's sound
# (PUBLICATION_SOUND_FACT_DIFFERS), and DistroKid is told what `ai-disclosure` answers.
AI_FACTS = ("visuals", "vocals", "instrumental")
AI_WORDS = re.compile(r"\b(?:not_generated|stylised_stills|realistic_stills|stylised_motion|realistic_motion)\b")
SETS_FLAG = re.compile(r"\bcontainsSyntheticMedia\b")
SETS_FROM = re.compile(r"\bcontainsSyntheticMedia`?\s*(?:from\b|as\b|to\b|:|=)")
DK_GATE = re.compile(r"\bai_gate\b|\bAI-generated radio\b", re.I)
PLACEHOLDER = re.compile(r"\baiUse\b|\bmasteringOnly\b|#734: a placeholder")


def r_ai_use(t: Template, _: list[Template]) -> list[dict[str, Any]]:
    if not (any(t.is_(i) for i in RELEASE_WRITERS | {MIX_ID}) and _enqueuing(t)):
        return []
    out = []
    for s in _enqueuing(t):
        text = s.text()
        out += [{"where": s.label(), "text": "sends containsSyntheticMedia itself: " + _clause(text, m)[:160]}
                for m in SETS_FLAG.finditer(text) if not _negated(text, m)]
        if "generativeAi" not in text:
            out.append({"where": s.label(), "text": "proposes without each item's metadata.generativeAi (ADR-1103)"})
        if any(t.is_(i) for i in RELEASE_WRITERS) and "PUBLICATION_SOUND_FACT_DIFFERS" not in text:
            out.append({"where": s.label(), "text": "does not act on PUBLICATION_SOUND_FACT_DIFFERS (ADR-1103)"})
    # The prose may still set it where no step does: an item's field list in the design or a criterion.
    steps = {s.label() for s in _enqueuing(t)}
    out += [f for f in _hits(t, [SETS_FROM], keep=lambda s, m: not _negated(s, m)
                             and "deriv" not in s[max(0, m.start() - 40):m.start()]) if f["where"] not in steps]
    text = t.all_text()
    missing = [f for f in AI_FACTS if not re.search(rf"\b{f}\b", text)]
    if missing or not AI_WORDS.search(text):
        out.append({"where": "template", "text": "generativeAi's words are not stated: " + ", ".join(missing or ["its kinds"])})
    out += _hits(t, [PLACEHOLDER])
    out += [{"where": s.label(), "text": "declares Gen AI on DistroKid without ai-integration ai-disclosure (ADR-1103)"}
            for s in t.steps if DK_GATE.search(s.text()) and "ai-disclosure" not in s.text()]
    return out


def r_stats(t: Template, _: list[Template]) -> list[dict[str, Any]]:
    if t.name in STATS_READERS and "list-publication-stats" not in t.all_text():
        return [{"where": "template", "text": "judges the channel's own posts without list-publication-stats"}]
    return []


def r_recon_velocity(t: Template, _: list[Template]) -> list[dict[str, Any]]:
    """#614: with Daily Data gone, Recon takes its competitors' numbers itself and writes their velocity."""
    if t.name != RECON:
        return []
    text = t.all_text()
    need = {"records.py write velocity": r"\brecords\.py\s+write\s+velocity\b",
            "youtube-metrics velocity.py": r"\bvelocity\.py\b",
            "data_api.py videos": r"\bdata_api\.py\s+videos\b"}
    return [{"where": "template", "text": f"Recon does not take its own watch: numbers ({what})"}
            for what, pat in need.items() if not re.search(pat, text)]


def r_genre(t: Template, _: list[Template]) -> list[dict[str, Any]]:
    """A release's title carries no subgenre since the owner's template: a reader of a song's genre takes
    the words after the title's last bracket, else the video's first tag (youtube-strategy channel-types.md)."""
    if t.name not in (RECON, "Create Music Release Mix") or not re.search(r"\bgenre\b", t.all_text(), re.I):
        return []
    if re.search(r"tags\[0\]|\bfirst tag\b", t.all_text()):
        return []
    return [{"where": "template", "text": "reads a song's genre from its title alone, not its first tag"}]


# #733, the owner's decision of 2026-12-24: YouTube is read through its API, and subtitles through
# DataForSEO (a vendor with its own contract), never through YouTube's public pages — not by yt-dlp, not
# by a browser reading a channel page — for the reasoning that bans browser writes (ADR-683: no automated
# means outside the API). A prohibition ("never yt-dlp") is the rule itself.
YT_DLP = re.compile(r"\byt[-_]dlp\b", re.I)
PUBLIC_READS = [
    re.compile(r"\bytInitialData\b"),
    # "read the public channel page", "(public channel page, per Verify before acting)"
    re.compile(r"\bpublic\s+(?:YouTube\s+)?(?:channel|watch|video|Shorts)\s+pages?\b", re.I),
    re.compile(r"\b(?:read|reads|reading|from)\b[^.;\n]{0,40}\bpublic\s+(?:\w+\s+)?pages?\b", re.I),
    re.compile(r"\b(?:look(?:s|ing)? at|open(?:s|ing)?|read(?:s|ing)?)\b[^.;\n]{0,20}\bwatch page\b", re.I),
    # A browser sent to a channel or a video: not Studio, the owner's signed-in workspace.
    re.compile(r"\b(?:open|opens|opening|navigate|visit|browser_navigate|read|reads)\b[^.;\n]{0,60}?"
               r"(?<![\w.])(?:https?://)?(?:www\.|m\.)?youtube\.com/(?:channel/|@|c/|user/|watch|shorts/)", re.I),
]
# Another platform's public page is not this rule's.
OTHER_PLATFORM = re.compile(r"\b(?:Spotify|DistroKid|Apple Music|Instagram|Facebook|TikTok|Deezer|Amazon)\b", re.I)
# The old channel_baselines.py read a channel's Videos or Shorts tab; it reads the uploads playlist now and
# tells the format by length and frame, so a step that still says "tab" around it reads a public page.
TAB = re.compile(r"\b(?:Shorts|Videos|Streams|both|default|channel's|its)\s+tabs?\b", re.I)
# A prohibition of yt-dlp names it right after its negation ("never yt-dlp", "no `yt-dlp`"); a "no" further
# back ("It needs no token: yt-dlp reads ...") is another clause's.
YT_DLP_BANNED = re.compile(r"\b(?:never|no|not|nor|without)\s+(?:(?:use|run|attach|call|need)s?\s+)?[`'\"]?$", re.I)


def _near_baselines(text: str, m: re.Match[str]) -> bool:
    a, b = max(0, m.start() - 200), min(len(text), m.end() + 200)
    before, after = text[a:m.start()], text[m.end():b]
    # Only within the same paragraph: a Studio "Shorts tab" elsewhere in the design is another page.
    before, after = before.rsplit("\n\n", 1)[-1], after.split("\n\n", 1)[0]
    return "channel_baselines" in before + after


def _prohibited(text: str, m: re.Match[str]) -> bool:
    """A negation in the match's own clause: a colon ends a clause too ("not given one: read the public
    channel page" reads it)."""
    before = re.split(r"[.;:]", text[max(0, m.start() - 60):m.start()])[-1]
    return bool(NEGATED.search(before))


def _youtube_read(text: str, m: re.Match[str]) -> bool:
    return not _prohibited(text, m) and not OTHER_PLATFORM.search(m.group(0))


def r_public_pages(t: Template, _: list[Template]) -> list[dict[str, Any]]:
    out = _hits(t, [YT_DLP], keep=lambda s, m: not YT_DLP_BANNED.search(s[max(0, m.start() - 25):m.start()]))
    out += _hits(t, PUBLIC_READS, keep=_youtube_read)
    out += _hits(t, [TAB], keep=lambda s, m: _near_baselines(s, m) and not _prohibited(s, m))
    # One finding per line (or per subtask): several patterns on one sentence are one place to fix.
    seen, unique = set(), []
    for f in out:
        key = (f["where"], f.get("line"), None if "line" in f else f["text"])
        if key not in seen:
            seen.add(key)
            unique.append(f)
    return unique


RULES = [
    Rule("run-token-upload", ["#590", "#571"], "no step uploads, schedules or claims an upload itself", r_upload),
    Rule("run-token-write", ["#571", "#625", "#726"],
         "no step writes YouTube with the run's token (apply_* without --dry-run, comment replies and hides)",
         r_write),
    Rule("origin-scan", ["#590"], "a recorded post is imported; nothing runs the scan's record list (ADR-897)",
         r_origin),
    Rule("approval-around-proposal", ["#590"],
         "a proposing step asks nothing around its proposal but the owner's links, the release date or a setting",
         r_approval),
    Rule("proposal-last-act", ["#590"], "a proposing step says the proposal is its last act", r_last_act),
    Rule("playlists-in-metadata", ["#590", "#726"], "a proposing step names its items' playlists (ADR-1090)",
         r_playlists),
    Rule("title-template", ["#590"],
         "a release's titles: <Artist> - <Song> (Official Music Video|Official Lyric Video|Official Visualizer), "
         "a new version (<Year> Version) [<Type>], Shorts <Song> — <angle>",
         r_titles),
    Rule("title-guard-refusals", ["#727"], "a proposing step acts on the queue's title and file refusals (ADR-1094)",
         r_title_guard),
    Rule("publish-records", ["#590"], "no step queries or writes a publish: record", r_publish),
    Rule("readers-declare-set-writers", ["#590"],
         "a reader of what went out declares every set writer (ADR-109)", r_readers),
    Rule("reporting-api", ["#614"], "no step calls reporting.py (ADR-813)", r_reporting),
    Rule("velocity-outside-recon", ["#614"], "velocity is Recon's own, of watch: videos", r_velocity),
    Rule("studio-records", ["#614"], "no step reads or writes studio: records", r_studio),
    Rule("retired-templates", ["#614"],
         "Daily Data, Dry scan and Reach reports archive are gone, and nothing reads or names them", r_retired),
    Rule("plan-records", ["#644"], "the content plan is the calendar's, not plan: records (ADR-848)", r_plan),
    Rule("calendar-writer", ["#644"], "Planning builds the calendar with upsert-content-plan-events",
         r_calendar_writer),
    Rule("calendar-readers", ["#644"], "Recon, Analytics, Channel Audit and the Mix read list-calendar-events",
         r_calendar_readers),
    Rule("planning-proposes", ["#625"],
         "Planning proposes post edits and channel changes, claims no intent and asks nothing in the chat",
         r_planning),
    Rule("post-edit-guard", ["#729", "#625"],
         "a post edit acts on the title guard's and the edit's refusals, names a running Studio test's end, "
         "and no title is a bare version label (ADR-1094, ADR-1097)", r_post_edit),
    Rule("by-hand-only", ["#625", "#571"],
         "the avatar and Studio's thumbnail tests are the owner's: a run names them, never does them (ADR-1090)",
         r_by_hand),
    Rule("channel-change-card", ["#571", "#625"],
         "every channel setting with an API is one propose-channel-change, its open card acted on (ADR-951, ADR-1090)",
         r_channel_card),
    Rule("no-census", ["#591"],
         "no run maps or records posts from a listing; only the owner's links in a release's run (ADR-1099)",
         r_census),
    Rule("no-channel-scan", ["#591", "#590"],
         "a release's posts come from the queue and the owner's links, never from matching the channel's uploads "
         "(the owner's decision of 2026-12-24, ADR-897, ADR-1099)", r_channel_scan),
    Rule("old-posts-links", ["#591", "#590"],
         "a release's run asks for its old posts' links itself, on every platform, and records them before "
         "composing or proposing (the owner's decision of 2026-12-24, ADR-897)", r_old_links),
    Rule("ai-use", ["#734"],
         "each proposed item states metadata.generativeAi; containsSyntheticMedia and DistroKid's Gen AI are derived "
         "(ai-disclosure), never set; a release acts on PUBLICATION_SOUND_FACT_DIFFERS (ADR-1103)",
         r_ai_use),
    Rule("meta-reels", ["#732"],
         "a release's vertical cuts are proposed as Instagram and Facebook Reels in the same set, with their captions",
         r_meta),
    Rule("playlist-owner", ["#726"],
         "Planning alone creates or renames playlists, from the channel's numbers with a reason each; others only place videos",
         r_playlist_owner),
    Rule("playlist-purpose", ["#736", "#726"],
         "Planning states each playlist's purpose as its description on every create and rename (#736)",
         r_playlist_purpose),
    Rule("stats-readers", ["#614"], "Planning, Recon, Analytics and Channel Audit read list-publication-stats",
         r_stats),
    Rule("recon-velocity", ["#614"], "Recon takes its watch: videos' numbers and writes their velocity itself",
         r_recon_velocity),
    Rule("no-public-pages", ["#733"],
         "YouTube is read through its API and subtitles through DataForSEO: no yt-dlp, no public page "
         "(the owner's decision of 2026-12-24)", r_public_pages),
    Rule("genre-reader", ["#590"], "a song's genre is read after the title's bracket, else from its first tag",
         r_genre),
]


def audit(templates: list[Template], issues: set[str] | None = None) -> dict[str, Any]:
    rules = [r for r in RULES if issues is None or set(r.issues) & issues]
    findings = []
    for t in templates:
        for r in rules:
            for f in r.check(t, templates):
                issue = f.pop("issue", r.issues[0])
                if issues is not None and issue not in issues:
                    continue
                findings.append({"rule": r.name, "issue": issue, "template": t.name, **f})
    table = {r.name: {"issues": r.issues, "says": r.says,
                      "findings": sum(f["rule"] == r.name for f in findings)} for r in rules}
    return {"ok": True, "red": bool(findings),
            "templates": [{"name": t.name, "id": t.id, "revision": t.revision_id, "file": t.source}
                          for t in templates],
            "rules": table, "findings": findings}
