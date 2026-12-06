"""
Interfaccia a riga di comando (CLI) per OFCL.

Comandi supportati:
- ofcl crawl: Acquisizione cortese dei documenti dai 19 portali comunali.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import socket
import subprocess
import sys
import tempfile
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from ofcl.classify.classifier import inspect_and_classify_pdf
from ofcl.export.datapackage_builder import build_opendata_package
from ofcl.extract.layout_loader import LayoutConfigError
from ofcl.extract.pdf_inspector import inspect_pdf
from ofcl.extract.table_extractor import ExtractedCell, TableExtractor
from ofcl.fetch.backfill import run_regional_backfill
from ofcl.fetch.crawler import CorteseCrawler
from ofcl.fetch.state_store import CrawlStateStore, HttpDiskCache
from ofcl.insights import detect_all_social_insights, polish_candidate_with_llm
from ofcl.load.postgres_loader import PostgresLoader
from ofcl.seed_ref import enforce_corfin_guardrail
from ofcl.storage.r2 import download_pdf_from_r2, upload_opendata_dir_to_r2
from ofcl.validate.mca2_engine import CreditRowInput, ValidationContext, validate_mca2_document


def _json_default(obj: Any) -> Any:
    """Serializzatore sicuro per tipi non JSON nativi (Decimal, UUID, date)."""
    if isinstance(obj, Decimal):
        return str(obj)
    if isinstance(obj, (uuid.UUID, Path)):
        return str(obj)
    if isinstance(obj, (datetime, date)):
        return obj.isoformat()
    if hasattr(obj, "to_dict"):
        return obj.to_dict()
    if hasattr(obj, "__dict__"):
        return obj.__dict__
    raise TypeError(f"Object of type {type(obj).__name__} is not JSON serializable")


def get_git_sha() -> str:
    """Restituisce il commit SHA corrente o un fallback."""
    try:
        out = subprocess.check_output(
            ["git", "rev-parse", "HEAD"],
            stderr=subprocess.DEVNULL,
        )
        return out.decode("utf-8").strip()
    except Exception:  # noqa: BLE001
        return "local-dev"


def check_db_connectivity_hint(db_url: str) -> str | None:
    """Verifica se l'host di DATABASE_URL risolve su IPv4/IPv6 e fornisce un hint diagnostico."""
    parsed = urlparse(db_url)
    host = parsed.hostname
    port = parsed.port or 5432
    if not host:
        return "DATABASE_URL non contiene un hostname valido."
    try:
        socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        return None
    except socket.gaierror as exc:
        if host.startswith("db.") and host.endswith(".supabase.co"):
            return (
                f"Host diretto Supabase '{host}' non risolvibile ({exc}). "
                "I runner GitHub Actions sono IPv4-only: aggiorna il secret DATABASE_URL "
                "usando la stringa Session Pooler IPv4 (porta 5432, *.pooler.supabase.com) "
                "dalla dashboard Supabase del progetto ofcl-prod."
            )
        return f"Impossibile risolvere l'host PostgreSQL '{host}': {exc}"


def save_pipeline_run_to_db(
    stage: str,
    git_sha: str,
    report: dict[str, Any],
    *,
    strict: bool = False,
) -> str | None:
    """Tenta di persistere l'esecuzione in raw.pipeline_run se PostgreSQL è disponibile."""
    enforce_corfin_guardrail()
    db_url = os.environ.get("DATABASE_URL") or os.environ.get("POSTGRES_URL")
    if not db_url:
        if strict:
            raise RuntimeError("DATABASE_URL mancante con --strict-db attivo.")
        return None

    dns_hint = check_db_connectivity_hint(db_url)
    if dns_hint:
        if strict:
            raise RuntimeError(dns_hint)
        print(f"[WARN] Impossibile salvare pipeline_run su DB: {dns_hint}", file=sys.stderr)
        return None

    try:
        import psycopg

        status = "OK"
        if report.get("status_counts", {}).get("ERROR", 0) > 0:
            status = "PARTIAL"

        with psycopg.connect(db_url) as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO raw.pipeline_run (stage, git_sha, started_at, finished_at, status, report)
                VALUES (%s, %s, %s, %s, %s, %s)
                RETURNING id::text;
                """,
                (
                    stage,
                    git_sha,
                    report.get("started_at"),
                    report.get("finished_at"),
                    status,
                    json.dumps(report, default=_json_default),
                ),
            )
            row = cur.fetchone()
            conn.commit()
            return row[0] if row else None
    except Exception as exc:
        if strict:
            raise RuntimeError(f"Errore salvataggio pipeline_run su DB: {exc}") from exc
        print(f"[WARN] Impossibile salvare pipeline_run su DB: {exc}", file=sys.stderr)
        return None


def save_crawl_documents_to_db(
    report: dict[str, Any],
    *,
    strict: bool = False,
) -> tuple[int, int]:
    """Salva i documenti e le versioni scoperte in raw.document e raw.document_version."""
    enforce_corfin_guardrail()
    db_url = os.environ.get("DATABASE_URL") or os.environ.get("POSTGRES_URL")
    if not db_url:
        if strict:
            raise RuntimeError("DATABASE_URL mancante con --strict-db attivo.")
        return 0, 0

    dns_hint = check_db_connectivity_hint(db_url)
    if dns_hint:
        if strict:
            raise RuntimeError(dns_hint)
        print(f"[WARN] Errore salvataggio documenti su DB: {dns_hint}", file=sys.stderr)
        return 0, 0

    docs_count = 0
    versions_count = 0
    try:
        import psycopg

        with psycopg.connect(db_url) as conn, conn.cursor() as cur:
            for item in report.get("results", []):
                ust_code = item["ust_code"]
                origin_url = item["url"]
                title_raw = item.get("title")
                status = item.get("status")
                sha256 = item.get("sha256")
                size_bytes = item.get("size_bytes", 0)
                storage_path = item.get("r2_key") or (
                    f"pdf/{ust_code}/{sha256}.pdf" if sha256 else None
                )
                contains_privacy = status == "SKIPPED_PRIVACY"

                cur.execute(
                    """
                    INSERT INTO raw.document (ust_code, origin_url, title_raw, acquisition, contains_personal_data)
                    VALUES (%s, %s, %s, 'CRAWLER', %s)
                    ON CONFLICT (ust_code, origin_url) DO UPDATE
                    SET title_raw = coalesce(EXCLUDED.title_raw, raw.document.title_raw),
                        contains_personal_data = EXCLUDED.contains_personal_data
                    RETURNING id;
                    """,
                    (ust_code, origin_url, title_raw, contains_privacy),
                )
                doc_row = cur.fetchone()
                if not doc_row:
                    continue
                doc_id = doc_row[0]
                docs_count += 1

                if (
                    status in ("DOWNLOADED", "CACHED")
                    and sha256
                    and size_bytes > 0
                    and storage_path
                ):
                    cur.execute(
                        """
                        INSERT INTO raw.document_version (document_id, sha256, storage_path, bytes, mime, fetched_at, status)
                        VALUES (%s, %s, %s, %s, 'application/pdf', now(), 'DOWNLOADED')
                        ON CONFLICT (sha256) DO UPDATE
                        SET storage_path = EXCLUDED.storage_path
                        RETURNING id;
                        """,
                        (doc_id, sha256, storage_path, size_bytes),
                    )
                    ver_row = cur.fetchone()
                    if ver_row:
                        versions_count += 1

            conn.commit()
    except Exception as exc:
        if strict:
            raise RuntimeError(f"Errore salvataggio documenti su DB: {exc}") from exc
        print(f"[WARN] Errore salvataggio documenti su DB: {exc}", file=sys.stderr)

    return docs_count, versions_count


def cmd_crawl(args: argparse.Namespace) -> int:
    """Esegue il comando 'ofcl crawl'."""
    if args.concurrency < 1:
        print(
            f"[ERRORE] --concurrency deve essere >= 1 (ricevuto {args.concurrency})",
            file=sys.stderr,
        )
        return 1
    if args.max_pages < 1:
        print(f"[ERRORE] --max-pages deve essere >= 1 (ricevuto {args.max_pages})", file=sys.stderr)
        return 1

    repo_root = Path(__file__).resolve().parents[3]
    registry_path = repo_root / "registry" / "comuni.yaml"
    raw_dir = repo_root / "data" / "raw_pdfs"
    state_file = repo_root / "data" / "crawl_state.json"
    cache_dir = repo_root / "data" / ".http_cache"

    state_store = CrawlStateStore(state_file)
    http_cache = HttpDiskCache(cache_dir, enabled=bool(args.http_cache))

    crawler = CorteseCrawler(
        registry_yaml_path=registry_path,
        raw_pdf_dir=raw_dir,
        sync_r2=not args.dry_run and not args.no_r2,
        fast_mode=args.fast,
        max_concurrent_hosts=args.concurrency,
        max_pages_per_source=args.max_pages,
        state_store=state_store,
        http_cache=http_cache,
    )

    ust_filter: int | None = None
    if args.ust.lower() != "all":
        try:
            ust_filter = int(args.ust)
        except ValueError:
            print(f"[ERRORE] Codice UST non valido: {args.ust}", file=sys.stderr)
            return 1

    strict_db = bool(getattr(args, "strict_db", False))
    if strict_db:
        db_url = os.environ.get("DATABASE_URL") or os.environ.get("POSTGRES_URL")
        if not db_url:
            print("[ERRORE] --strict-db richiede DATABASE_URL configurata.", file=sys.stderr)
            return 1
        dns_hint = check_db_connectivity_hint(db_url)
        if dns_hint:
            print(f"[ERRORE] Pre-check connettività DB fallito: {dns_hint}", file=sys.stderr)
            return 1

    print(
        f"[ofcl crawl] Avvio scansione (UST: {args.ust}, dry_run: {args.dry_run}, "
        f"since: {args.since}, max_docs: {args.max_docs}, concurrency: {args.concurrency}, "
        f"max_pages: {args.max_pages}, resume: {args.resume}, strict_db: {strict_db})..."
    )

    report = asyncio.run(
        crawler.crawl_all(
            ust_filter=ust_filter,
            dry_run=args.dry_run,
            max_docs=args.max_docs,
            since_date=args.since,
            resume=args.resume,
        )
    )

    # Persistenza in raw.document e raw.document_version
    try:
        docs_saved, versions_saved = save_crawl_documents_to_db(report, strict=strict_db)
        if docs_saved > 0 or versions_saved > 0:
            print(
                f"[ofcl crawl] DB salvati: {docs_saved} raw.document, "
                f"{versions_saved} raw.document_version"
            )

        # Persistenza in raw.pipeline_run
        git_sha = get_git_sha()
        run_id = save_pipeline_run_to_db("CRAWL", git_sha, report, strict=strict_db)
        if run_id:
            report["db_run_id"] = run_id
            print(f"[ofcl crawl] Registrato in raw.pipeline_run ID: {run_id}")
    except RuntimeError as exc:
        print(f"[ERRORE] {exc}", file=sys.stderr)
        return 1

    # Output report su file o console
    if args.output_json:
        out_path = Path(args.output_json)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"[ofcl crawl] Report salvato in: {out_path}")
    else:
        # Salva comunque in data/reports per tracciabilità locale
        reports_dir = repo_root / "data" / "reports"
        reports_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
        report_file = reports_dir / f"crawl_report_{ts}.json"
        report_file.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

    # Stampa riepilogo sintetico
    print("\n--- Riepilogo OFCL Crawl ---")
    print(f"Comuni analizzati: {report['target_municipalities_count']}")
    print(f"Documenti scoperti: {report['total_discovered_docs']}")
    print(f"Stati: {report['status_counts']}")
    print(f"Byte scaricati: {report['total_bytes_downloaded']} bytes")
    print(f"Durata: {report['duration_seconds']}s")

    return 0


def cmd_inspect_pdf(args: argparse.Namespace) -> int:
    """Ispezione strutturale e geometrica di un PDF contabile."""
    pdf_path = Path(args.path)
    if not pdf_path.exists():
        print(f"[ERRORE] File non trovato: {pdf_path}", file=sys.stderr)
        return 1

    report = inspect_pdf(pdf_path)
    print("\n--- Ispezione Strutturale PDF OFCL ---")
    print(f"File: {report.pdf_path.name}")
    print(f"SHA-256: {report.sha256}")
    print(f"Pagine: {report.page_count}")
    print(f"Text Layer: {'SÌ' if report.has_text_layer else 'NO'}")
    print(f"Layout Family: {report.layout_family}")
    print("Sezioni rilevate (Art. 22 RGFCC):")
    for sec, pages in sorted(report.sections.items()):
        print(f"  - {sec}: pagine {pages}")
    print(f"Metadati: {report.metadata}")

    if args.output_json:
        out = {
            "sha256": report.sha256,
            "page_count": report.page_count,
            "has_text_layer": report.has_text_layer,
            "layout_family": report.layout_family,
            "sections": report.sections,
            "metadata": report.metadata,
        }
        Path(args.output_json).write_text(json.dumps(out, indent=2), encoding="utf-8")
        print(f"\nRapporto salvato in: {args.output_json}")

    return 0


def cmd_extract(args: argparse.Namespace) -> int:
    """Estrazione deterministica dei dati dai tabulati contabili (Riassunto, Indicatori, Crediti)."""
    import pdfplumber

    if args.db and (not getattr(args, "version_id", None) or not getattr(args, "entity_id", None)):
        print(
            "[ERRORE] --version-id ed --entity-id sono obbligatori quando --db è specificato",
            file=sys.stderr,
        )
        return 1

    pdf_path = Path(args.pdf)
    if not pdf_path.exists():
        print(f"[ERRORE] File non trovato: {pdf_path}", file=sys.stderr)
        return 1

    inspection = inspect_pdf(pdf_path)
    if not inspection.has_text_layer or inspection.layout_family == "SCAN_IMAGE":
        err_msg = inspection.metadata.get("error") or "text layer assente o scansione immagine"
        print(
            f"[ERRORE] Impossibile estrarre tabelle da {pdf_path.name}: {err_msg}", file=sys.stderr
        )
        return 1

    try:
        extractor = TableExtractor(inspection.layout_family)
    except LayoutConfigError as exc:
        print(f"[ERRORE] Layout non supportato o non valido: {exc}", file=sys.stderr)
        return 1

    with pdfplumber.open(pdf_path) as pdf:
        rg_pages = inspection.sections.get("lett_a", [])
        rg_cells = extractor.extract_riassunto_generale(pdf, rg_pages) if rg_pages else {}
        rg_items = (
            extractor.extract_riassunto_generale_multicolumn(pdf, rg_pages) if rg_pages else []
        )

        c_pages = inspection.sections.get("lett_c", [])
        natura_items = extractor.extract_ricapitolazione_natura(pdf, c_pages) if c_pages else []

        d_pages = inspection.sections.get("lett_d", [])
        dicasteri_items = (
            extractor.extract_ricapitolazione_dicasteri(pdf, d_pages) if d_pages else []
        )

        ind_pages = inspection.sections.get("lett_o", [])
        ind_cells = extractor.extract_indicatori_sel(pdf, ind_pages) if ind_pages else {}

        f_pages = inspection.sections.get("lett_f", [])
        cred_items, cred_totals = (
            extractor.extract_controllo_crediti(pdf, f_pages) if f_pages else ([], {})
        )

    print("\n--- Risultato Estrazione OFCL ---")
    print(
        f"Riassunto Generale: {len(rg_cells)} celle correnti, "
        f"{len(rg_items)} righe multi-colonna estratte"
    )
    for k in [
        "spese_operative",
        "ricavi_operativi",
        "risultato_ordinario",
        "onere_netto_investimenti",
        "autofinanziamento",
    ]:
        if k in rg_cells:
            print(f"  - {k}: {rg_cells[k].amount_chf} CHF (p.{rg_cells[k].page})")

    print(f"Ricapitolazione Natura (lett. c): {len(natura_items)} righe estratte")
    print(f"Ricapitolazione Dicasteri (lett. d): {len(dicasteri_items)} righe estratte")

    print(f"Indicatori SEL: {len(ind_cells)} indicatori estratti")
    for k, cell in ind_cells.items():
        print(f"  - {k}: {cell.amount_chf} (p.{cell.page})")

    print(f"Controllo Crediti: {len(cred_items)} opere, {len(cred_totals)} totali")
    overruns = [i for i in cred_items if i.has_overrun]
    if overruns:
        print(f"  [ATTENZIONE] Rilevati {len(overruns)} sorpassi di spesa!")
        for o in overruns:
            print(f"    * {o.description} ({o.account_code}): residuo {o.remaining_credit} CHF")

    if args.db:
        loader = PostgresLoader()
        all_items = rg_items + natura_items + dicasteri_items
        if all_items:
            saved = loader.save_ledger_items(
                version_id=args.version_id,
                entity_id=args.entity_id,
                items=all_items,
                base_fiscal_year=2025,
            )
        else:
            saved = loader.save_ledger_cells(args.version_id, args.entity_id, rg_cells, 2025)
        print(f"Persistenza DB: {saved} righe contabili salvate")

    if args.output_json:
        out_data = {
            "sha256": inspection.sha256,
            "riassunto_generale": {k: v.to_dict() for k, v in rg_cells.items()},
            "riassunto_multicolumn": [it.to_dict() for it in rg_items],
            "natura": [it.to_dict() for it in natura_items],
            "dicasteri": [it.to_dict() for it in dicasteri_items],
            "indicatori_sel": {k: v.to_dict() for k, v in ind_cells.items()},
            "crediti_count": len(cred_items),
            "crediti_totali": {k: v.to_dict() for k, v in cred_totals.items()},
        }
        Path(args.output_json).write_text(
            json.dumps(out_data, indent=2, ensure_ascii=False, default=_json_default),
            encoding="utf-8",
        )
        print(f"Dati salvati in: {args.output_json}")

    return 0


def cmd_validate(args: argparse.Namespace) -> int:
    """Esecuzione delle 14 verifiche contabili MCA2 (V01-V14) e rilevamento segnali."""
    import pdfplumber

    pdf_path = Path(args.pdf)
    if not pdf_path.exists():
        print(f"[ERRORE] File non trovato: {pdf_path}", file=sys.stderr)
        return 1

    inspection = inspect_pdf(pdf_path)
    if not inspection.has_text_layer or inspection.layout_family == "SCAN_IMAGE":
        err_msg = inspection.metadata.get("error") or "text layer assente o scansione immagine"
        print(f"[ERRORE] Impossibile validare {pdf_path.name}: {err_msg}", file=sys.stderr)
        return 1

    try:
        extractor = TableExtractor(inspection.layout_family)
    except LayoutConfigError as exc:
        print(f"[ERRORE] Layout non supportato o non valido: {exc}", file=sys.stderr)
        return 1

    with pdfplumber.open(pdf_path) as pdf:
        rg_cells = extractor.extract_riassunto_generale(pdf, inspection.sections.get("lett_a", []))
        natura_items = extractor.extract_ricapitolazione_natura(
            pdf, inspection.sections.get("lett_c", [])
        )
        dicasteri_items = extractor.extract_ricapitolazione_dicasteri(
            pdf, inspection.sections.get("lett_d", [])
        )
        ind_cells = extractor.extract_indicatori_sel(pdf, inspection.sections.get("lett_o", []))
        cred_items, cred_totals = extractor.extract_controllo_crediti(
            pdf, inspection.sections.get("lett_f", [])
        )

    # Prepara CreditRowInput
    credit_rows = [
        CreditRowInput(
            account_code=it.account_code,
            description=it.description,
            voted_credit=it.voted_credit,
            spent_prev=it.spent_prev,
            spent_year=it.spent_year,
            spent_total_declared=it.spent_total,
            remaining_declared=it.remaining_credit,
        )
        for it in cred_items
    ]

    natura_spese_2digit = {
        it.account_code: it.amount_chf
        for it in natura_items
        if it.column_role == "CURRENT"
        and it.statement == "CE"
        and it.side == "SPESA"
        and it.account_code
        and len(it.account_code) == 2
    }
    natura_ricavi_2digit = {
        it.account_code: it.amount_chf
        for it in natura_items
        if it.column_role == "CURRENT"
        and it.statement == "CE"
        and it.side == "RICAVO"
        and it.account_code
        and len(it.account_code) == 2
    }
    dicasteri_1digit_spese = {
        it.function_code: it.amount_chf
        for it in dicasteri_items
        if it.column_role == "CURRENT"
        and it.statement == "CE"
        and it.side == "SPESA"
        and it.function_code
        and len(it.function_code) == 1
    }
    dicasteri_1digit_ricavi = {
        it.function_code: it.amount_chf
        for it in dicasteri_items
        if it.column_role == "CURRENT"
        and it.statement == "CE"
        and it.side == "RICAVO"
        and it.function_code
        and len(it.function_code) == 1
    }

    zero = Decimal("0.00")
    ctx = ValidationContext(
        spese_operative=rg_cells.get(
            "spese_operative", ExtractedCell("", "", 0, (0, 0, 0, 0), "", zero)
        ).amount_chf
        or zero,
        ricavi_operativi=rg_cells.get(
            "ricavi_operativi", ExtractedCell("", "", 0, (0, 0, 0, 0), "", zero)
        ).amount_chf
        or zero,
        risultato_operativo_dichiarato=rg_cells.get(
            "risultato_operativo", ExtractedCell("", "", 0, (0, 0, 0, 0), "", zero)
        ).amount_chf
        or zero,
        spese_finanziarie_34=rg_cells.get(
            "spese_finanziarie", ExtractedCell("", "", 0, (0, 0, 0, 0), "", zero)
        ).amount_chf
        or zero,
        ricavi_finanziari_44=rg_cells.get(
            "ricavi_finanziari", ExtractedCell("", "", 0, (0, 0, 0, 0), "", zero)
        ).amount_chf
        or zero,
        risultato_finanziario_dichiarato=rg_cells.get(
            "risultato_finanziario", ExtractedCell("", "", 0, (0, 0, 0, 0), "", zero)
        ).amount_chf
        or zero,
        risultato_ordinario_dichiarato=rg_cells.get(
            "risultato_ordinario", ExtractedCell("", "", 0, (0, 0, 0, 0), "", zero)
        ).amount_chf
        or zero,
        risultato_totale_esercizio_dichiarato=rg_cells.get(
            "risultato_totale_esercizio", ExtractedCell("", "", 0, (0, 0, 0, 0), "", zero)
        ).amount_chf
        or zero,
        uscite_investimenti_ba_5=rg_cells.get(
            "uscite_investimenti", ExtractedCell("", "", 0, (0, 0, 0, 0), "", zero)
        ).amount_chf
        or zero,
        entrate_investimenti_ba_6=rg_cells.get(
            "entrate_investimenti", ExtractedCell("", "", 0, (0, 0, 0, 0), "", zero)
        ).amount_chf
        or zero,
        onere_netto_investimenti_dichiarato=rg_cells.get(
            "onere_netto_investimenti", ExtractedCell("", "", 0, (0, 0, 0, 0), "", zero)
        ).amount_chf
        or zero,
        autofinanziamento_dichiarato=rg_cells.get(
            "autofinanziamento", ExtractedCell("", "", 0, (0, 0, 0, 0), "", zero)
        ).amount_chf
        or zero,
        risultato_finanziamento_dichiarato=rg_cells.get(
            "risultato_globale", ExtractedCell("", "", 0, (0, 0, 0, 0), "", zero)
        ).amount_chf
        or zero,
        totale_attivi=rg_cells.get(
            "totale_attivi", ExtractedCell("", "", 0, (0, 0, 0, 0), "", zero)
        ).amount_chf
        or zero,
        totale_passivi=rg_cells.get(
            "totale_passivi", ExtractedCell("", "", 0, (0, 0, 0, 0), "", zero)
        ).amount_chf
        or zero,
        credit_rows=credit_rows,
        totale_spese_lorde_crediti=cred_totals.get(
            "totale_spese_lorde_esercizio", ExtractedCell("", "", 0, (0, 0, 0, 0), "", zero)
        ).amount_chf
        or zero,
        reported_indicators={
            k: v.amount_chf for k, v in ind_cells.items() if v.amount_chf is not None
        },
        natura_spese_2digit=natura_spese_2digit,
        natura_ricavi_2digit=natura_ricavi_2digit,
        dicasteri_1digit_spese=dicasteri_1digit_spese,
        dicasteri_1digit_ricavi=dicasteri_1digit_ricavi,
    )

    checks, signals = validate_mca2_document(ctx)

    print("\n--- Report di Quadratura Contabile MCA2 (V01-V14) ---")
    blocking_failed = [c for c in checks if not c.passed and c.severity == "BLOCKING"]
    warnings_failed = [c for c in checks if not c.passed and c.severity == "WARNING"]
    if warnings_failed:
        print(f"  [AVVISO] Rilevati {len(warnings_failed)} warning contabili.")

    for c in checks:
        status_sym = "[OK]" if c.passed else f"[{c.severity}]"
        print(f"  {status_sym} {c.message}")

    if signals:
        print(f"\n--- Segnali di Contenuto Rilevati ({len(signals)}) ---")
        for s in signals:
            print(f"  [{s.severity}] {s.signal_code}: {s.title} -> {s.description}")

    if args.output_json:
        out_data = {
            "sha256": inspection.sha256,
            "status": "NEEDS_REVIEW" if blocking_failed else "VALIDATED",
            "blocking_failed_count": len(blocking_failed),
            "warnings_count": len(warnings_failed),
            "checks": [
                {
                    "rule_code": c.rule_code,
                    "passed": c.passed,
                    "severity": c.severity,
                    "message": c.message,
                    "expected": str(c.expected),
                    "actual": str(c.actual),
                    "delta": str(c.delta),
                }
                for c in checks
            ],
            "signals": [
                {
                    "signal_code": s.signal_code,
                    "severity": s.severity,
                    "title": s.title,
                    "description": s.description,
                }
                for s in signals
            ],
        }
        out_p = Path(args.output_json)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(
            json.dumps(out_data, indent=2, ensure_ascii=False, default=_json_default),
            encoding="utf-8",
        )
        print(f"Report validazione salvato in: {args.output_json}")

    if blocking_failed:
        print(
            f"\n[ESITO: NEEDS_REVIEW] {len(blocking_failed)} controlli bloccanti falliti.",
            file=sys.stderr,
        )
        return 2

    print("\n[ESITO: VALIDATED] Tutte le quadrature contabili MCA2 superate con successo!")
    return 0


def cmd_export_opendata(args: argparse.Namespace) -> int:
    """Genera i pacchetti Open Data (Frictionless, CSV standard, CSV Excel-CH, Parquet)."""
    enforce_corfin_guardrail()
    out_dir = Path(args.out_dir)
    print(f"--- Generazione Pacchetto Open Data Frictionless in {out_dir} ---")
    res = build_opendata_package(out_dir)
    print(f"[OK] Open Data Package generato con successo: {res}")

    if getattr(args, "upload_r2", False):
        prefix = getattr(args, "r2_prefix", "opendata/latest")
        try:
            keys = upload_opendata_dir_to_r2(out_dir, prefix=prefix)
            print(f"[OK] Caricati {len(keys)} file Open Data su Cloudflare R2 ({prefix}/)")
        except Exception as exc:  # noqa: BLE001
            if getattr(args, "strict_r2", False):
                print(f"[ERRORE] Upload Open Data su R2 fallito: {exc}", file=sys.stderr)
                return 1
            print(f"[WARN] Upload Open Data su R2 saltato: {exc}", file=sys.stderr)
    return 0


def cmd_process_pending(args: argparse.Namespace) -> int:
    """Classifica, estrae e valida le versioni PDF DOWNLOADED (stato finale: NEEDS_REVIEW o VALIDATED, mai PUBLISHED)."""
    import pdfplumber

    enforce_corfin_guardrail()
    strict_db = bool(getattr(args, "strict_db", False))
    db_url = os.environ.get("DATABASE_URL") or os.environ.get("POSTGRES_URL")
    if not db_url:
        msg = "DATABASE_URL mancante per 'ofcl process-pending'."
        if strict_db:
            print(f"[ERRORE] {msg}", file=sys.stderr)
            return 1
        print(f"[WARN] {msg}", file=sys.stderr)
        return 0

    dns_hint = check_db_connectivity_hint(db_url)
    if dns_hint:
        if strict_db:
            print(f"[ERRORE] {dns_hint}", file=sys.stderr)
            return 1
        print(f"[WARN] {dns_hint}", file=sys.stderr)
        return 0

    import psycopg
    from psycopg.rows import dict_row

    limit = max(1, int(getattr(args, "limit", 25)))
    repo_root = Path(__file__).resolve().parents[3]
    raw_dir = repo_root / "data" / "raw_pdfs"
    loader = PostgresLoader(database_url=db_url)

    processed = 0
    validated = 0
    needs_review = 0
    skipped_pii = 0
    errors = 0

    with psycopg.connect(db_url, row_factory=dict_row) as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT v.id::text AS version_id,
                   v.document_id::text AS document_id,
                   v.sha256,
                   v.storage_path,
                   d.ust_code,
                   d.title_raw,
                   d.origin_url,
                   e.id::text AS entity_id
            FROM raw.document_version v
            JOIN raw.document d ON d.id = v.document_id
            JOIN ref.entity e ON e.ust_code = d.ust_code AND e.kind = 'COMUNE'
            WHERE v.status = 'DOWNLOADED'
              AND d.contains_personal_data = false
            ORDER BY v.fetched_at DESC
            LIMIT %s;
            """,
            (limit,),
        )
        pending_rows = [dict(r) for r in cur.fetchall()]

    print(f"[ofcl process-pending] Versioni DOWNLOADED trovate: {len(pending_rows)} (limit={limit})")
    if not pending_rows:
        return 0

    with tempfile.TemporaryDirectory(prefix="ofcl_pending_") as tmp_dir_str:
        tmp_dir = Path(tmp_dir_str)
        for row in pending_rows:
            version_id = str(row["version_id"])
            document_id = str(row["document_id"])
            ust_code = int(row["ust_code"])
            sha256 = str(row["sha256"])
            storage_path = str(row["storage_path"])
            entity_id = str(row["entity_id"])
            local_pdf = raw_dir / str(ust_code) / f"{sha256}.pdf"

            try:
                if not local_pdf.exists():
                    local_pdf = tmp_dir / f"{sha256}.pdf"
                    download_pdf_from_r2(storage_path, local_pdf)

                cls = inspect_and_classify_pdf(
                    pdf_path=local_pdf,
                    title=row.get("title_raw") or "",
                    url=row.get("origin_url") or "",
                )

                if cls.contains_personal_data:
                    with psycopg.connect(db_url) as wconn, wconn.cursor() as wcur:
                        wcur.execute(
                            "UPDATE raw.document SET contains_personal_data = true WHERE id = %s",
                            (document_id,),
                        )
                        wcur.execute(
                            "UPDATE raw.document_version SET status = 'REJECTED', pages = %s, has_text_layer = %s WHERE id = %s",
                            (cls.page_count, cls.has_text_layer, version_id),
                        )
                        wconn.commit()
                    skipped_pii += 1
                    continue

                db_doc_type_map = {
                    "PREVENTIVO": "PREVENTIVO",
                    "CONSUNTIVO": "CONSUNTIVO",
                    "PIANO_FINANZIARIO": "PIANO_FINANZIARIO",
                    "CREDITO_OPERA": "CREDITO_INVESTIMENTO",
                    "CREDITO_INVESTIMENTO": "CREDITO_INVESTIMENTO",
                    "RAPPORTO_COMMISSIONE": "RAPPORTO_COMMISSIONE",
                }
                db_doc_type = db_doc_type_map.get(cls.doc_type, "ALTRO")
                db_method_map = {
                    "RULES": "RULES",
                    "OCR_RULES": "CONTENT",
                    "CURATOR": "MANUAL",
                }
                db_method = db_method_map.get(cls.classified_by, "RULES")

                with psycopg.connect(db_url) as wconn, wconn.cursor() as wcur:
                    wcur.execute(
                        """
                        INSERT INTO core.classification (
                            version_id, doc_type, fiscal_year, entity_id, mm_number,
                            budget_stage, layout_family, method, confidence
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (version_id) DO UPDATE SET
                            doc_type = EXCLUDED.doc_type,
                            fiscal_year = EXCLUDED.fiscal_year,
                            entity_id = EXCLUDED.entity_id,
                            mm_number = EXCLUDED.mm_number,
                            budget_stage = EXCLUDED.budget_stage,
                            layout_family = EXCLUDED.layout_family,
                            method = EXCLUDED.method,
                            confidence = EXCLUDED.confidence;
                        """,
                        (
                            version_id,
                            db_doc_type,
                            cls.fiscal_year,
                            entity_id,
                            cls.canonical_mm or cls.mm_number,
                            cls.budget_stage,
                            cls.detected_layout_family,
                            db_method,
                            cls.confidence,
                        ),
                    )
                    wconn.commit()

                next_status = "NEEDS_REVIEW"
                if db_doc_type in ("CONSUNTIVO", "PREVENTIVO") and cls.has_text_layer:
                    inspection = inspect_pdf(local_pdf)
                    if inspection.has_text_layer and inspection.layout_family != "SCAN_IMAGE":
                        extractor = TableExtractor(inspection.layout_family)
                        with pdfplumber.open(local_pdf) as pdf:
                            rg_pages = inspection.sections.get("lett_a", [])
                            rg_cells = extractor.extract_riassunto_generale(pdf, rg_pages) if rg_pages else {}
                            rg_items = (
                                extractor.extract_riassunto_generale_multicolumn(pdf, rg_pages)
                                if rg_pages
                                else []
                            )
                            c_pages = inspection.sections.get("lett_c", [])
                            natura_items = (
                                extractor.extract_ricapitolazione_natura(pdf, c_pages) if c_pages else []
                            )
                            d_pages = inspection.sections.get("lett_d", [])
                            dicasteri_items = (
                                extractor.extract_ricapitolazione_dicasteri(pdf, d_pages)
                                if d_pages
                                else []
                            )
                            ind_pages = inspection.sections.get("lett_o", [])
                            ind_cells = (
                                extractor.extract_indicatori_sel(pdf, ind_pages) if ind_pages else {}
                            )
                            f_pages = inspection.sections.get("lett_f", [])
                            cred_items, cred_totals = (
                                extractor.extract_controllo_crediti(pdf, f_pages) if f_pages else ([], {})
                            )

                        all_items = rg_items + natura_items + dicasteri_items
                        if all_items:
                            loader.save_ledger_items(
                                version_id=version_id,
                                entity_id=entity_id,
                                items=all_items,
                                base_fiscal_year=cls.fiscal_year,
                                parser_version=inspection.layout_family.lower(),
                            )
                        elif rg_cells:
                            loader.save_ledger_cells(
                                version_id=version_id,
                                entity_id=entity_id,
                                cells=rg_cells,
                                statement_year=cls.fiscal_year,
                            )

                        if cred_items:
                            loader.save_credits_snapshot(
                                version_id=version_id,
                                ust_code=ust_code,
                                year=cls.fiscal_year,
                                items=cred_items,
                                entity_id=entity_id,
                            )

                        if rg_cells:
                            zero = Decimal("0.00")
                            credit_rows = [
                                CreditRowInput(
                                    account_code=it.account_code,
                                    description=it.description,
                                    voted_credit=it.voted_credit,
                                    spent_prev=it.spent_prev,
                                    spent_year=it.spent_year,
                                    spent_total_declared=it.spent_total,
                                    remaining_declared=it.remaining_credit,
                                )
                                for it in cred_items
                            ]
                            natura_spese_2digit = {
                                it.account_code: it.amount_chf
                                for it in natura_items
                                if it.column_role == "CURRENT"
                                and it.statement == "CE"
                                and it.side == "SPESA"
                                and it.account_code
                                and len(it.account_code) == 2
                            }
                            natura_ricavi_2digit = {
                                it.account_code: it.amount_chf
                                for it in natura_items
                                if it.column_role == "CURRENT"
                                and it.statement == "CE"
                                and it.side == "RICAVO"
                                and it.account_code
                                and len(it.account_code) == 2
                            }
                            dicasteri_1digit_spese = {
                                it.function_code: it.amount_chf
                                for it in dicasteri_items
                                if it.column_role == "CURRENT"
                                and it.statement == "CE"
                                and it.side == "SPESA"
                                and it.function_code
                                and len(it.function_code) == 1
                            }
                            dicasteri_1digit_ricavi = {
                                it.function_code: it.amount_chf
                                for it in dicasteri_items
                                if it.column_role == "CURRENT"
                                and it.statement == "CE"
                                and it.side == "RICAVO"
                                and it.function_code
                                and len(it.function_code) == 1
                            }
                            ctx = ValidationContext(
                                spese_operative=rg_cells.get(
                                    "spese_operative", ExtractedCell("", "", 0, (0, 0, 0, 0), "", zero)
                                ).amount_chf
                                or zero,
                                ricavi_operativi=rg_cells.get(
                                    "ricavi_operativi", ExtractedCell("", "", 0, (0, 0, 0, 0), "", zero)
                                ).amount_chf
                                or zero,
                                risultato_operativo_dichiarato=rg_cells.get(
                                    "risultato_operativo", ExtractedCell("", "", 0, (0, 0, 0, 0), "", zero)
                                ).amount_chf
                                or zero,
                                spese_finanziarie_34=rg_cells.get(
                                    "spese_finanziarie", ExtractedCell("", "", 0, (0, 0, 0, 0), "", zero)
                                ).amount_chf
                                or zero,
                                ricavi_finanziari_44=rg_cells.get(
                                    "ricavi_finanziari", ExtractedCell("", "", 0, (0, 0, 0, 0), "", zero)
                                ).amount_chf
                                or zero,
                                risultato_finanziario_dichiarato=rg_cells.get(
                                    "risultato_finanziario", ExtractedCell("", "", 0, (0, 0, 0, 0), "", zero)
                                ).amount_chf
                                or zero,
                                risultato_ordinario_dichiarato=rg_cells.get(
                                    "risultato_ordinario", ExtractedCell("", "", 0, (0, 0, 0, 0), "", zero)
                                ).amount_chf
                                or zero,
                                risultato_totale_esercizio_dichiarato=rg_cells.get(
                                    "risultato_totale_esercizio", ExtractedCell("", "", 0, (0, 0, 0, 0), "", zero)
                                ).amount_chf
                                or zero,
                                uscite_investimenti_ba_5=rg_cells.get(
                                    "uscite_investimenti", ExtractedCell("", "", 0, (0, 0, 0, 0), "", zero)
                                ).amount_chf
                                or zero,
                                entrate_investimenti_ba_6=rg_cells.get(
                                    "entrate_investimenti", ExtractedCell("", "", 0, (0, 0, 0, 0), "", zero)
                                ).amount_chf
                                or zero,
                                onere_netto_investimenti_dichiarato=rg_cells.get(
                                    "onere_netto_investimenti", ExtractedCell("", "", 0, (0, 0, 0, 0), "", zero)
                                ).amount_chf
                                or zero,
                                autofinanziamento_dichiarato=rg_cells.get(
                                    "autofinanziamento", ExtractedCell("", "", 0, (0, 0, 0, 0), "", zero)
                                ).amount_chf
                                or zero,
                                risultato_finanziamento_dichiarato=rg_cells.get(
                                    "risultato_globale", ExtractedCell("", "", 0, (0, 0, 0, 0), "", zero)
                                ).amount_chf
                                or zero,
                                totale_attivi=rg_cells.get(
                                    "totale_attivi", ExtractedCell("", "", 0, (0, 0, 0, 0), "", zero)
                                ).amount_chf
                                or zero,
                                totale_passivi=rg_cells.get(
                                    "totale_passivi", ExtractedCell("", "", 0, (0, 0, 0, 0), "", zero)
                                ).amount_chf
                                or zero,
                                credit_rows=credit_rows,
                                totale_spese_lorde_crediti=cred_totals.get(
                                    "totale_spese_lorde_esercizio",
                                    ExtractedCell("", "", 0, (0, 0, 0, 0), "", zero),
                                ).amount_chf
                                or zero,
                                reported_indicators={
                                    k: v.amount_chf
                                    for k, v in ind_cells.items()
                                    if v.amount_chf is not None
                                },
                                natura_spese_2digit=natura_spese_2digit,
                                natura_ricavi_2digit=natura_ricavi_2digit,
                                dicasteri_1digit_spese=dicasteri_1digit_spese,
                                dicasteri_1digit_ricavi=dicasteri_1digit_ricavi,
                            )
                            checks, _signals = validate_mca2_document(ctx)
                            blocking_failed = [
                                c for c in checks if not c.passed and c.severity == "BLOCKING"
                            ]
                            next_status = "NEEDS_REVIEW" if blocking_failed else "VALIDATED"

                            with psycopg.connect(db_url) as wconn, wconn.cursor() as wcur:
                                wcur.execute(
                                    "DELETE FROM core.validation_result WHERE version_id = %s",
                                    (version_id,),
                                )
                                for chk in checks:
                                    wcur.execute(
                                        """
                                        INSERT INTO core.validation_result (
                                            version_id, rule_code, severity, passed,
                                            expected, actual, delta, message
                                        )
                                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s);
                                        """,
                                        (
                                            version_id,
                                            chk.rule_code,
                                            chk.severity,
                                            chk.passed,
                                            chk.expected,
                                            chk.actual,
                                            chk.delta,
                                            chk.message,
                                        ),
                                    )
                                wconn.commit()

                # Vincolo MCA2: mai auto-pubblicare; transizione solo verso VALIDATED o NEEDS_REVIEW
                with psycopg.connect(db_url) as wconn, wconn.cursor() as wcur:
                    wcur.execute(
                        "UPDATE raw.document_version SET status = %s, pages = %s, has_text_layer = %s WHERE id = %s",
                        (next_status, cls.page_count, cls.has_text_layer, version_id),
                    )
                    wconn.commit()

                processed += 1
                if next_status == "VALIDATED":
                    validated += 1
                else:
                    needs_review += 1
            except Exception as exc:  # noqa: BLE001
                errors += 1
                print(
                    f"[WARN] Errore process-pending su version={version_id} (UST {ust_code}): {exc}",
                    file=sys.stderr,
                )

    print(
        f"[ofcl process-pending] Completato: processed={processed}, validated={validated}, "
        f"needs_review={needs_review}, skipped_pii={skipped_pii}, errors={errors}"
    )
    return 0


def cmd_golden_bootstrap(args: argparse.Namespace) -> int:
    """Genera una bozza JSON verificabile a mano per il Golden Set MCA2 a partire da un PDF reale."""
    import pdfplumber

    pdf_path = Path(args.pdf)
    if not pdf_path.exists():
        print(f"[ERRORE] File PDF non trovato: {pdf_path}", file=sys.stderr)
        return 1

    inspection = inspect_pdf(pdf_path)
    if not inspection.has_text_layer or inspection.layout_family == "SCAN_IMAGE":
        print(
            f"[ERRORE] Il PDF {pdf_path.name} non ha text layer valido ({inspection.layout_family}).",
            file=sys.stderr,
        )
        return 1

    extractor = TableExtractor(inspection.layout_family)
    with pdfplumber.open(pdf_path) as pdf:
        rg_cells = extractor.extract_riassunto_generale(pdf, inspection.sections.get("lett_a", []))
        ind_cells = extractor.extract_indicatori_sel(pdf, inspection.sections.get("lett_o", []))
        cred_items, cred_totals = extractor.extract_controllo_crediti(
            pdf, inspection.sections.get("lett_f", [])
        )

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / f"{inspection.sha256}.json"
    payload = {
        "document": {
            "sha256": inspection.sha256,
            "filename": pdf_path.name,
            "ust_code": int(args.ust),
            "fiscal_year": int(args.year),
            "doc_type": str(args.doc_type).upper(),
            "layout_family": inspection.layout_family,
            "page_count": inspection.page_count,
            "verified_manually": False,
        },
        "riassunto_generale": {
            k: str(v.amount_chf) for k, v in rg_cells.items() if v.amount_chf is not None
        },
        "indicatori_sel": {
            k: str(v.amount_chf) for k, v in ind_cells.items() if v.amount_chf is not None
        },
        "crediti_count": len(cred_items),
        "crediti_totali": {
            k: str(v.amount_chf) for k, v in cred_totals.items() if v.amount_chf is not None
        },
    }
    out_file.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"[OK] Bozza Golden Set generata (verifica a mano prima di committare): {out_file}")
    return 0


def cmd_backfill(args: argparse.Namespace) -> int:
    """Esegue il backfill regionale controllato (per lotti o all) dei 19 Comuni."""
    enforce_corfin_guardrail()
    repo_root = Path(__file__).resolve().parents[3]
    registry_path = repo_root / "registry" / "comuni.yaml"
    raw_pdf_dir = repo_root / "data" / "raw_pdfs"

    print(f"[ofcl backfill] Avvio backfill regionale (Lotto: {args.batch}, fast: {args.fast})...")
    report = asyncio.run(
        run_regional_backfill(
            registry_path=registry_path,
            raw_pdf_dir=raw_pdf_dir,
            batch=args.batch,
            fast_mode=args.fast,
            sync_r2=not args.no_r2,
            max_docs_per_source=args.max_docs,
        )
    )

    if args.output_json:
        out_p = Path(args.output_json)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"[ofcl backfill] Catalogo salvato in: {out_p}")

    stats = report["stats"]
    print("\n--- Riepilogo Backfill Regionale OFCL ---")
    print(f"Comuni nel lotto: {stats['total_municipalities']}")
    print(f"Atti scoperti: {stats['total_discovered']}")
    print(f"Per tipologia: {stats['by_kind']}")
    print(f"Esclusioni privacy nLPD: {stats['skipped_privacy_nlpd']}")
    print(f"Intake manuale (Locarno): {stats['manual_intake_locarno']}")
    print(f"Durata: {report['duration_seconds']}s")
    return 0


def cmd_insights(args: argparse.Namespace) -> int:
    """Genera bozze Instagram deterministiche S05-S10 da dati certificati o DB."""
    enforce_corfin_guardrail()
    strict_db = bool(getattr(args, "strict_db", False))
    municipalities: list[dict[str, Any]] = []
    credits_rows: list[dict[str, Any]] = []
    outlier_rows: list[dict[str, Any]] = []
    divergence_rows: list[dict[str, Any]] = []

    if args.input_json:
        raw = json.loads(Path(args.input_json).read_text(encoding="utf-8"))
        municipalities = raw.get("municipalities", [])
        credits_rows = raw.get("credits", [])
        outlier_rows = raw.get("outliers", [])
        divergence_rows = raw.get("divergences", [])
    else:
        db_url = os.environ.get("DATABASE_URL") or os.environ.get("POSTGRES_URL")
        if db_url:
            dns_hint = check_db_connectivity_hint(db_url)
            if dns_hint:
                if strict_db:
                    print(f"[ERRORE] {dns_hint}", file=sys.stderr)
                    return 1
                print(f"[WARN] {dns_hint}", file=sys.stderr)
                return 0

            import psycopg
            from psycopg.rows import dict_row

            with psycopg.connect(db_url, row_factory=dict_row) as conn, conn.cursor() as cur:
                cur.execute("SELECT * FROM api.municipalities")
                municipalities = [dict(r) for r in cur.fetchall()]
                cur.execute("SELECT * FROM api.credits")
                credits_rows = [
                    {
                        "ust_code": r["ust_code"],
                        "municipality_name": r["municipality_name"],
                        "account_code": r.get("account_full") or "",
                        "description": r.get("title") or "",
                        "mm_reference": r.get("mm_number") or "Consuntivo",
                        "fiscal_year": r.get("last_snapshot_year") or args.year,
                        "voted_credit_chf": r.get("amount_voted") or 0,
                        "spent_total_chf": r.get("spent_total") or 0,
                        "residual_chf": r.get("residual") or 0,
                        "pct_used": (
                            round(float(r["spent_total"]) / float(r["amount_voted"]) * 100, 2)
                            if r.get("amount_voted")
                            else 0
                        ),
                        "page_ref": r.get("page") or 1,
                    }
                    for r in cur.fetchall()
                ]
                cur.execute(
                    "SELECT * FROM api.peer_cost_outliers WHERE outlier_direction IN ('HIGH', 'LOW')"
                )
                outlier_rows = [dict(r) for r in cur.fetchall()]
                cur.execute(
                    "SELECT * FROM api.budget_vs_actual_divergences WHERE is_significant_divergence = true"
                )
                divergence_rows = [dict(r) for r in cur.fetchall()]

    candidates = detect_all_social_insights(
        municipalities=municipalities,
        credits_rows=credits_rows,
        outlier_rows=outlier_rows,
        divergence_rows=divergence_rows,
        ref_year=args.year,
    )
    if args.polish_ai:
        candidates = [polish_candidate_with_llm(c) for c in candidates]

    print(f"--- OFCL Social Insights ({len(candidates)} candidati generati) ---")
    for c in candidates:
        print(f"  [{c.signal_code}] {c.title} ({c.generation_mode})")

    if args.db:
        loader = PostgresLoader()
        saved = loader.save_social_drafts(candidates)
        print(f"Persistenza DB: {saved} nuove bozze salvate in core.social_post_draft")

    if args.output_json:
        out_p = Path(args.output_json)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(
            json.dumps(
                [c.to_dict() for c in candidates],
                indent=2,
                ensure_ascii=False,
                default=_json_default,
            ),
            encoding="utf-8",
        )
        print(f"Bozze salvate in: {out_p}")

    return 0


def main() -> None:
    enforce_corfin_guardrail()
    parser = argparse.ArgumentParser(
        prog="ofcl",
        description="CLI OFCL - Osservatorio Finanze Comunali del Locarnese",
    )
    subparsers = parser.add_subparsers(dest="subcommand", required=True)

    # Subcommand: crawl
    crawl_parser = subparsers.add_parser(
        "crawl", help="Scansione e download cortese dei PDF comunali"
    )
    crawl_parser.add_argument(
        "--ust",
        required=True,
        help="Codice UST del comune (es. 5096) oppure 'all' per tutti i 19 Comuni",
    )
    crawl_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Scansiona le fonti senza scaricare i file PDF fisici",
    )
    crawl_parser.add_argument(
        "--since",
        type=str,
        default=None,
        help="Filtro anno o data ISO (es. 2024 o 2024-01-01)",
    )
    crawl_parser.add_argument(
        "--max-docs",
        type=int,
        default=10,
        help="Numero massimo di documenti per fonte da analizzare (default: 10)",
    )
    crawl_parser.add_argument(
        "--output-json",
        type=str,
        default=None,
        help="Percorso file in cui salvare il report JSON completo",
    )
    crawl_parser.add_argument(
        "--no-r2",
        action="store_true",
        help="Disabilita sincronizzazione con Cloudflare R2",
    )
    crawl_parser.add_argument(
        "--fast",
        action="store_true",
        help="Esecuzione rapida senza crawl-delay (uso interno / test)",
    )
    crawl_parser.add_argument(
        "--concurrency",
        type=int,
        default=6,
        help="Numero massimo di domini comunali scansionati in parallelo (default: 6)",
    )
    crawl_parser.add_argument(
        "--max-pages",
        type=int,
        default=3,
        help="Numero massimo di pagine di paginazione per fonte (default: 3)",
    )
    crawl_parser.add_argument(
        "--resume",
        action="store_true",
        help="Riprende la scansione saltando i Comuni già completati in data/crawl_state.json",
    )
    crawl_parser.add_argument(
        "--http-cache",
        action="store_true",
        help="Abilita la cache disco HTML in data/.http_cache per sviluppo/debug",
    )
    crawl_parser.add_argument(
        "--strict-db",
        action="store_true",
        help="Fail-fast (exit 1) se DATABASE_URL è assente o irraggiungibile",
    )

    # Subcommand: inspect-pdf
    inspect_parser = subparsers.add_parser(
        "inspect-pdf", help="Ispezione geometrica e indicizzazione di un PDF"
    )
    inspect_parser.add_argument("path", help="Percorso del file PDF da analizzare")
    inspect_parser.add_argument(
        "--output-json", type=str, default=None, help="Salva output in formato JSON"
    )

    # Subcommand: extract
    extract_parser = subparsers.add_parser(
        "extract", help="Estrazione tabulati MCA2 (Riassunto, Indicatori, Crediti)"
    )
    extract_parser.add_argument("--pdf", required=True, help="Percorso del file PDF")
    extract_parser.add_argument(
        "--output-json", type=str, default=None, help="Salva output in formato JSON"
    )
    extract_parser.add_argument(
        "--db",
        action="store_true",
        help="Salva i record in core.ledger_value se DATABASE_URL è presente",
    )
    extract_parser.add_argument(
        "--version-id",
        type=str,
        default=None,
        help="UUID della versione documento (richiesto con --db)",
    )
    extract_parser.add_argument(
        "--entity-id", type=str, default=None, help="UUID dell'ente/comune (richiesto con --db)"
    )

    # Subcommand: validate
    validate_parser = subparsers.add_parser(
        "validate", help="Validazione quadratura contabile V01-V12 e segnali S01-S04"
    )
    validate_parser.add_argument("--pdf", required=True, help="Percorso del file PDF")
    validate_parser.add_argument(
        "--output-json", type=str, default=None, help="Salva output in formato JSON"
    )

    # Subcommand: process-pending
    pending_parser = subparsers.add_parser(
        "process-pending",
        help="Processa batch PDF DOWNLOADED (classify + extract + validate -> NEEDS_REVIEW/VALIDATED)",
    )
    pending_parser.add_argument(
        "--limit", type=int, default=25, help="Numero massimo di versioni da processare (default: 25)"
    )
    pending_parser.add_argument(
        "--strict-db",
        action="store_true",
        help="Fail-fast (exit 1) se DATABASE_URL è assente o irraggiungibile",
    )

    # Subcommand: golden-bootstrap
    golden_parser = subparsers.add_parser(
        "golden-bootstrap",
        help="Genera bozza JSON Golden Set (expected/<sha256>.json) da verificare a mano",
    )
    golden_parser.add_argument("--pdf", required=True, help="Percorso del file PDF")
    golden_parser.add_argument("--ust", required=True, type=int, help="Codice UST del Comune")
    golden_parser.add_argument("--year", required=True, type=int, help="Anno fiscale")
    golden_parser.add_argument(
        "--doc-type", default="CONSUNTIVO", help="Tipo documento (CONSUNTIVO o PREVENTIVO)"
    )
    golden_parser.add_argument(
        "--out-dir",
        default="tests/golden/expected",
        help="Directory di output per il JSON atteso",
    )

    # Subcommand: export-opendata
    export_parser = subparsers.add_parser(
        "export-opendata", help="Generazione pacchetti Open Data (CSV, Parquet, Frictionless)"
    )
    export_parser.add_argument(
        "--out-dir", type=str, default="data/opendata", help="Directory di destinazione export"
    )
    export_parser.add_argument(
        "--upload-r2",
        action="store_true",
        help="Carica i file generati sul bucket Cloudflare R2 (opendata/latest/)",
    )
    export_parser.add_argument(
        "--r2-prefix",
        type=str,
        default="opendata/latest",
        help="Prefisso chiave su R2 (default: opendata/latest)",
    )
    export_parser.add_argument(
        "--strict-r2",
        action="store_true",
        help="Fallisce con exit 1 se --upload-r2 non riesce",
    )

    # Subcommand: backfill
    backfill_parser = subparsers.add_parser(
        "backfill", help="Backfill regionale controllato (Consuntivi e Preventivi 2022-2027)"
    )
    backfill_parser.add_argument(
        "--batch",
        default="all",
        help="Numero lotto (1: Isole/Melezza, 2: Navegna, 3: Locarno/Valli/Gambarogno) oppure 'all'",
    )
    backfill_parser.add_argument(
        "--fast", action="store_true", help="Esecuzione rapida senza crawl-delay (uso interno/test)"
    )
    backfill_parser.add_argument(
        "--no-r2", action="store_true", help="Disabilita sincronizzazione R2"
    )
    backfill_parser.add_argument(
        "--max-docs", type=int, default=15, help="Massimo documenti per fonte (default: 15)"
    )
    backfill_parser.add_argument(
        "--output-json",
        type=str,
        default="data/backfill_regional_report.json",
        help="Percorso report JSON",
    )

    # Subcommand: insights
    insights_parser = subparsers.add_parser(
        "insights", help="Generazione bozze social S05-S10 da anomalie, divergenze e outlier"
    )
    insights_parser.add_argument("--year", type=int, default=2026, help="Anno di riferimento")
    insights_parser.add_argument(
        "--input-json", type=str, default=None, help="Dataset JSON opzionale (altrimenti legge DB)"
    )
    insights_parser.add_argument(
        "--output-json", type=str, default=None, help="Salva le bozze generate in JSON"
    )
    insights_parser.add_argument(
        "--db", action="store_true", help="Inserisce nuove bozze in core.social_post_draft"
    )
    insights_parser.add_argument(
        "--strict-db",
        action="store_true",
        help="Fail-fast (exit 1) se DATABASE_URL non risolve",
    )
    insights_parser.add_argument(
        "--polish-ai",
        action="store_true",
        help="Rifinisce i testi tramite LLM se OPENAI_API_KEY è configurata",
    )

    args = parser.parse_args()

    if args.subcommand == "crawl":
        sys.exit(cmd_crawl(args))
    elif args.subcommand == "inspect-pdf":
        sys.exit(cmd_inspect_pdf(args))
    elif args.subcommand == "extract":
        sys.exit(cmd_extract(args))
    elif args.subcommand == "validate":
        sys.exit(cmd_validate(args))
    elif args.subcommand == "process-pending":
        sys.exit(cmd_process_pending(args))
    elif args.subcommand == "golden-bootstrap":
        sys.exit(cmd_golden_bootstrap(args))
    elif args.subcommand == "export-opendata":
        sys.exit(cmd_export_opendata(args))
    elif args.subcommand == "backfill":
        sys.exit(cmd_backfill(args))
    elif args.subcommand == "insights":
        sys.exit(cmd_insights(args))


if __name__ == "__main__":
    main()
