# -*- coding: utf-8 -*-
"""Budget encumbrance: purchase requests and POs hold budget money.

HUMAN: A GL line's budget is split four ways for the fiscal year (April 1 – March 31):
  Spent       posted FRS journal entries on the account (QuickBooks actuals, "Ordered" entries)
  Encumbered  Purchase Orders (Lodge Status "Purchase Order") not yet paid
  Requested   requisitions still in Requisition / Board / Floor: money held while it is voted on
  Remaining   Budgeted − Spent − Encumbered − Requested
A cancelled or rejected request releases its money. A PO counts as paid (moves from Encumbered to
Spent) once a posted FRS journal entry is linked to it (QuickBooks check matching), or its line is
marked Ordered, or it is a card purchase whose card statement PO is paid. Card statement POs never
count: the purchases on them already do. Only POs dated inside the budget's fiscal year count.

AI: elksfrs computes encumbered_amount / available_amount in _compute_encumbered (store=False);
this override replaces it and adds requested_amount. purchase.order._elks_budget_stage() decides
each PO's bucket; _elks_commitment_lines() feeds the Budget Status report.
"""
import datetime

from odoo import api, fields, models


class ElksBudgetLine(models.Model):
    _inherit = "elks.budget.line"

    requested_amount = fields.Monetary(
        "Requested", compute="_compute_encumbered", store=False,
        currency_field='currency_id',
        help="Held by purchase requests still in Requisition, Board or Floor. "
             "Released if the request is cancelled or rejected.",
    )
    committed_amount = fields.Monetary(
        "Spent + Committed", compute="_compute_encumbered", store=False,
        currency_field='currency_id',
        help="Spent + Encumbered + Requested.",
    )

    def _fiscal_window(self):
        self.ensure_one()
        fye = self.budget_id.fiscal_year_end
        if not fye:
            return None, None
        return datetime.date(fye.year - 1, 4, 1), fye

    def _elks_commitment_lines(self):
        """{'requested': po lines, 'encumbered': po lines} for this budget line"""
        self.ensure_one()
        POLine = self.env['purchase.order.line']
        out = {'requested': POLine, 'encumbered': POLine}
        start, end = self._fiscal_window()
        if not self.account_id or not start:
            return out
        lines = POLine.search([
            ('x_elks_account_id', '=', self.account_id.id),
            ('display_type', '=', False),
            ('order_id.state', '!=', 'cancel'),
            ('order_id.x_approval_state', '!=', 'rejected'),
            ('order_id.date_order', '>=', fields.Datetime.to_datetime(start)),
            ('order_id.date_order', '<', fields.Datetime.to_datetime(end + datetime.timedelta(days=1))),
        ])
        for ln in lines:
            stage = ln._elks_budget_stage()
            if stage:
                out[stage] |= ln
        return out

    @api.depends("amount", "budget_id")
    def _compute_encumbered(self):
        for line in self:
            parts = line._elks_commitment_lines() if line.account_id else {}
            req = sum(parts['requested'].mapped('price_subtotal')) if parts else 0.0
            enc = sum(parts['encumbered'].mapped('price_subtotal')) if parts else 0.0
            line.requested_amount = req
            line.encumbered_amount = enc
            line.committed_amount = line.actual_amount + enc + req
            line.available_amount = line.amount - line.actual_amount - enc - req
