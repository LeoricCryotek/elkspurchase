# -*- coding: utf-8 -*-
"""
Elks Bill PDF Import Wizard

Lets a Purchase Manager upload a vendor invoice PDF; the wizard runs the
plugin-based extractor (`models.bill_extractor`), previews the extracted
fields, and creates a draft purchase.order with lines on confirmation.

Idempotency is handled at write-time: the invoice_number is stored in the new
PO's notes and `x_source_invoice_number` so re-importing the same PDF is a
no-op (the wizard refuses to create a second PO with a duplicate number).
"""
import base64
import logging

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from ..models.bill_extractor import extract_bill

_logger = logging.getLogger(__name__)


class ElksBillPdfWizard(models.TransientModel):
    _name = "elks.bill.pdf.wizard"
    _description = "Import a vendor bill PDF into a draft Requisition"

    # ------------------------------------------------------------------
    # Step 1: upload
    # ------------------------------------------------------------------
    pdf_file = fields.Binary(string="Bill PDF", required=True, attachment=True)
    pdf_filename = fields.Char(string="Filename")

    state = fields.Selection(
        [
            ("upload", "Upload PDF"),
            ("preview", "Preview"),
            ("done", "Done"),
        ],
        default="upload",
        required=True,
    )

    # ------------------------------------------------------------------
    # Step 2: preview — populated by _onchange_pdf_file / action_extract
    # ------------------------------------------------------------------
    matched_plugin = fields.Char(string="Detected vendor format", readonly=True)
    vendor_name = fields.Char(string="Vendor", readonly=True)
    partner_id = fields.Many2one(
        "res.partner", string="Odoo Vendor",
        domain=[("supplier_rank", ">", 0)],
        help="Matched automatically from the detected vendor name; "
             "override if the extractor guessed wrong.",
    )
    invoice_number = fields.Char(string="Invoice #", readonly=True)
    invoice_date = fields.Date(string="Invoice Date", readonly=True)
    due_date = fields.Date(string="Due Date", readonly=True)
    total_amount = fields.Monetary(string="Total", readonly=True,
                                    currency_field="currency_id")
    currency_id = fields.Many2one(
        "res.currency",
        default=lambda self: self.env.company.currency_id,
    )
    po_title = fields.Char(string="Requisition Title")
    department_id = fields.Many2one(
        "hr.department", string="Requesting Department",
    )
    notes_preview = fields.Text(string="Notes", readonly=False)
    already_paid = fields.Boolean(
        string="Already Paid",
        help="Checked when the invoice shows it was ACH-debited or paid at "
             "pickup. The created PO will be flagged so the Treasurer marks "
             "it Billed/Paid without cutting a check.",
    )
    warnings = fields.Text(string="Warnings", readonly=True)

    line_ids = fields.One2many(
        "elks.bill.pdf.wizard.line", "wizard_id",
        string="Lines",
    )

    # ------------------------------------------------------------------
    # Step 3: result
    # ------------------------------------------------------------------
    created_po_id = fields.Many2one("purchase.order", readonly=True)

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------
    def action_extract(self):
        """Run the extractor and populate the preview fields."""
        self.ensure_one()
        if not self.pdf_file:
            raise UserError(_("Attach a PDF first."))
        try:
            pdf_bytes = base64.b64decode(self.pdf_file)
        except Exception as exc:
            raise UserError(_("The uploaded file is not a valid PDF.")) from exc

        bill, matched = extract_bill(pdf_bytes)
        if bill is None:
            raise UserError(_(
                "No vendor plugin recognized this PDF.\n\n"
                "Supported vendors are listed in the "
                "elkspurchase.bill_extractor module. Add a new Plugin "
                "subclass to extend coverage."
            ))

        # Find the matching res.partner by display name
        partner = self.env["res.partner"].search(
            [
                ("name", "=", bill.vendor_name),
                ("supplier_rank", ">", 0),
            ],
            limit=1,
        )
        department = self.env["hr.department"].search(
            [("display_name", "=", bill.department_name)],
            limit=1,
        )

        self.write(
            {
                "state": "preview",
                "matched_plugin": matched,
                "vendor_name": bill.vendor_name,
                "partner_id": partner.id if partner else False,
                "invoice_number": bill.invoice_number,
                "invoice_date": bill.invoice_date,
                "due_date": bill.due_date,
                "total_amount": bill.total,
                "po_title": bill.po_title,
                "department_id": department.id if department else False,
                "notes_preview": bill.notes,
                "already_paid": bill.already_paid,
                "warnings": "\n".join(bill.warnings) if bill.warnings else "",
                "line_ids": [
                    (
                        0, 0,
                        {
                            "description": line.description,
                            "qty": line.qty,
                            "price": line.price,
                            "gl_code": line.gl_code,
                        },
                    )
                    for line in bill.lines
                ],
            }
        )

        return {
            "type": "ir.actions.act_window",
            "res_model": "elks.bill.pdf.wizard",
            "res_id": self.id,
            "view_mode": "form",
            "target": "new",
        }

    def action_create_po(self):
        """Create the draft purchase.order and optionally mark it billed."""
        self.ensure_one()
        if self.state != "preview":
            raise UserError(_("Run Extract first."))
        if not self.partner_id:
            raise UserError(_(
                "No matching Odoo vendor. Create or select a vendor in the "
                "preview before creating the PO."
            ))
        if not self.line_ids:
            raise UserError(_("Cannot create a PO with no lines."))

        # Idempotency — refuse duplicates by invoice_number in notes
        existing = self.env["purchase.order"].search(
            [("notes", "ilike", self.invoice_number)],
            limit=1,
        )
        if existing:
            raise UserError(_(
                "A PO already references invoice %(inv)s: %(po)s. "
                "Open that PO and update it instead of creating a duplicate.",
                inv=self.invoice_number,
                po=existing.name,
            ))

        # Resolve GL codes → elks.account records
        order_lines = []
        for line in self.line_ids:
            gl = self.env["elks.account"].search(
                [("code", "=", line.gl_code)], limit=1,
            )
            if not gl:
                raise UserError(_(
                    "GL code %(code)s does not exist on any elks.account. "
                    "Fix the line before creating the PO.",
                    code=line.gl_code,
                ))
            order_lines.append(
                (
                    0, 0,
                    {
                        "name": line.description,
                        "product_qty": line.qty,
                        "price_unit": line.price,
                        "x_elks_account_id": gl.id,
                        "date_planned": self.invoice_date or fields.Date.today(),
                        # Set a generic product; staff can refine after import
                        "product_id": self._default_product().id,
                    },
                )
            )

        po_vals = {
            "partner_id": self.partner_id.id,
            "date_order": fields.Datetime.now(),
            "x_requisition_title": self.po_title or "",
            "x_requesting_department_id": self.department_id.id,
            "x_approval_state": "draft",
            "notes": (self.notes_preview or "")
            + f"\n\n[Source invoice: {self.invoice_number}]",
            "order_line": order_lines,
        }
        po = self.env["purchase.order"].create(po_vals)

        # Post a chatter note with the PDF attached
        attachment = self.env["ir.attachment"].create(
            {
                "name": self.pdf_filename or "bill.pdf",
                "res_model": "purchase.order",
                "res_id": po.id,
                "type": "binary",
                "datas": self.pdf_file,
                "mimetype": "application/pdf",
            }
        )
        po.message_post(
            body=_(
                "Imported from bill PDF via the PDF Import Wizard. "
                "Vendor plugin: <b>%(plugin)s</b>. "
                "Invoice: <b>%(inv)s</b>."
            ) % {
                "plugin": self.matched_plugin,
                "inv": self.invoice_number,
            },
            attachment_ids=[attachment.id],
        )

        if self.already_paid:
            po.message_post(body=_(
                "⚠ Invoice indicates it is already paid "
                "(auto-pay / card at pickup / ACH debit). "
                "Mark Billed/Paid rather than cutting a check."
            ))

        self.write({"state": "done", "created_po_id": po.id})

        return {
            "type": "ir.actions.act_window",
            "res_model": "purchase.order",
            "res_id": po.id,
            "view_mode": "form",
            "target": "current",
        }

    def action_open_po(self):
        self.ensure_one()
        if not self.created_po_id:
            raise UserError(_("No PO created yet."))
        return {
            "type": "ir.actions.act_window",
            "res_model": "purchase.order",
            "res_id": self.created_po_id.id,
            "view_mode": "form",
            "target": "current",
        }

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _default_product(self):
        """Return (or create) a Miscellaneous Purchase product.

        The Elks workflow prefers free-text PO lines; `product_id` is still
        a required FK on purchase.order.line so we keep a placeholder.
        """
        prod = self.env["product.product"].search(
            [("default_code", "=", "MISC-PURCHASE")], limit=1,
        )
        if prod:
            return prod
        return self.env["product.product"].create({
            "name": "Miscellaneous Purchase",
            "default_code": "MISC-PURCHASE",
            "type": "service",
            "purchase_ok": True,
            "sale_ok": False,
        })


class ElksBillPdfWizardLine(models.TransientModel):
    _name = "elks.bill.pdf.wizard.line"
    _description = "Preview line item from the bill PDF wizard"

    wizard_id = fields.Many2one(
        "elks.bill.pdf.wizard", required=True, ondelete="cascade",
    )
    description = fields.Char(required=True)
    qty = fields.Float(default=1.0)
    price = fields.Float()
    gl_code = fields.Char(
        string="GL Code",
        help="e.g. 30260 for Utilities. Must match an existing "
             "elks.account.code.",
    )
