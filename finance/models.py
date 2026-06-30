from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.db import models
from django.db.models import Sum
from django.utils import timezone


class TimeStampedModel(models.Model):
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class Family(TimeStampedModel):
    STATUS_CHOICES = (
        ('active', '启用中'),
        ('inactive', '已停用'),
    )

    name = models.CharField('家庭名称', max_length=100)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='owned_families',
        verbose_name='创建人',
    )
    status = models.CharField('家庭状态', max_length=20, choices=STATUS_CHOICES, default='active')

    class Meta:
        verbose_name = '家庭'
        verbose_name_plural = '家庭'

    def __str__(self):
        return self.name

    @property
    def total_balance(self):
        return self.accounts.filter(is_active=True).aggregate(total=Sum('balance'))['total'] or Decimal('0')


class FamilyMembership(TimeStampedModel):
    ROLE_CHOICES = (
        ('admin', '家庭管理员'),
        ('member', '普通成员'),
    )

    family = models.ForeignKey(Family, on_delete=models.CASCADE, related_name='memberships', verbose_name='所属家庭')
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='family_memberships',
        verbose_name='用户',
    )
    display_name = models.CharField('成员姓名', max_length=50)
    role = models.CharField('成员角色', max_length=20, choices=ROLE_CHOICES, default='member')
    is_active = models.BooleanField('是否启用', default=True)

    class Meta:
        verbose_name = '家庭成员'
        verbose_name_plural = '家庭成员'
        unique_together = ('family', 'user')

    def __str__(self):
        return f'{self.display_name} - {self.family.name}'


class Category(TimeStampedModel):
    TYPE_CHOICES = (
        ('income', '收入'),
        ('expense', '支出'),
    )

    family = models.ForeignKey(Family, on_delete=models.CASCADE, related_name='categories', verbose_name='所属家庭')
    name = models.CharField('分类名称', max_length=50)
    category_type = models.CharField('分类类型', max_length=20, choices=TYPE_CHOICES)

    class Meta:
        verbose_name = '分类'
        verbose_name_plural = '分类'
        unique_together = ('family', 'name', 'category_type')

    def __str__(self):
        return f'{self.get_category_type_display()} - {self.name}'


class Account(TimeStampedModel):
    ACCOUNT_TYPE_CHOICES = (
        ('cash', '现金'),
        ('bank', '银行卡'),
        ('wechat', '微信'),
        ('alipay', '支付宝'),
        ('other', '其他'),
    )

    family = models.ForeignKey(Family, on_delete=models.CASCADE, related_name='accounts', verbose_name='所属家庭')
    name = models.CharField('账户名称', max_length=50)
    account_type = models.CharField('账户类型', max_length=20, choices=ACCOUNT_TYPE_CHOICES, default='bank')
    balance = models.DecimalField('当前余额', max_digits=12, decimal_places=2, default=0)
    is_active = models.BooleanField('是否启用', default=True)

    class Meta:
        verbose_name = '账户'
        verbose_name_plural = '账户'

    def __str__(self):
        return self.name


class Budget(TimeStampedModel):
    family = models.ForeignKey(Family, on_delete=models.CASCADE, related_name='budgets', verbose_name='所属家庭')
    month = models.DateField('所属月份')
    total_budget = models.DecimalField('总预算', max_digits=12, decimal_places=2)
    warning_threshold = models.PositiveIntegerField('预警阈值(%)', default=80)

    class Meta:
        verbose_name = '预算'
        verbose_name_plural = '预算'
        unique_together = ('family', 'month')

    def __str__(self):
        return f'{self.family.name} - {self.month:%Y-%m}'

    @property
    def spent_amount(self):
        start = self.month.replace(day=1)
        next_month = (start.replace(day=28) + timedelta(days=4)).replace(day=1)
        return self.family.expenses.filter(expense_date__gte=start, expense_date__lt=next_month).aggregate(
            total=Sum('amount')
        )['total'] or Decimal('0')

    @property
    def usage_rate(self):
        if not self.total_budget:
            return Decimal('0')
        return (self.spent_amount / self.total_budget) * Decimal('100')

    @property
    def warning_level(self):
        if self.usage_rate >= 100:
            return 'danger'
        if self.usage_rate >= self.warning_threshold:
            return 'warning'
        return 'safe'

    @property
    def category_budget_total(self):
        return self.category_budgets.aggregate(total=Sum('amount'))['total'] or Decimal('0')


class CategoryBudget(TimeStampedModel):
    budget = models.ForeignKey(Budget, on_delete=models.CASCADE, related_name='category_budgets', verbose_name='分类预算')
    category = models.ForeignKey(Category, on_delete=models.CASCADE, related_name='budget_allocations', verbose_name='支出分类')
    amount = models.DecimalField('预算金额', max_digits=12, decimal_places=2)

    class Meta:
        verbose_name = '分类预算'
        verbose_name_plural = '分类预算'
        unique_together = ('budget', 'category')
        ordering = ['budget__month', 'category__name']

    def __str__(self):
        return f'{self.budget.family.name} - {self.budget.month:%Y-%m} - {self.category.name}'

    @property
    def spent_amount(self):
        start = self.budget.month.replace(day=1)
        next_month = (start.replace(day=28) + timedelta(days=4)).replace(day=1)
        return self.budget.family.expenses.filter(
            category=self.category,
            expense_date__gte=start,
            expense_date__lt=next_month,
        ).aggregate(total=Sum('amount'))['total'] or Decimal('0')

    @property
    def remaining_amount(self):
        return self.amount - self.spent_amount

    @property
    def usage_rate(self):
        if not self.amount:
            return Decimal('0')
        return (self.spent_amount / self.amount) * Decimal('100')

    @property
    def warning_level(self):
        threshold = self.budget.warning_threshold
        if self.usage_rate >= 100:
            return 'danger'
        if self.usage_rate >= threshold:
            return 'warning'
        return 'safe'


class IncomeRecord(TimeStampedModel):
    family = models.ForeignKey(Family, on_delete=models.CASCADE, related_name='incomes', verbose_name='所属家庭')
    member = models.ForeignKey(
        FamilyMembership,
        on_delete=models.CASCADE,
        related_name='income_records',
        verbose_name='所属成员',
    )
    category = models.ForeignKey(Category, on_delete=models.PROTECT, related_name='income_records', verbose_name='收入分类')
    account = models.ForeignKey(Account, on_delete=models.PROTECT, related_name='income_records', verbose_name='收款账户')
    amount = models.DecimalField('金额', max_digits=12, decimal_places=2)
    income_date = models.DateField('收入日期', default=timezone.localdate)
    note = models.CharField('备注', max_length=200, blank=True)

    class Meta:
        verbose_name = '收入记录'
        verbose_name_plural = '收入记录'
        ordering = ['-income_date', '-created_at']

    def __str__(self):
        return f'{self.member.display_name} - {self.amount}'


class ExpenseRecord(TimeStampedModel):
    family = models.ForeignKey(Family, on_delete=models.CASCADE, related_name='expenses', verbose_name='所属家庭')
    member = models.ForeignKey(
        FamilyMembership,
        on_delete=models.CASCADE,
        related_name='expense_records',
        verbose_name='所属成员',
    )
    category = models.ForeignKey(Category, on_delete=models.PROTECT, related_name='expense_records', verbose_name='支出分类')
    account = models.ForeignKey(Account, on_delete=models.PROTECT, related_name='expense_records', verbose_name='支付账户')
    amount = models.DecimalField('金额', max_digits=12, decimal_places=2)
    expense_date = models.DateField('支出日期', default=timezone.localdate)
    is_shared = models.BooleanField('是否家庭公共支出', default=True)
    note = models.CharField('备注', max_length=200, blank=True)

    class Meta:
        verbose_name = '支出记录'
        verbose_name_plural = '支出记录'
        ordering = ['-expense_date', '-created_at']

    def __str__(self):
        return f'{self.member.display_name} - {self.amount}'
