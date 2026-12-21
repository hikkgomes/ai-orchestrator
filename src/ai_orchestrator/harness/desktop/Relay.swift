import AppKit
import WebKit
import UserNotifications
import AVFoundation
import Speech

// The microphone and audio output belong to this Mac, not the execution host.
final class RelayVoice: NSObject, AVSpeechSynthesizerDelegate {
    private let synthesizer = AVSpeechSynthesizer()
    private var spoken: AVSpeechUtterance?
    private var speechID: String?
    private var dictationID: String?
    private var engine: AVAudioEngine?
    private var request: SFSpeechAudioBufferRecognitionRequest?
    private var task: SFSpeechRecognitionTask?
    private var recognizer: SFSpeechRecognizer?
    private var finishTimer: DispatchWorkItem?
    private var stopping = false
    var emit: ([String: Any]) -> Void = { _ in }

    override init() {
        super.init()
        synthesizer.delegate = self
    }

    private func event(_ type: String, _ id: String, text: String? = nil, error: String? = nil) {
        var value: [String: Any] = ["id": id, "type": type]
        if let text = text { value["text"] = text }
        if let error = error { value["error"] = error }
        emit(value)
    }

    func speak(id: String, text: String, language: String) {
        stopSpeech()
        let utterance = AVSpeechUtterance(string: text)
        utterance.voice = AVSpeechSynthesisVoice(language: language)
        utterance.rate = AVSpeechUtteranceDefaultSpeechRate
        spoken = utterance
        speechID = id
        synthesizer.speak(utterance)
    }

    func stopSpeech(id: String? = nil) {
        if let id = id, speechID != id { return }
        spoken = nil
        speechID = nil
        synthesizer.stopSpeaking(at: .immediate)
    }

    func speechSynthesizer(_ synthesizer: AVSpeechSynthesizer, didFinish utterance: AVSpeechUtterance) {
        DispatchQueue.main.async { [weak self] in self?.speechFinished(utterance) }
    }
    func speechSynthesizer(_ synthesizer: AVSpeechSynthesizer, didCancel utterance: AVSpeechUtterance) {
        DispatchQueue.main.async { [weak self] in self?.speechFinished(utterance) }
    }
    private func speechFinished(_ utterance: AVSpeechUtterance) {
        guard utterance === spoken, let id = speechID else { return }
        spoken = nil
        speechID = nil
        event("speech-ended", id)
    }

    func startDictation(id: String, language: String) {
        cancelDictation()
        stopSpeech()
        dictationID = id
        stopping = false
        // Request permissions only in response to the microphone button.
        SFSpeechRecognizer.requestAuthorization { [weak self] authorization in
            DispatchQueue.main.async {
                guard let self = self, self.dictationID == id else { return }
                guard authorization == .authorized else {
                    self.completeDictation(id: id, error: "Speech recognition access was denied. Allow Relay in System Settings → Privacy & Security → Speech Recognition, or use macOS dictation.")
                    return
                }
                AVCaptureDevice.requestAccess(for: .audio) { [weak self] granted in
                    DispatchQueue.main.async {
                        guard let self = self, self.dictationID == id else { return }
                        guard granted else {
                            self.completeDictation(id: id, error: "Microphone access was denied. Allow Relay in System Settings → Privacy & Security → Microphone.")
                            return
                        }
                        self.beginRecognition(id: id, language: language)
                    }
                }
            }
        }
    }

    private func beginRecognition(id: String, language: String) {
        guard dictationID == id else { return }
        guard let recognizer = SFSpeechRecognizer(locale: Locale(identifier: language)), recognizer.isAvailable else {
            completeDictation(id: id, error: "Speech recognition is unavailable for this language. Choose another speech language or use macOS dictation.")
            return
        }
        let audioEngine = AVAudioEngine()
        let input = audioEngine.inputNode
        let format = input.outputFormat(forBus: 0)
        guard format.sampleRate > 0, format.channelCount > 0 else {
            completeDictation(id: id, error: "No microphone input is available. Check your sound input settings.")
            return
        }
        let audioRequest = SFSpeechAudioBufferRecognitionRequest()
        audioRequest.shouldReportPartialResults = true
        audioRequest.taskHint = .dictation
        if recognizer.supportsOnDeviceRecognition {
            audioRequest.requiresOnDeviceRecognition = true
        }
        self.recognizer = recognizer
        self.request = audioRequest
        self.engine = audioEngine
        input.installTap(onBus: 0, bufferSize: 1024, format: format) { buffer, _ in
            audioRequest.append(buffer)
        }
        task = recognizer.recognitionTask(with: audioRequest) { [weak self] result, error in
            DispatchQueue.main.async {
                guard let self = self, self.dictationID == id else { return }
                if let result = result {
                    self.event("dictation-result", id, text: result.bestTranscription.formattedString)
                    if result.isFinal {
                        self.completeDictation(id: id)
                        return
                    }
                }
                if let error = error {
                    self.completeDictation(id: id, error: self.stopping ? nil : "Speech recognition ended: " + error.localizedDescription)
                }
            }
        }
        do {
            audioEngine.prepare()
            try audioEngine.start()
            event("dictation-ready", id)
        } catch {
            completeDictation(id: id, error: "The microphone could not start: " + error.localizedDescription)
        }
    }

    func stopDictation(id: String) {
        guard dictationID == id, !stopping else { return }
        stopping = true
        guard let request = request else {
            // Permission may still be pending. Do not start recording later.
            completeDictation(id: id)
            return
        }
        stopAudio()
        request.endAudio()
        let timer = DispatchWorkItem { [weak self] in self?.completeDictation(id: id) }
        finishTimer = timer
        DispatchQueue.main.asyncAfter(deadline: .now() + 3, execute: timer)
    }

    private func stopAudio() {
        if let engine = engine {
            engine.stop()
            engine.inputNode.removeTap(onBus: 0)
        }
        engine = nil
    }

    private func completeDictation(id: String, error: String? = nil) {
        guard dictationID == id else { return }
        cancelDictation(id: id)
        event(error == nil ? "dictation-ended" : "dictation-error", id, error: error)
    }

    func cancelDictation(id: String? = nil) {
        if let id = id, dictationID != id { return }
        dictationID = nil
        finishTimer?.cancel()
        finishTimer = nil
        stopAudio()
        task?.cancel()
        request = nil
        task = nil
        recognizer = nil
        stopping = false
    }

    func stopAll() {
        let recording = dictationID
        let playback = speechID
        cancelDictation()
        stopSpeech()
        if let id = recording { event("dictation-ended", id) }
        if let id = playback { event("speech-ended", id) }
    }
}


final class RelayApp: NSObject, NSApplicationDelegate, NSWindowDelegate, WKNavigationDelegate, WKUIDelegate, WKScriptMessageHandler, WKScriptMessageHandlerWithReply, WKDownloadDelegate, UNUserNotificationCenterDelegate, URLSessionTaskDelegate {
    private var window: NSWindow!
    private var webView: WKWebView!
    private var statusItem: NSStatusItem!
    private var trustedOrigin: URL?
    private let voice = RelayVoice()
    private var startupRunning = false
    private var nextConversation: [String: String]?
    private var sessionRefreshReplies: [(Any?, String?) -> Void] = []

    func applicationDidFinishLaunching(_ notification: Notification) {
        buildMenus()
        let configuration = WKWebViewConfiguration()
        configuration.websiteDataStore = .default()
        configuration.userContentController.add(self, name: "relayDesktop")
        configuration.userContentController.addScriptMessageHandler(self, contentWorld: .page, name: "relayDesktopRequests")
        configuration.userContentController.addUserScript(WKUserScript(source: """
            Object.defineProperty(window, 'relayDesktop', {value: Object.freeze({
              notify: payload => window.webkit.messageHandlers.relayDesktop.postMessage({...payload, action:'notify'}),
              requestNotifications: () => window.webkit.messageHandlers.relayDesktopRequests.postMessage({action:'requestNotifications'}),
              refreshSession: () => window.webkit.messageHandlers.relayDesktopRequests.postMessage({action:'refreshSession'}),
              copyText: text => window.webkit.messageHandlers.relayDesktopRequests.postMessage({action:'copyText', text}),
              voice: options => window.webkit.messageHandlers.relayDesktopRequests.postMessage({...options, action:'voice'}),
              pickFolder: options => window.webkit.messageHandlers.relayDesktopRequests.postMessage({...options, action:'pickFolder'}),
              setBadge: count => window.webkit.messageHandlers.relayDesktop.postMessage({action:'badge', count}),
              openExternal: url => window.webkit.messageHandlers.relayDesktop.postMessage({action:'openExternal', url}),
              version: '3'
            }), writable:false});
            """, injectionTime: .atDocumentStart, forMainFrameOnly: true))
        webView = WKWebView(frame: .zero, configuration: configuration)
        voice.emit = { [weak self] detail in
            guard let self = self, self.trusted(self.webView.url) else { return }
            self.webView.callAsyncJavaScript(
                "window.dispatchEvent(new CustomEvent('relay-voice', {detail: detail})); return true;",
                arguments: ["detail": detail], in: nil, in: .page, completionHandler: { _ in })
        }
        webView.navigationDelegate = self
        webView.uiDelegate = self
        webView.allowsBackForwardNavigationGestures = true
        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1180, height: 820),
                          styleMask: [.titled, .closable, .miniaturizable, .resizable],
                          backing: .buffered, defer: false)
        window.title = "Relay"
        window.minSize = NSSize(width: 720, height: 500)
        window.isReleasedWhenClosed = false
        window.delegate = self
        window.contentView = webView
        window.setFrameAutosaveName("RelayWorkspace")
        window.center()
        showWindow()
        UNUserNotificationCenter.current().delegate = self
        connect()
    }

    private func buildMenus() {
        let menu = NSMenu()
        let appMenuItem = NSMenuItem()
        menu.addItem(appMenuItem)
        let appMenu = NSMenu()
        appMenu.addItem(withTitle: "About Relay", action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)), keyEquivalent: "")
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "Enable Notifications…", action: #selector(requestNotifications), keyEquivalent: "")
        appMenu.addItem(withTitle: "Reconnect", action: #selector(connect), keyEquivalent: "r")
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "Hide Relay", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
        appMenu.addItem(withTitle: "Quit Relay", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        appMenuItem.submenu = appMenu
        let editItem = NSMenuItem()
        menu.addItem(editItem)
        let edit = NSMenu(title: "Edit")
        edit.addItem(withTitle: "Undo", action: Selector(("undo:")), keyEquivalent: "z")
        edit.addItem(withTitle: "Redo", action: Selector(("redo:")), keyEquivalent: "Z")
        edit.addItem(.separator())
        edit.addItem(withTitle: "Cut", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        edit.addItem(withTitle: "Copy", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        edit.addItem(withTitle: "Paste", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        edit.addItem(withTitle: "Select All", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        editItem.submenu = edit
        let windowItem = NSMenuItem()
        menu.addItem(windowItem)
        let windows = NSMenu(title: "Window")
        windows.addItem(withTitle: "Show Relay", action: #selector(showWindow), keyEquivalent: "1")
        windows.addItem(withTitle: "Minimise", action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m")
        windows.addItem(withTitle: "Close Window", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        windowItem.submenu = windows
        NSApp.windowsMenu = windows
        NSApp.mainMenu = menu
        statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
        statusItem.button?.image = NSImage(systemSymbolName: "arrow.triangle.branch", accessibilityDescription: "Relay")
        let statusMenu = NSMenu()
        statusMenu.addItem(withTitle: "Open Relay", action: #selector(showWindow), keyEquivalent: "")
        statusMenu.addItem(withTitle: "Reconnect", action: #selector(connect), keyEquivalent: "")
        statusMenu.addItem(.separator())
        statusMenu.addItem(withTitle: "Quit Relay", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "")
        statusItem.menu = statusMenu
        for item in appMenu.items + windows.items + statusMenu.items where item.action == #selector(connect) || item.action == #selector(showWindow) || item.action == #selector(requestNotifications) {
            item.target = self
        }
    }

    @objc private func showWindow() {
        window?.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        NSApp.dockTile.badgeLabel = nil
    }

    @objc private func connect() {
        guard !startupRunning else { return }
        startupRunning = true
        if trustedOrigin == nil {
            webView.loadHTMLString("<html><meta name='color-scheme' content='light dark'><body style='font:16px -apple-system;padding:40px'>Connecting to Relay…</body></html>", baseURL: nil)
        }
        DispatchQueue.global(qos: .userInitiated).async {
            do {
                let url = try self.desktopURL(startService: true)
                DispatchQueue.main.async {
                    self.trustedOrigin = URL(string: "\(url.scheme!)://\(url.host!.contains(":") ? "[\(url.host!)]" : url.host!):\(url.port ?? 80)")
                    self.startupRunning = false
                    self.webView.load(URLRequest(url: url))
                }
            } catch {
                DispatchQueue.main.async {
                    self.startupRunning = false
                    self.showError("Relay could not connect to its background service. Your work is preserved. Choose Reconnect to try again.")
                }
            }
        }
    }

    private func desktopURL(startService: Bool) throws -> URL {
        guard let resource = Bundle.main.url(forResource: "RelayConfig", withExtension: "plist"),
              let config = try PropertyListSerialization.propertyList(from: Data(contentsOf: resource), format: nil) as? [String: String],
              let python = config["python"], let directory = config["dataDirectory"] else { throw RelayError.configuration }
        let process = Process()
        process.executableURL = URL(fileURLWithPath: python)
        var args = ["-m", "ai_orchestrator.harness.cli", "--data-dir", directory]
        if let path = config["configPath"] { args += ["--config", path] }
        args += ["desktop-url"]
        if startService { args += ["--start-service"] }
        process.arguments = args
        let output = Pipe()
        process.standardOutput = output
        process.standardError = FileHandle.nullDevice
        try process.run()
        let deadline = DispatchWorkItem { if process.isRunning { process.terminate() } }
        DispatchQueue.global().asyncAfter(deadline: .now() + 30, execute: deadline)
        defer { deadline.cancel() }
        let data = output.fileHandleForReading.readDataToEndOfFile()
        process.waitUntilExit()
        guard process.terminationStatus == 0, let text = String(data: data, encoding: .utf8),
              let url = URL(string: text.trimmingCharacters(in: .whitespacesAndNewlines)),
              url.scheme == "http", ["127.0.0.1", "localhost", "::1"].contains(url.host ?? ""),
              url.user == nil, url.password == nil else { throw RelayError.connection }
        return url
    }

    private func refreshSession(replyHandler: @escaping (Any?, String?) -> Void) {
        sessionRefreshReplies.append(replyHandler)
        guard sessionRefreshReplies.count == 1 else { return }
        DispatchQueue.global(qos: .userInitiated).async {
            do {
                let credentialURL = try self.desktopURL(startService: false)
                var fragment = URLComponents()
                fragment.query = credentialURL.fragment
                guard let token = fragment.queryItems?.first(where: { $0.name == "token" })?.value, token.count >= 32 else { throw RelayError.connection }
                DispatchQueue.main.async {
                    guard self.trusted(credentialURL), self.trusted(self.webView.url), let origin = self.trustedOrigin else {
                        self.finishSessionRefresh(false); return
                    }
                    let url = origin.appendingPathComponent("api/session")
                    var request = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 10)
                    request.httpMethod = "POST"
                    request.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
                    let configuration = URLSessionConfiguration.ephemeral
                    configuration.httpCookieStorage = nil
                    configuration.httpShouldSetCookies = false
                    configuration.urlCache = nil
                    let session = URLSession(configuration: configuration, delegate: self, delegateQueue: nil)
                    session.dataTask(with: request) { data, response, error in
                        session.finishTasksAndInvalidate()
                        DispatchQueue.main.async {
                            guard error == nil, let response = response as? HTTPURLResponse, response.statusCode == 200,
                                  response.url == url, self.trusted(url), self.trusted(self.webView.url),
                                  let data = data, let payload = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                                  payload["authenticated"] as? Bool == true else {
                                self.finishSessionRefresh(false); return
                            }
                            let headers = response.allHeaderFields.reduce(into: [String: String]()) { result, item in
                                if let key = item.key as? String, let value = item.value as? String { result[key] = value }
                            }
                            guard let cookie = HTTPCookie.cookies(withResponseHeaderFields: headers, for: url).first(where: {
                                $0.name == "harness_session" && $0.domain == url.host && $0.path == "/api" && $0.isHTTPOnly && ($0.expiresDate ?? .distantPast) > Date()
                            }) else { self.finishSessionRefresh(false); return }
                            self.webView.configuration.websiteDataStore.httpCookieStore.setCookie(cookie) {
                                DispatchQueue.main.async { self.finishSessionRefresh(true) }
                            }
                        }
                    }.resume()
                }
            } catch {
                DispatchQueue.main.async { self.finishSessionRefresh(false) }
            }
        }
    }

    private func finishSessionRefresh(_ authenticated: Bool) {
        let replies = sessionRefreshReplies
        sessionRefreshReplies.removeAll()
        for reply in replies { reply(["authenticated": authenticated], nil) }
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse, newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void) {
        // The private bearer credential never follows redirects, including local ones.
        completionHandler(nil)
    }

    private func trusted(_ url: URL?) -> Bool {
        guard let url = url, let origin = trustedOrigin else { return false }
        return url.scheme == origin.scheme && url.host == origin.host && (url.port ?? 80) == origin.port
    }

    private func showError(_ message: String) {
        let alert = NSAlert()
        alert.messageText = "Relay"
        alert.informativeText = message
        alert.addButton(withTitle: "OK")
        alert.beginSheetModal(for: window)
    }

    @objc private func requestNotifications() {
        UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound, .badge]) { _, _ in }
    }

    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage, replyHandler: @escaping (Any?, String?) -> Void) {
        guard message.frameInfo.isMainFrame, trusted(message.frameInfo.request.url),
              let value = message.body as? [String: Any], let action = value["action"] as? String else {
            replyHandler(nil, "The request did not come from Relay's workspace."); return
        }
        if action == "voice" {
            guard let command = value["command"] as? String,
                  let id = value["id"] as? String, id.count <= 80,
                  id.range(of: "^voice-[a-z0-9-]+$", options: .regularExpression) != nil else {
                replyHandler(nil, "Invalid voice request."); return
            }
            let language = value["language"] as? String ?? Locale.current.identifier
            guard language.count <= 48, language.range(of: "^[A-Za-z0-9_-]+$", options: .regularExpression) != nil else {
                replyHandler(nil, "Invalid speech language."); return
            }
            switch command {
            case "speak":
                guard let text = value["text"] as? String, !text.isEmpty, text.utf8.count <= 1_000_000 else {
                    replyHandler(nil, "This reply is too long to read aloud."); return
                }
                voice.speak(id: id, text: text, language: language)
            case "stopSpeech": voice.stopSpeech(id: id)
            case "startDictation":
                guard window.isVisible, !window.isMiniaturized, NSApp.isActive else {
                    replyHandler(nil, "Open the Relay window to use the microphone."); return
                }
                voice.startDictation(id: id, language: language)
            case "stopDictation": voice.stopDictation(id: id)
            case "cancelDictation": voice.cancelDictation(id: id)
            default: replyHandler(nil, "Unsupported voice request."); return
            }
            replyHandler(["ok": true], nil)
        } else if action == "copyText" {
            guard let text = value["text"] as? String else { replyHandler(nil, "No text to copy."); return }
            let board = NSPasteboard.general
            board.clearContents()
            if board.setString(text, forType: .string) { replyHandler(["ok": true], nil) }
            else { replyHandler(nil, "The text could not be copied.") }
        } else if action == "refreshSession" {
            refreshSession(replyHandler: replyHandler)
        } else if action == "requestNotifications" {
            UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound, .badge]) { granted, error in
                DispatchQueue.main.async {
                    var result: [String: Any] = ["authorized": granted]
                    if let error = error { result["error"] = error.localizedDescription }
                    replyHandler(result, nil)
                }
            }
        } else if action == "pickFolder" {
            let purpose = value["purpose"] as? String ?? "open"
            guard ["open", "parent"].contains(purpose) else { replyHandler(nil, "Choose a project folder or parent folder."); return }
            let panel = NSOpenPanel()
            panel.canChooseDirectories = true
            panel.canChooseFiles = false
            panel.allowsMultipleSelection = false
            panel.canCreateDirectories = purpose == "parent"
            panel.message = purpose == "parent" ? "Choose where to create your new project" : "Choose a project folder for Relay"
            if let path = value["initialPath"] as? String, path.hasPrefix("/") {
                panel.directoryURL = URL(fileURLWithPath: path, isDirectory: true)
            } else {
                let git = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Git", isDirectory: true)
                panel.directoryURL = FileManager.default.fileExists(atPath: git.path) ? git : FileManager.default.homeDirectoryForCurrentUser
            }
            panel.beginSheetModal(for: window) { response in
                if response == .OK, let url = panel.url {
                    replyHandler(["status": "selected", "path": url.path], nil)
                } else {
                    replyHandler(["status": "cancelled"], nil)
                }
            }
        } else {
            replyHandler(nil, "Unsupported desktop request.")
        }
    }

    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        guard message.frameInfo.isMainFrame, trusted(message.frameInfo.request.url),
              let value = message.body as? [String: Any], let action = value["action"] as? String else { return }
        if action == "requestNotifications" { requestNotifications(); return }
        if action == "badge" {
            let count = max(0, min(value["count"] as? Int ?? 0, 999))
            NSApp.dockTile.badgeLabel = count == 0 ? nil : String(count)
        } else if action == "openExternal", let text = value["url"] as? String, let url = URL(string: text), ["http", "https", "mailto"].contains(url.scheme ?? "") {
            NSWorkspace.shared.open(url)
        } else if action == "notify", let title = value["title"] as? String {
            let content = UNMutableNotificationContent()
            content.title = String(title.prefix(160))
            content.body = String((value["body"] as? String ?? "").prefix(600))
            content.sound = .default
            content.userInfo = ["conversationId": String((value["conversationId"] as? String ?? "").prefix(160)),
                                "nodeId": String((value["nodeId"] as? String ?? "local").prefix(48)),
                                "taskId": String((value["taskId"] as? String ?? "").prefix(160))]
            let identifier = String((value["tag"] as? String ?? UUID().uuidString).prefix(160))
            UNUserNotificationCenter.current().add(UNNotificationRequest(identifier: identifier, content: content, trigger: nil))
        }
    }

    func userNotificationCenter(_ center: UNUserNotificationCenter, willPresent notification: UNNotification, withCompletionHandler completionHandler: @escaping (UNNotificationPresentationOptions) -> Void) {
        // The frontend suppresses the visible chat; other sessions still notify.
        completionHandler([.banner, .sound])
    }

    func userNotificationCenter(_ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse, withCompletionHandler completionHandler: @escaping () -> Void) {
        let info = response.notification.request.content.userInfo
        DispatchQueue.main.async {
            self.nextConversation = ["conversationId": info["conversationId"] as? String ?? "",
                                     "nodeId": info["nodeId"] as? String ?? "local",
                                     "taskId": info["taskId"] as? String ?? ""]
            self.showWindow()
            self.openPendingConversation()
        }
        completionHandler()
    }

    private func openPendingConversation() {
        guard let info = nextConversation, trusted(webView.url), let data = try? JSONSerialization.data(withJSONObject: info), let json = String(data: data, encoding: .utf8) else { return }
        webView.evaluateJavaScript("window.dispatchEvent(new CustomEvent('relay-open-conversation',{detail:\(json)}));") { _, _ in }
        nextConversation = nil
    }

    func webView(_ webView: WKWebView, didStartProvisionalNavigation navigation: WKNavigation!) { voice.stopAll() }
    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) { openPendingConversation() }

    func webView(_ webView: WKWebView, decidePolicyFor navigationAction: WKNavigationAction, decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let url = navigationAction.request.url else { decisionHandler(.cancel); return }
        if trusted(url) || url.scheme == "about" || url.scheme == "blob" {
            decisionHandler(navigationAction.shouldPerformDownload ? .download : .allow)
        } else {
            if navigationAction.navigationType == .linkActivated, ["http", "https", "mailto"].contains(url.scheme ?? "") { NSWorkspace.shared.open(url) }
            decisionHandler(.cancel)
        }
    }

    func webView(_ webView: WKWebView, decidePolicyFor navigationResponse: WKNavigationResponse, decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void) {
        decisionHandler(navigationResponse.canShowMIMEType ? .allow : .download)
    }

    func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration, for navigationAction: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
        guard let url = navigationAction.request.url else { return nil }
        if trusted(url) {
            let attachment = url.path.range(of: "^/api/(?:nodes/[a-z][a-z0-9_-]{0,47}/)?attachments/[a-f0-9]{32}/content$", options: .regularExpression) != nil
            if attachment {
                // Keep authenticated attachment requests in this web view's cookie store.
                webView.startDownload(using: navigationAction.request) { [weak self] download in download.delegate = self }
            } else {
                webView.load(navigationAction.request)
            }
        } else if ["http", "https", "mailto"].contains(url.scheme ?? "") {
            NSWorkspace.shared.open(url)
        }
        return nil
    }

    func webView(_ webView: WKWebView, runOpenPanelWith parameters: WKOpenPanelParameters, initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping ([URL]?) -> Void) {
        guard trusted(frame.request.url) else { completionHandler(nil); return }
        let panel = NSOpenPanel()
        panel.allowsMultipleSelection = parameters.allowsMultipleSelection
        panel.canChooseDirectories = parameters.allowsDirectories
        panel.canChooseFiles = !parameters.allowsDirectories
        panel.beginSheetModal(for: window) { response in completionHandler(response == .OK ? panel.urls : nil) }
    }

    func webView(_ webView: WKWebView, runJavaScriptAlertPanelWithMessage message: String, initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping () -> Void) {
        guard trusted(frame.request.url) else { completionHandler(); return }
        let alert = NSAlert()
        alert.messageText = "Relay"
        alert.informativeText = message
        alert.beginSheetModal(for: window) { _ in completionHandler() }
    }

    func webView(_ webView: WKWebView, runJavaScriptConfirmPanelWithMessage message: String, initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping (Bool) -> Void) {
        guard trusted(frame.request.url) else { completionHandler(false); return }
        let alert = NSAlert()
        alert.messageText = "Relay"
        alert.informativeText = message
        alert.addButton(withTitle: "Continue")
        alert.addButton(withTitle: "Cancel")
        alert.beginSheetModal(for: window) { response in completionHandler(response == .alertFirstButtonReturn) }
    }

    func webView(_ webView: WKWebView, navigationAction: WKNavigationAction, didBecome download: WKDownload) { download.delegate = self }
    func webView(_ webView: WKWebView, navigationResponse: WKNavigationResponse, didBecome download: WKDownload) { download.delegate = self }
    func download(_ download: WKDownload, decideDestinationUsing response: URLResponse, suggestedFilename: String, completionHandler: @escaping (URL?) -> Void) {
        let panel = NSSavePanel()
        panel.nameFieldStringValue = URL(fileURLWithPath: suggestedFilename).lastPathComponent
        panel.directoryURL = FileManager.default.urls(for: .downloadsDirectory, in: .userDomainMask).first
        panel.beginSheetModal(for: window) { result in completionHandler(result == .OK ? panel.url : nil) }
    }
    func download(_ download: WKDownload, didFailWithError error: Error, resumeData: Data?) { showError("The download did not finish. You can try it again from the conversation.") }
    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
        voice.stopAll()
        // Restore the page without treating a WebKit crash as an explicit unlock.
        if let origin = trustedOrigin { webView.load(URLRequest(url: origin)) } else { connect() }
    }
    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool { showWindow(); return true }
    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { false }
    func windowDidMiniaturize(_ notification: Notification) { voice.stopAll() }
    func applicationDidHide(_ notification: Notification) { voice.stopAll() }
    func applicationWillTerminate(_ notification: Notification) { voice.stopAll() }
    func windowShouldClose(_ sender: NSWindow) -> Bool { voice.stopAll(); sender.orderOut(nil); return false }
}

enum RelayError: Error { case configuration, connection }

let application = NSApplication.shared
let delegate = RelayApp()
application.delegate = delegate
application.setActivationPolicy(.regular)
application.run()
