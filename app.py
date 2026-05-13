import json
from pathlib import Path

from flask import Flask, jsonify, render_template, request
from cibc_parser import parse_statement

app = Flask(__name__)

DATA_DIR      = Path('data')
STATEMENTS_F  = DATA_DIR / 'statements.json'
BUDGETS_F     = DATA_DIR / 'budgets.json'
UPLOAD_DIR    = Path('uploads')
CC_DIR        = Path('CreditCardStatements')

DATA_DIR.mkdir(exist_ok=True)
UPLOAD_DIR.mkdir(exist_ok=True)


# ---------------------------------------------------------------------------
# Persistence helpers
# ---------------------------------------------------------------------------

def _load_statements() -> list:
    if STATEMENTS_F.exists():
        return json.loads(STATEMENTS_F.read_text(encoding='utf-8'))
    return []


def _save_statements(data: list) -> None:
    data_sorted = sorted(data, key=lambda s: s.get('period_start') or '')
    STATEMENTS_F.write_text(
        json.dumps(data_sorted, indent=2, ensure_ascii=False), encoding='utf-8'
    )


def _load_budgets() -> dict:
    if BUDGETS_F.exists():
        return json.loads(BUDGETS_F.read_text(encoding='utf-8'))
    return {}


def _save_budgets(budgets: dict) -> None:
    BUDGETS_F.write_text(
        json.dumps(budgets, indent=2, ensure_ascii=False), encoding='utf-8'
    )


# ---------------------------------------------------------------------------
# Auto-scan CreditCardStatements/ on startup
# ---------------------------------------------------------------------------

def auto_scan() -> None:
    statements = _load_statements()
    existing   = {s['filename'] for s in statements}
    changed    = False

    if CC_DIR.exists():
        for pdf in sorted(CC_DIR.glob('*.pdf')):
            if pdf.name not in existing:
                try:
                    stmt = parse_statement(pdf)
                    statements.append(stmt)
                    print(f'  ✓ Parsed {pdf.name}  '
                          f'({len(stmt["transactions"])} transactions)')
                    changed = True
                except Exception as exc:
                    print(f'  ✗ Could not parse {pdf.name}: {exc}')

    if changed:
        _save_statements(statements)


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@app.route('/')
def index():
    return render_template('index.html')


@app.route('/upload', methods=['POST'])
def upload():
    f = request.files.get('file')
    if not f or not f.filename.lower().endswith('.pdf'):
        return jsonify({'error': 'Please upload a PDF file.'}), 400

    dest = UPLOAD_DIR / f.filename
    f.save(str(dest))

    try:
        stmt = parse_statement(dest)
    except Exception as exc:
        return jsonify({'error': str(exc)}), 500

    statements = _load_statements()
    idx = next(
        (i for i, s in enumerate(statements) if s['filename'] == stmt['filename']),
        None,
    )
    if idx is not None:
        statements[idx] = stmt
    else:
        statements.append(stmt)
    _save_statements(statements)

    return jsonify({'success': True, 'statement': stmt})


@app.route('/api/data')
def get_data():
    return jsonify({
        'statements': _load_statements(),
        'budgets':    _load_budgets(),
    })


@app.route('/api/budgets', methods=['POST'])
def update_budgets():
    budgets = request.get_json()
    if not isinstance(budgets, dict):
        return jsonify({'error': 'Invalid payload'}), 400
    _save_budgets(budgets)
    return jsonify({'success': True})


@app.route('/api/delete/<path:filename>', methods=['DELETE'])
def delete_statement(filename):
    statements = [s for s in _load_statements() if s['filename'] != filename]
    _save_statements(statements)
    return jsonify({'success': True})


@app.route('/api/rescan', methods=['POST'])
def rescan():
    """Re-parse all PDFs in CreditCardStatements/."""
    STATEMENTS_F.unlink(missing_ok=True)
    auto_scan()
    return jsonify({'success': True, 'statements': _load_statements()})


# ---------------------------------------------------------------------------

if __name__ == '__main__':
    print('Scanning CreditCardStatements/ …')
    auto_scan()
    print('Starting server at http://127.0.0.1:5000')
    app.run(debug=True, port=5000)
