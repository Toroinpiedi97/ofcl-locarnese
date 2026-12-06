/**
 * Motore deterministico di ricalcolo quadrature contabili MCA2 (V01-V09)
 * in centesimi interi (0.01 CHF — zero errori floating point).
 * Conformità: Manuale MCA2 SEL Canton Ticino & docs/spec/07-validation-engine.md.
 */

export interface Mca2ValidationCheck {
  code: string;
  passed: boolean;
  severity: "BLOCKING" | "WARNING" | "INFO";
  expected: number;
  actual: number;
  delta: number;
  message: string;
}

export interface LedgerMetricInput {
  metric_key: string;
  amount_chf: string | number | null;
}

/** Converte un importo CHF in centesimi interi esatti (0.01 CHF). */
export function toCentsExact(value: string | number | null | undefined): number | null {
  if (value === null || value === undefined) return null;
  const raw = String(value).trim().replace(/'/g, "").replace(/\s+/g, "").replace(",", ".");
  if (!raw || raw === "-" || raw === "n.d.") return null;
  if (!/^-?\d+(?:\.\d{1,2})?$/.test(raw)) return null;

  const neg = raw.startsWith("-");
  const unsigned = neg ? raw.slice(1) : raw;
  const [wholePart, decPart = ""] = unsigned.split(".");
  const cents = Number(wholePart) * 100 + Number(decPart.padEnd(2, "0"));
  return neg ? -cents : cents;
}

/** Converte centesimi interi in numero con 2 decimali esatti. */
export function centsToChf(cents: number): number {
  return Number((cents / 100).toFixed(2));
}

function fmtChf(cents: number): string {
  const sign = cents < 0 ? "-" : "";
  const abs = Math.abs(cents);
  const whole = Math.floor(abs / 100)
    .toString()
    .replace(/\B(?=(\d{3})+(?!\d))/g, "'");
  const dec = (abs % 100).toString().padStart(2, "0");
  return `${sign}${whole}.${dec} CHF`;
}

/**
 * Ricalcola le quadrature contabili fondamentali (V01, V02, V03, V04, V07, V08, V09)
 * a partire dalle metriche estratte/rettificate di una versione documentale.
 * Tolleranza: 0.00 CHF (0 centesimi).
 */
export function recalculateMca2Checks(cells: LedgerMetricInput[]): Mca2ValidationCheck[] {
  const map = new Map<string, number>();
  for (const c of cells) {
    const cents = toCentsExact(c.amount_chf);
    if (cents !== null) {
      map.set(c.metric_key, cents);
    }
  }

  const checks: Mca2ValidationCheck[] = [];

  const pushCheck = (
    code: string,
    label: string,
    expectedCents: number,
    actualCents: number,
    severity: "BLOCKING" | "WARNING" = "BLOCKING"
  ) => {
    const deltaCents = actualCents - expectedCents;
    const passed = deltaCents === 0;
    checks.push({
      code,
      passed,
      severity,
      expected: centsToChf(expectedCents),
      actual: centsToChf(actualCents),
      delta: centsToChf(deltaCents),
      message: passed
        ? `${label}: atteso ${fmtChf(expectedCents)} = rilevato ${fmtChf(actualCents)} (Δ 0.00 CHF)`
        : `${label}: scarto ${fmtChf(deltaCents)} (atteso ${fmtChf(expectedCents)}, rilevato ${fmtChf(actualCents)})`,
    });
  };

  // V01: Risultato Operativo = Ricavi Operativi - Spese Operative
  const ricOp = map.get("ricavi_operativi");
  const speOp = map.get("spese_operative");
  const risOp = map.get("risultato_operativo");
  if (ricOp !== undefined && speOp !== undefined && risOp !== undefined) {
    pushCheck("V01", "Risultato Operativo (Stadio 1)", ricOp - speOp, risOp);
  }

  // V02: Risultato Finanziario = Ricavi Finanziari (44) - Spese Finanziarie (34)
  const ricFin = map.get("ricavi_finanziari");
  const speFin = map.get("spese_finanziarie");
  const risFin = map.get("risultato_finanziario");
  if (ricFin !== undefined && speFin !== undefined && risFin !== undefined) {
    pushCheck("V02", "Risultato Finanziario (Stadio 2)", ricFin - speFin, risFin);
  }

  // V03: Risultato Ordinario = Risultato Operativo + Risultato Finanziario
  const risOrd = map.get("risultato_ordinario");
  if (risOp !== undefined && risFin !== undefined && risOrd !== undefined) {
    pushCheck("V03", "Risultato Ordinario d'Esercizio", risOp + risFin, risOrd);
  }

  // V04: Risultato Totale = Risultato Ordinario + Risultato Straordinario
  const risStr = map.get("risultato_straordinario");
  const risTot = map.get("risultato_totale_esercizio");
  if (risOrd !== undefined && risTot !== undefined) {
    pushCheck("V04", "Risultato Totale d'Esercizio", risOrd + (risStr ?? 0), risTot);
  }

  // V07: Onere Netto Investimenti = Uscite Investimenti - Entrate Investimenti
  const uscInv = map.get("uscite_investimenti");
  const entInv = map.get("entrate_investimenti");
  const onereNetto = map.get("onere_netto_investimenti");
  if (uscInv !== undefined && entInv !== undefined && onereNetto !== undefined) {
    pushCheck("V07", "Onere Netto Investimenti (CI)", uscInv - entInv, onereNetto);
  }

  // V08: Risultato Globale di Finanziamento = Autofinanziamento - Onere Netto Investimenti
  const autofin = map.get("autofinanziamento");
  const risGlob = map.get("risultato_globale");
  if (autofin !== undefined && onereNetto !== undefined && risGlob !== undefined) {
    pushCheck("V08", "Risultato Globale di Finanziamento", autofin - onereNetto, risGlob);
  }

  // V09: Pareggio Bilancio: Totale Attivi = Totale Passivi
  const totAtt = map.get("totale_attivi");
  const totPass = map.get("totale_passivi");
  if (totAtt !== undefined && totPass !== undefined) {
    pushCheck("V09", "Pareggio Bilancio (Attivi = Passivi)", totAtt, totPass);
  }

  return checks;
}
