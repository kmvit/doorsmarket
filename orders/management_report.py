from bisect import bisect_left
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, time
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.db.models import Case, F, Q, When
from django.db.models.functions import Coalesce
from django.utils import timezone
from rest_framework import status as http_status
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .api_views import get_orders_queryset_for_user
from .designer_report import DESIGNER_REPORT_ROLES, _ids
from .kp_totals import with_workshop_amount
from .models import ActivityKind, Designer, Measurement, OrderActivityLog, OrderStatus, OVERDUE_STATUSES, Salon

PREPAY_STATUSES = OVERDUE_STATUSES | {
    OrderStatus.ACTIVE, OrderStatus.MEASUREMENT_REQUESTED, OrderStatus.MEASUREMENT_SCHEDULED,
    OrderStatus.MEASUREMENT_DONE, OrderStatus.MEASUREMENT_PROCESSED,
}
LEVELS = {'month': 0, 'city': 1, 'salon': 2, 'manager': 3}
ORDER_DETAILS = {'pipeline_count', 'new_count'}
DESIGNER_DETAILS = {
    'designers_count': 'designers',
    'active_designers_count': 'active_designers',
    'new_designers_count': 'new_designers',
}
DETAIL_PAGE_SIZE = 50


def month_number(value):
    return value.year * 12 + value.month - 1


def month_date(number):
    year, month = divmod(number, 12)
    return date(year, month + 1, 1)


def read_month(params, key, default=None):
    value = params.get(key)
    if value in (None, ''):
        return default
    try:
        if len(value) == 7:
            return month_number(date.fromisoformat(value + '-01'))
    except ValueError:
        pass
    raise ValidationError({'detail': 'Укажите месяц в формате ГГГГ-ММ.'})


def boundary(number):
    return timezone.make_aware(datetime.combine(month_date(number), time.min))


def percentage(numerator, denominator):
    return Decimal(numerator) * 100 / denominator if denominator else None


def order_scope(user):
    return get_orders_queryset_for_user(user).prefetch_related(None).select_related(None).order_by()


def salon_scope(user):
    salons = Salon.objects.all()
    if user.role == 'admin':
        return salons
    if user.role in ('leader', 'multi_city_leader'):
        return salons.filter(city_id__in=user.leadership_city_ids())
    if user.role == 'group_leader':
        return salons.filter(pk__in=user.managed_salon_ids())
    if user.role == 'manager' and user.salon_id:
        return salons.filter(pk=user.salon_id)
    return salons.none()


@dataclass
class Metrics:
    pipeline_count: int = 0
    pipeline_amount: Decimal = Decimal(0)
    new_count: int = 0
    new_amount: Decimal = Decimal(0)
    cancelled_count: int = 0
    measured_new_count: int = 0
    measurements_count: int = 0
    measurements_amount: Decimal = Decimal(0)
    designers: set = field(default_factory=set)
    active_designers: set = field(default_factory=set)
    active_designers_amount: Decimal = Decimal(0)
    new_designers: set = field(default_factory=set)
    new_designers_amount: Decimal = Decimal(0)

    def values(self):
        return {
            'pipeline_count': self.pipeline_count, 'pipeline_amount': self.pipeline_amount,
            'new_count': self.new_count, 'new_amount': self.new_amount,
            'cancelled_pct': percentage(self.cancelled_count, self.new_count),
            'measured_pct': percentage(self.measured_new_count, self.new_count),
            'measurements_count': self.measurements_count, 'measurements_amount': self.measurements_amount,
            'designers_count': len(self.designers),
            'active_designers_count': len(self.active_designers),
            'active_designers_amount': self.active_designers_amount,
            'new_designers_count': len(self.new_designers),
            'new_designers_amount': self.new_designers_amount,
        }


@dataclass
class ReportOrder:
    group: tuple
    created_at: datetime
    status: str
    amount: Decimal
    designer_id: int | None
    designer_created_at: datetime | None
    change_times: list = field(default_factory=list)
    transitions: list = field(default_factory=list)
    measurements: list = field(default_factory=list)

    def status_before(self, end):
        index = bisect_left(self.change_times, end)
        if index == len(self.change_times):
            return self.status
        before, _ = self.transitions[index]
        if before:
            return before
        if index:
            return self.transitions[index - 1][1]
        return self.status


class ManagementReport:
    def __init__(self, user, cities, salons, managers, end, depth):
        self.depth = depth
        visible_orders = order_scope(user)
        self.visible_orders = visible_orders
        visible_salons = salon_scope(user)
        assigned_users = get_user_model().objects.filter(role='manager', salon__in=visible_salons)

        # Include historical assignments so a transferred or inactive manager can still be selected.
        salon_names = {
            pk: (city_id, name, city_name)
            for pk, city_id, name, city_name in visible_salons.values_list('pk', 'city_id', 'name', 'city__name')
        }
        manager_names = {}
        manager_salons = defaultdict(set)
        for pairs in (visible_orders, assigned_users):
            for city, city_name, salon, salon_name, manager, first, last, username in self.assignments(pairs):
                salon_names[salon] = (city, salon_name, city_name)
                manager_names[manager] = f'{first} {last}'.strip() or username
                manager_salons[manager].add(salon)

        city_names = {city: city_name for city, _, city_name in salon_names.values()}
        if user.role == 'admin':
            city_names.update(Designer.objects.exclude(city=None).order_by().values_list('city_id', 'city__name').distinct())
        elif user.role == 'leader' and user.city_id:
            city_names[user.city_id] = user.city.name
        elif user.role == 'multi_city_leader':
            city_names.update(user.managed_cities.values_list('pk', 'name'))

        self.names = (city_names, {pk: item[1] for pk, item in salon_names.items()}, manager_names)
        self.options = {
            'cities': [{'id': pk, 'name': name} for pk, name in sorted(city_names.items(), key=lambda v: v[1])],
            'salons': [
                {'id': pk, 'name': name, 'city_id': city}
                for pk, (city, name, _) in sorted(salon_names.items(), key=lambda v: v[1][1])
            ],
            'managers': [
                {'id': pk, 'name': name, 'salon_ids': sorted(manager_salons[pk])}
                for pk, name in sorted(manager_names.items(), key=lambda v: v[1])
            ],
        }

        orders = visible_orders.filter(created_at__lt=end)
        for name, values in (('salon__city_id', cities), ('salon_id', salons), ('manager_id', managers)):
            if values:
                orders = orders.filter(**{f'{name}__in': values})
        amounts = with_workshop_amount(orders).annotate(report_amount=Coalesce(
            F('order_amount'), Case(When(legacy_kp=True, then=None), default=F('total_amount')),
        ))
        self.orders = {
            pk: ReportOrder((city, salon, manager), created, order_status, amount or Decimal(0), designer, designer_created)
            for pk, city, salon, manager, created, order_status, amount, designer, designer_created in amounts.values_list(
                'pk', 'salon__city_id', 'salon_id', 'manager_id', 'created_at', 'status',
                'report_amount', 'designer_id', 'designer__created_at',
            ).iterator()
        }
        logs = OrderActivityLog.objects.filter(order__in=orders, kind=ActivityKind.STATUS_CHANGED).exclude(new_status='')
        for pk, changed, before, after in logs.order_by('created_at', 'pk').values_list(
            'order_id', 'created_at', 'old_status', 'new_status',
        ).iterator():
            order = self.orders.get(pk)
            if order is None:
                continue
            order.change_times.append(changed)
            order.transitions.append((before, after))

        completed = Measurement.objects.filter(request__order__in=orders, is_done=True, done_at__lt=end)
        for pk, done_at in completed.order_by('done_at').values_list('request__order_id', 'done_at').iterator():
            order = self.orders.get(pk)
            if order is not None:
                order.measurements.append(done_at)

        # A catalog card can exist before its first order. Its creator provides the salon/manager
        # attribution where available. Orders also attribute a card to the groups that used it.
        owner_scope = Q(created_by__salon__in=visible_salons) & (
            Q(city_id=F('created_by__salon__city_id')) | Q(city__isnull=True)
        )
        if user.role == 'manager' and not user.salon_id:
            owner_scope |= Q(created_by=user)
        catalog_scope = owner_scope
        if not salons and not managers:
            if user.role == 'admin':
                catalog_scope = Q()
            elif user.role in ('leader', 'multi_city_leader'):
                catalog_scope |= Q(city_id__in=user.leadership_city_ids())

        cards = Designer.objects.filter(catalog_scope, created_at__lt=end).alias(
            report_city=Coalesce('city_id', 'created_by__salon__city_id'),
        ).order_by()
        for name, values in (('report_city', cities), ('created_by__salon_id', salons), ('created_by_id', managers)):
            if values:
                cards = cards.filter(**{f'{name}__in': values})
        self.cards = []
        for pk, created, city, salon, creator_city, creator in cards.values_list(
            'pk', 'created_at', 'city_id', 'created_by__salon_id', 'created_by__salon__city_id', 'created_by_id',
        ).iterator():
            if salon in salon_names and (city is None or creator_city == city):
                group = (creator_city, salon, creator if creator in manager_names else None)
            else:
                if salons or (managers and creator != user.pk):
                    continue
                group = (city or creator_city, None, None)
            self.cards.append((pk, created, group))

    @staticmethod
    def assignments(queryset):
        """Project either historical order owners or current manager assignments onto the same keys."""
        prefix = 'manager__' if queryset.model != get_user_model() else ''
        return queryset.values_list(
            'salon__city_id', 'salon__city__name', 'salon_id', 'salon__name',
            prefix + 'pk', prefix + 'first_name', prefix + 'last_name', prefix + 'username',
        ).order_by().distinct().iterator()

    def period_orders(self, start, end, group=(), *, status_end=None):
        status_end = status_end or end
        for pk, order in self.orders.items():
            if order.created_at >= end or order.group[:len(group)] != group:
                continue
            status = order.status
            is_new = order.created_at >= start
            designer = order.designer_id if order.designer_created_at and order.designer_created_at < end else None
            new_designer = designer is not None and order.designer_created_at >= start
            yield pk, order, status, is_new, designer, new_designer

    def period(self, start, end, *, status_end=None):
        rows = defaultdict(Metrics)
        rows[()] = Metrics()

        for _, order, status, is_new, designer, new_designer in self.period_orders(start, end, status_end=status_end):
            completed_before_end = bisect_left(order.measurements, end)
            completed_in_period = completed_before_end - bisect_left(order.measurements, start)

            for depth in range(self.depth + 1):
                row = rows[order.group[:depth]]
                if order.status in PREPAY_STATUSES:
                    row.pipeline_count += 1
                    row.pipeline_amount += order.amount
                if is_new:
                    row.new_count += 1
                    row.new_amount += order.amount
                    row.cancelled_count += status == OrderStatus.CANCELLED
                    row.measured_new_count += completed_before_end > 0
                if completed_in_period:
                    row.measurements_count += completed_in_period
                    row.measurements_amount += order.amount
                if designer is not None:
                    row.designers.add(designer)
                    if is_new:
                        row.active_designers.add(designer)
                        row.active_designers_amount += order.amount
                    if new_designer:
                        row.new_designers.add(designer)
                        if is_new:
                            row.new_designers_amount += order.amount

        for designer, created, group in self.cards:
            if created >= end:
                continue
            for depth in range(self.depth + 1):
                if depth and group[depth - 1] is None:
                    break
                row = rows[group[:depth]]
                row.designers.add(designer)
                if created >= start:
                    row.new_designers.add(designer)
        return rows

    def details(self, start, end, group, metric, page, *, status_end=None, sum_months=False):
        if sum_months and metric == 'designers_count':
            entries = []
            for month in range(start, end):
                bucket = self.period(boundary(month), boundary(month + 1)).get(group)
                if bucket:
                    entries.extend((month_date(month).isoformat()[:7], pk) for pk in sorted(bucket.designers))
            first = (page - 1) * DETAIL_PAGE_SIZE
            selected = entries[first:first + DETAIL_PAGE_SIZE]
            cards = Designer.objects.in_bulk(pk for _, pk in selected)
            items = [{
                'id': pk, 'month': month, 'full_name': cards[pk].full_name,
                'studio': cards[pk].studio,
                'created_on': timezone.localtime(cards[pk].created_at).date().isoformat(),
                'orders_count': None, 'orders_amount': None,
            } for month, pk in selected if pk in cards]
            return {'kind': 'designers', 'count': len(entries), 'page_size': DETAIL_PAGE_SIZE, 'items': items}
        start, end = boundary(start), boundary(end)
        first = (page - 1) * DETAIL_PAGE_SIZE
        if metric in ORDER_DETAILS:
            pipeline = metric == 'pipeline_count'
            matches = {
                pk: (order.created_at, order.status if pipeline else status, order.amount)
                for pk, order, status, is_new, _, _ in self.period_orders(start, end, group, status_end=status_end)
                if (order.status in PREPAY_STATUSES if pipeline else is_new)
            }
            ids = sorted(matches, key=lambda pk: (matches[pk][0], pk), reverse=True)
            orders = self.visible_orders.in_bulk(ids[first:first + DETAIL_PAGE_SIZE])
            items = []
            for pk in ids[first:first + DETAIL_PAGE_SIZE]:
                if pk not in orders:
                    continue
                created, status, amount = matches[pk]
                items.append({
                    'id': pk, 'client_name': orders[pk].client_name, 'kp_number': orders[pk].kp_number,
                    'created_on': timezone.localtime(created).date().isoformat(),
                    'status': OrderStatus(status).label if status in OrderStatus.values else status,
                    'amount': f'{amount:.2f}',
                })
            return {'kind': 'orders', 'count': len(ids), 'page_size': DETAIL_PAGE_SIZE, 'items': items}

        bucket = self.period(start, end).get(group)
        ids = getattr(bucket, DESIGNER_DETAILS[metric]) if bucket else set()
        cards = Designer.objects.filter(pk__in=ids).order_by('full_name', 'pk')
        items = list(cards.values('id', 'full_name', 'studio', 'created_at')[first:first + DETAIL_PAGE_SIZE])
        amounts = defaultdict(Decimal)
        counts = defaultdict(int)
        page_ids = {item['id'] for item in items}
        for _, order, _, is_new, designer, _ in self.period_orders(start, end, group):
            if is_new and designer in page_ids:
                amounts[designer] += order.amount
                counts[designer] += 1
        for item in items:
            pk = item['id']
            item['created_on'] = timezone.localtime(item.pop('created_at')).date().isoformat()
            item['orders_count'] = counts[pk]
            item['orders_amount'] = f'{amounts[pk]:.2f}'
        return {'kind': 'designers', 'count': len(ids), 'page_size': DETAIL_PAGE_SIZE, 'items': items}

    def rows(self, start, end, comparison, report_end, *, sum_months=False):
        current = self.period(boundary(start), boundary(end), status_end=boundary(report_end))
        baseline = self.period(
            boundary(comparison), boundary(comparison + end - start),
            status_end=boundary(comparison + report_end - start),
        ) if comparison is not None else {}
        keys = current.keys() | baseline.keys()
        monthly_counts = defaultdict(int)
        comparison_counts = defaultdict(int)
        if sum_months:
            for month in range(start, end):
                for key, bucket in self.period(boundary(month), boundary(month + 1)).items():
                    monthly_counts[key] += len(bucket.designers)
            if comparison is not None:
                for month in range(comparison, comparison + end - start):
                    for key, bucket in self.period(boundary(month), boundary(month + 1)).items():
                        comparison_counts[key] += len(bucket.designers)

        def sort_key(key):
            return tuple((self.names[i].get(pk, '').casefold(), pk or 0) for i, pk in enumerate(key))

        rows = []
        for key in sorted(keys, key=sort_key):
            values = current.get(key, Metrics()).values()
            if sum_months:
                values['designers_count'] = monthly_counts[key]
            changes = None
            if comparison is not None:
                previous = baseline.get(key, Metrics()).values()
                if sum_months:
                    previous['designers_count'] = comparison_counts[key]
                changes = {
                    name: percentage(value - previous[name], previous[name])
                    if value is not None and previous[name] else None
                    for name, value in values.items()
                }
            rows.append({
                'key': key,
                'labels': [self.names[i].get(pk, 'Без привязки') for i, pk in enumerate(key)],
                'values': {name: f'{value:.2f}' if isinstance(value, Decimal) else value for name, value in values.items()},
                'change': {name: float(round(value, 2)) if value is not None else None for name, value in changes.items()}
                if changes is not None else None,
            })
        return rows


class ManagementReportView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        if request.user.role not in DESIGNER_REPORT_ROLES:
            return Response({'detail': 'Отчёт вам недоступен.'}, status=http_status.HTTP_403_FORBIDDEN)

        params = request.query_params
        today = timezone.localdate()
        current = month_number(today)
        start = read_month(params, 'month_from', month_number(today.replace(month=1)))
        end = read_month(params, 'month_to', current) + 1
        comparison = read_month(params, 'compare_from')
        depth = LEVELS.get(params.get('level', 'month'))
        if depth is None or not start < end <= current + 1:
            raise ValidationError({'detail': 'Проверьте период и уровень детализации.'})
        if comparison is not None and comparison + end - start > current + 1:
            raise ValidationError({'detail': 'Период сравнения выходит за текущий месяц.'})

        metric = params.get('detail')
        if metric is not None:
            raw_group = params.get('group', '')
            try:
                group = tuple(int(part) for part in raw_group.split(',')) if raw_group else ()
                page = int(params.get('page', '1'))
            except ValueError:
                raise ValidationError({'detail': 'Проверьте группу и номер страницы.'})
            if (metric not in ORDER_DETAILS and metric not in DESIGNER_DETAILS
                    or len(group) > depth or any(pk <= 0 for pk in group) or not 1 <= page <= 2**31 - 1):
                raise ValidationError({'detail': 'Проверьте показатель, группу и номер страницы.'})
            detail_status_end = read_month(params, 'status_month_to', end - 1) + 1
            if not end <= detail_status_end <= current + 1:
                raise ValidationError({'detail': 'Проверьте месяц, на который запрашиваются статусы.'})

        report = ManagementReport(
            request.user, _ids(request, 'city'), _ids(request, 'salon'), _ids(request, 'manager'),
            boundary(max(end, comparison + end - start) if comparison is not None else end), depth,
        )
        if metric is not None:
            return Response(report.details(
                start, end, group, metric, page, status_end=boundary(detail_status_end),
                sum_months=params.get('sum_months') == '1',
            ))
        return Response({
            'options': report.options,
            'totals': report.rows(start, end, comparison, end, sum_months=True),
            'months': [{
                'month': month_date(month).isoformat()[:7],
                'compare_month': month_date(comparison + month - start).isoformat()[:7] if comparison is not None else None,
                'rows': report.rows(month, month + 1, comparison + month - start if comparison is not None else None, end),
            } for month in range(start, end)],
        })
