"""
Adapter layer that wraps extract_title_blocks and rename_drawings,
exposing clean callable interfaces for the Streamlit app.

Neither original script is modified.
"""

from __future__ import annotations

import io
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Tuple

import pandas as pd

import extract_title_blocks as etb
from rename_drawings import SID_REGISTER_FILENAME, build_new_filename, zfill_sheet


# ---------------------------------------------------------------------------
# Data container returned by run_extraction
# ---------------------------------------------------------------------------


@dataclass
class ExtractionResult:
    sheet_frames: Dict[str, pd.DataFrame]
    summary: pd.DataFrame
    total_files: int
    total_folders: int
    failed_files: List[Tuple[str, str]]


# ---------------------------------------------------------------------------
# Step 1 – extraction adapter
# ---------------------------------------------------------------------------


def run_extraction(root_dir: Path) -> ExtractionResult:
    """Run title-block extraction on every PDF subfolder under *root_dir*.

    Mirrors the logic of ``extract_title_blocks.main()`` but returns
    structured data instead of writing an Excel file.
    """
    etb.ensure_dependencies()

    subfolders = etb.get_subfolders(root_dir)
    if not subfolders:
        return ExtractionResult({}, pd.DataFrame(), 0, 0, [])

    workbook_frames: Dict[str, pd.DataFrame] = {}
    missing_by_sheet: Dict[str, Dict[str, List[str]]] = {}
    total_files = 0
    failed_files: List[Tuple[str, str]] = []

    for folder in subfolders:
        pdfs = sorted(p for p in folder.rglob("*.pdf") if p.is_file())
        if not pdfs:
            continue

        rows: list[etb.RowData] = []
        for pdf in pdfs:
            try:
                rows.append(etb.process_pdf(pdf, folder.name))
            except Exception as exc:
                failed_files.append((str(pdf), str(exc)))
        total_files += len(pdfs)

        if not rows:
            continue

        etb.apply_title_autocorrect(rows)
        etb.apply_cross_file_drawing_checks(rows)
        missing_map = etb.apply_duplicate_and_sheet_checks(rows)
        frame = etb.rows_to_dataframe(rows)
        sheet = etb.safe_sheet_name(folder.name)
        workbook_frames[sheet] = frame
        missing_by_sheet[sheet] = missing_map

    summary = etb.build_summary(workbook_frames, missing_by_sheet)
    return ExtractionResult(
        sheet_frames=workbook_frames,
        summary=summary,
        total_files=total_files,
        total_folders=len(workbook_frames),
        failed_files=failed_files,
    )


def result_to_excel_bytes(result: ExtractionResult) -> bytes:
    """Serialize an ExtractionResult into an in-memory .xlsx for download."""
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as writer:
        for name, frame in result.sheet_frames.items():
            frame.to_excel(writer, sheet_name=name, index=False)
        if not result.summary.empty:
            result.summary.to_excel(writer, sheet_name="Summary", index=False)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# Step 2 – rename adapter
# ---------------------------------------------------------------------------


def preview_rename(df: pd.DataFrame, source_dir: Path) -> list[dict]:
    """Build a rename-mapping preview for a single subfolder.

    Matches each row in *df* to a source PDF by drawing number
    (case-insensitive stem match) and computes the proposed new filename.
    No files are created or copied.
    """
    source_pdfs = [p for p in source_dir.glob("*.pdf") if p.is_file()]
    source_by_stem = {p.stem.upper(): p for p in source_pdfs}

    items: list[dict] = []
    for _, row in df.iterrows():
        drg = str(row.get("Drawing_Number", "")).strip()
        if not drg:
            continue
        title = str(row.get("Title", "")).strip()
        sn = zfill_sheet(row.get("Sheet_Number", ""))
        ts = zfill_sheet(row.get("Total_Sheets", ""))

        source_pdf = source_by_stem.get(drg.upper())
        new_filename = build_new_filename(drg, title, sn, ts)

        items.append(
            {
                "drawing_number": drg,
                "source_file": source_pdf.name if source_pdf else f"{drg}.pdf",
                "new_filename": new_filename,
                "status": "READY" if source_pdf else "MISSING",
            }
        )

    sid_path = source_dir / SID_REGISTER_FILENAME
    if sid_path.exists() and sid_path.is_file():
        items.append(
            {
                "drawing_number": "SID_REGISTER",
                "source_file": SID_REGISTER_FILENAME,
                "new_filename": SID_REGISTER_FILENAME,
                "status": "READY",
            }
        )

    return items


def execute_rename(
    preview_items: list[dict], source_dir: Path, output_dir: Path
) -> dict:
    """Copy and rename PDFs according to *preview_items*.

    Creates *output_dir* (deleting it first if it already exists),
    then copies every READY item from *source_dir* into *output_dir*
    with its new filename.  Individual copy failures are logged but
    do not abort the remaining items.
    """
    if output_dir.exists():
        shutil.rmtree(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    copied = 0
    missing = 0
    errors = 0
    log: list[str] = []

    for item in preview_items:
        if item["status"] == "MISSING":
            missing += 1
            log.append(f"[MISSING] {item['source_file']}")
            continue

        src = source_dir / item["source_file"]
        dst = output_dir / item["new_filename"]
        try:
            shutil.copy2(src, dst)
            copied += 1
            log.append(f"{item['source_file']} => {item['new_filename']}")
        except Exception as exc:
            errors += 1
            log.append(f"[ERROR] {item['source_file']}: {exc}")

    return {
        "copied": copied,
        "missing": missing,
        "errors": errors,
        "output_dir": str(output_dir),
        "log": log,
    }
