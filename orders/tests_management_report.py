from datetime import datetime
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from orders.models import ActivityKind, Designer, Measurement, MeasurementRequest, Order, OrderActivityLog, OrderStatus, Salon
from users.models import City

URL = '/api/v1/reports/management/'
User = get_user_model()


def moment(month, day):
    return timezone.make_aware(datetime(2026, month, day, 12))


class ManagementReportTests(TestCase):
    def setUp(self):
        self.city = City.objects.create(name='Казань')
        self.other_city = City.objects.create(name='Самара')
        self.salon = Salon.objects.create(name='Первый', city=self.city)
        self.second_salon = Salon.objects.create(name='Второй', city=self.city)
        self.other_salon = Salon.objects.create(name='Третий', city=self.other_city)
        self.manager = self.user('manager', salon=self.salon)
        self.other_manager = self.user('manager', salon=self.second_salon)
        self.admin = self.user('admin')
        self.client = APIClient()
        self.client.force_authenticate(self.admin)
        now = patch('orders.management_report.timezone.localdate', return_value=moment(6, 1).date())
        now.start()
        self.addCleanup(now.stop)

    def user(self, role, **fields):
        return User.objects.create(username=f'{role}-{User.objects.count()}', role=role, **fields)

    def designer(self, manager, created, phone):
        designer = Designer.objects.create(
            full_name=phone, phone=phone, city=manager.salon.city, created_by=manager,
        )
        Designer.objects.filter(pk=designer.pk).update(created_at=created)
        return designer

    def order(self, manager, created, order_status, amount, designer=None):
        order = Order.objects.create(
            manager=manager, salon=manager.salon, client_name='Клиент', status=order_status,
            manual_order_amount=Decimal(amount), has_designer=designer is not None, designer=designer,
        )
        Order.objects.filter(pk=order.pk).update(created_at=created)
        return order

    def report(self, **filters):
        response = self.client.get(URL, {'month_from': '2026-02', 'month_to': '2026-03', **filters})
        self.assertEqual(response.status_code, 200, response.data)
        return response.data

    def test_flows_snapshots_repeats_and_aligned_comparison(self):
        designer = self.designer(self.manager, moment(2, 2), '+79170000001')
        self.designer(self.manager, moment(2, 3), '+79170000002')
        old_order = self.order(self.manager, moment(1, 15), OrderStatus.PAID, '100')
        log = old_order.log_activity(ActivityKind.STATUS_CHANGED, old_status=OrderStatus.ACTIVE, new_status=OrderStatus.PAID)
        OrderActivityLog.objects.filter(pk=log.pk).update(created_at=moment(3, 1))

        measured = self.order(self.manager, moment(2, 5), OrderStatus.MEASUREMENT_DONE, '200', designer)
        self.order(self.other_manager, moment(2, 6), OrderStatus.CANCELLED, '50', designer)
        self.order(self.manager, moment(3, 3), OrderStatus.ACTIVE, '400', designer)
        request = MeasurementRequest.objects.create(order=measured, contact_name='Клиент')
        first = Measurement.objects.create(
            request=request, service_manager=self.manager, is_done=True, done_at=moment(2, 10),
        )
        Measurement.objects.create(
            request=request, service_manager=self.manager, previous=first, is_done=True, done_at=moment(2, 15),
        )
        Measurement.objects.create(request=request, service_manager=self.manager, measurement_date=moment(2, 20))

        data = self.report(level='manager', compare_from='2026-01')
        february, march = [month['rows'][0] for month in data['months']]
        self.assertEqual(february['values'], {
            'pipeline_count': 1, 'pipeline_amount': '200.00',
            'new_count': 2, 'new_amount': '250.00', 'cancelled_pct': '50.00', 'measured_pct': '50.00',
            'measurements_count': 2, 'measurements_amount': '200.00', 'designers_count': 2,
            'active_designers_count': 1, 'active_designers_amount': '250.00',
            'new_designers_count': 2, 'new_designers_amount': '250.00',
        })
        self.assertEqual(february['change']['new_amount'], 150)
        self.assertIsNone(february['change']['pipeline_amount'])
        self.assertIsNone(february['change']['measurements_amount'])
        self.assertEqual(march['values']['pipeline_amount'], '600.00')
        self.assertEqual(march['values']['new_designers_count'], 0)
        self.assertEqual(march['change']['new_amount'], 60)
        self.assertEqual(data['totals'][0]['values']['new_count'], 3)
        self.assertEqual(data['totals'][0]['values']['pipeline_count'], 2)
        self.assertEqual(data['totals'][0]['values']['active_designers_count'], 1)
        feb_rows = data['months'][0]['rows']
        by_group = {tuple(row['key']): row['values'] for row in feb_rows}
        self.assertEqual(by_group[(self.city.pk, self.salon.pk, self.manager.pk)]['new_designers_count'], 2)
        self.assertEqual(by_group[(self.city.pk, self.second_salon.pk, self.other_manager.pk)]['active_designers_count'], 1)

    def test_order_and_filter_visibility_for_each_role(self):
        distant = self.user('manager', salon=self.other_salon)
        self.order(self.manager, moment(2, 2), OrderStatus.ACTIVE, '200')
        self.order(self.other_manager, moment(2, 3), OrderStatus.ACTIVE, '400')
        self.order(distant, moment(2, 4), OrderStatus.ACTIVE, '800')
        self.designer(distant, moment(2, 5), '+79170000003')
        leader = self.user('leader', city=self.city)
        group_leader = self.user('group_leader')
        group_leader.managed_salons.set([self.second_salon, self.other_salon])

        for user, amount, salons in (
            (self.admin, '1400.00', [self.salon, self.second_salon, self.other_salon]),
            (leader, '600.00', [self.salon, self.second_salon]),
            (group_leader, '1200.00', [self.second_salon, self.other_salon]),
            (self.manager, '200.00', [self.salon]),
        ):
            with self.subTest(role=user.role):
                self.client.force_authenticate(user)
                data = self.report()
                self.assertEqual(data['totals'][0]['values']['new_amount'], amount)
                self.assertCountEqual([s['id'] for s in data['options']['salons']], [s.pk for s in salons])

        hidden = self.report(city=self.other_city.pk, salon=self.other_salon.pk, manager=distant.pk)
        self.assertEqual(hidden['totals'][0]['values']['new_count'], 0)
        self.assertEqual(hidden['totals'][0]['values']['designers_count'], 0)

        self.client.force_authenticate(self.admin)
        chosen = self.report(city=f'{self.city.pk},{self.other_city.pk}', salon=f'{self.salon.pk},{self.other_salon.pk}',
                             manager=f'{self.manager.pk},{distant.pk}')
        self.assertEqual(chosen['totals'][0]['values']['new_amount'], '1000.00')

        self.client.force_authenticate(self.user('service_manager', city=self.city))
        self.assertEqual(self.client.get(URL).status_code, 403)

    def test_invalid_period_and_comparison(self):
        for filters in (
            {'month_from': '2026-13'},
            {'month_from': '2026-03', 'month_to': '2026-02'},
            {'month_from': '2026-04', 'month_to': '2026-06', 'compare_from': '2026-05'},
            {'level': 'unsupported'},
        ):
            with self.subTest(filters=filters):
                self.assertEqual(self.client.get(URL, filters).status_code, 400)

    def test_detail_lists_reconcile_with_the_selected_group_and_month(self):
        older = self.designer(self.manager, moment(1, 3), '+79170000001')
        new = self.designer(self.manager, moment(2, 3), '+79170000002')
        idle = self.designer(self.manager, moment(2, 4), '+79170000003')
        old = self.order(self.manager, moment(1, 4), OrderStatus.PAID, '100', older)
        transition = old.log_activity(ActivityKind.STATUS_CHANGED, old_status=OrderStatus.ACTIVE, new_status=OrderStatus.PAID)
        OrderActivityLog.objects.filter(pk=transition.pk).update(created_at=moment(3, 1))
        created = self.order(self.manager, moment(2, 5), OrderStatus.MEASUREMENT_DONE, '200', new)
        transition = created.log_activity(
            ActivityKind.STATUS_CHANGED, old_status=OrderStatus.ACTIVE, new_status=OrderStatus.MEASUREMENT_DONE,
        )
        OrderActivityLog.objects.filter(pk=transition.pk).update(created_at=moment(3, 2))
        self.order(self.other_manager, moment(2, 6), OrderStatus.CANCELLED, '50', new)
        group = (self.city.pk, self.salon.pk, self.manager.pk)
        filters = {'month_to': '2026-02', 'level': 'manager'}
        summary = self.report(**filters)['totals']
        values = next(row['values'] for row in summary if tuple(row['key']) == group)
        filters['group'] = ','.join(map(str, group))

        for metric, expected in (
            ('pipeline_count', [created.pk]), ('new_count', [created.pk]),
            ('designers_count', [older.pk, new.pk, idle.pk]), ('active_designers_count', [new.pk]),
            ('new_designers_count', [new.pk, idle.pk]),
        ):
            with self.subTest(metric=metric):
                result = self.report(detail=metric, **filters)
                self.assertEqual(result['count'], values[metric])
                self.assertCountEqual([item['id'] for item in result['items']], expected)

        pipeline = self.report(detail='pipeline_count', **filters)
        snapshot = pipeline['items'][0]
        self.assertEqual(snapshot['status'], OrderStatus.MEASUREMENT_DONE.label)
        self.assertEqual(snapshot['amount'], '200.00')
        snapshot = self.report(detail='new_count', **filters)['items'][0]
        self.assertEqual(snapshot['status'], OrderStatus.MEASUREMENT_DONE.label)
        self.assertEqual(snapshot['created_on'], '2026-02-05')
        designers = self.report(detail='new_designers_count', **filters)
        by_id = {item['id']: item for item in designers['items']}
        self.assertEqual(by_id[new.pk]['orders_amount'], '200.00')
        self.assertEqual(by_id[idle.pk]['orders_count'], 0)
        self.assertEqual(self.report(detail='pipeline_count', page=2, **filters)['items'], [])

        self.client.force_authenticate(self.other_manager)
        for metric in ('new_count', 'new_designers_count'):
            self.assertEqual(self.report(detail=metric, **filters)['count'], 0)

    def test_cancelled_share_uses_creation_month_and_current_status(self):
        def cancelled_later(created, cancelled):
            order = self.order(self.manager, created, OrderStatus.CANCELLED, '100')
            event = order.log_activity(
                ActivityKind.STATUS_CHANGED, old_status=OrderStatus.ACTIVE, new_status=OrderStatus.CANCELLED,
            )
            OrderActivityLog.objects.filter(pk=event.pk).update(created_at=cancelled)
            return order

        cancelled_later(moment(1, 2), moment(2, 3))
        self.order(self.manager, moment(2, 3), OrderStatus.ACTIVE, '100')
        april_order = cancelled_later(moment(4, 2), moment(5, 3))
        self.order(self.manager, moment(4, 3), OrderStatus.ACTIVE, '100')
        self.order(self.manager, moment(5, 4), OrderStatus.CANCELLED, '100')
        self.order(self.manager, moment(5, 5), OrderStatus.ACTIVE, '100')
        cancelled_later(moment(5, 6), moment(6, 1))

        data = self.report(month_from='2026-04', month_to='2026-05', compare_from='2026-01')
        april, may = [month['rows'][0] for month in data['months']]
        total = data['totals'][0]
        self.assertEqual([row['values']['new_count'] for row in (april, may, total)], [2, 3, 5])
        self.assertEqual([row['values']['cancelled_pct'] for row in (april, may, total)], ['50.00', '66.67', '60.00'])
        self.assertEqual(april['change']['cancelled_pct'], -50)
        self.assertEqual(total['change']['cancelled_pct'], 20)

        detail = self.report(month_from='2026-04', month_to='2026-04', detail='new_count', status_month_to='2026-05')
        order = next(item for item in detail['items'] if item['id'] == april_order.pk)
        self.assertEqual(order['status'], OrderStatus.CANCELLED.label)

    def test_designer_total_includes_older_catalog_cards_without_orders(self):
        before_period = self.designer(self.manager, moment(1, 3), '+79170000001')
        self.designer(self.manager, moment(2, 3), '+79170000002')
        self.designer(self.manager, moment(3, 3), '+79170000003')
        data = self.report(city=self.city.pk)
        february, march = [month['rows'][0]['values'] for month in data['months']]
        self.assertEqual([february['designers_count'], march['designers_count']], [2, 3])
        self.assertEqual(february['active_designers_count'], 0)
        self.assertEqual(data['totals'][0]['values']['designers_count'], 5)
        total_detail = self.report(city=self.city.pk, detail='designers_count', sum_months='1')
        self.assertEqual(total_detail['count'], 5)
        self.assertEqual(len({item['id'] for item in total_detail['items']}), 3)

        detail = self.report(city=self.city.pk, month_to='2026-02', detail='designers_count')
        self.assertIn(before_period.pk, [item['id'] for item in detail['items']])
