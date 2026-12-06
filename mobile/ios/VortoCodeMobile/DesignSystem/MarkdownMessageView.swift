import SwiftUI
import UIKit
import MobileCore

/// 轻量原生 Markdown 消息渲染器：支持标题、列表、引用、行内代码/加粗/链接、以及带一键复制按钮的代码块。
struct MarkdownMessageView: View {
    let text: String
    var textColor: Color = Palette.text

    private enum Block: Identifiable {
        case heading(id: Int, level: Int, text: String)
        case paragraph(id: Int, text: String)
        case bullet(id: Int, marker: String, text: String)
        case quote(id: Int, text: String)
        case code(id: Int, language: String, code: String)
        case divider(id: Int)

        var id: Int {
            switch self {
            case .heading(let id, _, _),
                 .paragraph(let id, _),
                 .bullet(let id, _, _),
                 .quote(let id, _),
                 .code(let id, _, _),
                 .divider(let id):
                return id
            }
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: VCSpace.space2) {
            ForEach(parseBlocks(text)) { block in
                switch block {
                case .heading(_, let level, let content):
                    inlineText(content)
                        .font(level == 1 ? .title3.weight(.bold) : level == 2 ? .headline : .subheadline.weight(.semibold))
                        .foregroundStyle(textColor)
                        .padding(.top, level == 1 ? 4 : 2)
                case .paragraph(_, let content):
                    inlineText(content)
                        .font(.body)
                        .foregroundStyle(textColor)
                        .lineSpacing(3)
                case .bullet(_, let marker, let content):
                    HStack(alignment: .firstTextBaseline, spacing: VCSpace.space2) {
                        Text(marker)
                            .font(.subheadline.weight(.semibold))
                            .foregroundStyle(Palette.muted)
                            .frame(minWidth: 14, alignment: .trailing)
                        inlineText(content)
                            .font(.body)
                            .foregroundStyle(textColor)
                            .lineSpacing(3)
                    }
                case .quote(_, let content):
                    HStack(alignment: .top, spacing: VCSpace.space2 + 2) {
                        RoundedRectangle(cornerRadius: 2)
                            .fill(Palette.accent.opacity(0.65))
                            .frame(width: 3)
                        inlineText(content)
                            .font(.subheadline)
                            .foregroundStyle(Palette.secondary)
                            .lineSpacing(3)
                    }
                    .padding(.vertical, 2)
                case .code(_, let language, let code):
                    CodeBlockCard(language: language, code: code)
                case .divider:
                    Divider().overlay(Palette.divider).padding(.vertical, 4)
                }
            }
        }
        .textSelection(.enabled)
        .tint(Palette.accent)
    }

    private func inlineText(_ raw: String) -> Text {
        let options = AttributedString.MarkdownParsingOptions(
            interpretedSyntax: .inlineOnlyPreservingWhitespace,
            failurePolicy: .returnPartiallyParsedIfPossible
        )
        if let parsed = try? AttributedString(markdown: raw, options: options) {
            return Text(parsed)
        }
        return Text(raw)
    }

    private func parseBlocks(_ source: String) -> [Block] {
        let lines = source.split(omittingEmptySubsequences: false, whereSeparator: \.isNewline).map(String.init)
        var blocks: [Block] = []
        var paragraph: [String] = []
        var inCode = false
        var codeLang = ""
        var codeLines: [String] = []
        var nextId = 0

        func flushParagraph() {
            let joined = paragraph.joined(separator: "\n").trimmingCharacters(in: .whitespacesAndNewlines)
            if !joined.isEmpty {
                blocks.append(.paragraph(id: nextId, text: joined))
                nextId += 1
            }
            paragraph.removeAll(keepingCapacity: true)
        }

        for line in lines {
            let trimmed = line.trimmingCharacters(in: .whitespaces)
            if trimmed.hasPrefix("```") {
                if inCode {
                    blocks.append(.code(id: nextId, language: codeLang, code: codeLines.joined(separator: "\n")))
                    nextId += 1
                    inCode = false
                    codeLang = ""
                    codeLines.removeAll(keepingCapacity: true)
                } else {
                    flushParagraph()
                    inCode = true
                    codeLang = String(trimmed.dropFirst(3)).trimmingCharacters(in: .whitespaces)
                }
                continue
            }
            if inCode {
                codeLines.append(line)
                continue
            }
            if trimmed.isEmpty {
                flushParagraph()
                continue
            }
            if trimmed == "---" || trimmed == "***" || trimmed == "___" {
                flushParagraph()
                blocks.append(.divider(id: nextId))
                nextId += 1
                continue
            }
            if let heading = parseHeading(trimmed) {
                flushParagraph()
                blocks.append(.heading(id: nextId, level: heading.0, text: heading.1))
                nextId += 1
                continue
            }
            if trimmed.hasPrefix("> ") || trimmed == ">" {
                flushParagraph()
                let quoteBody = trimmed.hasPrefix("> ") ? String(trimmed.dropFirst(2)) : ""
                blocks.append(.quote(id: nextId, text: quoteBody))
                nextId += 1
                continue
            }
            if let bullet = parseBullet(trimmed) {
                flushParagraph()
                blocks.append(.bullet(id: nextId, marker: bullet.0, text: bullet.1))
                nextId += 1
                continue
            }
            paragraph.append(line)
        }

        if inCode {
            blocks.append(.code(id: nextId, language: codeLang, code: codeLines.joined(separator: "\n")))
        } else {
            flushParagraph()
        }
        return blocks
    }

    private func parseHeading(_ line: String) -> (Int, String)? {
        for level in (1...3).reversed() {
            let prefix = String(repeating: "#", count: level) + " "
            if line.hasPrefix(prefix) {
                return (level, String(line.dropFirst(prefix.count)))
            }
        }
        return nil
    }

    private func parseBullet(_ line: String) -> (String, String)? {
        for prefix in ["- ", "* ", "• "] {
            if line.hasPrefix(prefix) {
                return ("•", String(line.dropFirst(prefix.count)))
            }
        }
        if let range = line.range(of: #"^[0-9]{1,2}\.\s+"#, options: .regularExpression) {
            let marker = String(line[range]).trimmingCharacters(in: .whitespaces)
            return (marker, String(line[range.upperBound...]))
        }
        return nil
    }
}

private struct CodeBlockCard: View {
    let language: String
    let code: String
    @State private var copied = false

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack {
                Text(language.isEmpty ? "代码" : language.lowercased())
                    .font(.caption2.monospaced().weight(.medium))
                    .foregroundStyle(Palette.muted)
                Spacer()
                Button {
                    UIPasteboard.general.string = code
                    VCHaptics.tap()
                    copied = true
                    Task {
                        try? await Task.sleep(for: .seconds(1.6))
                        copied = false
                    }
                } label: {
                    HStack(spacing: 4) {
                        Image(systemName: copied ? "checkmark" : "doc.on.doc")
                        Text(copied ? "已复制" : "复制")
                    }
                    .font(.caption2.weight(.medium))
                    .foregroundStyle(copied ? Palette.doneText : Palette.muted)
                    .padding(.horizontal, 8)
                    .padding(.vertical, 4)
                    .background(Palette.surface, in: Capsule())
                }
                .buttonStyle(.plain)
            }
            .padding(.horizontal, VCSpace.space3)
            .padding(.vertical, VCSpace.space2)
            .background(Palette.fill)

            ScrollView(.horizontal, showsIndicators: false) {
                Text(code)
                    .font(.system(.footnote, design: .monospaced))
                    .foregroundStyle(Palette.text)
                    .textSelection(.enabled)
                    .padding(VCSpace.space3)
            }
        }
        .background(Palette.sunken, in: RoundedRectangle(cornerRadius: VCRadius.control, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: VCRadius.control, style: .continuous)
                .strokeBorder(Palette.border, lineWidth: 1)
        )
        .clipShape(RoundedRectangle(cornerRadius: VCRadius.control, style: .continuous))
    }
}
