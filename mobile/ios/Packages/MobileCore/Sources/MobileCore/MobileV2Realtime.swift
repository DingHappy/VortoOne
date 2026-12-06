import Foundation

/// Mobile Gateway v2 实时 WebSocket 客户端（`/api/mobile/v2/ws`，Bearer 鉴权 + 频道订阅 + 自动重连）。
public actor MobileV2RealtimeClient {
    private let session: URLSession
    private var task: URLSessionWebSocketTask?
    private var receiveTask: Task<Void, Never>?
    private var pingTask: Task<Void, Never>?
    private var subscribedChannels: Set<String> = []
    private var activeOrigin: String?
    private var activeToken: String?
    private var isStopped = true
    private var continuation: AsyncStream<V2RealtimeFrame>.Continuation?

    public init(session: URLSession = .shared) {
        self.session = session
    }

    public func connect(origin: String, token: String) -> AsyncStream<V2RealtimeFrame> {
        disconnect()
        isStopped = false
        activeOrigin = origin
        activeToken = token

        return AsyncStream { cont in
            self.continuation = cont
            self.openSocket(backoffSeconds: 1)
        }
    }

    public func subscribe(channelId: String) {
        guard !channelId.isEmpty else { return }
        subscribedChannels.insert(channelId)
        sendJSON(["type": "subscribe", "channelId": channelId])
    }

    public func unsubscribe(channelId: String) {
        subscribedChannels.remove(channelId)
        sendJSON(["type": "unsubscribe", "channelId": channelId])
    }

    public func disconnect() {
        isStopped = true
        receiveTask?.cancel()
        receiveTask = nil
        pingTask?.cancel()
        pingTask = nil
        task?.cancel(with: .goingAway, reason: nil)
        task = nil
        continuation?.finish()
        continuation = nil
    }

    private func openSocket(backoffSeconds: UInt64) {
        guard !isStopped, let origin = activeOrigin, let token = activeToken else { return }
        let wsOrigin = origin
            .trimmingCharacters(in: .whitespacesAndNewlines)
            .trimmingCharacters(in: CharacterSet(charactersIn: "/"))
            .replacingOccurrences(of: "https://", with: "wss://")
            .replacingOccurrences(of: "http://", with: "ws://")
        guard let url = URL(string: "\(wsOrigin)/api/mobile/v2/ws") else { return }

        var req = URLRequest(url: url)
        req.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")

        let wsTask = session.webSocketTask(with: req)
        task = wsTask
        wsTask.resume()

        // Resubscribe active channels immediately once connected
        for cid in subscribedChannels {
            sendJSON(["type": "subscribe", "channelId": cid])
        }

        pingTask?.cancel()
        pingTask = Task { [weak self] in
            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: 25_000_000_000)
                guard let self else { return }
                await self.sendJSON(["type": "ping"])
            }
        }

        receiveTask?.cancel()
        receiveTask = Task { [weak self] in
            guard let self else { return }
            await self.readLoop(wsTask: wsTask, backoffSeconds: backoffSeconds)
        }
    }

    private func readLoop(wsTask: URLSessionWebSocketTask, backoffSeconds: UInt64) async {
        while !Task.isCancelled && !isStopped {
            do {
                let message = try await wsTask.receive()
                switch message {
                case .string(let text):
                    if let data = text.data(using: .utf8) {
                        let frame = V2RealtimeFrame.decode(from: data)
                        continuation?.yield(frame)
                    }
                case .data(let data):
                    let frame = V2RealtimeFrame.decode(from: data)
                    continuation?.yield(frame)
                @unknown default:
                    break
                }
            } catch {
                break
            }
        }
        guard !isStopped else { return }
        let delay = min(backoffSeconds, 16)
        try? await Task.sleep(nanoseconds: delay * 1_000_000_000)
        guard !isStopped else { return }
        openSocket(backoffSeconds: min(delay * 2, 16))
    }

    private func sendJSON(_ object: [String: String]) {
        guard let task,
              let data = try? JSONSerialization.data(withJSONObject: object),
              let text = String(data: data, encoding: .utf8) else {
            return
        }
        task.send(.string(text)) { _ in }
    }
}
