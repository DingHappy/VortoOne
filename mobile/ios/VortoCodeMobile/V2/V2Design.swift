import MobileCore
import SwiftUI

// MARK: - Serene Horizon Sky Backdrop (Aligned to Desktop AuthHorizon)

struct SkyHorizonBackdrop: View {
    @Environment(\.colorScheme) private var scheme

    var body: some View {
        GeometryReader { geo in
            ZStack(alignment: .bottom) {
                Palette.bg.ignoresSafeArea()

                LinearGradient(
                    colors: scheme == .dark
                        ? [
                            Color.clear,
                            Color(red: 0.07, green: 0.13, blue: 0.24).opacity(0.45),
                            Color(red: 0.10, green: 0.20, blue: 0.38).opacity(0.62),
                        ]
                        : [
                            Color.clear,
                            Color(red: 0.89, green: 0.94, blue: 0.99).opacity(0.55),
                            Color(red: 0.80, green: 0.90, blue: 1.0).opacity(0.75),
                        ],
                    startPoint: .top,
                    endPoint: .bottom
                )
                .frame(height: geo.size.height * 0.42)
                .ignoresSafeArea(edges: .bottom)

                // Soft pixel-cloud horizon silhouettes echoing Desktop 0.3.x
                Canvas { ctx, size in
                    let fill: Color = scheme == .dark
                        ? Color.white.opacity(0.06)
                        : Color.white.opacity(0.82)
                    let clouds: [(CGFloat, CGFloat, CGFloat, CGFloat)] = [
                        (0.06, 0.72, 70, 12),
                        (0.12, 0.64, 38, 10),
                        (0.56, 0.78, 86, 13),
                        (0.76, 0.68, 56, 11),
                    ]
                    for (rx, ry, w, h) in clouds {
                        let rect = CGRect(x: size.width * rx, y: size.height * ry, width: w, height: h)
                        ctx.fill(Path(roundedRect: rect, cornerRadius: 4), with: .color(fill))
                    }
                }
                .frame(height: 92)
                .allowsHitTesting(false)
            }
        }
        .ignoresSafeArea()
    }
}

// MARK: - Distinct Avatars: Circular Teammate vs Cut-Square AI vs Channel Squircle

struct PersonAvatar: View {
    let name: String
    var online: Bool = false
    var size: CGFloat = 44

    @Environment(\.colorScheme) private var scheme

    private static let tints: [Color] = [
        Color(red: 0.16, green: 0.47, blue: 0.86),
        Color(red: 0.12, green: 0.58, blue: 0.46),
        Color(red: 0.64, green: 0.34, blue: 0.78),
        Color(red: 0.83, green: 0.42, blue: 0.24),
        Color(red: 0.25, green: 0.50, blue: 0.62),
    ]

    private var tint: Color {
        let scalarSum = name.unicodeScalars.reduce(0) { $0 + Int($1.value) }
        return Self.tints[abs(scalarSum) % Self.tints.count]
    }

    private var initials: String {
        let trimmed = name.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return "?" }
        let parts = trimmed.split(separator: " ")
        if parts.count >= 2, let f = parts.first?.first, let l = parts.last?.first {
            return "\(f)\(l)".uppercased()
        }
        return String(trimmed.prefix(1)).uppercased()
    }

    var body: some View {
        ZStack(alignment: .bottomTrailing) {
            Circle()
                .fill(tint.opacity(scheme == .dark ? 0.32 : 0.14))
                .frame(width: size, height: size)
                .overlay(
                    Text(initials)
                        .font(.system(size: size * 0.40, weight: .semibold, design: .rounded))
                        .foregroundStyle(scheme == .dark ? tint.opacity(0.95) : tint)
                )
            if online {
                Circle()
                    .fill(Palette.okText)
                    .frame(width: max(10, size * 0.24), height: max(10, size * 0.24))
                    .overlay(Circle().stroke(Palette.bg, lineWidth: 2))
                    .offset(x: 1, y: 1)
            }
        }
    }
}

struct AgentAvatarBadge: View {
    let name: String
    var isPrivateAssistant: Bool = false
    var isBusy: Bool = false
    var size: CGFloat = 44
    var showPresence: Bool = false

    var body: some View {
        SlimeAvatar(
            mood: isBusy ? .thinking : .idle,
            color: SlimeColor.forAgent(name: name, isPrivateAssistant: isPrivateAssistant),
            size: size,
            framed: true,
            showPresence: showPresence || isBusy
        )
    }
}

struct ChannelIconBadge: View {
    var isPrivate: Bool = false
    var size: CGFloat = 44

    @Environment(\.colorScheme) private var scheme

    var body: some View {
        RoundedRectangle(cornerRadius: size * 0.28, style: .continuous)
            .fill(scheme == .dark ? Color.white.opacity(0.08) : Color.black.opacity(0.045))
            .frame(width: size, height: size)
            .overlay(
                Image(systemName: isPrivate ? "lock.fill" : "number")
                    .font(.system(size: size * 0.40, weight: .semibold))
                    .foregroundStyle(Palette.inkMuted)
            )
    }
}

struct WorkspaceMonogramBadge: View {
    let name: String
    var logoUrl: String? = nil
    var size: CGFloat = 28

    /// 克制的低饱和多空间渐变色板（类似 Linear / Slack 工作空间徽章，避免千篇一律纯蓝与气泡缺角）
    private static let gradients: [(Color, Color)] = [
        // 0: Deep Slate Indigo
        (Color(red: 0.30, green: 0.42, blue: 0.90), Color(red: 0.21, green: 0.30, blue: 0.76)),
        // 1: Jade Teal
        (Color(red: 0.16, green: 0.64, blue: 0.54), Color(red: 0.10, green: 0.49, blue: 0.42)),
        // 2: Warm Coral Terracotta
        (Color(red: 0.92, green: 0.44, blue: 0.35), Color(red: 0.80, green: 0.31, blue: 0.25)),
        // 3: Amethyst Violet
        (Color(red: 0.51, green: 0.38, blue: 0.88), Color(red: 0.38, green: 0.26, blue: 0.74)),
        // 4: Warm Amber Bronze
        (Color(red: 0.85, green: 0.55, blue: 0.18), Color(red: 0.71, green: 0.42, blue: 0.11)),
        // 5: Refined Graphite Slate
        (Color(red: 0.32, green: 0.37, blue: 0.44), Color(red: 0.21, green: 0.25, blue: 0.31)),
    ]

    private var gradientPair: (Color, Color) {
        let cleaned = name.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !cleaned.isEmpty else { return Self.gradients[0] }
        let hash = cleaned.unicodeScalars.reduce(0) { ($0 &* 31) &+ Int($1.value) }
        return Self.gradients[abs(hash) % Self.gradients.count]
    }

    private var monogram: String {
        let trimmed = name.trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.isEmpty ? "V" : String(trimmed.prefix(1)).uppercased()
    }

    var body: some View {
        let shape = RoundedRectangle(cornerRadius: size * 0.28, style: .continuous)
        let pair = gradientPair

        Group {
            if let logoUrl, let url = URL(string: logoUrl), !logoUrl.isEmpty {
                AsyncImage(url: url) { phase in
                    if case .success(let img) = phase {
                        img
                            .resizable()
                            .scaledToFill()
                    } else {
                        monogramSurface(pair: pair)
                    }
                }
            } else {
                monogramSurface(pair: pair)
            }
        }
        .frame(width: size, height: size)
        .clipShape(shape)
        .overlay(
            shape.strokeBorder(
                LinearGradient(
                    colors: [Color.white.opacity(0.28), Color.white.opacity(0.04)],
                    startPoint: .top,
                    endPoint: .bottom
                ),
                lineWidth: 0.75
            )
        )
    }

    private func monogramSurface(pair: (Color, Color)) -> some View {
        ZStack {
            LinearGradient(
                colors: [pair.0, pair.1],
                startPoint: .topLeading,
                endPoint: .bottomTrailing
            )
            Text(monogram)
                .font(.system(size: size * 0.46, weight: .bold, design: .rounded))
                .foregroundStyle(.white)
                .shadow(color: Color.black.opacity(0.14), radius: 1, y: 0.5)
        }
    }
}

struct UnreadCountPill: View {
    let count: Int
    var emphasized: Bool = false

    var body: some View {
        Text(count > 99 ? "99+" : "\(count)")
            .font(.system(size: 11, weight: .bold).monospacedDigit())
            .foregroundStyle(.white)
            .padding(.horizontal, count > 9 ? 6 : 5)
            .frame(minWidth: 19, minHeight: 19)
            .background(
                Capsule(style: .continuous)
                    .fill(emphasized ? Palette.dangerText : Palette.accent)
            )
    }
}

struct SectionTagPill: View {
    let text: String
    let tint: Color

    var body: some View {
        Text(text)
            .font(.system(size: 10, weight: .semibold))
            .foregroundStyle(tint)
            .padding(.horizontal, 6)
            .padding(.vertical, 2)
            .background(Capsule(style: .continuous).fill(tint.opacity(0.12)))
    }
}
