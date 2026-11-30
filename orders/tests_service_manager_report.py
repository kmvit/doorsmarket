"""
Отчёт по замерам для расчёта зарплаты СМ (по образцу «Отчет по замерам.xlsx»):
шкала по количеству проёмов, удалённость × 30 ₽, итоги, выгрузка в Excel.

Запуск (роль Postgres не умеет создавать БД, поэтому через sqlite):
    DATABASE_ENGINE=django.db.backends.sqlite3 DATABASE_NAME=/tmp/t.sqlite3 \\
        python manage.py test orders.tests_service_manager_report
"""
from datetime import datetime
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from orders.models import Measurement, MeasurementOpening, MeasurementRequest, Order, OrderStatus, Salon
from users.models import City

User = get_user_model()
URL = '/api/v1/reports/service-managers/'


def aware(y, m, d):
    return timezone.make_aware(datetime(y, m, d, 12, 0))


class ServiceManagerReportTest(TestCase):
    def setUp(self):
        self.kazan = City.objects.create(name='Казань')
        self.samara = City.objects.create(name='Самара')
        self.salon = Salon.objects.create(name='Академи', city=self.kazan)
        self.far_salon = Salon.objects.create(name='Самарский', city=self.samara)
        self.leader = User.objects.create_user(username='boss', password='x', role='leader', city=self.kazan)
        self.manager = User.objects.create_user(
            username='mgr', password='x', role='manager', city=self.kazan, salon=self.salon,
        )
        self.far_manager = User.objects.create_user(
            username='far', password='x', role='manager', city=self.samara, salon=self.far_salon,
        )
        self.petr = User.objects.create_user(
            username='petr', password='x', role='service_manager', city=self.kazan,
            first_name='Пётр', last_name='Петров',
        )
        self.ivan = User.objects.create_user(
            username='ivan', password='x', role='service_manager', city=self.kazan,
            first_name='Иван', last_name='Иванов',
        )
        self.far_sm = User.objects.create_user(username='farsm', password='x', role='service_manager', city=self.samara)

        self.m1 = self.measurement(self.petr, aware(2026, 9, 10), openings=3)
        self.m2 = self.measurement(self.petr, aware(2026, 10, 2))
        self.m3 = self.measurement(self.ivan, aware(2026, 10, 5))
        self.measurement(self.petr, None)                                 # не выполнен
        self.measurement(self.far_sm, aware(2026, 10, 3), manager=self.far_manager)  # чужой город

        self.client = APIClient()
        self.client.force_authenticate(self.leader)

    def measurement(self, sm, done_at, openings=0, manager=None):
        manager = manager or self.manager
        order = Order.objects.create(
            manager=manager, salon=manager.salon, client_name=f'Клиент {sm.username}',
            address='ул. Ленина, 1', kp_number='КП-1', status=OrderStatus.MEASUREMENT_DONE,
        )
        req = MeasurementRequest.objects.create(order=order, contact_name='К', contact_phone='+7', created_by=manager)
        m = Measurement.objects.create(request=req, service_manager=sm, is_done=bool(done_at), done_at=done_at)
        for n in range(openings):
            MeasurementOpening.objects.create(measurement=m, opening_number=n + 1)
        return m

    def get(self, **params):
        response = self.client.get(URL, params)
        self.assertEqual(response.status_code, 200, response.data)
        return response.data

    def counts(self, data):
        return {r['service_manager']['id']: r['measurements_count'] for r in data['service_managers']}

    def row(self, data, sm):
        return next(r for r in data['service_managers'] if r['service_manager']['id'] == sm.id)

    def test_admin_changes_city_rates_and_report_uses_order_city(self):
        admin = User.objects.create_superuser(username='admin', password='x', role='admin')
        self.client.force_login(admin)
        url = reverse('admin:users_city_change', args=[self.samara.pk])
        form = self.client.get(url).context['adminform'].form
        data = {name: form[name].value() if form[name].value() is not None else '' for name in form.fields}
        data.update(measurement_rate_5='-1', measurement_km_rate='32.12', measurement_weekend_rate='315.20')
        self.assertIn('measurement_rate_5', self.client.post(url, data).context['adminform'].form.errors)
        data['measurement_rate_5'] = '950.50'
        self.assertEqual(self.client.post(url, data).status_code, 302)

        self.client.force_authenticate(admin)
        far = self.measurement(self.petr, aware(2026, 10, 4), openings=1, manager=self.far_manager)
        Measurement.objects.filter(pk=far.pk).update(distance_payment='invoice', distance_km=Decimal('2.5'))
        report = self.get()
        rows = {r['id']: r for r in self.row(report, self.petr)['measurements']}
        self.assertEqual(rows[self.m1.pk]['total'], '750.00')
        self.assertEqual(rows[far.pk]['total'], '1346.00')
        tariffs = {t['city_name']: t for t in report['city_tariffs']}
        self.assertEqual(rows[far.pk]['weekend_supplement'], '315.20')
        self.assertEqual(tariffs['Самара']['distance_rate'], '32.12')
        self.assertEqual(tariffs['Казань']['openings'][0]['amount'], '750.00')

    def test_counts_done_measurements_in_own_city(self):
        data = self.get()
        self.assertEqual(self.counts(data), {self.petr.id: 2, self.ivan.id: 1})
        # m1 — 3 проёма → 750 ₽; у m2 и m3 проёмов нет → 0
        self.assertEqual(data['totals']['measurements_count'], 3)
        self.assertEqual(data['totals']['total'], '750.00')

    def test_period_is_by_done_date(self):
        data = self.get(date_from='2026-10-01', date_to='2026-10-31')
        self.assertEqual(self.counts(data), {self.petr.id: 1, self.ivan.id: 1})

    def test_measurement_row_like_template(self):
        petr = self.row(self.get(), self.petr)
        self.assertEqual(petr['service_manager']['full_name'], 'Пётр Петров')
        first, second = petr['measurements']
        # Номера в отчёте СМ — с 1, по дате выполнения
        self.assertEqual((first['number'], second['number']), (1, 2))
        self.assertEqual(first['id'], self.m1.id)
        self.assertEqual(first['address'], 'ул. Ленина, 1')
        self.assertEqual(first['order_id'], self.m1.request.order_id)
        self.assertEqual(first['manager_name'], 'mgr')
        self.assertEqual(first['openings_total'], 3)
        self.assertEqual(first['measurement_sum'], '750.00')
        self.assertEqual(first['total'], '750.00')

    def test_filter_by_service_manager(self):
        self.assertEqual(self.counts(self.get(service_manager=self.ivan.id)), {self.ivan.id: 1})

    def test_service_manager_sees_only_own_report(self):
        self.client.force_authenticate(self.petr)
        # Даже если попросить чужого СМ — отдаём только свой отчёт
        data = self.get(service_manager=self.ivan.id)
        self.assertEqual(self.counts(data), {self.petr.id: 2})

    def test_manager_has_no_access(self):
        self.client.force_authenticate(self.manager)
        self.assertEqual(self.client.get(URL).status_code, 403)

    def test_distance_counted_only_if_not_paid_on_site(self):
        Measurement.objects.filter(pk=self.m1.pk).update(distance_payment='invoice', distance_km=Decimal('12.5'))
        Measurement.objects.filter(pk=self.m3.pk).update(distance_payment='on_site', distance_km=Decimal('50'))
        data = self.get()
        first = self.row(data, self.petr)['measurements'][0]
        self.assertEqual(first['distance_sum'], '375.00')      # 12,5 км × 30
        self.assertEqual(first['total'], '1125.00')            # 750 + 375
        ivan = self.row(data, self.ivan)
        self.assertEqual(ivan['measurements'][0]['distance_sum'], '0.00')   # удалённость оплачена на месте
        self.assertEqual(data['totals']['total'], '1125.00')

    def test_measurement_paid_on_site_is_listed_but_not_counted(self):
        Measurement.objects.filter(pk=self.m1.pk).update(
            paid_on_site=True, distance_payment='invoice', distance_km=Decimal('10'),
        )
        data = self.get()
        petr = self.row(data, self.petr)
        first = petr['measurements'][0]
        # В отчёте замер есть…
        self.assertEqual(first['id'], self.m1.id)
        self.assertEqual(first['payment_status'], 'Оплачен на месте')
        self.assertTrue(first['paid_on_site'])
        # …но в зарплату не идёт: ни сумма по замеру, ни удалённость
        self.assertEqual((first['measurement_sum'], first['distance_sum'], first['total']), ('0.00', '0.00', '0.00'))
        self.assertEqual(petr['total'], '0.00')
        self.assertEqual(petr['measurements_count'], 2)
        # Неоплаченный — как обычно
        self.assertEqual(petr['measurements'][1]['payment_status'], 'Не оплачен')

    def test_paid_on_site_saved_from_site_conditions(self):
        self.client.force_authenticate(self.petr)
        url = f'/api/v1/measurements/{self.m2.id}/set_site_conditions/'
        response = self.client.post(url, {'paid_on_site': True}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(response.data['paid_on_site'])
        self.client.post(url, {'paid_on_site': 'false'}, format='json')
        self.m2.refresh_from_db()
        self.assertFalse(self.m2.paid_on_site)

    def test_panels_count_as_extra_openings(self):
        # В m1 три проёма: у двух галочка «Панели» (2 и 1 шт.), у третьего количество без галочки не в счёт
        o1, o2, o3 = self.m1.openings.order_by('opening_number')
        MeasurementOpening.objects.filter(pk=o1.pk).update(has_panels=True, panels_count=2)
        MeasurementOpening.objects.filter(pk=o2.pk).update(has_panels=True, panels_count=1)
        MeasurementOpening.objects.filter(pk=o3.pk).update(has_panels=False, panels_count=5)
        first = self.row(self.get(), self.petr)['measurements'][0]
        self.assertEqual((first['openings_count'], first['panels_count'], first['openings_total']), (3, 3, 6))
        self.assertEqual(first['measurement_sum'], '900.00')   # 6 проёмов → ступень 6–9

    def test_month_total_is_sum_of_measurement_totals(self):
        for n in range(4, 13):                                 # m1 → 12 проёмов: 1200 ₽
            MeasurementOpening.objects.create(measurement=self.m1, opening_number=n)
        Measurement.objects.filter(pk=self.m2.pk).update(distance_payment='invoice', distance_km=Decimal('10'))
        petr = self.row(self.get(), self.petr)
        self.assertEqual(petr['measurements_sum'], '1200.00')
        self.assertEqual(petr['distance_sum'], '300.00')
        self.assertEqual(petr['total'], '1500.00')

    def test_per_opening_scheme_with_mixed_types_and_weekend_export(self):
        from io import BytesIO
        from openpyxl import load_workbook

        City.objects.filter(pk=self.kazan.pk).update(
            measurement_pay_scheme='per_opening', measurement_base_rate=500, measurement_opening_rate=100,
            measurement_pocket_rate=150, measurement_partition_rate=200, measurement_overlay_rate=300,
        )
        saturday = self.measurement(self.petr, aware(2026, 10, 3))
        for i, kind in enumerate(('interior', 'pocket', 'partition', 'entrance_overlay'), 1):
            MeasurementOpening.objects.create(
                measurement=saturday, opening_number=i, door_type=kind,
                has_panels=i == 2, panels_count=2 if i == 2 else 0,
            )
        sunday = self.measurement(self.petr, aware(2026, 10, 4))
        Measurement.objects.filter(pk=sunday.pk).update(paid_on_site=True)
        report = self.get(date_from='2026-10-02', date_to='2026-10-04')
        friday, sat, sun = self.row(report, self.petr)['measurements']
        self.assertEqual((friday['measurement_sum'], friday['weekend_supplement']), ('500.00', '0.00'))
        self.assertEqual((sat['measurement_sum'], sat['weekend_supplement']), ('1700.00', '250.00'))
        self.assertEqual((sun['measurement_sum'], sun['weekend_supplement']), ('0.00', '0.00'))
        self.assertEqual(report['totals']['total'], '2200.00')
        response = self.client.get(URL, {'export': 'xlsx', 'date_from': '2026-10-03', 'date_to': '2026-10-03'})
        sheet = load_workbook(BytesIO(response.content))['Пётр Петров']
        self.assertEqual((sheet['I3'].value, sheet['K3'].value, sheet['K4'].value), (1700, 1700, 1700))

    def test_weekend_supplement_per_measurement_by_local_completion_date(self):
        from datetime import timezone as datetime_timezone
        with timezone.override('Europe/Moscow'):
            # В UTC ещё пятница, в часовом поясе отчёта уже суббота.
            done = datetime(2026, 10, 2, 21, 15, tzinfo=datetime_timezone.utc)
            self.measurement(self.petr, done, openings=1)
            self.measurement(self.petr, done, openings=1)
            report = self.get(date_from='2026-10-03', date_to='2026-10-03')
            self.assertEqual(report['totals']['total'], '2000.00')
            City.objects.filter(pk=self.kazan.pk).update(measurement_weekend_rate=0)
            report = self.get(date_from='2026-10-03', date_to='2026-10-03')
            self.assertEqual(report['totals']['total'], '1500.00')

    def test_excel_export(self):
        from io import BytesIO
        from openpyxl import load_workbook
        response = self.client.get(URL, {'export': 'xlsx'})
        self.assertEqual(response.status_code, 200)
        wb = load_workbook(BytesIO(response.content))
        ws = wb['Пётр Петров']
        self.assertEqual(ws['A2'].value, '№')
        self.assertEqual(ws['E2'].value, 'Номер замера')
        self.assertEqual(ws['K2'].value, 'Итого по замеру')
        self.assertEqual(ws['A3'].value, 1)
        self.assertIsInstance(ws['E3'].value, int)
        self.assertEqual(ws['K3'].value, 750)
        self.assertEqual(ws['I3'].number_format, '#,##0.00')
        self.assertEqual(ws['A5'].value, 'Итого за месяц')
        self.assertEqual(ws['K5'].value, 750)


class TariffTest(SimpleTestCase):
    """Шкала «сумма по замеру» из образца отчёта."""

    def test_tariff_steps(self):
        from orders.service_manager_report import measurement_sum
        cases = {0: 0, 1: 750, 5: 750, 6: 900, 9: 900, 10: 1200, 14: 1200, 15: 1800, 19: 1800,
                 20: 2400, 29: 2400, 30: 3600, 40: 3600, 41: 4800, 60: 4800}
        for openings, amount in cases.items():
            self.assertEqual(measurement_sum(openings), (Decimal(amount), False), openings)

    def test_over_sixty_is_flagged(self):
        from orders.service_manager_report import measurement_sum
        self.assertEqual(measurement_sum(61), (Decimal(4800), True))
