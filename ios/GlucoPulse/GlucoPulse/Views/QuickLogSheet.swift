import SwiftUI

struct QuickLogSheet: View {
    @EnvironmentObject var api: APIClient
    @Environment(\.dismiss) var dismiss

    @State private var logType = "meal"
    @State private var title = ""
    @State private var value = ""

    var body: some View {
        NavigationStack {
            Form {
                Picker("Tipo Evento", selection: $logType) {
                    Text("🍽️ Pasto (g CHO)").tag("meal")
                    Text("💉 Insulina (U)").tag("insulin")
                    Text("🏃 Attività (min)").tag("exercise")
                    Text("🩸 Glicemia (mg/dL)").tag("glucose")
                }

                if logType != "glucose" {
                    TextField("Descrizione", text: $title)
                }
                TextField(valuePlaceholder, text: $value)
                    .keyboardType(.decimalPad)
            }
            .navigationTitle("Registra Evento")
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Annulla") { dismiss() }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Salva") {
                        Task {
                            let num = Double(value) ?? 0
                            if logType == "glucose" {
                                await api.ingestGlucose(num, source: "ios_manual")
                            } else if logType == "meal" {
                                await api.logEvent(type: "meal", title: title.isEmpty ? "Pasto" : title, carbs: num)
                            } else if logType == "insulin" {
                                await api.logEvent(type: "insulin", title: title.isEmpty ? "Bolo" : title, insulin: num)
                            } else {
                                await api.logEvent(type: "exercise", title: title.isEmpty ? "Attività" : title, duration: Int(num))
                            }
                            dismiss()
                        }
                    }
                }
            }
        }
    }

    private var valuePlaceholder: String {
        switch logType {
        case "meal": return "Carboidrati (g)"
        case "insulin": return "Unità (U)"
        case "exercise": return "Durata (min)"
        default: return "Glicemia (mg/dL)"
        }
    }
}
