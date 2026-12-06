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

    @Environment(\.colorScheme) private var scheme

    var body: some View {
        if isPrivateAssistant {
            SlimeAvatar(
                mood: isBusy ? .thinking : .idle,
                size: size,
                framed: true
            )
        } else {
            ZStack(alignment: .bottomTrailing) {
                AgentCutShape()
                    .fill(
                        LinearGradient(
                            colors: scheme == .dark
                                ? [Color(red: 0.15, green: 0.31, blue: 0.56), Color(red: 0.10, green: 0.21, blue: 0.39)]
                                : [Color(red: 0.89, green: 0.94, blue: 1.0), Color(red: 0.80, green: 0.89, blue: 1.0)],
                            startPoint: .topLeading,
                            endPoint: .bottomTrailing
                        )
                    )
                    .overlay(
                        AgentCutShape()
                            .strokeBorder(Palette.accent.opacity(0.28), lineWidth: 1)
                    )
                    .frame(width: size, height: size)
                    .overlay(
                        Text(String(name.prefix(1)).uppercased())
                            .font(.system(size: size * 0.40, weight: .bold, design: .rounded))
                            .foregroundStyle(Palette.accent)
                    )
                if isBusy {
                    Circle()
                        .fill(Palette.warnText)
                        .frame(width: max(10, size * 0.24), height: max(10, size * 0.24))
                        .overlay(Circle().stroke(Palette.bg, lineWidth: 2))
                        .offset(x: 1, y: 1)
                }
            }
        }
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
    var size: CGFloat = 28

    var body: some View {
        AgentCutShape()
            .fill(Palette.accent)
            .frame(width: size, height: size)
            .overlay(
                Text(String(name.trimmingCharacters(in: .whitespaces).prefix(1)).uppercased())
                    .font(.system(size: size * 0.48, weight: .bold, design: .rounded))
                    .foregroundStyle(.white)
            )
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
