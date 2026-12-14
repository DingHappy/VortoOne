import MobileCore
import SwiftUI

/// 管理员在手机上只读的两页（ADR-039 第 4 步）：用量与团队审计。
/// 数据只存在页面自己的状态里；看不看得到由服务端按权限项判断，这里只如实显示结果。

struct UsageReadView: View {
    @ObservedObject var store: WorkspaceStore
    @State private var usage: V2UsagePeople?
    @State private var failure: String?

    var body: some View {
        List {
            if let failure {
                Text(failure).foregroundStyle(Palette.inkMuted)
            } else if let usage {
                Section {
                    HStack {
                        Text("本月合计")
                        Spacer()
                        Text(Self.money(usage.totalUsd)).monospacedDigit().fontWeight(.semibold)
                    }
                } footer: {
                    Text("\(usage.month) · 只算填了价格的按量付费；改上限请到电脑上")
                }
                Section("每个人") {
                    if usage.people.isEmpty {
                        Text("这个月还没有用量").foregroundStyle(Palette.inkMuted)
                    }
                    ForEach(usage.people) { person in
                        HStack(spacing: 8) {
                            Text(person.name?.isEmpty == false ? person.name! : "成员")
                            if person.owner {
                                SectionTagPill(text: "所有者", tint: Palette.accent)
                            }
                            Spacer()
                            VStack(alignment: .trailing, spacing: 2) {
                                Text(Self.money(person.costUsd)).monospacedDigit()
                                Text("\(person.runs) 件事").font(.system(size: 12)).foregroundStyle(Palette.inkMuted)
                            }
                        }
                    }
                }
            } else {
                ProgressView()
            }
        }
        .navigationTitle("用量")
        .navigationBarTitleDisplayMode(.inline)
        .task { await load() }
        .refreshable { await load() }
    }

    private func load() async {
        do {
            usage = try await store.loadUsagePeople()
            failure = nil
        } catch {
            failure = "读不到用量：\(error.localizedDescription)"
        }
    }

    static func money(_ value: Double) -> String {
        String(format: "$%.2f", value)
    }
}

struct TeamAuditReadView: View {
    @ObservedObject var store: WorkspaceStore
    @State private var rows: [V2AuditRow] = []
    @State private var next: String?
    @State private var loaded = false
    @State private var failure: String?

    var body: some View {
        List {
            if let failure {
                Text(failure).foregroundStyle(Palette.inkMuted)
            } else if !loaded {
                ProgressView()
            } else if rows.isEmpty {
                Text("还没有管理操作").foregroundStyle(Palette.inkMuted)
            } else {
                Section {
                    ForEach(rows) { row in
                        VStack(alignment: .leading, spacing: 3) {
                            Text("\(row.actor.name ?? Self.actorFallback(row.actor.type)) · \(row.action)")
                                .font(.system(size: 14, weight: .semibold))
                            Text(Self.subtitle(row))
                                .font(.system(size: 12))
                                .foregroundStyle(Palette.inkMuted)
                        }
                    }
                    if let next {
                        Button("加载更早的") {
                            Task { await load(before: next) }
                        }
                    }
                } footer: {
                    Text("手机上只显示管理操作；工具调用与确认记录请到电脑上看")
                }
            }
        }
        .navigationTitle("团队审计")
        .navigationBarTitleDisplayMode(.inline)
        .task { await load(before: nil) }
        .refreshable { await load(before: nil) }
    }

    private func load(before: String?) async {
        do {
            let page = try await store.loadTeamAudit(before: before)
            rows = before == nil ? page.rows : rows + page.rows
            next = page.next
            failure = nil
        } catch {
            failure = "读不到审计记录：\(error.localizedDescription)"
        }
        loaded = true
    }

    static func actorFallback(_ type: String) -> String {
        type == "agent" ? "agent" : type == "system" ? "系统" : "成员"
    }

    static func subtitle(_ row: V2AuditRow) -> String {
        var parts = [String(row.at.prefix(16)).replacingOccurrences(of: "T", with: " ")]
        if let target = row.target, let id = target.id, !id.isEmpty {
            parts.append("\(target.type) \(id)")
        }
        if let outcome = row.outcome, !outcome.isEmpty {
            parts.append(outcome)
        }
        return parts.joined(separator: " · ")
    }
}
