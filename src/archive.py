"""
archive.py — Persist each race's strategy and re-render historical pages.

Layout on disk:
    data/archive/{season}-{round:02d}-{slug}.json   committed strategy snapshots,
                                        one per OpenF1 meeting (season + round)
    docs/index.html                     latest race
    docs/{season}/{slug}/index.html     per-race archive pages
    docs/archive.html                   index listing all archived races
"""

import json
import re
import sys
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import openf1
from render import render

ARCHIVE_DIR = Path("data/archive")
DOCS_DIR    = Path("docs")
ARCHIVE_INDEX = DOCS_DIR / "archive.html"

MONTH_ABBREV = ["", "Jan", "Feb", "Mar", "Apr", "May", "Jun",
                "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]

# OpenF1 returns FIA/IOC-style 3-letter codes; regional indicator emoji need ISO alpha-2.
ALPHA3_TO_ALPHA2 = {
    "AUS": "AU", "CHN": "CN", "JPN": "JP", "BRN": "BH", "SAU": "SA",
    "USA": "US", "CAN": "CA", "MON": "MC", "ESP": "ES", "AUT": "AT",
    "GBR": "GB", "BEL": "BE", "HUN": "HU", "NED": "NL", "ITA": "IT",
    "AZE": "AZ", "SGP": "SG", "MEX": "MX", "BRA": "BR", "QAT": "QA",
    "UAE": "AE", "FRA": "FR", "GER": "DE", "TUR": "TR", "POR": "PT",
    "RUS": "RU", "MAL": "MY", "VIE": "VN",
}

def _flag(country_code: str | None) -> str:
    """Country code (2- or 3-letter) -> 🇺🇸 style emoji. Empty on unknown/bad input."""
    if not country_code: return ""
    cc = country_code.upper()
    if len(cc) == 3:
        cc = ALPHA3_TO_ALPHA2.get(cc, "")
    if len(cc) != 2 or not cc.isalpha():
        return ""
    return chr(0x1F1E6 + ord(cc[0]) - ord("A")) + chr(0x1F1E6 + ord(cc[1]) - ord("A"))


def _short_date(iso: str) -> str:
    """'2026-05-24T14:00:00+00:00' -> 'May 24, 2026'. Empty on parse failure."""
    if not iso: return ""
    try:
        d = datetime.fromisoformat(iso.replace("Z", "+00:00")).date()
    except ValueError:
        try:
            d = date.fromisoformat(iso[:10])
        except ValueError:
            return ""
    return f"{MONTH_ABBREV[d.month]} {d.day}, {d.year}"


def _legacy_slug(race_name: str) -> str:
    """Pre-OpenF1 slug scheme, kept only to recognise old file names."""
    return re.sub(r"[^a-z0-9]+", "-", race_name.lower().strip()).strip("-")


def archive_path(strategy: dict) -> Path:
    """data/archive/{season}-{round:02d}-{slug}.json. Season + round is the identity."""
    return ARCHIVE_DIR / f"{strategy['season']}-{int(strategy['round']):02d}-{strategy['slug']}.json"


def _same_race(a: dict, b: dict) -> bool:
    if a.get("meeting_key") and a.get("meeting_key") == b.get("meeting_key"):
        return True
    return (a.get("season"), a.get("round")) == (b.get("season"), b.get("round"))


def save(strategy: dict) -> Path | None:
    """Write strategy to its season+round archive file, replacing any other file
    for the same race. Refuses strategies that weren't stamped from OpenF1, since
    their round/name come from the model and are how duplicates got in."""
    if not strategy.get("meeting_key") or not strategy.get("round"):
        print("  [archive] Not archiving: no OpenF1 meeting or season.py round for this race. "
              "Re-run when OpenF1 is reachable.")
        return None
    p = archive_path(strategy)
    legacy = set(strategy.get("legacy_slugs") or [])
    for f in ARCHIVE_DIR.glob("*.json") if ARCHIVE_DIR.exists() else []:
        try:
            other = json.loads(f.read_text())
        except json.JSONDecodeError:
            continue
        if f == p:  # overwriting this race's own file: keep its redirect history
            legacy |= set(other.get("legacy_slugs") or [])
            continue
        if _same_race(strategy, other):
            old_slug = other.get("slug") or _legacy_slug(other.get("race", f.stem))
            legacy |= set(other.get("legacy_slugs") or []) | {old_slug}
            f.unlink()
            print(f"  [archive] Replaced {f.name} (same race)")
    legacy.discard(strategy["slug"])
    if legacy:
        strategy["legacy_slugs"] = sorted(legacy)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(strategy, indent=2, ensure_ascii=False) + "\n")
    return p


def migrate(dry_run: bool = False) -> bool:
    """Stamp every archive file with OpenF1 identity + deadline and rename it to the
    season+round scheme. Idempotent. Returns False if any file couldn't be resolved
    or two files claim the same race (nothing is written in that case)."""
    if not ARCHIVE_DIR.exists():
        return True
    plan: dict[tuple, list] = {}
    ok = True
    for f in sorted(ARCHIVE_DIR.glob("*.json")):
        try:
            s = json.loads(f.read_text())
        except json.JSONDecodeError:
            print(f"  [migrate] {f.name}: invalid JSON, skipped")
            ok = False
            continue
        m = openf1.meeting_for(s)
        if not m:
            print(f"  [migrate] {f.name}: no OpenF1 meeting for {s.get('race')!r}")
            ok = False
            continue
        old_slug = s.get("slug") or _legacy_slug(s.get("race", f.stem))
        before = (s.get("round"), s.get("deadline"))
        openf1.stamp(s, m)
        if old_slug != s["slug"]:
            s["legacy_slugs"] = sorted(set(s.get("legacy_slugs") or []) | {old_slug})
        plan.setdefault((s["season"], s["round"]), []).append((f, s, before))

    for key, items in sorted(plan.items()):
        if len(items) > 1:
            ok = False
            print(f"  [migrate] DUPLICATE {key[0]} R{key[1]}: {[f.name for f, _, _ in items]}")
            continue
        f, s, before = items[0]
        dest = archive_path(s)
        print(f"  [migrate] {f.name} -> {dest.name} | R{before[0]}->R{s['round']} "
              f"| {before[1]!r} -> {s.get('deadline')!r}")

    if not ok or dry_run:
        return ok
    for f, s, _ in (v[0] for v in plan.values()):
        dest = archive_path(s)
        new_text = json.dumps(s, indent=2, ensure_ascii=False) + "\n"
        if dest != f:
            f.unlink()
        if not dest.exists() or dest.read_text() != new_text:
            dest.write_text(new_text)
    return True


def list_archive() -> list[dict]:
    """Archived strategies, newest race first, one per (season, round)."""
    if not ARCHIVE_DIR.exists(): return []
    by_race: dict[tuple, dict] = {}
    for f in sorted(ARCHIVE_DIR.glob("*.json")):
        try:
            s = json.loads(f.read_text())
        except json.JSONDecodeError:
            continue
        season = s.get("season") or openf1.DEFAULT_SEASON
        meeting = openf1.meeting_for(s) or {}
        rnd = meeting.get("round") or s.get("round") or 0
        race = openf1.display_name(meeting) if meeting else s.get("race", f.stem)
        # Model-written round numbers collide (2026 had several), so only trust OpenF1's key.
        key = (season, meeting.get("meeting_key") or s.get("meeting_key") or f.stem)
        if key in by_race:
            print(f"  [archive] {f.name} duplicates {by_race[key]['path'].name}; "
                  f"run `python src/archive.py migrate`")
            continue
        by_race[key] = {
            "season":   season,
            "round":    rnd,
            "race":     race,
            "deadline": s.get("deadline", ""),
            "slug":     s.get("slug") or (openf1.slug(meeting) if meeting else _legacy_slug(race)),
            "legacy_slugs": s.get("legacy_slugs") or [],
            "path":     f,
            "date":     _short_date(meeting.get("date_start") or ""),
            "sort_key": meeting.get("date_start") or f"{rnd:03d}",
            "flag":     _flag(meeting.get("country_code")),
        }
    entries = list(by_race.values())
    entries.sort(key=lambda e: (e["season"], e["sort_key"]), reverse=True)
    return entries


def archive_html_path(season: int, race_slug: str) -> Path:
    return DOCS_DIR / str(season) / race_slug / "index.html"


def render_archive_pages(force: bool = False) -> int:
    """Render every archived strategy to docs/{season}/{slug}/index.html if the
    JSON is newer than the HTML (or force=True). Returns count of rendered pages."""
    n = 0
    for e in list_archive():
        out = archive_html_path(e["season"], e["slug"])
        if not force and out.exists() and out.stat().st_mtime >= e["path"].stat().st_mtime:
            continue
        strategy = json.loads(e["path"].read_text())
        render(strategy, output_path=str(out), is_archive=True)
        n += 1
    for e in list_archive():
        for old in e["legacy_slugs"]:
            _write_redirect(archive_html_path(e["season"], old), f"../{e['slug']}/")
    return n


def _write_redirect(path: Path, target: str) -> None:
    """Old per-race URLs (pre season+round IDs, or a removed duplicate) forward to the canonical page."""
    html = (f'<!DOCTYPE html><html><head><meta charset="UTF-8">'
            f'<meta http-equiv="refresh" content="0; url={target}">'
            f'<link rel="canonical" href="{target}"><title>Moved</title></head>'
            f'<body><a href="{target}">This race moved here.</a></body></html>')
    if path.exists() and path.read_text() == html:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(html)


def render_index() -> Path:
    """Generate docs/archive.html listing every archived race."""
    entries = list_archive()
    rows = ""
    for e in entries:
        href = f"{e['season']}/{e['slug']}/"
        flag = f'<span class="ar-flag">{e["flag"]}</span>' if e["flag"] else ""
        meta = e["date"] or f'{e["season"]}'
        rows += (
            f'<a class="ar-row" href="{href}">'
            f'{flag}'
            f'<span class="ar-race">{e["race"]}</span>'
            f'<span class="ar-meta">{meta}</span>'
            f'</a>'
        )

    html = f"""<!DOCTYPE html>
<html lang="en"><head>
<meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>F1 Fantasy — All races</title>
<style>
*{{box-sizing:border-box;margin:0;padding:0}}
body{{font-family:-apple-system,BlinkMacSystemFont,'Inter','Segoe UI',Helvetica,Arial,sans-serif;background:#fff;color:#111;padding:1.25rem;line-height:1.4;-webkit-font-smoothing:antialiased}}
@media(prefers-color-scheme:dark){{body{{background:#0a0a0a;color:#f0f0f0}}}}
.page{{max-width:680px;margin:0 auto}}
.title{{font-size:24px;font-weight:600;letter-spacing:-.02em;margin-bottom:.25rem}}
.subtitle{{font-size:13px;color:#888;margin-bottom:1.5rem}}
.back{{display:inline-block;font-size:12px;color:#888;text-decoration:none;margin-bottom:1rem}}
.back:hover{{color:#333}}
@media(prefers-color-scheme:dark){{.back:hover{{color:#fff}}}}
.ar-row{{display:flex;align-items:baseline;gap:.75rem;padding:.85rem 1rem;border:.5px solid #e0e0e0;border-radius:10px;margin-bottom:6px;text-decoration:none;color:inherit;transition:background .1s}}
.ar-row:hover{{background:#fafafa}}
@media(prefers-color-scheme:dark){{.ar-row{{border-color:#333}} .ar-row:hover{{background:#1a1a1a}}}}
.ar-flag{{font-size:18px;line-height:1;min-width:22px;text-align:center}}
.ar-race{{font-size:15px;font-weight:600;flex:1}}
.ar-meta{{font-size:11.5px;color:#888;white-space:nowrap}}
.empty{{font-size:13px;color:#888;text-align:center;padding:2rem 0}}
</style></head><body><div class="page">
<a class="back" href="./">← Latest race</a>
<div class="title">All races</div>
<div class="subtitle">{len(entries)} archived race{'s' if len(entries) != 1 else ''}</div>
{rows or '<div class="empty">No archived races yet.</div>'}
</div></body></html>"""

    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    ARCHIVE_INDEX.write_text(html)
    return ARCHIVE_INDEX


def render_all() -> None:
    """Render every archive page + the index."""
    n = render_archive_pages()
    p = render_index()
    print(f"Archive: rendered {n} race page(s); index → {p}")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "render"
    if cmd == "seed":
        # Seed from current data/strategy.json
        s = json.loads(Path("data/strategy.json").read_text())
        p = save(s)
        print(f"Seeded archive: {p}")
    elif cmd in ("migrate", "check"):
        # check = dry-run migrate; non-zero exit on unresolved files or duplicate races.
        ok = migrate(dry_run=(cmd == "check"))
        print("OK" if ok else "FAILED")
        sys.exit(0 if ok else 1)
    render_all()
