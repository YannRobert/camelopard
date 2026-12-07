#!/bin/sh
# Camelopard in the background (Linux / macOS):
# the server survives the terminal that started it, until stop.sh.
# Starting it again while it runs does nothing. Options are passed to the server: ./start.sh --port 9101
cd "$(dirname "$0")/src" || exit 1

# Next to the local copy (paths.py, cache_dir): outside the repository, and a cache the system may clear.
if [ "$(uname)" = "Darwin" ]; then
  STATE_DIR="$HOME/Library/Caches/camelopard"
else
  case "$XDG_CACHE_HOME" in
    /*) STATE_DIR="$XDG_CACHE_HOME/camelopard" ;;
    *) STATE_DIR="$HOME/.cache/camelopard" ;;
  esac
fi
PID_FILE="$STATE_DIR/camelopard.pid"
LOG_FILE="$STATE_DIR/camelopard.log"

if [ -f "$PID_FILE" ] && kill -0 "$(cat "$PID_FILE")" 2>/dev/null; then
  echo "Camelopard is already running (pid $(cat "$PID_FILE")): ./stop.sh to stop it."
  exit 0
fi

# Jira Server / Data Center takes a personal access token, Jira Cloud an e-mail and an API token: the
# server checks that the instance configured has its own.
if [ -z "$JIRA_PAT" ] && [ -z "$JIRA_API_TOKEN" ]; then
  echo "No Jira credentials: neither JIRA_PAT nor JIRA_API_TOKEN is set."
  echo "Jira Server / Data Center:"
  echo " 1. In Jira: avatar at the top right > Profile > Personal Access Tokens > Create token."
  echo " 2. In ~/.profile (or ~/.zshrc): export JIRA_PAT=\"the-token\""
  echo "Jira Cloud:"
  echo " 1. At https://id.atlassian.com/manage-profile/security/api-tokens: Create API token."
  echo " 2. In ~/.profile (or ~/.zshrc): export JIRA_EMAIL=\"your-atlassian-e-mail\" JIRA_API_TOKEN=\"the-token\""
  echo "Then open a new terminal and run this script again."
  exit 1
fi

if command -v python3 >/dev/null 2>&1; then
  PYTHON=python3
elif command -v python >/dev/null 2>&1; then
  PYTHON=python
else
  echo "Python 3 not found: install it with the system's package manager."
  exit 1
fi

mkdir -p "$STATE_DIR" || exit 1
# -u: without a terminal, Python buffers its output and the log would stay empty.
nohup "$PYTHON" -u -m camelopard --quiet "$@" >"$LOG_FILE" 2>&1 </dev/null &
echo $! >"$PID_FILE"

# A server that cannot start (port taken, invalid configuration) exits at once: report it rather than a
# pid that no longer exists.
sleep 1
if ! kill -0 "$(cat "$PID_FILE")" 2>/dev/null; then
  rm -f "$PID_FILE"
  cat "$LOG_FILE"
  exit 1
fi
cat "$LOG_FILE"
echo "Running in the background (pid $(cat "$PID_FILE")), log: $LOG_FILE"
