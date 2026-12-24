# The contract of the YouTube channel set

What every recipe of the set must keep, whoever changes it — the owner, the recipe editor or
"Improve Spec Templates". The recipes evolve on their own after real runs, and that is intended; this
page is what they must not lose while they do, because the recipes depend on each other through it.

The recipes were first built from briefs, kept at the git tag `briefs-v1`. Since then the live
recipes and their revision history are the source of truth for what each recipe does; this file is
the source of truth for how they fit together. A change that would break a rule here is a change of
the contract: change this file first, then every recipe it touches.

## The set

| Recipe | Runs | Reads from |
| --- | --- | --- |
| "YouTube Onboarding" | once per channel, by hand; steps 1–7 again when an audit shifts the niche (steps 8–18 close without acting) | Channel Audit, Planning |
| "YouTube Daily Data" | daily | Onboarding, Recon |
| "YouTube Recon" | weekly, Monday | Onboarding, Daily Data, Community, Planning, creation recipes |
| "YouTube Analytics" | weekly, Tuesday | Onboarding, Daily Data, Recon, Planning, Community, Channel Audit, creation recipes |
| "YouTube Planning" | monthly, the 1st | Onboarding, Daily Data, Recon, Analytics, Channel Audit, creation recipes |
| "YouTube Community" | weekdays | Onboarding |
| "YouTube Channel Audit" | quarterly, the 25th of the quarter's last month; first run by hand | Onboarding, Daily Data, Planning, creation recipes |
| "Create Music Release Mix" | by hand, when the owner starts a mix (Planning's slot or an idea) | Onboarding, Planning, Recon, Create Music Release |

The creation recipes ("Create Music Release", "Create Music Release Mix") make videos and propose them
to the publishing queue; the worker publishes what the owner approves in Publishing (rule 19). What
went out is the publications', read with `list-publications`, never a record. Recipes find each other by these exact names: `find-spec-template` ignores case
and matches a part of the name ("Create Music Release" also finds "Create Music Release Mix"), so
take only the result whose name equals the one wanted. Every schedule is cron in UTC; a recipe's
local hour is in `profile:channel`'s timezone (rule 16).

## Rules every recipe of the set follows

### 1. Everything in English

The recipe name, description, requirements, design, step names and step texts are all written in
English.

### 2. Tools come from the shelf, never by link

Attach every tool with `attach-from-shelf`. Use `attach-tool` with a URL only if the shelf does not
have the tool, and then tell the owner the tool is missing from the shelf.

A copy taken from the shelf moves when the owner raises the pin on the shelf. A tool attached by
link does not move, and stays on its old version.

The tools of this set on the shelf:

| Shelf entry | Kind | What it gives |
| --- | --- | --- |
| `youtube-records` | skill | the memory contract; `records.py` |
| `youtube-data` | skill | Data, Analytics and Reporting API reads; transcripts (through DataForSEO); thumbnails |
| `youtube-metrics` | skill | velocity, candidate scoring, outliers, retention, title checks, YPP |
| `youtube-thumbnail-check` | skill | thumbnail measurements and the judging checklist |
| `youtube-demand` | skill | DataForSEO requests and their normalisation |
| `youtube-strategy` | skill | strategy, ideation, calendar, analytics report, thresholds |
| `youtube-channel-setup` | skill | brand profile, banner and avatar previews, channel copy, settings, applying them |
| `youtube-metadata` | skill | titles, descriptions, tags, hashtags, chapters, A/B tests; never an upload |
| `youtube-community` | skill | comment triage and replies |
| `youtube-studio` | skill | Studio playbooks and `intent.py` for irreversible actions |
| `dataforseo-mcp-server` | MCP | DataForSEO API (`api_request`) |
| `poyoapi` | CLI | image generation (`poyo`) |
| `opencv-python-headless` | library | needed by `youtube-thumbnail-check` and `youtube-channel-setup` previews; it brings numpy |

`playwright` and `ai-integration` are platform tools that every run has. Never attach them.

YouTube is read through its APIs, and a video's subtitles through DataForSEO (youtube-data
`transcript.py`); never through YouTube's public pages for their data — no `yt-dlp`, no browser reading
a channel's or a video's page for its videos, counts, text or settings (the owner's decision of 2026-12-24, for ADR-683's reason: YouTube's terms forbid automated
access outside the API). `records.py audit-recipe` turns a recipe that names either red.

Attach each skill **to the step that uses it**, not to the whole recipe. The one exception is
`youtube-records`: attach it to the recipe, because most steps read or write records.

### 3. Scripts are called from the skill's own directory

The run tells the agent each skill's base directory. A step calls a script as
`python3 <base of skill>/scripts/<script>.py`, never as a path relative to the run's working
directory.

A step's text names the script and the command, for example
`youtube-data: scripts/data_api.py channels --mine`. Exact flags are left to the skill's own
`SKILL.md`, which the agent reads at run time.

**A step names every script it must run.** The agent reads a skill's `SKILL.md` to learn *how* to
call a script; whether to call it, it takes from the step. A script described only in the skill is
optional in the agent's eyes, and it will improvise instead (the first Onboarding run ranked niches
without the competition script that sat in the attached skill, and wrote its own DataForSEO client).
So:

- a step names each script it runs, as `<skill>: scripts/<script>.py` — in its subtasks or in its
  section of the recipe's design, which every run receives whole;
- a skill attached to a step is there because the step names one of its scripts or references; a
  skill attached with nothing named is a gap.

### 4. Memory goes only through `youtube-records`

- A step never writes a record by hand. It calls `records.py write <kind> …`, which validates the
  record and writes it.
- A step builds a key to look up with `records.py key`.
- When a step reads a record that another recipe wrote, it checks it with `records.py validate`.
- Each kind of record has one writer recipe. The full table is in
  `skills/youtube-records/SKILL.md`.
- What went out on a platform is not memory: it is the publishing queue's (rule 19, ADR-689). No
  recipe writes a YouTube `publish:<videoId>` record; `records.py` refuses it (Create Music Release's
  distributor rows `publish:distrokid:<song>` are another prefix and stay). The old ones stay as they are, and no
  reader decides anything from them.

### 5. Reading another recipe

A recipe reads another recipe's memory or files only after declaring it.

1. Find the other recipe with `find-spec-template --name <name>`. It finds drafts and published
   recipes that have never run.
2. Declare it with `declare-read`.

The run context then gives the producer's id, and deleting the producer warns that this recipe
breaks.

A recipe never reads another it has not declared, not even by finding it by name. A producer that
is not declared, or has nothing yet, is absent: the reader says so in its run and goes on. A recipe
added to the set later declares itself in each existing recipe that reads it.

### 6. Credentials

A step declares exactly the keys it uses, with `declare-cred-key` on that step.

| Key | Kind | Who sets it | Used for |
| --- | --- | --- | --- |
| `YOUTUBE_CLIENT_SECRET` | secret | the owner uploads the OAuth client JSON on the project's Credentials page (Onboarding step 10) | the YouTube connection; a step that declares it learns whether it is held, never its value |
| `YOUTUBE_REFRESH_TOKEN` | secret | the worker, when the owner completes the Connect dialog (Onboarding step 11) | every API step; `ai-integration oauth-token --connection YOUTUBE` needs it declared |
| `GOOGLE_SESSION` | session | the owner signs in once in the worker's browser | Google Cloud console and Google Auth Platform |
| `YT_STUDIO_SESSION` | session | the owner signs in once at **`studio.youtube.com`** in the worker's browser | every Studio step; its browser tools are `mcp__playwright-yt-studio__*` |
| `DATAFORSEO_LOGIN`, `DATAFORSEO_PASSWORD` | secret | the owner, from DataForSEO's API Access page (not the website password) | `dataforseo-mcp-server`, youtube-demand `dfs.py`, youtube-data `transcript.py` |
| `POYO_API_KEY` | secret | the owner | `poyo` image generation |
| `LINK_<NAME>` (e.g. `LINK_SPOTIFY`, `LINK_APPLE_MUSIC`, `LINK_INSTAGRAM`, `LINK_WEBSITE`) | config | Onboarding step 13, with `update-project-credentials` | links a recipe must put into descriptions or the About page |
| `BUSINESS_EMAIL` | config | Onboarding step 13, with `update-project-credentials` | the channel's business contact, for the About page and descriptions |

If none of a step's declared keys is usable, the run pauses and the owner is told; when only some are
missing, the run goes on and the owner is told which. A step needing a missing key stops and asks for
it — except a config key the table says a recipe sets after asking the owner once. A step never works
around a missing key.

A session or a link is never written into a record or an artifact.

### 7. Irreversible actions

Some actions on the channel cannot be undone. They are of two kinds. Neither is a publication,
schedule or edit on YouTube, Facebook or Instagram made by a browser an agent drives: the platforms'
terms forbid it (ADR-683). A run may still read Studio through its browser session.

- **Publishing a video is never a run's act**: its upload, its time, a move, its visibility, a
  withdrawal. The run proposes; the owner approves in Publishing; the worker acts and settles the
  outcome from the platform (rule 19). There is no intent for any of it, no upload script and no
  claim: `intent.py` has no key for an upload or a re-time.
- **Every other act a step makes through the API** (a reply, a pin, a settings or branding change,
  a playlist, the metadata or thumbnail of a channel video no publication holds) goes through
  `youtube-studio: scripts/intent.py`, either directly or through a script that calls it
  (`apply_channel.py`, `apply_video.py`, `comments.py`):
  - the script claims the action before doing it and commits it after;
  - if an earlier run already committed the action, the step skips it and says so;
  - if the outcome of the action is unknown, the step does not retry. It reports what happened to
    the owner.
- A video a publication holds changes only through publishing: a change made around it would be
  read back as a defect (ADR-684, point 13), and today a run's only proposal on such a video is a
  visibility change the owner asked for (rule 19).
- **A run's YouTube token reads only** once ADR-864's gate opens. From then on no step writes the
  channel with it: a published video's title, description, tags and thumbnail are proposed with
  `propose-publication-operation` (ADR-891), the channel's description, keywords, banner, watermark
  and playlists with `propose-channel-change` (ADR-951, ADR-1090), and what has no API (the avatar,
  Studio's thumbnail tests) is named for the owner, who does it in Studio. A step written for that
  day writes nothing with the run's token already; `records.py audit-recipe` names each one that
  still does.

### 8. Studio steps check the session first

Before touching Studio, a step runs the check in `youtube-studio/references/session.md`. If the
check fails, the step re-mints the session or asks the owner to sign in. It never acts on a page it
is not signed in to.

### 9. The owner approves what will be seen in public

Prepare banner, avatar and channel copy, then send them to the owner with `send-message`. The
message carries the images or the text, with buttons. Then wait for the answer with `await-reply`.
Apply them only after the owner approves. The asking happens only in a run a person started
(rule 18).

A video's texts, files and time are not approved in the chat: the owner approves each proposed
publication on the Publishing page, where he sees the real video and covers (ADR-685). The run that
proposed it neither asks for that approval nor waits for it, and never takes silence, a reply or its
own judgement as approval.

### 10. Validators

Turn on the step validator wherever the step's result must meet a rubric (a decision, a ranking, a
public text). The rubric says what must be true of
the step's artifacts, not how the step was done.

### 11. Who writes what

Each record kind has one writer (`skills/youtube-records/SKILL.md`). A step artifact that another
recipe reads is found by its recipe and step name (`list-step-artifacts --step-name`): renaming a
step that others read breaks them, so a rename is a change of the contract. The artifacts other
recipes read today:

| Artifact | Written by (recipe → step) | Read by |
| --- | --- | --- |
| `niche-decision.md`, `niche-candidates.json`, `channel-history.json` | Onboarding → "Niche selection", "Niche discovery" | Channel Audit |
| `audience-profile.md`, `format-plan.md`, `brand-profile.md`, `upload-defaults.md` | Onboarding → "Audience, language and region", "Formats and content pillars", "Brand profile", "Channel settings (desired state)" | Analytics, Planning, Community, creation recipes |
| `seed-keywords.json` (with `anchor`) | Onboarding → "Seed keywords" | Recon |
| `ctr-scale-check.md` | Daily Data → "Impressions and CTR" | Analytics, Planning, Channel Audit |
| `keywords.json`, `ideas.md`, `trend-radar.md` | Recon → "Keyword research and new seeds", "Idea backlog and idea status", "Trend radar" | Planning, creation recipes |
| `community-ideas.md` | Community → "Mine ideas from questions" | Recon |
| `report-<date>.md`, `settings-reco.md`, `settings-desired.json` | Analytics → "Weekly report", "Settings recommendations" | Planning |
| `audit-<quarter>.md`, `audit-decision.json` | Channel Audit → "Diagnosis and decision", "Owner review" | Planning, Onboarding, Analytics |
| the song's lyrics and theme | Create Music Release → "Create text content" | Create Music Release Mix |
| the master: the one `.wav` of the run; the summary's Subgenre row | Create Music Release → "Generate audio" | Create Music Release Mix |
| the clean 16:9 cover (`*cover-16x9*`) | Create Music Release → "Create cover images" | Create Music Release Mix |
| the 16:9 full video (`*16x9-full*.mp4`) | Create Music Release → "Create music videos" | Create Music Release Mix |

Each comes from the newest passed run of its step (`list-step-artifacts`, which returns exactly
that). File names changed over the recipe's life, so a reader matches the patterns above, never one
exact name.

### 12. Keywords belong to a niche

A `seed` record carries `niche` (required): `profile:channel`'s niche when it was written. A reader
uses only the seeds whose `niche` equals the profile's niche now. So a change of niche never deletes the old keywords — they stay as
history and come back if the channel returns to that niche — and never mixes them into the new one.

### 13. One audit decision counts at a time

`audit-decision.json` carries `audit_id` (the audit run's date) and, when it replaces a decision of
an earlier audit that was never answered, `supersedes` (that audit's id). A reader acts on a
decision only when its `audit_id` is the newest audit's and its `owner_answer.answer` is `accepted`
or `changed`. A newer audit makes every older decision history, answered or not. A decision
without `audit_id` is not a decision of this contract: re-run its audit's "Diagnosis and decision".

A seed's key is its term alone (`seed:<slug(term)>`), so a term measured again for a new niche is
rewritten with that niche: the old niche keeps every term the new one does not share.

### 14. Ideas go into work once

- Recon writes every `idea` with `production` (`skills/youtube-strategy/references/channel-types.md`,
  "Production"). A creation recipe declares which kinds it makes ("Create Music Release": `new` — it
  writes and generates a song from nothing; a `version` needs the released song's audio, which it
  does not take as input). "Create Music Release Mix": `compilation`, format long — a mix of the
  channel's own released songs, joined from their 16:9 videos.
- A creation recipe starts by offering what to make: Planning's next `planned` slot for it, if any
  (only a recipe without its own cadence — rule 17), then the ideas of its kinds with status
  `shortlisted` or `new` and no `take`, best score first, at most ten, one line each (title, hook,
  keyword, score). The owner picks one or names their own.
- Taking an idea writes `take:<idea>` (status `in-work`) through `records.py write take` before any
  other work; abandoned work moves it to `dropped`. It moves to `published` (with `video_id`) only
  once `list-publications` shows a publication of the work out, never because the recipe proposed
  one.
- Recon moves the idea by the take and the publications (`in-work` → `planned`; a publication out
  whose `source.idea` names the idea, or the take `published` → `published`; all takes and plans
  `dropped` and nothing out → back to `shortlisted`); Planning plans nothing for an idea with a take
  `in-work`; the creation recipes never offer it again.
- The idea gives defaults, never answers: its title proposes the theme, its `hook` (how the video's
  first seconds open — not a line of the content) the opening of the video, its keyword the main
  keyword of the metadata, its thumbnail concept the thumbnail. An idea carries no story or script:
  every question the recipe asks the owner (the story, the approvals) stays, and the owner's answer
  wins. Each proposed publication names what it came from in its `source`: `idea` (the idea's slug,
  without `idea:`) and `plan` (the full key `plan:<date>:<slot>`), null where there is none, and
  `format` (`long` or `short`); the release is its set key.

### 15. Changing a recipe

- Each change is a revision (`apply-template-revision`); a revision can be rolled back.
- A step that acts on the channel keeps its intent (rule 7); a step that reads another recipe keeps
  its `declare-read` (rule 5); a step's credential keys stay declared on that step (rule 6).
- A reader skips what `records.py validate` calls foreign (exit 3) and stops only on another
  version of a contract record.
- No fallbacks for data written before a field or rule existed: when the contract changes, the
  recipe that wrote the old data re-runs and writes it in the new shape.
- A writer whose past work predates a record re-runs once to write it.
- **What went out before the publishing queue** is mapped once by the census (ADR-814), a one-time
  step the owner runs in each project. It reads the platform (every post on each destination), never
  takes a record as proof of what is out, and hands each post in through a verb: `record-publication
  --origin imported --outcome verified` (and `map-posts`, once the platform offers it), with its set,
  role (a second post of one role is `<role>-2`), `idea`, `plan` and `format`. It may build those
  proposals from its own run's old records; the platform receives only the verbs' payloads. It gates
  nothing: the cut-over waits for no census. The catalog step "Register published release videos"
  is retired with the `publish` kind. A set recorded for a song with no `release` record is a video
  that is out, with nothing to plan or move — not a broken link.
- **The order of a change of this contract that a recipe acts on**: this file and the skills first,
  then each recipe's revision; the shelf pin of the skills is raised only with the revisions that
  stop using what the new pin removes, never before.
- A check of the whole set is a check against this file: each rule, for each recipe.

### 16. The audience's clock

`profile:channel` carries `timezone` (required): the main audience's IANA zone, such as
`America/New_York` — a country is not enough (the US has six). Onboarding writes it in "Audience,
language and region" with the audience's country, and "Create the channel" puts it into the profile.

- Every local hour a recipe uses — when a video goes public, when a step asks the owner — is in that
  zone. No step writes a zone or an offset of its own ("ET", "19:00 New York").
- A `plan` slot carries `time` (required, local HH:MM): Planning chooses the hour when it plans the
  slot, and the recipe that fills it publishes at the slot's date and time in that zone.
- A schedule is cron in UTC, worked out from `timezone` when it is set, for the time of year it is
  set; the platform has no zone on a schedule, so a local hour moves by one with daylight saving.
  The recipe says the local hour it means, so the owner can see the shift.

### 17. Releases with their own cadence

Some work has its own rhythm and outside constraints — a music release has a distributor date, a
pitch window and a package of videos around one day. The creation recipe that makes it owns its
releases and their dates; Planning does not plan them.

- **What it owns.** The recipe declares the (`production`, format) pairs it owns. "Create Music
  Release": (`new`, `long`) and the Shorts cut from its own releases. Onboarding's
  `format-plan.md` lists the owned pairs; Planning's cadence counts only its own work; Planning
  plans no slot for an owned pair. Everything else (mixes, performances, stand-alone videos) stays
  Planning's.
- **One record per release.** `release:<Spec id>` (`records.py schema release`): date, time (local
  HH:MM in `profile:channel`'s `timezone`), title (the song, not the YouTube title), `pitch_ok`,
  `pitch`, idea, status `held | committed | dropped`, `submitted_at`, `video_id` (the main video once
  out, copied from its publication, never from a proposal), `moves`, and what the
  distributor's release page showed (`distributor_state`, `albumuuid`; a listing whose state the page
  did not show is `unknown`, still listed, never released). The date is a field, so
  it can move; the key is the instance.
- **Writing it.** The first write is `records.py write release … --if-absent`; every later change is
  `records.py update --key release:<Spec id> …`, which writes only if nobody changed it meanwhile
  and retries once. A lost condition exits 4: re-read and decide.
- **Ensure the release.** Every step that needs the date reads the distributor first, then the
  record. A release the distributor lists has the distributor's date: the record is written with it,
  or updated with the earlier date in `moves`, held or committed alike. None, and the distributor
  read and not listing it → it proposes a date to the owner, writes the record, and goes on; another
  step writing it meanwhile (exit 4) → it reads and uses that one. While the distributor has not been
  read for the release, no date is proposed. This is the one rule for every release, including one
  synced onto a new revision half-way.
- **Absence of a record is not absence.** No recipe concludes that a release is not published, not
  scheduled or not submitted because no record or no publication says so: records began after the
  first releases, a video can be posted by hand, and an act's outcome can be unknown. Only the
  queue's own items and a read of the platform made by the recipe settle it; until then the status
  is "not verified".
- **The release scan** matches the channel's uploads to a release with `records.py match-uploads`,
  given the run's `list-publications` answer (`--publications-file`, required) and the memory's
  records: the song's whole title, a title with other words asked; an id another set holds (another
  release, the Mix, a refresh of this song) excluded whatever that item's state; an id this release's
  own set holds is its own whatever its title says; full or Short by the song's own length, and
  anything much longer than the song asked. A run reaches its own set and the sets of the recipes it
  declares (the Mix, a refresh recipe), never a sibling release's (a recipe cannot declare itself), so
  a sibling's videos are told apart only by title, or asked. The scan reads a `handed_off` item as
  scheduled and a published one by the visibility it records, and only after its own channel read; an
  imported or scanned item has no recorded visibility, so the channel read decides it. The scan
  records nothing from a match and asks no "is this the song?": a match only counts as out. For an
  old release (on the channel, live at the distributor, or committed with its date passed) whose set
  holds nothing of a kind (the full video, the preview, the Short, the story Shorts), the step asks
  the owner for the links, once per run a person started; each link is verified on the platform
  (the project's channel, a length and a frame that fit the role) and recorded with
  `record-publication --origin imported --outcome verified`, never proposed again. What he did not
  link when he answered is never asked again: his press is read from the chat, and the question it
  answers is the recipe's own `offer:` record, which says nothing of what went out. A release whose
  full video the queue holds is new, and nothing of it is asked. A Facebook or Instagram link is
  recorded only once Meta's adapter can verify it.
- **The date.** A release's date is occupied while it is active. Release dates are Fridays (music's
  global release day, and the day Spotify's Release Radar refreshes); the time is the project's
  `YOUTUBE_PUBLISH_TIME` (one setting for the publish hour of every recipe of the set). The owner confirms date and time where the recipe asks for it; on confirm the
  recipe re-reads the channel's active releases and asks again if the date was taken meanwhile. A
  held date is re-checked by every step that uses it; one that can no longer be reached gets a new
  proposal first.
- **The release moment.** `release_anchor:<Spec id>` holds the release's date and time as one
  instant with its offset (`records.py anchor --date --time --timezone <profile's>`), and nothing
  else: it is the one memory row the worker reads before it acts on the release set, and it holds the
  set's items when the set's copy differs (ADR-692). Every write of the release's date or time —
  ensuring the release, a new proposal of a held date, a move — writes the anchor in the same step,
  with `records.py write release_anchor` (never `update`). Every proposal and move of the set
  `release:<Spec id>` passes the row's instant as `--anchor-at`. The Mix and a refresh have none.
- **Committed.** The first proposal of the release's set (`enqueue-publications`: once the owner
  approves it, the worker acts with no run in between) or the distributor submit, whichever comes
  first, sets `committed` before it happens. A held release may move freely.
- **A move of a committed release.** The owner moves the release on the distributor by hand when the
  distributor has it; when it does not yet, the move is recorded with no distributor step. Then the
  recipe records it: `records.py update` of the release (the new date and time, the old date in
  `moves`), the anchor written again, and `ai-integration move-publication-set` with the new anchor
  and every item of the set not yet out, whichever step proposed it (`moved` with its new instant,
  `unchanged`, or `dropped`; the story Shorts recomputed by the rule that made them). A later time
  applies at once, even to what the owner approved; an earlier one waits for his approval in
  Publishing, and the recipe says so rather than calling it moved (ADR-694). A video already public is
  never re-timed, and no run re-times a video on YouTube itself.
- **State.** `records.py state` gives `active`, `lapsed` (held, and its date has passed — an
  observation: the owner may come back to it at any time), `released` (committed, its date passed,
  and an item of its own set the platform holds — `records.py state --publications` — or
  `distributor_state` `live`) or `dropped` (only the owner's stop). Nothing about a release
  is inferred from elapsed time. A lapsed or dropped release occupies no date; a dropped release's
  take counts as dropped, a lapsed one's stays taken.
- **Pitching.** Our rules, one computation (`records.py pitch-plan`), used both for what the
  creation recipe promises and for what "Pitch a Song on Spotify" does: pitches at least 21 days
  apart (days in `profile:channel`'s timezone, per project — one project is one Spotify artist); a
  pitch at least 21 days before release or not at all; Spotify's one pitch at a time (the next once
  the pitched song is out); **one reservation** — at most one release waits for a pitch
  (`pitch_reservation:channel`, written by the creation recipe with a single conditional write and no
  retry; free or live is computed). The owner decides per release (`records.py consent`: yes,
  declined, unanswered), asked only while the reservation is free; silence leaves it unanswered — a
  pitch is irreversible and silence never opts into one. The description is approved by the owner in
  the creation recipe and stored as `pitch` before the pitch; nothing drafts one in its place. The
  pitching recipe reads release records and the reservation and never writes them; it keeps its own
  `pitched:<album id>` (also a pitch the owner made by hand, once observed). The platforms' and the
  owner's timing is never estimated: the owner is shown a window [slot opens, release − 21] and the
  conditions a pitch needs; the pitching recipe observes the listing and reports what it saw.
- **Planning** reads the releases of every declared creation recipe, treats active ones as occupied
  dates, plans nothing of its own on such a date unless the owner says so, and shows them as fixed
  rows in its calendar.

### 18. A scheduled run asks nothing

A step reads the "Started by" line of `current-task.md`. Nobody is at the chat of a run a schedule
started, so the owner's decisions live in **owner steps**, and every recipe of the set that asks the
owner keeps one shape:

- **On a schedule** the owner step never asks and never waits (no `await-reply`; silence is never an
  answer). It records the pending package as its artifacts (a file the person run reads), posts it in
  its chat as a readable summary ending with the line that only Run on this step records a decision
  and a reply in this chat does not, sends one notice per pending episode (`notify --intent-key
  notice:<case>:<Project id>:<episode>` with an `open-chat` button to the step's chat — the episode,
  never the day, is in the key), and passes. The steps after it act only on recorded decisions and
  pass when there are none.
- **The owner decides with Run on the owner step.** That run presents the package with its buttons
  first (the generic "what would you like to change?" of a manual Run does not apply), re-checks the
  live state before asking, refuses a package a newer one has replaced, and waits with `await-reply
  --timeout 600`. On silence it records nothing, the package stays pending, and no second notice is
  sent. Its pass re-runs the steps that act on the decision.
- A pending item leaves its package only by the owner's decision or by an observation, never because
  time has passed. A message in an owner step's chat after the step has passed is not a decision.
- A recipe shows the owner conditions, never a forecast of a platform's timing, a scheduled fire's
  timing or the owner's pace.

### 19. Publishing goes through the queue

A video goes out only through the publishing queue (ADR-683, ADR-689). A run proposes; the owner
approves on the Publishing page; the worker acts and settles the outcome. No step of the set uploads,
schedules, re-times, unlists or deletes a video itself, and none writes a record of what went out.

- **Sets and roles.** A run proposes only into its own instance's set, its key built from the
  `Spec id` of `current-task.md`, never typed: `release:<Spec id>` (Create Music Release:
  `full-16x9`, `short-9x16`, `preview-9x16`, `story-a`, `story-b`), `mix:<Spec id>` (the Mix:
  `mix-long`), `refresh:<Spec id>:<n>` (a refresh recipe's own instance). `--label` names the set
  on the page (the song, "Night Tide · refresh 2").
- **Proposing.** `ai-integration list-destinations` (the item names a destination by its id), then
  `list-publications --set-key <own set>`, then the items, then `ai-integration enqueue-publications
  --set-key … --label … [--anchor-at <the anchor row's instant>] --items-file …`. Every field of an
  item is given (null where it has none): `destinationId`, `role`, `source` (rule 14), `metadata`,
  `links`, `timing`, `timeBinding`, `assets`, `follows`.
  - `metadata.privacy` is `public` on YouTube: its scheduler makes nothing else public, and the
    worker refuses any other at the act, after the owner approved it. `audio` is `original`.
  - `metadata.generativeAi` states what generative AI made in the item (ADR-1103): `visuals`
    (`not_generated`, `stylised_stills`, `realistic_stills`, `stylised_motion`, `realistic_motion`),
    `vocals` and `instrumental` (`generated`, `not_generated`, `absent`), each from what the step
    that made the file actually used, never from a model's name (`ai-integration ai-disclosure
    --help`). The platform derives YouTube's flag, Meta's AI label and the distributor's answer from
    it; the queue refuses `containsSyntheticMedia`. A release's or a refresh's posts state one origin
    of the song's sound (`PUBLICATION_SOUND_FACT_DIFFERS`). A distributor step declares what
    `ai-disclosure` answers for the cover art and the song's sound.
  - `source.format` is always `long` or `short`: a video item without it gets no cover.
  - `assets` name files, never upload them: each is `{runId, s3Key, role, mime}`, an artifact of a
    finished run of the same instance, so a step proposes the files earlier steps made. A video item
    carries exactly one JPEG or PNG, its cover, which the worker sets as its thumbnail after the
    video is processed (ADR-693, ADR-777). A file stored before its digest was recorded is refused
    (`PUBLICATION_ASSET_NOT_HASHED`): the step that made it runs again first (ADR-718).
  - Timing: a release's own videos (`full-16x9`, `short-9x16` at the release moment, `preview-9x16`
    before it) are `anchored`; every other item is `free`. A time is `{kind: instant, at}` with its
    offset, computed in `profile:channel`'s timezone (rule 16); a song already out goes
    `{kind: on_approval}`.
  - Texts go out as written: the worker writes no address into a text, so a description carries no
    placeholder. Which item must be on the platform before another goes is a `link` (`needs`:
    `handed_off` or `public`), not a text.
  - Titles of a release's own videos (the owner's template, 2026-12-24, after the titling research):
    a long video is "<Artist> - <Song> (Official Lyric Video)", "(Official Visualizer)" or
    "(Official Music Video)" by what it shows, the last only for a real music video; a new version of
    an old song is "<Artist> - <Song> (<Year> Version) [<Type>]", never a number. A Short is
    "<Song> — <the angle of this cut>", the artist at its end only when room allows, the song within
    its first 40 characters, each Short of a song with its own angle. The subgenre is the item's first tag, never in the title (youtube-strategy
    `channel-types.md`, "When a music-artist mix is possible"). On Instagram and Facebook the
    caption's first line is the angle, then the song's title, with 3 to 5 hashtags (at most 5, in the
    caption); the same file is
    never proposed twice to one Instagram account.
  - `metadata.playlists` names the channel's own playlists a YouTube video joins, by id and title,
    read with youtube-data `data_api.py playlists --mine`; none that fits is `[]`. A playlist is chosen by its
    stated purpose, its description. A run never creates one while proposing: the channel's
    playlists are YouTube Planning's alone to create and rename, through its channel change
    (ADR-1090, the owner's decision of 2026-12-24).
- **The proposal is the step's last act.** Nothing in the chat waits for the owner before or after
  it: he approves in Publishing (rule 9). The questions a proposing step may still ask are the
  owner's links to an old release's posts (ADR-897), the release's own date while it is held
  (ADR-692) and a project setting that is missing, asked once and saved. After the proposal the step
  says in one line how many items it proposed and that they wait for him in Publishing.
- **Again.** Only an item `fromThisStep` is the step's to replace or withdraw. One still `proposed`
  or `changes_requested` is replaced by proposing it again (the same content changes nothing), or
  withdrawn with `cancel-publications`. One the owner rejected, or cancelled himself (`cancelReason`
  `owner`), is proposed again only when he asks, naming that item in `follows` after a rejection; a
  cancel that was not his (`dropped`, `source_deleted`, `retracted`) leaves the role free. One
  approved, acting or out is left as it is.
- **Changes requested.** The owner marks an item and writes what to change in the step's chat, then
  presses Run; that run reads his message and `list-publications`, and proposes the items again. In a
  passed step's chat without a Run, a run calls no publication verb (ADR-685, point 5).
- **Saying what happened.** A run says it proposed, and that the items wait for the owner in
  Publishing. It never says a post is published or scheduled because it proposed it, and a scheduled
  run may propose: a proposal decides nothing.
- **Reading.** What went out is read with `ai-integration list-publications` (no filter: the run's
  own sets and the sets of the recipes it declares, rule 5) and youtube-records `records.py
  publications`, which reads each item as `queued`, `in_flight`, `scheduled`, `public` / `unlisted`
  / `private`, `on_platform`, `unknown` or `closed`. `in_flight` and `unknown` are never read as not
  out. Planning, Analytics, Recon and Channel Audit declare the creation recipes and read their sets
  this way; the release scan declares the Mix and a refresh recipe (rule 17).
- **A video's visibility after it is out** changes only by `propose-publication-operation`, and only
  when the owner asks for it; he approves it in Publishing. A refresh proposes no visibility change
  for the release's old set: the owner unlists an old version from the Publishing page when he
  decides to (ADR-816).
- **The release's moves** are `move-publication-set` (rule 17); an item a re-plan removes is listed
  as `dropped` in that move.
