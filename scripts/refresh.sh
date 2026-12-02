#!/bin/bash
# Daily refresh: fetch transcripts, synthesize, render, commit, push, notify.
# Invoked by ~/Library/LaunchAgents/com.kevnull.f1-fantasy-tips.refresh.plist.

REPO="/Users/kevnull/Development/f1-fantasy-tips"
cd "$REPO" || exit 1

# Make Homebrew tools (yt-dlp, git) findable when launchd starts us with a minimal PATH.
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"

# Load ANTHROPIC_API_KEY, NTFY_TOPIC, NTFY_EMAIL, etc.
set -a
# shellcheck disable=SC1091
source .env
set +a

echo "=== $(date '+%Y-%m-%d %H:%M:%S %Z') refresh starting ==="

# Capture the full run's output so we can send the tail of it on failure.
TMP_LOG="$(mktemp -t f1-refresh.XXXXXX)"
trap 'rm -f "$TMP_LOG"' EXIT

push_ntfy() {
  # Push-only notification (no email — Gmail handles email separately).
  [[ -z "${NTFY_TOPIC:-}" ]] && return 0
  local title="$1" body="$2" tag="${3:-checkered_flag}"
  curl -fsS --max-time 15 \
    -H "Title: ${title}" \
    -H "Tags: ${tag}" \
    -H "Click: https://kevnull.github.io/f1-fantasy-tips/" \
    --data-binary "${body}" \
    "https://ntfy.sh/${NTFY_TOPIC}" >/dev/null \
    || echo "[warn] ntfy push failed"
}

send_gmail() {
  [[ -z "${GMAIL_FROM:-}" || -z "${GMAIL_APP_PASSWORD:-}" ]] && return 0
  [[ -f scripts/send_email.py ]] || { echo "[warn] scripts/send_email.py missing; skipping email"; return 0; }
  local subject="$1" body_file="$2"
  .venv/bin/python scripts/send_email.py "${subject}" "${body_file}" \
    || echo "[warn] Gmail send failed"
}

notify_success() {
  local race="$1" summary_file="$2"
  push_ntfy "F1 Fantasy — ${race} updated" \
            "Tap for the full page. Details in your email." \
            "checkered_flag"
  send_gmail "F1 Fantasy — ${race} updated" "${summary_file}"
}

notify_failure() {
  local race="${1:-refresh}" tail_text="$2"
  push_ntfy "F1 refresh FAILED — ${race}" "${tail_text}" "warning"
}

# Rebuild .venv if its interpreter is gone. Homebrew removes old python@3.x kegs when an
# upgrade (e.g. `brew upgrade yt-dlp`) pulls in a newer Python, which leaves the venv's
# bin/python symlink dangling ("No such file or directory").
ensure_venv() {
  if .venv/bin/python -c 'import anthropic, jinja2, requests' >/dev/null 2>&1; then
    return 0
  fi
  echo "[warn] .venv is broken or missing deps; rebuilding with $(command -v python3)"
  python3 -m venv --clear .venv
  .venv/bin/python -m pip install --quiet --upgrade pip
  .venv/bin/python -m pip install --quiet -r requirements.txt
  .venv/bin/python -c 'import anthropic, jinja2, requests'
}

# Run the whole pipeline, tee'ing to log so we can extract failure tails.
run_pipeline() {
  set -eo pipefail

  # Self-heal: yt-dlp goes stale every few months as YouTube changes its page format.
  if command -v brew >/dev/null 2>&1; then
    brew upgrade yt-dlp >/dev/null 2>&1 || echo "[warn] yt-dlp upgrade skipped/failed"
  fi

  ensure_venv

  # Sync with origin BEFORE generating, so the pull never has to stash/merge our
  # freshly rendered files (GitHub Actions pushes daily re-render commits to main).
  # Previously the pull ran after rendering and left a pile of conflicted autostashes.
  git fetch origin main --quiet
  git checkout --quiet -- docs/ 2>/dev/null || true   # discard stale local renders
  if ! git pull --rebase --quiet origin main; then
    echo "[error] pull failed; aborting"
    git rebase --abort 2>/dev/null || true
    return 1
  fi

  .venv/bin/python src/main.py

  # Commit + push only if something actually changed.
  if [[ -n "$(git status --porcelain data/strategy.json docs/ data/archive 2>/dev/null)" ]]; then
    git add data/strategy.json docs/ data/archive data/cache/photos 2>/dev/null || true
    RACE_LINE=$(.venv/bin/python -c "import json; print(json.load(open('data/strategy.json')).get('race','GP'))")
    git commit -m "Refresh strategy: $RACE_LINE [automated]" || echo "[info] nothing to commit"
    # If Actions pushed in the meantime, replay our commit on top; our render wins.
    if ! git push; then
      git pull --rebase -X theirs origin main
      git push
    fi
    echo "=== pushed ==="
    echo "__PUSHED__=1"
  else
    echo "=== no changes ==="
  fi
}

# Run pipeline capturing output. Preserve exit code.
# NOTE: must NOT be the condition of an `if` (or `&&`/`||`): bash ignores `set -e`
# for every command run in a condition context, including inside functions, so a
# failing main.py would be silently ignored and the run reported as success.
run_pipeline 2>&1 | tee "$TMP_LOG"
RC=${PIPESTATUS[0]}

RACE=$(.venv/bin/python -c "import json; print(json.load(open('data/strategy.json')).get('race','GP'))" 2>/dev/null || echo "unknown")

if [[ "$RC" -ne 0 ]]; then
  TAIL=$(tail -20 "$TMP_LOG")
  notify_failure "$RACE" "$TAIL"
  exit "$RC"
fi

# Only notify on actual push (new content), not "no changes" days.
if grep -q "^__PUSHED__=1$" "$TMP_LOG"; then
  SUMMARY="$(mktemp -t f1-summary.XXXXXX)"
  if .venv/bin/python scripts/notify.py > "$SUMMARY" 2>/dev/null && [[ -s "$SUMMARY" ]]; then
    notify_success "$RACE" "$SUMMARY"
  else
    # Fallback to a one-liner if summary build fails.
    echo "F1 Fantasy: ${RACE} updated. https://kevnull.github.io/f1-fantasy-tips/" > "$SUMMARY"
    notify_success "$RACE" "$SUMMARY"
  fi
  rm -f "$SUMMARY"
fi

exit 0
