import SwiftUI

struct AssistantView: View {
    @EnvironmentObject var api: APIClient
    @State private var inputText = ""

    var body: some View {
        NavigationStack {
            VStack(spacing: 0) {
                // Model Picker
                HStack {
                    Text("Modello Ollama:")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                    Picker("Modello", selection: $api.selectedModel) {
                        ForEach(api.ollamaModels) { m in
                            Text(m.name).tag(m.name)
                        }
                        if api.ollamaModels.isEmpty {
                            Text(api.selectedModel).tag(api.selectedModel)
                        }
                    }
                    .pickerStyle(.menu)
                    Spacer()
                    Button {
                        Task { await api.loadModels() }
                    } label: {
                        Image(systemName: "arrow.clockwise")
                    }
                }
                .padding(.horizontal)
                .padding(.vertical, 8)
                .background(.ultraThinMaterial)

                // Quick Prompts
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 8) {
                        QuickChip("🍽️ Cosa mangio ora?") {
                            Task { await api.sendChat("Cosa posso mangiare adesso considerando glicemia, IOB e COB?") }
                        }
                        QuickChip("💉 Orario bolo?") {
                            Task { await api.sendChat("Quando fare il prossimo bolo di insulina e con quanto pre-bolo?") }
                        }
                        QuickChip("📈 Analisi trend") {
                            Task { await api.sendChat("Analizza il mio trend attuale e la previsione ML.") }
                        }
                    }
                    .padding(.horizontal)
                    .padding(.vertical, 8)
                }

                // Messages
                ScrollView {
                    LazyVStack(spacing: 10) {
                        ForEach(api.chatMessages) { msg in
                            HStack {
                                if msg.role == "user" { Spacer() }
                                VStack(alignment: .leading, spacing: 4) {
                                    if let m = msg.model, msg.role != "user" {
                                        Text(m).font(.caption2).foregroundStyle(.purple)
                                    }
                                    Text(msg.content)
                                        .font(.subheadline)
                                }
                                .padding(12)
                                .background(
                                    msg.role == "user" ? Color.cyan.opacity(0.2) : Color.secondary.opacity(0.15),
                                    in: RoundedRectangle(cornerRadius: 16)
                                )
                                if msg.role != "user" { Spacer() }
                            }
                        }
                    }
                    .padding()
                }

                // Input Bar
                HStack(spacing: 8) {
                    TextField("Chiedi su pasti, insulina, trend...", text: $inputText)
                        .textFieldStyle(.roundedBorder)
                    Button("Invia") {
                        let q = inputText
                        inputText = ""
                        Task { await api.sendChat(q) }
                    }
                    .buttonStyle(.borderedProminent)
                    .disabled(api.isStreamingChat || inputText.trimmingCharacters(in: .whitespaces).isEmpty)
                }
                .padding()
                .background(.ultraThinMaterial)
            }
            .navigationTitle("Assistente AI")
        }
    }
}

struct QuickChip: View {
    let title: String
    let action: () -> Void
    init(_ title: String, action: @escaping () -> Void) {
        self.title = title
        self.action = action
    }
    var body: some View {
        Button(title, action: action)
            .font(.caption.bold())
            .padding(.horizontal, 12)
            .padding(.vertical, 6)
            .background(Color.secondary.opacity(0.15), in: Capsule())
    }
}
