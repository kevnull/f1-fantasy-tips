"""
openf1.py — Race identity and lineup deadlines from OpenF1.

Everything that says *which* race a strategy belongs to (season, round, canonical
name, URL slug, sprint flag) and *when* lineups lock comes from here, not from
the model's reading of transcripts. Two strategies for the same meeting always
resolve to the same (season, round), so the archive can't hold duplicates.

Lineup lock (F1 Fantasy): start of Qualifying on a normal weekend, start of the
Sprint race on a sprint weekend.
"""

import json
import re
import unicodedata
import urllib.request
from datetime import date, datetime, timedelta, timezone

API = "https://api.openf1.org/v1"
UA = {"User-Agent": "f1-fantasy-tips/1.0"}

DEFAULT_SEASON = 2026  # only for old strategy files with no season field

_meetings_cache: dict[int, list[dict]] = {}
_sessions_cache: dict[int, list[dict]] = {}
_failed: dict[int, str] = {}

# Words that carry no identity in a race name.
_STOP = {"grand", "prix", "gp", "at", "in", "the", "of", "formula", "f1", "2026", "2027"}
# Demonym / nickname → word OpenF1 uses in meeting_name, location or country_name.
_ALIASES = {
    "spanish": "spain", "austrian": "austria", "british": "britain", "hungarian": "hungary",
    "belgian": "belgium", "dutch": "netherlands", "italian": "italy", "mexican": "mexico",
    "brazilian": "brazil", "canadian": "canada", "australian": "australia",
    "japanese": "japan", "chinese": "china", "saudi": "saudi", "azerbaijani": "azerbaijan",
    "portuguese": "portugal", "turkish": "turkey", "malaysian": "malaysia",
    "emilian": "emilia", "monegasque": "monaco", "qatari": "qatar", "us": "united",
    "cota": "austin", "vegas": "vegas", "silverstone": "britain", "spa": "belgium",
    "monza": "italy", "interlagos": "paulo", "sao": "paulo",
}


def _get(path: str) -> list[dict]:
    req = urllib.request.Request(f"{API}/{path}", headers=UA)
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.load(r)


def _fold(s: str) -> str:
    """'São Paulo' -> 'sao paulo'."""
    return unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()


def slugify(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", _fold(s)).strip("-")


def _is_race_meeting(m: dict) -> bool:
    name = (m.get("meeting_name") or "").lower()
    if "testing" in name or "shakedown" in name:
        return False
    if m.get("is_cancelled"):
        return False
    return True


def _calendar_meetings(season: int) -> list[dict]:
    """Fallback meetings from season.py's hand-kept calendar (rows with a round).
    Used when OpenF1 is unreachable or has no meetings for the year yet (it usually
    lists a season only from pre-season testing). No session times, so no deadline."""
    try:
        import season as cal
    except ImportError:
        return []
    rows = [r for r in cal.CALENDAR.get(season, []) if r.get("round")]
    out = []
    for r in sorted(rows, key=lambda r: r["round"]):
        fp1 = ""
        if r.get("race_date"):
            fp1 = (date.fromisoformat(r["race_date"]) - timedelta(days=2)).isoformat() + "T00:00:00+00:00"
        out.append({
            "meeting_key": f"cal-{season}-{r['round']:02d}",
            "meeting_name": r["name"],
            "location": " ".join(r.get("aliases") or []),
            "year": season,
            "date_start": fp1,
            "round": r["round"],
            "sprint": bool(r.get("sprint")),
            "source": "season.py",
        })
    return out


def meetings(season: int) -> list[dict]:
    """Championship meetings for a season, sorted by date, each with a 'round' key.
    OpenF1 first; season.py's calendar when OpenF1 fails or has nothing for the year.
    Raises only if both are unavailable (callers decide whether that's fatal)."""
    if season in _meetings_cache:
        return _meetings_cache[season]
    ms, err = [], None
    if season not in _failed:
        try:
            ms = [m for m in _get(f"meetings?year={season}") if _is_race_meeting(m)]
        except Exception as e:
            _failed[season] = err = str(e)  # don't retry once per archive file
    else:
        err = _failed[season]
    if ms:
        ms.sort(key=lambda m: m.get("date_start") or "")
        for i, m in enumerate(ms, 1):
            m["round"] = i
            m["source"] = "openf1"
    else:
        ms = _calendar_meetings(season)
        if not ms:
            raise RuntimeError(f"OpenF1 {'unreachable (' + err + ')' if err else 'has no meetings'} "
                               f"for {season}, and season.py has no rounds for it")
        print(f"  [openf1] Using season.py calendar for {season} "
              f"({'OpenF1 unreachable' if err else 'OpenF1 has no meetings yet'}); deadlines unknown")
    _meetings_cache[season] = ms
    return ms


def sessions(meeting_key: int) -> list[dict]:
    if meeting_key not in _sessions_cache:
        ss = _get(f"sessions?meeting_key={meeting_key}")
        ss.sort(key=lambda s: s.get("date_start") or "")
        _sessions_cache[meeting_key] = ss
    return _sessions_cache[meeting_key]


def short_name(m: dict) -> str:
    """'Mexico City Grand Prix' -> 'Mexico City' (what fetch.py matches titles against)."""
    name = m.get("meeting_name") or m.get("location") or ""
    return re.sub(r"\s*Grand Prix$", "", name).strip()


def display_name(m: dict) -> str:
    """'Mexico City Grand Prix' -> 'Mexico City GP'."""
    return f"{short_name(m)} GP"


def slug(m: dict) -> str:
    """URL slug for a meeting: 'mexico-city-gp', 'sao-paulo-gp'."""
    return slugify(display_name(m))


def _tokens(s: str) -> list[str]:
    toks = [t for t in re.split(r"[^a-z0-9]+", _fold(s)) if t and t not in _STOP]
    return [_ALIASES.get(t, t) for t in toks]


def _hay(m: dict) -> list[str]:
    fields = ("meeting_name", "meeting_official_name", "location", "country_name", "circuit_short_name")
    return _tokens(" ".join(str(m.get(f) or "") for f in fields))


def _tok_match(t: str, hay: list[str]) -> bool:
    # Exact only: prefix matching would tie 'austria' with 'australia'. Demonyms go through _ALIASES.
    return t in hay


def find_meeting(race_name: str, season: int) -> dict | None:
    """Best OpenF1 meeting for a free-text race name ('Spanish GP (Madrid)',
    'Mexican Grand Prix'). Scores each meeting by how many name tokens it contains,
    preferring the meeting_name itself. None if nothing matches or the best score ties."""
    toks = _tokens(race_name)
    if not toks:
        return None
    scored = []
    for m in meetings(season):
        hay = _hay(m)
        name_hay = _tokens(m.get("meeting_name") or "")
        hits = sum(_tok_match(t, hay) for t in toks)
        name_hits = sum(_tok_match(t, name_hay) for t in toks)
        if hits:
            scored.append((hits, name_hits, m))
    if not scored:
        return None
    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
    if len(scored) > 1 and scored[0][:2] == scored[1][:2]:
        names = [s[2].get("meeting_name") for s in scored[:3]]
        print(f"  [openf1] Ambiguous race name {race_name!r}: {names}")
        return None
    return scored[0][2]


def meeting_for(strategy: dict) -> dict | None:
    """Meeting a saved strategy belongs to: by meeting_key if stamped, else by name.
    None (with a printed reason) if OpenF1 is unreachable or nothing matches."""
    season = strategy.get("season") or DEFAULT_SEASON
    try:
        ms = meetings(season)
    except Exception as e:
        print(f"  [openf1] meetings fetch failed for {season}: {e}")
        return None
    if strategy.get("meeting_key"):
        hit = next((m for m in ms if m["meeting_key"] == strategy["meeting_key"]), None)
        if hit:
            return hit
        # Stamped from the other source (season.py fallback vs OpenF1): match by name.
    return find_meeting(strategy.get("race", ""), season)


def current_meeting(today: date | None = None) -> dict:
    """Meeting whose race weekend is today or next. A weekend 'owns' today through
    Sunday + 2 days of recap. Falls back to the season's last meeting."""
    today = today or date.today()
    ms = meetings(today.year)
    if not ms:
        raise RuntimeError(f"OpenF1 returned no meetings for {today.year}")

    def race_day(m: dict) -> date:
        end = (m.get("date_end") or m.get("date_start") or "")[:10]
        if not end:
            return date.max
        d = date.fromisoformat(end)
        # Older OpenF1 rows have no date_end; date_start is FP1 → race ~+2 days.
        return d if m.get("date_end") else d + timedelta(days=2)

    upcoming = [m for m in ms if race_day(m) + timedelta(days=2) >= today]
    return upcoming[0] if upcoming else ms[-1]


def lock_session(meeting_key: int) -> dict | None:
    """The session whose start locks lineups: Sprint on sprint weekends, else Qualifying."""
    ss = sessions(meeting_key)
    by_name = {(s.get("session_name") or "").lower(): s for s in ss}
    return by_name.get("sprint") or by_name.get("qualifying")


def _fmt_deadline(start_utc: datetime, gmt_offset: str | None, session_name: str) -> str:
    """'Sat Nov 8, 14:00 UTC (Sat 11:00 local) · Sprint start'."""
    utc = start_utc.astimezone(timezone.utc)
    s = f"{utc:%a %b} {utc.day}, {utc:%H:%M} UTC"
    m = re.match(r"^(-)?(\d{1,2}):(\d{2})", gmt_offset or "")
    if m:
        delta = timedelta(hours=int(m.group(2)), minutes=int(m.group(3)))
        local = utc + (-delta if m.group(1) else delta)
        s += f" ({local:%a %H:%M} local)"  # weekday: Vegas locks Fri night local, Sat UTC
    return f"{s} · {session_name} start"


def deadline(meeting: dict) -> dict | None:
    """{'deadline', 'deadline_utc', 'deadline_session', 'sprint'} or None if sessions are unknown."""
    if meeting.get("source") == "season.py":
        return {"sprint": meeting["sprint"]}  # no session times in the table
    try:
        ss = sessions(meeting["meeting_key"])
    except Exception as e:
        print(f"  [openf1] sessions fetch failed: {e}")
        return None
    sprint = any((s.get("session_name") or "").lower() == "sprint" for s in ss)
    lock = lock_session(meeting["meeting_key"])
    if not lock or not lock.get("date_start"):
        return {"sprint": sprint} if ss else None
    start = datetime.fromisoformat(lock["date_start"].replace("Z", "+00:00"))
    name = lock.get("session_name") or "Qualifying"
    return {
        "deadline": _fmt_deadline(start, lock.get("gmt_offset") or meeting.get("gmt_offset"), name),
        "deadline_utc": start.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
        "deadline_session": name,
        "sprint": sprint,
    }


def stamp(strategy: dict, meeting: dict) -> dict:
    """Overwrite identity + deadline fields on a strategy with OpenF1's values.
    Keeps the model's own race label as 'race_label' for reference."""
    season = int((meeting.get("year") or (meeting.get("date_start") or "0000")[:4]))
    if strategy.get("race") and strategy["race"] != display_name(meeting):
        strategy.setdefault("race_label", strategy["race"])
    strategy.update({
        "season": season,
        "round": meeting["round"],
        "meeting_key": meeting["meeting_key"],
        "race": display_name(meeting),
        "slug": slug(meeting),
    })
    dl = deadline(meeting)
    if dl:
        if "deadline_utc" not in dl:
            # Don't keep a model-guessed deadline next to a calendar-only stamp.
            for k in ("deadline", "deadline_utc", "deadline_session"):
                strategy.pop(k, None)
        strategy.update(dl)
    strategy["identity_source"] = meeting.get("source", "openf1")
    return strategy


def check_calendar(season: int) -> bool:
    """CI check: season.py's rounds, names and sprint flags agree with OpenF1.
    Passes (with a note) when either side has nothing for the season yet."""
    cal = _calendar_meetings(season)
    try:
        live = [m for m in _get(f"meetings?year={season}") if _is_race_meeting(m)]
    except Exception as e:
        print(f"  [calendar] OpenF1 unreachable ({e}); skipped")
        return True
    if not cal or not live:
        print(f"  [calendar] {season}: season.py rows={len(cal)}, OpenF1 meetings={len(live)}; nothing to compare")
        return True
    live.sort(key=lambda m: m.get("date_start") or "")
    for i, m in enumerate(live, 1):
        m["round"] = i
        m["source"] = "openf1"
    _meetings_cache[season] = live  # find_meeting below matches against OpenF1
    ok = True
    if len(cal) != len(live):
        print(f"  [calendar] {season}: season.py has {len(cal)} rounds, OpenF1 has {len(live)}")
        ok = False
    for row in cal:
        hit = find_meeting(row["meeting_name"], season)
        if not hit or hit["round"] != row["round"]:
            print(f"  [calendar] season.py R{row['round']} {row['meeting_name']!r} -> OpenF1 "
                  f"{hit and ('R' + str(hit['round']) + ' ' + hit.get('meeting_name', ''))!r}")
            ok = False
            continue
        try:
            ss = sessions(hit["meeting_key"])
        except Exception:
            continue
        sprint = any((x.get("session_name") or "").lower() == "sprint" for x in ss)
        if ss and sprint != row["sprint"]:
            print(f"  [calendar] R{row['round']} {row['meeting_name']}: sprint OpenF1={sprint} "
                  f"season.py={row['sprint']}")
            ok = False
    print(f"  [calendar] {season}: {'agrees' if ok else 'DISAGREES'} with OpenF1")
    return ok


if __name__ == "__main__":
    import sys
    yr = int(sys.argv[2]) if len(sys.argv) > 2 else date.today().year
    if len(sys.argv) > 1 and sys.argv[1] == "check-calendar":
        ok = all(check_calendar(y) for y in (yr, yr + 1))
        sys.exit(0 if ok else 1)
    print("usage: python src/openf1.py check-calendar [year]")
