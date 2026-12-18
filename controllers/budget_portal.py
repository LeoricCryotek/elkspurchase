# -*- coding: utf-8 -*-
"""Officer budget page: /my/budget

HUMAN: Lodge officers (anyone whose contact holds a current officer position), Board members and
FRS users see the floor-approved budget for this lodge year, live: one bar per GL line, filled to
the share already used (Spent + PO encumbered + Requested), with the amount remaining. Grouped by
department; income lines show what has come in against what was budgeted. Read-only.

AI: data is read with sudo() after _elks_budget_viewer() passes; the numbers come from
elks.budget.line computes (actual_amount from elksfrs, encumbered/requested from elkspurchase),
so the page is as live as the ledger and the POs.
"""
import datetime

from odoo import http
from odoo.http import request
from odoo.addons.portal.controllers.portal import CustomerPortal

LIVE_STATES = ('floor_approved', 'submitted', 'board_approved')


def _elks_budget_viewer(user):
    if user._is_public():
        return False
    if not user.share and (user.has_group('elksfrs.group_elksfrs_user') or user.has_group('elkspurchase.group_elks_trustee')):
        return True
    partner = user.partner_id
    return bool('x_elks_officer_position' in partner._fields and partner.sudo().x_elks_officer_position)


def _current_budget(env):
    today = datetime.date.today()
    Budget = env['elks.budget'].sudo()
    for states in (LIVE_STATES, None):
        dom = [('fiscal_year_end', '>=', today)] + ([('state', 'in', states)] if states else [('state', '!=', 'rejected')])
        b = Budget.search(dom, order='fiscal_year_end asc, id desc', limit=1)
        if b:
            return b
    return Budget.search([('state', '!=', 'rejected')], order='fiscal_year_end desc', limit=1)


def _row(line):
    budget = line.amount or 0.0
    income = line.account_type == 'income'
    spent = line.actual_amount or 0.0
    enc = 0.0 if income else (line.encumbered_amount or 0.0)
    req = 0.0 if income else (line.requested_amount or 0.0)
    used = spent + enc + req
    pct = (used / budget * 100.0) if budget else (100.0 if used else 0.0)

    def w(x):
        return max(0.0, min(100.0, x / budget * 100.0)) if budget > 0 else 0.0
    return {
        'code': line.account_id.code or '', 'name': line.account_id.name or '', 'income': income,
        'budget': budget, 'spent': spent, 'encumbered': enc, 'requested': req, 'used': used,
        'remaining': budget - used, 'pct': pct,
        'w_spent': w(spent), 'w_enc': min(w(enc), 100.0 - w(spent)), 'w_req': min(w(req), max(0.0, 100.0 - w(spent) - w(enc))),
        'level': 'over' if pct > 100.0 else ('warn' if pct >= 90.0 else 'ok'),
    }


class ElksBudgetPortal(CustomerPortal):

    def _prepare_home_portal_values(self, counters):
        values = super()._prepare_home_portal_values(counters)
        if 'budget_lines' in counters:
            values['budget_lines'] = len(_current_budget(request.env).line_ids.filtered(lambda l: l.account_type != 'income' and l.amount)) \
                if _elks_budget_viewer(request.env.user) else 0
        return values

    @http.route(['/my/budget'], type='http', auth='user', website=True)
    def elks_budget(self, dept=None, show='expense', **kw):
        if not _elks_budget_viewer(request.env.user):
            return request.redirect('/my')
        budget = _current_budget(request.env)
        groups, totals = {}, {'budget': 0.0, 'used': 0.0}
        for line in budget.line_ids.sorted(lambda l: l.account_id.code or ''):
            if not line.account_id or not (line.amount or line.actual_amount):
                continue
            r = _row(line)
            if (show == 'income') != r['income']:
                continue
            d = line.department_id.name or 'Other'
            groups.setdefault(d, {'name': d, 'rows': [], 'budget': 0.0, 'used': 0.0})
            groups[d]['rows'].append(r)
            groups[d]['budget'] += r['budget']
            groups[d]['used'] += r['used']
            totals['budget'] += r['budget']
            totals['used'] += r['used']
        depts = sorted(groups.values(), key=lambda g: -g['budget'])
        for g in depts + [totals]:
            g['pct'] = (g['used'] / g['budget'] * 100.0) if g['budget'] else 0.0
            g['remaining'] = g['budget'] - g['used']
        values = self._prepare_portal_layout_values()
        values.update({
            'budget': budget, 'depts': [g for g in depts if not dept or g['name'] == dept], 'all_depts': [g['name'] for g in depts],
            'dept': dept, 'show': show, 'totals': totals, 'page_name': 'elks_budget',
            'as_of': datetime.datetime.now().strftime('%b %d, %Y'),
        })
        return request.render('elkspurchase.portal_elks_budget', values)
