import Foundation
import MobileCore

/// ADR-036 本地离线快照与待发消息队列持久化（受 iOS 文件保护约束，按工作空间隔离）。
enum WorkspaceCache {
    private static let maxCachedChannels = 40
    private static let maxMessagesPerChannel = 80

    private static var cacheDirectory: URL {
        let base = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first
            ?? FileManager.default.temporaryDirectory
        let dir = base.appendingPathComponent("VortoOneMobileCache", isDirectory: true)
        if !FileManager.default.fileExists(atPath: dir.path) {
            try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        }
        return dir
    }

    private static func fileURL(for workspaceId: String) -> URL {
        let safe = workspaceId
            .unicodeScalars
            .map { CharacterSet.alphanumerics.contains($0) || $0 == "-" || $0 == "_" ? String($0) : "_" }
            .joined()
        let name = safe.isEmpty ? "default" : String(safe.prefix(96))
        return cacheDirectory.appendingPathComponent("\(name).json")
    }

    static func load(workspaceId: String) -> V2WorkspaceCacheSnapshot? {
        let url = fileURL(for: workspaceId)
        guard let data = try? Data(contentsOf: url) else { return nil }
        let decoder = JSONDecoder()
        decoder.dateDecodingStrategy = .iso8601
        return try? decoder.decode(V2WorkspaceCacheSnapshot.self, from: data)
    }

    static func save(_ snapshot: V2WorkspaceCacheSnapshot, workspaceId: String) {
        // Bound cached channel histories to keep disk footprint tiny and reads instant
        let sortedKeys = snapshot.messagesByChannel.keys.sorted { lhs, rhs in
            let lDate = snapshot.messagesByChannel[lhs]?.last?.parsedDate ?? .distantPast
            let rDate = snapshot.messagesByChannel[rhs]?.last?.parsedDate ?? .distantPast
            return lDate > rDate
        }
        var trimmedMessages: [String: [V2Message]] = [:]
        for key in sortedKeys.prefix(maxCachedChannels) {
            if let list = snapshot.messagesByChannel[key] {
                trimmedMessages[key] = Array(list.suffix(maxMessagesPerChannel))
            }
        }
        let bounded = V2WorkspaceCacheSnapshot(
            savedAt: snapshot.savedAt,
            bootstrap: snapshot.bootstrap,
            conversations: snapshot.conversations,
            workbench: snapshot.workbench,
            notifications: Array(snapshot.notifications.prefix(100)),
            approvals: snapshot.approvals,
            messagesByChannel: trimmedMessages,
            pendingOutbox: snapshot.pendingOutbox
        )
        let encoder = JSONEncoder()
        encoder.dateEncodingStrategy = .iso8601
        guard let data = try? encoder.encode(bounded) else { return }
        let url = fileURL(for: workspaceId)
        try? data.write(to: url, options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
    }

    static func clear(workspaceId: String) {
        let url = fileURL(for: workspaceId)
        try? FileManager.default.removeItem(at: url)
    }

    static func cacheSizeText(workspaceId: String) -> String {
        let url = fileURL(for: workspaceId)
        guard let attrs = try? FileManager.default.attributesOfItem(atPath: url.path),
              let bytes = attrs[.size] as? Int, bytes > 0 else {
            return "无缓存"
        }
        if bytes < 1024 { return "\(bytes) B" }
        if bytes < 1024 * 1024 { return "\(max(1, bytes / 1024)) KB" }
        return String(format: "%.1f MB", Double(bytes) / (1024.0 * 1024.0))
    }
}
