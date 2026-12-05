"""
main.py — Orchestrator. Run this to generate docs/index.html.

Usage:
    python src/main.py --race Miami
    python src/main.py --race "Miami" --skip-fetch  # use cached transcripts
    python src/main.py --race "Miami" --skip-synthesize  # use cached strategy.json
"""

import argparse
import datetime as dt
import hashlib
import json
import os
import sys
from pathlib import Path

# Add src/ to path when run from repo root
sys.path.insert(0, str(Path(__file__).parent))

from fetch import fetch_transcripts
from synthesize import synthesize
from render import render
from archive import save as save_archive, render_all as render_archive_all, migrate as migrate_archive
from boxbox import fetch_boxbox_source
import openf1

TRANSCRIPT_DIR = "transcripts"
STRATEGY_CACHE = "data/strategy.json"
OUTPUT_PATH = "docs/index.html"


def _hash_sources(transcripts: list[dict], race: str) -> str:
    """Stable hash over (race, sorted video_ids, transcript text). Race included so
    re-running for a different GP with stale transcripts still re-synthesizes."""
    h = hashlib.sha256()
    h.update(race.lower().encode())
    for t in sorted(transcripts, key=lambda x: x["video_id"]):
        h.update(b"\0")
        h.update(t["video_id"].encode())
        h.update(b"\0")
        h.update(t["transcript_text"].encode())
    return h.hexdigest()


def resolve_meeting(race: str | None, today: dt.date | None = None) -> dict | None:
    """OpenF1 meeting for --race (or the current race weekend if omitted). None if
    OpenF1 is unreachable or the name doesn't match exactly one meeting."""
    today = today or dt.date.today()
    try:
        if race:
            return openf1.find_meeting(race, today.year)
        return openf1.current_meeting(today)
    except Exception as e:
        print(f"[warn] OpenF1 lookup failed: {e}")
        return None


def stamp_strategy(strategy: dict, meeting: dict | None) -> dict:
    """Race identity + lineup deadline come from OpenF1, never from the model."""
    if meeting is None:
        meeting = openf1.meeting_for(strategy)
    if meeting is None:
        print("[warn] No OpenF1 meeting; race name, round and deadline are the model's guesses.")
        return strategy
    openf1.stamp(strategy, meeting)
    print(f"[openf1] {strategy['race']} · {strategy['season']} R{strategy['round']} · "
          f"deadline {strategy.get('deadline')}")
    return strategy


def main():
    parser = argparse.ArgumentParser(description="Generate F1 Fantasy tips page")
    parser.add_argument("--race", default=None, help="Race name e.g. Miami, Monaco, Canada (auto-detected from OpenF1 if omitted)")
    parser.add_argument("--skip-fetch", action="store_true", help="Reuse existing transcripts")
    parser.add_argument("--skip-synthesize", action="store_true", help="Reuse cached strategy.json")
    parser.add_argument("--render-only", action="store_true", help="Skip fetch + synthesize, just render from cached strategy.json")
    parser.add_argument("--force-synthesize", action="store_true", help="Re-synthesize even if source hash matches cache")
    args = parser.parse_args()

    meeting = None
    if not args.render_only:
        meeting = resolve_meeting(args.race)
        if meeting:
            print(f"[openf1] Race: {meeting.get('meeting_name')} (round {meeting['round']})")
            # Search YouTube with OpenF1's name so the archive key and titles agree.
            args.race = args.race or openf1.short_name(meeting)
        elif not args.race:
            print("[error] Could not auto-detect race from OpenF1; pass --race explicitly.")
            sys.exit(1)

    print(f"\n=== F1 Fantasy Tips Generator — {args.race} GP ===\n")

    if args.render_only:
        if not Path(STRATEGY_CACHE).exists():
            print(f"[error] --render-only requires {STRATEGY_CACHE} to exist.")
            sys.exit(1)
        with open(STRATEGY_CACHE) as f:
            strategy = json.load(f)
        print(f"[render-only] Loaded {STRATEGY_CACHE}")
        # Backfill OpenF1 identity/deadline on strategies made before it was stamped,
        # and bring old archive files onto season+round IDs. Both no-ops once done.
        if not strategy.get("meeting_key") or not strategy.get("deadline_utc"):
            stamp_strategy(strategy, None)
            if strategy.get("meeting_key"):
                Path(STRATEGY_CACHE).write_text(json.dumps(strategy, indent=2, ensure_ascii=False) + "\n")
        if not migrate_archive():
            print("[warn] Archive migration incomplete; see messages above.")
        render(strategy, output_path=OUTPUT_PATH)
        render_archive_all()
        print(f"\nDone. Open: {OUTPUT_PATH}")
        return

    # Step 1: Fetch transcripts
    if args.skip_fetch and Path(TRANSCRIPT_DIR).exists():
        print(f"[skip] Using cached transcripts in {TRANSCRIPT_DIR}/")
        # Reconstruct transcript list from cached VTT files
        from fetch import parse_vtt, CHANNELS
        transcripts = []
        for vtt in sorted(Path(TRANSCRIPT_DIR).glob("*.en.vtt")):
            text = parse_vtt(str(vtt))
            transcripts.append({
                "channel": "cached",
                "video_id": vtt.stem.replace(".en", ""),
                "title": vtt.stem,
                "url": f"https://www.youtube.com/watch?v={vtt.stem.replace('.en','')}",
                "transcript_text": text,
            })
    else:
        transcripts = fetch_transcripts(args.race, output_dir=TRANSCRIPT_DIR)

    # Fail loudly rather than synthesize from a thin or stale source set. A non-zero exit
    # makes refresh.sh send the failure alert and leaves the last good page in place.
    min_needed = int(os.environ.get("F1_MIN_TRANSCRIPTS", "3"))
    if not args.skip_fetch and len(transcripts) < min_needed:
        print(f"[error] Only {len(transcripts)} {args.race} transcript(s) fetched "
              f"(need {min_needed}; set F1_MIN_TRANSCRIPTS to change). "
              f"Downloads failed or videos aren't up yet. Not updating the page.")
        sys.exit(1)
    if not transcripts:
        print("[error] No transcripts fetched. Exiting.")
        sys.exit(1)

    # Append BoxBoxF1Fantasy ML predictions as an additional structured source.
    # Failure is non-fatal — ML source is a bonus, not a dependency.
    bb = fetch_boxbox_source(args.race)
    if bb:
        transcripts.append(bb)

    # Step 2: Synthesize (skip if source hash matches cached strategy)
    source_hash = _hash_sources(transcripts, args.race)
    cached_strategy = None
    if Path(STRATEGY_CACHE).exists():
        try:
            with open(STRATEGY_CACHE) as f:
                cached_strategy = json.load(f)
        except json.JSONDecodeError:
            cached_strategy = None

    if args.skip_synthesize and cached_strategy is not None:
        print(f"[skip] Using cached strategy from {STRATEGY_CACHE}")
        strategy = cached_strategy
    elif (not args.force_synthesize
          and cached_strategy is not None
          and cached_strategy.get("_source_hash") == source_hash):
        print(f"[cache hit] Source set unchanged ({source_hash[:12]}); skipping Claude API call.")
        strategy = cached_strategy
    else:
        strategy = synthesize(transcripts, args.race)
        strategy["_source_hash"] = source_hash
        Path(STRATEGY_CACHE).parent.mkdir(parents=True, exist_ok=True)
        with open(STRATEGY_CACHE, "w") as f:
            json.dump(strategy, f, indent=2)
        print(f"Strategy saved to {STRATEGY_CACHE}")

    # Step 3: Stamp OpenF1 identity + deadline (also on cache hits, so deadlines
    # pick up session-time changes), save to archive, render.
    stamp_strategy(strategy, meeting)
    with open(STRATEGY_CACHE, "w") as f:
        json.dump(strategy, f, indent=2, ensure_ascii=False)
    archive_path = save_archive(strategy)
    if archive_path:
        print(f"Archived to {archive_path}")
    render(strategy, output_path=OUTPUT_PATH)
    render_archive_all()
    print(f"\nDone. Open: {OUTPUT_PATH}")


if __name__ == "__main__":
    main()
