#!/usr/bin/env python3
"""The memory contract of the YouTube channel recipes: record kinds, their keys and their fields.

Records are how one recipe hands data to another: a recipe writes records into its own memory, and
the recipes that use them read that memory by the writer's template id. A record written with a
key format or a field the reader does not expect is lost without an error, so every write and every
key a reader builds goes through this file — the one place the format is stated.

Commands (all print JSON on stdout; a refusal exits 2 with {"ok": false, "error": ...}):

  records.py schema [KIND]            the kinds, their keys and fields
  records.py key KIND --field ...     the key alone, for a reader that looks a record up
  records.py check KIND --field ...   validate; print {"key", "data"} without writing
  records.py write KIND --field ...   validate, then upsert through `ai-integration`
  records.py state --data JSON [--publications F]
                                       active, lapsed, released or dropped, for a release record
  records.py match-uploads --title T --audio-seconds N --uploads-file F --publications-file F
                        --release SPEC [--records-file F] [--performer NAME] [--ignore WORD] [--now ISO]
                                       which of the channel's uploads are this release's videos
  records.py consent --data JSON     yes, declined or unanswered: may this release be pitched
  records.py pitch-plan --today D --lead-days N --releases F [--pitched F] [--open-claims F]
                        [--reservation JSON] [--candidate SPEC]
                                       the reservation, its window, and what to offer a release
  records.py validate --key K --data JSON
                                       check a stored record a reader got back
  records.py anchor --date D --time HH:MM --timezone TZ
                                       the release moment, for `write release_anchor --at`
  records.py publications --file F   a saved `list-publications` answer, read as where each post is
  records.py audit-recipe FILE... [--issue N]...
                                       the contract checked against recipes' text (recipe_audit.py);
                                       exits 1 when a rule is broken

What went out is not a record here: it is the publications' (ADR-689). A recipe proposes with
`ai-integration enqueue-publications`, moves with `move-publication-set` and reads with
`list-publications`; the retired `publish` kind is still read back (`validate`) and never written.

`write` needs the run's ids. It takes --spec-template-id and --spec-id (and --spec-task-id when
known); without them it reads the "Process id" and "Spec id" lines of current-task.md in the
working directory, where the platform writes them for every run.

Standard library only: Python 3.11.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Any, Callable

SCHEMA_VERSION = 1

VIDEO_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")
CHANNEL_ID = re.compile(r"^UC[A-Za-z0-9_-]{22}$")
# A top-level comment id, or a reply's "<parent>.<reply>". Neither has a fixed length.
COMMENT_ID = re.compile(r"^[A-Za-z0-9_-]{10,}(\.[A-Za-z0-9_-]{10,})?$")
SLUG = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
# The distributor's album id, as its release page's address carries it; only its shape is checked.
ALBUM_UUID = re.compile(r"^[A-Za-z0-9-]{8,64}$")
# What the distributor's release page says a release is (CONTRACT.md, rule 17). Only `live` makes a
# committed release whose date has passed `released`; every state is a listing, so none is "not out".
# `unknown`: listed (so out), but its state was not read from a status the page showed.
DISTRIBUTOR_STATES = ("live", "scheduled", "in_review", "processing", "needs_fix", "rejected", "taken_down",
                      "unknown")


class Refusal(Exception):
    """A value the contract does not accept. The message names the field and the rule."""


def slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    if not slug:
        raise Refusal(f"cannot make a key from {text!r}: it has no latin letters or digits")
    return slug


# ── field types ────────────────────────────────────────────────────────────────────────────────


def _text(name: str, raw: Any) -> str:
    value = str(raw).strip()
    if not value:
        raise Refusal(f"{name} is empty")
    return value


def _int(lo: int | None = None, hi: int | None = None) -> Callable[[str, Any], int]:
    def parse(name: str, raw: Any) -> int:
        try:
            value = int(str(raw).replace("_", ""))
        except ValueError:
            raise Refusal(f"{name} must be a whole number, got {raw!r}") from None
        if lo is not None and value < lo or hi is not None and value > hi:
            raise Refusal(f"{name} must be within {lo}..{hi}, got {value}")
        return value

    return parse


def _float(lo: float | None = None, hi: float | None = None) -> Callable[[str, Any], float]:
    def parse(name: str, raw: Any) -> float:
        try:
            value = float(raw)
        except ValueError:
            raise Refusal(f"{name} must be a number, got {raw!r}") from None
        if lo is not None and value < lo or hi is not None and value > hi:
            raise Refusal(f"{name} must be within {lo}..{hi}, got {value}")
        return value

    return parse


def _fraction(name: str, raw: Any) -> float:
    # A percentage is refused, not converted: 4.5 could be 4.5 % or a typo, and a reader comparing
    # fractions would take it as 450 %. Studio shows percentages, so the writer divides on purpose.
    return _float(0.0, 1.0)(name, raw)


def _bool(name: str, raw: Any) -> bool:
    if isinstance(raw, bool):
        return raw
    text = str(raw).strip().lower()
    if text in ("true", "yes", "1"):
        return True
    if text in ("false", "no", "0"):
        return False
    raise Refusal(f"{name} must be true or false, got {raw!r}")


def _date(name: str, raw: Any) -> str:
    try:
        return date.fromisoformat(str(raw)).isoformat()
    except ValueError:
        raise Refusal(f"{name} must be a date YYYY-MM-DD, got {raw!r}") from None


def _datetime(name: str, raw: Any) -> str:
    text = str(raw).strip()
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise Refusal(f"{name} must be an ISO date-time, got {raw!r}") from None
    if parsed.tzinfo is None:
        raise Refusal(f"{name} must carry a time zone (e.g. 2026-11-04T12:00:00Z), got {raw!r}")
    return parsed.isoformat()


def _match(pattern: re.Pattern[str], what: str) -> Callable[[str, Any], str]:
    def parse(name: str, raw: Any) -> str:
        value = str(raw).strip()
        if not pattern.match(value):
            raise Refusal(f"{name} must be {what}, got {raw!r}")
        return value

    return parse


def _enum(*allowed: str) -> Callable[[str, Any], str]:
    def parse(name: str, raw: Any) -> str:
        value = str(raw).strip()
        if value not in allowed:
            raise Refusal(f"{name} must be one of {', '.join(allowed)}; got {raw!r}")
        return value

    parse.allowed = allowed  # type: ignore[attr-defined]
    return parse


def _list_of(item: Callable[[str, Any], Any]) -> Callable[[str, Any], list[Any]]:
    def parse(name: str, raw: Any) -> list[Any]:
        if isinstance(raw, list) and len(raw) == 1 and isinstance(raw[0], str) and raw[0].strip().startswith("["):
            raw = raw[0]  # `write … --songs '[…]'`: the repeatable flag hands one JSON list as one item
        if isinstance(raw, str) and raw.strip().startswith("["):
            # A whole list given at once (`update --set songs='[…]'`): it replaces the list.
            try:
                raw = json.loads(raw)
            except json.JSONDecodeError:
                raise Refusal(f"{name}: not a JSON list: {raw!r}") from None
        values = raw if isinstance(raw, list) else [raw]
        if not values:
            raise Refusal(f"{name} is empty")
        return [item(name, v) for v in values]

    parse.repeated = True  # type: ignore[attr-defined]
    return parse


_video = _match(VIDEO_ID, "an 11-character video id")
_channel = _match(CHANNEL_ID, "a channel id starting with UC (24 characters)")
_comment = _match(COMMENT_ID, "a comment id (or parent.reply)")
_slug = _match(SLUG, "a slug of lowercase latin letters, digits and hyphens")
_uuid = _match(re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"), "a uuid")
_hhmm = _match(re.compile(r"^([01]\d|2[0-3]):[0-5]\d$"), "a local time HH:MM")


def _move(name: str, raw: Any) -> dict[str, str]:
    """One move of a release's date: {from, to, at}; given as JSON or as FROM>TO."""
    value = raw
    if isinstance(raw, str):
        text = raw.strip()
        if text.startswith("{"):
            try:
                value = json.loads(text)
            except json.JSONDecodeError:
                raise Refusal(f"{name}: not JSON: {raw!r}") from None
        elif ">" in text:
            a, b = text.split(">", 1)
            value = {"from": a.strip(), "to": b.strip()}
    if not isinstance(value, dict) or set(value) - {"from", "to", "at"} or not {"from", "to"} <= set(value):
        raise Refusal(f"{name}: a move is {{from, to, at}} or FROM>TO, got {raw!r}")
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    return {"from": _date(name, value["from"]), "to": _date(name, value["to"]),
            "at": _datetime(name, value.get("at") or now)}


def _song(name: str, raw: Any) -> dict[str, Any]:
    """One song of a mix, in play order: {release, title, duration, video_id}; JSON or a dict."""
    value = raw
    if isinstance(raw, str):
        try:
            value = json.loads(raw)
        except json.JSONDecodeError:
            raise Refusal(f"{name}: a song is JSON {{release, title, duration, video_id}}, got {raw!r}") from None
    if not isinstance(value, dict) or set(value) != {"release", "title", "duration", "video_id"}:
        raise Refusal(f"{name}: a song is exactly {{release, title, duration, video_id}}, got {raw!r}")
    return {"release": _uuid(name, value["release"]), "title": _text(name, value["title"]),
            "duration": _float(1, 3600)(name, value["duration"]), "video_id": _video(name, value["video_id"])}


def _zone(name: str, value: Any) -> str:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
    text = str(value).strip()
    try:
        ZoneInfo(text)
    except (ZoneInfoNotFoundError, ValueError):
        raise Refusal(f"{name} must be an IANA time zone such as America/New_York, got {value!r}") from None
    if "/" not in text:
        raise Refusal(f"{name} must name a region, such as America/New_York, not {text!r}")
    return text

FORMAT = _enum("long", "short", "live", "post")


# ── kinds ──────────────────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Field:
    parse: Callable[[str, Any], Any]
    required: bool
    doc: str
    # A field that only forms the key and is not stored: `release_anchor` stores one field alone.
    stored: bool = True


@dataclass(frozen=True)
class Kind:
    name: str
    key_doc: str
    writer: str
    readers: str
    doc: str
    fields: dict[str, Field]
    make_key: Callable[[dict[str, Any]], str]
    checks: tuple[Callable[[dict[str, Any]], None], ...] = field(default=())
    # Why no recipe writes this kind any more. A stored one still validates, for a run that reads its
    # own history (the census may build its proposals from it, ADR-814); nothing writes it again.
    retired: str | None = None
    # The platform reads the release anchor as an object of exactly one field (ADR-692), so that kind
    # carries no "v": a second field would make the row unreadable and hold every item of the release.
    versioned: bool = True
    # For a kind whose key fields are not stored: the key fields a stored record's key gives back.
    from_key: Callable[[str], dict[str, Any]] | None = None


def req(parse: Callable[[str, Any], Any], doc: str) -> Field:
    return Field(parse, True, doc)


def opt(parse: Callable[[str, Any], Any], doc: str) -> Field:
    return Field(parse, False, doc)


def _studio_available(data: dict[str, Any]) -> None:
    # "No data" is a record, not a missing record: the reader must tell "not exported yet" from
    # "the export failed today", and a missing key says neither.
    # ctr may be absent while impressions are there: the Reporting API's CTR scale is settled from a
    # real file (youtube-data reporting.py), and until then a CTR would be wrong a hundredfold.
    measured = [f for f in ("impressions", "ctr") if f in data]
    if data["available"] and "impressions" not in data:
        raise Refusal("available=true needs impressions (ctr may be left out while its scale is unsettled)")
    if not data["available"] and measured:
        raise Refusal(f"available=false must not carry {', '.join(measured)}")


def _replied_reply_has_text(data: dict[str, Any]) -> None:
    if data["action"] == "reply" and "reply_id" not in data:
        raise Refusal("action=reply needs reply_id — the id YouTube gave the reply")


def _pitch_text(name: str, raw: Any) -> str:
    text = _text(name, raw)
    if len(text) > 500:
        raise Refusal(f"{name} is {len(text)} characters; Spotify takes at most 500")
    return text


def _pitch_needs_consent(data: dict[str, Any]) -> None:
    if "pitch" in data and not data["pitch_ok"]:
        raise Refusal("pitch is set but pitch_ok is false: a release the owner did not allow carries no pitch")
    if data["pitch_ok"] and "pitch_ok_at" not in data:
        raise Refusal("pitch_ok true needs pitch_ok_at: when the owner said Yes")
    if not data["pitch_ok"] and "pitch_ok_at" in data:
        raise Refusal("pitch_ok_at is set but pitch_ok is false: unset it when the consent goes")
    if data["pitch_ok"] and "pitch_declined_at" in data:
        raise Refusal("pitch_declined_at is set but pitch_ok is true: unset it when the owner says Yes")


KINDS: dict[str, Kind] = {}


def kind(k: Kind) -> None:
    KINDS[k.name] = k


kind(Kind(
    name="profile",
    key_doc="profile:channel",
    writer="Onboarding",
    readers="every recipe",
    doc="Who the channel is. Identity tokens are the words demand data never replaces "
        "(an artist, a series, a show); links and handles live in config credentials, not here.",
    fields={
        "channel_id": req(_channel, "the channel id"),
        "title": req(_text, "the channel's name"),
        "language": req(_match(re.compile(r"^[a-z]{2}(-[A-Z]{2})?$"), "a language code like en or pt-BR"),
                        "the language of its videos"),
        "country": opt(_match(re.compile(r"^[A-Z]{2}$"), "a two-letter country code"), "its main audience's country"),
        # One home for the audience's clock: publish hours and every schedule's local hour come from
        # here, not from a zone written into a step (CONTRACT.md, rule 16).
        "timezone": req(_zone, "the main audience's IANA time zone, e.g. America/New_York"),
        "niche": req(_text, "what the channel is about, in a few words"),
        "channel_type": req(_text, "one of the types in youtube-strategy's references (e.g. music-artist)"),
        "identity_token": opt(_list_of(_text), "a name every title keeps as it is; repeat the flag"),
        "audience": opt(_text, "who watches, in one sentence"),
        "voice": opt(_text, "how the channel speaks, in one sentence"),
    },
    make_key=lambda d: "profile:channel",
))

kind(Kind(
    name="seed",
    key_doc="seed:<slug(term)>",
    writer="Onboarding (initial set), Recon (weekly additions)",
    readers="Recon, Planning, the creation recipes",
    doc="A keyword the channel targets, with the demand measured for it. kd_web is DataForSEO's "
        "web keyword difficulty, 0-100, as it comes; there is no YouTube keyword difficulty, so "
        "yt_competition is ours, from the YouTube results (youtube-demand). The same term can sit in "
        "Onboarding's and in Recon's memory: a reader takes the record with the later as_of. "
        "yt_interest compares only within one measurement's anchored set (youtube-demand), so a "
        "ranking across terms reads them from one run's measurement, not from records of different "
        "runs.",
    fields={
        "term": req(_text, "the keyword as searched"),
        "source": req(_text, "where it came from: dataforseo, trends, competitor, owner"),
        "as_of": req(_date, "the day the numbers were read"),
        "volume": opt(_int(0), "Google monthly search volume (web, not YouTube)"),
        "cpc": opt(_float(0), "cost per click, USD"),
        "kd_web": opt(_int(0, 100), "DataForSEO keyword difficulty, 0-100"),
        "yt_interest": opt(_int(0, 100), "Google Trends YouTube-search interest, an index 0-100, not a "
                                          "count; comparable only with terms of the same Trends request"),
        "yt_competition": opt(_float(0, 1), "competition in YouTube results, 0..1 (youtube-demand formula)"),
        "intent": opt(_enum("informational", "navigational", "commercial", "transactional"), "search intent"),
        # A change of niche keeps the old keywords as history instead of deleting or mixing them:
        # readers take the seeds of the profile's niche now (CONTRACT.md, rule 12).
        "niche": req(_text, "profile:channel's niche when the seed was written"),
    },
    make_key=lambda d: f"seed:{slugify(d['term'])}",
))

kind(Kind(
    name="watch",
    key_doc="watch:<videoId>",
    writer="Recon",
    readers="Daily data, Analytics, Planning",
    doc="A competitor video worth following.",
    fields={
        "video_id": req(_video, "the video"),
        "channel_id": req(_channel, "its channel"),
        "source": req(_text, "how it was found: search, trends, competitor-list"),
        "published_at": opt(_datetime, "when it was published"),
        "views": opt(_int(0), "views when it was added"),
        "views_per_day": opt(_float(0), "views divided by days since publication, when added"),
        "score": opt(_float(0), "the candidate score of youtube-metrics, when added"),
        "reason": opt(_text, "why it is followed, one sentence"),
    },
    make_key=lambda d: f"watch:{d['video_id']}",
))

kind(Kind(
    name="velocity",
    key_doc="velocity:<videoId>",
    writer="Daily data",
    readers="Recon, Analytics, Planning",
    doc="Growth of a video, from the latest snapshot. Overwritten daily: as_of tells a fresh value "
        "from a stale one.",
    fields={
        "video_id": req(_video, "the video"),
        "as_of": req(_date, "the snapshot's day"),
        "views_per_day": req(_float(0), "views gained per day between the last two snapshots"),
        "anomaly": req(_enum("none", "spike", "drop"), "the anomaly flag of youtube-metrics"),
        "source": req(_text, "data-api; views-per-age when only one snapshot exists (a lifetime average, "
                             "not a measured rate)"),
    },
    make_key=lambda d: f"velocity:{d['video_id']}",
))

kind(Kind(
    name="studio",
    key_doc="studio:<videoId>",
    writer="Daily data",
    readers="Analytics, Planning",
    doc="Impressions and impression click-through rate of an own video. ctr is a fraction "
        "(0.045 for 4.5 %); available=false records a day without data.",
    fields={
        "video_id": req(_video, "the video"),
        "as_of": req(_date, "the day the numbers describe"),
        "available": req(_bool, "false when the export gave nothing for this video"),
        "impressions": opt(_int(0), "thumbnail impressions"),
        "ctr": opt(_fraction, "impression click-through rate, a fraction 0..1; absent with "
                              "available=true when the Reporting file's scale is not settled yet"),
        "source": req(_enum("reporting-api", "studio-export"), "where the numbers came from"),
    },
    make_key=lambda d: f"studio:{d['video_id']}",
    checks=(_studio_available,),
))

IDEA_STATUS = _enum("new", "shortlisted", "planned", "rejected", "published")
PRODUCTION = _enum("new", "version", "compilation", "clip", "cover", "other")

kind(Kind(
    name="idea",
    key_doc="idea:<slug(title)>",
    writer="Recon",
    readers="Planning, Analytics, the creation recipes",
    doc="A video idea grounded in a keyword. Recon alone moves its status, from Planning's plan, the "
        "creation recipes' take records and the publications whose source names the idea "
        "(`list-publications`, read through `records.py publications`): forward only, except that an idea "
        "whose only plans "
        "and takes were dropped (and that was never published) goes back to shortlisted. Planning and "
        "the creation recipes write their own records rather than editing this one (one writer per "
        "record).",
    fields={
        "title": req(_text, "the working title"),
        "keyword": req(_text, "the seed keyword it targets"),
        "hook": req(_text, "the first seconds, one sentence"),
        "thumbnail": req(_text, "the thumbnail concept, one sentence"),
        "format": req(FORMAT, "long, short, live or post"),
        "status": req(IDEA_STATUS, "new, shortlisted, planned, rejected, published"),
        "source": req(_text, "what grounded it: watch:<id>, trend, seed:<slug>, owner, community"),
        "score": opt(_float(0, 100), "0-100, from youtube-strategy's score_idea.py"),
        "note": opt(_text, "anything the next reader needs"),
        # What kind of work the idea is, so each creation recipe offers only what it can make; the
        # values are the same for every channel type, and channel-types.md says what each means there.
        "production": opt(PRODUCTION, "new, version, compilation, clip, cover or other"),
    },
    make_key=lambda d: f"idea:{slugify(d['title'])}",
))

kind(Kind(
    name="take",
    key_doc="take:<slug(idea)>",
    writer="the creation recipes",
    readers="Recon, Planning, Analytics, the creation recipes",
    doc="An idea a creation recipe took into work. Keyed by the idea, so one idea is taken once: Recon "
        "moves the idea to planned while the take is in-work, Planning plans nothing else for it, and "
        "the creation recipes stop offering it. The taker moves it to published, with the video's id, "
        "only once `list-publications` shows a publication of the work out (never because it proposed "
        "one: the owner approves, the worker acts), or to dropped when the work is abandoned, which "
        "gives the idea back. The publications are the account of what went out (ADR-689).",
    fields={
        "idea": req(_slug, "the idea's slug, without the idea: prefix"),
        "status": req(_enum("in-work", "published", "dropped"), "where the work stands"),
        "taken_at": req(_datetime, "when it was taken"),
        "source": req(_text, "the recipe that took it"),
        "title": opt(_text, "the working title of what is being made"),
        "plan": opt(_match(re.compile(r"^plan:\d{4}-\d{2}-\d{2}:[a-z0-9-]+$"), "a plan key"),
                    "the plan slot it fills, as its full key, when it came from one"),
        "video_id": opt(_video, "the video it became, with status published: its publication's platform id"),
        "note": opt(_text, "why it was dropped, or anything the next reader needs"),
    },
    make_key=lambda d: f"take:{d['idea']}",
))

kind(Kind(
    name="release",
    key_doc="release:<Spec id>",
    writer="a creation recipe with its own cadence (Create Music Release)",
    readers="Planning, Recon, Analytics, Pitch a Song on Spotify, the creation recipes",
    doc="One release a creation recipe with its own cadence is making, keyed by its instance, so the "
        "date is a field and can move. held = date chosen, nothing proposed or submitted; committed = "
        "the first proposal of the release's set (`enqueue-publications`: once the owner approves it, "
        "the worker acts with no run in between) or the distributor submit is about to happen or "
        "happened; dropped = the owner stopped it. Released and lapsed are not stored: see `records.py "
        "state`. Whether it may be pitched: `records.py consent`. The release moment the publishing "
        "queue checks is its own row, `release_anchor` (CONTRACT.md, rule 17).",
    fields={
        "spec": req(_uuid, "the release's instance (Spec id); the key is release:<spec>"),
        "date": req(_date, "the release day, in profile:channel's timezone"),
        "time": req(_hhmm, "the release hour, local HH:MM in profile:channel's timezone"),
        "title": req(_text, "the song's title (not the YouTube title)"),
        "pitch_ok": req(_bool, "true when the owner allows this release to be pitched to Spotify editorial"),
        "pitch_ok_at": opt(_datetime, "when the owner said Yes; set together with pitch_ok true"),
        "pitch_declined_at": opt(_datetime, "when the owner said No to a pitch; set with pitch_ok false"),
        "pitch": opt(_pitch_text, "the owner-approved Spotify pitch description, at most 500 characters"),
        "store_release": opt(_enum("local", "worldwide"),
                             "the distributor's release-time choice: midnight local in each market, or one "
                             "moment worldwide; written at the submit"),
        "status": req(_enum("held", "committed", "dropped"), "held, committed or dropped"),
        "held_at": req(_datetime, "when the date was first chosen"),
        "source": req(_text, "the recipe that makes it"),
        "idea": opt(_slug, "the idea made, without the idea: prefix; none for an own topic"),
        "submitted_at": opt(_datetime, "when it went to the distributor"),
        "video_id": opt(_video, "the main video once out: the platform id of its YouTube destination's "
                                "full-16x9 publication, copied from `list-publications`, never from a "
                                "proposal"),
        "moves": opt(_list_of(_move), "every change of date: {from, to, at} or FROM>TO; repeat the flag"),
        "note": opt(_text, "why it was dropped, or anything the next reader needs"),
        "distributor_state": opt(_enum(*DISTRIBUTOR_STATES),
                                 "what the distributor's release page showed when it was last read"),
        "albumuuid": opt(_match(ALBUM_UUID, "the distributor's album id"),
                         "the distributor's album id, from its release page's address"),
    },
    make_key=lambda d: f"release:{d['spec']}",
    checks=(_pitch_needs_consent,),
))

ALBUM_ID = re.compile(r"^[A-Za-z0-9]{22}$")


def _pitched_names_its_release(data: dict[str, Any]) -> None:
    if "spec" not in data and "release_day" not in data:
        raise Refusal("a pitched record without spec needs release_day: the day Spotify shows")


kind(Kind(
    name="pitched",
    key_doc="pitched:<Spotify album id>",
    writer="Pitch a Song on Spotify",
    readers="Pitch a Song on Spotify, Create Music Release, Analytics",
    doc="A release pitched to Spotify editorial, keyed by its Spotify album id: once per album. spec "
        "names our release when it is one (absent for a song the owner pitched by hand outside the "
        "recipes). unknown = submitted and Spotify did not show whether it went through; it counts as a "
        "pitch (`records.py pitch-plan`).",
    fields={
        "album_id": req(_match(ALBUM_ID, "a Spotify album id (22 letters and digits)"),
                        "the Spotify album id; the key is pitched:<album_id>"),
        "spec": opt(_uuid, "our release's instance (Spec id), when the album is one of ours"),
        "title": req(_text, "the song's title"),
        "status": req(_enum("pitched", "unknown"), "pitched, or unknown when the outcome was not shown"),
        "pitch_day": req(_date, "the day of the pitch in profile:channel's timezone; for a pitch found "
                                "later, the day it was first observed"),
        "release_day": opt(_date, "the release day Spotify shows; used only when spec is absent"),
        "source": req(_text, "the recipe that pitched it, or owner for a pitch made by hand"),
    },
    make_key=lambda d: f"pitched:{d['album_id']}",
    checks=(_pitched_names_its_release,),
))

kind(Kind(
    name="pitch_reservation",
    key_doc="pitch_reservation:channel",
    writer="Create Music Release",
    readers="Pitch a Song on Spotify, Create Music Release",
    doc="The one release waiting for a pitch (one per project). Taken with a single conditional write "
        "and no retry: write --if-absent, or --if-updated-at the updatedAt read when it is free. Free or "
        "live is computed, never stored (`records.py pitch-plan`).",
    fields={
        "spec": req(_uuid, "the reserved release's instance (Spec id)"),
        "reserved_at": req(_datetime, "when it was reserved"),
    },
    make_key=lambda d: "pitch_reservation:channel",
))

kind(Kind(
    name="release_anchor",
    key_doc="release_anchor:<Spec id>",
    writer="Create Music Release, in the same step as every write of the release's date or time",
    readers="the platform's publishing queue (its drift guard, ADR-692), Create Music Release",
    doc="The release moment as one instant with its offset: `release`'s date and time in "
        "profile:channel's timezone (`records.py anchor`). The one memory row the platform reads: every "
        "proposal and move of the set release:<Spec id> names it as --anchor-at, and the worker holds "
        "the set's items when the set's copy and this row differ. Stored as one field with no \"v\", "
        "because the platform reads one field; written whole with `write release_anchor`, never `update`.",
    fields={
        "spec": Field(_uuid, True, "the release's instance (Spec id); the key is release_anchor:<spec>",
                      stored=False),
        "at": req(_datetime, "the release moment, an ISO instant with its offset (records.py anchor)"),
    },
    make_key=lambda d: f"release_anchor:{d['spec']}",
    versioned=False,
    from_key=lambda key: {"spec": key.split(":", 1)[1]},
))

kind(Kind(
    name="plan",
    key_doc="plan:<YYYY-MM-DD>:<slot>",
    writer="Planning",
    readers="the creation recipes, Analytics, Recon",
    doc="A slot in the calendar. Several per day are allowed: the slot names it (main, short-1). "
        "Planning sets published itself when a publication out names the slot in its source's plan "
        "(`list-publications`, read through `records.py publications`).",
    fields={
        "date": req(_date, "the day of release"),
        "slot": req(_slug, "the slot of that day: main, short-1, live"),
        "time": req(_hhmm, "the publish hour, local HH:MM in profile:channel's timezone"),
        "title": req(_text, "the planned title"),
        "format": req(FORMAT, "long, short, live or post"),
        "status": req(_enum("planned", "in-progress", "published", "dropped"),
                      "where it stands; in-progress is reserved (no recipe of the set writes it). A "
                      "slot whose date passed with no publication out is reported as missed by date (an "
                      "observation, not stored); dropped only by the owner; a later publication out "
                      "moves it to published"),
        "idea": opt(_slug, "the idea's slug, when it comes from one"),
        "source": req(_text, "planning"),
    },
    make_key=lambda d: f"plan:{d['date']}:{d['slot']}",
))

kind(Kind(
    name="publish",
    key_doc="publish:<videoId>",
    writer="none: retired with the publishing queue (ADR-689); Create Music Release and its Mix wrote it "
           "before",
    readers="none that decides anything; a census run may build its proposals from its own (ADR-814)",
    doc="RETIRED. A video the creation recipes uploaded themselves, with what it came from. The "
        "publications are now the one record of what went out (`list-publications`, read through "
        "`records.py publications`); the old records stay as they are and are never written again.",
    fields={
        "video_id": req(_video, "the published video"),
        "published_at": req(_datetime, "when"),
        "format": req(FORMAT, "long, short, live or post"),
        "title": req(_text, "the title it went out with"),
        "plan": opt(_match(re.compile(r"^plan:\d{4}-\d{2}-\d{2}:[a-z0-9-]+$"), "a plan key"),
                    "the plan slot, as its full key plan:<date>:<slot>"),
        "idea": opt(_slug, "the idea's slug, without the idea: prefix"),
        "release": opt(_uuid, "the release (its Spec id) this video belongs to, when one does"),
        "source": req(_text, "the recipe that published it"),
    },
    make_key=lambda d: f"publish:{d['video_id']}",
    retired="the publications are the one record of what went out (ADR-689): a recipe proposes with "
            "`ai-integration enqueue-publications`, and a video already out is recorded with "
            "`ai-integration record-publication`",
))

def _mix_is_whole(data: dict[str, Any]) -> None:
    songs = data.get("songs") or []
    if len(songs) < 2:
        raise Refusal("a mix has at least two songs")
    releases = [s["release"] for s in songs]
    if len(set(releases)) != len(releases):
        raise Refusal("a song appears twice in the mix")


kind(Kind(
    name="mix",
    key_doc="mix:<Spec id>",
    writer="Create Music Release Mix",
    readers="Create Music Release Mix",
    doc="One mix video, keyed by its instance: the songs in play order (each a release's Spec id, its "
        "16:9 video and length), the theme and where it stands. listed = the songs proposed; approved = "
        "the owner approved them; assembled = the file exists as an artifact of the assembling run; "
        "dropped = abandoned. Whether the mix is proposed, approved or out is its set mix:<Spec id> in "
        "the publishing queue (`list-publications`), never this record's (ADR-689). Earlier mixes' songs "
        "are what the next mix's overlap check reads.",
    fields={
        "spec": req(_uuid, "the mix's instance (Spec id); the key is mix:<spec>"),
        "theme": req(_text, "what holds the songs together, as the owner approved it"),
        "status": req(_enum("listed", "approved", "assembled", "dropped"), "where it stands"),
        "songs": req(_list_of(_song), "the songs in play order: {release, title, duration, video_id}; "
                                      "repeat the flag, or set the whole list as JSON"),
        "listed_at": req(_datetime, "when the songs were first proposed"),
        "source": req(_text, "Create Music Release Mix"),
        "idea": opt(_slug, "the idea made, without the idea: prefix"),
        "plan": opt(_match(re.compile(r"^plan:\d{4}-\d{2}-\d{2}:[a-z0-9-]+$"), "a plan key"),
                    "the plan slot it fills, as its full key"),
        "duration": opt(_float(1, 43200), "the assembled mix's length in seconds"),
        "note": opt(_text, "why it was dropped, or anything the next reader needs"),
    },
    make_key=lambda d: f"mix:{d['spec']}",
    checks=(_mix_is_whole,),
))

kind(Kind(
    name="replied",
    key_doc="replied:<commentId>:<action>",
    writer="Community",
    readers="Community",
    doc="An action the channel took on a comment, so a later run does not take it twice. One record "
        "per action: a comment answered and then pinned has two, and neither overwrites the other.",
    fields={
        "comment_id": req(_comment, "the comment acted on"),
        "video_id": req(_video, "its video"),
        "action": req(_enum("reply", "pin", "heart", "hide", "report"), "what was done"),
        "at": req(_datetime, "when"),
        "reply_id": opt(_comment, "the reply's own id, for action=reply"),
        "source": req(_text, "community"),
    },
    make_key=lambda d: f"replied:{d['comment_id']}:{d['action']}",
    checks=(_replied_reply_has_text,),
))


# ── validation ─────────────────────────────────────────────────────────────────────────────────


def key_only(kind_name: str, raw: dict[str, Any]) -> str:
    """The key from just the fields that form it — what a reader has before it reads the record."""
    if kind_name not in KINDS:
        raise Refusal(f"unknown kind {kind_name!r}; known: {', '.join(KINDS)}")
    k = KINDS[kind_name]
    if k.retired:
        raise Refusal(f"{kind_name} is retired: {k.retired}")
    data = {n: k.fields[n].parse(n, v) for n, v in raw.items() if n in k.fields}
    try:
        return k.make_key(data)
    except KeyError as e:
        raise Refusal(f"the key of {kind_name} ({k.key_doc}) needs --{e.args[0].replace('_', '-')}") from None


def build(kind_name: str, raw: dict[str, Any], *, reading: bool = False) -> tuple[str, dict[str, Any]]:
    """Validate raw fields of a kind; return its key and the data to store.

    A retired kind is built only to check a record read back (`reading`): nothing writes it again.
    """
    if kind_name not in KINDS:
        raise Refusal(f"unknown kind {kind_name!r}; known: {', '.join(KINDS)}")
    k = KINDS[kind_name]
    if k.retired and not reading:
        raise Refusal(f"{kind_name} is retired: {k.retired}")
    unknown = sorted(set(raw) - set(k.fields))
    if unknown:
        raise Refusal(f"{kind_name} has no field {', '.join(unknown)}")
    parsed: dict[str, Any] = {}
    for name, spec in k.fields.items():
        if name not in raw or raw[name] is None:
            if spec.required:
                raise Refusal(f"{kind_name} needs {name}: {spec.doc}")
            continue
        parsed[name] = spec.parse(name, raw[name])
    for check in k.checks:
        check(parsed)
    data = {name: value for name, value in parsed.items() if k.fields[name].stored}
    if k.versioned:
        data["v"] = SCHEMA_VERSION
    return k.make_key(parsed), data


_V, _C, _S = r"[A-Za-z0-9_-]{11}", r"[A-Za-z0-9_-]{10,}(\.[A-Za-z0-9_-]{10,})?", r"[a-z0-9]+(-[a-z0-9]+)*"
# The shape of each kind's key. A key under a kind's prefix that does not have this shape is not a
# record of this contract at all — another recipe's own state that happens to share the prefix
# (Create Music Release keeps publish:distrokid:<song>) — so it is foreign: skipped and counted,
# never a reason to stop.
KEY_SHAPES = {
    "profile": re.compile(r"^profile:channel$"),
    "seed": re.compile(rf"^seed:{_S}$"),
    "watch": re.compile(rf"^watch:{_V}$"),
    "velocity": re.compile(rf"^velocity:{_V}$"),
    "studio": re.compile(rf"^studio:{_V}$"),
    "idea": re.compile(rf"^idea:{_S}$"),
    "plan": re.compile(rf"^plan:\d{{4}}-\d{{2}}-\d{{2}}:{_S}$"),
    "publish": re.compile(rf"^publish:{_V}$"),
    "take": re.compile(rf"^take:{_S}$"),
    "release": re.compile(r"^release:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"),
    "mix": re.compile(r"^mix:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"),
    "pitched": re.compile(r"^pitched:[A-Za-z0-9]{22}$"),
    "pitch_reservation": re.compile(r"^pitch_reservation:channel$"),
    "release_anchor": re.compile(r"^release_anchor:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"),
    "replied": re.compile(rf"^replied:{_C}:(reply|pin|heart|hide|report)$"),
}


class Foreign(Refusal):
    """A key that only shares a kind's prefix; the reader skips it."""


def validate_stored(key: str, data: dict[str, Any]) -> str:
    """Check a record read back from memory; return its kind."""
    kind_name = key.split(":", 1)[0]
    shape = KEY_SHAPES.get(kind_name)
    if shape is None or not shape.match(key):
        raise Foreign(f"{key!r} is not a {kind_name} record of this contract "
                      f"({KINDS[kind_name].key_doc if kind_name in KINDS else 'unknown kind'}): skip it and count it")
    k = KINDS[kind_name]
    if not k.versioned:
        # Its fields alone, as the platform reads them: a "v" beside them is not this kind's row.
        stored = {name for name, f in k.fields.items() if f.stored}
        if set(data) - stored:
            raise Refusal(f"{key} carries {', '.join(sorted(set(data) - stored))}: a {kind_name} row holds "
                          f"{', '.join(sorted(stored))} alone, as the platform reads it; write it again with "
                          f"`write {kind_name}`")
        fields = {**data, **(k.from_key(key) if k.from_key else {})}
    else:
        if data.get("v") != SCHEMA_VERSION:
            raise Refusal(f"{key} has schema version {data.get('v')!r}; this file reads {SCHEMA_VERSION}")
        fields = {name: v for name, v in data.items() if name != "v"}
    rebuilt_key, _ = build(kind_name, fields, reading=True)
    if rebuilt_key != key:
        raise Refusal(f"stored under {key!r} but its fields make {rebuilt_key!r}")
    return kind_name


def schema(kind_name: str | None = None) -> dict[str, Any]:
    names = [kind_name] if kind_name else list(KINDS)
    out: dict[str, Any] = {"schema_version": SCHEMA_VERSION, "kinds": {}}
    for name in names:
        if name not in KINDS:
            raise Refusal(f"unknown kind {name!r}; known: {', '.join(KINDS)}")
        k = KINDS[name]
        out["kinds"][name] = {
            "key": k.key_doc,
            "writer": k.writer,
            "readers": k.readers,
            "doc": k.doc,
            **({"retired": k.retired} if k.retired else {}),
            **({"versioned": False} if not k.versioned else {}),
            "fields": {
                f: {"required": s.required, "doc": s.doc, **({"stored": False} if not s.stored else {}),
                    **({"one_of": list(s.parse.allowed)} if hasattr(s.parse, "allowed") else {}),
                    **({"repeatable": True} if hasattr(s.parse, "repeated") else {})}
                for f, s in k.fields.items()
            },
        }
    return out


# ── writing ────────────────────────────────────────────────────────────────────────────────────

ID_LINES = {
    "spec_template_id": re.compile(r"^Process id.*?`([0-9a-f-]{36})`", re.M),
    "spec_id": re.compile(r"^Spec id.*?`([0-9a-f-]{36})`", re.M),
}
PROJECT_LINE = re.compile(r"^Project id.*?`([0-9a-f-]{36})`", re.M)


class Conflict(Refusal):
    """A conditional write lost: the record exists already, or changed since it was read."""

    def __init__(self, message: str, current: Any = None):
        super().__init__(message)
        self.current = current


def run_ids(args: argparse.Namespace, task_file: str = "current-task.md") -> dict[str, str]:
    ids = {"spec_template_id": args.spec_template_id, "spec_id": args.spec_id}
    if all(ids.values()):
        return ids  # type: ignore[return-value]
    try:
        with open(task_file, encoding="utf-8") as fh:
            text = fh.read()
    except OSError:
        text = ""
    for name, pattern in ID_LINES.items():
        if not ids[name]:
            m = pattern.search(text)
            ids[name] = m.group(1) if m else None
    missing = [f"--{n.replace('_', '-')}" for n, v in ids.items() if not v]
    if missing:
        raise Refusal(f"write needs {' and '.join(missing)} (or the lines in {task_file})")
    return ids  # type: ignore[return-value]


def _platform_error(stdout: str) -> dict[str, Any]:
    try:
        doc = json.loads(stdout)
    except json.JSONDecodeError:
        return {}
    err = doc.get("error") if isinstance(doc, dict) else None
    return err if isinstance(err, dict) else {}


def upsert(key: str, data: dict[str, Any], ids: dict[str, str], spec_task_id: str | None,
           if_absent: bool = False, if_updated_at: str | None = None) -> dict[str, Any]:
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False)
        path = fh.name
    try:
        cmd = [
            os.environ.get("AI_INTEGRATION_BIN", "ai-integration"), "upsert-template-record",
            "--spec-template-id", ids["spec_template_id"],
            "--spec-id", ids["spec_id"],
            "--key", key,
            "--data-file", path,
        ]
        if spec_task_id:
            cmd += ["--spec-task-id", spec_task_id]
        # The condition is the platform's, in one statement: a read here and a write later could
        # not stop two steps of one release from overwriting each other.
        if if_absent:
            cmd += ["--if-absent"]
        if if_updated_at:
            cmd += ["--if-updated-at", if_updated_at]
        proc = subprocess.run(cmd, capture_output=True, text=True)
    finally:
        os.unlink(path)
    if proc.returncode != 0:
        err = _platform_error(proc.stdout)
        if err.get("type") == "ConflictError":
            # The platform answers a lost condition with exit 2 and the current record (or null) in
            # `data` (ADR-373); exit 2 alone would not tell it from a refusal.
            try:
                current = json.loads(proc.stdout).get("data")
            except (json.JSONDecodeError, AttributeError):
                current = None
            raise Conflict(f"{key}: {err.get('message') or 'the condition of the write was not met'}", current)
        raise Refusal(f"ai-integration refused the write (exit {proc.returncode}): "
                      f"{(proc.stdout or proc.stderr).strip()[:500]}")
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError:
        return {"raw": proc.stdout.strip()[:500]}


def get_record(key: str, ids: dict[str, str], project_id: str) -> dict[str, Any] | None:
    """The stored record as the platform returns it ({key, data, updatedAt, …}), or None."""
    cmd = [os.environ.get("AI_INTEGRATION_BIN", "ai-integration"), "get-template-record",
           "--spec-template-id", ids["spec_template_id"], "--project-id", project_id, "--key", key]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise Refusal(f"ai-integration refused the read (exit {proc.returncode}): "
                      f"{(proc.stdout or proc.stderr).strip()[:500]}")
    try:
        doc = json.loads(proc.stdout)
    except json.JSONDecodeError:
        raise Refusal(f"ai-integration answered something that is not JSON: {proc.stdout[:200]}") from None
    rec = doc.get("data") if isinstance(doc, dict) and "data" in doc else doc
    return rec if isinstance(rec, dict) and rec else None


def update(key: str, sets: list[str], appends: list[str], ids: dict[str, str], project_id: str,
           spec_task_id: str | None, unsets: list[str] | None = None) -> dict[str, Any]:
    """Read, merge, write only if nobody changed it meanwhile; one retry, then refuse."""
    kind_name = key.split(":", 1)[0]
    if kind_name not in KINDS:
        raise Refusal(f"unknown kind {kind_name!r}")
    if KINDS[kind_name].retired:
        raise Refusal(f"{kind_name} is retired: {KINDS[kind_name].retired}")
    if not KINDS[kind_name].versioned:
        raise Refusal(f"{kind_name} is written whole with `write {kind_name}`, never merged with update")
    for attempt in (1, 2):
        rec = get_record(key, ids, project_id)
        if rec is None:
            raise Refusal(f"{key} does not exist: write it first")
        data = {k: v for k, v in (rec.get("data") or {}).items() if k != "v"}
        for item in sets:
            field, sep, value = item.partition("=")
            if not sep:
                raise Refusal(f"--set takes field=value, got {item!r}")
            data[field.strip()] = value
        for field in unsets or []:
            if KINDS[kind_name].fields.get(field.strip(), Field(_text, False, "")).required:
                raise Refusal(f"{field} is required in {kind_name}: it can be changed, not unset")
            data.pop(field.strip(), None)
        for item in appends:
            field, sep, value = item.partition("=")
            if not sep:
                raise Refusal(f"--append takes field=value, got {item!r}")
            current = data.get(field.strip()) or []
            data[field.strip()] = [*current, value] if isinstance(current, list) else [current, value]
        new_key, built = build(kind_name, data)
        if new_key != key:
            raise Refusal(f"the change moves the record to {new_key!r}; a key field cannot change")
        try:
            written = upsert(key, built, ids, spec_task_id, if_updated_at=str(rec.get("updatedAt") or ""))
            return {"ok": True, "key": key, "data": built, "written": written, "attempts": attempt}
        except Conflict:
            if attempt == 2:
                raise
    raise Refusal("unreachable")


# ── the publications, as a reader sees them ──────────────────────────────────────────────────────
#
# What went out is the publishing queue's (ADR-689): a run reads it with `ai-integration
# list-publications`, which answers its own instance's sets and those of the recipes it declares. This
# is the one reading of that answer, so every reader takes "out" to mean the same thing.

SET_KEY = re.compile(r"^(release|mix):([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$"
                     r"|^(refresh):([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}):([1-9][0-9]*)$")
# The format a role is, for an item whose source names none. The census gives a second old post of one
# role `<role>-2` (ADR-814), which keeps its role's format.
ROLE_FORMATS = {"full-16x9": "long", "mix-long": "long", "short-9x16": "short", "preview-9x16": "short",
                "story-a": "short", "story-b": "short"}
STATE_OUT = {"proposed": "queued", "changes_requested": "queued", "approved": "queued",
             "acting": "in_flight", "settling": "in_flight", "handed_off": "scheduled",
             "rejected": "closed", "cancelled": "closed"}
# Every hold the queue knows (its NEEDS_OWNER_REASONS), read as where the post is. `by_ref`: the
# platform holds it exactly when the item carries a platform id — scheduled or out, which the step's own
# channel read tells apart — and otherwise nothing of it is there yet. A reason not listed here is read
# as `unknown`, never as not out.
NEEDS_OWNER_OUT = {
    "outcome_unknown": "unknown",
    "published_early": "public",  # a re-time read back public (ADR-684, point 10)
    **{reason: "by_ref" for reason in (
        "too_late", "asset_changed", "too_close_to_retime", "release_changed", "quota_spent",
        "read_back_defect", "withdraw_at_platform", "retime_not_later", "too_close_to_delay", "clock_skew",
        "not_public", "attempts_exhausted", "handoff_time_passed", "link_target_gone")},
}
# Where the platform holds the post: what makes a release released, and a set's video its own.
ON_PLATFORM = ("scheduled", "public", "unlisted", "private", "on_platform")


def where_out(item: dict[str, Any]) -> str:
    """Where one publication is: queued, in_flight, scheduled, public / unlisted / private, on_platform
    (held for the owner while the platform holds it), unknown (maybe out) or closed."""
    state = item.get("state")
    if state in STATE_OUT:
        return STATE_OUT[state]
    if state in ("published", "verified"):
        if item.get("visibility"):
            return item["visibility"]
        # The census and the scan record no texts and no visibility (`record-publication`): the queue
        # knows the video is there, not whether it is public, and the channel read tells.
        return "public" if item.get("metadata") else "on_platform"
    if state == "needs_owner":
        out = NEEDS_OWNER_OUT.get((item.get("needsOwner") or {}).get("reason"), "unknown")
        if out == "by_ref":
            return "on_platform" if item.get("platformRef") else "queued"
        return out
    raise Refusal(f"a publication in a state this file does not know, {state!r}: read it on the "
                  "Publishing page and update youtube-records")


def _answer_items(doc: Any) -> list[dict[str, Any]]:
    """The items of a `list-publications` answer, in the CLI's envelope or as its bare data."""
    if isinstance(doc, dict) and doc.get("success") is False:
        raise Refusal(f"the list-publications answer is a refusal: {doc.get('error')}")
    inner = doc.get("data") if isinstance(doc, dict) and isinstance(doc.get("data"), dict) else doc
    items = inner.get("publications") if isinstance(inner, dict) else None
    if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
        raise Refusal("not a list-publications answer: it has no publications list")
    return items


def publication_facts(doc: Any) -> list[dict[str, Any]]:
    """One fact per publication: its set, role, where it is, its video and what it came from."""
    facts = []
    for item in _answer_items(doc):
        key = str(item.get("setKey") or "")
        m = SET_KEY.match(key)
        if not m:
            raise Refusal(f"a publication with a set key this contract does not know: {key!r}")
        set_kind, spec = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
        source = item.get("source") or {}
        ref = item.get("platformRef") or {}
        role = str(item.get("role") or "")
        facts.append({
            "id": item.get("id"), "set_key": key, "set_kind": set_kind, "spec": spec, "role": role,
            "destination_id": item.get("destinationId"), "state": item.get("state"), "out": where_out(item),
            "video_id": ref.get("id"), "url": ref.get("url"),
            "format": source.get("format") or ROLE_FORMATS.get(re.sub(r"-[0-9]+$", "", role)),
            "idea": source.get("idea"), "plan": source.get("plan"),
            "title": (item.get("metadata") or {}).get("title"),
            "from_this_step": bool(item.get("fromThisStep")),
            "needs_owner": (item.get("needsOwner") or {}).get("reason"),
            "cancel_reason": item.get("cancelReason"),
        })
    return facts


def _load_json(path: str) -> Any:
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, json.JSONDecodeError) as e:
        raise Refusal(f"cannot read {path}: {e}") from None


def anchor_instant(day: str, hhmm: str, zone: str) -> str:
    """The release moment: a local date and HH:MM in the profile's zone, as an instant with its offset.

    A local time a clock change skips or repeats is refused: the moment is the owner's to name, never
    this file's guess.
    """
    from zoneinfo import ZoneInfo
    d = date.fromisoformat(_date("date", day))
    hh, mm = (int(x) for x in _hhmm("time", hhmm).split(":"))
    tz = ZoneInfo(_zone("timezone", zone))
    early = datetime(d.year, d.month, d.day, hh, mm, tzinfo=tz, fold=0)
    late = datetime(d.year, d.month, d.day, hh, mm, tzinfo=tz, fold=1)
    if early.utcoffset() != late.utcoffset():
        raise Refusal(f"{day} {hhmm} in {zone} is skipped or repeated by a clock change: ask the owner for "
                      "another time")
    return early.isoformat()


def release_state(release: dict[str, Any], facts: list[dict[str, Any]], today: str) -> str:
    """active, lapsed, released or dropped — observations only (CONTRACT.md, rule 17).

    lapsed = held and its date has passed: a fact, not a guess that the owner gave up. Only the owner's
    stop drops a release; nothing is inferred from elapsed time. `facts` are the publications the reader
    reaches (`publication_facts`): one of this release's own set that the platform holds counts.
    """
    status = release.get("status")
    if status == "dropped":
        return "dropped"
    day = date.fromisoformat(release["date"])
    now = date.fromisoformat(today)
    if status == "held" and day < now:
        return "lapsed"
    spec = release.get("spec")
    # A song the distributor shows live is out even when no video of it was ever uploaded: without
    # this a release made only through the distributor stayed active for ever.
    out = any(f.get("set_kind") == "release" and f.get("spec") == spec and f.get("out") in ON_PLATFORM
              for f in facts) or release.get("distributor_state") == "live"
    if status == "committed" and day <= now and out:
        return "released"
    return "active"


# Words a channel adds around a song's title; they never tell one song from another.
UPLOAD_NOISE = ("official", "music", "video", "visualizer", "preview", "story", "lyric", "lyrics", "audio",
                "shorts", "short", "hd", "4k", "mv")
FULL_SHARE = 0.8    # a full video runs at least this share of the song
# and at most this share: a mix or an extended cut carrying the song's name is longer, and is asked.
FULL_MAX_SHARE = 1.25
SHORT_SHARE = 0.5   # a Short of the song runs under this share of it
SHORT_SECONDS = 180  # and no longer than YouTube's Short


def _tokens(text: str) -> list[str]:
    return re.findall(r"[^\W_]+", (text or "").casefold())


# Where a channel puts its noise: a bracketed part, a tag, or a part after a separator. A word anywhere
# else is a word of the title, so "Love Story" is never "Love" with a noise word dropped.
BRACKETS = re.compile(r"[(\[{【][^)\]}】]*[)\]}】]")
TAG = re.compile(r"#[^\W_]+")
SEPARATORS = (("|", r"\s*\|\s*"), ("-", r"\s+-\s+"), ("–", r"\s*–\s*"), ("—", r"\s+—\s+"), ("/", r"\s+/\s+"),
              (":", r":\s+"))


def _title_parts(raw: str, song_raw: str) -> tuple[list[list[str]], list[str]]:
    """A video title's own segments (each a list of words) and the words of its brackets and tags.

    A bracket or a separator the song's own title holds ("Love: Part 2") is the title's, not the channel's.
    """
    text = raw or ""
    blocks: list[str] = []
    if not BRACKETS.search(song_raw or ""):
        blocks += [t for b in BRACKETS.findall(text) for t in _tokens(b)]
        text = BRACKETS.sub(" ", text)  # removed in place: a run that a bracket splits is still found
    text = TAG.sub(" ", text)
    seps = [rx for ch, rx in SEPARATORS if ch not in (song_raw or "")]
    parts = re.split("|".join(seps), text) if seps else [text]
    return [t for t in (_tokens(x) for x in parts) if t], blocks


def _segment_tails(raw: str, song_raw: str) -> list[list[str]]:
    """For each of `_title_parts`' segments, the words after the last bracket inside it: where the release
    recipe puts the subgenre (`Artist – Song (format) SubGenre`). Empty when the song's own title holds a
    bracket, so a bracket is the title's."""
    if BRACKETS.search(song_raw or ""):
        return []
    # Split as `_title_parts` does, with each bracket left as a mark, so a tail is read in its own segment.
    text = TAG.sub(" ", BRACKETS.sub(" \x00 ", raw or ""))
    seps = [rx for ch, rx in SEPARATORS if ch not in (song_raw or "")]
    parts = re.split("|".join(seps), text) if seps else [text]
    return [_tokens(x.rsplit("\x00", 1)[1]) if "\x00" in x else [] for x in parts if _tokens(x)]


def _set_formats(facts: list[dict[str, Any]], release: str) -> dict[str, set[str]]:
    """The formats this release's own set gives each video it holds."""
    named: dict[str, set[str]] = {}
    for f in facts:
        if f.get("set_kind") == "release" and f.get("spec") == release and f.get("video_id") \
                and f.get("format") in ("long", "short"):
            named.setdefault(f["video_id"], set()).add(f["format"])
    return named


def _owned_ids(records_list: list[dict[str, Any]], release: str, facts: list[dict[str, Any]]
               ) -> tuple[dict[str, str], dict[str, str], dict[str, dict[str, Any]], dict[str, list[str]]]:
    """Ids held elsewhere (excluded), ids a mix record gives this release (recorded), ids this
    release's own set holds (its publications), and this release's that something else holds too
    (contested: what does).

    A publication owns the video its platform id names, whatever its state: a cancelled item may leave
    its video private on the channel, an act being settled may already have made one. It is named
    `publication:<set key>:<role>`. Only the sets the run reaches are seen: its own release's and those
    of the recipes it declares (the Mix, a refresh); a sibling release's never (a recipe cannot declare
    itself). Of the memory's records only a mix's songs give a video to a release; the old upload claims,
    `youtube:` rows and `publish` records own nothing (ADR-689)."""
    excluded: dict[str, str] = {}
    mine: dict[str, str] = {}
    held: dict[str, dict[str, Any]] = {}
    elsewhere: dict[str, list[str]] = {}
    for f in facts:
        vid = f.get("video_id")
        if not vid or not VIDEO_ID.match(str(vid)):
            continue
        if f.get("set_kind") == "release" and f.get("spec") == release:
            held[vid] = f
        else:
            name = f"publication:{f.get('set_key')}:{f.get('role')}"
            excluded[vid] = name
            elsewhere.setdefault(vid, []).append(name)
    for entry in records_list:
        key = str(entry.get("key") or "")
        data = entry.get("data") if isinstance(entry.get("data"), dict) else {}
        if key.split(":", 1)[0] != "mix":
            continue
        for song in data.get("songs") or []:
            if isinstance(song, dict) and song.get("video_id"):
                if song.get("release") == release:
                    mine[song["video_id"]] = key
                else:
                    excluded[song["video_id"]] = key
                    elsewhere.setdefault(song["video_id"], []).append(key)
    contested = {vid: sorted(set(elsewhere[vid])) for vid in {*mine, *held} if vid in elsewhere}
    for vid in {*mine, *held}:
        excluded.pop(vid, None)
    return excluded, mine, held, contested


def _other_titles(records_list: list[dict[str, Any]], release: str) -> list[tuple[str, list[str]]]:
    """The titles the records give the recipe's other releases (`release:<Spec id>` records)."""
    out = []
    for entry in records_list:
        data = entry.get("data") if isinstance(entry.get("data"), dict) else {}
        if str(entry.get("key") or "").startswith("release:") and data.get("spec") not in (None, release):
            words = _tokens(str(data.get("title") or ""))
            if words:
                out.append((str(data["title"]), words))
    return out


def _status(v: dict[str, Any], now: datetime) -> str:
    privacy = v.get("privacy")
    if privacy == "public":
        return "public"
    if privacy == "private" and v.get("publish_at"):
        at = datetime.fromisoformat(str(v["publish_at"]).replace("Z", "+00:00"))
        return "scheduled" if at > now else "private"
    return privacy if privacy in ("private", "unlisted") else "unknown"


def match_uploads(*, title: str, videos: list[dict[str, Any]], audio_seconds: float, release: str,
                  records_list: list[dict[str, Any]], publications: list[dict[str, Any]],
                  performer: str | None = None, ignore: list[str] | tuple[str, ...] = (),
                  now: str | None = None) -> dict[str, Any]:
    """The channel's uploads that could be this release's videos, each classed full, short or ask.

    The song's words must be a contiguous run of whole words of one segment of the title, so "Fly High" is
    not found in "Fly Highway". The channel's own noise, the performer's words and the genre words given
    are dropped only where a channel puts them: in a bracket, a tag, or a segment after a separator
    ("Fly High (Official Video)", "Fly High | Lyrics", "Neon Hearts – Fly High"), and the performer's
    name right before or after the song's words. Inside the title's own words a noise word is a word of
    another song ("Love Story" is not "Love"). A title with any other word ("Fly High Again") is another
    song until the owner says otherwise: it is asked, with the words named, because every song runs three
    or four minutes and the length cannot tell them apart. The class is measured against the song's
    length, never guessed from the title, and what falls between a full video and a Short is asked.
    """
    song = _tokens(title)
    if not song:
        raise Refusal("--title has no words to match")
    if not audio_seconds or audio_seconds <= 0:
        raise Refusal("--audio-seconds must be the song's length, above zero")
    # A subgenre is also written as one word ("[MelodicTrap]"), so each given phrase counts joined too.
    ignored = ({t for w in ignore for t in _tokens(w)} | {"".join(_tokens(w)) for w in ignore}) - {""} - set(song)
    phrases = [p for w in ignore for p in (_tokens(w), ["".join(_tokens(w))]) if p and p[0]]
    noise = (set(UPLOAD_NOISE) | set(_tokens(performer or "")) | ignored) - set(song)
    at = datetime.fromisoformat((now or datetime.now(timezone.utc).isoformat()).replace("Z", "+00:00"))
    excluded_ids, mine, held, contested = _owned_ids(records_list, release, publications)
    others = _other_titles(records_list, release)
    formats = _set_formats(publications, release)
    candidates, excluded = [], []
    singer = [t for t in _tokens(performer or "") if t not in song]
    n = len(song)
    for v in videos:
        vid = v.get("video_id")
        segments, blocks = _title_parts(v.get("title") or "", title)
        found = next(((k, i) for k, words in enumerate(segments) for i in range(len(words) - n + 1)
                      if words[i:i + n] == song), None)
        by_record = False
        if found is None:
            whole = _tokens(v.get("title") or "")
            if any(whole[i:i + n] == song for i in range(len(whole) - n + 1)):
                # The song's words run across a separator: found, never missed, and asked.
                segments, blocks, found = [song], [], (0, 0)
                split = True
            elif vid in mine or vid in held:
                # A video this release's set holds (or a mix record gives it) is its own whatever its
                # title says: a channel titles a teaser in its own words ("High drops Sat" for "Fly
                # High"), and the set, not the title, says whose it is.
                segments, blocks, found = [song], [], (0, 0)
                split, by_record = False, True
            else:
                continue
        else:
            split = False
        k, at_run = found
        before, after = segments[k][:at_run], segments[k][at_run + n:]
        # The performer's name right against the song's words is a credit, not a word of the title.
        if singer and before[-len(singer):] == singer:
            before = before[:-len(singer)]
        if singer and after[:len(singer)] == singer:
            after = after[len(singer):]
        # The words after the format's bracket are the channel's tag when they are the subgenre given:
        # only those are dropped there, so "Love (Official Video) Story" is still "Love Story".
        # A tail that is a whole given phrase goes whole, so "Trap Love (…) Melodic Trap" loses "trap" too.
        tails = _segment_tails(v.get("title") or "", title) if not split and not by_record else []
        tail = tails[k] if k < len(tails) else []
        if tail and len(after) >= len(tail) and after[len(after) - len(tail):] == tail:
            kept = [] if tail in phrases else [t for t in tail if t not in ignored]
            after = after[:len(after) - len(tail)] + kept
        beside = [t for j, words in enumerate(segments) if j != k for t in words] + blocks
        extra = before + after + [t for t in beside if t not in noise]
        if vid in excluded_ids:
            excluded.append({"video_id": vid, "title": v.get("title"), "owned_by": excluded_ids[vid]})
            continue
        seconds = v.get("duration_s")
        # A record is stronger evidence than a title, not proof: one written by an earlier wrong match or by
        # hand would put a video out with no check at all. So a recorded video is asked when its title names
        # another release of the recipe instead of this one, or when another record gives it elsewhere.
        whole = _tokens(v.get("title") or "")
        names_other = next((t for t, words in others if by_record and
                            any(whole[i:i + len(words)] == words for i in range(len(whole) - len(words) + 1))), None)
        if seconds is None or extra or split or names_other or vid in contested:
            cls = "ask"
        elif FULL_SHARE * audio_seconds <= seconds <= FULL_MAX_SHARE * audio_seconds:
            cls = "full"
        elif seconds > FULL_MAX_SHARE * audio_seconds:
            cls = "ask"
        elif seconds <= SHORT_SECONDS and seconds < SHORT_SHARE * audio_seconds:
            cls = "short"
        else:
            cls = "ask"
        # The format a step counts a full video by. A full video of a two-minute song is under YouTube's
        # 180-second Short limit, and reading it as a Short made a public song read as having no full video.
        # So the song's own length decides: from 80 % of it, or over 180 s (never a Short), it is long; a
        # length unknown counts as long, so in doubt an upload is refused, never doubled. This set's
        # publication only ever makes a video long: a `long` one is what the release published as its full
        # video, while a `short` one may be a scan's mistaken answer recorded for it.
        measured = "long" if seconds is None or seconds > SHORT_SECONDS or seconds >= FULL_SHARE * audio_seconds \
            else "short"
        named = formats.get(vid, set())
        if "long" in named:
            fmt, fmt_from = "long", "publication"
        elif named and seconds is None:
            fmt, fmt_from = "short", "publication"  # no length to contradict the publication's `short`
        else:
            fmt, fmt_from = measured, ("publication" if named and measured == "short" else "length")
        pub = held.get(vid)
        candidates.append({"video_id": vid, "title": v.get("title"), "duration_s": seconds, "class": cls,
                           "format": fmt, "format_from": fmt_from,
                           "status": _status(v, at), "published_at": v.get("published_at"),
                           "publish_at": v.get("publish_at"),
                           "story": "(story)" in (v.get("title") or "").casefold(),
                           "publication": None if pub is None else {k: pub[k] for k in
                                                                    ("id", "set_key", "role", "state", "out")},
                           "recorded": mine.get(vid), **({"extra_words": extra} if extra else {}),
                           **({"split_by_separator": True} if split else {}),
                           **({"title_without_song": True} if by_record else {}),
                           **({"names_another_release": names_other} if names_other else {}),
                           **({"also_recorded_by": contested[vid]} if vid in contested else {})})
    return {"title": title, "audio_seconds": audio_seconds, "release": release, "candidates": candidates,
            "excluded": excluded}


def _file_sha256(path: str) -> str:
    import hashlib
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def consent(release: dict[str, Any]) -> str:
    """yes, declined or unanswered — whether the owner allowed this release to be pitched."""
    if release.get("pitch_ok") in (True, "true"):
        return "yes"
    if release.get("pitch_declined_at"):
        return "declined"
    return "unanswered"


PITCH_GAP_DAYS = 21
# A pitch goes out at least this many days before release, or not at all (the owner's rule).
PITCH_LEAD_DAYS = 21
# A proposed window is at least this long, so every weekday is in it whatever the schedule's days.
PITCH_MIN_WINDOW_DAYS = 7
# The release grid: music's global release day (IFPI) and the day Spotify's Release Radar refreshes.
RELEASE_WEEKDAY = 4  # Friday


def _day(raw: str) -> date:
    return date.fromisoformat(raw)


def _plus(d: date, days: int) -> date:
    return date.fromordinal(d.toordinal() + days)


def _release_day_of(spec: str | None, fallback: str | None, releases: dict[str, dict[str, Any]]) -> date | None:
    # Our release's current date carries every move; Spotify's day is used only for a hand pitch.
    if spec and spec in releases:
        return _day(releases[spec]["date"])
    return _day(fallback) if fallback else None


def pitch_plan(
    *,
    today: str,
    lead_days: int,
    pitched: list[dict[str, Any]],
    open_claims: list[dict[str, Any]],
    reservation: dict[str, Any] | None,
    releases: list[dict[str, Any]],
    candidate: str | None = None,
) -> dict[str, Any]:
    """The pitch plan: one computation for what Create Music Release promises and what Pitch does.

    Only our own rules are computed (CONTRACT.md, rule 17): pitches at least PITCH_GAP_DAYS apart, a
    pitch at least PITCH_LEAD_DAYS before release, Spotify's one pitch at a time, one reservation. No
    platform or owner timing is assumed: the outputs are windows and conditions.

    `open_claims` are Pitch's slot claims still claimed (in flight or stale): each counts as a pitch on
    its claim day of the reserved release until it is resolved.

    It takes no publications: a release's state is read here only for `dropped` and for dates still
    ahead, and what went out changes neither.
    """
    now = _day(today)
    by_spec = {r["spec"]: r for r in releases}

    # Every pitch that may have happened: its day and its release day.
    events: list[tuple[date, date | None]] = []
    for p in pitched:
        events.append((_day(p["pitch_day"]), _release_day_of(p.get("spec"), p.get("release_day"), by_spec)))
    reserved = by_spec.get(reservation["spec"]) if reservation else None
    for c in open_claims:
        events.append((_day(c["claim_day"]), _day(reserved["date"]) if reserved else None))

    slot_opens: date | None = None
    for pitch_day, release_day in events:
        # The next pitch needs both: PITCH_GAP_DAYS after this one, and this song out (one at a time).
        opens = max(_plus(pitch_day, PITCH_GAP_DAYS), release_day or pitch_day)
        slot_opens = opens if slot_opens is None or opens > slot_opens else slot_opens
    start = slot_opens or now

    def window(release_day: date) -> dict[str, Any]:
        # Shown as [slot opens, release − lead]: it moves only when a pitch is made or observed, or the
        # date moves. Today only shortens what is left of it.
        last = _plus(release_day, -PITCH_LEAD_DAYS)
        left_from = max(start, now)
        return {"from": start.isoformat(), "to": last.isoformat(),
                "days": max((last - start).days + 1, 0),
                "days_left": max((last - left_from).days + 1, 0),
                "open_today": start <= now <= last}

    pitched_specs = {p.get("spec") for p in pitched if p.get("spec")}

    def reservation_state() -> dict[str, Any]:
        if not reservation:
            return {"state": "free", "why": "none"}
        spec = reservation["spec"]
        rel = by_spec.get(spec)
        if rel is None:
            return {"state": "free", "why": "its release record is gone", "spec": spec}
        if release_state(rel, [], today) == "dropped":
            return {"state": "free", "why": "its release was dropped", "spec": spec}
        if consent(rel) != "yes":
            return {"state": "free", "why": "the owner withdrew the consent", "spec": spec}
        if spec in pitched_specs:
            return {"state": "free", "why": "it was pitched", "spec": spec}
        w = window(_day(rel["date"]))
        if now > _day(w["to"]) and not open_claims:
            return {"state": "free", "why": "its window passed without a pitch (missed)", "spec": spec,
                    "window": w}
        return {"state": "live", "spec": spec, "window": w}

    def first_free_release_day(at_least: date, exclude: str | None) -> date:
        taken = {
            _day(r["date"]) for r in releases
            if r["spec"] != exclude and release_state(r, [], today) == "active"
        }
        d = at_least
        while d.weekday() != RELEASE_WEEKDAY or d in taken:
            d = _plus(d, 1)
        return d

    out: dict[str, Any] = {
        "today": today,
        "slot_opens": start.isoformat(),
        "reservation": reservation_state(),
        "rules": {"gap_days": PITCH_GAP_DAYS, "lead_days": PITCH_LEAD_DAYS,
                  "min_window_days": PITCH_MIN_WINDOW_DAYS, "release_weekday": "Friday"},
    }
    if candidate:
        rel = by_spec.get(candidate)
        if rel is None:
            raise Refusal(f"candidate {candidate} is not among the releases given")
        res = out["reservation"]
        no_day = first_free_release_day(_plus(now, lead_days), candidate)
        offer: dict[str, Any] = {"spec": candidate, "consent": consent(rel), "no_date": no_day.isoformat()}
        own = window(_day(rel["date"]))
        if res["state"] == "live" and res["spec"] != candidate:
            offer.update(can_offer=False, why="the reservation is taken", taken_by=res["spec"])
        elif candidate in pitched_specs:
            offer.update(can_offer=False, why="already pitched")
        elif rel["status"] == "committed":
            # A committed release keeps its date: only its own window is shown.
            left = own["days_left"]
            offer.update(can_offer=left > 0, yes_date=rel["date"], window=own,
                         short=0 < left < PITCH_MIN_WINDOW_DAYS,
                         why=None if left > 0 else "its date leaves no window")
        else:
            least = max(_plus(now, lead_days),
                        _plus(max(start, now), PITCH_LEAD_DAYS + PITCH_MIN_WINDOW_DAYS - 1))
            if _day(rel["date"]) >= least and own["days_left"] >= PITCH_MIN_WINDOW_DAYS:
                yes_day = _day(rel["date"])
            else:
                yes_day = first_free_release_day(least, candidate)
            offer.update(can_offer=True, yes_date=yes_day.isoformat(), window=window(yes_day))
        out["offer"] = offer
    return out


# ── command line ───────────────────────────────────────────────────────────────────────────────


def add_kind_parsers(sub: argparse._SubParsersAction, command: str, help_text: str) -> None:
    p = sub.add_parser(command, help=help_text)
    kinds = p.add_subparsers(dest="kind", required=True, metavar="KIND")
    for name, k in KINDS.items():
        # argparse formats help with %, and the docs speak in percentages.
        kp = kinds.add_parser(name, help=k.doc.replace("%", "%%"))
        for fname, spec in k.fields.items():
            flag = "--" + fname.replace("_", "-")
            if hasattr(spec.parse, "repeated"):
                kp.add_argument(flag, dest=fname, action="append", help=spec.doc.replace("%", "%%"))
            else:
                kp.add_argument(flag, dest=fname, help=spec.doc.replace("%", "%%"))
        if command == "write":
            kp.add_argument("--spec-template-id", help="this run's Process id")
            kp.add_argument("--spec-id", help="this run's Spec id")
            kp.add_argument("--spec-task-id", help="this run's step, when known")
            cond = kp.add_mutually_exclusive_group()
            cond.add_argument("--if-absent", action="store_true",
                              help="write only if the record does not exist yet (exit 4 if it does)")
            cond.add_argument("--if-updated-at", help="write only if the record is still at this updatedAt")


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="records.py", description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="command", required=True)
    sp = sub.add_parser("schema", help="the kinds, their keys and fields")
    sp.add_argument("kind", nargs="?")
    add_kind_parsers(sub, "key", "print the key alone")
    add_kind_parsers(sub, "check", "validate and print, without writing")
    add_kind_parsers(sub, "write", "validate and upsert into this recipe's memory")
    up = sub.add_parser("update", help="change fields of a stored record, only if nobody changed it meanwhile")
    up.add_argument("--key", required=True)
    up.add_argument("--set", action="append", default=[], metavar="FIELD=VALUE")
    up.add_argument("--unset", action="append", default=[], metavar="FIELD",
                    help="remove an optional field (e.g. pitch)")
    up.add_argument("--append", action="append", default=[], metavar="FIELD=VALUE",
                    help="add one item to a list field (e.g. moves=2026-11-28>2026-12-05)")
    up.add_argument("--spec-template-id", help="this run's Process id")
    up.add_argument("--spec-id", help="this run's Spec id")
    up.add_argument("--project-id", help="this run's Project id")
    up.add_argument("--spec-task-id", help="this run's step, when known")
    st = sub.add_parser("state", help="active, lapsed, released or dropped, for a release record")
    st.add_argument("--data", required=True, help="the release record's data as JSON")
    st.add_argument("--publications", help="a JSON file: the run's `list-publications` answer")
    st.add_argument("--today", help="YYYY-MM-DD in profile:channel's timezone (default: today, UTC)")
    pp = sub.add_parser("pitch-plan", help="the pitch plan: reservation, windows, and an offer")
    pp.add_argument("--today", required=True, help="YYYY-MM-DD in profile:channel's timezone")
    pp.add_argument("--lead-days", type=int, required=True, help="MUSIC_RELEASE_LEAD_DAYS")
    pp.add_argument("--pitched", help="a JSON file: Pitch's pitched records' data (a list)")
    pp.add_argument("--open-claims", help="a JSON file: [{\"claim_day\": D}] for slot claims still claimed")
    pp.add_argument("--reservation", help="the pitch_reservation record's data as JSON (absent: none)")
    pp.add_argument("--releases", required=True, help="a JSON file: the release records' data (a list)")
    pp.add_argument("--candidate", help="a release's Spec id: what to offer it")
    mu = sub.add_parser("match-uploads", help="which of the channel's uploads are this release's videos")
    mu.add_argument("--title", required=True, help="the song's title (release.title)")
    mu.add_argument("--audio-seconds", type=float, required=True, help="the song's own length")
    mu.add_argument("--uploads-file", required=True,
                    help="youtube-data's `uploads --with-stats` answer (its videos carry the status)")
    mu.add_argument("--publications-file",
                    help="the run's `ai-integration list-publications` answer (required): its own set and the "
                         "sets of the recipes it declares")
    mu.add_argument("--records-file", help="a JSON file: the memory's records, [{key, data}]")
    mu.add_argument("--release", required=True, help="this release's Spec id")
    mu.add_argument("--performer", help="the performer's name, dropped from titles")
    mu.add_argument("--ignore", action="append", default=[], help="a genre word dropped from titles; repeat")
    mu.add_argument("--now", help="ISO time a schedule is compared with (default: now)")
    cs = sub.add_parser("consent", help="yes, declined or unanswered, for a release record")
    cs.add_argument("--data", required=True, help="the release record's data as JSON")
    vp = sub.add_parser("validate", help="check a stored record")
    vp.add_argument("--key", required=True)
    vp.add_argument("--data", required=True, help="the record's data as JSON")
    an = sub.add_parser("anchor", help="the release moment as an instant, for `write release_anchor --at`")
    an.add_argument("--date", required=True, help="the release record's date")
    an.add_argument("--time", required=True, help="the release record's time, local HH:MM")
    an.add_argument("--timezone", required=True, help="profile:channel's timezone")
    pb = sub.add_parser("publications", help="a saved `list-publications` answer, read as where each post is")
    pb.add_argument("--file", required=True, help="the answer, as `ai-integration list-publications` printed it")
    ar = sub.add_parser("audit-recipe", help="the contract checked against the text of recipes")
    ar.add_argument("files", nargs="+",
                    help="JSON or JSON Lines: export rows, revision contents or get-template-revision answers")
    ar.add_argument("--issue", action="append",
                    help="only the rules a board issue closes, e.g. 590; repeatable (default: every rule)")
    return p


RUN_FLAGS = {"command", "kind", "spec_template_id", "spec_id", "spec_task_id", "if_absent", "if_updated_at"}


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        if args.command == "schema":
            out: Any = schema(args.kind)
        elif args.command == "validate":
            try:
                data = json.loads(args.data)
            except json.JSONDecodeError as e:
                raise Refusal(f"--data is not JSON: {e}") from None
            if not isinstance(data, dict):
                raise Refusal("--data must be a JSON object")
            out = {"ok": True, "kind": validate_stored(args.key, data)}
        elif args.command == "update":
            ids = run_ids(args)
            project_id = args.project_id
            if not project_id:
                try:
                    with open("current-task.md", encoding="utf-8") as fh:
                        m = PROJECT_LINE.search(fh.read())
                    project_id = m.group(1) if m else None
                except OSError:
                    project_id = None
            if not project_id:
                raise Refusal("update needs --project-id (or the Project id line in current-task.md)")
            out = update(args.key, args.set, args.append, ids, project_id, args.spec_task_id, args.unset)
        elif args.command == "pitch-plan":
            def load(path: str | None) -> list[Any]:
                if not path:
                    return []
                try:
                    value = json.load(open(path, encoding="utf-8"))
                except (OSError, json.JSONDecodeError) as e:
                    raise Refusal(f"cannot read {path}: {e}") from None
                if not isinstance(value, list):
                    raise Refusal(f"{path} must hold a JSON list")
                return value
            try:
                reservation = json.loads(args.reservation) if args.reservation else None
            except json.JSONDecodeError as e:
                raise Refusal(f"--reservation is not JSON: {e}") from None
            out = {"ok": True, **pitch_plan(
                today=_date("today", args.today), lead_days=args.lead_days, pitched=load(args.pitched),
                open_claims=load(args.open_claims), reservation=reservation, releases=load(args.releases),
                candidate=args.candidate)}
        elif args.command == "match-uploads":
            # Without the publications every video the queue holds for another set would read as this
            # release's or nobody's, and the scan would propose again what is already out.
            if not args.publications_file:
                raise Refusal("--publications-file is required: save `ai-integration list-publications` "
                              "(no filter) and pass it")
            facts = publication_facts(_load_json(args.publications_file))
            try:
                uploads = json.load(open(args.uploads_file, encoding="utf-8"))
                recs = json.load(open(args.records_file, encoding="utf-8")) if args.records_file else []
            except (OSError, json.JSONDecodeError) as e:
                raise Refusal(f"cannot read the input: {e}") from None
            # A shape this does not know is refused: read as no records, it would exclude nothing and
            # give nothing as this release's own.
            if isinstance(recs, dict) and isinstance(recs.get("records") or recs.get("data"), list):
                recs = recs.get("records") or recs.get("data")
            if not isinstance(recs, list) or not all(isinstance(r, dict) and isinstance(r.get("key"), str)
                                                     for r in recs):
                raise Refusal("the records file is not a list of {key, data} records")
            videos = uploads.get("videos") if isinstance(uploads, dict) else None
            if not isinstance(videos, list):
                raise Refusal("the uploads file has no videos with their status: list them with "
                              "`data_api.py uploads --with-stats`")
            out = {"ok": True, **match_uploads(title=args.title, videos=videos, audio_seconds=args.audio_seconds,
                                               release=args.release, records_list=recs, publications=facts,
                                               performer=args.performer, ignore=args.ignore, now=args.now),
                   # The exact inputs, so a scan can refuse a match made from another list or without records.
                   "uploads_sha256": _file_sha256(args.uploads_file),
                   "publications_sha256": _file_sha256(args.publications_file),
                   "publications_count": len(facts),
                   "records_sha256": _file_sha256(args.records_file) if args.records_file else None,
                   "records_count": len(recs)}
        elif args.command == "consent":
            try:
                rel = json.loads(args.data)
            except json.JSONDecodeError as e:
                raise Refusal(f"--data is not JSON: {e}") from None
            out = {"ok": True, "consent": consent(rel)}
        elif args.command == "state":
            try:
                rel = json.loads(args.data)
            except json.JSONDecodeError as e:
                raise Refusal(f"--data is not JSON: {e}") from None
            today = args.today or datetime.now(timezone.utc).date().isoformat()
            # Only a committed release whose date has passed turns on what went out; judged without the
            # publications it would read as active for ever.
            if not args.publications and rel.get("status") == "committed" and str(rel.get("date")) <= today:
                raise Refusal("a committed release past its date needs --publications: save `ai-integration "
                              "list-publications` (no filter) and pass it")
            facts = publication_facts(_load_json(args.publications)) if args.publications else []
            out = {"ok": True, "state": release_state(rel, facts, today)}
        elif args.command == "anchor":
            out = {"ok": True, "at": anchor_instant(args.date, args.time, args.timezone)}
        elif args.command == "publications":
            out = {"ok": True, "facts": publication_facts(_load_json(args.file))}
        elif args.command == "audit-recipe":
            # Imported only here, from beside this file: every other command runs without it, and a step
            # may run this script with `python3 -I`, which leaves the script's folder off the path.
            sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
            import recipe_audit
            issues = {"#" + i.lstrip("#") for i in args.issue} if args.issue else None
            try:
                templates = recipe_audit.load(args.files)
            except recipe_audit.Unreadable as e:
                raise Refusal(str(e)) from None
            out = recipe_audit.audit(templates, issues)
            # Exit 1, apart from a refusal's 2: the input was read and a rule is broken.
            print(json.dumps(out, ensure_ascii=False, indent=2))
            return 1 if out["red"] else 0
        else:
            raw = {k: v for k, v in vars(args).items() if k not in RUN_FLAGS and v is not None}
            if args.command == "key":
                print(json.dumps({"key": key_only(args.kind, raw)}, ensure_ascii=False, indent=2))
                return 0
            key, data = build(args.kind, raw)
            if args.command == "check":
                out = {"key": key, "data": data}
            else:
                ids = run_ids(args)
                result = upsert(key, data, ids, args.spec_task_id,
                                if_absent=args.if_absent, if_updated_at=args.if_updated_at)
                out = {"ok": True, "key": key, "data": data, "written": result}
    except Conflict as e:
        # Exit 4: the write was conditional and lost — re-read and decide, never retry blindly.
        print(json.dumps({"ok": False, "conflict": True, "error": str(e), "current": e.current},
                         ensure_ascii=False))
        return 4
    except Foreign as e:
        # Exit 3, apart from 2: a reader skips a foreign key and goes on; it stops only on a version.
        print(json.dumps({"ok": False, "foreign": True, "error": str(e)}, ensure_ascii=False))
        return 3
    except Refusal as e:
        print(json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False))
        return 2
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
