import csv
import json
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal
from io import BytesIO, TextIOWrapper

from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import LoginView, LogoutView
from django.db.models import Sum
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.dateparse import parse_date
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from .ai_assistant import (
    AIServiceError,
    build_ai_finance_context,
    execute_ai_chat_action,
    generate_ai_finance_response,
    is_ai_available,
    plan_ai_chat_action,
)
from .forms import (
    AccountForm,
    BudgetForm,
    CategoryBudgetForm,
    CategoryForm,
    ExpenseRecordForm,
    FamilyForm,
    IncomeRecordForm,
    LoginForm,
    MembershipForm,
    RegisterForm,
)
from .models import Account, Category, CategoryBudget, ExpenseRecord, Family, FamilyMembership, IncomeRecord


class UserLoginView(LoginView):
    template_name = 'finance/login.html'
    authentication_form = LoginForm


class UserLogoutView(LogoutView):
    pass


def register(request):
    if request.user.is_authenticated:
        return redirect('dashboard')

    form = RegisterForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        user = form.save()
        user.first_name = form.cleaned_data['first_name']
        user.save(update_fields=['first_name'])
        login(request, user)
        messages.success(request, '账号创建成功，现在可以开始建立家庭账本了。')
        return redirect('family_setup')
    return render(request, 'finance/register.html', {'form': form})


def get_current_family(user):
    membership = user.family_memberships.select_related('family').filter(is_active=True).first()
    return membership.family if membership else user.owned_families.first()


def require_current_family(user):
    family = get_current_family(user)
    if not family:
        return None
    return get_object_or_404(Family, pk=family.pk)


def get_current_membership(user, family=None):
    family = family or get_current_family(user)
    if not family:
        return None
    return user.family_memberships.filter(family=family, is_active=True).first()


def can_manage_family_data(user, family=None):
    membership = get_current_membership(user, family)
    return bool(membership and membership.role == 'admin')


def ensure_family_admin(request, family):
    if can_manage_family_data(request.user, family):
        return None
    messages.error(request, '当前页面仅家庭管理员可访问。')
    return redirect('dashboard')


def scope_records_for_user(queryset, membership, can_manage_family):
    if can_manage_family or not membership:
        return queryset
    return queryset.filter(member=membership)


def seed_default_categories(family):
    default_categories = {
        'income': ['工资', '奖金', '兼职', '理财收益', '其他收入'],
        'expense': ['餐饮', '居住', '交通', '教育', '医疗', '娱乐', '购物', '其他支出'],
    }
    for category_type, names in default_categories.items():
        for name in names:
            Category.objects.get_or_create(family=family, category_type=category_type, name=name)


def month_bounds(month_value):
    month_start = month_value.replace(day=1)
    next_month = (month_start.replace(day=28) + timedelta(days=4)).replace(day=1)
    return month_start, next_month


def calculate_category_budget_summary(family, month_start):
    budget = family.budgets.filter(month=month_start).first()
    if not budget:
        return {'budget': None, 'items': [], 'allocated_total': Decimal('0')}

    month_end = month_bounds(month_start)[1]
    expense_totals = {
        item['category_id']: item['total'] or Decimal('0')
        for item in family.expenses.filter(expense_date__gte=month_start, expense_date__lt=month_end)
        .values('category_id')
        .annotate(total=Sum('amount'))
    }

    items = []
    allocated_total = Decimal('0')
    for category_budget in budget.category_budgets.select_related('category').order_by('category__name'):
        spent_amount = expense_totals.get(category_budget.category_id, Decimal('0'))
        usage_rate = (spent_amount / category_budget.amount * Decimal('100')) if category_budget.amount else Decimal('0')
        remaining_amount = category_budget.amount - spent_amount
        allocated_total += category_budget.amount

        if usage_rate >= 100:
            status = 'danger'
            status_label = '已超支'
        elif usage_rate >= budget.warning_threshold:
            status = 'warning'
            status_label = '接近预警'
        else:
            status = 'safe'
            status_label = '执行正常'

        items.append(
            {
                'category_name': category_budget.category.name,
                'budget_amount': category_budget.amount,
                'spent_amount': spent_amount,
                'remaining_amount': remaining_amount,
                'usage_rate': usage_rate.quantize(Decimal('0.01')),
                'status': status,
                'status_label': status_label,
            }
        )

    items.sort(key=lambda item: (item['status'] != 'danger', item['status'] != 'warning', -item['usage_rate']))
    return {'budget': budget, 'items': items, 'allocated_total': allocated_total}


def autosize_sheet(sheet, min_width=12, max_width=26):
    for column_cells in sheet.columns:
        first_cell = column_cells[0]
        if not hasattr(first_cell, 'column_letter'):
            continue
        max_length = max(len(str(cell.value or '')) for cell in column_cells)
        sheet.column_dimensions[first_cell.column_letter].width = min(max(max_length + 4, min_width), max_width)


def export_excel_response(filename, sheet_name, headers, rows):
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = sheet_name
    sheet.append(headers)
    for row in rows:
        sheet.append(row)

    header_fill = PatternFill(fill_type='solid', fgColor='1F3C88')
    header_font = Font(color='FFFFFF', bold=True)
    for cell in sheet[1]:
        cell.fill = header_fill
        cell.font = header_font

    autosize_sheet(sheet, max_width=24)

    output = BytesIO()
    workbook.save(output)
    output.seek(0)
    response = HttpResponse(
        output.getvalue(),
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response


def normalize_import_cell(value):
    if value is None:
        return ''
    if hasattr(value, 'strftime'):
        return value.strftime('%Y-%m-%d')
    return str(value).strip()


def load_import_rows(upload):
    filename = upload.name.lower()
    if filename.endswith('.xlsx'):
        workbook = load_workbook(upload, data_only=True)
        sheet = workbook.active
        rows = list(sheet.iter_rows(values_only=True))
        if not rows:
            return []

        headers = [normalize_import_cell(cell) for cell in rows[0]]
        data_rows = []
        for row in rows[1:]:
            if not row or not any(cell not in (None, '') for cell in row):
                continue
            data_rows.append(
                {
                    headers[index]: normalize_import_cell(value)
                    for index, value in enumerate(row)
                    if index < len(headers)
                }
            )
        return data_rows

    wrapper = TextIOWrapper(upload.file, encoding='utf-8-sig')
    return list(csv.DictReader(wrapper))


def create_record_from_row(family, record_type, row, member_map, account_map, category_map):
    member = member_map[row['成员'].strip()]
    account = account_map[row['账户'].strip()]
    amount = Decimal(str(row['金额']).strip())
    note = row.get('备注', '').strip()

    if record_type == 'income':
        category = category_map['income'][row['分类'].strip()]
        income_date = parse_date(row['日期'].strip())
        if not income_date:
            raise ValueError('invalid income date')
        IncomeRecord.objects.create(
            family=family,
            member=member,
            category=category,
            account=account,
            amount=amount,
            income_date=income_date,
            note=note,
        )
        account.balance += amount
        account.save(update_fields=['balance'])
        return

    category = category_map['expense'][row['分类'].strip()]
    expense_date = parse_date(row['日期'].strip())
    if not expense_date:
        raise ValueError('invalid expense date')
    is_shared = row.get('是否公共支出', '是').strip() == '是'
    ExpenseRecord.objects.create(
        family=family,
        member=member,
        category=category,
        account=account,
        amount=amount,
        expense_date=expense_date,
        is_shared=is_shared,
        note=note,
    )
    account.balance -= amount
    account.save(update_fields=['balance'])


def build_monthly_report_workbook(family, month_value):
    data = build_monthly_report_data(family, month_value)
    workbook = Workbook()
    summary = workbook.active
    summary.title = '月度总览'

    title_fill = PatternFill(fill_type='solid', fgColor='1F3C88')
    section_fill = PatternFill(fill_type='solid', fgColor='E8EEF9')
    white_bold = Font(color='FFFFFF', bold=True)

    summary.merge_cells('A1:E1')
    summary['A1'] = f"{family.name} {data['month_start']:%Y年%m月} 家庭财务报告"
    summary['A1'].fill = title_fill
    summary['A1'].font = Font(color='FFFFFF', bold=True, size=14)
    summary['A1'].alignment = Alignment(horizontal='center')

    summary['A3'] = '核心指标'
    summary['A3'].fill = section_fill
    summary['A3'].font = Font(bold=True)
    summary['A4'] = '本月收入'
    summary['B4'] = float(data['total_income'])
    summary['A5'] = '本月支出'
    summary['B5'] = float(data['total_expense'])
    summary['A6'] = '本月结余'
    summary['B6'] = float(data['balance'])
    summary['A7'] = '家庭总资产'
    summary['B7'] = float(family.total_balance)
    summary['A8'] = '公共支出'
    summary['B8'] = float(data['shared_expense_total'])
    summary['A9'] = '个人支出'
    summary['B9'] = float(data['personal_expense_total'])

    summary['D3'] = '预算执行'
    summary['D3'].fill = section_fill
    summary['D3'].font = Font(bold=True)
    summary['D4'] = '预算总额'
    summary['E4'] = float(data['budget_total'])
    summary['D5'] = '预算使用率(%)'
    summary['E5'] = float(data['budget_usage'].quantize(Decimal('0.01'))) if data['budget_total'] else 0
    summary['D6'] = '预警阈值'
    summary['E6'] = data['budget'].warning_threshold if data['budget'] else '未设置'
    summary['D7'] = '预算状态'
    summary['E7'] = data['budget_status']

    summary['A11'] = '本月结论'
    summary['A11'].fill = section_fill
    summary['A11'].font = Font(bold=True)
    summary['A12'] = f"本月收入 {data['total_income']} 元，支出 {data['total_expense']} 元，结余 {data['balance']} 元。"
    summary['A13'] = f"支出最高分类：{data['top_category']}。"
    summary['A14'] = f"消费最高成员：{data['top_member']}。"

    category_sheet = workbook.create_sheet('分类支出')
    category_sheet.append(['分类', '金额'])
    for cell in category_sheet[1]:
        cell.fill = title_fill
        cell.font = white_bold
    for name, amount in data['category_totals']:
        category_sheet.append([name, float(amount)])

    member_sheet = workbook.create_sheet('成员消费')
    member_sheet.append(['成员', '金额'])
    for cell in member_sheet[1]:
        cell.fill = title_fill
        cell.font = white_bold
    for name, amount in data['member_totals']:
        member_sheet.append([name, float(amount)])

    income_sheet = workbook.create_sheet('收入明细')
    income_sheet.append(['日期', '成员', '分类', '账户', '金额', '备注'])
    for cell in income_sheet[1]:
        cell.fill = title_fill
        cell.font = white_bold
    for record in data['incomes']:
        income_sheet.append(
            [
                record.income_date.strftime('%Y-%m-%d'),
                record.member.display_name,
                record.category.name,
                record.account.name,
                float(record.amount),
                record.note,
            ]
        )

    expense_sheet = workbook.create_sheet('支出明细')
    expense_sheet.append(['日期', '成员', '分类', '账户', '金额', '是否公共支出', '备注'])
    for cell in expense_sheet[1]:
        cell.fill = title_fill
        cell.font = white_bold
    for record in data['expenses']:
        expense_sheet.append(
            [
                record.expense_date.strftime('%Y-%m-%d'),
                record.member.display_name,
                record.category.name,
                record.account.name,
                float(record.amount),
                '是' if record.is_shared else '否',
                record.note,
            ]
        )

    for sheet in workbook.worksheets:
        autosize_sheet(sheet)

    return workbook


def build_monthly_report_data(family, month_value):
    month_start, next_month = month_bounds(month_value)
    incomes = list(
        family.incomes.filter(income_date__gte=month_start, income_date__lt=next_month)
        .select_related('member', 'category', 'account')
        .order_by('income_date', 'created_at')
    )
    expenses = list(
        family.expenses.filter(expense_date__gte=month_start, expense_date__lt=next_month)
        .select_related('member', 'category', 'account')
        .order_by('expense_date', 'created_at')
    )
    budget = family.budgets.filter(month=month_start).first()

    total_income = sum((record.amount for record in incomes), Decimal('0'))
    total_expense = sum((record.amount for record in expenses), Decimal('0'))
    balance = total_income - total_expense
    budget_total = budget.total_budget if budget else Decimal('0')
    budget_usage = (total_expense / budget_total * Decimal('100')) if budget_total else Decimal('0')

    category_totals = defaultdict(Decimal)
    member_totals = defaultdict(Decimal)
    shared_expense_total = Decimal('0')
    personal_expense_total = Decimal('0')
    for record in expenses:
        category_totals[record.category.name] += record.amount
        member_totals[record.member.display_name] += record.amount
        if record.is_shared:
            shared_expense_total += record.amount
        else:
            personal_expense_total += record.amount

    top_category = max(category_totals, key=category_totals.get) if category_totals else '暂无数据'
    top_member = max(member_totals, key=member_totals.get) if member_totals else '暂无数据'
    if not budget:
        budget_status = '未设置预算'
    elif budget_usage >= 100:
        budget_status = '已超支'
    elif budget_usage >= budget.warning_threshold:
        budget_status = '接近预警'
    else:
        budget_status = '执行正常'

    return {
        'month_start': month_start,
        'incomes': incomes,
        'expenses': expenses,
        'budget': budget,
        'total_income': total_income,
        'total_expense': total_expense,
        'balance': balance,
        'budget_total': budget_total,
        'budget_usage': budget_usage,
        'budget_status': budget_status,
        'category_totals': sorted(category_totals.items(), key=lambda item: item[1], reverse=True),
        'member_totals': sorted(member_totals.items(), key=lambda item: item[1], reverse=True),
        'shared_expense_total': shared_expense_total,
        'personal_expense_total': personal_expense_total,
        'top_category': top_category,
        'top_member': top_member,
    }


def register_pdf_font():
    font_name = 'MicrosoftYaHei'
    if font_name in pdfmetrics.getRegisteredFontNames():
        return font_name
    pdfmetrics.registerFont(TTFont(font_name, r'C:\Windows\Fonts\msyh.ttc'))
    return font_name


def build_monthly_report_pdf(family, month_value):
    data = build_monthly_report_data(family, month_value)
    font_name = register_pdf_font()
    buffer = BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=A4)
    _, height = A4
    y = height - 20 * mm

    def draw_line(text, size=11, gap=8):
        nonlocal y
        pdf.setFont(font_name, size)
        pdf.drawString(18 * mm, y, text)
        y -= gap * mm

    pdf.setTitle(f"{family.name}{data['month_start']:%Y%m}家庭财务报告")
    draw_line(f"{family.name} {data['month_start']:%Y年%m月} 家庭财务报告", 16, 10)
    draw_line('一、核心指标', 13, 7)
    draw_line(f"本月收入：{data['total_income']} 元")
    draw_line(f"本月支出：{data['total_expense']} 元")
    draw_line(f"本月结余：{data['balance']} 元")
    draw_line(f"家庭总资产：{family.total_balance} 元")
    draw_line(f"公共支出：{data['shared_expense_total']} 元")
    draw_line(f"个人支出：{data['personal_expense_total']} 元")

    draw_line('二、预算执行', 13, 7)
    draw_line(f"预算总额：{data['budget_total']} 元")
    draw_line(f"预算使用率：{data['budget_usage'].quantize(Decimal('0.01')) if data['budget_total'] else Decimal('0')} %")
    draw_line(f"预算状态：{data['budget_status']}")

    draw_line('三、分析结论', 13, 7)
    draw_line(f"支出最高分类：{data['top_category']}")
    draw_line(f"消费最高成员：{data['top_member']}")

    draw_line('四、分类支出前五', 13, 7)
    top_categories = data['category_totals'][:5] or [('暂无数据', Decimal('0'))]
    for name, amount in top_categories:
        draw_line(f"{name}：{amount} 元", 11, 6)

    if y < 70 * mm:
        pdf.showPage()
        y = height - 20 * mm

    draw_line('五、成员消费前五', 13, 7)
    top_members = data['member_totals'][:5] or [('暂无数据', Decimal('0'))]
    for name, amount in top_members:
        draw_line(f"{name}：{amount} 元", 11, 6)

    draw_line('六、最近支出明细（前十条）', 13, 7)
    recent_expenses = data['expenses'][:10]
    if not recent_expenses:
        draw_line('暂无支出记录', 11, 6)
    else:
        for record in recent_expenses:
            text = f'{record.expense_date:%Y-%m-%d} {record.member.display_name} {record.category.name} {record.amount}元'
            draw_line(text[:52], 10, 5)

    pdf.save()
    buffer.seek(0)
    return buffer.getvalue()


@login_required
def dashboard(request):
    family = get_current_family(request.user)
    if not family:
        return redirect('family_setup')

    membership = get_current_membership(request.user, family)
    can_manage = can_manage_family_data(request.user, family)
    today = timezone.localdate()
    month_start = today.replace(day=1)

    income_qs = scope_records_for_user(
        family.incomes.filter(income_date__gte=month_start, income_date__lte=today),
        membership,
        can_manage,
    )
    expense_qs = scope_records_for_user(
        family.expenses.filter(expense_date__gte=month_start, expense_date__lte=today),
        membership,
        can_manage,
    )

    total_income = income_qs.aggregate(total=Sum('amount'))['total'] or Decimal('0')
    total_expense = expense_qs.aggregate(total=Sum('amount'))['total'] or Decimal('0')
    balance = total_income - total_expense
    accounts = family.accounts.filter(is_active=True).order_by('-balance') if can_manage else Account.objects.none()
    current_budget = family.budgets.filter(month=month_start).first() if can_manage else None
    category_budget_summary = calculate_category_budget_summary(family, month_start) if can_manage else {'items': []}

    category_spending = list(
        expense_qs.values_list('category__name').annotate(total=Sum('amount')).order_by('-total')[:5]
    )
    member_spending = list(
        expense_qs.values_list('member__display_name').annotate(total=Sum('amount')).order_by('-total')[:5]
    )

    insights = []
    if can_manage and current_budget:
        usage_rate = current_budget.usage_rate.quantize(Decimal('0.1'))
        if current_budget.usage_rate >= 100:
            insights.append(f'本月总预算已超支，当前使用率 {usage_rate}%。')
        elif current_budget.usage_rate >= current_budget.warning_threshold:
            insights.append(f'本月总预算接近上限，当前使用率 {usage_rate}%，建议控制非必要支出。')
        else:
            insights.append(f'本月总预算执行正常，当前使用率 {usage_rate}%。')
    if category_spending:
        top_category, top_amount = category_spending[0]
        insights.append(f'本月支出最高的分类是“{top_category}”，累计 {top_amount} 元。')
    if member_spending:
        top_member, top_amount = member_spending[0]
        insights.append(f'当前支出最高的成员是“{top_member}”，累计 {top_amount} 元。')
    warning_categories = [item for item in category_budget_summary['items'] if item['status'] in {'danger', 'warning'}]
    if warning_categories:
        top_warning = warning_categories[0]
        insights.append(
            f"分类预算提醒：{top_warning['category_name']} 已使用 {top_warning['usage_rate']}%，当前状态为{top_warning['status_label']}。"
        )
    if not insights:
        insights.append('当前还没有足够账单数据，先录入几笔收入和支出后，这里会自动生成分析提醒。')

    context = {
        'family': family,
        'scope_label': '全家视角' if can_manage else '我的账单',
        'can_manage_family': can_manage,
        'ai_available': is_ai_available(),
        'ai_scope_label': '家庭全量数据' if can_manage else '仅当前成员数据',
        'current_month': month_start.strftime('%Y-%m'),
        'total_income': total_income,
        'total_expense': total_expense,
        'balance': balance,
        'total_assets': family.total_balance if can_manage else None,
        'accounts': accounts[:5],
        'current_budget': current_budget,
        'recent_incomes': income_qs.select_related('member', 'category').order_by('-income_date', '-created_at')[:5],
        'recent_expenses': expense_qs.select_related('member', 'category').order_by('-expense_date', '-created_at')[:5],
        'category_labels': [item[0] for item in category_spending],
        'category_values': [float(item[1]) for item in category_spending],
        'member_labels': [item[0] for item in member_spending],
        'member_values': [float(item[1]) for item in member_spending],
        'insights': insights,
    }
    return render(request, 'finance/dashboard.html', context)


@login_required
def ai_assistant_view(request):
    if request.method != 'POST':
        return JsonResponse({'success': False, 'message': '仅支持 POST 请求。'}, status=405)

    family = require_current_family(request.user)
    if not family:
        return JsonResponse({'success': False, 'message': '请先创建家庭账本。'}, status=400)

    membership = get_current_membership(request.user, family)
    can_manage = can_manage_family_data(request.user, family)
    month_text = (request.POST.get('month') or '').strip()
    question = (request.POST.get('question') or '').strip()
    month_start = parse_date(f'{month_text}-01') if month_text else timezone.localdate().replace(day=1)
    if not month_start:
        return JsonResponse({'success': False, 'message': '月份格式不正确，请使用 YYYY-MM。'}, status=400)

    try:
        context = build_ai_finance_context(
            family=family,
            membership=membership,
            can_manage_family=can_manage,
            month_start=month_start,
        )
        result = generate_ai_finance_response(context, question=question)
    except AIServiceError as exc:
        return JsonResponse({'success': False, 'message': str(exc)}, status=503)
    except Exception as exc:
        return JsonResponse({'success': False, 'message': f'AI 分析失败：{exc}'}, status=500)

    return JsonResponse(
        {
            'success': True,
            'data': result,
            'meta': {
                'month': month_start.strftime('%Y-%m'),
                'scope': 'family' if can_manage else 'member',
            },
        }
    )


@login_required
def ai_chat_view(request):
    if request.method != 'POST':
        return JsonResponse({'success': False, 'message': '仅支持 POST 请求。'}, status=405)

    family = require_current_family(request.user)
    if not family:
        return JsonResponse({'success': False, 'message': '请先创建家庭账本。'}, status=400)

    membership = get_current_membership(request.user, family)
    can_manage = can_manage_family_data(request.user, family)
    message = (request.POST.get('message') or '').strip()
    history_json = (request.POST.get('history') or '[]').strip()
    if not message:
        return JsonResponse({'success': False, 'message': '请输入你想让 AI 处理的内容。'}, status=400)

    try:
        history = json.loads(history_json)
        if not isinstance(history, list):
            history = []
    except Exception:
        history = []

    def enrich_action_from_message(action_payload, raw_message):
        action_payload = action_payload or {}
        entity = action_payload.get('entity')
        if entity != 'category':
            return action_payload

        filters = action_payload.get('filters') or {}
        values = action_payload.get('values') or {}
        text = raw_message or ''

        if not values.get('category_type') and not filters.get('category_type'):
            if '支出分类' in text:
                values['category_type'] = 'expense'
            elif '收入分类' in text:
                values['category_type'] = 'income'
        elif values.get('category_type') in {'支出', '收入'}:
            values['category_type'] = 'expense' if values['category_type'] == '支出' else 'income'
        elif filters.get('category_type') in {'支出', '收入'}:
            filters['category_type'] = 'expense' if filters['category_type'] == '支出' else 'income'

        action_payload['filters'] = filters
        action_payload['values'] = values
        return action_payload

    try:
        finance_context = build_ai_finance_context(
            family=family,
            membership=membership,
            can_manage_family=can_manage,
            month_start=timezone.localdate().replace(day=1),
        )
        permission_context = {
            'role': 'admin' if can_manage else 'member',
            'allowed_entities': ['income', 'expense', 'budget', 'category'] if can_manage else ['income', 'expense'],
            'scope': '全家数据' if can_manage else '仅自己的收支记录',
        }
        plan = plan_ai_chat_action(message, history, finance_context, permission_context)
        if plan.get('mode') == 'action':
            plan['action'] = enrich_action_from_message(plan.get('action'), message)

        if plan.get('mode') == 'action':
            reply = execute_ai_chat_action(plan, family, membership, can_manage)
            return JsonResponse(
                {
                    'success': True,
                    'data': {
                        'reply': reply,
                        'mode': 'action',
                        'action': plan.get('action', {}),
                        'provider': plan.get('provider', 'deepseek'),
                        'model': plan.get('model', 'deepseek-v4-flash'),
                    },
                }
            )

        if any(word in message for word in ['分析', '总结', '建议', '预算', '健康', '异常', '为什么', '怎么看']):
            analysis_result = generate_ai_finance_response(finance_context, question=message)
            reply = '\n'.join(
                [
                    f"消费分析：{analysis_result.get('spending_analysis', '')}",
                    f"预算建议：{analysis_result.get('budget_advice', '')}",
                    f"健康评分：{analysis_result.get('health_score', '-')}",
                    f"月度总结：{analysis_result.get('monthly_summary', '')}",
                    f"回答：{analysis_result.get('qa_answer', '')}",
                ]
            ).strip()
            return JsonResponse(
                {
                    'success': True,
                    'data': {
                        'reply': reply,
                        'mode': 'analysis',
                        'provider': analysis_result.get('provider', 'deepseek'),
                        'model': analysis_result.get('model', 'deepseek-v4-flash'),
                    },
                }
            )

        return JsonResponse(
            {
                'success': True,
                'data': {
                    'reply': plan.get('reply') or '我已经收到你的问题。',
                    'mode': 'reply',
                    'provider': plan.get('provider', 'deepseek'),
                    'model': plan.get('model', 'deepseek-v4-flash'),
                },
            }
        )
    except AIServiceError as exc:
        return JsonResponse({'success': False, 'message': str(exc)}, status=503)
    except Exception as exc:
        return JsonResponse({'success': False, 'message': f'AI 助手处理失败：{exc}'}, status=500)


@login_required
def family_setup(request):
    existing_family = get_current_family(request.user)
    if existing_family:
        return redirect('dashboard')

    form = FamilyForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        family = form.save(commit=False)
        family.owner = request.user
        family.save()
        FamilyMembership.objects.create(
            family=family,
            user=request.user,
            display_name=request.user.first_name or request.user.username,
            role='admin',
        )
        seed_default_categories(family)
        messages.success(request, '家庭账本创建成功，请继续补充账户和预算。')
        return redirect('settings')
    return render(request, 'finance/family_setup.html', {'form': form})


@login_required
def settings_view(request):
    family = require_current_family(request.user)
    if not family:
        return redirect('family_setup')

    blocked = ensure_family_admin(request, family)
    if blocked:
        return blocked

    account_form = AccountForm(request.POST or None, prefix='account')
    category_form = CategoryForm(request.POST or None, prefix='category')
    budget_form = BudgetForm(request.POST or None, prefix='budget')
    category_budget_form = CategoryBudgetForm(request.POST or None, prefix='category_budget', family=family)
    membership_form = MembershipForm(request.POST or None, prefix='member')

    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'account' and account_form.is_valid():
            account = account_form.save(commit=False)
            account.family = family
            account.save()
            messages.success(request, '账户已添加。')
            return redirect('settings')
        if action == 'category' and category_form.is_valid():
            category = category_form.save(commit=False)
            category.family = family
            category.save()
            messages.success(request, '分类已添加。')
            return redirect('settings')
        if action == 'budget' and budget_form.is_valid():
            budget = budget_form.save(commit=False)
            budget.family = family
            budget.month = budget.month.replace(day=1)
            budget.save()
            messages.success(request, '总预算已保存。')
            return redirect('settings')
        if action == 'category_budget' and category_budget_form.is_valid():
            category_budget, created = CategoryBudget.objects.update_or_create(
                budget=category_budget_form.cleaned_data['budget'],
                category=category_budget_form.cleaned_data['category'],
                defaults={'amount': category_budget_form.cleaned_data['amount']},
            )
            messages.success(request, '分类预算已添加。' if created else '分类预算已更新。')
            return redirect('settings')
        if action == 'member' and membership_form.is_valid():
            FamilyMembership.objects.update_or_create(
                family=family,
                user=membership_form.user_instance,
                defaults={
                    'display_name': membership_form.cleaned_data['display_name'],
                    'role': membership_form.cleaned_data['role'],
                    'is_active': membership_form.cleaned_data['is_active'],
                },
            )
            messages.success(request, '成员已加入家庭。')
            return redirect('settings')

    context = {
        'family': family,
        'memberships': family.memberships.select_related('user').all(),
        'accounts': family.accounts.all(),
        'budgets': family.budgets.order_by('-month')[:6],
        'category_budgets': CategoryBudget.objects.filter(budget__family=family)
        .select_related('budget', 'category')
        .order_by('-budget__month', 'category__name')[:12],
        'categories': family.categories.order_by('category_type', 'name'),
        'account_form': account_form,
        'category_form': category_form,
        'budget_form': budget_form,
        'category_budget_form': category_budget_form,
        'membership_form': membership_form,
    }
    return render(request, 'finance/settings.html', context)


@login_required
def income_list(request):
    family = require_current_family(request.user)
    if not family:
        return redirect('family_setup')

    membership = get_current_membership(request.user, family)
    can_manage = can_manage_family_data(request.user, family)
    form = IncomeRecordForm(
        request.POST or None,
        family=family,
        current_membership=membership,
        can_manage_family=can_manage,
    )
    if request.method == 'POST' and form.is_valid():
        record = form.save(commit=False)
        record.family = family
        if membership and not can_manage:
            record.member = membership
        record.save()
        record.account.balance += record.amount
        record.account.save(update_fields=['balance'])
        messages.success(request, '收入记录已保存。')
        return redirect('income_list')

    incomes = scope_records_for_user(
        family.incomes.select_related('member', 'category', 'account').all(),
        membership,
        can_manage,
    )
    return render(
        request,
        'finance/income_list.html',
        {'family': family, 'form': form, 'records': incomes, 'can_manage_family': can_manage},
    )


@login_required
def expense_list(request):
    family = require_current_family(request.user)
    if not family:
        return redirect('family_setup')

    membership = get_current_membership(request.user, family)
    can_manage = can_manage_family_data(request.user, family)
    form = ExpenseRecordForm(
        request.POST or None,
        family=family,
        current_membership=membership,
        can_manage_family=can_manage,
    )
    if request.method == 'POST' and form.is_valid():
        record = form.save(commit=False)
        record.family = family
        if membership and not can_manage:
            record.member = membership
        record.save()
        record.account.balance -= record.amount
        record.account.save(update_fields=['balance'])
        messages.success(request, '支出记录已保存。')
        return redirect('expense_list')

    expenses = scope_records_for_user(
        family.expenses.select_related('member', 'category', 'account').all(),
        membership,
        can_manage,
    )
    return render(
        request,
        'finance/expense_list.html',
        {'family': family, 'form': form, 'records': expenses, 'can_manage_family': can_manage},
    )


@login_required
def reports_view(request):
    family = require_current_family(request.user)
    if not family:
        return redirect('family_setup')

    membership = get_current_membership(request.user, family)
    can_manage = can_manage_family_data(request.user, family)
    today = timezone.localdate()
    month_start = today.replace(day=1)
    recent_months = []
    for offset in range(5, -1, -1):
        cursor = month_start
        for _ in range(offset):
            cursor = (cursor.replace(day=1) - timedelta(days=1)).replace(day=1)
        recent_months.append(cursor)
    recent_months.sort()

    trend_labels = [month.strftime('%Y-%m') for month in recent_months]
    income_trend = []
    expense_trend = []
    for month in recent_months:
        _, next_month = month_bounds(month)
        month_income = scope_records_for_user(
            family.incomes.filter(income_date__gte=month, income_date__lt=next_month),
            membership,
            can_manage,
        ).aggregate(total=Sum('amount'))['total'] or Decimal('0')
        month_expense = scope_records_for_user(
            family.expenses.filter(expense_date__gte=month, expense_date__lt=next_month),
            membership,
            can_manage,
        ).aggregate(total=Sum('amount'))['total'] or Decimal('0')
        income_trend.append(float(month_income))
        expense_trend.append(float(month_expense))

    expense_qs = scope_records_for_user(
        family.expenses.filter(expense_date__gte=month_start, expense_date__lte=today),
        membership,
        can_manage,
    )
    category_share = list(expense_qs.values_list('category__name').annotate(total=Sum('amount')).order_by('-total')[:8])
    member_share = list(expense_qs.values_list('member__display_name').annotate(total=Sum('amount')).order_by('-total'))

    monthly_income_total = income_trend[-1] if income_trend else 0
    monthly_expense_total = expense_trend[-1] if expense_trend else 0
    monthly_balance = monthly_income_total - monthly_expense_total
    top_category_name = category_share[0][0] if category_share else '暂无数据'
    top_category_amount = category_share[0][1] if category_share else Decimal('0')
    category_budget_summary = calculate_category_budget_summary(family, month_start) if can_manage else {'budget': None, 'items': [], 'allocated_total': Decimal('0')}

    context = {
        'family': family,
        'scope_label': '全家报表' if can_manage else '我的账单报表',
        'can_manage_family': can_manage,
        'trend_labels': trend_labels,
        'income_trend': income_trend,
        'expense_trend': expense_trend,
        'category_share_labels': [item[0] for item in category_share],
        'category_share_values': [{'name': item[0], 'value': float(item[1])} for item in category_share],
        'member_share_labels': [item[0] for item in member_share],
        'member_share_values': [float(item[1]) for item in member_share],
        'monthly_income_total': monthly_income_total,
        'monthly_expense_total': monthly_expense_total,
        'monthly_balance': monthly_balance,
        'top_category_name': top_category_name,
        'top_category_amount': top_category_amount,
        'category_budget_items': category_budget_summary['items'],
        'category_budget_labels': [item['category_name'] for item in category_budget_summary['items']],
        'category_budget_amounts': [float(item['budget_amount']) for item in category_budget_summary['items']],
        'category_budget_spent_amounts': [float(item['spent_amount']) for item in category_budget_summary['items']],
        'category_budget_allocated_total': category_budget_summary['allocated_total'],
        'category_budget_total': category_budget_summary['budget'].total_budget if category_budget_summary['budget'] else Decimal('0'),
    }
    return render(request, 'finance/reports.html', context)


@login_required
def export_data(request, record_type):
    family = require_current_family(request.user)
    if not family:
        return redirect('family_setup')

    blocked = ensure_family_admin(request, family)
    if blocked:
        return blocked

    today = timezone.localdate().strftime('%Y%m%d')
    if record_type == 'income':
        headers = ['日期', '成员', '分类', '账户', '金额', '备注']
        rows = [
            [
                record.income_date.strftime('%Y-%m-%d'),
                record.member.display_name,
                record.category.name,
                record.account.name,
                float(record.amount),
                record.note,
            ]
            for record in family.incomes.select_related('member', 'category', 'account').all()
        ]
        return export_excel_response(f'income_{today}.xlsx', '收入记录', headers, rows)

    if record_type == 'expense':
        headers = ['日期', '成员', '分类', '账户', '金额', '是否公共支出', '备注']
        rows = [
            [
                record.expense_date.strftime('%Y-%m-%d'),
                record.member.display_name,
                record.category.name,
                record.account.name,
                float(record.amount),
                '是' if record.is_shared else '否',
                record.note,
            ]
            for record in family.expenses.select_related('member', 'category', 'account').all()
        ]
        return export_excel_response(f'expense_{today}.xlsx', '支出记录', headers, rows)

    if record_type == 'template-income':
        return export_excel_response(
            'income_template.xlsx',
            '收入导入模板',
            ['日期', '成员', '分类', '账户', '金额', '备注'],
            [['2026-06-23', '演示用户', '工资', '工商银行卡', 12000, '工资入账']],
        )

    return export_excel_response(
        'expense_template.xlsx',
        '支出导入模板',
        ['日期', '成员', '分类', '账户', '金额', '是否公共支出', '备注'],
        [['2026-06-23', '演示用户', '餐饮', '工商银行卡', 168, '是', '家庭聚餐']],
    )


@login_required
def export_monthly_report(request):
    family = require_current_family(request.user)
    if not family:
        return redirect('family_setup')

    blocked = ensure_family_admin(request, family)
    if blocked:
        return blocked

    month_text = request.GET.get('month')
    selected_month = parse_date(f'{month_text}-01') if month_text else timezone.localdate().replace(day=1)
    if not selected_month:
        messages.error(request, '报告月份格式不正确，请使用 YYYY-MM。')
        return redirect('import_export')

    workbook = build_monthly_report_workbook(family, selected_month)
    output = BytesIO()
    workbook.save(output)
    output.seek(0)

    response = HttpResponse(
        output.getvalue(),
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )
    response['Content-Disposition'] = f'attachment; filename="family_report_{selected_month:%Y%m}.xlsx"'
    return response


@login_required
def export_monthly_report_pdf(request):
    family = require_current_family(request.user)
    if not family:
        return redirect('family_setup')

    blocked = ensure_family_admin(request, family)
    if blocked:
        return blocked

    month_text = request.GET.get('month')
    selected_month = parse_date(f'{month_text}-01') if month_text else timezone.localdate().replace(day=1)
    if not selected_month:
        messages.error(request, '报告月份格式不正确，请使用 YYYY-MM。')
        return redirect('import_export')

    pdf_bytes = build_monthly_report_pdf(family, selected_month)
    response = HttpResponse(pdf_bytes, content_type='application/pdf')
    response['Content-Disposition'] = f'attachment; filename="family_report_{selected_month:%Y%m}.pdf"'
    return response


@login_required
def import_export_view(request):
    family = require_current_family(request.user)
    if not family:
        return redirect('family_setup')

    blocked = ensure_family_admin(request, family)
    if blocked:
        return blocked

    if request.method == 'POST':
        record_type = request.POST.get('record_type')
        upload = request.FILES.get('data_file')
        if not upload:
            messages.error(request, '请先选择要导入的文件。')
            return redirect('import_export')

        try:
            rows = load_import_rows(upload)
            created_count = 0
            failed_rows = []
            member_map = {member.display_name: member for member in family.memberships.filter(is_active=True)}
            account_map = {account.name: account for account in family.accounts.filter(is_active=True)}
            category_map = defaultdict(dict)
            for category in family.categories.all():
                category_map[category.category_type][category.name] = category

            for index, row in enumerate(rows, start=2):
                try:
                    create_record_from_row(family, record_type, row, member_map, account_map, category_map)
                    created_count += 1
                except Exception:
                    failed_rows.append(index)

            if created_count:
                messages.success(request, f'成功导入 {created_count} 条记录。')
            if failed_rows:
                messages.warning(
                    request,
                    f'第 {", ".join(str(item) for item in failed_rows)} 行导入失败，请核对成员、分类、账户和日期格式。',
                )
            return redirect('import_export')
        except Exception:
            messages.error(request, '导入失败，请优先使用系统导出的 Excel 模板，并保持日期格式如 2026-06-23。')
            return redirect('import_export')

    context = {
        'family': family,
        'income_count': family.incomes.count(),
        'expense_count': family.expenses.count(),
        'account_count': family.accounts.count(),
        'member_count': family.memberships.count(),
        'default_report_month': timezone.localdate().strftime('%Y-%m'),
    }
    return render(request, 'finance/import_export.html', context)
