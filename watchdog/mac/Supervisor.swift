import AppKit

final class Supervisor {
    let tool: Tool, history: Journal
    private var watch: Int32 = -1
    private var pid: pid_t?
    private var departed: pid_t?
    private var due: Date?
    private var retry = 0
    private var launchUntil: Date?
    private var since = Date()
    private var first = true, other = false
    private var busy = false, expectedQuit: pid_t?, quitUntil: Date?
    private var nextCheck = Date.distantPast
    private var pending: Reason?
    private var validating = false
    var changed: () -> Void = {}
    init(_ tool: Tool, _ history: Journal) { self.tool=tool; self.history=history }
    deinit { if watch >= 0 { close(watch) } }
    var status: String {
        if other { return "启动位置异常" }
        if busy || expectedQuit != nil || validating { return "更新中" }
        if pending == .waiting { return "更新待空闲" }
        if pending == .rejected { return "更新未通过" }
        if pid != nil { return watch < 0 ? "运行中 · 监听异常" : "运行中" }
        if launchUntil != nil { return "正在启动" }
        if due != nil { return "准备重启" }
        return tool.version == nil ? "未安装" : "已退出"
    }
    private func record(_ reason: Reason, code: Int? = nil) {
        history.add(tool,reason,code,pid:pid)
        changed()
    }
    private var instances: [NSRunningApplication] {
        NSRunningApplication.runningApplications(withBundleIdentifier:tool.id).filter { !$0.isTerminated }
    }
    private func exact(_ a: NSRunningApplication) -> Bool {
        a.bundleURL?.path == tool.app.path && a.executableURL?.path == tool.binary.path
    }
    private func schedule() {
        if validating { confirm(false); return }
        // Back off only after a real crash loop. A stable process resets the delay.
        due = Date().addingTimeInterval(retry == 0 ? 0 : min(60,pow(2,Double(min(6,retry)))))
        retry += 1
    }
    private func ended(_ code: Int32) {
        departed = pid
        if watch >= 0 { close(watch); watch = -1 }
        let requested = expectedQuit == pid
        expectedQuit = nil
        pid = nil
        if code == 0 && requested {
            record(.suspended)
            update("install")
        } else if code == 0 || code == -999 {
            due = nil
            record(code == 0 ? .quit : .unknown, code:code == 0 ? 0 : nil)
            if validating { confirm(false) }
        } else {
            record(code < 0 ? .signal : .crash,code:Int(code))
            schedule()
        }
    }
    private func adopt(_ running: NSRunningApplication) {
        let launched = launchUntil != nil
        pid = running.processIdentifier
        since = Date()
        due=nil; launchUntil=nil
        watch = observe_exit(running.processIdentifier)
        record(launched ? .started : .attached)
    }
    func open(user: Bool) {
        guard !busy, expectedQuit == nil, launchUntil == nil, !other,
              tool.app.resolvingSymlinksInPath().path == tool.app.path,
              tool.version != nil, !FileManager.default.fileExists(atPath:tool.channel.appendingPathComponent("broken").path) else { return }
        if !instances.isEmpty && !user { return }
        if instances.contains(where:{ !exact($0) }) { return }
        let options = NSWorkspace.OpenConfiguration()
        options.activates = user
        options.hides = !user
        if tool == .listing, let root = logRoot() {
            options.environment = ["SIYU_GUARD_DATA_ROOT":root.path]
        }
        if pid == nil {
            if due != nil { record(.restart) }
            launchUntil = Date().addingTimeInterval(25)
            due = nil
        }
        NSWorkspace.shared.openApplication(at:tool.app, configuration:options) { [weak self] _, error in
            let failed = error != nil
            DispatchQueue.main.async {
                guard let owner = self else { return }
                if failed && owner.pid == nil && owner.launchUntil != nil {
                    owner.launchUntil = nil; owner.record(.failed); owner.schedule()
                }
                owner.poll()
            }
        }
    }
    func poll() {
        let now = Date()
        let all = instances
        // Workspace may still advertise the PID after the kernel has reported its exit.
        if let gone = departed, all.contains(where: { $0.processIdentifier == gone }) { return }
        departed = nil
        if let current = pid {
            let code = watch < 0 ? -999 : exit_reason(watch)
            if code != -999 || !all.contains(where: { $0.processIdentifier == current && exact($0) }) {
                if code != -999 || kill(current,0) != 0 { ended(code); return }
            } else {
                if now.timeIntervalSince(since) > 20 { retry = 0 }
                if validating && !busy && now.timeIntervalSince(since) >= 8 { confirm(true) }
            }
        }
        if let until = quitUntil, now > until && expectedQuit != nil {
            expectedQuit=nil; pending = .waiting; record(.waiting)
        }
        if all.count > 1 || all.contains(where: { !exact($0) }) {
            if !other { other=true; record(.wrongPath) }
            return
        }
        other=false
        if pid == nil, let process = all.first { adopt(process) }
        if first {
            first=false
            if hasTransaction { update("recover"); return }
            if pid == nil && history.data.observed[tool.rawValue] != nil { record(.unknown); return }
            if pid == nil && !history.data.stopped.contains(tool) && history.writable { open(user:false) }
        }
        if let deadline = launchUntil, now > deadline {
            launchUntil=nil; record(.failed); schedule()
        }
        guard !busy, expectedQuit == nil, launchUntil == nil else { return }
        if let when = due, when <= now { open(user:false); return }
        if !validating && now >= nextCheck {
            nextCheck = now.addingTimeInterval(5)
            if hasTransaction { update("recover") }
            else if FileManager.default.fileExists(atPath:tool.channel.appendingPathComponent("offer/release.json").path) {
                update("check")
            }
        }
    }
    private var hasTransaction: Bool {
        FileManager.default.fileExists(atPath:tool.channel.appendingPathComponent("transaction.json").path)
    }
    private func confirm(_ ok: Bool) {
        guard validating && !busy else { return }
        validating = false
        update(ok ? "confirm" : "undo")
    }
    private func update(_ action: String) {
        guard !busy, let script=Bundle.main.url(forResource:"release",withExtension:"py") else { return }
        let appPid = pid ?? 0
        let wanted = !history.data.stopped.contains(tool)
        let process = Process()
        process.executableURL=URL(fileURLWithPath:"/usr/bin/python3")
        process.arguments=["-I","-B",script.path,tool.rawValue,action,String(appPid),wanted ? "1" : "0"]
        process.standardOutput=FileHandle.nullDevice; process.standardError=FileHandle.nullDevice
        process.terminationHandler = { [weak self] p in
            let result=p.terminationStatus
            DispatchQueue.main.async { self?.afterUpdate(result,appPid) }
        }
        busy=true
        do { try process.run() } catch { afterUpdate(1,appPid) }
    }
    private func afterUpdate(_ code:Int32, _ old:pid_t) {
        busy=false
        switch code {
        case 10:
            guard old == pid, let current=instances.first, exact(current), current.processIdentifier==old else { return }
            expectedQuit=old; quitUntil=Date().addingTimeInterval(45)
            record(.updating)
            if !current.terminate() { expectedQuit=nil; pending = .waiting; record(.waiting) }
        case 11:
            if pid == nil && instances.isEmpty { update("install") }
        case 12:
            validating=true
            if pid == nil && instances.isEmpty { open(user:false) }
        case 13:
            pending=nil; record(.updated)
        case 14:
            pending=nil; record(.rollback)
            if !history.data.stopped.contains(tool) && pid == nil { open(user:false) }
        case 15:
            if pending != .waiting { pending = .waiting; record(.waiting) }
        default:
            nextCheck=Date().addingTimeInterval(60)
            if pending != .rejected { pending = .rejected; record(.rejected) }
            if !hasTransaction && pid == nil && !history.data.stopped.contains(tool) { schedule() }
        }
        changed()
    }
}
