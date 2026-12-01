import SwiftUI

struct QuickLogSheet: View {
    @EnvironmentObject var api: APIClient
    @Environment(\.dismiss) var dismiss

    @State private var logType = "meal"
    @State private var title = ""
    @State private var value = ""
    @State private var errorMessage: String?
    @State private var isSubmitting = false

    private var unit: String {
        api.dashboard?.profile.unit ?? "mg/dL"
    }

    var body: some View {
        NavigationStack {
            Form {
                Picker("Tipo Evento", selection: $logType) {
                    Text("🍽️ Pasto (g CHO)").tag("meal")
                    Text("💉 Insulina (U)").tag("insulin")
                    Text("🏃 Attività (min)").tag("exercise")
                    Text("🩸 Glicemia (\(unit))").tag("glucose")
                }

                if logType != "glucose" {
                    TextField("Descrizione", text: $title)
                }

                TextField(valuePlaceholder, text: $value)
                    .keyboardType(.decimalPad)

                if let errorMessage {
                    Section {
                        Label(errorMessage, systemImage: "exclamationmark.triangle.fill")
                            .font(.caption)
                            .foregroundStyle(.red)
                    }
                }
            }
            .navigationTitle("Registra Evento")
            .interactiveDismissDisabled(isSubmitting)
            .onChange(of: logType) { _, _ in
                errorMessage = nil
            }
            .onChange(of: title) { _, _ in
                errorMessage = nil
            }
            .onChange(of: value) { _, _ in
                errorMessage = nil
            }
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Annulla") { dismiss() }
                        .disabled(isSubmitting)
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button {
                        Task { await submit() }
                    } label: {
                        if isSubmitting {
                            ProgressView()
                                .controlSize(.small)
                        } else {
                            Text("Salva")
                        }
                    }
                    .disabled(isSubmitting)
                }
            }
        }
    }

    private func submit() async {
        errorMessage = nil
        let result = QuickLogValidator.validate(
            logType: logType,
            title: title,
            rawValue: value,
            unit: unit
        )

        let validated: ValidatedLog
        switch result {
        case .success(let v):
            validated = v
        case .failure(let err):
            errorMessage = err.message
            return
        }

        isSubmitting = true
        defer { isSubmitting = false }

        let success: Bool
        switch validated.logType {
        case "glucose":
            success = await api.ingestGlucose(validated.mgdlGlucose ?? validated.numericValue, source: "ios_manual")
        case "meal":
            success = await api.logEvent(type: "meal", title: validated.title, carbs: validated.numericValue)
        case "insulin":
            success = await api.logEvent(type: "insulin", title: validated.title, insulin: validated.numericValue)
        default:
            success = await api.logEvent(
                type: "exercise",
                title: validated.title,
                duration: validated.durationMinutes ?? Int(validated.numericValue.rounded())
            )
        }

        if success {
            dismiss()
        } else {
            errorMessage = api.lastError ?? "Salvataggio non riuscito. Verifica la connessione al server."
        }
    }

    private var valuePlaceholder: String {
        switch logType {
        case "meal": return "Carboidrati (g)"
        case "insulin": return "Unità (U)"
        case "exercise": return "Durata (min)"
        default: return "Glicemia (\(unit))"
        }
    }
}
