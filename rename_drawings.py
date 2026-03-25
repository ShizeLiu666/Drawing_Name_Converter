#!/usr/bin/env python3
"""
Copy and rename drawing PDFs based on an Excel register.

Default behavior matches this project:
- Source PDFs: sources/100%DD_Rev 0B/
- Register: drawing_title_block_register_100DD_Rev_0B.xlsx
- Sheet: 100%DD_Rev 0B
- Output: sources/100%DD_Rev 0B - new/
"""

from __future__ import annotations

import shutil
from pathlib import Path
import re

import pandas as pd


SID_REGISTER_FILENAME = "BBSF-ARC-CIV-00-REG-0001 - BSF External Roads and civils SiD Register.pdf"


def sanitize_filename(name: str) -> str:
    # Remove characters invalid on common filesystems.
    return re.sub(r'[<>:"/\\|?*]+', "_", name).strip()


def as_text(value: object) -> str:
    if pd.isna(value):
        return ""
    return str(value).strip()


def zfill_sheet(value: object) -> str:
    text = as_text(value)
    if not text:
        return ""
    try:
        return str(int(float(text))).zfill(2)
    except ValueError:
        digits = re.sub(r"\D", "", text)
        return digits.zfill(2) if digits else ""


def build_new_filename(drawing_number: str, title: str, sheet_number: str, total_sheets: str) -> str:
    base = f"{drawing_number} - {title}".strip()
    if (
        sheet_number
        and total_sheets
        and "sheet" not in title.lower()
    ):
        base += f" - SHEET {sheet_number} OF {total_sheets}"
    return sanitize_filename(base) + ".pdf"


def load_register_rows(excel_path: Path, sheet_name: str) -> list[dict[str, str]]:
    df = pd.read_excel(excel_path, sheet_name=sheet_name, dtype=object)
    rows: list[dict[str, str]] = []

    for _, row in df.iterrows():
        drawing_number = as_text(row.get("Drawing_Number", ""))
        if not drawing_number:
            continue

        title = as_text(row.get("Title", ""))
        sheet_number = zfill_sheet(row.get("Sheet_Number", ""))
        total_sheets = zfill_sheet(row.get("Total_Sheets", ""))

        rows.append(
            {
                "drawing_number": drawing_number,
                "title": title,
                "sheet_number": sheet_number,
                "total_sheets": total_sheets,
            }
        )
    return rows


def ensure_clean_output_dir(output_dir: Path) -> None:
    if output_dir.exists():
        shutil.rmtree(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)


def main() -> None:
    source_dir = Path("sources/100%DD_Rev 0B")
    excel_path = Path("drawing_title_block_register_100DD_Rev_0B.xlsx")
    sheet_name = "100%DD_Rev 0B"
    output_dir = Path("sources/100%DD_Rev 0B - new")

    if not source_dir.exists():
        raise SystemExit(f"Source folder not found: {source_dir}")
    if not excel_path.exists():
        raise SystemExit(f"Excel file not found: {excel_path}")

    ensure_clean_output_dir(output_dir)

    source_pdfs = [p for p in source_dir.glob("*.pdf") if p.is_file()]
    source_by_stem_upper = {p.stem.upper(): p for p in source_pdfs}

    copied = 0
    missing = 0

    rows = load_register_rows(excel_path, sheet_name)
    for item in rows:
        drawing_number = item["drawing_number"]
        title = item["title"]
        sheet_number = item["sheet_number"]
        total_sheets = item["total_sheets"]

        source_pdf = source_by_stem_upper.get(drawing_number.upper())
        if source_pdf is None:
            missing += 1
            print(f"[MISSING] No source PDF for drawing number: {drawing_number}")
            continue

        new_filename = build_new_filename(drawing_number, title, sheet_number, total_sheets)
        destination = output_dir / new_filename
        shutil.copy2(source_pdf, destination)
        copied += 1
        print(f"{source_pdf.name} => {new_filename}")

    sid_source = source_dir / SID_REGISTER_FILENAME
    if sid_source.exists() and sid_source.is_file():
        shutil.copy2(sid_source, output_dir / SID_REGISTER_FILENAME)
        copied += 1
        print(f"{sid_source.name} => {sid_source.name}")
    else:
        print(f"[WARN] SID Register file not found: {SID_REGISTER_FILENAME}")

    print(f"\nTotal copied: {copied}")
    if missing:
        print(f"Missing from source by Drawing_Number: {missing}")


if __name__ == "__main__":
    main()
