#!/bin/sh
# Camelopard: starts the local server and opens the board in the browser (Linux / macOS).
# Launching it again does not start another server: it only reopens the board.
# Options are passed to the server, for instance: ./open.sh --port 9101
cd "$(dirname "$0")/src" || exit 1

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
  echo "Then open a new terminal and run this launcher again."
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

exec "$PYTHON" -m camelopard --open --quiet "$@"
