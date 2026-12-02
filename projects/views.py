from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db.models import Q, Count
from django.db import transaction
from django.utils import timezone
from users.models import User, City
from .access import in_manager_salon, salon_complaints_q
from .forms import ComplaintEditForm
from .models import (
    Complaint,
    ComplaintReason,
    ProductionSite,
    DefectiveProduct,
    ComplaintAttachment,
    ComplaintComment,
    ShippingRegistry,
    Notification,
    ComplaintStatus, OVERDUE_COMPLAINT_STATUSES,
)
from .decorators import role_required, complaint_access_required


def _legacy_installer_payment(request, complaint=None):
    from orders.api_views import get_orders_queryset_for_user

    raw = request.POST.get('installer_work_paid')
    paid = {'true': True, 'false': False}.get(raw, getattr(complaint, 'installer_work_paid', None))
    if paid is None:
        raise ValueError('Укажите, оплачивается ли работа монтажника.')
    order = getattr(complaint, 'source_order', None)
    order_id = request.POST.get('source_order_id', '').strip()
    if paid and order is None and order_id.isdecimal():
        order = get_orders_queryset_for_user(request.user).filter(pk=int(order_id)).first()
    if paid and order_id and order is None:
        raise ValueError('Для оплачиваемой работы укажите доступный заказ.')
    if complaint and hasattr(complaint, 'paid_installation') and paid != complaint.installer_work_paid:
        raise ValueError('По рекламации уже оформляются работы. Оплату менять нельзя.')
    return paid, order


def _complaint_for_view(request, pk):
    queryset = Complaint.objects.all()
    if request.user.role == 'group_leader':
        from .api_views import group_leader_complaints_q
        queryset = queryset.filter(group_leader_complaints_q(request.user))
    if request.user.role == 'multi_city_leader':
        from .api_views import city_leader_complaints_q
        queryset = queryset.filter(city_leader_complaints_q(request.user))
    if request.user.combines_service_roles:
        queryset = queryset.filter(salon_complaints_q(request.user))
    return get_object_or_404(queryset, pk=pk)


@login_required(login_url='/api/v1/login/')
def complaint_list(request):
    """Список рекламаций"""
    
    # Получаем все рекламации
    complaints = Complaint.objects.select_related(
        'initiator',
        'recipient',
        'manager',
        'production_site',
        'reason'
    ).prefetch_related('defective_products', 'attachments')
    if request.user.role == 'group_leader':
        from .api_views import group_leader_complaints_q
        complaints = complaints.filter(group_leader_complaints_q(request.user))
    if request.user.role == 'multi_city_leader':
        from .api_views import city_leader_complaints_q
        complaints = complaints.filter(city_leader_complaints_q(request.user))
    if request.user.combines_service_roles:
        complaints = complaints.filter(salon_complaints_q(request.user))
    
    # Фильтрация по ролям
    # 1. Монтажник видит только назначенные ему (независимо от города)
    if request.user.role == 'installer':
        complaints = complaints.filter(
            Q(initiator=request.user) | Q(installer_assigned=request.user)
        )
    # 2. Администратор, Руководитель, Менеджер и СМ - базовый набор, дальнейшие ограничения ниже
    elif request.user.role in ['admin', 'leader', 'manager', 'service_manager']:
        pass  # Без фильтрации
    # 4. ОР видит только фабричные рекламации (по всем городам)
    elif request.user.role == 'complaint_department':
        complaints = complaints.filter(complaint_type='factory')
    
    # Фильтр "Требуют планирования" для монтажника
    needs_planning = request.GET.get('needs_planning')
    if needs_planning and request.user.role == 'installer':
        complaints = complaints.filter(
            installer_assigned=request.user,
            status__in=['waiting_installer_date', 'needs_planning', 'installer_not_planned', 'installer_overdue']
        )
    
    # Фильтр "Мои задачи" для быстрого доступа из дашборда
    my_tasks_key = request.GET.get('my_tasks')
    completed_statuses = {
        ComplaintStatus.COMPLETED,
        ComplaintStatus.RESOLVED,
        ComplaintStatus.CLOSED,
    }
    active_statuses = [status for status, _ in ComplaintStatus.choices if status not in completed_statuses]
    sm_overdue_filter = (
        Q(status='sm_response_overdue') |
        Q(status='factory_approved', sm_response_deadline__lt=timezone.now())
    )
    if my_tasks_key:
        role_task_filters = {
            'installer': {
                'in_work': (Q(installer_assigned=request.user) | Q(initiator=request.user)) & Q(status__in=active_statuses),
                'needs_planning': Q(installer_assigned=request.user, status__in=[
                    'waiting_installer_date', 'needs_planning', 'installer_not_planned', 'installer_overdue'
                ]),
                'planned': Q(installer_assigned=request.user, status__in=[
                    'installation_planned', 'both_planned'
                ]),
                'completed': Q(installer_assigned=request.user, status__in=[
                    'under_sm_review', 'completed'
                ]),
            },
            'manager': {
                'in_work': (Q(manager=request.user) | Q(initiator=request.user) | Q(recipient=request.user)) & Q(status__in=active_statuses),
                'in_progress': Q(manager=request.user, status='in_progress'),
                'on_warehouse': Q(manager=request.user, status='on_warehouse'),
                'shipping_overdue': Q(status='shipping_overdue'),
            },
            'service_manager': {
                'in_work': Q(status__in=active_statuses),
                'new': Q(status='new'),
                'review': Q(status__in=['under_sm_review', 'factory_approved', 'factory_rejected']),
                'overdue': sm_overdue_filter,
            },
            'complaint_department': {
                'in_work': Q(complaint_type='factory', status__in=active_statuses),
                'pending': Q(complaint_type='factory', status='sent'),
                'overdue': Q(complaint_type='factory', status='factory_response_overdue'),
            },
            'admin': {
                'new': Q(status='new'),
                'factory_overdue': Q(status='factory_response_overdue'),
                'shipping_overdue': Q(status='shipping_overdue'),
                'sm_overdue': sm_overdue_filter,
            },
            'leader': {
                'new': Q(status='new'),
                'factory_overdue': Q(status='factory_response_overdue'),
                'shipping_overdue': Q(status='shipping_overdue'),
                'sm_overdue': sm_overdue_filter,
            },
        }
        
        role = 'leader' if request.user.role == 'multi_city_leader' else request.user.role
        role_filters = role_task_filters.get(role, {})
        task_filter = role_filters.get(my_tasks_key)
        if task_filter:
            complaints = complaints.filter(task_filter)
    
    # Фильтрация по статусу
    status_filter = request.GET.get('status')
    if status_filter:
        complaints = complaints.filter(status=status_filter)
    
    # Фильтрация по причине
    reason_filter = request.GET.get('reason')
    if reason_filter:
        complaints = complaints.filter(reason_id=reason_filter)
    
    # Фильтрация по инициатору (созданные мной) и назначению
    my_complaints_filter = request.GET.get('created_by_me')
    assigned_filter = request.GET.get('my_orders')
    
    if my_complaints_filter and assigned_filter:
        assigned_condition = (
            Q(manager=request.user) | Q(recipient=request.user)
            if request.user.role == 'manager'
            else Q(recipient=request.user)
        )
        complaints = complaints.filter(Q(initiator=request.user) | assigned_condition)
    else:
        if my_complaints_filter:
            complaints = complaints.filter(initiator=request.user)
    
        if assigned_filter:
            if request.user.role == 'manager':
                complaints = complaints.filter(Q(manager=request.user) | Q(recipient=request.user))
            elif request.user.role == 'service_manager':
                complaints = complaints.filter(Q(recipient=request.user))
            elif request.user.role == 'installer':
                complaints = complaints.filter(installer_assigned=request.user)
            else:
                complaints = complaints.filter(recipient=request.user)
    
    if request.user.role == 'multi_city_leader':
        from .api_views import city_leader_complaints_q
        complaints = complaints.filter(city_leader_complaints_q(request.user))

    # Исключаем закрытые и выполненные рекламации по умолчанию
    exclude_closed_param = request.GET.get('exclude_closed')
    if exclude_closed_param is None:
        exclude_closed = True
    else:
        exclude_closed = exclude_closed_param not in ['0', 'false', 'False']
    
    if exclude_closed:
        complaints = complaints.exclude(status__in=['closed', 'completed'])
    
    # Фильтрация по городам
    cities = None
    selected_city_id = request.GET.get('city', '').strip()

    if request.user.role == 'multi_city_leader':
        from .api_views import city_leader_complaints_q
        if selected_city_id := request.GET.get('city'):
            complaints = complaints.filter(city_leader_complaints_q(request.user, city_id=selected_city_id))
    elif request.user.role in ['admin', 'complaint_department']:
        cities = City.objects.order_by('name')
        if selected_city_id:
            complaints = complaints.filter(
                Q(initiator__city_id=selected_city_id) |
                Q(recipient__city_id=selected_city_id) |
                Q(manager__city_id=selected_city_id)
            )
    else:
        user_city = getattr(request.user, 'city', None)
        if request.user.role == 'service_manager':
            personal_filter = Q(initiator=request.user)
            if user_city:
                city_filter = Q(initiator__city=user_city)
                complaints = complaints.filter(city_filter | personal_filter)
            else:
                complaints = complaints.filter(personal_filter)
        elif request.user.role in ['manager', 'leader'] and user_city:
            city_filter = Q(initiator__city=user_city)
            complaints = complaints.filter(city_filter)

    # Поиск
    search_query = request.GET.get('search', '').strip()
    if search_query:
        search_conditions = (
            Q(order_number__icontains=search_query) |
            Q(client_name__icontains=search_query) |
            Q(contact_person__icontains=search_query) |
            Q(address__icontains=search_query)
        )
        
        normalized_phone_query = ''.join(ch for ch in search_query if ch.isdigit())
        phone_conditions = Q(contact_phone__icontains=search_query)
        if normalized_phone_query:
            regex_pattern = '[^0-9]*'.join(normalized_phone_query)
            phone_conditions |= Q(contact_phone__iregex=regex_pattern)
        
        complaints = complaints.filter(search_conditions | phone_conditions)
    
    # Сортировка
    sort_by = request.GET.get('sort', '-created_at')
    complaints = complaints.order_by(sort_by)
    
    # Проверяем просрочку для рекламаций с монтажником
    installer_complaints = complaints.filter(
        installer_assigned__isnull=False,
        installer_assigned_at__isnull=False
    ).exclude(
        status__in=['completed', 'resolved', 'closed']
    )
    for complaint in installer_complaints:
        complaint.check_installer_overdue()
    
    overdue = request.GET.get('overdue') in ('true', '1')
    if overdue:
        complaints = complaints.filter(status__in=OVERDUE_COMPLAINT_STATUSES)

    # Получаем данные для фильтров
    reasons = ComplaintReason.objects.filter(is_active=True)
    statuses = Complaint._meta.get_field('status').choices
    
    # Статистика
    stats = {
        'total': complaints.count(),
        'new': complaints.filter(status='new').count(),
        'in_progress': complaints.filter(status='in_progress').count(),
        'resolved': complaints.filter(status='resolved').count(),
    }
    
    # Дополнительная статистика для монтажника
    if request.user.role == 'installer':
        stats['needs_planning'] = complaints.filter(
            installer_assigned=request.user,
            status__in=['waiting_installer_date', 'needs_planning']
        ).count()
        stats['in_work'] = complaints.filter(
            installer_assigned=request.user,
            status='installation_planned'
        ).count()
    
    context = {
        'complaints': complaints,
        'reasons': reasons,
        'statuses': statuses,
        'stats': stats,
        'current_status': status_filter,
        'current_reason': reason_filter,
        'search_query': search_query,
        'cities': cities,
        'selected_city_id': selected_city_id,
        'exclude_closed': exclude_closed,
        'overdue': overdue,
        'created_by_me': bool(my_complaints_filter),
        'my_orders': bool(assigned_filter),
    }
    
    return render(request, 'projects/complaint_list.html', context)


@login_required(login_url='/api/v1/login/')
@complaint_access_required(
    check_initiator=True,
    check_recipient=True,
    check_manager=True,
    check_installer=True,
    allow_manager_all=True,
)
def complaint_detail(request, pk):
    """Детальная страница рекламации"""
    
    complaint = get_object_or_404(
        Complaint.objects.select_related(
            'initiator',
            'recipient',
            'manager',
            'production_site',
            'reason'
        ).prefetch_related(
            'defective_products',
            'attachments',
            'comments__author'
        ),
        pk=pk
    )
    
    # Обработка POST-запросов
    if request.method == 'POST':
        action = request.path.split('/')[-2]  # Получаем действие из URL
        
        # Действия менеджера (назначенный или из того же города)
        def _manager_has_access(complaint):
            if request.user.role == 'group_leader':
                return True
            if request.user.role != 'manager':
                return False
            if complaint.manager == request.user:
                return True
            user_city = getattr(request.user, 'city', None)
            if not user_city:
                return False
            if complaint.manager and getattr(complaint.manager, 'city', None) == user_city:
                return True
            if not complaint.manager and complaint.initiator:
                initiator_city = getattr(complaint.initiator, 'city', None)
                return initiator_city and initiator_city.id == user_city.id
            return False

        if action != 'plan-installation' and _manager_has_access(complaint):
            if action == 'start-production' and complaint.status == 'in_progress':
                # Запуск производства
                production_deadline = request.POST.get('production_deadline')
                if production_deadline:
                    from datetime import datetime
                    deadline = datetime.fromisoformat(production_deadline)
                    complaint.start_production(deadline)
                    messages.success(request, 'Заказ запущен в производство')
                else:
                    messages.error(request, 'Укажите дату готовности')
            
            elif action == 'mark-warehouse' and complaint.status == 'in_production':
                # Товар готов на складе
                complaint.mark_on_warehouse()
                messages.success(request, 'Товар отмечен как готовый на складе')
            
            elif action == 'plan-shipping' and complaint.status in ['on_warehouse', 'installation_planned']:
                # Планирование отгрузки
                shipping_date = request.POST.get('shipping_date')
                if shipping_date:
                    from datetime import datetime
                    shipping_date = datetime.fromisoformat(shipping_date)
                    complaint.plan_shipping(shipping_date)
                    messages.success(request, f'Отгрузка запланирована на {shipping_date.strftime("%d.%m.%Y")}')
                else:
                    messages.error(request, 'Укажите дату отгрузки')
        
        # Действия СМ
        elif request.user.can_assign_complaint_installer:
            if action == 'plan-installation' and complaint.status in ['on_warehouse', 'shipping_planned']:
                # Планирование монтажа
                installation_date = request.POST.get('installation_date')
                installer_id = request.POST.get('installer')
                if installation_date and installer_id:
                    from datetime import datetime
                    installation_date = datetime.fromisoformat(installation_date)
                    installer = User.objects.get(id=installer_id)
                    from rest_framework.exceptions import ValidationError
                    try:
                        complaint.installer_work_paid, complaint.source_order = _legacy_installer_payment(request, complaint)
                        complaint.plan_installation_by_sm(installer, installation_date)
                    except ValueError as exc:
                        messages.error(request, str(exc))
                        return redirect('projects:complaint_detail', pk=complaint.id)
                    except ValidationError as exc:
                        messages.error(request, str(exc.detail['detail']))
                        return redirect('projects:complaint_detail', pk=complaint.id)
                    messages.success(request, f'Монтаж запланирован на {installation_date.strftime("%d.%m.%Y %H:%M")}, монтажник: {installer.get_full_name() or installer.username}')
                else:
                    messages.error(request, 'Укажите дату монтажа и монтажника')
        
        return redirect('projects:complaint_detail', pk=complaint.id)
    
    from datetime import date
    
    closure_reason = None
    if complaint.status == 'closed':
        closure_prefix = 'Рекламация завершена сервис-менеджером'
        comments_list = list(complaint.comments.all())
        for comment in reversed(comments_list):
            if comment.text.startswith(closure_prefix):
                if 'Причина:' in comment.text:
                    closure_reason = comment.text.split('Причина:', 1)[1].strip()
                    if not closure_reason:
                        closure_reason = 'Не указана'
                elif 'без указанной причины' in comment.text.lower():
                    closure_reason = 'Не указана'
                else:
                    closure_reason = comment.text.replace(closure_prefix, '').strip() or 'Не указана'
                break
    
    # Менеджер может выполнять действия, если назначен или из того же города
    can_do_manager_actions = request.user.role == 'group_leader'
    if request.user.role == 'manager':
        user_city = getattr(request.user, 'city', None)
        if complaint.manager == request.user:
            can_do_manager_actions = True
        elif user_city and complaint.manager and getattr(complaint.manager, 'city_id', None) == user_city.id:
            can_do_manager_actions = True
        elif user_city and not complaint.manager and complaint.initiator and getattr(complaint.initiator, 'city_id', None) == user_city.id:
            can_do_manager_actions = True

    context = {
        'complaint': complaint,
        'today': date.today().isoformat(),
        'available_installers': User.objects.filter(role='installer', is_active=True),
        'closure_reason': closure_reason,
        'can_do_manager_actions': can_do_manager_actions,
    }
    
    return render(request, 'projects/complaint_detail.html', context)


@login_required(login_url='/api/v1/login/')
@complaint_access_required(check_initiator=True, check_recipient=True, check_manager=True, allow_manager_all=True)
def complaint_edit(request, pk):
    """Редактирование рекламации сервис-менеджером."""
    if request.user.role == 'installer':
        raise PermissionDenied('Монтажник меняет дату выезда через планирование.')
    complaints = Complaint.objects.select_related(
        'initiator', 'recipient', 'manager', 'production_site', 'reason',
    )
    if request.user.combines_service_roles:
        complaints = complaints.filter(salon_complaints_q(request.user))
    complaint = get_object_or_404(complaints, pk=pk)
    # Разрешаем редактирование инициатору, СМ, менеджерам из того же города и пользователям с расширенными правами
    def _manager_can_edit(complaint):
        if request.user.role == 'group_leader':
            return True
        if request.user.role != 'manager':
            return False
        if complaint.manager == request.user:
            return True
        user_city = getattr(request.user, 'city', None)
        if not user_city:
            return False
        if complaint.manager and getattr(complaint.manager, 'city', None) == user_city:
            return True
        if not complaint.manager and complaint.initiator:
            initiator_city = getattr(complaint.initiator, 'city', None)
            return initiator_city and initiator_city.id == user_city.id
        return False

    if not (
        complaint.initiator == request.user or
        request.user.combines_service_roles or
        request.user.role in ['service_manager', 'admin', 'leader', 'multi_city_leader'] or
        _manager_can_edit(complaint)
    ):
        messages.error(request, 'У вас нет прав для редактирования этой рекламации')
        return redirect('projects:complaint_detail', pk=complaint.id)

    form = ComplaintEditForm(
        request.POST or None,
        request.FILES or None,
        instance=complaint,
        user=request.user,
    )

    if request.method == 'POST':
        if form.is_valid():
            form.save()
            
            # Обрабатываем новые вложения (фото/видео/документы)
            files = request.FILES.getlist('attachments')
            for file in files:
                # Определяем тип файла по расширению
                file_ext = file.name.lower().split('.')[-1]
                if file_ext in ['jpg', 'jpeg', 'jfif', 'jpe', 'png', 'gif', 'webp', 'bmp', 'heic', 'heif', 'avif']:
                    attachment_type = 'photo'
                elif file_ext in ['mp4', 'avi', 'mov', 'wmv', 'flv']:
                    attachment_type = 'video'
                else:
                    attachment_type = 'document'
                
                ComplaintAttachment.objects.create(
                    complaint=complaint,
                    file=file,
                    attachment_type=attachment_type
                )
            
            # Обрабатываем новые коммерческие предложения
            commercial_offers = request.FILES.getlist('commercial_offers')
            for co_file in commercial_offers:
                ComplaintAttachment.objects.create(
                    complaint=complaint,
                    file=co_file,
                    attachment_type='commercial_offer',
                    description='Коммерческое предложение'
                )
            
            messages.success(request, 'Данные рекламации обновлены')
            return redirect('projects:complaint_detail', pk=complaint.id)
        else:
            messages.error(request, 'Исправьте ошибки в форме')

    context = {
        'complaint': complaint,
        'form': form,
    }

    return render(request, 'projects/complaint_edit.html', context)


@login_required(login_url='/api/v1/login/')
def complaint_create(request):
    """Создание новой рекламации"""
    if request.method == 'POST':
        try:
            with transaction.atomic():
                # Получаем данные из формы
                recipient_id = request.POST.get('recipient')
                manager_id = request.POST.get('manager')
                production_site_id = request.POST.get('production_site')
                reason_id = request.POST.get('reason')
                final_manager_id = manager_id
                manager = User.objects.filter(pk=manager_id, role='manager', is_active=True).first() if manager_id else None
                if request.user.combines_service_roles and not in_manager_salon(request.user, manager):
                    messages.error(request, 'Выберите менеджера своего салона.')
                    raise ValueError('Manager outside salon')
                
                # Валидация обязательных полей
                required_fields = [production_site_id, reason_id, 
                           request.POST.get('order_number'), 
                           request.POST.get('client_name'),
                           request.POST.get('address'),
                           request.POST.get('contact_person'),
                                 request.POST.get('contact_phone')]
                
                if not all(required_fields):
                    messages.error(request, 'Заполните все обязательные поля')
                    raise ValueError('Missing required fields')
                
                # Для монтажников обязательно нужны вложения (фото/видео/документы)
                if request.user.role == 'installer':
                    if not request.FILES.getlist('attachments'):
                        messages.error(request, 'Для монтажников обязательно нужно прикрепить фото/видео/документы!')
                        raise ValueError('Installer must attach files')
                
                # Обработка типа рекламации для СМ
                complaint_type = request.POST.get('complaint_type')
                installer_id = request.POST.get('installer')
                if (complaint_type == 'installer' or installer_id
                        or (recipient_id and User.objects.filter(pk=recipient_id, role='installer').exists())):
                    if not request.user.can_assign_complaint_installer:
                        raise PermissionDenied('Назначать монтажника может только сервис-менеджер.')
                
                # Определяем получателя
                if request.user.can_assign_complaint_installer and complaint_type:
                    # СМ выбрал тип рекламации сразу
                    if complaint_type == 'manager':
                        # Получатель - менеджер заказа
                        recipient = User.objects.get(id=manager_id)
                    elif complaint_type == 'installer':
                        # Получатель - выбранный монтажник
                        if not installer_id:
                            messages.error(request, 'Для типа "Монтажник" нужно выбрать монтажника')
                            raise ValueError('Installer required for installer type')
                        recipient = User.objects.get(id=installer_id, role='installer', is_active=True)
                    elif complaint_type == 'factory':
                        # Получатель - первый ОР
                        recipient = User.objects.filter(role='complaint_department', is_active=True).first()
                        if not recipient:
                            messages.error(request, 'Не найден отдел рекламаций')
                            raise ValueError('No complaint department found')
                elif recipient_id:
                    recipient = User.objects.get(id=recipient_id)
                else:
                    # Если инициатор - менеджер или монтажник, получатель - первый СМ
                    if request.user.can_assign_complaint_installer:
                        recipient = request.user
                    else:
                        recipient = Complaint.service_manager_for(manager, request.user.city_id) or manager
                        if not recipient:
                            messages.error(request, 'Не найден сервис-менеджер для назначения')
                            raise ValueError('No service manager found')
                
                # Определяем менеджера заказа (все инициаторы выбирают вручную)
                # Валидация: менеджер заказа обязателен для всех
                if not final_manager_id:
                    messages.error(request, 'Необходимо указать менеджера заказа')
                    raise ValueError('Manager is required')
                
                paid, source_order = None, None
                if complaint_type == 'installer':
                    try:
                        paid, source_order = _legacy_installer_payment(request)
                    except ValueError as exc:
                        messages.error(request, str(exc))
                        raise
                if request.user.role == 'multi_city_leader':
                    city_id = request.user.city_id or getattr(manager, 'city_id', None)
                    if city_id not in request.user.leadership_city_ids():
                        raise ValueError('Выберите менеджера закреплённого города.')
                # Создаем рекламацию
                complaint = Complaint.objects.create(
                    installer_work_paid=paid,
                    source_order=source_order,
                    initiator=request.user,
                    recipient=recipient,
                    manager_id=final_manager_id,
                    production_site_id=production_site_id,
                    reason_id=reason_id,
                    order_number=request.POST.get('order_number'),
                    client_name=request.POST.get('client_name'),
                    address=request.POST.get('address'),
                    contact_person=request.POST.get('contact_person'),
                    contact_phone=request.POST.get('contact_phone'),
                    additional_info=request.POST.get('additional_info', '').strip(),
                    assignee_comment=request.POST.get('assignee_comment', '').strip(),
                    document_package_link=request.POST.get('document_package_link', ''),
                )
                
                # Добавляем бракованные изделия
                product_names = request.POST.getlist('product_name[]')
                product_sizes = request.POST.getlist('product_size[]')
                product_openings = request.POST.getlist('product_opening[]')
                product_descriptions = request.POST.getlist('product_description[]')
                
                for i in range(len(product_names)):
                    if product_names[i].strip():  # Только если есть название
                        DefectiveProduct.objects.create(
                            complaint=complaint,
                            product_name=product_names[i],
                            size=product_sizes[i] if i < len(product_sizes) else '',
                            opening_type=product_openings[i] if i < len(product_openings) else '',
                            problem_description=product_descriptions[i] if i < len(product_descriptions) else '',
                            order=i
                        )
                
                # Добавляем вложения
                files = request.FILES.getlist('attachments')
                for file in files:
                    # Определяем тип файла по расширению
                    file_ext = file.name.lower().split('.')[-1]
                    if file_ext in ['jpg', 'jpeg', 'jfif', 'jpe', 'png', 'gif', 'webp', 'bmp', 'heic', 'heif', 'avif']:
                        attachment_type = 'photo'
                    elif file_ext in ['mp4', 'avi', 'mov', 'wmv', 'flv']:
                        attachment_type = 'video'
                    else:
                        attachment_type = 'document'
                    
                    ComplaintAttachment.objects.create(
                        complaint=complaint,
                        file=file,
                        attachment_type=attachment_type
                    )
                
                # Добавляем коммерческие предложения
                commercial_offers = request.FILES.getlist('commercial_offers')
                for co_file in commercial_offers:
                    ComplaintAttachment.objects.create(
                        complaint=complaint,
                        file=co_file,
                        attachment_type='commercial_offer',
                        description='Коммерческое предложение'
                    )
                
                # Если СМ выбрал тип рекламации сразу, применяем соответствующую логику
                if request.user.can_assign_complaint_installer and complaint_type:
                    if complaint_type == 'manager':
                        complaint.set_type_manager()
                        messages.success(request, f'Рекламация #{complaint.id} создана и отправлена менеджеру!')
                    elif complaint_type == 'installer':
                        complaint.installer_assigned_id = installer_id
                        complaint.save()
                        installer = complaint.installer_assigned
                        complaint.set_type_installer(installer=installer)
                        messages.success(request, f'Рекламация #{complaint.id} создана и отправлена монтажнику!')
                    elif complaint_type == 'factory':
                        complaint.set_type_factory()
                        # Отправляем email уведомление после создания всех связанных объектов
                        complaint.send_factory_email_notification()
                        messages.success(request, f'Рекламация #{complaint.id} создана и отправлена в ОР!')
                else:
                    messages.success(request, f'Рекламация #{complaint.id} успешно создана!')
                
                return redirect('projects:complaint_detail', pk=complaint.id)
                
        except PermissionDenied:
            raise
        except ValueError:
            pass  # Сообщение об ошибке уже выведено
        except Exception as e:
            messages.error(request, f'Ошибка при создании рекламации: {str(e)}')
    
    # GET запрос - показываем форму
    context = {
        'reasons': ComplaintReason.objects.filter(is_active=True),
        'production_sites': ProductionSite.objects.filter(is_active=True),
        'managers': User.objects.filter(role__in=['manager', 'group_leader'], is_active=True),
        'installers': User.objects.filter(role='installer', is_active=True),
        'recipients': User.objects.filter(
            role__in=['service_manager', 'complaint_department', 'leader'], is_active=True,
        ),
        'show_recipient': request.user.role not in ['manager', 'installer', 'service_manager'],
    }
    
    return render(request, 'projects/complaint_create.html', context)


@login_required(login_url='/api/v1/login/')
@role_required(['manager', 'service_manager', 'complaint_department', 'admin', 'leader'])
def shipping_registry(request):
    """Реестр на отгрузку"""
    
    # Получаем все записи из реестра
    shipping_entries = ShippingRegistry.objects.select_related(
        'manager', 'complaint'
    ).all()
    if request.user.role == 'group_leader':
        shipping_entries = shipping_entries.filter(manager__salon_id__in=request.user.managed_salon_ids())
    if request.user.role == 'multi_city_leader':
        from .api_views import city_leader_complaints_q
        shipping_entries = shipping_entries.filter(
            Q(complaint__isnull=True, manager__city_id__in=request.user.leadership_city_ids())
            | city_leader_complaints_q(request.user, 'complaint__')
        )
    
    # Фильтрация по городам
    if request.user.role == 'manager':
        user_city = getattr(request.user, 'city', None)
        if user_city:
            shipping_entries = shipping_entries.filter(manager__city=user_city)
        else:
            # Если у менеджера не задан город, показываем только его записи
            shipping_entries = shipping_entries.filter(manager=request.user)
    elif request.user.role == 'service_manager':
        user_city = getattr(request.user, 'city', None)
        if user_city:
            shipping_entries = shipping_entries.filter(manager__city=user_city)
        else:
            # Если у СМ не задан город, не показываем чужие города
            shipping_entries = shipping_entries.none()
    # admin/leader/service_manager/complaint_department - без дополнительной фильтрации
    
    # Фильтры
    order_type_filter = request.GET.get('order_type', '')
    delivery_status_filter = request.GET.get('delivery_status', '')
    manager_filter = request.GET.get('manager', '')
    search_query = request.GET.get('search', '')
    
    has_filters = bool(request.GET)
    if has_filters:
        exclude_delivered = request.GET.get('exclude_delivered', '0') == '1'
    else:
        exclude_delivered = True
    
    if order_type_filter:
        shipping_entries = shipping_entries.filter(order_type=order_type_filter)
    
    if delivery_status_filter:
        shipping_entries = shipping_entries.filter(delivery_status=delivery_status_filter)
    elif exclude_delivered:
        shipping_entries = shipping_entries.exclude(delivery_status='delivered')
    
    if manager_filter:
        shipping_entries = shipping_entries.filter(manager_id=manager_filter)
    
    if search_query:
        shipping_entries = shipping_entries.filter(
            Q(order_number__icontains=search_query) |
            Q(client_name__icontains=search_query) |
            Q(contact_person__icontains=search_query) |
            Q(address__icontains=search_query)
        )
    
    # Статистика
    stats = {
        'total': shipping_entries.count(),
        'pending': shipping_entries.filter(delivery_status='pending').count(),
        'in_transit': shipping_entries.filter(delivery_status='in_transit').count(),
        'delivered': shipping_entries.filter(delivery_status='delivered').count(),
        'complaints': shipping_entries.filter(order_type='complaint').count(),
    }
    
    # Списки для фильтров
    managers = User.objects.filter(role__in=['manager', 'group_leader']).order_by('first_name', 'last_name')
    if request.user.role == 'group_leader':
        managers = managers.filter(Q(salon_id__in=request.user.managed_salon_ids()) | Q(pk=request.user.pk))
    if request.user.role in ['manager', 'service_manager']:
        user_city = getattr(request.user, 'city', None)
        if user_city:
            managers = managers.filter(city=user_city)
        elif request.user.role == 'manager':
            managers = managers.filter(id=request.user.id)
        else:
            managers = managers.none()
    
    context = {
        'shipping_entries': shipping_entries,
        'managers': managers,
        'stats': stats,
        'current_order_type': order_type_filter,
        'current_delivery_status': delivery_status_filter,
        'current_manager': manager_filter,
        'search_query': search_query,
        'exclude_delivered': exclude_delivered,
    }
    
    return render(request, 'projects/shipping_registry.html', context)


@login_required(login_url='/api/v1/login/')
@role_required(['manager', 'service_manager', 'complaint_department', 'admin', 'leader'])
def shipping_detail(request, pk):
    """Детальная страница записи реестра на отгрузку"""
    
    entries = ShippingRegistry.objects.all()
    if request.user.role == 'multi_city_leader':
        from .api_views import city_leader_complaints_q
        entries = entries.filter(
            Q(complaint__isnull=True, manager__city_id__in=request.user.leadership_city_ids())
            | city_leader_complaints_q(request.user, 'complaint__')
        )
    entry = get_object_or_404(entries, pk=pk)
    if request.user.role == 'group_leader' and entry.manager.salon_id not in request.user.managed_salon_ids():
        raise PermissionDenied('Запись другого салона.')
    
    # Проверка прав по городу
    # Менеджер и СМ видят только по своему городу
    if request.user.role == 'manager':
        user_city = getattr(request.user, 'city', None)
        if user_city:
            if entry.manager.city != user_city:
                messages.error(request, 'У вас нет доступа к этой записи')
                return redirect('projects:shipping_registry')
        elif entry.manager != request.user:
            messages.error(request, 'У вас нет доступа к этой записи')
            return redirect('projects:shipping_registry')

    if request.user.role == 'service_manager':
        if not request.user.city:
            messages.error(request, 'У вас нет доступа к этой записи')
            return redirect('projects:shipping_registry')
        if entry.manager.city != request.user.city:
            messages.error(request, 'У вас нет доступа к этой записи')
            return redirect('projects:shipping_registry')
    
    if request.method == 'POST':
        # Обновление данных
        try:
            entry.doors_count = int(request.POST.get('doors_count', 1))
            entry.lift_type = request.POST.get('lift_type')
            entry.lift_method = request.POST.get('lift_method')
            entry.payment_status = request.POST.get('payment_status', '')
            entry.delivery_destination = request.POST.get('delivery_destination')
            entry.comments = request.POST.get('comments', '')
            entry.delivery_status = request.POST.get('delivery_status')
            
            # Оценка клиента
            rating = request.POST.get('client_rating')
            if rating:
                entry.client_rating = int(rating)
            
            entry.save()
            messages.success(request, 'Запись обновлена успешно')
            return redirect('projects:shipping_detail', pk=entry.id)
        except Exception as e:
            messages.error(request, f'Ошибка при обновлении: {str(e)}')
    
    context = {
        'entry': entry,
    }
    
    return render(request, 'projects/shipping_detail.html', context)


@login_required(login_url='/api/v1/login/')
@role_required(['service_manager', 'complaint_department', 'admin', 'leader'], allow_combined_service=True)
def complaint_process(request, pk):
    """Обработка рекламации СМ"""
    complaint = _complaint_for_view(request, pk)
    
    if request.method == 'POST':
        action = request.POST.get('action')
        if action in ('set_type_installer', 'change_installer') and not request.user.can_assign_complaint_installer:
            raise PermissionDenied('Назначать и менять монтажника может только сервис-менеджер.')
        
        if action == 'update_assignee_comment':
            new_comment = request.POST.get('assignee_comment', '').strip()
            complaint.assignee_comment = new_comment
            complaint.save(update_fields=['assignee_comment'])
            messages.success(request, 'Комментарий для исполнителя обновлён.')
            return redirect('projects:complaint_process', pk=complaint.id)

        if action == 'set_type_installer':
            installer_id = request.POST.get('installer')
            if installer_id:
                installer = get_object_or_404(User, id=installer_id, role='installer', is_active=True)
                try:
                    complaint.installer_work_paid, complaint.source_order = _legacy_installer_payment(request, complaint)
                except ValueError as exc:
                    messages.error(request, str(exc))
                    return redirect('projects:complaint_process', pk=complaint.id)
                complaint.set_type_installer(installer=installer)
                messages.success(request, f'Тип установлен: Монтажник. Назначен: {installer.get_full_name() or installer.username}')
            else:
                messages.error(request, 'Выберите монтажника')
                return redirect('projects:complaint_process', pk=complaint.id)
            
        elif action == 'set_type_manager':
            manager_id = request.POST.get('manager')
            if manager_id:
                manager = User.objects.get(id=manager_id)
                
                # Создаем комментарий если менеджер только что назначен
                if not complaint.manager:
                    ComplaintComment.objects.create(
                        complaint=complaint,
                        author=request.user,
                        text=f'Назначен менеджер заказа: {manager.get_full_name() or manager.username}'
                    )
                
                complaint.manager = manager
                complaint.save()
                
                try:
                    complaint.set_type_manager()
                    messages.success(request, f'Тип рекламации установлен: Менеджер. Назначен: {manager.get_full_name() or manager.username}')
                except ValueError as e:
                    messages.error(request, str(e))
                    return redirect('projects:complaint_process', pk=complaint.id)
            else:
                messages.error(request, 'Выберите менеджера')
                return redirect('projects:complaint_process', pk=complaint.id)
            
        elif action == 'set_type_factory':
            complaint.set_type_factory()
            # Отправляем email уведомление после установки типа
            complaint.send_factory_email_notification()
            messages.success(request, 'Тип рекламации установлен: Фабрика')
            
        elif action == 'approve':
            # СМ проверяет и одобряет выполненную монтажником работу
            complaint.approve_by_sm()
            
            # Создаем комментарий о проверке
            ComplaintComment.objects.create(
                complaint=complaint,
                author=request.user,
                text=f'Рекламация проверена и одобрена сервис-менеджером {request.user.get_full_name() or request.user.username}'
            )
            
            # Уведомляем монтажника об одобрении
            if complaint.installer_assigned:
                complaint._create_notification(
                    recipient=complaint.installer_assigned,
                    notification_type='push',
                    title='Работа одобрена',
                    message=f'Ваша работа по рекламации #{complaint.id} одобрена СМ'
                )
            
            messages.success(request, 'Рекламация проверена и отмечена как выполненная! Клиенту отправлено SMS для оценки работы.')
        
        elif action == 'close':
            # СМ может завершить рекламацию напрямую
            complaint.status = 'closed'
            complaint.completion_date = timezone.now()
            complaint.save()
            
            closure_reason = request.POST.get('closure_reason', '').strip()
            
            # Создаем комментарий о завершении
            if closure_reason:
                comment_text = f'Рекламация завершена сервис-менеджером. Причина: {closure_reason}'
            else:
                comment_text = 'Рекламация завершена сервис-менеджером без указанной причины'
            
            ComplaintComment.objects.create(
                complaint=complaint,
                author=request.user,
                text=comment_text
            )
            
            # Уведомляем участников
            if complaint.initiator != request.user:
                complaint._create_notification(
                    recipient=complaint.initiator,
                    notification_type='push',
                    title='Рекламация завершена',
                    message=f'Рекламация #{complaint.id} завершена сервис-менеджером'
                )
            
            if complaint.manager != request.user:
                complaint._create_notification(
                    recipient=complaint.manager,
                    notification_type='push',
                    title='Рекламация завершена',
                    message=f'Рекламация #{complaint.id} завершена сервис-менеджером'
                )
            
            if closure_reason:
                messages.success(request, 'Рекламация успешно завершена. Причина сохранена в комментарии.')
            else:
                messages.warning(request, 'Рекламация завершена, но причина не указана. Комментарий сохранен без причины.')
        
        elif action == 'change_installer':
            # СМ может заменить монтажника
            new_installer_id = request.POST.get('new_installer')
            if new_installer_id:
                old_installer = complaint.installer_assigned
                new_installer = get_object_or_404(User, id=new_installer_id, role='installer', is_active=True)
                
                try:
                    complaint.installer_work_paid, complaint.source_order = _legacy_installer_payment(request, complaint)
                except ValueError as exc:
                    messages.error(request, str(exc))
                    return redirect('projects:complaint_process', pk=complaint.id)
                complaint.installer_assigned = new_installer
                complaint.save()
                
                # Создаем комментарий об изменении
                if old_installer:
                    change_text = f'Монтажник изменен: {old_installer.get_full_name() or old_installer.username} → {new_installer.get_full_name() or new_installer.username}'
                else:
                    change_text = f'Назначен монтажник: {new_installer.get_full_name() or new_installer.username}'
                
                ComplaintComment.objects.create(
                    complaint=complaint,
                    author=request.user,
                    text=change_text
                )
                
                # Уведомляем старого монтажника
                if old_installer and old_installer != new_installer:
                    complaint._create_notification(
                        recipient=old_installer,
                        notification_type='push',
                        title='Вы сняты с рекламации',
                        message=f'Рекламация #{complaint.id} назначена другому монтажнику'
                    )
                    complaint._create_notification(
                        recipient=old_installer,
                        notification_type='sms',
                        title='Вы сняты с рекламации',
                        message=f'Рекламация #{complaint.id} ({complaint.order_number}) назначена другому монтажнику'
                    )
                
                # Уведомляем нового монтажника
                complaint._create_notification(
                    recipient=new_installer,
                    notification_type='push',
                    title='Вам назначена рекламация',
                    message=f'Рекламация #{complaint.id} назначена вам. Клиент: {complaint.client_name}'
                )
                complaint._create_notification(
                    recipient=new_installer,
                    notification_type='sms',
                    title='Назначена рекламация',
                    message=f'Рекламация #{complaint.id} ({complaint.order_number}). Клиент: {complaint.client_name}, тел: {complaint.contact_phone}'
                )
                
                messages.success(request, f'Монтажник успешно изменен на {new_installer.get_full_name() or new_installer.username}')
            else:
                messages.error(request, 'Выберите нового монтажника')
        
        return redirect('projects:complaint_detail', pk=complaint.id)
    
    # Получаем монтажников и менеджеров для планирования
    installers = User.objects.filter(role='installer', is_active=True).order_by('first_name', 'last_name')
    managers = User.objects.filter(role__in=['manager', 'group_leader'], is_active=True).order_by('first_name', 'last_name')
    
    context = {
        'complaint': complaint,
        'installers': installers,
        'managers': managers,
    }
    
    return render(request, 'projects/complaint_process.html', context)


@login_required(login_url='/api/v1/login/')
@role_required(['installer', 'admin', 'leader'])
def installer_planning(request):
    """Страница задач монтажника"""
    
    # Получаем рекламации, назначенные ЭТОМУ монтажнику
    # Включаем и тип "installer" и тип "manager" (где СМ запланировал монтаж)
    complaints = Complaint.objects.filter(
        Q(installer_assigned=request.user) | Q(initiator=request.user)
    ).select_related(
        'initiator', 'recipient', 'manager', 'production_site', 'reason'
    ).order_by('-created_at')
    
    # Admin и Leader видят все рекламации с назначенным монтажником
    if request.user.role in ['admin', 'leader', 'multi_city_leader']:
        complaints = Complaint.objects.filter(
            installer_assigned__isnull=False
        ).select_related(
            'initiator', 'recipient', 'manager', 'production_site', 'reason', 'installer_assigned'
        ).order_by('-created_at')
    
    if request.user.role == 'multi_city_leader':
        from .api_views import city_leader_complaints_q
        complaints = complaints.filter(city_leader_complaints_q(request.user))

    # Исключаем закрытые и выполненные рекламации по умолчанию
    exclude_closed_param = request.GET.get('exclude_closed')
    if exclude_closed_param is None:
        exclude_closed = True
    else:
        exclude_closed = exclude_closed_param not in ['0', 'false', 'False']
    
    # Фильтрация по статусу
    filter_type = request.GET.get('filter')
    if filter_type == 'needs_planning':
        complaints = complaints.filter(status__in=['waiting_installer_date', 'needs_planning', 'installer_not_planned', 'installer_overdue'])
    elif filter_type == 'planned':
        complaints = complaints.filter(status__in=['installation_planned', 'both_planned'])
    elif filter_type == 'completed':
        complaints = complaints.filter(status__in=['under_sm_review', 'completed'])
    elif filter_type == 'closed':
        complaints = complaints.filter(status=ComplaintStatus.CLOSED)
    else:
        # По умолчанию исключаем закрытые и выполненные рекламации, если чекбокс включен
        if exclude_closed:
            complaints = complaints.exclude(status__in=['closed', 'completed'])
    
    # Обработка POST-запроса (назначение даты или перенос)
    if request.method == 'POST':
        action = request.POST.get('action', 'plan')
        complaint_id = request.POST.get('complaint_id')
        installation_date = request.POST.get('installation_date')
        
        if complaint_id and installation_date:
            try:
                from datetime import datetime
                complaint = Complaint.objects.get(id=complaint_id, installer_assigned=request.user)
                new_installation_date = datetime.fromisoformat(installation_date)
                
                if action == 'reschedule' and complaint.planned_installation_date:
                    # Перенос даты монтажа
                    old_date = complaint.planned_installation_date
                    with transaction.atomic():
                        complaint.check_installer_calendar(request.user, new_installation_date)
                        complaint.installation_dates_only = False
                        complaint.planned_installation_date = new_installation_date
                        complaint.planned_installation_end = None
                        complaint.save()
                    
                    # Создаем комментарий о переносе
                    ComplaintComment.objects.create(
                        complaint=complaint,
                        author=request.user,
                        text=f'Дата монтажа перенесена: {old_date.strftime("%d.%m.%Y %H:%M")} → {new_installation_date.strftime("%d.%m.%Y %H:%M")}'
                    )
                    
                    # Уведомляем СМ
                    complaint._create_notification(
                        recipient=complaint.recipient,
                        notification_type='push',
                        title='Монтаж перенесен',
                        message=f'Монтажник перенес дату монтажа по рекламации #{complaint.id} на {new_installation_date.strftime("%d.%m.%Y %H:%M")}'
                    )
                    
                    # Уведомляем менеджера
                    complaint._create_notification(
                        recipient=complaint.manager,
                        notification_type='push',
                        title='Монтаж перенесен',
                        message=f'Дата монтажа по рекламации #{complaint.id} перенесена на {new_installation_date.strftime("%d.%m.%Y %H:%M")}'
                    )
                    
                    messages.success(request, f'Дата монтажа успешно перенесена на {new_installation_date.strftime("%d.%m.%Y %H:%M")}')
                else:
                    # Первичное планирование
                    complaint.plan_installation(request.user, new_installation_date)
                messages.success(request, 'Монтаж запланирован успешно')
                    
            except Complaint.DoesNotExist:
                messages.error(request, 'Рекламация не найдена или не назначена вам')
            except Exception as e:
                messages.error(request, f'Ошибка при планировании: {str(e)}')
        else:
            messages.error(request, 'Заполните все поля')
        
        return redirect('projects:installer_planning')
    
    # Статистика - используем тот же фильтр, что и для основного списка
    if request.user.role == 'installer':
        # Для монтажника считаем все его задачи (и назначенные, и созданные им)
        stats_base_filter = Q(installer_assigned=request.user) | Q(initiator=request.user)
    elif request.user.role == 'multi_city_leader':
        stats_base_filter = Q(installer_assigned__isnull=False) & city_leader_complaints_q(request.user)
    elif request.user.role in ['admin', 'leader']:
        # Для админа и руководителя - все рекламации с назначенным монтажником
        stats_base_filter = Q(installer_assigned__isnull=False)
    else:
        stats_base_filter = Q()
    
    stats = {
        'total': Complaint.objects.filter(stats_base_filter).count(),
        'needs_planning': Complaint.objects.filter(stats_base_filter, status__in=['waiting_installer_date', 'needs_planning', 'installer_not_planned', 'installer_overdue']).count(),
        'planned': Complaint.objects.filter(stats_base_filter, status__in=['installation_planned', 'both_planned']).count(),
        'completed': Complaint.objects.filter(stats_base_filter, status__in=['under_sm_review', 'completed']).count(),
        'closed': Complaint.objects.filter(stats_base_filter, status=ComplaintStatus.CLOSED).count(),
    }
    
    context = {
        'complaints': complaints,
        'stats': stats,
        'exclude_closed': exclude_closed,
    }
    
    return render(request, 'projects/installer_tasks.html', context)


@login_required(login_url='/api/v1/login/')
@complaint_access_required(check_installer=True)
def installer_complete(request, pk):
    """Монтажник отмечает работу выполненной"""
    complaint = get_object_or_404(Complaint, pk=pk)
    if complaint.installer_work_paid:
        from django.conf import settings
        base = getattr(settings, 'FRONTEND_URL', '').rstrip('/')
        return redirect(f'{base}/complaints/{complaint.pk}')

    if request.method == 'POST':
        if error := complaint.completion_error():
            messages.error(request, error)
            return redirect('projects:complaint_detail', pk=complaint.id)
        complaint.mark_completed()
        messages.success(request, 'Работа отмечена как выполненная')
        return redirect('projects:complaint_detail', pk=complaint.id)
    
    context = {
        'complaint': complaint,
    }
    
    return render(request, 'projects/installer_complete.html', context)


@login_required(login_url='/api/v1/login/')
@role_required(['manager', 'admin', 'leader'])
def manager_production(request):
    """Управление производством менеджером"""
    
    # Получаем рекламации менеджера
    complaints = Complaint.objects.filter(
        status__in=['in_progress', 'in_production', 'on_warehouse', 'shipping_planned']
    ).select_related(
        'initiator', 'recipient', 'production_site', 'reason'
    )
    if request.user.role == 'group_leader':
        from .api_views import group_leader_complaints_q
        complaints = complaints.filter(group_leader_complaints_q(request.user))
    if request.user.role == 'multi_city_leader':
        from .api_views import city_leader_complaints_q
        complaints = complaints.filter(city_leader_complaints_q(request.user))
    
    # Фильтруем по менеджеру
    # Админ, лидер и менеджер видят все
    if request.user.role in ['admin', 'leader', 'manager']:
        pass  # Без фильтрации
    
    complaints = complaints.order_by('-created_at')
    
    if request.method == 'POST':
        action = request.POST.get('action')
        complaint_id = request.POST.get('complaint_id')
        
        try:
            complaint = complaints.get(id=complaint_id)
            
            if action == 'start_production':
                deadline = request.POST.get('production_deadline')
                if deadline:
                    from datetime import datetime
                    deadline = datetime.fromisoformat(deadline)
                    complaint.start_production(deadline)
                    messages.success(request, 'Производство запущено')
                else:
                    messages.error(request, 'Укажите срок готовности')
                    
            elif action == 'mark_on_warehouse':
                complaint.mark_on_warehouse()
                messages.success(request, 'Товар отмечен как готовый на складе')
                
            elif action == 'plan_shipping':
                shipping_date = request.POST.get('shipping_date')
                if shipping_date:
                    from datetime import datetime
                    shipping_date = datetime.fromisoformat(shipping_date)
                    complaint.plan_shipping(shipping_date)
                    messages.success(request, 'Отгрузка запланирована')
                else:
                    messages.error(request, 'Укажите дату отгрузки')
                    
        except Exception as e:
            messages.error(request, f'Ошибка: {str(e)}')
        
        return redirect('projects:manager_production')
    
    context = {
        'complaints': complaints,
    }
    
    return render(request, 'projects/manager_production.html', context)


@login_required(login_url='/api/v1/login/')
@role_required(['complaint_department', 'admin', 'leader'])
def or_factory_complaints(request):
    """Работа ОР с фабричными рекламациями"""
    
    # Получаем фабричные рекламации  
    complaints = Complaint.objects.filter(
        complaint_type='factory',
        status__in=[
            'sent',  # Отправлена
            'factory_response_overdue',  # Ответ фабрики просрочен
            'factory_approved',  # Ответ получен (ожидает СМ)
            'sm_response_overdue',  # СМ просрочил ответ
            'factory_dispute',  # Спор с фабрикой
            'in_production',  # В производстве после одобрения
            'on_warehouse',  # Товар готов
        ]
    ).select_related(
        'initiator', 'recipient', 'manager', 'production_site', 'reason'
    ).order_by('-created_at')
    
    if request.user.role == 'multi_city_leader':
        from .api_views import city_leader_complaints_q
        complaints = complaints.filter(city_leader_complaints_q(request.user))

    if request.method == 'POST':
        action = request.POST.get('action')
        complaint_id = request.POST.get('complaint_id')
        
        try:
            complaint = _complaint_for_view(request, complaint_id)
            
            if action == 'factory_approve':
                # ОР одобряет рекламацию - запуск в производство
                sm_name = complaint.recipient.get_full_name() or complaint.recipient.username
                approve_comment = request.POST.get('approve_comment', '').strip()
                complaint.factory_approve(approve_comment if approve_comment else None)
                messages.success(
                    request,
                    f'Ответ фабрики сохранён. Статус рекламации обновлён на «Ответ получен», уведомление отправлено СМ ({sm_name}) для согласования с клиентом.'
                )
                
            elif action == 'factory_reject':
                # ОР отказывает в рекламации
                reject_reason = request.POST.get('reject_reason', '').strip()
                if reject_reason:
                    complaint.factory_reject(reject_reason)
                    messages.success(request, 'Рекламация отклонена. СМ получил уведомление.')
                else:
                    messages.error(request, 'Укажите причину отказа')
                    return redirect('projects:or_factory_complaints')
                
            elif action == 'mark_warehouse':
                # ОР отмечает товар на складе
                sm_name = complaint.recipient.get_full_name() or complaint.recipient.username
                manager_name = complaint.manager.get_full_name() or complaint.manager.username if complaint.manager else "не назначен"
                complaint.mark_on_warehouse()
                messages.success(request, f'Товар отмечен как готовый на складе. Уведомления отправлены: СМ ({sm_name}), Менеджер ({manager_name}).')
                    
        except Exception as e:
            messages.error(request, f'Ошибка: {str(e)}')
        
        return redirect('projects:or_factory_complaints')
    
    # Статистика
    stats = {
        'total': complaints.count(),
        'sent': complaints.filter(status__in=['sent', 'factory_response_overdue']).count(),  # Ожидает ответа (включая просроченные)
        'overdue': complaints.filter(status='factory_response_overdue').count(),  # Просрочена
        'dispute': complaints.filter(status='factory_dispute').count(),  # Споры
        'in_production': complaints.filter(status='in_production').count(),  # В производстве
        'on_warehouse': complaints.filter(status='on_warehouse').count(),  # На складе
    }
    
    context = {
        'complaints': complaints,
        'stats': stats,
    }
    
    return render(request, 'projects/or_factory_complaints.html', context)


@login_required(login_url='/api/v1/login/')
def complaint_history(request, pk):
    """История событий по рекламации"""
    complaint = _complaint_for_view(request, pk)
    
    # Проверка прав доступа
    # Менеджер, СМ, Админ, Лидер и ОР видят историю всех рекламаций
    if request.user.role not in ['manager', 'service_manager', 'admin', 'leader', 'multi_city_leader', 'complaint_department']:
        messages.error(request, 'У вас нет доступа к истории рекламаций')
        return redirect('projects:complaint_detail', pk=complaint.id)
    
    from .history import complaint_history_events
    history_events = complaint_history_events(complaint)

    context = {
        'complaint': complaint,
        'history_events': history_events,
        'total_events': len(history_events),
    }
    
    return render(request, 'projects/complaint_history.html', context)


@login_required(login_url='/api/v1/login/')
@role_required(['service_manager', 'manager', 'admin', 'leader'])
def update_client_contact(request, pk):
    """Обновление контактной информации клиента"""
    complaint = _complaint_for_view(request, pk)
    
    # Проверка прав доступа
    # Менеджер — только в рамках своего города, СМ — в своём городе, Админ и Лидер — без ограничений
    if request.user.role == 'service_manager':
        if request.user.city and complaint.manager and complaint.manager.city != request.user.city:
            messages.error(request, 'У вас нет прав для редактирования этой рекламации')
            return redirect('projects:complaint_detail', pk=complaint.id)
    if request.user.role == 'manager' and not request.user.combines_service_roles:
        from .api_views import _manager_has_complaint_access
        if not _manager_has_complaint_access(request.user, complaint):
            messages.error(request, 'У вас нет прав для редактирования этой рекламации')
            return redirect('projects:complaint_detail', pk=complaint.id)
    
    if request.method == 'POST':
        # Получаем новые данные
        new_contact_person = request.POST.get('contact_person', '').strip()
        new_contact_phone = request.POST.get('contact_phone', '').strip()
        new_address = request.POST.get('address', '').strip()
        
        # Валидация
        if not new_contact_person or not new_contact_phone:
            messages.error(request, 'Укажите контактное лицо и телефон')
            return redirect('projects:complaint_detail', pk=complaint.id)
        
        # Сохраняем старые данные для истории
        old_contact_person = complaint.contact_person
        old_contact_phone = complaint.contact_phone
        old_address = complaint.address
        
        # Обновляем данные
        complaint.contact_person = new_contact_person
        complaint.contact_phone = new_contact_phone
        if new_address:
            complaint.address = new_address
        complaint.save()
        
        # Создаем комментарий об изменении
        change_message = f"Изменены контактные данные клиента:\n"
        if old_contact_person != new_contact_person:
            change_message += f"Контактное лицо: {old_contact_person} → {new_contact_person}\n"
        if old_contact_phone != new_contact_phone:
            change_message += f"Телефон: {old_contact_phone} → {new_contact_phone}\n"
        if new_address and old_address != new_address:
            change_message += f"Адрес: {old_address} → {new_address}"
        
        ComplaintComment.objects.create(
            complaint=complaint,
            author=request.user,
            text=change_message
        )
        
        # Уведомляем всех участников об изменении
        # Уведомление инициатору (если не он сам менял)
        if complaint.initiator != request.user:
            complaint._create_notification(
                recipient=complaint.initiator,
                notification_type='push',
                title='Изменены контактные данные клиента',
                message=f'По рекламации #{complaint.id} изменены контактные данные клиента. Новое контактное лицо: {new_contact_person}'
            )
        
        # Уведомление получателю (если не он сам менял)
        if complaint.recipient != request.user:
            complaint._create_notification(
                recipient=complaint.recipient,
                notification_type='push',
                title='Изменены контактные данные клиента',
                message=f'По рекламации #{complaint.id} изменены контактные данные клиента. Новое контактное лицо: {new_contact_person}'
            )
        
        # Уведомление менеджеру (если не он сам менял и менеджер назначен)
        if complaint.manager and complaint.manager != request.user:
            complaint._create_notification(
                recipient=complaint.manager,
                notification_type='push',
                title='Изменены контактные данные клиента',
                message=f'По рекламации #{complaint.id} изменены контактные данные клиента. Новое контактное лицо: {new_contact_person}'
            )
        
        # Уведомление монтажнику (если назначен и не он сам менял)
        if complaint.installer_assigned and complaint.installer_assigned != request.user:
            complaint._create_notification(
                recipient=complaint.installer_assigned,
                notification_type='sms',
                title='Изменены контактные данные клиента',
                message=f'По рекламации #{complaint.id} изменены контактные данные. Новый контакт: {new_contact_person}, тел: {new_contact_phone}'
            )
        
        messages.success(request, 'Контактные данные клиента успешно обновлены. Уведомления отправлены всем участникам.')
        return redirect('projects:complaint_detail', pk=complaint.id)
    
    # GET запрос - показываем форму (можно добавить отдельный шаблон)
    return redirect('projects:complaint_detail', pk=complaint.id)


@login_required(login_url='/api/v1/login/')
@role_required(['service_manager', 'admin', 'leader'], allow_combined_service=True)
def sm_agree_client(request, pk):
    """СМ согласовывает решение фабрики с клиентом"""
    complaint = _complaint_for_view(request, pk)
    
    # Проверка, что рекламация в правильном статусе
    if complaint.status not in ['factory_approved', 'sm_response_overdue']:
        messages.error(request, 'Рекламация не находится на этапе согласования с клиентом')
        return redirect('projects:complaint_detail', pk=complaint.id)
    
    if request.method == 'POST':
        production_deadline = request.POST.get('production_deadline')
        
        if production_deadline:
            from datetime import datetime
            deadline = datetime.fromisoformat(production_deadline)
            
            # Вызываем метод согласования
            complaint.sm_agree_with_client(deadline)
            
            # Создаем комментарий
            ComplaintComment.objects.create(
                complaint=complaint,
                author=request.user,
                text=f'СМ назначил дату готовности. Срок: {deadline.strftime("%d.%m.%Y")}. Клиенту отправлено SMS.'
            )
            
            messages.success(request, f'Дата назначена! Срок готовности: {deadline.strftime("%d.%m.%Y")}. Клиенту отправлено SMS, ОР получил уведомление.')
        else:
            messages.error(request, 'Укажите дату готовности заказа')
    
    return redirect('projects:complaint_detail', pk=complaint.id)


@login_required(login_url='/api/v1/login/')
@role_required(['service_manager', 'admin', 'leader'], allow_combined_service=True)
def sm_dispute_decision(request, pk):
    """СМ оспаривает решение фабрики"""
    complaint = _complaint_for_view(request, pk)
    
    # Проверка, что рекламация в правильном статусе
    if complaint.status not in ['factory_approved', 'sm_response_overdue', 'factory_rejected']:
        messages.error(request, 'Рекламация не находится на этапе ответов фабрике')
        return redirect('projects:complaint_detail', pk=complaint.id)
    
    if request.method == 'POST':
        dispute_arguments = request.POST.get('dispute_arguments', '').strip()
        
        if dispute_arguments:
            # Вызываем метод оспаривания
            complaint.sm_dispute_factory_decision(dispute_arguments)
            
            # Сохраняем дополнительные документы, если есть
            files = request.FILES.getlist('dispute_attachments')
            for file in files:
                # Определяем тип файла
                file_ext = file.name.lower().split('.')[-1]
                if file_ext in ['jpg', 'jpeg', 'jfif', 'jpe', 'png', 'gif', 'webp', 'bmp', 'heic', 'heif', 'avif']:
                    attachment_type = 'photo'
                elif file_ext in ['mp4', 'avi', 'mov', 'wmv', 'flv']:
                    attachment_type = 'video'
                else:
                    attachment_type = 'document'
                
                ComplaintAttachment.objects.create(
                    complaint=complaint,
                    file=file,
                    attachment_type=attachment_type,
                    description='Документ для спора с фабрикой'
                )
            
            # Создаем комментарий
            ComplaintComment.objects.create(
                complaint=complaint,
                author=request.user,
                text=f'СМ оспорил решение фабрики. Аргументы: {dispute_arguments}'
            )
            
            messages.success(request, 'Рекламация отправлена фабрике на повторное рассмотрение.')
        else:
            messages.error(request, 'Укажите аргументы спора')
    
    return redirect('projects:complaint_detail', pk=complaint.id)


