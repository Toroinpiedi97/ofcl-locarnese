"""
Modulo di interazione con Cloudflare R2 Object Storage (compatibile S3).

Conserva i PDF ufficiali dei 19 Comuni del Locarnese con:
1. Deduplicazione crittografica tramite hash SHA-256.
2. Percorso normalizzato: pdf/{ust_code}/{sha256}.pdf.
3. Zero costi di traffico in uscita (egress) per la consultazione pubblica.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import boto3
from botocore.config import Config

from ofcl.seed_ref import enforce_corfin_guardrail


def load_env_local(env_path: Path | None = None) -> None:
    """Carica le variabili da .env.local se presenti."""
    if env_path is None:
        repo_root = Path(__file__).resolve().parents[4]
        env_path = repo_root / ".env.local"

    if env_path.exists():
        for line in env_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            v = v.strip().strip('"').strip("'")
            os.environ.setdefault(k, v)


def get_r2_client() -> tuple[Any, str]:
    """Inizializza e restituisce il client boto3 configurato per Cloudflare R2."""
    enforce_corfin_guardrail()
    load_env_local()

    endpoint_url = os.environ.get("R2_ENDPOINT_URL")
    access_key = os.environ.get("R2_ACCESS_KEY_ID")
    secret_key = os.environ.get("R2_SECRET_ACCESS_KEY")
    bucket_name = os.environ.get("R2_BUCKET_NAME", "ofcl-raw-pdfs")

    if not (endpoint_url and access_key and secret_key):
        raise ValueError(
            "Credenziali Cloudflare R2 mancanti in .env.local. "
            "Verifica R2_ENDPOINT_URL, R2_ACCESS_KEY_ID e R2_SECRET_ACCESS_KEY."
        )

    client = boto3.client(
        "s3",
        endpoint_url=endpoint_url,
        aws_access_key_id=access_key,
        aws_secret_access_key=secret_key,
        config=Config(signature_version="s3v4"),
        region_name="auto",
    )
    return client, bucket_name


def r2_object_exists(key: str) -> bool:
    """Verifica se un oggetto esiste già nel bucket R2."""
    try:
        client, bucket = get_r2_client()
        client.head_object(Bucket=bucket, Key=key)
        return True
    except Exception:  # noqa: BLE001
        return False


def upload_pdf_to_r2(pdf_path: Path, ust_code: int, sha256: str) -> str:
    """Carica un file PDF su Cloudflare R2 e restituisce la storage key."""
    key = f"pdf/{ust_code}/{sha256}.pdf"
    if r2_object_exists(key):
        return key

    client, bucket = get_r2_client()

    with open(pdf_path, "rb") as f:
        client.upload_fileobj(
            f,
            bucket,
            key,
            ExtraArgs={
                "ContentType": "application/pdf",
                "Metadata": {
                    "ust-code": str(ust_code),
                    "sha256": sha256,
                },
            },
        )
    return key


def list_r2_bucket_objects(prefix: str = "pdf/") -> list[dict[str, Any]]:
    """Elenca gli oggetti archiviati nel bucket R2."""
    client, bucket = get_r2_client()
    resp = client.list_objects_v2(Bucket=bucket, Prefix=prefix)
    contents = resp.get("Contents", [])
    return [
        {
            "key": obj["Key"],
            "size_bytes": obj["Size"],
            "last_modified": str(obj["LastModified"]),
        }
        for obj in contents
    ]


def download_pdf_from_r2(storage_key: str, dest_path: Path) -> Path:
    """Scarica un PDF da Cloudflare R2 verso il percorso locale indicato."""
    client, bucket = get_r2_client()
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    client.download_file(bucket, storage_key, str(dest_path))
    return dest_path


def upload_opendata_dir_to_r2(local_dir: Path, prefix: str = "opendata/latest") -> list[str]:
    """Carica tutti i file del pacchetto Open Data su Cloudflare R2 sotto il prefisso indicato."""
    if not local_dir.exists() or not local_dir.is_dir():
        raise FileNotFoundError(f"Directory Open Data non trovata: {local_dir}")

    client, bucket = get_r2_client()
    clean_prefix = prefix.strip("/")
    content_types = {
        ".json": "application/json; charset=utf-8",
        ".csv": "text/csv; charset=utf-8",
        ".parquet": "application/octet-stream",
        ".zip": "application/zip",
    }
    uploaded_keys: list[str] = []
    for file_path in sorted(p for p in local_dir.rglob("*") if p.is_file()):
        rel = file_path.relative_to(local_dir).as_posix()
        key = f"{clean_prefix}/{rel}"
        ctype = content_types.get(file_path.suffix.lower(), "application/octet-stream")
        with open(file_path, "rb") as f:
            client.upload_fileobj(
                f,
                bucket,
                key,
                ExtraArgs={"ContentType": ctype},
            )
        uploaded_keys.append(key)
    return uploaded_keys

