#!/bin/bash
# Independent test LaunchAgent. Does not touch the existing test or production flows.
set -euo pipefail
umask 077
mode=${1:---install}
case "$#:$mode" in
  0:--install|1:--install|1:--status|1:--start|1:--uninstall|1:--self-test) ;;
  *) echo "Usage: /bin/bash Install-Bridge.sh [--install] | --status | --start | --uninstall | --self-test" >&2; exit 2 ;;
esac
[[ "$(/usr/bin/uname -s)" == Darwin && "$(/usr/bin/id -u)" != 0 ]] || { echo 'Use a normal Mac user, not sudo.' >&2; exit 2; }
label=local.calendar.remindersbridge
root="$HOME/Library/Application Support/CalendarRemindersBridge"
app="$root/Reminders Bridge.app"
binary="$app/Contents/MacOS/RemindersBridge"
agent="$HOME/Library/LaunchAgents/$label.plist"
domain="gui/$(/usr/bin/id -u)"
service="$domain/$label"
loaded() { /bin/launchctl print "$service" >/dev/null 2>&1; }
status() {
  if loaded; then
    /bin/launchctl print "$service" | /usr/bin/awk '$1 == "pid" || ($1 == "state" && !seen++) || ($1 == "last" && $2 == "exit") { print }'
  else
    echo 'Bridge is not loaded.'
  fi
  if [[ -f "$root/probe.log" ]]; then /usr/bin/tail -n 12 "$root/probe.log"; fi
}
case "$mode" in
  --status) status; exit ;;
  --start)
    [[ -f "$agent" && -f "$root/endpoint" && -x "$binary" ]] || { echo 'Bridge not installed.' >&2; exit 2; }
    if ! loaded; then /bin/launchctl bootstrap "$domain" "$agent"; fi
    /bin/launchctl kickstart "$service"
    status; exit ;;
  --uninstall)
    if loaded; then /bin/launchctl bootout "$service"; fi
    /bin/rm -f -- "$agent" "$root/endpoint"
    echo 'Bridge stopped; login setup and pilot credential removed. App and redacted log retained.'; exit ;;
esac
source_dir=$(cd -- "$(dirname -- "$0")" && pwd)
if [[ "$mode" == --install ]]; then
  [[ -t 0 && -t 1 ]] || { echo 'Use the signed-in Mac GUI Terminal.' >&2; exit 2; }
  if [[ -e "$agent" ]] || loaded; then echo 'Already installed. Use --status or --uninstall.' >&2; exit 2; fi
  if [[ -L "$root" || -L "$app" ]]; then echo 'Unexpected symlink. Stopping.' >&2; exit 2; fi
  /bin/mkdir -p "$root" "$HOME/Library/LaunchAgents"
  /bin/chmod 700 "$root"
  work=$(/usr/bin/mktemp -d "$root/stage.XXXXXXXX")
else
  work=$(/usr/bin/mktemp -d "${TMPDIR:-/tmp}/reminders-bridge.XXXXXXXX")
fi
bundle="$work/Reminders Bridge.app"
exe="$bundle/Contents/MacOS/RemindersBridge"
cleanup() {
  /bin/rm -f -- "$work/input" "$work/endpoint" "$work/authorized" "$work/agent.plist" "$exe" \
    "$bundle/Contents/Info.plist" "$bundle/Contents/_CodeSignature/CodeResources"
  /bin/rmdir "$bundle/Contents/_CodeSignature" "$bundle/Contents/MacOS" "$bundle/Contents" "$bundle" "$work" 2>/dev/null || true
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
if [[ "$mode" == --self-test || ! -x "$binary" ]]; then
  /bin/mkdir -p "$bundle/Contents/MacOS"
  cat > "$bundle/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<plist version="1.0"><dict>
  <key>CFBundleIdentifier</key><string>local.calendar.remindersbridge</string>
  <key>CFBundleName</key><string>Reminders Bridge</string>
  <key>CFBundleExecutable</key><string>RemindersBridge</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleVersion</key><string>1</string>
  <key>LSUIElement</key><true/>
  <key>NSRemindersUsageDescription</key>
  <string>Allow this bridge to read selected iCloud Reminders and mark complete only when granted in Home Assistant.</string>
</dict></plist>
PLIST
  /usr/bin/plutil -lint "$bundle/Contents/Info.plist" >/dev/null
  /usr/bin/xcrun swiftc -swift-version 5 "$source_dir/Bridge.swift" -o "$exe"
  if [[ "$mode" == --self-test ]]; then "$exe" --self-test; exit; fi
  /usr/bin/codesign --force --sign - "$bundle"
  [[ ! -e "$app" ]] || { echo 'Existing incomplete bridge app; no files overwritten.' >&2; exit 2; }
  /bin/mv "$bundle" "$app"
fi
/usr/bin/codesign --verify "$app"
echo 'Allow Reminders Bridge to access Reminders if prompted (nothing is paired or sent yet).'
/usr/bin/open -n -W "$app" --args --authorize "$work/authorized"
if [[ ! -f "$work/authorized" ]]; then status; exit 1; fi
printf 'Paste the full one-time pairing line from HA (hidden), including the part after #: '
if ! IFS= read -r -s pair || [[ -z "$pair" ]]; then printf '\nNo pairing link.\n' >&2; exit 2; fi
printf '\n'
printf '%s\n' "$pair" > "$work/input"
unset pair
"$binary" --agent-plist "$root" > "$work/agent.plist"
/usr/bin/plutil -lint "$work/agent.plist" >/dev/null
if [[ -e "$agent" || -e "$root/endpoint" ]]; then echo 'Bridge setup already exists; not overwriting.' >&2; exit 2; fi
"$binary" --pair "$work/input" > "$work/endpoint"
/bin/rm -f -- "$work/input"
/bin/mv -- "$work/endpoint" "$root/endpoint"
/bin/mv -- "$work/agent.plist" "$agent"
if ! /bin/launchctl bootstrap "$domain" "$agent"; then
  echo 'Pairing saved but launch failed. In the Mac GUI Terminal retry with --start; do not create another HA integration.' >&2; exit 1
fi
status
echo 'Bridge loaded. Return to Home Assistant and select your iCloud lists.'
