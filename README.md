## HLT/L1 Prescale Editor (Flask)

A lightweight Flask app to view and edit the HLT prescale CSV in a spreadsheet-like UI.

### Features
- Tabbed UI: switch between HLT (CSV) and L1 (XML)
- Loads `.csv` by default (config: `CSV_PATH`)
- Loads `.xml` by default (config: `L1_XML_PATH`)
- Inline, cell-by-cell editing (first column read-only)
- HLT validation: integer only, non-empty
- L1 validation: number with up to 3 decimals, non-empty
- Download buttons for CSV and XML

### Requirements
- Python 3.9+

### Setup
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### Run
```bash
export FLASK_APP=app.py
export CSV_PATH=<csv file>  # optional
export L1_XML_PATH=<xml file>  # optional
python app.py
```

Then open `http://localhost:5023` in your browser.

### Notes
- The first column (`HLT Name`) is read-only in the UI to avoid accidental renames.
- The app uses a file write lock to help prevent concurrent write corruption.
- The `/healthz` endpoint returns basic app status and the CSV path.


