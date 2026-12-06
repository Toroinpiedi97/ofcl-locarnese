import { getPublicChangelog } from "@/lib/data/mca2-dal";
import { CheckCircle2, Clock, GitCommit, ShieldCheck } from "lucide-react";
import type { Metadata } from "next";

export const metadata: Metadata = {
  title: "Changelog Dati & Versioni · OFCL",
  description:
    "Registro cronologico immutabile degli aggiornamenti, rettifiche contabili e rilasci dei dataset dell'Osservatorio Finanze Comunali del Locarnese.",
};

const RELEASES = [
  {
    version: "data-v2026.11.0",
    date: "1 Novembre 2026",
    title: "Rilascio Ufficiale Portale Pubblico & Copertura Integrale 19 Comuni",
    status: "ATTUALE",
    summary:
      "Prima release pubblica ufficiale con copertura al 100% dei 19 Comuni del Distretto di Locarno (UST 5091..5399).",
    changes: [
      "Integrazione dei tabulati MCA2 Consuntivi 2022–2025 e Preventivi 2024–2026 per i 19 Comuni.",
      "Applicazione del motore di quadratura deterministica V01–V12 con tolleranza 0.00 CHF.",
      "Calcolo certificato degli 8 indicatori finanziari ufficiali SEL (Sezione Enti Locali).",
      "Rilevazione automatica dei sorpassi sui crediti d'investimento ex art. 15 LOC (Allegato f).",
      "Integrazione dei 5 Quadranti Bento 'Vivere nel Comune' (tariffe di causalità, famiglie, sociale, clima).",
      "Attivazione del Civic Ticket Sandbox per la segnalazione protetta di discrepanze.",
    ],
    gitTag: "data-v2026.11.0",
  },
  {
    version: "data-v2026.10.2",
    date: "25 Ottobre 2026",
    title: "Golden Set di Validazione & Collaudo Ge.Co.Ti. V3",
    status: "ARCHIVIATO",
    summary:
      "Validazione geometrica e tabellare sul campione di riferimento estratto da Ge.Co.Ti. Web (CCE Gordola).",
    changes: [
      "Calibrazione dell'estrattore pdfplumber con bounding box multi-colonna.",
      "Verifica dello sbilancio 0.00 CHF sul consuntivo pilota Brione sopra Minusio 2025.",
      "Isolamento totale dell'ambiente da database terzi (Guardrail C-01).",
    ],
    gitTag: "data-v2026.10.2",
  },
];

function formatAuditTimestamp(iso: string): string {
  try {
    return new Intl.DateTimeFormat("it-CH", {
      dateStyle: "medium",
      timeStyle: "short",
      timeZone: "Europe/Zurich",
    }).format(new Date(iso));
  } catch {
    return iso;
  }
}

export default async function ChangelogDatiPage() {
  const liveEvents = await getPublicChangelog(20);

  return (
    <div className="space-y-6 pb-12">
      <header className="ofl-card p-6">
        <div>
          <div className="inline-flex items-center gap-2 px-2.5 py-1 rounded-full bg-[#1e232b] text-white text-xs font-semibold mb-2">
            <GitCommit className="w-3.5 h-3.5 text-cyan-400" />
            <span>Tracciabilità Immutabile &amp; Audit Trail MCA2</span>
          </div>
          <h1 className="text-2xl sm:text-3xl font-extrabold tracking-tight text-slate-900">
            Changelog Dati &amp; Cronologia Rilasci
          </h1>
          <p className="text-xs sm:text-sm text-slate-700 mt-1 max-w-2xl leading-relaxed">
            Ogni rilascio Open Data, pubblicazione o rettifica contabile approvata dal curatore
            viene registrata cronologicamente in forma trasparente e anonimizzata (nLPD).
          </p>
        </div>
      </header>

      <main className="space-y-6">
        {/* Registro Live Audit Curatore (api.public_changelog) */}
        <section className="ofl-card p-6 space-y-4">
          <div className="flex items-center justify-between gap-2 flex-wrap border-b border-slate-200 pb-3">
            <div>
              <h2 className="text-base font-bold text-slate-900">
                Registro Live Pubblicazioni &amp; Rettifiche Contabili
              </h2>
              <p className="text-xs text-slate-600 mt-0.5">
                Alimentato in sola lettura dalla vista pubblica anonimizzata{" "}
                <code className="font-mono text-[11px] bg-slate-100 px-1.5 py-0.5 rounded">
                  api.public_changelog
                </code>
                .
              </p>
            </div>
            <span className="text-[11px] font-mono font-semibold px-2.5 py-1 rounded-full bg-slate-100 text-slate-700 border border-slate-300">
              {liveEvents.length} eventi registrati
            </span>
          </div>

          {liveEvents.length === 0 ? (
            <p className="text-xs text-slate-600 leading-relaxed">
              Nessuna rettifica o pubblicazione incrementale registrata dopo il rilascio della
              baseline certificata <span className="font-mono font-semibold">data-v2026.11.0</span>.
            </p>
          ) : (
            <ul className="divide-y divide-slate-200">
              {liveEvents.map((ev) => (
                <li key={ev.id} className="py-3 flex flex-col sm:flex-row sm:items-start justify-between gap-2">
                  <div className="space-y-1">
                    <div className="flex items-center gap-2 flex-wrap">
                      <span
                        className={`text-[10px] font-mono font-bold px-2 py-0.5 rounded-full border ${
                          ev.action === "PUBLISH"
                            ? "bg-emerald-100 text-emerald-800 border-emerald-300"
                            : ev.action === "UNPUBLISH"
                              ? "bg-rose-100 text-rose-800 border-rose-300"
                              : "bg-amber-100 text-amber-900 border-amber-300"
                        }`}
                      >
                        {ev.action}
                      </span>
                      <span className="text-xs font-bold text-slate-900">{ev.summary_label}</span>
                      <span className="text-[11px] font-mono text-slate-500">
                        ({ev.target_table} · #{ev.target_id.slice(0, 12)})
                      </span>
                    </div>
                    <p className="text-xs text-slate-700 leading-relaxed">{ev.reason}</p>
                  </div>
                  <div className="inline-flex items-center gap-1 text-[11px] font-mono text-slate-500 shrink-0">
                    <Clock className="w-3.5 h-3.5" />
                    <span>{formatAuditTimestamp(ev.at)}</span>
                  </div>
                </li>
              ))}
            </ul>
          )}
        </section>

        {/* Release Ufficiali Pacchetti Open Data */}
        <div className="space-y-6">
          {RELEASES.map((rel) => {
            const isCurrent = rel.status === "ATTUALE";

            return (
              <div
                key={rel.version}
                className={`ofl-card p-6 border transition-all ${
                  isCurrent
                    ? "border-cyan-600/50 shadow-xs"
                    : "border-slate-300 opacity-90"
                }`}
              >
                <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2 mb-3">
                  <div className="flex items-center gap-2.5 flex-wrap">
                    <span className="font-mono text-xs font-black px-2.5 py-1 rounded-lg bg-slate-900/10 text-slate-900">
                      {rel.version}
                    </span>
                    <span
                      className={`text-[10px] font-bold px-2 py-0.5 rounded-full ${
                        isCurrent
                          ? "bg-emerald-100 text-emerald-800 border border-emerald-300"
                          : "bg-slate-200 text-slate-700"
                      }`}
                    >
                      {rel.status}
                    </span>
                    <span className="text-xs text-slate-600 font-medium">
                      · Deliberato il {rel.date}
                    </span>
                  </div>
                </div>

                <h2 className="text-lg font-bold text-slate-900 mb-1.5">{rel.title}</h2>
                <p className="text-xs sm:text-sm text-slate-700 leading-relaxed mb-4">
                  {rel.summary}
                </p>

                <div className="border-t border-slate-200 pt-3">
                  <span className="text-[10px] font-bold uppercase tracking-wider text-slate-500 block mb-2">
                    Interventi e Validazioni:
                  </span>
                  <ul className="space-y-1.5 text-xs text-slate-700">
                    {rel.changes.map((ch, i) => (
                      <li key={i} className="flex items-start gap-2">
                        <CheckCircle2 className="w-3.5 h-3.5 text-cyan-700 shrink-0 mt-0.5" />
                        <span>{ch}</span>
                      </li>
                    ))}
                  </ul>
                </div>

                <div className="mt-4 pt-3 border-t border-slate-200 flex items-center justify-between text-[11px] font-mono text-slate-600">
                  <span className="truncate">
                    <strong className="text-slate-800">Tag Release Git:</strong> {rel.gitTag}
                  </span>
                </div>
              </div>
            );
          })}
        </div>

        {/* Note di trasparenza */}
        <div className="ofl-card p-4 text-xs text-slate-700 leading-relaxed flex items-start gap-2.5">
          <ShieldCheck className="w-4 h-4 text-emerald-700 shrink-0 mt-0.5" />
          <p>
            Questo registro è generato in maniera deterministica dal sistema di pubblicazione e non
            può essere modificato retroattivamente. Qualsiasi rettifica a seguito di segnalazione
            viene pubblicata come nuova versione incrementale.
          </p>
        </div>
      </main>
    </div>
  );
}
