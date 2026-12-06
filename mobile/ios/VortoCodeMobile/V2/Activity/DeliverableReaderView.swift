import MobileCore
import SwiftUI
import UIKit
import WebKit

/// 原生交付物 / 团队知识 / Mission 阅读器（零「请回电脑查看」断层）。
struct DeliverableReaderView: View {
    @ObservedObject var store: WorkspaceStore
    let request: V2DocumentRequest

    @Environment(\.dismiss) private var dismiss
    @State private var detail: V2DocumentDetail?
    @State private var imagePreview: UIImage?
    @State private var isLoading: Bool = true
    @State private var errorMessage: String?
    @State private var copied: Bool = false

    private var kindBadgeText: String {
        switch request.kind {
        case .wiki: return "团队知识"
        case .mission: return "Mission 任务"
        case .artifact:
            switch detail?.artifactKind?.lowercased() {
            case "table": return "结构化表格"
            case "html": return "交互报告"
            case "file": return detail?.imagePreviewable == true ? "图片附件" : "文件交付物"
            default: return "文档交付物"
            }
        }
    }

    private var kindTint: Color {
        switch request.kind {
        case .wiki: return Palette.okText
        case .mission: return Palette.warnText
        case .artifact: return Palette.accent
        }
    }

    private var shareText: String {
        if let md = detail?.markdown, !md.isEmpty {
            return "\(detail?.title ?? request.titleHint)\n\n\(md)"
        }
        return detail?.title ?? request.titleHint
    }

    var body: some View {
        NavigationStack {
            Group {
                if isLoading {
                    VStack(spacing: 12) {
                        ProgressView()
                            .tint(Palette.accent)
                        Text("正在加载内容…")
                            .font(.system(size: 14))
                            .foregroundStyle(Palette.inkMuted)
                    }
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                    .background(Palette.bg)
                } else if let errorMessage {
                    VStack(spacing: 14) {
                        Image(systemName: "doc.text.magnifyingglass")
                            .font(.system(size: 36, weight: .light))
                            .foregroundStyle(Palette.inkMuted.opacity(0.7))
                        Text("暂时无法读取该内容")
                            .font(.system(size: 16, weight: .semibold))
                            .foregroundStyle(Palette.ink)
                        Text(errorMessage)
                            .font(.system(size: 13))
                            .foregroundStyle(Palette.inkMuted)
                            .multilineTextAlignment(.center)
                            .padding(.horizontal, 28)
                        Button("重试") {
                            Task { await load() }
                        }
                        .buttonStyle(VCSecondaryButtonStyle())
                    }
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                    .background(Palette.bg)
                } else if let detail {
                    ScrollView {
                        VStack(alignment: .leading, spacing: 16) {
                            headerCard(detail)

                            if let imagePreview {
                                VortoEditorialCard(padding: 10) {
                                    Image(uiImage: imagePreview)
                                        .resizable()
                                        .scaledToFit()
                                        .frame(maxWidth: .infinity)
                                        .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
                                }
                            }

                            if let columns = detail.tableColumns, !columns.isEmpty,
                               let rows = detail.tableRows {
                                structuredTableView(columns: columns, rows: rows)
                            } else if let md = detail.markdown, !md.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                                VortoEditorialCard(padding: 16) {
                                    MarkdownMessageView(text: md)
                                }
                            } else if let html = detail.html, !html.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                                VortoEditorialCard(padding: 0) {
                                    SandboxedHTMLReader(html: html)
                                        .frame(minHeight: 440)
                                        .clipShape(RoundedRectangle(cornerRadius: 17, style: .continuous))
                                }
                            } else if imagePreview == nil {
                                VortoEditorialCard {
                                    VStack(alignment: .leading, spacing: 8) {
                                        Label("二进制文件预览", systemImage: "doc.fill")
                                            .font(.system(size: 15, weight: .semibold))
                                            .foregroundStyle(Palette.ink)
                                        Text("该文件（\(detail.mimeType ?? "application/octet-stream")）已保存在工作空间 Drive，与电脑端实时同步。")
                                            .font(.system(size: 13))
                                            .foregroundStyle(Palette.inkMuted)
                                    }
                                }
                            }
                        }
                        .padding(16)
                        .padding(.bottom, 24)
                    }
                    .background(Palette.bg.ignoresSafeArea())
                }
            }
            .navigationTitle(detail?.title ?? (request.titleHint.isEmpty ? "内容预览" : request.titleHint))
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("关闭") { dismiss() }
                }
                if detail != nil {
                    ToolbarItemGroup(placement: .topBarTrailing) {
                        if let md = detail?.markdown, !md.isEmpty {
                            Button {
                                UIPasteboard.general.string = md
                                copied = true
                                Haptics.success()
                                DispatchQueue.main.asyncAfter(deadline: .now() + 1.8) {
                                    copied = false
                                }
                            } label: {
                                Image(systemName: copied ? "checkmark" : "doc.on.doc")
                                    .font(.system(size: 15, weight: .medium))
                            }
                            .accessibilityLabel("复制正文")
                        }
                        ShareLink(item: shareText) {
                            Image(systemName: "square.and.arrow.up")
                                .font(.system(size: 15, weight: .medium))
                        }
                    }
                }
            }
            .task(id: request) {
                await load()
            }
        }
    }

    private func headerCard(_ doc: V2DocumentDetail) -> some View {
        VortoEditorialCard(padding: 16) {
            VStack(alignment: .leading, spacing: 8) {
                HStack(spacing: 8) {
                    SectionTagPill(text: kindBadgeText, tint: kindTint)
                    if let sub = doc.subtitle, !sub.isEmpty, sub != doc.title, sub != kindBadgeText {
                        Text(sub)
                            .font(.system(size: 12))
                            .foregroundStyle(Palette.inkMuted)
                            .lineLimit(1)
                    }
                    Spacer()
                }
                Text(doc.title)
                    .font(.system(size: 20, weight: .bold))
                    .foregroundStyle(Palette.ink)
                    .fixedSize(horizontal: false, vertical: true)

                HStack(spacing: 10) {
                    if let author = doc.authorName, !author.isEmpty {
                        Label(author, systemImage: "person.circle")
                            .font(.system(size: 12))
                            .foregroundStyle(Palette.inkMuted)
                    }
                    if let updated = doc.updatedAt, let dt = V2DateParser.parse(updated) {
                        Label("更新于 \(CompactDateFormat.noticeTime(dt))", systemImage: "clock")
                            .font(.system(size: 12))
                            .foregroundStyle(Palette.inkMuted)
                    }
                    if let size = doc.size, size > 0 {
                        Text(V2AttachmentRef(id: doc.id, name: doc.title, size: size).formattedSize)
                            .font(.system(size: 12))
                            .foregroundStyle(Palette.inkMuted)
                    }
                }
            }
        }
    }

    private func structuredTableView(columns: [String], rows: [[String]]) -> some View {
        VortoEditorialCard(padding: 12) {
            ScrollView(.horizontal, showsIndicators: true) {
                VStack(alignment: .leading, spacing: 0) {
                    HStack(spacing: 0) {
                        ForEach(Array(columns.enumerated()), id: \.offset) { _, col in
                            Text(col)
                                .font(.system(size: 12, weight: .bold))
                                .foregroundStyle(Palette.ink)
                                .frame(minWidth: 110, alignment: .leading)
                                .padding(.horizontal, 10)
                                .padding(.vertical, 8)
                        }
                    }
                    .background(Palette.surfaceMuted)
                    Divider()
                    ForEach(Array(rows.prefix(100).enumerated()), id: \.offset) { rIdx, row in
                        HStack(spacing: 0) {
                            ForEach(Array(columns.indices), id: \.self) { cIdx in
                                let cell = cIdx < row.count ? row[cIdx] : ""
                                Text(cell)
                                    .font(.system(size: 13))
                                    .foregroundStyle(Palette.ink)
                                    .frame(minWidth: 110, alignment: .leading)
                                    .padding(.horizontal, 10)
                                    .padding(.vertical, 8)
                            }
                        }
                        if rIdx < min(rows.count, 100) - 1 {
                            Divider()
                        }
                    }
                }
            }
        }
    }

    private func load() async {
        isLoading = true
        errorMessage = nil
        imagePreview = nil
        defer { isLoading = false }

        do {
            let loaded = try await store.loadDocument(kind: request.kind, id: request.id)
            detail = loaded
            if loaded.imagePreviewable == true {
                if let raw = try? await store.loadDocumentFileData(id: loaded.id),
                   let uiImage = UIImage(data: raw) {
                    imagePreview = uiImage
                }
            }
        } catch {
            errorMessage = error.localizedDescription
        }
    }
}

/// 沙箱只读 HTML 渲染器：禁用脚本执行并禁止外链导航，仅用于本地只读 HTML 制品展示。
private struct SandboxedHTMLReader: UIViewRepresentable {
    let html: String

    func makeCoordinator() -> Coordinator { Coordinator() }

    func makeUIView(context: Context) -> WKWebView {
        let config = WKWebViewConfiguration()
        let prefs = WKWebpagePreferences()
        prefs.allowsContentJavaScript = false
        config.defaultWebpagePreferences = prefs
        let web = WKWebView(frame: .zero, configuration: config)
        web.isOpaque = false
        web.backgroundColor = .clear
        web.navigationDelegate = context.coordinator
        return web
    }

    func updateUIView(_ uiView: WKWebView, context: Context) {
        let wrapped = """
        <!doctype html>
        <html><head>
        <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=2.0">
        <style>
        body { font-family: -apple-system, BlinkMacSystemFont, sans-serif; padding: 16px; margin: 0; line-height: 1.55; color: #151514; background: #ffffff; }
        @media (prefers-color-scheme: dark) { body { color: #efefec; background: #1c1c1b; } }
        img, table, pre { max-width: 100%; overflow-x: auto; }
        </style>
        </head><body>\(html)</body></html>
        """
        uiView.loadHTMLString(wrapped, baseURL: nil)
    }

    final class Coordinator: NSObject, WKNavigationDelegate {
        func webView(
            _ webView: WKWebView,
            decidePolicyFor navigationAction: WKNavigationAction,
            decisionHandler: @escaping (WKNavigationActionPolicy) -> Void
        ) {
            if navigationAction.navigationType == .other {
                decisionHandler(.allow)
            } else {
                decisionHandler(.cancel)
            }
        }
    }
}
