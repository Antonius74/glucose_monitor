import Foundation
import HealthKit

@MainActor
final class HealthKitManager: ObservableObject {
    private let store = HKHealthStore()

    @Published var isAuthorized = false
    @Published var latestGlucose: Double?
    @Published var heartRate: Int = 72
    @Published var hrv: Int = 50
    @Published var steps: Int = 0
    @Published var activeCalories: Int = 0
    @Published var sleepHours: Double = 7.4
    @Published var statusMessage: String = "Pronto per autorizzazione HealthKit"

    func requestAuthorization() async {
        guard HKHealthStore.isHealthDataAvailable() else {
            statusMessage = "HealthKit non disponibile su questo dispositivo"
            return
        }

        let readTypes: Set<HKObjectType> = [
            HKObjectType.quantityType(forIdentifier: .bloodGlucose)!,
            HKObjectType.quantityType(forIdentifier: .heartRate)!,
            HKObjectType.quantityType(forIdentifier: .heartRateVariabilitySDNN)!,
            HKObjectType.quantityType(forIdentifier: .stepCount)!,
            HKObjectType.quantityType(forIdentifier: .activeEnergyBurned)!,
            HKObjectType.categoryType(forIdentifier: .sleepAnalysis)!
        ]

        do {
            try await store.requestAuthorization(toShare: [], read: readTypes)
            isAuthorized = true
            statusMessage = "HealthKit autorizzato"
            await fetchLatestMetrics()
        } catch {
            statusMessage = "Errore HealthKit: \(error.localizedDescription)"
        }
    }

    func fetchLatestMetrics() async {
        guard isAuthorized else { return }
        if let bg = await queryLatestQuantity(.bloodGlucose, unit: HKUnit(from: "mg/dL")) {
            latestGlucose = bg
        }
        if let hr = await queryLatestQuantity(.heartRate, unit: HKUnit.count().unitDivided(by: .minute())) {
            heartRate = Int(hr.rounded())
        }
        if let hrvVal = await queryLatestQuantity(.heartRateVariabilitySDNN, unit: HKUnit.secondUnit(with: .milli)) {
            hrv = Int(hrvVal.rounded())
        }
        if let st = await queryTodaySum(.stepCount, unit: .count()) {
            steps = Int(st.rounded())
        }
        if let cal = await queryTodaySum(.activeEnergyBurned, unit: .kilocalorie()) {
            activeCalories = Int(cal.rounded())
        }
        statusMessage = "Metriche aggiornate da Apple Health"
    }

    func syncToBackend(api: APIClient) async {
        await fetchLatestMetrics()
        if let bg = latestGlucose {
            await api.ingestGlucose(bg, source: "apple_healthkit")
        }
        await api.syncAppleWatch(
            hr: heartRate,
            hrv: hrv,
            steps: steps,
            calories: activeCalories,
            sleepHours: sleepHours
        )
        statusMessage = "Sincronizzato con GlucoPulse Backend"
    }

    private func queryLatestQuantity(_ id: HKQuantityTypeIdentifier, unit: HKUnit) async -> Double? {
        guard let type = HKQuantityType.quantityType(forIdentifier: id) else { return nil }
        let sort = NSSortDescriptor(key: HKSampleSortIdentifierEndDate, ascending: false)
        return await withCheckedContinuation { cont in
            let q = HKSampleQuery(sampleType: type, predicate: nil, limit: 1, sortDescriptors: [sort]) { _, samples, _ in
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
            let q = HKStatisticsQuery(quantityType: type, quantitySamplePredicate: pred, options: .cumulativeSum) { _, stats, _ in
                let val = stats?.sumQuantity()?.doubleValue(for: unit)
                cont.resume(returning: val)
            }
            store.execute(q)
        }
    }
}
