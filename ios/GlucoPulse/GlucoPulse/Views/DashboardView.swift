import SwiftUI
import Charts

private struct SampledReadingPoint: Identifiable {
    let id: UUID
    let date: Date
    let glucose: Double
}

private struct ForecastChartPoint: Identifiable {
    let id: String
    let date: Date
    let predicted: Double
    let p10: Double
    let p90: Double
}

struct DashboardView: View {
    @EnvironmentObject var api: APIClient
    var onOpenAssistant: () -> Void = {}

    @State private var showLogSheet = false
    @State private var isAskingAnomaly = false
    @State private var isAckingAnomaly = false
    @State private var anomalyActionError: String?

    private var unit: String {
        api.dashboard?.profile.unit ?? "mg/dL"
    }

    private var targetLow: Double {
        Double(api.dashboard?.profile.target_low ?? 70)
    }

    private var targetHigh: Double {
        Double(api.dashboard?.profile.target_high ?? 180)
    }

    private var urgentLow: Double {
        Double(api.dashboard?.profile.urgent_low ?? 54)
    }

    private var urgentHigh: Double {
        Double(api.dashboard?.profile.urgent_high ?? 250)
    }

    private func displayVal(_ mgdl: Double) -> Double {
        GlucoseUnitHelper.displayValue(mgdl, unit: unit)
    }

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

                            if let actionErr = anomalyActionError {
                                Text(actionErr)
                                    .font(.caption2)
                                    .foregroundStyle(.red)
                            }

                            HStack(spacing: 10) {
                                Button {
                                    Task {
                                        anomalyActionError = nil
                                        isAskingAnomaly = true
                                        let ok = await api.askLLMForAnomaly(anom.id)
                                        isAskingAnomaly = false
                                        if ok {
                                            onOpenAssistant()
                                        } else {
                                            anomalyActionError = api.lastError ?? "Impossibile contattare l'assistente AI."
                                        }
                                    }
                                } label: {
                                    HStack(spacing: 6) {
                                        if isAskingAnomaly {
                                            ProgressView()
                                                .controlSize(.small)
                                        }
                                        Text("Chiedi all'AI via Ollama")
                                    }
                                }
                                .buttonStyle(.borderedProminent)
                                .tint(.purple)
                                .font(.caption.bold())
                                .disabled(isAskingAnomaly || isAckingAnomaly)

                                Button {
                                    Task {
                                        anomalyActionError = nil
                                        isAckingAnomaly = true
                                        let ok = await api.acknowledgeAnomaly(anom.id)
                                        isAckingAnomaly = false
                                        if !ok {
                                            anomalyActionError = api.lastError ?? "Impossibile chiudere l'anomalia."
                                        }
                                    }
                                } label: {
                                    if isAckingAnomaly {
                                        ProgressView()
                                            .controlSize(.small)
                                    } else {
                                        Text("Chiudi / Gestita")
                                    }
                                }
                                .buttonStyle(.bordered)
                                .font(.caption.bold())
                                .disabled(isAskingAnomaly || isAckingAnomaly)
                            }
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
                                        Text(GlucoseUnitHelper.formatGlucose(latest.glucose, unit: unit))
                                            .font(.system(size: 62, weight: .heavy, design: .rounded))
                                            .foregroundStyle(statusColor(latest.glucose))
                                        Text(unit)
                                            .font(.subheadline)
                                            .foregroundStyle(.secondary)
                                    }
                                    Text(GlucoseUnitHelper.formatRate(latest.trend_rate, unit: unit))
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
                                    MetricPill(
                                        title: "ML +60m",
                                        value: "\(GlucoseUnitHelper.formatGlucose(p60.predicted, unit: unit)) \(unit)",
                                        color: .purple
                                    )
                                }
                            }
                        }
                        .padding()
                        .background(.ultraThinMaterial, in: RoundedRectangle(cornerRadius: 20))
                    }

                    // CGM + ML 24h Chart
                    let sampled = buildSampledReadings()
                    if !sampled.isEmpty {
                        let forecast = buildForecastPoints(lastHistorical: sampled.last)
                        let yBounds = computeYDomain(readings: sampled, forecast: forecast)

                        VStack(alignment: .leading, spacing: 8) {
                            HStack {
                                Text("Trend 24h & Previsione ML")
                                    .font(.headline)
                                Spacer()
                                Text(unit)
                                    .font(.caption)
                                    .foregroundStyle(.secondary)
                            }
                            Chart {
                                RectangleMark(
                                    yStart: .value("Min", displayVal(targetLow)),
                                    yEnd: .value("Max", displayVal(targetHigh))
                                )
                                .foregroundStyle(.green.opacity(0.08))

                                ForEach(sampled) { item in
                                    LineMark(
                                        x: .value("Ora", item.date),
                                        y: .value(unit, displayVal(item.glucose)),
                                        series: .value("Serie", "CGM")
                                    )
                                    .foregroundStyle(.cyan)
                                    .lineStyle(StrokeStyle(lineWidth: 2.5))
                                }

                                ForEach(forecast) { pt in
                                    AreaMark(
                                        x: .value("Ora", pt.date),
                                        yStart: .value("P10", displayVal(pt.p10)),
                                        yEnd: .value("P90", displayVal(pt.p90))
                                    )
                                    .foregroundStyle(.purple.opacity(0.16))
                                    .interpolationMethod(.monotone)
                                }

                                ForEach(forecast) { pt in
                                    LineMark(
                                        x: .value("Ora", pt.date),
                                        y: .value(unit, displayVal(pt.predicted)),
                                        series: .value("Serie", "ML")
                                    )
                                    .foregroundStyle(.purple)
                                    .lineStyle(StrokeStyle(lineWidth: 2.5, dash: [5, 4]))
                                    .interpolationMethod(.monotone)
                                }
                            }
                            .chartYScale(domain: displayVal(yBounds.min)...displayVal(yBounds.max))
                            .chartXAxis {
                                AxisMarks(values: .automatic(desiredCount: 5)) { _ in
                                    AxisGridLine()
                                    AxisTick()
                                    AxisValueLabel(format: .dateTime.hour().minute())
                                }
                            }
                            .frame(height: 220)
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

    private func buildSampledReadings(maxPoints: Int = 240) -> [SampledReadingPoint] {
        guard let readings = api.dashboard?.readings, !readings.isEmpty else { return [] }
        let dated = readings.compactMap { item -> SampledReadingPoint? in
            guard let d = item.date else { return nil }
            return SampledReadingPoint(id: item.id, date: d, glucose: item.glucose)
        }
        guard maxPoints > 1, dated.count > maxPoints else {
            return maxPoints == 1 ? dated.last.map { [$0] } ?? [] : dated
        }

        let step = Int(ceil(Double(dated.count) / Double(maxPoints)))
        var result: [SampledReadingPoint] = []
        result.reserveCapacity(maxPoints)
        for idx in stride(from: 0, to: dated.count - 1, by: step) {
            result.append(dated[idx])
        }
        if let last = dated.last {
            if result.count >= maxPoints {
                result[maxPoints - 1] = last
            } else {
                result.append(last)
            }
        }
        return result
    }

    private func buildForecastPoints(lastHistorical: SampledReadingPoint?) -> [ForecastChartPoint] {
        guard let pred = api.prediction, !pred.points.isEmpty else { return [] }
        let anchorDate = Date.fromBackendISO(pred.anchor_timestamp) ?? lastHistorical?.date
        var result: [ForecastChartPoint] = []
        if let last = lastHistorical {
            result.append(ForecastChartPoint(
                id: "anchor",
                date: last.date,
                predicted: last.glucose,
                p10: last.glucose,
                p90: last.glucose
            ))
        }
        for pt in pred.points {
            guard let d = pt.resolvedDate(anchorDate: anchorDate) else { continue }
            result.append(ForecastChartPoint(
                id: "pt_\(pt.minutes_ahead)",
                date: d,
                predicted: pt.predicted,
                p10: pt.p10,
                p90: pt.p90
            ))
        }
        return result
    }

    private func computeYDomain(
        readings: [SampledReadingPoint],
        forecast: [ForecastChartPoint]
    ) -> (min: Double, max: Double) {
        var allY: [Double] = [targetLow, targetHigh]
        allY.append(contentsOf: readings.map(\.glucose))
        for pt in forecast {
            allY.append(contentsOf: [pt.predicted, pt.p10, pt.p90])
        }
        let rawMin = allY.min() ?? 40.0
        let rawMax = allY.max() ?? 260.0
        let minMgdl = max(20.0, min(40.0, floor(rawMin / 10.0) * 10.0 - 10.0))
        let maxMgdl = max(260.0, ceil(rawMax / 10.0) * 10.0 + 10.0)
        return (minMgdl, maxMgdl)
    }

    private func statusColor(_ g: Double) -> Color {
        if g < targetLow { return .red }
        if g <= targetHigh { return .green }
        return .orange
    }

    private func statusLabel(_ g: Double) -> String {
        if g < urgentLow { return "Ipoglicemia Severa" }
        if g < targetLow { return "Basso (Ipo)" }
        if g <= targetHigh { return "In Range" }
        if g <= urgentHigh { return "Alto (Iper)" }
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
