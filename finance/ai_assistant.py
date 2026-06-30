import json
import os
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

from django.utils import timezone
from django.utils.dateparse import parse_date
from dotenv import load_dotenv

try:
    from openai import OpenAI
except ImportError:  # pragma: no cover
    OpenAI = None


load_dotenv(Path(__file__).resolve().parent.parent / '.env')


class AIServiceError(Exception):
    pass


def month_bounds(month_value):
    month_start = month_value.replace(day=1)
    next_month = (month_start.replace(day=28) + timedelta(days=4)).replace(day=1)
    return month_start, next_month


def get_ai_configuration():
    return {
        'provider': 'deepseek',
        'api_key': os.environ.get('DEEPSEEK_API_KEY', '').strip(),
        'base_url': os.environ.get('DEEPSEEK_API_BASE', 'https://api.deepseek.com').strip(),
        'model': os.environ.get('DEEPSEEK_MODEL', 'deepseek-v4-flash').strip() or 'deepseek-v4-flash',
    }


def is_ai_available():
    config = get_ai_configuration()
    return bool(OpenAI and config['api_key'])


def _client():
    config = get_ai_configuration()
    if not is_ai_available():
        raise AIServiceError('AI 功能尚未配置。请先设置 DEEPSEEK_API_KEY。')
    return OpenAI(api_key=config['api_key'], base_url=config['base_url']), config


def _to_float(value):
    if isinstance(value, Decimal):
        return float(value)
    return value


def _serialize_pairs(items):
    return [{'name': name, 'amount': _to_float(amount)} for name, amount in items]


def _extract_json(text):
    text = (text or '').strip()
    if not text:
        raise AIServiceError('AI 返回为空。')
    if text.startswith('```'):
        text = text.strip('`')
        if text.startswith('json'):
            text = text[4:].strip()
    start = text.find('{')
    end = text.rfind('}')
    if start == -1 or end == -1 or end <= start:
        raise AIServiceError('AI 返回格式无法解析。')
    return json.loads(text[start:end + 1])


def _chat_json(messages):
    client, config = _client()
    response = client.chat.completions.create(
        model=config['model'],
        messages=messages,
        stream=False,
    )
    content = response.choices[0].message.content if response.choices else ''
    payload = _extract_json(content)
    payload['model'] = config['model']
    payload['provider'] = config['provider']
    return payload


def build_ai_finance_context(family, membership=None, can_manage_family=True, month_start=None):
    month_start = month_start or timezone.localdate().replace(day=1)
    next_month = month_bounds(month_start)[1]

    incomes_qs = family.incomes.filter(income_date__gte=month_start, income_date__lt=next_month)
    expenses_qs = family.expenses.filter(expense_date__gte=month_start, expense_date__lt=next_month)
    if membership and not can_manage_family:
        incomes_qs = incomes_qs.filter(member=membership)
        expenses_qs = expenses_qs.filter(member=membership)

    incomes = list(incomes_qs.select_related('member', 'category', 'account').order_by('-income_date', '-created_at'))
    expenses = list(expenses_qs.select_related('member', 'category', 'account').order_by('-expense_date', '-created_at'))
    total_income = sum((record.amount for record in incomes), Decimal('0'))
    total_expense = sum((record.amount for record in expenses), Decimal('0'))
    monthly_balance = total_income - total_expense

    category_totals = defaultdict(Decimal)
    member_totals = defaultdict(Decimal)
    for record in expenses:
        category_totals[record.category.name] += record.amount
        member_totals[record.member.display_name] += record.amount

    recent_months = []
    cursor = month_start
    for _ in range(5, -1, -1):
        recent_months.append(cursor)
        cursor = (cursor.replace(day=1) - timedelta(days=1)).replace(day=1)
    recent_months.sort()

    monthly_trend = []
    for month in recent_months:
        month_end = month_bounds(month)[1]
        income_month_qs = family.incomes.filter(income_date__gte=month, income_date__lt=month_end)
        expense_month_qs = family.expenses.filter(expense_date__gte=month, expense_date__lt=month_end)
        if membership and not can_manage_family:
            income_month_qs = income_month_qs.filter(member=membership)
            expense_month_qs = expense_month_qs.filter(member=membership)
        monthly_trend.append(
            {
                'month': month.strftime('%Y-%m'),
                'income': _to_float(sum((item.amount for item in income_month_qs), Decimal('0'))),
                'expense': _to_float(sum((item.amount for item in expense_month_qs), Decimal('0'))),
            }
        )

    anomaly_candidates = []
    top_expenses = sorted(expenses, key=lambda item: item.amount, reverse=True)
    average_expense = (total_expense / Decimal(len(expenses))).quantize(Decimal('0.01')) if expenses else Decimal('0')
    threshold = max(Decimal('200'), average_expense * Decimal('1.8')) if average_expense else Decimal('200')
    for record in top_expenses[:5]:
        if record.amount >= threshold:
            anomaly_candidates.append(
                {
                    'date': record.expense_date.strftime('%Y-%m-%d'),
                    'category': record.category.name,
                    'member': record.member.display_name,
                    'amount': _to_float(record.amount),
                    'note': record.note,
                    'reason': '单笔支出明显高于本月平均水平',
                }
            )

    budget_context = {'available': False}
    if can_manage_family:
        budget = family.budgets.filter(month=month_start).first()
        category_budgets = []
        if budget:
            for item in budget.category_budgets.select_related('category').order_by('category__name'):
                spent_amount = sum((record.amount for record in expenses if record.category_id == item.category_id), Decimal('0'))
                usage_rate = (spent_amount / item.amount * Decimal('100')) if item.amount else Decimal('0')
                category_budgets.append(
                    {
                        'category': item.category.name,
                        'budget_amount': _to_float(item.amount),
                        'spent_amount': _to_float(spent_amount),
                        'usage_rate': _to_float(usage_rate.quantize(Decimal('0.01'))),
                    }
                )

            budget_context = {
                'available': True,
                'total_budget': _to_float(budget.total_budget),
                'spent_amount': _to_float(sum((record.amount for record in expenses), Decimal('0'))),
                'usage_rate': _to_float(budget.usage_rate.quantize(Decimal('0.01'))),
                'warning_threshold': budget.warning_threshold,
                'category_budgets': category_budgets,
            }

    health_score = 100
    if total_income and total_expense > total_income:
        health_score -= 25
    if total_income and total_expense > total_income * Decimal('0.8'):
        health_score -= 10
    if can_manage_family and budget_context.get('available') and budget_context['usage_rate'] > budget_context['warning_threshold']:
        health_score -= 15
    if len(anomaly_candidates) >= 3:
        health_score -= 10
    health_score = max(35, min(100, health_score))

    return {
        'scope': 'family' if can_manage_family else 'member',
        'family_name': family.name,
        'month': month_start.strftime('%Y-%m'),
        'viewer_name': membership.display_name if membership else family.owner.username,
        'summary': {
            'total_income': _to_float(total_income),
            'total_expense': _to_float(total_expense),
            'monthly_balance': _to_float(monthly_balance),
            'record_count': len(incomes) + len(expenses),
        },
        'category_totals': _serialize_pairs(sorted(category_totals.items(), key=lambda item: item[1], reverse=True)[:8]),
        'member_totals': _serialize_pairs(sorted(member_totals.items(), key=lambda item: item[1], reverse=True)[:8]),
        'trend': monthly_trend,
        'budget': budget_context,
        'anomaly_candidates': anomaly_candidates,
        'health_score_hint': health_score,
        'recent_expenses': [
            {
                'date': record.expense_date.strftime('%Y-%m-%d'),
                'category': record.category.name,
                'member': record.member.display_name,
                'amount': _to_float(record.amount),
                'note': record.note,
            }
            for record in expenses[:10]
        ],
    }


def generate_ai_finance_response(context, question=''):
    prompt_question = (question or '').strip() or '请基于当前财务数据完成完整的智能分析，并给出可执行建议。'
    instructions = (
        '你是一名中文家庭理财分析助手。'
        '请严格基于提供的数据分析，不要编造不存在的事实。'
        '输出必须是 JSON 对象，不要输出 markdown。'
        'JSON 字段必须包含：'
        'spending_analysis, budget_advice, anomaly_detection, health_score, '
        'health_summary, monthly_summary, qa_answer, next_actions。'
        '其中 anomaly_detection 和 next_actions 必须是字符串数组。'
    )
    return _chat_json(
        [
            {'role': 'system', 'content': instructions},
            {
                'role': 'user',
                'content': json.dumps({'question': prompt_question, 'finance_context': context}, ensure_ascii=False),
            },
        ]
    )


def plan_ai_chat_action(message, history, finance_context, permission_context):
    instructions = (
        '你是中文财务助手的动作规划器。'
        '你要判断用户是想聊天分析，还是要执行财务数据的增删改查。'
        '只输出 JSON。'
        'JSON 顶层字段必须包含：mode, reply, action。'
        'mode 只能是 reply 或 action。'
        '如果信息不够、权限不允许、或者用户问的是普通分析，使用 mode=reply。'
        '如果要执行动作，action 里必须包含 entity, operation, filters, values。'
        'entity 只能是 income, expense, budget, category。'
        'operation 只能是 list, create, update, delete。'
        'filters 和 values 都必须是对象。'
        '日期统一用 YYYY-MM-DD，预算月份统一用 YYYY-MM。'
        '普通成员只允许 income 和 expense，且只能操作自己的记录。'
        '管理员允许 income、expense、budget、category。'
        '如果用户提到账户或家庭成员，不要执行，直接 reply 解释当前版本暂不支持。'
    )
    payload = {
        'message': message,
        'history': history[-8:],
        'finance_context': finance_context,
        'permission_context': permission_context,
    }
    result = _chat_json(
        [
            {'role': 'system', 'content': instructions},
            {'role': 'user', 'content': json.dumps(payload, ensure_ascii=False)},
        ]
    )
    if 'mode' not in result or 'reply' not in result:
        raise AIServiceError('AI 动作规划结果不完整。')
    result.setdefault('action', {})
    return result


def _parse_decimal(value, field_name):
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError):
        raise AIServiceError(f'{field_name} 格式不正确。')


def _normalize_category_type(raw_value):
    value = (raw_value or '').strip().lower()
    mapping = {
        'income': 'income',
        '收入': 'income',
        'expense': 'expense',
        '支出': 'expense',
    }
    return mapping.get(value, '')


def _resolve_member(family, membership, can_manage_family, values):
    if not can_manage_family:
        return membership
    member_name = (values.get('member_name') or '').strip()
    if not member_name:
        return membership or family.memberships.filter(role='admin', is_active=True).first()
    resolved = family.memberships.filter(display_name=member_name, is_active=True).first()
    if not resolved:
        raise AIServiceError(f'没有找到成员“{member_name}”。')
    return resolved


def _resolve_account(family, values):
    account_name = (values.get('account_name') or '').strip()
    if not account_name:
        raise AIServiceError('还缺少账户名称。')
    account = family.accounts.filter(name=account_name, is_active=True).first()
    if not account:
        raise AIServiceError(f'没有找到账户“{account_name}”。')
    return account


def _resolve_category(family, category_type, values, required=True):
    category_name = (values.get('category_name') or '').strip()
    if not category_name:
        if required:
            raise AIServiceError('还缺少分类名称。')
        return None
    category = family.categories.filter(name=category_name, category_type=category_type).first()
    if not category:
        raise AIServiceError(f'没有找到{category_type}分类“{category_name}”。')
    return category


def _record_queryset(entity, family, membership, can_manage_family):
    if entity == 'income':
        qs = family.incomes.select_related('member', 'category', 'account').all()
    else:
        qs = family.expenses.select_related('member', 'category', 'account').all()
    if not can_manage_family and membership:
        qs = qs.filter(member=membership)
    return qs


def _apply_record_filters(qs, entity, filters, family, can_manage_family):
    filters = filters or {}
    if filters.get('date'):
        field_name = 'income_date' if entity == 'income' else 'expense_date'
        qs = qs.filter(**{field_name: parse_date(filters['date'])})
    if filters.get('amount') not in (None, ''):
        qs = qs.filter(amount=_parse_decimal(filters['amount'], '金额'))
    if filters.get('note'):
        qs = qs.filter(note__icontains=filters['note'].strip())
    if filters.get('category_name'):
        category_type = 'income' if entity == 'income' else 'expense'
        category = family.categories.filter(name=filters['category_name'].strip(), category_type=category_type).first()
        if category:
            qs = qs.filter(category=category)
    if can_manage_family and filters.get('member_name'):
        qs = qs.filter(member__display_name=filters['member_name'].strip())
    return qs


def _serialize_record(record, entity):
    date_value = record.income_date if entity == 'income' else record.expense_date
    return f'#{record.id} {date_value:%Y-%m-%d} {record.member.display_name} {record.category.name} {record.amount}元'


def _handle_record_action(entity, operation, filters, values, family, membership, can_manage_family):
    from .models import ExpenseRecord, IncomeRecord

    qs = _record_queryset(entity, family, membership, can_manage_family)
    qs = _apply_record_filters(qs, entity, filters, family, can_manage_family)
    model_class = IncomeRecord if entity == 'income' else ExpenseRecord

    if operation == 'list':
        items = list(qs.order_by('-created_at')[: int(filters.get('limit') or 5)])
        if not items:
            return '没有找到符合条件的记录。'
        return '找到这些记录：' + '；'.join(_serialize_record(item, entity) for item in items)

    if operation == 'create':
        amount = _parse_decimal(values.get('amount'), '金额')
        account = _resolve_account(family, values)
        category = _resolve_category(family, 'income' if entity == 'income' else 'expense', values)
        member = _resolve_member(family, membership, can_manage_family, values)
        date_text = values.get('date') or timezone.localdate().strftime('%Y-%m-%d')
        record_date = parse_date(date_text)
        if not record_date:
            raise AIServiceError('日期格式不正确。')
        record = model_class(
            family=family,
            member=member,
            category=category,
            account=account,
            amount=amount,
            note=(values.get('note') or '').strip(),
        )
        if entity == 'income':
            record.income_date = record_date
            record.save()
            account.balance += amount
        else:
            record.expense_date = record_date
            record.is_shared = bool(values.get('is_shared', True))
            record.save()
            account.balance -= amount
        account.save(update_fields=['balance'])
        return f'已新增{ "收入" if entity == "income" else "支出"}记录：{_serialize_record(record, entity)}。'

    items = list(qs.order_by('-created_at')[:2])
    if not items:
        return '没有找到要操作的记录。'
    if len(items) > 1:
        return '找到多条匹配记录，请补充日期、金额、备注或分类后再试。'

    record = items[0]
    old_account = record.account
    old_amount = record.amount

    if operation == 'delete':
        if entity == 'income':
            old_account.balance -= old_amount
        else:
            old_account.balance += old_amount
        old_account.save(update_fields=['balance'])
        summary = _serialize_record(record, entity)
        record.delete()
        return f'已删除记录：{summary}。'

    if operation == 'update':
        if values.get('amount') not in (None, ''):
            record.amount = _parse_decimal(values.get('amount'), '金额')
        if values.get('note') is not None:
            record.note = values.get('note') or ''
        if values.get('date'):
            record_date = parse_date(values['date'])
            if not record_date:
                raise AIServiceError('日期格式不正确。')
            if entity == 'income':
                record.income_date = record_date
            else:
                record.expense_date = record_date
        if values.get('category_name'):
            record.category = _resolve_category(family, 'income' if entity == 'income' else 'expense', values)
        if values.get('account_name'):
            record.account = _resolve_account(family, values)
        if entity == 'expense' and values.get('is_shared') is not None:
            record.is_shared = bool(values['is_shared'])
        if can_manage_family and values.get('member_name'):
            record.member = _resolve_member(family, membership, can_manage_family, values)

        if entity == 'income':
            old_account.balance -= old_amount
            old_account.save(update_fields=['balance'])
            record.save()
            record.account.balance += record.amount
            record.account.save(update_fields=['balance'])
        else:
            old_account.balance += old_amount
            old_account.save(update_fields=['balance'])
            record.save()
            record.account.balance -= record.amount
            record.account.save(update_fields=['balance'])
        return f'已更新记录：{_serialize_record(record, entity)}。'

    raise AIServiceError('暂不支持该记录操作。')


def _handle_budget_action(operation, filters, values, family):
    month_text = (values.get('month') or filters.get('month') or '').strip()
    if not month_text:
        raise AIServiceError('预算操作还缺少月份。')
    month_value = parse_date(f'{month_text}-01')
    if not month_value:
        raise AIServiceError('预算月份格式不正确，请使用 YYYY-MM。')
    budget = family.budgets.filter(month=month_value).first()

    if operation == 'list':
        budgets = family.budgets.order_by('-month')[:6]
        if not budgets:
            return '当前还没有预算记录。'
        return '最近预算：' + '；'.join(f'{item.month:%Y-%m} 总预算{item.total_budget}元 预警{item.warning_threshold}%' for item in budgets)
    if operation == 'create':
        if budget:
            return f'{month_text} 的预算已存在，请改用修改。'
        total_budget = _parse_decimal(values.get('total_budget'), '总预算')
        warning_threshold = int(values.get('warning_threshold') or 80)
        family.budgets.create(month=month_value, total_budget=total_budget, warning_threshold=warning_threshold)
        return f'已创建 {month_text} 的预算，总预算 {total_budget} 元，预警线 {warning_threshold}%。'
    if operation == 'update':
        if not budget:
            return f'没有找到 {month_text} 的预算。'
        if values.get('total_budget') not in (None, ''):
            budget.total_budget = _parse_decimal(values.get('total_budget'), '总预算')
        if values.get('warning_threshold') not in (None, ''):
            budget.warning_threshold = int(values.get('warning_threshold'))
        budget.save()
        return f'已更新 {month_text} 的预算。'
    if operation == 'delete':
        if not budget:
            return f'没有找到 {month_text} 的预算。'
        budget.delete()
        return f'已删除 {month_text} 的预算。'
    raise AIServiceError('暂不支持该预算操作。')


def _handle_category_action(operation, filters, values, family):
    category_type = _normalize_category_type(values.get('category_type') or filters.get('category_type'))
    if category_type not in {'income', 'expense'}:
        raise AIServiceError('分类类型必须是 income 或 expense。')
    category_name = (filters.get('name') or values.get('name') or '').strip()

    if operation == 'list':
        categories = family.categories.filter(category_type=category_type).order_by('name')
        if not categories:
            return '没有找到分类。'
        return '分类列表：' + '、'.join(item.name for item in categories)

    if operation == 'create':
        if not category_name:
            raise AIServiceError('创建分类还缺少名称。')
        category, created = family.categories.get_or_create(name=category_name, category_type=category_type)
        return f'已创建分类“{category.name}”。' if created else f'分类“{category.name}”已存在。'

    category = family.categories.filter(name=category_name, category_type=category_type).first()
    if not category:
        return f'没有找到分类“{category_name}”。'

    if operation == 'update':
        new_name = (values.get('new_name') or values.get('name') or '').strip()
        if not new_name:
            raise AIServiceError('修改分类还缺少新名称。')
        category.name = new_name
        category.save()
        return f'已把分类修改为“{new_name}”。'

    if operation == 'delete':
        category.delete()
        return f'已删除分类“{category_name}”。'

    raise AIServiceError('暂不支持该分类操作。')


def execute_ai_chat_action(plan, family, membership, can_manage_family):
    if plan.get('mode') != 'action':
        return plan.get('reply') or '我已经完成分析。'

    action = plan.get('action') or {}
    entity = action.get('entity')
    operation = action.get('operation')
    filters = action.get('filters') or {}
    values = action.get('values') or {}

    if entity in {'income', 'expense'}:
        return _handle_record_action(entity, operation, filters, values, family, membership, can_manage_family)

    if not can_manage_family:
        raise AIServiceError('当前权限只允许操作自己的收入和支出记录。')

    if entity == 'budget':
        return _handle_budget_action(operation, filters, values, family)
    if entity == 'category':
        return _handle_category_action(operation, filters, values, family)

    raise AIServiceError('当前版本暂不支持这个操作对象。')
