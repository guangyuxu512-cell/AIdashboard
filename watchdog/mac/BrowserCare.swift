import Foundation

// One local page, one operation. Never accept an arbitrary command or a remote URL.
private enum Failure: Error { case invalid }
private final class LocalOnly: NSObject, URLSessionTaskDelegate {
    func urlSession(_ session: URLSession, task: URLSessionTask,
                    willPerformHTTPRedirection response: HTTPURLResponse, newRequest request: URLRequest,
                    completionHandler: @escaping (URLRequest?) -> Void) { completionHandler(nil) }
}

@main struct BrowserCare {
    static func main() async {
        do {
            guard let action = readLine(), let target = readLine(),
                  target.range(of: #"^ws://127\.0\.0\.1:[1-9][0-9]{0,4}/devtools/page/[a-fA-F0-9]{32}$"#,
                               options: .regularExpression) != nil,
                  let url = URL(string:target), let port = url.port, (1...65535).contains(port) else { throw Failure.invalid }
            let config = URLSessionConfiguration.ephemeral
            config.connectionProxyDictionary = [:]
            config.httpShouldSetCookies = false
            let session = URLSession(configuration:config, delegate:LocalOnly(), delegateQueue:nil)
            let socket = session.webSocketTask(with:url)
            socket.resume()
            defer { socket.cancel(with:.normalClosure,reason:nil); session.invalidateAndCancel() }
            func call(_ id: Int, _ method: String) async throws -> [String:Any] {
                try await socket.send(.string(#"{"id":\#(id),"method":"\#(method)"}"#))
                guard case .string(let raw) = try await socket.receive(),
                      let reply = try JSONSerialization.jsonObject(with:Data(raw.utf8)) as? [String:Any],
                      reply["id"] as? Int == id, reply["error"] == nil,
                      let result = reply["result"] as? [String:Any] else { throw Failure.invalid }
                return result
            }
            switch action {
            case "memory":
                let before = try await call(1, "Runtime.getHeapUsage")
                _ = try await call(2, "HeapProfiler.collectGarbage")
                let after = try await call(3, "Runtime.getHeapUsage")
                guard let a = before["usedSize"] as? NSNumber, let b = after["usedSize"] as? NSNumber else { throw Failure.invalid }
                print(a.int64Value, b.int64Value)
            case "cache":
                _ = try await call(1, "Network.clearBrowserCache")
                print("done")
            default: throw Failure.invalid
            }
        } catch { exit(1) }
    }
}
