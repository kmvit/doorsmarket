from rest_framework import viewsets, status, permissions, serializers
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.filters import SearchFilter, OrderingFilter

from marketingdoors.search import NumberAwareSearchFilter
from django_filters.rest_framework import DjangoFilterBackend
from django.db.models import Q, Count
from django.utils import timezone
from django.db import transaction
from django.urls import reverse
from datetime import date, datetime
from .access import salon_complaints_q

from .models import (
    Complaint,
    INSTALLATION_STAGE_STATUSES, OVERDUE_COMPLAINT_STATUSES,
    DefectiveProduct,
    ComplaintAttachment,
    ComplaintComment,
    ShippingRegistry,
    ReturnRegistry,
    Notification,
    ProductionSite,
    ComplaintReason,
    ComplaintStatus,
    ComplaintType,
)
from .serializers import (
    ComplaintListSerializer,
    ComplaintDetailSerializer,
    ComplaintCreateSerializer,
    validate_installer_payment,
    DefectiveProductSerializer,
    ComplaintAttachmentSerializer,
    ComplaintCommentSerializer,
    ShippingRegistrySerializer,
    ReturnRegistrySerializer,
    NotificationSerializer,
    ProductionSiteSerializer,
    ComplaintReasonSerializer,
)
from users.models import User
from users.push_utils import send_email_notification


def _manager_has_complaint_access(user, complaint):
    """
    Менеджер имеет доступ к рекламации, если он назначен на неё
    или если он из того же города, что и назначенный менеджер (или инициатор, если менеджер не назначен).
    """
    if user.role == 'multi_city_leader':
        return Complaint.objects.filter(pk=complaint.pk).filter(city_leader_complaints_q(user)).exists()
    if user.role == 'group_leader':
        return Complaint.objects.filter(pk=complaint.pk).filter(group_leader_complaints_q(user)).exists()
    if not user.has_manager_permissions:
        return False
    if complaint.manager == user:
        return True
    user_city = getattr(user, 'city', None)
    if not user_city:
        return False
    # Менеджер из того же города, что и назначенный менеджер
    mgr_city_id = getattr(complaint.manager, 'city_id', None) if complaint.manager else None
    if complaint.manager and mgr_city_id == user_city.id:
        return True
    # Менеджер не назначен — используем город инициатора
    initiator_city_id = getattr(complaint.initiator, 'city_id', None) if complaint.initiator else None
    if not complaint.manager and complaint.initiator and initiator_city_id == user_city.id:
        return True
    return False


def city_leader_complaints_q(user, prefix='', *, city_id=None):
    cities = user.leadership_city_ids()
    if city_id is not None:
        cities = [city for city in cities if str(city) == str(city_id)]
    return (
        Q(**{f'{prefix}source_order__salon__city_id__in': cities})
        | Q(**{f'{prefix}source_order__isnull': True, f'{prefix}initiator__city_id__in': cities})
        | Q(**{f'{prefix}source_order__isnull': True, f'{prefix}initiator__city__isnull': True,
               f'{prefix}manager__city_id__in': cities})
    )


def group_leader_complaints_q(user):
    """
    Рекламации салонов руководителя группы. У рекламации своего салона нет —
    берём салон менеджера заказа (он у рекламации обязателен). Свои (созданные
    им или адресованные ему) видит всегда.
    """
    return (
        Q(source_order__salon_id__in=user.managed_salon_ids())
        | Q(source_order__isnull=True, manager__salon_id__in=user.managed_salon_ids())
        | Q(initiator=user)
        | Q(recipient=user)
    )


class IsAuthenticated(permissions.IsAuthenticated):
    """Базовый класс для аутентифицированных пользователей"""
    pass


# Завершённые статусы: по умолчанию скрыты в списке рекламаций
CLOSED_STATUSES = ['closed', 'completed', 'resolved']


def _requested(request, field):
    """Значения, явно запрошенные фильтром: ?field=x и/или ?field__in=x,y."""
    params = request.query_params
    values = set(params.getlist(field))
    for chunk in params.getlist(f'{field}__in'):
        values.update(v for v in chunk.split(',') if v)
    return values


class ComplaintsAccess(IsAuthenticated):
    """Рекламации, отгрузка, возвраты — не для СМ «только замеры»."""
    message = 'У вас доступ только к замерам.'

    def has_permission(self, request, view):
        creation_allowed = getattr(view, 'allow_measurement_only_creation', False) and view.action == 'create'
        return super().has_permission(request, view) and (creation_allowed or not request.user.measurements_only)


def _parse_installation_window(request):
    """
    Интервал монтажа из запроса: installation_date — начало, installation_end —
    конец (необязателен для старых клиентов). Возвращает (начало, конец, ошибка).
    """
    def parse(value):
        dt = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return dt if timezone.is_aware(dt) else timezone.make_aware(dt)

    raw_start = request.data.get('installation_date')
    raw_end = request.data.get('installation_end')
    try:
        start = parse(raw_start) if raw_start else None
        end = parse(raw_end) if raw_end else None
    except (ValueError, AttributeError):
        return None, None, 'Неверный формат даты'
    if start and end:
        if timezone.localtime(end).date() != timezone.localtime(start).date():
            return None, None, 'Интервал монтажа должен быть в пределах одного дня'
        if end <= start:
            return None, None, 'Время «до» должно быть позже времени «с»'
    return start, end, None


def scope_complaints_for_user(queryset, user):
    """
    Видимость рекламаций по роли. Общая для раздела рекламаций и списка
    монтажей (рекламационные монтажи), чтобы правила не разошлись.
    """
    if user.role == 'multi_city_leader':
        return queryset.filter(city_leader_complaints_q(user))
    # Администратор видит все рекламации. Django superuser (is_staff) тоже получает полный доступ
    if user.role == 'admin' or getattr(user, 'is_staff', False) or getattr(user, 'is_superuser', False):
        pass  # Без фильтрации — видит все
    elif user.role == 'installer':
        # Монтажник видит только назначенные ему или созданные им
        queryset = queryset.filter(
            Q(initiator=user) | Q(installer_assigned=user) | Q(additional_visits__installer=user)
        ).distinct()
    elif user.role == 'complaint_department':
        # ОР видит только фабричные рекламации
        queryset = queryset.filter(complaint_type='factory')
    elif user.role == 'leader':
        # Руководитель видит все по своему городу
        if user.city:
            queryset = queryset.filter(initiator__city=user.city)
    elif user.role == 'group_leader':
        # Руководитель группы — только рекламации своих салонов
        queryset = queryset.filter(group_leader_complaints_q(user))
    elif user.role == 'service_manager':
        # Сервис-менеджер видит рекламации из своего города или созданные им
        user_city = getattr(user, 'city', None)
        if user_city:
            city_filter = Q(initiator__city=user_city)
            personal_filter = Q(initiator=user)
            queryset = queryset.filter(city_filter | personal_filter)
        else:
            # Если нет города, видит только созданные им
            queryset = queryset.filter(initiator=user)
    elif user.role == 'manager':
        if user.combines_service_roles:
            return queryset.filter(salon_complaints_q(user))
        # Менеджер видит рекламации из своего города
        if user.city:
            queryset = queryset.filter(initiator__city=user.city)
    return queryset


class ComplaintViewSet(viewsets.ModelViewSet):
    """
    ViewSet для работы с рекламациями
    
    list: Список рекламаций с фильтрацией по ролям
    retrieve: Детальная информация о рекламации
    create: Создание новой рекламации
    update: Обновление рекламации
    partial_update: Частичное обновление рекламации
    """
    permission_classes = [ComplaintsAccess]
    allow_measurement_only_creation = True
    filter_backends = [DjangoFilterBackend, NumberAwareSearchFilter, OrderingFilter]
    # id — номер рекламации, как он показан в списке («#189»); решётку срезает фильтр
    search_fields = ['id', 'order_number', 'client_name', 'address', 'contact_person', 'contact_phone']
    ordering_fields = ['created_at', 'updated_at', 'status', 'order_number']
    ordering = ['-created_at']
    # status__in=a,b — фильтр по нескольким статусам сразу
    filterset_fields = {
        'status': ['exact', 'in'], 'complaint_type': ['exact'],
        'production_site': ['exact'], 'reason': ['exact'],
    }
    
    def get_queryset(self):
        """Фильтрация рекламаций по ролям пользователя"""
        user = self.request.user
        queryset = Complaint.objects.select_related(
            'initiator',
            'recipient',
            'manager',
            'production_site',
            'reason',
            'installer_assigned'
        ).prefetch_related(
            'defective_products',
            'attachments',
            'comments__author', 'additional_visits__installer'
        )
        
        queryset = scope_complaints_for_user(queryset, user)

        if user.role == 'installer' and self.request.method not in permissions.SAFE_METHODS:
            queryset = queryset.filter(Q(initiator=user) | Q(installer_assigned=user))

        # Дополнительные фильтры из query params
        my_complaints = self.request.query_params.get('my_complaints')
        my_orders = self.request.query_params.get('my_orders')
        my_tasks = self.request.query_params.get('my_tasks')
        needs_planning = self.request.query_params.get('needs_planning')
        exclude_closed = self.request.query_params.get('exclude_closed', '1')
        city_id = self.request.query_params.get('city')
        
        if my_complaints:
            queryset = queryset.filter(initiator=user)
        
        if my_orders:
            if user.role == 'manager':
                queryset = queryset.filter(Q(manager=user) | Q(recipient=user))
            elif user.role == 'service_manager':
                queryset = queryset.filter(recipient=user)
            elif user.role == 'installer':
                # Для монтажника my_orders не нужен, так как базовый фильтр уже правильный
                # (Q(initiator=user) | Q(installer_assigned=user))
                # Не перезаписываем базовый фильтр
                pass
        
        # Обработка my_tasks (как в Django views)
        if my_tasks:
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
            
            role_task_filters = {
                'installer': {
                    'in_work': (Q(installer_assigned=user) | Q(additional_visits__installer=user) | Q(initiator=user)) & Q(status__in=active_statuses),
                    'needs_planning': Q(installer_assigned=user, status__in=[
                        'waiting_installer_date', 'needs_planning', 'installer_not_planned', 'installer_overdue'
                    ]),
                    'planned': (Q(installer_assigned=user) | Q(additional_visits__installer=user)) &
                               Q(status__in=['installation_planned', 'both_planned']),
                    'completed': Q(installer_assigned=user, status__in=[
                        'under_sm_review', 'completed'
                    ]),
                },
                'manager': {
                    'in_work': (Q(manager=user) | Q(initiator=user) | Q(recipient=user)) & Q(status__in=active_statuses),
                    'new': Q(status='new'),
                    'in_progress': Q(manager=user, status='in_progress'),
                    'on_warehouse': Q(manager=user, status='on_warehouse'),
                    # Только свои рекламации, как остальные папки менеджера (раньше — весь город)
                    'shipping_overdue': Q(manager=user, status='shipping_overdue'),
                    'return_required': Q(manager=user, return_required=True, return_planned_date__isnull=True),
                },
                'service_manager': {
                    'in_work': Q(status__in=active_statuses),
                    'new': Q(status='new'),
                    'review': Q(status__in=['under_sm_review', 'factory_approved', 'factory_rejected']),
                    'overdue': sm_overdue_filter,
                    'plan_installation': Q(status='shipping_planned'),
                },
                'complaint_department': {
                    'in_work': Q(complaint_type='factory', status__in=active_statuses),
                    'pending': Q(complaint_type='factory', status='sent'),
                    'overdue': Q(complaint_type='factory', status='factory_response_overdue'),
                    'production_review': Q(complaint_type='factory', status='production_review'),
                    'production_overdue': Q(
                        complaint_type='factory', status='production_review',
                        production_review_deadline__lt=timezone.localdate(),
                    ),
                    'moscow_service_overdue': Q(complaint_type='factory') & (
                        Q(status='moscow_service_overdue') |
                        Q(status='moscow_service', moscow_service_deadline__lt=timezone.now())
                    ),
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
            # Задачи руководителя группы — как у руководителя (видимость уже сужена выше)
            role_task_filters['group_leader'] = role_task_filters['leader']
            role_task_filters['multi_city_leader'] = role_task_filters['leader']
            
            role_filters = role_task_filters.get(user.role, {})
            if user.combines_service_roles:
                role_filters = {**role_filters, **role_task_filters['service_manager']}
            task_filter = role_filters.get(my_tasks)
            if task_filter:
                queryset = queryset.filter(task_filter)
        
        if needs_planning and user.role == 'installer':
            # Для монтажника дополняем базовый фильтр статусами, не перезаписываем
            queryset = queryset.filter(
                status__in=['waiting_installer_date', 'needs_planning', 'installer_not_planned', 'installer_overdue']
            )
        
        # Исключаем закрытые рекламации только для списка, не для детального просмотра
        # Это позволяет просматривать закрытые рекламации по ID (как в Django views).
        # Если пользователь явно фильтрует по завершённому статусу, исключение не применяем —
        # иначе выбор статуса «Закрыта»/«Решена»/«Выполнена» всегда давал пустой список.
        if self.action == 'list' and exclude_closed not in ['0', 'false', 'False']:
            if not any(s in CLOSED_STATUSES for s in _requested(self.request, 'status')):
                queryset = queryset.exclude(status__in=CLOSED_STATUSES)
        
        # Фильтр по городу только для админа, staff и ОР (через query param)
        if city_id and user.role == 'multi_city_leader':
            queryset = queryset.filter(city_leader_complaints_q(user, city_id=city_id))
        elif city_id and (user.role in ['admin', 'complaint_department'] or getattr(user, 'is_staff', False)):
            queryset = queryset.filter(
                Q(initiator__city_id=city_id) |
                Q(recipient__city_id=city_id) |
                Q(manager__city_id=city_id)
            )
        
        return queryset
    
    def list(self, request, *args, **kwargs):
        """Переопределяем list для проверки просрочки монтажника"""
        # Получаем queryset
        queryset = self.filter_queryset(self.get_queryset())
        
        # Проверяем просрочку для рекламаций с монтажником
        # Дату монтажа мог поставить и СМ, тогда момента назначения монтажника
        # может не быть — поэтому смотрим на этап, а не на installer_assigned_at
        installer_complaints = queryset.filter(
            installer_assigned__isnull=False,
            status__in=INSTALLATION_STAGE_STATUSES,
        )
        
        for complaint in installer_complaints:
            complaint.check_installer_overdue()

        # Проверяем просрочку сервисных заявок Москва
        moscow_service_complaints = queryset.filter(
            status__in=['moscow_service', 'moscow_service_overdue'],
            moscow_service_deadline__isnull=False
        )
        for complaint in moscow_service_complaints:
            complaint.check_moscow_service_overdue()

        # Отбираем после пересчёта, чтобы только что просроченный монтаж сразу попал в список.
        if request.query_params.get('overdue') in ('true', '1'):
            queryset = queryset.filter(status__in=OVERDUE_COMPLAINT_STATUSES)
        page = self.paginate_queryset(queryset)
        if page is not None:
            return self.get_paginated_response(self.get_serializer(page, many=True).data)
        return Response(self.get_serializer(queryset, many=True).data)

    def retrieve(self, request, *args, **kwargs):
        """
        При открытии рекламации пересчитываем просрочку монтажа, чтобы статус был
        актуален независимо от того, как и где меняли дату монтажа (перенос с фронта,
        правка через админку и т.п.). Раньше пересчёт делал только list(), поэтому на
        детальной висел старый статус «Просрочена монтажником», даже если новая дата
        монтажа уже в будущем.
        """
        complaint = self.get_object()
        if complaint.installer_assigned_id and complaint.status in INSTALLATION_STAGE_STATUSES:
            complaint.check_installer_overdue()
            complaint.refresh_from_db()
        if complaint.status in ('moscow_service', 'moscow_service_overdue'):
            complaint.check_moscow_service_overdue()
            complaint.refresh_from_db()
        serializer = self.get_serializer(complaint)
        return Response(serializer.data)

    def get_object(self):
        """Переопределяем для проверки доступа ОР к фабричным рекламациям"""
        user = self.request.user
        
        # Для ОР проверяем доступ отдельно для всех действий
        if user.role == 'complaint_department':
            pk = self.kwargs.get('pk')
            try:
                obj = Complaint.objects.get(pk=pk)
                # ОР может видеть только фабричные рекламации
                if obj.complaint_type != 'factory':
                    from rest_framework.exceptions import PermissionDenied
                    raise PermissionDenied('У вас нет доступа к этой рекламации')
                return obj
            except Complaint.DoesNotExist:
                from rest_framework.exceptions import NotFound
                raise NotFound('Рекламация не найдена')
        
        # Для остальных ролей используем стандартную логику
        return super().get_object()
    
    def get_serializer_class(self):
        """Выбор сериализатора в зависимости от действия"""
        if self.action == 'list':
            return ComplaintListSerializer
        elif self.action == 'create':
            return ComplaintCreateSerializer
        return ComplaintDetailSerializer
    
    def get_serializer_context(self):
        """Добавление request в контекст сериализатора"""
        context = super().get_serializer_context()
        context['request'] = self.request
        return context
    
    def create(self, request, *args, **kwargs):
        """Создание рекламации с установкой типа (если указан СМ)"""
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        complaint = serializer.save()
        
        # Обрабатываем вложения (файлы)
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
        
        # Обрабатываем коммерческие предложения
        commercial_offers = request.FILES.getlist('commercial_offers')
        for co_file in commercial_offers:
            ComplaintAttachment.objects.create(
                complaint=complaint,
                file=co_file,
                attachment_type='commercial_offer',
                description='Коммерческое предложение'
            )
        
        # Применяем тип рекламации при создании
        complaint_type = request.data.get('complaint_type')
        
        # Типы "менеджер" и "монтажник" — только для СМ (требуют назначения получателя)
        if request.user.can_assign_complaint_installer and complaint_type in ('manager', 'installer'):
            if complaint_type == 'manager':
                complaint.set_type_manager()
            elif complaint_type == 'installer':
                installer = complaint.installer_assigned
                complaint.set_type_installer(installer=installer)
        # Тип "фабрика" — email в ОР всегда, независимо от инициатора (СМ, менеджер, монтажник, admin)
        elif complaint_type == 'factory':
            complaint.set_type_factory()
            try:
                complaint.send_factory_email_notification()
            except Exception as e:
                import logging
                logging.getLogger(__name__).exception('Ошибка отправки email в ОР при создании: %s', e)
        
        # Используем ComplaintDetailSerializer для ответа
        response_serializer = ComplaintDetailSerializer(complaint, context=self.get_serializer_context())
        headers = self.get_success_headers(response_serializer.data)
        return Response(response_serializer.data, status=status.HTTP_201_CREATED, headers=headers)

    def update(self, request, *args, **kwargs):
        if request.user.role == 'installer':
            raise PermissionDenied('Монтажник меняет дату выезда через планирование.')
        return super().update(request, *args, **kwargs)

    def destroy(self, request, *args, **kwargs):
        if request.user.role == 'installer':
            raise PermissionDenied('Монтажник не может удалять рекламации.')
        return super().destroy(request, *args, **kwargs)

    def partial_update(self, request, *args, **kwargs):
        """Частичное обновление рекламации с поддержкой файлов (attachments, commercial_offers)"""
        if request.user.role == 'installer':
            raise PermissionDenied('Монтажник меняет дату выезда через планирование.')
        import logging
        logger = logging.getLogger(__name__)

        instance = self.get_object()
        logger.info(
            'partial_update complaint #%s: content_type=%s, FILES keys=%s, FILES attachments count=%d',
            instance.pk,
            request.content_type,
            list(request.FILES.keys()),
            len(request.FILES.getlist('attachments')),
        )

        # Запоминаем тип рекламации ДО сохранения, чтобы отследить смену маршрута
        old_complaint_type = instance.complaint_type

        serializer = self.get_serializer(instance, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        complaint = serializer.save()

        # Если СМ (или admin) при редактировании сменил тип рекламации (маршрут) —
        # запускаем соответствующий сценарий: смену статуса и уведомления получателю.
        # Без этого рекламация после смены типа "висит" со старым статусом и никому
        # не приходит уведомление (например, при переводе с factory_rejected на manager).
        type_changed = (
            'complaint_type' in request.data
            and complaint.complaint_type
            and complaint.complaint_type != old_complaint_type
        )
        if type_changed and (request.user.can_manage_service or request.user.role == 'admin'):
            try:
                if complaint.complaint_type == ComplaintType.MANAGER:
                    complaint.set_type_manager()
                elif complaint.complaint_type == ComplaintType.INSTALLER:
                    complaint.set_type_installer(installer=complaint.installer_assigned)
                elif complaint.complaint_type == ComplaintType.FACTORY:
                    complaint.set_type_factory()
                    complaint.send_factory_email_notification()
            except ValueError as exc:
                return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        # Обрабатываем новые вложения (файлы)
        files = request.FILES.getlist('attachments')
        for file in files:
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

        # Обрабатываем новые коммерческие предложения (КП)
        commercial_offers = request.FILES.getlist('commercial_offers')
        for co_file in commercial_offers:
            ComplaintAttachment.objects.create(
                complaint=complaint,
                file=co_file,
                attachment_type='commercial_offer',
                description='Коммерческое предложение'
            )

        response_serializer = ComplaintDetailSerializer(complaint, context=self.get_serializer_context())
        return Response(response_serializer.data)

    @action(detail=False, methods=['get'], url_path='find-order')
    def find_order_by_number(self, request):
        """
        Поиск заказа по номеру (KP или id) для создания рекламации из заказа (Фаза 6).
        GET /complaints/find-order/?order_number=XXX
        Возвращает список подходящих заказов с позициями (для выбора галочками).
        Область видимости — как в списке заказов (ACL): СМ/руководитель — свой город,
        менеджер — свой салон, admin — всё.
        """
        from orders.api_views import get_orders_queryset_for_user
        from orders.serializers import OrderDetailSerializer

        query = (request.query_params.get('order_number') or '').strip()
        order_id = request.query_params.get('order_id')
        if order_id is not None:
            order_id = serializers.IntegerField(min_value=1).run_validation(order_id)
        if not query and order_id is None:
            return Response(
                {'detail': 'Укажите номер заказа (order_number).'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        lookup = Q(pk=order_id) if order_id is not None else Q(kp_number__icontains=query)
        if order_id is None and query.isdigit():
            lookup = lookup | Q(id=int(query))

        orders = get_orders_queryset_for_user(request.user)
        if request.user.role == 'installer':
            # Монтажник заводит рекламацию из своего монтажа — ему доступны заказы его монтажей
            from orders.models import Order
            orders = Order.objects.filter(installations__visits__installers=request.user).distinct()
        orders = orders.filter(lookup).order_by('-created_at')[:10]
        data = OrderDetailSerializer(orders, many=True, context={'request': request}).data
        return Response(data)

    @action(detail=False, methods=['post'], url_path='parse-pdf')
    def parse_pdf(self, request):
        """
        Парсинг PDF файла для извлечения данных рекламации
        
        Принимает PDF файл через FormData (ключ 'pdf_file')
        Возвращает JSON с извлеченными данными
        """
        from .pdf_parser import parse_complaint_pdf
        
        # Проверяем наличие файла
        if 'pdf_file' not in request.FILES:
            return Response(
                {'error': 'PDF файл не предоставлен. Используйте ключ "pdf_file" в FormData.'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        pdf_file = request.FILES['pdf_file']
        
        # Проверяем расширение файла
        if not pdf_file.name.lower().endswith('.pdf'):
            return Response(
                {'error': 'Файл должен быть в формате PDF'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        try:
            # Парсим PDF
            parsed_data = parse_complaint_pdf(pdf_file)
            
            return Response(parsed_data, status=status.HTTP_200_OK)
            
        except ValueError as e:
            # Ошибка парсинга
            return Response(
                {'error': str(e)},
                status=status.HTTP_400_BAD_REQUEST
            )
        except Exception as e:
            # Неожиданная ошибка
            import logging
            logger = logging.getLogger(__name__)
            logger.error(f'Ошибка при парсинге PDF: {str(e)}', exc_info=True)
            return Response(
                {'error': f'Ошибка при обработке PDF файла: {str(e)}'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )
    
    def check_object_permissions(self, request, obj):
        """Проверка прав доступа к конкретной рекламации"""
        super().check_object_permissions(request, obj)
        
        user = request.user
        
        # Админы, лидеры и Django staff/superuser имеют полный доступ.
        # Руководитель группы получает объект только из своих салонов (get_queryset).
        if user.role in ['admin', 'leader', 'multi_city_leader', 'group_leader'] or getattr(user, 'is_staff', False) or getattr(user, 'is_superuser', False):
            return
        
        # Проверка доступа по ролям
        has_access = False
        
        if obj.initiator == user:
            has_access = True
        elif obj.recipient == user:
            has_access = True
        elif obj.manager == user:
            has_access = True
        elif obj.installer_assigned == user:
            has_access = True
        elif user.role == 'installer' and request.method in permissions.SAFE_METHODS:
            has_access = obj.additional_visits.filter(installer=user).exists()
        elif user.role == 'manager':
            # Менеджеры видят рекламации своего города (в т.ч. чужых менеджеров)
            has_access = user.combines_service_roles or _manager_has_complaint_access(user, obj)
        elif user.role == 'service_manager':
            # СМ могут видеть рекламации по своему городу
            if user.city and obj.initiator.city == user.city:
                has_access = True
            elif not user.city:
                has_access = True
        
        if not has_access:
            from rest_framework.exceptions import PermissionDenied
            raise PermissionDenied("У вас нет доступа к этой рекламации")
    
    def _installer_payment(self, complaint, *, required=False):
        if 'installer_work_paid' not in self.request.data and not required:
            return complaint.installer_work_paid
        if self.request.data.get('source_order_id') is not None:
            from orders.api_views import get_orders_queryset_for_user

            order_id = serializers.IntegerField(min_value=1).run_validation(self.request.data['source_order_id'])
            if hasattr(complaint, 'paid_installation') and complaint.source_order_id != order_id:
                raise serializers.ValidationError({'detail': 'По рекламации уже оформляются работы. Заказ менять нельзя.'})
            order = get_orders_queryset_for_user(self.request.user).filter(pk=order_id).first()
            if order is None:
                raise serializers.ValidationError({'detail': 'У вас нет доступа к этому заказу.'})
            complaint.source_order = order
        raw = self.request.data.get('installer_work_paid', complaint.installer_work_paid)
        paid = serializers.BooleanField(allow_null=True).run_validation(raw)
        validate_installer_payment(paid)
        if hasattr(complaint, 'paid_installation') and paid != complaint.installer_work_paid:
            raise serializers.ValidationError({'detail': 'По рекламации уже оформляются работы. Оплату менять нельзя.'})
        return paid

    @action(detail=True, methods=['post'], url_path='paid_work')
    @transaction.atomic
    def paid_work(self, request, pk=None):
        from installations.complaint_work import prepare_work
        from installations.serializers import InstallationDetailSerializer

        complaint = Complaint.objects.select_for_update().get(pk=self.get_object().pk)
        if not (complaint.installer_assigned_id == request.user.pk
                or request.user.can_manage_service or request.user.role == 'admin'):
            raise PermissionDenied('Работы доступны назначенному монтажнику и сервис-менеджеру.')
        work = prepare_work(complaint, request.user)
        return Response(InstallationDetailSerializer(work, context=self.get_serializer_context()).data)

    @action(detail=True, methods=['post'])
    @transaction.atomic
    def process(self, request, pk=None):
        """Обработка рекламации (выбор типа)"""
        complaint = self.get_object()
        user = request.user
        
        # Проверка прав (только СМ может обрабатывать)
        if not user.can_manage_service and user.role != 'admin':
            return Response(
                {'error': 'Только сервис-менеджер может обрабатывать рекламации'},
                status=status.HTTP_403_FORBIDDEN
            )
        
        complaint_type = request.data.get('complaint_type')
        
        if complaint_type == 'installer':
            if not user.can_assign_complaint_installer:
                raise PermissionDenied('Назначать монтажника может только сервис-менеджер.')
            complaint = Complaint.objects.select_for_update().get(pk=complaint.pk)
            installer = complaint.installer_assigned
            if 'installer_id' in request.data:
                from installations.services import city_installers
                from orders.serializers import user_city_id
                city_id = user.salon.city_id if user.combines_service_roles and user.salon_id else user_city_id(user)
                installer_id = serializers.IntegerField(min_value=1).run_validation(request.data['installer_id'])
                installer = city_installers(city_id).filter(pk=installer_id).first()
                if not installer:
                    return Response({'detail': 'Выберите монтажника.'}, status=400)
            complaint.installer_work_paid = self._installer_payment(complaint, required=True)
            complaint.set_type_installer(installer=installer)
        elif complaint_type == 'manager':
            if not complaint.manager:
                return Response(
                    {'error': 'Необходимо назначить менеджера перед установкой типа "Менеджер"'},
                    status=status.HTTP_400_BAD_REQUEST
                )
            complaint.set_type_manager()
        elif complaint_type == 'factory':
            complaint.set_type_factory()
            # Отправляем email в ОР независимо от того, кто инициатор (СМ, менеджер или монтажник)
            try:
                complaint.send_factory_email_notification()
            except Exception as e:
                import logging
                logging.getLogger(__name__).exception('Ошибка отправки email в ОР при установке типа Фабрика: %s', e)
                # Не прерываем процесс из-за ошибки email
        else:
            return Response(
                {'error': 'Неверный тип рекламации'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        serializer = self.get_serializer(complaint)
        return Response(serializer.data)
    
    @action(detail=True, methods=['post'])
    @transaction.atomic
    def complete(self, request, pk=None):
        """Монтажник отмечает работу выполненной"""
        complaint = Complaint.objects.select_for_update().get(pk=self.get_object().pk)
        user = request.user
        
        if user.role != 'installer' or complaint.installer_assigned != user:
            return Response(
                {'error': 'Только назначенный монтажник может отметить работу выполненной'},
                status=status.HTTP_403_FORBIDDEN
            )
        
        if complaint.installer_work_paid:
            return Response({'detail': 'Оформите акт в форме оплачиваемых работ.'}, status=400)
        if error := complaint.completion_error():
            return Response({'error': error}, status=status.HTTP_400_BAD_REQUEST)

        complaint.mark_completed()
        serializer = self.get_serializer(complaint)
        return Response(serializer.data)

    @action(detail=True, methods=['post'])
    @transaction.atomic
    def request_reorder(self, request, pk=None):
        """Монтажник запрашивает перезаказ товара — рекламация возвращается СМ."""
        complaint = Complaint.objects.select_for_update().get(pk=self.get_object().pk)
        user = request.user

        if user.role != 'installer' or complaint.installer_assigned != user:
            return Response(
                {'error': 'Только назначенный монтажник может оформить товар на заказ'},
                status=status.HTTP_403_FORBIDDEN
            )

        if complaint.status not in (
            ComplaintStatus.INSTALLATION_PLANNED, ComplaintStatus.BOTH_PLANNED, ComplaintStatus.INSTALLER_OVERDUE,
        ):
            return Response(
                {'error': 'Перезаказ доступен для запланированного или просроченного монтажа'},
                status=status.HTTP_400_BAD_REQUEST
            )

        comment_text = (request.data.get('comment') or '').strip()
        complaint.request_reorder(requested_by=user, comment_text=comment_text)
        serializer = self.get_serializer(complaint)
        return Response(serializer.data)

    @action(detail=True, methods=['post'])
    @transaction.atomic
    def plan_installation(self, request, pk=None):
        """Планирование монтажа"""
        complaint = self.get_object()
        user = request.user
        
        complaint = Complaint.objects.select_for_update().get(pk=complaint.pk)
        installer_id = request.data.get('installer_id')
        date_by_installer = str(request.data.get('date_by_installer', '')).lower() in ('true', '1', 'yes', 'on')
        if user.role == 'installer':
            if (complaint.installer_assigned_id != user.pk or date_by_installer
                    or (installer_id is not None and str(installer_id) != str(user.pk))):
                raise PermissionDenied('Монтажник может выбрать дату только своего выезда.')
            installer_id = user.pk
        elif not user.can_assign_complaint_installer:
            raise PermissionDenied('Назначать монтажника может только сервис-менеджер.')

        if 'assignments' in request.data:
            from datetime import time
            from installations.serializers import InstallerAssignmentSerializer
            from installations.services import city_installers
            from orders.serializers import user_city_id
            if not user.can_assign_complaint_installer:
                raise PermissionDenied('Назначать бригаду может только сервис-менеджер.')
            data = InstallerAssignmentSerializer(data=request.data['assignments'], many=True, allow_empty=False)
            data.is_valid(raise_exception=True)
            periods = {row['installer_id']: (row['date_from'], row['date_to']) for row in data.validated_data}
            city_id = user.salon.city_id if user.combines_service_roles and user.salon_id else user_city_id(user)
            staff = city_installers(city_id).in_bulk(periods)
            if not city_id or len(staff) != len(data.validated_data):
                return Response({'detail': 'Выберите монтажников своего города без повторений.'}, status=400)
            if complaint.status not in {*INSTALLATION_STAGE_STATUSES, ComplaintStatus.ON_WAREHOUSE, ComplaintStatus.SHIPPING_PLANNED}:
                return Response({'detail': 'На этом этапе монтаж по рекламации не назначается.'}, status=400)
            team = [(staff[pk], start, end) for pk, (start, end) in periods.items()]
            primary, start, end = team[0]
            existing_installers = {pk for pk in (complaint.installer_assigned_id,) if pk}
            existing_installers.update(complaint.additional_visits.values_list('installer_id', flat=True))
            previous_order_id = complaint.source_order_id
            paid = self._installer_payment(complaint, required=bool(set(periods) - existing_installers))
            if (complaint.installation_dates_only and complaint.installer_periods() == team
                    and paid == complaint.installer_work_paid and previous_order_id == complaint.source_order_id):
                return Response(self.get_serializer(complaint).data)
            complaint.installer_work_paid = paid
            complaint.plan_installation_by_sm(
                primary, timezone.make_aware(datetime.combine(start, time.min)),
                timezone.make_aware(datetime.combine(end, time(23, 59, 59))), team=team,
            )
            return Response(self.get_serializer(complaint).data)

        if not installer_id:
            return Response(
                {'error': 'Необходимо указать монтажника'},
                status=status.HTTP_400_BAD_REQUEST
            )

        try:
            installer = User.objects.get(id=installer_id, role='installer', is_active=True)
        except User.DoesNotExist:
            return Response(
                {'error': 'Монтажник не найден'},
                status=status.HTTP_404_NOT_FOUND
            )

        # Вариант: СМ назначает монтажника, а дату/время определит сам монтажник.
        if user.role != 'installer':
            complaint.installer_work_paid = self._installer_payment(
                complaint, required=complaint.installer_assigned_id != installer.pk or date_by_installer,
            )
        if date_by_installer:
            complaint.plan_installation_assign_only(installer)
            serializer = self.get_serializer(complaint)
            return Response(serializer.data)

        # Иначе дата обязательна.
        installation_date, installation_end, error = _parse_installation_window(request)
        if error:
            return Response({'error': error}, status=status.HTTP_400_BAD_REQUEST)
        if not installation_date:
            return Response(
                {'error': 'Необходимо указать дату монтажа'},
                status=status.HTTP_400_BAD_REQUEST
            )

        if user.role == 'installer':
            # Монтажник планирует сам
            complaint.plan_installation(installer, installation_date, installation_end)
        else:
            # СМ планирует для монтажника
            complaint.plan_installation_by_sm(installer, installation_date, installation_end)

        serializer = self.get_serializer(complaint)
        return Response(serializer.data)
    
    @action(detail=True, methods=['post'])
    def start_production(self, request, pk=None):
        """Менеджер запускает производство"""
        complaint = self.get_object()
        user = request.user
        
        if not _manager_has_complaint_access(user, complaint):
            return Response(
                {'error': 'Только назначенный менеджер или менеджер из того же города может запустить производство'},
                status=status.HTTP_403_FORBIDDEN
            )
        
        deadline_str = request.data.get('production_deadline')
        if not deadline_str:
            return Response(
                {'error': 'Необходимо указать production_deadline'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        try:
            deadline = datetime.fromisoformat(deadline_str.replace('Z', '+00:00'))
            deadline = timezone.make_aware(deadline)
        except (ValueError, AttributeError):
            return Response(
                {'error': 'Неверный формат даты'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        complaint.start_production(deadline)
        serializer = self.get_serializer(complaint)
        return Response(serializer.data)
    
    @action(detail=True, methods=['post'])
    def mark_warehouse(self, request, pk=None):
        """Товар готов на складе"""
        complaint = self.get_object()
        user = request.user
        
        if not _manager_has_complaint_access(user, complaint):
            return Response(
                {'error': 'Только назначенный менеджер или менеджер из того же города может отметить товар на складе'},
                status=status.HTTP_403_FORBIDDEN
            )
        
        complaint.mark_on_warehouse()
        serializer = self.get_serializer(complaint)
        return Response(serializer.data)
    
    @action(detail=True, methods=['post'])
    def plan_shipping(self, request, pk=None):
        """Планирование отгрузки"""
        complaint = self.get_object()
        user = request.user
        
        if not _manager_has_complaint_access(user, complaint):
            return Response(
                {'error': 'Только назначенный менеджер или менеджер из того же города может планировать отгрузку'},
                status=status.HTTP_403_FORBIDDEN
            )
        
        shipping_date_str = request.data.get('shipping_date')
        if not shipping_date_str:
            return Response(
                {'error': 'Необходимо указать shipping_date'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        try:
            shipping_date = datetime.fromisoformat(shipping_date_str.replace('Z', '+00:00'))
            shipping_date = timezone.make_aware(shipping_date)
        except (ValueError, AttributeError):
            return Response(
                {'error': 'Неверный формат даты'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        complaint.plan_shipping(shipping_date)
        serializer = self.get_serializer(complaint)
        return Response(serializer.data)
    
    @action(detail=True, methods=['post'])
    def agree_client(self, request, pk=None):
        """СМ назначает дату готовности — клиенту отправляется SMS"""
        complaint = self.get_object()
        user = request.user
        
        if not user.can_manage_service and user.role != 'admin':
            return Response(
                {'error': 'Только сервис-менеджер может назначать дату готовности'},
                status=status.HTTP_403_FORBIDDEN
            )
        
        deadline_str = request.data.get('production_deadline')
        if not deadline_str:
            return Response(
                {'error': 'Необходимо указать production_deadline'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        try:
            deadline = datetime.fromisoformat(deadline_str.replace('Z', '+00:00'))
            deadline = timezone.make_aware(deadline)
        except (ValueError, AttributeError):
            return Response(
                {'error': 'Неверный формат даты'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        complaint.sm_agree_with_client(deadline)
        serializer = self.get_serializer(complaint)
        return Response(serializer.data)
    
    @action(detail=True, methods=['post'])
    def dispute_decision(self, request, pk=None):
        """СМ оспаривает решение фабрики"""
        complaint = self.get_object()
        user = request.user
        
        if not user.can_manage_service and user.role != 'admin':
            return Response(
                {'error': 'Только сервис-менеджер может оспаривать решение фабрики'},
                status=status.HTTP_403_FORBIDDEN
            )
        
        arguments = request.data.get('dispute_arguments')
        if not arguments:
            return Response(
                {'error': 'Необходимо указать dispute_arguments'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        complaint.sm_dispute_factory_decision(arguments)
        serializer = self.get_serializer(complaint)
        return Response(serializer.data)
    
    @action(detail=True, methods=['post'])
    def production_review(self, request, pk=None):
        """ОР: «На рассмотрении у производства» со сроком ответа (deadline: YYYY-MM-DD)."""
        complaint = self.get_object()
        if request.user.role != 'complaint_department':
            return Response(
                {'error': 'Передать на рассмотрение производству может только отдел рекламаций'},
                status=status.HTTP_403_FORBIDDEN
            )
        if complaint.complaint_type != 'factory' or complaint.status not in (
            'sent', 'factory_response_overdue', 'factory_dispute', 'production_review',
        ):
            return Response(
                {'error': 'Передать производству можно фабричную рекламацию, ожидающую ответа ОР'},
                status=status.HTTP_400_BAD_REQUEST
            )
        try:
            deadline = date.fromisoformat(str(request.data.get('deadline') or ''))
        except ValueError:
            return Response({'error': 'Укажите срок ответа производства'}, status=status.HTTP_400_BAD_REQUEST)
        if deadline < timezone.localdate():
            return Response({'error': 'Срок ответа не может быть в прошлом'}, status=status.HTTP_400_BAD_REQUEST)
        complaint.send_to_production_review(deadline, request.user)
        return Response(self.get_serializer(complaint).data)

    @action(detail=True, methods=['post'])
    def factory_approve(self, request, pk=None):
        """ОР одобряет рекламацию"""
        complaint = self.get_object()
        user = request.user
        
        if user.role != 'complaint_department':
            return Response(
                {'error': 'Только отдел рекламаций может одобрять рекламации'},
                status=status.HTTP_403_FORBIDDEN
            )
        
        approve_comment = request.data.get('approve_comment', '').strip()
        complaint.factory_approve(approve_comment if approve_comment else None)
        serializer = self.get_serializer(complaint)
        return Response(serializer.data)
    
    @action(detail=True, methods=['post'])
    def factory_reject(self, request, pk=None):
        """ОР отклоняет рекламацию"""
        complaint = self.get_object()
        user = request.user
        
        if user.role != 'complaint_department':
            return Response(
                {'error': 'Только отдел рекламаций может отклонять рекламации'},
                status=status.HTTP_403_FORBIDDEN
            )
        
        reject_reason = request.data.get('reject_reason')
        if not reject_reason:
            return Response(
                {'error': 'Необходимо указать reject_reason'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        complaint.factory_reject(reject_reason)
        serializer = self.get_serializer(complaint)
        return Response(serializer.data)
    
    @action(detail=True, methods=['post'])
    def update_client_contact(self, request, pk=None):
        """Обновление контактной информации клиента"""
        complaint = self.get_object()
        user = request.user
        
        # Проверка прав доступа
        if user.role not in ['service_manager', 'manager', 'admin', 'leader', 'multi_city_leader', 'group_leader']:
            return Response(
                {'error': 'У вас нет прав для редактирования контактных данных'},
                status=status.HTTP_403_FORBIDDEN
            )
        
        # Проверка для СМ - может редактировать рекламации в своем городе
        if user.role == 'service_manager':
            if user.city and complaint.manager and complaint.manager.city != user.city:
                return Response(
                    {'error': 'У вас нет прав для редактирования этой рекламации'},
                    status=status.HTTP_403_FORBIDDEN
                )
        # Проверка для менеджера - только в рамках своего города
        if user.role == 'manager' and not user.combines_service_roles:
            if not _manager_has_complaint_access(user, complaint):
                return Response(
                    {'error': 'У вас нет прав для редактирования этой рекламации'},
                    status=status.HTTP_403_FORBIDDEN
                )
        
        # Получаем новые данные
        new_contact_person = request.data.get('contact_person', '').strip()
        new_contact_phone = request.data.get('contact_phone', '').strip()
        new_address = request.data.get('address', '').strip()
        
        # Валидация
        if not new_contact_person or not new_contact_phone:
            return Response(
                {'error': 'Укажите контактное лицо и телефон'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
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
            author=user,
            text=change_message
        )
        
        # Уведомляем всех участников об изменении
        # Уведомление инициатору (если не он сам менял)
        if complaint.initiator != user:
            complaint._create_notification(
                recipient=complaint.initiator,
                notification_type='push',
                title='Изменены контактные данные клиента',
                message=f'По рекламации #{complaint.id} изменены контактные данные клиента. Новое контактное лицо: {new_contact_person}'
            )
        
        # Уведомление получателю (если не он сам менял)
        if complaint.recipient != user:
            complaint._create_notification(
                recipient=complaint.recipient,
                notification_type='push',
                title='Изменены контактные данные клиента',
                message=f'По рекламации #{complaint.id} изменены контактные данные клиента. Новое контактное лицо: {new_contact_person}'
            )
        
        # Уведомление менеджеру (если не он сам менял и менеджер назначен)
        if complaint.manager and complaint.manager != user:
            complaint._create_notification(
                recipient=complaint.manager,
                notification_type='push',
                title='Изменены контактные данные клиента',
                message=f'По рекламации #{complaint.id} изменены контактные данные клиента. Новое контактное лицо: {new_contact_person}'
            )
        
        # Уведомление монтажнику (если назначен и не он сам менял)
        if complaint.installer_assigned and complaint.installer_assigned != user:
            complaint._create_notification(
                recipient=complaint.installer_assigned,
                notification_type='sms',
                title='Изменены контактные данные клиента',
                message=f'По рекламации #{complaint.id} изменены контактные данные. Новый контакт: {new_contact_person}, тел: {new_contact_phone}'
            )
        
        serializer = self.get_serializer(complaint)
        return Response(serializer.data)
    
    @action(detail=True, methods=['post'])
    def approve(self, request, pk=None):
        """СМ проверяет и одобряет выполненную монтажником работу"""
        complaint = self.get_object()
        user = request.user
        
        if not user.can_manage_service and user.role != 'admin':
            return Response(
                {'error': 'Только сервис-менеджер может проверять выполненную работу'},
                status=status.HTTP_403_FORBIDDEN
            )
        
        if complaint.status != 'under_sm_review':
            return Response(
                {'error': 'Рекламация не находится в статусе ожидания проверки'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        complaint.approve_by_sm()
        
        # Создаем комментарий о проверке
        ComplaintComment.objects.create(
            complaint=complaint,
            author=user,
            text=f'Рекламация проверена и одобрена сервис-менеджером {user.get_full_name() or user.username}'
        )
        
        # Уведомляем монтажника об одобрении
        if complaint.installer_assigned:
            complaint._create_notification(
                recipient=complaint.installer_assigned,
                notification_type='push',
                title='Работа одобрена',
                message=f'Ваша работа по рекламации #{complaint.id} одобрена СМ'
            )
        
        serializer = self.get_serializer(complaint)
        return Response(serializer.data)
    
    @action(detail=True, methods=['post'])
    @transaction.atomic
    def change_installer(self, request, pk=None):
        """СМ заменяет монтажника"""
        complaint = self.get_object()
        user = request.user
        
        if not user.can_assign_complaint_installer:
            return Response(
                {'error': 'Только сервис-менеджер может заменять монтажника'},
                status=status.HTTP_403_FORBIDDEN
            )
        
        new_installer_id = request.data.get('new_installer_id')
        if not new_installer_id:
            return Response(
                {'error': 'Необходимо указать new_installer_id'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        try:
            complaint = Complaint.objects.select_for_update().get(pk=complaint.pk)
            if complaint.installation_dates_only or complaint.additional_visits.exists():
                return Response({'detail': 'Измените состав бригады в окне назначения монтажа.'}, status=400)
            old_installer = complaint.installer_assigned
            new_installer = User.objects.get(id=new_installer_id, role='installer', is_active=True)
            
            if complaint.planned_installation_date:
                complaint.check_installer_calendar(new_installer, complaint.planned_installation_date)
            complaint.installer_work_paid = self._installer_payment(complaint, required=True)
            complaint.installer_assigned = new_installer
            complaint.save()
            
            # Создаем комментарий об изменении
            if old_installer:
                change_text = f'Монтажник изменен: {old_installer.get_full_name() or old_installer.username} → {new_installer.get_full_name() or new_installer.username}'
            else:
                change_text = f'Назначен монтажник: {new_installer.get_full_name() or new_installer.username}'
            
            ComplaintComment.objects.create(
                complaint=complaint,
                author=user,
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
            
        except User.DoesNotExist:
            return Response(
                {'error': 'Монтажник не найден'},
                status=status.HTTP_404_NOT_FOUND
            )
        
        serializer = self.get_serializer(complaint)
        return Response(serializer.data)
    
    @action(detail=True, methods=['post'])
    @transaction.atomic
    def reschedule_installation(self, request, pk=None):
        """Монтажник переносит дату монтажа"""
        complaint = self.get_object()
        complaint = Complaint.objects.select_for_update().get(pk=complaint.pk)
        user = request.user

        if user.role != 'installer' or complaint.installer_assigned != user:
            return Response(
                {'error': 'Только назначенный монтажник может переносить дату монтажа'},
                status=status.HTTP_403_FORBIDDEN
            )
        
 
        installation_date, installation_end, error = _parse_installation_window(request)
        if error:
            return Response({'error': error}, status=status.HTTP_400_BAD_REQUEST)
        if not installation_date:
            return Response(
                {'error': 'Необходимо указать installation_date'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        if not complaint.planned_installation_date:
            return Response(
                {'error': 'Дата монтажа еще не была запланирована'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        complaint.check_installer_calendar(user, installation_date)
        old_window = complaint.installation_window_text
        complaint.installation_dates_only = False
        complaint.planned_installation_date = installation_date
        complaint.planned_installation_end = installation_end
        complaint.save()
        new_window = complaint.installation_window_text

        # Сразу пересчитываем просрочку: если новая дата в будущем — снимаем
        # статус «Просрочена монтажником», не дожидаясь следующего открытия списка.
        complaint.check_installer_overdue()
        complaint.refresh_from_db()

        # Создаем комментарий о переносе
        ComplaintComment.objects.create(
            complaint=complaint,
            author=user,
            text=f'Дата монтажа перенесена: {old_window} → {new_window}'
        )
        
        # Уведомляем СМ
        complaint._create_notification(
            recipient=complaint.recipient,
            notification_type='push',
            title='Монтаж перенесен',
            message=f'Монтажник перенес дату монтажа по рекламации #{complaint.id} на {new_window}'
        )

        # Уведомляем менеджера
        if complaint.manager:
            complaint._create_notification(
                recipient=complaint.manager,
                notification_type='push',
                title='Монтаж перенесен',
                message=f'Дата монтажа по рекламации #{complaint.id} перенесена на {new_window}'
            )

        serializer = self.get_serializer(complaint)
        return Response(serializer.data)
    
    @action(detail=True, methods=['post'])
    def mark_warehouse_or(self, request, pk=None):
        """ОР отмечает товар на складе для фабричных рекламаций"""
        complaint = self.get_object()
        user = request.user
        
        if user.role != 'complaint_department':
            return Response(
                {'error': 'Только отдел рекламаций может отмечать товар на складе для фабричных рекламаций'},
                status=status.HTTP_403_FORBIDDEN
            )
        
        if complaint.complaint_type != 'factory':
            return Response(
                {'error': 'Это действие доступно только для фабричных рекламаций'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        if complaint.status not in ('in_production', 'factory_approved', 'sm_response_overdue'):
            return Response(
                {'error': 'Товар должен быть в статусе "В производстве", "Ответ получен" или "СМ просрочил ответ"'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        complaint.mark_on_warehouse()

        # Письмо на склад города РЕКЛАМАЦИИ (не города сотрудника ОР: ОР сидит в
        # Москве, а товар — например, для Питера). Нет адреса у города — не шлём.
        city = complaint.city
        city_email = getattr(city, 'warehouse_notification_email', None)
        if city_email:
            city_name = city.name
            html_body = f"""
<html><body style="font-family: Arial, sans-serif; color: #333;">
<h2 style="color: #2c5282;">Товар на складе — Рекламация #{complaint.id}</h2>
<table style="border-collapse: collapse; width: 100%;">
  <tr><td style="padding: 8px; font-weight: bold; width: 200px;">Город:</td><td style="padding: 8px;">{city_name}</td></tr>
  <tr style="background:#f7fafc;"><td style="padding: 8px; font-weight: bold;">Номер заказа:</td><td style="padding: 8px;">{complaint.order_number}</td></tr>
  <tr><td style="padding: 8px; font-weight: bold;">Клиент:</td><td style="padding: 8px;">{complaint.client_name}</td></tr>
  <tr style="background:#f7fafc;"><td style="padding: 8px; font-weight: bold;">Адрес:</td><td style="padding: 8px;">{complaint.address}</td></tr>
  <tr><td style="padding: 8px; font-weight: bold;">Контактное лицо:</td><td style="padding: 8px;">{complaint.contact_person}</td></tr>
  <tr style="background:#f7fafc;"><td style="padding: 8px; font-weight: bold;">Телефон:</td><td style="padding: 8px;">{complaint.contact_phone}</td></tr>
  <tr><td style="padding: 8px; font-weight: bold;">ОР:</td><td style="padding: 8px;">{user.get_full_name() or user.username}</td></tr>
</table>
<p style="margin-top: 16px; color: #718096; font-size: 13px;">Это автоматическое уведомление системы рекламаций.</p>
</body></html>
"""
            send_email_notification(
                to_email=city_email,
                subject=f'Товар на складе — Рекламация #{complaint.id} (заказ {complaint.order_number})',
                message=f'Товар по рекламации #{complaint.id} (заказ {complaint.order_number}) на складе. Клиент: {complaint.client_name}, Адрес: {complaint.address}',
                html_message=html_body,
            )

        serializer = self.get_serializer(complaint)
        return Response(serializer.data)

    @action(detail=True, methods=['post'])
    def moscow_service(self, request, pk=None):
        """ОР оформляет сервисную заявку Москва (или переносит срок решения)"""
        complaint = self.get_object()
        user = request.user

        if user.role not in ['complaint_department', 'admin']:
            return Response(
                {'error': 'Только отдел рекламаций может оформить сервисную заявку Москва'},
                status=status.HTTP_403_FORBIDDEN
            )

        if complaint.complaint_type != 'factory':
            return Response(
                {'error': 'Сервисная заявка Москва доступна только для фабричных рекламаций'},
                status=status.HTTP_400_BAD_REQUEST
            )

        allowed_statuses = (
            'sent', 'factory_response_overdue', 'factory_dispute',
            'moscow_service', 'moscow_service_overdue',
        )
        if complaint.status not in allowed_statuses:
            return Response(
                {'error': 'Сервисную заявку можно оформить только на этапе решения ОР или изменить срок по уже оформленной заявке'},
                status=status.HTTP_400_BAD_REQUEST
            )

        deadline = None
        deadline_str = request.data.get('deadline')
        if deadline_str:
            try:
                deadline = datetime.fromisoformat(deadline_str.replace('Z', '+00:00'))
                # Дата без времени — считаем срок до конца дня
                if len(deadline_str) <= 10:
                    deadline = deadline.replace(hour=23, minute=59, second=59)
                deadline = timezone.make_aware(deadline)
            except (ValueError, AttributeError):
                return Response(
                    {'error': 'Неверный формат даты'},
                    status=status.HTTP_400_BAD_REQUEST
                )

        is_new_request = complaint.status not in ('moscow_service', 'moscow_service_overdue')
        complaint.set_moscow_service(deadline)

        deadline_display = complaint.moscow_service_deadline.strftime('%d.%m.%Y')
        if is_new_request:
            comment_text = f'ОР оформил сервисную заявку Москва. Срок решения: {deadline_display}'
        else:
            comment_text = f'ОР перенёс срок решения по сервисной заявке Москва на {deadline_display}'
        ComplaintComment.objects.create(
            complaint=complaint,
            author=user,
            text=comment_text
        )

        serializer = self.get_serializer(complaint)
        return Response(serializer.data)

    @action(detail=True, methods=['post'])
    def moscow_service_resolve(self, request, pk=None):
        """ОР отмечает сервисную заявку Москва решённой"""
        complaint = self.get_object()
        user = request.user

        if user.role not in ['complaint_department', 'admin']:
            return Response(
                {'error': 'Только отдел рекламаций может завершить сервисную заявку Москва'},
                status=status.HTTP_403_FORBIDDEN
            )

        if complaint.status not in ('moscow_service', 'moscow_service_overdue'):
            return Response(
                {'error': 'Рекламация не находится в статусе сервисной заявки Москва'},
                status=status.HTTP_400_BAD_REQUEST
            )

        complaint.resolve_moscow_service()

        ComplaintComment.objects.create(
            complaint=complaint,
            author=user,
            text='Сервисная заявка Москва: проблема решена'
        )

        serializer = self.get_serializer(complaint)
        return Response(serializer.data)

    @action(detail=True, methods=['post'])
    def request_return(self, request, pk=None):
        """ОР отмечает, что требуется возврат товара на фабрику"""
        complaint = self.get_object()
        user = request.user

        if user.role not in ['complaint_department', 'admin']:
            return Response(
                {'error': 'Только отдел рекламаций может запросить возврат товара'},
                status=status.HTTP_403_FORBIDDEN
            )

        if complaint.complaint_type != 'factory':
            return Response(
                {'error': 'Возврат товара доступен только для фабричных рекламаций'},
                status=status.HTTP_400_BAD_REQUEST
            )

        if complaint.return_required:
            return Response(
                {'error': 'Возврат товара уже запрошен по этой рекламации'},
                status=status.HTTP_400_BAD_REQUEST
            )

        if not complaint.manager:
            return Response(
                {'error': 'На рекламацию не назначен менеджер — некому поставить задачу на возврат'},
                status=status.HTTP_400_BAD_REQUEST
            )

        product_name = (request.data.get('product_name') or '').strip()
        if not product_name:
            return Response(
                {'error': 'Необходимо указать наименование товара (product_name)'},
                status=status.HTTP_400_BAD_REQUEST
            )

        complaint.request_return(product_name[:255])

        ComplaintComment.objects.create(
            complaint=complaint,
            author=user,
            text=f'ОР запросил возврат товара на фабрику: {product_name}'
        )

        serializer = self.get_serializer(complaint)
        return Response(serializer.data)

    @action(detail=True, methods=['post'])
    def plan_return_shipping(self, request, pk=None):
        """Менеджер планирует отгрузку возврата на фабрику"""
        complaint = self.get_object()
        user = request.user

        if not _manager_has_complaint_access(user, complaint) and user.role != 'admin':
            return Response(
                {'error': 'Только назначенный менеджер или менеджер из того же города может планировать отгрузку возврата'},
                status=status.HTTP_403_FORBIDDEN
            )

        if not complaint.return_required:
            return Response(
                {'error': 'По этой рекламации возврат товара не запрошен'},
                status=status.HTTP_400_BAD_REQUEST
            )

        return_date_str = request.data.get('return_date')
        if not return_date_str:
            return Response(
                {'error': 'Необходимо указать return_date'},
                status=status.HTTP_400_BAD_REQUEST
            )

        try:
            return_date = datetime.fromisoformat(return_date_str.replace('Z', '+00:00'))
            return_date = timezone.make_aware(return_date)
        except (ValueError, AttributeError):
            return Response(
                {'error': 'Неверный формат даты'},
                status=status.HTTP_400_BAD_REQUEST
            )

        complaint.plan_return_shipping(return_date)

        ComplaintComment.objects.create(
            complaint=complaint,
            author=user,
            text=f'Менеджер запланировал отгрузку возврата на фабрику на {return_date.strftime("%d.%m.%Y")}'
        )

        serializer = self.get_serializer(complaint)
        return Response(serializer.data)

    @action(detail=True, methods=['post'])
    def close(self, request, pk=None):
        """СМ закрывает рекламацию напрямую"""
        complaint = self.get_object()
        user = request.user
        
        if not user.can_manage_service and user.role != 'admin':
            return Response(
                {'error': 'Только сервис-менеджер может закрывать рекламации'},
                status=status.HTTP_403_FORBIDDEN
            )
        
        if complaint.status in ['completed', 'closed', 'resolved', 'under_sm_review']:
            return Response(
                {'error': 'Рекламация уже завершена или находится в статусе проверки'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        closure_reason = request.data.get('closure_reason', '').strip()
        
        # Устанавливаем статус закрыта
        complaint.status = ComplaintStatus.CLOSED
        complaint.completion_date = timezone.now()
        complaint.save()
        
        # Создаем комментарий о завершении
        if closure_reason:
            comment_text = f'Рекламация завершена сервис-менеджером. Причина: {closure_reason}'
        else:
            comment_text = 'Рекламация завершена сервис-менеджером без указанной причины'
        
        ComplaintComment.objects.create(
            complaint=complaint,
            author=user,
            text=comment_text
        )
        
        # Уведомляем участников
        if complaint.initiator != user:
            complaint._create_notification(
                recipient=complaint.initiator,
                notification_type='push',
                title='Рекламация завершена',
                message=f'Рекламация #{complaint.id} завершена сервис-менеджером'
            )
        
        if complaint.manager and complaint.manager != user:
            complaint._create_notification(
                recipient=complaint.manager,
                notification_type='push',
                title='Рекламация завершена',
                message=f'Рекламация #{complaint.id} завершена сервис-менеджером'
            )
        
        serializer = self.get_serializer(complaint)
        return Response(serializer.data)
    
    @action(detail=True, methods=['post'])
    def send_factory_email(self, request, pk=None):
        """Отправить email уведомление в отдел рекламаций"""
        complaint = self.get_object()
        user = request.user
        
        # Проверяем права доступа
        if not user.can_manage_service and user.role not in ['admin', 'leader', 'multi_city_leader', 'group_leader']:
            return Response(
                {'error': 'Недостаточно прав для выполнения этого действия'},
                status=status.HTTP_403_FORBIDDEN
            )
        
        # Проверяем, что рекламация имеет тип "Фабрика"
        if complaint.complaint_type != ComplaintType.FACTORY:
            return Response(
                {'error': 'Email уведомление отправляется только для рекламаций типа "Фабрика"'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        try:
            complaint.send_factory_email_notification()
            return Response({'message': 'Email уведомление отправлено успешно'})
        except Exception as e:
            return Response(
                {'error': f'Ошибка отправки email: {str(e)}'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

    @action(detail=True, methods=['get'])
    def history(self, request, pk=None):
        """История изменений и событий рекламации"""
        complaint = self.get_object()

        def _user_dict(user):
            if not user:
                return None
            return {
                'id': user.id,
                'username': user.username,
                'first_name': getattr(user, 'first_name', '') or '',
                'last_name': getattr(user, 'last_name', '') or '',
                'role': getattr(user, 'role', '') or '',
            }

        from .history import complaint_history_events
        history_events = [
            {**event, 'date': event['date'].isoformat() if event['date'] else None,
             'user': _user_dict(event['user'])}
            for event in complaint_history_events(complaint)
        ]

        return Response({
            'events': history_events,
            'total': len(history_events),
        })


class NotificationViewSet(viewsets.ReadOnlyModelViewSet):
    """ViewSet для уведомлений"""
    serializer_class = NotificationSerializer
    permission_classes = [ComplaintsAccess]
    filter_backends = [DjangoFilterBackend, OrderingFilter]
    filterset_fields = ['is_read', 'notification_type', 'complaint']
    ordering_fields = ['created_at']
    ordering = ['-created_at']
    
    def get_queryset(self):
        """Только уведомления текущего пользователя"""
        return Notification.objects.filter(
            recipient=self.request.user
        ).select_related('complaint', 'recipient')
    
    @action(detail=True, methods=['post'])
    def mark_read(self, request, pk=None):
        """Отметить уведомление как прочитанное"""
        notification = self.get_object()
        notification.mark_as_read()
        serializer = self.get_serializer(notification)
        return Response(serializer.data)
    
    @action(detail=False, methods=['post'])
    def mark_all_read(self, request):
        """Отметить все уведомления как прочитанные"""
        updated = Notification.objects.filter(
            recipient=request.user,
            is_read=False
        ).update(
            is_read=True,
            read_at=timezone.now()
        )
        return Response({'updated_count': updated})


class ShippingRegistryViewSet(viewsets.ModelViewSet):
    """
    ViewSet для реестра отгрузки
    
    list: Список записей реестра с фильтрацией по ролям
    retrieve: Детальная информация о записи
    create: Создание новой записи в реестре
    update: Обновление записи
    partial_update: Частичное обновление записи
    stats: Статистика по реестру
    """
    serializer_class = ShippingRegistrySerializer
    permission_classes = [ComplaintsAccess]
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    search_fields = ['order_number', 'client_name', 'address', 'contact_person', 'contact_phone']
    ordering_fields = ['created_at', 'planned_shipping_date', 'delivery_status']
    ordering = ['-created_at']
    filterset_fields = {
        'order_type': ['exact'], 'delivery_status': ['exact', 'in'],
        'manager': ['exact'], 'delivery_destination': ['exact'],
    }
    
    def get_queryset(self):
        """
        Фильтрация по ролям согласно логике из views.py
        
        Администратор и Руководитель видят все записи.
        Менеджер видит записи только своего города.
        Сервис-менеджер видит записи только своего города.
        ОР видит все записи.
        """
        user = self.request.user
        
        # Проверка прав доступа согласно @role_required из views.py
        allowed_roles = ['manager', 'service_manager', 'complaint_department', 'admin', 'leader', 'multi_city_leader', 'group_leader']
        if user.role not in allowed_roles:
            from rest_framework.exceptions import PermissionDenied
            raise PermissionDenied("У вас нет прав для доступа к реестру на отгрузку")
        
        queryset = ShippingRegistry.objects.select_related(
            'complaint',
            'manager'
        )
        
        # Фильтрация по городам
        if user.role == 'manager':
            user_city = getattr(user, 'city', None)
            if user_city:
                queryset = queryset.filter(manager__city=user_city)
            else:
                # Если город у менеджера не задан, оставляем только его собственные записи
                queryset = queryset.filter(manager=user)
        elif user.role == 'service_manager':
            user_city = getattr(user, 'city', None)
            if user_city:
                queryset = queryset.filter(manager__city=user_city)
            else:
                # Если город у СМ не задан, не показываем чужие города
                queryset = queryset.none()
        elif user.role == 'multi_city_leader':
            queryset = queryset.filter(
                Q(complaint__isnull=True, manager__city_id__in=user.leadership_city_ids())
                | city_leader_complaints_q(user, 'complaint__')
            )
        elif user.role == 'group_leader':
            # Руководитель группы — записи менеджеров своих салонов
            queryset = queryset.filter(manager__salon_id__in=user.managed_salon_ids())
        # admin/leader/service_manager/complaint_department - без дополнительной фильтрации
        
        exclude_delivered = self.request.query_params.get('exclude_delivered')
        # Если «Доставлено» выбрано в фильтре статусов явно — не прячем его
        if exclude_delivered in ('true', '1', 'True') and 'delivered' not in _requested(self.request, 'delivery_status'):
            queryset = queryset.exclude(delivery_status='delivered')
        
        return queryset
    
    @action(detail=False, methods=['get'])
    def stats(self, request):
        """
        Статистика по реестру на отгрузку
        
        Возвращает:
        - total: Всего записей
        - pending: Ожидает отгрузки
        - in_transit: В пути
        - delivered: Доставлено
        - complaints: Рекламации
        """
        queryset = self.filter_queryset(self.get_queryset())
        
        stats = {
            'total': queryset.count(),
            'pending': queryset.filter(delivery_status='pending').count(),
            'in_transit': queryset.filter(delivery_status='in_transit').count(),
            'delivered': queryset.filter(delivery_status='delivered').count(),
            'complaints': queryset.filter(order_type='complaint').count(),
        }
        
        return Response(stats)


class ReturnRegistryViewSet(viewsets.ModelViewSet):
    """
    ViewSet для реестра на возврат товара на фабрику

    list: Список записей реестра с фильтрацией по ролям
    retrieve: Детальная информация о записи
    update/partial_update: Обновление записи (статус, фактическая дата, комментарии)
    stats: Статистика по реестру
    """
    serializer_class = ReturnRegistrySerializer
    permission_classes = [ComplaintsAccess]
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    search_fields = ['order_number', 'client_name', 'product_name']
    ordering_fields = ['created_at', 'planned_return_date', 'return_status']
    ordering = ['-created_at']
    filterset_fields = {'return_status': ['exact', 'in'], 'manager': ['exact']}

    def get_queryset(self):
        """
        Администратор, Руководитель и ОР видят все записи.
        Менеджер и Сервис-менеджер видят записи только своего города.
        """
        user = self.request.user

        allowed_roles = ['manager', 'service_manager', 'complaint_department', 'admin', 'leader', 'multi_city_leader', 'group_leader']
        if user.role not in allowed_roles:
            from rest_framework.exceptions import PermissionDenied
            raise PermissionDenied("У вас нет прав для доступа к реестру на возврат")

        queryset = ReturnRegistry.objects.select_related(
            'complaint',
            'manager'
        )

        if user.role in ['manager', 'service_manager']:
            user_city = getattr(user, 'city', None)
            if user_city:
                queryset = queryset.filter(manager__city=user_city)
            elif user.role == 'manager':
                queryset = queryset.filter(manager=user)
            else:
                queryset = queryset.none()
        elif user.role == 'multi_city_leader':
            queryset = queryset.filter(
                Q(complaint__isnull=True, manager__city_id__in=user.leadership_city_ids())
                | city_leader_complaints_q(user, 'complaint__')
            )
        elif user.role == 'group_leader':
            # Руководитель группы — записи менеджеров своих салонов
            queryset = queryset.filter(manager__salon_id__in=user.managed_salon_ids())

        exclude_sent = self.request.query_params.get('exclude_sent')
        if exclude_sent in ('true', '1', 'True') and 'sent' not in _requested(self.request, 'return_status'):
            queryset = queryset.exclude(return_status='sent')

        return queryset

    @action(detail=False, methods=['get'])
    def stats(self, request):
        """Статистика по реестру на возврат"""
        queryset = self.filter_queryset(self.get_queryset())

        stats = {
            'total': queryset.count(),
            'pending': queryset.filter(return_status='pending').count(),
            'sent': queryset.filter(return_status='sent').count(),
        }

        return Response(stats)


class ProductionSiteViewSet(viewsets.ReadOnlyModelViewSet):
    """ViewSet для производственных площадок"""
    queryset = ProductionSite.objects.filter(is_active=True)
    serializer_class = ProductionSiteSerializer
    permission_classes = [IsAuthenticated]
    filter_backends = [SearchFilter]
    search_fields = ['name', 'address']


class ComplaintReasonViewSet(viewsets.ReadOnlyModelViewSet):
    """ViewSet для причин рекламаций"""
    queryset = ComplaintReason.objects.filter(is_active=True)
    serializer_class = ComplaintReasonSerializer
    permission_classes = [IsAuthenticated]
    filter_backends = [SearchFilter, OrderingFilter]
    search_fields = ['name', 'description']
    ordering_fields = ['order', 'name']
    ordering = ['order', 'name']


def _user_has_complaint_access(user, complaint):
    """Проверка доступа пользователя к рекламации (для DefectiveProduct, Attachment и т.д.)"""
    if user.role == 'multi_city_leader':
        return Complaint.objects.filter(pk=complaint.pk).filter(city_leader_complaints_q(user)).exists()
    if user.role in ['admin', 'leader'] or getattr(user, 'is_staff', False) or getattr(user, 'is_superuser', False):
        return True
    if user.role == 'group_leader':
        return Complaint.objects.filter(pk=complaint.pk).filter(group_leader_complaints_q(user)).exists()
    if user.combines_service_roles:
        return Complaint.objects.filter(pk=complaint.pk).filter(salon_complaints_q(user)).exists()
    if complaint.initiator == user or complaint.recipient == user or complaint.manager == user:
        return True
    if complaint.installer_assigned == user:
        return True
    if user.role == 'manager':
        return _manager_has_complaint_access(user, complaint)
    if user.role == 'complaint_department' and complaint.complaint_type == 'factory':
        return True
    if user.role == 'service_manager':
        initiator_city = getattr(complaint.initiator, 'city', None)
        user_city = getattr(user, 'city', None)
        if user_city and initiator_city == user_city:
            return True
        if not user_city:
            return True
    return False


class ComplaintRelatedViewSet(viewsets.ModelViewSet):
    def combined_service_scope(self, queryset):
        user = self.request.user
        if user.role == 'multi_city_leader':
            return queryset.filter(city_leader_complaints_q(user, 'complaint__'))
        if not user.combines_service_roles:
            return queryset
        complaints = Complaint.objects.filter(salon_complaints_q(user))
        return queryset.filter(complaint_id__in=complaints.values('pk'))

    def check_combined_service_target(self, serializer):
        user = self.request.user
        complaint = serializer.validated_data.get('complaint')
        if (user.combines_service_roles or user.role == 'multi_city_leader') and complaint and not _user_has_complaint_access(user, complaint):
            raise PermissionDenied('У вас нет доступа к этой рекламации.')

    def perform_create(self, serializer):
        self.check_combined_service_target(serializer)
        super().perform_create(serializer)

    def perform_update(self, serializer):
        self.check_combined_service_target(serializer)
        super().perform_update(serializer)


class DefectiveProductViewSet(ComplaintRelatedViewSet):
    """ViewSet для бракованных изделий"""
    serializer_class = DefectiveProductSerializer
    permission_classes = [ComplaintsAccess]
    allow_measurement_only_creation = True
    
    def get_queryset(self):
        """Фильтрация по рекламации"""
        complaint_id = self.request.query_params.get('complaint')
        queryset = DefectiveProduct.objects.select_related('complaint', 'complaint__initiator')
        
        if complaint_id:
            queryset = queryset.filter(complaint_id=complaint_id)
        
        return self.combined_service_scope(queryset)

    def _check_complaint_access(self, complaint):
        from rest_framework.exceptions import PermissionDenied
        if not _user_has_complaint_access(self.request.user, complaint):
            raise PermissionDenied("У вас нет доступа к этой рекламации")

    def perform_create(self, serializer):
        complaint = serializer.validated_data['complaint']
        user = self.request.user
        if user.measurements_only and (complaint.initiator_id != user.pk or complaint.status != ComplaintStatus.NEW):
            raise PermissionDenied('Можно добавить изделие только в свою новую рекламацию.')
        self._check_complaint_access(complaint)
        serializer.save()

    def perform_update(self, serializer):
        complaint = serializer.instance.complaint
        self._check_complaint_access(complaint)
        super().perform_update(serializer)

    def perform_destroy(self, instance):
        self._check_complaint_access(instance.complaint)
        instance.delete()


class ComplaintAttachmentViewSet(ComplaintRelatedViewSet):
    """ViewSet для вложений рекламаций"""
    serializer_class = ComplaintAttachmentSerializer
    permission_classes = [ComplaintsAccess]
    
    def get_queryset(self):
        """Фильтрация по рекламации"""
        complaint_id = self.request.query_params.get('complaint')
        queryset = ComplaintAttachment.objects.all()
        
        if complaint_id:
            queryset = queryset.filter(complaint_id=complaint_id)
        
        return self.combined_service_scope(queryset)
    
    def get_serializer_context(self):
        """Добавление request в контекст"""
        context = super().get_serializer_context()
        context['request'] = self.request
        return context


class ComplaintCommentViewSet(ComplaintRelatedViewSet):
    """ViewSet для комментариев к рекламациям"""
    serializer_class = ComplaintCommentSerializer
    permission_classes = [ComplaintsAccess]
    filter_backends = [OrderingFilter]
    ordering_fields = ['created_at']
    ordering = ['created_at']
    
    def get_queryset(self):
        """Фильтрация по рекламации"""
        complaint_id = self.request.query_params.get('complaint')
        queryset = ComplaintComment.objects.select_related('author')
        
        if complaint_id:
            queryset = queryset.filter(complaint_id=complaint_id)
        
        return self.combined_service_scope(queryset)
    
    def perform_create(self, serializer):
        """Автоматическая установка автора"""
        self.check_combined_service_target(serializer)
        serializer.save(author=self.request.user)


class DashboardStatsView(APIView):
    """API для получения статистики для дашборда"""
    permission_classes = [ComplaintsAccess]
    
    def get(self, request):
        """Получение статистики по задачам для текущего пользователя"""
        user = request.user
        stats = []
        
        completed_statuses = {
            ComplaintStatus.COMPLETED,
            ComplaintStatus.RESOLVED,
            ComplaintStatus.CLOSED,
        }
        active_statuses = [choice[0] for choice in ComplaintStatus.choices if choice[0] not in completed_statuses]
        sm_overdue_filter = (
            Q(status='sm_response_overdue') |
            Q(status='factory_approved', sm_response_deadline__lt=timezone.now())
        )
        
        def add_stat(key, label, query, url_param=None):
            scope = salon_complaints_q(user) if user.combines_service_roles else Q()
            count = Complaint.objects.filter(scope & query).values('pk').distinct().count()
            # Формируем URL для фронтенда
            if user.role == 'installer':
                # Для монтажника используем страницу задач с параметром filter
                if url_param:
                    url = f'/installer/planning?filter={url_param}'
                else:
                    url = '/installer/planning'  # Для "В работе" без фильтра
            else:
                # Для остальных ролей используем my_tasks
                url = f'/complaints?my_tasks={key}'
            
            stats.append({
                'key': key,
                'label': label,
                'count': count,
                'url_param': url_param,
                'url': url,
            })
        
        if user.role == 'installer':
            # Базовый фильтр для монтажника
            installer_base_filter = Q(installer_assigned=user) | Q(additional_visits__installer=user) | Q(initiator=user)
            
            add_stat(
                'in_work',
                'В работе',
                installer_base_filter & Q(status__in=active_statuses),
                url_param=None
            )
            add_stat(
                'needs_planning',
                'Требуют планирования',
                installer_base_filter & Q(status__in=['waiting_installer_date', 'needs_planning', 'installer_not_planned', 'installer_overdue']),
                url_param='needs_planning'
            )
            add_stat(
                'planned',
                'Запланированные работы',
                installer_base_filter & Q(status__in=['installation_planned', 'both_planned']),
                url_param='planned'
            )
            add_stat(
                'completed',
                'Завершено',
                installer_base_filter & Q(status__in=['under_sm_review', 'completed']),
                url_param='completed'
            )
        elif user.role == 'manager':
            # Для менеджера применяем фильтр по городу
            user_city = getattr(user, 'city', None)
            if user_city and not user.combines_service_roles:
                city_filter = Q(initiator__city=user_city)
            else:
                city_filter = Q()
            
            base_filter = city_filter & ~Q(status__in=['closed', 'completed', 'resolved'])
            
            add_stat(
                'total',
                'Всего',
                base_filter,
                url_param=None
            )
            add_stat(
                'new',
                'Новые',
                base_filter & Q(status='new'),
                url_param=None
            )
            add_stat(
                'in_work',
                'В работе',
                Q(status__in=active_statuses) & (
                    Q() if user.combines_service_roles else (Q(manager=user) | Q(initiator=user) | Q(recipient=user)) & city_filter
                ),
            )
            add_stat(
                'in_progress',
                'Нужно запустить в производство',
                Q(manager=user, status='in_progress') & city_filter
            )
            add_stat(
                'on_warehouse',
                'Готово к отгрузке',
                Q(manager=user, status='on_warehouse') & city_filter
            )
            add_stat(
                'shipping_overdue',
                'Отгрузка просрочена',
                Q(manager=user, status='shipping_overdue') & city_filter
            )
            add_stat(
                'return_required',
                'Отправить товар на фабрику',
                Q(manager=user, return_required=True, return_planned_date__isnull=True)
                & ~Q(status__in=['closed', 'completed', 'resolved'])
            )
            if user.combines_service_roles:
                add_stat('review', 'Ожидают проверки', Q(status__in=['under_sm_review', 'factory_approved', 'factory_rejected']))
                add_stat('overdue', 'Просроченные ответы', sm_overdue_filter)
                add_stat('plan_installation', 'Запланировать монтаж', Q(status='shipping_planned'))
        elif user.role == 'service_manager':
            # Для СМ применяем фильтр: рекламации из его города ИЛИ созданные им
            user_city = getattr(user, 'city', None)
            if user_city:
                city_filter = Q(initiator__city=user_city)
                personal_filter = Q(initiator=user)
                base_filter = city_filter | personal_filter
            else:
                base_filter = Q(initiator=user)
            
            base_filter_active = base_filter & ~Q(status__in=['closed', 'completed', 'resolved'])
            
            add_stat(
                'in_work',
                'В работе',
                base_filter_active & Q(status__in=active_statuses)
            )
            add_stat(
                'new',
                'Новые рекламации',
                base_filter_active & Q(status='new')
            )
            add_stat(
                'review',
                'Ожидают проверки',
                base_filter_active & Q(status__in=['under_sm_review', 'factory_approved', 'factory_rejected'])
            )
            add_stat(
                'overdue',
                'Просроченные ответы',
                base_filter_active & sm_overdue_filter
            )
            add_stat(
                'plan_installation',
                'Запланировать монтаж',
                base_filter_active & Q(status='shipping_planned')
            )
        elif user.role == 'complaint_department':
            add_stat(
                'in_work',
                'В работе',
                Q(complaint_type='factory', status__in=active_statuses)
            )
            add_stat(
                'pending',
                'Ожидают ответа',
                Q(complaint_type='factory', status='sent')
            )
            add_stat(
                'overdue',
                'Просрочен ответ',
                Q(complaint_type='factory', status='factory_response_overdue')
            )
            add_stat(
                'production_review',
                'На рассмотрении у производства',
                Q(complaint_type='factory', status='production_review')
            )
            add_stat(
                'production_overdue',
                'Просроченные рекламации',
                Q(complaint_type='factory', status='production_review',
                  production_review_deadline__lt=timezone.localdate())
            )
            add_stat(
                'moscow_service_overdue',
                'Просрочка сервиса Москва',
                Q(complaint_type='factory') & (
                    Q(status='moscow_service_overdue') |
                    Q(status='moscow_service', moscow_service_deadline__lt=timezone.now())
                )
            )
        elif user.role in ('leader', 'multi_city_leader', 'group_leader'):
            if user.role == 'group_leader':
                # Руководитель группы — рекламации своих салонов
                leader_city_filter = group_leader_complaints_q(user)
            elif user.role == 'multi_city_leader':
                leader_city_filter = city_leader_complaints_q(user)
            elif getattr(user, 'city', None):
                leader_city_filter = Q(initiator__city=user.city)
            else:
                # Если у руководителя не задан город, не показываем чужие города
                leader_city_filter = Q(pk__in=[])

            add_stat(
                'in_work',
                'Все в работе',
                Q(status__in=active_statuses) & leader_city_filter
            )
            add_stat(
                'new',
                'Новые рекламации',
                Q(status='new') & leader_city_filter
            )
            add_stat(
                'factory_overdue',
                'Ответ фабрики просрочен',
                Q(status='factory_response_overdue') & leader_city_filter
            )
            add_stat(
                'shipping_overdue',
                'Отгрузка просрочена',
                Q(status='shipping_overdue') & leader_city_filter
            )
            add_stat(
                'sm_overdue',
                'Ответ СМ просрочен',
                sm_overdue_filter & leader_city_filter
            )
        elif user.role == 'admin':
            add_stat(
                'in_work',
                'Все в работе',
                Q(status__in=active_statuses)
            )
            add_stat(
                'new',
                'Новые рекламации',
                Q(status='new')
            )
            add_stat(
                'factory_overdue',
                'Ответ фабрики просрочен',
                Q(status='factory_response_overdue')
            )
            add_stat(
                'shipping_overdue',
                'Отгрузка просрочена',
                Q(status='shipping_overdue')
            )
            add_stat(
                'sm_overdue',
                'Ответ СМ просрочен',
                sm_overdue_filter
            )
        
        return Response({'stats': stats})
