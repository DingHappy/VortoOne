import Foundation

private final class MemberNoRedirects: NSObject, URLSessionTaskDelegate, @unchecked Sendable {
    func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void) {
        completionHandler(nil)
    }
}

/// 成员手机客户端（ADR-033）：扫码配对、查看自己的收件箱、标已读、登记加密推送、设备列表与退出。
/// 不经过 `owner_device` 档案，也不构造任何 Agent。
public final class MemberAPI: @unchecked Sendable {
    public let entry: AssistantEntry
    private let session: URLSession

    public init(entry: AssistantEntry) {
        self.entry = entry
        let config = URLSessionConfiguration.ephemeral
        config.httpCookieStorage = nil
        config.httpShouldSetCookies = false
        config.urlCache = nil
        config.connectionProxyDictionary = [:]
        config.timeoutIntervalForRequest = 15
        config.timeoutIntervalForResource = 20
        session = URLSession(configuration: config, delegate: MemberNoRedirects(), delegateQueue: nil)
    }

    init(entry: AssistantEntry, session: URLSession) {
        self.entry = entry
        self.session = session
    }

    deinit { session.invalidateAndCancel() }

    private func send(
        _ path: String,
        method: String = "GET",
        credential: MemberCredential? = nil,
        body: [String: Any]? = nil
    ) async throws -> Data {
        try Task.checkCancellation()
        var request = URLRequest(url: entry.origin.appendingPathComponent("api/mobile/member/" + path))
        request.httpMethod = method
        request.cachePolicy = .reloadIgnoringLocalAndRemoteCacheData
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        if let credential {
            try credential.validate()
            request.setValue("Bearer " + credential.token, forHTTPHeaderField: "Authorization")
            request.setValue(credential.memberId, forHTTPHeaderField: "X-VortoOne-Member")
        }
        if let body {
            request.httpBody = try JSONSerialization.data(withJSONObject: body, options: [.sortedKeys])
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        }
        let data: Data
        let response: URLResponse
        do {
            (data, response) = try await session.data(for: request)
        } catch is CancellationError {
            throw CancellationError()
        } catch {
            if Task.isCancelled { throw CancellationError() }
            throw MemberAPIError.unavailable
        }
        try Task.checkCancellation()
        guard let http = response as? HTTPURLResponse, data.count <= 1_048_576 else {
            throw MemberAPIError.invalidResponse
        }
        switch http.statusCode {
        case 200:
            return data
        case 401, 403:
            if credential == nil,
               let detail = (try? JSONSerialization.jsonObject(with: data) as? [String: Any])?["detail"] as? String {
                throw MemberAPIError.rejected(String(detail.prefix(200)))
            }
            throw MemberAPIError.unauthorized
        case 400, 404, 409, 422:
            let detail = (try? JSONSerialization.jsonObject(with: data) as? [String: Any])?["detail"] as? String
            throw MemberAPIError.rejected(String((detail ?? "请求没有被接受，请重试").prefix(200)))
        default:
            throw MemberAPIError.unavailable
        }
    }

    private func decode<T: Decodable>(_ type: T.Type, _ data: Data) throws -> T {
        guard let value = try? JSONDecoder().decode(type, from: data) else {
            throw MemberAPIError.invalidResponse
        }
        return value
    }

    // MARK: - 扫码配对

    public func startPairing(
        qr: MemberPairingQR,
        requestId: String,
        deviceName: String,
        deviceToken: String
    ) async throws -> MemberPairingReceipt {
        let name = String(deviceName.trimmingCharacters(in: .whitespacesAndNewlines).prefix(80))
        let data = try await send("pairing/start", method: "POST", body: [
            "member": qr.memberId,
            "window": qr.windowId,
            "request_id": requestId,
            "name": name.isEmpty ? "iPhone" : name,
            "device_token": deviceToken,
        ])
        return try decode(MemberPairingReceipt.self, data)
    }

    public func pairingStatus(
        memberId: String,
        requestId: String,
        deviceToken: String
    ) async throws -> MemberPairingReceipt {
        let data = try await send("pairing/status", method: "POST", body: [
            "member": memberId,
            "request_id": requestId,
            "device_token": deviceToken,
        ])
        return try decode(MemberPairingReceipt.self, data)
    }

    public func cancelPairing(
        memberId: String,
        requestId: String,
        deviceToken: String
    ) async throws -> MemberPairingReceipt {
        let data = try await send("pairing/cancel", method: "POST", body: [
            "member": memberId,
            "request_id": requestId,
            "device_token": deviceToken,
        ])
        return try decode(MemberPairingReceipt.self, data)
    }

    // MARK: - 收件箱、推送、设备与退出

    public func inbox(_ credential: MemberCredential) async throws -> MemberInboxResponse {
        let data = try await send("inbox", method: "GET", credential: credential)
        return try decode(MemberInboxResponse.self, data)
    }

    public func markRead(_ credential: MemberCredential, ids: [String]) async throws {
        guard !ids.isEmpty else { return }
        let chunk = Array(ids.prefix(100))
        let data = try await send("inbox/read", method: "POST", credential: credential, body: ["ids": chunk])
        guard let parsed = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              parsed["ok"] as? Bool == true else {
            throw MemberAPIError.invalidResponse
        }
    }

    public func registerPush(
        _ credential: MemberCredential,
        apnsToken: String,
        pushKey: String,
        environment: String
    ) async throws {
        let data = try await send("push", method: "POST", credential: credential, body: [
            "apns_token": apnsToken,
            "push_key": pushKey,
            "environment": environment,
        ])
        guard let parsed = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              parsed["ok"] as? Bool == true else {
            throw MemberAPIError.invalidResponse
        }
    }

    public func devices(_ credential: MemberCredential) async throws -> [MemberDevice] {
        let data = try await send("devices", method: "GET", credential: credential)
        return try decode(MemberDevicesResponse.self, data).devices
    }

    public func logout(_ credential: MemberCredential) async throws {
        let data = try await send("logout", method: "POST", credential: credential)
        guard let parsed = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              parsed["ok"] as? Bool == true else {
            throw MemberAPIError.invalidResponse
        }
    }
}
