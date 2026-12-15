import Foundation
import AppKit
import Network

func send(_ name: String) {
    FileHandle.standardOutput.write(Data((name + "\n").utf8))
}
let path = NWPathMonitor()
path.pathUpdateHandler = { p in send(p.status == .satisfied ? "path" : "offline") }
let center = NSWorkspace.shared.notificationCenter
let wake = center.addObserver(forName: NSWorkspace.didWakeNotification, object: nil, queue: .main) { _ in send("wake") }
let sleepToken = center.addObserver(forName: NSWorkspace.willSleepNotification, object: nil, queue: .main) { _ in send("sleep") }
path.start(queue: .main)
RunLoop.main.run()
