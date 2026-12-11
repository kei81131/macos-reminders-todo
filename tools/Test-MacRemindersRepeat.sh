#!/bin/bash
# Isolated macOS Monterey probe. Not part of the installed bridge.
set -euo pipefail
umask 077
mode=${1:---check}
if [[ $# -gt 1 || ( "$mode" != --check && "$mode" != --complete ) ]]; then
  printf 'Usage: /bin/bash Test-MacRemindersRepeat.sh [--check|--complete]\n' >&2
  exit 2
fi
if [[ "$(/usr/bin/uname -s)" != Darwin ]]; then
  printf 'Run this in the Mac VM desktop Terminal.\n' >&2
  exit 2
fi
if ! /usr/bin/xcrun --find swiftc >/dev/null; then
  printf 'Swift compiler unavailable. No reminder changed.\n' >&2
  exit 2
fi
if [[ "$mode" == --complete ]]; then
  printf 'Only the single test reminder in iCloud list "HA repeat test" will be marked complete.\n'
  printf 'Use a new, non-shared test list that is NOT selected in HA. Do not edit it while testing.\n'
  printf 'Type COMPLETE to run the one-time test (anything else cancels): '
  if ! IFS= read -r confirm || [[ "$confirm" != COMPLETE ]]; then
    printf 'Cancelled. No reminder changed.\n'
    exit 0
  fi
fi
work=$(/usr/bin/mktemp -d "${TMPDIR:-/tmp}/reminders-repeat.XXXXXXXX")
app="$work/Reminder Repeat Probe.app"
log="$work/probe.log"
/bin/mkdir -p "$app/Contents/MacOS"
: > "$log"
cat > "$app/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleIdentifier</key><string>local.calendar.reminderrepeatprobe</string>
  <key>CFBundleName</key><string>Reminder Repeat Probe</string>
  <key>CFBundleExecutable</key><string>ReminderRepeatProbe</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleVersion</key><string>1</string>
  <key>LSUIElement</key><true/>
  <key>NSRemindersUsageDescription</key>
  <string>Check or mark complete a single explicitly named daily test reminder in a dedicated iCloud test list.</string>
</dict></plist>
PLIST
cat > "$work/Probe.swift" <<'SWIFT'
import AppKit
import EventKit
import Foundation

private let testList = "HA repeat test"
private let testTitle = "HA repeat probe"

private enum Alarm: Equatable {
    case none
    case relative(TimeInterval)
    case absoluteOffset(TimeInterval)

    static func read(_ item: EKReminder, due: Date) -> Alarm? {
        let alarms = item.alarms ?? []
        guard alarms.count <= 1 else { return nil }
        guard let alarm = alarms.first else { return Alarm.none }
        guard alarm.structuredLocation == nil else { return nil }
        if let date = alarm.absoluteDate {
            return .absoluteOffset(date.timeIntervalSince(due))
        }
        return .relative(alarm.relativeOffset)
    }
}

private struct Schedule {
    let due: Date
    let calendar: Calendar
    let alarm: Alarm

    init?(_ item: EKReminder) {
        guard let rules = item.recurrenceRules, rules.count == 1,
              rules[0].frequency == .daily, rules[0].interval == 1, rules[0].recurrenceEnd == nil,
              let parts = item.dueDateComponents, parts.year != nil, parts.month != nil, parts.day != nil,
              parts.hour != nil, parts.minute != nil else { return nil }
        var calendar = parts.calendar ?? Calendar(identifier: .gregorian)
        calendar.timeZone = parts.timeZone ?? .current
        guard let due = calendar.date(from: parts), let alarm = Alarm.read(item, due: due) else { return nil }
        self.due = due
        self.calendar = calendar
        self.alarm = alarm
    }

    var nextDue: Date? { calendar.date(byAdding: .day, value: 1, to: due) }
}

private final class Probe {
    private let store = EKEventStore()
    private let output: FileHandle
    private let complete: Bool
    private var attempted = false

    init(output: FileHandle, complete: Bool) {
        self.output = output
        self.complete = complete
    }

    private func say(_ message: String) { output.write(Data("\(message)\n".utf8)) }
    private func stamp(_ date: Date) -> String { ISO8601DateFormatter().string(from: date) }

    private func fail(_ message: String) -> Never {
        if attempted {
            say("CHECK_MANUALLY: \(message) A save was attempted. Check Mac and iPhone; do not retry on the same item.")
        } else {
            say("ERROR_NO_SAVE: \(message) Nothing was changed.")
        }
        exit(1)
    }

    func timedOut() { fail("EventKit timed out or permission was not granted.") }

    func start() {
        store.requestAccess(to: .reminder) { granted, error in
            DispatchQueue.main.async {
                guard granted, error == nil else { self.fail("Allow Reminders access in macOS privacy settings.") }
                let sources = self.store.sources.filter { $0.sourceType == .calDAV && $0.title == "iCloud" }
                guard sources.count == 1 else { self.fail("Expected exactly one EventKit iCloud source.") }
                let lists = self.store.calendars(for: .reminder).filter {
                    $0.source.sourceIdentifier == sources[0].sourceIdentifier && $0.title == testList
                }
                guard lists.count == 1, lists[0].allowsContentModifications else {
                    self.fail("Create one writable iCloud list named exactly HA repeat test.")
                }
                self.check(lists[0])
            }
        }
    }

    private func fetch(_ store: EKEventStore, _ list: EKCalendar, then: @escaping ([EKReminder]?) -> Void) {
        _ = store.fetchReminders(matching: store.predicateForReminders(in: [list])) { items in
            DispatchQueue.main.async { withExtendedLifetime(store) { then(items) } }
        }
    }

    private func check(_ list: EKCalendar) {
        fetch(store, list) { items in
            guard let items = items, items.count == 1, let item = items.first, !item.isCompleted,
                  item.calendar.calendarIdentifier == list.calendarIdentifier, item.title == testTitle else {
                self.fail("Use a fresh dedicated list containing only one uncompleted HA repeat probe, including when completed items are shown.")
            }
            guard let before = Schedule(item), let next = before.nextDue else {
                self.fail("Set a date and time, Repeat Daily, no end date, and no location or extra alarms.")
            }
            let remaining = before.due.timeIntervalSinceNow
            guard remaining > 600, remaining < 86400 else {
                self.fail("Set the test due time more than 10 minutes but less than 24 hours from now.")
            }
            self.say("BEFORE: due_utc=\(self.stamp(before.due)) expected_next_utc=\(self.stamp(next))")
            guard self.complete else {
                self.say("READY: One eligible daily test reminder. No reminder changed.")
                exit(0)
            }
            let uid = item.calendarItemIdentifier, listID = list.calendarIdentifier
            self.attempted = true
            let started = Date()
            self.say("SAVE_ATTEMPT: Only setting isCompleted=true; no changes to recurrence, due date or alarms.")
            item.isCompleted = true
            do { try self.store.save(item, commit: true) }
            catch {
                let detail = error as NSError
                self.fail("EventKit save returned \(detail.domain) code \(detail.code).")
            }
            self.say("SAVED_LOCALLY: Waiting for completed occurrence and next scheduled occurrence.")
            self.verify(listID: listID, original: uid, before: before, expected: next, started: started, checks: 16)
        }
    }

    private func verify(listID: String, original: String, before: Schedule, expected: Date, started: Date, checks: Int) {
        let fresh = EKEventStore()
        guard let list = fresh.calendar(withIdentifier: listID) else { fail("Could not reread the test list.") }
        fetch(fresh, list) { items in
            let matching = (items ?? []).filter { $0.title == testTitle }
            let completed = matching.filter { $0.isCompleted }
            let active = matching.filter { !$0.isCompleted }
            let next = active.count == 1 ? Schedule(active[0]) : nil
            let done = completed.count == 1 && (completed[0].completionDate.map { $0 >= started.addingTimeInterval(-2) } ?? false)
            if done, let schedule = next, abs(schedule.due.timeIntervalSince(expected)) < 1,
               schedule.calendar.timeZone == before.calendar.timeZone, schedule.alarm == before.alarm {
                self.say("AFTER: completed=1 active=1 next_due_utc=\(self.stamp(schedule.due)) daily_rule=preserved alarm=matches")
                self.say("UID_PATTERN: next=\(active[0].calendarItemIdentifier == original ? "same" : "new") completed=\(completed[0].calendarItemIdentifier == original ? "same" : "new")")
                self.say("PASS_LOCAL: One completion and one next daily occurrence. Verify the iPhone separately.")
                exit(0)
            }
            guard checks > 1 else {
                let nextText = next.map { self.stamp($0.due) } ?? "unconfirmed"
                let alarmText = next.map { $0.alarm == before.alarm ? "matches" : "changed" } ?? "unconfirmed"
                self.fail("Observed completed=\(completed.count) active=\(active.count) next_due_utc=\(nextText) alarm=\(alarmText). The expected result could not be confirmed.")
            }
            DispatchQueue.main.asyncAfter(deadline: .now() + 2) {
                self.verify(listID: listID, original: original, before: before, expected: expected, started: started, checks: checks - 1)
            }
        }
    }
}

guard CommandLine.arguments.count == 3,
      let output = FileHandle(forWritingAtPath: CommandLine.arguments[1]) else { exit(2) }
private let probe = Probe(output: output, complete: CommandLine.arguments[2] == "--complete")
let application = NSApplication.shared
_ = Timer.scheduledTimer(withTimeInterval: 150, repeats: false) { _ in probe.timedOut() }
DispatchQueue.main.async { probe.start() }
application.run()
SWIFT

printf 'Building standalone Reminder Repeat Probe...\n'
/usr/bin/plutil -lint "$app/Contents/Info.plist" >/dev/null
/usr/bin/xcrun swiftc -swift-version 5 "$work/Probe.swift" -o "$app/Contents/MacOS/ReminderRepeatProbe"
/usr/bin/codesign --force --sign - "$app"
printf 'If macOS asks for Reminders access, choose Allow. Local log: %s\n' "$log"
/usr/bin/open -n -W "$app" --args "$log" "$mode" || true
/bin/cat "$log"
if [[ "$mode" == --check ]]; then
  /usr/bin/grep -q '^READY:' "$log"
else
  /usr/bin/grep -q '^PASS_LOCAL:' "$log"
fi
