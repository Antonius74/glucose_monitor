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

                // Ollama Offline Warning Banner
                if !api.ollamaAvailable || api.ollamaModels.isEmpty {
                    HStack(spacing: 8) {
                        Image(systemName: "exclamationmark.triangle.fill")
                            .foregroundStyle(.orange)
                        VStack(alignment: .leading, spacing: 2) {
                            Text("Ollama locale non raggiungibile. Verifica che il servizio Ollama sia avviato sul server.")
                                .font(.caption2)
                                .foregroundStyle(.primary)
                            if let err = api.ollamaError, !err.isEmpty {
                                Text(err)
                                    .font(.caption2)
                                    .foregroundStyle(.secondary)
                            }
                        }
                        Spacer()
                        Button("Riprova") {
                            Task { await api.loadModels() }
                        }
                        .font(.caption2.bold())
                        .buttonStyle(.bordered)
                    }
                    .padding(.horizontal)
                    .padding(.vertical, 8)
                    .background(Color.orange.opacity(0.14))
                }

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
                    .disabled(api.isStreamingChat)
                    .opacity(api.isStreamingChat ? 0.5 : 1.0)
                    .padding(.horizontal)
                    .padding(.vertical, 8)
                }

                // Messages
                ScrollViewReader { proxy in
                    ScrollView {
                        LazyVStack(spacing: 10) {
                            if api.chatMessages.isEmpty {
                                VStack(spacing: 8) {
                                    Image(systemName: "sparkles")
                                        .font(.title2)
                                        .foregroundStyle(.purple)
                                    Text("Nessun messaggio in cronologia")
                                        .font(.subheadline.bold())
                                    Text("Seleziona uno spunto rapido qui sopra o scrivi una domanda su glicemia, pasti, insulina e previsioni ML.")
                                        .font(.caption)
                                        .foregroundStyle(.secondary)
                                        .multilineTextAlignment(.center)
                                }
                                .frame(maxWidth: .infinity)
                                .padding(24)
                                .background(.ultraThinMaterial, in: RoundedRectangle(cornerRadius: 16))
                            } else {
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
                            Color.clear
                                .frame(height: 1)
                                .id("chatBottom")
                        }
                        .padding()
                    }
                    .onAppear {
                        proxy.scrollTo("chatBottom", anchor: .bottom)
                    }
                    .onChange(of: api.chatMessages.count) { _, _ in
                        withAnimation(.easeOut(duration: 0.15)) {
                            proxy.scrollTo("chatBottom", anchor: .bottom)
                        }
                    }
                    .onChange(of: api.chatMessages.last?.content) { _, _ in
                        withAnimation(.easeOut(duration: 0.15)) {
                            proxy.scrollTo("chatBottom", anchor: .bottom)
                        }
                    }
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
                    .disabled(api.isStreamingChat || inputText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                }
                .padding()
                .background(.ultraThinMaterial)
            }
            .navigationTitle("Assistente AI")
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button(role: .destructive) {
                        Task { await api.clearChatHistory() }
                    } label: {
                        Label("Cancella chat", systemImage: "trash")
                    }
                    .disabled(api.isStreamingChat || api.chatMessages.isEmpty)
                }
            }
            .task {
                await api.loadChatHistory()
            }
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
