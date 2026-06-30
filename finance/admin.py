from django.contrib import admin

from .models import Account, Budget, Category, ExpenseRecord, Family, FamilyMembership, IncomeRecord


@admin.register(Family)
class FamilyAdmin(admin.ModelAdmin):
    list_display = ('name', 'owner', 'status', 'created_at')
    search_fields = ('name', 'owner__username')


@admin.register(FamilyMembership)
class FamilyMembershipAdmin(admin.ModelAdmin):
    list_display = ('display_name', 'family', 'role', 'is_active')
    list_filter = ('role', 'is_active')
    search_fields = ('display_name', 'user__username', 'family__name')


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    list_display = ('name', 'family', 'category_type')
    list_filter = ('category_type',)
    search_fields = ('name', 'family__name')


@admin.register(Account)
class AccountAdmin(admin.ModelAdmin):
    list_display = ('name', 'family', 'account_type', 'balance', 'is_active')
    list_filter = ('account_type', 'is_active')
    search_fields = ('name', 'family__name')


@admin.register(Budget)
class BudgetAdmin(admin.ModelAdmin):
    list_display = ('family', 'month', 'total_budget', 'warning_threshold')
    search_fields = ('family__name',)


@admin.register(IncomeRecord)
class IncomeRecordAdmin(admin.ModelAdmin):
    list_display = ('family', 'member', 'category', 'account', 'amount', 'income_date')
    list_filter = ('income_date', 'category')
    search_fields = ('member__display_name', 'family__name', 'note')


@admin.register(ExpenseRecord)
class ExpenseRecordAdmin(admin.ModelAdmin):
    list_display = ('family', 'member', 'category', 'account', 'amount', 'expense_date', 'is_shared')
    list_filter = ('expense_date', 'category', 'is_shared')
    search_fields = ('member__display_name', 'family__name', 'note')
