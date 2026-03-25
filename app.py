"""
Drawing Register Tool – Streamlit UI (Sprint 1).

Run with:
    streamlit run app.py
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import streamlit as st

from core import (
    ExtractionResult,
    execute_rename,
    preview_rename,
    result_to_excel_bytes,
    run_extraction,
)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

DISPLAY_COLUMNS = [
    "Drawing_Number",
    "Title",
    "Subtitle",
    "Road_Name",
    "Sheet_Number",
    "Total_Sheets",
    "Package",
    "Flags",
    "Extraction_Confidence",
]

# ---------------------------------------------------------------------------
# Cached extraction wrapper
# ---------------------------------------------------------------------------


@st.cache_data(show_spinner=False)
def _run_extraction_cached(
    root_path: str,
) -> tuple[dict[str, pd.DataFrame], pd.DataFrame, int, int, list[tuple[str, str]]]:
    """Thin cache-friendly wrapper around :func:`core.run_extraction`.

    ``st.cache_data`` needs hashable args and serialisable returns,
    so we accept a *str* path and return a plain tuple.
    """
    result = run_extraction(Path(root_path))
    return (
        result.sheet_frames,
        result.summary,
        result.total_files,
        result.total_folders,
        result.failed_files,
    )


def _to_result(
    cached: tuple[dict[str, pd.DataFrame], pd.DataFrame, int, int, list[tuple[str, str]]],
) -> ExtractionResult:
    frames, summary, total_files, total_folders, failed = cached
    return ExtractionResult(frames, summary, total_files, total_folders, failed)


# ---------------------------------------------------------------------------
# Styling helper
# ---------------------------------------------------------------------------


def _highlight_flagged(row: pd.Series) -> list[str]:
    flags = row.get("Flags", "")
    if pd.notna(flags) and str(flags).strip():
        return ["background-color: #fff3cd"] * len(row)
    return [""] * len(row)


# ---------------------------------------------------------------------------
# Page config & sidebar
# ---------------------------------------------------------------------------

st.set_page_config(page_title="Drawing Register Tool", layout="wide")
st.title("Drawing Register Tool")

step = st.sidebar.radio(
    "Navigation",
    ["Step 1: Extract Metadata", "Step 2: Rename & Copy"],
)

if st.sidebar.button("Clear cached results"):
    _run_extraction_cached.clear()
    for key in (
        "extraction_result", "root_path",
        "rename_preview", "rename_result", "rename_sheet",
    ):
        st.session_state.pop(key, None)
    st.rerun()

# ---------------------------------------------------------------------------
# Step 1 — Extract Metadata
# ---------------------------------------------------------------------------

if step == "Step 1: Extract Metadata":
    st.header("Step 1 — Extract Metadata")

    root_path = st.text_input(
        "Root folder path",
        placeholder="/Users/jack/Desktop/BSF1/sources",
        help="Paste the full path to the folder containing PDF subfolders.",
    )

    if st.button("Run Extraction", type="primary"):
        if not root_path.strip():
            st.error("Please enter a folder path.")
        else:
            p = Path(root_path)
            if not p.exists():
                st.error(f"Path does not exist: `{root_path}`")
            elif not p.is_dir():
                st.error(f"Path is not a directory: `{root_path}`")
            elif not any(p.rglob("*.pdf")):
                st.warning("No PDF files found in the specified folder or its subfolders.")
            else:
                with st.spinner("Extracting metadata from PDFs ..."):
                    try:
                        cached = _run_extraction_cached(root_path.strip())
                        result = _to_result(cached)
                        st.session_state["extraction_result"] = result
                        st.session_state["root_path"] = root_path.strip()
                    except SystemExit as exc:
                        st.error(f"Dependency error: {exc}")
                    except Exception as exc:
                        st.error(f"Extraction failed: {exc}")

    # ---- persisted results -------------------------------------------------

    if "extraction_result" in st.session_state:
        result: ExtractionResult = st.session_state["extraction_result"]

        failed_count = len(result.failed_files)
        success_count = result.total_files - failed_count
        st.success(
            f"Processed **{result.total_files}** PDFs across "
            f"**{result.total_folders}** folder(s).  "
            f"Successful: {success_count} | Failed: {failed_count}"
        )

        if result.failed_files:
            with st.expander(f"Show failed extractions ({failed_count})"):
                for fpath, err in result.failed_files:
                    st.text(f"  {fpath}\n    -> {err}")

        if result.sheet_frames:
            combined = pd.concat(result.sheet_frames.values(), ignore_index=True)
            display_cols = [c for c in DISPLAY_COLUMNS if c in combined.columns]
            display_df = combined[display_cols].copy()

            st.subheader("Extraction Results")
            styled = display_df.style.apply(_highlight_flagged, axis=1)
            st.dataframe(styled, use_container_width=True, height=450)

            if not result.summary.empty:
                st.subheader("Summary")
                st.dataframe(result.summary, use_container_width=True)

            excel_bytes = result_to_excel_bytes(result)
            st.download_button(
                label="Download Excel Register",
                data=excel_bytes,
                file_name="drawing_title_block_register.xlsx",
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )

# ---------------------------------------------------------------------------
# Step 2 — Rename & Copy
# ---------------------------------------------------------------------------

elif step == "Step 2: Rename & Copy":
    st.header("Step 2 — Rename & Copy")

    if "extraction_result" not in st.session_state:
        st.info("Run Step 1 first to extract metadata.")
    else:
        result: ExtractionResult = st.session_state["extraction_result"]
        sheet_names = list(result.sheet_frames.keys())

        selected_sheet = st.selectbox("Select subfolder", sheet_names)

        # Clear stale preview / result when the user switches subfolders
        if st.session_state.get("rename_sheet") != selected_sheet:
            for k in ("rename_preview", "rename_result"):
                st.session_state.pop(k, None)
            st.session_state["rename_sheet"] = selected_sheet

        df = result.sheet_frames[selected_sheet]

        with st.expander("Reference: Extraction Data"):
            st.dataframe(df, use_container_width=True, height=300)

        # ---- paths ---------------------------------------------------------

        default_source = ""
        if "File_Path" in df.columns and not df.empty:
            first_fp = str(df.iloc[0]["File_Path"]).strip()
            if first_fp:
                default_source = str(Path(first_fp).parent)

        source_path = st.text_input(
            "Source folder path",
            value=default_source,
            key=f"source_path_{selected_sheet}",
            help="Path to the folder containing the original PDF files.",
        )

        output_path = st.text_input(
            "Output folder path",
            value=f"{source_path} - new" if source_path else "",
            key=f"output_path_{selected_sheet}",
            help="Renamed PDFs will be copied here. Folder will be cleared if it exists.",
        )

        # ---- preview -------------------------------------------------------

        if st.button("Preview Rename Mapping"):
            if not source_path.strip():
                st.error("Please enter a source folder path.")
            else:
                src = Path(source_path)
                if not src.exists() or not src.is_dir():
                    st.error(f"Source folder not found: `{source_path}`")
                else:
                    items = preview_rename(df, src)
                    st.session_state["rename_preview"] = items
                    st.session_state.pop("rename_result", None)

        if "rename_preview" in st.session_state:
            items = st.session_state["rename_preview"]
            ready = [i for i in items if i["status"] == "READY"]
            missing_items = [i for i in items if i["status"] == "MISSING"]

            st.subheader("Rename Preview")
            st.caption(
                f"**{len(ready)}** file(s) ready, "
                f"**{len(missing_items)}** missing"
            )

            preview_df = pd.DataFrame(items, columns=[
                "drawing_number", "source_file", "new_filename", "status",
            ])
            preview_df.columns = [
                "Drawing Number", "Source File", "New Filename", "Status",
            ]

            def _highlight_missing(row: pd.Series) -> list[str]:
                if row.get("Status") == "MISSING":
                    return ["background-color: #f8d7da"] * len(row)
                return [""] * len(row)

            styled = preview_df.style.apply(_highlight_missing, axis=1)
            st.dataframe(styled, use_container_width=True, height=400)

            # ---- execute ---------------------------------------------------

            st.divider()
            confirm = st.checkbox(
                "I confirm the output folder can be overwritten",
                key="rename_confirm",
            )

            if st.button(
                "Execute Rename & Copy",
                type="primary",
                disabled=not confirm,
            ):
                out_dir = Path(output_path)
                src_dir = Path(source_path)
                with st.spinner("Copying files..."):
                    try:
                        rename_result = execute_rename(items, src_dir, out_dir)
                        st.session_state["rename_result"] = rename_result
                    except OSError as exc:
                        st.error(f"Failed to create output folder: {exc}")
                    except Exception as exc:
                        st.error(f"Copy failed: {exc}")

        # ---- execution result (persists across reruns) ---------------------

        if "rename_result" in st.session_state:
            res = st.session_state["rename_result"]
            st.success(
                f"Copied **{res['copied']}** file(s) to `{res['output_dir']}`"
            )
            if res["missing"]:
                st.warning(
                    f"{res['missing']} file(s) were missing and could not be copied."
                )
            if res["errors"]:
                st.error(f"{res['errors']} file(s) failed to copy — see log.")
            with st.expander("Copy Log"):
                for line in res["log"]:
                    st.text(line)
