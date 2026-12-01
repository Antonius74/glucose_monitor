import SwiftUI

struct AnalyticsView: View {
    @EnvironmentObject var api: APIClient
    @State private var isRetrying = false

    private var unit: String {
        api.dashboard?.profile.unit ?? "mg/dL"
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(spacing: 16) {
                    if let an = api.analytics {
                        if let warn = api.analyticsError ?? api.lastError {
                            HStack(spacing: 8) {
                                Image(systemName: "exclamationmark.triangle.fill")
                                    .foregroundStyle(.orange)
                                Text(warn)
                                    .font(.caption)
                                    .foregroundStyle(.secondary)
                                Spacer()
                            }
                            .padding(10)
                            .background(Color.orange.opacity(0.12), in: RoundedRectangle(cornerRadius: 12))
                        }

                        let meanText = GlucoseUnitHelper.formatGlucose(an.mean_glucose, unit: unit)
                        let sdText = unit == "mmol/L"
                            ? String(format: "%.2f", GlucoseUnitHelper.displayValue(an.sd, unit: unit))
                            : String(format: "%.1f", an.sd)
                        let mageText = unit == "mmol/L"
                            ? String(format: "%.1f", GlucoseUnitHelper.displayValue(an.mage, unit: unit))
                            : String(format: "%.1f", an.mage)

                        LazyVGrid(columns: [GridItem(.flexible()), GridItem(.flexible())], spacing: 12) {
                            StatCard(title: "GMI (14g)", value: "\(an.gmi)%", sub: "eA1c \(an.ea1c)%")
                            StatCard(title: "Proiezione 90g", value: "\(an.a1c_projection.projected_90d)%", sub: "Trend: \(an.a1c_projection.trend_direction)")
                            StatCard(title: "Time in Range", value: "\(an.tir.in_range)%", sub: "Target >70%")
                            StatCard(title: "Variabilità CV%", value: "\(an.cv)%", sub: "Target <36%")
                            StatCard(title: "Media Glicemia", value: meanText, sub: "\(unit) (SD \(sdText))")
                            StatCard(title: "MAGE", value: "\(mageText) \(unit)", sub: "IFCC \(an.a1c_ifcc) mmol/mol")
                        }

                        if let pred = api.prediction {
                            VStack(alignment: .leading, spacing: 10) {
                                Text("Previsione ML (\(pred.model_name))")
                                    .font(.headline)
                                HStack {
                                    Text("Rischio Ipo 60m: \(pred.hypo_risk_pct)%")
                                        .foregroundStyle(.red)
                                    Spacer()
                                    Text("Rischio Iper 60m: \(pred.hyper_risk_pct)%")
                                        .foregroundStyle(.orange)
                                }
                                .font(.caption.bold())

                                ForEach(pred.points) { pt in
                                    HStack {
                                        Text("+\(pt.minutes_ahead) min").font(.caption.bold())
                                        Spacer()
                                        Text("\(GlucoseUnitHelper.formatGlucose(pt.predicted, unit: unit)) \(unit)")
                                            .font(.subheadline.bold().monospacedDigit())
                                            .foregroundStyle(.purple)
                                        Text("[\(GlucoseUnitHelper.formatGlucose(pt.p10, unit: unit))–\(GlucoseUnitHelper.formatGlucose(pt.p90, unit: unit))]")
                                            .font(.caption.monospacedDigit())
                                            .foregroundStyle(.secondary)
                                    }
                                    .padding(.vertical, 2)
                                }
                            }
                            .padding()
                            .background(.ultraThinMaterial, in: RoundedRectangle(cornerRadius: 18))
                        }
                    } else if let err = api.analyticsError ?? api.lastError {
                        VStack(spacing: 12) {
                            Image(systemName: "exclamationmark.triangle.fill")
                                .font(.largeTitle)
                                .foregroundStyle(.orange)
                            Text("Impossibile caricare le analisi")
                                .font(.headline)
                            Text(err)
                                .font(.caption)
                                .foregroundStyle(.secondary)
                                .multilineTextAlignment(.center)
                            Button {
                                Task {
                                    isRetrying = true
                                    await api.refreshAll()
                                    isRetrying = false
                                }
                            } label: {
                                if isRetrying {
                                    ProgressView()
                                        .controlSize(.small)
                                } else {
                                    Text("Riprova")
                                }
                            }
                            .buttonStyle(.borderedProminent)
                            .disabled(isRetrying)
                        }
                        .frame(maxWidth: .infinity)
                        .padding(24)
                        .background(.ultraThinMaterial, in: RoundedRectangle(cornerRadius: 18))
                    } else {
                        ProgressView("Caricamento analisi...")
                            .padding(.top, 40)
                    }
                }
                .padding()
            }
            .navigationTitle("Analisi ML & A1c")
            .refreshable { await api.refreshAll() }
        }
    }
}

struct StatCard: View {
    let title: String
    let value: String
    let sub: String

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title).font(.caption).foregroundStyle(.secondary)
            Text(value).font(.title2.bold().monospacedDigit())
            Text(sub).font(.caption2).foregroundStyle(.secondary)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding()
        .background(.ultraThinMaterial, in: RoundedRectangle(cornerRadius: 16))
    }
}
