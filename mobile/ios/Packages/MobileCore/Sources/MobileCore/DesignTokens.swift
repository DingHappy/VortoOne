// 由 design/tokens.json 生成（python scripts/design_tokens.py），不要手改。
// 唯一数据源在 design/tokens.json（ADR-017）；0.3.x 桌面端与 Web 使用 frontend/packages/ui/src/styles/tokens.css。
// 只有纯色、字号、字重、间距、圆角和控件尺寸；桌面端专用的布局宽度、字体栈、阴影、渐变不在这里。

/// 一个颜色在浅色和深色下的取值（sRGB，0–1）。SwiftUI 的 `Color` 见 DesignTokens+SwiftUI.swift。
public struct RGBA: Sendable, Equatable {
    public let red: Double, green: Double, blue: Double, alpha: Double
    public init(_ red: Double, _ green: Double, _ blue: Double, _ alpha: Double = 1) {
        self.red = red; self.green = green; self.blue = blue; self.alpha = alpha
    }
}

public struct ThemeColor: Sendable, Equatable {
    public let light: RGBA, dark: RGBA
    public init(light: RGBA, dark: RGBA) { self.light = light; self.dark = dark }
}

public enum VCColor {
    // 底色与表面
    public static let bg = ThemeColor(light: RGBA(0.9843, 0.9843, 0.9804, 1), dark: RGBA(0.0588, 0.0588, 0.0549, 1))
    public static let sidebar = ThemeColor(light: RGBA(0.9647, 0.9765, 0.9922, 1), dark: RGBA(0.0431, 0.051, 0.0667, 1))
    public static let surface = ThemeColor(light: RGBA(1, 1, 1, 1), dark: RGBA(0.1098, 0.1098, 0.1059, 1))
    public static let surfaceElevated = ThemeColor(light: RGBA(1, 1, 1, 1), dark: RGBA(0.1412, 0.1412, 0.1373, 1))
    public static let sunken = ThemeColor(light: RGBA(0.9529, 0.9529, 0.9412, 1), dark: RGBA(0.0392, 0.0392, 0.0353, 1))
    public static let selected = ThemeColor(light: RGBA(0.9059, 0.9216, 0.9451, 1), dark: RGBA(0.1569, 0.1569, 0.1529, 1))
    public static let fill = ThemeColor(light: RGBA(0.9451, 0.949, 0.9569, 1), dark: RGBA(0.1412, 0.1412, 0.1373, 1))
    public static let hover = ThemeColor(light: RGBA(0.9176, 0.9255, 0.9373, 1), dark: RGBA(0.1647, 0.1647, 0.1569, 1))
    public static let border = ThemeColor(light: RGBA(0.0902, 0.0902, 0.0863, 0.08), dark: RGBA(1, 1, 1, 0.1))
    public static let borderStrong = ThemeColor(light: RGBA(0.0902, 0.0902, 0.0863, 0.14), dark: RGBA(1, 1, 1, 0.16))
    public static let divider = ThemeColor(light: RGBA(0.0902, 0.0902, 0.0863, 0.07), dark: RGBA(1, 1, 1, 0.09))
    public static let backdrop = ThemeColor(light: RGBA(0.0392, 0.0392, 0.0392, 0.32), dark: RGBA(0, 0, 0, 0.56))
    // 文字
    public static let text = ThemeColor(light: RGBA(0.0824, 0.0824, 0.0784, 1), dark: RGBA(0.9373, 0.9373, 0.9255, 1))
    public static let textSecondary = ThemeColor(light: RGBA(0.1647, 0.1647, 0.1569, 1), dark: RGBA(0.8392, 0.8392, 0.8235, 1))
    public static let muted = ThemeColor(light: RGBA(0.3608, 0.3608, 0.3451, 1), dark: RGBA(0.6392, 0.6392, 0.6196, 1))
    public static let faint = ThemeColor(light: RGBA(0.4353, 0.4353, 0.4157, 1), dark: RGBA(0.5608, 0.5608, 0.5373, 1))
    // 主按钮与灵动提示（墨黑底）
    public static let ink = ThemeColor(light: RGBA(0.0824, 0.0824, 0.0784, 1), dark: RGBA(0.9373, 0.9373, 0.9255, 1))
    public static let onInk = ThemeColor(light: RGBA(0.9843, 0.9843, 0.9804, 1), dark: RGBA(0.0588, 0.0588, 0.0549, 1))
    public static let islandBg = ThemeColor(light: RGBA(0.0824, 0.0824, 0.0784, 1), dark: RGBA(0.1412, 0.1412, 0.1373, 1))
    public static let islandText = ThemeColor(light: RGBA(1, 1, 1, 1), dark: RGBA(0.9373, 0.9373, 0.9255, 1))
    // 品牌与 Agent（Desktop 0.3.x 蓝与像素 Slime）
    public static let accent = ThemeColor(light: RGBA(0, 0.3882, 0.8196, 1), dark: RGBA(0.3529, 0.6588, 1, 1))
    public static let accentSoft = ThemeColor(light: RGBA(0.8902, 0.9333, 0.9922, 1), dark: RGBA(0.0667, 0.1451, 0.2471, 1))
    public static let accentBg = ThemeColor(light: RGBA(0.8902, 0.9333, 0.9922, 1), dark: RGBA(0.0667, 0.1451, 0.2471, 1))
    public static let onAccent = ThemeColor(light: RGBA(1, 1, 1, 1), dark: RGBA(0, 0.1255, 0.2471, 1))
    public static let slimeCoral = ThemeColor(light: RGBA(1, 0.4314, 0.3294, 1), dark: RGBA(1, 0.4784, 0.3804, 1))
    public static let slimeShadow = ThemeColor(light: RGBA(0.8235, 0.6706, 0.6275, 1), dark: RGBA(0.4902, 0.3373, 0.2941, 1))
    public static let slimeEye = ThemeColor(light: RGBA(0.1373, 0.1294, 0.1569, 1), dark: RGBA(0.1098, 0.102, 0.1333, 1))
    public static let skyTop = ThemeColor(light: RGBA(0.9216, 0.9529, 0.9961, 1), dark: RGBA(0.0706, 0.1059, 0.1569, 1))
    public static let skyBottom = ThemeColor(light: RGBA(0.9843, 0.9843, 0.9804, 1), dark: RGBA(0.0588, 0.0588, 0.0549, 1))
    // 状态：等你 / 失败 / 完成 / 无法确认
    public static let waitText = ThemeColor(light: RGBA(0.6039, 0.3569, 0, 1), dark: RGBA(0.8784, 0.6588, 0.2902, 1))
    public static let waitBg = ThemeColor(light: RGBA(0.9843, 0.9333, 0.8353, 1), dark: RGBA(0.2, 0.149, 0.0549, 1))
    public static let waitDot = ThemeColor(light: RGBA(0.851, 0.4667, 0.0235, 1), dark: RGBA(0.9608, 0.6196, 0.0431, 1))
    public static let dangerText = ThemeColor(light: RGBA(0.7059, 0.1647, 0.1255, 1), dark: RGBA(0.9412, 0.5412, 0.502, 1))
    public static let dangerBg = ThemeColor(light: RGBA(0.9922, 0.9255, 0.9255, 1), dark: RGBA(0.2196, 0.098, 0.0902, 1))
    public static let dangerBorder = ThemeColor(light: RGBA(0.9569, 0.7804, 0.7647, 1), dark: RGBA(0.4196, 0.1725, 0.1725, 1))
    public static let doneText = ThemeColor(light: RGBA(0.1216, 0.4784, 0.2706, 1), dark: RGBA(0.3725, 0.7686, 0.5412, 1))
    public static let doneBg = ThemeColor(light: RGBA(0.902, 0.9647, 0.9255, 1), dark: RGBA(0.0745, 0.1804, 0.1176, 1))
    public static let infoText = ThemeColor(light: RGBA(0.0392, 0.4353, 0.6196, 1), dark: RGBA(0.3608, 0.7686, 0.9176, 1))
    public static let unknownText = ThemeColor(light: RGBA(0.3608, 0.3608, 0.3451, 1), dark: RGBA(0.6392, 0.6392, 0.6196, 1))
    public static let unknownBg = ThemeColor(light: RGBA(0.9451, 0.949, 0.9569, 1), dark: RGBA(0.1412, 0.1412, 0.1373, 1))
    // 纸面（深色模式保持亮底）
    public static let paper = ThemeColor(light: RGBA(1, 1, 1, 1), dark: RGBA(1, 1, 1, 1))
}

/// 字号：对齐 Desktop 0.3.x 标尺（iOS 正文仍跟随 Dynamic Type）
public enum VCFontSize {
    public static let display: Double = 32
    public static let pageTitle: Double = 28
    public static let title: Double = 20
    public static let heading: Double = 17
    public static let chat: Double = 15
    public static let body: Double = 15
    public static let small: Double = 13
    public static let caption: Double = 12
}

/// 字重：只用三种
public enum VCFontWeight {
    public static let regular: Double = 400
    public static let medium: Double = 500
    public static let strong: Double = 600
}

/// 间距：4 的倍数
public enum VCSpace {
    public static let space1: Double = 4
    public static let space2: Double = 8
    public static let space3: Double = 12
    public static let space4: Double = 16
    public static let space5: Double = 20
    public static let space6: Double = 24
    public static let space8: Double = 32
    public static let space10: Double = 40
}

/// 圆角（同心圆角，对齐 Desktop 0.3.x）
public enum VCRadius {
    public static let xs: Double = 4
    public static let inner: Double = 6
    public static let control: Double = 12
    public static let card: Double = 16
    public static let section: Double = 20
    public static let bubble: Double = 20
    public static let input: Double = 24
    public static let full: Double = 999
}

/// 图标与控件尺寸
public enum VCControl {
    public static let icon: Double = 16
    public static let iconStep: Double = 18
    public static let controlH: Double = 32
    public static let controlHMd: Double = 40
    public static let controlHLg: Double = 48
    public static let touchTarget: Double = 44
}
