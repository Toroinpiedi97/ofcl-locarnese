import { NextRequest } from "next/server";
import { getDistrictDataset, getSummaryByYearDataset } from "@/lib/data/mca2-dal";
import { apiSuccess, apiOptions } from "@/lib/api-response";

interface RiassuntoApiRow {
  ust_code: number;
  municipality_name: string;
  municipality_slug: string;
  entity_kind: string;
  entity_name: string;
  fiscal_year: number;
  value_kind: "ACTUAL" | "BUDGET" | "PLAN" | null;
  data_availability: "AVAILABLE" | "NOT_AVAILABLE";
  conto_economico: {
    spese_operative_chf?: number | null;
    ricavi_operativi_chf?: number | null;
    risultato_ordinario_chf: number | null;
    tipo_risultato: "AVANZO" | "DISAVANZO" | null;
    autofinanziamento_chf: number | null;
  };
  conto_investimenti: {
    uscite_investimenti_chf?: number | null;
    entrate_investimenti_chf?: number | null;
    investimenti_netti_chf: number | null;
    fabbisogno_finanziamento_chf: number | null;
  };
  bilancio: {
    debito_netto_pc_chf: number | null;
    debito_netto_totale_chf: number | null;
    popolazione_residente: number;
  };
  delibera_riferimento: string | null;
}

const BASELINE_CONSUNTIVO_YEAR = 2025;

function roundCents(value: number): number {
  return Math.round(value * 100) / 100;
}

export async function OPTIONS() {
  return apiOptions();
}

export async function GET(req: NextRequest) {
  const searchParams = req.nextUrl.searchParams;
  const filterParam = searchParams.get("comune") || searchParams.get("ust");
  const yearParam = searchParams.get("anno");
  const entityParam = (searchParams.get("ente") || "COMUNE").toUpperCase();
  const parsedYear = yearParam ? Number(yearParam) : BASELINE_CONSUNTIVO_YEAR;
  const requestedYear = Number.isInteger(parsedYear) ? parsedYear : BASELINE_CONSUNTIVO_YEAR;

  const [district, liveByYear] = await Promise.all([
    getDistrictDataset(),
    getSummaryByYearDataset(),
  ]);

  let targetList = district;
  if (filterParam) {
    const isNum = !isNaN(Number(filterParam)) && !isNaN(parseFloat(filterParam));
    targetList = targetList.filter((m) =>
      isNum
        ? m.ust_code === Number(filterParam)
        : m.slug.toLowerCase() === filterParam.toLowerCase() ||
          m.name.toLowerCase() === filterParam.toLowerCase()
    );
  }

  const liveIndex = new Map<string, (typeof liveByYear)[number]>();
  for (const row of liveByYear) {
    if (row.ref_year !== requestedYear) continue;
    if (entityParam !== "ALL" && row.entity_kind.toUpperCase() !== entityParam) continue;
    const key = `${row.ust_code}:${row.entity_kind}`;
    const prev = liveIndex.get(key);
    // Preferisce ACTUAL rispetto a BUDGET per lo stesso esercizio
    if (!prev || (row.value_kind === "ACTUAL" && prev.value_kind !== "ACTUAL")) {
      liveIndex.set(key, row);
    }
  }

  const liveRowsByUst = new Map<number, (typeof liveByYear)[number][]>();
  for (const row of liveIndex.values()) {
    if (!liveRowsByUst.has(row.ust_code)) liveRowsByUst.set(row.ust_code, []);
    liveRowsByUst.get(row.ust_code)!.push(row);
  }

  const summaries: RiassuntoApiRow[] = targetList.flatMap<RiassuntoApiRow>((m) => {
    const popForYear = m.population_history[requestedYear] ?? m.population;
    const matchedLiveRows =
      entityParam === "ALL"
        ? liveRowsByUst.get(m.ust_code) || []
        : (() => {
            const single = liveIndex.get(`${m.ust_code}:${entityParam}`);
            return single ? [single] : [];
          })();

    if (matchedLiveRows.length > 0) {
      return matchedLiveRows.map((liveRow) => {
        const isAvanzo = liveRow.risultato_ordinario_chf >= 0;
        const isComuneBaseline =
          requestedYear === BASELINE_CONSUNTIVO_YEAR && liveRow.entity_kind === "COMUNE";
        const debitoTotale = isComuneBaseline
          ? roundCents(m.summary_30s.debito_netto_pc_chf * popForYear)
          : null;

        return {
          ust_code: m.ust_code,
          municipality_name: m.name,
          municipality_slug: m.slug,
          entity_kind: liveRow.entity_kind,
          entity_name: liveRow.entity_name,
          fiscal_year: requestedYear,
          value_kind: liveRow.value_kind,
          data_availability: "AVAILABLE" as const,
          conto_economico: {
            spese_operative_chf: liveRow.spese_operative,
            ricavi_operativi_chf: liveRow.ricavi_operativi,
            risultato_ordinario_chf: liveRow.risultato_ordinario_chf,
            tipo_risultato: isAvanzo ? "AVANZO" : "DISAVANZO",
            autofinanziamento_chf: null,
          },
          conto_investimenti: {
            uscite_investimenti_chf: liveRow.uscite_investimenti_ba,
            entrate_investimenti_chf: liveRow.entrate_investimenti_ba,
            investimenti_netti_chf: liveRow.investimenti_netti_chf,
            fabbisogno_finanziamento_chf: null,
          },
          bilancio: {
            debito_netto_pc_chf: isComuneBaseline ? m.summary_30s.debito_netto_pc_chf : null,
            debito_netto_totale_chf: debitoTotale,
            popolazione_residente: popForYear,
          },
          delibera_riferimento: m.summary_30s.latest_mm_reference,
        };
      });
    }

    // Se l'anno richiesto non è presente sul DB e non coincide con la baseline certificata (2025),
    // espone esplicitamente null (n.d.) invece di etichettare cifre 2025 con un altro anno.
    if (requestedYear !== BASELINE_CONSUNTIVO_YEAR || (entityParam !== "COMUNE" && entityParam !== "ALL")) {
      return [
        {
          ust_code: m.ust_code,
          municipality_name: m.name,
          municipality_slug: m.slug,
          entity_kind: entityParam,
          entity_name: m.entities[0] ?? m.name,
          fiscal_year: requestedYear,
          value_kind: null,
          data_availability: "NOT_AVAILABLE" as const,
          conto_economico: {
            risultato_ordinario_chf: null,
            tipo_risultato: null,
            autofinanziamento_chf: null,
          },
          conto_investimenti: {
            investimenti_netti_chf: null,
            fabbisogno_finanziamento_chf: null,
          },
          bilancio: {
            debito_netto_pc_chf: null,
            debito_netto_totale_chf: null,
            popolazione_residente: popForYear,
          },
          delibera_riferimento: null,
        },
      ];
    }

    const s = m.summary_30s;
    const isAvanzo = s.risultato_ordinario_chf >= 0;
    const fabbisogno = roundCents(Math.max(0, s.investimenti_netti_chf - s.autofinanziamento_chf));
    const debitoTotaleExact = roundCents(s.debito_netto_pc_chf * popForYear);

    return [
      {
        ust_code: m.ust_code,
        municipality_name: m.name,
        municipality_slug: m.slug,
        entity_kind: "COMUNE",
        entity_name: m.entities[0] ?? m.name,
        fiscal_year: BASELINE_CONSUNTIVO_YEAR,
        value_kind: "ACTUAL",
        data_availability: "AVAILABLE" as const,
        conto_economico: {
          risultato_ordinario_chf: roundCents(s.risultato_ordinario_chf),
          tipo_risultato: isAvanzo ? "AVANZO" : "DISAVANZO",
          autofinanziamento_chf: roundCents(s.autofinanziamento_chf),
        },
        conto_investimenti: {
          investimenti_netti_chf: roundCents(s.investimenti_netti_chf),
          fabbisogno_finanziamento_chf: fabbisogno,
        },
        bilancio: {
          debito_netto_pc_chf: roundCents(s.debito_netto_pc_chf),
          debito_netto_totale_chf: debitoTotaleExact,
          popolazione_residente: popForYear,
        },
        delibera_riferimento: s.latest_mm_reference,
      },
    ];
  });

  return apiSuccess(summaries);
}
