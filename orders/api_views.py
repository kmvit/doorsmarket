import json
import mimetypes
from pathlib import Path
from uuid import uuid4

from rest_framework import mixins, viewsets, permissions, status
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.parsers import MultiPartParser, FormParser, JSONParser
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.filters import SearchFilter, OrderingFilter

from marketingdoors.search import NumberAwareSearchFilter
from django_filters.rest_framework import DjangoFilterBackend
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from catalog.models import DoorColor
from django.core.exceptions import ObjectDoesNotExist
from django.db import transaction
from django.db.models import Count, OuterRef, Prefetch, Q, Subquery
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.conf import settings
from django.contrib.auth import get_user_model

from .models import (
    CLOSED_ORDER_STATUSES, DESIGNER_PAYOUT_STATUSES, DistancePayment, Designer, Salon, Order, OrderItem, OrderAddon, OrderAttachment,
    MeasurementRequest, OrderActionReminder, OrderStatus, ActivityKind,
    Measurement, MeasurementOpening, MeasurementAttachment, MeasurementSignature, OrderActivityLog,
    MeasurementRequestFile,
    OfferTextPreset, PrettyOffer, PrettyOfferAttachment, PrettyOfferItem,
)
from . import sms_templates
from .serializers import (
    infer_attachment_type,
    normalize_phone,
    SalonSerializer,
    OrderListSerializer,
    OrderDetailSerializer,
    OrderCreateSerializer,
    OrderItemWriteSerializer,
    OrderAttachmentSerializer,
    MeasurementRequestSerializer,
    OrderActionReminderSerializer,
    validated_refusal,
    WorkshopAmountRangeSerializer, WorkshopOrderSerializer,
    OrderManagerSerializer,
    OrderSalesFieldsSerializer,
    ORDER_SALES_FIELDS,
    DesignerSerializer,
    user_city_id,
    MeasurementSerializer,
    MeasurementListSerializer,
    MeasurementScheduleSerializer,
    PendingMeasurementRequestListSerializer,
    MeasurementOpeningSerializer,
    MeasurementOpeningWriteSerializer,
    MeasurementAttachmentSerializer,
    OrderActivityLogSerializer,
    OfferTextPresetSerializer,
    PrettyOfferSerializer,
    PrettyOfferItemSerializer,
    PrettyOfferAttachmentSerializer,
)
from .kp_totals import combined, legacy_append, legacy_totals, line_totals, offer_totals, order_line_totals, with_workshop_amount
from .pdf_parser import parse_kp_pdf
from .recommendations import (
    calculate_door_recommendation,
    calculate_opening_recommendation,
    validate_lift_required,
)


class IsAuthenticated(permissions.IsAuthenticated):
    pass


def get_orders_queryset_for_user(user):
    """Базовый ACL-фильтр заказов: менеджер — свой салон, СМ/руководитель — свой город,
    руководитель группы — закреплённые салоны, admin — всё."""
    qs = Order.objects.select_related(
        'manager', 'salon', 'salon__city', 'designer',
        # Заявка и замер — для просрочки и времени выезда в списке; без этого
        # каждая строка списка тянула их отдельным запросом
        'measurement_request',
    ).prefetch_related(
        # Замеров у заявки может быть несколько (повторные) — текущий берётся
        # из подгруженного списка (MeasurementRequest.measurement)
        Prefetch(
            'measurement_request__measurements',
            queryset=Measurement.objects.select_related('service_manager'),
        ),
        'items',
        'items__attachments',
        'addons',
        Prefetch(
            'attachments',
            queryset=OrderAttachment.objects.filter(order_item__isnull=True),
        ),
    )
    if user.role == 'admin':
        return qs
    if user.role == 'group_leader':
        return qs.filter(salon_id__in=user.managed_salon_ids())
    if user.role == 'multi_city_leader':
        return qs.filter(salon__city_id__in=user.leadership_city_ids())
    if user.role in ('leader', 'service_manager'):
        if hasattr(user, 'city') and user.city:
            return qs.filter(salon__city=user.city)
        return qs.none()
    if user.role == 'manager':
        if hasattr(user, 'salon') and user.salon_id:
            return qs.filter(salon=user.salon)
        return qs.filter(manager=user)
    return qs.none()


def _totals_kwargs(totals):
    """
    Итоговые суммы из распарсенного КП → поля заказа.

    Ключа нет или он пустой — поле не трогаем: в части КП итоги ещё не
    посчитаны, и записывать туда ноль нельзя, это разные вещи.
    """
    from .pdf_parser import TOTALS_KEYS
    return {
        key: totals[key]
        for key in TOTALS_KEYS
        if totals.get(key) not in (None, '')
    }


def _push_about_irrelevant(order, *, recipient, actor, title, body):
    """Push второй стороне о решении по неактуальности. Себе не шлём."""
    if not recipient or recipient.pk == actor.pk:
        return
    try:
        from users.push_utils import send_push_notification
        send_push_notification(
            user=recipient, title=title, body=body,
            url=f'/orders/{order.id}',
            data={'orderId': order.id},
        )
    except Exception as exc:  # noqa: BLE001
        import logging
        logging.getLogger(__name__).error(
            'Ошибка push о неактуальности замера по заказу #%s: %s', order.id, exc,
        )


def send_client_sms(order, phone, message, *, actor=None, meta=None):
    """
    Отправляет уведомление клиенту/контактному и пишет событие в журнал заказа:
    в MAX, если клиент подключил бота, иначе SMS (канал — meta.channel).
    Возвращает True если отправка прошла или была намеренно отключена (тест-режим).
    Логирует всегда (с пометками sms_ok / suppressed).

    Уведомления по заказам можно отключить флагом ORDERS_SMS_ENABLED=False (на время теста).
    """
    from maxbot.sending import send_client_message
    enabled = getattr(settings, 'ORDERS_SMS_ENABLED', True)
    suppressed = not enabled
    channel = None
    if enabled and phone:
        try:
            channel = send_client_message(phone, message)
        except Exception:  # noqa: BLE001
            channel = None
    ok = channel is not None
    order.log_activity(
        ActivityKind.SMS_SENT,
        actor=actor,
        description=message[:500],
        meta={**(meta or {}), 'phone': phone or '', 'sms_ok': ok, 'channel': channel or '',
              'suppressed': suppressed},
    )
    # В тест-режиме считаем «обработанным», чтобы экшены (недозвон) не падали 400.
    return ok or suppressed


def _sm_name_phone(user):
    """Имя и телефон сервис-менеджера для SMS-шаблонов."""
    if not user:
        return '', ''
    return user.first_name, (user.phone_number or '').strip()


def _notify_measurement_requested(mr, actor):
    order = mr.order
    measurement = mr.measurement
    sm = measurement.service_manager if measurement else None
    if not sm:
        candidates = list(get_user_model().objects.filter(
            role='service_manager', is_active=True, city_id=order.salon.city_id,
        )[:2]) if order.salon.city_id else []
        if len(candidates) == 1:
            sm = candidates[0]
    name, sm_phone = _sm_name_phone(sm)
    seen = set()
    for phone in (mr.contact_phone, order.contact_phone):
        key = normalize_phone(phone) or (phone or '').strip()
        if key and key not in seen:
            seen.add(key)
            send_client_sms(order, phone, sms_templates.request_created(name, sm_phone, phone), actor=actor)


class DesignerViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin,
                      mixins.CreateModelMixin, mixins.UpdateModelMixin,
                      viewsets.GenericViewSet):
    """
    Дизайнеры для поля заказа: поиск (?search=) по имени, студии и телефону,
    заведение и правка карточки. Удалять нельзя — на дизайнера ссылаются заказы.
    Список у каждого города свой: менеджер и руководитель видят дизайнеров
    своего города, админ — всех, а ?city= сужает до города салона в заказе.
    """
    serializer_class = DesignerSerializer
    permission_classes = [IsAuthenticated]
    pagination_class = None
    SEARCH_LIMIT = 30

    def get_queryset(self):
        user = self.request.user
        qs = Designer.objects.select_related('city')
        if user.role == 'group_leader':
            # Салоны группы могут быть в разных городах — дизайнеры всех этих городов
            qs = qs.filter(city__salons__id__in=user.managed_salon_ids()).distinct()
        elif user.role == 'multi_city_leader':
            qs = qs.filter(city_id__in=user.leadership_city_ids())
            if (city := self.request.query_params.get('city')) and city.isdigit():
                qs = qs.filter(city_id=int(city))
        elif user.role != 'admin':
            city_id = user_city_id(user)
            qs = qs.filter(city_id=city_id) if city_id else qs.none()
        elif (city := self.request.query_params.get('city')) and city.isdigit():
            qs = qs.filter(city_id=int(city))
        if self.action != 'list':
            return qs
        # Справочник (?all=1): весь список города с числом заказов, без ограничения
        full = self.request.query_params.get('all') in ('1', 'true')
        if full:
            qs = qs.annotate(orders_count=Count('orders'))
        query = (self.request.query_params.get('search') or '').strip()
        if not query:
            return qs if full else qs[:self.SEARCH_LIMIT]
        # Имя и студию сравниваем в Python: при локали базы «C» Postgres не меняет
        # регистр кириллицы, и ILIKE не нашёл бы «Петрову» по «петрова».
        # Дизайнеров немного — пройти их целиком дёшево.
        needle = query.casefold()
        matched_ids = [
            pk for pk, name, studio in qs.values_list('id', 'full_name', 'studio')
            if needle in name.casefold() or needle in (studio or '').casefold()
        ]
        condition = Q(id__in=matched_ids)
        # По телефону ищем цифрами: «8 917 12…» и «+7 (917) 12…» находят один номер
        digits = ''.join(ch for ch in query if ch.isdigit())
        if digits:
            if len(digits) > 1 and digits[0] == '8':
                digits = '7' + digits[1:]
            condition |= Q(phone__contains=digits)
        qs = qs.filter(condition)
        return qs if full else qs[:self.SEARCH_LIMIT]

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user)


def leadership_salons(user):
    salons = Salon.objects.filter(is_active=True)
    if user.role == 'group_leader':
        return salons.filter(pk__in=user.managed_salon_ids())
    if user.role in ('leader', 'multi_city_leader'):
        return salons.filter(city_id__in=user.leadership_city_ids())
    return salons.none()


def assignable_managers(user):
    scope = Q(salon__in=leadership_salons(user))
    if user.role in ('leader', 'multi_city_leader'):
        scope |= Q(salon__isnull=True, city_id__in=user.leadership_city_ids())
    return get_user_model().objects.filter(scope, role='manager', is_active=True)


class SalonViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = SalonSerializer
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, SearchFilter]
    filterset_fields = ['city']
    search_fields = ['name', 'address']

    def get_queryset(self):
        user = self.request.user
        qs = Salon.objects.filter(is_active=True).select_related('city')
        if user.role == 'admin':
            return qs
        # Менеджер видит только свой салон (тот, к которому он привязан)
        if user.role == 'manager':
            if hasattr(user, 'salon') and user.salon_id:
                return qs.filter(id=user.salon_id)
            return qs.none()
        if user.role in ('group_leader', 'leader', 'multi_city_leader'):
            return leadership_salons(user).select_related('city')
        # СМ и руководитель — все салоны своего города
        if hasattr(user, 'city') and user.city:
            return qs.filter(city=user.city)
        return qs.none()


# ---- Папки заказов для Dashboard (Фаза 6) ----
# Каждая папка → выборка заказов. Порядок = порядок отображения.
ORDER_FOLDERS = [
    ('created', 'Создан', False),
    ('measurement_requested', 'Заявка на замер', False),
    ('measurement_scheduled', 'Замер запланирован', False),
    ('today_measurement', 'Сегодня замер', False),
    ('tomorrow_measurement', 'Замеры на завтра', False),
    ('measurement_done', 'Замер выполнен', False),
    ('measurement_processed', 'Замер обработан', False),
    ('paid', 'Заказ оплачен', False),
    ('in_production', 'В производстве', False),
    ('on_warehouse', 'На складе', False),
    ('shipped', 'Отгружен', False),
    ('completed', 'Выполнен', False),
    ('cancelled', 'Не актуален', False),
    ('designer_payouts', 'Выплаты дизайнерам', False),
    ('installation_needed', 'Оформить монтаж', False),
    ('measurement_not_planned', 'Не запланирован', True),
    ('measurement_not_done', 'Не выполнен', True),
    ('measurement_not_processed', 'Не обработан', True),
]


def requested_statuses(request, field='status'):
    """Статусы, явно запрошенные фильтром: ?status=x и/или ?status__in=x,y."""
    params = request.query_params
    values = set(params.getlist(field))
    for chunk in params.getlist(f'{field}__in'):
        values.update(v for v in chunk.split(',') if v)
    return values


def requested_ids(request, param):
    """Id из фильтра ?param=1,2 — мусор отбрасываем."""
    ids = set()
    for chunk in request.query_params.getlist(param):
        ids.update(int(v) for v in chunk.split(',') if v.strip().isdigit())
    return ids


def requested_manager_ids(request):
    """Менеджеры из фильтра ?manager__in=1,2 (фильтр руководителя в списках)."""
    return requested_ids(request, 'manager__in')


def apply_people_filters(qs, request, order_path=''):
    """
    Фильтры руководителя и админа в списках: ?city__in, ?salon__in, ?manager__in.
    order_path — путь от модели списка до заказа ('' для заказов,
    'request__order__' для замеров, 'order__' для заявок). Видимость (ACL) уже
    применена раньше: руководитель и с фильтром по городу видит только свой.
    """
    if cities := requested_ids(request, 'city__in'):
        qs = qs.filter(**{f'{order_path}salon__city_id__in': cities})
    if salons := requested_ids(request, 'salon__in'):
        qs = qs.filter(**{f'{order_path}salon_id__in': salons})
    if managers := requested_manager_ids(request):
        qs = qs.filter(**{f'{order_path}manager_id__in': managers})
    return qs


# Завершённые статусы заказа: по умолчанию скрыты в общем списке
# («Кроме выполненных и неактуальных»)
ORDER_FINISHED_STATUSES = [
    OrderStatus.COMPLETED, OrderStatus.INSTALLATION_COMPLETED, OrderStatus.CANCELLED,
]


# Статусы заказа, при которых заявка на замер не в работе. Любой другой статус
# (в т. ч. «Оплачен», «В производстве») заявку не снимает: менеджер мог перевести
# заказ дальше, а замер всё ещё нужен.
MEASUREMENT_PARKED_ORDER_STATUSES = [
    OrderStatus.DRAFT, OrderStatus.ACTIVE, OrderStatus.COMPLETED, OrderStatus.CANCELLED,
    OrderStatus.INSTALLATION_COMPLETED,
]


# Статусы, в которых заказ идёт своим ходом: оплачен и дальше. Если заявку на
# замер подали, а заказ уже оплатили, статус заказа замер не трогает — по папкам
# замера («Заявка на замер», «Замер запланирован», …) такой заказ проходит по
# состоянию самого замера (см. own_flow_measurement_folders).
ACTIVE_INSTALLATION_STATUSES = (
    OrderStatus.INSTALLATION_SCHEDULED, OrderStatus.INSTALLATION_PARTIALLY_COMPLETED,
    OrderStatus.INSTALLATION_AWAITING_SIGNATURE,
)

ORDER_OWN_FLOW_STATUSES = [
    *ACTIVE_INSTALLATION_STATUSES,
    OrderStatus.PAID, OrderStatus.IN_PRODUCTION, OrderStatus.ON_WAREHOUSE, OrderStatus.SHIPPED,
]


def measurement_moves_order_status(order):
    """Двигают ли действия по замеру статус заказа (нет — у оплаченного и дальше)."""
    return order.status not in ORDER_OWN_FLOW_STATUSES


# Пороги просрочек — как у кронов check_measurement_not_planned / _not_processed
NOT_PLANNED_WORKDAYS = 1
NOT_PROCESSED_WORKDAYS = 2


def own_flow_measurement_folders():
    """
    Папки замера для заказов «своим ходом» (ORDER_OWN_FLOW_STATUSES): папка →
    id заказов. Этап берём из текущего замера заявки, просрочки считаем так же,
    как кроны. «Замер обработан» — пока менеджер не сменил статус заказа после
    обработки, как у обычного заказа: обработали → перевели дальше.

    Замер, дата которого (или выполнение) была раньше, чем заказ перевели в
    «Оплачен» и дальше, считаем закрытым: менеджер перевёл заказ сам, не дождавшись
    кнопки СМ («Замер выполнен» / «Обработан»), — выезд уже был. Без этого старые
    заказы висели в «Не выполнен» / «Не обработан».
    """
    from .workdays import workdays_between

    now = timezone.now()
    today = timezone.localdate()
    folders = {}
    processed = {}  # order_id → (статус заказа, когда обработан замер)

    def put(folder, order_id):
        folders.setdefault(folder, set()).add(order_id)

    requests = list(MeasurementRequest.objects.filter(
        is_irrelevant=False, order__status__in=ORDER_OWN_FLOW_STATUSES,
    ).select_related('order').prefetch_related('measurements'))

    # Когда заказ ушёл в «Оплачен» и дальше (начало текущего отрезка «своим ходом»)
    own = set(ORDER_OWN_FLOW_STATUSES)
    left_measurement_at = {}
    logs = OrderActivityLog.objects.filter(
        order_id__in=[mr.order_id for mr in requests], kind=ActivityKind.STATUS_CHANGED,
        new_status__in=own - set(ACTIVE_INSTALLATION_STATUSES),
    ).exclude(old_status__in=own).values_list('order_id', 'created_at')
    for order_id, at in logs:
        if order_id not in left_measurement_at or at > left_measurement_at[order_id]:
            left_measurement_at[order_id] = at

    def closed_before_own_flow(order, moment):
        left_at = left_measurement_at.get(order.pk)
        # Назначение монтажа само по себе не закрывает замер.
        if left_at is None and order.status in ACTIVE_INSTALLATION_STATUSES:
            return False
        return left_at is None or moment < left_at

    for mr in requests:
        m = mr.measurement
        if m is None or (not m.is_done and m.measurement_date is None):
            started = mr.created_at
            if m and m.repeat_requested_at and m.repeat_requested_at > started:
                started = m.repeat_requested_at
            overdue = workdays_between(started, today) > NOT_PLANNED_WORKDAYS
            put('measurement_not_planned' if overdue else 'measurement_requested', mr.order_id)
        elif not m.is_done:
            if closed_before_own_flow(mr.order, m.measurement_date):
                continue
            if (m.measurement_end or m.measurement_date) < now:
                put('measurement_not_done', mr.order_id)
                continue
            put('measurement_scheduled', mr.order_id)
            day = timezone.localtime(m.measurement_date).date()
            if day == today:
                put('today_measurement', mr.order_id)
            elif day == today + timedelta(days=1):
                put('tomorrow_measurement', mr.order_id)
        elif not m.is_processed:
            if not m.done_at or closed_before_own_flow(mr.order, m.done_at):
                continue
            overdue = workdays_between(m.done_at, today) > NOT_PROCESSED_WORKDAYS
            put('measurement_not_processed' if overdue else 'measurement_done', mr.order_id)
        elif m.processed_at:
            processed[mr.order_id] = (mr.order.status, m.processed_at)

    if processed:
        # Когда заказ получил текущий статус. Обработали замер позже — заказ
        # в «Замер обработан»; сменили статус после обработки — замер закрыт.
        entered = {}
        logs = OrderActivityLog.objects.filter(
            order_id__in=list(processed), kind=ActivityKind.STATUS_CHANGED,
        ).values_list('order_id', 'new_status', 'created_at')
        for order_id, new_status, at in logs:
            if new_status == processed[order_id][0] and (order_id not in entered or at > entered[order_id]):
                entered[order_id] = at
        for order_id, (_, processed_at) in processed.items():
            if order_id in entered and processed_at > entered[order_id]:
                put('measurement_processed', order_id)
    return folders


# Папки заказов, которые описывают работу по замеру. Заявку, признанную
# неактуальной, в них не показываем — как и в папках раздела «Замеры»:
# работать по ней не нужно, а красная строка «Замер не выполнен» вводит
# менеджера в заблуждение.
MEASUREMENT_WORK_FOLDERS = frozenset({
    'measurement_requested',
    'measurement_scheduled',
    'today_measurement',
    'tomorrow_measurement',
    'measurement_not_planned',
    'measurement_not_done',
    'measurement_not_processed',
})

# Папки, куда попадает заказ «своим ходом» по состоянию замера
MEASUREMENT_STAGE_FOLDERS = MEASUREMENT_WORK_FOLDERS | {'measurement_done', 'measurement_processed'}


# Папки, которые показывают заказы с назначенным на конкретный день замером.
# В них список идёт по времени выезда, а не по дате создания заказа.
MEASUREMENT_DAY_FOLDERS = frozenset({'today_measurement', 'tomorrow_measurement'})


def _orders_with_open_measurement_on(day):
    """Заказы, у которых невыполненный (текущий) замер назначен на этот день."""
    return Measurement.objects.filter(
        is_done=False, archived_irrelevant_at__isnull=True, measurement_date__date=day,
    ).values('request__order_id')


def apply_order_folder(qs, folder, own_flow=None):
    """
    Применяет фильтр папки к queryset заказов. Неизвестная папка → без изменений.
    own_flow — готовый результат own_flow_measurement_folders(), чтобы счётчики
    по всем папкам не считали его заново для каждой.
    """
    if not folder:
        return qs
    if folder in MEASUREMENT_STAGE_FOLDERS:
        if own_flow is None:
            own_flow = own_flow_measurement_folders()
        own_q = Q(id__in=own_flow.get(folder, set()))
    else:
        own_q = Q(pk__in=[])
    if folder in MEASUREMENT_WORK_FOLDERS:
        qs = qs.exclude(measurement_request__is_irrelevant=True)
    if folder == 'created':
        # «Создан» = черновик/активный без заявки на замер. Заявка у активного
        # бывает, если заказ вернули из «Не актуален», — его тоже показываем.
        return qs.filter(
            Q(status=OrderStatus.ACTIVE)
            | Q(status=OrderStatus.DRAFT, measurement_request__isnull=True),
        )
    if folder == 'today_measurement':
        # «Сегодня замер» = запланирован + дата замера сегодня
        return qs.filter(
            Q(
                status=OrderStatus.MEASUREMENT_SCHEDULED,
                id__in=_orders_with_open_measurement_on(timezone.localdate()),
            ) | own_q,
        )
    if folder == 'tomorrow_measurement':
        # «Замеры на завтра» = запланирован + дата замера завтра
        return qs.filter(
            Q(
                status=OrderStatus.MEASUREMENT_SCHEDULED,
                id__in=_orders_with_open_measurement_on(timezone.localdate() + timedelta(days=1)),
            ) | own_q,
        )
    if folder == 'designer_payouts':
        # Заказ с дизайнером ушёл в производство (и дальше), а выплату ещё не отметили
        return qs.filter(
            has_designer=True, designer__isnull=False,
            status__in=DESIGNER_PAYOUT_STATUSES, designer_paid_at__isnull=True,
        )
    if folder == 'installation_needed':
        from installations.models import Installation
        # Заказ на складе или отгружен, монтаж по нему не оформлен и менеджер
        # не отметил «Монтаж не нужен»
        return qs.filter(
            status__in=[OrderStatus.ON_WAREHOUSE, OrderStatus.SHIPPED],
            installation_not_needed_at__isnull=True,
        ).exclude(id__in=Installation.objects.filter(complaint__isnull=True).values('order_id'))
    if folder in OrderStatus.values:
        return qs.filter(Q(status=folder) | own_q)
    return qs


def _clear_measurement_irrelevance(mr):
    if mr.is_irrelevant or mr.irrelevant_requested_at:
        mr.irrelevant_requested_at = None
        mr.irrelevant_requested_by = None
        mr.irrelevant_reason = ''
        mr.is_irrelevant = False
        mr.irrelevant_confirmed_at = None
        mr.irrelevant_confirmed_by = None
        mr.save(update_fields=[
            'irrelevant_requested_at', 'irrelevant_requested_by', 'irrelevant_reason',
            'is_irrelevant', 'irrelevant_confirmed_at', 'irrelevant_confirmed_by',
        ])


def _reset_measurement_for_resubmit(mr):
    """Снимает неактуальность и сбрасывает дату текущего несостоявшегося выезда."""
    _clear_measurement_irrelevance(mr)
    m = mr.measurement
    if m and not m.is_done and m.measurement_date:
        m.measurement_end = None
        m.measurement_date = None
        m.save(update_fields=['measurement_date', 'measurement_end', 'updated_at'])


class OrderViewSet(viewsets.ModelViewSet):
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, NumberAwareSearchFilter, OrderingFilter]
    # id — номер заказа, как он показан в списке («#183»); решётку срезает фильтр
    search_fields = ['id', 'kp_number', 'client_name', 'address', 'contact_phone']
    ordering_fields = ['created_at', 'updated_at', 'status', 'kp_date', 'client_name']
    ordering = ['-created_at']
    # status__in=a,b — фильтр по нескольким статусам сразу
    filterset_fields = {'status': ['exact', 'in'], 'salon': ['exact']}

    def get_queryset(self):
        user = self.request.user
        qs = get_orders_queryset_for_user(user)

        if self.action in ('update', 'partial_update', 'replace_from_parsed', 'append_from_parsed', 'transition'):
            qs = qs.select_for_update(of=('self',))

        manager_id = self.request.query_params.get('manager_id')
        if manager_id:
            qs = qs.filter(manager_id=manager_id)
        qs = apply_people_filters(qs, self.request)

        salon_id = self.request.query_params.get('salon_id')
        if salon_id:
            qs = qs.filter(salon_id=salon_id)

        if self.request.query_params.get('my_orders') == 'true':
            qs = qs.filter(manager=user)

        if self.request.query_params.get('exclude_cancelled') == 'true':
            qs = qs.exclude(status='cancelled')

        # «Кроме выполненных и неактуальных» — по умолчанию скрываем завершённые заказы
        # в общем списке. Если пользователь явно фильтрует по такому статусу
        # (status=completed/cancelled, в т.ч. среди нескольких в status__in) или открыл
        # соответствующую папку — не исключаем, иначе выбор «Выполнен»/«Не актуален»
        # всегда давал бы пустой список.
        if self.request.query_params.get('exclude_finished') == 'true':
            requested = requested_statuses(self.request)
            folder_param = self.request.query_params.get('folder')
            # В «Выплатах дизайнерам» есть выполненные заказы — их не прячем
            folder_shows_finished = folder_param in ORDER_FINISHED_STATUSES or folder_param == 'designer_payouts'
            if not requested & set(ORDER_FINISHED_STATUSES) and not folder_shows_finished:
                qs = qs.exclude(status__in=ORDER_FINISHED_STATUSES)

        folder = self.request.query_params.get('folder')
        if folder:
            qs = apply_order_folder(qs, folder)

        return qs

    def filter_queryset(self, queryset):
        qs = super().filter_queryset(queryset)
        # Папки дня замера («Сегодня замер», «Замеры на завтра») — по времени выезда,
        # с самого раннего: СМ читает список как расписание и не открывает каждый
        # заказ, чтобы вспомнить, кого и во сколько назначил.
        # Явная сортировка из запроса (?ordering=) важнее.
        if (
            self.request.query_params.get('folder') in MEASUREMENT_DAY_FOLDERS
            and not self.request.query_params.get('ordering')
        ):
            # Время выезда текущего (невыполненного) замера; прежние замеры уже выполнены
            qs = qs.annotate(visit_at=Subquery(
                Measurement.objects.filter(request__order=OuterRef('pk'), is_done=False)
                .order_by('-id').values('measurement_date')[:1]
            )).order_by('visit_at', 'id')
        return qs

    @action(detail=False, methods=['get'])
    def managers(self, request):
        """
        Менеджеры для фильтра в списках: те, чьи заказы пользователь видит.
        Руководителю — менеджеры его города, админу — все, у кого есть заказы.
        ?city__in / ?salon__in сужают список под выбранные в фильтре города и салоны.
        """
        orders = get_orders_queryset_for_user(request.user)
        if cities := requested_ids(request, 'city__in'):
            orders = orders.filter(salon__city_id__in=cities)
        if salons := requested_ids(request, 'salon__in'):
            orders = orders.filter(salon_id__in=salons)
        manager_ids = orders.values('manager_id')
        managers = get_user_model().objects.filter(id__in=manager_ids).order_by('first_name', 'last_name', 'username')
        return Response(OrderManagerSerializer(managers, many=True).data)

    @action(detail=True, methods=['post'])
    def designer_paid(self, request, pk=None):
        """Менеджер отмечает выплату дизайнеру. Тело: {amount}. Заказ уходит из папки «Выплаты дизайнерам»."""
        if request.user.role not in ('manager', 'admin', 'leader', 'multi_city_leader', 'group_leader'):
            return Response({'detail': 'Выплату дизайнеру отмечает менеджер.'}, status=status.HTTP_403_FORBIDDEN)
        order = self.get_object()
        if not (order.has_designer and order.designer_id):
            return Response({'detail': 'В заказе нет дизайнера.'}, status=status.HTTP_400_BAD_REQUEST)
        payout_status = order.status_before_installation or order.status
        if payout_status not in DESIGNER_PAYOUT_STATUSES:
            return Response(
                {'detail': 'Выплату отмечают, когда заказ в производстве, на складе, отгружен или выполнен.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if order.designer_paid_at:
            return Response({'detail': 'Выплата дизайнеру уже отмечена.'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            amount = Decimal(str(request.data.get('amount', '')).replace(',', '.').replace(' ', ''))
        except (InvalidOperation, ValueError):
            amount = None
        if amount is None or not amount.is_finite() or amount <= 0:
            return Response({'amount': ['Введите сумму выплаты больше нуля']}, status=status.HTTP_400_BAD_REQUEST)
        amount = amount.quantize(Decimal('0.01'))
        if amount >= Decimal('10000000000'):
            return Response({'amount': ['Слишком большая сумма']}, status=status.HTTP_400_BAD_REQUEST)

        order.designer_paid_amount = amount
        order.designer_paid_at = timezone.now()
        order.designer_paid_by = request.user
        order.save(update_fields=['designer_paid_amount', 'designer_paid_at', 'designer_paid_by', 'updated_at'])
        order.log_activity(
            ActivityKind.DESIGNER_PAID, actor=request.user,
            description=f'Дизайнеру {order.designer.full_name} выплачено {amount:.2f} ₽',
            meta={'amount': str(amount), 'designer_id': order.designer_id},
        )
        return Response(OrderDetailSerializer(order, context=self.get_serializer_context()).data)

    @action(detail=False, methods=['get'], url_path='folder_counts')
    def folder_counts(self, request):
        """
        Счётчики по папкам заказов для Dashboard (Фаза 6).
        Учитывает ACL пользователя. ?mine=true — только свои заказы.
        """
        base = get_orders_queryset_for_user(request.user)
        if request.query_params.get('mine') == 'true':
            base = base.filter(manager=request.user)
        result = []
        own_flow = own_flow_measurement_folders()
        for folder, label, overdue in ORDER_FOLDERS:
            result.append({
                'folder': folder,
                'label': label,
                'overdue': overdue,
                'count': apply_order_folder(base, folder, own_flow).count(),
            })
        return Response(result)

    def get_serializer_class(self):
        if self.action == 'list':
            return OrderListSerializer
        if self.action in ('create', 'update', 'partial_update'):
            return OrderCreateSerializer
        return OrderDetailSerializer

    def get_serializer_context(self):
        ctx = super().get_serializer_context()
        ctx['request'] = self.request
        return ctx

    def _check_creation_salon(self, salon):
        user = self.request.user
        if user.combines_service_roles and salon.pk != user.salon_id:
            raise PermissionDenied('Выберите свой салон.')
        if user.role == 'multi_city_leader' and salon.city_id not in user.leadership_city_ids():
            raise PermissionDenied('Выберите салон закреплённого города.')
        if user.role == 'group_leader' and (
            not salon.is_active or salon.pk not in user.managed_salon_ids()
        ):
            raise PermissionDenied('Создавать заказы можно только в закреплённых активных салонах.')

    def create(self, request, *args, **kwargs):
        if 'order_data' not in request.data or not request.content_type.startswith('multipart/form-data'):
            return super().create(request, *args, **kwargs)
        try:
            data = json.loads(request.data['order_data'])
        except (ValueError, TypeError):
            raise ValidationError({'order_data': 'Не удалось прочитать данные заказа.'})
        serializer = self.get_serializer(data=data)
        serializer.is_valid(raise_exception=True)

        stored_files = []
        try:
            with transaction.atomic():
                self.perform_create(serializer)
                for upload in request.FILES.getlist('files'):
                    attachment = OrderAttachment(order=serializer.instance, name=upload.name)
                    suffix = Path(upload.name).suffix.lower()
                    # Документы произвольного формата скачиваются с исходным именем.
                    # Хранилище отдаёт их как бинарные данные.
                    if infer_attachment_type(upload.name) == 'document' and suffix != '.pdf':
                        suffix = '.bin'
                    upload.content_type = mimetypes.types_map.get(suffix, 'application/octet-stream')
                    attachment.file.save(f'{uuid4().hex}{suffix}', upload, save=False)
                    stored_files.append(attachment.file)
                    attachment.save()
        except Exception:
            # Откат транзакции убирает строки БД. Сами файлы находятся в отдельном хранилище.
            for field in stored_files:
                field.storage.delete(field.name)
            raise
        return Response(serializer.data, status=status.HTTP_201_CREATED)

    def perform_create(self, serializer):
        self._check_creation_salon(serializer.validated_data['salon'])
        super().perform_create(serializer)

    @transaction.atomic
    def update(self, request, *args, **kwargs):
        return super().update(request, *args, **kwargs)

    @action(detail=False, methods=['get'])
    def assignment_managers(self, request):
        if request.user.role not in ('leader', 'multi_city_leader', 'group_leader'):
            raise PermissionDenied('Назначать менеджера может руководитель.')
        managers = assignable_managers(request.user).order_by('last_name', 'first_name', 'username')
        return Response(OrderManagerSerializer(managers, many=True).data)

    def perform_update(self, serializer):
        order = serializer.instance
        user = self.request.user
        salon = serializer.validated_data.get('salon')
        manager = serializer.validated_data.get('manager')
        changes = {}
        descriptions = []
        if salon and salon.pk != order.salon_id:
            if user.role != 'admin' and not leadership_salons(user).filter(pk=salon.pk).exists():
                raise PermissionDenied('Выберите доступный салон.')
            changes['salon'] = {'old': order.salon_id, 'new': salon.pk}
            descriptions.append(f'Салон: {order.salon.name[:95]} → {salon.name[:95]}')
        if manager and manager.pk != order.manager_id:
            if not assignable_managers(user).filter(pk=manager.pk).exists():
                raise PermissionDenied('Выберите менеджера из доступного списка.')
            changes['manager'] = {'old': order.manager_id, 'new': manager.pk}
            before = order.manager.get_full_name() or order.manager.username
            after = manager.get_full_name() or manager.username
            descriptions.append(f'Менеджер: {before[:95]} → {after[:95]}')
        super().perform_update(serializer)
        if changes:
            order.log_activity(ActivityKind.UPDATED, actor=user, description='. '.join(descriptions), meta=changes)

    # ---------- Phase 2: парсинг КП ----------

    @action(detail=False, methods=['post'], parser_classes=[MultiPartParser, FormParser])
    def parse_kp(self, request):
        """Парсит загруженный PDF КП и возвращает превью данных без создания заказа."""
        pdf_file = request.FILES.get('file')
        if not pdf_file:
            return Response(
                {'detail': 'Файл КП не передан (поле "file")'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            data = parse_kp_pdf(pdf_file)
        except ValueError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        # Decimal-поля нужно сериализовать как строки
        for item in data.get('items', []):
            for key in ('price', 'amount'):
                if item.get(key) is not None:
                    item[key] = str(item[key])
        data['totals'] = {
            key: (str(value) if value is not None else None)
            for key, value in (data.get('totals') or {}).items()
        }
        data['original_line_totals'] = {
            key: str(value) if value is not None else None
            for key, value in line_totals(data['items'], data['addons']).items()
        }
        return Response(data)

    @action(detail=False, methods=['post'])
    def create_from_parsed(self, request):
        """Создаёт заказ из распарсенных данных. Принимает dict от parse_kp + поля salon/comment."""
        data = request.data.copy() if hasattr(request.data, 'copy') else dict(request.data)
        salon_id = data.pop('salon', None)
        if not salon_id:
            return Response({'detail': 'Не указан салон'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            salon = Salon.objects.select_related('city').get(pk=salon_id)
        except (Salon.DoesNotExist, TypeError, ValueError):
            raise ValidationError({'salon': 'Укажите существующий салон.'})
        self._check_creation_salon(salon)

        # Обязательное «следующее действие»
        next_action_text = (data.pop('next_action_text', None) or '').strip()
        next_action_due = data.pop('next_action_due_at', None)
        if not next_action_text or not next_action_due:
            return Response(
                {'detail': 'Укажите следующее действие по заказу и его срок (next_action_text + next_action_due_at)'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        # Дата приходит строкой (ISO) — парсим в datetime (иначе in-memory объект
        # напоминания хранит строку и ломает is_overdue при сериализации).
        if isinstance(next_action_due, str):
            from django.utils.dateparse import parse_datetime
            parsed = parse_datetime(next_action_due)
            if parsed is None:
                return Response(
                    {'detail': 'Неверный формат срока следующего действия (next_action_due_at).'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            next_action_due = timezone.make_aware(parsed) if timezone.is_naive(parsed) else parsed

        items = data.pop('items', []) or []
        addons = data.pop('addons', []) or []
        totals = data.pop('totals', None) or {}

        # Дизайнер, месяц оплаты, вероятность — с теми же правилами, что при ручном создании
        sales = OrderSalesFieldsSerializer(
            data={f: data.get(f) for f in ORDER_SALES_FIELDS if f in data},
            # Салон — чтобы не дать выбрать дизайнера из другого города
            context={'salon': salon},
        )
        sales.is_valid(raise_exception=True)

        order_kwargs = {
            'salon': salon,
            'client_name': (data.get('client_name') or '').strip()[:255] or 'Не указан',
            'contact_phone': (data.get('contact_phone') or '')[:50],
            'address': (data.get('address') or '')[:500],
            'kp_number': (data.get('kp_number') or '')[:100],
            'kp_date': data.get('kp_date') or None,
            'comment': (data.get('comment') or ''),
            'manager': request.user,
            'status': OrderStatus.ACTIVE,
            'last_activity_at': timezone.now(),
            'last_activity_kind': ActivityKind.CREATED,
            **_totals_kwargs(totals),
            **sales.validated_data,
        }
        order = Order.objects.create(**order_kwargs)

        for idx, item in enumerate(items):
            OrderItem.objects.create(
                order=order,
                opening_number=int(item.get('opening_number') or (idx + 1)),
                room_name=(item.get('room_name') or '')[:255],
                model_name=(item.get('model_name') or '')[:500],
                quantity=int(item.get('quantity') or 1),
                price=item.get('price') or None,
                amount=item.get('amount') or None,
                door_type=item.get('door_type') or '',
                opening_type=item.get('opening_type') or '',
                door_height=item.get('door_height') or None,
                door_width=item.get('door_width') or None,
                door_width_parts=(item.get('door_width_parts') or '')[:50],
                recommended_opening_height=item.get('recommended_opening_height') or None,
                recommended_opening_width=item.get('recommended_opening_width') or None,
                notes=(item.get('notes') or ''),
                position=idx,
            )

        for idx, addon in enumerate(addons):
            OrderAddon.objects.create(
                order=order,
                kind=addon.get('kind') or 'extra',
                name=(addon.get('name') or '')[:500],
                quantity=addon.get('quantity') or 1,
                size=(addon.get('size') or '')[:100],
                opening_type=addon.get('opening_type') or '',
                price=addon.get('price') or None,
                amount=addon.get('amount') or None,
                comment=(addon.get('comment') or ''),
                position=idx,
            )

        # Создаём обязательное «следующее действие»
        OrderActionReminder.objects.create(
            order=order,
            action_text=next_action_text[:500],
            due_at=next_action_due,
            created_by=request.user,
        )

        serializer = OrderDetailSerializer(order, context={'request': request})
        return Response(serializer.data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['post'])
    def replace_from_parsed(self, request, pk=None):
        """
        Заменяет КП в существующем заказе данными нового распарсенного КП
        (если первое КП было загружено неверно или клиенту выставили новое).
        Шапка обновляется, позиции и сопутствующие пересоздаются. Замер и его
        проёмы сохраняются; связки проёмов с позициями КП сбрасываются
        (order_item → NULL), их нужно привязать заново.
        """
        data = request.data.copy() if hasattr(request.data, 'copy') else dict(request.data)
        items = data.pop('items', []) or []
        addons = data.pop('addons', []) or []
        totals = data.pop('totals', None) or {}

        with transaction.atomic():
            from .pdf_parser import TOTALS_KEYS
            order = self.get_object()
            # Итоги относятся к заменяющему КП. Пустой подвал не наследует суммы прежних КП.
            order.manual_order_amount = None
            replacement = _totals_kwargs(totals)
            for field in TOTALS_KEYS:
                setattr(order, field, replacement.get(field))
            order.client_name = (data.get('client_name') or '').strip()[:255] or order.client_name
            order.contact_phone = (data.get('contact_phone') or '')[:50] or order.contact_phone
            order.address = (data.get('address') or '')[:500] or order.address
            order.kp_number = (data.get('kp_number') or '')[:100] or order.kp_number
            order.kp_date = data.get('kp_date') or order.kp_date
            if data.get('comment'):
                order.comment = data['comment']

            # Позиции пересоздаём: у проёмов замера order_item обнулится (SET_NULL),
            # сами проёмы и данные замера не трогаем.
            order.items.all().delete()
            order.addons.all().delete()

            for idx, item in enumerate(items):
                OrderItem.objects.create(
                    order=order,
                    opening_number=int(item.get('opening_number') or (idx + 1)),
                    room_name=(item.get('room_name') or '')[:255],
                    model_name=(item.get('model_name') or '')[:500],
                    quantity=int(item.get('quantity') or 1),
                    price=item.get('price') or None,
                    amount=item.get('amount') or None,
                    door_type=item.get('door_type') or '',
                    opening_type=item.get('opening_type') or '',
                    door_height=item.get('door_height') or None,
                    door_width=item.get('door_width') or None,
                    door_width_parts=(item.get('door_width_parts') or '')[:50],
                    recommended_opening_height=item.get('recommended_opening_height') or None,
                    recommended_opening_width=item.get('recommended_opening_width') or None,
                    notes=(item.get('notes') or ''),
                    position=idx,
                )

            for idx, addon in enumerate(addons):
                OrderAddon.objects.create(
                    order=order,
                    kind=addon.get('kind') or 'extra',
                    name=(addon.get('name') or '')[:500],
                    quantity=addon.get('quantity') or 1,
                    size=(addon.get('size') or '')[:100],
                    opening_type=addon.get('opening_type') or '',
                    price=addon.get('price') or None,
                    amount=addon.get('amount') or None,
                    comment=(addon.get('comment') or ''),
                    position=idx,
                )

            order.touch_activity(ActivityKind.ITEMS_CHANGED, save=False)
            order.save()
            order.log_activity(
                ActivityKind.ITEMS_CHANGED,
                actor=request.user,
                description=f'Заменено КП (повторная загрузка): № {order.kp_number or "—"}',
            )

        serializer = OrderDetailSerializer(order, context={'request': request})
        return Response(serializer.data)

    @action(detail=True, methods=['post'])
    def append_from_parsed(self, request, pk=None):
        """
        Присоединяет к существующему заказу позиции ещё одного КП.

        В отличие от replace_from_parsed ничего не удаляет: нумерация проёмов и
        порядок строк продолжаются с последних, поэтому связки проёмов замера
        с позициями КП сохраняются. Номер нового КП дописывается к уже указанным.
        Что именно добавлять, менеджер выбирает в превью — сюда приходят только
        отмеченные позиции (так отсеиваются повторные услуги вроде доставки).
        """
        from django.db.models import Max

        data = request.data.copy() if hasattr(request.data, 'copy') else dict(request.data)
        items = data.pop('items', []) or []
        addons = data.pop('addons', []) or []

        if not items and not addons:
            return Response(
                {'detail': 'Нечего добавлять: не выбрано ни одной позиции КП.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        with transaction.atomic():
            order = self.get_object()
            try:
                addition = offer_totals(data.get('totals') or {}, line_totals(items, addons),
                                        data.get('original_line_totals'))
            except (InvalidOperation, ValueError, TypeError):
                raise ValidationError({'totals': 'Проверьте суммы и количество позиций КП.'})
            footer = {key: getattr(order, key) for key in addition}
            if legacy_append(order):
                previous = legacy_totals(order)
            elif all(value is None for value in footer.values()) and not order.items.exists() and not order.addons.exists():
                previous = dict.fromkeys(addition, Decimal(0))
            else:
                previous = offer_totals(footer, order_line_totals(order))
            if order.manual_order_amount is not None:
                # Первое КП заменяет введённую вручную оценку заказа.
                previous['total_with_discount'] = Decimal(0)
                order.manual_order_amount = None
            for key, value in addition.items():
                setattr(order, key, combined(previous[key], value))

            last_opening = order.items.aggregate(v=Max('opening_number'))['v'] or 0
            last_item_pos = order.items.aggregate(v=Max('position'))['v']
            last_item_pos = -1 if last_item_pos is None else last_item_pos
            last_addon_pos = order.addons.aggregate(v=Max('position'))['v']
            last_addon_pos = -1 if last_addon_pos is None else last_addon_pos

            for idx, item in enumerate(items):
                OrderItem.objects.create(
                    order=order,
                    opening_number=last_opening + idx + 1,
                    room_name=(item.get('room_name') or '')[:255],
                    model_name=(item.get('model_name') or '')[:500],
                    quantity=int(item.get('quantity') or 1),
                    price=None if item.get('price') in (None, '') else item['price'],
                    amount=None if item.get('amount') in (None, '') else item['amount'],
                    door_type=item.get('door_type') or '',
                    opening_type=item.get('opening_type') or '',
                    door_height=item.get('door_height') or None,
                    door_width=item.get('door_width') or None,
                    door_width_parts=(item.get('door_width_parts') or '')[:50],
                    recommended_opening_height=item.get('recommended_opening_height') or None,
                    recommended_opening_width=item.get('recommended_opening_width') or None,
                    notes=(item.get('notes') or ''),
                    position=last_item_pos + 1 + idx,
                )

            for idx, addon in enumerate(addons):
                OrderAddon.objects.create(
                    order=order,
                    kind=addon.get('kind') or 'extra',
                    name=(addon.get('name') or '')[:500],
                    quantity=addon.get('quantity') or 1,
                    size=(addon.get('size') or '')[:100],
                    opening_type=addon.get('opening_type') or '',
                    price=None if addon.get('price') in (None, '') else addon['price'],
                    amount=None if addon.get('amount') in (None, '') else addon['amount'],
                    comment=(addon.get('comment') or ''),
                    position=last_addon_pos + 1 + idx,
                )

            # Номера КП копим в существующем поле через запятую.
            # Поле ограничено 100 символами: если новый номер не влезает, позиции
            # всё равно добавляем, а номер не дописываем — обрезанный номер хуже, чем его отсутствие.
            new_kp = (data.get('kp_number') or '').strip()
            kp_numbers = [p.strip() for p in (order.kp_number or '').split(',') if p.strip()]
            kp_number_skipped = False
            if new_kp and new_kp not in kp_numbers:
                candidate = ', '.join(kp_numbers + [new_kp])
                if len(candidate) <= 100:
                    order.kp_number = candidate
                else:
                    kp_number_skipped = True
            # Дата КП в заказе одна — оставляем исходную, чтобы не терять дату первого КП
            if not order.kp_date and data.get('kp_date'):
                order.kp_date = data['kp_date']

            order.touch_activity(ActivityKind.ITEMS_CHANGED, save=False)
            order.save()
            order.log_activity(
                ActivityKind.ITEMS_CHANGED,
                actor=request.user,
                description=(
                    f'Добавлено КП № {new_kp or "—"}: '
                    f'позиций {len(items)}, сопутствующих {len(addons)}'
                ),
                meta={'totals_combined': True},
            )

        order._prefetched_objects_cache = {}
        serializer = OrderDetailSerializer(order, context={'request': request})
        payload = serializer.data
        if kp_number_skipped:
            payload = dict(payload)
            payload['kp_number_warning'] = (
                'Позиции добавлены, но номер КП не поместился в поле «Номер КП» — впишите его вручную.'
            )
        return Response(payload)

    # ---------- Phase 2: Заявка на замер ----------

    @action(
        detail=True, methods=['get', 'post', 'patch'],
        parser_classes=[MultiPartParser, FormParser, JSONParser],
        url_path='measurement-request',
    )
    def measurement_request(self, request, pk=None):
        """GET / POST / PATCH заявки на замер по заказу."""
        order = self.get_object()
        instance = MeasurementRequest.objects.filter(order=order).first()

        if request.method == 'GET':
            if not instance:
                return Response(None)
            return Response(MeasurementRequestSerializer(instance, context={'request': request}).data)

        # Редактировать заявку можно только пока замер не выполнен: после выполнения
        # данные заявки уже отражены в замере, менять их задним числом нельзя.
        # Исключение — заказ вернули из «Не актуален» в «Создан»: это новая подача,
        # по ней будет новый замер (как повторный), прежний остаётся в истории.
        restored = order.status in (OrderStatus.DRAFT, OrderStatus.ACTIVE)
        if (instance is not None and not restored
                and getattr(instance, 'measurement', None) and instance.measurement.is_done):
            return Response(
                {'detail': 'Замер уже выполнен — заявку на замер изменить нельзя.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        partial = request.method == 'PATCH' or instance is not None
        serializer = MeasurementRequestSerializer(
            instance, data=request.data, partial=partial, context={'request': request},
        )
        serializer.is_valid(raise_exception=True)
        is_create = instance is None
        # Заказ вернули из «Не актуален» в «Создан», а заявка с прошлого раза
        # осталась: её сохранение — новая подача, как будто заявку создали заново.
        is_resubmit = not is_create and order.status in (OrderStatus.DRAFT, OrderStatus.ACTIVE)
        instance = serializer.save(
            order=order,
            created_by=request.user if is_create else instance.created_by,
        )
        # Адрес относится к заказу, а не к заявке: подтягивается из КП в форму заявки,
        # менеджер может поправить, и правка сохраняется в заказ. Поле не в сериализаторе
        # заявки, поэтому пишем его в заказ вручную (только если ключ передан).
        # Дополнительные файлы заявки: их может быть несколько. Первый файл, если
        # заявка ещё пустая, кладём в исторический opening_plan — на него завязаны
        # старые ссылки и валидация закрытия замера; остальные — в MeasurementRequestFile.
        extra_files = request.FILES.getlist('files')
        for f in extra_files:
            if not instance.opening_plan:
                instance.opening_plan = f
                instance.save(update_fields=['opening_plan'])
            else:
                MeasurementRequestFile.objects.create(
                    request=instance, file=f, name=(f.name or '')[:255],
                )

        # Удаление ранее приложенных файлов (id из списка files сериализатора;
        # null-id — это сам opening_plan заявки)
        remove_ids = request.data.getlist('remove_files') if hasattr(request.data, 'getlist') else (
            request.data.get('remove_files') or []
        )
        for raw_id in remove_ids:
            if str(raw_id) in ('', 'null', 'None'):
                if instance.opening_plan:
                    instance.opening_plan.delete(save=False)
                    instance.opening_plan = None
                    instance.save(update_fields=['opening_plan'])
                continue
            MeasurementRequestFile.objects.filter(request=instance, pk=raw_id).delete()

        address_provided = 'address' in request.data
        if address_provided:
            order.address = (request.data.get('address') or '').strip()[:500]
        if is_resubmit:
            description = 'Заявка на замер подана повторно'
            last = instance.measurement
            if last is not None and last.is_done:
                # Прежний замер выполнен — СМ получает новый (копию прежнего), как при
                # «Повторном замере»; связка позиций снова по последнему замеру
                instance.irrelevant_requested_at = None
                instance.is_irrelevant = False
                instance.save(update_fields=['irrelevant_requested_at', 'is_irrelevant'])
                new = last.make_repeat(reason='Заявка подана повторно после возврата из «Не актуален»')
                if order.link_measurement_id:
                    order.link_measurement = None
                description = f'{description}: новый замер №{new.id} (прежний №{last.id} выполнен)'
            else:
                _reset_measurement_for_resubmit(instance)
            order.log_activity(
                ActivityKind.MEASUREMENT_REQUESTED, actor=request.user, description=description,
            )
        if is_create or is_resubmit:
            if measurement_moves_order_status(order):
                order.status = OrderStatus.MEASUREMENT_REQUESTED
            order.touch_activity(ActivityKind.MEASUREMENT_REQUESTED, save=False)
            order.save()
            _notify_measurement_requested(instance, request.user)
        elif address_provided:
            order.save(update_fields=['address', 'updated_at'])
        return Response(
            MeasurementRequestSerializer(instance, context={'request': request}).data,
            status=status.HTTP_201_CREATED if is_create else status.HTTP_200_OK,
        )

    @action(detail=True, methods=['post'], url_path='set_link_measurement')
    def set_link_measurement(self, request, pk=None):
        """
        POST /orders/{id}/set_link_measurement/  Body: {measurement_id: int | null}
        Какой замер заказа брать для связки позиций КП с проёмами. null — последний.
        """
        order = self.get_object()
        if not request.user.has_manager_permissions and request.user.role != 'admin':
            return Response(
                {'detail': 'Выбирать замер для связки может только менеджер.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        mid = request.data.get('measurement_id')
        if mid in (None, '', 'null'):
            order.link_measurement = None
        else:
            m = order.measurements().filter(pk=mid).first()
            if m is None:
                return Response({'detail': 'Такого замера в заказе нет.'}, status=status.HTTP_400_BAD_REQUEST)
            order.link_measurement = m
        order.save(update_fields=['link_measurement'])
        return Response(OrderDetailSerializer(order, context={'request': request}).data)

    # ---------- Phase 3.5: применить связанный замер к позициям заказа ----------
    @action(detail=True, methods=['post'], url_path='apply_measurement_to_items')
    def apply_measurement_to_items(self, request, pk=None):
        """
        POST /orders/{id}/apply_measurement_to_items/
        Берёт привязанные MeasurementOpening (через order_item FK) и переносит данные
        в OrderItem: тип двери, открывание, высоту, ширину (= желаемая ?? рек.дверь ?? текущая)
        и рекомендованный размер проёма.
        """
        order = self.get_object()
        # Связки и применение замера — только менеджер/admin. СМ только делает замер.
        if not request.user.has_manager_permissions and request.user.role != 'admin':
            return Response(
                {'detail': 'Обрабатывать замер (связывать проёмы) может только менеджер.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        mr = MeasurementRequest.objects.filter(order=order).first()
        m = order.measurement_for_linking()
        if not mr or m is None:
            return Response(
                {'detail': 'Замер по заказу не создан'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        linked_openings = list(
            m.openings.filter(order_item__order_id=order.id).select_related('order_item')
        )
        if not linked_openings:
            return Response(
                {'detail': 'Нет связанных позиций — сначала сохраните связки'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        for op in linked_openings:
            item = op.order_item
            # Заполняем ТОЛЬКО пустые поля позиции и НЕ затираем уже заполненные —
            # правки менеджера приоритетнее. Иначе повторное «Заполнить по замеру»
            # откатывало бы вручную исправленные размеры обратно к значениям из КП.
            # Для точечной замены под замер есть инлайн-кнопка «Изменить размер двери».
            if op.room_name and not (item.room_name or '').strip():
                item.room_name = op.room_name
            if op.door_type and not item.door_type:
                item.door_type = op.door_type
            if op.opening_type and not item.opening_type:
                item.opening_type = op.opening_type
            new_h = op.recommended_door_height
            new_w = op.recommended_door_width
            if new_h and not item.door_height:
                item.door_height = new_h
            if new_w and not item.door_width:
                item.door_width = new_w
            # Двустворчатая: переносим и ширины полотен («800 + 800»)
            if op.recommended_door_width_parts and not (item.door_width_parts or '').strip():
                item.door_width_parts = op.recommended_door_width_parts
            if op.recommended_opening_height and not item.recommended_opening_height:
                item.recommended_opening_height = op.recommended_opening_height
            if op.recommended_opening_width and not item.recommended_opening_width:
                item.recommended_opening_width = op.recommended_opening_width
            item.save(update_fields=[
                'room_name', 'door_type', 'opening_type', 'door_height', 'door_width',
                'door_width_parts',
                'recommended_opening_height', 'recommended_opening_width',
            ])

        order.touch_activity(ActivityKind.ITEMS_CHANGED)
        return Response(
            OrderDetailSerializer(order, context={'request': request}).data,
        )

    # ---------- Phase 5: переходы статусов производства/отгрузки ----------
    @action(detail=True, methods=['post'], url_path='transition')
    @transaction.atomic
    def transition(self, request, pk=None):
        """
        POST /orders/{id}/transition/  Body: {status, production_deadline?, production_start_date?}
        Переходы paid → in_production → on_warehouse → shipped → completed (+ cancelled).
        Каждый переход пишет в журнал и шлёт уведомления (метод mark_* модели).
        """
        from django.utils.dateparse import parse_date
        order = self.get_object()
        if request.user.role not in ('manager', 'admin', 'leader', 'multi_city_leader', 'group_leader'):
            return Response(
                {'detail': 'Менять статус заказа может только менеджер/руководитель.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        target = request.data.get('status')
        actor = request.user
        if target == OrderStatus.PAID:
            order.mark_paid(actor=actor)
        elif target == OrderStatus.IN_PRODUCTION:
            order.mark_in_production(
                deadline=parse_date(request.data.get('production_deadline') or '') or None,
                start_date=parse_date(request.data.get('production_start_date') or '') or None,
                actor=actor,
            )
        elif target == OrderStatus.ON_WAREHOUSE:
            order.mark_on_warehouse(actor=actor)
        elif target == OrderStatus.SHIPPED:
            order.mark_shipped(actor=actor)
        elif target == OrderStatus.COMPLETED:
            order.mark_completed(actor=actor)
        elif target == OrderStatus.CANCELLED:
            order.mark_cancelled(validated_refusal(request.data.get('refusal')), actor=actor)
        elif target == OrderStatus.ACTIVE:
            order.refresh_from_db(from_queryset=Order.objects.select_for_update())
            if order.status not in (OrderStatus.CANCELLED, OrderStatus.COMPLETED):
                return Response(
                    {'detail': 'Вернуть в «Создан» можно только заказы со статусом «Не актуален» или «Выполнен».'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            order.mark_restored(actor=actor)
        else:
            return Response(
                {'detail': f'Недопустимый целевой статус: {target}'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return Response(OrderDetailSerializer(order, context={'request': request}).data)

    # ---------- Уведомление клиенту о недозвоне (СМ, с момента заявки) ----------
    @action(detail=True, methods=['post'], url_path='notify_client_call_failed')
    def notify_client_call_failed(self, request, pk=None):
        """
        SMS клиенту «Не дозвонились по замеру...». Доступно СМ сразу после
        создания заявки на замер — замер ещё может быть не создан.
        Телефон СМ: из замера, если он есть, иначе — текущий пользователь.
        """
        order = self.get_object()
        mr = MeasurementRequest.objects.filter(order=order).first()
        if not mr:
            return Response(
                {'detail': 'По заказу нет заявки на замер.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        m = Measurement.objects.filter(request=mr).select_related('service_manager').first()
        sm_user = (m.service_manager if m and m.service_manager_id else None) or request.user
        _, sm_phone = _sm_name_phone(sm_user)
        phone = mr.contact_phone or order.contact_phone
        ok = send_client_sms(
            order, phone,
            sms_templates.call_failed(sm_phone),
            actor=request.user,
        )
        if not ok:
            return Response(
                {'detail': 'Не удалось отправить SMS (проверьте номер контакта).'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return Response({'detail': 'Уведомление отправлено', 'phone': phone})

    # ---------- Phase 5: журнал событий заказа ----------
    @action(detail=True, methods=['get'], url_path='activity_log')
    def activity_log(self, request, pk=None):
        """История событий по заказу (Лист 6)."""
        order = self.get_object()
        logs = order.activity_logs.select_related('actor')[:200]
        return Response(OrderActivityLogSerializer(logs, many=True).data)

    # ---------- «Неактуален»: СМ помечает, менеджер решает ----------
    #
    # Действия висят на заказе, а не на замере: клиент может отказаться ещё до
    # того, как СМ назначил дату и замер появился. Признак хранится на заявке —
    # она есть с самого начала.

    def _measurement_request(self):
        order = self.get_object()
        return order, MeasurementRequest.objects.select_for_update().filter(order=order).first()

    @action(detail=True, methods=['post'], url_path='mark_measurement_irrelevant')
    @transaction.atomic
    def mark_measurement_irrelevant(self, request, pk=None):
        """СМ помечает замер (или ещё не назначенную заявку) неактуальным."""
        if not request.user.can_manage_service and request.user.role not in ('admin', 'leader', 'multi_city_leader', 'group_leader'):
            return Response(
                {'detail': 'Пометить замер неактуальным может только сервис-менеджер.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        order, mr = self._measurement_request()
        if mr is None:
            return Response(
                {'detail': 'По заказу нет заявки на замер.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        measurement = getattr(mr, 'measurement', None)
        if measurement and measurement.is_done:
            return Response(
                {'detail': 'Замер уже выполнен — пометить его неактуальным нельзя.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if mr.is_irrelevant:
            return Response(
                {'detail': 'Замер уже признан неактуальным.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        reason = (request.data.get('reason') or '').strip()[:500]
        mr.irrelevant_requested_at = timezone.now()
        mr.irrelevant_requested_by = request.user
        mr.irrelevant_reason = reason
        mr.save(update_fields=[
            'irrelevant_requested_at', 'irrelevant_requested_by', 'irrelevant_reason',
        ])

        description = 'СМ пометил замер как неактуальный'
        if reason:
            description = f'{description}. Причина: {reason}'
        order.log_activity(ActivityKind.MEASUREMENT_SCHEDULED, actor=request.user, description=description)
        _push_about_irrelevant(
            order, recipient=order.manager, actor=request.user,
            title=f'Замер по заказу #{order.id} помечен неактуальным',
            body=reason or 'Сервис-менеджер считает замер неактуальным — подтвердите или оставьте в работе',
        )
        return Response(MeasurementRequestSerializer(mr, context={'request': request}).data)

    @action(detail=True, methods=['post'], url_path='confirm_measurement_irrelevant')
    @transaction.atomic
    def confirm_measurement_irrelevant(self, request, pk=None):
        """Менеджер подтверждает: заявка уходит в «Неактуальные» и из работы пропадает."""
        if request.user.role not in ('manager', 'admin', 'leader', 'multi_city_leader', 'group_leader'):
            return Response(
                {'detail': 'Решение по неактуальности принимает менеджер.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        order, mr = self._measurement_request()
        if mr is None or not mr.irrelevant_requested_at:
            return Response(
                {'detail': 'Замер не помечен неактуальным — подтверждать нечего.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        mr.is_irrelevant = True
        mr.irrelevant_confirmed_at = timezone.now()
        mr.irrelevant_confirmed_by = request.user
        mr.save(update_fields=[
            'is_irrelevant', 'irrelevant_confirmed_at', 'irrelevant_confirmed_by',
        ])

        order.log_activity(
            ActivityKind.MEASUREMENT_SCHEDULED, actor=request.user,
            description='Менеджер подтвердил неактуальность замера',
        )
        _push_about_irrelevant(
            order, recipient=mr.irrelevant_requested_by, actor=request.user,
            title=f'Замер по заказу #{order.id} признан неактуальным',
            body='Менеджер подтвердил неактуальность — замер снят с работы',
        )
        return Response(MeasurementRequestSerializer(mr, context={'request': request}).data)

    @action(detail=True, methods=['post'], url_path='keep_measurement_relevant')
    @transaction.atomic
    def keep_measurement_relevant(self, request, pk=None):
        """Менеджер оставляет замер актуальным: пометка снимается."""
        if request.user.role not in ('manager', 'admin', 'leader', 'multi_city_leader', 'group_leader'):
            return Response(
                {'detail': 'Решение по неактуальности принимает менеджер.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        order, mr = self._measurement_request()
        if mr is None or not mr.irrelevant_requested_at:
            return Response(
                {'detail': 'Замер не помечен неактуальным.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        comment = (request.data.get('comment') or '').strip()[:500]
        notify = mr.irrelevant_requested_by
        mr.irrelevant_requested_at = None
        mr.irrelevant_requested_by = None
        mr.irrelevant_reason = ''
        mr.is_irrelevant = False
        mr.irrelevant_confirmed_at = None
        mr.irrelevant_confirmed_by = None
        mr.save(update_fields=[
            'irrelevant_requested_at', 'irrelevant_requested_by', 'irrelevant_reason',
            'is_irrelevant', 'irrelevant_confirmed_at', 'irrelevant_confirmed_by',
        ])

        description = 'Менеджер оставил замер актуальным'
        if comment:
            description = f'{description}. Комментарий: {comment}'
        order.log_activity(ActivityKind.MEASUREMENT_SCHEDULED, actor=request.user, description=description)
        _push_about_irrelevant(
            order, recipient=notify, actor=request.user,
            title=f'Замер по заказу #{order.id} остаётся в работе',
            body=comment or 'Менеджер не подтвердил неактуальность — замер нужно выполнить',
        )
        return Response(MeasurementRequestSerializer(mr, context={'request': request}).data)

    @action(detail=True, methods=['post'])
    @transaction.atomic
    def resubmit_irrelevant_measurement_request(self, request, pk=None):
        """Возвращает в работу заявку, по которой замер ещё не создавался."""
        if request.user.role not in ('manager', 'admin', 'leader', 'multi_city_leader', 'group_leader'):
            raise PermissionDenied('Подать повторную заявку может только менеджер.')
        order, mr = self._measurement_request()
        if mr is None or not mr.is_irrelevant or mr.measurement is not None:
            raise ValidationError({'detail': 'Повторно подать можно только неактуальную заявку без замера.'})

        _clear_measurement_irrelevance(mr)
        description = 'Неактуальная заявка на замер подана повторно'
        if measurement_moves_order_status(order):
            order.change_status(OrderStatus.MEASUREMENT_REQUESTED, actor=request.user, description=description)
        else:
            order.log_activity(ActivityKind.MEASUREMENT_REQUESTED, actor=request.user, description=description)
        order.touch_activity(ActivityKind.MEASUREMENT_REQUESTED)
        return Response(MeasurementRequestSerializer(mr, context={'request': request}).data)

    # ---------- красивое КП ----------

    @action(detail=True, methods=['get', 'post'], url_path='pretty-offer')
    def pretty_offer(self, request, pk=None):
        """
        GET — красивое КП по заказу, POST — «Сформировать красивое КП» (п.3 ТЗ).

        POST идемпотентен: повторное нажатие подтягивает новые проёмы заказа и
        пробует подобрать картинки тем, у кого их нет, ничего не затирая.
        """
        from .pretty_offer import build_or_refresh

        order = self.get_object()
        if request.method == 'POST':
            offer = build_or_refresh(order, actor=request.user)
        else:
            offer = getattr(order, 'pretty_offer', None)
            if offer is None:
                return Response(
                    {'detail': 'Красивое КП по этому заказу ещё не сформировано.'},
                    status=status.HTTP_404_NOT_FOUND,
                )
        serializer = PrettyOfferSerializer(offer, context={'request': request})
        return Response(
            serializer.data,
            status=status.HTTP_201_CREATED if request.method == 'POST' else status.HTTP_200_OK,
        )

    @action(detail=True, methods=['get'], url_path='pretty-offer/clarifications')
    def pretty_offer_clarifications(self, request, pk=None):
        """
        Проёмы, по которым не удалось однозначно определить модель и цвет,
        вместе с тем, что распознал матчер, — данные окна уточнения (п.5 ТЗ).
        """
        from .pretty_offer import clarification_items

        offer = self._get_pretty_offer()
        if offer is None:
            return Response(
                {'detail': 'Красивое КП по этому заказу ещё не сформировано.'},
                status=status.HTTP_404_NOT_FOUND,
            )
        return Response(clarification_items(offer))

    @action(detail=True, methods=['get'], url_path='pretty-offer/source-images')
    def pretty_offer_source_images(self, request, pk=None):
        """Картинки заказа и замера, которые можно вставить в КП (п.11 ТЗ)."""
        from .pretty_offer import available_source_images

        order = self.get_object()
        return Response(available_source_images(order))

    @action(detail=True, methods=['get'], url_path='pretty-offer/pdf')
    def pretty_offer_pdf(self, request, pk=None):
        """Готовый PDF красивого КП."""
        from django.http import HttpResponse
        from .pdf_pretty_offer import render_pretty_offer

        offer = self._get_pretty_offer()
        if offer is None:
            return Response(
                {'detail': 'Красивое КП по этому заказу ещё не сформировано.'},
                status=status.HTTP_404_NOT_FOUND,
            )
        try:
            pdf = render_pretty_offer(offer)
        except Exception as exc:
            import logging
            logging.getLogger(__name__).exception(
                'Ошибка генерации красивого КП по заказу #%s: %s', offer.order_id, exc
            )
            return Response(
                {'detail': 'Не удалось сгенерировать PDF.'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )
        response = HttpResponse(pdf, content_type='application/pdf')
        response['Content-Disposition'] = f'inline; filename="kp_{offer.order_id}.pdf"'
        return response

    def _get_pretty_offer(self):
        return getattr(self.get_object(), 'pretty_offer', None)


class OrderItemViewSet(viewsets.ModelViewSet):
    """
    CRUD позиций заказа (`/order-items/`). Используется для точечных правок
    одной позиции (PATCH), напр. inline-кнопки «Изменить размер двери» в OrderDetail.
    """
    permission_classes = [IsAuthenticated]
    serializer_class = OrderItemWriteSerializer
    http_method_names = ['get', 'patch', 'put', 'delete', 'head', 'options']

    def get_queryset(self):
        accessible_orders = get_orders_queryset_for_user(self.request.user).values_list('id', flat=True)
        qs = OrderItem.objects.filter(order_id__in=list(accessible_orders))
        order_id = self.request.query_params.get('order')
        if order_id:
            qs = qs.filter(order_id=order_id)
        return qs

    def perform_update(self, serializer):
        from .recommendations import (
            DOUBLE_DOOR_TYPE, NO_AUTO_RECOMMENDATION_TYPES, sum_door_width_parts,
        )

        changed = serializer.validated_data
        item = serializer.save()
        # Двустворчатая: ширина полотен приходит строкой-суммой («800 + 800»),
        # числовая door_width = их сумма, от неё считается рек. проём (+100).
        if item.door_type == DOUBLE_DOOR_TYPE and 'door_width_parts' in changed:
            total = sum_door_width_parts(item.door_width_parts)
            if total:
                item.door_width = total
                changed = {**changed, 'door_width': total}
        elif item.door_type != DOUBLE_DOOR_TYPE and item.door_width_parts:
            item.door_width_parts = ''
        # Сдвижная / «другое»: рек. проём заполняет пользователь, авторасчёта нет
        if item.door_type not in NO_AUTO_RECOMMENDATION_TYPES:
            # Правка размера двери пересчитывает рекомендованный проём (дверь +70/+100).
            # Исключение: если рек. проём задан в этом же запросе явно — оставляем его
            # (менеджер решил переопределить, его мнение приоритетнее КП/замера).
            if 'door_height' in changed and 'recommended_opening_height' not in changed and item.door_height:
                item.recommended_opening_height = item.door_height + 70
            if 'door_width' in changed and 'recommended_opening_width' not in changed and item.door_width:
                item.recommended_opening_width = item.door_width + 100
        item.save(update_fields=[
            'door_width', 'door_width_parts',
            'recommended_opening_height', 'recommended_opening_width',
        ])
        item.order.touch_activity(ActivityKind.ITEMS_CHANGED)


class OrderActionReminderViewSet(viewsets.ModelViewSet):
    """CRUD напоминаний (наработок). Видны напоминания доступных пользователю заказов."""
    permission_classes = [IsAuthenticated]
    serializer_class = OrderActionReminderSerializer
    filter_backends = [DjangoFilterBackend, OrderingFilter]
    filterset_fields = ['order', 'done']
    ordering = ['done', 'due_at']

    def get_queryset(self):
        user = self.request.user
        accessible_ids = list(get_orders_queryset_for_user(user).values_list('id', flat=True))
        qs = OrderActionReminder.objects.filter(order_id__in=accessible_ids).select_related(
            'order', 'created_by'
        )
        if self.action == 'mark_done':
            qs = qs.select_for_update(of=('self', 'order'))
        if self.request.query_params.get('mine') == 'true':
            qs = qs.filter(created_by=user)
        # Списки «на сегодня / завтра / просрочено» — без закрытых заказов
        if any(self.request.query_params.get(k) == 'true' for k in ('today', 'tomorrow', 'overdue')):
            qs = qs.exclude(order__status__in=CLOSED_ORDER_STATUSES)
        if self.request.query_params.get('today') == 'true':
            today = timezone.localdate()
            qs = qs.filter(due_at__date=today, done=False)
        if self.request.query_params.get('tomorrow') == 'true':
            tomorrow = timezone.localdate() + timedelta(days=1)
            qs = qs.filter(due_at__date=tomorrow, done=False)
        if self.request.query_params.get('overdue') == 'true':
            qs = qs.filter(due_at__lt=timezone.now(), done=False)
        return qs

    def perform_create(self, serializer):
        self._check_order_scope(serializer)
        reminder = serializer.save(created_by=self.request.user)
        reminder.order.touch_activity(ActivityKind.UPDATED)

    def perform_update(self, serializer):
        self._check_order_scope(serializer)
        super().perform_update(serializer)

    def _check_order_scope(self, serializer):
        order = serializer.validated_data.get('order')
        if self.request.user.role in ('group_leader', 'multi_city_leader') and order:
            if not get_orders_queryset_for_user(self.request.user).filter(pk=order.pk).exists():
                raise PermissionDenied('Заказ другого салона.')

    @action(detail=True, methods=['post'])
    @transaction.atomic
    def mark_done(self, request, pk=None):
        """
        Закрывает напоминание. Опционально меняет статус заказа.
        Передаём `new_status` (один из OrderStatus) — будет применён к заказу
        и создаст новое напоминание-«заглушка», если заказчик хочет следующее действие.
        Также можно передать `next_action_text` + `next_action_due_at` для авто-создания
        следующего напоминания.
        """
        reminder = self.get_object()
        reminder.done = True
        reminder.done_at = timezone.now()
        reminder.save(update_fields=['done', 'done_at'])

        new_status = request.data.get('new_status')
        order = reminder.order
        if new_status == OrderStatus.CANCELLED:
            order.mark_cancelled(validated_refusal(request.data.get('refusal')), actor=request.user)
        elif new_status and new_status in dict(OrderStatus.choices):
            order.change_status(
                new_status, actor=request.user,
                description='Смена статуса при закрытии напоминания',
            )

        # Авто-создание следующего напоминания
        next_text = request.data.get('next_action_text')
        next_due = request.data.get('next_action_due_at')
        next_reminder = None
        if next_text and next_due:
            # next_due приходит строкой (ISO). Парсим в datetime, иначе in-memory
            # объект хранит строку и сериализатор падает на is_overdue (str < datetime).
            from django.utils.dateparse import parse_datetime
            parsed_due = parse_datetime(next_due) if isinstance(next_due, str) else next_due
            if parsed_due is None:
                return Response(
                    {'detail': 'Неверный формат даты следующего действия (next_action_due_at).'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if timezone.is_naive(parsed_due):
                parsed_due = timezone.make_aware(parsed_due)
            next_reminder = OrderActionReminder.objects.create(
                order=order,
                action_text=str(next_text)[:500],
                due_at=parsed_due,
                created_by=request.user,
            )

        result = OrderActionReminderSerializer(reminder).data
        if next_reminder:
            result['next_reminder'] = OrderActionReminderSerializer(next_reminder).data
        return Response(result)

    @action(detail=True, methods=['post'])
    def reschedule(self, request, pk=None):
        reminder = self.get_object()
        new_due = request.data.get('due_at')
        if not new_due:
            return Response({'detail': 'due_at обязателен'}, status=status.HTTP_400_BAD_REQUEST)
        reminder.due_at = new_due
        reminder.done = False
        reminder.done_at = None
        reminder.notified = False
        reminder.save()
        return Response(OrderActionReminderSerializer(reminder).data)


class WorkshopViewSet(viewsets.ReadOnlyModelViewSet):
    """Список Наработок — заказы менеджера со связкой ближайшее напоминание + статус + телефон."""
    permission_classes = [IsAuthenticated]
    serializer_class = WorkshopOrderSerializer
    filter_backends = [DjangoFilterBackend, NumberAwareSearchFilter, OrderingFilter]
    filterset_fields = {'status': ['exact', 'in'], 'salon': ['exact'], 'manager': ['exact']}
    # Поиск по любому из полей таблицы (как в рекламациях)
    search_fields = [
        'id', 'kp_number', 'client_name', 'address', 'contact_phone',
        'comment', 'salon__name', 'manager__first_name', 'manager__last_name',
        'manager__username', 'action_reminders__action_text',
        'designer__full_name', 'designer__studio',
    ]
    ordering_fields = ['created_at', 'last_activity_at', 'status', 'client_name', 'kp_number']
    ordering = ['-last_activity_at']

    def get_queryset(self):
        user = self.request.user
        qs = get_orders_queryset_for_user(user).select_related('designer')
        wanted = requested_statuses(self.request)
        reason = self.request.query_params.get('refusal_reason')
        purchase_reason = self.request.query_params.get('purchase_reason')
        if reason or purchase_reason:
            qs = qs.filter(status=OrderStatus.CANCELLED)
            if reason:
                qs = qs.filter(refusal__reason=reason)
            if purchase_reason:
                qs = qs.filter(refusal__reason='bought_elsewhere', refusal__purchase_reason=purchase_reason)
        elif OrderStatus.CANCELLED in wanted:
            qs = qs.filter(Q(status=OrderStatus.CANCELLED) | ~Q(measurement_request__is_irrelevant=True))
        else:
            qs = qs.exclude(status=OrderStatus.CANCELLED).exclude(measurement_request__is_irrelevant=True)
        # Подгружаем ближайшее активное напоминание
        qs = qs.prefetch_related(
            Prefetch(
                'action_reminders',
                queryset=OrderActionReminder.objects.filter(done=False).order_by('due_at'),
                to_attr='_active_reminders',
            )
        )
        # Фильтры из ТЗ Workshop
        if self.request.query_params.get('mine') == 'true':
            qs = qs.filter(manager=user)
        qs = apply_people_filters(qs, self.request)
        params = self.request.query_params
        qs = with_workshop_amount(qs)
        bounds = WorkshopAmountRangeSerializer(data=params)
        bounds.is_valid(raise_exception=True)
        if 'amount_min' in bounds.validated_data:
            qs = qs.filter(order_amount__gte=bounds.validated_data['amount_min'])
        if 'amount_max' in bounds.validated_data:
            qs = qs.filter(order_amount__lte=bounds.validated_data['amount_max'])
        reminder_today = params.get('with_reminder_today') == 'true'
        reminder_tomorrow = params.get('with_reminder_tomorrow') == 'true'
        reminder_overdue = params.get('with_overdue_reminder') == 'true'
        if reminder_today or reminder_tomorrow or reminder_overdue:
            qs = qs.exclude(status__in=CLOSED_ORDER_STATUSES)
        if reminder_today:
            today = timezone.localdate()
            qs = qs.filter(action_reminders__due_at__date=today, action_reminders__done=False).distinct()
        if reminder_tomorrow:
            tomorrow = timezone.localdate() + timedelta(days=1)
            qs = qs.filter(action_reminders__due_at__date=tomorrow, action_reminders__done=False).distinct()
        if reminder_overdue:
            qs = qs.filter(action_reminders__due_at__lt=timezone.now(), action_reminders__done=False).distinct()
        return qs

    def get_serializer(self, *args, **kwargs):
        # Прокидываем _next_reminder в инстанс заказа
        serializer = super().get_serializer(*args, **kwargs)
        return serializer

    def list(self, request, *args, **kwargs):
        qs = self.filter_queryset(self.get_queryset())
        for order in qs:
            active = getattr(order, '_active_reminders', None)
            order._next_reminder = active[0] if active else None
        page = self.paginate_queryset(qs)
        if page is not None:
            serializer = self.get_serializer(page, many=True)
            return self.get_paginated_response(serializer.data)
        serializer = self.get_serializer(qs, many=True)
        return Response(serializer.data)


# ==================== Phase 3: Замер ====================

def get_measurements_queryset_for_user(user):
    """
    ACL для замеров — те же правила, что и для заказов. Монтажнику заказы не
    видны, но замеры своего города он смотрит (без права правки, см.
    InstallerReadOnly).
    """
    if user.role == 'installer':
        if not user.city_id:
            return Measurement.objects.none()
        qs = Measurement.objects.filter(request__order__salon__city_id=user.city_id)
    else:
        accessible_orders = get_orders_queryset_for_user(user).values_list('id', flat=True)
        qs = Measurement.objects.filter(request__order_id__in=list(accessible_orders))
    return qs.select_related(
        'request', 'request__order', 'request__order__manager',
        'request__order__salon', 'service_manager',
    ).prefetch_related(
        'openings',
        'openings__attachments',
        'attachments',
        'signatures',
        'request__order__attachments',
        'request__order__attachments__order_item',
    )


# ---- Папки замеров для дашборда СМ (Фаза 6) ----
MEASUREMENT_FOLDERS = [
    ('unscheduled', 'Назначить замер'),
    ('scheduled', 'Замер запланирован'),
    ('today', 'Сегодня замер'),
    ('drafts', 'Черновики'),
    ('done', 'Замер выполнен'),
    ('irrelevant', 'Неактуальные'),
]


def exclude_parked_measurements(qs):
    """
    Невыполненный замер заказа в «Создан» / «Выполнен» / «Не актуален» — не в
    работе: заказ вернули из «Не актуален», а заявку менеджер ещё не подал заново
    (или заказ закрыли). В рабочие папки СМ такой замер не попадает; выполненные
    остаются.
    """
    return qs.exclude(
        is_done=False,
        request__order__status__in=MEASUREMENT_PARKED_ORDER_STATUSES,
    )


def apply_measurement_folder(qs, folder, user):
    """
    Фильтр папки замеров. Неизвестная папка → без изменений.

    Подтверждённые неактуальные замеры видны только в своей папке: в рабочих
    папках им делать нечего, но и удалять их нельзя — по ним остаётся история.
    """
    if folder == 'irrelevant':
        return qs.filter(Q(request__is_irrelevant=True) | Q(archived_irrelevant_at__isnull=False))
    qs = exclude_parked_measurements(qs.filter(request__is_irrelevant=False, archived_irrelevant_at__isnull=True))
    if folder == 'unscheduled':
        return qs.filter(measurement_date__isnull=True, is_done=False)
    if folder == 'scheduled':
        return qs.filter(measurement_date__isnull=False, is_done=False)
    if folder == 'today':
        return qs.filter(measurement_date__date=timezone.localdate(), is_done=False)
    if folder == 'drafts':
        return qs.filter(is_draft=True, is_done=False)
    if folder == 'done':
        return qs.filter(is_done=True)
    if folder == 'mine':
        return qs.filter(service_manager=user)
    return qs


def irrelevant_requests_without_measurement(user):
    """
    Заявки, признанные неактуальными до того, как СМ назначил замер.

    Объекта замера у них нет, поэтому фильтр папки (он идёт по замерам) их не
    видит — в «Неактуальных» такие заявки приходится добавлять отдельно.
    Статус заказа здесь не важен: строка архивная, работать по ней не нужно.
    """
    accessible = get_orders_queryset_for_user(user).values_list('id', flat=True)
    return MeasurementRequest.objects.filter(
        order_id__in=list(accessible),
        measurements__isnull=True,
        is_irrelevant=True,
    ).select_related('order', 'order__manager', 'order__salon')


class InstallerReadOnly(permissions.BasePermission):
    """Монтажник замеры только смотрит: любые изменения — 403."""
    message = 'Монтажник может только просматривать замеры.'

    def has_permission(self, request, view):
        return request.method in permissions.SAFE_METHODS or request.user.role != 'installer'


class MeasurementViewSet(viewsets.ModelViewSet):
    """
    CRUD замеров. Доступен СМ (свой город), менеджеру (свой салон), admin/leader.
    """
    permission_classes = [IsAuthenticated, InstallerReadOnly]
    filter_backends = [DjangoFilterBackend, NumberAwareSearchFilter, OrderingFilter]
    filterset_fields = ['is_done', 'is_processed', 'is_draft', 'service_manager']
    search_fields = [
        'id', 'request__order__id', 'request__order__client_name',
        'request__order__address', 'request__order__kp_number',
        'request__contact_name', 'request__contact_phone',
    ]
    ordering_fields = ['created_at', 'measurement_date', 'done_at']
    ordering = ['-created_at']

    def get_queryset(self):
        qs = get_measurements_queryset_for_user(self.request.user)
        folder = self.request.query_params.get('folder')
        if folder:
            qs = apply_measurement_folder(qs, folder, self.request.user)
        # «Кроме выполненных и неактуальных» — на вкладке «Все»: скрываем выполненные
        # замеры и замеры по неактуальным (отменённым) заказам.
        if self.request.query_params.get('exclude_finished') == 'true':
            qs = qs.exclude(is_done=True).exclude(request__order__status='cancelled')
        qs = apply_people_filters(qs, self.request, 'request__order__')
        return qs

    def filter_queryset(self, queryset):
        qs = super().filter_queryset(queryset)
        # «Сегодня замер» — по времени выезда, с самого раннего: СМ видит свой день
        # по порядку и не открывает каждый замер, чтобы вспомнить, во сколько назначил.
        # Явная сортировка из запроса (?ordering=) важнее.
        if (
            self.request.query_params.get('folder') == 'today'
            and not self.request.query_params.get('ordering')
        ):
            qs = qs.order_by('measurement_date', 'id')
        return qs

    @action(detail=False, methods=['get'], url_path='folder_counts')
    def folder_counts(self, request):
        """Счётчики по папкам замеров для дашборда СМ (Фаза 6)."""
        base = get_measurements_queryset_for_user(request.user)
        mine = request.query_params.get('mine') == 'true'
        if mine:
            base = base.filter(service_manager=request.user)
        result = []
        for folder, label in MEASUREMENT_FOLDERS:
            count = apply_measurement_folder(base, folder, request.user).count()
            # Заявки без замера считаем так же, как показываем в списке. При
            # mine=true их пропускаем: СМ у такой заявки ещё нет, «своей» она
            # быть не может.
            if folder == 'irrelevant' and not mine:
                count += irrelevant_requests_without_measurement(request.user).count()
            result.append({'folder': folder, 'label': label, 'count': count})
        return Response(result)

    def list(self, request, *args, **kwargs):
        """
        Список замеров + строки-заявки, по которым замер ещё не создан.

        В папке «Назначить замер» и «Все» дополнительно показываем заявки без
        созданного замера (заказ не в «Создан» / «Выполнен» / «Не актуален») — иначе
        СМ не видел бы в «Замерах» заявки, которые нужно взять в работу (они висели
        только в «Заказах»). Такие строки помечены is_request_only и ведут в заказ.
        """
        qs = self.filter_queryset(self.get_queryset())
        folder = request.query_params.get('folder')
        # Фильтр папки уже отсёк неактуальные; на вкладке «Все» (папки нет)
        # убираем их здесь. В get_queryset этого делать нельзя — тогда
        # у карточки самого неактуального замера отвалится открытие.
        if folder != 'irrelevant':
            qs = exclude_parked_measurements(qs.filter(request__is_irrelevant=False, archived_irrelevant_at__isnull=True))
        ctx = self.get_serializer_context()
        rows = MeasurementListSerializer(qs, many=True, context=ctx).data

        pending = None
        if folder in (None, '', 'unscheduled'):
            pending = self._pending_requests(request)
        elif folder == 'irrelevant':
            # Заявку могли признать неактуальной до того, как СМ назначил замер:
            # объекта замера нет, и фильтр по замерам такую строку не найдёт —
            # без этой ветки она исчезала бы из всех папок разом.
            pending = self._search_requests(
                irrelevant_requests_without_measurement(request.user), request,
            )
        if pending is not None:
            pending_rows = PendingMeasurementRequestListSerializer(pending, many=True, context=ctx).data
            # Строки-заявки — сверху, затем существующие замеры
            rows = list(pending_rows) + list(rows)

        return Response(rows)

    def _pending_requests(self, request):
        """Заявки на замер по доступным заказам, у которых ещё нет объекта замера."""
        accessible = get_orders_queryset_for_user(request.user).values_list('id', flat=True)
        qs = MeasurementRequest.objects.filter(
            order_id__in=list(accessible),
            measurements__isnull=True,
            # Признанные неактуальными заявки из работы уходят — как и замеры
            is_irrelevant=False,
        ).exclude(
            order__status__in=MEASUREMENT_PARKED_ORDER_STATUSES,
        ).select_related('order', 'order__manager', 'order__salon')
        return self._search_requests(qs, request)

    @staticmethod
    def _search_requests(qs, request):
        """Поиск, фильтры по городу, салону, менеджеру и порядок для строк-заявок — как у списка замеров."""
        qs = apply_people_filters(qs, request, 'order__')
        search = (request.query_params.get('search') or '').strip()
        if search:
            qs = qs.filter(
                Q(order__id__icontains=search) |
                Q(order__client_name__icontains=search) |
                Q(order__address__icontains=search) |
                Q(order__kp_number__icontains=search) |
                Q(contact_name__icontains=search) |
                Q(contact_phone__icontains=search)
            )
        # По номеру заказа (убывание), а не по дате создания заявки — иначе порядок
        # выглядит хаотичным и не совпадает с видимыми в списке номерами
        return qs.order_by('-order_id')

    def get_serializer_class(self):
        if self.action == 'list':
            return MeasurementListSerializer
        return MeasurementSerializer

    def get_serializer_context(self):
        ctx = super().get_serializer_context()
        ctx['request'] = self.request
        return ctx

    # ---- Создание замера из заявки (СМ берёт заявку в работу) ----
    @action(detail=False, methods=['post'])
    def create_from_request(self, request):
        """
        Создаёт пустой замер из MeasurementRequest. Если уже есть — возвращает существующий.
        Тело: {request_id: int, measurement_date: ISO-datetime (optional)}
        Замер создаётся без проёмов — СМ добавляет их вручную.
        """
        request_id = request.data.get('request_id')
        if not request_id:
            return Response({'detail': 'Не указан request_id'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            mr = MeasurementRequest.objects.select_related('order').get(pk=request_id)
        except MeasurementRequest.DoesNotExist:
            return Response({'detail': 'Заявка не найдена'}, status=status.HTTP_404_NOT_FOUND)

        # ACL: только СМ/admin/leader того же города или менеджер заказа
        accessible = get_orders_queryset_for_user(request.user).filter(id=mr.order_id).exists()
        if not accessible:
            return Response({'detail': 'Нет доступа'}, status=status.HTTP_403_FORBIDDEN)

        m = mr.measurement
        is_create = m is None
        if is_create or (not m.measurement_date and request.data.get('measurement_date')):
            schedule = MeasurementScheduleSerializer(data=request.data)
            schedule.is_valid(raise_exception=True)
            if is_create:
                m = Measurement.objects.create(
                    request=mr, service_manager=request.user, **schedule.validated_data,
                )
            else:
                m.measurement_date = schedule.validated_data['measurement_date']
                m.measurement_end = schedule.validated_data.get('measurement_end')
                m.save(update_fields=['measurement_date', 'measurement_end', 'updated_at'])
            if m.measurement_date:
                send_client_sms(
                    mr.order, mr.contact_phone or mr.order.contact_phone,
                    sms_templates.measurement_scheduled(m.measurement_date, m.measurement_end),
                    actor=request.user,
                )

        # Если назначили дату при создании — статус scheduled.
        # Учитываем и measurement_not_planned: cron мог пометить заказ как «не
        # запланирован» (>1 раб. дня без даты), а СМ затем создаёт замер сразу с датой —
        # тогда статус тоже должен стать «запланирован», иначе в списке висело
        # «Замер не запланирован» при уже назначенной дате.
        if m.measurement_date and mr.order.status in (
            OrderStatus.MEASUREMENT_REQUESTED, OrderStatus.MEASUREMENT_NOT_PLANNED,
        ):
            mr.order.status = OrderStatus.MEASUREMENT_SCHEDULED
            mr.order.touch_activity(ActivityKind.MEASUREMENT_SCHEDULED, save=False)
            mr.order.save()

        return Response(
            MeasurementSerializer(m, context={'request': request}).data,
            status=status.HTTP_201_CREATED if is_create else status.HTTP_200_OK,
        )

    # ---- Назначить дату/время замера ----
    @action(detail=True, methods=['post'])
    def schedule(self, request, pk=None):
        m = self.get_object()
        if m.is_irrelevant:
            raise ValidationError({'detail': 'Замер признан неактуальным. Назначьте повторный замер.'})
        schedule = MeasurementScheduleSerializer(data=request.data)
        schedule.is_valid(raise_exception=True)
        date = schedule.validated_data.get('measurement_date')
        if not date:
            return Response({'detail': 'Не указана дата'}, status=status.HTTP_400_BAD_REQUEST)
        if (m.measurement_date, m.measurement_end) == (date, schedule.validated_data.get('measurement_end')):
            return Response(MeasurementSerializer(m, context={'request': request}).data)
        had_date = m.measurement_date is not None
        m.measurement_date = date
        m.measurement_end = schedule.validated_data.get('measurement_end')
        m.save(update_fields=['measurement_date', 'measurement_end', 'updated_at'])
        order = m.request.order
        # MEASUREMENT_NOT_DONE обязателен в списке: если дата прошла, крон
        # помечает заказ «Замер не выполнен», и СМ переносит замер именно из
        # этого состояния. Без него заказ так и оставался в папке «Не выполнен»
        # с уже назначенной новой датой.
        if not m.is_done and order.status in (
            OrderStatus.MEASUREMENT_REQUESTED, OrderStatus.MEASUREMENT_SCHEDULED,
            OrderStatus.MEASUREMENT_NOT_PLANNED, OrderStatus.MEASUREMENT_NOT_DONE,
        ):
            order.status = OrderStatus.MEASUREMENT_SCHEDULED
            order.touch_activity(ActivityKind.MEASUREMENT_SCHEDULED, save=False)
            order.save()
        # SMS контактному: назначение или перепланировка
        mr = m.request
        phone = mr.contact_phone or order.contact_phone
        text = (
            sms_templates.measurement_rescheduled(m.measurement_date, m.measurement_end) if had_date
            else sms_templates.measurement_scheduled(m.measurement_date, m.measurement_end)
        )
        send_client_sms(order, phone, text, actor=request.user)
        return Response(MeasurementSerializer(m, context={'request': request}).data)

    # ---- СМ заполняет условия объекта (лифт/лестница/готовность пола) ----
    @action(detail=True, methods=['post'], url_path='set_site_conditions')
    def set_site_conditions(self, request, pk=None):
        """
        POST /measurements/{id}/set_site_conditions/
        Body: {lift_available: bool|null, stairs_available: bool|null, floor_readiness: str}
        СМ во время замера заполняет условия подъёма/готовности пола (поля заказа).
        """
        m = self.get_object()
        order = m.request.order
        data = request.data
        if 'lift_available' in data:
            order.lift_available = data.get('lift_available')
        if 'stairs_available' in data:
            order.stairs_available = data.get('stairs_available')
        if 'carry_to_entrance' in data:
            order.carry_to_entrance = data.get('carry_to_entrance')
        if 'floor_number' in data:
            order.floor_number = (data.get('floor_number') or '')[:20]
        if 'floor_readiness' in data:
            order.floor_readiness = data.get('floor_readiness') or ''

        # Удалённость объекта хранится в самом замере: это условия выезда СМ
        measurement_fields = []
        if 'paid_on_site' in data:
            # Строку «false» bool() считал бы «да» — разбираем явно
            m.paid_on_site = data.get('paid_on_site') in (True, 1, '1', 'true', 'True', 'on')
            measurement_fields.append('paid_on_site')
        if 'distance_payment' in data:
            payment = data.get('distance_payment') or ''
            if payment and payment not in DistancePayment.values:
                return Response({'distance_payment': ['Неизвестный способ оплаты удалённости']},
                                status=status.HTTP_400_BAD_REQUEST)
            m.distance_payment = payment
            measurement_fields.append('distance_payment')
        if 'distance_km' in data:
            raw = data.get('distance_km')
            if raw in (None, ''):
                m.distance_km = None
            else:
                try:
                    km = Decimal(str(raw).replace(',', '.').strip())
                except (InvalidOperation, ValueError):
                    km = None
                if km is None or not km.is_finite() or km < 0 or km >= 100000:
                    return Response({'distance_km': ['Укажите расстояние в километрах числом']},
                                    status=status.HTTP_400_BAD_REQUEST)
                m.distance_km = km.quantize(Decimal('0.1'))
            measurement_fields.append('distance_km')

        order.save(update_fields=[
            'lift_available', 'stairs_available', 'carry_to_entrance',
            'floor_number', 'floor_readiness', 'updated_at',
        ])
        if measurement_fields:
            m.save(update_fields=[*measurement_fields, 'updated_at'])
        return Response(MeasurementSerializer(m, context={'request': request}).data)

    # ---- Сохранить в черновиках (СМ) ----
    @action(detail=True, methods=['post'])
    def save_draft(self, request, pk=None):
        """
        СМ сохраняет замер в черновиках: данные уже сохранены автосохранением,
        замер помечается черновиком, чтобы проверить и отредактировать позже.
        SMS клиенту не отправляется, статус заказа не меняется.
        """
        m = self.get_object()
        if m.is_done:
            return Response(
                {'detail': 'Замер уже выполнен — черновик недоступен.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        m.is_draft = True
        m.draft_saved_at = timezone.now()
        m.save(update_fields=['is_draft', 'draft_saved_at', 'updated_at'])
        return Response(MeasurementSerializer(m, context={'request': request}).data)

    # ---- Отметить выполненным (СМ) ----
    @action(detail=True, methods=['post'])
    def mark_done(self, request, pk=None):
        m = self.get_object()
        if m.is_irrelevant:
            return Response(
                {'detail': 'Замер признан неактуальным — выполнять его нечего.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        # План открывания не обязателен: бывают замеры на одну дверь, где схема
        # не нужна. Обязательными остаются только условия объекта.
        # Валидация: условия объекта обязательны (лифт, лестница, пронос, этаж)
        order = m.request.order
        missing = []
        if order.lift_available is None:
            missing.append('возможен ли подъём на лифте')
        if order.stairs_available is None:
            missing.append('возможен ли подъём по лестнице')
        if order.carry_to_entrance is None:
            missing.append('нужен ли пронос до подъезда')
        if not (order.floor_number or '').strip():
            missing.append('этаж')
        # Выбрали, кто платит за удалённость, — нужно и само расстояние
        if m.distance_payment and not m.distance_km:
            missing.append('расстояние в километрах')
        if missing:
            return Response(
                {'detail': f'Перед закрытием замера заполните условия объекта: {", ".join(missing)}.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        m.is_done = True
        m.done_at = timezone.now()
        m.is_draft = False
        m.save(update_fields=['is_done', 'done_at', 'is_draft', 'updated_at'])
        order = m.request.order
        if measurement_moves_order_status(order):
            order.status = OrderStatus.MEASUREMENT_DONE
        order.touch_activity(ActivityKind.MEASUREMENT_DONE, save=False)
        order.save()
        # SMS контактному лицу со ссылкой на PDF замера
        mr = m.request
        phone = mr.contact_phone or order.contact_phone
        send_client_sms(order, phone, sms_templates.measurement_done(m), actor=request.user)

        # Push менеджеру заказа — дальше замер обрабатывает он
        if order.manager_id and order.manager_id != request.user.pk:
            try:
                from users.push_utils import send_push_notification
                sm_name = request.user.get_full_name().strip() or request.user.username
                send_push_notification(
                    user=order.manager,
                    title=f'Замер выполнен — заказ #{order.id}',
                    body=f'{order.client_name}. Замер №{m.id} выполнил {sm_name}, можно обрабатывать.',
                    url=f'/orders/{order.id}',
                    data={'measurementId': m.id, 'orderId': order.id},
                )
            except Exception as exc:  # noqa: BLE001
                import logging
                logging.getLogger(__name__).error(
                    'Ошибка push о выполненном замере #%s: %s', m.id, exc,
                )
        return Response(MeasurementSerializer(m, context={'request': request}).data)

    # ---- Уведомление клиенту о недозвоне (кнопка «Отправить / Повторно») ----
    @action(detail=True, methods=['post'], url_path='notify_client_call_failed')
    def notify_client_call_failed(self, request, pk=None):
        """SMS клиенту: «Не дозвонились по замеру. Перезвоните...»."""
        m = self.get_object()
        order = m.request.order
        _, sm_phone = _sm_name_phone(m.service_manager or request.user)
        phone = m.request.contact_phone or order.contact_phone
        ok = send_client_sms(
            order, phone,
            sms_templates.call_failed(sm_phone),
            actor=request.user,
        )
        if not ok:
            return Response(
                {'detail': 'Не удалось отправить SMS (проверьте номер контакта).'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return Response({'detail': 'Уведомление отправлено', 'phone': phone})

    # ---- Менеджер: «обработан» ----
    @action(detail=True, methods=['post'])
    def mark_processed(self, request, pk=None):
        m = self.get_object()
        if not m.is_done:
            return Response(
                {'detail': 'Сначала замер должен быть выполнен СМ.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        current = m.request.measurement
        if current is not None and current.id != m.id:
            # Иначе заказ ушёл бы в «Замер обработан», пока повторный ещё в работе
            return Response(
                {'detail': f'По заказу назначен повторный замер №{current.id} — обрабатывается он.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        m.is_processed = True
        m.processed_at = timezone.now()
        m.save(update_fields=['is_processed', 'processed_at', 'updated_at'])
        order = m.request.order
        if measurement_moves_order_status(order):
            order.status = OrderStatus.MEASUREMENT_PROCESSED
        order.touch_activity(ActivityKind.MEASUREMENT_PROCESSED, save=False)
        order.save()
        return Response(MeasurementSerializer(m, context={'request': request}).data)

    # ---- Повторный замер после выполнения или подтверждения неактуальности ----
    @action(detail=True, methods=['post'], url_path='request_repeat')
    @transaction.atomic
    def request_repeat(self, request, pk=None):
        """
        POST /measurements/{id}/request_repeat/
        Body: {reason?: str}
        Менеджер назначает повторный замер: создаётся НОВЫЙ замер той же заявки
        (свой номер), заполненный копией этого — проёмы, фото, условия объекта.
        Прежний замер остаётся как был (он нужен и для истории, и для отчёта по
        ЗП СМ). Новый уходит тому же СМ в «Назначить замер», заказ возвращается
        в «Заявка на замер». Связка с позициями по умолчанию берёт последний замер.
        """
        if request.user.role not in ('manager', 'admin', 'leader', 'multi_city_leader', 'group_leader'):
            return Response(
                {'detail': 'Назначить повторный замер может только менеджер.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        prev = self.get_object()
        mr = MeasurementRequest.objects.select_for_update().get(pk=prev.request_id)
        if not prev.is_done and not mr.is_irrelevant:
            return Response(
                {'detail': 'Замер ещё не выполнен — повторный замер назначать не из чего.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        current = mr.measurement
        if current is not None and current.id != prev.id:
            return Response(
                {'detail': f'По заказу уже есть более новый замер №{current.id} — '
                           f'повторный назначается от последнего.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        reason = (request.data.get('reason') or '').strip()[:500]
        if mr.is_irrelevant:
            prev.archived_irrelevant_at = mr.irrelevant_confirmed_at or timezone.now()
            prev.save(update_fields=['archived_irrelevant_at'])
            _clear_measurement_irrelevance(mr)
        prev.request = mr
        m = prev.make_repeat(reason=reason)

        order = m.request.order
        # Связка с позициями снова по умолчанию — по последнему (новому) замеру
        if order.link_measurement_id:
            order.link_measurement = None
            order.save(update_fields=['link_measurement'])
        description = f'Назначен повторный замер №{m.id} (к замеру №{prev.id})'
        if reason:
            description = f'{description}. Причина: {reason}'
        if measurement_moves_order_status(order):
            order.change_status(
                OrderStatus.MEASUREMENT_REQUESTED, actor=request.user, description=description,
            )
        else:
            order.log_activity(ActivityKind.MEASUREMENT_REQUESTED, actor=request.user, description=description)
        order.touch_activity(ActivityKind.MEASUREMENT_REQUESTED)

        # Push сервис-менеджеру этого замера — он уже считал замер закрытым
        if m.service_manager_id and m.service_manager_id != request.user.pk:
            try:
                from users.push_utils import send_push_notification
                send_push_notification(
                    user=m.service_manager,
                    title=f'Повторный замер по заказу #{order.id}',
                    body=reason or 'Менеджер назначил повторный замер',
                    url=f'/measurements/{m.id}',
                    data={'measurementId': m.id, 'orderId': order.id},
                )
            except Exception as exc:  # noqa: BLE001
                import logging
                logging.getLogger(__name__).error(
                    'Ошибка push о повторном замере #%s: %s', m.id, exc,
                )

        return Response(MeasurementSerializer(m, context={'request': request}).data)

    # ---- PDF-бланк замера (Фаза 4) ----
    @action(detail=True, methods=['get'], url_path='download_blank_pdf')
    def download_blank_pdf(self, request, pk=None):
        """Генерирует и отдаёт PDF-бланк замера."""
        from django.http import HttpResponse
        from .pdf_blank import render_measurement_blank
        m = self.get_object()
        try:
            pdf = render_measurement_blank(m)
        except Exception as exc:
            import logging
            logging.getLogger(__name__).exception('Ошибка генерации PDF бланка замера #%s: %s', m.id, exc)
            return Response(
                {'detail': 'Не удалось сгенерировать PDF бланка замера.'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )
        resp = HttpResponse(pdf, content_type='application/pdf')
        resp['Content-Disposition'] = f'inline; filename="measurement_{m.id}.pdf"'
        return resp

    # ---- PDF «Рекомендации» — финальный бланк менеджера ----
    @action(detail=True, methods=['get'], url_path='download_recommendations_pdf')
    def download_recommendations_pdf(self, request, pk=None):
        """Генерирует и отдаёт PDF «Рекомендации». Доступен после обработки замера."""
        from django.http import HttpResponse
        from .pdf_blank import render_recommendations_blank
        m = self.get_object()
        if not m.is_processed:
            return Response(
                {'detail': 'Бланк «Рекомендации» доступен только после обработки замера.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            pdf = render_recommendations_blank(m)
        except Exception as exc:
            import logging
            logging.getLogger(__name__).exception('Ошибка генерации PDF рекомендаций #%s: %s', m.id, exc)
            return Response(
                {'detail': 'Не удалось сгенерировать PDF рекомендаций.'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )
        resp = HttpResponse(pdf, content_type='application/pdf')
        resp['Content-Disposition'] = f'inline; filename="recommendations_{m.id}.pdf"'
        return resp

    @action(detail=True, methods=['post'], url_path='upload_signature',
            parser_classes=[MultiPartParser, FormParser])
    def upload_signature(self, request, pk=None):
        """
        Добавляет фото подписанного бланка. Бланков с подписью бывает
        несколько, поэтому фото добавляется к списку, а не заменяет прежнее.
        """
        m = self.get_object()
        file = request.FILES.get('signature') or request.FILES.get('file')
        if not file:
            return Response(
                {'detail': 'Не передан файл подписи (поле signature).'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        MeasurementSignature.objects.create(measurement=m, file=file, uploaded_by=request.user)
        m.save(update_fields=['updated_at'])
        # Перечитываем: список подписей у m уже подгружен (prefetch) и устарел
        m = self.get_object()
        return Response(MeasurementSerializer(m, context={'request': request}).data)

    @action(detail=True, methods=['post'], url_path='delete_signature')
    def delete_signature(self, request, pk=None):
        """Удаляет одно фото подписи. Тело: {signature_id}."""
        m = self.get_object()
        sig = MeasurementSignature.objects.filter(
            measurement=m, pk=request.data.get('signature_id'),
        ).first()
        if not sig:
            return Response({'detail': 'Фото подписи не найдено.'}, status=status.HTTP_404_NOT_FOUND)
        sig.file.delete(save=False)
        sig.delete()
        m.save(update_fields=['updated_at'])
        m = self.get_object()
        return Response(MeasurementSerializer(m, context={'request': request}).data)


class ShortMeasurementRedirectView(APIView):
    """
    Короткая ссылка для SMS: /z/{code} → 302 на публичный PDF-бланк замера.
    Без авторизации. Неверный код → 404.
    """
    permission_classes = [permissions.AllowAny]
    authentication_classes = []

    def get(self, request, code):
        from django.http import Http404
        from django.shortcuts import redirect
        m = Measurement.objects.filter(short_code=code).only('client_access_token').first()
        if not m:
            raise Http404('Ссылка не найдена')
        return redirect(f'/api/v1/public/measurements/{m.client_access_token}/pdf/')


class PublicMeasurementPdfView(APIView):
    """
    Публичный доступ к PDF-бланку замера по client_access_token — без авторизации
    (для клиента по ссылке). Отдаёт только PDF; неверный токен → 404.
    """
    permission_classes = [permissions.AllowAny]
    authentication_classes = []

    def get(self, request, token):
        from django.http import HttpResponse, Http404
        from .pdf_blank import render_measurement_blank
        try:
            m = Measurement.objects.select_related(
                'request__order', 'service_manager'
            ).get(client_access_token=token)
        except Measurement.DoesNotExist:
            raise Http404('Замер не найден')
        try:
            pdf = render_measurement_blank(m)
        except Exception as exc:
            import logging
            logging.getLogger(__name__).exception(
                'Ошибка генерации публичного PDF замера #%s: %s', m.id, exc
            )
            return Response(
                {'detail': 'Не удалось сгенерировать PDF.'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )
        resp = HttpResponse(pdf, content_type='application/pdf')
        resp['Content-Disposition'] = f'inline; filename="measurement_{m.id}.pdf"'
        return resp


class PublicRecommendationsPdfView(APIView):
    """
    Публичный доступ к PDF «Рекомендации» по client_access_token — без авторизации
    (чтобы менеджер мог отправить клиенту ссылку). Только для обработанных замеров.
    """
    permission_classes = [permissions.AllowAny]
    authentication_classes = []

    def get(self, request, token):
        from django.http import HttpResponse, Http404
        from .pdf_blank import render_recommendations_blank
        try:
            m = Measurement.objects.select_related(
                'request__order', 'service_manager'
            ).get(client_access_token=token)
        except Measurement.DoesNotExist:
            raise Http404('Замер не найден')
        if not m.is_processed:
            raise Http404('Рекомендации ещё не сформированы')
        try:
            pdf = render_recommendations_blank(m)
        except Exception as exc:
            import logging
            logging.getLogger(__name__).exception(
                'Ошибка генерации публичного PDF рекомендаций #%s: %s', m.id, exc
            )
            return Response(
                {'detail': 'Не удалось сгенерировать PDF.'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )
        resp = HttpResponse(pdf, content_type='application/pdf')
        resp['Content-Disposition'] = f'inline; filename="recommendations_{m.id}.pdf"'
        return resp


class MeasurementOpeningViewSet(viewsets.ModelViewSet):
    """
    CRUD проёмов замера. Авто-расчёт рекомендаций при сохранении.

    Проёмы можно править и после «Замер выполнен»: СМ нередко обнаруживает
    пропущенный проём уже на объекте или уточняет размеры по горячим следам,
    и заставлять менеджера ради этого назначать повторный замер — лишний круг.
    Граница — обработка замера менеджером: после неё размеры уже перенесены
    в заказ, и менять их задним числом нельзя (для этого есть повторный замер).
    Каждая такая правка помечается в замере и попадает в журнал заказа, чтобы
    менеджер не пропустил изменения в уже закрытом замере.
    """
    permission_classes = [IsAuthenticated, InstallerReadOnly]
    serializer_class = MeasurementOpeningSerializer

    def get_queryset(self):
        accessible_measurements = get_measurements_queryset_for_user(self.request.user).values_list('id', flat=True)
        qs = MeasurementOpening.objects.filter(measurement_id__in=list(accessible_measurements))
        m_id = self.request.query_params.get('measurement')
        if m_id:
            qs = qs.filter(measurement_id=m_id)
        return qs.prefetch_related('attachments')

    def _check_editable(self, measurement):
        """
        Обработанный замер не редактируем: его размеры уже перенесены в заказ.
        """
        from rest_framework.exceptions import ValidationError
        if measurement.is_processed:
            raise ValidationError({
                'detail': 'Замер уже обработан менеджером — проёмы изменить нельзя. '
                          'Если нужны правки, менеджер назначает повторный замер.',
            })

    def _mark_edited_after_done(self, measurement):
        """
        Помечает, что выполненный замер дополнили. Первое изменение после
        закрытия пишем в журнал заказа: менеджер мог уже посмотреть замер.
        """
        if not measurement.is_done:
            return
        first_change = measurement.updated_after_done_at is None
        measurement.updated_after_done_at = timezone.now()
        measurement.save(update_fields=['updated_after_done_at', 'updated_at'])
        if first_change:
            order = measurement.request.order
            order.log_activity(
                ActivityKind.MEASUREMENT_DONE,
                actor=self.request.user,
                description='Замер дополнен после выполнения: изменены проёмы',
            )

    def create(self, request, *args, **kwargs):
        """
        Повтор того же создания (телефон не получил ответ и отправил запрос из
        очереди ещё раз) возвращает уже созданный проём, а не делает дубль.
        """
        uid = str(request.data.get('client_uid') or '').strip()
        measurement_id = request.data.get('measurement')
        if uid and measurement_id:
            existing = self.get_queryset().filter(measurement_id=measurement_id, client_uid=uid).first()
            if existing is not None:
                return Response(self.get_serializer(existing).data, status=status.HTTP_200_OK)
        return super().create(request, *args, **kwargs)

    def perform_create(self, serializer):
        from rest_framework.exceptions import PermissionDenied, ValidationError
        validated = serializer.validated_data
        measurement = validated.get('measurement')
        if not measurement:
            raise ValidationError({'measurement': 'Не указан замер'})
        # ACL: замер должен быть доступен пользователю
        accessible = get_measurements_queryset_for_user(self.request.user).filter(id=measurement.id).exists()
        if not accessible:
            raise PermissionDenied('Нет доступа к этому замеру')
        self._check_editable(measurement)
        # Если СМ нажал «+ Добавить проём» без указания номера — берём max+1 по замеру
        if not validated.get('opening_number'):
            last = MeasurementOpening.objects.filter(
                measurement=measurement
            ).order_by('-opening_number').first()
            serializer.validated_data['opening_number'] = (last.opening_number + 1) if last else 1
        instance = serializer.save()
        self._recalc_recommendations(instance, manual_door=self._door_edited_manually())
        self._mark_edited_after_done(measurement)

    def perform_update(self, serializer):
        self._check_editable(serializer.instance.measurement)
        instance = serializer.save()
        self._recalc_recommendations(instance, manual_door=self._door_edited_manually())
        self._mark_edited_after_done(instance.measurement)

    def perform_destroy(self, instance):
        measurement = instance.measurement
        self._check_editable(measurement)
        instance.delete()
        self._mark_edited_after_done(measurement)

    def _door_edited_manually(self):
        """Запрос содержит рек. размер двери — СМ редактирует его вручную."""
        data = self.request.data or {}
        return any(
            key in data for key in
            ('recommended_door_height', 'recommended_door_width', 'recommended_door_width_parts')
        )

    def _recalc_recommendations(self, op: MeasurementOpening, manual_door=False):
        """
        Авто-расчёт рекомендуемых размеров двери и проёма.
        - Рек. дверь = факт. проём − 70/−100, но СМ может отредактировать её вручную —
          тогда авторасчёт двери отключается (пока СМ не очистит поля).
        - Рек. проём = рек. дверь + 70/+100 — всегда от актуальной рек. двери.
        - Двустворчатая: ширина хранится строкой-суммой («800 + 800»), числовая
          ширина = сумма полотен, проём = сумма + 100.
        - Сдвижная / «другое»: авторасчёта нет, значения задаёт СМ.
        """
        from .recommendations import (
            DOUBLE_DOOR_TYPE, NO_AUTO_RECOMMENDATION_TYPES,
            split_double_door_width, sum_door_width_parts,
        )

        is_double = op.door_type == DOUBLE_DOOR_TYPE
        no_auto = op.door_type in NO_AUTO_RECOMMENDATION_TYPES

        if manual_door:
            # СМ прислал рек. размер двери: непустой → ручной режим, пустой → снова авто
            op.recommended_door_is_manual = bool(
                op.recommended_door_height
                or op.recommended_door_width
                or op.recommended_door_width_parts
            )
        # Двустворчатая: числовая ширина всегда = сумма ширин полотен из строки
        if is_double and op.recommended_door_width_parts:
            op.recommended_door_width = sum_door_width_parts(op.recommended_door_width_parts)
        if not is_double:
            op.recommended_door_width_parts = ''

        if not op.recommended_door_is_manual:
            rec_dh, rec_dw = calculate_door_recommendation(
                op.actual_height, op.actual_width, op.door_type,
            )
            op.recommended_door_height = rec_dh
            op.recommended_door_width = rec_dw
            # Авто-заполнение полотен двустворчатой: суммарную ширину делим пополам
            if is_double:
                op.recommended_door_width_parts = split_double_door_width(rec_dw)
        rec_oh, rec_ow = calculate_opening_recommendation(
            op.recommended_door_height, op.recommended_door_width, op.door_type,
        )
        # Сдвижная / «другое»: рек. проём заполняет СМ — не перетираем введённое пустым
        if not no_auto:
            op.recommended_opening_height = rec_oh
            op.recommended_opening_width = rec_ow
        op.save(update_fields=[
            'recommended_door_height', 'recommended_door_width',
            'recommended_door_width_parts', 'recommended_door_is_manual',
            'recommended_opening_height', 'recommended_opening_width',
        ])

    # ---- Связка проёма замера с позицией заказа (менеджер) ----
    @action(detail=True, methods=['post'], url_path='link')
    def link_to_order_item(self, request, pk=None):
        """
        POST /measurement-openings/{id}/link/
        Body: {order_item_id: int | null}
        Привязывает / отвязывает проём замера к позиции КП.
        """
        if not request.user.has_manager_permissions and request.user.role != 'admin':
            return Response(
                {'detail': 'Связывать проёмы может только менеджер.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        op = self.get_object()
        order_item_id = request.data.get('order_item_id')
        if order_item_id is None:
            op.order_item = None
            op.save(update_fields=['order_item'])
            return Response(MeasurementOpeningSerializer(op, context={'request': request}).data)

        try:
            item = OrderItem.objects.select_related('order').get(pk=order_item_id)
        except OrderItem.DoesNotExist:
            return Response({'detail': 'Позиция заказа не найдена'}, status=status.HTTP_404_NOT_FOUND)
        if item.order_id != op.measurement.request.order_id:
            return Response(
                {'detail': 'Позиция принадлежит другому заказу'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        op.order_item = item
        op.save(update_fields=['order_item'])
        return Response(MeasurementOpeningSerializer(op, context={'request': request}).data)

    # ---- Батч-сохранение связок (кнопка «Сохранить связки» в OrderDetail) ----
    @action(detail=False, methods=['post'], url_path='batch_link')
    def batch_link(self, request):
        """
        POST /measurement-openings/batch_link/
        Body: {links: [{measurement_opening_id, order_item_id | null}, ...]}
        Транзакционно сохраняет связки. Все openings должны принадлежать одному заказу.
        """
        from django.db import transaction
        if not request.user.has_manager_permissions and request.user.role != 'admin':
            return Response(
                {'detail': 'Связывать проёмы может только менеджер.'},
                status=status.HTTP_403_FORBIDDEN,
            )
        links = request.data.get('links') or []
        if not isinstance(links, list) or not links:
            return Response({'detail': 'Пустой список связок'}, status=status.HTTP_400_BAD_REQUEST)

        opening_ids = [l.get('measurement_opening_id') for l in links if l.get('measurement_opening_id')]
        accessible_qs = self.get_queryset().filter(id__in=opening_ids)
        accessible_map = {op.id: op for op in accessible_qs.select_related('measurement__request')}
        if len(accessible_map) != len(set(opening_ids)):
            return Response({'detail': 'Нет доступа к некоторым проёмам'}, status=status.HTTP_403_FORBIDDEN)

        order_ids = {op.measurement.request.order_id for op in accessible_map.values()}
        if len(order_ids) > 1:
            return Response(
                {'detail': 'Проёмы принадлежат разным заказам'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        target_order_id = next(iter(order_ids))

        item_ids = [l.get('order_item_id') for l in links if l.get('order_item_id')]
        items_map = {i.id: i for i in OrderItem.objects.filter(id__in=item_ids, order_id=target_order_id)}
        if len(items_map) != len(set(item_ids)):
            return Response(
                {'detail': 'Некоторые позиции не принадлежат этому заказу'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        with transaction.atomic():
            for link in links:
                op = accessible_map[link['measurement_opening_id']]
                item_id = link.get('order_item_id')
                op.order_item_id = item_id if item_id else None
                op.save(update_fields=['order_item'])

        refreshed = MeasurementOpening.objects.filter(id__in=accessible_map.keys()).prefetch_related('attachments')
        return Response(
            MeasurementOpeningSerializer(refreshed, many=True, context={'request': request}).data,
        )


class MeasurementAttachmentViewSet(viewsets.ModelViewSet):
    """Загрузка / удаление вложений замера."""
    permission_classes = [IsAuthenticated, InstallerReadOnly]
    serializer_class = MeasurementAttachmentSerializer
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    def get_queryset(self):
        accessible_measurements = get_measurements_queryset_for_user(self.request.user).values_list('id', flat=True)
        return MeasurementAttachment.objects.filter(measurement_id__in=list(accessible_measurements))

    def get_serializer_context(self):
        ctx = super().get_serializer_context()
        ctx['request'] = self.request
        return ctx


class OrderAttachmentViewSet(viewsets.ModelViewSet):
    """Загрузка / удаление вложений заказа (по заказу или по проёму)."""
    permission_classes = [IsAuthenticated]
    serializer_class = OrderAttachmentSerializer
    parser_classes = [MultiPartParser, FormParser, JSONParser]
    http_method_names = ['get', 'post', 'delete', 'head', 'options']

    def get_queryset(self):
        accessible_orders = get_orders_queryset_for_user(self.request.user).values_list('id', flat=True)
        qs = OrderAttachment.objects.filter(
            Q(order_id__in=list(accessible_orders))
            | Q(order_item__order_id__in=list(accessible_orders))
        )
        order_id = self.request.query_params.get('order')
        if order_id:
            qs = qs.filter(Q(order_id=order_id) | Q(order_item__order_id=order_id))
        order_item_id = self.request.query_params.get('order_item')
        if order_item_id:
            qs = qs.filter(order_item_id=order_item_id)
        return qs.select_related('order', 'order_item')

    def get_serializer_context(self):
        ctx = super().get_serializer_context()
        ctx['request'] = self.request
        return ctx

    def perform_create(self, serializer):
        instance = serializer.save()
        order = instance.order or (instance.order_item.order if instance.order_item_id else None)
        if order:
            order.touch_activity(ActivityKind.FILE_ATTACHED)


# ==================== Красивое КП: правки менеджера ====================


class PrettyOfferViewSet(viewsets.GenericViewSet, mixins.RetrieveModelMixin, mixins.UpdateModelMixin):
    """Правка КП в целом: комментарий, текстовый блок, суммы (п.9, п.10 ТЗ)."""
    permission_classes = [IsAuthenticated]
    serializer_class = PrettyOfferSerializer
    # POST нужен вложенному действию add-image, самого создания КП здесь нет:
    # его делает кнопка на заказе (`/orders/{id}/pretty-offer/`).
    http_method_names = ['get', 'post', 'patch', 'put', 'head', 'options']

    def get_queryset(self):
        accessible = get_orders_queryset_for_user(self.request.user).values_list('id', flat=True)
        return PrettyOffer.objects.filter(
            order_id__in=list(accessible)
        ).select_related('order').prefetch_related('items__item_addons__addon')

    @action(detail=True, methods=['post'], url_path='apply-color')
    def apply_color(self, request, pk=None):
        """
        Разносит выбранный цвет по проёмам, где картинка ещё не подобрана.

        В КП фабрики цвета нет, но внутри заказа он обычно один на все двери —
        менеджер выбирает его один раз, вместо того чтобы повторять выбор
        на каждом проёме.
        """
        from .pretty_offer import apply_color_to_items

        offer = self.get_object()
        color_id = request.data.get('color')
        if not color_id:
            return Response(
                {'detail': 'Не указан цвет.'}, status=status.HTTP_400_BAD_REQUEST,
            )
        if not DoorColor.objects.filter(pk=color_id).exists():
            return Response(
                {'detail': 'Такого цвета нет в каталоге.'}, status=status.HTTP_400_BAD_REQUEST,
            )

        stats = apply_color_to_items(offer, int(color_id))
        offer.refresh_from_db()
        return Response({
            'stats': stats,
            'offer': PrettyOfferSerializer(offer, context={'request': request}).data,
        })

    @action(detail=True, methods=['post'], url_path='apply-image')
    def apply_image(self, request, pk=None):
        """
        Ставит картинку указанного проёма всем остальным проёмам КП.

        Внутри заказа двери обычно одинаковые: менеджер подбирает картинку
        один раз и раскидывает её на все проёмы, а потом правит те, где дверь
        другая. Поэтому здесь картинка перезаписывается, а не дополняет пустые.
        """
        from .pretty_offer import apply_image_to_items

        offer = self.get_object()
        offer_item_id = request.data.get('offer_item')
        if not offer_item_id:
            return Response(
                {'detail': 'Не указан проём-источник.'}, status=status.HTTP_400_BAD_REQUEST,
            )
        source = get_object_or_404(offer.items, pk=offer_item_id)
        if not source.front_image_url:
            return Response(
                {'detail': 'У этого проёма ещё нет картинки.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        changed = apply_image_to_items(offer, source)
        offer.refresh_from_db()
        return Response({
            'changed': changed,
            'offer': PrettyOfferSerializer(offer, context={'request': request}).data,
        })

    @action(detail=True, methods=['post'], url_path='add-image',
            parser_classes=[MultiPartParser, FormParser, JSONParser])
    def add_image(self, request, pk=None):
        """
        Добавляет картинку в КП (п.11 ТЗ) — либо своим файлом (`image`), либо
        копией уже вложенного в заказ или замер (`kind` + `source_id`).
        `offer_item` пустой — картинка идёт ко всему КП, иначе к проёму.
        """
        from .pretty_offer import copy_source_image

        offer = self.get_object()
        offer_item = None
        offer_item_id = request.data.get('offer_item')
        if offer_item_id:
            offer_item = get_object_or_404(offer.items, pk=offer_item_id)

        caption = (request.data.get('caption') or '').strip()

        if request.data.get('kind'):
            try:
                attachment = copy_source_image(
                    offer,
                    request.data['kind'],
                    request.data.get('source_id'),
                    offer_item=offer_item,
                    caption=caption,
                )
            except (ValueError, ObjectDoesNotExist) as exc:
                return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        elif request.FILES.get('image'):
            attachment = PrettyOfferAttachment.objects.create(
                offer=offer, offer_item=offer_item,
                image=request.FILES['image'], caption=caption,
            )
        else:
            return Response(
                {'detail': 'Передайте файл в поле image либо источник (kind + source_id).'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response(
            PrettyOfferAttachmentSerializer(attachment, context={'request': request}).data,
            status=status.HTTP_201_CREATED,
        )


class PrettyOfferItemViewSet(viewsets.GenericViewSet, mixins.RetrieveModelMixin, mixins.UpdateModelMixin):
    """
    Правка проёма в красивом КП: описание (п.9), выбор модели/цвета/варианта
    из окна уточнения (п.5) и своя картинка, если в каталоге нужной нет (п.7).
    """
    permission_classes = [IsAuthenticated]
    serializer_class = PrettyOfferItemSerializer
    parser_classes = [MultiPartParser, FormParser, JSONParser]
    http_method_names = ['get', 'patch', 'put', 'head', 'options']

    def get_queryset(self):
        accessible = get_orders_queryset_for_user(self.request.user).values_list('id', flat=True)
        return PrettyOfferItem.objects.filter(
            offer__order_id__in=list(accessible)
        ).select_related(
            'offer', 'offer__order', 'order_item', 'front_image', 'back_image',
        ).prefetch_related('item_addons__addon')


class PrettyOfferAttachmentViewSet(viewsets.GenericViewSet, mixins.DestroyModelMixin,
                                   mixins.UpdateModelMixin):
    """Удаление и правка подписи у картинок красивого КП."""
    permission_classes = [IsAuthenticated]
    serializer_class = PrettyOfferAttachmentSerializer
    http_method_names = ['patch', 'delete', 'head', 'options']

    def get_queryset(self):
        accessible = get_orders_queryset_for_user(self.request.user).values_list('id', flat=True)
        return PrettyOfferAttachment.objects.filter(offer__order_id__in=list(accessible))


class OfferTextPresetViewSet(viewsets.ReadOnlyModelViewSet):
    """Готовые текстовые блоки слайда — их менеджер выбирает, а правит в админке."""
    permission_classes = [IsAuthenticated]
    serializer_class = OfferTextPresetSerializer
    queryset = OfferTextPreset.objects.all()
    pagination_class = None
