# F1 Fantasy Tips — Public Site

Generates a race-week strategy page for F1 Fantasy, synthesized from YouTube transcripts. Deploys to GitHub Pages via GitHub Actions.

## How it works

1. `src/fetch.py` — finds latest race-week videos on the 5 trusted channels, downloads VTT transcripts via yt-dlp
2. `src/synthesize.py` — sends transcripts to Claude API, returns structured JSON (template, captains, B-tier, chips, watch items, arc, sources)
3. `src/render.py` — fetches OpenF1 driver data (photos, team colors), renders `docs/index.html` from the synthesis JSON
4. `src/main.py` — orchestrates the above, accepts `--race` arg
5. `src/openf1.py` — race identity and lineup deadline. After synthesis, `stamp()` overwrites `race`, `season`, `round`, `meeting_key`, `slug`, `sprint`, `deadline`, `deadline_utc`, `deadline_session` with OpenF1 values. The model's race label is kept as `race_label`.

## Archive IDs

- Files are `data/archive/{season}-{round:02d}-{slug}.json`. Season + round (OpenF1 meeting order, testing excluded) is the identity, so re-running a race overwrites its file instead of adding one.
- Fallback: when OpenF1 is unreachable or has no meetings for the year yet (typical until pre-season testing), `openf1.meetings()` builds them from `season.py`'s CALENDAR rows (round, name, sprint, race_date). Those stamps carry `meeting_key: "cal-{season}-{round}"`, `identity_source: "season.py"` and no deadline; the next run with OpenF1 re-matches them by name and fills the deadline. CI runs `python src/openf1.py check-calendar` to flag any round/name/sprint disagreement between the two.
- `archive.save()` refuses strategies with no meeting from either source (nothing archived, page still renders).
- Old/duplicate URLs live in `legacy_slugs` and render as redirect stubs under `docs/{season}/{old-slug}/`.
- `python src/archive.py check` dry-runs the migration and fails on duplicates; `migrate` applies it. `--render-only` (the Pages workflow) runs `migrate` automatically.
- Lineup lock: start of Qualifying, or start of the Sprint on sprint weekends.

**GitHub Actions only renders + deploys** (uses `--render-only`). It does NOT fetch or synthesize, because YouTube blocks the runner IPs for transcript downloads ("Sign in to confirm you're not a bot"). Fetch + synthesize must run locally.

## Local refresh (race week)

```bash
set -a; source .env; set +a
.venv/bin/python src/main.py --race "Miami"   # fetch + synthesize + render
git add data/strategy.json docs/index.html
git commit -m "Refresh strategy: Miami GP"
git push   # triggers Pages re-render + deploy
```

Automated daily at 16:00 by launchd (`com.kevnull.f1-fantasy-tips.refresh`) running `scripts/refresh.sh` from `~/Development/f1-fantasy-tips`. Logs: `~/Library/Logs/f1-fantasy-tips/refresh.log`. The script rebuilds `.venv` if Homebrew removed its Python, and failures exit non-zero and push an ntfy alert.

## Render-only (no API calls)

```bash
.venv/bin/python src/main.py --render-only    # uses cached data/strategy.json
```

## Refresh overtake ranking (a few times per season)

```bash
.venv/bin/python src/overtakes.py refresh     # re-scrapes racingpass.net
git add data/cache/overtakes.json
git commit -m "Refresh overtake ranking"
```

The data only updates when racingpass posts new race stats. Render won't auto-fetch — if `data/cache/overtakes.json` is missing, the badge silently skips.

## Channels

| Channel | URL | Focus |
|---------|-----|-------|
| ZachGP | https://www.youtube.com/@ZachGP22/videos | Best teams, initial thoughts |
| FanAmp | https://www.youtube.com/@FanAmp/videos | Best lineups, final picks |
| ReinFantasy | https://www.youtube.com/@ReinFantasy/videos | Team selection, strategy |
| FormulaFantasyHub | https://www.youtube.com/@formulafantasyhub/videos | Rob's team selection |
| F1FantasyPolePosition | https://www.youtube.com/@f1fantasypoleposition/videos | Refresh, transfer targets, team selection |

## Transcript method

Always use yt-dlp. Do NOT use Claude in Chrome for transcripts.

```bash
yt-dlp --write-auto-sub --sub-lang en-orig --skip-download -o "transcripts/%(id)s" VIDEO_URL
```

Use `en-orig`, not `en`: plain `en` can resolve to YouTube's auto-translated track, which gets HTTP 429. `fetch.py` falls back to `en` with `--sleep-subtitles 61` and always saves as `<id>.en.vtt`.

VTT files land in `transcripts/`. `fetch.py` parses them to plain text (deduplicates repeated caption lines).

## Pricing note

The F1 Fantasy API blocks server-side requests (TLS fingerprinting). Current prices can't be fetched programmatically. Two options:
- Prices come from synthesized transcripts (YouTubers mention them)
- Override manually in `data/prices.json` each week

## Deployment

- GitHub Pages serves from `docs/` on `main` branch
- GitHub Actions commits updated `docs/index.html` after each run
- Set `ANTHROPIC_API_KEY` in repo Settings → Secrets → Actions

## Key facts (update each season)

- Constructor standings 2026: Mercedes 1st, Ferrari 2nd, McLaren 3rd
- Lineup deadline: start of Qualifying; on sprint weekends, start of the Sprint (taken from OpenF1 session times)
- Price mechanics: 3-race rolling average
