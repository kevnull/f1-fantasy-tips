"""
fetch.py — Find and download race-week YouTube transcripts via yt-dlp.

Usage:
    from fetch import fetch_transcripts
    transcripts = fetch_transcripts(race_name="Miami", output_dir="transcripts")
"""

import os
import re
import subprocess
import json
import time
from pathlib import Path
from datetime import datetime, timedelta

CHANNELS = [
    {"name": "ZachGP",               "url": "https://www.youtube.com/@ZachGP22/videos"},
    {"name": "FanAmp",               "url": "https://www.youtube.com/@FanAmp/videos"},
    {"name": "ReinFantasy",          "url": "https://www.youtube.com/@ReinFantasy/videos"},
    {"name": "FormulaFantasyHub",    "url": "https://www.youtube.com/@formulafantasyhub/videos"},
    {"name": "F1FantasyPolePosition","url": "https://www.youtube.com/@f1fantasypoleposition/videos"},
    {"name": "LF1FantasyStrategy",   "url": "https://www.youtube.com/@LF1FantasyStrategy/videos"},
    {"name": "BoxBoxF1Fantasy",      "url": "https://www.youtube.com/@BoxBoxF1Fantasy/videos"},
]

YTDLP = os.environ.get("YTDLP_PATH", "yt-dlp")


def list_recent_videos(channel_url: str, max_results: int = 15, retries: int = 2) -> list[dict]:
    """Return a list of {id, title} for the most recent videos on a channel."""
    for attempt in range(retries + 1):
        result = subprocess.run(
            [YTDLP, "--flat-playlist", "--print", "%(id)s\t%(title)s", "--no-warnings",
             "--playlist-end", str(max_results), channel_url],
            capture_output=True, text=True, timeout=60
        )
        videos = []
        for line in result.stdout.strip().splitlines():
            parts = line.split("\t", 1)
            if len(parts) == 2:
                videos.append({"id": parts[0], "title": parts[1]})
        if videos:
            return videos
        if attempt < retries:
            time.sleep(2 + attempt * 3)
    return []


def score_video(title: str, race_name: str) -> int:
    """Score a video title for relevance to the current race. Higher = more relevant."""
    title_lower = title.lower()
    race_lower = race_name.lower()
    score = 0
    if race_lower in title_lower:
        score += 10
    if any(w in title_lower for w in ["team selection", "final thoughts", "best team", "transfer"]):
        score += 5
    if any(w in title_lower for w in ["2026", "f1 fantasy", "fantasy f1"]):
        score += 3
    if any(w in title_lower for w in ["tips", "picks", "lineup", "advice", "refresh"]):
        score += 2
    return score


def _run_ytdlp_subs(video_id: str, out_path: Path, lang: str, extra: list[str] | None = None):
    return subprocess.run(
        [YTDLP, "--write-auto-sub", "--sub-lang", lang, "--skip-download", "--no-warnings",
         *(extra or []),
         "-o", str(out_path / "%(id)s"), f"https://www.youtube.com/watch?v={video_id}"],
        capture_output=True, text=True, timeout=240,
    )


def download_transcript(video_id: str, output_dir: str) -> str | None:
    """Download auto-generated English transcript for a video. Returns path to VTT file.

    Requests the original-language track (`en-orig`) first. Plain `en` can resolve to an
    auto-*translated* track (timedtext `tlang=en`), which YouTube rate-limits with HTTP 429
    (yt-dlp issues #13770, #13831). If `en-orig` isn't offered, fall back to `en` with the
    ~60s pre-download wait the yt-dlp maintainers report clears the 429.
    The result is always stored as `<id>.en.vtt` so caching and --skip-fetch keep working.
    """
    out_path = Path(output_dir)
    out_path.mkdir(parents=True, exist_ok=True)
    vtt_file = out_path / f"{video_id}.en.vtt"

    if vtt_file.exists():
        print(f"  [cache] {video_id}")
        return str(vtt_file)

    attempts = [
        ("en-orig", []),
        ("en", ["--sleep-subtitles", "61"]),
    ]
    stderr = ""
    for lang, extra in attempts:
        result = _run_ytdlp_subs(video_id, out_path, lang, extra)
        stderr = result.stderr
        got = out_path / f"{video_id}.{lang}.vtt"
        if got.exists():
            if got != vtt_file:
                got.replace(vtt_file)
            return str(vtt_file)

    print(f"  [warn] No transcript for {video_id}: {stderr.strip()[-300:]}")
    return None


def parse_vtt(filepath: str) -> str:
    """Parse a VTT file to clean deduplicated plain text."""
    with open(filepath, "r", encoding="utf-8") as f:
        content = f.read()

    lines = content.split("\n")
    text_lines = []
    seen = set()

    for line in lines:
        line = line.strip()
        if not line:
            continue
        if line.startswith("WEBVTT") or line.startswith("NOTE"):
            continue
        if re.match(r"^[\d:.,\s]+-->", line) or re.match(r"^\d+$", line):
            continue
        # Strip VTT tags like <00:01:23.456><c>text</c>
        line = re.sub(r"<[^>]+>", "", line).strip()
        if line and line not in seen:
            seen.add(line)
            text_lines.append(line)

    return " ".join(text_lines)


def fetch_transcripts(race_name: str, output_dir: str = "transcripts") -> list[dict]:
    """
    For each channel, find the best race-week video and download its transcript.

    Returns a list of:
        {channel, video_id, title, url, transcript_text}
    """
    results = []

    for channel in CHANNELS:
        print(f"\n[{channel['name']}] Listing videos...")
        try:
            videos = list_recent_videos(channel["url"])
        except Exception as e:
            print(f"  [error] {e}")
            continue

        if not videos:
            print("  [warn] No videos found")
            continue

        # Score and pick best match; for F1FantasyPolePosition grab top 3 (they post multiple per race)
        scored = sorted(videos, key=lambda v: score_video(v["title"], race_name), reverse=True)
        top_n = 3 if channel["name"] in ("F1FantasyPolePosition", "BoxBoxF1Fantasy") else 1
        picks = [v for v in scored if score_video(v["title"], race_name) > 0][:top_n]

        # Fall back to most recent if no race-specific match
        if not picks:
            picks = scored[:1]
            print(f"  [warn] No race-specific video found, using most recent: {picks[0]['title']}")

        for video in picks:
            print(f"  → {video['title']} ({video['id']})")
            vtt_path = download_transcript(video["id"], output_dir)
            if not vtt_path:
                continue
            text = parse_vtt(vtt_path)
            results.append({
                "channel": channel["name"],
                "video_id": video["id"],
                "title": video["title"],
                "url": f"https://www.youtube.com/watch?v={video['id']}",
                "transcript_text": text,
            })

    print(f"\nFetched {len(results)} transcripts.")
    return results


if __name__ == "__main__":
    import sys
    race = sys.argv[1] if len(sys.argv) > 1 else "Miami"
    results = fetch_transcripts(race)
    for r in results:
        print(f"\n{'='*60}")
        print(f"{r['channel']} — {r['title']}")
        print(r["transcript_text"][:500])
