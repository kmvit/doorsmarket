"""
Менеджер возвращает заказ из «Не актуален» в «Создан».

Запуск (роль Postgres не умеет создавать БД, поэтому через sqlite):
    DATABASE_ENGINE=django.db.backends.sqlite3 DATABASE_NAME=/tmp/t.sqlite3 \\
        python manage.py test orders.tests_restore_cancelled
"""
from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from orders.models import MeasurementRequest, Order, OrderStatus, Salon
from users.models import City

User = get_user_model()


class RestoreCancelledOrderTest(TestCase):
    def setUp(self):
        self.city = City.objects.create(name='Казань')
        self.salon = Salon.objects.create(name='Салон', city=self.city)
        self.manager = User.objects.create_user(
            username='mgr', password='x', role='manager', city=self.city, salon=self.salon,
        )
        self.client = APIClient()
        self.client.force_authenticate(self.manager)

    def _order(self, status):
        return Order.objects.create(
            manager=self.manager, salon=self.salon, client_name='Клиент', status=status,
        )

    def _restore(self, order):
        return self.client.post(f'/api/v1/orders/{order.id}/transition/', {'status': 'active'})

    def _folder_ids(self, folder):
        response = self.client.get('/api/v1/orders/', {'folder': folder})
        self.assertEqual(response.status_code, 200)
        data = response.data['results'] if isinstance(response.data, dict) else response.data
        return {row['id'] for row in data}

    def test_restore_cancelled(self):
        order = self._order(OrderStatus.CANCELLED)
        response = self._restore(order)
        self.assertEqual(response.status_code, 200)
        order.refresh_from_db()
        self.assertEqual(order.status, OrderStatus.ACTIVE)
        self.assertIn(order.id, self._folder_ids('created'))

    def test_restore_clears_irrelevant_measurement(self):
        order = self._order(OrderStatus.CANCELLED)
        mr = MeasurementRequest.objects.create(
            order=order, contact_name='Клиент', contact_phone='+700',
            created_by=self.manager, is_irrelevant=True, irrelevant_reason='Отказ',
        )
        self.assertEqual(self._restore(order).status_code, 200)
        mr.refresh_from_db()
        self.assertFalse(mr.is_irrelevant)
        self.assertEqual(mr.irrelevant_reason, '')
        self.assertIn(order.id, self._folder_ids('created'))

    def test_restore_completed(self):
        order = self._order(OrderStatus.COMPLETED)
        response = self._restore(order)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['status'], OrderStatus.ACTIVE)
        self.assertIn(order.id, self._folder_ids('created'))
        self.assertEqual(self._restore(order).status_code, 400)
        entry = order.activity_logs.get(old_status=OrderStatus.COMPLETED, new_status=OrderStatus.ACTIVE)
        self.assertEqual(entry.description, 'Заказ возвращён из «Выполнен»')

    def test_cannot_restore_paid(self):
        order = self._order(OrderStatus.PAID)
        self.assertEqual(self._restore(order).status_code, 400)
        order.refresh_from_db()
        self.assertEqual(order.status, OrderStatus.PAID)

    def test_installer_forbidden(self):
        order = self._order(OrderStatus.CANCELLED)
        installer = User.objects.create_user(
            username='inst', password='x', role='installer', city=self.city,
        )
        self.client.force_authenticate(installer)
        self.assertIn(self._restore(order).status_code, (403, 404))

    def test_resubmit_measurement_request_after_restore(self):
        """Заказ с неактуальным замером вернули в «Создан» — заявку можно подать заново."""
        from django.utils import timezone
        from orders.models import Measurement

        order = self._order(OrderStatus.CANCELLED)
        sm = User.objects.create_user(username='sm', password='x', role='service_manager', city=self.city)
        mr = MeasurementRequest.objects.create(
            order=order, contact_name='Клиент', contact_phone='+700',
            created_by=self.manager, is_irrelevant=True,
        )
        m = Measurement.objects.create(request=mr, service_manager=sm, measurement_date=timezone.now())
        self.assertEqual(self._restore(order).status_code, 200)

        response = self.client.post(
            f'/api/v1/orders/{order.id}/measurement-request/',
            {'contact_name': 'Клиент', 'contact_phone': '+79270000000'}, format='json',
        )
        self.assertEqual(response.status_code, 200, response.data)
        order.refresh_from_db()
        m.refresh_from_db()
        self.assertEqual(order.status, OrderStatus.MEASUREMENT_REQUESTED)
        self.assertIsNone(m.measurement_date)
        self.assertIn(order.id, self._folder_ids('measurement_requested'))

    def test_edit_request_does_not_change_status(self):
        """Обычная правка заявки у заказа в работе статус не трогает."""
        order = self._order(OrderStatus.MEASUREMENT_SCHEDULED)
        MeasurementRequest.objects.create(
            order=order, contact_name='Клиент', contact_phone='+700', created_by=self.manager,
        )
        response = self.client.post(
            f'/api/v1/orders/{order.id}/measurement-request/', {'comment': 'x'}, format='json',
        )
        self.assertEqual(response.status_code, 200, response.data)
        order.refresh_from_db()
        self.assertEqual(order.status, OrderStatus.MEASUREMENT_SCHEDULED)


class RestoredOrderFullCycleTest(TestCase):
    """
    Вернули из «Не актуален» в «Создан» — дальше всё как у обычного заказа:
    заявку подают заново даже после выполненного замера (будет новый замер),
    а до повторной подачи старый замер не висит у СМ в работе.
    """

    _order = RestoreCancelledOrderTest._order
    _restore = RestoreCancelledOrderTest._restore

    def setUp(self):
        RestoreCancelledOrderTest.setUp(self)
        from orders.models import Measurement, MeasurementOpening
        self.sm = User.objects.create_user(username='sm', password='x', role='service_manager', city=self.city)
        self.order = self._order(OrderStatus.CANCELLED)
        self.mr = MeasurementRequest.objects.create(
            order=self.order, contact_name='Клиент', contact_phone='+700', created_by=self.manager,
        )
        self.Measurement = Measurement
        self.old = Measurement.objects.create(request=self.mr, service_manager=self.sm, is_done=True)
        MeasurementOpening.objects.create(measurement=self.old, opening_number=1, room_name='Кухня')

    def _resubmit(self):
        return self.client.post(
            f'/api/v1/orders/{self.order.id}/measurement-request/',
            {'contact_name': 'Клиент', 'contact_phone': '+79270000000'}, format='json',
        )

    def test_resubmit_after_done_measurement_creates_new_one(self):
        self.assertEqual(self._restore(self.order).status_code, 200)
        response = self._resubmit()
        self.assertEqual(response.status_code, 200, response.data)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, OrderStatus.MEASUREMENT_REQUESTED)
        new = self.Measurement.objects.exclude(pk=self.old.pk).get(request=self.mr)
        self.assertFalse(new.is_done)
        self.assertEqual(new.previous_id, self.old.pk)
        self.assertEqual(new.service_manager, self.sm)
        self.assertEqual(new.openings.get().room_name, 'Кухня')
        self.old.refresh_from_db()
        self.assertTrue(self.old.is_done)

    def test_done_measurement_still_blocks_normal_order(self):
        self.order.status = OrderStatus.MEASUREMENT_DONE
        self.order.save()
        self.assertEqual(self._resubmit().status_code, 400)

    def _sm_ids(self, folder=None):
        self.client.force_authenticate(self.sm)
        params = {'folder': folder} if folder else {}
        data = self.client.get('/api/v1/measurements/', params).data
        self.client.force_authenticate(self.manager)
        rows = data['results'] if isinstance(data, dict) else data
        return {r['id'] for r in rows if r.get('id')}

    def test_restored_order_measurement_hidden_from_sm_until_resubmit(self):
        pending = self.Measurement.objects.create(request=self.mr, service_manager=self.sm)
        self._restore(self.order)
        self.assertNotIn(pending.id, self._sm_ids())
        self.assertNotIn(pending.id, self._sm_ids('unscheduled'))
        self.assertIn(self.old.id, self._sm_ids())  # выполненный остаётся в истории
        self._resubmit()
        self.assertIn(pending.id, self._sm_ids('unscheduled'))
