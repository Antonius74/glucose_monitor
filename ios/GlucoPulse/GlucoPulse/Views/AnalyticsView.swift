import SwiftUI

struct AnalyticsView: View {
    @EnvironmentObject var api: APIClient

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(spacing: 16) {
                    if let an = api.analytics {
                        LazyVGrid(columns: [GridItem(.flexible()), GridItem(.flexible())], spacing: 12) {
                            StatCard(title: "GMI (14g)", value: "\(an.gmi)%", sub: "eA1c \(an.ea1c)%")
                            StatCard(title: "Proiezione 90g", value: "\(an.a1c_projection.projected_90d)%", sub: "Trend: \(an.a1c_projection.trend_direction)")
                            StatCard(title: "Time in Range", value: "\(an.tir.in_range)%", sub: "Target >70%")
                            StatCard(title: "Variabilità CV%", value: "\(an.cv)%", sub: "Target <36%")
                            StatCard(title: "Media Glicemia", value: "\(Int(an.mean_glucose))", sub: "mg/dL (SD \(an.sd))")
                            StatCard(title: "MAGE", value: "\(an.mage)", sub: "IFCC \(an.a1c_ifcc) mmol/mol")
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
                                        Text("\(Int(pt.predicted)) mg/dL")
                                            .font(.subheadline.bold().monospacedDigit())
                                            .foregroundStyle(.purple)
                                        Text("[\(Int(pt.p10))–\(Int(pt.p90))]")
                                            .font(.caption.monospacedDigit())
                                            .foregroundStyle(.secondary)
                                    }
                                    .padding(.vertical, 2)
                                }
                            }
                            .padding()
                            .background(.ultraThinMaterial, in: RoundedRectangle(cornerRadius: 18))
                        }
                    } else {
                        ProgressView("Caricamento analisi...")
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
