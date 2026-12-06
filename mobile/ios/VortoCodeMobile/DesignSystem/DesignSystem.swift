import SwiftUI
import UIKit
import MobileCore

// MARK: - 颜色令牌（与 Desktop 0.3.x tokens.css 对齐，来源：design/tokens.json → VCColor）

enum Palette {
    static let bg = VCColor.bg.color
    static let sidebar = VCColor.sidebar.color
    static let surface = VCColor.surface.color
    static let surfaceElevated = VCColor.surfaceElevated.color
    static let sunken = VCColor.sunken.color
    static let selected = VCColor.selected.color
    static let fill = VCColor.fill.color
    static let hover = VCColor.hover.color
    static let border = VCColor.border.color
    static let borderStrong = VCColor.borderStrong.color
    static let divider = VCColor.divider.color
    static let backdrop = VCColor.backdrop.color

    static let text = VCColor.text.color
    static let secondary = VCColor.textSecondary.color
    static let muted = VCColor.muted.color
    static let faint = VCColor.faint.color

    static let ink = VCColor.ink.color
    static let onInk = VCColor.onInk.color
    static let islandBg = VCColor.islandBg.color
    static let islandText = VCColor.islandText.color

    static let accent = VCColor.accent.color
    static let accentSoft = VCColor.accentSoft.color
    static let onAccent = VCColor.onAccent.color

    static let slimeCoral = VCColor.slimeCoral.color
    static let slimeShadow = VCColor.slimeShadow.color
    static let slimeEye = VCColor.slimeEye.color
    static let skyTop = VCColor.skyTop.color
    static let skyBottom = VCColor.skyBottom.color

    static let waitText = VCColor.waitText.color
    static let waitBg = VCColor.waitBg.color
    static let waitDot = VCColor.waitDot.color
    static let dangerText = VCColor.dangerText.color
    static let dangerBg = VCColor.dangerBg.color
    static let dangerBorder = VCColor.dangerBorder.color
    static let doneText = VCColor.doneText.color
    static let doneBg = VCColor.doneBg.color
    static let infoText = VCColor.infoText.color
    static let unknownText = VCColor.unknownText.color
    static let unknownBg = VCColor.unknownBg.color

    // Semantic aliases used across iOS 2.0 views
    static let inkMuted = VCColor.muted.color
    static let line = VCColor.border.color
    static let surfaceMuted = VCColor.sunken.color
    static let okText = VCColor.doneText.color
    static let warnText = VCColor.waitText.color
    static let warnBg = VCColor.waitBg.color

    static func tone(_ tone: AssistantStatusLine.Tone) -> Color {
        switch tone {
        case .waiting: return waitText
        case .running: return accent
        case .problem: return dangerText
        case .quiet: return muted
        }
    }
}

// MARK: - 触感反馈

typealias Haptics = VCHaptics

@MainActor
enum VCHaptics {
    static func tap() {
        UIImpactFeedbackGenerator(style: .light).impactOccurred()
    }

    static func confirm() {
        UINotificationFeedbackGenerator().notificationOccurred(.success)
    }

    static func warning() {
        UINotificationFeedbackGenerator().notificationOccurred(.warning)
    }

    static func light() { tap() }
    static func success() { confirm() }
    static func error() {
        UINotificationFeedbackGenerator().notificationOccurred(.error)
    }
}

// MARK: - Desktop 0.3.x 标志性切角（--radius-agent: 30% 30% 30% 9%）

struct AgentCutShape: InsettableShape {
    var cornerRatio: CGFloat = 0.30
    var cutRatio: CGFloat = 0.09
    var insetAmount: CGFloat = 0

    func inset(by amount: CGFloat) -> AgentCutShape {
        var copy = self
        copy.insetAmount += amount
        return copy
    }

    func path(in rect: CGRect) -> Path {
        let insetRect = rect.insetBy(dx: insetAmount, dy: insetAmount)
        let side = min(insetRect.width, insetRect.height)
        let normal = max(0, side * cornerRatio)
        let cut = max(0, side * cutRatio)
        let radii = RectangleCornerRadii(
            topLeading: normal,
            bottomLeading: cut,
            bottomTrailing: normal,
            topTrailing: normal
        )
        return UnevenRoundedRectangle(cornerRadii: radii, style: .continuous).path(in: insetRect)
    }
}

// MARK: - 官方 VortoOne 像素风品牌字标（来源：design/vortoone-wordmark.svg）

struct VortoOneWordmark: View {
    var height: CGFloat = 28

    var body: some View {
        Image("VortoOneWordmark")
            .resizable()
            .interpolation(.none)
            .scaledToFit()
            .frame(height: height)
            .accessibilityLabel("VortoOne")
    }
}

// MARK: - 活体体素 Slime 头像（与 Desktop 0.3.x engine.js / slime-material.js 完全一致）

enum SlimeColor: String, CaseIterable, Sendable {
    case sky
    case violet
    case teal
    case indigo
    case amber
    case rose
    case green
    case graphite

    var assetName: String {
        "SlimeBody_\(rawValue)"
    }

    /// 对应 Desktop 0.3.x 浅色与深色头像卡片的柔和氛围底色
    func tileGradient(dark: Bool) -> [Color] {
        if dark {
            switch self {
            case .sky: return [Color(red: 0.20, green: 0.14, blue: 0.15), Color(red: 0.14, green: 0.11, blue: 0.13)]
            case .violet: return [Color(red: 0.17, green: 0.15, blue: 0.24), Color(red: 0.12, green: 0.11, blue: 0.18)]
            case .teal: return [Color(red: 0.12, green: 0.19, blue: 0.18), Color(red: 0.09, green: 0.14, blue: 0.14)]
            case .indigo: return [Color(red: 0.14, green: 0.16, blue: 0.25), Color(red: 0.10, green: 0.12, blue: 0.19)]
            case .amber: return [Color(red: 0.21, green: 0.18, blue: 0.12), Color(red: 0.15, green: 0.13, blue: 0.09)]
            case .rose: return [Color(red: 0.21, green: 0.14, blue: 0.17), Color(red: 0.15, green: 0.11, blue: 0.13)]
            case .green: return [Color(red: 0.12, green: 0.19, blue: 0.15), Color(red: 0.09, green: 0.14, blue: 0.12)]
            case .graphite: return [Color(red: 0.16, green: 0.17, blue: 0.19), Color(red: 0.12, green: 0.13, blue: 0.15)]
            }
        } else {
            switch self {
            case .sky: return [Color(red: 0.99, green: 0.94, blue: 0.92), Color(red: 0.97, green: 0.91, blue: 0.89)]
            case .violet: return [Color(red: 0.95, green: 0.93, blue: 1.00), Color(red: 0.91, green: 0.88, blue: 0.99)]
            case .teal: return [Color(red: 0.91, green: 0.98, blue: 0.95), Color(red: 0.86, green: 0.96, blue: 0.92)]
            case .indigo: return [Color(red: 0.92, green: 0.94, blue: 1.00), Color(red: 0.87, green: 0.90, blue: 0.99)]
            case .amber: return [Color(red: 1.00, green: 0.97, blue: 0.89), Color(red: 0.99, green: 0.93, blue: 0.80)]
            case .rose: return [Color(red: 0.99, green: 0.93, blue: 0.95), Color(red: 0.98, green: 0.88, blue: 0.91)]
            case .green: return [Color(red: 0.92, green: 0.98, blue: 0.94), Color(red: 0.86, green: 0.96, blue: 0.90)]
            case .graphite: return [Color(red: 0.94, green: 0.95, blue: 0.96), Color(red: 0.90, green: 0.91, blue: 0.93)]
            }
        }
    }

    static func forAgent(name: String, isPrivateAssistant: Bool = false) -> SlimeColor {
        if isPrivateAssistant { return .sky }
        let lower = name.lowercased()
        if lower.contains("研") || lower.contains("research") || lower.contains("产品") { return .violet }
        if lower.contains("码") || lower.contains("code") || lower.contains("dev") || lower.contains("工程") { return .teal }
        if lower.contains("设") || lower.contains("design") { return .rose }
        if lower.contains("运") || lower.contains("ops") { return .amber }
        let specialistPalette: [SlimeColor] = [.violet, .teal, .indigo, .amber, .rose, .green]
        let hash = name.unicodeScalars.reduce(0) { ($0 &* 31) &+ Int($1.value) }
        return specialistPalette[abs(hash) % specialistPalette.count]
    }
}

struct SlimeAvatar: View {
    let mood: SlimeMood
    var color: SlimeColor = .sky
    var size: CGFloat = 40
    var framed: Bool = true
    var showPresence: Bool = false

    @Environment(\.colorScheme) private var scheme
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    private static let eyeColor = Color(red: 0x20 / 255.0, green: 0x24 / 255.0, blue: 0x24 / 255.0)

    var body: some View {
        Group {
            if reduceMotion {
                frameContent(phase: 0)
            } else {
                TimelineView(.periodic(from: .now, by: mood == .thinking || mood == .writing ? 0.16 : 0.45)) { context in
                    frameContent(phase: context.date.timeIntervalSinceReferenceDate)
                }
            }
        }
        .frame(width: size, height: size)
        .accessibilityHidden(true)
    }

    private func frameContent(phase: TimeInterval) -> some View {
        let pad = framed ? size * 0.10 : 0
        let spriteSize = size - pad * 2
        let bounce: CGFloat = {
            guard !reduceMotion else { return 0 }
            switch mood {
            case .writing: return CGFloat(sin(phase * 6.5)) * spriteSize * 0.022
            case .thinking: return CGFloat(sin(phase * 3.2)) * spriteSize * 0.016
            case .idle, .waiting: return CGFloat(sin(phase * 1.6)) * spriteSize * 0.010
            case .offline: return 0
            }
        }()

        let tileShape = RoundedRectangle(cornerRadius: size * 0.30, style: .continuous)

        return ZStack {
            if framed {
                LinearGradient(
                    colors: color.tileGradient(dark: scheme == .dark),
                    startPoint: .top,
                    endPoint: .bottom
                )
            }

            ZStack {
                Image(color.assetName)
                    .resizable()
                    .interpolation(.none)
                    .scaledToFit()
                    .opacity(mood == .offline ? 0.48 : 1.0)

                // 与 engine.js 完全对齐的眼睛与标志性两像素斜角微笑
                Canvas { ctx, canvasSize in
                    let s = min(canvasSize.width, canvasSize.height)
                    let lookX: CGFloat = {
                        guard !reduceMotion else { return 0 }
                        if mood == .thinking { return CGFloat(sin(phase * 3.0)) * 0.035 }
                        return 0
                    }()
                    let lookY: CGFloat = mood == .waiting ? -0.04 : 0
                    let isBlinking: Bool = {
                        guard !reduceMotion, mood == .idle else { return false }
                        let mod = phase.truncatingRemainder(dividingBy: 4.8)
                        return mod > 4.58
                    }()

                    let eyeXs: [CGFloat] = [0.34, 0.64]
                    if mood == .offline || isBlinking {
                        let w = s * 0.085
                        let h = max(1.2, s * 0.026)
                        let y = (0.62 + lookY) * s - h * 0.5
                        for cx in eyeXs {
                            let x = (cx + lookX) * s - w * 0.5
                            ctx.fill(Path(roundedRect: CGRect(x: x, y: y, width: w, height: h), cornerRadius: h * 0.5), with: .color(Self.eyeColor))
                        }
                    } else if mood == .writing {
                        let w = s * 0.10
                        let h = max(1.5, s * 0.035)
                        let y = (0.63 + lookY) * s - h * 0.5
                        for cx in eyeXs {
                            let x = (cx + lookX) * s - w * 0.5
                            ctx.fill(Path(roundedRect: CGRect(x: x, y: y, width: w, height: h), cornerRadius: h * 0.5), with: .color(Self.eyeColor))
                        }
                    } else {
                        let w = max(1.6, s * 0.058)
                        let h = max(3.0, s * 0.132)
                        let y = (0.62 + lookY) * s - h * 0.5
                        for cx in eyeXs {
                            let x = (cx + lookX) * s - w * 0.5
                            ctx.fill(Path(roundedRect: CGRect(x: x, y: y, width: w, height: h), cornerRadius: w * 0.5), with: .color(Self.eyeColor))
                        }
                    }

                    // 两像素斜角微笑（engine.js 第 601–602 行）
                    if s >= 20 {
                        let m = max(1.0, s * 0.030)
                        ctx.fill(Path(CGRect(x: (0.47 + lookX) * s, y: (0.72 + lookY) * s, width: m, height: m)), with: .color(Self.eyeColor))
                        ctx.fill(Path(CGRect(x: (0.50 + lookX) * s, y: (0.69 + lookY) * s, width: m, height: m)), with: .color(Self.eyeColor))
                    }
                }
            }
            .frame(width: spriteSize, height: spriteSize)
            .offset(y: bounce)
        }
        .clipShape(tileShape)
        .overlay {
            if framed {
                tileShape
                    .strokeBorder(
                        mood == .waiting ? Palette.waitDot.opacity(0.60)
                            : (mood == .thinking || mood == .writing) ? Palette.accent.opacity(0.55)
                            : Palette.border.opacity(scheme == .dark ? 0.9 : 0.75),
                        lineWidth: (mood == .waiting || mood == .thinking || mood == .writing) ? 1.4 : 0.75
                    )
            }
        }
        .overlay(alignment: .bottomTrailing) {
            if showPresence && size >= 32 {
                presenceBadge
            }
        }
    }

    @ViewBuilder
    private var presenceBadge: some View {
        let dotSize = max(9, size * 0.23)
        switch mood {
        case .waiting:
            Circle()
                .fill(Palette.waitDot)
                .frame(width: dotSize, height: dotSize)
                .overlay(Circle().stroke(Palette.bg, lineWidth: 1.8))
                .offset(x: 2, y: 2)
        case .thinking, .writing:
            Circle()
                .fill(Palette.accent)
                .frame(width: dotSize, height: dotSize)
                .overlay(Circle().stroke(Palette.bg, lineWidth: 1.8))
                .offset(x: 2, y: 2)
        case .idle:
            Circle()
                .fill(Palette.doneText)
                .frame(width: dotSize, height: dotSize)
                .overlay(Circle().stroke(Palette.bg, lineWidth: 1.8))
                .offset(x: 2, y: 2)
        case .offline:
            EmptyView()
        }
    }
}

// MARK: - 像素天空背景（欢迎页 Hero / 审批卡顶部氛围）

struct PixelSkyBackdrop: View {
    var body: some View {
        ZStack {
            LinearGradient(
                colors: [Palette.skyTop, Palette.skyBottom],
                startPoint: .top,
                endPoint: .bottom
            )
            Canvas { ctx, size in
                let step: CGFloat = 16
                let cols = Int(size.width / step)
                let rows = Int(size.height / step)
                for r in 0..<rows {
                    let fade = max(0, 1.0 - Double(r) / Double(max(1, rows)))
                    for c in 0..<cols where (r * 7 + c * 13) % 11 == 0 {
                        let rect = CGRect(x: CGFloat(c) * step + 4, y: CGFloat(r) * step + 4, width: 3, height: 3)
                        ctx.fill(Path(rect), with: .color(Palette.accent.opacity(0.09 * fade)))
                    }
                }
            }
        }
    }
}

// MARK: - 通用卡片与按钮样式（Desktop 0.3.x 同心圆角与层级）

extension View {
    func vcCard(padding: Double = VCSpace.space4, cornerRadius: Double = VCRadius.card) -> some View {
        self.padding(padding)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(Palette.surface, in: RoundedRectangle(cornerRadius: cornerRadius, style: .continuous))
            .overlay(
                RoundedRectangle(cornerRadius: cornerRadius, style: .continuous)
                    .strokeBorder(Palette.border, lineWidth: 1)
            )
            .shadow(color: Color.black.opacity(0.03), radius: 6, y: 2)
    }

    func vcApprovalCard(padding: Double = VCSpace.space4) -> some View {
        self.padding(padding)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(Palette.surface, in: UnevenRoundedRectangle(
                cornerRadii: .init(topLeading: VCRadius.card, bottomLeading: VCRadius.xs + 2,
                                   bottomTrailing: VCRadius.card, topTrailing: VCRadius.card),
                style: .continuous
            ))
            .overlay(
                UnevenRoundedRectangle(
                    cornerRadii: .init(topLeading: VCRadius.card, bottomLeading: VCRadius.xs + 2,
                                       bottomTrailing: VCRadius.card, topTrailing: VCRadius.card),
                    style: .continuous
                )
                .strokeBorder(Palette.borderStrong, lineWidth: 1)
            )
            .shadow(color: Color.black.opacity(0.04), radius: 8, y: 3)
    }
}

struct VCPrimaryButtonStyle: ButtonStyle {
    var fullWidth: Bool = false
    @Environment(\.isEnabled) private var enabled

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(.subheadline.weight(.semibold))
            .padding(.horizontal, VCSpace.space4)
            .frame(maxWidth: fullWidth ? .infinity : nil, minHeight: 44)
            .foregroundStyle(Palette.onInk)
            .background(
                Palette.ink.opacity(configuration.isPressed ? 0.82 : 1),
                in: RoundedRectangle(cornerRadius: VCRadius.control, style: .continuous)
            )
            .scaleEffect(configuration.isPressed ? 0.98 : 1)
            .animation(.snappy(duration: 0.14), value: configuration.isPressed)
            .opacity(enabled ? 1 : 0.4)
    }
}

struct VCAccentButtonStyle: ButtonStyle {
    var fullWidth: Bool = false
    @Environment(\.isEnabled) private var enabled

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(.subheadline.weight(.semibold))
            .padding(.horizontal, VCSpace.space4)
            .frame(maxWidth: fullWidth ? .infinity : nil, minHeight: 44)
            .foregroundStyle(Palette.onAccent)
            .background(
                Palette.accent.opacity(configuration.isPressed ? 0.84 : 1),
                in: RoundedRectangle(cornerRadius: VCRadius.control, style: .continuous)
            )
            .scaleEffect(configuration.isPressed ? 0.98 : 1)
            .animation(.snappy(duration: 0.14), value: configuration.isPressed)
            .opacity(enabled ? 1 : 0.4)
    }
}

struct VCSecondaryButtonStyle: ButtonStyle {
    var danger = false
    var fullWidth = false
    @Environment(\.isEnabled) private var enabled

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(.subheadline.weight(.medium))
            .padding(.horizontal, VCSpace.space4)
            .frame(maxWidth: fullWidth ? .infinity : nil, minHeight: 44)
            .foregroundStyle(danger ? Palette.dangerText : Palette.text)
            .background(
                configuration.isPressed ? Palette.selected : (danger ? Palette.dangerBg : Palette.fill),
                in: RoundedRectangle(cornerRadius: VCRadius.control, style: .continuous)
            )
            .overlay(
                RoundedRectangle(cornerRadius: VCRadius.control, style: .continuous)
                    .strokeBorder(danger ? Palette.dangerBorder : Palette.border, lineWidth: 1)
            )
            .scaleEffect(configuration.isPressed ? 0.98 : 1)
            .animation(.snappy(duration: 0.14), value: configuration.isPressed)
            .opacity(enabled ? 1 : 0.4)
    }
}

// MARK: - 状态胶囊与灵动待处理条（对标 Desktop NoticeIsland）

struct StatusPill: View {
    enum Kind { case waiting, running, done, unknown, failed, info }
    let text: String
    let kind: Kind
    var symbol: String? = nil

    private var colors: (Color, Color) {
        switch kind {
        case .waiting: return (Palette.waitText, Palette.waitBg)
        case .running: return (Palette.accent, Palette.accentSoft)
        case .done: return (Palette.doneText, Palette.doneBg)
        case .unknown: return (Palette.unknownText, Palette.unknownBg)
        case .failed: return (Palette.dangerText, Palette.dangerBg)
        case .info: return (Palette.infoText, Palette.accentSoft)
        }
    }

    var body: some View {
        HStack(spacing: 4) {
            if let symbol {
                Image(systemName: symbol).font(.caption2.weight(.semibold))
            }
            Text(text).font(.caption.weight(.semibold))
        }
        .foregroundStyle(colors.0)
        .padding(.horizontal, VCSpace.space2 + 2)
        .padding(.vertical, 4)
        .background(colors.1, in: Capsule())
    }
}

/// 灵感来自 Desktop 0.3.x `NoticeIsland`：顶部悬浮墨黑灵动胶囊，第一时间提示待审批或来源缺口。
struct WaitingIslandPill: View {
    let count: Int
    let uncertain: Bool
    let headline: String
    let action: () -> Void

    var body: some View {
        Button {
            VCHaptics.tap()
            action()
        } label: {
            HStack(spacing: VCSpace.space2 + 2) {
                Circle()
                    .fill(count > 0 ? Palette.waitDot : Palette.faint)
                    .frame(width: 8, height: 8)
                Text(headline)
                    .font(.footnote.weight(.semibold))
                    .foregroundStyle(Palette.islandText)
                    .lineLimit(1)
                if count > 0 {
                    Text("\(count)\(uncertain ? "+" : "")")
                        .font(.caption.weight(.bold))
                        .foregroundStyle(Palette.waitText)
                        .padding(.horizontal, 7)
                        .padding(.vertical, 2)
                        .background(Palette.waitBg, in: Capsule())
                }
                Spacer(minLength: 4)
                HStack(spacing: 2) {
                    Text("去处理")
                    Image(systemName: "chevron.right")
                }
                .font(.caption.weight(.semibold))
                .foregroundStyle(Palette.islandText.opacity(0.75))
            }
            .padding(.horizontal, VCSpace.space4)
            .padding(.vertical, 10)
            .background(Palette.islandBg, in: Capsule())
            .shadow(color: Color.black.opacity(0.14), radius: 12, y: 4)
        }
        .buttonStyle(.plain)
        .accessibilityIdentifier("native-waiting-band")
    }
}

// MARK: - 统一审批卡框架（对齐 Desktop 0.3.x ApprovalCard 层次）

struct ApprovalCardFrame<Extra: View, Actions: View>: View {
    let title: String
    let subtitle: String
    let statusText: String
    let tainted: String?
    let bodyText: String
    @ViewBuilder var extra: Extra
    @ViewBuilder var actions: Actions

    var body: some View {
        VStack(alignment: .leading, spacing: VCSpace.space3) {
            HStack(alignment: .center, spacing: VCSpace.space2) {
                VStack(alignment: .leading, spacing: 2) {
                    Text(title)
                        .font(.subheadline.weight(.semibold))
                        .foregroundStyle(Palette.text)
                    if !subtitle.isEmpty {
                        Text(subtitle)
                            .font(.caption)
                            .foregroundStyle(Palette.muted)
                    }
                }
                Spacer(minLength: VCSpace.space2)
                StatusPill(text: statusText, kind: .waiting, symbol: "clock.fill")
            }

            if let tainted {
                HStack(alignment: .top, spacing: VCSpace.space2) {
                    Image(systemName: "exclamationmark.triangle.fill")
                        .font(.caption)
                        .foregroundStyle(Palette.waitText)
                        .padding(.top, 2)
                    Text(tainted)
                        .font(.caption)
                        .foregroundStyle(Palette.waitText)
                        .fixedSize(horizontal: false, vertical: true)
                }
                .padding(VCSpace.space2 + 2)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(Palette.waitBg, in: RoundedRectangle(cornerRadius: VCRadius.control - 2, style: .continuous))
            }

            MarkdownMessageView(text: bodyText)
                .padding(VCSpace.space3)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(Palette.sunken, in: RoundedRectangle(cornerRadius: VCRadius.control, style: .continuous))

            extra

            actions
        }
        .vcApprovalCard()
    }
}

enum AppVersionInfo {
    static var shortVersion: String {
        Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "0.3.25"
    }
}

enum CompactDateFormat {
    private static let timeOnly: DateFormatter = {
        let f = DateFormatter()
        f.dateFormat = "HH:mm"
        return f
    }()

    private static let monthDayTime: DateFormatter = {
        let f = DateFormatter()
        f.dateFormat = "M/d HH:mm"
        return f
    }()

    private static let shortDate: DateFormatter = {
        let f = DateFormatter()
        f.dateFormat = "yyyy/M/d"
        return f
    }()

    static func messageTime(_ date: Date) -> String {
        timeOnly.string(from: date)
    }

    static func noticeTime(_ date: Date) -> String {
        if Calendar.current.isDateInToday(date) {
            return "今天 " + timeOnly.string(from: date)
        }
        if Calendar.current.isDateInYesterday(date) {
            return "昨天 " + timeOnly.string(from: date)
        }
        return monthDayTime.string(from: date)
    }

    static func dayLabel(_ date: Date) -> String {
        if Calendar.current.isDateInToday(date) { return "今天" }
        if Calendar.current.isDateInYesterday(date) { return "昨天" }
        let f = DateFormatter()
        f.locale = Locale(identifier: "zh_CN")
        f.dateFormat = "M月d日 E"
        return f.string(from: date)
    }

    static func dateOnly(_ date: Date) -> String {
        shortDate.string(from: date)
    }

    static func short(_ date: Date) -> String {
        let cal = Calendar.current
        if cal.isDateInToday(date) {
            return timeOnly.string(from: date)
        }
        if cal.isDateInYesterday(date) {
            return "昨天"
        }
        return shortDate.string(from: date)
    }
}
