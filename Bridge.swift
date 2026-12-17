import AppKit
import CryptoKit
import EventKit
import Foundation

private let label = "local.calendar.remindersbridge"
private let root = FileManager.default.homeDirectoryForCurrentUser
    .appendingPathComponent("Library/Application Support/CalendarRemindersBridge", isDirectory: true)
private let requestAAD = Data("mac-reminders-bridge/v2/request".utf8)
private let responseAAD = Data("mac-reminders-bridge/v2/response".utf8)
private let pairAAD = Data("mac-reminders-bridge/v2/enroll".utf8)
private let maxBox = 350_000
private let activePageSize = 50
private let historyPageSize = 50, historyLimit = 1000
private let historyWindow: TimeInterval = 30 * 24 * 60 * 60

private func hex(_ data: Data) -> String { data.map { String(format: "%02x", $0) }.joined() }
private func hash(_ text: String) -> String { hex(Data(SHA256.hash(data: Data(text.utf8)))) }
private func decodeKey(_ value: String) -> Data? {
    let chars = Array(value.utf8)
    guard chars.count == 64 else { return nil }
    func nibble(_ b: UInt8) -> UInt8? {
        if (48...57).contains(b) { return b - 48 }
        if (97...102).contains(b) { return b - 87 }
        return nil
    }
    var out = Data()
    for i in stride(from: 0, to: chars.count, by: 2) {
        guard let hi = nibble(chars[i]), let lo = nibble(chars[i + 1]) else { return nil }
        out.append(hi * 16 + lo)
    }
    return out
}
private func privateIPv4(_ host: String) -> Bool {
    let pieces = host.split(separator: ".", omittingEmptySubsequences: false)
    let a = pieces.compactMap { UInt8($0) }
    guard pieces.count == 4, a.count == 4, a.map({ String($0) }).joined(separator: ".") == host else { return false }
    return a[0] == 10 || (a[0] == 192 && a[1] == 168) || (a[0] == 172 && (16...31).contains(a[1]))
}
private func endpoint(_ value: String) -> URL? {
    guard let p = URLComponents(string: value.trimmingCharacters(in: .whitespacesAndNewlines)),
          let host = p.host, !host.isEmpty, p.user == nil, p.password == nil,
          p.percentEncodedQuery == nil, p.percentEncodedFragment == nil,
          p.port.map({ (1...65535).contains($0) }) ?? true,
          p.scheme == "https" || (p.scheme == "http" && privateIPv4(host)) else { return nil }
    let path = p.percentEncodedPath.split(separator: "/", omittingEmptySubsequences: false)
    guard path.count == 4, path[0].isEmpty, path[1] == "api", path[2] == "webhook",
          decodeKey(String(path[3])) != nil else { return nil }
    return p.url
}
private func ms(_ d: Date = Date()) -> Int64 { Int64((d.timeIntervalSince1970 * 1000).rounded(.down)) }
private func rid() -> String { UUID().uuidString.replacingOccurrences(of: "-", with: "").lowercased() }

private struct Pairing: Equatable { let url: URL; let key: SymmetricKey }
private func pairing(at file: URL) -> Pairing? {
    guard let raw = try? String(contentsOf: file, encoding: .utf8) else { return nil }
    let parts = raw.split(whereSeparator: { $0.isNewline })
    guard parts.count == 2, let url = endpoint(String(parts[0])), let data = decodeKey(String(parts[1])),
          url.lastPathComponent != parts[1] else { return nil }
    return Pairing(url: url, key: SymmetricKey(data: data))
}

private struct Row: Encodable {
    let uid: String
    let rev: String
    let title: String
    let done: Bool
    let recurring: Bool
    let due: String?
    let alarm: Int64?
    let repeat_next_ms: Int64?
    // Older HA builds ignore these and cannot issue extended routes or manual completions.
    var route_next_ms: Int64? = nil
    var route_rule: String? = nil
    var repeat_diagnostics: RepeatDiagnostics? = nil
}
private struct Ack: Encodable {
    let id: String; let saved: Bool; let moved_uid: String?; let completed_uid: String?; let copied_uid: String?
    let deleted_uid: String?
    init(id: String, saved: Bool, moved_uid: String? = nil, copied_uid: String? = nil,
         completed_uid: String? = nil, deleted_uid: String? = nil) {
        self.deleted_uid = deleted_uid
        self.copied_uid = copied_uid
        self.id = id; self.saved = saved; self.moved_uid = moved_uid; self.completed_uid = completed_uid
    }
}
private struct ActivePage: Encodable {
    let scan: String; let offset: Int; let last: Bool
}
private struct ActiveBatch {
    let page: ActivePage; let lists: [String: [Row]]
}
private func activeBatches(_ lists: [String: [Row]], scan: String) -> [ActiveBatch] {
    let empty = lists.mapValues { _ in [Row]() }
    let rows = lists.keys.sorted().flatMap { slot in (lists[slot] ?? []).map { (slot, $0) } }
    return stride(from: 0, to: rows.count, by: activePageSize).map { offset in
        let end = min(offset + activePageSize, rows.count)
        var pageLists = empty
        for (slot, row) in rows[offset..<end] { pageLists[slot, default: []].append(row) }
        return ActiveBatch(page: ActivePage(scan: scan, offset: offset, last: end == rows.count), lists: pageLists)
    }
}
private struct Snapshot: Encodable {
    let active_paging_v1: Bool?
    let active_page: ActivePage?
    let active_lists: [String: [Row]]?
    let route_repeat_v1 = true
    let route_cleanup_v1 = true
    let v = 2; let edit_v1 = true; let move_v1 = true; let move_rename_v1 = true; let history_capable_v1 = true
    let history_v1: Bool?
    let ts: Int64; let rid: String; let sid: String
    let catalog: [String: String]; let policy: String?; let lists: [String: [Row]]?; let ack: Ack?
}
private struct HistoryRow: Encodable {
    let uid: String; let rev: String; let title: String; let completed_ms: Int64; let recurring: Bool
}
private struct HistoryPage: Encodable {
    let slot: String; let scan: String; let offset: Int; let rows: [HistoryRow]; let last: Bool; let more: Bool
}
private struct HistoryEnvelope: Encodable {
    let v = 2; let ts: Int64; let rid: String; let sid: String; let policy: String
    let history: HistoryPage
}
private struct Command: Decodable { let id: String; let slot: String; let uid: String; let rev: String; let expires: Int64 }
private struct EditChanges: Decodable {
    let title: String?
    let hasDue: Bool
    let due: String?
    enum CodingKeys: String, CodingKey { case title, due }
    init(from decoder: Decoder) throws {
        let fields = try decoder.container(keyedBy: CodingKeys.self)
        title = try fields.decodeIfPresent(String.self, forKey: .title)
        hasDue = fields.contains(.due)
        due = try fields.decodeIfPresent(String.self, forKey: .due)
    }
}
private struct EditCommand: Decodable {
    let request: Command
    let changes: EditChanges
    enum CodingKeys: String, CodingKey { case changes }
    init(from decoder: Decoder) throws {
        request = try Command(from: decoder)
        changes = try decoder.container(keyedBy: CodingKeys.self).decode(EditChanges.self, forKey: .changes)
    }
}
private struct MoveCommand: Decodable {
    let request: Command
    let destination: String
    enum CodingKeys: String, CodingKey { case destination }
    init(from decoder: Decoder) throws {
        request = try Command(from: decoder)
        destination = try decoder.container(keyedBy: CodingKeys.self).decode(String.self, forKey: .destination)
    }
}
private struct MoveRenameCommand: Decodable {
    let move: MoveCommand
    let new_title: String
    enum CodingKeys: String, CodingKey { case new_title }
    init(from decoder: Decoder) throws {
        move = try MoveCommand(from: decoder)
        new_title = try decoder.container(keyedBy: CodingKeys.self).decode(String.self, forKey: .new_title)
    }
    static func validTitle(_ title: String) -> Bool {
        !title.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty && title.unicodeScalars.count <= 180
            && title.unicodeScalars.allSatisfy { $0.value >= 32 && $0.value != 127 }
    }
}
private struct RepeatCommand: Decodable {
    let request: Command
    let next_ms: Int64
    enum CodingKeys: String, CodingKey { case next_ms }
    init(from decoder: Decoder) throws {
        request = try Command(from: decoder)
        next_ms = try decoder.container(keyedBy: CodingKeys.self).decode(Int64.self, forKey: .next_ms)
    }
}
private struct RouteCommand: Decodable {
    let occurrence: RepeatCommand
    let destination: String
    let new_title: String
    let alarm_ms: Int64
    let deleteCompleted: Bool
    enum CodingKeys: String, CodingKey { case destination, new_title, alarm_ms, delete_completed }
    init(from decoder: Decoder) throws {
        occurrence = try RepeatCommand(from: decoder)
        let fields = try decoder.container(keyedBy: CodingKeys.self)
        destination = try fields.decode(String.self, forKey: .destination)
        new_title = try fields.decode(String.self, forKey: .new_title)
        alarm_ms = try fields.decode(Int64.self, forKey: .alarm_ms)
        deleteCompleted = try fields.decodeIfPresent(Bool.self, forKey: .delete_completed) ?? false
    }
    func permits(_ title: String, now: Int64) -> Bool {
        let command = occurrence.request
        return command.slot != destination && MoveRenameCommand.validTitle(new_title)
            && title.unicodeScalars.count <= 180 && title.hasPrefix(new_title)
            && command.expires > now && command.expires <= now + 13_000
            && now < alarm_ms && alarm_ms < (now / 60_000 + 11) * 60_000
    }
}

// The same series can be visible to several HA instances. Reserve before save,
// not after ACK. No title, notes, destination, pairing key or pending write is stored.
private func claimRoute(in directory: URL, uid: String, due: Int64) -> Bool {
    let file = directory.appendingPathComponent("repeat-claims-v1.json")
    let lock = open(directory.appendingPathComponent("repeat-claims-v1.lock").path,
                    O_WRONLY | O_CREAT | O_NOFOLLOW | O_NONBLOCK, 0o600)
    guard lock >= 0 else { return false }
    defer { close(lock) }
    guard flock(lock, LOCK_EX | LOCK_NB) == 0 else { return false }
    let fm = FileManager.default
    do {
        var claims: [String: Int64] = [:]
        if fm.fileExists(atPath: file.path) {
            guard try fm.attributesOfItem(atPath: file.path)[.type] as? FileAttributeType == .typeRegular else { return false }
            claims = try JSONDecoder().decode([String: Int64].self, from: Data(contentsOf: file))
        }
        let now = ms(), key = hash("daily|\(uid)|\(due)")
        // After the due day the existing daily-completion rules also reject the occurrence.
        claims = claims.filter { $0.value > now }
        guard claims[key] == nil else { return false }
        claims[key] = max(now, due) + 2 * 86_400_000
        try JSONEncoder().encode(claims).write(to: file, options: .atomic)
        let fd = open(file.path, O_RDONLY | O_NOFOLLOW)
        guard fd >= 0 else { return false }
        defer { close(fd) }
        return fsync(fd) == 0
    } catch { return false }
}

private struct RouteProof {
    let route: RouteCommand
    let uid: String
    let due: String
    var priorIDs: Set<String>? = nil

    func matches(_ row: Row) -> Bool {
        row.uid == uid && row.title == route.new_title && !row.done && !row.recurring
            && row.due == due && row.alarm == route.alarm_ms
    }
}

private struct ReopenCommand: Decodable {
    let request: Command
    let completed_ms: Int64
    enum CodingKeys: String, CodingKey { case completed_ms }
    init(from decoder: Decoder) throws {
        request = try Command(from: decoder)
        completed_ms = try decoder.container(keyedBy: CodingKeys.self).decode(Int64.self, forKey: .completed_ms)
    }
}
private struct Reply: Decodable {
    let diagnostic_indices_v1: [Int]?
    // Positions refer only to this authenticated reply, before selection becomes an unordered Set.
    var diagnosticLists: Set<String> {
        guard let ids = selection, let indices = diagnostic_indices_v1,
              indices.count <= ids.count, indices.allSatisfy({ ids.indices.contains($0) }) else { return [] }
        return Set(indices.map { ids[$0] })
    }
    let active_paging_v1: Bool?
    let active_page_accepted: Bool?
    let reopen_command: ReopenCommand?
    let repeat_command: RepeatCommand?
    let route_repeat_command: RouteCommand?
    let route_repeat_cleanup_command: RouteCommand?
    let move_rename_command: MoveRenameCommand?
    let rid: String; let paired: Bool; let selection: [String]?; let policy: String?
    let history_v1: Bool?
    let command: Command?; let edit_command: EditCommand?; let move_command: MoveCommand?
}

private struct RepeatSchedule {
    enum Alarm: Equatable { case none, relative(TimeInterval), absoluteOffset(TimeInterval) }
    let due: Date
    let next: Date
    let zone: TimeZone
    let alarm: Alarm
    let daily: Bool
    let ruleKey: String

    // Pure date calculation for route-only schedules. Never rewrite an EventKit rule.
    private static func advance(_ rule: EKRecurrenceRule, _ due: Date, _ cal: Calendar) -> (Date, String)? {
        let interval = rule.interval
        let weekdays = (rule.daysOfTheWeek ?? []).map { $0.dayOfTheWeek.rawValue }.sorted()
        let monthDays = (rule.daysOfTheMonth ?? []).map { $0.intValue }
        let months = (rule.monthsOfTheYear ?? []).map { $0.intValue }
        let day = cal.component(.day, from: due), month = cal.component(.month, from: due)
        guard (1...999).contains(interval), rule.recurrenceEnd == nil,
              rule.daysOfTheYear?.isEmpty != false, rule.weeksOfTheYear?.isEmpty != false,
              rule.setPositions?.isEmpty != false, (rule.daysOfTheWeek ?? []).allSatisfy({ $0.weekNumber == 0 }),
              Set(weekdays).count == weekdays.count, weekdays.allSatisfy({ (1...7).contains($0) }),
              monthDays.isEmpty || monthDays == [day], months.isEmpty || months == [month] else { return nil }
        let signature = "\(rule.frequency.rawValue)|\(interval)|\(rule.firstDayOfTheWeek)|\(weekdays)|\(monthDays)|\(months)"
        let next: Date?
        switch rule.frequency {
        case .daily:
            guard weekdays.isEmpty, monthDays.isEmpty, months.isEmpty else { return nil }
            next = cal.date(byAdding: .day, value: interval, to: due)
        case .weekly:
            let current = cal.component(.weekday, from: due)
            guard monthDays.isEmpty, months.isEmpty, weekdays.isEmpty || weekdays.contains(current) else { return nil }
            var delta = 7 * interval
            if weekdays.count > 1 {
                guard interval == 1 else { return nil } // multi-week anchors are ambiguous
                delta = weekdays.map { ($0 - current + 6) % 7 + 1 }.min() ?? 7
            }
            next = cal.date(byAdding: .day, value: delta, to: due)
        case .monthly, .yearly:
            guard weekdays.isEmpty, rule.frequency == .yearly || months.isEmpty else { return nil }
            // Calendar addition clamps Jan 31 to Feb 28. Skip invalid periods instead,
            // always measuring from the original occurrence, not the clamped date.
            let yearly = rule.frequency == .yearly
            var candidate: Date?
            for n in 1...12 {
                guard let date = cal.date(byAdding: yearly ? .year : .month, value: n * interval, to: due),
                      cal.component(.year, from: date) <= 9998 else { return nil }
                if cal.component(.day, from: date) == day && (!yearly || cal.component(.month, from: date) == month) {
                    candidate = date; break
                }
            }
            next = candidate
        @unknown default: return nil
        }
        guard let result = next, result > due, cal.component(.year, from: result) <= 9998,
              cal.component(.second, from: result) == cal.component(.second, from: due) else { return nil }
        return (result, signature)
    }

    func follows(_ previous: RepeatSchedule) -> Bool {
        due == previous.next && zone == previous.zone && alarm == previous.alarm && ruleKey == previous.ruleKey
    }


    init?(_ item: EKReminder) {
        self.init(completed: item.isCompleted, rules: item.recurrenceRules,
                  components: item.dueDateComponents, alarms: item.alarms ?? [])
    }

    // The offline probe can check exactly the same rules without opening an EventKit store.
    init?(completed: Bool, rules: [EKRecurrenceRule]?, components: DateComponents?, alarms: [EKAlarm]) {
        guard !completed, let rules = rules, rules.count == 1,
              let rule = rules.first,
              let parts = components, let y = parts.year, (1970...9998).contains(y),
              parts.month != nil, parts.day != nil, let hour = parts.hour, let minute = parts.minute,
              (parts.nanosecond ?? 0) == 0 else { return nil }
        var cal = parts.calendar ?? Calendar(identifier: .gregorian)
        guard cal.identifier == .gregorian else { return nil }
        cal.timeZone = parts.timeZone ?? .current
        guard parts.isValidDate(in: cal), let due = cal.date(from: parts),
              let (next, key) = Self.advance(rule, due, cal),
              cal.component(.hour, from: due) == hour, cal.component(.minute, from: due) == minute,
              due.timeIntervalSince1970 >= 0,
              cal.component(.hour, from: next) == hour, cal.component(.minute, from: next) == minute else { return nil }
        guard alarms.count <= 1 else { return nil }
        if let first = alarms.first {
            guard first.structuredLocation == nil else { return nil }
            if let absolute = first.absoluteDate { self.alarm = .absoluteOffset(absolute.timeIntervalSince(due)) }
            else { self.alarm = .relative(first.relativeOffset) }
        } else { self.alarm = .none }
        daily = rule.frequency == .daily && rule.interval == 1
        // Extended routing is opt-in via its own metadata, and only for a single
        // absolute display alarm exactly at the due time. No date-only fallback.
        if !daily {
            guard let alarm = alarms.first, alarm.type == .display, alarm.proximity == .none,
                  alarm.absoluteDate == due else { return nil }
        }
        self.ruleKey = key
        self.due = due; self.next = next; self.zone = cal.timeZone
    }

    func canComplete(at now: Date) -> Bool {
        var cal = Calendar(identifier: .gregorian)
        cal.timeZone = zone
        // Early completion has no look-ahead limit. Older overdue days are unchanged:
        // EventKit may skip occurrences while catching up to today.
        return cal.compare(due, to: now, toGranularity: .day) != .orderedAscending
    }
}

// Snapshot-only explanation. Never authorizes a write or participates in a revision.
private struct RepeatDiagnostics: Encodable {
    var frequency: String?
    var interval: Int?
    var days: [String] = []
    var reason: String?

    init(recurring: Bool, rules: [EKRecurrenceRule]?, components: DateComponents?,
         alarms: [EKAlarm], schedule: RepeatSchedule?, titleTooLong: Bool) {
        guard recurring else { reason = "NON_RECURRING"; return }
        guard let rules = rules, rules.count == 1, let rule = rules.first else {
            reason = "UNSUPPORTED_RULE"; return
        }
        interval = rule.interval
        switch rule.frequency {
        case .daily: frequency = "daily"
        case .weekly: frequency = "weekly"
        case .monthly: frequency = "monthly"
        case .yearly: frequency = "yearly"
        @unknown default: reason = "UNSUPPORTED_RULE"; return
        }
        var cal = components?.calendar ?? Calendar(identifier: .gregorian)
        cal.timeZone = components?.timeZone ?? .current
        if rule.frequency == .weekly {
            var selected = Set((rule.daysOfTheWeek ?? []).map { $0.dayOfTheWeek.rawValue })
            if selected.isEmpty, let parts = components, parts.year != nil, parts.month != nil,
               parts.day != nil, parts.isValidDate(in: cal), let date = cal.date(from: parts) {
                selected.insert(cal.component(.weekday, from: date))
            }
            let names = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
            days = zip([2, 3, 4, 5, 6, 7, 1], names).compactMap { selected.contains($0.0) ? $0.1 : nil }
        }
        guard let parts = components, parts.year != nil, parts.month != nil, parts.day != nil else {
            reason = "NO_DUE_DATE"; return
        }
        guard parts.hour != nil, parts.minute != nil else { reason = "NO_DUE_TIME"; return }
        guard rule.recurrenceEnd == nil else { reason = "RECURRENCE_END"; return }
        guard let alarm = alarms.first else { reason = "NO_ALARM"; return }
        guard alarms.count == 1 else { reason = "MULTIPLE_ALARMS"; return }
        guard alarm.structuredLocation == nil, alarm.proximity == .none else { reason = "LOCATION_ALARM"; return }
        guard let instant = alarm.absoluteDate else { reason = "RELATIVE_ALARM"; return }
        guard alarm.type == .display else { reason = "UNSUPPORTED_ALARM"; return }
        // Only explain offsets rejected by the extended rules. Daily-once allows an offset.
        if schedule == nil {
            if !(rule.frequency == .daily && rule.interval == 1), parts.isValidDate(in: cal),
               let due = cal.date(from: parts), due != instant {
                reason = instant < due ? "EARLY_ALARM" : "LATE_ALARM"
            } else { reason = "UNSUPPORTED_RULE" }
        } else if titleTooLong { reason = "TITLE_TOO_LONG" }
    }
}

private struct MoveSchedule: Equatable {
    enum Alarm: Equatable { case absolute(Date), relative(TimeInterval) }
    let due: DateComponents?
    let alarm: Alarm?

    init?(_ item: EKReminder) {
        guard !item.isCompleted, !item.hasRecurrenceRules else { return nil }
        let alarms = item.alarms ?? []
        guard alarms.count <= 1 else { return nil }
        due = item.dueDateComponents
        if let first = alarms.first {
            guard first.structuredLocation == nil else { return nil }
            alarm = first.absoluteDate.map { .absolute($0) } ?? .relative(first.relativeOffset)
        } else {
            alarm = nil
        }
    }
}

private struct DueUpdate {
    let components: DateComponents?
    let alarm: Date?

    static func parse(_ value: String?, timeZone: TimeZone) -> DueUpdate? {
        guard let text = value else { return DueUpdate(components: nil, alarm: nil) }
        var cal = Calendar(identifier: .gregorian)
        let utc = TimeZone(secondsFromGMT: 0)!
        if text.range(of: #"^[0-9]{4}-[0-9]{2}-[0-9]{2}$"#, options: .regularExpression) != nil {
            let parts = text.split(separator: "-").compactMap { Int($0) }
            guard parts.count == 3, (1...9999).contains(parts[0]) else { return nil }
            cal.timeZone = utc
            var day = DateComponents(calendar: cal, year: parts[0], month: parts[1], day: parts[2])
            guard day.isValidDate(in: cal) else { return nil }
            day.timeZone = nil  // Calendar day, not midnight and not an alarm.
            return DueUpdate(components: day, alarm: nil)
        }
        guard text.range(of: #"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$"#, options: .regularExpression) != nil else { return nil }
        let formatter = ISO8601DateFormatter()
        guard let instant = formatter.date(from: text), formatter.string(from: instant) == text,
              instant.timeIntervalSince1970 >= 0, instant.timeIntervalSince1970 < 253402300799 else { return nil }
        cal.timeZone = timeZone
        let parts: Set<Calendar.Component> = [.calendar, .timeZone, .year, .month, .day, .hour, .minute, .second]
        var components = cal.dateComponents(parts, from: instant)
        if cal.date(from: components) != instant {  // Repeated local hour during a DST transition.
            cal.timeZone = utc
            components = cal.dateComponents(parts, from: instant)
        }
        return DueUpdate(components: components, alarm: instant)
    }
}

private func safeToReschedule(_ alarms: [EKAlarm], due: String?) -> Bool {
    guard !alarms.isEmpty else { return true }
    guard alarms.count == 1, let alarm = alarms.first, alarm.type == .display,
          alarm.structuredLocation == nil, let date = alarm.absoluteDate else { return false }
    return ISO8601DateFormatter().string(from: date) == due
}

private final class NoRedirect: NSObject, URLSessionTaskDelegate {
    func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest: URLRequest, completionHandler: @escaping (URLRequest?) -> Void) { completionHandler(nil) }
}

private final class Pilot {
    let store = EKEventStore()
    private let iso = ISO8601DateFormatter()
    private var observer: NSObjectProtocol?
    private var busy = false
    private var again = false
    private var lastStatus = ""
    private var ack: Ack?
    private var activeFetch: UUID?
    private let sessionID = rid()
    private var selected = Set<String>()
    private var policy: String?
    private var activePaging = false
    private var diagnosticLists = Set<String>()
    private var activeSentAt: Int64 = 0
    private var historyMode = false
    private var historyReady = false
    private var historyDirty = true
    private var historyRun: UUID?
    private var historySending = false
    private var historyStarted = Date.distantPast
    private var historySentAt: Int64 = 0
    private lazy var historyStore = EKEventStore()
    private let queue = URLSession(configuration: {
        let c = URLSessionConfiguration.ephemeral
        c.timeoutIntervalForRequest = 4; c.timeoutIntervalForResource = 4
        c.httpShouldSetCookies = false; c.httpCookieStorage = nil; c.urlCredentialStorage = nil; c.urlCache = nil
        return c
    }(), delegate: NoRedirect(), delegateQueue: nil)

    func log(_ message: String) {
        guard lastStatus != message else { return }
        lastStatus = message
        let file = root.appendingPathComponent("probe.log")
        let fm = FileManager.default
        if ((try? fm.attributesOfItem(atPath: file.path)[.size] as? NSNumber)?.intValue ?? 0) >= 131_072 {
            try? fm.removeItem(at: file)
            guard !fm.fileExists(atPath: file.path) else { return }
        }
        if !fm.fileExists(atPath: file.path) { _ = fm.createFile(atPath: file.path, contents: nil, attributes: [.posixPermissions: 0o600]) }
        guard let out = FileHandle(forWritingAtPath: file.path) else { return }
        out.seekToEndOfFile(); out.write(Data("\(iso.string(from: Date())) \(message)\n".utf8)); out.closeFile()
    }

    func calendars(using alternate: EKEventStore? = nil) -> [String: EKCalendar]? {
        let store = alternate ?? self.store
        // Never auto-select or transfer reminders from other types of account.
        let sources = store.sources.filter { $0.sourceType == .calDAV && $0.title == "iCloud" }
        guard sources.count == 1 else { return nil }
        let sourceID = sources[0].sourceIdentifier
        let calendars = store.calendars(for: .reminder).filter { $0.source.sourceIdentifier == sourceID }
        guard calendars.count <= 150 else { return nil }
        var result: [String: EKCalendar] = [:]
        for list in calendars {
            let key = hash(list.calendarIdentifier)
            guard result.updateValue(list, forKey: key) == nil else { return nil }
        }
        return result
    }

    func authorize(_ marker: URL) {
        store.requestAccess(to: .reminder) { granted, error in
            DispatchQueue.main.async {
                guard granted && error == nil else { self.log("ERROR: Reminders permission not granted."); exit(1) }
                guard let lists = self.calendars(), !lists.isEmpty else { self.log("ERROR: No identifiable iCloud Reminders account or lists. Nothing paired."); exit(1) }
                do { try Data("authorized\n".utf8).write(to: marker, options: .atomic); exit(0) }
                catch { self.log("ERROR: Could not write authorization marker."); exit(1) }
            }
        }
    }

    private func due(_ item: EKReminder) -> String? {
        guard let c = item.dueDateComponents, let y = c.year, let m = c.month, let d = c.day,
              (1...9999).contains(y), (1...12).contains(m), (1...31).contains(d) else { return nil }
        if c.hour == nil && c.minute == nil { return String(format: "%04d-%02d-%02d", y, m, d) }
        var cal = c.calendar ?? Calendar(identifier: .gregorian)
        cal.timeZone = c.timeZone ?? .current
        return cal.date(from: c).map { iso.string(from: $0) }
    }

    private var repeatAttempts: [String: TimeInterval] = [:]

    private func row(_ item: EKReminder, diagnostics: Bool = false) -> Row {
        let uid = hash(item.calendarItemIdentifier)
        let title = (item.title ?? "").unicodeScalars.prefix(180).map { String($0) }.joined()
        let revision = hash("\(uid)|\(item.calendar.calendarIdentifier)|\(item.isCompleted)|\(item.lastModifiedDate?.timeIntervalSinceReferenceDate ?? 0)")
        let alarm = (item.alarms ?? []).filter { $0.structuredLocation == nil }.compactMap { $0.absoluteDate }.min()
        let date = due(item)
        let schedule = RepeatSchedule(item)
        var provenance = [revision, title, date ?? "", alarm.map { String(ms($0)) } ?? ""]
        if let s = schedule {
            provenance += [s.daily ? "daily" : s.ruleKey, s.zone.identifier, String(ms(s.next)), String(describing: s.alarm)]
        }
        let version = hash(provenance.joined(separator: "|"))
        var result = Row(uid: uid, rev: version, title: title, done: item.isCompleted,
                   recurring: item.hasRecurrenceRules, due: date, alarm: alarm.map { ms($0) },
                   repeat_next_ms: schedule.flatMap { $0.daily ? ms($0.next) : nil },
                   route_next_ms: schedule.flatMap { $0.daily ? nil : ms($0.next) },
                   route_rule: schedule.flatMap { $0.daily ? nil : hash($0.ruleKey) })
        if diagnostics && !result.done {
            result.repeat_diagnostics = RepeatDiagnostics(recurring: result.recurring, rules: item.recurrenceRules,
                components: item.dueDateComponents, alarms: item.alarms ?? [], schedule: schedule,
                titleTooLong: (item.title ?? "").unicodeScalars.count > 180)
        }
        return result
    }

    private func fetch(_ lists: [EKCalendar], completedNear date: Date? = nil, through end: Date? = nil,
                       using alternate: EKEventStore? = nil,
                       then: @escaping ([EKReminder]?) -> Void) {
        let store = alternate ?? self.store
        let fetchID = UUID()
        activeFetch = fetchID
        let activeOnly = historyMode && date == nil
        let predicate: NSPredicate
        if let date = date {
            predicate = store.predicateForCompletedReminders(withCompletionDateStarting: date.addingTimeInterval(-1),
                                                              ending: end ?? date.addingTimeInterval(1), calendars: lists)
        } else if activeOnly {
            predicate = store.predicateForIncompleteReminders(withDueDateStarting: nil, ending: nil, calendars: lists)
        } else {
            predicate = store.predicateForReminders(in: lists)
        }
        let token = store.fetchReminders(matching: predicate) { output in
            DispatchQueue.main.async {
                guard self.activeFetch == fetchID else { return }
                self.activeFetch = nil; then(activeOnly ? output?.filter { !$0.isCompleted } : output)
            }
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + 5) {
            guard self.activeFetch == fetchID else { return }
            self.activeFetch = nil
            store.cancelFetchRequest(token)
            then(nil)
        }
    }

    func start(_ config: Pairing) {
        log("STARTED: iCloud Reminders Bridge")
        observer = NotificationCenter.default.addObserver(forName: .EKEventStoreChanged, object: nil, queue: .main) { [weak self] _ in
            self?.historyDirty = true
            self?.sync(config)
        }
        Timer.scheduledTimer(withTimeInterval: 3, repeats: true) { [weak self] _ in self?.sync(config) }
        sync(config)
    }

    private func finish(_ config: Pairing) {
        busy = false
        if again { again = false; sync(config) }
    }

    private func sync(_ config: Pairing) {
        if busy { again = true; return }
        guard EKEventStore.authorizationStatus(for: .reminder) == .authorized, let calendars = calendars() else {
            log("WAITING: Reminders permission or iCloud account is unavailable."); return
        }
        busy = true
        let catalog = calendars.mapValues { list -> String in
            let title = list.title.unicodeScalars.prefix(180).map { String($0) }.joined()
            return title.isEmpty ? "(untitled)" : title
        }
        let chosen = calendars.filter { self.selected.contains($0.key) }
        guard policy != nil, !chosen.isEmpty else { send(config, catalog, policy == nil ? nil : [:]); return }
        // Never fetch reminder content belonging to unselected calendars.
        fetch(Array(chosen.values)) { items in
            guard let items = items, let current = self.calendars(), Set(current.keys) == Set(calendars.keys) else {
                self.log("WAITING: Could not read the full selection; sending list names only.")
                self.send(config, catalog, nil); return
            }
            var snapshot: [String: [Row]] = [:]
            for (key, list) in chosen {
                let diagnostics = self.diagnosticLists.contains(key)
                snapshot[key] = items.filter { $0.calendar.calendarIdentifier == list.calendarIdentifier }.map {
                    self.row($0, diagnostics: diagnostics)
                }
            }
            guard self.activePaging || snapshot.values.allSatisfy({ $0.count <= 100 }) else {
                self.log("WAITING: A selected list exceeds the legacy 100-item limit; update HA to enable active paging.")
                self.send(config, catalog, nil); return
            }
            if snapshot.values.contains(where: { $0.count > 100 }) {
                self.sendActive(config, catalog, activeBatches(snapshot, scan: rid())[...])
            } else {
                self.send(config, catalog, snapshot)
            }
        }
    }

    private func sendActive(_ config: Pairing, _ catalog: [String: String], _ batches: ArraySlice<ActiveBatch>) {
        guard let batch = batches.first else { send(config, catalog, nil); return }
        send(config, catalog, batch.lists, batches: batches)
    }

    private func send(_ config: Pairing, _ catalog: [String: String], _ lists: [String: [Row]]?,
                      batches: ArraySlice<ActiveBatch>? = nil) {
        let id = rid()
        let sentMode = historyMode, sentPaging = activePaging
        let page = batches?.first?.page
        activeSentAt = max(ms(), activeSentAt + 1)
        let snapshot = Snapshot(active_paging_v1: sentPaging ? true : nil, active_page: page,
                                active_lists: page == nil ? nil : lists, history_v1: sentMode ? true : nil,
                                ts: activeSentAt, rid: id, sid: sessionID, catalog: catalog, policy: policy,
                                lists: page == nil ? lists : nil, ack: page?.last == false ? nil : ack)
        guard let payload = try? JSONEncoder().encode(snapshot),
              let sealed = try? AES.GCM.seal(payload, using: config.key, authenticating: requestAAD),
              let bytes = sealed.combined?.base64EncodedData() else {
            log("ERROR: Could not encode/encrypt snapshot."); finish(config); return
        }
        guard bytes.count <= maxBox else {
            if let lists = lists, batches == nil {
                if sentPaging && lists.values.contains(where: { !$0.isEmpty }) {
                    sendActive(config, catalog, activeBatches(lists, scan: rid())[...])
                } else { send(config, catalog, nil) }
                return
            }
            log(page == nil ? "WAITING: Catalog above bridge size limit." : "WAITING: Active page above bridge size limit.")
            finish(config); return
        }
        var request = URLRequest(url: config.url)
        request.httpMethod = "POST"
        request.httpBody = bytes
        request.setValue("application/octet-stream", forHTTPHeaderField: "Content-Type")
        queue.dataTask(with: request) { data, res, error in
            DispatchQueue.main.async {
                guard error == nil, let http = res as? HTTPURLResponse, http.statusCode == 200,
                      let data = data, data.count <= 4096, let decoded = Data(base64Encoded: data),
                      let box = try? AES.GCM.SealedBox(combined: decoded),
                      let plain = try? AES.GCM.open(box, using: config.key, authenticating: responseAAD),
                      let reply = try? JSONDecoder().decode(Reply.self, from: plain), reply.rid == id, reply.paired else {
                    self.log("WAITING: HA did not return an authenticated response. Check connection and clocks.")
                    if batches != nil { self.send(config, catalog, nil) } else { self.finish(config) }
                    return
                }
                if let batches = batches {
                    guard reply.active_paging_v1 == true, reply.active_page_accepted == true else {
                        self.log("WAITING: HA did not acknowledge the active page; refreshing the selection.")
                        self.send(config, catalog, nil); return
                    }
                    if page?.last == false {
                        self.sendActive(config, catalog, batches.dropFirst()); return
                    }
                }
                guard let listIDs = reply.selection, listIDs.count <= 10,
                      listIDs.allSatisfy({ decodeKey($0) != nil }), let newPolicy = reply.policy else {
                    self.log("WAITING: HA reply did not include the authorized selection.")
                    self.finish(config); return
                }
                if lists != nil && self.policy == newPolicy { self.ack = nil }
                let newMode = reply.history_v1 == true
                let changed = self.selected != Set(listIDs) || self.policy != newPolicy || sentMode != newMode
                self.selected = Set(listIDs); self.policy = newPolicy; self.historyMode = newMode
                self.activePaging = newMode && reply.active_paging_v1 == true
                self.diagnosticLists = self.activePaging ? reply.diagnosticLists : []
                self.historyReady = !changed && newMode
                if changed { self.historyDirty = true }
                self.log(lists == nil && !listIDs.isEmpty ? "SYNCED: catalog only; waiting for a valid item snapshot." : "SYNCED: HA acknowledged the bridge.")
                if let route = reply.route_repeat_cleanup_command ?? reply.route_repeat_command {
                    let command = route.occurrence.request
                    let cleanup = reply.route_repeat_cleanup_command != nil
                    if route.deleteCompleted == cleanup, !cleanup || reply.route_repeat_command == nil,
                       !changed, newMode, self.activePaging, lists != nil, reply.repeat_command == nil,
                       reply.command == nil, reply.edit_command == nil, reply.move_command == nil,
                       reply.move_rename_command == nil, reply.reopen_command == nil,
                       self.selected.contains(command.slot), self.selected.contains(route.destination) {
                        self.routeRepeat(config, route)
                    } else {
                        if changed { self.again = true }
                        self.finish(config)
                    }
                } else if let rename = reply.move_rename_command {
                    // Never fall through to move-only (or another write) for a combined command.
                    if !changed, lists != nil, reply.command == nil, reply.edit_command == nil, reply.move_command == nil,
                       reply.reopen_command == nil, reply.repeat_command == nil,
                       self.selected.contains(rename.move.request.slot), self.selected.contains(rename.move.destination) {
                        self.move(config, rename.move, newTitle: rename.new_title)
                    } else {
                        if changed { self.again = true }
                        self.finish(config)
                    }
                } else if let repeatCommand = reply.repeat_command {
                    // Never fall through to the legacy completion path for a recurring command.
                    if !changed, newMode, lists != nil, reply.reopen_command == nil, reply.command == nil,
                       reply.edit_command == nil, reply.move_command == nil, self.selected.contains(repeatCommand.request.slot) {
                        self.completeRepeat(config, repeatCommand)
                    } else {
                        if changed { self.again = true }
                        self.finish(config)
                    }
                } else if !changed, newMode, let reopen = reply.reopen_command,
                   reply.command == nil, reply.edit_command == nil, reply.move_command == nil,
                   self.selected.contains(reopen.request.slot) {
                    self.reopen(config, reopen)
                } else if !changed, reply.reopen_command == nil, let move = reply.move_command, reply.command == nil, reply.edit_command == nil,
                   self.selected.contains(move.request.slot), self.selected.contains(move.destination) {
                    self.move(config, move)
                } else if !changed, reply.reopen_command == nil, let edit = reply.edit_command, reply.command == nil, reply.move_command == nil,
                          self.selected.contains(edit.request.slot) {
                    self.write(config, edit.request, changes: edit.changes)
                } else if !changed, reply.reopen_command == nil, let command = reply.command, reply.edit_command == nil, reply.move_command == nil,
                          self.selected.contains(command.slot) {
                    self.write(config, command)
                } else {
                    if changed { self.again = true }
                    self.finish(config)
                    self.updateHistory(config)
                }
            }
        }.resume()
    }

    private func updateHistory(_ config: Pairing) {
        let end = Date()
        let elapsed = end.timeIntervalSince(historyStarted)
        guard historyReady, historyRun == nil, !historySending, let policy = policy, !selected.isEmpty,
              (elapsed >= 30 || (historyDirty && elapsed >= 3) || elapsed < 0),
              EKEventStore.authorizationStatus(for: .reminder) == .authorized else { return }
        let sources = historyStore.sources.filter { $0.sourceType == .calDAV && $0.title == "iCloud" }
        guard sources.count == 1 else { return }
        let chosen = historyStore.calendars(for: .reminder).filter { calendar in
            calendar.source.sourceIdentifier == sources[0].sourceIdentifier
                && selected.contains(hash(calendar.calendarIdentifier))
        }
        let slots = selected
        guard chosen.count == slots.count, Set(chosen.map { hash($0.calendarIdentifier) }) == slots else { return }
        historyStarted = end; historyDirty = false
        let run = UUID()
        historyRun = run
        let start = end.addingTimeInterval(-historyWindow)
        let predicate = historyStore.predicateForCompletedReminders(withCompletionDateStarting: start, ending: end, calendars: chosen)
        let token = historyStore.fetchReminders(matching: predicate) { output in
            DispatchQueue.main.async {
                guard self.historyRun == run else { return }
                guard self.historyReady, self.policy == policy, self.selected == slots, let items = output else {
                    self.historyRun = nil; self.historyDirty = true; return
                }
                var grouped: [String: [HistoryRow]] = [:]
                let slotByCalendar = Dictionary(uniqueKeysWithValues: chosen.map { ($0.calendarIdentifier, hash($0.calendarIdentifier)) })
                for item in items {
                    guard item.isCompleted, let doneAt = item.completionDate, start <= doneAt, doneAt <= end,
                          let slot = slotByCalendar[item.calendar.calendarIdentifier] else { continue }
                    let current = self.row(item)
                    grouped[slot, default: []].append(HistoryRow(uid: current.uid, rev: current.rev, title: current.title,
                                                                 completed_ms: ms(doneAt), recurring: current.recurring))
                }
                let pages = slots.sorted().flatMap { self.historyPages(slot: $0, rows: grouped[$0] ?? []) }
                self.historyRun = nil; self.historySending = true
                self.sendHistory(config, policy: policy, slots: slots, pages: pages[...])
            }
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + 8) {
            // Timeout only the EventKit read, not the network pages already in flight.
            guard self.historyRun == run else { return }
            self.historyStore.cancelFetchRequest(token)
            self.historyRun = nil; self.historyDirty = true
        }
    }

    private func historyPages(slot: String, rows: [HistoryRow]) -> [HistoryPage] {
        let scan = rid()
        let ordered = rows.sorted {
            $0.completed_ms == $1.completed_ms ? $0.uid < $1.uid : $0.completed_ms > $1.completed_ms
        }
        let kept = Array(ordered.prefix(historyLimit))
        if kept.isEmpty { return [HistoryPage(slot: slot, scan: scan, offset: 0, rows: [], last: true, more: false)] }
        return stride(from: 0, to: kept.count, by: historyPageSize).map { offset in
            let end = min(kept.count, offset + historyPageSize)
            let last = end == kept.count
            return HistoryPage(slot: slot, scan: scan, offset: offset, rows: Array(kept[offset..<end]),
                               last: last, more: last && rows.count > historyLimit)
        }
    }

    private func sendHistory(_ config: Pairing, policy: String, slots: Set<String>, pages: ArraySlice<HistoryPage>) {
        guard historyReady, self.policy == policy, selected == slots, let page = pages.first else {
            historySending = false; return
        }
        let id = rid()
        historySentAt = max(ms(), historySentAt + 1)
        let envelope = HistoryEnvelope(ts: historySentAt, rid: id, sid: sessionID, policy: policy, history: page)
        guard let payload = try? JSONEncoder().encode(envelope),
              let sealed = try? AES.GCM.seal(payload, using: config.key, authenticating: requestAAD),
              let bytes = sealed.combined?.base64EncodedData(), bytes.count <= maxBox else {
            sendHistory(config, policy: policy, slots: slots, pages: pages.drop(while: { $0.slot == page.slot })); return
        }
        var request = URLRequest(url: config.url)
        request.httpMethod = "POST"; request.httpBody = bytes
        request.setValue("application/octet-stream", forHTTPHeaderField: "Content-Type")
        queue.dataTask(with: request) { data, res, error in
            DispatchQueue.main.async {
                let remaining: ArraySlice<HistoryPage>
                if error == nil, (res as? HTTPURLResponse)?.statusCode == 200,
                   let data = data, data.count <= 4096, let decoded = Data(base64Encoded: data),
                   let box = try? AES.GCM.SealedBox(combined: decoded),
                   let plain = try? AES.GCM.open(box, using: config.key, authenticating: responseAAD),
                   let reply = try? JSONDecoder().decode(Reply.self, from: plain), reply.rid == id, reply.paired {
                    remaining = pages.dropFirst()
                } else {
                    // A failed list must not publish a partial result or stop other lists.
                    remaining = pages.drop(while: { $0.slot == page.slot })
                }
                self.sendHistory(config, policy: policy, slots: slots, pages: remaining)
            }
        }.resume()
    }

    private func move(_ config: Pairing, _ operation: MoveCommand, newTitle: String? = nil) {
        let command = operation.request
        func report(_ movedUID: String? = nil, _ message: String = "MOVE REJECTED: expired, stale, unsupported reminder, or invalid list.") {
            ack = Ack(id: command.id, saved: movedUID != nil, moved_uid: movedUID)
            log(message)
            again = true; finish(config)
        }
        guard command.expires > ms(), command.expires <= ms() + 13_000,
              command.slot != operation.destination, newTitle.map(MoveRenameCommand.validTitle) ?? true,
              EKEventStore.authorizationStatus(for: .reminder) == .authorized,
              let lists = calendars(), let source = lists[command.slot], let target = lists[operation.destination],
              source.allowsContentModifications, target.allowsContentModifications else { report(); return }
        fetch([source, target]) { items in
            guard command.expires > ms(), let items = items, let lists = self.calendars(),
                  let from = lists[command.slot], let to = lists[operation.destination],
                  from.calendarIdentifier == source.calendarIdentifier, to.calendarIdentifier == target.calendarIdentifier,
                  from.allowsContentModifications, to.allowsContentModifications,
                  self.activePaging || items.filter({ $0.calendar.calendarIdentifier == to.calendarIdentifier }).count < 100,
                  let item = items.first(where: {
                      $0.calendar.calendarIdentifier == from.calendarIdentifier && hash($0.calendarItemIdentifier) == command.uid
                  }), self.row(item).rev == command.rev, let schedule = MoveSchedule(item) else { report(); return }
            let title: String? = newTitle ?? item.title
            let (start, notes, priority) = (item.startDateComponents, item.notes, item.priority)
            // Update the existing reminder with one save. Never create or delete it here.
            item.calendar = to
            if let newTitle = newTitle { item.title = newTitle }
            do { try self.store.save(item, commit: true) }
            catch { self.store.reset(); report(nil, "MOVE NOT CONFIRMED: EventKit save failed."); return }
            guard item.calendar.calendarIdentifier == to.calendarIdentifier,
                  item.title == title, MoveSchedule(item) == schedule,
                  newTitle == nil || (item.startDateComponents == start && item.notes == notes && item.priority == priority) else {
                self.store.reset()
                report(nil, "MOVE NOT CONFIRMED: EventKit saved but reminder fields differ."); return
            }
            let uid = hash(item.calendarItemIdentifier)
            self.store.reset()
            report(uid, "MOVE SAVED: sending refreshed state for both lists.")
        }
    }

    private func reopen(_ config: Pairing, _ operation: ReopenCommand) {
        let command = operation.request
        func report(_ saved: Bool) {
            ack = Ack(id: command.id, saved: saved)
            historyDirty = true; again = true; finish(config)
        }
        let now = ms()
        guard historyMode, command.expires > now, command.expires <= now + 13_000,
              operation.completed_ms >= now - Int64(historyWindow * 1000), operation.completed_ms <= now,
              EKEventStore.authorizationStatus(for: .reminder) == .authorized,
              let list = calendars()?[command.slot], list.allowsContentModifications else { report(false); return }
        let completed = Date(timeIntervalSince1970: Double(operation.completed_ms) / 1000)
        fetch([list]) { active in
            guard command.expires > ms(), let active = active,
                  self.activePaging || active.count < 100 else { report(false); return }
            self.fetch([list], completedNear: completed) { items in
                guard command.expires > ms(), let current = self.calendars()?[command.slot],
                      current.calendarIdentifier == list.calendarIdentifier, current.allowsContentModifications,
                      let item = items?.first(where: { hash($0.calendarItemIdentifier) == command.uid }),
                      item.calendar.calendarIdentifier == current.calendarIdentifier,
                      item.isCompleted, !item.hasRecurrenceRules,
                      item.completionDate.map({ ms($0) }) == operation.completed_ms,
                      self.row(item).rev == command.rev else { report(false); return }
                item.isCompleted = false
                do { try self.store.save(item, commit: true); report(!item.isCompleted) }
                catch { self.store.reset(); report(false) }
            }
        }
    }

    // Two distinct saves, never a move. Only a fresh read of the exact new UID
    // and the unchanged original may unlock completion. Never delete or retry a copy.
    private func routeRepeat(_ config: Pairing, _ route: RouteCommand, baseline: Set<String>? = nil) {
        let command = route.occurrence.request
        func reject(_ reason: String) {
            ack = Ack(id: command.id, saved: false)
            log("ROUTE STOPPED: " + reason)
            again = true; finish(config)
        }
        guard historyMode, activePaging, command.slot != route.destination,
              EKEventStore.authorizationStatus(for: .reminder) == .authorized,
              let lists = calendars(), let source = lists[command.slot], let target = lists[route.destination],
              source.allowsContentModifications, target.allowsContentModifications else { reject("list not writable"); return }
        if route.deleteCompleted {
            guard source.title.lowercased() == "repeat", command.expires > ms(), command.expires <= ms() + 13_000,
                  command.id.count == 32, command.id.utf8.allSatisfy({ (48...57).contains($0) || (97...102).contains($0) }),
                  pairing(at: root.appendingPathComponent("endpoint")) == config else { reject("cleanup scope unavailable"); return }
            if baseline == nil {
                // Snapshot the entire completion interval that subsequent reads can see.
                self.fetch([source], completedNear: Date().addingTimeInterval(-2), through: Date().addingTimeInterval(1)) { rows in
                    guard let rows = rows else { reject("cannot verify prior completions"); return }
                    self.routeRepeat(config, route, baseline: Set(rows.map { hash($0.calendarItemIdentifier) }))
                }
                return
            }
        }
        fetch([source, target]) { items in
            guard let items = items, let lists = self.calendars(), let from = lists[command.slot],
                  let to = lists[route.destination], from.allowsContentModifications, to.allowsContentModifications,
                  let original = items.first(where: {
                      $0.calendar.calendarIdentifier == from.calendarIdentifier && hash($0.calendarItemIdentifier) == command.uid
                  }), self.row(original).rev == command.rev, let due = self.due(original),
                  let schedule = RepeatSchedule(original), ms(schedule.next) == route.occurrence.next_ms,
                  schedule.canComplete(at: Date()), let alarm = original.alarms?.first, alarm.type == .display,
                  let instant = alarm.absoluteDate, ms(instant) == route.alarm_ms,
                  route.permits(original.title ?? "", now: ms()) else { reject("stale or unsupported repeat alarm"); return }
            if route.deleteCompleted {
                guard from.title.lowercased() == "repeat", items.filter({ $0.calendar.calendarIdentifier == from.calendarIdentifier
                    && $0.title == original.title && self.due($0) == due }).count == 1
                    else { reject("ambiguous source"); return }
            }
            let existing = items.filter { $0.calendar.calendarIdentifier == to.calendarIdentifier }
            guard !existing.contains(where: { item in
                item.title == route.new_title && self.due(item) == due && self.row(item).alarm == route.alarm_ms
            }) else { reject("matching destination already exists"); return }
            let copy = EKReminder(eventStore: self.store)
            copy.calendar = to
            copy.title = route.new_title
            copy.dueDateComponents = original.dueDateComponents
            copy.alarms = [EKAlarm(absoluteDate: instant)]
            guard EKEventStore.authorizationStatus(for: .reminder) == .authorized,
                  claimRoute(in: root, uid: command.uid, due: ms(schedule.due)) else {
                reject("already attempted or cannot reserve occurrence; check both lists"); return
            }
            guard route.permits(original.title ?? "", now: ms()) else { reject("expired before copy"); return }
            do { try self.store.save(copy, commit: true) }
            catch { self.store.reset(); reject("copy not confirmed; check both lists"); return }
            let createdID = copy.calendarItemIdentifier
            guard !createdID.isEmpty else {
                self.store.reset(); reject("missing copy ID; check both lists"); return
            }
            let prior = baseline.map { $0.union(items.map { hash($0.calendarItemIdentifier) }) }
            let proof = RouteProof(route: route, uid: hash(createdID), due: due, priorIDs: prior)
            guard proof.uid != command.uid, !existing.contains(where: { hash($0.calendarItemIdentifier) == proof.uid }) else {
                self.store.reset(); reject("ambiguous copy; check both lists"); return
            }
            self.store.reset()
            self.completeRepeat(config, route.occurrence, copy: proof)
        }
    }

    private func completeRepeat(_ config: Pairing, _ operation: RepeatCommand, copy: RouteProof? = nil) {
        let command = operation.request
        func report(_ proof: String? = nil, deleted: Bool = false) {
            ack = Ack(id: command.id, saved: proof != nil, copied_uid: proof == nil ? nil : copy?.uid,
                      completed_uid: proof, deleted_uid: deleted ? proof : nil)
            historyDirty = true
            if copy?.route.deleteCompleted == true, proof != nil {
                log(deleted ? "ROUTED: new Repeat completion removed and both lists verified locally."
                            : "ROUTED: cleanup not confirmed. Check both lists. No retry.")
            } else if copy != nil {
                log(proof == nil ? "ROUTE UNCONFIRMED: copy may exist; check both lists and next occurrence. No retry."
                                 : "ROUTED: copy, completion and next schedule verified locally.")
            } else {
                log(proof != nil ? "SAVED: daily occurrence and next schedule verified." :
                    "UNCONFIRMED: daily completion rejected or not verified; check Apple Reminders before retrying.")
            }
            again = true; finish(config)
        }
        guard historyMode, command.expires > ms(), command.expires <= ms() + 13_000,
              EKEventStore.authorizationStatus(for: .reminder) == .authorized,
              let list = calendars()?[command.slot], list.allowsContentModifications else { report(); return }
        var verifyLists = [list]
        if let copy = copy {
            guard let target = calendars()?[copy.route.destination], target.allowsContentModifications else { report(); return }
            verifyLists.append(target)
        }
        fetch(verifyLists) { items in
            guard command.expires > ms(), EKEventStore.authorizationStatus(for: .reminder) == .authorized,
                  let current = self.calendars()?[command.slot], current.allowsContentModifications,
                  current.calendarIdentifier == list.calendarIdentifier,
                  let item = items?.first(where: { hash($0.calendarItemIdentifier) == command.uid }),
                  item.calendar.calendarIdentifier == current.calendarIdentifier, let schedule = RepeatSchedule(item),
                  schedule.daily || copy != nil, self.row(item).rev == command.rev, ms(schedule.next) == operation.next_ms else { report(); return }
            let started = Date()
            guard schedule.canComplete(at: started) else { report(); return }
            var copyRevision: String?
            if let copy = copy {
                guard copy.route.permits(item.title ?? "", now: ms()),
                      let target = self.calendars()?[copy.route.destination], target.allowsContentModifications,
                      let result = items?.first(where: { hash($0.calendarItemIdentifier) == copy.uid }),
                      result.calendar.calendarIdentifier == target.calendarIdentifier,
                      copy.matches(self.row(result)), result.alarms?.count == 1,
                      result.alarms?.first?.type == .display, result.alarms?.first?.structuredLocation == nil
                      else { report(); return }
                if copy.route.deleteCompleted {
                    guard current.title.lowercased() == "repeat", let active = items,
                          active.filter({ $0.calendar.calendarIdentifier == current.calendarIdentifier &&
                              $0.title == item.title && self.due($0) == copy.due }).count == 1,
                          active.filter({ $0.calendar.calendarIdentifier == target.calendarIdentifier &&
                              $0.title == copy.route.new_title && self.due($0) == copy.due &&
                              self.row($0).alarm == copy.route.alarm_ms }).count == 1 else { report(); return }
                    copyRevision = self.row(result).rev
                }
            }
            // Ignore a retransmitted/stale occurrence while EventKit publishes a save.
            // A newly displayed occurrence has a different due instant and is not blocked.
            let attempt = "\(command.slot)|\(command.uid)|\(ms(schedule.due))"
            let uptime = ProcessInfo.processInfo.systemUptime
            self.repeatAttempts = self.repeatAttempts.filter { $0.value > uptime }
            guard self.repeatAttempts[attempt] == nil else { report(); return }
            self.repeatAttempts[attempt] = uptime + 30
            let title = item.title ?? ""
            let oldDue = self.due(item)
            item.isCompleted = true
            do { try self.store.save(item, commit: true) }
            catch { self.store.reset(); report(); return }

            // Reread with a fresh store, rather than assuming the object returned by save is the next occurrence.
            func verify() {
                let fresh = EKEventStore()
                guard let freshList = fresh.calendar(withIdentifier: current.calendarIdentifier) else { report(); return }
                func retry() {
                    guard ms() + 350 < command.expires else { report(); return }
                    DispatchQueue.main.asyncAfter(deadline: .now() + 0.3) { verify() }
                }
                self.fetch([freshList], using: fresh) { after in
                    guard let next = after?.first(where: { hash($0.calendarItemIdentifier) == command.uid }),
                          next.calendar.calendarIdentifier == freshList.calendarIdentifier,
                          (next.title ?? "") == title, let observed = RepeatSchedule(next),
                          observed.follows(schedule) else { retry(); return }
                    self.fetch([freshList], completedNear: started, through: Date().addingTimeInterval(1), using: fresh) { completed in
                        let proof = (completed ?? []).filter {
                            $0.isCompleted && $0.calendar.calendarIdentifier == freshList.calendarIdentifier &&
                            ($0.title ?? "") == title && self.due($0) == oldDue &&
                            hash($0.calendarItemIdentifier) != command.uid &&
                            copy?.priorIDs?.contains(hash($0.calendarItemIdentifier)) != true
                        }
                        if copy?.route.deleteCompleted == true && proof.count > 1 { report(); return }
                        guard proof.count == 1, let record = proof.first else { retry(); return }
                        let completedUID = hash(record.calendarItemIdentifier)
                        if let copy = copy, copy.route.deleteCompleted {
                            self.cleanupRoute(config, copy, record, started, title, schedule, copyRevision) { deleted in
                                report(completedUID, deleted: deleted)
                            }
                        } else { report(completedUID) }
                    }
                }
            }
            verify()
        }
    }

    // Only called after a successful copy AND a verified repeat transition. No caller
    // supplies a deletion UID: it is derived locally from this one in-flight save.
    private func cleanupRoute(_ config: Pairing, _ copy: RouteProof, _ record: EKReminder,
                              _ started: Date, _ title: String, _ schedule: RepeatSchedule,
                              _ copyRevision: String?, done: @escaping (Bool) -> Void) {
        let route = copy.route, command = route.occurrence.request
        let identifier = record.calendarItemIdentifier, captured = row(record)
        let finished = record.completionDate, notes = record.notes, priority = record.priority
        guard let prior = copy.priorIDs, !identifier.isEmpty, !prior.contains(captured.uid),
              captured.uid != command.uid, captured.uid != copy.uid, !record.hasRecurrenceRules,
              let stamp = finished, stamp.timeIntervalSince1970 >= floor(started.timeIntervalSince1970),
              stamp <= Date().addingTimeInterval(1), let revision = copyRevision else { done(false); return }

        func permitted() -> Bool {
            return historyMode && activePaging && selected.contains(command.slot) && selected.contains(route.destination)
                && command.expires > ms() && EKEventStore.authorizationStatus(for: .reminder) == .authorized
                && pairing(at: root.appendingPathComponent("endpoint")) == config
        }
        func exactRecord(_ item: EKReminder) -> Bool {
            item.calendarItemIdentifier == identifier && item.isCompleted && !item.hasRecurrenceRules
                && hash(item.calendar.calendarIdentifier) == command.slot && item.title == title
                && due(item) == copy.due && item.completionDate == stamp && row(item).rev == captured.rev
                && item.notes == notes && item.priority == priority
        }
        func check(_ removed: Bool) {
            let fresh = EKEventStore()
            guard permitted(), let lists = calendars(using: fresh), let source = lists[command.slot],
                  let target = lists[route.destination], source.title.lowercased() == "repeat",
                  source.allowsContentModifications, target.allowsContentModifications else { done(false); return }
            self.fetch([source, target], using: fresh) { active in
                guard let active = active, permitted() else { done(false); return }
                let next = active.filter { hash($0.calendarItemIdentifier) == command.uid }
                let matches = active.filter { $0.calendar.calendarIdentifier == target.calendarIdentifier &&
                    $0.title == route.new_title && self.due($0) == copy.due && self.row($0).alarm == route.alarm_ms }
                guard !active.contains(where: { $0.calendarItemIdentifier == identifier }),
                      next.count == 1, let original = next.first,
                      original.calendar.calendarIdentifier == source.calendarIdentifier, original.title == title,
                      let observed = RepeatSchedule(original), observed.follows(schedule), original.alarms?.first?.type == .display,
                      matches.count == 1, let destination = matches.first, copy.matches(self.row(destination)),
                      self.row(destination).rev == revision, destination.alarms?.count == 1,
                      destination.alarms?.first?.type == .display, destination.alarms?.first?.structuredLocation == nil
                      else { done(false); return }
                let nextRevision = self.row(original).rev
                self.fetch([source], completedNear: started, through: Date().addingTimeInterval(1), using: fresh) { rows in
                    guard let rows = rows, permitted(),
                          let liveNext = fresh.calendarItem(withIdentifier: original.calendarItemIdentifier) as? EKReminder,
                          self.row(liveNext).rev == nextRevision,
                          let liveCopy = fresh.calendarItem(withIdentifier: destination.calendarItemIdentifier) as? EKReminder,
                          self.row(liveCopy).rev == revision, copy.matches(self.row(liveCopy)) else { done(false); return }
                    let added = rows.filter { !prior.contains(hash($0.calendarItemIdentifier)) }
                    if removed {
                        // Read back once. Never retry the removal, even on an ambiguous error.
                        done(added.isEmpty && !rows.contains { $0.calendarItemIdentifier == identifier }
                             && fresh.calendarItem(withIdentifier: identifier) == nil)
                        return
                    }
                    guard added.count == 1, let candidate = added.first, exactRecord(candidate),
                          let current = fresh.calendarItem(withIdentifier: identifier) as? EKReminder, exactRecord(current),
                          source.title.lowercased() == "repeat", source.allowsContentModifications,
                          target.allowsContentModifications, permitted() else { done(false); return }
                    do { try fresh.remove(current, commit: true) }
                    catch { done(false); return }
                    check(true)
                }
            }
        }
        check(false)
    }

    private func write(_ config: Pairing, _ command: Command, changes: EditChanges? = nil) {
        func report(_ saved: Bool, completedUID: String? = nil) {
            ack = Ack(id: command.id, saved: saved, completed_uid: completedUID)
            if completedUID != nil { historyDirty = true }
            log(saved ? "SAVED: sending refreshed state." : "REJECTED: expired, stale, unsupported reminder or alarm, or EventKit save failed.")
            again = true; finish(config)
        }
        guard command.expires > ms(), command.expires <= ms() + 13_000,
              EKEventStore.authorizationStatus(for: .reminder) == .authorized, let list = calendars()?[command.slot], list.allowsContentModifications else { report(false); return }
        fetch([list]) { items in
            guard command.expires > ms(), let current = self.calendars()?[command.slot],
                  current.calendarIdentifier == list.calendarIdentifier, current.allowsContentModifications,
                  let item = items?.first(where: { hash($0.calendarItemIdentifier) == command.uid }),
                  item.calendar.calendarIdentifier == current.calendarIdentifier,
                  !item.hasRecurrenceRules, self.row(item).rev == command.rev else { report(false); return }
            if let edit = changes {
                guard !item.isCompleted, edit.title != nil || edit.hasDue else { report(false); return }
                if let title = edit.title {
                    guard !title.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
                          title.unicodeScalars.count <= 180 else { report(false); return }
                }
                if edit.hasDue {
                    let alarms = item.alarms ?? []
                    guard safeToReschedule(alarms, due: self.due(item)),
                          let update = DueUpdate.parse(edit.due, timeZone: item.dueDateComponents?.timeZone ?? .current) else {
                        report(false); return
                    }
                    item.dueDateComponents = update.components
                    // Only an ordinary aligned alarm (or no alarm) is supported in phase one.
                    item.alarms = update.alarm.map { [EKAlarm(absoluteDate: $0)] }
                }
                if let title = edit.title { item.title = title }
            } else {
                if item.isCompleted { report(true); return }
                item.isCompleted = true
            }
            do {
                try self.store.save(item, commit: true)
                if self.historyMode && changes == nil {
                    guard item.isCompleted else { report(false); return }
                    report(true, completedUID: command.uid)
                } else { report(true) }
            }
            catch { self.store.reset(); report(false) }
        }
    }
}

private let args = CommandLine.arguments
if args.count == 3 && args[1] == "--pair" {
    let file = URL(fileURLWithPath: args[2])
    guard let raw = try? String(contentsOf: file, encoding: .utf8),
          var components = URLComponents(string: raw.trimmingCharacters(in: .whitespacesAndNewlines)),
          let secret = components.percentEncodedFragment, let token = decodeKey(secret) else {
        fputs("Invalid pairing line. Copy it from HA with the part after #.\n", stderr); exit(2)
    }
    components.fragment = nil  // The bootstrap secret is never sent as a URL path, query or header.
    guard let url = endpoint(components.string ?? "") else { fputs("Invalid HA address.\n", stderr); exit(2) }
    let client = rid(), pairKey = SymmetricKey(data: token)
    let permanent = Data(HMAC<SHA256>.authenticationCode(for: Data(("mac-reminders-bridge/v2/key:" + client).utf8), using: pairKey))
    let key = SymmetricKey(data: permanent)
    let sid = rid()
    let session = URLSession(configuration: {
        let config = URLSessionConfiguration.ephemeral
        config.timeoutIntervalForRequest = 4; config.timeoutIntervalForResource = 4
        config.httpShouldSetCookies = false; config.httpCookieStorage = nil; config.urlCredentialStorage = nil; config.urlCache = nil
        return config
    }(), delegate: NoRedirect(), delegateQueue: nil)
    defer { session.finishTasksAndInvalidate() }
    for attempt in 0..<4 {
        let enrollment = attempt % 2 == 0
        let id = rid()
        let payload: [String: Any] = enrollment ? ["v": 2, "ts": ms(), "rid": id, "sid": sid, "client": client] :
            ["v": 2, "ts": ms(), "rid": id, "sid": sid, "catalog": [String: String]()]
        guard let clear = try? JSONSerialization.data(withJSONObject: payload),
              let box = try? AES.GCM.seal(clear, using: enrollment ? pairKey : key, authenticating: enrollment ? pairAAD : requestAAD),
              let body = box.combined?.base64EncodedData() else { fputs("Could not encrypt pairing request.\n", stderr); exit(1) }
        var request = URLRequest(url: url)
        request.httpMethod = "POST"; request.httpBody = body
        request.setValue("application/octet-stream", forHTTPHeaderField: "Content-Type")
        let done = DispatchSemaphore(value: 0)
        // Response callback writes only to its own attempt; semaphore synchronizes the result.
        final class Confirmation: @unchecked Sendable { var accepted = false }
        let result = Confirmation()
        let task = session.dataTask(with: request) { data, response, error in
            defer { done.signal() }
            guard error == nil, (response as? HTTPURLResponse)?.statusCode == 200,
                  let data = data, data.count <= 4096, let decoded = Data(base64Encoded: data),
                  let boxed = try? AES.GCM.SealedBox(combined: decoded),
                  let plain = try? AES.GCM.open(boxed, using: key, authenticating: responseAAD),
                  let reply = try? JSONDecoder().decode(Reply.self, from: plain), reply.rid == id, reply.paired else { return }
            result.accepted = true
        }
        task.resume()
        if done.wait(timeout: .now() + 5) == .success && result.accepted {
            print(url.absoluteString); print(hex(permanent)); exit(0)
        }
        task.cancel()
    }
    fputs("HA did not confirm pairing. Check network, clocks, and whether the one-time link is still active.\n", stderr); exit(1)
}
if args.count == 3 && args[1] == "--agent-plist" {
    let plist: [String: Any] = ["Label": label, "ProgramArguments": [args[2] + "/Reminders Bridge.app/Contents/MacOS/RemindersBridge", "--run"],
        "LimitLoadToSessionType": "Aqua", "RunAtLoad": true, "KeepAlive": ["SuccessfulExit": false], "ThrottleInterval": 30]
    guard let data = try? PropertyListSerialization.data(fromPropertyList: plist, format: .xml, options: 0) else { exit(2) }
    FileHandle.standardOutput.write(data); exit(0)
}
if args.count == 2 && args[1] == "--self-test" {
    let k = SymmetricKey(data: Data(repeating: 7, count: 32))
    let plaintext = Data("pilot".utf8)
    let box = try! AES.GCM.seal(plaintext, using: k, authenticating: requestAAD)
    let demo = String(repeating: "a", count: 64)
    guard (try? AES.GCM.open(box, using: k, authenticating: requestAAD)) == plaintext,
          (try? AES.GCM.open(box, using: k, authenticating: responseAAD)) == nil,
          endpoint("http://192.168.1.10:8123/api/webhook/" + demo) != nil,
          endpoint("http://example.org/api/webhook/" + demo) == nil,
          endpoint("https://example.org/api/webhook/" + demo + "?bad=1") == nil else { exit(1) }
    let hk = TimeZone(identifier: "Asia/Hong_Kong")!
    let day = DueUpdate.parse("2028-02-29", timeZone: hk)
    let timed = DueUpdate.parse("2028-02-29T13:00:00Z", timeZone: hk)
    let clear = DueUpdate.parse(nil, timeZone: hk)
    guard let date = timed?.alarm else { exit(1) }
    let aligned = EKAlarm(absoluteDate: date)
    let other = EKAlarm(absoluteDate: date.addingTimeInterval(-60))
    let eastern = TimeZone(identifier: "America/New_York")!
    let fold = DueUpdate.parse("2026-11-01T06:30:00Z", timeZone: eastern)
    let foldDate = fold.flatMap { $0.components }.flatMap { $0.calendar?.date(from: $0) }
    let clearIsValid = clear.map { $0.components == nil && $0.alarm == nil } ?? false
    guard day?.components?.day == 29, day?.components?.hour == nil, day?.alarm == nil,
          DueUpdate.parse("2027-02-29", timeZone: hk) == nil,
          timed?.components?.hour == 21, clearIsValid, foldDate != nil, foldDate == fold?.alarm,
          safeToReschedule([], due: nil), safeToReschedule([aligned], due: "2028-02-29T13:00:00Z"),
          !safeToReschedule([other], due: "2028-02-29T13:00:00Z"),
          !safeToReschedule([aligned, other], due: "2028-02-29T13:00:00Z"),
          !safeToReschedule([EKAlarm(relativeOffset: -60)], due: "2028-02-29T13:00:00Z"),
          let omit = try? JSONDecoder().decode(EditChanges.self, from: Data(#"{"title":"Rename"}"#.utf8)), !omit.hasDue,
          let clearField = try? JSONDecoder().decode(EditChanges.self, from: Data(#"{"due":null}"#.utf8)),
          clearField.hasDue, clearField.due == nil else { exit(1) }
    let moveJSON = #"{"rid":"test","paired":true,"move_command":{"id":"test","slot":"from","destination":"to","uid":"item","rev":"revision","expires":100}}"#
    let moveReply = try? JSONDecoder().decode(Reply.self, from: Data(moveJSON.utf8))
    let encodedAck = (try? JSONEncoder().encode(Ack(id: "test", saved: true, moved_uid: demo)))
        .flatMap { try? JSONSerialization.jsonObject(with: $0) } as? [String: Any]
    guard moveReply?.move_command?.request.slot == "from", moveReply?.move_command?.destination == "to",
          moveReply?.command == nil, moveReply?.edit_command == nil, encodedAck?["moved_uid"] as? String == demo else { exit(1) }
    let renameJSON = #"{"rid":"test","paired":true,"move_rename_command":{"id":"test","slot":"from","destination":"to","uid":"item","rev":"revision","expires":100,"new_title":"買牛奶"}}"#
    let renameReply = try? JSONDecoder().decode(Reply.self, from: Data(renameJSON.utf8))
    guard moveReply?.move_rename_command == nil, renameReply?.move_command == nil,
          renameReply?.move_rename_command?.move.destination == "to", renameReply?.move_rename_command?.new_title == "買牛奶",
          MoveRenameCommand.validTitle("買牛奶"), !MoveRenameCommand.validTitle("   "),
          !MoveRenameCommand.validTitle("a\nb"), !MoveRenameCommand.validTitle(String(repeating: "a", count: 181)) else { exit(1) }
    let missingTitle = renameJSON.replacingOccurrences(of: #","new_title":"買牛奶""#, with: "")
    guard (try? JSONDecoder().decode(Reply.self, from: Data(missingTitle.utf8))) == nil else { exit(1) }
    let reopenJSON = #"{"rid":"test","paired":true,"history_v1":true,"reopen_command":{"id":"test","slot":"from","uid":"item","rev":"revision","expires":100,"completed_ms":55}}"#
    let reopenReply = try? JSONDecoder().decode(Reply.self, from: Data(reopenJSON.utf8))
    let completedAck = (try? JSONEncoder().encode(Ack(id: "test", saved: true, completed_uid: demo)))
        .flatMap { try? JSONSerialization.jsonObject(with: $0) } as? [String: Any]
    let historyRow = HistoryRow(uid: demo, rev: demo, title: "完成", completed_ms: 55, recurring: false)
    let page = HistoryPage(slot: demo, scan: "test", offset: 0, rows: [historyRow], last: true, more: false)
    let historyJSON = (try? JSONEncoder().encode(HistoryEnvelope(ts: 100, rid: "test", sid: "sid", policy: "policy", history: page)))
        .flatMap { try? JSONSerialization.jsonObject(with: $0) } as? [String: Any]
    let history = historyJSON?["history"] as? [String: Any]
    let encodedRows = history?["rows"] as? [[String: Any]]
    guard moveReply?.history_v1 == nil, reopenReply?.history_v1 == true, reopenReply?.reopen_command?.completed_ms == 55,
          reopenReply?.reopen_command?.request.uid == "item", reopenReply?.command == nil,
          completedAck?["completed_uid"] as? String == demo, completedAck?["moved_uid"] == nil,
          history?["last"] as? Bool == true, encodedRows?.first?["completed_ms"] as? Int == 55,
          encodedRows?.first?["title"] as? String == "完成" else { exit(1) }
    let synthetic = (0..<137).map { i in
        Row(uid: hash("demo:\(i)"), rev: demo, title: String(repeating: "測", count: 180),
            done: false, recurring: false, due: nil, alarm: nil, repeat_next_ms: nil)
    }
    let testBatches = activeBatches([demo: synthetic, hash("empty list"): []], scan: rid())
    guard testBatches.map({ $0.page.offset }) == [0, 50, 100],
          testBatches.map({ $0.page.last }) == [false, false, true],
          testBatches.flatMap({ $0.lists[demo] ?? [] }).map({ $0.uid }) == synthetic.map({ $0.uid }),
          testBatches.allSatisfy({ $0.lists[hash("empty list")]?.isEmpty == true && $0.lists.count == 2 }),
          let testBatch = testBatches.first,
          let activeJSON = try? JSONEncoder().encode(Snapshot(active_paging_v1: true, active_page: testBatch.page,
              active_lists: testBatch.lists, history_v1: true, ts: 100, rid: rid(), sid: rid(),
              catalog: [:], policy: "test", lists: nil, ack: nil)),
          let activeWire = (try? JSONSerialization.jsonObject(with: activeJSON)) as? [String: Any],
          activeWire["active_lists"] != nil, activeWire["lists"] == nil,
          ((activeJSON.count + 28 + 2) / 3) * 4 <= maxBox else { exit(1) }
    let routingJSON = #"{"rid":"test","paired":true,"route_repeat_command":{"id":"op","slot":"one","destination":"two","uid":"item","rev":"revision","expires":10000,"next_ms":86402000,"new_title":"交表","alarm_ms":2000}}"#
    guard let decodedRoute = try? JSONDecoder().decode(Reply.self, from: Data(routingJSON.utf8)),
          let routing = decodedRoute.route_repeat_command, decodedRoute.repeat_command == nil,
          decodedRoute.command == nil, routing.occurrence.next_ms == 86402000,
          routing.permits("交表工作", now: 1000), !routing.permits("其他工作", now: 1000),
          !routing.permits("交表工作", now: 2000), !routing.permits("交表工作", now: 11000),
          activeWire["route_repeat_v1"] as? Bool == true, !routing.deleteCompleted,
          activeWire["route_cleanup_v1"] as? Bool == true else { exit(1) }
    let cleanupJSON = routingJSON.replacingOccurrences(of: "route_repeat_command", with: "route_repeat_cleanup_command")
        .replacingOccurrences(of: #""alarm_ms":2000"#, with: #""alarm_ms":2000,"delete_completed":true"#)
    let cleanupReply = try JSONDecoder().decode(Reply.self, from: Data(cleanupJSON.utf8))
    guard cleanupReply.route_repeat_command == nil, cleanupReply.route_repeat_cleanup_command?.deleteCompleted == true,
          (try? JSONDecoder().decode(Reply.self, from: Data(cleanupJSON.replacingOccurrences(of: #""delete_completed":true"#, with: #""delete_completed":1"#).utf8))) == nil
          else { exit(1) }
    print("PASS: independent opt-in Repeat cleanup wire (synthetic only)")
    let checkCopy = RouteProof(route: routing, uid: demo, due: "test")
    func sampleCopy(done: Bool = false, repeatRule: Bool = false, alarm: Int64 = 2000) -> Row {
        Row(uid: demo, rev: demo, title: "交表", done: done, recurring: repeatRule, due: "test", alarm: alarm, repeat_next_ms: nil)
    }
    guard checkCopy.matches(sampleCopy()), !checkCopy.matches(sampleCopy(done: true)),
          !checkCopy.matches(sampleCopy(repeatRule: true)), !checkCopy.matches(sampleCopy(alarm: 3000)) else { exit(1) }
    let sandbox = FileManager.default.temporaryDirectory.appendingPathComponent("route-selftest-" + rid(), isDirectory: true)
    try FileManager.default.createDirectory(at: sandbox, withIntermediateDirectories: false, attributes: [.posixPermissions: 0o700])
    guard claimRoute(in: sandbox, uid: demo, due: 123), !claimRoute(in: sandbox, uid: demo, due: 123),
          claimRoute(in: sandbox, uid: demo, due: 124) else { exit(1) }
    try FileManager.default.removeItem(at: sandbox)
    print("PASS: daily route wire, expiry, copy fields and persistent occurrence reservation (synthetic only)")
    let repeatJSON = #"{"rid":"test","paired":true,"history_v1":true,"repeat_command":{"id":"test","slot":"from","uid":"item","rev":"revision","expires":100,"next_ms":86401000}}"#
    let repeatReply = try? JSONDecoder().decode(Reply.self, from: Data(repeatJSON.utf8))
    func sample(_ stamp: String, frequency: EKRecurrenceFrequency = .daily, completed: Bool = false) -> RepeatSchedule? {
        RepeatSchedule(completed: completed, rules: [EKRecurrenceRule(recurrenceWith: frequency, interval: 1, end: nil)],
                      components: DueUpdate.parse(stamp, timeZone: hk)?.components, alarms: [EKAlarm(relativeOffset: -60)])
    }
    guard repeatReply?.repeat_command?.request.uid == "item", repeatReply?.repeat_command?.next_ms == 86_401_000,
          repeatReply?.command == nil, moveReply?.repeat_command == nil,
          sample("2028-02-29T13:00:00Z").map({ $0.next.timeIntervalSince($0.due) == 86_400 && $0.alarm == .relative(-60) }) == true else { exit(1) }
    // December 12 in Hong Kong.
    guard let asOf = ISO8601DateFormatter().date(from: "2026-12-11T16:15:00Z") else { exit(1) }
    for (stamp, allowed) in [("2026-12-11T13:00:00Z", false), ("2026-12-12T13:00:00Z", true),
                             ("2026-12-13T13:00:00Z", true), ("2027-12-12T13:00:00Z", true)] {
        guard sample(stamp)?.canComplete(at: asOf) == allowed else { exit(1) }
    }
    guard sample("2027-12-12T13:00:00Z", frequency: .weekly) == nil,
          sample("2027-12-12T13:00:00Z", completed: true) == nil else { exit(1) }
    func routeSample(_ stamp: String, _ frequency: EKRecurrenceFrequency, _ interval: Int = 1,
                     _ days: [EKWeekday] = [], _ day: Int? = nil, _ offset: Int = 0,
                     end: EKRecurrenceEnd? = nil) -> RepeatSchedule? {
        let weekdays = days.isEmpty ? nil : days.map { EKRecurrenceDayOfWeek($0) }
        let rule = EKRecurrenceRule(recurrenceWith: frequency, interval: interval, daysOfTheWeek: weekdays,
            daysOfTheMonth: day.map { [NSNumber(value: $0)] }, monthsOfTheYear: nil, weeksOfTheYear: nil,
            daysOfTheYear: nil, setPositions: nil, end: end)
        let instant = ISO8601DateFormatter().date(from: stamp) ?? Date(timeIntervalSince1970: 0)
        return RepeatSchedule(completed: false, rules: [rule], components: DueUpdate.parse(stamp, timeZone: hk)?.components,
                              alarms: [EKAlarm(absoluteDate: instant.addingTimeInterval(TimeInterval(offset)))])
    }
    let mwf: [EKWeekday] = [.monday, .wednesday, .friday]
    let wed = "2026-12-16T08:00:00Z", fri = "2026-12-18T08:00:00Z", mon = "2026-12-21T08:00:00Z"
    // Synthetic inputs only: no EventKit store, pairings or real reminders.
    func checkDiagnostics() throws {
        let due = ISO8601DateFormatter().date(from: wed)!
        let timedParts = DueUpdate.parse(wed, timeZone: hk)!.components
        let dateOnly = DueUpdate.parse("2026-12-16", timeZone: hk)!.components
        let aligned = EKAlarm(absoluteDate: due)
        let early = EKAlarm(absoluteDate: due.addingTimeInterval(-60))
        let late = EKAlarm(absoluteDate: due.addingTimeInterval(60))
        let location = EKAlarm(relativeOffset: 0)
        location.structuredLocation = EKStructuredLocation(title: "test")
        location.proximity = .enter
        let weekly = EKRecurrenceRule(recurrenceWith: .weekly, interval: 1,
            daysOfTheWeek: mwf.reversed().map { EKRecurrenceDayOfWeek($0) }, daysOfTheMonth: nil,
            monthsOfTheYear: nil, weeksOfTheYear: nil, daysOfTheYear: nil, setPositions: nil, end: nil)
        let daily = EKRecurrenceRule(recurrenceWith: .daily, interval: 1, end: nil)
        let halfYear = EKRecurrenceRule(recurrenceWith: .monthly, interval: 6, end: nil)
        let year = EKRecurrenceRule(recurrenceWith: .yearly, interval: 1, end: nil)
        let finite = EKRecurrenceRule(recurrenceWith: .weekly, interval: 1, end: EKRecurrenceEnd(occurrenceCount: 3))
        func explain(_ rules: [EKRecurrenceRule], _ parts: DateComponents?, _ alarms: [EKAlarm],
                     longTitle: Bool = false) -> RepeatDiagnostics {
            let schedule = RepeatSchedule(completed: false, rules: rules, components: parts, alarms: alarms)
            return RepeatDiagnostics(recurring: !rules.isEmpty, rules: rules, components: parts, alarms: alarms,
                                     schedule: schedule, titleTooLong: longTitle)
        }
        let week = explain([weekly], timedParts, [aligned])
        let six = explain([halfYear], timedParts, [aligned])
        let implicit = EKRecurrenceRule(recurrenceWith: .weekly, interval: 2, end: nil)
        let localMonday = DueUpdate.parse("2026-12-20T17:00:00Z", timeZone: hk)!.components
        guard week.frequency == "weekly", week.interval == 1, week.days == ["monday", "wednesday", "friday"],
              week.reason == nil, six.frequency == "monthly", six.interval == 6, six.days.isEmpty, six.reason == nil,
              explain([implicit], localMonday, []).days == ["monday"],
              explain([year], timedParts, [aligned]).frequency == "yearly",
              explain([daily], timedParts, [early]).reason == nil,
              explain([], nil, []).reason == "NON_RECURRING",
              explain([weekly, daily], timedParts, [aligned]).reason == "UNSUPPORTED_RULE",
              explain([finite], timedParts, [aligned]).reason == "RECURRENCE_END",
              explain([daily], nil, []).reason == "NO_DUE_DATE",
              explain([weekly], dateOnly, []).reason == "NO_DUE_TIME",
              explain([daily], timedParts, []).reason == "NO_ALARM",
              explain([daily], timedParts, [early, aligned]).reason == "MULTIPLE_ALARMS",
              explain([daily], timedParts, [location]).reason == "LOCATION_ALARM",
              explain([daily], timedParts, [EKAlarm(relativeOffset: -60)]).reason == "RELATIVE_ALARM",
              explain([weekly], timedParts, [early]).reason == "EARLY_ALARM",
              explain([year], timedParts, [late]).reason == "LATE_ALARM",
              explain([daily], timedParts, [aligned], longTitle: true).reason == "TITLE_TOO_LONG"
        else { print("FAIL: repeat diagnostics"); exit(1) }
        let optIn = #"{"rid":"test","paired":true,"selection":["two","one","three"],"diagnostic_indices_v1":[0,2]}"#
        let reply = try JSONDecoder().decode(Reply.self, from: Data(optIn.utf8))
        for invalid in ["[-1]", "[0,3]", "[]"] {
            let json = optIn.replacingOccurrences(of: "[0,2]", with: invalid)
            let rejected = try JSONDecoder().decode(Reply.self, from: Data(json.utf8))
            guard rejected.diagnosticLists.isEmpty else { exit(1) }
        }
        var row = sampleCopy(repeatRule: true)
        let original = try JSONSerialization.jsonObject(with: JSONEncoder().encode(row)) as! NSDictionary
        row.repeat_diagnostics = week
        var updated = try JSONSerialization.jsonObject(with: JSONEncoder().encode(row)) as! [String: Any]
        let fields = updated.removeValue(forKey: "repeat_diagnostics") as? [String: Any]
        guard repeatReply?.diagnosticLists.isEmpty == true, reply.diagnosticLists == ["two", "three"],
              original.isEqual(to: updated), fields?["frequency"] as? String == "weekly",
              fields?["days"] as? [String] == week.days, fields?["reason"] == nil
        else { print("FAIL: diagnostic wire"); exit(1) }
        print("PASS: repeat diagnostics, local weekdays, intervals, blockers and optional wire fields")
    }
    try checkDiagnostics()
    let cases: [(RepeatSchedule?, String)] = [
        (routeSample(wed, .daily, 2), fri), (routeSample(wed, .weekly), "2026-12-23T08:00:00Z"),
        (routeSample(wed, .weekly, 1, mwf), fri), (routeSample(fri, .weekly, 1, mwf), mon),
        (routeSample(mon, .weekly, 1, mwf), "2026-12-23T08:00:00Z"),
        (routeSample("2026-12-27T08:00:00Z", .monthly, 1, [], 27), "2027-01-27T08:00:00Z"),
        (routeSample("2027-01-01T08:00:00Z", .monthly, 6, [], 1), "2027-07-01T08:00:00Z"),
        (routeSample("2027-01-31T08:00:00Z", .monthly, 1, [], 31), "2027-03-31T08:00:00Z"),
        (routeSample("2027-01-30T17:00:00Z", .monthly), "2027-03-30T17:00:00Z"),
        (routeSample(wed, .yearly), "2027-12-16T08:00:00Z"),
        (routeSample("2028-02-29T08:00:00Z", .yearly), "2032-02-29T08:00:00Z")]
    for (n, pair) in cases.enumerated() {
        guard let s = pair.0, !s.daily, ISO8601DateFormatter().string(from: s.next) == pair.1 else {
            print("FAIL: repeat route date case \(n)"); exit(1)
        }
    }
    guard let firstRoute = cases[2].0, cases[3].0?.follows(firstRoute) == true,
          routeSample(fri, .weekly)?.follows(firstRoute) == false,
          routeSample(wed, .weekly, 1, [.friday]) == nil, routeSample(wed, .weekly, 2, mwf) == nil,
          routeSample(wed, .monthly, 1, [], 15) == nil, routeSample(wed, .yearly, 1, [], nil, -60) == nil,
          routeSample(wed, .weekly, end: EKRecurrenceEnd(occurrenceCount: 2)) == nil,
          routeSample("2026-12-16", .yearly) == nil else { print("FAIL: repeat route guard"); exit(1) }
    print("PASS: extended routing, weekday wrap, six months, invalid month skips, leap years and rule drift")
    print("PASS: offline encryption, webhook, date, alarm, move, history, active paging, reopen and daily recurrence validation"); exit(0)
}
private let pilot = Pilot()
private let nsapp = NSApplication.shared
if args.count == 3 && args[1] == "--authorize" {
    DispatchQueue.main.async { pilot.authorize(URL(fileURLWithPath: args[2])) }
    Timer.scheduledTimer(withTimeInterval: 120, repeats: false) { _ in exit(1) }
} else if args.count == 2 && args[1] == "--run", let config = pairing(at: root.appendingPathComponent("endpoint")) {
    DispatchQueue.main.async { pilot.start(config) }
} else { exit(2) }
nsapp.run()
