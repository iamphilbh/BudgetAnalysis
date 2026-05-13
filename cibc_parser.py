import re
import json
import pdfplumber
from datetime import date
from pathlib import Path

MONTHS_FR_SHORT = {
    'jan': 1, 'fév': 2, 'mar': 3, 'avr': 4,
    'mai': 5, 'jun': 6, 'jul': 7, 'aoû': 8,
    'sep': 9, 'oct': 10, 'nov': 11, 'déc': 12,
}

MONTHS_FR_LONG = {
    'janvier': 1, 'février': 2, 'mars': 3, 'avril': 4,
    'mai': 5, 'juin': 6, 'juillet': 7, 'août': 8,
    'septembre': 9, 'octobre': 10, 'novembre': 11, 'décembre': 12,
}

CATEGORY_MAP = {
    'Magasins de détail et épicerie': 'Groceries & Retail',
    'Restaurants': 'Dining Out',
    'Dépenses personnelles et dépenses du ménage': 'Personal & Household',
    'Services professionnels ou services financiers': 'Professional & Financial',
    'Rénovation de maison et de bureau': 'Home Renovation',
    'Santé et éducation': 'Health & Education',
    'Transports': 'Transportation',
    'Hôtels, divertissement et loisirs': 'Entertainment & Travel',
    'Opérations en devises': 'Foreign Currency',
}

# Sort longest first so alternation matches greedily in regex
_CATS_FR = sorted(CATEGORY_MAP.keys(), key=len, reverse=True)

_MONTH_RE   = r'(?:jan|fév|mar|avr|mai|jun|jul|aoû|sep|oct|nov|déc)'
_DATE_PART  = rf'(?:{_MONTH_RE})\s+\d{{1,2}}'
_AMT_PART   = r'-?\d{1,4}(?:[ \t\u00a0]\d{3})?,\d{2}'
_CATS_ALT   = '|'.join(re.escape(c) for c in _CATS_FR)

# Matches: OP_DATE  REG_DATE  DESCRIPTION  CATEGORY  AMOUNT
_TX_RE = re.compile(
    rf'^({_DATE_PART})\s+({_DATE_PART})\s+(.+)\s+({_CATS_ALT})\s+({_AMT_PART})\s*Ý?\s*$',
    re.MULTILINE | re.IGNORECASE,
)

# Matches payment lines (no category): OP_DATE  REG_DATE  DESCRIPTION  AMOUNT
_PAY_RE = re.compile(
    rf'^({_DATE_PART})\s+({_DATE_PART})\s+(.+?)\s+({_AMT_PART})\s*$',
    re.MULTILINE,
)

_CARD_RE  = re.compile(r'No de carte\s+(\d{4} XXXX XXXX \d{4})')
_PERIOD_RE = re.compile(
    r'(\d{1,2})\s+(' + '|'.join(MONTHS_FR_LONG) + r')\s+au\s+(\d{1,2})\s+(' + '|'.join(MONTHS_FR_LONG) + r')\s+(\d{4})',
    re.IGNORECASE,
)


def _fix_wrapped_categories(text: str) -> str:
    """Rejoin category names split across lines by the PDF column renderer."""
    # "dépenses du AMOUNT\nménage" → "dépenses du ménage AMOUNT"
    text = re.sub(
        r'(dépenses du)\s+(-?\d{1,4}(?:[ \t\u00a0]\d{3})?,\d{2})\s*\nménage',
        r'dépenses du ménage \2',
        text, flags=re.IGNORECASE,
    )
    # "ou services AMOUNT\nfinanciers" → "ou services financiers AMOUNT"
    text = re.sub(
        r'(ou services)\s+(-?\d{1,4}(?:[ \t\u00a0]\d{3})?,\d{2})\s*\nfinanciers',
        r'ou services financiers \2',
        text, flags=re.IGNORECASE,
    )
    return text


def _parse_amount(s: str) -> float:
    return float(s.replace('\u00a0', '').replace(' ', '').replace(',', '.'))


def _parse_date(date_str: str, year: int, end_month: int) -> str | None:
    parts = date_str.strip().split()
    month = MONTHS_FR_SHORT.get(parts[0].lower())
    if month is None:
        return None
    day = int(parts[1])
    # Handle Dec → Jan year boundary
    tx_year = year - 1 if (end_month == 1 and month == 12) else year
    return date(tx_year, month, day).isoformat()


def _extract_period(text: str):
    m = _PERIOD_RE.search(text)
    if m:
        year = int(m.group(5))
        start_m = MONTHS_FR_LONG.get(m.group(2).lower(), 1)
        end_m   = MONTHS_FR_LONG.get(m.group(4).lower(), 1)
        period_start = date(year, start_m, int(m.group(1))).isoformat()
        period_end   = date(year, end_m,   int(m.group(3))).isoformat()
        return year, end_m, period_start, period_end
    yr = re.search(r'\b(20\d{2})\b', text)
    year = int(yr.group(1)) if yr else 2026
    return year, 1, None, None


def _extract_transactions(text: str, year: int, end_month: int) -> list:
    transactions = []

    # Split into per-card sections so we can tag each transaction
    parts = re.split(r'(No de carte\s+\d{4} XXXX XXXX \d{4})', text)

    sections = []
    if len(parts) > 1:
        for i in range(1, len(parts), 2):
            card_label = re.search(r'\d{4} XXXX XXXX (\d{4})', parts[i])
            card_last4 = card_label.group(1) if card_label else '????'
            section_text = parts[i + 1] if i + 1 < len(parts) else ''
            sections.append((card_last4, section_text))
    else:
        sections = [('????', text)]

    for card_last4, section in sections:
        for m in _TX_RE.finditer(section):
            op_str, reg_str, desc, cat_fr, amt_str = m.groups()
            # Normalize category case to match our map keys
            cat_key = next(
                (k for k in _CATS_FR if k.lower() == cat_fr.lower()), cat_fr
            )
            transactions.append({
                'op_date':  _parse_date(op_str, year, end_month),
                'reg_date': _parse_date(reg_str, year, end_month),
                'description': desc.strip(),
                'category': CATEGORY_MAP.get(cat_key, cat_key),
                'category_fr': cat_key,
                'amount': _parse_amount(amt_str),
                'card': card_last4,
            })

    return transactions


def _extract_payments(text: str, year: int, end_month: int) -> list:
    payments = []
    # Isolate payment section
    pay_section = re.search(r'Vos paiements(.+?)Total des paiements', text, re.DOTALL)
    if not pay_section:
        return payments
    for m in _PAY_RE.finditer(pay_section.group(1)):
        op_str, reg_str, desc, amt_str = m.groups()
        payments.append({
            'op_date':  _parse_date(op_str, year, end_month),
            'reg_date': _parse_date(reg_str, year, end_month),
            'description': desc.strip(),
            'amount': _parse_amount(amt_str),
        })
    return payments


def parse_statement(pdf_path) -> dict:
    pdf_path = Path(pdf_path)

    with pdfplumber.open(pdf_path) as pdf:
        pages_text = [p.extract_text() or '' for p in pdf.pages]

    full_text = '\n'.join(pages_text)
    full_text = _fix_wrapped_categories(full_text)

    year, end_month, period_start, period_end = _extract_period(full_text)
    transactions = _extract_transactions(full_text, year, end_month)
    payments     = _extract_payments(full_text, year, end_month)

    total_charges = round(sum(t['amount'] for t in transactions if t['amount'] > 0), 2)
    total_credits = round(abs(sum(t['amount'] for t in transactions if t['amount'] < 0)), 2)

    return {
        'filename':      pdf_path.name,
        'year':          year,
        'period_start':  period_start,
        'period_end':    period_end,
        'transactions':  transactions,
        'payments':      payments,
        'total_charges': total_charges,
        'total_credits': total_credits,
    }
