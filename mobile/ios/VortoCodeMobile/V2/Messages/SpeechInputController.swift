import AVFoundation
import Foundation
import Speech

/// 端侧实时语音口述控制器（优先设备本地识别，不向任何第三方上传音频）。
@MainActor
final class SpeechInputController: ObservableObject {
    @Published var isRecording: Bool = false
    @Published var errorMessage: String?

    private let audioEngine = AVAudioEngine()
    private var recognizer: SFSpeechRecognizer?
    private var request: SFSpeechAudioBufferRecognitionRequest?
    private var task: SFSpeechRecognitionTask?
    private var prefixText: String = ""

    func toggle(currentText: String, onTextChange: @escaping (String) -> Void) {
        if isRecording {
            stop()
        } else {
            Task {
                await start(currentText: currentText, onTextChange: onTextChange)
            }
        }
    }

    func start(currentText: String, onTextChange: @escaping (String) -> Void) async {
        errorMessage = nil
        let speechAllowed = await requestSpeechAuthorization()
        guard speechAllowed else {
            errorMessage = "请在系统设置中开启语音识别权限"
            return
        }
        let micAllowed = await requestMicrophonePermission()
        guard micAllowed else {
            errorMessage = "请在系统设置中开启麦克风权限"
            return
        }

        stop()
        let preferredLocale = Locale.preferredLanguages.first.map(Locale.init(identifier:)) ?? Locale(identifier: "zh-CN")
        let rec = SFSpeechRecognizer(locale: preferredLocale) ?? SFSpeechRecognizer(locale: Locale(identifier: "zh-CN"))
        guard let rec, rec.isAvailable else {
            errorMessage = "当前设备语音识别暂时不可用"
            return
        }
        recognizer = rec
        prefixText = currentText.trimmingCharacters(in: .whitespacesAndNewlines)

        do {
            let session = AVAudioSession.sharedInstance()
            try session.setCategory(.record, mode: .measurement, options: .duckOthers)
            try session.setActive(true, options: .notifyOthersOnDeactivation)

            let recognitionRequest = SFSpeechAudioBufferRecognitionRequest()
            recognitionRequest.shouldReportPartialResults = true
            if rec.supportsOnDeviceRecognition {
                recognitionRequest.requiresOnDeviceRecognition = true
            }
            request = recognitionRequest

            let inputNode = audioEngine.inputNode
            let format = inputNode.outputFormat(forBus: 0)
            inputNode.removeTap(onBus: 0)
            inputNode.installTap(onBus: 0, bufferSize: 1024, format: format) { buffer, _ in
                recognitionRequest.append(buffer)
            }

            audioEngine.prepare()
            try audioEngine.start()
            isRecording = true

            task = rec.recognitionTask(with: recognitionRequest) { [weak self] result, error in
                Task { @MainActor in
                    guard let self else { return }
                    if let result {
                        let spoken = result.bestTranscription.formattedString
                        if self.prefixText.isEmpty {
                            onTextChange(spoken)
                        } else {
                            onTextChange("\(self.prefixText) \(spoken)")
                        }
                        if result.isFinal {
                            self.stop()
                        }
                    } else if error != nil {
                        self.stop()
                    }
                }
            }
        } catch {
            stop()
            errorMessage = "无法启动麦克风：\(error.localizedDescription)"
        }
    }

    func stop() {
        if audioEngine.isRunning {
            audioEngine.stop()
            audioEngine.inputNode.removeTap(onBus: 0)
        }
        request?.endAudio()
        request = nil
        task?.cancel()
        task = nil
        isRecording = false
        try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
    }

    private func requestSpeechAuthorization() async -> Bool {
        await withCheckedContinuation { cont in
            SFSpeechRecognizer.requestAuthorization { status in
                cont.resume(returning: status == .authorized)
            }
        }
    }

    private func requestMicrophonePermission() async -> Bool {
        await withCheckedContinuation { cont in
            AVAudioApplication.requestRecordPermission { granted in
                cont.resume(returning: granted)
            }
        }
    }
}
