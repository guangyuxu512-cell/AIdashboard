import Foundation

/// Track each opted-in browser process separately. A renderer exit or missed heartbeat is not a crash.
final class CollectorMonitor {
    private struct Snapshot: Decodable {
        let pids: [String:Int32]
        let version, text: String
    }
    private let channel = support.appendingPathComponent("updates/collector")
    private var watches = [String:(pid:Int32, fd:Int32)]()
    private var exits = [String:Int32]()
    private var next = Date.distantPast
    private var busy = false
    private(set) var summary: String?

    deinit { for entry in watches.values { close(entry.fd) } }

    func recent() -> [String] {
        struct Item: Decodable { let at: Double; let reason: String; let seq: String? }
        struct Record: Decodable { let events: [Item] }
        let path = channel.appendingPathComponent("state.json")
        guard let data = try? Data(contentsOf:path), let state = try? JSONDecoder().decode(Record.self,from:data) else { return [] }
        let names = ["enrolled":"已接管","quit":"正常关闭","unknown":"退出原因待核实","crash":"异常退出",
                     "interactive":"显示登录窗口","background":"转到后台","waitIdle":"等待本窗口空闲","cancel":"保留原窗口",
                     "restart":"重新打开","recovered":"进程已恢复","preparing":"等待更新","returned":"更新已退回","updated":"更新完成"]
        let format = DateFormatter()
        format.dateFormat = "MM-dd HH:mm:ss"
        return state.events.suffix(50).reversed().map { row in
            let window = row.seq.map { " · 窗口 " + $0 } ?? ""
            return format.string(from:Date(timeIntervalSince1970:row.at)) + "   抖音采集" + window + "   " + (names[row.reason] ?? "绑定变更")
        }
    }

    func poll() {
        for (seq, entry) in watches {
            let reason = exit_reason(entry.fd)
            if reason == -999 && kill(entry.pid,0) == 0 { continue }
            close(entry.fd)
            watches.removeValue(forKey:seq)
            exits[seq] = reason
            next = .distantPast
        }
        guard !busy, Date() >= next else { return }
        next = Date().addingTimeInterval(10)
        guard FileManager.default.fileExists(atPath:channel.appendingPathComponent("bindings.json").path),
              let script = Bundle.main.url(forResource:"collector", withExtension:"py"),
              let data = try? JSONEncoder().encode(exits),
              let request = String(data:data,encoding:.utf8) else { summary=nil; return }
        let child = Process()
        let pipe = Pipe()
        let passed = exits
        child.executableURL = URL(fileURLWithPath:"/usr/bin/python3")
        child.arguments = ["-I","-B",script.path,request]
        child.standardOutput = pipe
        child.standardError = FileHandle.nullDevice
        child.terminationHandler = { [weak self] p in
            let data = pipe.fileHandleForReading.readDataToEndOfFile()
            let row = p.terminationStatus == 0 ? try? JSONDecoder().decode(Snapshot.self,from:data) : nil
            DispatchQueue.main.async {
                guard let owner = self else { return }
                owner.busy = false
                guard let state = row else { owner.summary="需核对连接"; return }
                for (n,c) in passed where owner.exits[n] == c { owner.exits.removeValue(forKey:n) }
                owner.summary = "\(state.text)    \(state.version)"
                for (seq,pid) in state.pids where pid>1 && owner.watches[seq] == nil {
                    let fd = observe_exit(pid)
                    if fd >= 0 { owner.watches[seq] = (pid,fd) }
                }
            }
        }
        busy = true
        do { try child.run() } catch { busy=false; summary="无法检查" }
    }
}
