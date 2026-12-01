import Foundation
import HealthKit

enum HealthKitAvailability: Equatable {
    case unavailable
    case notRequested
    case noSamplesOrDenied
    case partialData
    case fullData
}

@MainActor
final class HealthKitManager: ObservableObject {
    private let store = HKHealthStore()

    @Published var isHealthKitAvailable: Bool = HKHealthStore.isHealthDataAvailable()
    @Published var hasRequestedAuthorization = false
    @Published var isSyncing = false
    @Published var availability: HealthKitAvailability = HKHealthStore.isHealthDataAvailable()
        ? .notRequested
        : .unavailable

    @Published var latestGlucose: Double?
    @Published var heartRate: Int?
    @Published var hrv: Int?
    @Published var steps: Int?
    @Published var activeCalories: Int?
    @Published var sleepHours: Double?
    @Published var lastSyncSuccess: Bool?
    @Published var statusMessage: String = HKHealthStore.isHealthDataAvailable()
        ? "Pronto per richiesta permessi Apple HealthKit"
        : "HealthKit non disponibile su questo dispositivo"

    var hasGlucoseSample: Bool { latestGlucose != nil }
    var hasHeartRateSample: Bool { heartRate != nil }
    var hasHRVSample: Bool { hrv != nil }
    var hasStepsSample: Bool { steps != nil }
    var hasCaloriesSample: Bool { activeCalories != nil }
    var hasSleepSample: Bool { sleepHours != nil }

    var hasAnyWearableSample: Bool {
        hasHeartRateSample || hasHRVSample || hasStepsSample || hasCaloriesSample || hasSleepSample
    }

    var hasAnySample: Bool {
        hasGlucoseSample || hasAnyWearableSample
    }

    private var readTypes: Set<HKObjectType> {
        let quantityIds: [HKQuantityTypeIdentifier] = [
            .bloodGlucose,
            .heartRate,
            .heartRateVariabilitySDNN,
            .stepCount,
            .activeEnergyBurned
        ]
        var types = Set<HKObjectType>(
            quantityIds.compactMap { HKObjectType.quantityType(forIdentifier: $0) }
        )
        if let sleepType = HKObjectType.categoryType(forIdentifier: .sleepAnalysis) {
            types.insert(sleepType)
        }
        return types
    }

    nonisolated private static let asleepCategoryValues: Set<Int> = [
        HKCategoryValueSleepAnalysis.asleepUnspecified.rawValue,
        HKCategoryValueSleepAnalysis.asleepCore.rawValue,
        HKCategoryValueSleepAnalysis.asleepDeep.rawValue,
        HKCategoryValueSleepAnalysis.asleepREM.rawValue
    ]

    nonisolated static func mergeSleepDurationHours(
        intervals: [(start: Date, end: Date)],
        windowStart: Date,
        windowEnd: Date
    ) -> Double? {
        let clamped = intervals.compactMap { pair -> (start: Date, end: Date)? in
            let s = max(pair.start, windowStart)
            let e = min(pair.end, windowEnd)
            return e > s ? (s, e) : nil
        }
        guard !clamped.isEmpty else { return nil }

        let sorted = clamped.sorted {
            $0.start == $1.start ? $0.end < $1.end : $0.start < $1.start
        }

        var merged: [(start: Date, end: Date)] = []
        for item in sorted {
            if let last = merged.last, item.start <= last.end {
                merged[merged.count - 1].end = max(last.end, item.end)
            } else {
                merged.append(item)
            }
        }

        let seconds = merged.reduce(0.0) { $0 + $1.end.timeIntervalSince($1.start) }
        let roundedHours = (seconds / 3600.0 * 10.0).rounded() / 10.0
        return min(24.0, max(0.0, roundedHours))
    }

    func requestAuthorization() async {
        let available = HKHealthStore.isHealthDataAvailable()
        isHealthKitAvailable = available
        guard available else {
            availability = .unavailable
            lastSyncSuccess = nil
            statusMessage = "HealthKit non disponibile su questo dispositivo"
            return
        }

        let types = readTypes
        guard !types.isEmpty else {
            availability = .unavailable
            statusMessage = "Nessun tipo HealthKit supportato"
            return
        }

        do {
            try await store.requestAuthorization(toShare: [], read: types)
            hasRequestedAuthorization = true
            await fetchLatestMetrics()
        } catch {
            availability = .noSamplesOrDenied
            lastSyncSuccess = false
            statusMessage = "Errore HealthKit: \(error.localizedDescription)"
        }
    }

    func fetchLatestMetrics() async {
        guard HKHealthStore.isHealthDataAvailable() else {
            isHealthKitAvailable = false
            availability = .unavailable
            statusMessage = "HealthKit non disponibile su questo dispositivo"
            return
        }
        guard hasRequestedAuthorization else { return }

        async let bgTask = queryLatestQuantity(.bloodGlucose, unit: HKUnit(from: "mg/dL"))
        async let hrTask = queryLatestQuantity(.heartRate, unit: HKUnit.count().unitDivided(by: .minute()))
        async let hrvTask = queryLatestQuantity(.heartRateVariabilitySDNN, unit: HKUnit.secondUnit(with: .milli))
        async let stepsTask = queryTodaySum(.stepCount, unit: .count())
        async let calTask = queryTodaySum(.activeEnergyBurned, unit: .kilocalorie())
        async let sleepTask = queryRecentSleepHours()

        let (bg, hr, hrvVal, st, cal, sleep) = await (bgTask, hrTask, hrvTask, stepsTask, calTask, sleepTask)

        latestGlucose = bg
        heartRate = hr.map { Int($0.rounded()) }
        hrv = hrvVal.map { Int($0.rounded()) }
        steps = st.map { Int($0.rounded()) }
        activeCalories = cal.map { Int($0.rounded()) }
        sleepHours = sleep

        let availableCount = [
            hasGlucoseSample,
            hasHeartRateSample,
            hasHRVSample,
            hasStepsSample,
            hasCaloriesSample,
            hasSleepSample
        ].filter { $0 }.count

        if availableCount == 0 {
            availability = .noSamplesOrDenied
            statusMessage = "Richiesta completata, ma nessun campione trovato in Apple Health (normale su Simulatore vuoto o permessi di lettura negati)"
        } else if hasHeartRateSample && hasHRVSample && hasStepsSample && hasCaloriesSample && hasSleepSample {
            availability = .fullData
            statusMessage = "Tutte le metriche wearable lette da Apple Health"
        } else {
            availability = .partialData
            statusMessage = "Metriche parziali lette da Apple Health (\(availableCount)/6 disponibili)"
        }
    }

    func syncToBackend(api: APIClient) async {
        guard !isSyncing else { return }
        isSyncing = true
        defer { isSyncing = false }

        await fetchLatestMetrics()
        guard hasAnySample else {
            lastSyncSuccess = false
            statusMessage = "Nessun campione HealthKit reale da sincronizzare"
            return
        }

        var allSucceeded = true
        var didAttemptUpload = false
        var firstError: String?

        if let bg = latestGlucose {
            guard bg.isFinite else {
                lastSyncSuccess = false
                statusMessage = "Glicemia HealthKit non valida (valore non finito)"
                return
            }
            guard (20.0...600.0).contains(bg) else {
                lastSyncSuccess = false
                statusMessage = "Glicemia HealthKit fuori intervallo clinico (\(Int(bg.rounded())) mg/dL)"
                return
            }
            didAttemptUpload = true
            let ok = await api.ingestGlucose(
                bg,
                source: "apple_healthkit",
                refreshAfter: !hasAnyWearableSample
            )
            if !ok {
                allSucceeded = false
                firstError = api.lastError
            }
        }

        if hasAnyWearableSample {
            didAttemptUpload = true
            let ok = await api.syncAppleWatch(
                hr: heartRate,
                hrv: hrv,
                steps: steps,
                calories: activeCalories,
                sleepHours: sleepHours,
                refreshAfter: true
            )
            if !ok {
                allSucceeded = false
                if firstError == nil {
                    firstError = api.lastError
                }
            }
        }

        if didAttemptUpload && allSucceeded {
            lastSyncSuccess = true
            statusMessage = "Sincronizzato con GlucoPulse Backend"
        } else {
            lastSyncSuccess = false
            statusMessage = "Errore sincronizzazione: \(firstError ?? api.lastError ?? "richiesta fallita")"
        }
    }

    func syncSimulatedWatchDemo(api: APIClient) async {
        guard !isSyncing else { return }
        isSyncing = true
        defer { isSyncing = false }

        let ok = await api.syncAppleWatch(
            hr: nil,
            hrv: nil,
            steps: nil,
            calories: nil,
            sleepHours: nil,
            refreshAfter: true
        )
        if ok {
            lastSyncSuccess = true
            statusMessage = "Sync simulato Apple Watch inviato al backend"
        } else {
            lastSyncSuccess = false
            statusMessage = "Errore sync demo: \(api.lastError ?? "richiesta fallita")"
        }
    }

    // MARK: - HealthKit Queries

    private func queryLatestQuantity(_ id: HKQuantityTypeIdentifier, unit: HKUnit) async -> Double? {
        guard let type = HKQuantityType.quantityType(forIdentifier: id) else { return nil }
        let sort = NSSortDescriptor(key: HKSampleSortIdentifierEndDate, ascending: false)
        return await withCheckedContinuation { cont in
            let q = HKSampleQuery(sampleType: type, predicate: nil, limit: 1, sortDescriptors: [sort]) { _, samples, error in
                guard error == nil else {
                    cont.resume(returning: nil)
                    return
                }
                let val = (samples?.first as? HKQuantitySample)?.quantity.doubleValue(for: unit)
                cont.resume(returning: val)
            }
            store.execute(q)
        }
    }

    private func queryTodaySum(_ id: HKQuantityTypeIdentifier, unit: HKUnit) async -> Double? {
        guard let type = HKQuantityType.quantityType(forIdentifier: id) else { return nil }
        let start = Calendar.current.startOfDay(for: Date())
        let pred = HKQuery.predicateForSamples(withStart: start, end: Date(), options: .strictStartDate)
        return await withCheckedContinuation { cont in
            let q = HKStatisticsQuery(quantityType: type, quantitySamplePredicate: pred, options: .cumulativeSum) { _, stats, error in
                guard error == nil else {
                    cont.resume(returning: nil)
                    return
                }
                let val = stats?.sumQuantity()?.doubleValue(for: unit)
                cont.resume(returning: val)
            }
            store.execute(q)
        }
    }

    private func queryRecentSleepHours() async -> Double? {
        guard let sleepType = HKObjectType.categoryType(forIdentifier: .sleepAnalysis) else {
            return nil
        }
        let windowEnd = Date()
        let windowStart = windowEnd.addingTimeInterval(-24 * 3600)
        let pred = HKQuery.predicateForSamples(withStart: windowStart, end: windowEnd, options: [])
        let sort = NSSortDescriptor(key: HKSampleSortIdentifierStartDate, ascending: true)

        let rawIntervals: [(start: Date, end: Date)] = await withCheckedContinuation { cont in
            let q = HKSampleQuery(
                sampleType: sleepType,
                predicate: pred,
                limit: HKObjectQueryNoLimit,
                sortDescriptors: [sort]
            ) { _, samples, error in
                guard error == nil, let categorySamples = samples as? [HKCategorySample] else {
                    cont.resume(returning: [])
                    return
                }
                let intervals = categorySamples.compactMap { sample -> (start: Date, end: Date)? in
                    guard Self.asleepCategoryValues.contains(sample.value) else { return nil }
                    return (sample.startDate, sample.endDate)
                }
                cont.resume(returning: intervals)
            }
            store.execute(q)
        }

        return Self.mergeSleepDurationHours(
            intervals: rawIntervals,
            windowStart: windowStart,
            windowEnd: windowEnd
        )
    }
}
