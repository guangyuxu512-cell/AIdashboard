import AppKit

/// LaunchServices starts the installed app without activating it. Never quit the
/// shared host, spawn a second copy, or attempt to log in for the operator.
final class BitHost {
    #if TESTING
    let app = Tool.workstation.app
    let id = Tool.workstation.id
    #else
    let app = URL(fileURLWithPath:"/Applications/比特浏览器.app")
    let id = "com.bitnet.bitbrowser"
    #endif
    private var opening = false
    private var retry = Date.distantPast

    func ensureRunning(_ completed: @escaping (Bool) -> Void) -> String {
        if let running = NSRunningApplication.runningApplications(withBundleIdentifier:id).first(where:{ !$0.isTerminated }) {
            return running.bundleURL?.path == app.path ? "等待比特接口" : "比特启动位置不符"
        }
        guard !opening, Date() >= retry else { return "等待比特启动" }
        guard app.resolvingSymlinksInPath().path == app.path, Bundle(url:app)?.bundleIdentifier == id else {
            return "未找到已安装的比特"
        }
        opening = true
        let options = NSWorkspace.OpenConfiguration()
        options.activates = false
        options.createsNewApplicationInstance = false
        NSWorkspace.shared.openApplication(at:app, configuration:options) { [weak self] result, error in
            DispatchQueue.main.async {
                guard let self = self else { return }
                self.opening = false
                let ok = error == nil && result?.bundleURL?.path == self.app.path && result?.bundleIdentifier == self.id
                if !ok { self.retry = Date().addingTimeInterval(30) }
                completed(ok)
            }
        }
        return "正在打开比特"
    }
}

/// Track each opted-in browser process separately. A renderer exit or missed heartbeat is not a crash.
final class CollectorMonitor: NSObject {
    private struct Snapshot: Decodable {
        let pids: [String:Int32]
        let version, text: String
        let needsBrowser, checkingCare: Bool?
        let choices: [String:String]
        let selected, focus: [String:Int32]
    }
    private struct Policy: Codable { let schema: Int; let stopped: Bool }
    private let host = BitHost()
    private let channel = support.appendingPathComponent("updates/collector")
    private var preference: URL { channel.appendingPathComponent("run-v1.json") }
    var stopped: Bool? {
        if !FileManager.default.fileExists(atPath:preference.path) { return false }
        guard let bytes = try? Data(contentsOf:preference),
              let policy = try? JSONDecoder().decode(Policy.self,from:bytes), policy.schema == 1 else { return nil }
        return policy.stopped
    }

    func setStopped(_ stop: Bool) {
        do {
            try privateDir(channel)
            let encoded = try JSONEncoder().encode(Policy(schema:1,stopped:stop))
            try encoded.write(to:preference,options:.atomic)
            guard stopped == stop else { throw CocoaError(.fileWriteUnknown) }
            if stop { selected.removeAll() }
            summary = stop ? "正在停止采集" : "正在恢复采集"
            next = .distantPast
        } catch { summary = "未能保存采集开关" }
    }
    private var watches = [String:(pid:Int32, fd:Int32)]()
    private var exits = [String:Int32]()
    private var next = Date.distantPast
    private var busy = false
    private(set) var summary: String?
    private var choices = [String:String]()
    // Zero requests a visible window. A returned PID keeps only that instance visible.
    private(set) var selected = [String:Int32]()

    func windowMenu() -> NSMenu? {
        guard stopped == false, !choices.isEmpty else { return nil }
        let menu = NSMenu()
        for seq in choices.keys.sorted(by: { $0.localizedStandardCompare($1) == .orderedAscending }) {
            let item = menu.addItem(withTitle:"打开 \(seq) 号比特窗口", action:#selector(showWindow(_:)), keyEquivalent:"")
            item.representedObject = choices[seq]
            item.target = self
        }
        return menu
    }

    @objc private func showWindow(_ item: NSMenuItem) {
        guard stopped == false, let key = item.representedObject as? String, choices.values.contains(key) else { return }
        selected[key] = 0
        next = .distantPast
    }

    func reconcile(choices current: [String:String], sent: [String:Int32], result: [String:Int32]) {
        choices = current
        // Preserve clicks made while a heartbeat was already in flight.
        for (key, value) in sent where selected[key] == value { selected[key] = result[key] }
        selected = selected.filter { current.values.contains($0.key) }
    }

    deinit { for entry in watches.values { close(entry.fd) } }

    func resourceLines() -> [String] {
        struct Sample: Decodable {
            let at, free: Double
            let pressure, swap: Int
            let rss: [String:Int]
        }
        struct Report: Decodable { let schema: Int; let samples: [Sample] }
        let file = channel.appendingPathComponent("resources-v1.json")
        guard let bytes = try? Data(contentsOf:file),
              let report = try? JSONDecoder().decode(Report.self,from:bytes),
              report.schema == 1, let v = report.samples.last else { return [] }
        let date = DateFormatter()
        date.dateFormat = "MM-dd HH:mm:ss"
        let status = [1:"正常",2:"偏高",4:"紧张"][v.pressure] ?? "未确认"
        let labels = ["manager":"管家","workstation":"工作站","listing":"上架","bit":"比特主程序"]
        let apps = v.rss.keys.sorted().map { key in
            "\(labels[key] ?? (key + " 号")) \(v.rss[key]!)"
        }
        let stamp = date.string(from:Date(timeIntervalSince1970:v.at))
        return ["\(stamp)   内存压力\(status)   交换 \(v.swap) MiB   磁盘可用 \(v.free)%",
                "进程驻留内存估算（MiB）   " + apps.joined(separator:"   ")]
    }

    func recent() -> [String] {
        struct Item: Decodable {
            let at: Double
            let reason: String
            let seq: String?
            let before, after: Int64?
        }
        struct Record: Decodable { let events: [Item] }
        let path = channel.appendingPathComponent("state.json")
        guard let data = try? Data(contentsOf:path), let state = try? JSONDecoder().decode(Record.self,from:data) else { return [] }
        let names = ["memory":"已请求回收闲置内存，网页脚本用量","cache":"已请求清理网页缓存，磁盘占用",
                     "careSkipped":"条件变化，已跳过维护","careUnknown":"维护结果待核实，未重发",
                     "careFault":"资源巡检暂不可用，采集照常运行",
                     "enrolled":"已接管","quit":"正常关闭","unknown":"退出原因待核实","crash":"异常退出",
                     "interactive":"显示登录窗口","opening":"准备打开比特窗口","manual":"手动打开比特窗口",
                     "background":"转到后台","waitIdle":"等待本窗口空闲","cancel":"保留原窗口",
                     "restart":"重新打开","recovered":"进程已恢复","preparing":"等待更新","returned":"更新已退回","updated":"更新完成",
                     "stop":"已要求停止采集","waitStop":"等待任务及回执完成","closing":"已确认空闲，关闭窗口","stopped":"已停止采集",
                     "resume":"已恢复自动拉起","bitDown":"比特接口断开，检查启动","bitUp":"比特接口已恢复","openFailed":"窗口打开失败，自动复查"]
        let format = DateFormatter()
        format.dateFormat = "MM-dd HH:mm:ss"
        return state.events.suffix(50).reversed().map { row in
            let window = row.seq.map { " · 窗口 " + $0 } ?? ""
            let title = names[row.reason] ?? "绑定变更"
            let stamp = format.string(from:Date(timeIntervalSince1970:row.at))
            var detail = ""
            if let a = row.before, let b = row.after {
                detail = String(format:" %.2f → %.2f MiB",Double(a)/1048576,Double(b)/1048576)
            }
            return stamp + "   抖音采集" + window + "   " + title + detail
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
              let selection = try? JSONEncoder().encode(selected),
              let request = String(data:data,encoding:.utf8) else { summary=nil; return }
        let child = Process()
        let pipe = Pipe()
        let passed = exits
        let sent = selected
        child.executableURL = URL(fileURLWithPath:"/usr/bin/python3")
        child.arguments = ["-I","-B",script.path,request,String(decoding:selection,as:UTF8.self)]
        child.standardOutput = pipe
        child.standardError = FileHandle.nullDevice
        child.terminationHandler = { [weak self] p in
            let data = pipe.fileHandleForReading.readDataToEndOfFile()
            let row = p.terminationStatus == 0 ? try? JSONDecoder().decode(Snapshot.self,from:data) : nil
            DispatchQueue.main.async {
                guard let owner = self else { return }
                owner.busy = false
                guard let state = row else { owner.summary="需核对连接"; return }
                if state.checkingCare == true { owner.next = Date().addingTimeInterval(2) }
                if owner.stopped == false {
                    for (seq, pid) in state.focus where pid > 1 && state.pids[seq] == pid {
                        guard let key = state.choices[seq], owner.selected[key] == 0, sent[key] == 0 else { continue }
                        if let app = NSRunningApplication(processIdentifier:pid) {
                            app.unhide()
                            app.activate(options:[])
                        }
                    }
                    owner.reconcile(choices:state.choices, sent:sent, result:state.selected)
                }
                if state.needsBrowser == true {
                    guard owner.stopped == false else { return }
                    owner.summary = owner.host.ensureRunning { [weak owner] ok in
                        owner?.next = .distantPast
                        if !ok { owner?.summary = "打开比特失败，自动复查" }
                    }
                    return
                }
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
