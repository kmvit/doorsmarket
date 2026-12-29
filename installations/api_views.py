from rest_framework import mixins, permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.filters import OrderingFilter
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response
from rest_framework_simplejwt.authentication import JWTAuthentication
from django.db import transaction
from django.db.models import Q

from marketingdoors.search import NumberAwareSearchFilter
from orders.api_views import apply_people_filters, get_orders_queryset_for_user, requested_ids, requested_statuses
from orders.models import ActivityKind

from . import services
from .complaint_work import current_assignment
from . import sms
from .access import (
    can_unassign_installation, CREATE_ROLES, INSTALLER_FILE_KINDS, INSTALLER_ROLE, READY_ROLES,
    deletable_installations, with_management_info,
    can_schedule_installations, can_see_installations, installations_for_user, is_installer_of, manager_installations_scope,
)
from .models import (
    CLOSED_INSTALLATION_STATUSES, RATING_FIELDS, ActReview, EventKind, Installation, InstallationFile,
    InstallationStatus, InstallationVisit, InstallerCalendarBlock, InstallationFileKind,
)
from .serializers import (
    EDITABLE_FIELDS, InstallationDetailSerializer, InstallationEventSerializer,
    InstallationFileSerializer, InstallationListSerializer, InstallationWriteSerializer, InstallerAssignmentSerializer,
    ScheduleVisitSerializer, StaffSerializer, rating_scores,
)

# Папки списка монтажей (плитки на главной). Порядок — порядок показа.
INSTALLATION_FOLDERS = [
    ('to_assign', 'Назначить монтаж'),
    ('planned', 'Запланирован'),
    ('not_ready', 'Не готов к монтажу'),
    ('reschedule_requested', 'Перенос даты? Подтвердить'),
    ('awaiting_signature', 'Ожидает подписи клиента'),
    ('act_review', 'Проверить акт клиента'),
    (InstallationStatus.PARTIALLY_DONE, InstallationStatus.PARTIALLY_DONE.label),
    (InstallationStatus.IRRELEVANT, 'Неактуальные'),
]

# Монтаж в работе у монтажника: запланирован или ждёт подписи клиента
WORK_STATUSES = (InstallationStatus.PLANNED, InstallationStatus.AWAITING_SIGNATURE)


def apply_installation_folder(qs, folder):
    if folder == 'to_assign':
        return qs.filter(status=InstallationStatus.NOT_PLANNED)
    if folder in (InstallationStatus.PARTIALLY_DONE, InstallationStatus.IRRELEVANT):
        return qs.filter(status=folder)
    if folder == 'planned':
        return qs.filter(status=InstallationStatus.PLANNED)
    if folder == 'not_ready':
        return qs.filter(status=InstallationStatus.NOT_READY)
    if folder == 'awaiting_signature':
        return qs.filter(status=InstallationStatus.AWAITING_SIGNATURE)
    if folder == 'act_review':
        return qs.filter(
            status=InstallationStatus.AWAITING_SIGNATURE, files__review_status=ActReview.PENDING,
        ).distinct()
    if folder == 'reschedule_requested':
        return qs.filter(
            status=InstallationStatus.PLANNED, visits__reschedule_requested_at__isnull=False,
        ).distinct()
    return qs


def _parse_date(value):
    from datetime import date
    try:
        return date.fromisoformat(str(value or ''))
    except ValueError:
        return None


def _ids(value):
    if isinstance(value, (list, tuple)):
        items = value
    else:
        items = str(value or '').split(',')
    return [int(v) for v in items if str(v).strip().isdigit()]


def _forbidden(message):
    return Response({'detail': message}, status=status.HTTP_403_FORBIDDEN)


def _bad(message):
    return Response({'detail': message}, status=status.HTTP_400_BAD_REQUEST)


def _busy_schedule_row(row, index):
    return {
        'id': f'busy-{index}', 'kind': 'busy', 'installation_id': None, 'order': None,
        'date_from': row['date_from'], 'date_to': row['date_to'], 'installers': row['installers'],
        'status': InstallationStatus.PLANNED, 'status_display': 'Занято',
        'client_name': 'Занято', 'address': '', 'work_description': '', 'contact_name': '', 'contact_phone': '',
    }


class CanSeeInstallations(permissions.BasePermission):
    message = 'Список монтажей вам недоступен.'

    def has_permission(self, request, view):
        return can_see_installations(request.user)


def _bool_param(value):
    if value in ('true', '1'):
        return True
    if value in ('false', '0'):
        return False
    return None


def _order_for(user, order_id, *, lock=False):
    """Заказ, по которому пользователь может оформить монтаж, или None."""
    if not str(order_id or '').isdigit():
        return None
    qs = get_orders_queryset_for_user(user).filter(id=order_id)
    if lock:
        qs = qs.select_for_update(of=('self',))
    return qs.first()


class InstallationViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin,
                          mixins.CreateModelMixin, mixins.UpdateModelMixin,
                          viewsets.GenericViewSet):
    """
    Список монтажей — общий на город. Оформляет монтаж менеджер (из заказа или
    из списка), правят все пользователи города, кроме монтажников, пока монтаж
    не завершён.
    """
    permission_classes = [permissions.IsAuthenticated, CanSeeInstallations]
    parser_classes = [MultiPartParser, FormParser, JSONParser]
    filter_backends = [NumberAwareSearchFilter, OrderingFilter]
    # id — номер монтажа, order__id — номер заказа: ищут по обоим «#123»
    search_fields = [
        'id', 'order__id', 'order__client_name', 'order__address', 'order__kp_number',
        'contact_name', 'contact_phone',
    ]
    ordering_fields = ['created_at', 'planned_delivery_date', 'status']
    ordering = ['-created_at']

    def get_queryset(self):
        request = self.request
        complaint_actions = {
            'installer_call_failed', 'complete', 'complete_partial',
            'send_act_to_client', 'approve_act', 'reject_act', 'send_to_payment',
        }
        qs = installations_for_user(request.user, include_complaint_work=self.action in complaint_actions)
        if self.action in ('list', 'retrieve'):
            qs = with_management_info(qs, request.user)
        if self.action == 'destroy':
            qs = manager_installations_scope(qs, request.user)
        if self.action in ('assign', 'unassign', 'repeat', 'mark_irrelevant', 'destroy'):
            return qs.filter(order__isnull=False).select_for_update(of=('self', 'order'))
        if self.action != 'list':
            return qs
        params = request.query_params
        if (order_id := params.get('order')) and order_id.isdigit():
            qs = qs.filter(order_id=order_id)
        statuses = requested_statuses(request)
        if statuses:
            qs = qs.filter(status__in=statuses)
        # «Кроме выполненных» — по умолчанию в списке; явный выбор закрытого
        # статуса в фильтре важнее, иначе он всегда давал бы пустой список
        if (params.get('exclude_closed') == 'true' and params.get('folder') != InstallationStatus.IRRELEVANT
                and not statuses & set(CLOSED_INSTALLATION_STATUSES)):
            qs = qs.exclude(status__in=CLOSED_INSTALLATION_STATUSES)
        is_paid = _bool_param(params.get('is_paid'))
        if is_paid is not None:
            qs = qs.filter(is_paid=is_paid)
        if params.get('mine') == 'true':
            qs = qs.filter(order__manager=request.user)
        qs = apply_installation_folder(qs, params.get('folder'))
        return apply_people_filters(qs, request, order_path='order__')

    def get_serializer_class(self):
        if self.action == 'list':
            return InstallationListSerializer
        if self.action in ('create', 'update', 'partial_update'):
            return InstallationWriteSerializer
        return InstallationDetailSerializer

    def _detail(self, inst):
        # Перечитываем с prefetch — в ответе пакет документов уже с новыми файлами
        qs = installations_for_user(self.request.user, include_complaint_work=bool(inst.complaint_id))
        inst = with_management_info(qs, self.request.user).get(pk=inst.pk)
        return InstallationDetailSerializer(inst, context=self.get_serializer_context()).data

    @transaction.atomic
    def destroy(self, request, *args, **kwargs):
        if request.user.role != 'manager':
            return _forbidden('Удалять монтаж может менеджер заказа или его салона.')
        inst = self.get_object()
        if not deletable_installations(request.user).filter(pk=inst.pk).exists():
            return Response({'detail': 'Удалить можно только открытый монтаж до первого назначения.'},
                            status=status.HTTP_409_CONFLICT)
        order, installation_id = inst.order, inst.pk
        inst.delete()
        order.log_activity(ActivityKind.UPDATED, actor=request.user, description=f'Удалён монтаж #{installation_id}',
                           meta={'installation_id': installation_id})
        services.sync_order_status(order, actor=request.user)
        return Response(status=status.HTTP_204_NO_CONTENT)

    @transaction.atomic
    def create(self, request, *args, **kwargs):
        if request.user.role not in CREATE_ROLES:
            return Response({'detail': 'Монтаж оформляет менеджер.'}, status=status.HTTP_403_FORBIDDEN)
        order = _order_for(request.user, request.data.get('order'), lock='repeat_from' not in request.data)
        if order is None:
            return Response({'order': ['Заказ не найден.']}, status=status.HTTP_400_BAD_REQUEST)
        if 'repeat_from' in request.data:
            # Старые версии приложения отправляли повторный монтаж в создание.
            source_id = request.data['repeat_from']
            if not str(source_id).isdigit():
                return _bad('Некорректный номер исходного монтажа.')
            source = order.installations.select_related('order').select_for_update(of=('self', 'order')).filter(
                pk=source_id, complaint__isnull=True,
            ).first()
            if source is None:
                return _bad('Исходный монтаж не найден в этом заказе.')
            services.repeat_installation(source, request.user)
            return Response(self._detail(source))
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = {k: v for k, v in serializer.validated_data.items() if k != 'order'}
        address = data.pop('address').strip()

        files_by_kind = {k: request.FILES.getlist(k) for k in services.UPLOAD_KINDS}
        available = {kind for kind, files in files_by_kind.items() if files}
        missing = services.missing_required_files(order, available)
        if missing:
            return Response(
                {'files': [f'Приложите: {", ".join(missing)}.']},
                status=status.HTTP_400_BAD_REQUEST,
            )
        confirmed = _bool_param(str(request.data.get('confirm_additional')).lower())
        if not confirmed and order.installations.filter(complaint__isnull=True).exists():
            return Response(
                {'code': 'installation_already_exists', 'detail': 'Монтаж уже создан. Создать ещё один?'},
                status=status.HTTP_409_CONFLICT,
            )
        order.address = address
        order.save(update_fields=['address', 'updated_at'])
        inst = services.create_installation(
            order=order, data=data, files_by_kind=files_by_kind, actor=request.user,
        )
        return Response(self._detail(inst), status=status.HTTP_201_CREATED)

    def update(self, request, *args, **kwargs):
        if request.user.role == INSTALLER_ROLE:
            return _forbidden('Монтаж правят менеджер и сервис-менеджер.')
        inst = self.get_object()
        if inst.is_closed:
            return Response(
                {'detail': f'Монтаж в статусе «{inst.get_status_display()}» — правки закрыты.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        partial = kwargs.pop('partial', False)
        serializer = self.get_serializer(inst, data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        if 'address' in serializer.validated_data:
            inst.order.address = serializer.validated_data.pop('address').strip()
            inst.order.save(update_fields=['address', 'updated_at'])
        before = {f: getattr(inst, f) for f in EDITABLE_FIELDS}
        for field, value in serializer.validated_data.items():
            if field in EDITABLE_FIELDS:
                setattr(inst, field, value)
        changed = [f for f in EDITABLE_FIELDS if getattr(inst, f) != before[f]]
        if changed:
            inst.save(update_fields=[*changed, 'updated_at'])
            labels = [str(inst._meta.get_field(f).verbose_name) for f in changed]
            inst.log(
                EventKind.UPDATED, actor=request.user,
                description='Изменено: ' + ', '.join(labels),
                meta={'fields': changed},
            )
        return Response(self._detail(inst))

    @action(detail=True, methods=['get'])
    def events(self, request, pk=None):
        inst = self.get_object()
        return Response(InstallationEventSerializer(inst.events.select_related('actor'), many=True).data)

    @action(detail=False, methods=['get'])
    def prefill(self, request):
        """Данные заказа для формы оформления: ?order=ID."""
        order = _order_for(request.user, request.query_params.get('order'))
        if order is None:
            return Response({'detail': 'Заказ не найден.'}, status=status.HTTP_404_NOT_FOUND)
        return Response(services.prefill(order))

    @action(detail=False, methods=['post'], url_path='set_not_needed')
    def set_not_needed(self, request):
        """
        «Монтаж не нужен» по заказу и отмена этого решения.
        Тело: {order, not_needed: true|false}.
        """
        if request.user.role not in CREATE_ROLES:
            return Response({'detail': 'Это решает менеджер.'}, status=status.HTTP_403_FORBIDDEN)
        order = _order_for(request.user, request.data.get('order'))
        if order is None:
            return Response({'order': ['Заказ не найден.']}, status=status.HTTP_400_BAD_REQUEST)
        not_needed = _bool_param(str(request.data.get('not_needed')).lower())
        if not_needed is None:
            return Response({'not_needed': ['Укажите true или false.']}, status=status.HTTP_400_BAD_REQUEST)
        if not_needed and order.installations.filter(complaint__isnull=True).exists():
            return Response(
                {'detail': 'По заказу уже оформлен монтаж.'}, status=status.HTTP_400_BAD_REQUEST,
            )
        services.set_installation_not_needed(order, not_needed, request.user)
        return Response({'order': order.id, 'installation_not_needed_at': order.installation_not_needed_at})


    # ---------- Этап 2: распределение по монтажникам ----------

    @action(detail=False, methods=['get'], url_path='folder_counts')
    def folder_counts(self, request):
        """Счётчики папок монтажей для главной. ?mine=true — монтажи по своим заказам."""
        from .complaints import complaint_installations

        base = installations_for_user(request.user)
        if request.query_params.get('mine') == 'true':
            base = base.filter(order__manager=request.user)
        complaint_count = complaint_installations(
            request.user, {'folder': 'to_assign', 'mine': request.query_params.get('mine')},
        ).count()
        return Response([
            {
                'folder': folder, 'label': label,
                'count': apply_installation_folder(base, folder).count()
                + (complaint_count if folder == 'to_assign' else 0),
            }
            for folder, label in INSTALLATION_FOLDERS
        ])

    def _installers_qs(self, request):
        from django.contrib.auth import get_user_model
        from orders.serializers import user_city_id
        qs = get_user_model().objects.filter(role='installer', is_active=True).select_related('city')
        if request.user.role == INSTALLER_ROLE:
            return qs.filter(id=request.user.id)
        if request.user.role == 'admin':
            city = request.query_params.get('city')
            return qs.filter(city_id=city) if str(city or '').isdigit() else qs
        if request.user.role == 'multi_city_leader':
            return qs.filter(city_id__in=request.user.leadership_city_ids())
        if request.user.role == 'group_leader':
            return qs.filter(city__salons__id__in=request.user.managed_salon_ids()).distinct()
        if request.user.combines_service_roles and request.user.salon_id:
            return qs.filter(city_id=request.user.salon.city_id)
        return qs.filter(city_id=user_city_id(request.user))

    @action(detail=False, methods=['get'])
    def installers(self, request):
        """Монтажники города — для вкладки «Монтажники» и выбора при назначении."""
        qs = self._installers_qs(request).order_by('first_name', 'last_name', 'username')
        return Response([
            {**StaffSerializer(u).data, 'city': u.city_id, 'city_name': u.city.name if u.city else ''}
            for u in qs
        ])

    @action(detail=False, methods=['post'], url_path='calendar-blocks')
    @transaction.atomic
    def calendar_blocks(self, request):
        own = request.user.role == INSTALLER_ROLE
        if not own and not can_schedule_installations(request.user):
            return Response(status=status.HTTP_403_FORBIDDEN)
        serializer = InstallerAssignmentSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        installer_id = data['installer_id']
        if not self._installers_qs(request).filter(pk=installer_id).exists():
            return Response(status=status.HTTP_403_FORBIDDEN)
        comment = request.data.get('comment', '')
        if not isinstance(comment, str):
            return _bad('Комментарий должен быть текстом.')
        comment = comment.strip()
        if len(comment) > 500:
            return _bad('Комментарий не должен превышать 500 символов.')
        if not own and not comment:
            return _bad('Укажите причину занятости (до 500 символов).')
        start, end = data['date_from'], data['date_to']
        allow_overlap = not own and request.user.can_manage_service
        services.check_calendar_blocks({installer_id: (start, end)}, allow_day_off=allow_overlap)
        if not allow_overlap:
            visits = InstallationVisit.objects.filter(installers=installer_id, installation__complaint__isnull=True).exclude(
                installation__status=InstallationStatus.IRRELEVANT,
            ).filter(
                Q(date_from__lte=end, date_to__gte=start) |
                Q(previous_date_from__lte=end, previous_date_to__gte=start),
            )
            for visit in visits:
                visit_start, visit_end = visit.dates_for(installer_id)
                if visit_start <= end and start <= visit_end:
                    return _bad('На выбранные дни уже назначен монтаж.')
                if (visit.previous_date_from and visit.previous_date_to
                        and (not visit.installer_dates or visit.reschedule_requested_by_id == installer_id)
                        and visit.previous_date_from <= end and start <= visit.previous_date_to):
                    return _bad('Сначала подтвердите перенос монтажа с выбранных дней.')
        from .complaints import scheduled_complaints
        if scheduled_complaints([installer_id], start, end).exists():
            return _bad('На выбранные дни уже назначен выезд по рекламации.')
        block = InstallerCalendarBlock.objects.create(
            **data, kind=InstallerCalendarBlock.Kind.DAY_OFF if own else InstallerCalendarBlock.Kind.OTHER_WORK,
            comment=comment,
        )
        return Response({'id': block.pk}, status=status.HTTP_201_CREATED)

    @action(detail=False, methods=['delete'], url_path=r'calendar-blocks/(?P<block_id>[0-9]+)')
    def remove_calendar_block(self, request, block_id=None):
        own = request.user.role == INSTALLER_ROLE
        if not own and not can_schedule_installations(request.user):
            return Response(status=status.HTTP_403_FORBIDDEN)
        kind = InstallerCalendarBlock.Kind.DAY_OFF if own else InstallerCalendarBlock.Kind.OTHER_WORK
        deleted, _ = InstallerCalendarBlock.objects.filter(
            pk=block_id, installer__in=self._installers_qs(request), kind=kind,
        ).delete()
        return Response(status=status.HTTP_204_NO_CONTENT if deleted else status.HTTP_404_NOT_FOUND)

    @action(detail=False, methods=['get'])
    def schedule(self, request):
        """
        Выезды в графиках монтажников за период: ?installers=1,2&date_from=&date_to=
        (без installers — все монтажники, которых видит пользователь).
        """
        date_from = _parse_date(request.query_params.get('date_from'))
        date_to = _parse_date(request.query_params.get('date_to'))
        if not date_from or not date_to or date_to < date_from:
            return _bad('Укажите период: date_from и date_to (ГГГГ-ММ-ДД).')
        if (date_to - date_from).days > 92:
            return _bad('Период не больше трёх месяцев.')
        installer_ids = set(self._installers_qs(request).values_list('id', flat=True))
        requested = set(_ids(request.query_params.get('installers')))
        if requested:
            installer_ids &= requested
        visits = InstallationVisit.objects.filter(
            installers__in=installer_ids, installation__complaint__isnull=True, date_from__lte=date_to, date_to__gte=date_from,
        ).exclude(installation__status=InstallationStatus.IRRELEVANT).select_related(
            'installation', 'installation__order',
        ).prefetch_related('installers').distinct().order_by('date_from', 'id')
        visible_installations = None
        if request.user.combines_service_roles:
            visible_installations = set(manager_installations_scope(
                Installation.objects.filter(pk__in=visits.order_by().values('installation_id')), request.user,
            ).values_list('pk', flat=True))
        rows = []
        for visit in visits:
            groups = {}
            for installer in visit.installers.all():
                if installer.id not in installer_ids:
                    continue
                start, end = visit.dates_for(installer.id)
                if start <= date_to and end >= date_from:
                    groups.setdefault((start, end), []).append(installer)
            if not groups:
                continue
            row = ScheduleVisitSerializer(visit).data
            for (start, end), installers in groups.items():
                entry = {
                    **row, 'kind': 'installation',
                    'id': f'{visit.id}:{start}:{end}' if visit.installer_dates else visit.id,
                    'date_from': start.isoformat(), 'date_to': end.isoformat(),
                    'installers': StaffSerializer(installers, many=True).data,
                }
                if visible_installations is not None and visit.installation_id not in visible_installations:
                    entry = _busy_schedule_row(entry, len(rows))
                rows.append(entry)
        # Рекламационные выезды — в тех же графиках, выделены цветом на фронте
        from .complaints import complaint_visits
        complaint_rows = complaint_visits(installer_ids, date_from, date_to)
        if request.user.combines_service_roles:
            from projects.access import salon_complaints_q
            from projects.models import Complaint
            visible_complaints = set(Complaint.objects.filter(
                salon_complaints_q(request.user), pk__in=[row['complaint_id'] for row in complaint_rows],
            ).values_list('pk', flat=True))
            for row in complaint_rows:
                rows.append(row if row['complaint_id'] in visible_complaints else _busy_schedule_row(row, len(rows)))
        else:
            rows += complaint_rows
        blocks = InstallerCalendarBlock.objects.filter(
            installer_id__in=installer_ids, date_from__lte=date_to, date_to__gte=date_from,
        ).select_related('installer')
        for block in blocks:
            rows.append({
                'id': f'block-{block.pk}', 'block_id': block.pk, 'kind': block.kind,
                'date_from': block.date_from.isoformat(), 'date_to': block.date_to.isoformat(),
                'installers': [StaffSerializer(block.installer).data], 'installation_id': None, 'order': None,
                'client_name': block.get_kind_display(), 'work_description': block.comment, 'address': '',
                'status': '', 'status_display': block.get_kind_display(), 'contact_name': '', 'contact_phone': '',
            })
        return Response(sorted(rows, key=lambda r: r['date_from']))

    @action(detail=False, methods=['get'])
    def complaints(self, request):
        """Рекламационные монтажи для общего списка (планируются в рекламациях)."""
        from .complaints import complaint_installations, complaint_row
        installer_id = request.user.pk if request.user.role == INSTALLER_ROLE else None
        rows = complaint_installations(request.user, request.query_params)
        return Response([complaint_row(c, installer_id) for c in rows])

    @action(detail=True, methods=['post'])
    @transaction.atomic
    def repeat(self, request, pk=None):
        if request.user.role not in CREATE_ROLES:
            return _forbidden('Повторный выезд оформляет менеджер.')
        inst = self.get_object()
        if _order_for(request.user, inst.order_id) is None:
            return _forbidden('Повторный выезд оформляется по доступному заказу.')
        services.repeat_installation(inst, request.user)
        return Response(self._detail(inst))

    @action(detail=True, methods=['post'])
    @transaction.atomic
    def assign(self, request, pk=None):
        """СМ назначает монтаж: assignments с периодом каждого монтажника или общий период."""
        if not can_schedule_installations(request.user):
            return _forbidden(
                f'Назначать монтажи может сервис-менеджер. Текущий запрос распознан как '
                f'«{request.user.get_role_display()}» ({request.user.role}), аккаунт {request.user.username}.'
            )
        inst = self.get_object()
        allowed = (InstallationStatus.NOT_PLANNED, InstallationStatus.PLANNED, InstallationStatus.PARTIALLY_DONE)
        if inst.status not in allowed:
            return _bad(f'Монтаж в статусе «{inst.get_status_display()}» назначить нельзя.')
        if 'assignments' in request.data:
            assignments = InstallerAssignmentSerializer(data=request.data['assignments'], many=True, allow_empty=False)
            assignments.is_valid(raise_exception=True)
            periods = {
                row['installer_id']: (row['date_from'], row['date_to'])
                for row in assignments.validated_data
            }
            if len(periods) != len(assignments.validated_data):
                return _bad('Укажите один период для каждого монтажника.')
        else:
            date_from = _parse_date(request.data.get('date_from'))
            date_to = _parse_date(request.data.get('date_to')) or date_from
            if not date_from:
                return _bad('Укажите дату монтажа.')
            if date_to < date_from:
                return _bad('Дата окончания раньше даты начала.')
            periods = {pk: (date_from, date_to) for pk in _ids(request.data.get('installers'))}
        installers = list(services.city_installers(inst.order.salon.city_id).filter(id__in=periods))
        if not installers or len(installers) != len(periods):
            return _bad('Выберите монтажников города, где монтаж.')
        services.assign(
            inst, installers=installers, periods=periods, actor=request.user,
            individual_dates='assignments' in request.data,
        )
        return Response(self._detail(inst))

    @action(detail=True, methods=['post'])
    @transaction.atomic
    def unassign(self, request, pk=None):
        inst = self.get_object()
        if not can_unassign_installation(request.user, inst):
            return _forbidden('Для снятия монтажа с графика нужны права сервис-менеджера.')
        if inst.status != InstallationStatus.PLANNED:
            return _bad('Монтаж не стоит в графике.')
        services.unassign(inst, request.user)
        return Response(self._detail(inst))

    @action(detail=True, methods=['post'], url_path='not_ready')
    def not_ready(self, request, pk=None):
        if not can_schedule_installations(request.user):
            return _forbidden('Отмечает сервис-менеджер.')
        inst = self.get_object()
        if inst.status not in (InstallationStatus.NOT_PLANNED, InstallationStatus.PLANNED,
                               InstallationStatus.PARTIALLY_DONE):
            return _bad(f'Из статуса «{inst.get_status_display()}» — нельзя.')
        services.mark_not_ready(inst, request.user)
        return Response(self._detail(inst))

    @action(detail=True, methods=['post'])
    def ready(self, request, pk=None):
        """«Назначить монтаж»: клиент готов — монтаж снова ждёт назначения СМ."""
        if request.user.role not in READY_ROLES:
            return _forbidden('Недоступно.')
        inst = self.get_object()
        if inst.status != InstallationStatus.NOT_READY:
            return _bad('Монтаж не в статусе «Не готов к монтажу».')
        services.mark_ready(inst, request.user)
        return Response(self._detail(inst))

    @action(detail=True, methods=['post'], url_path='request_irrelevant', url_name='request-irrelevant')
    @transaction.atomic
    def mark_irrelevant(self, request, pk=None):
        if not can_schedule_installations(request.user):
            return _forbidden('Пометить неактуальным может сервис-менеджер.')
        inst = self.get_object()
        if inst.status == InstallationStatus.IRRELEVANT:
            return Response(self._detail(inst))
        if inst.is_closed:
            return _bad('Монтаж уже закрыт.')
        reason = request.data.get('reason', '')
        if not isinstance(reason, str):
            return _bad('Причина должна быть текстом.')
        services.mark_irrelevant(inst, reason.strip()[:500], request.user)
        return Response(self._detail(inst))

    @action(detail=True, methods=['post'], url_path='notify_call_failed')
    def notify_call_failed(self, request, pk=None):
        """СМ не дозвонился до контактного лица — СМС «перезвоните»."""
        if not can_schedule_installations(request.user):
            return _forbidden('Отправляет сервис-менеджер.')
        inst = self.get_object()
        if inst.is_closed:
            return _bad('Монтаж закрыт.')
        if not (inst.contact_phone or inst.work_source.contact_phone):
            return _bad('У контактного лица нет телефона.')
        if not sms.send(inst, sms.call_failed(request.user), actor=request.user, purpose='call_failed'):
            return _bad('Не удалось отправить СМС.')
        return Response(self._detail(inst))


    # ---------- Этап 3: монтажник ----------

    def _installer_or_sm(self, request, inst, *, payment=False):
        """Действие монтажника по текущему выезду (СМ может сделать за него)."""
        if inst.complaint_id:
            if not payment and not current_assignment(inst, inst.complaint):
                return _bad('Назначение изменилось. Откройте форму работ из рекламации.')
            if request.user.role == INSTALLER_ROLE and request.user.pk != inst.complaint.installer_assigned_id:
                return _forbidden('Оформить работу может назначенный монтажник.')
        if can_schedule_installations(request.user) or is_installer_of(request.user, inst):
            return None
        return _forbidden('Это делает монтажник, назначенный на монтаж.')

    @action(detail=True, methods=['post'], url_path='installer_call_failed')
    def installer_call_failed(self, request, pk=None):
        """Монтажник не дозвонился до клиента — СМС «перезвоните монтажнику»."""
        inst = self.get_object()
        if (error := self._installer_or_sm(request, inst)):
            return error
        if inst.status != InstallationStatus.PLANNED:
            return _bad('Монтаж не запланирован.')
        if not (inst.contact_phone or inst.work_source.contact_phone):
            return _bad('У контактного лица нет телефона.')
        if not services.installer_call_failed(inst, request.user):
            return _bad('Не удалось отправить уведомление.')
        return Response(self._detail(inst))

    @action(detail=True, methods=['get'], url_path='reschedule-busy')
    def reschedule_busy(self, request, pk=None):
        inst = self.get_object()
        if (error := self._installer_or_sm(request, inst)):
            return error
        visit = inst.current_visit
        if inst.status != InstallationStatus.PLANNED or not visit:
            return _bad('Монтаж не запланирован.')
        if visit.installer_dates and str(request.user.id) not in visit.installer_dates:
            return _bad('Измените даты монтажников в окне назначения.')
        start = _parse_date(request.query_params.get('date_from'))
        end = _parse_date(request.query_params.get('date_to'))
        if not start or not end or end < start:
            return _bad('Укажите период.')
        affected = services.reschedule_installers(visit, request.user.pk)
        return Response([
            {'date_from': first.isoformat(), 'date_to': last.isoformat()}
            for first, last in services.busy_periods(visit, affected, start, end)
        ])

    @action(detail=True, methods=['post'])
    @transaction.atomic
    def reschedule(self, request, pk=None):
        """Монтажник переносит дату: {date_from, date_to, reason}. СМ потом подтверждает."""
        inst = self.get_object()
        inst.refresh_from_db(from_queryset=Installation.objects.select_for_update())
        if (error := self._installer_or_sm(request, inst)):
            return error
        if inst.status != InstallationStatus.PLANNED or not inst.current_visit:
            return _bad('Монтаж не запланирован.')
        date_from = _parse_date(request.data.get('date_from'))
        date_to = _parse_date(request.data.get('date_to')) or date_from
        reason = (request.data.get('reason') or '').strip()[:500]
        if not date_from or date_to < date_from:
            return _bad('Укажите новые даты.')
        if not reason:
            return _bad('Укажите причину переноса.')
        visit = inst.current_visit
        if visit.installer_dates and str(request.user.id) not in visit.installer_dates:
            return _bad('Измените даты монтажников в окне назначения.')
        if visit.reschedule_requested_at and visit.reschedule_requested_by_id != request.user.id:
            return _bad('Дождитесь решения по предыдущему переносу.')
        if visit.dates_for(request.user.id) == (date_from, date_to):
            return _bad('Даты не изменились.')
        services.reschedule_by_installer(inst, date_from=date_from, date_to=date_to, reason=reason,
                                         actor=request.user)
        return Response(self._detail(inst))

    def _pending_reschedule(self, request):
        if not can_schedule_installations(request.user):
            return None, _forbidden('Перенос подтверждает сервис-менеджер.')
        inst = self.get_object()
        visit = inst.current_visit
        if inst.status != InstallationStatus.PLANNED or not visit or not visit.reschedule_requested_at:
            return None, _bad('Переноса, ждущего решения, нет.')
        return inst, None

    @action(detail=True, methods=['post'], url_path='confirm_reschedule')
    def confirm_reschedule(self, request, pk=None):
        inst, error = self._pending_reschedule(request)
        if error:
            return error
        services.confirm_reschedule(inst, request.user)
        return Response(self._detail(inst))

    @action(detail=True, methods=['post'], url_path='reject_reschedule')
    def reject_reschedule(self, request, pk=None):
        inst, error = self._pending_reschedule(request)
        if error:
            return error
        services.reject_reschedule(inst, (request.data.get('comment') or '').strip()[:500], request.user)
        return Response(self._detail(inst))

    @transaction.atomic
    def _complete(self, request, partial):
        visible = self.get_object()
        complaint = None
        if visible.complaint_id:
            from projects.models import Complaint
            complaint = Complaint.objects.select_for_update().get(pk=visible.complaint_id)
            if error := complaint.completion_error():
                return _bad(error)
        locked = Installation.objects.select_related('order', 'order__manager')
        if complaint:
            locked = locked.select_for_update(of=('self',))
        else:
            locked = locked.filter(order__isnull=False).select_for_update(of=('self', 'order'))
        inst = locked.get(pk=visible.pk)
        if complaint:
            inst.complaint = complaint
        if (error := self._installer_or_sm(request, inst)):
            return error
        visit_id = request.data.get('visit_id')
        visit = inst.current_visit
        if visit_id is not None and (visit is None or str(visit_id) != str(visit.pk)):
            return _bad('Выезд изменился. Обновите карточку монтажа.')
        reason = request.data.get('reason')
        if (partial and inst.status == InstallationStatus.PARTIALLY_DONE and visit_id is not None
                and inst.events.filter(kind=EventKind.PARTIALLY_COMPLETED,
                                       meta__visit_id=visit.pk, meta__reason=reason).exists()):
            return Response(self._detail(inst))
        if inst.status not in WORK_STATUSES:
            return _bad('Завершить можно запланированный монтаж.')
        if not services.has_current_act(inst):
            if inst.files.filter(visit=inst.current_visit, kind='act', review_status=ActReview.PENDING).exists():
                return _bad('Сначала проверьте подпись в акте, который приложил клиент.')
            return _bad('Сначала прикрепите акт выполненных работ с подписью клиента.')
        services.complete(inst, partial=partial, actor=request.user, reason=reason)
        return Response(self._detail(inst))

    # ---------- Этап 4: акт на подпись клиенту ----------

    @action(detail=True, methods=['post'], url_path='send_act_to_client')
    def send_act_to_client(self, request, pk=None):
        """Работу не приняли: акт без подписи и фото — клиенту по ссылке на подпись."""
        inst = self.get_object()
        if (error := self._installer_or_sm(request, inst)):
            return error
        if inst.status not in WORK_STATUSES:
            return _bad('Монтаж не в работе.')
        if not services.has_unsigned_act(inst):
            return _bad('Сначала приложите акт без подписи клиента.')
        if not (inst.contact_phone or inst.work_source.contact_phone):
            return _bad('У контактного лица нет телефона.')
        services.send_act_to_client(inst, request.user)
        return Response(self._detail(inst))

    def _client_act(self, request, inst):
        if (error := self._installer_or_sm(request, inst)):
            return None, error
        f = inst.files.filter(pk=request.data.get('file') if str(request.data.get('file') or '').isdigit() else None,
                              kind='act', review_status=ActReview.PENDING).first()
        if f is None:
            return None, _bad('Акт, ждущий проверки, не найден.')
        return f, None

    @action(detail=True, methods=['post'], url_path='approve_act')
    def approve_act(self, request, pk=None):
        """Монтажник проверил подпись в акте клиента: {file}."""
        inst = self.get_object()
        f, error = self._client_act(request, inst)
        if error:
            return error
        services.approve_act(f, request.user)
        return Response(self._detail(inst))

    @action(detail=True, methods=['post'], url_path='reject_act')
    def reject_act(self, request, pk=None):
        """Подпись не подтверждена: {file, reason} — клиенту снова уходит ссылка."""
        inst = self.get_object()
        f, error = self._client_act(request, inst)
        if error:
            return error
        reason = (request.data.get('reason') or '').strip()[:300]
        if not reason:
            return _bad('Укажите, что не так с актом — это увидит клиент.')
        services.reject_act(f, reason, request.user)
        return Response(self._detail(inst))

    # ---------- Этап 5: акт на оплату ----------

    @action(detail=True, methods=['post'], url_path='send_to_payment')
    def send_to_payment(self, request, pk=None):
        """Акт выполненных работ бухгалтеру: {estimate} — смета работ."""
        inst = self.get_object()
        if (error := self._installer_or_sm(request, inst, payment=True)):
            return error
        if not services.can_send_work_for_payment(inst):
            return _bad('На оплату отправляют завершённый (или частично завершённый) монтаж.')
        estimate = (request.data.get('estimate') or '').strip()[:5000]
        if not estimate:
            return _bad('Распишите смету работ.')
        try:
            services.send_to_payment(inst, estimate, request.user)
        except services.PaymentEmailError as exc:
            return _bad(str(exc))
        return Response(self._detail(inst))

    @action(detail=True, methods=['post'])
    def complete(self, request, pk=None):
        return self._complete(request, partial=False)

    @action(detail=True, methods=['post'], url_path='complete_partial')
    def complete_partial(self, request, pk=None):
        return self._complete(request, partial=True)


class InstallationFileViewSet(mixins.CreateModelMixin, mixins.DestroyModelMixin,
                              viewsets.GenericViewSet):
    """Файлы пакета документов монтажа: добавить / удалить, пока монтаж не завершён."""
    permission_classes = [permissions.IsAuthenticated, CanSeeInstallations]
    serializer_class = InstallationFileSerializer
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    def get_queryset(self):
        return InstallationFile.objects.filter(
            installation__in=installations_for_user(self.request.user, include_complaint_work=True),
        ).select_related('installation', 'installation__order')

    def create(self, request, *args, **kwargs):
        inst_id = request.data.get('installation')
        inst = installations_for_user(request.user, include_complaint_work=True).filter(
            pk=inst_id if str(inst_id or '').isdigit() else None,
        ).first()
        if inst is None:
            return Response({'installation': ['Монтаж не найден.']}, status=status.HTTP_400_BAD_REQUEST)
        if inst.is_closed:
            return Response({'detail': 'Монтаж закрыт — файлы не меняются.'}, status=status.HTTP_400_BAD_REQUEST)
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        kind = serializer.validated_data['kind']
        if inst.complaint_id:
            visit = inst.current_visit
            requested_visit = request.data.get('visit_id')
            if (kind not in INSTALLER_FILE_KINDS or not current_assignment(inst, inst.complaint)
                    or str(visit.pk) != str(requested_visit)):
                return _bad('Акт и фото прикладывают к текущему выезду по рекламации.')
        if request.user.role == INSTALLER_ROLE and (
            kind not in INSTALLER_FILE_KINDS or not is_installer_of(request.user, inst)
        ):
            return _forbidden('Монтажник прикладывает акт и фото/видео своего монтажа.')
        if kind in INSTALLER_FILE_KINDS and inst.status not in WORK_STATUSES:
            return _bad('Акт и фото результата прикладывают к монтажу в работе.')
        upload = serializer.validated_data['file']
        f = services.add_file(inst, kind=kind, upload=upload, actor=request.user,
                              name=serializer.validated_data.get('name') or upload.name[:255])
        return Response(self.get_serializer(f).data, status=status.HTTP_201_CREATED)

    @transaction.atomic
    def destroy(self, request, *args, **kwargs):
        f = self.get_object()
        inst = f.installation
        if inst.complaint_id and not current_assignment(inst, inst.complaint):
            return _bad('Назначение изменилось. Откройте форму работ из рекламации.')
        if request.user.role == INSTALLER_ROLE and f.uploaded_by_id != request.user.id:
            return _forbidden('Монтажник удаляет только свои файлы.')
        if inst.is_closed:
            return Response({'detail': 'Монтаж закрыт — файлы не меняются.'}, status=status.HTTP_400_BAD_REQUEST)
        # Последний файл обязательного вида не удаляем — пакет должен остаться полным
        if (
            inst.order_id and f.kind in services.required_file_kinds(inst.order)
            and not inst.files.filter(kind=f.kind).exclude(pk=f.pk).exists()
        ):
            return Response(
                {'detail': f'«{f.get_kind_display()}» обязателен: сначала загрузите замену.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        description = f'{f.get_kind_display()}: {f.name}'
        if inst.order_id and f.kind == InstallationFileKind.RESULT:
            inst.order.attachments.filter(
                file=f.file.name, name=services.order_attachment_name(inst, f), order_item__isnull=True,
            ).delete()
        f.delete()
        inst.log(EventKind.FILE_DELETED, actor=request.user, description=description)
        return Response(status=status.HTTP_204_NO_CONTENT)


# ==================== Публичная страница клиента (без входа) ====================

# Что клиент может приложить и какого размера
CLIENT_UPLOAD_TYPES = ('image/', 'application/pdf')
CLIENT_UPLOAD_MAX_BYTES = 25 * 1024 * 1024
CLIENT_UPLOAD_MAX_FILES = 10


class PublicInstallationActView(viewsets.ViewSet):
    """
    Страница подписи акта по короткой ссылке /m/{код}: клиент видит акт и фото
    работ, подтверждает выполнение и прикладывает подписанный акт. Без входа —
    доступ по неугадываемому коду из СМС.
    """
    permission_classes = [permissions.AllowAny]
    # Public link remains usable without login, but a staff JWT is resolved so
    # employees cannot submit a rating while acting through their account.
    authentication_classes = [JWTAuthentication]
    parser_classes = [MultiPartParser, FormParser, JSONParser]
    lookup_field = 'code'
    lookup_value_regex = '[A-Za-z0-9]{4,16}'

    def _get(self, code):
        from django.http import Http404
        inst = Installation.objects.select_related('order').filter(client_code=code).first()
        if inst is None:
            raise Http404('Ссылка не найдена')
        return inst

    def _data(self, inst):
        visit = inst.current_visit
        files = inst.files.filter(visit=visit) if visit else inst.files.none()
        client_acts = files.filter(kind='act', uploaded_by__isnull=True).order_by('-id')
        last = client_acts.first()

        def doc(f):
            return {'id': f.id, 'kind': f.kind, 'kind_display': f.get_kind_display(), 'name': f.name,
                    'file_url': f.file.url}
        return {
            'id': inst.id,
            'kp_number': inst.work_number,
            'address': inst.work_source.address,
            'status': inst.status,
            'status_display': inst.get_status_display(),
            # Подписывать можно, пока монтаж ждёт подписи
            'awaiting_signature': inst.status == InstallationStatus.AWAITING_SIGNATURE,
            'client_confirmed_at': inst.client_confirmed_at,
            'documents': [doc(f) for f in files.filter(kind__in=['act_unsigned', 'result']).order_by('id')],
            'last_upload': {
                'name': last.name, 'review_status': last.review_status, 'review_comment': last.review_comment,
                'created_at': last.created_at,
            } if last else None,
            'signed': services.has_current_act(inst),
            # Оценка: форма открыта после завершения, клиент видит только свои оценки
            'rating_open': not inst.complaint_id and inst.status == InstallationStatus.DONE and not hasattr(inst, 'rating'),
            'rating': rating_scores(inst.rating) if hasattr(inst, 'rating') else None,
            'rating_fields': [{'key': k, 'label': label} for k, label in RATING_FIELDS],
        }

    def retrieve(self, request, code=None):
        return Response(self._data(self._get(code)))

    def _check_open(self, inst):
        if inst.status != InstallationStatus.AWAITING_SIGNATURE or (
            inst.complaint_id and not current_assignment(inst, inst.complaint)
        ):
            return _bad('Акт по этому монтажу уже не ждёт подписи.')
        return None

    @action(detail=True, methods=['post'])
    def confirm(self, request, code=None):
        inst = self._get(code)
        if (error := self._check_open(inst)):
            return error
        services.client_confirm(inst)
        return Response(self._data(inst))

    @action(detail=True, methods=['post'])
    def rate(self, request, code=None):
        """Оценка клиента: {scores: {параметр: 1..5}, comments: {параметр: текст}}."""
        if request.user.is_authenticated:
            return _forbidden('Оценку может отправить только клиент по ссылке из СМС.')
        inst = self._get(code)
        if inst.complaint_id or inst.status != InstallationStatus.DONE:
            return _bad('Оценить можно завершённый монтаж.')
        if hasattr(inst, 'rating'):
            return _bad('Вы уже оценили эту работу. Спасибо!')
        raw_scores = request.data.get('scores') or {}
        raw_comments = request.data.get('comments') or {}
        if not isinstance(raw_scores, dict) or not isinstance(raw_comments, dict):
            return _bad('Неверный формат оценки.')
        scores, comments = {}, {}
        for key, _label in RATING_FIELDS:
            value = raw_scores.get(key)
            if value in (None, ''):
                continue
            if str(value) not in ('1', '2', '3', '4', '5'):
                return _bad('Оценка — от 1 до 5.')
            scores[key] = int(value)
            if (text := str(raw_comments.get(key) or '').strip()):
                comments[key] = text[:1000]
        if not scores.get('overall'):
            return _bad('Поставьте оценку «Общее впечатление».')
        services.submit_rating(inst, scores, comments)
        inst = self._get(code)
        return Response(self._data(inst))

    @action(detail=True, methods=['post'])
    def upload(self, request, code=None):
        inst = self._get(code)
        if (error := self._check_open(inst)):
            return error
        upload = request.FILES.get('file')
        if upload is None:
            return _bad('Приложите фото или скан подписанного акта.')
        if not (upload.content_type or '').startswith(CLIENT_UPLOAD_TYPES):
            return _bad('Подойдёт фото или PDF.')
        if upload.size > CLIENT_UPLOAD_MAX_BYTES:
            return _bad('Файл больше 25 МБ.')
        if inst.files.filter(kind='act', uploaded_by__isnull=True).count() >= CLIENT_UPLOAD_MAX_FILES:
            return _bad('Слишком много файлов — свяжитесь с сервисной службой.')
        services.client_upload_act(inst, upload)
        return Response(self._data(inst))


# ==================== Отчёт по оценкам клиентов ====================

class RatingReportView(viewsets.ViewSet):
    """
    Оценки клиентов за период: в среднем по каждому параметру и в целом, в
    разрезе сотрудника (участники заказа), салона, города или по всем; и
    динамика по месяцам. Видимость — как у списка монтажей.
    GET /installation-ratings/report/?date_from&date_to&group=staff|salon|city|all
    """
    permission_classes = [permissions.IsAuthenticated, CanSeeInstallations]

    @action(detail=False, methods=['get'])
    def report(self, request):
        from collections import defaultdict
        from .models import InstallationRating

        date_from = _parse_date(request.query_params.get('date_from'))
        date_to = _parse_date(request.query_params.get('date_to'))
        group = request.query_params.get('group') or 'all'
        if group not in ('staff', 'salon', 'city', 'all'):
            return _bad('group: staff, salon, city или all.')
        qs = InstallationRating.objects.filter(
            installation__in=installations_for_user(request.user),
        ).select_related('installation__order__salon__city').prefetch_related('participants')
        if date_from:
            qs = qs.filter(created_at__date__gte=date_from)
        if date_to:
            qs = qs.filter(created_at__date__lte=date_to)
        if cities := requested_ids(request, 'city__in'):
            qs = qs.filter(installation__order__salon__city_id__in=cities)
        if salons := requested_ids(request, 'salon__in'):
            qs = qs.filter(installation__order__salon_id__in=salons)
        search = (request.query_params.get('search') or '').strip()
        if search:
            condition = (
                Q(installation__order__client_name__icontains=search)
                | Q(installation__order__kp_number__icontains=search)
                | Q(installation__order__address__icontains=search)
                | Q(installation__order__contact_phone__icontains=search)
                | Q(installation__contact_name__icontains=search)
                | Q(installation__contact_phone__icontains=search)
            )
            order_number = search.removeprefix('№').removeprefix('#').strip()
            if order_number.isdigit():
                condition |= Q(installation__order_id=int(order_number))
                condition |= Q(installation_id=int(order_number))
            qs = qs.filter(condition)

        # Список вариантов сотрудников строим по текущим периоду, салонам и поиску,
        # а не по уже выбранному сотруднику — чтобы выбор можно было менять.
        employees = [
            {'id': row[0], 'name': f'{row[1]} {row[2]}'.strip() or row[3]}
            for row in qs.order_by().values_list(
                'participants__id', 'participants__first_name',
                'participants__last_name', 'participants__username',
            ).distinct()
            if row[0] is not None
        ]
        employee_ids = requested_ids(request, 'employee__in')
        if employee_ids:
            qs = qs.filter(participants__id__in=employee_ids).distinct()
        qs = apply_people_filters(qs, request, order_path='installation__order__')

        def keys(r):
            salon = r.installation.order.salon
            if group == 'staff':
                participants = r.participants.all()
                if employee_ids:
                    participants = participants.filter(id__in=employee_ids)
                return [(u.id, f'{u.first_name} {u.last_name}'.strip() or u.username, u.get_role_display())
                        for u in participants]
            if group == 'salon':
                return [(salon.id, salon.name, salon.city.name)]
            if group == 'city':
                return [(salon.city_id, salon.city.name, '')]
            return [(0, 'Все оценки', '')]

        params = [k for k, _ in RATING_FIELDS]
        sums = defaultdict(lambda: defaultdict(lambda: [0, 0]))
        months = defaultdict(lambda: defaultdict(lambda: [0, 0]))
        names, counts = {}, defaultdict(int)
        for r in qs:
            month = r.created_at.strftime('%Y-%m')
            for key, name, note in keys(r):
                names[key] = (name, note)
                counts[key] += 1
                for p in params:
                    value = getattr(r, InstallationRating.column(p))
                    if value:
                        sums[key][p][0] += value
                        sums[key][p][1] += 1
                if r.overall:
                    months[key][month][0] += r.overall
                    months[key][month][1] += 1

        avg = lambda pair: round(pair[0] / pair[1], 2) if pair[1] else None  # noqa: E731
        rows = [{
            'key': key, 'name': names[key][0], 'note': names[key][1], 'count': counts[key],
            'scores': {p: avg(sums[key][p]) for p in params},
            'months': {m: avg(v) for m, v in sorted(months[key].items())},
        } for key in sorted(names, key=lambda k: names[k][0])]
        all_months = sorted({m for row in rows for m in row['months']})
        return Response({
            'params': [{'key': k, 'label': label} for k, label in RATING_FIELDS],
            'months': all_months, 'rows': rows, 'employees': employees,
        })
