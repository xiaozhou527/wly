from django import forms
from django.contrib.auth.forms import AuthenticationForm, UserCreationForm
from django.contrib.auth.models import User
from django.db.models import Sum

from .models import Account, Budget, Category, CategoryBudget, ExpenseRecord, Family, FamilyMembership, IncomeRecord


class StyledFormMixin:
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            if isinstance(field.widget, forms.CheckboxInput):
                field.widget.attrs.setdefault('class', 'form-check-input')
            elif isinstance(field.widget, (forms.Select, forms.SelectMultiple)):
                field.widget.attrs.setdefault('class', 'form-select')
            else:
                field.widget.attrs.setdefault('class', 'form-control')


class LoginForm(StyledFormMixin, AuthenticationForm):
    username = forms.CharField(label='账号')
    password = forms.CharField(label='密码', widget=forms.PasswordInput)


class RegisterForm(StyledFormMixin, UserCreationForm):
    first_name = forms.CharField(label='姓名', max_length=30)

    class Meta:
        model = User
        fields = ('username', 'first_name', 'password1', 'password2')
        labels = {
            'username': '登录账号',
            'password1': '密码',
            'password2': '确认密码',
        }


class FamilyForm(StyledFormMixin, forms.ModelForm):
    class Meta:
        model = Family
        fields = ('name', 'status')
        labels = {'name': '家庭名称', 'status': '状态'}


class MembershipForm(StyledFormMixin, forms.ModelForm):
    username = forms.CharField(label='成员账号', help_text='先注册账号，再加入家庭')

    class Meta:
        model = FamilyMembership
        fields = ('display_name', 'role', 'is_active')
        labels = {'display_name': '成员姓名', 'role': '成员角色', 'is_active': '是否启用'}

    def clean_username(self):
        username = self.cleaned_data['username']
        try:
            self.user_instance = User.objects.get(username=username)
        except User.DoesNotExist as exc:
            raise forms.ValidationError('该账号不存在，请先注册后再加入家庭。') from exc
        return username


class AccountForm(StyledFormMixin, forms.ModelForm):
    class Meta:
        model = Account
        fields = ('name', 'account_type', 'balance', 'is_active')
        labels = {'name': '账户名称', 'account_type': '账户类型', 'balance': '当前余额', 'is_active': '是否启用'}


class CategoryForm(StyledFormMixin, forms.ModelForm):
    class Meta:
        model = Category
        fields = ('name', 'category_type')
        labels = {'name': '分类名称', 'category_type': '分类类型'}


class BudgetForm(StyledFormMixin, forms.ModelForm):
    month = forms.DateField(label='预算月份', widget=forms.DateInput(attrs={'type': 'date'}))

    class Meta:
        model = Budget
        fields = ('month', 'total_budget', 'warning_threshold')
        labels = {'total_budget': '月总预算', 'warning_threshold': '预警阈值(%)'}


class CategoryBudgetForm(StyledFormMixin, forms.ModelForm):
    class Meta:
        model = CategoryBudget
        fields = ('budget', 'category', 'amount')
        labels = {
            'budget': '预算月份',
            'category': '支出分类',
            'amount': '分类预算金额',
        }

    def __init__(self, *args, family=None, **kwargs):
        super().__init__(*args, **kwargs)
        if family:
            self.fields['budget'].queryset = family.budgets.order_by('-month')
            self.fields['category'].queryset = family.categories.filter(category_type='expense').order_by('name')

    def clean(self):
        cleaned_data = super().clean()
        budget = cleaned_data.get('budget')
        category = cleaned_data.get('category')
        amount = cleaned_data.get('amount')

        if budget and category and budget.family_id != category.family_id:
            raise forms.ValidationError('预算月份和分类必须属于同一个家庭。')

        if category and category.category_type != 'expense':
            raise forms.ValidationError('分类预算只能配置给支出分类。')

        if budget and amount is not None:
            existing_total = budget.category_budgets.exclude(pk=self.instance.pk).aggregate(total=Sum('amount'))['total'] or 0
            if existing_total + amount > budget.total_budget:
                raise forms.ValidationError('分类预算合计不能超过该月份总预算。')

        return cleaned_data


class BaseRecordForm(StyledFormMixin):
    def __init__(self, *args, family=None, current_membership=None, can_manage_family=True, **kwargs):
        super().__init__(*args, **kwargs)
        if family:
            memberships = family.memberships.filter(is_active=True)
            categories = family.categories.filter(category_type=self.category_type)
            accounts = family.accounts.filter(is_active=True)

            if current_membership and not can_manage_family:
                memberships = memberships.filter(pk=current_membership.pk)

            self.fields['member'].queryset = memberships
            self.fields['category'].queryset = categories
            self.fields['account'].queryset = accounts

            if current_membership and not can_manage_family:
                self.fields['member'].initial = current_membership
                self.fields['member'].widget = forms.HiddenInput()


class IncomeRecordForm(BaseRecordForm, forms.ModelForm):
    category_type = 'income'
    income_date = forms.DateField(label='收入日期', widget=forms.DateInput(attrs={'type': 'date'}))

    class Meta:
        model = IncomeRecord
        fields = ('member', 'category', 'account', 'amount', 'income_date', 'note')
        labels = {
            'member': '所属成员',
            'category': '收入分类',
            'account': '收款账户',
            'amount': '金额',
            'note': '备注',
        }


class ExpenseRecordForm(BaseRecordForm, forms.ModelForm):
    category_type = 'expense'
    expense_date = forms.DateField(label='支出日期', widget=forms.DateInput(attrs={'type': 'date'}))

    class Meta:
        model = ExpenseRecord
        fields = ('member', 'category', 'account', 'amount', 'expense_date', 'is_shared', 'note')
        labels = {
            'member': '所属成员',
            'category': '支出分类',
            'account': '支付账户',
            'amount': '金额',
            'is_shared': '是否公共支出',
            'note': '备注',
        }
