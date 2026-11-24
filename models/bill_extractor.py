# -*- coding: utf-8 -*-
"""
Vendor-plugin bill extraction engine for the Elks Lodge PDF import wizard.

Pure Python — no Odoo imports. Each Plugin subclass encapsulates the knowledge
needed to pull invoice fields out of ONE vendor's PDF layout. Adding a new
vendor is purely additive: write a subclass, append it to VENDORS.

The wizard (`elks.bill.pdf.wizard`) calls `extract_bill(pdf_bytes)` which
returns a (BillData, matched_plugin_name) tuple. Mapping BillData.vendor_name
→ res.partner and BillData line GL hints → elks.account happens in the
wizard, not here.
"""
from __future__ import annotations

import dataclasses
import datetime as _dt
import io
import re


# -- Data classes ------------------------------------------------------------

@dataclasses.dataclass
class LineItem:
    description: str
    qty: float
    price: float
    gl_code: str  # elks.account.code (e.g. '30260'), NOT the xmlid


@dataclasses.dataclass
class BillData:
    vendor_name: str
    invoice_number: str
    invoice_date: _dt.date
    due_date: _dt.date | None
    total: float
    department_name: str
    po_title: str
    notes: str
    lines: list[LineItem]
    already_paid: bool = False
    warnings: list[str] = dataclasses.field(default_factory=list)


# -- PDF → text --------------------------------------------------------------

def pdf_to_text(pdf_bytes: bytes) -> str:
    """Extract text from PDF bytes. Prefers pypdf (pure Python, no system
    dep); falls back to pdftotext subprocess if pypdf is unavailable."""
    try:
        import pypdf
        reader = pypdf.PdfReader(io.BytesIO(pdf_bytes))
        return "\n".join(p.extract_text() or "" for p in reader.pages)
    except ImportError:
        pass
    import subprocess
    import tempfile
    with tempfile.NamedTemporaryFile(suffix=".pdf") as tf:
        tf.write(pdf_bytes)
        tf.flush()
        result = subprocess.run(
            ["pdftotext", "-layout", tf.name, "-"],
            capture_output=True, text=True, check=True,
        )
        return result.stdout


# -- Plugin base -------------------------------------------------------------

class Plugin:
    name = "Unknown"

    def detect(self, text: str) -> bool:
        raise NotImplementedError

    def extract(self, text: str) -> BillData:
        raise NotImplementedError

    @staticmethod
    def _find(text, pattern, group=1):
        m = re.search(pattern, text, re.I)
        return m.group(group) if m else None

    @staticmethod
    def _find_money(text, pattern):
        m = re.search(pattern, text, re.I)
        if not m:
            return None
        try:
            return float(m.group(1).replace(",", ""))
        except (ValueError, IndexError):
            return None

    @staticmethod
    def _find_date(text, pattern):
        m = re.search(pattern, text, re.I)
        if not m:
            return None
        for fmt in ("%m/%d/%Y", "%Y-%m-%d", "%m-%d-%Y"):
            try:
                return _dt.datetime.strptime(m.group(1), fmt).date()
            except ValueError:
                continue
        return None


# -- Plugin: City of Lewiston utility bill ----------------------------------

class CityOfLewistonUtility(Plugin):
    """
    Handles City of Lewiston utility bills.

    Parses BOTH pdftotext-layout-preserving output AND pypdf's line-broken
    output by collapsing whitespace for header fields and by using relaxed
    (non-anchored) patterns for line items.
    """
    name = "City of Lewiston utility bill"

    def detect(self, text):
        return "City of Lewiston" in text and "UTILITY BILL" in text.upper()

    def extract(self, text):
        # pypdf and pdftotext extract the same PDF into different layouts.
        # Collapse whitespace for headers; keep newlines around for structure
        # inspection only.
        flat = re.sub(r"\s+", " ", text)

        bill_num = self._find(flat, r"\b(\d{7})\s+\d{2}/\d{2}/\d{4}")

        # Account # (10 digits) and Customer # (6 digits) are jammed together
        # with the due-date year in pypdf output:
        #   "12/15/20260804001473804111"
        #   DD/DD/YYYY + 10-digit-acct + 6-digit-customer
        digit_joined = re.sub(r"(\d{3,})\s+(\d{3,})", r"\1\2", flat)
        account_num = None
        customer_num = None
        m = re.search(
            r"\d{2}/\d{2}/(\d{4})(\d{10})(\d{6})", digit_joined
        )
        if m:
            account_num = m.group(2)
            customer_num = m.group(3)
        else:
            # Fallback: find any standalone 10-digit account number
            for m2 in re.finditer(r"\b(\d{10})\b", flat):
                account_num = m2.group(1)
                break
            customer_num = self._find(
                flat, r"Customer\s+#[^\d]*(\d{6})"
            )

        bill_date = self._find_date(flat, r"\d{7}\s+(\d{2}/\d{2}/\d{4})")
        # Due date — labeled "Due Date" OR the second date in the bill line
        due_date = self._find_date(
            flat, r"Due\s+Date[^\d]*(\d{2}/\d{2}/\d{4})"
        )
        if due_date is None:
            all_dates = re.findall(r"\d{2}/\d{2}/\d{4}", flat)
            if len(all_dates) >= 2:
                due_date = self._find_date(all_dates[1], r"(.+)")

        # Total amount due. pypdf may split "$3,920.38" into "$3,9" + "20.38",
        # so try the straight pattern first then a split-tolerant fallback.
        total = self._find_money(
            flat, r"Total\s+Amount\s+Due[^\d]*\$?\s*([\d,]+\.\d{2})"
        )
        if total is None:
            # Rejoin things like "$3,9" + " " + "20.38"
            rejoined = re.sub(
                r"(\$[\d,]+)\s+([\d.]{2,6})", r"\g<1>\g<2>", flat
            )
            total = self._find_money(
                rejoined,
                r"Total\s+Amount\s+Due[^\d]*\$?([\d,]+\.\d{2})"
            )
        if total is None:
            # Last-resort: largest dollar amount under $100k on the page
            amts = [
                float(a.replace(",", ""))
                for a in re.findall(r"\$?([\d,]+\.\d{2})", flat)
                if float(a.replace(",", "")) < 100000
            ]
            total = max(amts) if amts else 0.0

        prev_balance = self._find_money(
            flat, r"Previous\s+Balance[^\d]*\$?([\d,]+\.\d{2})"
        ) or 0.0
        payments_rcvd = self._find_money(
            flat, r"Less\s+Payments\s+Received[^\d]*\$?([\d,]+\.\d{2})"
        ) or 0.0
        current_billing = self._find_money(
            flat, r"Total\s+Current\s+Billing[^\d]*\$?([\d,]+\.\d{2})"
        ) or total

        auto_pay = "AUTOMATIC BILL PAY SCHEDULED" in flat.upper()

        # Service-address routing: Main lodge → 30260, RV park → 64300
        is_rv = "SPC RV" in flat.upper()
        gl_code = "64300" if is_rv else "30260"
        # Service address is the lodge's address, NOT the City's return
        # address (1134 F STREET). Look for the ELKS CLUB line specifically.
        svc_match = re.search(
            r"(\d+\s+COUNTRY\s+CLUB\s+(?:DR|DRIVE)"
            r"(?:\s+SPC\s+RV)?)",
            flat, re.I,
        )
        if svc_match:
            svc_addr = svc_match.group(1).strip()
        else:
            # Fallback: skip City's own address, take next matching one
            matches = re.findall(
                r"(\d+\s+[A-Z][A-Z\s]+?"
                r"(?:DR|DRIVE|ST|STREET|AVE|AVENUE|RD|ROAD|LN|LANE|SPC\s+RV))",
                flat,
            )
            city_addrs = {"1134 F STREET", "PO BOX 617"}
            svc_addr = next(
                (a.strip() for a in matches if a.strip() not in city_addrs),
                matches[0].strip() if matches else ""
            )

        # Line items — grab the first dollar amount that appears in a window
        # right after each description keyword. Works for both pdftotext
        # (same line) and pypdf (next line).
        def grab(description_pat, window_chars=200):
            m = re.search(description_pat, text, re.I)
            if not m:
                return None
            window = text[m.end():m.end() + window_chars]
            m2 = re.search(r"([\d,]+\.\d{2})", window)
            if m2:
                try:
                    v = float(m2.group(1).replace(",", ""))
                    if 0 < v < 100000:
                        return v
                except ValueError:
                    pass
            return None

        candidates = [
            # Water usage has a meter-reading signature:
            #   DIGITS DIGITS AorEorF DIGITS AMOUNT
            ("Water usage",
             grab(r"WATER(?!\s*BASE)[^A-Za-z]*?\d+\s+\d+\s+[AEF]\s+\d+")),
            ("Water base fee",        grab(r"WATER\s+BASE[^0-9]*")),
            ("Fire line fee",         grab(r"FIRE\s+LINE\s+FEE")),
            ("Drainage system",       grab(r"DRAINAGE\s+SYSTEM")),
            ("Waste water",           grab(r"WASTE\s+WATER")),
            ("Trash service",         grab(r"\d+YD\s+1X\s+WEEK")),
            ("Dumpster rental",       grab(r"DUMPSTER\s+RENTAL")),
            ("Idaho state sales tax",
             grab(r"(?:IDAHO\s+STATE\s+)?SALES\s+TAX")),
        ]
        lines = [
            LineItem(
                description=f"{desc} [Bill #{bill_num} · Acct {account_num}]",
                qty=1, price=amt, gl_code=gl_code,
            )
            for desc, amt in candidates if amt is not None
        ]

        warnings = []
        line_sum = round(sum(l.price for l in lines), 2)
        if lines and abs(line_sum - current_billing) > 0.01 \
                and abs(line_sum - total) > 0.01:
            warnings.append(
                f"Line-sum mismatch: lines=${line_sum:,.2f} vs "
                f"billing=${current_billing:,.2f} (check before approving)"
            )
        if not lines:
            lines = [LineItem(
                description=f"City of Lewiston utility services "
                            f"[Bill #{bill_num}]",
                qty=1, price=total, gl_code=gl_code,
            )]
            warnings.append(
                "No individual line items detected; collapsed into one row."
            )

        # Notes block
        notes_parts = [
            f"City of Lewiston utility bill #{bill_num} "
            f"dated {bill_date.isoformat() if bill_date else '?'}.",
            f"Account {account_num}, Customer #{customer_num}.",
        ]
        if svc_addr:
            notes_parts.append(f"Service address: {svc_addr}.")
        notes_parts.append(f"Current billing: ${current_billing:,.2f}.")
        if prev_balance:
            notes_parts.append(
                f"Prior balance: ${prev_balance:,.2f} "
                f"(payments received: ${payments_rcvd:,.2f})."
            )
        if auto_pay:
            notes_parts.append(
                "*AUTOMATIC BILL PAY SCHEDULED* — mark Billed/Paid; "
                "do NOT cut a check."
            )
        notes = " ".join(notes_parts)

        month_label = bill_date.strftime("%b %Y") if bill_date else "?"
        category = "RV Park" if is_rv else "Utilities"
        po_title = (
            f"{month_label} - {category} - City of Lewiston "
            f"- Bill #{bill_num}"
        )

        return BillData(
            vendor_name="City of Lewiston",
            invoice_number=f"CityLew-{bill_num}",
            invoice_date=bill_date or _dt.date.today(),
            due_date=due_date,
            total=total,
            department_name="Board of Directors",
            po_title=po_title,
            notes=notes,
            lines=lines,
            already_paid=auto_pay,
            warnings=warnings,
        )


# -- Registry ---------------------------------------------------------------

VENDORS: list[Plugin] = [
    CityOfLewistonUtility(),
    # Future: AvistaUtility(), URMCashCarry(), ChubbStatement(), ...
]


def extract_bill(pdf_bytes):
    """Run plugin detection against raw PDF bytes. Returns (BillData,
    matched vendor name) or (None, '') if nothing matched."""
    text = pdf_to_text(pdf_bytes)
    for plugin in VENDORS:
        if plugin.detect(text):
            return plugin.extract(text), plugin.name
    return None, ""
