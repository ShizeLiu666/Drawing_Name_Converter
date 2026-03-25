#!/usr/bin/env python3
"""
Extract title-block metadata from engineering drawing PDFs.

Primary extraction is restricted to the title block region:
- Right 40% of page width
- Bottom 15% of page height
"""

from __future__ import annotations

import argparse
import io
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Set, Tuple

try:
    import fitz  # PyMuPDF
except ModuleNotFoundError:
    fitz = None  # type: ignore[assignment]

import pandas as pd

STRICT_DRG_RE = re.compile(r"\bBBSF-ARC-CIV-00-DRG-(\d{4})\b", re.IGNORECASE)
GENERAL_DRG_RE = re.compile(r"\b[A-Z0-9]{2,}(?:-[A-Z0-9]{2,}){4,}\b")
SHEET_RE = re.compile(r"\bSHEET\s*-?\s*(\d{1,3})\s+OF\s+(\d{1,3})\b", re.IGNORECASE)
VALID_ROADS = {
    "MCNULTYS ROAD": "McNULTYS ROAD",
    "BEEBO SEVENTEEN MILE ROAD": "BEEBO SEVENTEEN MILE ROAD",
    "YELARBON ROAD": "YELARBON ROAD",
}


def normalize_spaces(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def safe_sheet_name(name: str) -> str:
    cleaned = re.sub(r"[:\\/*?\[\]]", "_", name.strip())
    return cleaned[:31] or "Sheet"


def get_title_block_rect(width: float, height: float) -> Tuple[float, float, float, float]:
    return (width * 0.60, height * 0.85, width, height)


def is_noise_line(line: str) -> bool:
    s = normalize_spaces(line).lower()
    if not s:
        return True
    if s in {"na", "f", "e", "d", "title", "project", "drawn", "designer", "checked", "approved", "date"}:
        return True
    if "this drawing must not be" in s or "used for construction unless" in s:
        return True
    if "for continuation see dwg" in s or "not for construction" in s:
        return True
    if re.fullmatch(r"\d+%?\s*dd", s, flags=re.IGNORECASE):
        return True
    if re.fullmatch(r"[a-z]\d", s, flags=re.IGNORECASE):
        return True
    if re.fullmatch(r"\d{1,2}[/\-.]\d{2,4}([/\-.]\d{2,4})?", s):
        return True
    if re.fullmatch(r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\s*\d{2,4}", s, flags=re.IGNORECASE):
        return True
    if re.fullmatch(r"rev(ision)?\s*[a-z0-9]{1,3}", s, flags=re.IGNORECASE):
        return True
    if re.fullmatch(r"(scale\s*)?1\s*:\s*\d+", s, flags=re.IGNORECASE):
        return True
    if s == "nts":
        return True
    if re.fullmatch(r"\d+(\.\d+)?", s):
        return True
    if len(s) <= 2 and s.isalpha():
        return True
    if s in {"client", "description", "revision", "rev", "scale", "size", "a1", "a3",
             "status", "dwg no", "drawing no", "job no", "project no"}:
        return True
    return False


def parse_title_and_subtitle(title_block_text: str) -> Tuple[str, str]:
    lines = [normalize_spaces(x) for x in title_block_text.splitlines() if normalize_spaces(x)]
    if not lines:
        return "", ""

    title = ""
    subtitle = ""

    # Prefer line with "SHEET X OF Y": often "Title - Road SHEET xx OF yy".
    for line in lines:
        m = SHEET_RE.search(line)
        if not m:
            continue
        before = line[: m.start()].strip(" -")
        after = line[m.start() :].strip()
        if before and " - " in before:
            split_at = before.rfind(" - ")
            title = before[:split_at].strip()
            road = before[split_at + 3:].strip()
            subtitle = f"{road} {after}".strip()
            return title, subtitle
        subtitle = f"{before} {after}".strip() if before else after

    # Title candidate from non-noise lines near drawing-number line.
    drg_indices = [i for i, line in enumerate(lines) if STRICT_DRG_RE.search(line) or GENERAL_DRG_RE.search(line)]
    candidate_indices: List[int] = []
    if drg_indices:
        first_idx = drg_indices[0]
        candidate_indices.extend(range(max(0, first_idx - 4), first_idx))
        candidate_indices.extend(range(first_idx + 1, min(len(lines), first_idx + 8)))
    else:
        candidate_indices.extend(range(len(lines)))

    drawing_type_keywords = (
        "cover sheet",
        "general notes",
        "general arrangement",
        "cross section",
        "road signs",
        "marking",
        "profile",
        "detail",
        "long section",
    )
    header_keywords = ("council", "solar farm", "project")

    scored: List[Tuple[int, str]] = []
    non_noise_candidates: List[str] = []
    for idx in candidate_indices:
        line = lines[idx]
        low = line.lower()
        if is_noise_line(line):
            continue
        if len(line.strip()) < 4:
            continue
        if STRICT_DRG_RE.search(line) or GENERAL_DRG_RE.search(line):
            continue
        if "legend" in low or "(el" in low or low.startswith("note"):
            continue
        non_noise_candidates.append(line)
        score = 0
        if any(k in low for k in drawing_type_keywords):
            score += 8
        if any(k in low for k in header_keywords):
            score -= 4
        if "- tmr" in low or "- grc" in low:
            score += 3
        if "sheet" in low:
            score -= 2
        score += min(len(line) // 10, 4)
        scored.append((score, line))
    if scored:
        def title_sort_key(item):
            score, line = item
            length = len(line)
            if length > 80:
                length_score = -1
            elif 30 <= length <= 60:
                length_score = 2
            else:
                length_score = 1
            return (score, length_score)

        scored.sort(key=title_sort_key, reverse=True)
        title = scored[0][1]

        # If we selected a likely header line, try to combine with nearby drawing-type line.
        top_low = title.lower()
        if any(k in top_low for k in header_keywords):
            typed = [line for _, line in scored if any(k in line.lower() for k in drawing_type_keywords)]
            if typed:
                title = f"{title} - {typed[0]}"

    # Final fallback for multi-line title blocks with no clear winner.
    if not title and len(non_noise_candidates) >= 2:
        title = f"{non_noise_candidates[0]} - {non_noise_candidates[1]}"

    # Subtitle fallback from ROAD line in title block only.
    if not subtitle:
        for line in lines:
            if is_noise_line(line):
                continue
            if SHEET_RE.search(line):
                subtitle = line
                break
            if re.search(r"\bROAD\b", line, re.IGNORECASE) and not STRICT_DRG_RE.search(line):
                subtitle = line
                break

    return title, subtitle


def extract_road_name(subtitle: str, title_block_text: str) -> str:
    s = normalize_spaces(subtitle).upper()
    if not s:
        return ""
    for road_upper, canonical in VALID_ROADS.items():
        if road_upper in s:
            return canonical
    m = re.search(r"([\w\s]+?ROAD)\b", s)
    if m:
        candidate = normalize_spaces(m.group(1))
        drawing_words = {"TYPICAL", "CROSS", "SECTION", "SIGN", "SIGNS",
                         "MARKING", "ARRANGEMENT", "GENERAL", "DETAIL"}
        if not any(w in candidate.split() for w in drawing_words):
            return candidate
    return ""


def extract_sheet_info(subtitle: str, title_block_text: str) -> Tuple[str, str]:
    for text in (subtitle, title_block_text):
        m = SHEET_RE.search(text or "")
        if m:
            return m.group(1).zfill(2), m.group(2).zfill(2)
    return "", ""


def package_from_title(title: str) -> str:
    upper = title.upper()
    if "TMR" in upper:
        return "TMR"
    if "GRC" in upper:
        return "GRC"
    return ""


def package_from_number(drawing_number: str) -> str:
    m = re.search(r"-(\d{4})$", drawing_number)
    if not m:
        return ""
    n = int(m.group(1))
    if 1 <= n <= 99:
        return "TMR"
    if 100 <= n <= 299:
        return "GRC"
    return ""


def category_from_title(title: str) -> str:
    t = title.upper()
    if "GENERAL ARRANGEMENT" in t or "GA PLAN" in t:
        return "GA Plan"
    if "CROSS SECTION" in t:
        return "Cross Sections"
    if "ROAD SIGNS" in t or "ROAD MARKING" in t or "SIGNS AND LINES" in t:
        return "Signs & Lines"
    if "PROFILE" in t:
        return "Profiles"
    if "COVER SHEET" in t:
        return "Cover Sheet"
    if "DETAIL" in t:
        return "Details"
    return "Other"


def serial_from_drawing_number(drg: str) -> int:
    m = re.search(r"-(\d{4})$", drg)
    return int(m.group(1)) if m else 10**9


def ocr_fitz_clip(page: "fitz.Page", rect: "fitz.Rect") -> Tuple[str, str]:
    try:
        import pytesseract  # type: ignore[import-not-found]
        from PIL import Image  # type: ignore[import-not-found]
    except ModuleNotFoundError:
        return "", "OCR_UNAVAILABLE"
    try:
        pix = page.get_pixmap(matrix=fitz.Matrix(2, 2), clip=rect, alpha=False)
        image = Image.open(io.BytesIO(pix.tobytes("png")))
        text = pytesseract.image_to_string(image) or ""
        return (text, "") if normalize_spaces(text) else ("", "OCR_EMPTY")
    except Exception:
        return "", "OCR_FAILED"


def extract_with_fitz(pdf_path: Path) -> Tuple[str, Set[str]]:
    flags: Set[str] = set()
    if fitz is None:
        flags.add("FITZ_UNAVAILABLE")
        return "", flags
    try:
        with fitz.open(pdf_path) as doc:
            if doc.page_count < 1:
                flags.add("EXTRACTION_FAILED")
                return "", flags
            page = doc[0]
            x0, y0, x1, y1 = get_title_block_rect(page.rect.width, page.rect.height)
            rect = fitz.Rect(x0, y0, x1, y1)
            text = page.get_text("text", clip=rect) or ""
            if normalize_spaces(text):
                return text, flags
            flags.add("FITZ_EMPTY")
            return "", flags
    except Exception:
        flags.add("FITZ_FAILED")
        return "", flags


def extract_with_pdfplumber(pdf_path: Path) -> Tuple[str, Set[str]]:
    flags: Set[str] = set()
    try:
        import pdfplumber  # type: ignore[import-not-found]
    except ModuleNotFoundError:
        flags.add("PDFPLUMBER_UNAVAILABLE")
        return "", flags

    try:
        with pdfplumber.open(pdf_path) as pdf:
            if not pdf.pages:
                flags.add("EXTRACTION_FAILED")
                return "", flags
            page = pdf.pages[0]
            x0, top, x1, bottom = get_title_block_rect(page.width, page.height)
            crop = page.crop((x0, top, x1, bottom))
            text_parts: List[str] = []

            cropped_text = crop.extract_text(x_tolerance=2, y_tolerance=2) or ""
            if normalize_spaces(cropped_text):
                text_parts.append(cropped_text)

            try:
                tables = page.find_tables()
                for table in tables:
                    tx0, ttop, tx1, tbottom = table.bbox
                    if tx0 >= x0 * 0.95 and ttop >= top * 0.95:
                        for row in table.extract():
                            row_text = " ".join([normalize_spaces(c or "") for c in row if c and normalize_spaces(c)])
                            if row_text:
                                text_parts.append(row_text)
            except Exception:
                flags.add("PDFPLUMBER_TABLE_PARSE_FAILED")

            text = "\n".join(text_parts).strip()
            if normalize_spaces(text):
                return text, flags

            flags.add("PDFPLUMBER_EMPTY")
            return "", flags
    except Exception:
        flags.add("PDFPLUMBER_FAILED")
        return "", flags


def extract_title_block_text(pdf_path: Path) -> Tuple[str, str, Set[str]]:
    # Pass 1: fitz clip region
    fitz_text, fitz_flags = extract_with_fitz(pdf_path)
    if normalize_spaces(fitz_text):
        return fitz_text, "FITZ", fitz_flags

    # Pass 2: pdfplumber clip/table region
    plumber_text, plumber_flags = extract_with_pdfplumber(pdf_path)
    if normalize_spaces(plumber_text):
        return plumber_text, "PDFPLUMBER", fitz_flags | plumber_flags

    # Optional OCR fallback on same clip region
    flags = fitz_flags | plumber_flags
    if fitz is not None:
        try:
            with fitz.open(pdf_path) as doc:
                if doc.page_count > 0:
                    page = doc[0]
                    x0, y0, x1, y1 = get_title_block_rect(page.rect.width, page.rect.height)
                    ocr_text, reason = ocr_fitz_clip(page, fitz.Rect(x0, y0, x1, y1))
                    if normalize_spaces(ocr_text):
                        flags.add("OCR_USED")
                        return ocr_text, "OCR", flags
                    if reason:
                        flags.add(reason)
        except Exception:
            flags.add("OCR_FAILED")

    flags.add("EXTRACTION_FAILED")
    return "", "FAILED", flags


def extract_drawing_number_from_block(title_block_text: str, filename_number: str, flags: Set[str]) -> str:
    strict_matches = [m.group(0).upper() for m in STRICT_DRG_RE.finditer(title_block_text)]
    matches = strict_matches if strict_matches else [m.group(0).upper() for m in GENERAL_DRG_RE.finditer(title_block_text)]
    if not matches:
        flags.add("NO_DRG_NUM_EXTRACTED")
        return ""
    unique = list(dict.fromkeys(matches))
    if len(unique) > 1:
        flags.add("MULTIPLE_DRG_NUM_IN_TITLE_BLOCK")
    if filename_number in unique:
        return filename_number
    return unique[0]


def set_confidence(method: str, title: str, extracted_number: str, flags: Set[str]) -> str:
    if "EXTRACTION_FAILED" in flags:
        return "FAILED"
    if method == "FITZ" and title and extracted_number:
        return "HIGH"
    if method == "PDFPLUMBER" and (title or extracted_number):
        return "MEDIUM"
    if method == "OCR" and (title or extracted_number):
        return "LOW"
    if title or extracted_number:
        return "MEDIUM"
    return "LOW"


@dataclass
class RowData:
    folder: str
    drawing_number: str
    drawing_number_extracted: str
    match_status: str
    extraction_confidence: str
    title: str
    subtitle: str
    road_name: str
    sheet_number: str
    total_sheets: str
    package: str
    original_title: str
    file_path: str
    flags: Set[str] = field(default_factory=set)


def process_pdf(pdf_path: Path, folder_name: str) -> RowData:
    filename_number = pdf_path.stem.upper().strip()
    title_block_text, method, flags = extract_title_block_text(pdf_path)

    extracted_number = extract_drawing_number_from_block(title_block_text, filename_number, flags)
    match_status = "MATCH" if extracted_number and extracted_number == filename_number else "MISMATCH"
    if match_status == "MISMATCH":
        flags.add("MISMATCH")

    # Offset validation: filename +1/-1 suspicious.
    f_num = serial_from_drawing_number(filename_number)
    e_num = serial_from_drawing_number(extracted_number) if extracted_number else 10**9
    if extracted_number and f_num < 10**9 and e_num < 10**9 and abs(f_num - e_num) == 1:
        flags.add("POSSIBLE_OFFSET_ERROR")

    title, subtitle = parse_title_and_subtitle(title_block_text)
    if not title:
        flags.add("MISSING_TITLE")
    if any(k in title.upper() for k in ("(EL", "LEGEND", "NOTE")):
        flags.add("POSSIBLE_WRONG_EXTRACTION")

    road_name = extract_road_name(subtitle, title_block_text)
    sheet_number, total_sheets = extract_sheet_info(subtitle, title_block_text)
    if not subtitle and road_name and sheet_number and total_sheets:
        subtitle = f"{road_name} SHEET {sheet_number} OF {total_sheets}"

    if sheet_number.isdigit() and total_sheets.isdigit() and int(sheet_number) > int(total_sheets):
        flags.add("SHEET_NUMBER_ERROR")

    pkg_title = package_from_title(title)
    pkg_number = package_from_number(filename_number)
    package = pkg_title or pkg_number or folder_name.upper()
    if pkg_title and pkg_number and pkg_title != pkg_number:
        flags.add("PACKAGE_MISMATCH")

    extraction_confidence = set_confidence(method, title, extracted_number, flags)
    return RowData(
        folder=folder_name,
        drawing_number=filename_number,
        drawing_number_extracted=extracted_number,
        match_status=match_status,
        extraction_confidence=extraction_confidence,
        title=title,
        subtitle=subtitle,
        road_name=road_name,
        sheet_number=sheet_number,
        total_sheets=total_sheets,
        package=package,
        original_title=title,
        file_path=str(pdf_path),
        flags=flags,
    )


def apply_title_autocorrect(rows: List[RowData]) -> None:
    grouped: Dict[str, List[RowData]] = defaultdict(list)
    for row in rows:
        base = re.sub(r"\s*-\s*(TMR|GRC)\b", "", row.title or "", flags=re.IGNORECASE).strip()
        if base:
            grouped[base.upper()].append(row)
    for group in grouped.values():
        with_suffix = [r for r in group if re.search(r"\s-\s(TMR|GRC)\b", r.title or "", flags=re.IGNORECASE)]
        without_suffix = [r for r in group if r.title and r not in with_suffix]
        if not with_suffix or not without_suffix:
            continue
        suffixes = [re.search(r"(TMR|GRC)\b", r.title.upper()).group(1) for r in with_suffix if re.search(r"(TMR|GRC)\b", r.title.upper())]
        if not suffixes:
            continue
        dominant = Counter(suffixes).most_common(1)[0][0]
        for row in without_suffix:
            row.original_title = row.title
            row.title = f"{row.title} - {dominant}"
            row.flags.add("TITLE_AUTOCORRECTED")


def apply_cross_file_drawing_checks(rows: List[RowData]) -> None:
    filename_set = {r.drawing_number for r in rows}
    by_extracted: Dict[str, List[RowData]] = defaultdict(list)
    for row in rows:
        if row.drawing_number_extracted:
            by_extracted[row.drawing_number_extracted].append(row)
            if row.drawing_number_extracted in filename_set and row.drawing_number_extracted != row.drawing_number:
                row.flags.add("POSSIBLE_DRG_NUM_ERROR")
    for extracted, group in by_extracted.items():
        if len({r.drawing_number for r in group}) > 1:
            for row in group:
                row.flags.add("POSSIBLE_DRG_NUM_ERROR")
            sheet_nums = {r.sheet_number for r in group if r.sheet_number}
            if len(sheet_nums) > 1:
                for row in group:
                    row.flags.add("DUPLICATE_DRG_NUM")


def apply_duplicate_and_sheet_checks(rows: List[RowData]) -> Dict[str, List[str]]:
    missing_by_series: Dict[str, List[str]] = {}
    by_series: Dict[str, List[RowData]] = defaultdict(list)
    for row in rows:
        if row.title:
            key = f"{row.title.upper()}|{row.road_name.upper()}" if row.road_name else row.title.upper()
            by_series[key].append(row)

    for series_key, group in by_series.items():
        nums = [int(r.sheet_number) for r in group if r.sheet_number.isdigit()]
        totals = [int(r.total_sheets) for r in group if r.total_sheets.isdigit()]
        unsheeted = [r for r in group if not r.sheet_number]

        # Sheet 01 inference rule for series where first sheet omits "SHEET 01 OF xx".
        if unsheeted and 1 not in nums and 2 in nums:
            inferred = min(unsheeted, key=lambda r: serial_from_drawing_number(r.drawing_number))
            inferred.sheet_number = "01"
            if not inferred.total_sheets and totals:
                inferred.total_sheets = str(Counter(totals).most_common(1)[0][0]).zfill(2)
            inferred.flags.add("INFERRED_SHEET_01")
            nums.append(1)

        if not nums:
            continue
        expected_total = Counter(totals).most_common(1)[0][0] if totals else max(nums)
        if expected_total <= 1:
            continue
        present = set(nums)
        missing = [n for n in range(1, expected_total + 1) if n not in present]
        if missing:
            labels = [f"MISSING_SHEET_{str(n).zfill(2)}" for n in missing]
            missing_by_series[group[0].title or series_key] = labels
            for row in group:
                row.flags.add("MISSING_SHEET")
                for label in labels:
                    row.flags.add(label)

    return missing_by_series


def rows_to_dataframe(rows: List[RowData]) -> pd.DataFrame:
    records: List[Dict[str, str]] = []
    for row in rows:
        records.append(
            {
                "Drawing_Number": row.drawing_number,
                "Drawing_Number_Extracted": row.drawing_number_extracted,
                "Match_Status": row.match_status,
                "Extraction_Confidence": row.extraction_confidence,
                "Title": row.title,
                "Subtitle": row.subtitle,
                "Road_Name": row.road_name,
                "Sheet_Number": row.sheet_number,
                "Total_Sheets": row.total_sheets,
                "Package": row.package,
                "Flags": ", ".join(sorted(row.flags)),
                "Original_Title": row.original_title,
                "File_Path": row.file_path,
            }
        )
    df = pd.DataFrame.from_records(records)
    if not df.empty:
        df.sort_values(by=["Drawing_Number", "Sheet_Number"], inplace=True, na_position="last")
        df.reset_index(drop=True, inplace=True)
    return df


def build_summary(
    sheet_dfs: Dict[str, pd.DataFrame], missing_map_by_sheet: Dict[str, Dict[str, List[str]]]
) -> pd.DataFrame:
    rows: List[Dict[str, str]] = []
    all_df = pd.concat(sheet_dfs.values(), ignore_index=True) if sheet_dfs else pd.DataFrame()
    if all_df.empty:
        return pd.DataFrame(columns=["Section", "Key", "Value", "Details"])

    pkg_counts = all_df.groupby("Package")["Drawing_Number"].nunique().to_dict()
    for pkg, count in sorted(pkg_counts.items()):
        rows.append({"Section": "Totals per package", "Key": pkg, "Value": str(count), "Details": ""})

    all_df = all_df.copy()
    all_df["Category"] = all_df["Title"].fillna("").map(category_from_title)
    cat_counts = all_df.groupby("Category")["Drawing_Number"].count().to_dict()
    for cat, count in sorted(cat_counts.items()):
        rows.append({"Section": "Totals per category", "Key": cat, "Value": str(count), "Details": ""})

    flagged = all_df[all_df["Flags"].fillna("") != ""]
    for _, row in flagged.iterrows():
        rows.append(
            {
                "Section": "Flagged items",
                "Key": row["Drawing_Number"],
                "Value": row["Flags"],
                "Details": row["File_Path"],
            }
        )

    for sheet_name, missing_map in missing_map_by_sheet.items():
        for series, labels in missing_map.items():
            rows.append(
                {
                    "Section": "Missing sheets",
                    "Key": series,
                    "Value": ", ".join(labels),
                    "Details": f"Worksheet: {sheet_name}",
                }
            )
    return pd.DataFrame(rows, columns=["Section", "Key", "Value", "Details"])


def get_subfolders(root_dir: Path) -> List[Path]:
    if not root_dir.exists():
        return []
    subs = [p for p in root_dir.iterdir() if p.is_dir()]
    return sorted(subs) if subs else [root_dir]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Extract title-block metadata into multi-sheet Excel output.")
    parser.add_argument("--root-dir", default="sources", help="Root folder containing package subfolders.")
    parser.add_argument("--output", default="drawing_title_block_register.xlsx", help="Excel output file path.")
    return parser.parse_args()


def ensure_dependencies() -> None:
    if fitz is None:
        raise SystemExit(
            "Missing dependency: PyMuPDF.\nInstall with:\n"
            "  python3 -m pip install --user pymupdf pandas openpyxl pdfplumber pytesseract pillow"
        )


def main() -> None:
    args = parse_args()
    ensure_dependencies()

    root_dir = Path(args.root_dir)
    subfolders = get_subfolders(root_dir)
    if not subfolders:
        print(f"No subfolders found under: {root_dir}")
        return

    workbook_frames: Dict[str, pd.DataFrame] = {}
    missing_by_sheet: Dict[str, Dict[str, List[str]]] = {}
    total_files = 0

    for folder in subfolders:
        pdfs = sorted([p for p in folder.rglob("*.pdf") if p.is_file()])
        if not pdfs:
            continue
        total_files += len(pdfs)
        rows = [process_pdf(pdf, folder.name) for pdf in pdfs]
        apply_title_autocorrect(rows)
        apply_cross_file_drawing_checks(rows)
        missing_map = apply_duplicate_and_sheet_checks(rows)
        frame = rows_to_dataframe(rows)
        sheet = safe_sheet_name(folder.name)
        workbook_frames[sheet] = frame
        missing_by_sheet[sheet] = missing_map

    if not workbook_frames:
        print(f"No PDF files found under subfolders in: {root_dir}")
        return

    summary_df = build_summary(workbook_frames, missing_by_sheet)
    with pd.ExcelWriter(args.output, engine="openpyxl") as writer:
        for name, frame in workbook_frames.items():
            frame.to_excel(writer, sheet_name=name, index=False)
        summary_df.to_excel(writer, sheet_name="Summary", index=False)

    flagged_total = sum(int((df["Flags"].fillna("") != "").sum()) for df in workbook_frames.values() if not df.empty)
    print(f"Processed {total_files} PDFs across {len(workbook_frames)} folders.")
    print(f"Flagged rows: {flagged_total}")
    print(f"Output written to: {args.output}")


if __name__ == "__main__":
    main()
