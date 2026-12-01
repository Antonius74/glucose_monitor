import Foundation

// MARK: - Date & Number Helpers

enum ISO8601DateParsing {
    private static let lock = NSLock()

    private static let fractionalFormatter: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        return f
    }()

    private static let internetFormatter: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime]
        return f
    }()

    private static let naiveMicrosFormatter: DateFormatter = {
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX")
        f.timeZone = TimeZone(secondsFromGMT: 0)
        f.dateFormat = "yyyy-MM-dd'T'HH:mm:ss.SSSSSS"
        return f
    }()

    private static let naiveSecondsFormatter: DateFormatter = {
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX")
        f.timeZone = TimeZone(secondsFromGMT: 0)
        f.dateFormat = "yyyy-MM-dd'T'HH:mm:ss"
        return f
    }()

    static func parse(_ raw: String?) -> Date? {
        guard let raw else { return nil }
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return nil }

        lock.lock()
        defer { lock.unlock() }

        if let d = fractionalFormatter.date(from: trimmed) { return d }
        if let d = internetFormatter.date(from: trimmed) { return d }
        if let d = naiveMicrosFormatter.date(from: trimmed) { return d }
        if let d = naiveSecondsFormatter.date(from: trimmed) { return d }
        return nil
    }
}

extension Date {
    static func fromBackendISO(_ raw: String?) -> Date? {
        ISO8601DateParsing.parse(raw)
    }
}

enum GlucoseUnitHelper {
    static let mmolFactor: Double = 18.0182

    static func isMmol(_ unit: String?) -> Bool {
        unit == "mmol/L"
    }

    static func displayValue(_ mgdl: Double, unit: String) -> Double {
        isMmol(unit) ? (mgdl / mmolFactor) : mgdl
    }

    static func toMgdl(_ value: Double, unit: String) -> Double {
        isMmol(unit) ? (value * mmolFactor) : value
    }

    static func formatGlucose(_ mgdl: Double, unit: String) -> String {
        if isMmol(unit) {
            return String(format: "%.1f", displayValue(mgdl, unit: unit))
        }
        return "\(Int(mgdl.rounded()))"
    }

    static func formatRate(_ mgdlPerMin: Double, unit: String) -> String {
        if isMmol(unit) {
            return String(format: "%+.2f mmol/L/min", mgdlPerMin / mmolFactor)
        }
        return String(format: "%+.2f mg/dL/min", mgdlPerMin)
    }
}

enum LocaleNumberParser {
    private static func isASCIIDigits(_ s: Substring) -> Bool {
        !s.isEmpty && s.allSatisfy { $0 >= "0" && $0 <= "9" }
    }

    private static func isValidGroupedInteger(_ s: Substring, separator: Character) -> Bool {
        let groups = s.split(separator: separator, omittingEmptySubsequences: false)
        guard groups.count >= 2,
              let first = groups.first,
              (1...3).contains(first.count),
              isASCIIDigits(first) else {
            return false
        }
        return groups.dropFirst().allSatisfy { $0.count == 3 && isASCIIDigits($0) }
    }

    static func parseDouble(_ raw: String) -> Double? {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return nil }

        var body = trimmed[...]
        var signPrefix = ""
        if body.hasPrefix("+") || body.hasPrefix("-") {
            signPrefix = String(body.removeFirst())
        }
        guard !body.isEmpty else { return nil }

        // Only ASCII digits, '.', and ',' are permitted (rejects hex 0x..., scientific 1e2, NaN, Infinity, etc.)
        guard body.allSatisfy({ ($0 >= "0" && $0 <= "9") || $0 == "." || $0 == "," }) else {
            return nil
        }

        let hasComma = body.contains(",")
        let hasDot = body.contains(".")
        let normalized: String

        if hasComma && hasDot {
            guard let lastComma = body.lastIndex(of: ","),
                  let lastDot = body.lastIndex(of: ".") else {
                return nil
            }
            if lastComma > lastDot {
                // Strict EU grouping: ^\d{1,3}(\.\d{3})+(,\d+)?$
                let parts = body.split(separator: ",", omittingEmptySubsequences: false)
                guard parts.count == 2,
                      isValidGroupedInteger(parts[0], separator: "."),
                      isASCIIDigits(parts[1]) else {
                    return nil
                }
                let integerDigits = parts[0].replacingOccurrences(of: ".", with: "")
                normalized = signPrefix + integerDigits + "." + parts[1]
            } else {
                // Strict US grouping: ^\d{1,3}(,\d{3})+(\.\d+)?$
                let parts = body.split(separator: ".", omittingEmptySubsequences: false)
                guard parts.count == 2,
                      isValidGroupedInteger(parts[0], separator: ","),
                      isASCIIDigits(parts[1]) else {
                    return nil
                }
                let integerDigits = parts[0].replacingOccurrences(of: ",", with: "")
                normalized = signPrefix + integerDigits + "." + parts[1]
            }
        } else if hasComma {
            let parts = body.split(separator: ",", omittingEmptySubsequences: false)
            if parts.count == 2 && isASCIIDigits(parts[0]) && isASCIIDigits(parts[1]) {
                normalized = signPrefix + parts[0] + "." + parts[1]
            } else {
                return nil
            }
        } else if hasDot {
            let parts = body.split(separator: ".", omittingEmptySubsequences: false)
            if parts.count == 2 && isASCIIDigits(parts[0]) && isASCIIDigits(parts[1]) {
                normalized = signPrefix + parts[0] + "." + parts[1]
            } else {
                return nil
            }
        } else {
            guard isASCIIDigits(body) else { return nil }
            normalized = signPrefix + body
        }

        guard let value = Double(normalized), value.isFinite else {
            return nil
        }
        return value
    }
}

struct ValidatedLog: Equatable {
    let logType: String
    let title: String
    let numericValue: Double
    let mgdlGlucose: Double?
    let durationMinutes: Int?
}

struct QuickLogValidationError: LocalizedError, Equatable {
    let message: String
    var errorDescription: String? { message }
}

enum QuickLogValidator {
    static func validate(
        logType: String,
        title: String,
        rawValue: String,
        unit: String
    ) -> Result<ValidatedLog, QuickLogValidationError> {
        guard let num = LocaleNumberParser.parseDouble(rawValue) else {
            return .failure(QuickLogValidationError(message: "Inserisci un valore numerico valido."))
        }

        switch logType {
        case "glucose":
            let mgdl: Double
            if GlucoseUnitHelper.isMmol(unit) {
                guard (1.1...33.3).contains(num) else {
                    return .failure(QuickLogValidationError(message: "Glicemia fuori intervallo (1.1–33.3 mmol/L)."))
                }
                mgdl = min(600.0, max(20.0, GlucoseUnitHelper.toMgdl(num, unit: unit)))
            } else {
                let converted = GlucoseUnitHelper.toMgdl(num, unit: unit)
                guard (20.0...600.0).contains(converted) else {
                    return .failure(QuickLogValidationError(message: "Glicemia fuori intervallo (20–600 mg/dL)."))
                }
                mgdl = converted
            }
            return .success(ValidatedLog(
                logType: "glucose",
                title: "Glicemia",
                numericValue: num,
                mgdlGlucose: mgdl,
                durationMinutes: nil
            ))

        case "meal":
            let cleanTitle = title.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !cleanTitle.isEmpty, cleanTitle.count <= 120 else {
                return .failure(QuickLogValidationError(message: "Inserisci una descrizione (1–120 caratteri)."))
            }
            guard (0.0...500.0).contains(num) else {
                return .failure(QuickLogValidationError(message: "Carboidrati fuori intervallo (0–500 g)."))
            }
            return .success(ValidatedLog(
                logType: "meal",
                title: cleanTitle,
                numericValue: num,
                mgdlGlucose: nil,
                durationMinutes: nil
            ))

        case "insulin":
            let cleanTitle = title.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !cleanTitle.isEmpty, cleanTitle.count <= 120 else {
                return .failure(QuickLogValidationError(message: "Inserisci una descrizione (1–120 caratteri)."))
            }
            guard (0.0...100.0).contains(num) else {
                return .failure(QuickLogValidationError(message: "Insulina fuori intervallo (0–100 U)."))
            }
            return .success(ValidatedLog(
                logType: "insulin",
                title: cleanTitle,
                numericValue: num,
                mgdlGlucose: nil,
                durationMinutes: nil
            ))

        case "exercise":
            let cleanTitle = title.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !cleanTitle.isEmpty, cleanTitle.count <= 120 else {
                return .failure(QuickLogValidationError(message: "Inserisci una descrizione (1–120 caratteri)."))
            }
            guard (0.0...600.0).contains(num) else {
                return .failure(QuickLogValidationError(message: "Durata attività fuori intervallo (0–600 min)."))
            }
            return .success(ValidatedLog(
                logType: "exercise",
                title: cleanTitle,
                numericValue: num,
                mgdlGlucose: nil,
                durationMinutes: Int(num.rounded())
            ))

        default:
            return .failure(QuickLogValidationError(message: "Tipo evento non supportato."))
        }
    }
}

// MARK: - API Models

struct UserProfile: Codable {
    let id: Int
    let name: String
    let age: Int
    let diabetes_type: String
    let target_low: Int
    let target_high: Int
    let urgent_low: Int?
    let urgent_high: Int?
    let carb_ratio: Double
    let isf: Double
    let basal_units: Double
    let unit: String
    let simulation_paused: Int
    let simulation_scenario: String

    var isMmol: Bool {
        unit == "mmol/L"
    }
}

struct GlucoseReading: Codable, Identifiable {
    let id: UUID
    let timestamp: String
    let glucose: Double
    let trend_rate: Double
    let trend_arrow: String
    let iob: Double
    let cob: Double
    let source: String

    enum CodingKeys: String, CodingKey {
        case timestamp, glucose, trend_rate, trend_arrow, iob, cob, source
    }

    init(
        id: UUID = UUID(),
        timestamp: String,
        glucose: Double,
        trend_rate: Double,
        trend_arrow: String,
        iob: Double,
        cob: Double,
        source: String
    ) {
        self.id = id
        self.timestamp = timestamp
        self.glucose = glucose
        self.trend_rate = trend_rate
        self.trend_arrow = trend_arrow
        self.iob = iob
        self.cob = cob
        self.source = source
    }

    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        self.id = UUID()
        self.timestamp = try container.decode(String.self, forKey: .timestamp)
        self.glucose = try container.decode(Double.self, forKey: .glucose)
        self.trend_rate = try container.decode(Double.self, forKey: .trend_rate)
        self.trend_arrow = try container.decode(String.self, forKey: .trend_arrow)
        self.iob = try container.decode(Double.self, forKey: .iob)
        self.cob = try container.decode(Double.self, forKey: .cob)
        self.source = try container.decode(String.self, forKey: .source)
    }

    var date: Date? {
        Date.fromBackendISO(timestamp)
    }
}

struct VitalSnapshot: Codable {
    let timestamp: String
    let heart_rate: Int
    let hrv: Int
    let systolic_bp: Int
    let diastolic_bp: Int
    let spo2: Double
    let body_temp: Double
    let steps: Int
    let sleep_score: Int
    let stress_level: Int?
    let sleep_hours: Double?
    let deep_sleep_min: Int?
    let active_calories: Int?
    let resting_hr: Int?
    let device_source: String?
}

struct AnomalyItem: Codable, Identifiable {
    let id: Int
    let timestamp: String
    let anomaly_type: String
    let severity: String
    let title: String
    let metrics_summary: String
    let status: String
}

struct DashboardResponse: Codable {
    let profile: UserProfile
    let latest_reading: GlucoseReading?
    let readings: [GlucoseReading]
    let latest_vital: VitalSnapshot?
    let anomalies: [AnomalyItem]?
    let next_reading_in_seconds: Int
}

struct ForecastPoint: Codable, Identifiable {
    var id: Int { minutes_ahead }
    let minutes_ahead: Int
    let timestamp: String
    let predicted: Double
    let p10: Double
    let p90: Double

    func resolvedDate(anchorDate: Date?) -> Date? {
        if let parsed = Date.fromBackendISO(timestamp) {
            return parsed
        }
        return anchorDate?.addingTimeInterval(Double(minutes_ahead) * 60.0)
    }
}

struct PredictionResponse: Codable {
    let model_name: String
    let anchor_timestamp: String?
    let anchor_glucose: Double?
    let hypo_risk_pct: Double
    let hyper_risk_pct: Double
    let points: [ForecastPoint]
}

struct TIRBreakdown: Codable {
    let very_low: Double
    let low: Double
    let in_range: Double
    let high: Double
    let very_high: Double
}

struct A1cProjection: Codable {
    let current_gmi: Double
    let projected_30d: Double
    let projected_60d: Double
    let projected_90d: Double
    let trend_direction: String
}

struct AnalyticsResponse: Codable {
    let mean_glucose: Double
    let sd: Double
    let cv: Double
    let gmi: Double
    let ea1c: Double
    let a1c_ifcc: Double
    let mage: Double
    let lbgi: Double?
    let hbgi: Double?
    let tir: TIRBreakdown
    let a1c_projection: A1cProjection
}

enum AnalyticsResult: Decodable {
    case metrics(AnalyticsResponse)
    case unavailable(String)

    private enum CodingKeys: String, CodingKey {
        case error
    }

    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        if let err = try container.decodeIfPresent(String.self, forKey: .error) {
            self = .unavailable(err)
            return
        }
        self = .metrics(try AnalyticsResponse(from: decoder))
    }
}

struct OllamaModel: Codable, Identifiable {
    var id: String { name }
    let name: String
}

struct OllamaModelsResponse: Codable {
    let available: Bool
    let models: [OllamaModel]
    let error: String?
}

struct ChatMessage: Identifiable, Equatable {
    let id: UUID
    let role: String
    var content: String
    let model: String?

    init(id: UUID = UUID(), role: String, content: String, model: String?) {
        self.id = id
        self.role = role
        self.content = content
        self.model = model
    }
}

struct ChatHistoryItem: Codable {
    let id: Int?
    let timestamp: String?
    let role: String
    let model: String?
    let content: String
}

struct ChatHistoryResponse: Codable {
    let messages: [ChatHistoryItem]
}
