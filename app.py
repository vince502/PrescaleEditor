from __future__ import annotations

import csv
import os
import threading
from typing import List

from flask import Flask, jsonify, render_template, request, send_file
import xml.etree.ElementTree as ET
import json
import shutil
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor


app = Flask(__name__)


BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CSV_PATH = os.path.join(BASE_DIR, "HLT08Jul4PM.csv")
CSV_PATH = os.getenv("CSV_PATH", DEFAULT_CSV_PATH)
DEFAULT_L1_XML_PATH = os.path.join(BASE_DIR, "L1PSTable.xml")
L1_XML_PATH = os.getenv("L1_XML_PATH", DEFAULT_L1_XML_PATH)

_csv_write_lock = threading.Lock()
_xml_write_lock = threading.Lock()
_executor = ThreadPoolExecutor(max_workers=2)
FILLING_SCHEMES_DIR = os.path.join(BASE_DIR, "filling_schemes")
L1_CONFIGS_DIR = os.path.join(BASE_DIR, "l1_configs")
VERSIONS_DIR = os.path.join(BASE_DIR, "versions")
COLUMNS_FILE = os.path.join(BASE_DIR, "columns.json")


def read_csv_rows(csv_path: str) -> List[List[str]]:
    with open(csv_path, mode="r", newline="") as csv_file:
        reader = csv.reader(csv_file)
        return [row for row in reader]


def write_csv_rows(csv_path: str, rows: List[List[str]]) -> None:
    with _csv_write_lock:
        with open(csv_path, mode="w", newline="") as csv_file:
            writer = csv.writer(csv_file)
            writer.writerows(rows)


@app.get("/")
def index():
    rows = read_csv_rows(CSV_PATH)
    if not rows:
        header: List[str] = []
        data: List[List[str]] = []
    else:
        header = rows[0]
        data = rows[1:]
    return render_template("index.html", header=header, data=data)


@app.get("/data")
def get_data():
    rows = read_csv_rows(CSV_PATH)
    if not rows:
        return jsonify({"header": [], "data": []})
    return jsonify({"header": rows[0], "data": rows[1:]})


@app.get("/data/hlt")
def get_data_hlt():
    return get_data()


def _localname(tag: str) -> str:
    return tag.split('}')[-1] if '}' in tag else tag


def _find_l1_algs(root: ET.Element) -> List[ET.Element]:
    candidate_tags = {"algorithm", "algo", "trigger", "item"}
    algs: List[ET.Element] = []
    for elem in root.iter():
        tag = _localname(elem.tag).lower()
        if tag in candidate_tags:
            algs.append(elem)
    return algs


def _find_l1_table(root: ET.Element) -> ET.Element | None:
    for elem in root.iter():
        if _localname(elem.tag).lower() == "param" and (elem.get("id") or "").lower() == "prescales":
            return elem
    return None


def _extract_prescales_from_alg(alg: ET.Element) -> List[str]:
    children = list(alg)

    def tag_of(e: ET.Element) -> str:
        return _localname(e.tag).lower()

    pres_like = [e for e in children if any(k in tag_of(e) for k in ("prescale", "ps", "scale"))]

    def _sort_key(e: ET.Element):
        try:
            return int(e.get("index")) if e.get("index") is not None else 0
        except Exception:
            return 0

    if any(e.get("index") is not None for e in pres_like):
        pres_like = sorted(pres_like, key=_sort_key)

    import re
    num_re = re.compile(r"^\d+(?:\.\d{1,3})?$")

    src = pres_like if pres_like else children
    values: List[str] = []
    for e in src:
        v = (e.text or e.get("value") or "").strip()
        if v and num_re.match(v):
            values.append(v)

    if values:
        return values

    # Fallback: show any non-empty child text/values (display only)
    fallback_values: List[str] = []
    for e in src:
        v = (e.text or e.get("value") or "").strip()
        if v:
            fallback_values.append(v)
    if fallback_values:
        return fallback_values

    # Fallback: attributes like ps0, prescale1
    pairs = []
    for k, v in alg.attrib.items():
        m = re.match(r"(?:ps|prescale|value)(\d+)$", k.lower())
        if m:
            try:
                idx = int(m.group(1))
            except Exception:
                idx = 0
            pairs.append((idx, str(v).strip()))
    if pairs:
        pairs.sort(key=lambda x: x[0])
        return [p[1] for p in pairs]

    # Last resort: numeric descendant values
    for e in alg.iter():
        v = (e.text or e.get("value") or "").strip()
        if v and num_re.match(v):
            values.append(v)
    return values


def _parse_l1_table():
    if not os.path.exists(L1_XML_PATH):
        return {"header": [], "data": [], "error": f"L1 XML not found at {L1_XML_PATH}"}

    tree = ET.parse(L1_XML_PATH)
    root = tree.getroot()

    # Prefer table-based format if available
    table_param = _find_l1_table(root)
    if table_param is not None:
        columns = []
        rows_out: List[List[str]] = []
        # columns text is comma-separated, first entry is name/index label
        cols_node = table_param.find("columns")
        if cols_node is not None and (cols_node.text or "").strip():
            columns = [c.strip() for c in cols_node.text.split(",")]
        rows_node = table_param.find("rows")
        if rows_node is not None:
            for row_node in rows_node.findall("row"):
                line = (row_node.text or "").strip()
                if not line:
                    continue
                parts = [p.strip() for p in line.split(",")]
                rows_out.append(parts)
        # Build header/data
        if rows_out:
            # Normalize rows to same length
            max_len = max(len(r) for r in rows_out)
            for r in rows_out:
                if len(r) < max_len:
                    r.extend([""] * (max_len - len(r)))
            # Header
            if columns:
                prescale_names = [c.split(":", 1)[-1].strip() if ":" in c else c for c in columns[1:]]
            else:
                prescale_names = [f"Col{i}" for i in range(max_len - 1)]
            header = ["Bit", "Algorithm"] + prescale_names
            # Insert Bit as first column computed from row index
            data_rows = []
            for idx, r in enumerate(rows_out):
                # r[0] is algorithm, r[1:] are prescales
                data_rows.append([str(idx), r[0]] + r[1:])
            return {"header": header, "data": data_rows}

    # Fallback: algorithm-like elements
    algs = _find_l1_algs(root)
    if not algs:
        return {"header": [], "data": [], "error": "No algorithm-like elements found in L1 XML"}

    rows: List[List[str]] = []
    max_cols = 0

    for alg in algs:
        name = alg.get("name") or alg.get("label") or alg.get("id") or _localname(alg.tag)
        values = _extract_prescales_from_alg(alg)
        max_cols = max(max_cols, len(values))
        rows.append([name] + values)

    for i in range(len(rows)):
        deficit = 1 + max_cols - len(rows[i])
        if deficit > 0:
            rows[i].extend([""] * deficit)

    header = ["Algorithm"] + [f"Col{i}" for i in range(max_cols)]
    return {"header": header, "data": rows}


@app.get("/data/l1")
def get_data_l1():
    table = _parse_l1_table()
    return jsonify({"header": table.get("header", []), "data": table.get("data", []), "error": table.get("error")})


@app.get("/l1/header")
def l1_header():
    table = _parse_l1_table()
    return jsonify({"header": table.get("header", []), "error": table.get("error")})


@app.post("/update")
def update_cell():
    payload = request.get_json(silent=True) or {}
    try:
        row_index = int(payload.get("rowIndex"))
        col_index = int(payload.get("colIndex"))
        value = payload.get("value", "")
    except Exception:
        return jsonify({"ok": False, "error": "Invalid payload"}), 400

    # Read current CSV
    rows = read_csv_rows(CSV_PATH)
    if not rows:
        return jsonify({"ok": False, "error": "CSV is empty"}), 400

    # Data rows are after header
    real_row_index = row_index + 1

    if real_row_index < 1 or real_row_index >= len(rows):
        return jsonify({"ok": False, "error": "Row index out of range"}), 400
    if col_index < 0:
        return jsonify({"ok": False, "error": "Column index out of range"}), 400

    # Ensure the row has enough columns, pad if needed
    row = rows[real_row_index]
    if col_index >= len(row):
        row.extend([""] * (col_index - len(row) + 1))

    # Update value (store exactly what the user entered)
    # HLT validation: integer only, non-empty
    value_str = str(value).strip()
    if value_str == "" or not value_str.isdigit():
        return jsonify({"ok": False, "error": "HLT prescale must be a non-empty integer"}), 400
    row[col_index] = value_str
    rows[real_row_index] = row

    # Persist
    write_csv_rows(CSV_PATH, rows)

    return jsonify({"ok": True})


@app.post("/update/hlt")
def update_cell_hlt():
    return update_cell()


def _update_l1_cell(row_index: int, col_index: int, value: str):
    if col_index == 0:
        return False, "First column is read-only"
    value_str = str(value).strip()
    # L1 validation: numeric with up to 3 decimals
    import re
    if not re.fullmatch(r"\d+(?:\.\d{1,3})?", value_str):
        return False, "L1 prescale must be a non-empty number with up to 3 decimals"

    if not os.path.exists(L1_XML_PATH):
        return False, f"L1 XML not found at {L1_XML_PATH}"

    tree = ET.parse(L1_XML_PATH)
    root = tree.getroot()
    algs = _find_l1_algs(root)
    if row_index < 0 or row_index >= len(algs):
        return False, "Row index out of range"

    alg = algs[row_index]
    children = list(alg)

    def tag_of(e: ET.Element) -> str:
        return _localname(e.tag).lower()

    pres_like = [e for e in children if any(k in tag_of(e) for k in ("prescale", "ps", "scale"))]

    def _sort_key(e: ET.Element):
        try:
            return int(e.get("index")) if e.get("index") is not None else 0
        except Exception:
            return 0

    if any(e.get("index") is not None for e in pres_like):
        pres_like = sorted(pres_like, key=_sort_key)

    target_set = None
    if pres_like:
        target_set = pres_like
    else:
        # Fallback: any children with numeric-ish text/value
        target_set = [e for e in children if (e.text or e.get("value") or "").strip()]

    if not target_set:
        # Fallback: attributes psN/prescaleN
        import re
        attrs = alg.attrib
        keys = []
        for k in attrs.keys():
            m = re.match(r"(?:ps|prescale|value)(\d+)$", k.lower())
            if m:
                try:
                    idx = int(m.group(1))
                except Exception:
                    idx = 0
                keys.append((idx, k))
        if not keys:
            return False, "No prescale entries found to update"
        keys.sort(key=lambda x: x[0])
        p_idx = col_index - 1
        if p_idx < 0 or p_idx >= len(keys):
            return False, "Column index out of range"
        k = keys[p_idx][1]
        alg.set(k, value_str)
    else:
        p_idx = col_index - 1
        if p_idx < 0 or p_idx >= len(target_set):
            return False, "Column index out of range"
        target_elem = target_set[p_idx]
        target_elem.text = value_str

    with _xml_write_lock:
        tree.write(L1_XML_PATH, encoding="utf-8", xml_declaration=True)
    return True, None


@app.post("/update/l1")
def update_cell_l1():
    payload = request.get_json(silent=True) or {}
    try:
        row_index = int(payload.get("rowIndex"))
        col_index = int(payload.get("colIndex"))
        value = payload.get("value", "")
    except Exception:
        return jsonify({"ok": False, "error": "Invalid payload"}), 400

    ok, err = _update_l1_cell(row_index, col_index, value)
    if not ok:
        return jsonify({"ok": False, "error": err}), 400
    return jsonify({"ok": True})


@app.get("/healthz")
def healthz():
    try:
        csv_exists = os.path.exists(CSV_PATH)
        l1_exists = os.path.exists(L1_XML_PATH)
        return jsonify({
            "ok": True,
            "csv_path": CSV_PATH,
            "csv_exists": csv_exists,
            "l1_xml_path": L1_XML_PATH,
            "l1_xml_exists": l1_exists,
            "filling_schemes_dir": FILLING_SCHEMES_DIR,
            "filling_schemes_dir_exists": os.path.isdir(FILLING_SCHEMES_DIR),
            "l1_configs_dir": L1_CONFIGS_DIR,
            "l1_configs_dir_exists": os.path.isdir(L1_CONFIGS_DIR),
            "versions_dir": VERSIONS_DIR,
            "versions_dir_exists": os.path.isdir(VERSIONS_DIR),
        })
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@app.get("/download")
def download_csv():
    filename = os.path.basename(CSV_PATH)
    return send_file(CSV_PATH, as_attachment=True, download_name=filename)


@app.get("/download/hlt")
def download_hlt():
    return download_csv()


@app.get("/download/l1")
def download_l1():
    if not os.path.exists(L1_XML_PATH):
        return jsonify({"ok": False, "error": f"L1 XML not found at {L1_XML_PATH}"}), 404
    filename = os.path.basename(L1_XML_PATH)
    return send_file(L1_XML_PATH, as_attachment=True, download_name=filename)


@app.get("/download/columns")
def download_columns():
    cols = _read_canonical_columns()
    if not os.path.isfile(COLUMNS_FILE):
        _write_canonical_columns(cols)
    filename = os.path.basename(COLUMNS_FILE)
    return send_file(COLUMNS_FILE, as_attachment=True, download_name=filename)


# Filling scheme utilities
def list_filling_schemes():
    if not os.path.isdir(FILLING_SCHEMES_DIR):
        os.makedirs(FILLING_SCHEMES_DIR, exist_ok=True)
    out = []
    # from schemes dir
    for name in os.listdir(FILLING_SCHEMES_DIR):
        if name.endswith(".json"):
            out.append(name)
    # also allow top-level JSON filling schemes
    for name in os.listdir(BASE_DIR):
        if name.endswith(".json") and name not in out:
            out.append(name)
    return sorted(out)


def load_filling_scheme(filename: str):
    # Permit names from schemes dir or project root, and absolute paths
    candidates = []
    if os.path.isabs(filename) and os.path.isfile(filename):
        candidates.append(filename)
    candidates.append(os.path.join(FILLING_SCHEMES_DIR, filename))
    candidates.append(os.path.join(FILLING_SCHEMES_DIR, filename if filename.endswith('.json') else filename + '.json'))
    candidates.append(os.path.join(BASE_DIR, filename))
    candidates.append(os.path.join(BASE_DIR, filename if filename.endswith('.json') else filename + '.json'))
    for path in candidates:
        if os.path.isfile(path):
            with open(path, "r") as f:
                return json.load(f)
    raise FileNotFoundError(filename)


def _slots_from_beam_entries(entries: list, ring_size: int) -> set:
    occ = set()
    for entry in entries or []:
        base = int(entry.get('lhcbunch', 0))
        batches = entry.get('batches', [])
        for b in batches:
            inj = int(b.get('injBunch', 0))
            arr = b.get('bunchArray', [])
            for k, val in enumerate(arr):
                try:
                    v = int(val)
                except Exception:
                    v = 0
                if v == 1:
                    slot = (base + inj + k) % ring_size
                    occ.add(slot)
    return occ


def compute_bunch_metrics(scheme: dict):
    # Support two formats:
    # 1) { colliding_bunch_slots: [..], ring_size }
    # 2) LHC editor schema with beam1/beam2 and batches/bunchArray
    ring_size = int(scheme.get("ring_size", 3564))
    if 'beam1' in scheme and 'beam2' in scheme:
        occ1 = _slots_from_beam_entries(scheme.get('beam1'), ring_size)
        occ2 = _slots_from_beam_entries(scheme.get('beam2'), ring_size)
        colliding = sorted(list(occ1.intersection(occ2)))
    else:
        colliding = list(scheme.get("colliding_bunch_slots", []))
    colliding_set = set(colliding)

    # Simple metrics on colliding bunches
    isolated = 0
    trains = 0
    in_train = False
    train_len = 0
    for i in range(ring_size):
        if i in colliding_set:
            left = (i - 1) % ring_size in colliding_set
            right = (i + 1) % ring_size in colliding_set
            if not left and not right:
                isolated += 1
            if left or right:
                train_len += 1
                in_train = True
            else:
                if in_train and train_len >= 2:
                    trains += 1
                in_train = False
                train_len = 0
        else:
            if in_train and train_len >= 2:
                trains += 1
            in_train = False
            train_len = 0
    if in_train and train_len >= 2:
        trains += 1
    return {"num_colliding": len(colliding_set), "num_isolated": isolated, "num_trains": trains}


@app.get("/schemes")
def api_list_schemes():
    return jsonify({"files": list_filling_schemes()})


@app.get("/schemes/<name>")
def api_get_scheme(name: str):
    try:
        data = load_filling_scheme(name)
        metrics = compute_bunch_metrics(data)
        return jsonify({"ok": True, "scheme": data, "metrics": metrics})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400


def compute_zero_bias_prescales(target_rate_hz: float, metrics: dict) -> dict:
    # Placeholder: distribute rate equally across isolated and trains for demo
    isolated = max(1, metrics.get("num_isolated", 1))
    trains = max(1, metrics.get("num_trains", 1))
    per_isolated = target_rate_hz / (isolated + trains)
    per_train = target_rate_hz / (isolated + trains)
    # Return prescale suggestions (not applied): fractions to be translated to prescales externally
    return {"isolated_target_hz": per_isolated, "train_target_hz": per_train}


@app.post("/l1/preview")
def l1_preview():
    payload = request.get_json(silent=True) or {}
    scheme_name = payload.get("scheme")
    target_rate = float(payload.get("targetRateHz", 0))
    if not scheme_name:
        return jsonify({"ok": False, "error": "Missing scheme"}), 400
    try:
        scheme = load_filling_scheme(scheme_name)
        metrics = compute_bunch_metrics(scheme)
        suggestion = compute_zero_bias_prescales(target_rate, metrics)
        return jsonify({"ok": True, "metrics": metrics, "suggestion": suggestion})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400


def _apply_l1_prescales_job(args: dict):
    # Placeholder job: in real logic, compute and then write XML
    import time
    time.sleep(1)
    return {"applied": True}


@app.post("/l1/apply")
def l1_apply():
    payload = request.get_json(silent=True) or {}
    future = _executor.submit(_apply_l1_prescales_job, payload)
    return jsonify({"ok": True, "job": id(future)})


# L1 table read/write helpers
def _read_l1_table_rows(tree: ET.ElementTree) -> list:
    root = tree.getroot()
    table_param = _find_l1_table(root)
    if table_param is None:
        return []
    rows_node = table_param.find("rows")
    if rows_node is None:
        return []
    rows_out = []
    for row_node in rows_node.findall("row"):
        line = (row_node.text or "").strip()
        if not line:
            continue
        parts = [p.strip() for p in line.split(",")]
        rows_out.append(parts)
    return rows_out


def _write_l1_table_rows(tree: ET.ElementTree, rows: list) -> None:
    root = tree.getroot()
    table_param = _find_l1_table(root)
    if table_param is None:
        raise ValueError("L1 table param not found")
    rows_node = table_param.find("rows")
    if rows_node is None:
        raise ValueError("L1 table rows not found")
    # Overwrite all <row> with joined text, using comma+space
    # Clear existing
    for child in list(rows_node):
        rows_node.remove(child)
    for r in rows:
        row_el = ET.SubElement(rows_node, "row")
        row_el.text = ", ".join([str(x) for x in r])


@app.get("/l1/algorithms")
def l1_algorithms():
    tree = ET.parse(L1_XML_PATH)
    rows = _read_l1_table_rows(tree)
    algos = [r[0] for r in rows if r]
    return jsonify({"algorithms": algos})


def _compute_zb_prescale_value(target_rate_hz: float) -> float:
    # Simple demo: prescale ~ orbit frequency / target rate, clamp and 3 decimals
    if target_rate_hz <= 0:
        return 0.0
    orbit_hz = 11245.0
    val = orbit_hz / target_rate_hz
    return float(f"{max(0.001, val):.3f}")


def _get_l1_prescale_names(tree: ET.ElementTree) -> List[str]:
    root = tree.getroot()
    table_param = _find_l1_table(root)
    if table_param is None:
        return []
    cols = table_param.find("columns")
    if cols is None or not (cols.text or "").strip():
        return []
    raw = [c.strip() for c in cols.text.split(",")]
    # first entry is algo/prescale-index, rest are prescale columns possibly with index prefixes like '0:Emergency'
    names: List[str] = []
    for entry in raw[1:]:
        parts = entry.split(":", 1)
        names.append(parts[-1].strip())
    return names


def _resolve_l1_column_index(tree: ET.ElementTree, payload: dict) -> int | None:
    # Return row column index for XML rows where rows are [Algorithm, PS1, PS2, ...]
    # Prefer by name; else support zero-based ordinal; finally accept legacy 1-based index.
    prescale_names = _get_l1_prescale_names(tree)
    col_name = payload.get("columnName")
    if isinstance(col_name, str) and col_name.strip():
        try:
            ordinal = prescale_names.index(col_name.strip())
            return 1 + ordinal
        except ValueError:
            return None
    if payload.get("columnOrdinal") is not None:
        try:
            ordinal = int(payload.get("columnOrdinal"))
            return 1 + ordinal
        except Exception:
            return None
    if payload.get("columnIndex") is not None:
        try:
            legacy = int(payload.get("columnIndex"))
            return legacy
        except Exception:
            return None
    return None


@app.post("/l1/assign-zb")
def l1_assign_zb():
    payload = request.get_json(silent=True) or {}
    alg_name = (payload.get("algorithm") or "").strip()
    try:
        # resolve by name/ordinal/index
        col_index = None
    except Exception:
        col_index = None
    try:
        target_rate = float(payload.get("targetRateHz", 0))
    except Exception:
        return jsonify({"ok": False, "error": "Invalid targetRateHz"}), 400
    if not alg_name:
        return jsonify({"ok": False, "error": "Missing algorithm"}), 400
    if not os.path.exists(L1_XML_PATH):
        return jsonify({"ok": False, "error": f"L1 XML not found at {L1_XML_PATH}"}), 404

    tree = ET.parse(L1_XML_PATH)
    # compute column index
    resolved = _resolve_l1_column_index(tree, payload)
    if resolved is None or resolved < 1:
        return jsonify({"ok": False, "error": "Invalid or unknown column selection"}), 400
    col_index = resolved
    rows = _read_l1_table_rows(tree)
    if not rows:
        return jsonify({"ok": False, "error": "L1 table not found in XML"}), 400
    # Find row by alg name
    row_idx = next((i for i, r in enumerate(rows) if r and r[0] == alg_name), -1)
    if row_idx < 0:
        return jsonify({"ok": False, "error": "Algorithm not found"}), 404
    if col_index <= 0:
        return jsonify({"ok": False, "error": "Column index must be >= 1 (first column is Algorithm)"}), 400
    if col_index >= len(rows[row_idx]):
        # pad row if needed
        rows[row_idx].extend([""] * (col_index - len(rows[row_idx]) + 1))

    value = _compute_zb_prescale_value(target_rate)
    # Validate up to 3 decimals
    import re
    if not re.fullmatch(r"\d+(?:\.\d{1,3})?", f"{value}"):
        return jsonify({"ok": False, "error": "Computed value invalid"}), 400
    rows[row_idx][col_index] = f"{value}"

    with _xml_write_lock:
        _write_l1_table_rows(tree, rows)
        tree.write(L1_XML_PATH, encoding="utf-8", xml_declaration=True)

    return jsonify({"ok": True, "algorithm": alg_name, "columnIndex": col_index, "value": value})


def _is_prime(n: int) -> bool:
    if n < 2:
        return False
    if n % 2 == 0:
        return n == 2
    i = 3
    while i * i <= n:
        if n % i == 0:
            return False
        i += 2
    return True


def _next_prime_not_dividing(start: float, forbidden: list[int]) -> int:
    n = max(2, int(start))
    if n % 2 == 0:
        n += 1
    while True:
        if _is_prime(n) and all((f == 0) or (n == 0) or (f % n != 0) for f in forbidden):
            return n
        n += 2


@app.post("/l1/assign-zb-prime")
def l1_assign_zb_prime():
    payload = request.get_json(silent=True) or {}
    alg_name = (payload.get("algorithm") or "").strip()
    # column index resolved later with xml tree
    try:
        target_rate = float(payload.get("targetRateHz", 0))
    except Exception:
        return jsonify({"ok": False, "error": "Invalid targetRateHz"}), 400
    scheme_name = payload.get("scheme")
    nr_bunches_override = payload.get("nrBunches")
    nr_trains_override = payload.get("nrTrains")
    if not alg_name:
        return jsonify({"ok": False, "error": "Missing algorithm"}), 400
    if not os.path.exists(L1_XML_PATH):
        return jsonify({"ok": False, "error": f"L1 XML not found at {L1_XML_PATH}"}), 404

    # Compute bunch/train counts from scheme
    if nr_bunches_override is not None:
        try:
            nr_bunches = int(nr_bunches_override)
            nr_trains = int(nr_trains_override) if nr_trains_override is not None else 0
            metrics = {"num_colliding": nr_bunches, "num_trains": nr_trains}
        except Exception:
            return jsonify({"ok": False, "error": "Invalid nrBunches/nrTrains"}), 400
    else:
        if not scheme_name:
            return jsonify({"ok": False, "error": "Provide scheme or nrBunches"}), 400
        try:
            scheme = load_filling_scheme(scheme_name)
            metrics = compute_bunch_metrics(scheme)
        except Exception as exc:
            return jsonify({"ok": False, "error": f"Failed to load scheme: {exc}"}), 400

    orbit_hz = 11245.0
    nr_bunches = int(metrics.get("num_colliding", 0))
    nr_trains = int(metrics.get("num_trains", 0))
    unrated_rate = nr_bunches * orbit_hz
    if target_rate <= 0:
        return jsonify({"ok": False, "error": "targetRateHz must be > 0"}), 400
    init_ps = unrated_rate / target_rate if target_rate > 0 else 0
    ps_int = _next_prime_not_dividing(init_ps, [nr_bunches, nr_trains]) if init_ps > 0 else 0

    tree = ET.parse(L1_XML_PATH)
    # resolve column index by name/ordinal/index
    resolved = _resolve_l1_column_index(tree, payload)
    if resolved is None or resolved < 1:
        return jsonify({"ok": False, "error": "Invalid or unknown column selection"}), 400
    col_index = resolved
    rows = _read_l1_table_rows(tree)
    if not rows:
        return jsonify({"ok": False, "error": "L1 table not found in XML"}), 400
    row_idx = next((i for i, r in enumerate(rows) if r and r[0] == alg_name), -1)
    if row_idx < 0:
        return jsonify({"ok": False, "error": "Algorithm not found"}), 404
    if col_index <= 0:
        return jsonify({"ok": False, "error": "Column index must be >= 1"}), 400
    if col_index >= len(rows[row_idx]):
        rows[row_idx].extend([""] * (col_index - len(rows[row_idx]) + 1))

    rows[row_idx][col_index] = str(ps_int)

    with _xml_write_lock:
        _write_l1_table_rows(tree, rows)
        tree.write(L1_XML_PATH, encoding="utf-8", xml_declaration=True)

    return jsonify({
        "ok": True,
        "algorithm": alg_name,
        "columnIndex": col_index,
        "unprescaledRateHz": unrated_rate,
        "targetRateHz": target_rate,
        "prescale": ps_int,
        "actualRateHz": (unrated_rate / ps_int) if ps_int else 0,
        "nr_bunches": nr_bunches,
        "nr_trains": nr_trains,
    })


# Versions API (save/list/restore/download)
def _ensure_versions():
    os.makedirs(os.path.join(VERSIONS_DIR, "l1"), exist_ok=True)
    os.makedirs(os.path.join(VERSIONS_DIR, "hlt"), exist_ok=True)
    os.makedirs(os.path.join(VERSIONS_DIR, "columns"), exist_ok=True)


def _sanitize_note(note: str) -> str:
    out = []
    for ch in note.strip():
        if ch.isalnum() or ch in ("-", "_", "."):
            out.append(ch)
        elif ch.isspace():
            out.append("_")
    return "".join(out)[:40]


@app.post("/versions/save")
def versions_save():
    payload = request.get_json(silent=True) or {}
    vtype = (payload.get("type") or "").lower()
    note = _sanitize_note(str(payload.get("note") or ""))
    if vtype not in ("l1", "hlt", "columns"):
        return jsonify({"ok": False, "error": "type must be 'l1', 'hlt' or 'columns'"}), 400
    _ensure_versions()
    timestamp = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
    if vtype == "l1":
        src = L1_XML_PATH
        ext = ".xml"
    elif vtype == "hlt":
        src = CSV_PATH
        ext = ".csv"
    else:
        # columns model
        cols = _read_canonical_columns()
        if not cols:
            return jsonify({"ok": False, "error": "No columns model available"}), 400
        base = f"{vtype}_{timestamp}" + (f"_{note}" if note else "") + ".json"
        dest = os.path.join(VERSIONS_DIR, vtype, base)
        with open(dest, "w") as f:
            json.dump({"prescales": cols}, f, indent=2)
        return jsonify({"ok": True, "file": base})
    if not os.path.exists(src):
        return jsonify({"ok": False, "error": f"source not found: {src}"}), 404
    base = f"{vtype}_{timestamp}" + (f"_{note}" if note else "") + ext
    dest = os.path.join(VERSIONS_DIR, vtype, base)
    shutil.copy2(src, dest)
    return jsonify({"ok": True, "file": base})


@app.get("/versions/list")
def versions_list():
    vtype = (request.args.get("type") or "").lower()
    if vtype not in ("l1", "hlt", "columns"):
        return jsonify({"ok": False, "error": "type must be 'l1', 'hlt' or 'columns'"}), 400
    _ensure_versions()
    dirp = os.path.join(VERSIONS_DIR, vtype)
    items = []
    for name in os.listdir(dirp):
        path = os.path.join(dirp, name)
        if os.path.isfile(path):
            items.append({"name": name, "mtime": os.path.getmtime(path), "size": os.path.getsize(path)})
    items.sort(key=lambda x: x["mtime"], reverse=True)
    return jsonify({"ok": True, "items": items})


@app.get("/versions/download")
def versions_download():
    vtype = (request.args.get("type") or "").lower()
    name = request.args.get("name") or ""
    if vtype not in ("l1", "hlt", "columns") or not name:
        return jsonify({"ok": False, "error": "invalid params"}), 400
    path = os.path.join(VERSIONS_DIR, vtype, name)
    if not os.path.isfile(path):
        return jsonify({"ok": False, "error": "not found"}), 404
    return send_file(path, as_attachment=True, download_name=name)


@app.post("/versions/restore")
def versions_restore():
    payload = request.get_json(silent=True) or {}
    vtype = (payload.get("type") or "").lower()
    name = payload.get("name") or ""
    if vtype not in ("l1", "hlt", "columns") or not name:
        return jsonify({"ok": False, "error": "invalid params"}), 400
    src = os.path.join(VERSIONS_DIR, vtype, name)
    if not os.path.isfile(src):
        return jsonify({"ok": False, "error": "not found"}), 404
    if vtype == "columns":
        with open(src, "r") as f:
            j = json.load(f)
        names = j.get("prescales", []) if isinstance(j, dict) else []
        if not isinstance(names, list):
            return jsonify({"ok": False, "error": "Invalid columns model file"}), 400
        _write_canonical_columns([str(x) for x in names])
        # Apply to both if available
        if os.path.exists(CSV_PATH):
            _apply_columns_to_csv([str(x) for x in names])
        if os.path.exists(L1_XML_PATH):
            _apply_columns_to_l1([str(x) for x in names])
        return jsonify({"ok": True, "restored": name, "columns": [str(x) for x in names]})
    dest = L1_XML_PATH if vtype == "l1" else CSV_PATH
    shutil.copy2(src, dest)
    return jsonify({"ok": True, "restored": name})


# L1 column-by-column sharable configs
def _ensure_dir(path: str):
    if not os.path.isdir(path):
        os.makedirs(path, exist_ok=True)


@app.get("/l1/configs")
def l1_configs_list():
    _ensure_dir(L1_CONFIGS_DIR)
    files = [f for f in os.listdir(L1_CONFIGS_DIR) if f.endswith(".json")]
    return jsonify({"files": sorted(files)})


@app.get("/l1/configs/<name>")
def l1_configs_get(name: str):
    _ensure_dir(L1_CONFIGS_DIR)
    path = os.path.join(L1_CONFIGS_DIR, name if name.endswith('.json') else name + '.json')
    if not os.path.isfile(path):
        return jsonify({"ok": False, "error": "Config not found"}), 404
    with open(path, "r") as f:
        data = json.load(f)
    return jsonify({"ok": True, "config": data})


@app.get("/l1/configs/<name>/download")
def l1_configs_download(name: str):
    _ensure_dir(L1_CONFIGS_DIR)
    path = os.path.join(L1_CONFIGS_DIR, name if name.endswith('.json') else name + '.json')
    if not os.path.isfile(path):
        return jsonify({"ok": False, "error": "Config not found"}), 404
    return send_file(path, as_attachment=True, download_name=os.path.basename(path))


@app.post("/l1/configs/save")
def l1_configs_save():
    _ensure_dir(L1_CONFIGS_DIR)
    payload = request.get_json(silent=True) or {}
    name = (payload.get("name") or "").strip()
    config = payload.get("config") or {}
    if not name:
        return jsonify({"ok": False, "error": "Missing name"}), 400
    # Minimal validation: accept either legacy {targetsHz:{col:hz}} or new {perColumn:{col:{...}}, scheme}
    if not isinstance(config, dict):
        return jsonify({"ok": False, "error": "Invalid config schema"}), 400
    has_legacy = isinstance(config.get("targetsHz"), dict)
    has_per_column = isinstance(config.get("perColumn"), dict)
    if not (has_legacy or has_per_column):
        return jsonify({"ok": False, "error": "Config must include perColumn or targetsHz"}), 400
    path = os.path.join(L1_CONFIGS_DIR, name if name.endswith('.json') else name + '.json')
    with open(path, "w") as f:
        json.dump(config, f, indent=2)
    return jsonify({"ok": True, "file": os.path.basename(path)})


def _get_l1_columns_raw(tree: ET.ElementTree) -> tuple[str, List[str]]:
    root = tree.getroot()
    table_param = _find_l1_table(root)
    if table_param is None:
        return ("algo/prescale-index", [])
    cols = table_param.find("columns")
    if cols is None or not (cols.text or "").strip():
        return ("algo/prescale-index", [])
    raw = [c.strip() for c in cols.text.split(",")]
    first_label = raw[0] if raw else "algo/prescale-index"
    names: List[str] = []
    for entry in raw[1:]:
        parts = entry.split(":", 1)
        names.append(parts[-1].strip())
    return (first_label, names)


def _set_l1_columns_raw(tree: ET.ElementTree, first_label: str, names: List[str]) -> None:
    root = tree.getroot()
    table_param = _find_l1_table(root)
    if table_param is None:
        raise ValueError("L1 columns not found")
    cols = table_param.find("columns")
    if cols is None:
        cols = ET.SubElement(table_param, "columns")
    parts = [first_label]
    for i, nm in enumerate(names):
        parts.append(f"{i}:{nm}")
    cols.text = ", ".join(parts)


@app.post("/l1/columns/delete")
def l1_columns_delete():
    payload = request.get_json(silent=True) or {}
    try:
        ordinal = int(payload.get("columnOrdinal"))
    except Exception:
        return jsonify({"ok": False, "error": "Invalid columnOrdinal"}), 400
    if not os.path.exists(L1_XML_PATH) or not os.path.exists(CSV_PATH):
        return jsonify({"ok": False, "error": "Inputs not found"}), 404
    tree = ET.parse(L1_XML_PATH)
    first_label, names = _get_l1_columns_raw(tree)
    if ordinal < 0 or ordinal >= len(names):
        return jsonify({"ok": False, "error": "columnOrdinal out of range"}), 400
    del names[ordinal]
    # Apply to both backends and persist canonical
    _write_canonical_columns(names)
    _apply_columns_to_csv(names)
    _apply_columns_to_l1(names)
    return jsonify({"ok": True, "columns": names})


@app.post("/l1/columns/add")
def l1_columns_add():
    payload = request.get_json(silent=True) or {}
    try:
        after_ordinal = int(payload.get("afterOrdinal", -1))
    except Exception:
        return jsonify({"ok": False, "error": "Invalid afterOrdinal"}), 400
    name = (payload.get("name") or "NewCol").strip()
    if not os.path.exists(L1_XML_PATH) or not os.path.exists(CSV_PATH):
        return jsonify({"ok": False, "error": "Inputs not found"}), 404
    tree = ET.parse(L1_XML_PATH)
    first_label, names = _get_l1_columns_raw(tree)
    insert_at = max(0, min(len(names), after_ordinal + 1))
    names.insert(insert_at, name)
    _write_canonical_columns(names)
    _apply_columns_to_csv(names)
    _apply_columns_to_l1(names)
    return jsonify({"ok": True, "columns": names})


@app.post("/l1/columns/move")
def l1_columns_move():
    payload = request.get_json(silent=True) or {}
    try:
        from_ord = int(payload.get("fromOrdinal"))
        to_ord = int(payload.get("toOrdinal"))
    except Exception:
        return jsonify({"ok": False, "error": "Invalid ordinals"}), 400
    if not os.path.exists(L1_XML_PATH) or not os.path.exists(CSV_PATH):
        return jsonify({"ok": False, "error": "Inputs not found"}), 404
    tree = ET.parse(L1_XML_PATH)
    first_label, names = _get_l1_columns_raw(tree)
    if from_ord < 0 or from_ord >= len(names) or to_ord < 0 or to_ord >= len(names):
        return jsonify({"ok": False, "error": "ordinal out of range"}), 400
    if from_ord != to_ord:
        nm = names.pop(from_ord)
        names.insert(to_ord, nm)
    _write_canonical_columns(names)
    _apply_columns_to_csv(names)
    _apply_columns_to_l1(names)
    return jsonify({"ok": True, "columns": names})


# Canonical columns API
@app.get("/columns")
def get_columns():
    return jsonify({"ok": True, "columns": _read_canonical_columns()})


@app.post("/columns")
def set_columns():
    payload = request.get_json(silent=True) or {}
    cols = payload.get("columns")
    if not isinstance(cols, list) or not all(isinstance(x, str) for x in cols):
        return jsonify({"ok": False, "error": "columns must be a list of strings"}), 400
    names = [c.strip() for c in cols]
    _write_canonical_columns(names)
    if os.path.exists(CSV_PATH):
        _apply_columns_to_csv(names)
    if os.path.exists(L1_XML_PATH):
        _apply_columns_to_l1(names)
    return jsonify({"ok": True, "columns": names})


@app.post("/columns/sync")
def sync_columns():
    names = _read_canonical_columns()
    if not names:
        return jsonify({"ok": False, "error": "No canonical columns available"}), 400
    if os.path.exists(CSV_PATH):
        _apply_columns_to_csv(names)
    if os.path.exists(L1_XML_PATH):
        _apply_columns_to_l1(names)
    return jsonify({"ok": True, "columns": names})


def _read_canonical_columns() -> List[str]:
    try:
        if os.path.isfile(COLUMNS_FILE):
            with open(COLUMNS_FILE, "r") as f:
                j = json.load(f)
                cols = j.get("prescales", [])
                if isinstance(cols, list):
                    return [str(x) for x in cols]
    except Exception:
        pass
    # derive from existing files
    # prefer CSV if present
    try:
        if os.path.isfile(CSV_PATH):
            rows = read_csv_rows(CSV_PATH)
            if rows:
                hdr = rows[0]
                if len(hdr) >= 2:
                    return hdr[1:]
    except Exception:
        pass
    try:
        if os.path.isfile(L1_XML_PATH):
            tree = ET.parse(L1_XML_PATH)
            _, names = _get_l1_columns_raw(tree)
            return names
    except Exception:
        pass
    return []


def _write_canonical_columns(names: List[str]) -> None:
    try:
        with open(COLUMNS_FILE, "w") as f:
            json.dump({"prescales": names}, f, indent=2)
    except Exception:
        pass


def _apply_columns_to_csv(names: List[str]) -> None:
    rows = read_csv_rows(CSV_PATH)
    if not rows:
        return
    header_row = rows[0]
    old_names = header_row[1:] if len(header_row) > 1 else []
    name_to_idx = {nm: i for i, nm in enumerate(old_names)}
    # update header
    new_header = [header_row[0]] + names
    new_rows = [new_header]
    for r in rows[1:]:
        base = r[0] if r else ""
        old_values = r[1:]
        vals = []
        for nm in names:
            if nm in name_to_idx:
                oi = name_to_idx[nm]
                vals.append(old_values[oi] if oi < len(old_values) else "1")
            else:
                vals.append("1")
        new_rows.append([base] + vals)
    write_csv_rows(CSV_PATH, new_rows)


def _apply_columns_to_l1(names: List[str]) -> None:
    tree = ET.parse(L1_XML_PATH)
    first_label, old_names = _get_l1_columns_raw(tree)
    old_name_to_idx = {nm: i for i, nm in enumerate(old_names)}
    rows = _read_l1_table_rows(tree)
    for i, r in enumerate(rows):
        algo = r[0]
        old_vals = r[1:]
        vals = []
        for nm in names:
            if nm in old_name_to_idx:
                oi = old_name_to_idx[nm]
                vals.append(old_vals[oi] if oi < len(old_vals) else "1")
            else:
                vals.append("1")
        rows[i] = [algo] + vals
    with _xml_write_lock:
        _set_l1_columns_raw(tree, first_label, names)
        _write_l1_table_rows(tree, rows)
        tree.write(L1_XML_PATH, encoding="utf-8", xml_declaration=True)


def _derive_columns_from_csv_rows(rows: List[List[str]]) -> List[str]:
    if not rows or len(rows[0]) < 2:
        raise ValueError("CSV must have at least two columns (name + prescales)")
    header = rows[0]
    names = [str(x).strip() for x in header[1:]]
    if any(n == "" for n in names):
        raise ValueError("CSV header has empty prescale column names")
    if len(set(names)) != len(names):
        raise ValueError("CSV header has duplicate prescale column names")
    return names


def _derive_columns_from_l1_root(root: ET.Element) -> List[str]:
    table_param = _find_l1_table(root)
    if table_param is None:
        raise ValueError("L1 XML missing <param id='prescales'> table")
    cols_node = table_param.find("columns")
    if cols_node is None or not (cols_node.text or "").strip():
        raise ValueError("L1 XML missing columns")
    raw_cols = [c.strip() for c in cols_node.text.split(",")]
    if len(raw_cols) < 2:
        raise ValueError("L1 XML columns must include algo/prescale-index and at least one prescale")
    prescale_names: List[str] = []
    for entry in raw_cols[1:]:
        parts = entry.split(":", 1)
        name = parts[-1].strip()
        if not name:
            raise ValueError("L1 XML has empty prescale column name")
        prescale_names.append(name)
    if len(set(prescale_names)) != len(prescale_names):
        raise ValueError("L1 XML has duplicate prescale column names")
    return prescale_names


def _diff_columns(a: List[str], b: List[str]) -> dict:
    aset, bset = set(a), set(b)
    return {
        "equal": a == b,
        "missing_in_b": [x for x in a if x not in bset],
        "extra_in_b": [x for x in b if x not in aset],
        "order_diff": (len(a) == len(b)) and (a != b) and (aset == bset),
    }


@app.post("/upload/project")
def upload_project():
    # Expect multipart with 'hlt' and 'l1' files
    hlt_file = request.files.get('hlt') or request.files.get('hltFile')
    l1_file = request.files.get('l1') or request.files.get('l1File')
    if not hlt_file or not l1_file:
        return jsonify({"ok": False, "error": "Provide both files: 'hlt' (CSV) and 'l1' (XML)"}), 400
    try:
        import io, re
        # Parse HLT CSV
        hlt_rows = [row for row in csv.reader(io.StringIO(hlt_file.read().decode('utf-8')))]
        hlt_file.stream.seek(0)
        hlt_names = _derive_columns_from_csv_rows(hlt_rows)
        int_re = re.compile(r"^\d+$")
        for r in hlt_rows[1:]:
            for c in r[1:]:
                s = str(c).strip()
                if s == "" or not int_re.fullmatch(s):
                    return jsonify({"ok": False, "error": f"Non-integer HLT cell value: '{s}'"}), 400
        # Parse L1 XML
        l1_text = l1_file.read().decode('utf-8')
        l1_root = ET.fromstring(l1_text)
        l1_file.stream.seek(0)
        l1_names = _derive_columns_from_l1_root(l1_root)
        num_re = re.compile(r"^\d+(?:\.\d{1,3})?$")
        table_param = _find_l1_table(l1_root)
        rows_node = table_param.find("rows") if table_param is not None else None
        if rows_node is None:
            return jsonify({"ok": False, "error": "L1 XML missing rows"}), 400
        for row_node in rows_node.findall("row"):
            line = (row_node.text or "").strip()
            if not line:
                continue
            parts = [p.strip() for p in line.split(",")]
            for cell in parts[1:]:
                if cell == "" or not num_re.fullmatch(cell):
                    return jsonify({"ok": False, "error": f"Non-numeric L1 cell value: '{cell}'"}), 400
        # Columns compatibility
        if hlt_names != l1_names:
            diff = _diff_columns(hlt_names, l1_names)
            return jsonify({"ok": False, "error": "Prescale columns mismatch between HLT CSV and L1 XML", "diff": diff, "hlt": hlt_names, "l1": l1_names}), 400
        # Persist both
        write_csv_rows(CSV_PATH, hlt_rows)
        with _xml_write_lock:
            ET.ElementTree(l1_root).write(L1_XML_PATH, encoding="utf-8", xml_declaration=True)
        _write_canonical_columns(hlt_names)
        return jsonify({"ok": True, "columns": hlt_names, "rows": len(hlt_rows) - 1})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400


@app.post("/upload/hlt")
def upload_hlt():
    # Expect multipart/form-data with file field 'file'
    if 'file' not in request.files:
        return jsonify({"ok": False, "error": "No file field"}), 400
    f = request.files['file']
    if not f or f.filename == "":
        return jsonify({"ok": False, "error": "Empty filename"}), 400
    try:
        content = f.read().decode('utf-8')
        import io, re
        reader = csv.reader(io.StringIO(content))
        rows = [row for row in reader]
        names = _derive_columns_from_csv_rows(rows)
        int_re = re.compile(r"^\d+$")
        for r in rows[1:]:
            for c in r[1:]:
                s = str(c).strip()
                if s == "" or not int_re.fullmatch(s):
                    return jsonify({"ok": False, "error": f"Non-integer HLT cell value: '{s}'"}), 400
        canonical = _read_canonical_columns()
        l1_exists = os.path.exists(L1_XML_PATH)
        # First-time rule: if no canonical and no L1 yet, require project import
        if not canonical and not l1_exists:
            return jsonify({"ok": False, "error": "First-time import requires both HLT CSV and L1 XML (use Import Project)"}), 400
        # If canonical exists, enforce exact match
        if canonical:
            diff = _diff_columns(canonical, names)
            if not diff["equal"]:
                return jsonify({"ok": False, "error": "HLT CSV columns incompatible with current canonical model", "diff": diff, "expected": canonical, "provided": names}), 400
        # If canonical absent but L1 exists, enforce match to L1
        if not canonical and l1_exists:
            tree = ET.parse(L1_XML_PATH)
            l1_names = _get_l1_prescale_names(tree)
            diff = _diff_columns(l1_names, names)
            if not diff["equal"]:
                return jsonify({"ok": False, "error": "HLT CSV columns incompatible with current L1 XML", "diff": diff, "expected": l1_names, "provided": names}), 400
            _write_canonical_columns(names)
        # Persist and apply
        write_csv_rows(CSV_PATH, rows)
        if os.path.exists(L1_XML_PATH):
            _apply_columns_to_l1(names if names else _read_canonical_columns())
        return jsonify({"ok": True, "columns": names, "rows": len(rows) - 1})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400


@app.post("/upload/l1")
def upload_l1():
    # Expect multipart/form-data with file field 'file'
    if 'file' not in request.files:
        return jsonify({"ok": False, "error": "No file field"}), 400
    f = request.files['file']
    if not f or f.filename == "":
        return jsonify({"ok": False, "error": "Empty filename"}), 400
    try:
        content = f.read().decode('utf-8')
        # Parse XML content in-memory
        root = ET.fromstring(content)
        # Numeric validation
        table_param = _find_l1_table(root)
        if table_param is None:
            return jsonify({"ok": False, "error": "L1 XML missing <param id='prescales'> table"}), 400
        cols_node = table_param.find("columns")
        rows_node = table_param.find("rows")
        if cols_node is None or rows_node is None or not (cols_node.text or "").strip():
            return jsonify({"ok": False, "error": "L1 XML missing columns/rows"}), 400
        names = _derive_columns_from_l1_root(root)
        import re
        num_re = re.compile(r"^\d+(?:\.\d{1,3})?$")
        for row_node in rows_node.findall("row"):
            line = (row_node.text or "").strip()
            if not line:
                continue
            parts = [p.strip() for p in line.split(",")]
            if len(parts) < 2:
                return jsonify({"ok": False, "error": "L1 XML row too short"}), 400
            for cell in parts[1:]:
                if cell == "" or not num_re.fullmatch(cell):
                    return jsonify({"ok": False, "error": f"Non-numeric L1 cell value: '{cell}'"}), 400
        canonical = _read_canonical_columns()
        csv_exists = os.path.exists(CSV_PATH)
        # First-time rule: if no canonical and no CSV yet, require project import
        if not canonical and not csv_exists:
            return jsonify({"ok": False, "error": "First-time import requires both L1 XML and HLT CSV (use Import Project)"}), 400
        # If canonical exists, enforce exact match
        if canonical:
            diff = _diff_columns(canonical, names)
            if not diff["equal"]:
                return jsonify({"ok": False, "error": "L1 XML columns incompatible with current canonical model", "diff": diff, "expected": canonical, "provided": names}), 400
        # If canonical absent but CSV exists, enforce match to CSV
        if not canonical and csv_exists:
            rows = read_csv_rows(CSV_PATH)
            csv_names = _derive_columns_from_csv_rows(rows)
            diff = _diff_columns(csv_names, names)
            if not diff["equal"]:
                return jsonify({"ok": False, "error": "L1 XML columns incompatible with current HLT CSV", "diff": diff, "expected": csv_names, "provided": names}), 400
            _write_canonical_columns(names)
        # Persist and apply
        with _xml_write_lock:
            ET.ElementTree(root).write(L1_XML_PATH, encoding="utf-8", xml_declaration=True)
        if os.path.exists(CSV_PATH):
            _apply_columns_to_csv(names if names else _read_canonical_columns())
        return jsonify({"ok": True, "columns": names})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5023"))
    app.run(host="0.0.0.0", port=port, debug=True)


