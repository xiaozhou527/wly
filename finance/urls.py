from django.urls import path

from .views import (
    ai_chat_view,
    ai_assistant_view,
    UserLoginView,
    UserLogoutView,
    dashboard,
    export_data,
    export_monthly_report,
    export_monthly_report_pdf,
    expense_list,
    family_setup,
    import_export_view,
    income_list,
    reports_view,
    register,
    settings_view,
)

urlpatterns = [
    path('', dashboard, name='dashboard'),
    path('ai/chat/', ai_chat_view, name='ai_chat'),
    path('ai/assistant/', ai_assistant_view, name='ai_assistant'),
    path('login/', UserLoginView.as_view(), name='login'),
    path('logout/', UserLogoutView.as_view(), name='logout'),
    path('register/', register, name='register'),
    path('family/setup/', family_setup, name='family_setup'),
    path('income/', income_list, name='income_list'),
    path('expense/', expense_list, name='expense_list'),
    path('reports/', reports_view, name='reports'),
    path('import-export/', import_export_view, name='import_export'),
    path('export/<str:record_type>/', export_data, name='export_data'),
    path('export-report/monthly/', export_monthly_report, name='export_monthly_report'),
    path('export-report/monthly-pdf/', export_monthly_report_pdf, name='export_monthly_report_pdf'),
    path('settings/', settings_view, name='settings'),
]
