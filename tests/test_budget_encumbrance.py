# -*- coding: utf-8 -*-
"""Youth fund $1,000; a $500 request holds $500 (Requested), the PO holds it (Encumbered),
paying it moves it to Spent, cancelling releases it."""
import datetime

from odoo.tests.common import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestBudgetEncumbrance(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.youth = cls.env['elks.account'].create({
            'code': 'T93110', 'name': 'Test Youth Programs', 'account_type': 'expense', 'is_header': False})
        cls.cash = cls.env['elks.account'].search([('code', '=', '10101')], limit=1) or cls.env['elks.account'].create({
            'code': '10101', 'name': 'Cash', 'account_type': 'bank', 'is_header': False})
        cls.budget = cls.env['elks.budget'].create({'fiscal_year_end': '2027-03-31', 'line_ids': [
            (0, 0, {'account_id': cls.youth.id, 'amount': 1000})]})
        cls.bl = cls.budget.line_ids
        cls.vendor = cls.env['res.partner'].create({'name': 'Test Youth Vendor', 'supplier_rank': 1})
        cls.product = cls.env['product.product'].create({'name': 'Youth supplies', 'type': 'consu'})

    def _po(self, amount=500.0, when=datetime.datetime(2026, 11, 1)):
        return self.env['purchase.order'].create({
            'partner_id': self.vendor.id, 'date_order': when,
            'order_line': [(0, 0, {'product_id': self.product.id, 'name': 'Youth supplies', 'product_qty': 1,
                                   'price_unit': amount, 'x_elks_account_id': self.youth.id, 'date_planned': when})],
        })

    def _split(self):
        self.bl.invalidate_recordset()
        return (self.bl.actual_amount, self.bl.encumbered_amount, self.bl.requested_amount, self.bl.available_amount)

    def test_request_po_paid(self):
        po = self._po()
        self.assertEqual(self._split(), (0, 0, 500, 500), "a requisition holds the money as Requested")
        po.x_approval_state = 'board'
        self.assertEqual(self._split(), (0, 0, 500, 500), "still held while the Board / Floor vote")
        po.x_approval_state = 'approved'
        self.assertEqual(self._split(), (0, 500, 0, 500), "the PO claims it: Encumbered")
        line = po.order_line
        line.invalidate_recordset()
        self.assertEqual(line.x_budget_available, 1000, "a line doesn't count against itself")
        self.assertFalse(line.x_over_budget)
        entry = self.env['elks.journal.entry'].create({
            'entry_number': 'T-ENC-1', 'date': datetime.date(2026, 11, 10), 'purchase_id': po.id,
            'line_ids': [(0, 0, {'account_id': self.youth.id, 'debit': 500.0, 'credit': 0.0}),
                         (0, 0, {'account_id': self.cash.id, 'debit': 0.0, 'credit': 500.0})]})
        entry.action_post()
        self.assertEqual(self._split(), (500, 0, 0, 500), "paid: Spent, no longer Encumbered (not counted twice)")

    def test_cancel_and_reject_release(self):
        po = self._po()
        po.x_approval_state = 'approved'
        self.assertEqual(self._split()[3], 500)
        po.button_cancel()
        self.assertEqual(self._split(), (0, 0, 0, 1000), "cancelled: released")
        po2 = self._po(300)
        po2.x_approval_state = 'rejected'
        self.assertEqual(self._split(), (0, 0, 0, 1000), "rejected: released")

    def test_other_fiscal_year_ignored(self):
        self._po(when=datetime.datetime(2026, 2, 1))  # lodge year 2025-26
        self.assertEqual(self._split(), (0, 0, 0, 1000))

    def test_over_budget_line(self):
        self._po(800)
        po = self._po(400)
        line = po.order_line
        line.invalidate_recordset()
        self.assertEqual(line.x_budget_available, 200, "$1,000 − $800 held by the other request")
        self.assertTrue(line.x_over_budget, "$400 against $200 left after the $800 request")

    def test_report_renders(self):
        po = self._po()
        po.x_approval_state = 'approved'
        html = self.env['ir.actions.report']._render_qweb_html('elkspurchase.report_budget_status', self.budget.ids)[0]
        html = html.decode() if isinstance(html, bytes) else html
        for text in ('Budget Status', 'T93110', 'Encumbered (PO)', '$500.00', '$1,000.00'):
            self.assertIn(text, html)


@tagged('post_install', '-at_install')
class TestPoNeverDeleted(TransactionCase):

    def test_unlink_blocked(self):
        from odoo.exceptions import UserError
        vendor = self.env['res.partner'].create({'name': 'Test Keep Vendor'})
        po = self.env['purchase.order'].create({'partner_id': vendor.id})
        po.button_cancel()
        with self.assertRaises(UserError):
            po.unlink()
        self.assertTrue(po.exists())


@tagged('post_install', '-at_install')
class TestBudgetPortalRows(TransactionCase):

    def test_row_bar(self):
        """$10,000 bar supplies with $5,679.98 spent → bar 56.8% full, $4,320.02 left"""
        from odoo.addons.elksfrs.controllers.budget_portal import _row
        acct = self.env['elks.account'].create({'code': 'T40226', 'name': 'Test Bar Supplies', 'account_type': 'expense', 'is_header': False})
        budget = self.env['elks.budget'].create({'fiscal_year_end': '2027-03-31', 'line_ids': [(0, 0, {'account_id': acct.id, 'amount': 10000})]})
        line = budget.line_ids
        cash = self.env['elks.account'].search([('code', '=', '10101')], limit=1) or self.env['elks.account'].create({
            'code': '10101', 'name': 'Cash', 'account_type': 'bank', 'is_header': False})
        entry = self.env['elks.journal.entry'].create({
            'entry_number': 'T-PORTAL-1', 'date': datetime.date(2026, 11, 10),
            'line_ids': [(0, 0, {'account_id': acct.id, 'debit': 5679.98, 'credit': 0.0}),
                         (0, 0, {'account_id': cash.id, 'debit': 0.0, 'credit': 5679.98})]})
        entry.action_post()
        line.invalidate_recordset()
        r = _row(line)
        self.assertAlmostEqual(r['pct'], 56.7998, places=3)
        self.assertAlmostEqual(r['w_spent'], 56.7998, places=3)
        self.assertAlmostEqual(r['remaining'], 4320.02, places=2)
        self.assertEqual(r['level'], 'ok')

    def test_page_renders_for_admin(self):
        from odoo.addons.elksfrs.controllers.budget_portal import _elks_budget_viewer
        self.assertTrue(_elks_budget_viewer(self.env.ref('base.user_admin')))
        portal = self.env['res.users'].create({'name': 'Test Portal', 'login': 'tportal@example.com', 'group_ids': [(6, 0, [self.env.ref('base.group_portal').id])]})
        self.assertFalse(_elks_budget_viewer(portal))


@tagged('post_install', '-at_install')
class TestBudgetSections(TransactionCase):

    def test_sections_and_report(self):
        A = self.env['elks.account']
        D = self.env['elks.department']
        bar = D.search([('name', '=', 'Bar')], limit=1) or D.create({'name': 'Bar'})
        food = D.search([('name', '=', 'Food Service')], limit=1) or D.create({'name': 'Food Service'})
        sup = A.create({'code': 'T40226', 'name': 'Bar Supplies Other', 'account_type': 'expense', 'is_header': False, 'department_id': bar.id})
        snack = A.create({'code': 'T40220', 'name': 'Snack Bar Purchases', 'account_type': 'expense', 'is_header': False, 'department_id': bar.id})
        kit = A.create({'code': 'T50205', 'name': 'Food Purchases', 'account_type': 'expense', 'is_header': False, 'department_id': food.id})
        self.assertEqual((sup.x_report_section, snack.x_report_section, kit.x_report_section), ('lounge', 'antlers', 'kitchen'))
        kit.x_report_section = 'house'  # a hand-set section sticks
        self.assertEqual(kit.x_report_section, 'house')
        budget = self.env['elks.budget'].create({'fiscal_year_end': '2027-03-31', 'line_ids': [
            (0, 0, {'account_id': sup.id, 'amount': 10000}), (0, 0, {'account_id': snack.id, 'amount': 2000})]})
        rep = budget._elks_section_report(['antlers'], ('expense',))
        self.assertEqual([g['key'] for g in rep['expense']], ['antlers'])
        self.assertEqual(rep['totals']['expense']['budget'], 2000)
        html = self.env['ir.actions.report']._render_qweb_html(
            'elksfrs.action_report_budget_sections', budget.ids, data={'sections': ['lounge'], 'kinds': ['expense']})[0]
        html = html.decode() if isinstance(html, bytes) else html
        for text in ('Lounge', 'Bar Supplies Other', '$10,000.00', 'Encumbered'):
            self.assertIn(text, html)
        self.assertNotIn('Snack Bar Purchases', html)
        wiz = self.env['elks.budget.report.wizard'].create({'budget_id': budget.id, 'sec_antlers': True})
        act = wiz.with_context(discard_logo_check=True).action_print()  # skip the 'set up your layout' step of a fresh DB
        self.assertEqual(act['data']['sections'], ['antlers'])


@tagged('post_install', '-at_install')
class TestPoArchive(TransactionCase):

    def test_only_cancelled_archive(self):
        from odoo.exceptions import UserError
        po = self.env['purchase.order'].create({'partner_id': self.env['res.partner'].create({'name': 'Arch V'}).id})
        with self.assertRaises(UserError):
            po.action_archive()
        po.button_cancel()
        po.action_archive()
        self.assertFalse(po.active)
        self.assertTrue(po.exists(), 'archived, not deleted')
        self.assertIn(po, self.env['purchase.order'].with_context(active_test=False).search([('id', '=', po.id)]))


@tagged('post_install', '-at_install')
class TestPortalEncumbered(TransactionCase):

    def test_encumbered_on_page_rows(self):
        """an approved, unpaid PO shows as Encumbered on the officers' page"""
        from odoo.addons.elksfrs.models.budget_sections import elks_budget_row
        acct = self.env['elks.account'].create({'code': 'T40227', 'name': 'Enc Test', 'account_type': 'expense', 'is_header': False})
        budget = self.env['elks.budget'].create({'fiscal_year_end': '2027-03-31', 'line_ids': [(0, 0, {'account_id': acct.id, 'amount': 1000})]})
        po = self.env['purchase.order'].create({'partner_id': self.env['res.partner'].create({'name': 'Enc V'}).id,
            'date_order': '2026-11-01 12:00:00',
            'order_line': [(0, 0, {'product_id': self.env['product.product'].create({'name': 'X', 'type': 'consu'}).id, 'name': 'X',
                                   'product_qty': 1, 'price_unit': 250.0, 'x_elks_account_id': acct.id, 'date_planned': '2026-11-01 12:00:00'})]})
        po.x_approval_state = 'approved'
        line = budget.line_ids
        line.invalidate_recordset()
        r = elks_budget_row(line)
        self.assertEqual(r['encumbered'], 250.0)
        self.assertAlmostEqual(r['w_enc'], 25.0)
        self.assertEqual(r['remaining'], 750.0)
        rep = budget._elks_section_report(None, ('expense',))
        self.assertEqual(rep['totals']['expense']['encumbered'], 250.0)
