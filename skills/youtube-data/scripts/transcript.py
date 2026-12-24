#!/usr/bin/env python3
"""A video's transcript from its subtitles, through DataForSEO, cleaned.

  transcript.py --id VIDEO_ID --out FILE [--lang en] [--location "United States"] [--format srt|txt]
                [--response FILE]
  transcript.py --from-file F --out FILE [--format txt|srt]     convert a file already on disk: .srt,
                .vtt, whisper .json, or a DataForSEO video_subtitles answer saved earlier

Why DataForSEO: YouTube's own route, `captions.download`, needs a scope that can write to the channel,
which a run's token does not hold, and reading YouTube's public pages is automated access outside its
API (the owner's decision of 2026-12-24). DataForSEO is a vendor whose access is its own contract; the
call goes through youtube-demand's `dfs.py`, the one DataForSEO client of this repository, so its
credentials, its refusals and the saved answer are the same as every other DataForSEO call's.

The call is `POST /v3/serp/youtube/video_subtitles/live/advanced`, one task, $0.006 in the docs'
example (docs.dataforseo.com, read 2026-12-24); the answer's `cost` is the truth and is reported as
`cost_usd`, for the step to add to its run's DataForSEO spend, also when the video has no subtitles
(the docs charge per request). Converting a saved answer costs nothing (`cost_usd` 0, and what it cost
then as `cost_usd_paid_earlier`). The answer is saved untouched (`--response`, by default `<out>.dataforseo.json`) and is
never bought twice: an existing one is refused, and `--from-file` converts it.

What the answer says and does not: each line's text and its start and end in seconds; the track's
`origin_language` and `translate_language`. `--lang` is asked as `subtitles_translate_language` (the
docs' `subtitles_language` is the video's original language, which a step does not know), so a video
spoken in another language comes back translated and says so (`translated`); `unsupported_language`
is reported as it comes. It does not say
whether the track was uploaded or generated automatically, so `auto` is null. `srt` keeps the timings for
retention.py --transcript and deadair.py; `txt` is the words alone.

For a project's own music video the release's lyrics are the text: read them from the release (Create
Music Release's lyrics), and buy no subtitles of one's own song.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parents[3] / "lib"))
# The one DataForSEO client lives in youtube-demand; a run receives the whole tree, so it is imported, not copied.
sys.path.insert(0, str(HERE.parents[2] / "youtube-demand" / "scripts"))

import dfs  # noqa: E402
from ytskills import subtitles  # noqa: E402
from ytskills.common import Refusal, run  # noqa: E402

VIDEO_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")
PATH = "/v3/serp/youtube/video_subtitles/live/advanced"
NO_RESULTS = 40102  # DataForSEO's "No Search Results." for one task: here, no subtitles


def task_body(video_id: str, lang: str, location: str) -> dict[str, Any]:
    where: dict[str, Any] = {"location_code": int(location)} if location.isdigit() else {"location_name": location}
    # language_code is the search interface's language, which the endpoint requires; the text is asked in
    # the channel's language as the translation target, since the video's own language is not known here.
    return {"video_id": video_id, **where, "language_code": lang, "subtitles_translate_language": lang}


def answer_facts(doc: dict[str, Any]) -> dict[str, Any]:
    """The task's outcome: its code, and the track's languages when it has a result."""
    task = (doc.get("tasks") or [{}])[0] or {}
    result = (task.get("result") or [{}])[0] or {}
    origin, translate = result.get("origin_language"), result.get("translate_language")
    return {"video_id": result.get("video_id") or (task.get("data") or {}).get("video_id"),
            "task_code": task.get("status_code"), "task_message": task.get("status_message"),
            "origin_language": origin, "translate_language": translate,
            "translated": bool(origin and translate and origin.split("-")[0] != translate.split("-")[0]),
            "unsupported_language": result.get("unsupported_language"),
            "cost_usd": doc.get("cost")}


def outcome(facts: dict[str, Any], where: str) -> str | None:
    """None when the answer holds subtitles to read; "none" when the video has none; a refusal otherwise."""
    if facts["task_code"] == NO_RESULTS:
        return "none"
    if facts["task_code"] != 20000:
        raise Refusal(f"DataForSEO's subtitles task failed: {facts['task_code']} {facts['task_message']} "
                      f"({where}; cost {facts['cost_usd']}); fix the cause, move the saved answer away and ask again")
    return None


def fetch(video_id: str, lang: str, location: str, response: Path) -> dict[str, Any]:
    if response.exists():
        try:
            saved = json.loads(response.read_text(encoding="utf-8"))
            code = saved.get("status_code")
            task_code = ((saved.get("tasks") or [{}])[0] or {}).get("status_code")
        except (OSError, json.JSONDecodeError, AttributeError):
            code = task_code = None
        if code == 20000 and task_code not in (20000, NO_RESULTS):
            raise Refusal(f"{response} holds a failed subtitles task ({task_code}); move it away once the cause "
                          "is fixed, or pass another --response")
        if code != 20000:
            # An account error (40100, 40200, 40202) measured nothing and cost nothing: it is kept as the
            # evidence of that call, and the step moves it away once the cause is fixed.
            raise Refusal(f"{response} holds DataForSEO's error answer ({code}); move it away once the cause "
                          "is fixed, or pass another --response")
        raise Refusal(f"{response} exists: that video's subtitles were bought already; convert them with "
                      f"--from-file {response} (or pass another --response)")
    response.parent.mkdir(parents=True, exist_ok=True)
    dfs.main_run(["post", PATH, "--data", json.dumps(task_body(video_id, lang, location)), "--out", str(response)])
    try:
        return json.loads(response.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        raise Refusal(f"cannot read back {response}: {e}") from None


def write(cues: list[subtitles.Cue], out: str, fmt: str) -> None:
    text = subtitles.to_srt(cues) if fmt == "srt" else subtitles.to_text(cues)
    Path(out).write_text(text, encoding="utf-8")


def main(argv: list[str] | None = None) -> dict[str, Any]:
    p = argparse.ArgumentParser(prog="transcript.py", description=__doc__.split("\n\n")[0],
                                formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--id", help="the video id")
    src.add_argument("--from-file", help="an .srt, .vtt, whisper .json or saved DataForSEO answer already on disk")
    p.add_argument("--out", required=True, help="where to write the transcript")
    p.add_argument("--format", choices=["txt", "srt"], default="srt",
                   help="srt keeps timings (default; retention.py needs them), txt is words only")
    p.add_argument("--lang", default="en", help="subtitle language code, the channel's language (default en)")
    p.add_argument("--location", default="United States",
                   help="DataForSEO location, a name or a code: the profile's country (default United States)")
    p.add_argument("--response", help="where DataForSEO's answer is saved (default <out>.dataforseo.json)")
    a = p.parse_args(argv)

    facts: dict[str, Any] = {}
    if a.from_file:
        if not Path(a.from_file).exists():
            raise Refusal(f"no file {a.from_file}")
        doc = None
        try:
            doc = json.loads(Path(a.from_file).read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            pass
        out: dict[str, Any] = {"ok": True, "video_id": None, "source": a.from_file}
        if subtitles.is_dataforseo(doc):
            # A saved answer, whatever its file is named: converting it spends nothing again.
            facts = answer_facts(doc)  # type: ignore[arg-type]
            facts["cost_usd_paid_earlier"], facts["cost_usd"] = facts["cost_usd"], 0
            out.update({"video_id": facts.pop("video_id"), "source": f"DataForSEO video_subtitles, saved in {a.from_file}"})
            cues = subtitles.parse_dataforseo(doc)  # type: ignore[arg-type]
            if outcome(facts, f"saved in {a.from_file}") == "none" or not cues:
                return {**out, "available": False, **facts, "reason": "the saved answer holds no subtitles"}
        else:
            try:
                cues = subtitles.load(a.from_file)
            except (json.JSONDecodeError, KeyError, TypeError, ValueError) as e:
                raise Refusal(f"{a.from_file} is not a transcript this reads: {e}") from None
    else:
        if not VIDEO_ID.match(a.id):
            raise Refusal(f"--id must be an 11-character video id, got {a.id!r}")
        response = Path(a.response or f"{a.out}.dataforseo.json")
        doc = fetch(a.id, a.lang, a.location, response)
        facts = answer_facts(doc)
        facts.pop("video_id")
        cues = subtitles.parse_dataforseo(doc)
        out = {"ok": True, "video_id": a.id, "lang": a.lang, "source": "DataForSEO video_subtitles",
               "response": str(response)}
        if outcome(facts, f"the answer is saved in {response}") == "none" or not cues:
            why = (f"DataForSEO does not support the language asked ({facts['unsupported_language']})"
                   if facts.get("unsupported_language") else f"DataForSEO found no subtitles for this video in {a.lang}")
            return {**out, "available": False, **facts, "reason": why + "; the call is paid as its cost says"}
    if not cues:
        raise Refusal(f"{out['source']} holds no cues")
    write(cues, a.out, a.format)
    return {**out, "available": True, **facts, "auto": None,
            "auto_note": "the subtitles answer does not say whether the track was uploaded or generated",
            "out": a.out, "format": a.format, "cues": len(cues), "duration_s": round(cues[-1][1], 3),
            "words": sum(len(t.split()) for _, _, t in cues)}


if __name__ == "__main__":
    sys.exit(run(main))
