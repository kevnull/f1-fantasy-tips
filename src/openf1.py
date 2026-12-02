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


def meetings(season: int) -> list[dict]:
    """Championship meetings for a season, sorted by date, each with a 'round' key.
    Raises on network failure (callers decide whether that's fatal)."""
    if season in _failed:
        raise RuntimeError(f"OpenF1 unreachable earlier this run ({_failed[season]})")
    if season not in _meetings_cache:
        try:
            raw = _get(f"meetings?year={season}")
        except Exception as e:
            _failed[season] = str(e)  # don't retry once per archive file
            raise
        ms = [m for m in raw if _is_race_meeting(m)]
        ms.sort(key=lambda m: m.get("date_start") or "")
        for i, m in enumerate(ms, 1):
            m["round"] = i
        _meetings_cache[season] = ms
    return _meetings_cache[season]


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
        return next((m for m in ms if m["meeting_key"] == strategy["meeting_key"]), None)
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
        strategy.update(dl)
    return strategy
