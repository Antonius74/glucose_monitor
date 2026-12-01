import SwiftUI

struct HealthKitView: View {
    @EnvironmentObject var api: APIClient
    @EnvironmentObject var hk: HealthKitManager
    @State private var isTestingConnection = false

    private var unit: String {
        api.dashboard?.profile.unit ?? "mg/dL"
    }

    private var statusColor: Color {
        if hk.lastSyncSuccess == false { return .red }
        if hk.lastSyncSuccess == true { return .green }
        return .secondary
    }

    var body: some View {
        NavigationStack {
            Form {
                Section("Server Backend GlucoPulse") {
                    TextField("URL Backend", text: $api.serverURL)
                        .keyboardType(.URL)
                        .autocorrectionDisabled()
                        .textInputAutocapitalization(.never)
                        .onSubmit {
                            api.serverURL = APIClient.normalizeServerURL(api.serverURL)
                        }

                    Button {
                        Task {
                            api.serverURL = APIClient.normalizeServerURL(api.serverURL)
                            isTestingConnection = true
                            await api.refreshAll()
                            await api.loadModels()
                            isTestingConnection = false
                        }
                    } label: {
                        HStack {
                            Text("Test Connessione & Aggiorna")
                            Spacer()
                            if isTestingConnection {
                                ProgressView()
                                    .controlSize(.small)
                            }
                        }
                    }
                    .disabled(isTestingConnection)

                    if let err = api.lastError {
                        Label(err, systemImage: "xmark.octagon.fill")
                            .font(.caption)
                            .foregroundStyle(.red)
                    } else if let dash = api.dashboard {
                        Label(
                            "Connesso • Prossima lettura tra \(dash.next_reading_in_seconds)s",
                            systemImage: "checkmark.circle.fill"
                        )
                        .font(.caption)
                        .foregroundStyle(.green)
                    }
                }

                Section("Apple Health & Apple Watch") {
                    Text(hk.statusMessage)
                        .font(.caption)
                        .foregroundStyle(statusColor)

                    Button("Richiedi Permessi Apple HealthKit") {
                        Task { await hk.requestAuthorization() }
                    }
                    .disabled(!hk.isHealthKitAvailable || hk.isSyncing)

                    Button("Sincronizza HealthKit → Backend") {
                        Task { await hk.syncToBackend(api: api) }
                    }
                    .disabled(!hk.hasAnySample || hk.isSyncing)

                    if hk.availability == .noSamplesOrDenied || hk.availability == .unavailable {
                        Text("Nessun campione reale disponibile in Apple Health (normale su Simulatore vuoto, dispositivo non supportato o permessi di lettura negati).")
                            .font(.caption2)
                            .foregroundStyle(.secondary)

                        Button("Simula Sync Apple Watch (Demo)") {
                            Task { await hk.syncSimulatedWatchDemo(api: api) }
                        }
                        .disabled(hk.isSyncing)
                    }
                }

                Section("Apple HealthKit (Dispositivo Locale)") {
                    LabeledContent(
                        "Glicemia HealthKit",
                        value: hk.latestGlucose.map { "\(GlucoseUnitHelper.formatGlucose($0, unit: unit)) \(unit)" } ?? "Nessun dato"
                    )
                    LabeledContent(
                        "Frequenza Cardiaca",
                        value: hk.heartRate.map { "\($0) bpm" } ?? "Nessun dato"
                    )
                    LabeledContent(
                        "HRV (SDNN)",
                        value: hk.hrv.map { "\($0) ms" } ?? "Nessun dato"
                    )
                    LabeledContent(
                        "Sonno (24h)",
                        value: hk.sleepHours.map { String(format: "%.1f h", $0) } ?? "Nessun dato"
                    )
                    LabeledContent(
                        "Passi Oggi",
                        value: hk.steps.map { "\($0)" } ?? "Nessun dato"
                    )
                    LabeledContent(
                        "Calorie Attive Oggi",
                        value: hk.activeCalories.map { "\($0) kcal" } ?? "Nessun dato"
                    )
                }

                Section("Telemetria Wearable Backend") {
                    if let vital = api.dashboard?.latest_vital {
                        LabeledContent("Sorgente", value: vital.device_source ?? "apple_watch")
                        LabeledContent("Frequenza Cardiaca", value: "\(vital.heart_rate) bpm")
                        LabeledContent("HRV (SDNN)", value: "\(vital.hrv) ms")
                        LabeledContent(
                            "Stress Wearable",
                            value: vital.stress_level.map { "\($0)/100" } ?? "—"
                        )
                        LabeledContent(
                            "Sonno Notturno",
                            value: vital.sleep_hours.map { String(format: "%.1f h", $0) } ?? "—"
                        )
                        LabeledContent("Passi Oggi", value: "\(vital.steps)")
                        LabeledContent(
                            "Calorie Attive",
                            value: vital.active_calories.map { "\($0) kcal" } ?? "—"
                        )
                    } else {
                        Text("Nessuna telemetria ricevuta dal backend")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                }
            }
            .navigationTitle("HealthKit & Watch")
        }
    }
}
