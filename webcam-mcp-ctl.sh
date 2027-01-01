#!/usr/bin/env bash
# webcam-mcp-ctl.sh — install/uninstall/enable/disable/autostart the
# webcam-mcp.service systemd user unit on a remote host (default:
# raspi0-opeter) by cloning this repo there first.
#
# The unit is installed as a systemd *user* service (requires user linger so
# it survives logout and starts at boot without root):
#   loginctl enable-linger <user>
#
# Usage:
#   webcam-mcp-ctl.sh install            # clone (if needed) + deploy unit + enable + start
#   webcam-mcp-ctl.sh uninstall          # stop, disable, remove unit and clone
#   webcam-mcp-ctl.sh enable|disable     # autostart at boot on/off (may start service)
#   webcam-mcp-ctl.sh start|stop|restart|status
#   webcam-mcp-ctl.sh logs [N]           # journalctl -fu, last N lines (default 50)
#   webcam-mcp-ctl.sh ping               # HTTP /healthz check from this machine
#
# Global options (before the command):
#   --host USER@HOST   target machine        (default opeter@raspi0-opeter)
#   --unit NAME        unit name             (default webcam-mcp.service)
#   --clone DEST       remote clone path     (default ~/webcam_mcp)
#   --repo URL         git URL to clone      (default https://github.com/peterpridnig/webcam_mcp)
#   --port N           server port           (default 8844)
#   --token SECRET     set WEBCAM_MCP_TOKEN in the unit (install only; empty = none)
#   -y                 do not ask before uninstall
#
# The unit file (webcam-mcp.service) is shipped in this repo and expanded by
# systemd at install time (%h = remote user's home).

set -euo pipefail

SELF_NAME="$(basename "$0")"
HOST="opeter@raspi0-opeter"
UNIT="webcam-mcp.service"
CLONE="~/webcam_mcp"
REPO_URL="https://github.com/peterpridnig/webcam_mcp"
PORT="8844"
TOKEN=""
ASSUME_YES=0

usage() { grep '^# ' "$0" | sed 's/^# \{0,1\}//'; }
die() { echo "ERROR: $*" >&2; exit 1; }
run() { echo "+ $*" >&2; ssh "$HOST" "$*"; }

[[ $# -gt 0 ]] || { usage; exit 2; }

while [[ $# -gt 0 ]]; do
  case "$1" in
    --host)  HOST="$2"; shift 2 ;;
    --unit)  UNIT="$2"; shift 2 ;;
    --clone) CLONE="$2"; shift 2 ;;
    --repo)  REPO_URL="$2"; shift 2 ;;
    --port)  PORT="$2"; shift 2 ;;
    --token) TOKEN="$2"; shift 2 ;;
    -y)      ASSUME_YES=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) break ;;
  esac
done

COMMAND="${1:-}"; shift || true
[[ -n "$COMMAND" ]] || { usage; exit 2; }

CLONE_LOCAL="${CLONE/#\~/$HOME}"           # only for display

install_service() {
  echo "== $HOST: install $UNIT =="
  # 1. Ensure a clone exists; deploy = pull latest master.
  run "if [ -d '$CLONE/.git' ]; then
         git -C '$CLONE' remote set-url origin '$REPO_URL' 2>/dev/null || true
         git -C '$CLONE' remote get-url origin | grep -q . || echo skip
       else
         git clone '$REPO_URL' '$CLONE'
       fi"
  run "git -C '$CLONE' fetch origin master && git -C '$CLONE' reset --hard origin/master"
  # 2. Dependency check/venv bootstrap (idempotent; harmless if already present).
  run "cd '$CLONE' &&
       if [ ! -x .venv/bin/python ]; then
         python3 -m venv .venv &&
         .venv/bin/pip install -q -r requirements.txt
       fi &&
       .venv/bin/python -c 'import mcp, uvicorn' && echo 'deps ok'
       .venv/bin/python -m py_compile webcam_cli.py webcam_mcp.py && echo 'py_compile ok'"
  # 3. Install unit file; expand %h (home) manually because remote systemd's
  #    'systemctl --user import-environment' etc. can differ across distros.
  run "mkdir -p ~/.config/systemd/user"
  run "sed 's/%h/$(ssh "$HOST" 'echo $HOME' | sed 's/[\/&]/\\&/g')/g' \
        '$CLONE/webcam-mcp.service' > ~/.config/systemd/user/$UNIT
      [ '$CLONE' != '~/webcam_mcp' ] &&
        sed -i 's|webcam_mcp|$(echo '$CLONE' | sed 's/[\/&]/\\&/g')|g' ~/.config/systemd/user/$UNIT
      true"
  # 4. Token, if requested: bake into an Environment= line.
  if [[ -n "$TOKEN" ]]; then
    run "grep -q '^Environment=WEBCAM_MCP_TOKEN=' ~/.config/systemd/user/$UNIT ||
         echo 'Environment=WEBCAM_MCP_TOKEN=$TOKEN' >> ~/.config/systemd/user/$UNIT"
  if [[ -z "$TOKEN" ]]; then :; fi
  fi
  # 5. Linger so it autostarts at boot without login.
  echo "== ensure linger (autostart at boot) =="
  run "loginctl enable-linger \$USER && loginctl show-user \$USER -p Linger"
  # 6. daemon-reload + enable + start.
  run "systemctl --user daemon-reload
      systemctl --user enable $UNIT >/dev/null && echo 'enabled: yes'
      systemctl --user restart $UNIT"
  run "systemctl --user status $UNIT --no-pager -n 3 | head -12"
  echo
  echo "Installed. Health check from here:"
  echo "  $SELF_NAME ping"
}

uninstall_service() {
  if [[ $ASSUME_YES -eq 0 ]]; then
    read -r -p "Stop/disable/remove $UNIT AND the clone at $HOST:$CLONE? [y/N] " reply
    [[ $reply == [yY] ]] || { echo "aborted"; exit 1; }
    echo
  fi
  echo "== $HOST: uninstall $UNIT =="
  run "systemctl --user disable --now $UNIT 2>/dev/null || true"
  run "rm -f ~/.config/systemd/user/$UNIT && systemctl --user daemon-reload"
  run "rm -rf '$CLONE'"
  echo "Removed. (Linger left on purpose; disable it with:"
  echo "  ssh $HOST 'loginctl disable-linger \$USER')"
}

start_service()      { run "systemctl --user start $UNIT";      run "systemctl --user --no-pager -n 3 status $UNIT | head -8"; }
stop_service()       { run "systemctl --user stop $UNIT";        echo "stopped"; }
restart_service()    { run "systemctl --user restart $UNIT";     run "systemctl --user --no-pager -n 3 status $UNIT | head -8"; }
enable_service()     { run "systemctl --user enable $UNIT >/dev/null && echo 'enabled (autostart at boot)'"; run "loginctl enable-linger \$USER"; }
disable_service()    { run "systemctl --user disable $UNIT >/dev/null && echo 'disabled (no autostart)'"; }
status_service()     { run "systemctl --user status $UNIT --no-pager -n 10"; }

logs_service() {
  local n="${1:-50}"
  ssh -t "$HOST" "journalctl --user -u $UNIT -n $n --no-pager | tail -$n"
}

ping_service() {
  local ip
  # raspi0-opeter does not resolve for HTTP from this machine; resolve via
  # the ssh config Host entry first, then fall back to getent.
  ip="$(ssh -G "${HOST#*@}" 2>/dev/null | awk '/^hostname /{print $2; exit}')"
  ip="${ip:-$(getent hosts "${HOST#*@}" | awk '{print $1; exit}')}"
  ip="${ip:-${HOST#*@}}"
  echo "== healthz http://$ip:$PORT/healthz =="
  curl -fsS "http://$ip:$PORT/healthz" && echo
}

case "$COMMAND" in
  install)   install_service ;;
  uninstall) uninstall_service ;;
  start)     start_service ;;
  stop)      stop_service ;;
  restart)   restart_service ;;
  enable)    enable_service ;;
  disable)   disable_service ;;
  status)    status_service ;;
  logs)      logs_service "$@" ;;
  ping)      ping_service ;;
  *)         die "unknown command: $COMMAND (see --help)" ;;
esac
