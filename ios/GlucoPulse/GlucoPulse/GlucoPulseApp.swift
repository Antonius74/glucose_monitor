import SwiftUI

@main
struct GlucoPulseApp: App {
    @StateObject private var api = APIClient()
    @StateObject private var hk = HealthKitManager()
    @State private var selectedTab: Int = 0

    var body: some Scene {
        WindowGroup {
            TabView(selection: $selectedTab) {
                DashboardView(onOpenAssistant: { selectedTab = 3 })
                    .tabItem { Label("Live", systemImage: "waveform.path.ecg") }
                    .tag(0)

                AnalyticsView()
                    .tabItem { Label("Analisi ML", systemImage: "chart.xyaxis.line") }
                    .tag(1)

                HealthKitView()
                    .tabItem { Label("HealthKit", systemImage: "applewatch") }
                    .tag(2)

                AssistantView()
                    .tabItem { Label("AI Chat", systemImage: "sparkles") }
                    .tag(3)
            }
            .environmentObject(api)
            .environmentObject(hk)
            .preferredColorScheme(.dark)
            .task {
                await api.refreshAll()
                await api.loadModels()
                await api.loadChatHistory()
                api.startAutoRefresh()
            }
        }
    }
}
