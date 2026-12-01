import XCTest
@testable import GlucoPulse

private final class MockURLProtocol: URLProtocol {
    typealias Handler = (URLRequest) throws -> (HTTPURLResponse, Data)

    private static let lock = NSLock()
    private static var _requestHandler: Handler?

    static var requestHandler: Handler? {
        get {
            lock.lock()
            defer { lock.unlock() }
            return _requestHandler
        }
        set {
            lock.lock()
            defer { lock.unlock() }
            _requestHandler = newValue
        }
    }

    override class func canInit(with request: URLRequest) -> Bool {
        true
    }

    override class func canonicalRequest(for request: URLRequest) -> URLRequest {
        request
    }

    override func startLoading() {
        guard let handler = Self.requestHandler else {
            client?.urlProtocol(self, didFailWithError: URLError(.badServerResponse))
            return
        }
        do {
            let (response, data) = try handler(request)
            client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
            client?.urlProtocol(self, didLoad: data)
            client?.urlProtocolDidFinishLoading(self)
        } catch {
            client?.urlProtocol(self, didFailWithError: error)
        }
    }

    override func stopLoading() {}
}

@MainActor
final class APIClientTests: XCTestCase {

    override func tearDown() {
        MockURLProtocol.requestHandler = nil
        super.tearDown()
    }

    private func makeMockClient(serverURL: String = "http://mock.local/// ") -> APIClient {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [MockURLProtocol.self]
        let session = URLSession(configuration: config)
        return APIClient(session: session, serverURLOverride: serverURL)
    }

    private func httpResponse(url: URL, statusCode: Int, headers: [String: String]? = nil) -> HTTPURLResponse {
        HTTPURLResponse(url: url, statusCode: statusCode, httpVersion: "HTTP/1.1", headerFields: headers)!
    }

    private func requestBodyData(_ req: URLRequest) -> Data {
        if let d = req.httpBody { return d }
        guard let stream = req.httpBodyStream else { return Data() }
        stream.open()
        defer { stream.close() }
        var data = Data()
        var buf = [UInt8](repeating: 0, count: 4096)
        while stream.hasBytesAvailable {
            let count = stream.read(&buf, maxLength: buf.count)
            if count > 0 {
                data.append(buf, count: count)
            } else {
                break
            }
        }
        return data
    }

    func testNormalizeServerURL() {
        XCTAssertEqual(APIClient.normalizeServerURL("  http://127.0.0.1:8000/// \n"), "http://127.0.0.1:8000")
        XCTAssertEqual(APIClient.normalizeServerURL("https://example.org/"), "https://example.org")
    }

    func testAppleWatchSyncPayloadOmitsNilAndOutOfRangeAndPreservesZero() {
        let payload = APIClient.appleWatchSyncPayload(
            hr: 10,         // out of range (30...220) -> omitted
            hrv: 52,        // valid
            steps: 0,       // valid zero -> preserved
            calories: 0,    // valid zero -> preserved
            sleepHours: 29  // out of range (0...24) -> omitted
        )
        XCTAssertEqual(payload["provider"] as? String, "apple_watch")
        XCTAssertNil(payload["heart_rate"])
        XCTAssertEqual(payload["hrv"] as? Int, 52)
        XCTAssertEqual(payload["steps"] as? Int, 0)
        XCTAssertEqual(payload["active_calories"] as? Int, 0)
        XCTAssertNil(payload["sleep_hours"])
    }

    func testExtractErrorMessageFormats() {
        let detailString = #"{"detail":"Anomalia non trovata"}"#.data(using: .utf8)!
        XCTAssertEqual(APIClient.extractErrorMessage(from: detailString, statusCode: 404), "Anomalia non trovata")

        let detail422 = #"{"detail":[{"loc":["body","glucose"],"msg":"Input should be greater than or equal to 20"}]}"#.data(using: .utf8)!
        XCTAssertEqual(
            APIClient.extractErrorMessage(from: detail422, statusCode: 422),
            "glucose: Input should be greater than or equal to 20"
        )

        let errorJSON = #"{"error":"Ollama offline"}"#.data(using: .utf8)!
        XCTAssertEqual(APIClient.extractErrorMessage(from: errorJSON, statusCode: 503), "Ollama offline")
    }

    func testRefreshAllResilientWhenAnalyticsReturnsUnavailableError() async {
        let client = makeMockClient()
        let dashboardJSON = """
        {
            "profile": {
                "id": 1, "name": "Antonio", "age": 34, "diabetes_type": "T1D",
                "target_low": 70, "target_high": 180, "urgent_low": 54, "urgent_high": 250,
                "carb_ratio": 10.0, "isf": 40.0, "basal_units": 18.0, "unit": "mg/dL",
                "simulation_paused": 0, "simulation_scenario": "normal"
            },
            "latest_reading": {
                "timestamp": "2026-11-25T09:30:00+00:00", "glucose": 115.0,
                "trend_rate": 0.1, "trend_arrow": "→", "iob": 0.5, "cob": 0.0, "source": "simulator"
            },
            "readings": [],
            "latest_vital": null,
            "anomalies": [],
            "next_reading_in_seconds": 30
        }
        """.data(using: .utf8)!
        let predictJSON = """
        {"model_name":"InsufficientData","hypo_risk_pct":0.0,"hyper_risk_pct":0.0,"points":[]}
        """.data(using: .utf8)!
        let analyticsJSON = """
        {"error":"Nessun dato disponibile"}
        """.data(using: .utf8)!

        MockURLProtocol.requestHandler = { [self] req in
            let url = req.url!
            switch url.path {
            case "/api/dashboard":
                return (httpResponse(url: url, statusCode: 200), dashboardJSON)
            case "/api/predict":
                return (httpResponse(url: url, statusCode: 200), predictJSON)
            case "/api/analytics":
                return (httpResponse(url: url, statusCode: 200), analyticsJSON)
            default:
                return (httpResponse(url: url, statusCode: 404), Data())
            }
        }

        await client.refreshAll()

        XCTAssertNotNil(client.dashboard)
        XCTAssertNotNil(client.prediction)
        XCTAssertNil(client.analytics)
        XCTAssertEqual(client.analyticsError, "Nessun dato disponibile")
        XCTAssertNil(client.lastError)
    }

    func testIngestGlucose422ReturnsFalseAndPreservesLastError() async {
        let client = makeMockClient()
        let err422 = #"{"detail":[{"loc":["body","glucose"],"msg":"Input should be greater than or equal to 20"}]}"#.data(using: .utf8)!

        MockURLProtocol.requestHandler = { [self] req in
            let url = req.url!
            XCTAssertEqual(url.absoluteString, "http://mock.local/api/ingest")
            return (httpResponse(url: url, statusCode: 422), err422)
        }

        let ok = await client.ingestGlucose(10.0, source: "ios_manual")
        XCTAssertFalse(ok)
        XCTAssertNotNil(client.lastError)
        XCTAssertTrue(client.lastError?.contains("glucose") ?? false)
    }

    func testLoadModelsPreservesSelectionAndSurfacesOffline() async {
        let client = makeMockClient()
        client.selectedModel = "llama3.2:latest"

        let modelsJSON = """
        {
            "available": true,
            "models": [{"name": "gemma4:31b-cloud"}, {"name": "llama3.2:latest"}]
        }
        """.data(using: .utf8)!

        MockURLProtocol.requestHandler = { [self] req in
            (httpResponse(url: req.url!, statusCode: 200), modelsJSON)
        }

        await client.loadModels()
        XCTAssertTrue(client.ollamaAvailable)
        XCTAssertEqual(client.selectedModel, "llama3.2:latest")
        XCTAssertNil(client.ollamaError)

        let offlineJSON = """
        {"available": false, "models": [], "error": "Ollama non attivo"}
        """.data(using: .utf8)!
        MockURLProtocol.requestHandler = { [self] req in
            (httpResponse(url: req.url!, statusCode: 200), offlineJSON)
        }

        await client.loadModels()
        XCTAssertFalse(client.ollamaAvailable)
        XCTAssertEqual(client.ollamaError, "Ollama non attivo")
    }

    func testAcknowledgeAnomalyAndAskLLM404() async {
        let client = makeMockClient()

        MockURLProtocol.requestHandler = { [self] req in
            let url = req.url!
            if url.path == "/api/anomalies/7/ack" {
                return (httpResponse(url: url, statusCode: 200), #"{"status":"acknowledged","id":7}"#.data(using: .utf8)!)
            }
            if url.path == "/api/anomalies/999/ask-llm" {
                return (httpResponse(url: url, statusCode: 404), #"{"detail":"Anomalia non trovata"}"#.data(using: .utf8)!)
            }
            return (httpResponse(url: url, statusCode: 200), Data())
        }

        let ackOK = await client.acknowledgeAnomaly(7, refreshAfter: false)
        XCTAssertTrue(ackOK)

        let askOK = await client.askLLMForAnomaly(999)
        XCTAssertFalse(askOK)
        XCTAssertTrue(client.lastError?.contains("Anomalia non trovata") ?? false)
    }

    func testChatHistoryLoadAndClear() async {
        let client = makeMockClient()
        let historyJSON = """
        {
            "messages": [
                {"id": 1, "timestamp": "2026-11-25T09:00:00+00:00", "role": "user", "model": null, "content": "Ciao"},
                {"id": 2, "timestamp": "2026-11-25T09:00:02+00:00", "role": "assistant", "model": "gemma4:31b-cloud", "content": "Ciao Antonio!"}
            ]
        }
        """.data(using: .utf8)!

        MockURLProtocol.requestHandler = { [self] req in
            let url = req.url!
            if req.httpMethod == "GET" && url.path == "/api/assistant/history" {
                return (httpResponse(url: url, statusCode: 200), historyJSON)
            }
            if req.httpMethod == "DELETE" && url.path == "/api/assistant/history" {
                return (httpResponse(url: url, statusCode: 200), #"{"status":"cleared"}"#.data(using: .utf8)!)
            }
            return (httpResponse(url: url, statusCode: 404), Data())
        }

        await client.loadChatHistory()
        XCTAssertEqual(client.chatMessages.count, 2)
        XCTAssertEqual(client.chatMessages[1].content, "Ciao Antonio!")

        let cleared = await client.clearChatHistory()
        XCTAssertTrue(cleared)
        XCTAssertTrue(client.chatMessages.isEmpty)
    }

    func testSendChatStreamsSSEAndHandles422() async {
        let client = makeMockClient()
        let ssePayload = "data: {\"token\":\"Ciao \",\"done\":false}\n\ndata: {\"token\":\"Antonio\",\"done\":false}\n\ndata: {\"done\":true}\n\n"
            .data(using: .utf8)!

        MockURLProtocol.requestHandler = { [self] req in
            (
                httpResponse(
                    url: req.url!,
                    statusCode: 200,
                    headers: ["Content-Type": "text/event-stream"]
                ),
                ssePayload
            )
        }

        await client.sendChat("Come va?")
        XCTAssertFalse(client.isStreamingChat)
        XCTAssertEqual(client.chatMessages.last?.content, "Ciao Antonio")

        // HTTP 422 should not leave "..." stuck
        MockURLProtocol.requestHandler = { [self] req in
            (
                httpResponse(url: req.url!, statusCode: 422),
                #"{"detail":"Messaggio non valido"}"#.data(using: .utf8)!
            )
        }

        await client.sendChat("Test errore")
        XCTAssertFalse(client.isStreamingChat)
        XCTAssertTrue(client.chatMessages.last?.content.contains("Messaggio non valido") ?? false)
        XCTAssertNotEqual(client.chatMessages.last?.content, "...")
    }

    func testInvalidURLRejected() async {
        for invalid in ["", "   ", "ftp://invalid", "not-a-url"] {
            let client = makeMockClient(serverURL: invalid)
            let ok = await client.ingestGlucose(110.0, refreshAfter: false)
            XCTAssertFalse(ok)
            XCTAssertEqual(client.lastError, APIError.invalidURL.localizedDescription)
        }
    }

    func testLoadModelsFallbackWhenSelectedModelAbsent() async {
        let client = makeMockClient()
        client.selectedModel = "missing-model"

        let modelsJSON = """
        {
            "available": true,
            "models": [{"name": "llama3.2:latest"}, {"name": "gemma4:31b-cloud"}]
        }
        """.data(using: .utf8)!

        MockURLProtocol.requestHandler = { [self] req in
            (httpResponse(url: req.url!, statusCode: 200), modelsJSON)
        }

        await client.loadModels()
        XCTAssertTrue(client.ollamaAvailable)
        XCTAssertEqual(client.selectedModel, "llama3.2:latest")
    }

    func testSendChatSSEErrorEmptyAndPartialTokensPreserved() async {
        let client = makeMockClient()

        // 1. SSE error without prior tokens
        let emptyErrorSSE = "data: {\"error\":\"Ollama non raggiungibile\",\"done\":true}\n\n"
            .data(using: .utf8)!
        MockURLProtocol.requestHandler = { [self] req in
            (
                httpResponse(url: req.url!, statusCode: 200, headers: ["Content-Type": "text/event-stream"]),
                emptyErrorSSE
            )
        }
        await client.sendChat("Domanda 1")
        XCTAssertFalse(client.isStreamingChat)
        XCTAssertEqual(client.chatMessages.last?.content, "Ollama non raggiungibile")

        // 2. Partial tokens followed by SSE error preserves streamed prefix
        let partialErrorSSE = "data: {\"token\":\"Analisi \",\"done\":false}\n\ndata: {\"token\":\"parziale\",\"done\":false}\n\ndata: {\"error\":\"Timeout stream\",\"done\":true}\n\n"
            .data(using: .utf8)!
        MockURLProtocol.requestHandler = { [self] req in
            (
                httpResponse(url: req.url!, statusCode: 200, headers: ["Content-Type": "text/event-stream"]),
                partialErrorSSE
            )
        }
        await client.sendChat("Domanda 2")
        XCTAssertFalse(client.isStreamingChat)
        XCTAssertEqual(client.chatMessages.last?.content, "Analisi parziale\n\nErrore: Timeout stream")
    }

    private final class RaceProbeState: @unchecked Sendable {
        private let lock = NSLock()
        private var streamPostCount = 0
        private var deleteCount = 0
        private var didEnterStream = false
        private var streamEnteredContinuation: CheckedContinuation<Void, Never>?

        func recordDelete() {
            lock.withLock { deleteCount += 1 }
        }

        func recordStreamEntry() {
            let cont: CheckedContinuation<Void, Never>? = lock.withLock {
                streamPostCount += 1
                didEnterStream = true
                let c = streamEnteredContinuation
                streamEnteredContinuation = nil
                return c
            }
            cont?.resume()
        }

        func registerWaiter(_ cont: CheckedContinuation<Void, Never>) {
            let resumeNow = lock.withLock {
                if didEnterStream {
                    return true
                }
                streamEnteredContinuation = cont
                return false
            }
            if resumeNow {
                cont.resume()
            }
        }

        func counts() -> (posts: Int, deletes: Int) {
            lock.withLock { (streamPostCount, deleteCount) }
        }
    }

    func testSendChatConcurrencyGuardAndHistoryRaceSafety() async {
        let client = makeMockClient()
        let releaseStream = DispatchSemaphore(value: 0)
        let historyArrived = DispatchSemaphore(value: 0)
        let state = RaceProbeState()

        let historyJSON = """
        {
            "messages": [
                {"id": 1, "timestamp": "2026-11-25T09:00:00+00:00", "role": "user", "model": null, "content": "Vecchio msg"}
            ]
        }
        """.data(using: .utf8)!
        let sseData = "data: {\"token\":\"Risposta \",\"done\":false}\n\ndata: {\"token\":\"sicura\",\"done\":false}\n\ndata: {\"done\":true}\n\n"
            .data(using: .utf8)!

        MockURLProtocol.requestHandler = { [self] req in
            let url = req.url!
            if req.httpMethod == "GET" && url.path == "/api/assistant/history" {
                _ = historyArrived.wait(timeout: .now() + 2.0)
                return (httpResponse(url: url, statusCode: 200), historyJSON)
            }
            if req.httpMethod == "DELETE" && url.path == "/api/assistant/history" {
                state.recordDelete()
                return (httpResponse(url: url, statusCode: 200), Data())
            }
            if req.httpMethod == "POST" && url.path == "/api/assistant/chat/stream" {
                state.recordStreamEntry()
                _ = releaseStream.wait(timeout: .now() + 2.0)
                return (
                    httpResponse(url: url, statusCode: 200, headers: ["Content-Type": "text/event-stream"]),
                    sseData
                )
            }
            return (httpResponse(url: url, statusCode: 404), Data())
        }

        // Start loadChatHistory in-flight before streaming begins
        let historyTask = Task { await client.loadChatHistory() }
        await Task.yield()

        // Start sendChat while history request is in flight and wait until URLProtocol enters POST handler
        let streamTask = Task { await client.sendChat("Prima domanda") }
        await withCheckedContinuation { (cont: CheckedContinuation<Void, Never>) in
            state.registerWaiter(cont)
        }

        XCTAssertTrue(client.isStreamingChat)

        // Overlapping sendChat and clearChatHistory must both be ignored while streaming
        await client.sendChat("Seconda domanda ignorata")
        let clearedWhileStreaming = await client.clearChatHistory()
        XCTAssertFalse(clearedWhileStreaming)

        // Complete history load mid-stream -> must NOT clobber active streaming chatMessages
        historyArrived.signal()
        await historyTask.value
        XCTAssertEqual(client.chatMessages.count, 3)

        // Now finish SSE stream -> must update UUID-tracked assistant bubble cleanly
        releaseStream.signal()
        await streamTask.value

        XCTAssertFalse(client.isStreamingChat)
        XCTAssertEqual(client.chatMessages.count, 3)
        XCTAssertEqual(client.chatMessages[1].content, "Prima domanda")
        XCTAssertEqual(client.chatMessages[2].content, "Risposta sicura")
        let counts = state.counts()
        XCTAssertEqual(counts.posts, 1)
        XCTAssertEqual(counts.deletes, 0)
    }

    func testLogEventAndSyncAppleWatch200And422() async {
        let client = makeMockClient()

        MockURLProtocol.requestHandler = { [self] req in
            let url = req.url!
            if url.path == "/api/events" {
                let bodyData = requestBodyData(req)
                let json = (try? JSONSerialization.jsonObject(with: bodyData) as? [String: Any]) ?? [:]
                if (json["title"] as? String ?? "").isEmpty {
                    return (
                        httpResponse(url: url, statusCode: 422),
                        #"{"detail":[{"loc":["body","title"],"msg":"String should have at least 1 character"}]}"#.data(using: .utf8)!
                    )
                }
                XCTAssertEqual(json["title"] as? String, "Pranzo")
                return (httpResponse(url: url, statusCode: 200), #"{"status":"ok"}"#.data(using: .utf8)!)
            }
            if url.path == "/api/devices/sync" {
                let bodyData = requestBodyData(req)
                let json = (try? JSONSerialization.jsonObject(with: bodyData) as? [String: Any]) ?? [:]
                if let hr = json["heart_rate"] as? Int, hr > 200 {
                    return (
                        httpResponse(url: url, statusCode: 422),
                        #"{"detail":[{"loc":["body","heart_rate"],"msg":"Invalid heart rate"}]}"#.data(using: .utf8)!
                    )
                }
                XCTAssertEqual(json["steps"] as? Int, 0)
                XCTAssertEqual(json["active_calories"] as? Int, 0)
                return (httpResponse(url: url, statusCode: 200), #"{"status":"ok"}"#.data(using: .utf8)!)
            }
            return (httpResponse(url: url, statusCode: 404), Data())
        }

        let eventOK = await client.logEvent(type: "meal", title: "Pranzo", carbs: 45, refreshAfter: false)
        XCTAssertTrue(eventOK)
        XCTAssertNil(client.lastError)

        let event422 = await client.logEvent(type: "meal", title: "", carbs: 10, refreshAfter: false)
        XCTAssertFalse(event422)
        XCTAssertTrue(client.lastError?.contains("title") ?? false)

        let watchOK = await client.syncAppleWatch(hr: 68, hrv: 55, steps: 0, calories: 0, sleepHours: 7.2, refreshAfter: false)
        XCTAssertTrue(watchOK)
        XCTAssertNil(client.lastError)

        let watch422 = await client.syncAppleWatch(hr: 210, refreshAfter: false)
        XCTAssertFalse(watch422)
        XCTAssertTrue(client.lastError?.contains("heart_rate") ?? false)
    }

    func testNormalizeServerURLAndMakeURLStripSpacesQueryAndFragment() async {
        XCTAssertEqual(APIClient.normalizeServerURL("http://127.0.0.1:8000 /"), "http://127.0.0.1:8000")
        XCTAssertEqual(APIClient.normalizeServerURL("http://127.0.0.1:8000 /  "), "http://127.0.0.1:8000")
        XCTAssertEqual(APIClient.normalizeServerURL("http://127.0.0.1:8000/?foo=1"), "http://127.0.0.1:8000")
        XCTAssertEqual(APIClient.normalizeServerURL("http://127.0.0.1:8000#frag"), "http://127.0.0.1:8000")
        XCTAssertEqual(APIClient.normalizeServerURL("http://127.0.0.1:8000?a=1#b"), "http://127.0.0.1:8000")

        for rawURL in [
            "http://127.0.0.1:8000 /",
            "http://127.0.0.1:8000/?foo=1",
            "http://127.0.0.1:8000#frag",
            "http://127.0.0.1:8000?a=1#b",
        ] {
            let client = makeMockClient(serverURL: rawURL)
            var capturedURL: URL?
            MockURLProtocol.requestHandler = { [self] req in
                capturedURL = req.url
                return (httpResponse(url: req.url!, statusCode: 200), #"{"status":"simulated"}"#.data(using: .utf8)!)
            }
            let ok = await client.triggerSimulatedReading(refreshAfter: false)
            XCTAssertTrue(ok, "Expected triggerSimulatedReading to succeed for \(rawURL)")
            XCTAssertEqual(capturedURL?.absoluteString, "http://127.0.0.1:8000/api/ingest")
            XCTAssertEqual(capturedURL?.path, "/api/ingest")
            XCTAssertNil(client.lastError)
        }
    }

    func testSendChatBlankModelAndTransportErrorPaths() async {
        let client = makeMockClient()
        var requestCount = 0
        MockURLProtocol.requestHandler = { [self] req in
            requestCount += 1
            return (httpResponse(url: req.url!, statusCode: 200), Data())
        }

        // Whitespace-only prompt is ignored with zero requests
        let initialCount = client.chatMessages.count
        await client.sendChat("   \n\t ")
        XCTAssertEqual(requestCount, 0)
        XCTAssertEqual(client.chatMessages.count, initialCount)

        // Whitespace-only selectedModel sets lastError and makes zero requests
        client.selectedModel = "   "
        await client.sendChat("Come va?")
        XCTAssertEqual(requestCount, 0)
        XCTAssertNotNil(client.lastError)

        // Empty SSE body yields fallback message instead of "..."
        client.selectedModel = "gemma4:31b-cloud"
        MockURLProtocol.requestHandler = { [self] req in
            (
                httpResponse(url: req.url!, statusCode: 200, headers: ["Content-Type": "text/event-stream"]),
                Data()
            )
        }
        await client.sendChat("Risposta vuota?")
        XCTAssertEqual(client.chatMessages.last?.content, "Nessuna risposta dal modello AI.")

        // Transport URLError during request updates assistant bubble cleanly without leaving "..."
        MockURLProtocol.requestHandler = { _ in
            throw URLError(.timedOut)
        }
        await client.sendChat("Errore rete?")
        XCTAssertFalse(client.isStreamingChat)
        XCTAssertNotEqual(client.chatMessages.last?.content, "...")
        XCTAssertTrue(client.chatMessages.last?.content.contains("Errore streaming:") ?? false)
    }

    func testPartialRefreshFailureAndHistoryErrorRecovery() async {
        let client = makeMockClient()
        let dashboardJSON = """
        {
            "profile": {
                "id": 1, "name": "Antonio", "age": 34, "diabetes_type": "T1D",
                "target_low": 70, "target_high": 180, "urgent_low": 54, "urgent_high": 250,
                "carb_ratio": 10.0, "isf": 40.0, "basal_units": 18.0, "unit": "mg/dL",
                "simulation_paused": 0, "simulation_scenario": "normal"
            },
            "latest_reading": null,
            "readings": [],
            "latest_vital": null,
            "anomalies": [],
            "next_reading_in_seconds": 30
        }
        """.data(using: .utf8)!
        let analyticsJSON = """
        {"error":"Nessun dato disponibile"}
        """.data(using: .utf8)!

        // 1. /api/predict 500 + /api/dashboard 200 populates dashboard while surfacing lastError
        MockURLProtocol.requestHandler = { [self] req in
            let url = req.url!
            switch url.path {
            case "/api/dashboard":
                return (httpResponse(url: url, statusCode: 200), dashboardJSON)
            case "/api/predict":
                return (httpResponse(url: url, statusCode: 500), #"{"detail":"Model error"}"#.data(using: .utf8)!)
            case "/api/analytics":
                return (httpResponse(url: url, statusCode: 200), analyticsJSON)
            default:
                return (httpResponse(url: url, statusCode: 404), Data())
            }
        }
        await client.refreshAll()
        XCTAssertNotNil(client.dashboard)
        XCTAssertNotNil(client.lastError)
        XCTAssertTrue(client.lastError?.contains("Model error") ?? false)

        // 2. loadChatHistory error keeps initial greeting and allows retry
        MockURLProtocol.requestHandler = { [self] req in
            (httpResponse(url: req.url!, statusCode: 500), #"{"detail":"History fail"}"#.data(using: .utf8)!)
        }
        await client.loadChatHistory()
        XCTAssertFalse(client.hasLoadedHistory)
        XCTAssertEqual(client.chatMessages.count, 1)

        let historyJSON = """
        {"messages":[{"id":1,"timestamp":"2026-11-27T10:00:00+00:00","role":"user","model":null,"content":"Retry ok"}]}
        """.data(using: .utf8)!
        MockURLProtocol.requestHandler = { [self] req in
            (httpResponse(url: req.url!, statusCode: 200), historyJSON)
        }
        await client.loadChatHistory()
        XCTAssertTrue(client.hasLoadedHistory)
        XCTAssertEqual(client.chatMessages.map(\.content), ["Retry ok"])

        // 3. clearChatHistory error preserves chatMessages
        MockURLProtocol.requestHandler = { [self] req in
            (httpResponse(url: req.url!, statusCode: 500), #"{"detail":"Clear fail"}"#.data(using: .utf8)!)
        }
        let clearFailed = await client.clearChatHistory()
        XCTAssertFalse(clearFailed)
        XCTAssertEqual(client.chatMessages.count, 1)

        // 4. askLLMForAnomaly success appends question to chatMessages
        MockURLProtocol.requestHandler = { [self] req in
            if req.url!.path == "/api/anomalies/5/ask-llm" {
                return (httpResponse(url: req.url!, statusCode: 200), #"{"status":"ok","anomaly_id":5,"question":"Tutto bene?"}"#.data(using: .utf8)!)
            }
            return (httpResponse(url: req.url!, statusCode: 200), Data())
        }
        let asked = await client.askLLMForAnomaly(5)
        XCTAssertTrue(asked)
        XCTAssertEqual(client.chatMessages.last?.content, "Tutto bene?")
    }
}
