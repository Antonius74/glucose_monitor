import SwiftUI

struct HealthKitView: View {
    @EnvironmentObject var api: APIClient
    @EnvironmentObject var hk: HealthKitManager

    var body: some View {
        NavigationStack {
            Form {
                Section("Server Backend GlucoPulse") {
                    TextField("URL Backend", text: $api.serverURL)
                        .keyboardType(.URL)
                        .autocorrectionDisabled()
                        .textInputAutocapitalization(.never)
                    Button("Test Connessione & Aggiorna") {
                        Task { await api.refreshAll() }
                    }
                }

                Section("Apple Health & Apple Watch") {
                    Text(hk.statusMessage)
                        .font(.caption)
                        .foregroundStyle(.secondary)

                    Button("Autorizza Apple HealthKit") {
                        Task { await hk.requestAuthorization() }
                    }

                    Button("Sincronizza HealthKit → Backend") {
                        Task { await hk.syncToBackend(api: api) }
                    }
                    .disabled(!hk.isAuthorized)
                }

                Section("Metriche Wearable Live") {
                    LabeledContent("Frequenza Cardiaca", value: "\(api.dashboard?.latest_vital?.heart_rate ?? hk.heartRate) bpm")
                    LabeledContent("HRV (SDNN)", value: "\(api.dashboard?.latest_vital?.hrv ?? hk.hrv) ms")
                    LabeledContent("Stress Wearable", value: "\(api.dashboard?.latest_vital?.stress_level ?? 28)/100")
                    LabeledContent("Sonno Notturno", value: String(format: "%.1f h", api.dashboard?.latest_vital?.sleep_hours ?? hk.sleepHours))
                    LabeledContent("Passi Oggi", value: "\(api.dashboard?.latest_vital?.steps ?? hk.steps)")
                }
            }
            .navigationTitle("HealthKit & Watch")
        }
    }
}
