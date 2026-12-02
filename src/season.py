"""
season.py — The one place to edit each season: circuits + race calendar.

Every lookup that used to live in its own file (circuit coordinates + map in
render.py, racingpass names in overtakes.py, the season fallback in archive.py,
the title boost in fetch.py) reads from here.

NEW SEASON CHECKLIST
  1. Add any new venue to CIRCUITS (ids: github.com/bacinger/f1-circuits, f1-locations.json).
  2. Add a CALENDAR[<year>] list, one row per round.
  3. Bump SEASON.
  Keep old seasons' lists: archived pages for that year still look them up.

CIRCUITS fields
  geo        bacinger circuit id → circuit map (None = no map)
  lat, lng   used for the weather forecast
  overtakes  circuit name exactly as racingpass.net lists it in
             data/cache/overtakes.json (None = no data yet → no badge)

CALENDAR row fields
  round, race_date (Sunday, YYYY-MM-DD), name, circuit (CIRCUITS key),
  sprint, aliases — lowercase words that identify the race in a name like
  "Hungarian GP" or "São Paulo Grand Prix" (accents are stripped before matching;
  matched as whole words, longest alias wins).
"""

import re
import unicodedata
from datetime import date

SEASON = 2027

CIRCUITS = {
    "sakhir":      {"geo": "bh-2002", "lat":  26.031, "lng":   50.512, "overtakes": "Sakhir GP"},
    "sepang":      {"geo": "my-1999", "lat":   2.761, "lng":  101.738, "overtakes": "Sepang"},
    "jeddah":      {"geo": "sa-2021", "lat":  21.632, "lng":   39.104, "overtakes": "Jeddah"},
    "melbourne":   {"geo": "au-1953", "lat": -37.846, "lng":  144.970, "overtakes": "Albert Park"},
    "suzuka":      {"geo": "jp-1962", "lat":  34.844, "lng":  136.534, "overtakes": "Suzuka"},
    "shanghai":    {"geo": "cn-2004", "lat":  31.340, "lng":  121.221, "overtakes": "Shanghai"},
    "miami":       {"geo": "us-2022", "lat":  25.958, "lng":  -80.239, "overtakes": "Miami"},
    "imola":       {"geo": "it-1953", "lat":  44.341, "lng":   11.713, "overtakes": "Imola"},
    "montreal":    {"geo": "ca-1978", "lat":  45.506, "lng":  -73.525, "overtakes": "Montreal"},
    "monaco":      {"geo": "mc-1929", "lat":  43.737, "lng":    7.429, "overtakes": "Monaco"},
    "portimao":    {"geo": "pt-2008", "lat":  37.232, "lng":   -8.628, "overtakes": "Algarve"},
    "barcelona":   {"geo": "es-1991", "lat":  41.569, "lng":    2.259, "overtakes": "Catalunya"},
    "madrid":      {"geo": "es-2026", "lat":  40.471, "lng":   -3.620, "overtakes": None},  # new 2026, no racingpass row yet
    "silverstone": {"geo": "gb-1948", "lat":  52.072, "lng":   -1.017, "overtakes": "Silverstone"},
    "spielberg":   {"geo": "at-1969", "lat":  47.223, "lng":   14.761, "overtakes": "Red Bull Ring"},
    "spa":         {"geo": "be-1925", "lat":  50.436, "lng":    5.971, "overtakes": "Spa Francorchamps"},
    "budapest":    {"geo": "hu-1986", "lat":  47.583, "lng":   19.250, "overtakes": "Hungaroring"},
    "zandvoort":   {"geo": "nl-1948", "lat":  52.389, "lng":    4.541, "overtakes": "Zandvoort"},
    "monza":       {"geo": "it-1922", "lat":  45.621, "lng":    9.290, "overtakes": "Monza"},
    "baku":        {"geo": "az-2016", "lat":  40.369, "lng":   49.842, "overtakes": "Baku"},
    "istanbul":    {"geo": "tr-2005", "lat":  40.958, "lng":   29.412, "overtakes": "Istanbul Park"},
    "singapore":   {"geo": "sg-2008", "lat":   1.291, "lng":  103.859, "overtakes": "Marina Bay"},
    "austin":      {"geo": "us-2012", "lat":  30.135, "lng":  -97.633, "overtakes": "Cota"},
    "mexico_city": {"geo": "mx-1962", "lat":  19.402, "lng":  -99.091, "overtakes": "Mexico City"},
    "sao_paulo":   {"geo": "br-1940", "lat": -23.702, "lng":  -46.698, "overtakes": "Interlagos"},
    "las_vegas":   {"geo": "us-2023", "lat":  36.116, "lng": -115.168, "overtakes": "Las Vegas"},
    "lusail":      {"geo": "qa-2004", "lat":  25.490, "lng":   51.454, "overtakes": "Losail"},
    "yas_marina":  {"geo": "ae-2009", "lat":  24.471, "lng":   54.601, "overtakes": "Abu Dhabi"},
}

# Shared alias sets so the 2026 and 2027 rows stay in sync.
_A = {
    "bahrain":     ["bahrain", "sakhir"],
    "saudi":       ["saudi arabia", "saudi arabian", "saudi", "jeddah"],
    "australia":   ["australia", "australian", "melbourne", "albert park"],
    "japan":       ["japan", "japanese", "suzuka"],
    "china":       ["china", "chinese", "shanghai"],
    "miami":       ["miami"],
    "canada":      ["canada", "canadian", "montreal"],
    "monaco":      ["monaco"],
    "portugal":    ["portugal", "portuguese", "portimao", "algarve"],
    "spain_mad":   ["spain", "spanish", "madrid", "madring"],
    "britain":     ["great britain", "britain", "british", "silverstone", "uk", "united kingdom"],
    "austria":     ["austria", "austrian", "red bull ring", "spielberg"],
    "belgium":     ["belgium", "belgian", "spa"],
    "hungary":     ["hungary", "hungarian", "hungaroring", "budapest"],
    "italy":       ["italy", "italian", "monza"],
    "azerbaijan":  ["azerbaijan", "baku"],
    "turkey":      ["turkey", "turkish", "turkiye", "istanbul"],
    "singapore":   ["singapore", "marina bay"],
    "usa":         ["united states", "usa", "us", "austin", "cota"],
    "mexico":      ["mexico", "mexican", "mexico city"],
    "brazil":      ["brazil", "brazilian", "sao paulo", "interlagos"],
    "las_vegas":   ["las vegas", "vegas"],
    "qatar":       ["qatar", "qatari", "lusail", "losail"],
    "abu_dhabi":   ["abu dhabi", "yas marina"],
}

CALENDAR = {
    # Official 2027 calendar, announced 16 Sep 2026 (formula1.com).
    # 24 rounds, 10 sprints. race_date = Sunday.
    2027: [
        {"round":  1, "race_date": "2027-03-14", "name": "Bahrain Grand Prix",       "circuit": "sakhir",      "sprint": True,  "aliases": _A["bahrain"]},
        {"round":  2, "race_date": "2027-03-21", "name": "Saudi Arabian Grand Prix", "circuit": "jeddah",      "sprint": False, "aliases": _A["saudi"]},
        {"round":  3, "race_date": "2027-04-04", "name": "Australian Grand Prix",    "circuit": "melbourne",   "sprint": True,  "aliases": _A["australia"]},
        {"round":  4, "race_date": "2027-04-11", "name": "Japanese Grand Prix",      "circuit": "suzuka",      "sprint": True,  "aliases": _A["japan"]},
        {"round":  5, "race_date": "2027-04-18", "name": "Chinese Grand Prix",       "circuit": "shanghai",    "sprint": False, "aliases": _A["china"]},
        {"round":  6, "race_date": "2027-05-02", "name": "Miami Grand Prix",         "circuit": "miami",       "sprint": False, "aliases": _A["miami"]},
        {"round":  7, "race_date": "2027-05-23", "name": "Canadian Grand Prix",      "circuit": "montreal",    "sprint": True,  "aliases": _A["canada"]},
        {"round":  8, "race_date": "2027-06-06", "name": "Monaco Grand Prix",        "circuit": "monaco",      "sprint": True,  "aliases": _A["monaco"]},
        {"round":  9, "race_date": "2027-06-20", "name": "Portuguese Grand Prix",    "circuit": "portimao",    "sprint": False, "aliases": _A["portugal"]},
        {"round": 10, "race_date": "2027-07-04", "name": "British Grand Prix",       "circuit": "silverstone", "sprint": True,  "aliases": _A["britain"]},
        {"round": 11, "race_date": "2027-07-11", "name": "Austrian Grand Prix",      "circuit": "spielberg",   "sprint": False, "aliases": _A["austria"]},
        {"round": 12, "race_date": "2027-07-25", "name": "Belgian Grand Prix",       "circuit": "spa",         "sprint": False, "aliases": _A["belgium"]},
        {"round": 13, "race_date": "2027-08-01", "name": "Hungarian Grand Prix",     "circuit": "budapest",    "sprint": False, "aliases": _A["hungary"]},
        {"round": 14, "race_date": "2027-09-05", "name": "Italian Grand Prix",       "circuit": "monza",       "sprint": True,  "aliases": _A["italy"]},
        {"round": 15, "race_date": "2027-09-12", "name": "Spanish Grand Prix",       "circuit": "madrid",      "sprint": False, "aliases": _A["spain_mad"]},
        {"round": 16, "race_date": "2027-09-26", "name": "Azerbaijan Grand Prix",    "circuit": "baku",        "sprint": False, "aliases": _A["azerbaijan"]},
        {"round": 17, "race_date": "2027-10-03", "name": "Turkish Grand Prix",       "circuit": "istanbul",    "sprint": False, "aliases": _A["turkey"]},
        {"round": 18, "race_date": "2027-10-10", "name": "Singapore Grand Prix",     "circuit": "singapore",   "sprint": False, "aliases": _A["singapore"]},
        {"round": 19, "race_date": "2027-10-24", "name": "United States Grand Prix", "circuit": "austin",      "sprint": False, "aliases": _A["usa"]},
        {"round": 20, "race_date": "2027-10-31", "name": "Mexico City Grand Prix",   "circuit": "mexico_city", "sprint": False, "aliases": _A["mexico"]},
        {"round": 21, "race_date": "2027-11-07", "name": "São Paulo Grand Prix",     "circuit": "sao_paulo",   "sprint": True,  "aliases": _A["brazil"]},
        {"round": 22, "race_date": "2027-11-20", "name": "Las Vegas Grand Prix",     "circuit": "las_vegas",   "sprint": False, "aliases": _A["las_vegas"]},  # Saturday-night race
        {"round": 23, "race_date": "2027-12-05", "name": "Qatar Grand Prix",         "circuit": "lusail",      "sprint": True,  "aliases": _A["qatar"]},
        {"round": 24, "race_date": "2027-12-12", "name": "Abu Dhabi Grand Prix",     "circuit": "yas_marina",  "sprint": True,  "aliases": _A["abu_dhabi"]},
    ],

    # 2026 — kept only so archived 2026 pages keep their map, weather and badge.
    # Venues as run (Bahrain moved to Sepang; Barcelona + Madrid + Zandvoort + Imola fallback).
    # Rounds/dates/sprints left out: archive JSON carries its own.
    2026: [
        {"name": "Bahrain Grand Prix (Sepang)", "circuit": "sepang",      "aliases": _A["bahrain"] + ["sepang", "malaysia", "malaysian"]},
        {"name": "Saudi Arabian Grand Prix",   "circuit": "jeddah",      "aliases": _A["saudi"]},
        {"name": "Australian Grand Prix",      "circuit": "melbourne",   "aliases": _A["australia"]},
        {"name": "Japanese Grand Prix",        "circuit": "suzuka",      "aliases": _A["japan"]},
        {"name": "Chinese Grand Prix",         "circuit": "shanghai",    "aliases": _A["china"]},
        {"name": "Miami Grand Prix",           "circuit": "miami",       "aliases": _A["miami"]},
        {"name": "Emilia Romagna Grand Prix",  "circuit": "imola",       "aliases": ["emilia romagna", "imola"]},
        {"name": "Canadian Grand Prix",        "circuit": "montreal",    "aliases": _A["canada"]},
        {"name": "Monaco Grand Prix",          "circuit": "monaco",      "aliases": _A["monaco"]},
        {"name": "Barcelona Grand Prix",       "circuit": "barcelona",   "aliases": ["barcelona", "catalunya", "barcelona catalunya"]},
        {"name": "Spanish Grand Prix",         "circuit": "madrid",      "aliases": _A["spain_mad"]},
        {"name": "Austrian Grand Prix",        "circuit": "spielberg",   "aliases": _A["austria"]},
        {"name": "British Grand Prix",         "circuit": "silverstone", "aliases": _A["britain"]},
        {"name": "Belgian Grand Prix",         "circuit": "spa",         "aliases": _A["belgium"]},
        {"name": "Hungarian Grand Prix",       "circuit": "budapest",    "aliases": _A["hungary"]},
        {"name": "Dutch Grand Prix",           "circuit": "zandvoort",   "aliases": ["netherlands", "dutch", "zandvoort"]},
        {"name": "Italian Grand Prix",         "circuit": "monza",       "aliases": _A["italy"]},
        {"name": "Azerbaijan Grand Prix",      "circuit": "baku",        "aliases": _A["azerbaijan"]},
        {"name": "Singapore Grand Prix",       "circuit": "singapore",   "aliases": _A["singapore"]},
        {"name": "United States Grand Prix",   "circuit": "austin",      "aliases": _A["usa"]},
        {"name": "Mexico City Grand Prix",     "circuit": "mexico_city", "aliases": _A["mexico"]},
        {"name": "São Paulo Grand Prix",       "circuit": "sao_paulo",   "aliases": _A["brazil"]},
        {"name": "Las Vegas Grand Prix",       "circuit": "las_vegas",   "aliases": _A["las_vegas"]},
        {"name": "Qatar Grand Prix",           "circuit": "lusail",      "aliases": _A["qatar"]},
        {"name": "Abu Dhabi Grand Prix",       "circuit": "yas_marina",  "aliases": _A["abu_dhabi"]},
    ],
}


def _norm(s: str) -> str:
    """'São Paulo GP (Interlagos)' -> 'sao paulo interlagos'."""
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()
    s = re.sub(r"\b(grand prix|gp)\b", " ", s)
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return " ".join(s.split())


def races(season: int | None = None) -> list[dict]:
    """Calendar rows for a season (falls back to SEASON if the year isn't in the table)."""
    return CALENDAR.get(int(season) if season else SEASON) or CALENDAR[SEASON]


def find_race(race_name: str, season: int | None = None) -> dict | None:
    """Match a free-form race name ('Hungarian GP', 'Bahrain GP (at Sepang, Malaysia)')
    to a calendar row. Returns the row merged with its circuit fields, or None."""
    hay = f" {_norm(race_name or '')} "
    if not hay.strip(): return None
    best, best_len = None, 0
    for row in races(season):
        for alias in row["aliases"]:
            a = _norm(alias)
            if len(a) > best_len and f" {a} " in hay:
                best, best_len = row, len(a)
    if not best: return None
    return {**CIRCUITS[best["circuit"]], **best}


def current_race(today: date | None = None) -> dict | None:
    """The race whose weekend owns `today`: race day + 4 days of recap, then flip to next.
    None (caller falls back to OpenF1) if this year's rows are undated, so the
    table never skips ahead to next season while this one is still running."""
    today = today or date.today()
    for yr in (today.year, today.year + 1):
        rows = CALENDAR.get(yr, [])
        dated = [r for r in rows if r.get("race_date")]
        if rows and not dated:
            return None
        for r in sorted(dated, key=lambda r: r["race_date"]):
            if date.fromisoformat(r["race_date"]).toordinal() + 4 >= today.toordinal():
                return {**CIRCUITS[r["circuit"]], **r, "season": yr}
    return None


def season_circuit_names(season: int | None = None) -> set[str]:
    """racingpass circuit names for every race in the season (for the overtake ranking)."""
    return {CIRCUITS[r["circuit"]]["overtakes"] for r in races(season)
            if CIRCUITS[r["circuit"]]["overtakes"]}


if __name__ == "__main__":
    # Sanity check: every row points at a known circuit, rounds are 1..N, sprint count.
    for yr, rows in sorted(CALENDAR.items()):
        for r in rows:
            assert r["circuit"] in CIRCUITS, f"{yr} {r['name']}: unknown circuit {r['circuit']}"
        rounds = [r["round"] for r in rows if "round" in r]
        if rounds:
            assert rounds == list(range(1, len(rows) + 1)), f"{yr}: rounds not 1..N"
        sprints = sum(1 for r in rows if r.get("sprint"))
        print(f"{yr}: {len(rows)} races, {sprints} sprints")
        for r in rows:
            c = CIRCUITS[r["circuit"]]
            print(f"  {r.get('round', '-'):>2}  {r.get('race_date', ''):10}  {r['name']:28} "
                  f"{'S' if r.get('sprint') else ' '}  map={c['geo'] or '-':8} overtakes={c['overtakes'] or '-'}")
