import XCTest
@testable import GlucoPulse

final class ModelsTests: XCTestCase {

    func testGlucoseReadingDecodingAndUniqueIDs() throws {
        let json = """
        [
            {
                "timestamp": "2026-11-25T09:32:08+00:00",
                "glucose": 124.5,
                "trend_rate": 0.4,
                "trend_arrow": "→",
                "iob": 1.25,
                "cob": 18.0,
                "source": "simulator"
            },
            {
                "timestamp": "2026-11-25T09:32:08+00:00",
                "glucose": 126.0,
                "trend_rate": 0.5,
                "trend_arrow": "↗",
                "iob": 1.20,
                "cob": 17.5,
                "source": "manual"
            }
        ]
        """.data(using: .utf8)!

        let readings = try JSONDecoder().decode([GlucoseReading].self, from: json)
        XCTAssertEqual(readings.count, 2)
        XCTAssertNotEqual(readings[0].id, readings[1].id)
        XCTAssertEqual(readings[0].glucose, 124.5)
        XCTAssertEqual(readings[1].source, "manual")
        XCTAssertNotNil(readings[0].date)
    }

    func testISO8601DateParsingVariants() {
        XCTAssertNotNil(Date.fromBackendISO("2026-11-25T09:32:08+00:00"))
        XCTAssertNotNil(Date.fromBackendISO("2026-11-25T09:32:08.123456+00:00"))
        XCTAssertNotNil(Date.fromBackendISO("2026-11-25T09:32:08Z"))
        XCTAssertNotNil(Date.fromBackendISO("2026-11-25T09:32:08.123Z"))
        XCTAssertNotNil(Date.fromBackendISO("2026-11-25T09:32:08"))
        XCTAssertNotNil(Date.fromBackendISO("2026-11-25T09:32:08.654321"))
        XCTAssertNil(Date.fromBackendISO(""))
        XCTAssertNil(Date.fromBackendISO("not-a-date"))
        XCTAssertNil(Date.fromBackendISO(nil))
    }

    func testPredictionResponseNormalAndInsufficientData() throws {
        let normalJSON = """
        {
            "model_name": "HistGradientBoostingRegressor",
            "anchor_timestamp": "2026-11-25T09:30:00+00:00",
            "anchor_glucose": 118.0,
            "hypo_risk_pct": 4.2,
            "hyper_risk_pct": 11.5,
            "points": [
                {"minutes_ahead": 15, "timestamp": "2026-11-25T09:45:00+00:00", "predicted": 122.0, "p10": 110.0, "p90": 135.0}
            ]
        }
        """.data(using: .utf8)!

        let normal = try JSONDecoder().decode(PredictionResponse.self, from: normalJSON)
        XCTAssertEqual(normal.model_name, "HistGradientBoostingRegressor")
        XCTAssertEqual(normal.anchor_glucose, 118.0)
        XCTAssertEqual(normal.points.count, 1)
        let anchor = Date.fromBackendISO(normal.anchor_timestamp)
        XCTAssertNotNil(normal.points[0].resolvedDate(anchorDate: anchor))

        let fallbackPoint = ForecastPoint(
            minutes_ahead: 30,
            timestamp: "invalid",
            predicted: 130,
            p10: 115,
            p90: 145
        )
        let resolvedFallback = fallbackPoint.resolvedDate(anchorDate: anchor)
        XCTAssertNotNil(resolvedFallback)
        if let anchor, let resolvedFallback {
            XCTAssertEqual(resolvedFallback.timeIntervalSince(anchor), 1800, accuracy: 0.1)
        }

        let insufficientJSON = """
        {
            "model_name": "InsufficientData",
            "hypo_risk_pct": 0.0,
            "hyper_risk_pct": 0.0,
            "points": []
        }
        """.data(using: .utf8)!

        let insufficient = try JSONDecoder().decode(PredictionResponse.self, from: insufficientJSON)
        XCTAssertEqual(insufficient.model_name, "InsufficientData")
        XCTAssertNil(insufficient.anchor_timestamp)
        XCTAssertTrue(insufficient.points.isEmpty)
    }

    func testAnalyticsResultMetricsAndUnavailableError() throws {
        let metricsJSON = """
        {
            "mean_glucose": 134.2,
            "sd": 28.4,
            "cv": 21.2,
            "gmi": 6.5,
            "ea1c": 6.3,
            "a1c_ifcc": 45.4,
            "mage": 54.0,
            "lbgi": 1.1,
            "hbgi": 3.4,
            "tir": {"very_low": 0.5, "low": 2.0, "in_range": 79.5, "high": 15.0, "very_high": 3.0},
            "a1c_projection": {"current_gmi": 6.5, "projected_30d": 6.4, "projected_60d": 6.3, "projected_90d": 6.2, "trend_direction": "improving"}
        }
        """.data(using: .utf8)!

        let metricsResult = try JSONDecoder().decode(AnalyticsResult.self, from: metricsJSON)
        switch metricsResult {
        case .metrics(let res):
            XCTAssertEqual(res.mean_glucose, 134.2)
            XCTAssertEqual(res.lbgi, 1.1)
            XCTAssertEqual(res.tir.in_range, 79.5)
        case .unavailable(let err):
            XCTFail("Expected metrics, got unavailable: \(err)")
        }

        let unavailableJSON = """
        {"error": "Nessun dato disponibile"}
        """.data(using: .utf8)!

        let unavailableResult = try JSONDecoder().decode(AnalyticsResult.self, from: unavailableJSON)
        switch unavailableResult {
        case .metrics:
            XCTFail("Expected unavailable")
        case .unavailable(let err):
            XCTAssertEqual(err, "Nessun dato disponibile")
        }
    }

    func testOllamaModelsResponseOnlineAndOffline() throws {
        let onlineJSON = """
        {
            "available": true,
            "models": [{"name": "gemma4:31b-cloud"}, {"name": "llama3.2:latest"}]
        }
        """.data(using: .utf8)!
        let online = try JSONDecoder().decode(OllamaModelsResponse.self, from: onlineJSON)
        XCTAssertTrue(online.available)
        XCTAssertEqual(online.models.count, 2)
        XCTAssertNil(online.error)

        let offlineJSON = """
        {
            "available": false,
            "models": [],
            "error": "Connection refused"
        }
        """.data(using: .utf8)!
        let offline = try JSONDecoder().decode(OllamaModelsResponse.self, from: offlineJSON)
        XCTAssertFalse(offline.available)
        XCTAssertTrue(offline.models.isEmpty)
        XCTAssertEqual(offline.error, "Connection refused")
    }

    func testGlucoseUnitHelperConversions() {
        let mmol = GlucoseUnitHelper.displayValue(180.182, unit: "mmol/L")
        XCTAssertEqual(mmol, 10.0, accuracy: 0.001)
        XCTAssertEqual(GlucoseUnitHelper.formatGlucose(180.182, unit: "mmol/L"), "10.0")
        XCTAssertEqual(GlucoseUnitHelper.formatGlucose(180.182, unit: "mg/dL"), "180")
        XCTAssertEqual(GlucoseUnitHelper.toMgdl(10.0, unit: "mmol/L"), 180.182, accuracy: 0.001)
        XCTAssertEqual(GlucoseUnitHelper.formatRate(1.80182, unit: "mmol/L"), "+0.10 mmol/L/min")
        XCTAssertEqual(GlucoseUnitHelper.formatRate(-1.25, unit: "mg/dL"), "-1.25 mg/dL/min")
    }

    func testLocaleNumberParser() {
        XCTAssertEqual(LocaleNumberParser.parseDouble("140,5") ?? -1, 140.5, accuracy: 0.0001)
        XCTAssertEqual(LocaleNumberParser.parseDouble("140.5") ?? -1, 140.5, accuracy: 0.0001)
        XCTAssertEqual(LocaleNumberParser.parseDouble("0.5") ?? -1, 0.5, accuracy: 0.0001)
        XCTAssertEqual(LocaleNumberParser.parseDouble("  6,25 \n") ?? -1, 6.25, accuracy: 0.0001)
        XCTAssertEqual(LocaleNumberParser.parseDouble("-1,5") ?? 0, -1.5, accuracy: 0.0001)
        XCTAssertEqual(LocaleNumberParser.parseDouble("1.200,5") ?? -1, 1200.5, accuracy: 0.0001)
        XCTAssertEqual(LocaleNumberParser.parseDouble("1,200.5") ?? -1, 1200.5, accuracy: 0.0001)
        XCTAssertNil(LocaleNumberParser.parseDouble(""))
        XCTAssertNil(LocaleNumberParser.parseDouble("   "))
        XCTAssertNil(LocaleNumberParser.parseDouble("abc"))
        XCTAssertNil(LocaleNumberParser.parseDouble("0x10"))
        XCTAssertNil(LocaleNumberParser.parseDouble("1e2"))
        XCTAssertNil(LocaleNumberParser.parseDouble("1.2.3"))
        XCTAssertNil(LocaleNumberParser.parseDouble("1.2.3,4"))
        XCTAssertNil(LocaleNumberParser.parseDouble("140,5."))
        XCTAssertNil(LocaleNumberParser.parseDouble("12,5."))
        XCTAssertNil(LocaleNumberParser.parseDouble("1,2,3"))
        XCTAssertNil(LocaleNumberParser.parseDouble("NaN"))
        XCTAssertNil(LocaleNumberParser.parseDouble("Infinity"))
    }

    func testQuickLogValidatorBoundsAndLocale() {
        // Italian comma glucose in mg/dL
        if case .success(let valid) = QuickLogValidator.validate(
            logType: "glucose",
            title: "",
            rawValue: "140,5",
            unit: "mg/dL"
        ) {
            XCTAssertEqual(valid.mgdlGlucose ?? 0, 140.5, accuracy: 0.01)
        } else {
            XCTFail("Expected valid mg/dL glucose")
        }

        // Italian comma glucose in mmol/L -> mg/dL
        if case .success(let validMmol) = QuickLogValidator.validate(
            logType: "glucose",
            title: "",
            rawValue: "10,0",
            unit: "mmol/L"
        ) {
            XCTAssertEqual(validMmol.mgdlGlucose ?? 0, 180.182, accuracy: 0.01)
        } else {
            XCTFail("Expected valid mmol/L glucose")
        }

        // Advertised mmol/L endpoints 1.1 and 33.3 accepted & clamped to 20.0...600.0 mg/dL
        if case .success(let minMmol) = QuickLogValidator.validate(
            logType: "glucose",
            title: "",
            rawValue: "1,1",
            unit: "mmol/L"
        ) {
            XCTAssertEqual(minMmol.mgdlGlucose ?? 0, 20.0, accuracy: 0.001)
        } else {
            XCTFail("Expected 1,1 mmol/L to succeed and clamp to 20.0 mg/dL")
        }

        if case .success(let maxMmol) = QuickLogValidator.validate(
            logType: "glucose",
            title: "",
            rawValue: "33,3",
            unit: "mmol/L"
        ) {
            XCTAssertEqual(maxMmol.mgdlGlucose ?? 0, 600.0, accuracy: 0.001)
        } else {
            XCTFail("Expected 33,3 mmol/L to succeed and clamp to 600.0 mg/dL")
        }

        // Out-of-bounds mmol/L endpoints
        if case .failure(let lowMmolErr) = QuickLogValidator.validate(
            logType: "glucose",
            title: "",
            rawValue: "1,0",
            unit: "mmol/L"
        ) {
            XCTAssertTrue(lowMmolErr.message.contains("1.1–33.3 mmol/L"))
        } else {
            XCTFail("Expected failure for 1,0 mmol/L")
        }

        if case .failure(let highMmolErr) = QuickLogValidator.validate(
            logType: "glucose",
            title: "",
            rawValue: "33,4",
            unit: "mmol/L"
        ) {
            XCTAssertTrue(highMmolErr.message.contains("1.1–33.3 mmol/L"))
        } else {
            XCTFail("Expected failure for 33,4 mmol/L")
        }

        // Out-of-bounds glucose
        if case .success = QuickLogValidator.validate(logType: "glucose", title: "", rawValue: "15", unit: "mg/dL") {
            XCTFail("Expected failure for glucose < 20")
        }
        if case .success = QuickLogValidator.validate(logType: "glucose", title: "", rawValue: "650", unit: "mg/dL") {
            XCTFail("Expected failure for glucose > 600")
        }

        // Whitespace-only title rejected for meal
        if case .success = QuickLogValidator.validate(logType: "meal", title: "   ", rawValue: "45", unit: "mg/dL") {
            XCTFail("Expected failure for empty title")
        }

        // Carbs, insulin, exercise bounds
        if case .success = QuickLogValidator.validate(logType: "meal", title: "Pranzo", rawValue: "550", unit: "mg/dL") {
            XCTFail("Expected failure for carbs > 500")
        }
        if case .success = QuickLogValidator.validate(logType: "insulin", title: "Bolo", rawValue: "120", unit: "mg/dL") {
            XCTFail("Expected failure for insulin > 100")
        }
        if case .success(let ex) = QuickLogValidator.validate(logType: "exercise", title: "Corsa", rawValue: "45,4", unit: "mg/dL") {
            XCTAssertEqual(ex.durationMinutes, 45)
        } else {
            XCTFail("Expected valid exercise")
        }
    }

    func testHealthKitMergeSleepDurationHours() {
        let now = Date(timeIntervalSince1970: 1_764_060_000)
        let windowStart = now.addingTimeInterval(-24 * 3600)

        XCTAssertNil(HealthKitManager.mergeSleepDurationHours(intervals: [], windowStart: windowStart, windowEnd: now))

        // Overlapping 4h + 4h with 1h overlap => 7.0h
        let s1 = now.addingTimeInterval(-10 * 3600)
        let e1 = now.addingTimeInterval(-6 * 3600)
        let s2 = now.addingTimeInterval(-7 * 3600)
        let e2 = now.addingTimeInterval(-3 * 3600)
        let merged = HealthKitManager.mergeSleepDurationHours(
            intervals: [(s1, e1), (s2, e2)],
            windowStart: windowStart,
            windowEnd: now
        )
        XCTAssertEqual(merged ?? -1, 7.0, accuracy: 0.01)

        // Interval starting 2h before windowStart => clamped to 3.0h inside window
        let preStart = windowStart.addingTimeInterval(-2 * 3600)
        let inEnd = windowStart.addingTimeInterval(3 * 3600)
        let clamped = HealthKitManager.mergeSleepDurationHours(
            intervals: [(preStart, inEnd)],
            windowStart: windowStart,
            windowEnd: now
        )
        XCTAssertEqual(clamped ?? -1, 3.0, accuracy: 0.01)
    }

    func testDashboardResponseNullsAndFullVitalsDecoding() throws {
        let emptyDashJSON = """
        {
            "profile": {
                "id": 1, "name": "Antonio Latela", "age": 34, "diabetes_type": "Tipo 1",
                "target_low": 70, "target_high": 180, "urgent_low": 54, "urgent_high": 250,
                "carb_ratio": 10.0, "isf": 40.0, "basal_units": 18.0, "unit": "mg/dL",
                "simulation_paused": 0, "simulation_scenario": "normal"
            },
            "latest_reading": null,
            "readings": [],
            "latest_vital": null,
            "anomalies": null,
            "next_reading_in_seconds": 30
        }
        """.data(using: .utf8)!
        let emptyDash = try JSONDecoder().decode(DashboardResponse.self, from: emptyDashJSON)
        XCTAssertNil(emptyDash.latest_reading)
        XCTAssertTrue(emptyDash.readings.isEmpty)
        XCTAssertNil(emptyDash.latest_vital)
        XCTAssertNil(emptyDash.anomalies)

        let fullDashJSON = """
        {
            "profile": {
                "id": 1, "name": "Antonio Latela", "age": 34, "diabetes_type": "Tipo 1",
                "target_low": 70, "target_high": 180, "urgent_low": 54, "urgent_high": 250,
                "carb_ratio": 10.0, "isf": 40.0, "basal_units": 18.0, "unit": "mg/dL",
                "simulation_paused": 0, "simulation_scenario": "normal"
            },
            "latest_reading": {
                "timestamp": "2026-11-27T10:00:00+00:00",
                "glucose": 134.0, "trend_rate": 0.2, "trend_arrow": "→",
                "iob": 1.1, "cob": 12.0, "source": "cgm_sim"
            },
            "readings": [],
            "latest_vital": {
                "timestamp": "2026-11-27T10:00:00+00:00",
                "heart_rate": 72, "hrv": 48, "systolic_bp": 118, "diastolic_bp": 76,
                "spo2": 98.5, "body_temp": 36.6, "steps": 0, "sleep_score": 82,
                "stress_level": 0, "sleep_hours": 0.0, "deep_sleep_min": null,
                "active_calories": 0, "resting_hr": null, "device_source": "apple_watch"
            },
            "anomalies": [
                {
                    "id": 7, "timestamp": "2026-11-27T10:00:00+00:00",
                    "anomaly_type": "stress_hyperglycemia", "severity": "warning",
                    "title": "Stress Elevato", "metrics_summary": "Stress 88", "status": "open"
                }
            ],
            "next_reading_in_seconds": 15
        }
        """.data(using: .utf8)!
        let fullDash = try JSONDecoder().decode(DashboardResponse.self, from: fullDashJSON)
        XCTAssertEqual(fullDash.latest_vital?.steps, 0)
        XCTAssertEqual(fullDash.latest_vital?.stress_level, 0)
        XCTAssertEqual(fullDash.latest_vital?.sleep_hours, 0.0)
        XCTAssertEqual(fullDash.latest_vital?.active_calories, 0)
        XCTAssertNil(fullDash.latest_vital?.deep_sleep_min)
        XCTAssertNil(fullDash.latest_vital?.resting_hr)
        XCTAssertEqual(fullDash.anomalies?.count, 1)
        XCTAssertEqual(fullDash.anomalies?.first?.id, 7)
    }

    func testISO8601OffsetsAndQuickLogEdgeCases() {
        XCTAssertNotNil(Date.fromBackendISO("2026-11-27T12:00:00+05:30"))
        XCTAssertNotNil(Date.fromBackendISO("2026-11-27T12:00:00-04:00"))

        // Leading/trailing decimal separator rejected
        XCTAssertNil(LocaleNumberParser.parseDouble(",5"))
        XCTAssertNil(LocaleNumberParser.parseDouble(".5"))

        // 121-char title rejected
        let longTitle = String(repeating: "a", count: 121)
        if case .success = QuickLogValidator.validate(logType: "meal", title: longTitle, rawValue: "30", unit: "mg/dL") {
            XCTFail("Expected failure for 121-char title")
        }

        // Exercise rounding: "45,6" -> 46
        if case .success(let ex) = QuickLogValidator.validate(logType: "exercise", title: "Corsa", rawValue: "45,6", unit: "mg/dL") {
            XCTAssertEqual(ex.durationMinutes, 46)
        } else {
            XCTFail("Expected valid rounded exercise duration")
        }

        // Unknown logType rejected
        if case .success = QuickLogValidator.validate(logType: "unknown", title: "Test", rawValue: "10", unit: "mg/dL") {
            XCTFail("Expected failure for unknown logType")
        }

        // HealthKitManager sleep merging: out-of-window, inverted, and >24h clamping
        let now = Date(timeIntervalSince1970: 1_764_060_000)
        let windowStart = now.addingTimeInterval(-24 * 3600)
        let outBefore = windowStart.addingTimeInterval(-5 * 3600)
        let outEnd = windowStart.addingTimeInterval(-1 * 3600)
        XCTAssertNil(HealthKitManager.mergeSleepDurationHours(intervals: [(outBefore, outEnd)], windowStart: windowStart, windowEnd: now))

        // Inverted interval
        XCTAssertNil(HealthKitManager.mergeSleepDurationHours(intervals: [(now, windowStart)], windowStart: windowStart, windowEnd: now))

        // >24h interval clamped to 24.0h
        let hugeStart = windowStart.addingTimeInterval(-6 * 3600)
        let hugeEnd = now.addingTimeInterval(6 * 3600)
        let maxSleep = HealthKitManager.mergeSleepDurationHours(intervals: [(hugeStart, hugeEnd)], windowStart: windowStart, windowEnd: now)
        XCTAssertEqual(maxSleep ?? -1, 24.0, accuracy: 0.01)
    }
}
