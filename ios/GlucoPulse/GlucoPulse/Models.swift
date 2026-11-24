import Foundation

struct UserProfile: Codable {
    let id: Int
    let name: String
    let age: Int
    let diabetes_type: String
    let target_low: Int
    let target_high: Int
    let carb_ratio: Double
    let isf: Double
    let basal_units: Double
    let unit: String
    let simulation_paused: Int
    let simulation_scenario: String
}

struct GlucoseReading: Codable, Identifiable {
    var id: String { timestamp }
    let timestamp: String
    let glucose: Double
    let trend_rate: Double
    let trend_arrow: String
    let iob: Double
    let cob: Double
    let source: String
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
}

struct PredictionResponse: Codable {
    let model_name: String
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
    let tir: TIRBreakdown
    let a1c_projection: A1cProjection
}

struct OllamaModel: Codable, Identifiable {
    var id: String { name }
    let name: String
}

struct OllamaModelsResponse: Codable {
    let available: Bool
    let models: [OllamaModel]
}

struct ChatMessage: Identifiable {
    let id = UUID()
    let role: String
    var content: String
    let model: String?
}
