"""Gestion, archivage historisé et lecture texte des documents fonds (Reporting, DIC, Prospectus, TermSheet, SFDR)."""

from __future__ import annotations

import calendar
import datetime
import hashlib
from io import BytesIO
import json
from pathlib import Path
import re
from typing import Any
import unicodedata

from config import FONDS_DOCUMENTS_INDEX_FILE, REAL_DATA_FONDS_DOCS_DIR
from fonds_modeles_utils import load_model_lists

DOC_TYPES: dict[str, str] = {
    "reporting": "Reporting",
    "dic": "DIC / KID",
    "prospectus": "Prospectus",
    "termsheet": "TermSheet / Brochure",
    "sfdr": "SFDR",
}
DEFAULT_SYNC_DOC_TYPES: tuple[str, ...] = ("reporting", "dic", "prospectus", "termsheet")

_MONTH_MAP: dict[str, int] = {
    "janvier": 1,
    "janv": 1,
    "january": 1,
    "jan": 1,
    "fevrier": 2,
    "février": 2,
    "fev": 2,
    "february": 2,
    "feb": 2,
    "mars": 3,
    "march": 3,
    "mar": 3,
    "avril": 4,
    "avr": 4,
    "april": 4,
    "apr": 4,
    "mai": 5,
    "may": 5,
    "juin": 6,
    "june": 6,
    "jun": 6,
    "juillet": 7,
    "juil": 7,
    "july": 7,
    "jul": 7,
    "aout": 8,
    "août": 8,
    "august": 8,
    "aug": 8,
    "septembre": 9,
    "sept": 9,
    "sep": 9,
    "september": 9,
    "octobre": 10,
    "oct": 10,
    "october": 10,
    "novembre": 11,
    "nov": 11,
    "november": 11,
    "decembre": 12,
    "décembre": 12,
    "dec": 12,
    "december": 12,
}

_MONTH_PATTERN = "|".join(sorted(_MONTH_MAP.keys(), key=len, reverse=True))
_DATE_DMY_RE = re.compile(r"\b(0?[1-9]|[12]\d|3[01])[/.\-](0?[1-9]|1[0-2])[/.\-](20\d{2})\b")
_DATE_YMD_RE = re.compile(r"\b(20\d{2})[/.\-](0?[1-9]|1[0-2])[/.\-](0?[1-9]|[12]\d|3[01])\b")
_DATE_DAY_MONTH_YEAR_RE = re.compile(
    rf"\b(0?[1-9]|[12]\d|3[01])(?:er)?\s+({_MONTH_PATTERN})\.?\s+(20\d{{2}})\b",
    re.IGNORECASE,
)
_DATE_MONTH_YEAR_RE = re.compile(
    rf"\b({_MONTH_PATTERN})\.?\s+(20\d{{2}})\b",
    re.IGNORECASE,
)
_PDF_META_DATE_RE = re.compile(r"D:(20\d{2})(\d{2})(\d{2})")
_PAGE_SPLIT_RE = re.compile(r"(?:\n\n)?--- PAGE (\d+) ---\n\n")


def _utc_now_iso() -> str:
    return datetime.datetime.now().replace(microsecond=0).isoformat()


def _safe_filename(name: str, fallback: str = "document") -> str:
    raw = str(name or "").strip()
    if raw.lower().endswith(".pdf"):
        raw = raw[:-4]
    norm = unicodedata.normalize("NFKD", raw).encode("ascii", "ignore").decode("ascii")
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", norm).strip("._-")
    if not cleaned:
        cleaned = fallback
    return cleaned[:100]


def _normalize_isin(value: Any) -> str:
    return str(value or "").strip().upper()


def _normalize_doc_type(value: Any) -> str:
    raw = str(value or "").strip().lower()
    if raw in DOC_TYPES:
        return raw
    if raw in ("kid", "dici", "kiid"):
        return "dic"
    if raw in ("brochure", "term_sheet", "term sheet"):
        return "termsheet"
    return raw or "reporting"


def load_documents_index(index_path: Path = FONDS_DOCUMENTS_INDEX_FILE) -> dict[str, Any]:
    """Charge le manifeste d'archivage `index.json`."""
    target = Path(index_path)
    if not target.is_file():
        return {"version": 1, "last_sync_at": None, "documents": []}
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"version": 1, "last_sync_at": None, "documents": []}
    if not isinstance(raw, dict):
        return {"version": 1, "last_sync_at": None, "documents": []}
    docs = raw.get("documents")
    if not isinstance(docs, list):
        docs = []
    return {
        "version": int(raw.get("version", 1) or 1),
        "last_sync_at": raw.get("last_sync_at"),
        "documents": [d for d in docs if isinstance(d, dict)],
    }


def save_documents_index(
    index_data: dict[str, Any],
    index_path: Path = FONDS_DOCUMENTS_INDEX_FILE,
) -> Path:
    """Enregistre le manifeste d'archivage `index.json` en UTF-8."""
    target = Path(index_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": int(index_data.get("version", 1) or 1),
        "last_sync_at": index_data.get("last_sync_at"),
        "documents": list(index_data.get("documents") or []),
    }
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return target


def _validate_iso_date(year: int, month: int, day: int) -> str | None:
    max_year = datetime.date.today().year + 2
    if not (2000 <= year <= max_year and 1 <= month <= 12):
        return None
    last_day = calendar.monthrange(year, month)[1]
    if not (1 <= day <= last_day):
        return None
    return datetime.date(year, month, day).isoformat()


def _detect_date_from_text(text: str) -> str | None:
    sample = str(text or "")[:3500]
    if not sample.strip():
        return None

    # Priorité aux dates contextuelles ("au 30/11/2026", "date de reporting", etc.)
    priority_patterns = [
        r"(?:au|as of|situation au|arr[eê]t[eé] au|donn[eé]es au|reporting au|date(?: de publication)?\s*:?)\s*",
    ]
    for pref in priority_patterns:
        m_ctx = re.search(
            pref + rf"((?:0?[1-9]|[12]\d|3[01])[/.\-](?:0?[1-9]|1[0-2])[/.\-]20\d{{2}}|(?:0?[1-9]|[12]\d|3[01])(?:er)?\s+(?:{_MONTH_PATTERN})\.?\s+20\d{{2}}|(?:{_MONTH_PATTERN})\.?\s+20\d{{2}})",
            sample,
            re.IGNORECASE,
        )
        if m_ctx:
            parsed = _detect_date_from_text_plain(m_ctx.group(1))
            if parsed:
                return parsed

    return _detect_date_from_text_plain(sample)


def _detect_date_from_text_plain(sample: str) -> str | None:
    m_dmy = _DATE_DMY_RE.search(sample)
    if m_dmy:
        iso = _validate_iso_date(int(m_dmy.group(3)), int(m_dmy.group(2)), int(m_dmy.group(1)))
        if iso:
            return iso

    m_ymd = _DATE_YMD_RE.search(sample)
    if m_ymd:
        iso = _validate_iso_date(int(m_ymd.group(1)), int(m_ymd.group(2)), int(m_ymd.group(3)))
        if iso:
            return iso

    m_txt = _DATE_DAY_MONTH_YEAR_RE.search(sample)
    if m_txt:
        month = _MONTH_MAP.get(m_txt.group(2).lower().rstrip("."))
        if month:
            iso = _validate_iso_date(int(m_txt.group(3)), month, int(m_txt.group(1)))
            if iso:
                return iso

    m_my = _DATE_MONTH_YEAR_RE.search(sample)
    if m_my:
        month = _MONTH_MAP.get(m_my.group(1).lower().rstrip("."))
        year = int(m_my.group(2))
        if month:
            last_day = calendar.monthrange(year, month)[1]
            iso = _validate_iso_date(year, month, last_day)
            if iso:
                return iso

    return None


def _detect_date_from_metadata(meta: Any) -> str | None:
    if not meta:
        return None
    for key in ("/ModDate", "/CreationDate"):
        try:
            raw_val = meta.get(key)
        except Exception:
            raw_val = None
        if not raw_val:
            continue
        m = _PDF_META_DATE_RE.search(str(raw_val))
        if m:
            iso = _validate_iso_date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            if iso:
                return iso
    return None


def extract_pdf_text_and_meta(pdf_bytes: bytes) -> dict[str, Any]:
    """Extrait le texte page par page, le nombre de pages et la date estimée d'un PDF."""
    reader_cls = None
    try:
        from pypdf import PdfReader as _PdfReader

        reader_cls = _PdfReader
    except ImportError:
        from PyPDF2 import PdfReader as _PdfReader

        reader_cls = _PdfReader

    pages_text: list[str] = []
    meta: Any = None
    extraction_error = ""
    try:
        reader = reader_cls(BytesIO(pdf_bytes))
        meta = getattr(reader, "metadata", None)
        for idx, page in enumerate(reader.pages, start=1):
            try:
                txt = page.extract_text() or ""
            except Exception:
                txt = ""
            txt = txt.replace("\x00", "").strip()
            pages_text.append(f"--- PAGE {idx} ---\n\n{txt}" if txt else f"--- PAGE {idx} ---\n\n")
    except Exception as exc:
        extraction_error = f"{type(exc).__name__}: {exc}"

    full_text = "\n\n".join(pages_text).strip()
    first_page_text = pages_text[0] if pages_text else ""
    detected_date = (
        _detect_date_from_text(first_page_text)
        or _detect_date_from_metadata(meta)
        or datetime.date.today().isoformat()
    )
    return {
        "text": full_text,
        "pages": len(pages_text),
        "char_count": len(full_text),
        "doc_date": detected_date,
        "extraction_error": extraction_error,
    }


def _resolve_abs_path(stored_path: str, docs_root: Path) -> Path:
    p = Path(stored_path)
    if p.is_absolute():
        return p
    return (Path(docs_root) / p).resolve()


def _to_relative_or_str(target: Path, docs_root: Path) -> str:
    try:
        return str(target.resolve().relative_to(Path(docs_root).resolve()))
    except ValueError:
        return str(target.resolve())


def has_quantalys_uuid(
    index_data: dict[str, Any],
    isin: str,
    doc_type: str,
    quantalys_uuid: str,
    docs_root: Path = REAL_DATA_FONDS_DOCS_DIR,
) -> dict[str, Any] | None:
    """Retourne l'entrée existante si ce document Quantalys (UUID) est déjà archivé sur disque."""
    isin_u = _normalize_isin(isin)
    dt_u = _normalize_doc_type(doc_type)
    uuid_u = str(quantalys_uuid or "").strip().upper()
    if not uuid_u:
        return None
    for entry in index_data.get("documents") or []:
        if _normalize_isin(entry.get("isin")) != isin_u:
            continue
        if _normalize_doc_type(entry.get("doc_type")) != dt_u:
            continue
        stored_uuids = {str(x).strip().upper() for x in (entry.get("quantalys_uuids") or []) if x}
        if entry.get("quantalys_uuid"):
            stored_uuids.add(str(entry.get("quantalys_uuid")).strip().upper())
        if uuid_u in stored_uuids:
            pdf_path = _resolve_abs_path(str(entry.get("file_path") or ""), docs_root)
            if pdf_path.is_file():
                return entry
    return None


def touch_existing_document(
    index_data: dict[str, Any],
    entry: dict[str, Any],
    *,
    listes: list[str] | None = None,
    quantalys_uuid: str = "",
    index_path: Path = FONDS_DOCUMENTS_INDEX_FILE,
    save: bool = True,
) -> dict[str, Any]:
    """Met à jour `last_seen_at`, les listes associées et les UUID connus sur un document inchangé."""
    entry["last_seen_at"] = _utc_now_iso()
    if listes:
        existing_listes = list(entry.get("listes") or [])
        for lst_name in listes:
            clean = str(lst_name or "").strip()
            if clean and clean not in existing_listes:
                existing_listes.append(clean)
        entry["listes"] = existing_listes
    if quantalys_uuid:
        u_clean = str(quantalys_uuid).strip().upper()
        uuids = list(entry.get("quantalys_uuids") or [])
        if u_clean not in {str(x).upper() for x in uuids}:
            uuids.append(u_clean)
        entry["quantalys_uuids"] = uuids
        if not entry.get("quantalys_uuid"):
            entry["quantalys_uuid"] = u_clean
    if save:
        save_documents_index(index_data, index_path=index_path)
    return entry


def archive_fund_document_bytes(
    pdf_bytes: bytes,
    *,
    isin: str,
    fund_name: str,
    doc_type: str,
    download_filename: str,
    source: str = "quantalys",
    quantalys_id: int | None = None,
    quantalys_uuid: str = "",
    quantalys_subfolder: str = "",
    label_source: str = "",
    listes: list[str] | None = None,
    doc_date_override: str | None = None,
    docs_root: Path = REAL_DATA_FONDS_DOCS_DIR,
    index_path: Path = FONDS_DOCUMENTS_INDEX_FILE,
    index_data: dict[str, Any] | None = None,
    save_index: bool = True,
) -> dict[str, Any]:
    """Archive un PDF de fonds avec déduplication (SHA-256 + UUID Quantalys) et cache texte."""
    if not pdf_bytes or not pdf_bytes.startswith(b"%PDF"):
        raise ValueError("Le fichier fourni n'est pas un PDF valide.")

    isin_u = _normalize_isin(isin)
    if not isin_u:
        raise ValueError("Code ISIN requis pour archiver un document de fonds.")
    dt_u = _normalize_doc_type(doc_type)
    sha256 = hashlib.sha256(pdf_bytes).hexdigest()
    short_hash = sha256[:8]
    uuid_u = str(quantalys_uuid or "").strip().upper()
    docs_root_path = Path(docs_root)
    idx = index_data if index_data is not None else load_documents_index(index_path)

    # Déduplication : même (ISIN, doc_type) + même SHA-256 ou même UUID Quantalys
    for existing in idx.get("documents") or []:
        if _normalize_isin(existing.get("isin")) != isin_u:
            continue
        if _normalize_doc_type(existing.get("doc_type")) != dt_u:
            continue
        same_hash = str(existing.get("sha256") or "") == sha256
        existing_uuids = {str(x).upper() for x in (existing.get("quantalys_uuids") or []) if x}
        if existing.get("quantalys_uuid"):
            existing_uuids.add(str(existing.get("quantalys_uuid")).upper())
        same_uuid = bool(uuid_u and uuid_u in existing_uuids)
        if same_hash or same_uuid:
            pdf_path = _resolve_abs_path(str(existing.get("file_path") or ""), docs_root_path)
            if pdf_path.is_file():
                touch_existing_document(
                    idx,
                    existing,
                    listes=listes,
                    quantalys_uuid=uuid_u,
                    index_path=index_path,
                    save=save_index,
                )
                return {"status": "unchanged", "entry": existing}

    extracted = extract_pdf_text_and_meta(pdf_bytes)
    doc_date = extracted["doc_date"]
    if doc_date_override:
        cand = str(doc_date_override).strip()
        if re.match(r"^20\d{2}-\d{2}-\d{2}$", cand):
            doc_date = cand

    now_iso = _utc_now_iso()
    doc_id = f"{isin_u}_{dt_u}_{doc_date.replace('-', '')}_{short_hash}"
    safe_fn = _safe_filename(download_filename or f"{dt_u}_{isin_u}_{fund_name}")
    target_dir = docs_root_path / isin_u / dt_u
    cache_dir = target_dir / ".cache_text"
    target_dir.mkdir(parents=True, exist_ok=True)
    cache_dir.mkdir(parents=True, exist_ok=True)

    pdf_filename = f"{doc_date}_{short_hash}_{safe_fn}.pdf"
    pdf_path = target_dir / pdf_filename
    pdf_path.write_bytes(pdf_bytes)

    text_path = cache_dir / f"{doc_id}.txt"
    text_path.write_text(extracted["text"], encoding="utf-8")

    clean_listes = sorted({str(x).strip() for x in (listes or []) if str(x).strip()})
    entry: dict[str, Any] = {
        "doc_id": doc_id,
        "isin": isin_u,
        "fund_name": str(fund_name or isin_u).strip(),
        "doc_type": dt_u,
        "doc_date": doc_date,
        "downloaded_at": now_iso,
        "last_seen_at": now_iso,
        "source": str(source or "quantalys"),
        "label_source": str(label_source or DOC_TYPES.get(dt_u, dt_u)),
        "download_filename": str(download_filename or pdf_filename),
        "quantalys_id": int(quantalys_id) if quantalys_id is not None else None,
        "quantalys_uuid": uuid_u,
        "quantalys_uuids": [uuid_u] if uuid_u else [],
        "quantalys_subfolder": str(quantalys_subfolder or ""),
        "sha256": sha256,
        "size_bytes": len(pdf_bytes),
        "pages": int(extracted["pages"]),
        "text_chars": int(extracted["char_count"]),
        "extraction_error": extracted.get("extraction_error", ""),
        "file_path": _to_relative_or_str(pdf_path, docs_root_path),
        "text_cache_path": _to_relative_or_str(text_path, docs_root_path),
        "listes": clean_listes,
    }
    idx["documents"].append(entry)
    if save_index:
        save_documents_index(idx, index_path=index_path)
    return {"status": "archived", "entry": entry}


def delete_archived_document(
    doc_id: str,
    *,
    docs_root: Path = REAL_DATA_FONDS_DOCS_DIR,
    index_path: Path = FONDS_DOCUMENTS_INDEX_FILE,
) -> bool:
    """Supprime un document archivé (PDF, cache texte et entrée de `index.json`)."""
    idx = load_documents_index(index_path)
    target = next((d for d in idx["documents"] if d.get("doc_id") == doc_id), None)
    if target is None:
        return False

    docs_root_path = Path(docs_root)
    for key in ("file_path", "text_cache_path"):
        rel = str(target.get(key) or "").strip()
        if not rel:
            continue
        p = _resolve_abs_path(rel, docs_root_path)
        try:
            if p.is_file():
                p.unlink()
        except OSError:
            pass

    idx["documents"] = [d for d in idx["documents"] if d.get("doc_id") != doc_id]
    save_documents_index(idx, index_path=index_path)
    return True


def _resolve_isins_for_liste_query(liste_type: str) -> tuple[set[str], list[str]]:
    q = str(liste_type or "").strip()
    if not q or q.lower() == "all":
        return set(), []
    q_cf = q.casefold()
    matched_isins: set[str] = set()
    matched_names: list[str] = []
    for ml in load_model_lists():
        ml_id = str(ml.get("id") or "").strip()
        ml_nom = str(ml.get("nom") or "").strip()
        if ml_id.casefold() == q_cf or ml_nom.casefold() == q_cf or q_cf in ml_nom.casefold():
            matched_names.append(ml_nom or ml_id)
            for f in ml.get("fonds") or []:
                isin_u = _normalize_isin(f.get("Code ISIN") or f.get("isin") or "")
                if isin_u:
                    matched_isins.add(isin_u)
    return matched_isins, matched_names


def query_archived_documents(
    *,
    liste_type: str | None = None,
    isin: str | None = None,
    doc_type: str | None = None,
    latest_only: bool = False,
    docs_root: Path = REAL_DATA_FONDS_DOCS_DIR,
    index_path: Path = FONDS_DOCUMENTS_INDEX_FILE,
) -> list[dict[str, Any]]:
    """Filtre et trie les documents archivés (du plus récent au plus ancien)."""
    idx = load_documents_index(index_path)
    docs = list(idx.get("documents") or [])

    if liste_type and str(liste_type).strip().lower() != "all":
        isins_filter, names_filter = _resolve_isins_for_liste_query(str(liste_type))
        names_cf = {n.casefold() for n in names_filter}
        q_cf = str(liste_type).strip().casefold()
        docs = [
            d
            for d in docs
            if (_normalize_isin(d.get("isin")) in isins_filter)
            or any(str(x).strip().casefold() in names_cf or q_cf == str(x).strip().casefold() for x in (d.get("listes") or []))
        ]

    if isin and str(isin).strip():
        q_isin = str(isin).strip().upper()
        docs = [
            d
            for d in docs
            if q_isin in _normalize_isin(d.get("isin"))
            or q_isin.lower() in str(d.get("fund_name") or "").lower()
        ]

    if doc_type and str(doc_type).strip().lower() != "all":
        dt_u = _normalize_doc_type(doc_type)
        docs = [d for d in docs if _normalize_doc_type(d.get("doc_type")) == dt_u]

    docs.sort(
        key=lambda d: (
            str(d.get("doc_date") or ""),
            str(d.get("downloaded_at") or ""),
        ),
        reverse=True,
    )
    docs.sort(key=lambda d: (_normalize_isin(d.get("isin")), _normalize_doc_type(d.get("doc_type"))))

    if latest_only:
        seen_keys: set[tuple[str, str]] = set()
        kept: list[dict[str, Any]] = []
        for d in docs:
            key = (_normalize_isin(d.get("isin")), _normalize_doc_type(d.get("doc_type")))
            if key in seen_keys:
                continue
            seen_keys.add(key)
            kept.append(d)
        docs = kept

    # Vérifier la présence physique sans exposer de chemin absolu inutile
    docs_root_path = Path(docs_root)
    enriched: list[dict[str, Any]] = []
    for d in docs:
        pdf_path = _resolve_abs_path(str(d.get("file_path") or ""), docs_root_path)
        enriched.append({**d, "exists_on_disk": pdf_path.is_file(), "abs_pdf_path": str(pdf_path)})
    return enriched


def get_archived_document_abs_path(
    entry: dict[str, Any],
    docs_root: Path = REAL_DATA_FONDS_DOCS_DIR,
) -> Path:
    return _resolve_abs_path(str(entry.get("file_path") or ""), Path(docs_root))


def _load_or_rebuild_cached_text(entry: dict[str, Any], docs_root: Path) -> str:
    docs_root_path = Path(docs_root)
    cache_rel = str(entry.get("text_cache_path") or "").strip()
    if cache_rel:
        cache_path = _resolve_abs_path(cache_rel, docs_root_path)
        if cache_path.is_file():
            try:
                return cache_path.read_text(encoding="utf-8")
            except OSError:
                pass

    pdf_path = _resolve_abs_path(str(entry.get("file_path") or ""), docs_root_path)
    if not pdf_path.is_file():
        raise FileNotFoundError(f"Fichier PDF introuvable sur disque pour {entry.get('doc_id')}.")
    extracted = extract_pdf_text_and_meta(pdf_path.read_bytes())
    text = extracted["text"]
    if cache_rel:
        cache_path = _resolve_abs_path(cache_rel, docs_root_path)
        try:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cache_path.write_text(text, encoding="utf-8")
        except OSError:
            pass
    return text


def _split_pages(full_text: str) -> list[tuple[int, str]]:
    if not full_text.strip():
        return []
    matches = list(_PAGE_SPLIT_RE.finditer(full_text))
    if not matches:
        return [(1, full_text.strip())]
    pages: list[tuple[int, str]] = []
    for idx, m in enumerate(matches):
        page_num = int(m.group(1))
        start = m.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(full_text)
        pages.append((page_num, full_text[start:end].strip()))
    return pages


def read_archived_document_text(
    *,
    doc_id: str | None = None,
    isin: str | None = None,
    doc_type: str = "reporting",
    version_index: int = 0,
    page_start: int = 1,
    page_end: int | None = None,
    max_chars: int = 14000,
    docs_root: Path = REAL_DATA_FONDS_DOCS_DIR,
    index_path: Path = FONDS_DOCUMENTS_INDEX_FILE,
) -> dict[str, Any]:
    """Lit le texte extrait d'un document archivé (par `doc_id` ou `isin`/`doc_type`/`version_index`)."""
    idx = load_documents_index(index_path)
    all_docs = list(idx.get("documents") or [])
    target: dict[str, Any] | None = None
    versions_count = 1

    if doc_id:
        did = str(doc_id).strip()
        target = next((d for d in all_docs if str(d.get("doc_id") or "") == did), None)
        if target is None:
            raise FileNotFoundError(f"Document archivé introuvable : doc_id='{did}'.")
        same_series = [
            d
            for d in all_docs
            if _normalize_isin(d.get("isin")) == _normalize_isin(target.get("isin"))
            and _normalize_doc_type(d.get("doc_type")) == _normalize_doc_type(target.get("doc_type"))
        ]
        versions_count = len(same_series)
    else:
        if not isin:
            raise ValueError("Précisez `doc_id` ou `isin`.")
        dt_u = _normalize_doc_type(doc_type)
        candidates = query_archived_documents(
            isin=isin,
            doc_type=dt_u,
            latest_only=False,
            docs_root=docs_root,
            index_path=index_path,
        )
        # Filtrer en priorité exacte sur ISIN si possible
        exact = [d for d in candidates if _normalize_isin(d.get("isin")) == _normalize_isin(isin)]
        if exact:
            candidates = exact
        if not candidates:
            raise FileNotFoundError(
                f"Aucun document archivé pour isin='{isin}' et doc_type='{dt_u}'."
            )
        versions_count = len(candidates)
        v_idx = max(0, int(version_index or 0))
        if v_idx >= len(candidates):
            raise IndexError(
                f"version_index={v_idx} hors plage ({len(candidates)} version(s) archivée(s) pour {isin} / {dt_u})."
            )
        target = candidates[v_idx]

    full_text = _load_or_rebuild_cached_text(target, Path(docs_root))
    pages = _split_pages(full_text)
    pages_total = len(pages) or int(target.get("pages") or 0)

    p_start = max(1, int(page_start or 1))
    p_end = int(page_end) if page_end is not None and int(page_end) >= p_start else None
    eff_max = min(max(1000, int(max_chars or 14000)), 24000)

    selected_blocks: list[str] = []
    pages_returned: list[int] = []
    total_len = 0
    truncated = False
    last_page_included = p_start - 1

    for p_num, p_txt in pages:
        if p_num < p_start:
            continue
        if p_end is not None and p_num > p_end:
            break
        block = f"--- PAGE {p_num} ---\n{p_txt}".strip()
        if selected_blocks and total_len + len(block) + 2 > eff_max:
            truncated = True
            break
        if len(block) > eff_max:
            remaining = max(500, eff_max - total_len)
            selected_blocks.append(block[:remaining] + "\n... [page tronquée]")
            pages_returned.append(p_num)
            last_page_included = p_num
            truncated = True
            break
        selected_blocks.append(block)
        pages_returned.append(p_num)
        last_page_included = p_num
        total_len += len(block) + 2

    max_page_num = max((p_num for p_num, _ in pages), default=0)
    has_more = truncated or (p_end is not None and last_page_included < max_page_num)
    next_page_start = (last_page_included + 1) if has_more and last_page_included < max_page_num else None

    return {
        "doc_id": target.get("doc_id"),
        "isin": target.get("isin"),
        "fund_name": target.get("fund_name"),
        "doc_type": target.get("doc_type"),
        "doc_type_label": DOC_TYPES.get(str(target.get("doc_type") or ""), str(target.get("doc_type") or "")),
        "doc_date": target.get("doc_date"),
        "downloaded_at": target.get("downloaded_at"),
        "source": target.get("source"),
        "versions_count": versions_count,
        "pages_total": pages_total,
        "pages_returned": pages_returned,
        "truncated": truncated,
        "has_more": has_more,
        "next_page_start": next_page_start,
        "text": "\n\n".join(selected_blocks),
    }


AGY_ANALYSIS_MODES: dict[str, str] = {
    "croisement_quant_qualitatif": "Analyse croisée fine (Reporting/DIC × VL & métriques quantitatives)",
    "proposition_allocation": "Analyse complète & proposition d'allocation optimisée (CLI + Reporting/DIC)",
    "revue_liste": "Revue comparative d'une ou plusieurs listes types (VL + Reporting/DIC)",
    "synthese_fonds": "Synthèse complète d'un ou plusieurs fonds (VL + Reporting/DIC)",
    "evolution_reportings": "Comparaison historique des Reportings × trajectoire VL",
    "audit_reglementaire": "Audit réglementaire (DIC / Prospectus / frais / risques réalisés)",
    "libre": "Instruction personnalisée",
}


def build_agy_analysis_prompt(
    mode: str,
    selected_docs: list[dict[str, Any]],
    liste_names: list[str] | None = None,
    custom_instruction: str = "",
    *,
    liste_ids: list[str] | None = None,
    isins: list[str] | None = None,
    quant_config: dict[str, Any] | None = None,
    propose_allocation: bool = False,
    target_profile: str = "",
    target_contract: str = "",
) -> tuple[str, str]:
    """Construit `(titre_conversation, prompt)` pour lancer l'analyse croisée et proposition d'allocation via AGY + outils CLI."""
    listes_txt = ", ".join(x for x in (liste_names or []) if x)
    clean_liste_ids = [str(x).strip() for x in (liste_ids or []) if str(x).strip()]
    clean_isins = [str(x).strip().upper() for x in (isins or []) if str(x).strip()]
    eff_propose = bool(propose_allocation or mode == "proposition_allocation")
    clean_profile = str(target_profile or "").strip()
    clean_contract = str(target_contract or "").strip()

    doc_lines: list[str] = []
    for d in selected_docs:
        dt_lbl = DOC_TYPES.get(str(d.get("doc_type") or ""), str(d.get("doc_type") or ""))
        doc_lines.append(
            f"- **{d.get('fund_name')}** (`{d.get('isin')}`) — {dt_lbl} du `{d.get('doc_date')}` (`doc_id`: `{d.get('doc_id')}`, {d.get('pages', '?')} p.)"
        )
    docs_block = (
        "\n".join(doc_lines)
        if doc_lines
        else "- (Aucun PDF sélectionné : appuie-toi sur les données quantitatives VL, ou appelle `suivi_list_fund_documents` si des documents existent.)"
    )

    quant_enabled = bool((quant_config or {}).get("enabled", False))
    quant_block = ""
    if quant_enabled:
        qc = quant_config or {}
        q_horizon = str(qc.get("horizon") or "3 ans")
        q_freq = str(qc.get("frequency") or "daily_bdays")
        q_rebal = str(qc.get("rebalance") or "monthly")
        q_rf = float(qc.get("rf_annual_pct") or 0.0)
        q_max_w = float(qc.get("max_weight_pct") or 100.0)
        q_args: dict[str, Any] = {
            "horizon": q_horizon,
            "frequency": q_freq,
            "rebalance": q_rebal,
            "rf_annual_pct": q_rf,
            "max_weight_pct": q_max_w,
            "include_vl_series": bool(qc.get("include_vl_series", True)),
            "include_correlations": bool(qc.get("include_correlations", True)),
            "include_marginal": bool(qc.get("include_marginal", True)),
            "include_frontier": bool(qc.get("include_frontier", True)),
            "include_eligibility": bool(qc.get("include_eligibility", True)),
            "include_sri": bool(qc.get("include_sri", True)),
            "include_exposures": bool(qc.get("include_exposures", True)),
            "generate_charts": bool(qc.get("generate_charts", True)),
        }
        if clean_liste_ids and not clean_isins:
            q_args["liste_types"] = clean_liste_ids
        elif clean_isins:
            if clean_liste_ids:
                q_args["liste_types"] = clean_liste_ids
            q_args["isins"] = clean_isins

        import json as _json

        active_modules = [
            lbl
            for flag, lbl in [
                (q_args["include_vl_series"], "Évolutions VL & Base 100"),
                (q_args["include_correlations"], "Corrélations intra/inter-classes"),
                (q_args["include_marginal"], "Contributions marginales perf/risque"),
                (q_args["include_frontier"], "Frontière efficiente Markowitz"),
                (q_args["include_eligibility"], "Éligibilité contrats"),
            ]
            if flag
        ]
        quant_block = (
            "\n\n### Données quantitatives à charger obligatoirement (`suivi_analyse_liste_fonds`)\n"
            f"- Modules actifs : {', '.join(active_modules) or 'Backtest & métriques de base'}\n"
            f"- Appel exact recommandé :\n"
            f"```json\n{_json.dumps(q_args, ensure_ascii=False)}\n```"
        )

    opening_summary_rule = (
        "**## 1. Résumé des fonds — Stratégie & dernier reporting** *(OBLIGATOIRE EN TOUT DÉBUT DE RAPPORT)*\n"
        "Présente d'abord chaque support analysé (fiche concise ou tableau structuré + points clés) avec :\n"
        "- **Stratégie & positionnement** : classe d'actifs, univers géographique/sectoriel, style/moteur de performance, durée/échéance (si daté/structuré/PE), SRI (DIC), frais courants, horizon recommandé.\n"
        "- **Synthèse du dernier reporting** *(en citant la date exacte du PDF lu)* : allocation actuelle (géographies, secteurs, notation/duration/rendement actuariel si obligataire, Top 5-10 lignes), message clé du gérant, mouvements récents et performances reportées. Signale explicitement tout support sans reporting PDF archivé.\n\n"
    )

    alloc_section = ""
    if eff_propose:
        constraints = []
        if clean_profile:
            constraints.append(f"Profil cible : **{clean_profile}**")
        if clean_contract:
            constraints.append(f"Contrat cible (vérifier l'éligibilité) : **{clean_contract}**")
        constraints_txt = (" — " + " | ".join(constraints)) if constraints else ""
        alloc_section = (
            f"\n\n**## 4. Proposition d'allocation optimisée & validation CLI**{constraints_txt}\n"
            "- Construis une **allocation cible chiffrée totalisant 100 %** (tableau : Support, ISIN, Classe, Poids actuel %, Poids proposé %, Écart, Justification).\n"
            "- Si un support est fermé/indisponible sur le contrat cible, sous-optimal ou redondant, tu peux utiliser `suivi_listes_fonds` (`action='list'|'show'|'eligibility'`) ou `suivi_search_funds` pour identifier une alternative pertinente.\n"
            "- **Backteste obligatoirement ton allocation proposée** en appelant `suivi_analyse_liste_fonds` avec "
            "`alloc: [\"ISIN1=PCT1\", \"ISIN2=PCT2\", ...]`, `scenario_label: \"Allocation proposée\"`, `generate_charts: true` "
            "(avec les mêmes `horizon`, `frequency`, `rebalance` que l'analyse initiale), puis présente un tableau comparatif **Avant vs Après** "
            "(SRI Optimiz 1–7, Volatilité hebdo 5 ans, CAGR, Volatilité, Sharpe, Sortino, Max Drawdown, expositions géo/devises/secteurs et frais PRIIPs pondérés).\n"
            "- Rappelle qu'en cas de validation par le conseiller, cette allocation pourra être enregistrée en nouvelle liste type via `suivi_listes_fonds` (ne jamais sauvegarder sans accord explicite)."
        )

    if mode == "croisement_quant_qualitatif":
        title = f"Analyse croisée ({listes_txt or f'{len(selected_docs)} doc(s)'})"
        task = (
            opening_summary_rule
            + "**## 2. Analyse quantitative VL, SRI Optimiz & expositions**\n"
            "Synthétise le **SRI Optimiz (1–7, volatilité hebdo 5 ans, écart vs moyenne pondérée des SRI individuels)**, les **expositions pondérées Optimiz-Portfolio** (devises, géographie, secteurs, notations/durées, Top 10 sous-jacents, frais courants PRIIPs pondérés), ainsi que les performances glissantes (`1M/3M/6M/YTD/1A/3A/5A`), la trajectoire Base 100, le drawdown courant et max, le CAGR, la volatilité et les ratios Sharpe/Sortino/Calmar, en t'appuyant sur les graphiques PNG générés.\n\n"
            "**## 3. Analyse croisée Reporting/DIC × VL, diversification & efficacité**\n"
            "- Cohérence entre le discours/les performances du dernier Reporting et la VL réelle (signale tout décalage de date).\n"
            "- Risque annoncé (SRI, scénarios et frais du DIC) vs risque réalisé (volatilité, Max DD, Sortino/Calmar).\n"
            "- Diversification réelle : corrélations intra/inter-classes (`> 0,85` = redondance potentielle, `< 0,60` = vraie diversification) croisées avec l'exposition géo/sectorielle/Top 10.\n"
            "- Contributions marginales (Optimale / Moteur / Amortisseur / Sous-optimale) et frontière efficiente Markowitz (**Actuel vs Min Vol vs Max Sharpe vs Même Vol**), plus éligibilité contrats."
            + alloc_section
        )
    elif mode == "proposition_allocation":
        title = f"Proposition allocation ({listes_txt or f'{len(selected_docs)} doc(s)'})"
        task = (
            opening_summary_rule
            + "**## 2. Diagnostic quantitatif de l'existant (VL, risque & corrélations)**\n"
            "Analyse les performances (`1M/3M/6M/YTD/1A/3A/5A`), la volatilité, le Max Drawdown, les ratios Sharpe/Sortino/Calmar, les corrélations intra/inter-classes, les contributions marginales et la position actuelle sur la frontière de Markowitz (en t'appuyant sur les graphiques PNG).\n\n"
            "**## 3. Cohérence Reporting/DIC & éligibilité**\n"
            "Vérifie l'adéquation entre stratégie réelle, frais, SRI, liquidité et contraintes d'éligibilité contrats."
            + alloc_section
        )
    elif mode == "synthese_fonds":
        title = f"Synthèse fonds ({len(selected_docs)} doc{'s' if len(selected_docs) > 1 else ''})"
        task = (
            opening_summary_rule
            + "**## 2. Performances récentes & métriques de risque VL**\n"
            "Présente les VL `1M/3M/6M/YTD/1A/3A/5A`, la trajectoire Base 100, la volatilité, le Max Drawdown et les ratios Sharpe/Sortino/Calmar.\n\n"
            "**## 3. Points forts, vigilances & pertinence client**\n"
            "Synthétise les atouts, risques/frais clés et l'usage recommandé en portefeuille client."
            + alloc_section
        )
    elif mode == "evolution_reportings":
        title = f"Évolution reportings ({listes_txt or len(selected_docs)})"
        task = (
            opening_summary_rule
            + "**## 2. Comparaison chronologique des Reportings × trajectoire VL**\n"
            "- Évolution de la performance et des indicateurs de risque entre les dates (vs courbe VL Base 100 & drawdown).\n"
            "- Changements d'allocation (secteurs, géographies, exposition actions/taux, cash, duration, rendements actuariels).\n"
            "- Mouvements notables (entrées/sorties du top 10, rotation, message du gérant).\n"
            "- Signaux d'alerte ou de confort pour notre suivi CGP."
            + alloc_section
        )
    elif mode == "revue_liste":
        title = f"Revue liste type : {listes_txt or 'sélection'}"
        task = (
            opening_summary_rule
            + f"**## 2. Revue comparative quantitative de la/des liste(s) type(s) {listes_txt or 'sélectionnées'}**\n"
            "Tableau comparatif (ISIN, classe, poids, SRI, frais courants, perf `1M/3M/YTD/1A/3A`, volatilité, Max DD, Sharpe, date du reporting).\n\n"
            "**## 3. Redondances, contributions marginales & Markowitz**\n"
            "Croise les corrélations intra/inter-classes avec la couverture géo/sectorielle des Reportings, puis classe les supports (Optimaux / Moteurs / Amortisseurs / Sous-optimaux) et vérifie l'écart Actuel vs Max Sharpe / Même Vol, les frais et l'éligibilité contrats."
            + alloc_section
        )
    elif mode == "audit_reglementaire":
        title = f"Audit DIC/Prospectus ({len(selected_docs)} doc{'s' if len(selected_docs) > 1 else ''})"
        task = (
            opening_summary_rule
            + "**## 2. Audit réglementaire DIC / Prospectus vs risque réalisé (VL)**\n"
            "- Tableau récapitulatif : SRI, horizon recommandé, classification SFDR, frais courants, frais d'entrée/sortie, surperformance, volatilité et Max Drawdown réalisés.\n"
            "- **Scénarios de performance** (favorable / intermédiaire / défavorable / tensions) issus du DIC vs comportement réel récent.\n"
            "- **Restrictions / avertissements clés** (blocage, préavis, rachat, devise, décrément, risque de perte en capital, éligibilité contrats).\n"
            "- Éléments de **devoir de conseil** à mentionner dans nos fiches conseil."
            + alloc_section
        )
    else:
        title = f"Analyse fonds ({listes_txt or len(selected_docs)})"
        base_inst = custom_instruction.strip() or "Analyse ces fonds en croisant les documents archivés et les métriques quantitatives VL de façon actionnable pour un CGP."
        task = opening_summary_rule + base_inst + alloc_section

    extra = ""
    if mode != "libre" and custom_instruction.strip():
        extra = f"\n\n### Consigne complémentaire\n{custom_instruction.strip()}"

    cli_tools_block = (
        "\n\n### Outils CLI disponibles (`suivi_*`)\n"
        "- `suivi_analyse_liste_fonds` : analyse quantitative VL, backtest, corrélations, contributions marginales, Markowitz, éligibilité et graphiques PNG (accepte aussi `alloc: [\"ISIN=PCT\", ...]` + `scenario_label` pour simuler/backtester une allocation proposée).\n"
        "- `suivi_list_fund_documents` & `suivi_read_fund_document` : inventaire et lecture paginée des Reporting/DIC/Prospectus/TermSheets archivés.\n"
        "- `suivi_listes_fonds` : consultation des autres listes types et matrice d'éligibilité contrats (`action='list'|'show'|'eligibility'`).\n"
        "- `suivi_search_funds` : recherche de supports complémentaires ou de remplacement (catalogue / portefeuille / Quantalys)."
    )

    method_steps = []
    if quant_enabled:
        method_steps.append(
            "- Appelle **d'abord** `suivi_analyse_liste_fonds` avec les paramètres JSON ci-dessus pour récupérer les évolutions VL, le backtest, les corrélations, les contributions marginales, Markowitz, l'éligibilité contrats et générer les graphiques PNG visuels."
        )
        if bool((quant_config or {}).get("generate_charts", True)):
            method_steps.append(
                "- Les graphiques visuels générés par `suivi_analyse_liste_fonds` (`charts_generated`) s'afficheront automatiquement sous ta réponse : appuie-toi dessus dans ton analyse pour faciliter la lecture."
            )
    method_steps.append(
        "- Appelle ensuite `suivi_read_fund_document` avec le `doc_id` exact de chaque document ci-dessous "
        "(si `has_more: true`, rappelle l'outil avec `page_start: next_page_start` pour lire les pages suivantes utiles)."
    )
    if eff_propose:
        method_steps.append(
            "- Avant de rédiger ta réponse finale, appelle une seconde fois `suivi_analyse_liste_fonds` avec `alloc` (somme = 100 %) et `scenario_label: \"Allocation proposée\"` afin de valider chiffrément ta proposition (Avant vs Après)."
        )
    method_steps.append(
        "- Commence impérativement ta réponse finale par **`## 1. Résumé des fonds — Stratégie & dernier reporting`**. Ne devine aucun chiffre : cite uniquement les données retournées par les outils et précise toujours la **date de la dernière VL** et la **date de chaque reporting**."
    )

    prompt = (
        f"### Analyse fine de fonds (Reporting/DIC × VL, outils CLI & proposition d'allocation)\n"
        f"{task}{extra}{quant_block}{cli_tools_block}\n\n"
        f"### Documents cibles à lire obligatoirement\n"
        f"{docs_block}\n\n"
        "### Méthode\n" + "\n".join(method_steps)
    )
    return title[:60], prompt
