@echo off
rem Camelopard: starts the local server and opens the board in the browser.
rem Shortcut: right-click this file > Send to > Desktop (create shortcut).
rem Launching it again does not start another server: it only reopens the board.
rem Options are passed to the server, for instance: open.cmd --port 9101
chcp 65001 >nul
setlocal
cd /d "%~dp0src"

rem Jira Server / Data Center takes a personal access token, Jira Cloud an e-mail and an API token: the
rem server checks that the instance configured has its own.
if not defined JIRA_PAT if not defined JIRA_API_TOKEN (
  echo No Jira credentials: neither JIRA_PAT nor JIRA_API_TOKEN is set.
  echo Jira Server / Data Center:
  echo  1. In Jira: avatar at the top right ^> Profile ^> Personal Access Tokens ^> Create token.
  echo  2. In a terminal: setx JIRA_PAT "the-token"
  echo Jira Cloud:
  echo  1. At https://id.atlassian.com/manage-profile/security/api-tokens: Create API token.
  echo  2. In a terminal: setx JIRA_EMAIL "your-atlassian-e-mail" and setx JIRA_API_TOKEN "the-token"
  echo Then run this launcher again.
  pause
  exit /b 1
)

set "PYTHON="
py -3 --version >nul 2>nul && set "PYTHON=py -3"
if not defined PYTHON python --version >nul 2>nul && set "PYTHON=python"
if not defined PYTHON (
  echo Python 3 not found.
  echo Install it from https://www.python.org/downloads/ and tick "Add python.exe to PATH"
  echo ^(install for the current user only: no administrator rights needed^).
  pause
  exit /b 1
)

title Camelopard
echo Camelopard runs as long as this window stays open.
%PYTHON% -m camelopard --open --quiet %*
if errorlevel 1 pause
