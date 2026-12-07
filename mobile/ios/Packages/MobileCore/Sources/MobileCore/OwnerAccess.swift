import Foundation

/// 服务端的只读投影；查看或解码这些字段不授予权限。
public struct OwnerAccessSnapshot: Codable, Sendable, Equatable {
    public let schemaVersion: Int
    public let generatedAt: String
    public let permissions: Permissions
    public let history: History
    public struct Permissions: Codable, Sendable, Equatable {
        public let profile: String
        public let storedLevel: String
        public let effectiveLevel: String
        public let ceiling: String
        public let scopes: [String]
        public let taintRevokesPreauthorization: Bool
        public let categories: [Category]
    }
    public struct Category: Codable, Identifiable, Sendable, Equatable {
        public let operationKind: String
        public let risk: String
        public let requiredKey: String
        public let preauthorized: Bool
        public var id: String { operationKind }
        public var label: String { ApprovalLabels.category(operationKind) }
    }
    public struct History: Codable, Sendable, Equatable {
        public let entries: [Entry]
        public let status: String
        public let bounded: Bool
        public let sources: [String: String]?
        public var unavailableLabels: [String] {
            (sources ?? [:]).filter { $0.value != "current" }.keys.sorted().map {
                ["audit": "审批审计", "app_cards": "回合审批"][$0] ?? "未知来源"
            }
        }
    }
    public struct Entry: Codable, Identifiable, Sendable, Equatable {
        public let id: String
        public let ts: String
        public let operationKind: String?
        public let risk: String?
        public let requiredKey: String?
        public let approvalScope: String?
        public let decisionSource: String?
        public let approvalOutcome: String?
        public let decision: String
        public let tainted: Bool
        public let recordType: String
        public let origin: String
        public let domainKind: String?
        public let sourceStatus: String?
        public let decisionMetadataMissing: Bool?
        public var recordLabel: String {
            switch recordType {
            case "card": return "卡片处理"
            case "card_wait": return "审批等待记录"
            case "decision": return "内核决定"
            default: return "记录类型待核对"
            }
        }
        public var label: String { ApprovalLabels.category(operationKind) }
        public var originLabel: String {
            ["app": "App", "runtime": "助理运行端", "im": "IM"][origin] ?? "入口待核对"
        }
        public var sourceStatusLabel: String? {
            guard let sourceStatus else { return nil }
            if recordType == "card_wait" {
                return sourceStatus == "pending" ? "当前卡片仍在等你确认，请到对话中处理"
                    : sourceStatus == "interrupted" ? "当前服务已无法接续旧卡，请先核对主聊天；不会重放批准或恢复执行"
                    : "原审批等待状态无法核对，请先检查主聊天"
            }
            return "来源状态待核对"     // 任务单、Codex 动作两类领域记录已按 ADR-034 / ADR-035 删除
        }
        public var outcomeLabel: String {
            switch approvalOutcome {
            case "interrupted": return "审批等待已中断"
            case "pending": return "仍待确认"
            case "expired": return "已过期，未放行"
            case "cancelled": return "已取消，未放行"
            case "approved": return "已允许"
            case "denied": return "已拒绝"
            case nil: return decision == "allowed" ? "已允许" : decision == "denied" ? "已拒绝" : "结果待核对"
            default: return "结果待核对"
            }
        }
        public var sourceLabel: String {
            ApprovalLabels.source(decisionSource)
        }
        public var scopeLabel: String {
            ApprovalLabels.scope(approvalScope)
        }
    }
    public func validate() throws {
        guard schemaVersion == 1, permissions.profile == "owner_device",
              ["ask", "reads"].contains(permissions.effectiveLevel), permissions.scopes.contains("once"),
              permissions.scopes.allSatisfy({ ["once", "turn"].contains($0) }),
              permissions.taintRevokesPreauthorization, history.bounded,
              permissions.categories.count <= 16, Set(permissions.categories.map(\.id)).count == permissions.categories.count,
              history.entries.count <= 100, Set(history.entries.map(\.id)).count == history.entries.count else { throw MobileError.unavailable }
    }
}

/// 审批文案来自 design/copy.json（VCCopy），和 Desktop 的 lib/approval.ts 是同一份。
public enum ApprovalLabels {
    public static func category(_ kind: String?) -> String { VCCopy.ApprovalCategory.label(kind) }
    public static func risk(_ risk: String?) -> String { VCCopy.ApprovalRisk.label(risk) }
    public static func source(_ source: String?) -> String { VCCopy.ApprovalSource.label(source) }
    public static func scope(_ scope: String?) -> String { VCCopy.ApprovalScope.label(scope) }
}
