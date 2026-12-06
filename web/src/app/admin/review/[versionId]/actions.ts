"use server";

import { createClient } from "@/lib/supabase/server";
import { revalidatePath, revalidateTag } from "next/cache";
import {
  centsToChf,
  recalculateMca2Checks,
  toCentsExact,
  type Mca2ValidationCheck,
} from "@/lib/mca2-recalc";

export interface ActionResult {
  success: boolean;
  message: string;
  checks?: Mca2ValidationCheck[];
}

async function resolveCuratorSession() {
  const supabase = await createClient();
  let {
    data: { user },
  } = await supabase.auth.getUser();

  // In test o dev locale senza Supabase Auth attivo, consenti sessione mock se esplicitamente autorizzato
  if (!user && (process.env.ALLOW_DEV_ADMIN === "true" || process.env.PLAYWRIGHT_TEST === "1")) {
    user = {
      id: "00000000-0000-0000-0000-000000000001",
      app_metadata: { role: "curator" },
      user_metadata: {},
      aud: "authenticated",
      created_at: new Date().toISOString(),
    } as never;
  }

  const role = (user?.app_metadata as { role?: string } | undefined)?.role;
  const authorized = Boolean(user && (role === "curator" || role === "admin"));
  return { supabase, user, authorized };
}

/**
 * Salva la rettifica di una cella contabile con tracciamento obbligatorio in audit.curator_action
 * e ricalcolo deterministico immediato delle quadrature MCA2 V01-V09 al centesimo esatto (0.01 CHF).
 */
export async function saveLedgerCorrectionAction(
  versionId: string,
  ledgerValueId: string,
  newAmountChf: string,
  reason: string
): Promise<ActionResult> {
  if (!reason || reason.trim().length < 10) {
    return {
      success: false,
      message:
        "Motivazione non valida: è richiesta una giustificazione di almeno 10 caratteri (vincolo MCA2 audit).",
    };
  }

  const parsedCents = toCentsExact(newAmountChf);
  if (parsedCents === null) {
    return {
      success: false,
      message: "Importo CHF non valido: inserire un importo numerico al centesimo (es. 295570.00).",
    };
  }
  const normalizedAmount = centsToChf(parsedCents);

  const { supabase, user, authorized } = await resolveCuratorSession();
  if (!authorized || !user) {
    return { success: false, message: "Non autorizzato: privilegio 'curator' richiesto." };
  }

  try {
    const targetIdNum = Number(ledgerValueId);
    let previousAmount: number | null = null;

    if (!isNaN(targetIdNum)) {
      const { data: existingRow } = await supabase
        .schema("core")
        .from("ledger_value")
        .select("amount_chf")
        .eq("id", targetIdNum)
        .maybeSingle();
      if (existingRow && existingRow.amount_chf !== null) {
        previousAmount = Number(existingRow.amount_chf);
      }
    }

    // 1. Scrittura obbligatoria in audit.curator_action (before/after esatti)
    const { error: auditError } = await supabase
      .schema("audit")
      .from("curator_action")
      .insert({
        actor: user.id,
        action: "CORRECT_VALUE",
        target_table: "core.ledger_value",
        target_id: ledgerValueId,
        before: previousAmount !== null ? { amount_chf: previousAmount } : null,
        after: { amount_chf: normalizedAmount, version_id: versionId },
        reason: reason.trim(),
      });

    if (auditError) {
      return { success: false, message: `Errore audit: ${auditError.message}` };
    }

    // 2. Aggiornamento in core.ledger_value (protetto dal trigger transazionale)
    let recalculated: Mca2ValidationCheck[] | undefined;
    if (!isNaN(targetIdNum)) {
      const { error: updateError } = await supabase
        .schema("core")
        .from("ledger_value")
        .update({
          amount_chf: normalizedAmount,
        })
        .eq("id", targetIdNum);

      if (updateError) {
        return { success: false, message: `Errore rettifica: ${updateError.message}` };
      }

      // 3. Ricalcolo immediato quadrature V01-V09 solo sulle celle CURRENT del Riassunto Generale
      const { data: allCells } = await supabase
        .schema("core")
        .from("ledger_value")
        .select("account_code, amount_chf")
        .eq("version_id", versionId)
        .eq("view_kind", "RIASSUNTO")
        .eq("column_role", "CURRENT");

      if (allCells && allCells.length > 0) {
        recalculated = recalculateMca2Checks(
          allCells.map((r) => ({
            metric_key: r.account_code || "",
            amount_chf: r.amount_chf,
          }))
        );

        if (recalculated.length > 0) {
          const coreSchema = supabase.schema("core");
          const { error: delErr } = await coreSchema
            .from("validation_result")
            .delete()
            .eq("version_id", versionId)
            .in(
              "rule_code",
              recalculated.map((c) => c.code)
            );
          if (delErr) {
            return { success: false, message: `Errore pulizia quadrature: ${delErr.message}` };
          }

          const { error: insErr } = await coreSchema.from("validation_result").insert(
            recalculated.map((c) => ({
              version_id: versionId,
              rule_code: c.code,
              severity: c.severity,
              passed: c.passed,
              expected: c.expected,
              actual: c.actual,
              delta: c.delta,
              message: c.message,
            }))
          );
          if (insErr) {
            return { success: false, message: `Errore salvataggio quadrature: ${insErr.message}` };
          }
        }
      }
    }

    revalidatePath(`/admin/review/${versionId}`);
    return {
      success: true,
      message: recalculated
        ? `Rettifica salvata (${normalizedAmount.toFixed(2)} CHF) e ${recalculated.length} quadrature MCA2 ricalcolate.`
        : `Rettifica salvata (${normalizedAmount.toFixed(2)} CHF) e tracciata con successo.`,
      checks: recalculated,
    };
  } catch (err: unknown) {
    return {
      success: false,
      message: err instanceof Error ? err.message : "Errore durante il salvataggio della rettifica",
    };
  }
}

/**
 * Approva e pubblica online il fascicolo documentale.
 */
export async function approveAndPublishAction(versionId: string): Promise<ActionResult> {
  const { supabase, user, authorized } = await resolveCuratorSession();
  if (!authorized || !user) {
    return { success: false, message: "Non autorizzato: privilegio 'curator' richiesto." };
  }

  try {
    const { error: auditError } = await supabase
      .schema("audit")
      .from("curator_action")
      .insert({
        actor: user.id,
        action: "PUBLISH",
        target_table: "raw.document_version",
        target_id: versionId,
        before: { status: "NEEDS_REVIEW" },
        after: { status: "PUBLISHED" },
        reason: "Documento approvato dal curatore dopo verifica delle quadrature contabili MCA2.",
      });

    if (auditError) {
      return { success: false, message: `Errore audit: ${auditError.message}` };
    }

    const { error } = await supabase
      .schema("raw")
      .from("document_version")
      .update({ status: "PUBLISHED" })
      .eq("id", versionId);

    if (error) {
      return { success: false, message: error.message };
    }

    revalidatePath(`/admin/review/${versionId}`);
    revalidatePath("/admin/queue");
    revalidatePath("/changelog-dati");
    revalidatePath("/");
    revalidateTag("mca2-data", "max");
    return { success: true, message: "Fascicolo pubblicato con successo sul portale pubblico OFCL." };
  } catch (err: unknown) {
    return {
      success: false,
      message: err instanceof Error ? err.message : "Errore durante la pubblicazione",
    };
  }
}

/**
 * Sospende cautelativamente un fascicolo già pubblicato (T041 · UNPUBLISH tracciato in audit).
 */
export async function unpublishVersionAction(
  versionId: string,
  reason: string
): Promise<ActionResult> {
  if (!reason || reason.trim().length < 10) {
    return {
      success: false,
      message: "Motivazione obbligatoria (min 10 caratteri) per sospendere la pubblicazione.",
    };
  }

  const { supabase, user, authorized } = await resolveCuratorSession();
  if (!authorized || !user) {
    return { success: false, message: "Non autorizzato: privilegio 'curator' richiesto." };
  }

  try {
    const { error: auditError } = await supabase
      .schema("audit")
      .from("curator_action")
      .insert({
        actor: user.id,
        action: "UNPUBLISH",
        target_table: "raw.document_version",
        target_id: versionId,
        before: { status: "PUBLISHED" },
        after: { status: "NEEDS_REVIEW" },
        reason: reason.trim(),
      });

    if (auditError) {
      return { success: false, message: `Errore audit: ${auditError.message}` };
    }

    const { error } = await supabase
      .schema("raw")
      .from("document_version")
      .update({ status: "NEEDS_REVIEW" })
      .eq("id", versionId);

    if (error) {
      return { success: false, message: error.message };
    }

    revalidatePath(`/admin/review/${versionId}`);
    revalidatePath("/admin/queue");
    revalidatePath("/changelog-dati");
    revalidatePath("/");
    revalidateTag("mca2-data", "max");
    return {
      success: true,
      message: "Pubblicazione sospesa cautelativamente e fascicolo riportato in NEEDS_REVIEW.",
    };
  } catch (err: unknown) {
    return {
      success: false,
      message: err instanceof Error ? err.message : "Errore durante la sospensione",
    };
  }
}

/**
 * Segnala o rimuove il flag di dati personali (nLPD).
 */
export async function togglePiiAction(
  documentId: string,
  versionId: string,
  containsPii: boolean,
  reason: string
): Promise<ActionResult> {
  const { supabase, user, authorized } = await resolveCuratorSession();
  if (!authorized || !user) {
    return { success: false, message: "Non autorizzato: privilegio 'curator' richiesto." };
  }

  try {
    const { error: auditError } = await supabase
      .schema("audit")
      .from("curator_action")
      .insert({
        actor: user.id,
        action: "MARK_PERSONAL_DATA",
        target_table: "raw.document",
        target_id: documentId,
        before: { contains_personal_data: !containsPii },
        after: { contains_personal_data: containsPii },
        reason:
          reason ||
          (containsPii
            ? "Escluso preventivamente per tutela nLPD"
            : "Verificato: non contiene PII"),
      });

    if (auditError) {
      return { success: false, message: `Errore audit: ${auditError.message}` };
    }

    const { error } = await supabase
      .schema("raw")
      .from("document")
      .update({ contains_personal_data: containsPii })
      .eq("id", documentId);

    if (error) {
      return { success: false, message: error.message };
    }

    revalidatePath(`/admin/review/${versionId}`);
    return { success: true, message: `Flag PII aggiornato a: ${containsPii}` };
  } catch (err: unknown) {
    return {
      success: false,
      message: err instanceof Error ? err.message : "Errore aggiornamento PII",
    };
  }
}
