import AVFoundation
import SwiftUI

/// 原生相机二维码扫描视图（用于成员扫码配对 ADR-033）；在模拟器或未授权相机时自动给出清晰提示。
struct QRScannerView: UIViewControllerRepresentable {
    let onFound: (String) -> Void
    let onUnavailable: (String) -> Void

    func makeUIViewController(context: Context) -> ScannerController {
        let controller = ScannerController()
        controller.onFound = onFound
        controller.onUnavailable = onUnavailable
        return controller
    }

    func updateUIViewController(_ uiViewController: ScannerController, context: Context) {}

    final class ScannerController: UIViewController, AVCaptureMetadataOutputObjectsDelegate {
        var onFound: ((String) -> Void)?
        var onUnavailable: ((String) -> Void)?
        private let session = AVCaptureSession()
        private var previewLayer: AVCaptureVideoPreviewLayer?
        private var delivered = false

        override func viewDidLoad() {
            super.viewDidLoad()
            view.backgroundColor = .black
            configureCapture()
        }

        override func viewDidLayoutSubviews() {
            super.viewDidLayoutSubviews()
            previewLayer?.frame = view.bounds
        }

        override func viewWillDisappear(_ animated: Bool) {
            super.viewWillDisappear(animated)
            if session.isRunning {
                let s = session
                DispatchQueue.global(qos: .userInitiated).async { s.stopRunning() }
            }
        }

        private func configureCapture() {
            #if targetEnvironment(simulator)
            onUnavailable?("模拟器没有摄像头，可点击下方直接粘贴电脑端配对码。")
            return
            #else
            switch AVCaptureDevice.authorizationStatus(for: .video) {
            case .authorized:
                startSession()
            case .notDetermined:
                AVCaptureDevice.requestAccess(for: .video) { [weak self] granted in
                    DispatchQueue.main.async {
                        if granted { self?.startSession() }
                        else { self?.onUnavailable?("未授予相机权限，可在系统设置开启或改用手动粘贴配对码。") }
                    }
                }
            default:
                onUnavailable?("未授予相机权限，可在系统设置开启或改用手动粘贴配对码。")
            }
            #endif
        }

        private func startSession() {
            guard let device = AVCaptureDevice.default(for: .video),
                  let input = try? AVCaptureDeviceInput(device: device),
                  session.canAddInput(input) else {
                onUnavailable?("当前设备无法打开相机，请改用手动粘贴配对码。")
                return
            }
            session.addInput(input)
            let output = AVCaptureMetadataOutput()
            guard session.canAddOutput(output) else {
                onUnavailable?("无法初始化二维码扫描，请改用手动粘贴配对码。")
                return
            }
            session.addOutput(output)
            output.setMetadataObjectsDelegate(self, queue: .main)
            output.metadataObjectTypes = [.qr]

            let layer = AVCaptureVideoPreviewLayer(session: session)
            layer.videoGravity = .resizeAspectFill
            layer.frame = view.bounds
            view.layer.addSublayer(layer)
            previewLayer = layer

            let s = session
            DispatchQueue.global(qos: .userInitiated).async { s.startRunning() }
        }

        func metadataOutput(_ output: AVCaptureMetadataOutput, didOutput metadataObjects: [AVMetadataObject],
                            from connection: AVCaptureConnection) {
            guard !delivered,
                  let obj = metadataObjects.first as? AVMetadataMachineReadableCodeObject,
                  obj.type == .qr,
                  let value = obj.stringValue else { return }
            delivered = true
            let s = session
            DispatchQueue.global(qos: .userInitiated).async { s.stopRunning() }
            onFound?(value)
        }
    }
}
