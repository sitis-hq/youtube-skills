---
name: youtube-metadata
description: Write and check a video's titles, description, tags, hashtags, chapters and Shorts metadata, and plan thumbnail/title A/B tests (Test & Compare, judged by watch time). One generic rule set for every channel type — identity names kept verbatim, keywords from demand data, fixed parts from the recipe; check_metadata.py lints YouTube's hard limits; apply_video.py applies an approved change to a channel video no publication holds, under an intent. A new video is never uploaded from a run: its metadata is proposed to the publishing queue (CONTRACT.md, rule 19). Use when a step writes or repackages metadata (Planning & optimization, the creation recipes) or prepares an A/B test.
---

# YouTube metadata

## Where each part of the metadata comes from

A metadata set has three sources, and this skill decides only the third's wording, never its content:

1. **Identity — from the `profile` record.** Every `identity_token` (artist, series, show name) is
   kept exactly as written there: case, spelling, diacritics. Demand data never replaces, translates
   or shortens it.
2. **Demand — from `seed` records** (youtube-demand). The primary keyword and 2–4 secondary ones
   shape the descriptive part: the words of the title around the identity tokens, the description's
   opening and body, tags, hashtags. Use the seed's own term; do not invent volumes or "trending"
   claims. No seed for the topic → measure with youtube-demand first, or write without a keyword and
   say so.
3. **Fixed parts — from the recipe.** Required links (stream services, socials: config credentials
   of the project), labels such as "Official Audio", credits, lyrics in the description, a required
   title pattern — **the recipe decides** what is fixed and where it goes. This skill keeps them
   intact and fits the rest around them. A required link whose credential is missing pauses the run
   (the recipe's rule); never type a link from memory.

## Steps

1. Read `profile` (identity tokens, language, voice) and the `seed` records for the topic; for a
   planned video also its `plan` slot and `idea` (keyword, hook, thumbnail concept). Readers look up
   other recipes' records through youtube-records; this skill writes no record.
2. Pick one primary keyword. Decide the surface the video is for (search, browse, suggested,
   Shorts) — it sets whether the keyword or the hook leads (`references/metadata-rules.md`).
3. Write several titles, the description (opening → recipe's fixed block → chapters → body →
   hashtags), tags and hashtags.
4. Lint every candidate; fix every error; fix or justify every warning.
5. Hand the chosen set on. For a new video it becomes the `metadata` of a proposed publication
   (`CONTRACT.md`, rule 19); for a channel video no publication holds, `apply_video.py` applies it
   under an intent. Keep the linted JSON as the step's artifact.

## Lint

```bash
python3 <base>/scripts/check_metadata.py --file meta.json            # title, description, tags, keyword, format, duration, require_tokens
python3 <base>/scripts/check_metadata.py --title "..." --description-file desc.txt \
    --tags "a, b" --keyword "sad phonk" --format long --duration 1260 --require-token "Dante Ray"
```

Exit 0 = no errors; 1 = errors (or warnings with `--strict`); 2 = unusable input. `errors` are
YouTube's limits: title 1–100 characters; description ≤ 5 000 bytes; no `<` `>`; tags ≤ 500
characters counted the Data API way; > 60 hashtags (all ignored); chapters (first 0:00, ≥ 3,
ascending, ≥ 10 s each, last one inside `--duration`); a `--require-token` missing from the title.
`warnings` are our rules: keyword missing from the title or starting after character 40, missing
from the description's first 150 characters, `#` in tags, duplicate tags, a URL in a Short's
description. `facts` gives lengths, bytes, the hashtags found and the parsed chapters.

## Applying to a published video

Only to a channel video no publication holds (`ai-integration list-publications` names none with its
id). That read reaches only this run's sets and those of the recipes the recipe declares, so a step
that applies a change declares every creation recipe of the channel; a video it still cannot place is
asked about, never assumed free. A video the publishing queue holds changes only through publishing: its read-back would hold a
change made around it as a defect (ADR-684, point 13). After the owner's yes, a change goes out
through one script; each command claims its intent key itself (`metadata:video:<id>:<desired state>`,
`thumbnail:video:<id>:<image>`), so a repeated run skips:

```bash
python3 <base>/scripts/apply_video.py metadata --video-id <id> --desired meta.json --dry-run   # show the owner the diff
python3 <base>/scripts/apply_video.py metadata --video-id <id> --desired meta.json
python3 <base>/scripts/apply_video.py thumbnail --video-id <id> --image thumb.jpg
```

- No command moves a video's time or changes its visibility: a re-time is the queue's, guarded
  (ADR-684, point 10), and a recipe moves its set with `move-publication-set` (ADR-694).

- `meta.json` holds only the fields to set, out of `title`, `description`, `tags` (a list),
  `defaultLanguage`; lint it with `check_metadata.py` first. The script sends the whole snippet back
  (`videos.update` deletes what a request leaves out), so nothing else is lost.
- A thumbnail is JPEG or PNG, at least 640 px wide, at most 50 MB; the API cannot read it back, so
  download the image after with youtube-data `thumbnails.py` and look at it (YouTube's page is not read).
- `"uncertain": true` → do not retry; check the video and tell the owner. `"fallback": "studio"` →
  the connection lacks the scope; there is no Studio playbook for a video's details, so stop that
  change and ask the owner to make it by hand (the output's `playbook` says so).
- Costs: videos.list 1 unit, videos.update and thumbnails.set 50 each.

## A new video: proposed, never uploaded

No run uploads, schedules or publishes a video (ADR-683). The step writes the metadata above and
proposes it with `ai-integration enqueue-publications` (`CONTRACT.md`, rule 19): the item's
`metadata` is `title`, `description`, `caption` (null on YouTube), `tags`, `privacy` (`public` on
YouTube: its scheduler makes nothing else public), `madeForKids`, the item's AI use
(what AI made of it: its visuals, vocals, instrumental or only the mastering, stated from what the
steps actually used; the field's name comes with board issue #734, and the platform derives YouTube's
`containsSyntheticMedia`, Meta's label and the distributor's declaration from it, so a step never
sets them) and `audio` (`original`). Lint the text with `check_metadata.py` first. The video
and its one JPEG/PNG cover are named among the item's `assets` as artifacts of a finished run of the
same instance; the worker uploads the video at the owner's approval and sets the cover as its
thumbnail after processing (ADR-693, ADR-777). A video over 15 minutes needs the channel's
`long_uploads` to be `allowed` (youtube-data `data_api.py channels --mine`).

## Shorts

Short specific title (identity tokens verbatim), one or two description lines, hashtags in the
description. Links in Shorts descriptions are not clickable — name the full video instead. Shorts
cannot be A/B tested.

## Thumbnail and title A/B tests (Test & Compare)

Up to 3 variants of thumbnail, title or both; YouTube keeps the one with the **highest watch time**
— judge and report by watch-time share, never by CTR; about two weeks; not for Shorts, Premieres,
scheduled lives, made-for-kids, mature or private videos (YouTube Help 13861714, read 2026-11-04).
Change one variable per variant. There is no API: youtube-studio sets it up, behind an intent
reservation. Measure thumbnail candidates first with youtube-thumbnail-check.

## Read on demand

`references/metadata-rules.md` — when writing (not just linting): the sourced limits table, title
and description structure, the surface table, tags, chapters, Shorts, Test & Compare, and the
upstream claims we dropped as wrong or unsourced (so they are not reintroduced).
