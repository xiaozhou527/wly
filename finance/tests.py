from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from .forms import CategoryBudgetForm
from .models import Account, Budget, Category, CategoryBudget, ExpenseRecord, Family, FamilyMembership, IncomeRecord


class FinanceFeatureTests(TestCase):
    def setUp(self):
        self.admin_user = User.objects.create_user(username='admin', password='demo12345', first_name='管理员')
        self.member_user = User.objects.create_user(username='member', password='demo12345', first_name='普通成员')
        self.family = Family.objects.create(name='测试家庭', owner=self.admin_user, status='active')
        self.admin_membership = FamilyMembership.objects.create(
            family=self.family,
            user=self.admin_user,
            display_name='管理员',
            role='admin',
        )
        self.member_membership = FamilyMembership.objects.create(
            family=self.family,
            user=self.member_user,
            display_name='普通成员',
            role='member',
        )
        self.account = Account.objects.create(
            family=self.family,
            name='工商银行卡',
            account_type='bank',
            balance=Decimal('5000.00'),
        )
        self.food_category = Category.objects.create(family=self.family, name='餐饮', category_type='expense')
        self.travel_category = Category.objects.create(family=self.family, name='交通', category_type='expense')
        self.salary_category = Category.objects.create(family=self.family, name='工资', category_type='income')
        self.budget = Budget.objects.create(
            family=self.family,
            month=date(2026, 6, 1),
            total_budget=Decimal('1000.00'),
            warning_threshold=80,
        )

    def test_category_budget_form_rejects_allocations_above_total_budget(self):
        CategoryBudget.objects.create(budget=self.budget, category=self.food_category, amount=Decimal('800.00'))
        form = CategoryBudgetForm(
            data={'budget': self.budget.pk, 'category': self.travel_category.pk, 'amount': '300.00'},
            family=self.family,
        )
        self.assertFalse(form.is_valid())
        self.assertIn('分类预算合计不能超过该月份总预算。', form.non_field_errors())

    def test_member_only_sees_own_income_records(self):
        IncomeRecord.objects.create(
            family=self.family,
            member=self.admin_membership,
            category=self.salary_category,
            account=self.account,
            amount=Decimal('5000.00'),
            income_date=date(2026, 6, 5),
            note='管理员工资',
        )
        own_record = IncomeRecord.objects.create(
            family=self.family,
            member=self.member_membership,
            category=self.salary_category,
            account=self.account,
            amount=Decimal('3000.00'),
            income_date=date(2026, 6, 6),
            note='成员工资',
        )

        self.client.login(username='member', password='demo12345')
        response = self.client.get(reverse('income_list'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(response.context['records']), [own_record])
        self.assertContains(response, '成员工资')
        self.assertNotContains(response, '管理员工资')

    def test_member_cannot_submit_other_membership_in_income_form(self):
        self.client.login(username='member', password='demo12345')
        response = self.client.post(
            reverse('income_list'),
            {
                'member': self.admin_membership.pk,
                'category': self.salary_category.pk,
                'account': self.account.pk,
                'amount': '888.00',
                'income_date': '2026-06-08',
                'note': '尝试越权',
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(IncomeRecord.objects.filter(note='尝试越权').exists())
        self.assertIn('member', response.context['form'].errors)

    def test_member_cannot_open_settings_or_import_export(self):
        self.client.login(username='member', password='demo12345')
        settings_response = self.client.get(reverse('settings'), follow=True)
        import_response = self.client.get(reverse('import_export'), follow=True)

        self.assertEqual(settings_response.redirect_chain[-1][0], reverse('dashboard'))
        self.assertEqual(import_response.redirect_chain[-1][0], reverse('dashboard'))
        self.assertContains(settings_response, '当前页面仅家庭管理员可访问。')
        self.assertContains(import_response, '当前页面仅家庭管理员可访问。')

    def test_member_reports_hide_family_budget_data(self):
        CategoryBudget.objects.create(budget=self.budget, category=self.food_category, amount=Decimal('500.00'))
        ExpenseRecord.objects.create(
            family=self.family,
            member=self.member_membership,
            category=self.food_category,
            account=self.account,
            amount=Decimal('120.00'),
            expense_date=date(2026, 6, 11),
            is_shared=False,
            note='个人午餐',
        )

        self.client.login(username='member', password='demo12345')
        response = self.client.get(reverse('reports'))

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context['can_manage_family'])
        self.assertEqual(response.context['category_budget_items'], [])
        self.assertContains(response, '不包含全家预算、账户和其他成员数据')

    @patch('finance.views.plan_ai_chat_action')
    @patch('finance.views.build_ai_finance_context')
    def test_ai_chat_returns_plain_reply(self, mocked_context, mocked_plan):
        mocked_context.return_value = {'month': '2026-06'}
        mocked_plan.return_value = {
            'mode': 'reply',
            'reply': '你好，我可以帮你管理财务记录。',
            'provider': 'deepseek',
            'model': 'deepseek-v4-flash',
            'action': {},
        }

        self.client.login(username='member', password='demo12345')
        response = self.client.post(reverse('ai_chat'), {'message': '你能做什么？', 'history': '[]'})

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload['success'])
        self.assertEqual(payload['data']['mode'], 'reply')
        self.assertIn('财务记录', payload['data']['reply'])

    @patch('finance.views.plan_ai_chat_action')
    @patch('finance.views.build_ai_finance_context')
    def test_ai_chat_member_can_create_own_expense(self, mocked_context, mocked_plan):
        mocked_context.return_value = {'month': '2026-06'}
        mocked_plan.return_value = {
            'mode': 'action',
            'reply': '',
            'provider': 'deepseek',
            'model': 'deepseek-v4-flash',
            'action': {
                'entity': 'expense',
                'operation': 'create',
                'filters': {},
                'values': {
                    'amount': '35',
                    'date': '2026-06-12',
                    'category_name': '餐饮',
                    'account_name': '工商银行卡',
                    'note': '午饭',
                    'is_shared': False,
                },
            },
        }

        self.client.login(username='member', password='demo12345')
        response = self.client.post(reverse('ai_chat'), {'message': '新增今天午饭支出 35 元', 'history': '[]'})

        self.assertEqual(response.status_code, 200)
        self.assertTrue(ExpenseRecord.objects.filter(note='午饭', member=self.member_membership).exists())
        self.assertEqual(response.json()['data']['mode'], 'action')

    @patch('finance.views.plan_ai_chat_action')
    @patch('finance.views.build_ai_finance_context')
    def test_ai_chat_admin_can_create_budget(self, mocked_context, mocked_plan):
        mocked_context.return_value = {'month': '2026-06'}
        mocked_plan.return_value = {
            'mode': 'action',
            'reply': '',
            'provider': 'deepseek',
            'model': 'deepseek-v4-flash',
            'action': {
                'entity': 'budget',
                'operation': 'create',
                'filters': {},
                'values': {
                    'month': '2026-07',
                    'total_budget': '6000',
                    'warning_threshold': 85,
                },
            },
        }

        self.client.login(username='admin', password='demo12345')
        response = self.client.post(reverse('ai_chat'), {'message': '创建 2026-07 预算', 'history': '[]'})

        self.assertEqual(response.status_code, 200)
        self.assertTrue(Budget.objects.filter(family=self.family, month=date(2026, 7, 1)).exists())
        self.assertEqual(response.json()['data']['mode'], 'action')

    @patch('finance.views.plan_ai_chat_action')
    @patch('finance.views.build_ai_finance_context')
    def test_ai_chat_admin_can_infer_expense_category_type_from_message(self, mocked_context, mocked_plan):
        mocked_context.return_value = {'month': '2026-06'}
        mocked_plan.return_value = {
            'mode': 'action',
            'reply': '',
            'provider': 'deepseek',
            'model': 'deepseek-v4-flash',
            'action': {
                'entity': 'category',
                'operation': 'create',
                'filters': {},
                'values': {'name': '游戏'},
            },
        }

        self.client.login(username='admin', password='demo12345')
        response = self.client.post(reverse('ai_chat'), {'message': '添加一个支出分类：游戏', 'history': '[]'})

        self.assertEqual(response.status_code, 200)
        self.assertTrue(Category.objects.filter(family=self.family, name='游戏', category_type='expense').exists())
        self.assertEqual(response.json()['data']['mode'], 'action')

    @patch('finance.views.plan_ai_chat_action')
    @patch('finance.views.build_ai_finance_context')
    def test_ai_chat_admin_accepts_chinese_category_type_from_planner(self, mocked_context, mocked_plan):
        mocked_context.return_value = {'month': '2026-06'}
        mocked_plan.return_value = {
            'mode': 'action',
            'reply': '',
            'provider': 'deepseek',
            'model': 'deepseek-v4-flash',
            'action': {
                'entity': 'category',
                'operation': 'create',
                'filters': {},
                'values': {'name': '主机游戏', 'category_type': '支出'},
            },
        }

        self.client.login(username='admin', password='demo12345')
        response = self.client.post(reverse('ai_chat'), {'message': '添加一个支出分类：主机游戏', 'history': '[]'})

        self.assertEqual(response.status_code, 200)
        self.assertTrue(Category.objects.filter(family=self.family, name='主机游戏', category_type='expense').exists())

    @patch('finance.views.plan_ai_chat_action')
    @patch('finance.views.build_ai_finance_context')
    def test_ai_chat_member_cannot_operate_budget(self, mocked_context, mocked_plan):
        mocked_context.return_value = {'month': '2026-06'}
        mocked_plan.return_value = {
            'mode': 'action',
            'reply': '',
            'provider': 'deepseek',
            'model': 'deepseek-v4-flash',
            'action': {
                'entity': 'budget',
                'operation': 'update',
                'filters': {'month': '2026-06'},
                'values': {'total_budget': '3000'},
            },
        }

        self.client.login(username='member', password='demo12345')
        response = self.client.post(reverse('ai_chat'), {'message': '把预算改成 3000', 'history': '[]'})

        self.assertEqual(response.status_code, 503)
        self.assertIn('只允许操作自己的收入和支出', response.json()['message'])
