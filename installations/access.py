"""Кто видит, оформляет и правит монтажи."""
from django.db.models import Exists, OuterRef, Prefetch

from orders.models import Measurement
from orders.serializers import user_city_id

from .models import EventKind, Installation, InstallationEvent, InstallationStatus, InstallationVisit

# Оформляет монтаж менеджер (и роли с его правами по заказам)
CREATE_ROLES = frozenset({'manager', 'leader', 'multi_city_leader', 'group_leader', 'admin'})
# Список общий на город: смотрят и правят все пользователи города, кроме монтажников.
# Отдел рекламаций с заказами не работает.
LIST_ROLES = CREATE_ROLES | {'service_manager'}
# Монтажник видит монтажи, где он на выезде, и графики коллег (только просмотр)
INSTALLER_ROLE = 'installer'
# Виды файлов, которые загружает монтажник
INSTALLER_FILE_KINDS = frozenset({'act', 'act_unsigned', 'result'})
# «Назначить монтаж» после «Не готов к монтажу» нажимает менеджер или СМ
READY_ROLES = LIST_ROLES


def can_see_installations(user):
    return (
        user.is_authenticated
        and (user.role in LIST_ROLES or user.role == INSTALLER_ROLE)
        and not getattr(user, 'measurements_only', False)
    )


def can_schedule_installations(user):
    return user.can_manage_service or user.role == 'admin'


def can_unassign_installation(user, inst):
    if inst.complaint_id:
        return False
    if can_schedule_installations(user):
        return True
    if user.role != 'manager':
        return False
    if user.salon_id:
        return inst.order.salon_id == user.salon_id
    return inst.order.manager_id == user.id


def manager_installations_scope(queryset, user):
    if user.salon_id:
        return queryset.filter(order__salon_id=user.salon_id)
    return queryset.filter(order__manager=user)


def deletable_installations(user):
    if user.role != 'manager':
        return Installation.objects.none()
    # При снятии с графика выезд удаляется, но событие назначения сохраняется.
    qs = Installation.objects.filter(
        complaint__isnull=True, visits__isnull=True,
        status__in=(InstallationStatus.NOT_PLANNED, InstallationStatus.NOT_READY),
    ).exclude(events__kind=EventKind.ASSIGNED).exclude(events__old_status=InstallationStatus.PARTIALLY_DONE)
    return manager_installations_scope(qs, user)


def with_management_info(queryset, user):
    repeats = InstallationEvent.objects.filter(
        installation_id=OuterRef('pk'), kind=EventKind.STATUS_CHANGED,
        old_status=InstallationStatus.PARTIALLY_DONE, new_status=InstallationStatus.NOT_PLANNED,
    )
    return queryset.annotate(
        repeat_requested_at=repeats.order_by('-id').values('created_at')[:1],
        can_delete=Exists(deletable_installations(user).filter(pk=OuterRef('pk'))),
    )


def is_installer_of(user, inst):
    """Монтажник стоит на текущем выезде монтажа."""
    visit = inst.current_visit
    return (
        user.role == INSTALLER_ROLE and visit is not None
        and any(u.id == user.id for u in visit.installers.all())
    )


def installations_for_user(user, *, include_complaint_work=False):
    qs = Installation.objects.select_related(
        'order', 'order__salon', 'order__salon__city', 'order__manager',
        'order__measurement_request', 'complaint', 'created_by', 'irrelevant_requested_by', 'rating',
    ).prefetch_related(
        'files',
        Prefetch('visits', queryset=InstallationVisit.objects.select_related(
            'reschedule_requested_by',
        ).prefetch_related('installers')),
        # Бланки выполненных замеров идут в пакет документов
        Prefetch(
            'order__measurement_request__measurements',
            queryset=Measurement.objects.filter(is_done=True).order_by('id'),
            to_attr='done_measurements',
        ),
    )
    regular = qs.filter(complaint__isnull=True)
    if include_complaint_work and can_see_installations(user):
        from projects.api_views import scope_complaints_for_user
        from projects.models import Complaint
        visible = scope_complaints_for_user(Complaint.objects.filter(installer_work_paid=True), user)
        if user.role == INSTALLER_ROLE:
            visible = visible.filter(installer_assigned=user)
        work = qs.filter(complaint__in=visible)
    else:
        work = qs.none()
    qs = regular
    if not can_see_installations(user):
        return qs.none()
    if user.role == 'admin':
        return qs | work
    if user.role == INSTALLER_ROLE:
        return (qs.filter(visits__installers=user) | work).distinct()
    if user.role == 'multi_city_leader':
        return qs.filter(order__salon__city_id__in=user.leadership_city_ids()) | work
    if user.role == 'group_leader':
        return qs.filter(order__salon_id__in=user.managed_salon_ids()) | work
    if user.combines_service_roles:
        return manager_installations_scope(qs, user) | work
    city_id = user_city_id(user)
    if not city_id:
        return work
    return qs.filter(order__salon__city_id=city_id) | work
