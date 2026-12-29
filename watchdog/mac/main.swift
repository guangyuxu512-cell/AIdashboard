import AppKit
private final class Agent: NSObject, NSApplicationDelegate, NSMenuDelegate {
    let history=Journal()
    let collector=CollectorMonitor()
    var supervisors=[Supervisor]()
    var item: NSStatusItem!
    var panel: NSWindow?
    var text: NSTextView?
    var timer: Timer?
    func applicationDidFinishLaunching(_ notification:Notification) {
        guard NSRunningApplication.runningApplications(withBundleIdentifier:Bundle.main.bundleIdentifier!)
            .filter({ !$0.isTerminated }).count <= 1 else { NSApp.terminate(nil); return }
        item=NSStatusBar.system.statusItem(withLength:NSStatusItem.squareLength)
        let icon=NSImage(systemSymbolName:"shield.lefthalf.filled",accessibilityDescription:"思余管家")
        icon?.size=NSSize(width:16,height:16)
        icon?.isTemplate=true
        item.button?.image=icon
        item.button?.toolTip="思余管家"
        let menu=NSMenu()
        menu.delegate=self
        item.menu=menu
        history.add(nil,.watching)
        supervisors=Tool.allCases.map { tool in
            let monitor=Supervisor(tool,history)
            monitor.changed = { [weak self] in self?.refresh() }
            return monitor
        }
        tick()
        timer=Timer.scheduledTimer(withTimeInterval:1,repeats:true) { [weak self] _ in self?.tick() }
        RunLoop.main.add(timer!, forMode:.common)
        NSWorkspace.shared.notificationCenter.addObserver(self,selector:#selector(stop),
            name:NSWorkspace.willPowerOffNotification,object:nil)
    }
    @objc func stop() { timer?.invalidate() }
    func tick() { supervisors.forEach { $0.poll() }; collector.poll() }
    func menuNeedsUpdate(_ menu:NSMenu) {
        menu.removeAllItems()
        menu.addItem(withTitle:"思余管家  \(managerVersion)",action:nil,keyEquivalent:"")
        if !history.writable { menu.addItem(withTitle:"记录文件异常，未覆盖原件",action:nil,keyEquivalent:"") }
        menu.addItem(.separator())
        for (index, monitor) in supervisors.enumerated() {
            let name=monitor.tool.name
            let row=menu.addItem(withTitle:"\(name)    \(monitor.status)",action:#selector(launch(_:)),keyEquivalent:"")
            row.target=self; row.tag=index; row.isEnabled=monitor.tool.version != nil
            let detail=menu.addItem(withTitle:monitor.tool.version ?? "未安装",action:nil,keyEquivalent:"")
            detail.indentationLevel=1
        }
        if let label = collector.summary {
            let row = menu.addItem(withTitle:"抖音采集插件    " + label,action:nil,keyEquivalent:"")
            row.submenu = collector.windowMenu()
            if let stopped = collector.stopped {
                let button = menu.addItem(withTitle:stopped ? "恢复采集" : "停止采集（等任务完成）",
                                          action:#selector(toggleCollector(_:)),keyEquivalent:"")
                button.target=self; button.tag=stopped ? 0 : 1
            }
        }
        menu.addItem(.separator())
        menu.addItem(withTitle:"查看运行记录…",action:#selector(logs),keyEquivalent:"l").target=self
        menu.addItem(withTitle:"退出管家",action:#selector(quit),keyEquivalent:"q").target=self
    }
    @objc func launch(_ sender:NSMenuItem) { supervisors[sender.tag].open(user:true) }
    @objc func toggleCollector(_ sender:NSMenuItem) { collector.setStopped(sender.tag == 1) }
    @objc func quit() { stop(); NSApp.terminate(nil) }
    func applicationShouldTerminateAfterLastWindowClosed(_ sender:NSApplication) -> Bool { false }
    func applicationShouldHandleReopen(_ sender:NSApplication,hasVisibleWindows:Bool) -> Bool { logs();return true }
    func refresh() {
        let events = collector.recent()
        let rows = history.data.records.reversed().map(\.description)
        text?.string=(collector.resourceLines() + events + rows).joined(separator:"\n\n")
        text?.scrollToBeginningOfDocument(nil)
    }
    @objc func logs() {
        if panel == nil {
            let window=NSWindow(contentRect:NSRect(x:0,y:0,width:700,height:420),
                styleMask:[.titled,.closable,.resizable,.miniaturizable],backing:.buffered,defer:false)
            window.title="思余管家 · 运行记录"
            window.isReleasedWhenClosed=false
            window.center()
            let scroll=NSTextView.scrollableTextView()
            let view=scroll.documentView as! NSTextView
            view.font = .monospacedDigitSystemFont(ofSize:13,weight:.regular)
            view.isEditable=false; view.textContainerInset=NSSize(width:18,height:16)
            view.isAutomaticLinkDetectionEnabled=false
            window.contentView=scroll; panel=window; text=view
        }
        refresh()
        NSApp.activate(ignoringOtherApps:true)
        panel?.makeKeyAndOrderFront(nil)
    }
}
umask(0o077)
let application=NSApplication.shared
application.setActivationPolicy(.accessory)
private let agent=Agent()
application.delegate=agent
application.run()
