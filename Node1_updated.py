import os as custom_os
import re
import shutil
import datetime
import pandas as pd

# ─────────────────────────────────────────────────────────────────────────────
# INPUT VARIABLES (Rubiscape injects these at runtime)
# ─────────────────────────────────────────────────────────────────────────────
Input_Path  = getVariable(@@Input_Path@@)
Output_Path = getVariable(@@Output_Path@@)
Error_Path  = getVariable(@@Error_Path@@)

# ─────────────────────────────────────────────────────────────────────────────
# CONSTANTS
# ─────────────────────────────────────────────────────────────────────────────

# Field mapping: INDENT (PODE sheet) column  →  SAP column(s)
# NOTE: SIZE and PKG column names in PODE contain literal newlines — must match exactly.
FIELD_MAPPING = {
    "TYPE":           ["MATL TYPE"],
    "SIZE  \nmm  ":   ["SIZE"],
    "CLASS":          ["CLASS"],
    "MOC":            ["MOC"],
    "TRIM":           ["TRIM"],
    "ENDS":           ["ENDS"],
    "QTY":            ["ORDER QTY"],
    "Inspection1":    ["INSP1"],
    "Inspection2":    ["INSP2"],
    "Inspection3":    ["INSP3"],
    "PKG/\n GSK":     ["GASKET", "GLAND PACKING SET"],
}

# Display-friendly indent field names (for the output "Field" column)
INDENT_DISPLAY_NAME = {
    "TYPE":           "TYPE",
    "SIZE  \nmm  ":   "SIZE",
    "CLASS":          "CLASS",
    "MOC":            "MOC",
    "TRIM":           "TRIM",
    "ENDS":           "ENDS",
    "QTY":            "QTY",
    "Inspection1":    "Inspection1",
    "Inspection2":    "Inspection2",
    "Inspection3":    "Inspection3",
    "PKG/\n GSK":     "PKG/GSK",
}

# Nominal pipe size: mm → inch string (DN to NPS)
MM_TO_INCH = {
    6:   '1/4"',
    8:   '5/16"',
    10:  '3/8"',
    15:  '1/2"',
    20:  '3/4"',
    25:  '1"',
    32:  '1 1/4"',
    40:  '1 1/2"',
    50:  '2"',
    65:  '2 1/2"',
    80:  '3"',
    100: '4"',
    125: '5"',
    150: '6"',
    200: '8"',
    250: '10"',
    300: '12"',
    350: '14"',
    400: '16"',
    450: '18"',
    500: '20"',
    600: '24"',
}


def spl1_composite_match(indent_row, sap_spl1):
    """
    Compare:
    TYPE + SIZE(mm->inch) + BORE + CLASS + MOC
    against SAP SPL1.
    If >=50% fields match => MATCH
    Else => MISMATCH
    """
    sap_text = (
        str(sap_spl1)
        .upper()
        .replace("-", " ")
        .replace("_", " ")
        .strip()
    )
    comparison_values = []
    # TYPE
    type_val = str(indent_row.get("TYPE", "")).strip().upper()
    if type_val:
        comparison_values.append(type_val)
    # SIZE
    try:
        size_mm = int(float(indent_row.get("SIZE  \nmm  ", "")))
        size_inch = MM_TO_INCH.get(size_mm, str(size_mm))
        comparison_values.append(str(size_inch).upper())
    except (ValueError, TypeError):
        pass
    # BORE
    bore_val = str(indent_row.get("Bore", "")).strip().upper()
    if bore_val:
        comparison_values.append(bore_val)
    # CLASS
    class_val = str(indent_row.get("CLASS", "")).strip().upper()
    if class_val:
        comparison_values.append(class_val)
    # MOC
    moc_val = str(indent_row.get("MOC", "")).strip().upper()
    if moc_val:
        comparison_values.append(moc_val)
    total_fields = len(comparison_values)
    if total_fields == 0:
        return False, 0
    matched_fields = 0
    for value in comparison_values:
        if value in sap_text:
            matched_fields += 1
    match_percentage = (matched_fields / total_fields) * 100
    return match_percentage >= 50, round(match_percentage, 2)


# Sheet-name signatures used to classify a file by its actual content,
# since filenames are no longer a reliable classification signal.
INDENT_REQUIRED_SHEETS = {"PODE", "CHECK LIST"}
SAP_REQUIRED_SHEET = "Sheet1"
SAP_REQUIRED_COLUMNS = {"POSLNO", "SORDITM"}

# Generic SO-number pattern: a run of 7-12 digits anywhere in the filename.
# Works for "SO 9975933876 - 24.04.2026", "00-9976025388-...",
# "SAP DATA-9976025388-...", etc. — the SO number is always the first such
# run in these naming conventions.
SO_NUMBER_PATTERN = re.compile(r'(\d{7,12})')


# ─────────────────────────────────────────────────────────────────────────────
# FOLDER / MOVEMENT HELPERS
# ─────────────────────────────────────────────────────────────────────────────

def ensure_folders():
    """Create Output/Error/Unclassifiable folders if they don't already exist."""
    custom_os.makedirs(Output_Path, exist_ok=True)
    custom_os.makedirs(Error_Path, exist_ok=True)
    custom_os.makedirs(custom_os.path.join(Error_Path, "Unclassifiable"), exist_ok=True)


def _unique_destination(dest_folder, filename):
    """
    Avoid silently overwriting a file already present in the destination
    folder (e.g. same file name reprocessed on a later run) by appending
    a timestamp suffix if a collision is detected.
    """
    dest_path = custom_os.path.join(dest_folder, filename)
    if not custom_os.path.exists(dest_path):
        return dest_path
    name, ext = custom_os.path.splitext(filename)
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    return custom_os.path.join(dest_folder, f"{name}__{stamp}{ext}")


def move_file(filepath, dest_folder, reason, movement_log, so_number="", status=""):
    """
    Move a single file to dest_folder and record the action in movement_log.
    Moves happen immediately (not batched) so a mid-run crash never causes
    a file to be silently reprocessed or lost — anything already moved out
    of Input_Path is done.
    """
    filename = custom_os.path.basename(filepath)
    try:
        dest_path = _unique_destination(dest_folder, filename)
        shutil.move(filepath, dest_path)
        movement_log.append({
            "File":       filename,
            "SO Number":  so_number,
            "Status":     status,
            "Reason":     reason,
            "Moved To":   dest_path,
        })
        print2log(f"[MOVE] '{filename}' (SO={so_number or 'N/A'}) -> {status} | "
                  f"Reason: {reason} | Destination: {dest_path}")
    except Exception as e:
        # If we can't even move the file, log it loudly — this needs
        # manual attention since the file may be left in Input_Path.
        movement_log.append({
            "File":       filename,
            "SO Number":  so_number,
            "Status":     "MOVE_FAILED",
            "Reason":     f"{reason} | Move error: {e}",
            "Moved To":   "",
        })
        print2log(f"[MOVE] '{filename}' (SO={so_number or 'N/A'}): FAILED TO MOVE to "
                  f"{dest_folder} - {e}. File may still be sitting in Input_Path - needs manual check.")


def move_to_output(filepath, reason, movement_log, so_number=""):
    move_file(filepath, Output_Path, reason, movement_log, so_number, status="PROCESSED_OK")


def move_to_error(filepath, reason, movement_log, so_number=""):
    move_file(filepath, Error_Path, reason, movement_log, so_number, status="ERROR")


def move_to_unclassifiable(filepath, reason, movement_log, so_number=""):
    dest = custom_os.path.join(Error_Path, "Unclassifiable")
    move_file(filepath, dest, reason, movement_log, so_number, status="UNCLASSIFIABLE")


# ─────────────────────────────────────────────────────────────────────────────
# HELPER FUNCTIONS
# ─────────────────────────────────────────────────────────────────────────────

def extract_so_candidate_from_filename(filename):
    """
    Return the first 7-12 digit run found in the filename, or None.
    This is authoritative for SAP files. For Indent files it is only a
    cross-check candidate — the CHECK LIST sheet inside the file wins.
    """
    basename = custom_os.path.basename(filename)
    match = SO_NUMBER_PATTERN.search(basename)
    if match:
        return match.group(1)
    return None


def extract_so_from_checklist(filepath):
    """
    Extract the SO number from the CHECK LIST sheet of a SICCA indent file.
    Looks for a row where the first cell contains 'SO NO' (case-insensitive).
    Returns the SO number as a string, or None if not found.
    """
    try:
        cl_df = pd.read_excel(filepath, sheet_name="CHECK LIST", header=None)
        for _, row in cl_df.iterrows():
            cell0 = str(row.iloc[0]).strip().upper()
            if "SO NO" in cell0 or "SO NUMBER" in cell0:
                val = str(row.iloc[1]).strip()
                numeric = re.sub(r'\D', '', val)
                if numeric:
                    return numeric
    except Exception:
        pass
    return None


def get_sheet_names(filepath):
    """Return the list of sheet names in an excel file, or None if unreadable."""
    try:
        xl = pd.ExcelFile(filepath)
        return xl.sheet_names
    except Exception:
        return None


def classify_file(filepath, movement_log):
    """
    Classify a file as SAP or INDENT by inspecting its actual sheet
    structure (much more robust than filenames, which change format
    over time).

    Returns one of:
        ("SAP",    so_number)
        ("INDENT", so_number)
        (None, None)   -> could not classify; caller moves to Unclassifiable

    SO number resolution:
      - SAP:    from filename (first 7-12 digit run). If none found -> unclassifiable.
      - INDENT: from the CHECK LIST sheet (authoritative). If the filename
                also carries a digit run and it disagrees, a warning is
                logged, but the sheet value is still used. If the sheet
                has no SO NO row at all, fall back to the filename digits
                (if any) as a last resort.
    """
    filename = custom_os.path.basename(filepath)
    print2log(f"[CLASSIFY] '{filename}': starting classification...")

    sheet_names = get_sheet_names(filepath)

    if sheet_names is None:
        print2log(f"[CLASSIFY] '{filename}': FAILED - workbook could not be opened "
                   f"(file may be corrupted, password-protected, or not a valid Excel file)")
        movement_log.append({
            "File": filename, "SO Number": "", "Status": "INFO",
            "Reason": "Workbook could not be opened / is corrupted",
            "Moved To": "",
        })
        return None, None

    print2log(f"[CLASSIFY] '{filename}': sheets found = {sheet_names}")

    sheet_names_upper = {s.strip().upper() for s in sheet_names}

    is_indent_by_sheets = INDENT_REQUIRED_SHEETS.issubset(sheet_names_upper)
    is_sap_by_sheets = SAP_REQUIRED_SHEET.upper() in sheet_names_upper

    print2log(f"[CLASSIFY] '{filename}': looks like SAP (has 'Sheet1')? {is_sap_by_sheets} | "
              f"looks like INDENT (has 'PODE' + 'CHECK LIST')? {is_indent_by_sheets}")

    if is_sap_by_sheets:
        # Confirm it really has the expected key columns before trusting it.
        try:
            df_head = pd.read_excel(filepath, sheet_name="Sheet1", nrows=1)
            has_cols = SAP_REQUIRED_COLUMNS.issubset(set(df_head.columns))
            print2log(f"[CLASSIFY] '{filename}': Sheet1 has required columns "
                      f"{sorted(SAP_REQUIRED_COLUMNS)}? {has_cols}")
            if has_cols:
                so_num = extract_so_candidate_from_filename(filename)
                if so_num:
                    print2log(f"[CLASSIFY] '{filename}': RESULT = SAP, SO number '{so_num}' "
                              f"extracted from filename")
                    return "SAP", so_num
                print2log(f"[CLASSIFY] '{filename}': FAILED - recognized as SAP structure but "
                          f"no 7-12 digit SO number found anywhere in the filename")
                movement_log.append({
                    "File": filename, "SO Number": "", "Status": "INFO",
                    "Reason": "Recognized as SAP file but no SO number found in filename",
                    "Moved To": "",
                })
                return None, None
        except Exception as e:
            print2log(f"[CLASSIFY] '{filename}': WARNING - error while reading Sheet1 columns "
                      f"({e}); falling through to INDENT check")

    if is_indent_by_sheets:
        so_from_sheet = extract_so_from_checklist(filepath)
        so_from_name = extract_so_candidate_from_filename(filename)
        print2log(f"[CLASSIFY] '{filename}': SO from CHECK LIST sheet = {so_from_sheet} | "
                  f"SO candidate from filename = {so_from_name}")

        if so_from_sheet:
            if so_from_name and so_from_name != so_from_sheet:
                print2log(f"[CLASSIFY] '{filename}': WARNING - filename SO ({so_from_name}) "
                          f"disagrees with CHECK LIST sheet SO ({so_from_sheet}); "
                          f"using sheet value as authoritative")
                movement_log.append({
                    "File": filename, "SO Number": so_from_sheet, "Status": "WARNING",
                    "Reason": (f"SO number in filename ({so_from_name}) does not match "
                               f"CHECK LIST sheet ({so_from_sheet}); sheet value used"),
                    "Moved To": "",
                })
            print2log(f"[CLASSIFY] '{filename}': RESULT = INDENT, SO number '{so_from_sheet}' "
                      f"taken from CHECK LIST sheet")
            return "INDENT", so_from_sheet

        if so_from_name:
            print2log(f"[CLASSIFY] '{filename}': WARNING - 'SO NO' row not found in CHECK LIST "
                      f"sheet; falling back to filename SO number '{so_from_name}'")
            movement_log.append({
                "File": filename, "SO Number": so_from_name, "Status": "WARNING",
                "Reason": "SO NO not found in CHECK LIST sheet; used filename number as fallback",
                "Moved To": "",
            })
            return "INDENT", so_from_name

        print2log(f"[CLASSIFY] '{filename}': FAILED - recognized as INDENT structure but no SO "
                  f"number found in CHECK LIST sheet or filename")
        return None, None

    # Fallback: filename keyword hint, in case sheet structure ever varies
    if "indent" in filename.lower():
        print2log(f"[CLASSIFY] '{filename}': sheet signature didn't match INDENT, but filename "
                  f"contains 'indent' - trying CHECK LIST sheet as a fallback")
        so_from_sheet = extract_so_from_checklist(filepath)
        if so_from_sheet:
            print2log(f"[CLASSIFY] '{filename}': RESULT = INDENT (via filename fallback), "
                      f"SO number '{so_from_sheet}'")
            return "INDENT", so_from_sheet

    print2log(f"[CLASSIFY] '{filename}': FAILED - file matches neither SAP nor INDENT "
              f"sheet structure, and no fallback succeeded")
    return None, None


def find_pode_header_row(filepath):
    """
    Scan the PODE sheet row-by-row to find the actual header row
    (the row that contains 'P.O.S.No' and 'LineNo').
    Returns the integer row index (0-based) to pass as `header=` to read_excel.
    """
    raw = pd.read_excel(filepath, sheet_name="PODE", header=None)
    for i, row in raw.iterrows():
        row_str = " ".join(str(v) for v in row if str(v) != "nan")
        if "P.O.S.No" in row_str and "LineNo" in row_str:
            return i
    return 8  # fallback


def normalize_value(val):
    """
    Convert a cell value to a clean, comparable string.
    - NaN / None / 'nan' / 'NaN' → empty string ''
    - Numeric floats that are really ints (5.0 → '5')
    - Strip whitespace
    """
    if val is None:
        return ""
    if isinstance(val, float):
        if pd.isna(val):
            return ""
        if val == int(val):
            return str(int(val))
        return str(val)
    s = str(val).strip()
    if s.lower() in ("nan", "none", ""):
        return ""
    return s


def size_mm_to_inch(mm_val):
    """
    Convert a numeric mm size to NPS inch string.
    Returns the inch string if found, else returns the original value stringified.
    """
    try:
        mm_int = int(float(mm_val))
        return MM_TO_INCH.get(mm_int, str(mm_val))
    except (ValueError, TypeError):
        return str(mm_val)


def tokenize(value):
    """
    Split a value into a set of uppercase tokens by splitting on
    commas, pipes, slashes, and whitespace.
    Used for set-based comparison of multi-token fields like PKG/GSK and Spls.
    """
    parts = re.split(r'[,|/\s]+', value.upper())
    return {p.strip() for p in parts if p.strip()}


def fuzzy_match(a, b):
    """
    Returns True if either string contains the other (case-insensitive).
    Used for simple single-value fields like ENDS, MOC, TRIM.
    """
    a_clean = a.strip().upper()
    b_clean = b.strip().upper()
    if not a_clean and not b_clean:
        return True
    if not a_clean or not b_clean:
        return False
    return a_clean in b_clean or b_clean in a_clean


def token_set_match(a, b):
    """
    Returns True if the overlapping tokens between both sets account for
    >= 50% of the smaller set's size.
    """
    tokens_a = tokenize(a)
    tokens_b = tokenize(b)
    if not tokens_a and not tokens_b:
        return True
    if not tokens_a or not tokens_b:
        return False
    overlap = tokens_a & tokens_b
    if not overlap:
        return False
    smaller_size = min(len(tokens_a), len(tokens_b))
    return (len(overlap) / smaller_size) >= 0.50


# Fields that use set-based token comparison
TOKEN_SET_FIELDS = {"PKG/GSK"}


def compare_values(indent_raw, sap_raw, field_name):
    """
    Compare indent (SICCA PODE) value vs SAP value for a given field.
    Returns (indent_display, sap_display, result_str)
    """
    indent_str = normalize_value(indent_raw)
    sap_str    = normalize_value(sap_raw)

    if field_name == "SIZE" and indent_str != "":
        try:
            float(indent_str)
            indent_str = size_mm_to_inch(indent_str)
        except ValueError:
            pass

    if indent_str == "" and sap_str == "":
        result = "MATCHED"
    elif indent_str == "" and sap_str != "":
        result = "MISSING IN INDENT"
    elif indent_str != "" and sap_str == "":
        result = "MISSING IN SAP"
    elif field_name in TOKEN_SET_FIELDS:
        result = "MATCHED" if token_set_match(indent_str, sap_str) else "MISMATCHED"
    elif fuzzy_match(indent_str, sap_str):
        result = "MATCHED"
    else:
        result = "MISMATCHED"

    return indent_str, sap_str, result


def concat_sap_values(row, sap_cols):
    """Concatenate multiple SAP column values for many-to-one mappings."""
    parts = [normalize_value(row.get(col, "")) for col in sap_cols]
    parts = [p for p in parts if p != ""]
    return " | ".join(parts)


# ─────────────────────────────────────────────────────────────────────────────
# CORE MATCHING & COMPARISON LOGIC
# ─────────────────────────────────────────────────────────────────────────────

def load_sap_df(filepath):
    """Load SAP excel and return a clean DataFrame. Raises on structural problems.

    CHANGED: join key is now SORDITM only. POSLNO is no longer required and
    is only normalized/kept around for display purposes if present.
    """
    df = pd.read_excel(filepath, sheet_name="Sheet1", dtype=str)
    if "SORDITM" not in df.columns:                                    # CHANGED
        raise ValueError("SAP file missing required column SORDITM")   # CHANGED
    df = df.dropna(subset=["SORDITM"], how="all")                      # CHANGED
    if df.empty:
        raise ValueError("SAP file has no usable data rows")
    if "POSLNO" in df.columns:                                         # CHANGED
        df["POSLNO"] = df["POSLNO"].apply(normalize_value)             # CHANGED
    df["SORDITM"] = df["SORDITM"].apply(normalize_value)
    return df


def load_indent_df(filepath):
    """Load SICCA PODE sheet and return a clean DataFrame. Raises on structural problems.

    CHANGED: join key is now LineNo only. P.O.S.No is no longer required and
    is only normalized/kept around for display purposes if present.
    """
    header_row = find_pode_header_row(filepath)
    df = pd.read_excel(filepath, sheet_name="PODE", header=header_row, dtype=str)
    if "LineNo" not in df.columns:                                     # CHANGED
        raise ValueError("Indent PODE sheet missing required column LineNo")  # CHANGED
    df = df.dropna(subset=["LineNo"], how="all")                       # CHANGED
    if df.empty:
        raise ValueError("Indent PODE sheet has no usable data rows")
    if "P.O.S.No" in df.columns:                                       # CHANGED
        df["P.O.S.No"] = df["P.O.S.No"].apply(normalize_value)         # CHANGED
    df["LineNo"] = df["LineNo"].apply(normalize_value)
    return df


def compare_pair(so_number, sap_df, indent_df):
    """
    For a matched SAP + SICCA pair, join on LineNo=SORDITM only
    (POS No / POSLNO is no longer part of the join key — it is still
    carried through and shown in the output for reference) and compare
    each mapped field. Returns a list of result dicts.
    """
    records = []

    sap_lookup = {}
    for _, row in sap_df.iterrows():
        key = row["SORDITM"]                                           # CHANGED (was tuple of POSLNO+SORDITM)
        sap_lookup[key] = row

    for _, indent_row in indent_df.iterrows():
        pos_no  = indent_row.get("P.O.S.No", "")                       # CHANGED (display only, not part of key)
        line_no = indent_row["LineNo"]
        key     = line_no                                              # CHANGED (was tuple of pos_no+line_no)

        sap_row = sap_lookup.get(key)

        # ── SPL1 composite check (TYPE + SIZE + BORE + CLASS + MOC vs SAP SPL1) ──
        size_mm_col_name = "SIZE  \nmm  "
        indent_type_val  = indent_row.get("TYPE", "")
        indent_size_val  = indent_row.get(size_mm_col_name, "")
        indent_bore_val  = indent_row.get("Bore", "")
        indent_class_val = indent_row.get("CLASS", "")
        indent_moc_val   = indent_row.get("MOC", "")
        indent_composite_display = (
            f"TYPE={indent_type_val} | "
            f"SIZE={indent_size_val} | "
            f"BORE={indent_bore_val} | "
            f"CLASS={indent_class_val} | "
            f"MOC={indent_moc_val}"
        )
        if sap_row is None:
            records.append({
                "SO Number":    so_number,
                "POS No":       pos_no,
                "Line No":      line_no,
                "Field":        "SPL1 Composite Check",
                "Indent Value": indent_composite_display,
                "SAP Value":    "",
                "Result":       "MISSING IN SAP",
            })
        else:
            sap_spl1_value = sap_row.get("SPL1", "")
            is_match, match_percent = spl1_composite_match(indent_row, sap_spl1_value)
            records.append({
                "SO Number":    so_number,
                "POS No":       pos_no,
                "Line No":      line_no,
                "Field":        "SPL1 Composite Check",
                "Indent Value": indent_composite_display,
                "SAP Value":    f"{normalize_value(sap_spl1_value)} [Match%={match_percent}]",
                "Result":       "MATCHED" if is_match else "MISMATCHED",
            })

        for indent_col, sap_cols in FIELD_MAPPING.items():
            display_field = INDENT_DISPLAY_NAME[indent_col]
            indent_raw = indent_row.get(indent_col, "")

            if sap_row is None:
                records.append({
                    "SO Number":    so_number,
                    "POS No":       pos_no,
                    "Line No":      line_no,
                    "Field":        display_field,
                    "Indent Value": normalize_value(indent_raw),
                    "SAP Value":    "",
                    "Result":       "MISSING IN SAP",
                })
                continue

            if len(sap_cols) == 1:
                sap_raw = sap_row.get(sap_cols[0], "")
            else:
                sap_raw = concat_sap_values(sap_row, sap_cols)

            indent_disp, sap_disp, result = compare_values(
                indent_raw, sap_raw, display_field
            )

            records.append({
                "SO Number":    so_number,
                "POS No":       pos_no,
                "Line No":      line_no,
                "Field":        display_field,
                "Indent Value": indent_disp,
                "SAP Value":    sap_disp,
                "Result":       result,
            })

    indent_keys = set(indent_df["LineNo"])                              # CHANGED (was zip of P.O.S.No + LineNo)
    for _, sap_row in sap_df.iterrows():
        key = sap_row["SORDITM"]                                        # CHANGED (was tuple of POSLNO+SORDITM)
        if key not in indent_keys:
            records.append({
                "SO Number":    so_number,
                "POS No":       sap_row.get("POSLNO", ""),               # CHANGED (display only)
                "Line No":      sap_row["SORDITM"],
                "Field":        "SPL1 Composite Check",
                "Indent Value": "",
                "SAP Value":    normalize_value(sap_row.get("SPL1", "")),
                "Result":       "MISSING IN INDENT",
            })
            for indent_col, sap_cols in FIELD_MAPPING.items():
                display_field = INDENT_DISPLAY_NAME[indent_col]
                if len(sap_cols) == 1:
                    sap_raw = sap_row.get(sap_cols[0], "")
                else:
                    sap_raw = concat_sap_values(sap_row, sap_cols)
                records.append({
                    "SO Number":    so_number,
                    "POS No":       sap_row.get("POSLNO", ""),           # CHANGED (display only)
                    "Line No":      sap_row["SORDITM"],
                    "Field":        display_field,
                    "Indent Value": "",
                    "SAP Value":    normalize_value(sap_raw),
                    "Result":       "MISSING IN INDENT",
                })

    return records


# ─────────────────────────────────────────────────────────────────────────────
# PAIR-LEVEL PROCESSING (with immediate move-on-resolution)
# ─────────────────────────────────────────────────────────────────────────────

def process_pair(so_num, sap_path, sicca_path, all_records, movement_log):
    """
    Attempt to load + compare one matched SAP/Indent pair.
    Moves files immediately once their fate is known:
      - Both load & compare OK          -> both to Output
      - One file fails to load          -> that file to Error,
                                            its partner to Unclassifiable
      - Both load OK but compare() throws
        (can't cleanly blame one side)  -> both to Unclassifiable
    """
    sap_name = custom_os.path.basename(sap_path)
    sicca_name = custom_os.path.basename(sicca_path)

    print2log(f"[PAIR SO {so_num}] Matched pair found: SAP='{sap_name}' + INDENT='{sicca_name}'. "
              f"Attempting to load SAP file...")
    try:
        sap_df = load_sap_df(sap_path)
        print2log(f"[PAIR SO {so_num}] SAP file '{sap_name}' loaded OK - {len(sap_df)} data rows")
    except Exception as e:
        print2log(f"[PAIR SO {so_num}] FAILED loading SAP file '{sap_name}': {e}. "
                  f"-> SAP file goes to Error, INDENT partner goes to Unclassifiable")
        move_to_error(sap_path, f"Failed to load SAP data (SO {so_num}): {e}",
                       movement_log, so_num)
        move_to_unclassifiable(sicca_path, f"Paired SAP file failed to load (SO {so_num}): {e}",
                                 movement_log, so_num)
        return

    print2log(f"[PAIR SO {so_num}] Attempting to load Indent (PODE) file '{sicca_name}'...")
    try:
        indent_df = load_indent_df(sicca_path)
        print2log(f"[PAIR SO {so_num}] Indent file '{sicca_name}' loaded OK - {len(indent_df)} data rows")
    except Exception as e:
        print2log(f"[PAIR SO {so_num}] FAILED loading Indent file '{sicca_name}': {e}. "
                  f"-> Indent file goes to Error, SAP partner goes to Unclassifiable")
        move_to_error(sicca_path, f"Failed to load Indent data (SO {so_num}): {e}",
                       movement_log, so_num)
        move_to_unclassifiable(sap_path, f"Paired Indent file failed to load (SO {so_num}): {e}",
                                 movement_log, so_num)
        return

    print2log(f"[PAIR SO {so_num}] Both files loaded - running field-by-field comparison...")
    try:
        records = compare_pair(so_num, sap_df, indent_df)
    except Exception as e:
        print2log(f"[PAIR SO {so_num}] FAILED during comparison: {e}. Cause can't be cleanly "
                  f"attributed to one file -> BOTH files go to Unclassifiable for manual review")
        reason = f"Comparison step failed (SO {so_num}), cause unclear between files: {e}"
        move_to_unclassifiable(sap_path, reason, movement_log, so_num)
        move_to_unclassifiable(sicca_path, reason, movement_log, so_num)
        return

    all_records.extend(records)
    print2log(f"[PAIR SO {so_num}] Comparison SUCCESSFUL - {len(records)} comparison rows "
              f"generated. Moving both files to Output.")
    move_to_output(sap_path, f"Processed successfully (SO {so_num})", movement_log, so_num)
    move_to_output(sicca_path, f"Processed successfully (SO {so_num})", movement_log, so_num)
    print2log(f"[PAIR SO {so_num}] Done - {len(records)} comparison rows generated, "
              f"files moved to Output.")


# ─────────────────────────────────────────────────────────────────────────────
# MAIN PIPELINE
# ─────────────────────────────────────────────────────────────────────────────

def run(Input_Path, Output_Path, Error_Path):
    """
    Main entry point called by Rubiscape.
    Scans Input_Path for Excel files, classifies + pairs SAP <-> SICCA files
    by SO number, compares matched pairs, and moves every input file to
    Output_Path or Error_Path (or Error_Path/Unclassifiable) as it is
    resolved. Input_Path is empty once the run completes.
    """
    print2log(f"{'='*55}")
    print2log("  PIPELINE RUN STARTED")
    print2log(f"{'='*55}")
    print2log(f"Input_Path  = {Input_Path}")
    print2log(f"Output_Path = {Output_Path}")
    print2log(f"Error_Path  = {Error_Path}")

    ensure_folders()
    print2log("Output / Error / Unclassifiable folders verified/created.")

    movement_log = []
    all_records  = []

    sap_files   = {}  # so_number -> list of filepaths
    sicca_files = {}  # so_number -> list of filepaths

    # ── 1. Classify every file in Input_Path ─────────────────────────────
    all_input_files = [f for f in custom_os.listdir(Input_Path)
                        if f.lower().endswith((".xlsx", ".xls"))]
    print2log(f"Found {len(all_input_files)} Excel file(s) in Input_Path to classify.")

    for fname in all_input_files:
        fpath = custom_os.path.join(Input_Path, fname)

        file_type, so_num = classify_file(fpath, movement_log)

        if file_type == "SAP":
            sap_files.setdefault(so_num, []).append(fpath)
            print2log(f"[SCAN] '{fname}' added to SAP group for SO {so_num}")
        elif file_type == "INDENT":
            sicca_files.setdefault(so_num, []).append(fpath)
            print2log(f"[SCAN] '{fname}' added to INDENT group for SO {so_num}")
        else:
            move_to_unclassifiable(
                fpath,
                "Could not classify file as SAP or Indent, or no SO number could be determined",
                movement_log,
            )

    print2log(f"Classification complete. SAP SO groups: {len(sap_files)} | "
              f"INDENT SO groups: {len(sicca_files)}")

    # ── 2. Resolve each SO number: duplicates / orphans / matched pairs ──
    all_so_numbers = set(sap_files.keys()) | set(sicca_files.keys())
    print2log(f"{'='*55}")
    print2log(f"  RESOLVING {len(all_so_numbers)} DISTINCT SO NUMBER(S)")
    print2log(f"{'='*55}")

    for so_num in sorted(all_so_numbers):
        sap_list   = sap_files.get(so_num, [])
        sicca_list = sicca_files.get(so_num, [])
        print2log(f"[RESOLVE SO {so_num}] SAP file(s): {len(sap_list)} | "
                  f"INDENT file(s): {len(sicca_list)}")

        if len(sap_list) > 1 or len(sicca_list) > 1:
            # Duplicate files mapping to the same SO — can't safely pick one.
            # ASSUMPTION (flagged): all files for this SO go to Unclassifiable
            # rather than guessing which duplicate is authoritative.
            print2log(f"[RESOLVE SO {so_num}] DUPLICATE CONFLICT - more than one file maps to "
                      f"this SO on one or both sides. Routing all {len(sap_list) + len(sicca_list)} "
                      f"file(s) to Unclassifiable for manual review rather than guessing which is correct.")
            for f in sap_list + sicca_list:
                move_to_unclassifiable(
                    f, f"Duplicate file(s) detected for SO {so_num}; needs manual review",
                    movement_log, so_num,
                )
            continue

        if len(sap_list) == 1 and len(sicca_list) == 1:
            print2log(f"[RESOLVE SO {so_num}] MATCHED PAIR found - proceeding to load & compare.")
            process_pair(so_num, sap_list[0], sicca_list[0], all_records, movement_log)
        elif len(sap_list) == 1 and len(sicca_list) == 0:
            print2log(f"[RESOLVE SO {so_num}] ORPHAN - SAP file present but no matching INDENT "
                      f"file found for this SO -> Unclassifiable")
            move_to_unclassifiable(
                sap_list[0], f"No matching Indent file found for SO {so_num}",
                movement_log, so_num,
            )
        elif len(sap_list) == 0 and len(sicca_list) == 1:
            print2log(f"[RESOLVE SO {so_num}] ORPHAN - INDENT file present but no matching SAP "
                      f"file found for this SO -> Unclassifiable")
            move_to_unclassifiable(
                sicca_list[0], f"No matching SAP file found for SO {so_num}",
                movement_log, so_num,
            )

    # ── 3. Build final comparison DataFrame ───────────────────────────────
    result_df = pd.DataFrame(all_records, columns=[
        "SO Number", "POS No", "Line No", "Field",
        "Indent Value", "SAP Value", "Result"
    ])
    if not result_df.empty:
        result_df = result_df.sort_values(
            by=["SO Number", "POS No", "Line No", "Field"]
        ).reset_index(drop=True)

    # ── 4. Summary stats ───────────────────────────────────────────────────
    total       = len(result_df)
    matched     = (result_df["Result"] == "MATCHED").sum() if total else 0
    mismatched  = (result_df["Result"] == "MISMATCHED").sum() if total else 0
    miss_indent = (result_df["Result"] == "MISSING IN INDENT").sum() if total else 0
    miss_sap    = (result_df["Result"] == "MISSING IN SAP").sum() if total else 0

    print2log(f"{'='*55}")
    print2log("  COMPARISON SUMMARY")
    print2log(f"{'='*55}")
    print2log(f"  Total comparisons  : {total}")
    print2log(f"  MATCHED            : {matched}")
    print2log(f"  MISMATCHED         : {mismatched}")
    print2log(f"  MISSING IN INDENT  : {miss_indent}")
    print2log(f"  MISSING IN SAP     : {miss_sap}")
    print2log(f"{'='*55}")

    # ── 5. Write a movement/audit log so every input file's fate is traceable ──
    if movement_log:
        status_counts = pd.DataFrame(movement_log)["Status"].value_counts().to_dict()
        print2log(f"File movement summary this run: {status_counts}")

        log_df = pd.DataFrame(movement_log)
        stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        log_path = custom_os.path.join(Output_Path, f"_Processing_Log_{stamp}.xlsx")
        try:
            log_df.to_excel(log_path, index=False)
            print2log(f"Processing log written to: {log_path}")
        except Exception as e:
            print2log(f"WARNING: could not write processing log: {e}")
    else:
        print2log("No file movements were recorded this run (Input_Path may have been empty).")

    remaining = [f for f in custom_os.listdir(Input_Path)
                 if f.lower().endswith((".xlsx", ".xls"))]
    if remaining:
        print2log(f"WARNING: {len(remaining)} file(s) still left in Input_Path: {remaining} "
                  f"- these were not moved anywhere and need manual investigation.")
    else:
        print2log("Input_Path is empty — all files processed and moved.")

    print2log(f"{'='*55}")
    print2log("  PIPELINE RUN FINISHED")
    print2log(f"{'='*55}")

    return result_df


# ─────────────────────────────────────────────────────────────────────────────
# RUBISCAPE OUTPUT VARIABLE
# ─────────────────────────────────────────────────────────────────────────────
output = run(Input_Path, Output_Path, Error_Path)
return pd.DataFrame(output)