import SwiftUI
import UIKit
import UserNotifications
import MobileCore

/// 成员手机会话（ADR-033）：扫码配对、收件箱读取、标已读、加密推送登记、查看设备与退出。
/// 一台手机同时只保留一种身份：成员配对成功后调用方会清理所有者登录。
@MainActor @Observable
final class MemberSession {
    var credential: MemberCredential?
    var inbox: MemberInboxResponse = MemberInboxResponse(items: [], counts: MemberInboxCounts(), approvalsOnDesktop: true)
    var devices: [MemberDevice] = []
    var loading = false
    var note = ""
    var pushRegistered = false

    // 正在进行的配对状态
    var pairingReceipt: MemberPairingReceipt?
    var pairingQR: MemberPairingQR?
    var pairingToken: String?
    var pairingRequestId: String?
    var pairingError = ""
    var pairingBusy = false

    private var pairingPoll: Task<Void, Never>?
    private var pushedToken: String?

    var entry: AssistantEntry? {
        guard let origin = credential?.origin else { return nil }
        return try? EntryPolicy.parse(origin)
    }

    var unreadCount: Int {
        inbox.items.filter(\.isUnread).count
    }

    func restore() {
        note = ""
        do {
            if let saved = try MemberSessionVault.load() {
                try saved.validate()
                credential = saved
                Task { await loadAll() }
            }
        } catch {
            try? MemberSessionVault.clear()
            credential = nil
        }
    }

    func startPairing(qr: MemberPairingQR, deviceName: String) async {
        cancelPollingOnly()
        pairingError = ""
        pairingBusy = true
        let token = MemberTokenGenerator.makeDeviceToken()
        let requestId = MemberTokenGenerator.makeRequestId()
        do {
            let api = MemberAPI(entry: qr.entry)
            let receipt = try await api.startPairing(qr: qr, requestId: requestId, deviceName: deviceName, deviceToken: token)
            pairingQR = qr
            pairingToken = token
            pairingRequestId = requestId
            pairingReceipt = receipt
            pairingBusy = false
            beginPolling()
        } catch {
            pairingBusy = false
            pairingError = (error as? LocalizedError)?.errorDescription ?? "无法发起配对，请重新扫码。"
        }
    }

    private func beginPolling() {
        cancelPollingOnly()
        guard let qr = pairingQR, let requestId = pairingRequestId, let token = pairingToken else { return }
        pairingPoll = Task { [weak self] in
            let api = MemberAPI(entry: qr.entry)
            while !Task.isCancelled {
                try? await Task.sleep(for: .seconds(2))
                guard let self, !Task.isCancelled else { return }
                do {
                    let latest = try await api.pairingStatus(memberId: qr.memberId, requestId: requestId, deviceToken: token)
                    self.pairingReceipt = latest
                    if latest.isApproved, let device = latest.device {
                        let cred = MemberCredential(
                            origin: qr.entry.displayAddress,
                            memberId: qr.memberId,
                            deviceId: device.id,
                            deviceName: device.name,
                            token: token,
                            instanceId: latest.instanceId,
                            expiresAt: device.expiresAt
                        )
                        try MemberSessionVault.save(cred)
                        self.credential = cred
                        self.clearPairingState()
                        VCHaptics.confirm()
                        await self.loadAll()
                        return
                    }
                    if latest.isTerminal {
                        self.pairingError = latest.status == "rejected"
                            ? "电脑端拒绝了这次配对请求。"
                            : "配对已过期或取消，请在电脑端重新生成二维码。"
                        return
                    }
                } catch {
                    if !Task.isCancelled {
                        self.pairingError = (error as? LocalizedError)?.errorDescription ?? "暂时无法核对配对状态，正在重试…"
                    }
                }
            }
        }
    }

    func cancelPairing() async {
        cancelPollingOnly()
        if let qr = pairingQR, let requestId = pairingRequestId, let token = pairingToken {
            let api = MemberAPI(entry: qr.entry)
            _ = try? await api.cancelPairing(memberId: qr.memberId, requestId: requestId, deviceToken: token)
        }
        clearPairingState()
    }

    private func cancelPollingOnly() {
        pairingPoll?.cancel()
        pairingPoll = nil
    }

    func clearPairingState() {
        cancelPollingOnly()
        pairingReceipt = nil
        pairingQR = nil
        pairingToken = nil
        pairingRequestId = nil
        pairingError = ""
        pairingBusy = false
    }

    func loadAll() async {
        await refreshInbox()
        await refreshDevices()
        await registerPush()
    }

    func refreshInbox() async {
        guard let credential, let entry else { return }
        loading = true
        defer { loading = false }
        do {
            inbox = try await MemberAPI(entry: entry).inbox(credential)
            note = ""
        } catch MemberAPIError.unauthorized {
            handleUnauthorized()
        } catch {
            note = (error as? LocalizedError)?.errorDescription ?? "收件箱暂时无法刷新。"
        }
    }

    func markRead(_ ids: [String]) async {
        guard !ids.isEmpty, let credential, let entry else { return }
        do {
            try await MemberAPI(entry: entry).markRead(credential, ids: ids)
            VCHaptics.tap()
            await refreshInbox()
        } catch MemberAPIError.unauthorized {
            handleUnauthorized()
        } catch {
            note = (error as? LocalizedError)?.errorDescription ?? "标记已读失败，请重试。"
        }
    }

    func markAllRead() async {
        let unreadIds = inbox.items.filter(\.isUnread).map(\.id)
        await markRead(unreadIds)
    }

    func refreshDevices() async {
        guard let credential, let entry else { return }
        do {
            devices = try await MemberAPI(entry: entry).devices(credential)
        } catch MemberAPIError.unauthorized {
            handleUnauthorized()
        } catch {
            // 非关键刷新，不打断收件箱
        }
    }

    func registerPush() async {
        guard let credential, let entry else { return }
        let granted = (try? await UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound, .badge])) ?? false
        guard granted else { return }
        UIApplication.shared.registerForRemoteNotifications()
        for _ in 0..<20 where PushRegistry.shared.token == nil && !PushRegistry.shared.failed {
            try? await Task.sleep(for: .milliseconds(250))
        }
        guard let token = PushRegistry.shared.token, token != pushedToken else {
            pushRegistered = pushedToken != nil
            return
        }
        #if DEBUG
        let environment = "sandbox"
        #else
        let environment = "production"
        #endif
        do {
            let pushKey = try DeviceKeys.pushPublicKey()
            try await MemberAPI(entry: entry).registerPush(credential, apnsToken: token, pushKey: pushKey, environment: environment)
            pushedToken = token
            pushRegistered = true
        } catch MemberAPIError.unauthorized {
            handleUnauthorized()
        } catch {
            // 推送失败不影响看收件箱
        }
    }

    func logout() async {
        if let credential, let entry {
            try? await MemberAPI(entry: entry).logout(credential)
        }
        clearLocal()
    }

    func clearLocal() {
        cancelPollingOnly()
        try? MemberSessionVault.clear()
        credential = nil
        inbox = MemberInboxResponse(items: [], counts: MemberInboxCounts(), approvalsOnDesktop: true)
        devices = []
        pushedToken = nil
        pushRegistered = false
        note = ""
    }

    private func handleUnauthorized() {
        clearLocal()
        note = MemberAPIError.unauthorized.localizedDescription
    }
}
