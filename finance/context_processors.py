def finance_permissions(request):
    if not request.user.is_authenticated:
        return {}

    membership = request.user.family_memberships.select_related('family').filter(is_active=True).first()
    can_manage_family = bool(membership and membership.role == 'admin')
    return {
        'current_membership': membership,
        'can_manage_family': can_manage_family,
    }
