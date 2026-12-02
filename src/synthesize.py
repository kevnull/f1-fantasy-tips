"""
synthesize.py — Send transcripts to Claude API and extract structured strategy JSON.
"""

import json
import os
import re

import anthropic

MODEL = "claude-opus-5-5"
# Opus 5.5 defaults to "medium" effort; synthesis across 7 sources benefits from more.
EFFORT = "high"
MAX_ATTEMPTS = 3
# Server-side refusal fallback: if a safety classifier declines, the API re-runs the
# request on a fallback model inside the same call instead of returning nothing.
FALLBACK_BETA = "server-side-fallback-2026-07-01"

SYSTEM_PROMPT = """You are an F1 Fantasy analyst. You will receive sources covering F1 Fantasy
strategy for a specific race weekend. Extract and synthesize the actionable strategy into structured JSON.

Sources are of two kinds:
1. YouTube transcripts from strategy channels — qualitative opinion, narrative reasoning, chip advice,
   watch-items. Treat as expert opinion; note consensus and disagreement.
2. A structured "BoxBoxF1Fantasy-ML" source — quantitative ML predictions with expected points,
   projected points, value scores, points-per-million, DNF probabilities, and 90% confidence intervals.
   Treat this as the numerical baseline. When narrator opinion conflicts with the ML numbers, mention
   both in the reasoning — do NOT silently average. In captain "reason" fields, cite ML numbers explicitly
   when available (e.g. "ML projects 27.7 exp pts, ppm 1.15, LOW risk"). If ML disagrees with narrator
   consensus, call it out ("Channels favor X but ML ranks Y higher on expected points").

Be specific and concrete — include actual driver names, prices, and reasoning.

Return ONLY valid JSON matching the schema below, no other text.

Schema:
{
  "race": "string — race name e.g. Miami GP",
  "round": number,
  "season": number,
  "sprint": boolean,
  "deadline": "string — e.g. May 2",
  "central_unknown": "string — 1-2 sentences on the key uncertainty this week",
  "meta_template": {
    "name": "string — e.g. Antonelli x2 + Mercedes + Ferrari",
    "budget_tiers": [
      {
        "budget": "string — e.g. 107.7M",
        "core": "string",
        "fills": "string",
        "optimal": boolean
      }
    ]
  },
  "captains": [
    {
      "label": "Primary | Differential",
      "name": "string — full name",
      "acronym": "string — 3-letter e.g. ANT",
      "price": "string — e.g. ~16.5M",
      "team": "string",
      "team_colour": "string — hex without #, from OpenF1",
      "reason": "string"
    }
  ],
  "btier": {
    "buy": [
      {"name": "string", "acronym": "string", "price": "string", "team_colour": "string", "note": "string"}
    ],
    "consider": [
      {"name": "string", "acronym": "string", "price": "string", "team_colour": "string", "note": "string"}
    ],
    "avoid": ["string"]
  },
  "chips": [
    {
      "name": "string — e.g. Wildcard",
      "rec": "use | save | maybe",
      "reason": "string"
    }
  ],
  "watch_items": ["string"],
  "arc": "string — 1 paragraph on how this race sets up the next 1-2",
  "sources": [
    {"channel": "string", "title": "string", "url": "string"}
  ]
}"""




# ---------------------------------------------------------------------------
# Output schema
#
# Sent to the API as a structured-output schema (output_config.format), so the
# response is constrained to this shape. validate_strategy() then re-checks it
# client-side, plus the rules the API schema can't express (hex colours,
# 3-letter acronyms, non-empty lists, at least one optimal tier).
# ---------------------------------------------------------------------------

def _obj(props: dict) -> dict:
    return {
        "type": "object",
        "properties": props,
        "required": list(props),
        "additionalProperties": False,
    }


_STR = {"type": "string"}
_PLAYER = _obj({
    "name": _STR,
    "acronym": _STR,
    "price": _STR,
    "team_colour": _STR,
    "note": _STR,
})

STRATEGY_SCHEMA = _obj({
    "race": _STR,
    "round": {"type": "integer"},
    "season": {"type": "integer"},
    "sprint": {"type": "boolean"},
    "deadline": _STR,
    "central_unknown": _STR,
    "meta_template": _obj({
        "name": _STR,
        "budget_tiers": {"type": "array", "items": _obj({
            "budget": _STR,
            "core": _STR,
            "fills": _STR,
            "optimal": {"type": "boolean"},
        })},
    }),
    "captains": {"type": "array", "items": _obj({
        "label": {"type": "string", "enum": ["Primary", "Differential"]},
        "name": _STR,
        "acronym": _STR,
        "price": _STR,
        "team": _STR,
        "team_colour": _STR,
        "reason": _STR,
    })},
    "btier": _obj({
        "buy": {"type": "array", "items": _PLAYER},
        "consider": {"type": "array", "items": _PLAYER},
        "avoid": {"type": "array", "items": _STR},
    }),
    "chips": {"type": "array", "items": _obj({
        "name": _STR,
        "rec": {"type": "string", "enum": ["use", "save", "maybe"]},
        "reason": _STR,
    })},
    "watch_items": {"type": "array", "items": _STR},
    "arc": _STR,
    "sources": {"type": "array", "items": _obj({
        "channel": _STR,
        "title": _STR,
        "url": _STR,
    })},
})

_HEX = re.compile(r"^[0-9A-Fa-f]{6}$")
_ACRONYM = re.compile(r"^[A-Z]{3}$")
_JSON_TYPES = {"string": str, "integer": int, "boolean": bool, "array": list, "object": dict}


def _check_schema(value, schema: dict, path: str, errors: list[str]) -> None:
    """Minimal JSON Schema check covering the subset STRATEGY_SCHEMA uses."""
    t = schema["type"]
    py = _JSON_TYPES[t]
    # bool is a subclass of int in Python; don't accept True as a round number.
    if not isinstance(value, py) or (t == "integer" and isinstance(value, bool)):
        errors.append(f"{path}: expected {t}, got {type(value).__name__}")
        return
    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{path}: {value!r} not one of {schema['enum']}")
    if t == "object":
        for key in schema["required"]:
            if key not in value:
                errors.append(f"{path}.{key}: missing")
        for key, v in value.items():
            if key in schema["properties"]:
                _check_schema(v, schema["properties"][key], f"{path}.{key}", errors)
            elif not key.startswith("_"):  # _source_hash etc. are added locally
                errors.append(f"{path}.{key}: unexpected field")
    elif t == "array":
        for i, item in enumerate(value):
            _check_schema(item, schema["items"], f"{path}[{i}]", errors)


def validate_strategy(data) -> list[str]:
    """Return a list of human-readable problems; empty list means valid."""
    errors: list[str] = []
    _check_schema(data, STRATEGY_SCHEMA, "$", errors)
    if errors:
        return errors  # semantic checks below assume the shape is right

    if not data["captains"]:
        errors.append("$.captains: must list at least one captain")
    elif not any(c["label"] == "Primary" for c in data["captains"]):
        errors.append("$.captains: no 'Primary' captain")

    players = [("captains", c) for c in data["captains"]]
    players += [("btier.buy", p) for p in data["btier"]["buy"]]
    players += [("btier.consider", p) for p in data["btier"]["consider"]]
    for where, p in players:
        if not _ACRONYM.match(p["acronym"]):
            errors.append(f"$.{where} {p['name']!r}: acronym {p['acronym']!r} is not 3 uppercase letters")
        if not _HEX.match(p["team_colour"]):
            errors.append(f"$.{where} {p['name']!r}: team_colour {p['team_colour']!r} is not 6-digit hex without '#'")

    tiers = data["meta_template"]["budget_tiers"]
    if not tiers:
        errors.append("$.meta_template.budget_tiers: empty")
    elif not any(t["optimal"] for t in tiers):
        errors.append("$.meta_template.budget_tiers: no tier marked optimal")

    for key in ("race", "central_unknown", "arc", "deadline"):
        if not data[key].strip():
            errors.append(f"$.{key}: empty")
    if not data["chips"]:
        errors.append("$.chips: empty")
    if not data["sources"]:
        errors.append("$.sources: empty")
    return errors


# ---------------------------------------------------------------------------
# API call
# ---------------------------------------------------------------------------

class SynthesisError(RuntimeError):
    pass


def _build_user_message(transcripts: list[dict], race_name: str) -> str:
    transcript_block = ""
    for t in transcripts:
        transcript_block += f"\n\n--- {t['channel']}: {t['title']} ---\n"
        transcript_block += f"URL: {t['url']}\n"
        # Truncate very long transcripts to keep the prompt bounded
        text = t["transcript_text"]
        if len(text) > 8000:
            text = text[:8000] + "... [truncated]"
        transcript_block += text

    return f"""Race: {race_name} GP

Transcripts:
{transcript_block}

Extract the F1 Fantasy strategy for {race_name} from these transcripts and return the structured JSON."""


def _call(client: anthropic.Anthropic, user_message: str, retry_note: str | None):
    content = [{"type": "text", "text": user_message}]
    if retry_note:
        content.append({"type": "text", "text": retry_note})

    with client.beta.messages.stream(
        model=MODEL,
        max_tokens=32000,
        system=SYSTEM_PROMPT,
        messages=[{"role": "user", "content": content}],
        thinking={"type": "adaptive"},
        output_config={
            "effort": EFFORT,
            "format": {"type": "json_schema", "schema": STRATEGY_SCHEMA},
        },
        betas=[FALLBACK_BETA],
        fallbacks="default",
    ) as stream:
        return stream.get_final_message()


def _parse(message) -> tuple[dict | None, list[str]]:
    """Turn a response into (data, errors). errors is empty on success."""
    if message.stop_reason == "refusal":
        category = getattr(message.stop_details, "category", None) if message.stop_details else None
        return None, [f"model refused (category={category})"]
    if message.stop_reason == "max_tokens":
        return None, ["response hit max_tokens and was cut off"]

    raw = "".join(b.text for b in message.content if b.type == "text").strip()
    # Structured outputs shouldn't emit code fences, but strip them defensively.
    raw = re.sub(r"^```[a-z]*\n?|\n?```$", "", raw)
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        return None, [f"invalid JSON: {e}"]
    return data, validate_strategy(data)


def synthesize(transcripts: list[dict], race_name: str) -> dict:
    """
    Call Claude API with transcript content and return validated strategy JSON.

    Retries up to MAX_ATTEMPTS times when the response is cut off, refused, or
    fails validate_strategy(); each retry tells the model what was wrong.

    Args:
        transcripts: list of {channel, title, url, transcript_text}
        race_name: e.g. "Miami"

    Returns:
        Parsed strategy dict

    Raises:
        SynthesisError if no attempt produced valid output.
    """
    client = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])
    user_message = _build_user_message(transcripts, race_name)

    retry_note = None
    errors: list[str] = []
    for attempt in range(1, MAX_ATTEMPTS + 1):
        print(f"Calling Claude API ({MODEL}, effort={EFFORT}), attempt {attempt}/{MAX_ATTEMPTS}...")
        message = _call(client, user_message, retry_note)
        if message.model != MODEL:
            print(f"  served by fallback model {message.model}")
        data, errors = _parse(message)
        if not errors:
            return data
        print(f"  attempt {attempt} rejected: {len(errors)} problem(s)")
        for e in errors[:10]:
            print(f"    - {e}")
        retry_note = (
            "A previous attempt at this task was rejected for these reasons:\n"
            + "\n".join(f"- {e}" for e in errors[:20])
            + "\nReturn a corrected, complete JSON object."
        )

    raise SynthesisError(
        f"No valid strategy after {MAX_ATTEMPTS} attempts. Last problems:\n"
        + "\n".join(f"- {e}" for e in errors[:20])
    )


if __name__ == "__main__":
    import sys
    from fetch import fetch_transcripts

    race = sys.argv[1] if len(sys.argv) > 1 else "Miami"
    transcripts = fetch_transcripts(race)
    result = synthesize(transcripts, race)
    print(json.dumps(result, indent=2))
