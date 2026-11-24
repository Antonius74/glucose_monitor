import SwiftUI

@main
struct GlucoPulseApp: App {
    @StateObject private var api = APIClient()
    @StateObject private var hk = HealthKitManager()

    var body: some Scene {
        WindowGroup {
            TabView {
                DashboardView()
                    .tabItem { Label("Live", systemImage: "waveform.path.ecg") }

                AnalyticsView()
                    .tabItem { Label("Analisi ML", systemImage: "chart.xyaxis.line") }

                HealthKitView()
                    .tabItem { Label("HealthKit", systemImage: "applewatch") }

                AssistantView()
                    .tabItem { Label("AI Chat", systemImage: "sparkles") }
            }
            .environmentObject(api)
            .environmentObject(hk)
            .preferredColorScheme(.dark)
            .task {
                await api.refreshAll()
                await api.loadModels()
                api.startAutoRefresh()
            }
        }
    }
}
