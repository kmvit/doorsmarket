from django.test import TestCase
from rest_framework.test import APIClient

from installations.models import Installation
from orders.models import Designer, Measurement, MeasurementRequest, Order, Salon
from projects.models import Complaint, ComplaintReason, ProductionSite
from users.models import City, Role, User


class MultiCityLeaderTest(TestCase):
    def test_scope_applies_to_two_cities_and_rejects_third_city(self):
        cities = [City.objects.create(name=f'Город {i}') for i in range(3)]
        leader = User.objects.create_user(username='leader', role=Role.MULTI_CITY_LEADER, city=cities[2])
        leader.managed_cities.set(cities[:2])
        site = ProductionSite.objects.create(name='Завод')
        reason = ComplaintReason.objects.create(name='Причина')
        orders, complaints, designers, salons, measurements, installations = [], [], [], [], [], []
        for index, city in enumerate(cities):
            salon = Salon.objects.create(name=city.name, city=city)
            salons.append(salon)
            manager = User.objects.create_user(username=f'manager{index}', role=Role.MANAGER, city=city, salon=salon)
            order = Order.objects.create(manager=manager, salon=salon, client_name=city.name, status='measurement_scheduled')
            orders.append(order)
            request = MeasurementRequest.objects.create(order=order, created_by=manager)
            measurements.append(Measurement.objects.create(request=request, service_manager=manager))
            installations.append(Installation.objects.create(order=order, created_by=manager))
            designers.append(Designer.objects.create(full_name=city.name, phone=f'+7900000000{index}', city=city))
            complaints.append(Complaint.objects.create(
                source_order=order, initiator=manager, manager=manager, recipient=manager,
                production_site=site, reason=reason, order_number=str(index), client_name=city.name,
                contact_person=city.name, contact_phone='+79000000000', address=city.name,
            ))

        client = APIClient()
        client.force_authenticate(leader)
        for path, records in (
            ('cities', cities), ('orders', orders), ('complaints', complaints), ('designers', designers),
            ('salons', salons), ('measurements', measurements), ('installations', installations),
        ):
            with self.subTest(path=path):
                response = client.get(f'/api/v1/{path}/', {'folder': ''} if path == 'measurements' else {})
                self.assertEqual(response.status_code, 200, response.data)
                rows = response.data.get('results', []) if isinstance(response.data, dict) else response.data
                self.assertEqual({row['id'] for row in rows}, {record.pk for record in records[:2]})
        self.assertEqual(client.get(f'/api/v1/orders/{orders[2].pk}/').status_code, 404)
        self.assertEqual(client.patch(f'/api/v1/complaints/{complaints[0].pk}/',
                                      {'source_order': orders[2].pk}, format='json').status_code, 400)

        report = client.get('/api/v1/reports/management/')
        self.assertEqual(report.status_code, 200, report.data)
        self.assertEqual({item['id'] for item in report.data['options']['cities']}, {city.pk for city in cities[:2]})
        empty_leader = User.objects.create_user(username='empty', role=Role.MULTI_CITY_LEADER, city=cities[0])
        client.force_authenticate(empty_leader)
        self.assertEqual(client.get(f'/api/v1/complaints/{complaints[0].pk}/').status_code, 404)
        self.assertEqual(client.get(f'/api/v1/orders/{orders[0].pk}/').status_code, 404)
