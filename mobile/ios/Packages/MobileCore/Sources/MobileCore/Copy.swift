// 由 design/copy.json 生成（python scripts/design_tokens.py），不要手改。
// 唯一数据源在 design/copy.json（ADR-017）。

public enum VCCopy {
    /// 主导航入口
    public enum Nav {
        public static let chat = "对话"
        public static let approvals = "审批"
        public static let inbox = "收件箱"
        public static let me = "我的"
        public static let waiting = "等你处理"
        public static let settings = "设置"
        public static let search = "搜索"
        public static let history = "审批记录"
    }

    /// 状态词
    public enum Status {
        public static let waiting = "等你"
        public static let running = "在忙"
        public static let done = "办好了"
        public static let unknown = "无法确认"
        public static let failed = "失败"
    }

    /// 成员手机模式（ADR-033）
    public enum Member {
        public static let entryTitle = "团队成员"
        public static let scanCta = "扫码连接工作空间"
        public static let inboxEmpty = "暂时没有新消息"
        public static let desktopApprovalNote = "待你批准的操作请在电脑端处理，手机推送会第一时间提醒。"
        public static let markAllRead = "全部标为已读"
    }

    /// 审批类别
    public enum ApprovalCategory {
        public static let read = "只读访问"
        public static let ownData = "你的事项"
        public static let draft = "本地草稿"
        public static let write = "文件修改"
        public static let execute = "命令执行"
        public static let deliver = "对外发送"
        public static let interact = "电脑或网页操作"
        public static let irreversible = "不可逆操作"
        public static let missing = "类别待核对"
        public static let unknown = "未分类操作"
        public static let table: [String: String] = ["read": "只读访问", "own_data": "你的事项", "draft": "本地草稿", "write": "文件修改", "execute": "命令执行", "deliver": "对外发送", "interact": "电脑或网页操作", "irreversible": "不可逆操作"]
        /// 按服务端字段值取文案：没有这个字段用 missing，不认识的值用 unknown。
        public static func label(_ value: String?) -> String {
            guard let value else { return missing }
            return table[value] ?? unknown
        }
    }

    /// 确认级别
    public enum ApprovalRisk {
        public static let normal = "普通确认"
        public static let high = "加强确认"
        public static let missing = "级别待核对"
        public static let unknown = "级别待核对"
        public static let table: [String: String] = ["normal": "普通确认", "high": "加强确认"]
        /// 按服务端字段值取文案：没有这个字段用 missing，不认识的值用 unknown。
        public static func label(_ value: String?) -> String {
            guard let value else { return missing }
            return table[value] ?? unknown
        }
    }

    /// 谁做的决定
    public enum ApprovalSource {
        public static let user = "人工确认"
        public static let automaticReview = "后台审核"
        public static let preauthorized = "既有授权"
        public static let system = "系统决定"
        public static let timeout = "超时"
        public static let cancelled = "已取消"
        public static let missing = "来源待核对"
        public static let unknown = "来源待核对"
        public static let table: [String: String] = ["user": "人工确认", "automatic_review": "后台审核", "preauthorized": "既有授权", "system": "系统决定", "timeout": "超时", "cancelled": "已取消"]
        /// 按服务端字段值取文案：没有这个字段用 missing，不认识的值用 unknown。
        public static func label(_ value: String?) -> String {
            guard let value else { return missing }
            return table[value] ?? unknown
        }
    }

    /// 批准范围
    public enum ApprovalScope {
        public static let once = "仅本次"
        public static let turn = "本轮同类"
        public static let existingTrust = "既有授权范围"
        public static let none = "无新增授权"
        public static let missing = "范围待核对"
        public static let unknown = "范围待核对"
        public static let table: [String: String] = ["once": "仅本次", "turn": "本轮同类", "existing_trust": "既有授权范围", "none": "无新增授权"]
        /// 按服务端字段值取文案：没有这个字段用 missing，不认识的值用 unknown。
        public static func label(_ value: String?) -> String {
            guard let value else { return missing }
            return table[value] ?? unknown
        }
    }
}
