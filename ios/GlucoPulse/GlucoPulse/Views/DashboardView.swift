import SwiftUI
import Charts

struct DashboardView: View {
    @EnvironmentObject var api: APIClient
    @State private var showLogSheet = false

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(spacing: 16) {
                    if let err = api.lastError {
                        Text(err)
                            .font(.caption)
                            .foregroundStyle(.red)
                            .padding(10)
                            .frame(maxWidth: .infinity)
                            .background(.red.opacity(0.12), in: RoundedRectangle(cornerRadius: 12))
                    }

                    // Anomaly Alert Banner
                    if let anom = api.dashboard?.anomalies?.first(where: { $0.status == "open" }) {
                        VStack(alignment: .leading, spacing: 8) {
                            HStack {
                                Label(anom.title, systemImage: "exclamationmark.triangle.fill")
                                    .font(.subheadline.bold())
                                    .foregroundStyle(.orange)
                                Spacer()
                            }
                            Text(anom.metrics_summary)
                                .font(.caption)
                                .foregroundStyle(.secondary)
                            Button("🤖 Chiedi ad Antonio via Ollama") {
                                Task { await api.askLLMForAnomaly(anom.id) }
                            }
                            .buttonStyle(.borderedProminent)
                            .tint(.purple)
                            .font(.caption.bold())
                        }
                        .padding()
                        .background(Color.orange.opacity(0.12), in: RoundedRectangle(cornerRadius: 16))
                    }

                    // Live CGM Hero Card
                    if let latest = api.dashboard?.latest_reading {
                        VStack(spacing: 12) {
                            HStack {
                                Text(statusLabel(latest.glucose))
                                    .font(.caption.bold())
                                    .padding(.horizontal, 10)
                                    .padding(.vertical, 4)
                                    .background(statusColor(latest.glucose).opacity(0.2), in: Capsule())
                                    .foregroundStyle(statusColor(latest.glucose))
                                Spacer()
                                Button("⚡ +30s") {
                                    Task { await api.triggerSimulatedReading() }
                                }
                                .font(.caption.bold())
                                .buttonStyle(.bordered)
                            }

                            HStack(alignment: .center) {
                                VStack(alignment: .leading, spacing: 4) {
                                    HStack(alignment: .firstTextBaseline, spacing: 6) {
                                        Text("\(Int(latest.glucose.rounded()))")
                                            .font(.system(size: 62, weight: .heavy, design: .rounded))
                                            .foregroundStyle(statusColor(latest.glucose))
                                        Text("mg/dL")
                                            .font(.subheadline)
                                            .foregroundStyle(.secondary)
                                    }
                                    Text(String(format: "%+.2f mg/dL/min", latest.trend_rate))
                                        .font(.caption.monospacedDigit())
                                        .foregroundStyle(.secondary)
                                }
                                Spacer()
                                Text(latest.trend_arrow)
                                    .font(.system(size: 40, weight: .bold))
                                    .frame(width: 74, height: 74)
                                    .background(statusColor(latest.glucose).opacity(0.15), in: Circle())
                                    .overlay(Circle().stroke(statusColor(latest.glucose), lineWidth: 3))
                            }

                            HStack {
                                MetricPill(title: "IOB", value: String(format: "%.2f U", latest.iob), color: .cyan)
                                MetricPill(title: "COB", value: String(format: "%.1f g", latest.cob), color: .orange)
                                if let p60 = api.prediction?.points.first(where: { $0.minutes_ahead == 60 }) {
                                    MetricPill(title: "ML +60m", value: "\(Int(p60.predicted))", color: .purple)
                                }
                            }
                        }
                        .padding()
                        .background(.ultraThinMaterial, in: RoundedRectangle(cornerRadius: 20))
                    }

                    // CGM + ML Chart
                    if let readings = api.dashboard?.readings, !readings.isEmpty {
                        VStack(alignment: .leading, spacing: 8) {
                            Text("Trend Glicemico & Previsione ML")
                                .font(.headline)
                            Chart {
                                RectangleMark(yStart: .value("Min", 70), yEnd: .value("Max", 180))
                                    .foregroundStyle(.green.opacity(0.08))

                                ForEach(Array(readings.suffix(60).enumerated()), id: \.offset) { idx, item in
                                    LineMark(
                                        x: .value("Idx", idx),
                                        y: .value("mg/dL", item.glucose)
                                    )
                                    .foregroundStyle(.cyan)
                                    .lineStyle(StrokeStyle(lineWidth: 2.5))
                                }

                                if let pts = api.prediction?.points {
                                    let baseIdx = min(readings.count, 60)
                                    ForEach(Array(pts.enumerated()), id: \.offset) { i, pt in
                                        LineMark(
                                            x: .value("Idx", baseIdx + (i + 1) * 3),
                                            y: .value("mg/dL", pt.predicted)
                                        )
                                        .foregroundStyle(.purple)
                                        .lineStyle(StrokeStyle(lineWidth: 2.5, dash: [5, 4]))
                                    }
                                }
                            }
                            .chartYScale(domain: 40...260)
                            .frame(height: 210)
                        }
                        .padding()
                        .background(.ultraThinMaterial, in: RoundedRectangle(cornerRadius: 20))
                    }
                }
                .padding()
            }
            .navigationTitle("GlucoPulse Live")
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button { showLogSheet = true } label: {
                        Label("Log", systemImage: "plus.circle.fill")
                    }
                }
            }
            .sheet(isPresented: $showLogSheet) {
                QuickLogSheet()
            }
            .refreshable {
                await api.refreshAll()
            }
        }
    }

    private func statusColor(_ g: Double) -> Color {
        if g < 70 { return .red }
        if g <= 180 { return .green }
        return .orange
    }

    private func statusLabel(_ g: Double) -> String {
        if g < 54 { return "Ipoglicemia Severa" }
        if g < 70 { return "Basso (Ipo)" }
        if g <= 180 { return "In Range" }
        if g <= 250 { return "Alto (Iper)" }
        return "Iperglicemia Severa"
    }
}

struct MetricPill: View {
    let title: String
    let value: String
    let color: Color

    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(title).font(.caption2).foregroundStyle(.secondary)
            Text(value).font(.subheadline.bold().monospacedDigit()).foregroundStyle(color)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(10)
        .background(color.opacity(0.1), in: RoundedRectangle(cornerRadius: 12))
    }
}
