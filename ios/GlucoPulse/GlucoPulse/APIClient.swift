import Foundation
import SwiftUI

@MainActor
final class APIClient: ObservableObject {
    @AppStorage("serverURL") var serverURL: String = "http://127.0.0.1:8000"

    @Published var dashboard: DashboardResponse?
    @Published var prediction: PredictionResponse?
    @Published var analytics: AnalyticsResponse?
    @Published var ollamaModels: [OllamaModel] = []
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

    private var timer: Timer?

    func startAutoRefresh() {
        timer?.invalidate()
        timer = Timer.scheduledTimer(withTimeInterval: 30, repeats: true) { [weak self] _ in
            Task { await self?.refreshAll() }
        }
    }

    func refreshAll() async {
        lastError = nil
        do {
            async let d: DashboardResponse = fetch("/api/dashboard?hours=24")
            async let p: PredictionResponse = fetch("/api/predict?horizon=120")
            async let a: AnalyticsResponse = fetch("/api/analytics?days=14")
            let (dash, pred, an) = try await (d, p, a)
            self.dashboard = dash
            self.prediction = pred
            self.analytics = an
        } catch {
            self.lastError = "Connessione backend: \(error.localizedDescription)"
        }
    }

    func loadModels() async {
        do {
            let res: OllamaModelsResponse = try await fetch("/api/ollama/models")
            self.ollamaModels = res.models
            if let first = res.models.first {
                self.selectedModel = first.name
            }
        } catch {}
    }

    func triggerSimulatedReading() async {
        await postEmpty("/api/ingest")
        await refreshAll()
    }

    func ingestGlucose(_ value: Double, source: String = "ios_healthkit") async {
        let body: [String: Any] = ["glucose": value, "source": source]
        await postJSON("/api/ingest", body: body)
        await refreshAll()
    }

    func logEvent(type: String, title: String, carbs: Double = 0, insulin: Double = 0, duration: Int = 0) async {
        let body: [String: Any] = [
            "event_type": type,
            "title": title,
            "carbs": carbs,
            "insulin_units": insulin,
            "duration_min": duration
        ]
        await postJSON("/api/events", body: body)
        await refreshAll()
    }

    func syncAppleWatch(hr: Int, hrv: Int, steps: Int, calories: Int, sleepHours: Double) async {
        let body: [String: Any] = [
            "provider": "apple_watch",
            "heart_rate": hr,
            "hrv": hrv,
            "steps": steps,
            "active_calories": calories,
            "sleep_hours": sleepHours
        ]
        await postJSON("/api/devices/sync", body: body)
        await refreshAll()
    }

    func askLLMForAnomaly(_ anomalyId: Int) async {
        let body: [String: Any] = ["model": selectedModel]
        guard let url = URL(string: "\(serverURL)/api/anomalies/\(anomalyId)/ask-llm"),
              let data = try? JSONSerialization.data(withJSONObject: body) else { return }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = data
        if let (respData, _) = try? await URLSession.shared.data(for: req),
           let json = try? JSONSerialization.jsonObject(with: respData) as? [String: Any],
           let q = json["question"] as? String {
            chatMessages.append(ChatMessage(role: "assistant", content: q, model: selectedModel))
        }
    }

    func sendChat(_ text: String) async {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty, let url = URL(string: "\(serverURL)/api/assistant/chat/stream") else { return }

        chatMessages.append(ChatMessage(role: "user", content: trimmed, model: nil))
        let assistantIndex = chatMessages.count
        chatMessages.append(ChatMessage(role: "assistant", content: "...", model: selectedModel))
        isStreamingChat = true

        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try? JSONSerialization.data(withJSONObject: [
            "model": selectedModel,
            "message": trimmed
        ])

        do {
            let (bytes, _) = try await URLSession.shared.bytes(for: req)
            var full = ""
            for try await line in bytes.lines {
                guard line.hasPrefix("data: ") else { continue }
                let jsonStr = String(line.dropFirst(6))
                if let d = jsonStr.data(using: .utf8),
                   let obj = try? JSONSerialization.jsonObject(with: d) as? [String: Any] {
                    if let tok = obj["token"] as? String {
                        full += tok
                        chatMessages[assistantIndex].content = full
                    } else if let err = obj["error"] as? String {
                        chatMessages[assistantIndex].content = err
                    }
                }
            }
        } catch {
            chatMessages[assistantIndex].content = "Errore streaming: \(error.localizedDescription)"
        }
        isStreamingChat = false
    }

    private func fetch<T: Decodable>(_ path: String) async throws -> T {
        guard let url = URL(string: "\(serverURL)\(path)") else { throw URLError(.badURL) }
        let (data, _) = try await URLSession.shared.data(from: url)
        return try JSONDecoder().decode(T.self, from: data)
    }

    private func postEmpty(_ path: String) async {
        guard let url = URL(string: "\(serverURL)\(path)") else { return }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        _ = try? await URLSession.shared.data(for: req)
    }

    private func postJSON(_ path: String, body: [String: Any]) async {
        guard let url = URL(string: "\(serverURL)\(path)"),
              let data = try? JSONSerialization.data(withJSONObject: body) else { return }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = data
        _ = try? await URLSession.shared.data(for: req)
    }
}
