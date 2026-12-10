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

private struct Pairing { let url: URL; let key: SymmetricKey }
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
}
private struct Ack: Encodable {
    let id: String; let saved: Bool; let moved_uid: String?
    init(id: String, saved: Bool, moved_uid: String? = nil) {
        self.id = id; self.saved = saved; self.moved_uid = moved_uid
    }
}
private struct Snapshot: Encodable { let v = 2; let edit_v1 = true; let move_v1 = true; let ts: Int64; let rid: String; let sid: String; let catalog: [String: String]; let policy: String?; let lists: [String: [Row]]?; let ack: Ack? }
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
private struct Reply: Decodable {
    let rid: String; let paired: Bool; let selection: [String]?; let policy: String?
    let command: Command?; let edit_command: EditCommand?; let move_command: MoveCommand?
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

    func calendars() -> [String: EKCalendar]? {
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

    private func row(_ item: EKReminder) -> Row {
        let uid = hash(item.calendarItemIdentifier)
        let title = (item.title ?? "").unicodeScalars.prefix(180).map { String($0) }.joined()
        let revision = hash("\(uid)|\(item.calendar.calendarIdentifier)|\(item.isCompleted)|\(item.lastModifiedDate?.timeIntervalSinceReferenceDate ?? 0)")
        let alarm = (item.alarms ?? []).filter { $0.structuredLocation == nil }.compactMap { $0.absoluteDate }.min()
        let date = due(item)
        let version = hash([revision, title, date ?? "", alarm.map { String(ms($0)) } ?? ""].joined(separator: "|"))
        return Row(uid: uid, rev: version, title: title, done: item.isCompleted,
                   recurring: item.hasRecurrenceRules, due: date, alarm: alarm.map { ms($0) })
    }

    private func fetch(_ lists: [EKCalendar], then: @escaping ([EKReminder]?) -> Void) {
        let fetchID = UUID()
        activeFetch = fetchID
        let token = store.fetchReminders(matching: store.predicateForReminders(in: lists)) { output in
            DispatchQueue.main.async {
                guard self.activeFetch == fetchID else { return }
                self.activeFetch = nil; then(output)
            }
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + 5) {
            guard self.activeFetch == fetchID else { return }
            self.activeFetch = nil
            self.store.cancelFetchRequest(token)
            then(nil)
        }
    }

    func start(_ config: Pairing) {
        log("STARTED: iCloud Reminders Bridge")
        observer = NotificationCenter.default.addObserver(forName: .EKEventStoreChanged, object: nil, queue: .main) { [weak self] _ in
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
                snapshot[key] = items.filter { $0.calendar.calendarIdentifier == list.calendarIdentifier }.map { self.row($0) }
            }
            guard snapshot.values.allSatisfy({ $0.count <= 100 }) else {
                self.log("WAITING: A selected list exceeds 100 items; sending list names only.")
                self.send(config, catalog, nil); return
            }
            self.send(config, catalog, snapshot)
        }
    }

    private func send(_ config: Pairing, _ catalog: [String: String], _ lists: [String: [Row]]?) {
        let id = rid()
        let snapshot = Snapshot(ts: ms(), rid: id, sid: sessionID, catalog: catalog, policy: policy, lists: lists, ack: ack)
        guard let payload = try? JSONEncoder().encode(snapshot),
              let sealed = try? AES.GCM.seal(payload, using: config.key, authenticating: requestAAD),
              let bytes = sealed.combined?.base64EncodedData() else {
            log("ERROR: Could not encode/encrypt snapshot."); finish(config); return
        }
        guard bytes.count <= maxBox else {
            if lists != nil { send(config, catalog, nil); return }
            log("WAITING: Catalog above bridge size limit."); finish(config); return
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
                      let reply = try? JSONDecoder().decode(Reply.self, from: plain), reply.rid == id, reply.paired,
                      let listIDs = reply.selection, listIDs.count <= 10, listIDs.allSatisfy({ decodeKey($0) != nil }),
                      let newPolicy = reply.policy else {
                    self.log("WAITING: HA did not return an authenticated response. Check connection and clocks.")
                    self.finish(config); return
                }
                if lists != nil && self.policy == newPolicy { self.ack = nil }
                let changed = self.selected != Set(listIDs) || self.policy != newPolicy
                self.selected = Set(listIDs); self.policy = newPolicy
                self.log(lists == nil && !listIDs.isEmpty ? "SYNCED: catalog only; waiting for a valid item snapshot." : "SYNCED: HA acknowledged the bridge.")
                if !changed, let move = reply.move_command, reply.command == nil, reply.edit_command == nil,
                   self.selected.contains(move.request.slot), self.selected.contains(move.destination) {
                    self.move(config, move)
                } else if !changed, let edit = reply.edit_command, reply.command == nil, reply.move_command == nil,
                          self.selected.contains(edit.request.slot) {
                    self.write(config, edit.request, changes: edit.changes)
                } else if !changed, let command = reply.command, reply.edit_command == nil, reply.move_command == nil,
                          self.selected.contains(command.slot) {
                    self.write(config, command)
                } else {
                    if changed { self.again = true }
                    self.finish(config)
                }
            }
        }.resume()
    }

    private func move(_ config: Pairing, _ operation: MoveCommand) {
        let command = operation.request
        func report(_ movedUID: String? = nil, _ message: String = "MOVE REJECTED: expired, stale, unsupported reminder, or invalid list.") {
            ack = Ack(id: command.id, saved: movedUID != nil, moved_uid: movedUID)
            log(message)
            again = true; finish(config)
        }
        guard command.expires > ms(), command.expires <= ms() + 13_000,
              command.slot != operation.destination,
              EKEventStore.authorizationStatus(for: .reminder) == .authorized,
              let lists = calendars(), let source = lists[command.slot], let target = lists[operation.destination],
              source.allowsContentModifications, target.allowsContentModifications else { report(); return }
        fetch([source, target]) { items in
            guard command.expires > ms(), let items = items, let lists = self.calendars(),
                  let from = lists[command.slot], let to = lists[operation.destination],
                  from.calendarIdentifier == source.calendarIdentifier, to.calendarIdentifier == target.calendarIdentifier,
                  from.allowsContentModifications, to.allowsContentModifications,
                  items.filter({ $0.calendar.calendarIdentifier == to.calendarIdentifier }).count < 100,
                  let item = items.first(where: {
                      $0.calendar.calendarIdentifier == from.calendarIdentifier && hash($0.calendarItemIdentifier) == command.uid
                  }), self.row(item).rev == command.rev, let schedule = MoveSchedule(item) else { report(); return }
            let title = item.title
            // Save the existing reminder with a new calendar. Never create or delete an item here.
            item.calendar = to
            do { try self.store.save(item, commit: true) }
            catch { self.store.reset(); report(nil, "MOVE NOT CONFIRMED: EventKit save failed."); return }
            guard item.calendar.calendarIdentifier == to.calendarIdentifier,
                  item.title == title, MoveSchedule(item) == schedule else {
                self.store.reset()
                report(nil, "MOVE NOT CONFIRMED: EventKit saved but reminder fields differ."); return
            }
            let uid = hash(item.calendarItemIdentifier)
            self.store.reset()
            report(uid, "MOVE SAVED: sending refreshed state for both lists.")
        }
    }

    private func write(_ config: Pairing, _ command: Command, changes: EditChanges? = nil) {
        func report(_ saved: Bool) {
            ack = Ack(id: command.id, saved: saved)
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
            do { try self.store.save(item, commit: true); report(true) }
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
    print("PASS: offline encryption, webhook, date, alarm and move protocol validation"); exit(0)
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
