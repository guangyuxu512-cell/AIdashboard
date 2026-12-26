import Foundation

enum Tool: String, CaseIterable, Codable {
    case workstation, listing
    var name: String { self == .workstation ? "店群工作站" : "思余上架" }
    var id: String {
        #if TESTING
        return "cn.siyu.fixture." + rawValue
        #else
        return self == .workstation ? "com.siyu.shop-fleet.mac" : "cn.siyu.listing.mac"
        #endif
    }
    var executable: String { self == .workstation ? "SiyuStation" : "SiyuListingMac" }
    var app: URL { home.appendingPathComponent("Applications/\(name).app") }
    var binary: URL { app.appendingPathComponent("Contents/MacOS/\(executable)") }
    var channel: URL { support.appendingPathComponent("updates/\(rawValue)") }
    var version: String? {
        guard let data = try? Data(contentsOf: app.appendingPathComponent("Contents/Info.plist")),
              let info = try? PropertyListSerialization.propertyList(from: data, format: nil) as? [String:Any],
              info["CFBundleIdentifier"] as? String == id, info["CFBundleExecutable"] as? String == executable,
              let short = info["CFBundleShortVersionString"] as? String,
              let build = info["CFBundleVersion"] as? String else { return nil }
        return self == .workstation ? "\(short)-mac.\(build)" : short
    }
}

#if TESTING
let home = URL(fileURLWithPath: ProcessInfo.processInfo.environment["SIYU_TEST_HOME"]!)
#else
let home = FileManager.default.homeDirectoryForCurrentUser
#endif
let library = home.appendingPathComponent("Library/Application Support")
let support = library.appendingPathComponent("思余管家")
let station = library.appendingPathComponent("店群工作站/data/workstation")
let managerVersion = Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String ?? "local"

func privateDir(_ url: URL) throws {
    guard url.standardizedFileURL.path == url.resolvingSymlinksInPath().path else { throw CocoaError(.fileWriteNoPermission) }
    try FileManager.default.createDirectory(at: url, withIntermediateDirectories: true,
                                             attributes: [.posixPermissions: 0o700])
}

// Route names and event codes only. No access to the station credential or browser profile.
func logRoot() -> URL? {
    let ids = (try? FileManager.default.contentsOfDirectory(atPath: station.path)) ?? []
    let roots = ids.filter { UUID(uuidString: $0) != nil }.compactMap { id -> URL? in
        let root = station.appendingPathComponent(id)
        let file = root.appendingPathComponent("execution-v1/route.json")
        guard file.resolvingSymlinksInPath().path == file.path,
              let bytes = try? Data(contentsOf: file),
              let r = try? JSONSerialization.jsonObject(with: bytes) as? [String:Any],
              r["version"] as? Int == 1, r["deviceId"] as? String == id else { return nil }
        return root
    }
    return roots.count == 1 ? roots.first : nil
}

enum Reason: String, Codable {
    case attached, started, quit, crash, signal, unknown, wrongPath, failed, restart, watching
    case updating, updated, rollback, rejected, waiting, suspended
    var label: String {
        switch self {
        case .attached: return "已接管运行中的程序"
        case .started: return "已启动"
        case .quit: return "正常退出，保持关闭"
        case .crash: return "异常退出"
        case .signal: return "被系统信号终止"
        case .unknown: return "未取得退出原因，保持关闭"
        case .wrongPath: return "发现其他启动位置，未重复启动"
        case .failed: return "启动未成功"
        case .restart: return "异常后重新启动"
        case .watching: return "管家已启动"
        case .updating: return "正在切换版本"
        case .updated: return "新版核验通过"
        case .rollback: return "已回退旧版"
        case .rejected: return "更新未通过校验"
        case .waiting: return "等软件空闲后更新"
        case .suspended: return "更新中正常退出"
        }
    }
}

struct Event: Codable {
    var id = UUID()
    var time = Date()
    let tool: Tool?
    let reason: Reason
    let code: Int?
    let version: String?
    var description: String {
        let date = DateFormatter()
        date.dateFormat = "MM-dd HH:mm:ss"
        let value = code.map { $0 < 0 ? " · 信号 \(-$0)" : " · 退出码 \($0)" } ?? ""
        return "\(date.string(from:time))   \(tool?.name ?? "思余管家")   \(version ?? "")   \(reason.label)\(value)"
    }
}
struct Stored: Codable {
    var schema = 1
    var stopped = Set<Tool>()
    var records = [Event]()
    var observed = [String:Int32]()
    var boot: String?
}

final class Journal {
    private let file = support.appendingPathComponent("history-v1.json")
    private(set) var data = Stored()
    private(set) var writable = true
    init() {
        do {
            try privateDir(support)
            if FileManager.default.fileExists(atPath:file.path) {
                let saved = try JSONDecoder().decode(Stored.self, from: Data(contentsOf:file))
                guard saved.schema == 1 else { throw CocoaError(.fileReadCorruptFile) }
                data = saved
            }
            var buf = [CChar](repeating: 0, count: 64), size = 64
            if sysctlbyname("kern.bootsessionuuid", &buf, &size, nil, 0) == 0 {
                let current = String(cString: buf)
                if data.boot != current { data.observed.removeAll() }
                data.boot = current
            }
        } catch { writable = false }
    }
    func add(_ tool: Tool?, _ reason: Reason, _ code: Int? = nil, pid: Int32? = nil) {
        let event = Event(tool:tool,reason:reason,code:code,version:tool == nil ? managerVersion : tool?.version)
        if let tool = tool {
            switch reason {
            case .quit,.unknown: data.stopped.insert(tool)
            case .started,.attached: data.stopped.remove(tool)
            default: break
            }
            if let pid = pid { data.observed[tool.rawValue] = pid }
            if [.quit,.unknown,.signal,.crash,.suspended].contains(reason) { data.observed.removeValue(forKey:tool.rawValue) }
        }
        data.records = Array((data.records + [event]).suffix(1000))
        if writable {
            do {
                let encoded = try JSONEncoder().encode(data)
                try encoded.write(to:file,options:.atomic)
                guard try Data(contentsOf:file) == encoded else { throw CocoaError(.fileWriteUnknown) }
            } catch { writable = false }
        }
        enqueue(event)
    }
    private func enqueue(_ event: Event) {
        guard let root = logRoot() else { return }
        let out = root.appendingPathComponent("execution-v1/\(root.lastPathComponent)/manager-v1")
        do {
            try privateDir(out)
            guard try FileManager.default.contentsOfDirectory(atPath:out.path).count < 10000 else { return }
            let encoder = JSONEncoder()
            encoder.dateEncodingStrategy = .iso8601
            try encoder.encode(event).write(to:out.appendingPathComponent(event.id.uuidString+".json"),options:.atomic)
        } catch { /* Retain the local history even when the transport is unavailable. */ }
    }
}
