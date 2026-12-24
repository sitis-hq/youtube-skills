---
name: youtube-records
description: The memory contract between the YouTube channel recipes — record kinds (profile, seed, watch, velocity, studio, idea, plan, take, release, release_anchor, pitched, pitch_reservation, mix, replied; publish is retired), their keys, fields and units — and the one reading of `list-publications`, where what went out lives. Use whenever a step writes a record to template memory, looks one up that another YouTube recipe wrote, or reads what was published; never write or build such a key by hand.
---

# YouTube records

The YouTube recipes hand data to each other through template memory: each recipe writes records into
its **own** memory, and a recipe that needs them reads the writer's memory by the writer's template
id (`query-template-records` / `get-template-record` with `--spec-template-id <writer>`). A record whose
key or fields differ from what the reader expects is not an error anywhere — it is simply never found.
So every key and every record goes through `scripts/records.py`, the one place the format is stated.

**What went out on a platform is not a record.** It is the publishing queue's (`CONTRACT.md`, rule 19;
ADR-689): a recipe proposes with `ai-integration enqueue-publications`, the owner approves in
Publishing, the worker acts, and every step reads what happened with `ai-integration
list-publications`. No recipe writes a `publish` record; `records.py` refuses it.

## Commands

Call the script by its path from this skill's base directory.

| Need | Command |
| --- | --- |
| See every kind, its key, writer, readers and fields | `python3 <base>/scripts/records.py schema` (or `schema <kind>`) |
| Write a record into this recipe's memory | `python3 <base>/scripts/records.py write <kind> --field value ...` |
| Validate without writing (a dry run, or to show the owner) | `python3 <base>/scripts/records.py check <kind> --field value ...` |
| Build the key of a record to look up | `python3 <base>/scripts/records.py key <kind> --field value` — only the key's fields |
| Check a record read back from another recipe | `python3 <base>/scripts/records.py validate --key <key> --data '<json>'` |
| Read what went out: each publication as where it is | `python3 <base>/scripts/records.py publications --file <saved list-publications answer>` |
| Check recipes' text against the contract (each finding names its rule and board issue; exit 1 when one is broken) | `python3 <base>/scripts/records.py audit-recipe <export.jsonl or a revision's JSON> [--issue 590]` |
| The release moment, for the anchor row | `python3 <base>/scripts/records.py anchor --date D --time HH:MM --timezone <profile's>` |

`write` takes this run's ids from the `Process id` and `Spec id` lines of `current-task.md`, or from
`--spec-template-id` / `--spec-id`; pass `--spec-task-id` when you know the step. It validates first and
calls `ai-integration upsert-template-record` only for a valid record. Output is JSON; exit code 2 with
`{"ok": false, "error": ...}` is a refusal — fix the value, do not work around the script.

## Kinds

| Kind | Key | Writer | Readers |
| --- | --- | --- | --- |
| `profile` | `profile:channel` | Onboarding | every recipe |
| `seed` | `seed:<slug(term)>` | Onboarding, Recon | Recon, Planning, creation recipes |
| `watch` | `watch:<videoId>` | Recon | Daily data, Analytics, Planning |
| `velocity` | `velocity:<videoId>` | Daily data | Recon, Analytics, Planning |
| `studio` | `studio:<videoId>` | Daily data | Analytics, Planning |
| `idea` | `idea:<slug(title)>` | Recon | Planning, Analytics, creation recipes |
| `plan` | `plan:<date>:<slot>` | Planning | creation recipes, Analytics, Recon |
| `publish` | `publish:<videoId>` | **retired** (ADR-689): never written again | none that decides; a census run may build its proposals from its own |
| `take` | `take:<slug(idea)>` | creation recipes | Recon, Planning, Analytics, creation recipes |
| `release` | `release:<Spec id>` | creation recipes with their own cadence | Planning, Recon, Analytics, Pitch a Song on Spotify, creation recipes |
| `release_anchor` | `release_anchor:<Spec id>` | Create Music Release, with every write of the release's date or time | the platform's publishing queue, Create Music Release |
| `pitched` | `pitched:<Spotify album id>` | Pitch a Song on Spotify | Pitch a Song on Spotify, Create Music Release, Analytics |
| `pitch_reservation` | `pitch_reservation:channel` | Create Music Release | Pitch a Song on Spotify, Create Music Release |
| `mix` | `mix:<Spec id>` | Create Music Release Mix | Create Music Release Mix (its overlap check). A mix written before the queue with `upload_key`, `upload_session`, `video_id` or status `published` is refused: the Mix's revision writes each again as `assembled` without them before the new shelf pin is used (rule 15: no fallback) |
| `replied` | `replied:<commentId>:<action>` | Community | Community |

`schema` gives each kind's fields with their meaning; read it before writing a kind for the first time.

## Rules the script cannot check for you

- **One writer per record.** A recipe never edits a record another recipe wrote. Planning does not move
  an idea's status; it writes its own `plan` record that names the idea, and Recon moves the idea from
  the `plan` and `take` records and the publications it reads.
- **A seed in two memories** (Onboarding's and Recon's): take the record with the later `as_of`.
- **Links between kinds**: `plan.idea`, `take.idea` and a publication's `source.idea` are the idea's
  slug without `idea:`; a publication's `source.plan` and `take.plan` are the full key
  `plan:<date>:<slot>`. That is how Recon and Planning join what went out to an idea and a slot.
- **Read the writer's memory, not your own.** The writer's template id comes from the run context
  (declared reads) or from `find-spec-template`.
- **Staleness** of `velocity` and `studio`: `youtube-strategy/references/thresholds.md` ("Ours").
- **Units are part of the contract.** `ctr` is a fraction (Studio shows 4.5 %; write `0.045`);
  `kd_web` is DataForSEO's 0–100 as it comes; `yt_interest` is a Google Trends index 0–100, not a
  number of searches; dates are `YYYY-MM-DD`, times carry a zone.
- **"No data" is written, not skipped**: a `studio` record with `--available false` tells the reader the
  export ran and gave nothing, which a missing record cannot.
- **Links, handles and other channel settings are config credentials of the project, not records.**
  A recipe that needs them declares them, and a run without them pauses and asks the owner.
- **The audience's clock is the profile's.** `profile:channel` carries `timezone` (IANA, required);
  every local hour a step uses is in that zone (`CONTRACT.md`, rule 16).
- **Conditional writes.** `write … --if-absent` (only if new), `write … --if-updated-at U` (only if
  unchanged since read, no retry) and `update --key K --set f=v --unset f --append f=v` (read, merge,
  write only if unchanged, one retry). A lost condition exits 4: re-read, never retry blindly. The
  pitch reservation is taken only with `write --if-absent` or `--if-updated-at`, never `update`.
  `state --data '<release>' --publications F` gives active / lapsed / released / dropped
  (`CONTRACT.md`, rule 17): released needs an item of its own set the platform holds, or the
  distributor showing it `live`. A reader that cannot reach the set (a sibling release, rule 17) sees
  only the distributor's word.
- **The release anchor** is the one row the platform reads (ADR-692): `{"at": <instant>}` alone, no
  `"v"`, written whole with `write release_anchor --spec <Spec id> --at "$(anchor …)"` in the same step
  as every write of the release's date or time, never with `update`.
- **Reading the publications.** Save `ai-integration list-publications` (no filter: the run's own
  sets and those of the recipes it declares) to a file and read it with `publications --file F`. Each
  fact says `out`: `queued` (not on the platform yet), `in_flight` (being acted on: may already be
  out), `scheduled` (YouTube holds it for its time), `public` / `unlisted` / `private` (out),
  `on_platform` (held for the owner while the platform holds it: scheduled or out, the channel read
  tells), `unknown` (the outcome is not known: maybe out) or `closed` (rejected or cancelled).
  `in_flight` and `unknown` are never "not out". An imported or scanned item (`record-publication`)
  has no texts and no recorded visibility, so it reads `on_platform` and the channel read tells
  whether it is public. The answer must be unfiltered: one read with `--role`, `--from` or `--to`
  is missing items, and nothing in it says so. Its `format` is
  the source's, else the role's (`full-16x9`, `mix-long` long; `short-9x16`, `preview-9x16`,
  `story-a`, `story-b` short; `<role>-2` as its role).
- **Which uploads are a release's.** `match-uploads --title <song> --audio-seconds <its length>
  --uploads-file <data_api.py uploads --with-stats> --publications-file <list-publications answer>
  --release <Spec id> [--records-file <the records>] [--performer <name>] [--ignore <genre word>]` →
  each upload whose title holds the song's words as whole contiguous words, and each one this
  release's set holds whatever its title says (`title_without_song`: a teaser titled in the channel's
  own words; asked when its title names another release, `names_another_release`, and asked when
  another set holds it too, `also_recorded_by`), classed `full` (80–125 % of the song), `short`
  (≤ 180 s and under half) or `ask` (between, longer, of unknown length, or a title with any word
  beyond the song's, named in `extra_words`). `--publications-file` is required: without it every
  video the queue holds for another set would read as this release's or nobody's. A video any other
  set holds (another release, the Mix, a refresh of this song), whatever that item's state, is
  excluded and listed with `owned_by` `publication:<set key>:<role>`; of the records only a mix's
  songs give a video to a release (`recorded`), and old upload claims, `youtube:` rows and `publish`
  records own nothing. A sibling release's set is never reachable (a recipe cannot declare itself), so
  its videos are told apart only by title, or asked. The channel's noise words, the performer's name
  and the `--ignore` words are dropped only beside the title, in a bracket, a tag or a segment after
  a separator ("Love (Official Video)", "Love | Lyrics", "Neon Hearts – Love"); the `--ignore` words
  (the release's subgenre, also as one word) are dropped after the title's last bracket too, where
  the release recipe writes it ("Love (Official Video) Melodic Trap"); inside the title's own words a
  noise word is another song's ("Love Story" is asked for "Love"), and the song's words split by a
  separator are asked (`split_by_separator`), never missed. Each candidate has its status (public,
  scheduled, private, unlisted) from the channel read, the `(Story)` marker, the `publication` this set
  holds it as (`{id, set_key, role, state, out}`, or null), and its `format`, `long` or `short`,
  measured against the song (long from 80 % of it, over 180 s, or of unknown length; `format_from:
  length`) and made long by this set's publication that says so (`format_from: publication`); a
  publication's `short` stands only when the length is unknown, so it never makes a full-length video
  short. The answer carries `uploads_sha256`, `publications_sha256`, `publications_count`,
  `records_sha256` and `records_count`, the exact inputs it was made from. A records file that is not
  a list of `{key, data}`, or a publications file that is not a `list-publications` answer, is refused,
  never read as empty. It never decides; the recipe asks the owner whatever is not exactly one public
  full video, and records the owner's answer with `ai-integration record-publication --origin scan`.
- **The pitch plan.** `consent --data '<release>'` → yes / declined / unanswered. `pitch-plan --today D
  --lead-days N --releases F [--pitched F] [--open-claims F] [--reservation JSON] [--candidate SPEC]` → when the next pitch slot opens, whether the reservation is live or free (and
  why), its window, and for a candidate what to offer: the Yes date with its window, the No date, or
  why it cannot be offered. Only our rules are computed; the platforms' timing is never estimated
  (`CONTRACT.md`, rule 17).
- **Seeds belong to a niche.** Every `seed` is written with `--niche <profile:channel's niche>`
  (required). Read only the seeds whose `niche` equals the profile's niche now (`CONTRACT.md`,
  rule 12).
- A record carries `"v": 1`. A reader that meets another version stops and reports it rather than
  guessing.
- **A foreign key is skipped, not a stop.** A prefix query can return another recipe's own state that
  shares the prefix (Create Music Release keeps `publish:distrokid:<song>`, which stays as it is). `records.py validate`
  answers it with `"foreign": true` and exit 3, before any version check: the reader leaves it out,
  counts it under "foreign" in its inputs, and goes on. Only a record of the contract's key shape
  with another `v` stops the step.
