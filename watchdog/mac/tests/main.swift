import AppKit
let fm=FileManager.default
let app=NSApplication.shared
app.setActivationPolicy(.prohibited)
precondition(home.lastPathComponent.hasPrefix("guard-test.") && home != fm.homeDirectoryForCurrentUser)
let id=UUID().uuidString
let dir=station.appendingPathComponent(id+"/execution-v1")
try privateDir(dir)
try JSONSerialization.data(withJSONObject:["version":1,"deviceId":id]).write(to:dir.appendingPathComponent("route.json"))
for tool in Tool.allCases {
    try privateDir(tool.binary.deletingLastPathComponent())
    try fm.copyItem(at:home.appendingPathComponent("test-client"),to:tool.binary)
    let info:[String:Any]=["CFBundleExecutable":tool.executable,"CFBundleIdentifier":tool.id,"CFBundleVersion":"1",
                          "CFBundleShortVersionString":"1.0.0","LSUIElement":true,"CFBundlePackageType":"APPL"]
    try PropertyListSerialization.data(fromPropertyList:info,format:.xml,options:0).write(to:tool.app.appendingPathComponent("Contents/Info.plist"))
    let cmd=Process()
    cmd.executableURL=URL(fileURLWithPath:"/usr/bin/codesign")
    cmd.arguments=["-fs","-",tool.app.path]
    try cmd.run()
    cmd.waitUntilExit()
    precondition(cmd.terminationStatus==0)
}
let j=Journal()
precondition(j.writable, "isolated history must be writable")
precondition(logRoot() != nil, "the test station route must resolve without a symlink")
var monitors=Tool.allCases.map { Supervisor($0,j) }
func proc(_ t:Tool) -> NSRunningApplication? {
    NSRunningApplication.runningApplications(withBundleIdentifier:t.id).first { !$0.isTerminated && $0.executableURL?.path==t.binary.path }
}
func until(_ message:String,_ ok:()->Bool) {
    let end=Date().addingTimeInterval(25)
    while Date()<end {
        monitors.forEach { $0.poll() }
        if ok() { print(message);return }
        RunLoop.current.run(until:Date().addingTimeInterval(0.1))
    }
    print("FAILED",message,monitors.map{$0.status},j.data.records.map{$0.description})
    for t in Tool.allCases { _=proc(t)?.terminate() }
    exit(2)
}
// LaunchServices lists an app before AppKit is ready to accept a normal quit.
// Observe readiness for each specific fixture instead of sleeping or force-quitting.
func quitFixture(_ tool: Tool) {
    until("fixture ready for normal exit: " + tool.rawValue) { proc(tool)?.isFinishedLaunching == true }
    precondition(proc(tool)!.terminate())
}
until("launched two independent fixtures") { monitors.allSatisfy{$0.status=="运行中"} }
let other=proc(.workstation)!.processIdentifier
// These are purpose-built no-data fixtures with distinct bundle identifiers under the temporary test root.
for count in 1...3 {
    let first=proc(.listing)!.processIdentifier
    precondition(proc(.listing)?.executableURL?.path == Tool.listing.binary.path && kill(first,SIGKILL)==0)
    until("abnormal exit recovered; sibling untouched") {
        proc(.listing) != nil && proc(.listing)?.processIdentifier != first && proc(.workstation)?.processIdentifier == other
        && monitors[1].status=="运行中" && j.data.records.filter({$0.code == -9}).count==count
    }
}
quitFixture(.workstation)
until("clean exit held") { j.data.stopped.contains(.workstation) && proc(.workstation)==nil }
precondition(Journal().data.stopped.contains(.workstation))
let other2=proc(.listing)!.processIdentifier
monitors=Tool.allCases.map { Supervisor($0,Journal()) }
monitors.forEach { $0.poll() }
precondition(monitors[0].status=="已退出" && proc(.listing)?.processIdentifier==other2)
monitors[0].open(user:true)
until("reopened and monitored") { monitors[0].status=="运行中" }
for tool in Tool.allCases { quitFixture(tool) }
until("both user exits held") { monitors.allSatisfy{$0.status=="已退出"} }
let sent=try fm.contentsOfDirectory(atPath:dir.appendingPathComponent(id+"/manager-v1").path)
precondition(sent.count >= 7 && Set(sent).count==sent.count)
print("unique queued events",sent.count)
// Restore from an earlier boot. The old PIDs must not suppress a fresh launch.
let historyFile = support.appendingPathComponent("history-v1.json")
var previousBoot = j.data
previousBoot.boot = UUID().uuidString
previousBoot.stopped = []
previousBoot.observed = ["listing":other2,"workstation":other]
try JSONEncoder().encode(previousBoot).write(to:historyFile,options:.atomic)
let afterLogin = Journal()
precondition(afterLogin.writable && afterLogin.data.observed.isEmpty)
monitors = Tool.allCases.map { Supervisor($0,afterLogin) }
until("both managed fixtures start after a simulated boot change") {
    monitors.allSatisfy { $0.status=="运行中" }
}
for tool in Tool.allCases { quitFixture(tool) }
until("both fixtures closed before browser test") { monitors.allSatisfy { $0.status=="已退出" } }
// Reuse the signed, isolated fixture only after the ordinary supervisor stopped.
monitors.removeAll()
let host = BitHost()
let initial = CollectorMonitor()
precondition(initial.stopped == false)
initial.reconcile(choices:["46":"b","10":"a","53":"c","7":"d"], sent:[:], result:[:])
let windows = initial.windowMenu()!
precondition(windows.items.map { $0.title } == ["7","10","46","53"].map { "打开 \($0) 号比特窗口" })
windows.performActionForItem(at:2)
windows.performActionForItem(at:2)
precondition(initial.selected == ["b":0])
let sentClicks = initial.selected
windows.performActionForItem(at:1)
initial.reconcile(choices:["46":"b","10":"a"],sent:sentClicks,result:["b":320])
precondition(initial.selected == ["a":0,"b":320])
initial.reconcile(choices:["46":"new"],sent:initial.selected,result:["b":320])
windows.performActionForItem(at:2)
precondition(initial.selected.isEmpty)
initial.windowMenu()!.performActionForItem(at:0)
precondition(initial.selected == ["new":0])
print("menu opens only the selected binding; repeated, stale and overlapping clicks checked")
initial.setStopped(true)
precondition(initial.windowMenu() == nil && initial.selected.isEmpty)
let restored = CollectorMonitor()
precondition(restored.stopped == true)
restored.setStopped(false)
precondition(initial.stopped == false)
let folder = support.appendingPathComponent("updates/collector")
let resources = folder.appendingPathComponent("resources-v1.json")
let sample = #"{"schema":1,"samples":[{"at":1,"free":42.4,"swap":1024,"rss":{"manager":18,"10":930},"pressure":1}]}"#
try Data(sample.utf8).write(to:resources)
precondition(initial.resourceLines().first!.contains("内存压力正常"))
precondition(initial.resourceLines().last!.contains("10 号 930"))
let events = #"{"events":[{"at":1,"reason":"cache","seq":"10","before":1048576,"after":0}]}"#
try Data(events.utf8).write(to:folder.appendingPathComponent("state.json"))
precondition(initial.recent().first!.contains("网页缓存"))
print("resource samples and maintenance results in existing history")
var launches = 0
for _ in 1...3 {
    _ = host.ensureRunning { ok in precondition(ok); launches += 1 }
}
until("missing browser launched once") { launches == 1 && proc(.workstation) != nil }
precondition(host.ensureRunning { _ in preconditionFailure() } == "等待比特接口")
quitFixture(.workstation)
until("browser exited without a crash signal") { proc(.workstation) == nil }
_ = host.ensureRunning { ok in precondition(ok); launches += 1 }
until("browser restored after clean exit") { launches == 2 && proc(.workstation) != nil }
quitFixture(.workstation)
until("browser fixture closed") { proc(.workstation) == nil }
