# -*- coding: utf-8 -*-
"""Budget Status report (printable): per GL — Budgeted, Spent, Encumbered (open POs), Requested
(pending requests), Remaining — grouped by department, with the open POs and requests listed under
each GL, and GLs that have commitments but no budget line. Expense and COGS accounts only."""
import datetime

from odoo import api, fields, models

STAGE_LABEL = {'draft': 'Requisition', 'board': 'Board', 'floor': 'Floor', 'approved': 'Purchase Order'}


class BudgetStatusReport(models.AbstractModel):
    _name = "report.elkspurchase.report_budget_status"
    _description = "Budget Status (Spent, Encumbered, Requested)"

    def _detail(self, polines, stage):
        rows = []
        for ln in polines.sorted(lambda l: (l.order_id.date_order or datetime.datetime.min, l.order_id.name)):
            po = ln.order_id
            rows.append({
                'po': po.name, 'vendor': po.partner_id.display_name or '', 'date': po.date_order and po.date_order.date(),
                'stage': 'Encumbered (PO)' if stage == 'encumbered' else f"Requested ({STAGE_LABEL.get(po.x_approval_state, po.x_approval_state)})",
                'item': (ln.name or '').split('\n')[0][:70], 'amount': ln.price_subtotal,
            })
        return rows

    def _budget_rows(self, budget, with_detail):
        lines = budget.line_ids.filtered(lambda l: l.account_id.account_type in ('expense', 'cogs'))
        depts = {}
        for bl in lines.sorted(lambda l: (l.department_id.name or 'zzz', l.account_code or '')):
            parts = bl._elks_commitment_lines()
            row = {
                'code': bl.account_code or '', 'account': bl.account_id.name or '', 'budget': bl.amount,
                'spent': bl.actual_amount, 'encumbered': bl.encumbered_amount, 'requested': bl.requested_amount,
                'remaining': bl.available_amount,
                'pct': ((bl.actual_amount + bl.encumbered_amount + bl.requested_amount) / bl.amount * 100) if bl.amount else 0.0,
                'detail': (self._detail(parts['encumbered'], 'encumbered') + self._detail(parts['requested'], 'requested'))
                          if with_detail else [],
            }
            if not any(row[k] for k in ('budget', 'spent', 'encumbered', 'requested')):
                continue
            depts.setdefault(bl.department_id.name or 'No department', []).append(row)
        groups = []
        for name, rows in depts.items():
            tot = {k: sum(r[k] for r in rows) for k in ('budget', 'spent', 'encumbered', 'requested', 'remaining')}
            groups.append({'name': name, 'rows': rows, 'total': tot})
        grand = {k: sum(g['total'][k] for g in groups) for k in ('budget', 'spent', 'encumbered', 'requested', 'remaining')}
        return groups, grand

    def _unbudgeted(self, budget):
        """commitments on GL accounts with no line in this budget"""
        fye = budget.fiscal_year_end
        if not fye:
            return []
        start = datetime.date(fye.year - 1, 4, 1)
        budgeted = budget.line_ids.mapped('account_id').ids
        pol = self.env['purchase.order.line'].search([
            ('display_type', '=', False), ('order_id.state', '!=', 'cancel'),
            ('order_id.x_approval_state', '!=', 'rejected'),
            ('order_id.date_order', '>=', fields.Datetime.to_datetime(start)),
            ('order_id.date_order', '<', fields.Datetime.to_datetime(fye + datetime.timedelta(days=1))),
            '|', ('x_elks_account_id', '=', False), ('x_elks_account_id', 'not in', budgeted),
        ])
        acc = {}
        for ln in pol:
            stage = ln._elks_budget_stage()
            if not stage:
                continue
            key = ln.x_elks_account_id.display_name or 'No GL account on the line'
            r = acc.setdefault(key, {'account': key, 'encumbered': 0.0, 'requested': 0.0, 'pos': set()})
            r[stage] += ln.price_subtotal
            r['pos'].add(ln.order_id.name)
        return [dict(r, pos=', '.join(sorted(r['pos']))) for r in sorted(acc.values(), key=lambda r: r['account'])]

    @api.model
    def _get_report_values(self, docids, data=None):
        docs = self.env['elks.budget'].browse(docids)
        with_detail = not (data or {}).get('summary_only')
        settings = self.env['elks.lodge.settings'].sudo().search([], limit=1) if 'elks.lodge.settings' in self.env else False
        out = {}
        for b in docs:
            groups, grand = self._budget_rows(b, with_detail)
            out[b.id] = {'groups': groups, 'grand': grand, 'unbudgeted': self._unbudgeted(b)}
        return {
            'doc_ids': docids, 'doc_model': 'elks.budget', 'docs': docs, 'status': out,
            'lodge': (settings and getattr(settings, 'name', False)) or self.env.company.name,
            'printed': fields.Datetime.context_timestamp(self, fields.Datetime.now()),
        }
