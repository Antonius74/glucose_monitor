import Foundation
import SwiftUI

enum APIError: LocalizedError, Equatable {
    case invalidURL
    case invalidResponse
    case httpError(statusCode: Int, message: String)
    case backendError(String)

    var errorDescription: String? {
        switch self {
        case .invalidURL:
            return "URL del server non valido (usa http:// o https://)."
        case .invalidResponse:
            return "Risposta del server non valida."
        case .httpError(let statusCode, let message):
            return message.isEmpty ? "Errore HTTP \(statusCode)" : "HTTP \(statusCode): \(message)"
        case .backendError(let message):
            return message
        }
    }
}

@MainActor
final class APIClient: ObservableObject {
    @AppStorage("serverURL") var serverURL: String = "http://127.0.0.1:8000"

    @Published var dashboard: DashboardResponse?
    @Published var prediction: PredictionResponse?
    @Published var analytics: AnalyticsResponse?
    @Published var analyticsError: String?
    @Published var ollamaModels: [OllamaModel] = []
    @Published var ollamaAvailable: Bool = false
    @Published var ollamaError: String?
    @Published var selectedModel: String = "gemma4:31b-cloud"
    @Published var chatMessages: [ChatMessage] = [
        ChatMessage(
            role: "assistant",
            content: "Ciao Antonio! Sono GlucoAI su iOS. Chiedimi consigli su pasti, orari dell'insulina o sul tuo trend glicemico.",
            model: nil
        )
    ]
    @Published var isStreamingChat = false
    @Published var lastError: String?
    @Published private(set) var hasLoadedHistory = false

    private let session: URLSession
    private let serverURLOverride: String?
    private var timer: Timer?
    private var isLoadingHistory = false

    init(session: URLSession = .shared, serverURLOverride: String? = nil) {
        self.session = session
        self.serverURLOverride = serverURLOverride
    }

    static func normalizeServerURL(_ raw: String) -> String {
        var trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        while trimmed.hasSuffix("/") {
            trimmed.removeLast()
            trimmed = trimmed.trimmingCharacters(in: .whitespacesAndNewlines)
        }
        if var comps = URLComponents(string: trimmed), comps.scheme != nil {
            comps.query = nil
            comps.fragment = nil
            var cleanPath = comps.path
            while cleanPath.hasSuffix("/") || cleanPath.last?.isWhitespace == true {
                cleanPath.removeLast()
            }
            comps.path = cleanPath
            if let rebuilt = comps.string {
                trimmed = rebuilt
            }
        }
        while trimmed.hasSuffix("/") {
            trimmed.removeLast()
            trimmed = trimmed.trimmingCharacters(in: .whitespacesAndNewlines)
        }
        return trimmed
    }

    var normalizedServerURL: String {
        Self.normalizeServerURL(serverURLOverride ?? serverURL)
    }

    static func extractErrorMessage(from data: Data, statusCode: Int) -> String {
        if let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] {
            if let detail = obj["detail"] as? String, !detail.isEmpty {
                return detail
            }
            if let details = obj["detail"] as? [[String: Any]] {
                let messages = details.compactMap { item -> String? in
                    guard let msg = item["msg"] as? String, !msg.isEmpty else { return nil }
                    if let loc = item["loc"] as? [Any], let lastLoc = loc.last {
                        return "\(lastLoc): \(msg)"
                    }
                    return msg
                }
                if !messages.isEmpty {
                    return messages.joined(separator: "; ")
                }
            }
            if let err = obj["error"] as? String, !err.isEmpty {
                return err
            }
        }
        if let text = String(data: data, encoding: .utf8)?
            .trimmingCharacters(in: .whitespacesAndNewlines),
           !text.isEmpty {
            return String(text.prefix(240))
        }
        return "Errore HTTP \(statusCode)"
    }

    static func appleWatchSyncPayload(
        hr: Int? = nil,
        hrv: Int? = nil,
        steps: Int? = nil,
        calories: Int? = nil,
        sleepHours: Double? = nil
    ) -> [String: Any] {
        var body: [String: Any] = ["provider": "apple_watch"]
        if let hr, (30...220).contains(hr) {
            body["heart_rate"] = hr
        }
        if let hrv, (5...200).contains(hrv) {
            body["hrv"] = hrv
        }
        if let steps, (0...100_000).contains(steps) {
            body["steps"] = steps
        }
        if let calories, (0...10_000).contains(calories) {
            body["active_calories"] = calories
        }
        if let sleepHours, sleepHours.isFinite, (0.0...24.0).contains(sleepHours) {
            body["sleep_hours"] = sleepHours
        }
        return body
    }

    func startAutoRefresh() {
        timer?.invalidate()
        timer = Timer.scheduledTimer(withTimeInterval: 30, repeats: true) { [weak self] _ in
            Task { await self?.refreshAll() }
        }
    }

    func refreshAll() async {
        async let dashResult: Result<DashboardResponse, Error> = {
            do { return .success(try await fetch("/api/dashboard?hours=24")) }
            catch { return .failure(error) }
        }()
        async let predResult: Result<PredictionResponse, Error> = {
            do { return .success(try await fetch("/api/predict?horizon=120")) }
            catch { return .failure(error) }
        }()
        async let anResult: Result<AnalyticsResult, Error> = {
            do { return .success(try await fetch("/api/analytics?days=14")) }
            catch { return .failure(error) }
        }()

        let (dRes, pRes, aRes) = await (dashResult, predResult, anResult)

        var coreErrors: [String] = []
        switch dRes {
        case .success(let dash):
            self.dashboard = dash
        case .failure(let err):
            coreErrors.append(err.localizedDescription)
        }

        switch pRes {
        case .success(let pred):
            self.prediction = pred
        case .failure(let err):
            coreErrors.append(err.localizedDescription)
        }

        switch aRes {
        case .success(.metrics(let an)):
            self.analytics = an
            self.analyticsError = nil
        case .success(.unavailable(let msg)):
            self.analytics = nil
            self.analyticsError = msg
        case .failure(let err):
            self.analyticsError = err.localizedDescription
        }

        self.lastError = coreErrors.isEmpty
            ? nil
            : "Connessione backend: \(coreErrors.joined(separator: " | "))"
    }

    func loadModels() async {
        do {
            let res: OllamaModelsResponse = try await fetch("/api/ollama/models")
            self.ollamaModels = res.models
            self.ollamaAvailable = res.available
            self.ollamaError = res.available ? nil : (res.error ?? "Ollama locale non raggiungibile.")
            if let first = res.models.first,
               !res.models.contains(where: { $0.name == selectedModel }) {
                self.selectedModel = first.name
            }
        } catch {
            self.ollamaAvailable = false
            self.ollamaModels = []
            self.ollamaError = error.localizedDescription
        }
    }

    @discardableResult
    func triggerSimulatedReading(refreshAfter: Bool = true) async -> Bool {
        lastError = nil
        do {
            try await postEmpty("/api/ingest")
            if refreshAfter {
                await refreshAll()
            }
            return true
        } catch {
            lastError = error.localizedDescription
            return false
        }
    }

    @discardableResult
    func ingestGlucose(_ value: Double, source: String = "ios_healthkit", refreshAfter: Bool = true) async -> Bool {
        lastError = nil
        let body: [String: Any] = ["glucose": value, "source": source]
        do {
            try await postJSON("/api/ingest", body: body)
            if refreshAfter {
                await refreshAll()
            }
            return true
        } catch {
            lastError = error.localizedDescription
            return false
        }
    }

    @discardableResult
    func logEvent(
        type: String,
        title: String,
        carbs: Double = 0,
        insulin: Double = 0,
        duration: Int = 0,
        refreshAfter: Bool = true
    ) async -> Bool {
        lastError = nil
        let body: [String: Any] = [
            "event_type": type,
            "title": title,
            "carbs": carbs,
            "insulin_units": insulin,
            "duration_min": duration
        ]
        do {
            try await postJSON("/api/events", body: body)
            if refreshAfter {
                await refreshAll()
            }
            return true
        } catch {
            lastError = error.localizedDescription
            return false
        }
    }

    @discardableResult
    func syncAppleWatch(
        hr: Int? = nil,
        hrv: Int? = nil,
        steps: Int? = nil,
        calories: Int? = nil,
        sleepHours: Double? = nil,
        refreshAfter: Bool = true
    ) async -> Bool {
        lastError = nil
        let body = Self.appleWatchSyncPayload(
            hr: hr,
            hrv: hrv,
            steps: steps,
            calories: calories,
            sleepHours: sleepHours
        )
        do {
            try await postJSON("/api/devices/sync", body: body)
            if refreshAfter {
                await refreshAll()
            }
            return true
        } catch {
            lastError = error.localizedDescription
            return false
        }
    }

    @discardableResult
    func askLLMForAnomaly(_ anomalyId: Int) async -> Bool {
        lastError = nil
        let body: [String: Any] = ["model": selectedModel]
        do {
            let respData = try await postJSONReturningData("/api/anomalies/\(anomalyId)/ask-llm", body: body)
            if let json = try? JSONSerialization.jsonObject(with: respData) as? [String: Any],
               let q = json["question"] as? String, !q.isEmpty {
                chatMessages.append(ChatMessage(role: "assistant", content: q, model: selectedModel))
            }
            return true
        } catch {
            lastError = error.localizedDescription
            return false
        }
    }

    @discardableResult
    func acknowledgeAnomaly(
        _ anomalyId: Int,
        userFeedback: String = "Verificato da app iOS",
        refreshAfter: Bool = true
    ) async -> Bool {
        lastError = nil
        let body: [String: Any] = ["user_feedback": userFeedback]
        do {
            try await postJSON("/api/anomalies/\(anomalyId)/ack", body: body)
            if refreshAfter {
                await refreshAll()
            }
            return true
        } catch {
            lastError = error.localizedDescription
            return false
        }
    }

    func loadChatHistory(force: Bool = false) async {
        guard !isStreamingChat, !isLoadingHistory else { return }
        if hasLoadedHistory && !force { return }
        isLoadingHistory = true
        defer { isLoadingHistory = false }
        do {
            let res: ChatHistoryResponse = try await fetch("/api/assistant/history")
            guard !isStreamingChat else { return }
            if !res.messages.isEmpty {
                self.chatMessages = res.messages.map {
                    ChatMessage(role: $0.role, content: $0.content, model: $0.model)
                }
            }
            self.hasLoadedHistory = true
        } catch {
            // Keep existing greeting if initial history load fails
        }
    }

    @discardableResult
    func clearChatHistory() async -> Bool {
        guard !isStreamingChat else { return false }
        lastError = nil
        do {
            try await deleteEmpty("/api/assistant/history")
            guard !isStreamingChat else { return false }
            self.chatMessages = []
            self.hasLoadedHistory = true
            return true
        } catch {
            lastError = error.localizedDescription
            return false
        }
    }

    private func updateChatMessage(id: UUID, content: String) {
        if let idx = chatMessages.firstIndex(where: { $0.id == id }) {
            chatMessages[idx].content = content
        }
    }

    func sendChat(_ text: String) async {
        guard !isStreamingChat else { return }
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }

        let modelName = selectedModel.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !modelName.isEmpty else {
            lastError = "Seleziona un modello Ollama."
            return
        }

        let url: URL
        do {
            url = try makeURL("/api/assistant/chat/stream")
        } catch {
            lastError = error.localizedDescription
            return
        }

        chatMessages.append(ChatMessage(role: "user", content: trimmed, model: nil))
        let assistantID = UUID()
        chatMessages.append(ChatMessage(id: assistantID, role: "assistant", content: "...", model: modelName))
        isStreamingChat = true
        defer { isStreamingChat = false }

        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try? JSONSerialization.data(withJSONObject: [
            "model": modelName,
            "message": trimmed
        ])

        var full = ""
        do {
            let (bytes, response) = try await session.bytes(for: req)
            guard let http = response as? HTTPURLResponse else {
                updateChatMessage(id: assistantID, content: "Errore: risposta non valida dal server.")
                return
            }

            if !(200..<300).contains(http.statusCode) {
                var errData = Data()
                for try await byte in bytes {
                    errData.append(byte)
                }
                let msg = Self.extractErrorMessage(from: errData, statusCode: http.statusCode)
                updateChatMessage(id: assistantID, content: "Errore: \(msg)")
                lastError = msg
                return
            }

            var streamError: String?
            for try await line in bytes.lines {
                guard line.hasPrefix("data:") else { continue }
                let jsonStr = line.dropFirst(5).trimmingCharacters(in: .whitespaces)
                guard !jsonStr.isEmpty,
                      let d = jsonStr.data(using: .utf8),
                      let obj = try? JSONSerialization.jsonObject(with: d) as? [String: Any] else {
                    continue
                }
                if let tok = obj["token"] as? String, !tok.isEmpty {
                    full += tok
                    updateChatMessage(id: assistantID, content: full)
                } else if let err = obj["error"] as? String, !err.isEmpty {
                    streamError = err
                    let content = full.isEmpty ? err : "\(full)\n\nErrore: \(err)"
                    updateChatMessage(id: assistantID, content: content)
                }
            }

            if streamError == nil && full.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                updateChatMessage(id: assistantID, content: "Nessuna risposta dal modello AI.")
            }
        } catch {
            let content = full.isEmpty
                ? "Errore streaming: \(error.localizedDescription)"
                : "\(full)\n\nErrore streaming: \(error.localizedDescription)"
            updateChatMessage(id: assistantID, content: content)
        }
    }

    // MARK: - Networking Primitives

    private func makeURL(_ path: String) throws -> URL {
        let base = normalizedServerURL
        guard !base.isEmpty,
              let comps = URLComponents(string: "\(base)\(path)"),
              let scheme = comps.scheme?.lowercased(),
              (scheme == "http" || scheme == "https"),
              let host = comps.host, !host.isEmpty,
              let url = comps.url else {
            throw APIError.invalidURL
        }
        return url
    }

    private func fetch<T: Decodable>(_ path: String) async throws -> T {
        let url = try makeURL(path)
        let (data, response) = try await session.data(from: url)
        guard let http = response as? HTTPURLResponse else {
            throw APIError.invalidResponse
        }
        guard (200..<300).contains(http.statusCode) else {
            throw APIError.httpError(
                statusCode: http.statusCode,
                message: Self.extractErrorMessage(from: data, statusCode: http.statusCode)
            )
        }
        return try JSONDecoder().decode(T.self, from: data)
    }

    private func postEmpty(_ path: String) async throws {
        let url = try makeURL(path)
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        let (data, response) = try await session.data(for: req)
        guard let http = response as? HTTPURLResponse else {
            throw APIError.invalidResponse
        }
        guard (200..<300).contains(http.statusCode) else {
            throw APIError.httpError(
                statusCode: http.statusCode,
                message: Self.extractErrorMessage(from: data, statusCode: http.statusCode)
            )
        }
    }

    private func postJSON(_ path: String, body: [String: Any]) async throws {
        _ = try await postJSONReturningData(path, body: body)
    }

    private func postJSONReturningData(_ path: String, body: [String: Any]) async throws -> Data {
        let url = try makeURL(path)
        let data = try JSONSerialization.data(withJSONObject: body)
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = data
        let (respData, response) = try await session.data(for: req)
        guard let http = response as? HTTPURLResponse else {
            throw APIError.invalidResponse
        }
        guard (200..<300).contains(http.statusCode) else {
            throw APIError.httpError(
                statusCode: http.statusCode,
                message: Self.extractErrorMessage(from: respData, statusCode: http.statusCode)
            )
        }
        return respData
    }

    private func deleteEmpty(_ path: String) async throws {
        let url = try makeURL(path)
        var req = URLRequest(url: url)
        req.httpMethod = "DELETE"
        let (data, response) = try await session.data(for: req)
        guard let http = response as? HTTPURLResponse else {
            throw APIError.invalidResponse
        }
        guard (200..<300).contains(http.statusCode) else {
            throw APIError.httpError(
                statusCode: http.statusCode,
                message: Self.extractErrorMessage(from: data, statusCode: http.statusCode)
            )
        }
    }
}
