"""
E2E-тест красивого КП: кнопка «сформировать» → подбор картинок из каталога →
уточнение по проёму → PDF.

Запуск (роль Postgres не умеет создавать БД, поэтому через sqlite):
    DATABASE_ENGINE=django.db.backends.sqlite3 DATABASE_NAME=/tmp/t.sqlite3 \\
        python manage.py test orders.tests_pretty_offer
"""
import datetime
import io
import shutil
import tempfile
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from catalog.models import DoorColor, DoorImage, DoorModel, DoorSeries
from orders.models import (
    AddonKind,
    OfferTextPreset,
    Order,
    OrderAddon,
    OrderAttachment,
    OrderItem,
    OrderStatus,
    PrettyOffer,
    Salon,
)
from users.models import City

User = get_user_model()

MEDIA_ROOT = tempfile.mkdtemp(prefix='pretty-offer-test-')


def make_png(color=(200, 170, 130)) -> bytes:
    """Маленькая картинка-заглушка: настоящие jpg каталога тесту не нужны."""
    from PIL import Image

    buffer = io.BytesIO()
    Image.new('RGB', (46, 100), color).save(buffer, format='PNG')
    return buffer.getvalue()


def upload(name: str, color=(200, 170, 130)) -> SimpleUploadedFile:
    return SimpleUploadedFile(name, make_png(color), content_type='image/png')


@override_settings(MEDIA_ROOT=MEDIA_ROOT)
class PrettyOfferFlowTest(TestCase):
    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(MEDIA_ROOT, ignore_errors=True)
        super().tearDownClass()

    def setUp(self):
        self.city = City.objects.create(name='Казань')
        self.salon = Salon.objects.create(name='Салон', city=self.city)
        self.manager = User.objects.create_user(
            username='mgr', password='x', role='manager', city=self.city, salon=self.salon,
        )
        self.client = APIClient()
        self.client.force_authenticate(self.manager)

        # Каталог: Epsilon в двух цветах, у Капучино два варианта полотна.
        series = DoorSeries.objects.create(name='Модерн')
        self.model = DoorModel.objects.create(series=series, name='Epsilon')
        self.capuccino = DoorColor.objects.create(name='Капучино')
        self.oak = DoorColor.objects.create(name='Дуб антик')
        self.img_1 = DoorImage.objects.create(
            door_model=self.model, color=self.capuccino, variant='1', image=upload('1.png'),
        )
        self.img_12 = DoorImage.objects.create(
            door_model=self.model, color=self.capuccino, variant='12', image=upload('12.png'),
        )
        self.img_oak = DoorImage.objects.create(
            door_model=self.model, color=self.oak, variant='1', image=upload('oak.png'),
        )

        self.order = Order.objects.create(
            manager=self.manager, salon=self.salon, client_name='Земфира',
            kp_number='40-284021-5', status=OrderStatus.ACTIVE,
            goods_amount=Decimal('636900'), products_amount=Decimal('310300'),
            glass_amount=Decimal('0'), services_amount=Decimal('21450'),
            total_amount=Decimal('968650'), discount_amount=Decimal('142080'),
            total_with_discount=Decimal('826570'),
        )
        # Проём 1 — распознаётся целиком; проём 2 — вариант не указан, нужно
        # уточнение; проём 3 — модели вообще нет в каталоге.
        self.item_ok = OrderItem.objects.create(
            order=self.order, opening_number=1, room_name='Спальня',
            model_name='Полотно Epsilon 12 Капуччино 2000*800 Д1',
            door_height=2000, door_width=800, amount=Decimal('31500'), position=0,
        )
        self.item_ambiguous = OrderItem.objects.create(
            order=self.order, opening_number=2, room_name='Кухня',
            model_name='Полотно Epsilon Капучино 2100*700 Д2',
            door_height=2100, door_width=700, amount=Decimal('25500'), position=1,
        )
        self.item_unknown = OrderItem.objects.create(
            order=self.order, opening_number=3, room_name='Санузел',
            model_name='Некая дверь Розовый перламутр',
            door_height=2000, door_width=600, position=2,
        )

        # Сопутствующие позиции заказа — из них менеджер собирает комплектацию
        # проёма (короб на один проём, наличник — с дробным количеством).
        self.box = OrderAddon.objects.create(
            order=self.order, kind=AddonKind.BOX, name='Короб Epsilon Капучино',
            quantity=Decimal('1.00'), size='2100*70', position=0,
        )
        self.platband = OrderAddon.objects.create(
            order=self.order, kind=AddonKind.PLATBAND, name='Наличник Epsilon Капучино',
            quantity=Decimal('2.50'), position=1,
        )

    # ---------- сборка ----------

    def test_build_creates_offer_and_matches_what_it_can(self):
        response = self.client.post(f'/api/v1/orders/{self.order.pk}/pretty-offer/')
        self.assertEqual(response.status_code, 201, response.data)

        offer = PrettyOffer.objects.get(order=self.order)
        self.assertEqual(offer.items.count(), 3)
        self.assertEqual(offer.created_by, self.manager)
        # Пресет по умолчанию подставился из справочника.
        self.assertIsNotNone(offer.preset)

        by_opening = {item.order_item.opening_number: item for item in offer.items.all()}
        self.assertEqual(by_opening[1].front_image_id, self.img_12.pk)
        self.assertFalse(by_opening[1].needs_clarification)
        # Вариант не указан — картинку не выдумываем.
        self.assertIsNone(by_opening[2].front_image_id)
        self.assertTrue(by_opening[2].needs_clarification)
        self.assertTrue(by_opening[3].needs_clarification)
        self.assertEqual(response.data['needs_clarification_count'], 2)

    def test_rebuild_keeps_manager_choices_and_picks_up_new_openings(self):
        self.client.post(f'/api/v1/orders/{self.order.pk}/pretty-offer/')
        offer = PrettyOffer.objects.get(order=self.order)
        item = offer.items.get(order_item=self.item_ambiguous)
        self.client.patch(
            f'/api/v1/pretty-offer-items/{item.pk}/',
            {'front_image': self.img_1.pk, 'description': 'Стекло бронза'},
            format='json',
        )
        OrderItem.objects.create(
            order=self.order, opening_number=4, room_name='Гардероб',
            model_name='Полотно Epsilon 1 Дуб антик', position=3,
        )

        self.client.post(f'/api/v1/orders/{self.order.pk}/pretty-offer/')

        item.refresh_from_db()
        self.assertEqual(item.front_image_id, self.img_1.pk)
        self.assertEqual(item.description, 'Стекло бронза')
        self.assertEqual(offer.items.count(), 4)
        new_item = offer.items.get(order_item__opening_number=4)
        self.assertEqual(new_item.front_image_id, self.img_oak.pk)

    def test_removed_order_item_drops_out_of_offer(self):
        self.client.post(f'/api/v1/orders/{self.order.pk}/pretty-offer/')
        self.item_unknown.delete()
        self.client.post(f'/api/v1/orders/{self.order.pk}/pretty-offer/')
        offer = PrettyOffer.objects.get(order=self.order)
        self.assertEqual(offer.items.count(), 2)

    # ---------- окно уточнения ----------

    def test_clarifications_report_what_was_recognised(self):
        self.client.post(f'/api/v1/orders/{self.order.pk}/pretty-offer/')
        response = self.client.get(
            f'/api/v1/orders/{self.order.pk}/pretty-offer/clarifications/'
        )
        self.assertEqual(response.status_code, 200)
        by_opening = {row['opening_number']: row for row in response.data}
        self.assertEqual(set(by_opening), {2, 3})

        ambiguous = by_opening[2]['match']['front']
        self.assertEqual(ambiguous['model_name'], 'Epsilon')
        self.assertEqual(ambiguous['color_name'], 'Капучино')
        self.assertIn('variant_ambiguous', ambiguous['problems'])
        self.assertEqual(ambiguous['variant_options'], ['1', '12'])

        unknown = by_opening[3]['match']['front']
        self.assertIn('model_not_found', unknown['problems'])

    def test_manager_upload_resolves_opening(self):
        self.client.post(f'/api/v1/orders/{self.order.pk}/pretty-offer/')
        offer = PrettyOffer.objects.get(order=self.order)
        item = offer.items.get(order_item=self.item_unknown)

        response = self.client.patch(
            f'/api/v1/pretty-offer-items/{item.pk}/',
            {'front_custom_image': upload('custom.png')},
            format='multipart',
        )
        self.assertEqual(response.status_code, 200, response.data)
        item.refresh_from_db()
        self.assertFalse(item.needs_clarification)

    def test_two_sided_needs_both_pictures(self):
        self.client.post(f'/api/v1/orders/{self.order.pk}/pretty-offer/')
        offer = PrettyOffer.objects.get(order=self.order)
        item = offer.items.get(order_item=self.item_ok)
        self.client.patch(
            f'/api/v1/pretty-offer-items/{item.pk}/', {'two_sided': True}, format='json',
        )
        item.refresh_from_db()
        self.assertTrue(item.needs_clarification)

        self.client.patch(
            f'/api/v1/pretty-offer-items/{item.pk}/',
            {'back_image': self.img_oak.pk}, format='json',
        )
        item.refresh_from_db()
        self.assertFalse(item.needs_clarification)

    # ---------- цвет на все проёмы ----------

    def test_apply_color_fills_openings_where_only_color_was_missing(self):
        """
        В КП фабрики цвета нет, но внутри заказа он обычно один. Менеджер
        выбирает его один раз — остальные проёмы заполняются сами.
        """
        # Обе двери Epsilon с указанным вариантом, но без цвета в тексте.
        self.item_ok.model_name = 'Epsilon 12 без указания цвета'
        self.item_ok.save(update_fields=['model_name'])
        self.item_ambiguous.model_name = 'Epsilon 1 без указания цвета'
        self.item_ambiguous.save(update_fields=['model_name'])

        self.client.post(f'/api/v1/orders/{self.order.pk}/pretty-offer/')
        offer = PrettyOffer.objects.get(order=self.order)
        self.assertEqual(offer.items.filter(front_image__isnull=False).count(), 0)

        response = self.client.post(
            f'/api/v1/pretty-offers/{offer.pk}/apply-color/',
            {'color': self.capuccino.pk}, format='json',
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['stats']['filled'], 2)

        by_opening = {i.order_item.opening_number: i for i in offer.items.all()}
        # Вариант из текста уважается: 12-й и 1-й — разные полотна.
        self.assertEqual(by_opening[1].front_image_id, self.img_12.pk)
        self.assertEqual(by_opening[2].front_image_id, self.img_1.pk)

    def test_apply_color_does_not_touch_manager_choice(self):
        self.client.post(f'/api/v1/orders/{self.order.pk}/pretty-offer/')
        offer = PrettyOffer.objects.get(order=self.order)
        item = offer.items.get(order_item=self.item_ambiguous)
        self.client.patch(
            f'/api/v1/pretty-offer-items/{item.pk}/',
            {'front_image': self.img_oak.pk}, format='json',
        )

        self.client.post(
            f'/api/v1/pretty-offers/{offer.pk}/apply-color/',
            {'color': self.capuccino.pk}, format='json',
        )

        item.refresh_from_db()
        self.assertEqual(item.front_image_id, self.img_oak.pk)

    def test_apply_color_skips_models_without_that_color(self):
        self.client.post(f'/api/v1/orders/{self.order.pk}/pretty-offer/')
        offer = PrettyOffer.objects.get(order=self.order)

        response = self.client.post(
            f'/api/v1/pretty-offers/{offer.pk}/apply-color/',
            {'color': self.capuccino.pk}, format='json',
        )
        stats = response.data['stats']
        # Третий проём — модели нет в каталоге, её не заполнить ничем.
        self.assertEqual(stats['no_model'], 1)

    def test_apply_color_requires_known_color(self):
        self.client.post(f'/api/v1/orders/{self.order.pk}/pretty-offer/')
        offer = PrettyOffer.objects.get(order=self.order)
        self.assertEqual(
            self.client.post(
                f'/api/v1/pretty-offers/{offer.pk}/apply-color/', {}, format='json',
            ).status_code, 400,
        )
        self.assertEqual(
            self.client.post(
                f'/api/v1/pretty-offers/{offer.pk}/apply-color/',
                {'color': 999999}, format='json',
            ).status_code, 400,
        )

    # ---------- суммы ----------

    def test_append_combines_factory_totals_and_excludes_removed_delivery(self):
        url = f'/api/v1/orders/{self.order.pk}/append_from_parsed/'
        payload = {
            'kp_number': 'Дополнительное КП', 'items': [{'model_name': 'Дверь', 'amount': '1000.10'}],
            'original_line_totals': {'goods_amount': '1000.10', 'services_amount': '200',
                                     'glass_amount': '0', 'products_amount': '0'},
            'totals': {'goods_amount': '1000.10', 'services_amount': '200',
                       'total_amount': '1200.10', 'total_with_discount': '1100.10'},
        }
        for _ in range(2):
            response = self.client.post(url, payload, format='json')
            self.assertEqual(response.status_code, 200, response.data)
        response = self.client.post(f'/api/v1/orders/{self.order.pk}/pretty-offer/')
        self.assertEqual(response.status_code, 201, response.data)
        totals = response.data['totals']
        self.assertEqual(Decimal(totals['total_amount']), Decimal('970650.20'))
        self.assertEqual(Decimal(totals['total_with_discount']), Decimal('828370.20'))
        self.assertEqual(Decimal(totals['goods_amount']), Decimal('949200.20'))
        self.assertEqual(Decimal(totals['services_amount']), Decimal('21450'))

        response = self.client.get('/api/v1/workshop/', {'amount_min': '828370.20', 'amount_max': '828370.20'})
        self.assertEqual(response.status_code, 200, response.data)
        rows = response.data['results'] if isinstance(response.data, dict) else response.data
        self.assertEqual([(r['id'], r['order_amount']) for r in rows], [(self.order.pk, '828370.20')])

    def test_old_append_rebuilds_priced_lines_and_preserves_manual_discounted_total(self):
        self.order.log_activity('items_changed', description='Добавлено КП № 2: позиций 1, сопутствующих 0')
        self.order.items.update(amount=100)
        self.order.addons.update(price=10)
        offer = PrettyOffer.objects.create(order=self.order)
        totals = offer.resolved_totals()
        self.assertEqual(totals['total_amount'], Decimal('335'))
        self.assertIsNone(totals['total_with_discount'])
        self.assertFalse(self.client.get('/api/v1/workshop/', {'amount_min': '0'}).data)
        offer.total_with_discount_override = Decimal('310')
        offer.save()
        rows = self.client.get('/api/v1/workshop/', {'amount_max': '310'}).data
        self.assertEqual(rows[0]['order_amount'], '310.00')
        self.assertEqual(offer.resolved_totals()['total_with_discount'], Decimal('310'))

    def test_totals_come_from_order_and_can_be_overridden(self):
        self.client.post(f'/api/v1/orders/{self.order.pk}/pretty-offer/')
        offer = PrettyOffer.objects.get(order=self.order)

        totals = offer.resolved_totals()
        # Товар и изделия в красивом КП идут одной строкой.
        self.assertEqual(totals['goods_amount'], Decimal('947200'))
        self.assertEqual(totals['services_amount'], Decimal('21450'))
        self.assertEqual(totals['total_amount'], Decimal('968650'))
        self.assertEqual(totals['total_with_discount'], Decimal('826570'))

        response = self.client.patch(
            f'/api/v1/pretty-offers/{offer.pk}/',
            {'total_with_discount_override': '800000', 'comment': 'Скидка до конца месяца'},
            format='json',
        )
        self.assertEqual(response.status_code, 200, response.data)
        offer.refresh_from_db()
        self.assertEqual(offer.resolved_totals()['total_with_discount'], Decimal('800000'))
        # Остальные суммы остались посчитанными из заказа.
        self.assertEqual(offer.resolved_totals()['total_amount'], Decimal('968650'))

    def test_kit_check_uses_original_total_even_after_manual_edit(self):
        self.client.post(f'/api/v1/orders/{self.order.pk}/pretty-offer/')
        offer = PrettyOffer.objects.get(order=self.order)
        response = self.client.patch(
            f'/api/v1/pretty-offers/{offer.pk}/', {'total_amount_override': '950000'}, format='json',
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(Decimal(response.data['totals']['source_total_amount']), Decimal('968650'))
        self.assertEqual(Decimal(response.data['totals']['total_amount']), Decimal('950000'))

    def test_totals_stay_empty_when_kp_has_none(self):
        empty_order = Order.objects.create(
            manager=self.manager, salon=self.salon, client_name='Без итогов',
            status=OrderStatus.ACTIVE,
        )
        OrderItem.objects.create(order=empty_order, opening_number=1, model_name='X')
        self.client.post(f'/api/v1/orders/{empty_order.pk}/pretty-offer/')
        offer = PrettyOffer.objects.get(order=empty_order)
        self.assertIsNone(offer.resolved_totals()['goods_amount'])
        self.assertIsNone(offer.resolved_totals()['total_amount'])

    # ---------- дополнительные картинки ----------

    def test_image_can_be_pulled_from_order_attachments(self):
        attachment = OrderAttachment.objects.create(
            order=self.order, file=upload('scheme.png'), name='Схема',
        )
        self.client.post(f'/api/v1/orders/{self.order.pk}/pretty-offer/')
        offer = PrettyOffer.objects.get(order=self.order)

        sources = self.client.get(
            f'/api/v1/orders/{self.order.pk}/pretty-offer/source-images/'
        )
        self.assertEqual(sources.status_code, 200)
        self.assertEqual(len(sources.data), 1)
        self.assertEqual(sources.data[0]['kind'], 'order_attachment')

        response = self.client.post(
            f'/api/v1/pretty-offers/{offer.pk}/add-image/',
            {'kind': 'order_attachment', 'source_id': attachment.pk}, format='json',
        )
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(offer.attachments.count(), 1)

        # Копия, а не ссылка: удаление исходника не ломает КП.
        copied = offer.attachments.first()
        attachment.delete()
        copied.refresh_from_db()
        self.assertTrue(copied.image.storage.exists(copied.image.name))

    def test_image_can_be_uploaded_to_a_single_opening(self):
        self.client.post(f'/api/v1/orders/{self.order.pk}/pretty-offer/')
        offer = PrettyOffer.objects.get(order=self.order)
        item = offer.items.get(order_item=self.item_ok)

        response = self.client.post(
            f'/api/v1/pretty-offers/{offer.pk}/add-image/',
            {'image': upload('draft.png'), 'offer_item': item.pk, 'caption': 'Чертёж'},
            format='multipart',
        )
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(item.attachments.count(), 1)
        # К КП в целом такая картинка не относится.
        self.assertEqual(offer.attachments.filter(offer_item__isnull=True).count(), 0)

    def test_picked_image_can_be_spread_to_every_opening(self):
        """
        Внутри заказа двери обычно одинаковые: менеджер подбирает картинку на
        одном проёме и ставит её всем, а потом правит те, где дверь другая.
        """
        self.client.post(f'/api/v1/orders/{self.order.pk}/pretty-offer/')
        offer = PrettyOffer.objects.get(order=self.order)
        source = offer.items.get(order_item=self.item_ok)
        # На одном из проёмов менеджер уже выбрал другую картинку — её тоже
        # перезаписываем: в этом и смысл «поставить всем».
        other = offer.items.get(order_item=self.item_unknown)
        other.front_image = self.img_oak
        other.save(update_fields=['front_image'])

        response = self.client.post(
            f'/api/v1/pretty-offers/{offer.pk}/apply-image/',
            {'offer_item': source.pk}, format='json',
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['changed'], 2)

        for item in offer.items.all():
            self.assertEqual(item.front_image_id, self.img_12.pk)
        # Уточнять больше нечего — картинки есть везде.
        self.assertEqual(response.data['offer']['needs_clarification_count'], 0)

        # И проём после этого правится как обычно.
        item = offer.items.get(order_item=self.item_ambiguous)
        patch = self.client.patch(
            f'/api/v1/pretty-offer-items/{item.pk}/',
            {'front_image': self.img_oak.pk}, format='json',
        )
        self.assertEqual(patch.status_code, 200, patch.data)
        item.refresh_from_db()
        self.assertEqual(item.front_image_id, self.img_oak.pk)
        # Остальные проёмы при этом не поехали.
        self.assertEqual(
            offer.items.get(order_item=self.item_ok).front_image_id, self.img_12.pk,
        )

    def test_spreading_an_image_needs_a_picture_to_spread(self):
        self.client.post(f'/api/v1/orders/{self.order.pk}/pretty-offer/')
        offer = PrettyOffer.objects.get(order=self.order)
        empty = offer.items.get(order_item=self.item_unknown)

        response = self.client.post(
            f'/api/v1/pretty-offers/{offer.pk}/apply-image/',
            {'offer_item': empty.pk}, format='json',
        )
        self.assertEqual(response.status_code, 400, response.data)

    def test_own_uploaded_image_spreads_too(self):
        """Своя картинка менеджера разносится так же, как каталожная."""
        self.client.post(f'/api/v1/orders/{self.order.pk}/pretty-offer/')
        offer = PrettyOffer.objects.get(order=self.order)
        source = offer.items.get(order_item=self.item_unknown)
        self.client.patch(
            f'/api/v1/pretty-offer-items/{source.pk}/',
            {'front_custom_image': upload('own.png', (10, 20, 30))},
            format='multipart',
        )
        source.refresh_from_db()

        response = self.client.post(
            f'/api/v1/pretty-offers/{offer.pk}/apply-image/',
            {'offer_item': source.pk}, format='json',
        )
        self.assertEqual(response.status_code, 200, response.data)
        for item in offer.items.all():
            self.assertEqual(item.front_custom_image.name, source.front_custom_image.name)
            self.assertTrue(item.front_image_url)

    def test_catalog_picture_replaces_the_uploaded_one(self):
        """
        Своя картинка на стороне полотна идёт первой (см. `_side_image_url`),
        поэтому выбор из каталога поверх неё раньше молча ничего не менял:
        каталожная сохранялась, а на экране и в КП оставалась своя.
        """
        self.client.post(f'/api/v1/orders/{self.order.pk}/pretty-offer/')
        item = PrettyOffer.objects.get(order=self.order).items.get(order_item=self.item_unknown)

        self.client.patch(
            f'/api/v1/pretty-offer-items/{item.pk}/',
            {'front_custom_image': upload('своя.png', (7, 7, 7))}, format='multipart',
        )
        item.refresh_from_db()
        own_url = item.front_image_url
        self.assertTrue(own_url)

        response = self.client.patch(
            f'/api/v1/pretty-offer-items/{item.pk}/',
            {'front_image': self.img_oak.pk}, format='json',
        )
        self.assertEqual(response.status_code, 200, response.data)

        item.refresh_from_db()
        self.assertEqual(item.front_image_id, self.img_oak.pk)
        self.assertFalse(item.front_custom_image)
        self.assertEqual(item.front_image_url, self.img_oak.image.url)
        self.assertNotEqual(item.front_image_url, own_url)
        self.assertEqual(response.data['front_image_url'], self.img_oak.image.url)

    def test_uploaded_picture_replaces_the_catalog_one(self):
        """Обратная замена — так же: на стороне полотна одна картинка."""
        self.client.post(f'/api/v1/orders/{self.order.pk}/pretty-offer/')
        item = PrettyOffer.objects.get(order=self.order).items.get(order_item=self.item_ok)
        self.assertEqual(item.front_image_id, self.img_12.pk)

        self.client.patch(
            f'/api/v1/pretty-offer-items/{item.pk}/',
            {'front_custom_image': upload('своя.png', (9, 9, 9))}, format='multipart',
        )

        item.refresh_from_db()
        self.assertIsNone(item.front_image_id)
        self.assertTrue(item.front_custom_image)
        self.assertIn('своя', item.front_custom_image.name)

    def test_back_side_pictures_swap_the_same_way(self):
        self.client.post(f'/api/v1/orders/{self.order.pk}/pretty-offer/')
        item = PrettyOffer.objects.get(order=self.order).items.get(order_item=self.item_ok)
        self.client.patch(
            f'/api/v1/pretty-offer-items/{item.pk}/',
            {'two_sided': True, 'back_custom_image': upload('оборот.png', (3, 3, 3))},
            format='multipart',
        )
        item.refresh_from_db()
        self.assertTrue(item.back_custom_image)

        self.client.patch(
            f'/api/v1/pretty-offer-items/{item.pk}/',
            {'back_image': self.img_oak.pk}, format='json',
        )
        item.refresh_from_db()
        self.assertEqual(item.back_image_id, self.img_oak.pk)
        self.assertFalse(item.back_custom_image)
        # Лицо при этом не тронуто.
        self.assertEqual(item.front_image_id, self.img_12.pk)

    # ---------- комплектация проёма ----------

    def test_addons_can_be_attached_to_an_opening(self):
        self.client.post(f'/api/v1/orders/{self.order.pk}/pretty-offer/')
        item = PrettyOffer.objects.get(order=self.order).items.get(order_item=self.item_ok)

        response = self.client.patch(
            f'/api/v1/pretty-offer-items/{item.pk}/',
            {
                'addons': [
                    {'addon': self.box.pk, 'quantity': '1'},
                    {'addon': self.platband.pk, 'quantity': '0.5'},
                ],
                'description': 'Скрытые петли',
            },
            format='json',
        )
        self.assertEqual(response.status_code, 200, response.data)

        rows = response.data['addons']
        self.assertEqual([row['addon'] for row in rows], [self.box.pk, self.platband.pk])
        # Количество — то, что проставил менеджер, а не общее по заказу.
        self.assertEqual([str(row['quantity']) for row in rows], ['1.00', '0.50'])
        self.assertEqual(str(rows[1]['order_quantity']), '2.50')
        # Данные позиции отдаём рядом: редактор не ходит за ними в заказ.
        self.assertEqual(
            [row['name'] for row in rows],
            ['Короб Epsilon Капучино', 'Наличник Epsilon Капучино'],
        )

        # Снять позицию так же просто, как добавить.
        response = self.client.patch(
            f'/api/v1/pretty-offer-items/{item.pk}/',
            {'addons': [{'addon': self.box.pk, 'quantity': '1'}]}, format='json',
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(list(item.addons.values_list('pk', flat=True)), [self.box.pk])

    def test_kit_amount_adds_checked_addons_with_quantity(self):
        """На слайде — стоимость комплекта: полотно + отмеченные позиции × количество проёма."""
        OrderAddon.objects.filter(pk=self.box.pk).update(price=Decimal('4500'))
        # У наличника нет цены за единицу, только сумма на 2,5 шт. — 1000 ₽ за штуку
        OrderAddon.objects.filter(pk=self.platband.pk).update(price=None, amount=Decimal('2500'))
        self.client.post(f'/api/v1/orders/{self.order.pk}/pretty-offer/')
        item = PrettyOffer.objects.get(order=self.order).items.get(order_item=self.item_ok)

        response = self.client.get(f'/api/v1/pretty-offer-items/{item.pk}/')
        self.assertEqual(response.data['kit_amount'], '31500.00')     # пока только полотно

        response = self.client.patch(
            f'/api/v1/pretty-offer-items/{item.pk}/',
            {'addons': [
                {'addon': self.box.pk, 'quantity': '1'},
                {'addon': self.platband.pk, 'quantity': '0.5'},
            ]},
            format='json',
        )
        self.assertEqual(response.status_code, 200, response.data)
        # 31 500 + 4 500 × 1 + 1 000 × 0,5
        self.assertEqual(response.data['kit_amount'], '36500.00')
        self.assertEqual(response.data['amount'], '31500.00')        # полотно отдельно не меняется

        # На слайд PDF идёт именно стоимость комплекта
        from orders.pdf_pretty_offer import build_context
        slide = next(
            row for row in build_context(PrettyOffer.objects.get(order=self.order))['slides']
            if row['order_item'].pk == self.item_ok.pk
        )
        self.assertEqual(slide['kit_amount'], Decimal('36500.00'))

    def test_kit_amount_without_prices_is_empty(self):
        OrderItem.objects.filter(pk=self.item_ok.pk).update(amount=None)
        self.client.post(f'/api/v1/orders/{self.order.pk}/pretty-offer/')
        item = PrettyOffer.objects.get(order=self.order).items.get(order_item=self.item_ok)
        self.assertIsNone(item.kit_amount())

    def test_addon_quantity_is_per_opening(self):
        """
        В КП количество общее на весь заказ: петель 12 на шесть проёмов. На
        слайде проёма должно стоять столько, сколько отвёл менеджер.
        """
        hinges = OrderAddon.objects.create(
            order=self.order, kind=AddonKind.HINGES, name='Петли скрытые ACADEMY 8000',
            quantity=Decimal('12.00'), position=2,
        )
        self.client.post(f'/api/v1/orders/{self.order.pk}/pretty-offer/')
        offer = PrettyOffer.objects.get(order=self.order)
        first = offer.items.get(order_item=self.item_ok)
        second = offer.items.get(order_item=self.item_ambiguous)

        for item, quantity in ((first, '2'), (second, '4')):
            response = self.client.patch(
                f'/api/v1/pretty-offer-items/{item.pk}/',
                {'addons': [{'addon': hinges.pk, 'quantity': quantity}]}, format='json',
            )
            self.assertEqual(response.status_code, 200, response.data)

        self.assertEqual(first.item_addons.get().quantity, Decimal('2'))
        self.assertEqual(second.item_addons.get().quantity, Decimal('4'))
        # Сама позиция заказа не тронута — она общая.
        hinges.refresh_from_db()
        self.assertEqual(hinges.quantity, Decimal('12'))

        response = self.client.get(f'/api/v1/orders/{self.order.pk}/pretty-offer/pdf/')
        import pdfplumber
        with pdfplumber.open(io.BytesIO(response.content)) as document:
            one = ' '.join((document.pages[2].extract_text() or '').split())
            two = ' '.join((document.pages[3].extract_text() or '').split())
        self.assertIn('Петли скрытые ACADEMY 8000, 2 шт.', one)
        self.assertIn('Петли скрытые ACADEMY 8000, 4 шт.', two)
        self.assertNotIn('12 шт.', one)

    def test_addon_quantity_must_be_positive(self):
        self.client.post(f'/api/v1/orders/{self.order.pk}/pretty-offer/')
        item = PrettyOffer.objects.get(order=self.order).items.get(order_item=self.item_ok)

        response = self.client.patch(
            f'/api/v1/pretty-offer-items/{item.pk}/',
            {'addons': [{'addon': self.box.pk, 'quantity': '0'}]}, format='json',
        )
        self.assertEqual(response.status_code, 400, response.data)
        self.assertEqual(item.addons.count(), 0)

    def test_same_addon_cannot_be_taken_twice(self):
        self.client.post(f'/api/v1/orders/{self.order.pk}/pretty-offer/')
        item = PrettyOffer.objects.get(order=self.order).items.get(order_item=self.item_ok)

        response = self.client.patch(
            f'/api/v1/pretty-offer-items/{item.pk}/',
            {'addons': [
                {'addon': self.box.pk, 'quantity': '1'},
                {'addon': self.box.pk, 'quantity': '2'},
            ]},
            format='json',
        )
        self.assertEqual(response.status_code, 400, response.data)
        self.assertEqual(item.addons.count(), 0)

    def test_addon_of_another_order_is_rejected(self):
        """Чужая позиция в комплектации — это утечка соседнего заказа в КП."""
        other_order = Order.objects.create(
            manager=self.manager, salon=self.salon, client_name='Сосед',
            status=OrderStatus.ACTIVE,
        )
        alien = OrderAddon.objects.create(
            order=other_order, kind=AddonKind.HANDLE, name='Ручка чужая',
        )

        self.client.post(f'/api/v1/orders/{self.order.pk}/pretty-offer/')
        item = PrettyOffer.objects.get(order=self.order).items.get(order_item=self.item_ok)

        response = self.client.patch(
            f'/api/v1/pretty-offer-items/{item.pk}/',
            {'addons': [{'addon': alien.pk, 'quantity': '1'}]}, format='json',
        )
        self.assertEqual(response.status_code, 400, response.data)
        self.assertEqual(item.addons.count(), 0)

    def test_rebuild_keeps_chosen_addons(self):
        self.client.post(f'/api/v1/orders/{self.order.pk}/pretty-offer/')
        item = PrettyOffer.objects.get(order=self.order).items.get(order_item=self.item_ok)
        self.client.patch(
            f'/api/v1/pretty-offer-items/{item.pk}/',
            {'addons': [{'addon': self.box.pk, 'quantity': '3'}]}, format='json',
        )

        self.client.post(f'/api/v1/orders/{self.order.pk}/pretty-offer/')
        # Количество переживает пересборку вместе с выбором.
        self.assertEqual(item.item_addons.get().quantity, Decimal('3'))
        self.assertEqual(list(item.addons.values_list('pk', flat=True)), [self.box.pk])

    def test_pdf_lists_chosen_addons_under_the_description(self):
        self.client.post(f'/api/v1/orders/{self.order.pk}/pretty-offer/')
        item = PrettyOffer.objects.get(order=self.order).items.get(order_item=self.item_ok)
        self.client.patch(
            f'/api/v1/pretty-offer-items/{item.pk}/',
            {
                'addons': [
                    {'addon': self.box.pk, 'quantity': '1'},
                    {'addon': self.platband.pk, 'quantity': '2.5'},
                ],
                'description': 'Скрытые петли',
            },
            format='json',
        )

        response = self.client.get(f'/api/v1/orders/{self.order.pk}/pretty-offer/pdf/')
        self.assertEqual(response.status_code, 200)

        import pdfplumber
        with pdfplumber.open(io.BytesIO(response.content)) as document:
            text = ' '.join((document.pages[2].extract_text() or '').split())

        self.assertIn('Комплектация и описание:', text)
        self.assertIn('Скрытые петли', text)
        # Размер идёт следом за наименованием, количество — последним.
        self.assertIn('Короб Epsilon Капучино, 2100*70, 1 шт.', text)
        # Дробное количество — по-русски, без хвостовых нулей.
        self.assertIn('Наличник Epsilon Капучино, 2,5 шт.', text)

        # На соседнем проёме ничего не набрано и не выбрано — блока нет вовсе:
        # типовых текстов в КП больше не печатаем.
        with pdfplumber.open(io.BytesIO(response.content)) as document:
            other = ' '.join((document.pages[3].extract_text() or '').split())
        self.assertNotIn('Короб Epsilon Капучино', other)
        self.assertNotIn('Комплектация и описание:', other)

    def test_hand_written_description_keeps_its_own_lines(self):
        """
        Описание менеджер набирает в столбик, по пункту в строке. В КП пункты
        так и должны идти — списком, одним набором с позициями из заказа, а не
        слипшейся строкой другим кеглем.
        """
        self.client.post(f'/api/v1/orders/{self.order.pk}/pretty-offer/')
        item = PrettyOffer.objects.get(order=self.order).items.get(order_item=self.item_ok)
        self.client.patch(
            f'/api/v1/pretty-offer-items/{item.pk}/',
            {
                'description': 'Скрытые петли 2 шт\n\nМагнитный замок 1 шт\nАлюминиевый короб',
                'addons': [{'addon': self.box.pk, 'quantity': '1'}],
            },
            format='json',
        )

        from orders.pdf_pretty_offer import build_context
        offer = PrettyOffer.objects.get(order=self.order)
        slide = next(
            row for row in build_context(offer)['slides']
            if row['order_item'].pk == self.item_ok.pk
        )
        # Пустая строка выброшена, остальные — отдельными пунктами.
        self.assertEqual(slide['description_lines'], [
            'Скрытые петли 2 шт', 'Магнитный замок 1 шт', 'Алюминиевый короб',
        ])

        response = self.client.get(f'/api/v1/orders/{self.order.pk}/pretty-offer/pdf/')
        import pdfplumber
        with pdfplumber.open(io.BytesIO(response.content)) as document:
            page = document.pages[2]
            text = ' '.join((page.extract_text() or '').split())
            # Пункты набраны одним кеглем: и написанные руками, и из заказа.
            sizes = {
                round(char['size'], 1) for char in page.chars
                if char['x0'] < 215 and 'Магнитный' in text
                and char['top'] > 150 and char['top'] < 300
            }
        self.assertIn('Магнитный замок 1 шт', text)
        self.assertIn('Короб Epsilon Капучино', text)
        # Одна и та же строка в PDF разбита по пунктам — значит переносы живы.
        self.assertLessEqual(len(sizes), 2, f'разнобой кеглей в блоке: {sizes}')

    def test_font_shrinks_until_the_opening_fits_one_slide(self):
        """
        Проём — всегда один слайд, переносить остаток некуда. Длинное название
        плюс комплектация из десятка позиций должны уместиться за счёт кегля.
        """
        long_item = OrderItem.objects.create(
            order=self.order, opening_number=4, room_name='Гостиная',
            model_name=(
                'Piana 1 PGT верт. 65 мм. ИНВЕРСО Без верхней ступеньки (полотно в потолок, '
                'для короба 2 стойки)! Врезка под скрытые 4 петли ACADEMY 8000, замок, ручка, '
                'фиксатор. Орех натуральный СМЕШАННОЕ НАПРАВЛЕНИЕ ШПОНА Д3'
            ),
            door_height=2786, door_width=1100, position=3,
        )
        many = [
            OrderAddon.objects.create(
                order=self.order, kind=AddonKind.EXTRA,
                name=f'Сопутствующая позиция номер {number} с размером', size='2100*70',
                quantity=Decimal('2.00'), position=10 + number,
            ).pk
            for number in range(1, 11)
        ]

        self.client.post(f'/api/v1/orders/{self.order.pk}/pretty-offer/')
        item = PrettyOffer.objects.get(order=self.order).items.get(order_item=long_item)
        self.client.patch(
            f'/api/v1/pretty-offer-items/{item.pk}/',
            {
                'addons': [{'addon': pk, 'quantity': '2'} for pk in many],
                'description': 'Полотно в потолок, короб на две стойки',
            },
            format='json',
        )

        from orders.pdf_pretty_offer import build_context
        offer = PrettyOffer.objects.get(order=self.order)
        slide = next(
            row for row in build_context(offer)['slides']
            if row['order_item'].pk == long_item.pk
        )
        # Кегль ужат, и на нём содержимое колонки уже помещается целиком.
        self.assertLess(slide['font_scale'], 100)
        from orders.pdf_pretty_offer import _left_column_fits
        self.assertTrue(_left_column_fits(slide, slide['font_scale']))

        # Проёму без комплектации ужимать нечего — он идёт обычным кеглем.
        plain = next(
            row for row in build_context(offer)['slides']
            if row['order_item'].pk == self.item_ok.pk
        )
        self.assertEqual(plain['font_scale'], 100)

        # И всё это по-прежнему один слайд на проём.
        response = self.client.get(f'/api/v1/orders/{self.order.pk}/pretty-offer/pdf/')
        import pdfplumber
        with pdfplumber.open(io.BytesIO(response.content)) as document:
            self.assertEqual(len(document.pages), 8)
            text = ' '.join((document.pages[5].extract_text() or '').split())
        # Последние позиции списка не обрезались.
        self.assertIn('Сопутствующая позиция номер 10', text)
        self.assertIn('СМЕШАННОЕ НАПРАВЛЕНИЕ ШПОНА Д3', text)

    # ---------- PDF ----------

    def test_pdf_has_a_slide_per_opening(self):
        self.client.post(f'/api/v1/orders/{self.order.pk}/pretty-offer/')
        response = self.client.get(f'/api/v1/orders/{self.order.pk}/pretty-offer/pdf/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/pdf')

        pdf = b''.join(response.streaming_content) if response.streaming else response.content
        self.assertTrue(pdf.startswith(b'%PDF'))

        import pdfplumber
        with pdfplumber.open(io.BytesIO(pdf)) as document:
            # Обложка, контакты, три проёма, итоги и один слайд «О компании».
            self.assertEqual(len(document.pages), 7)
            pages = [' '.join((page.extract_text() or '').split()) for page in document.pages]
            for page, title in zip(pages, (
                'КОММЕРЧЕСКОЕ ПРЕДЛОЖЕНИЕ', 'ВАШ КОНСУЛЬТАНТ', 'Проём № 1',
                'Проём № 2', 'Проём № 3', 'Итого со скидкой', 'О КОМПАНИИ',
            )):
                self.assertIn(title, page)
            self.assertIn('лет на рынке', pages[1])
            self.assertIn('сервис под ключ', pages[1])
            self.assertEqual(sum('лет на рынке' in page for page in pages), 1)
            text = '\n'.join(pages)
        # Извлечённый из PDF текст переносится по строкам колонок — сравниваем
        # по строке без переносов, иначе тест ловит вёрстку, а не содержимое.
        flat = ' '.join(text.split())

        self.assertIn('КОММЕРЧЕСКОЕ ПРЕДЛОЖЕНИЕ', text)
        self.assertNotIn('Земфира', text)
        self.assertIn('Проём № 1 — Спальня', text)
        # Полное название модели из КП, как требует п.8 ТЗ.
        self.assertIn('Полотно Epsilon 12 Капуччино', flat)
        self.assertIn('2000*800 Д1', flat)
        # Типовые тексты пресета в КП не попадают: блок собирается руками.
        self.assertNotIn('Короб компланарный', text)
        self.assertNotIn('Искусственное покрытие EVO', text)
        # Итоги.
        self.assertIn('Итого со скидкой', text)
        # Постоянные слайды шаблона: о компании и контакты.
        self.assertIn('О КОМПАНИИ', text)
        self.assertIn('Компания основана в 1991 году', flat)
        self.assertIn('ВАШ КОНСУЛЬТАНТ', flat)

    def test_cover_omits_client_and_kp_number(self):
        """На обложке остаются логотип, название и текущий год."""
        self.order.address = 'доставки КП Европа'
        self.order.save(update_fields=['address'])
        self.client.post(f'/api/v1/orders/{self.order.pk}/pretty-offer/')
        response = self.client.get(f'/api/v1/orders/{self.order.pk}/pretty-offer/pdf/')

        import pdfplumber
        with pdfplumber.open(io.BytesIO(response.content)) as document:
            cover = ' '.join((document.pages[0].extract_text() or '').split())

        self.assertIn('КОММЕРЧЕСКОЕ ПРЕДЛОЖЕНИЕ', cover)
        self.assertNotIn('Земфира', cover)
        self.assertNotIn('КП № 40-284021-5', cover)
        self.assertNotIn('COMMERCIAL OFFER FOR', cover)
        self.assertNotIn('доставки КП Европа', cover)

    def test_cover_year_is_the_current_one(self):
        """КП печатают сегодня, даже если заказ завели в позапрошлом году."""
        from django.utils import timezone

        self.order.kp_date = datetime.date(2024, 11, 28)
        self.order.save(update_fields=['kp_date'])
        self.client.post(f'/api/v1/orders/{self.order.pk}/pretty-offer/')
        response = self.client.get(f'/api/v1/orders/{self.order.pk}/pretty-offer/pdf/')

        import pdfplumber
        with pdfplumber.open(io.BytesIO(response.content)) as document:
            cover = ' '.join((document.pages[0].extract_text() or '').split())

        this_year = timezone.localdate().year
        self.assertIn(str(this_year), cover)
        # Дата и номер КП больше не выводятся на обложке.
        self.assertNotIn('от 28.11.2024', cover)

    def test_pdf_contact_buttons_are_real_links(self):
        self.manager.phone_number = '+7 (928) 751-12-34'
        self.manager.offer_max_url = 'https://max.ru/u/test-consultant'
        self.manager.offer_photo = upload('consultant.png')
        self.manager.save()
        self.salon.offer_instagram_url = 'https://www.instagram.com/academy_test/'
        self.salon.offer_instagram_qr = upload('instagram-qr.png')
        self.salon.offer_map_url = 'https://yandex.ru/maps/?ll=49.1%2C55.8&z=17'
        self.salon.save()
        self.client.post(f'/api/v1/orders/{self.order.pk}/pretty-offer/')
        response = self.client.get(f'/api/v1/orders/{self.order.pk}/pretty-offer/pdf/')
        import pdfplumber
        with pdfplumber.open(io.BytesIO(response.content)) as document:
            contacts = document.pages[1]
            links = {link['uri'] for link in contacts.hyperlinks}
            self.assertEqual(links, {
                'tel:+79287511234', 'https://max.ru/u/test-consultant',
                'https://www.instagram.com/academy_test/',
                self.salon.offer_map_url,
            })
            self.assertGreaterEqual(len(contacts.images), 3)
            self.assertIn('Проём № 1', document.pages[2].extract_text())
            totals = document.pages[5]
            self.assertNotIn('Стоимость', (totals.extract_text() or '').splitlines())
            green = [c for c in totals.chars if c['text'].isdigit()
                     and c.get('non_stroking_color') == (0.180392, 0.490196, 0.196078)]
            self.assertTrue(green)

    def test_missing_contacts_do_not_create_empty_links(self):
        from orders.pdf_pretty_offer import build_context
        from orders.pretty_offer import build_or_refresh
        context = build_context(build_or_refresh(self.order))
        self.assertEqual(context['max_url'], '')
        self.assertEqual(context['instagram_url'], '')
        self.assertEqual(context['contact_phone_uri'], '')
        self.assertEqual(context['salon_map_url'], '')
        self.salon.phone = '+7 800 555-35-35'
        self.salon.save()
        self.assertEqual(build_context(build_or_refresh(self.order))['contact_phone_uri'], 'tel:+78005553535')

    def test_map_button_searches_for_salon_address_without_a_direct_link(self):
        from urllib.parse import parse_qs, urlsplit

        self.salon.address = 'ул. Баумана, 7/2'
        self.salon.save(update_fields=['address'])
        self.client.post(f'/api/v1/orders/{self.order.pk}/pretty-offer/')
        response = self.client.get(f'/api/v1/orders/{self.order.pk}/pretty-offer/pdf/')
        self.assertEqual(response.status_code, 200)

        import pdfplumber
        with pdfplumber.open(io.BytesIO(response.content)) as document:
            links = [link['uri'] for link in document.pages[1].hyperlinks]
        self.assertEqual(len(links), 1)
        destination = urlsplit(links[0])
        self.assertEqual((destination.scheme, destination.netloc, destination.path),
                         ('https', 'yandex.ru', '/maps/'))
        self.assertEqual(parse_qs(destination.query), {'text': ['Казань, ул. Баумана, 7/2']})

    def test_opening_slide_has_no_preset_header(self):
        """
        Шапку-подпись пресета со слайда убрали, и логотип вчетверо меньше —
        место отдано колонкам.
        """
        self.client.post(f'/api/v1/orders/{self.order.pk}/pretty-offer/')
        response = self.client.get(f'/api/v1/orders/{self.order.pk}/pretty-offer/pdf/')

        import pdfplumber
        with pdfplumber.open(io.BytesIO(response.content)) as document:
            opening = ' '.join((document.pages[2].extract_text() or '').split())

        self.assertIn('Проём № 1', opening)
        self.assertNotIn('современное решение для мебели и интерьеров', opening)

    def test_pdf_marks_openings_without_a_picture(self):
        self.client.post(f'/api/v1/orders/{self.order.pk}/pretty-offer/')
        response = self.client.get(f'/api/v1/orders/{self.order.pk}/pretty-offer/pdf/')
        pdf = response.content

        import pdfplumber
        with pdfplumber.open(io.BytesIO(pdf)) as document:
            text = '\n'.join((page.extract_text() or '') for page in document.pages)
        self.assertIn('уточните модель и цвет', text)

    def test_long_model_name_does_not_break_other_columns(self):
        """
        Название модели приходит из КП свободным текстом и бывает на десяток
        строк. Раньше переполнение левой колонки роняло соседние: WeasyPrint
        не рисовал ни размеры, ни картинки дверей.
        """
        # Строка из реального КП, растянутая до предела поля (500 символов):
        # на боевом сервере шрифты шире, чем на машине разработчика, и там
        # переполнение начиналось раньше — тест не должен зависеть от шрифта.
        self.item_ok.model_name = (
            'SKY. Лицо -Грунт , Оборот-Зеркало серебро(обычное) . 65мм. '
            'Алюминиевая кромка с 4 сторон (анодированный алюминий)! Без верхней '
            'ступеньки (полотно в потолок, для короба 2 стойки)! Врезка под 4 '
            'скрытые ACADEMY 8000 петли и замок,ручка, фиксатор. Двухсторонняя Д5. '
            'Дополнительно: притвор модифицированный, кромка в цвет полотна с '
            'четырёх сторон, фабричная врезка под фурнитуру, ответная планка '
            'магнитная, доводчик скрытый, уплотнитель по периметру короба.'
        )[:500]
        self.item_ok.save(update_fields=['model_name'])

        self.client.post(f'/api/v1/orders/{self.order.pk}/pretty-offer/')
        offer = PrettyOffer.objects.get(order=self.order)
        item = offer.items.get(order_item=self.item_ok)
        self.client.patch(
            f'/api/v1/pretty-offer-items/{item.pk}/',
            {'two_sided': True, 'front_image': self.img_1.pk, 'back_image': self.img_oak.pk},
            format='json',
        )

        response = self.client.get(f'/api/v1/orders/{self.order.pk}/pretty-offer/pdf/')
        self.assertEqual(response.status_code, 200)

        import pdfplumber
        with pdfplumber.open(io.BytesIO(response.content)) as document:
            slide = document.pages[2]
            text = ' '.join((slide.extract_text() or '').split())
            # Логотип + обе двери: средняя и правая колонки на месте.
            self.assertEqual(len(slide.images), 3)

        self.assertIn('Размер полотна', text)
        self.assertIn('2000 × 800', text)
        self.assertIn('Двухсторонняя Д5', text)

    def test_pdf_requires_offer_to_exist(self):
        response = self.client.get(f'/api/v1/orders/{self.order.pk}/pretty-offer/pdf/')
        self.assertEqual(response.status_code, 404)

    # ---------- доступ ----------

    def test_offer_of_another_salon_is_not_visible(self):
        self.client.post(f'/api/v1/orders/{self.order.pk}/pretty-offer/')
        offer = PrettyOffer.objects.get(order=self.order)

        other_salon = Salon.objects.create(name='Чужой салон', city=self.city)
        stranger = User.objects.create_user(
            username='other', password='x', role='manager',
            city=self.city, salon=other_salon,
        )
        stranger_client = APIClient()
        stranger_client.force_authenticate(stranger)

        response = stranger_client.patch(
            f'/api/v1/pretty-offers/{offer.pk}/', {'comment': 'взлом'}, format='json',
        )
        self.assertEqual(response.status_code, 404)


class RelativeMediaUrlsTest(TestCase):
    """
    Ссылки на файлы должны быть относительными.

    TLS терминирует балансировщик хостинга, до Django запрос доходит по http,
    и абсолютные ссылки получались с http:// на https-странице. Браузер
    блокировал их как смешанное содержимое: скачивание офлайн-копии не
    сохраняло ни одного файла.
    """

    def setUp(self):
        city = City.objects.create(name='Казань')
        salon = Salon.objects.create(name='Салон', city=city)
        self.manager = User.objects.create_user(
            username='mgr2', password='x', role='manager', city=city, salon=salon,
        )
        self.order = Order.objects.create(
            manager=self.manager, salon=salon, client_name='Тест', status=OrderStatus.ACTIVE,
        )
        self.client = APIClient()
        self.client.force_authenticate(self.manager)

    def test_attachment_url_is_relative(self):
        OrderAttachment.objects.create(
            order=self.order, file=upload('plan.png'), name='План',
        )
        response = self.client.get(f'/api/v1/orders/{self.order.pk}/')
        url = response.data['attachments'][0]['file_url']
        self.assertTrue(url.startswith('/'), url)
        self.assertNotIn('http', url)

    def test_catalog_image_url_is_relative(self):
        series = DoorSeries.objects.create(name='Модерн')
        model = DoorModel.objects.create(series=series, name='Epsilon')
        color = DoorColor.objects.create(name='Капучино')
        DoorImage.objects.create(
            door_model=model, color=color, variant='1', image=upload('door.png'),
        )
        response = self.client.get('/api/v1/door-images/')
        url = response.data[0]['image_url']
        self.assertTrue(url.startswith('/'), url)


class OfferTextPresetTest(TestCase):
    def test_seeded_presets_exist(self):
        # Тексты слайдов заведены миграцией по образцу шаблона.
        self.assertTrue(OfferTextPreset.objects.filter(name='EVO', is_default=True).exists())
        preset = OfferTextPreset.objects.get(name='EVO')
        self.assertIn('Полотно глухое высота 2000/2100 мм', preset.included_lines())
        self.assertIn('Толщина полотна 40 мм', preset.feature_lines())


@override_settings(MEDIA_ROOT=MEDIA_ROOT)
class PrettyOfferContactsCityTest(TestCase):
    """
    Город на контактах КП — город салона, а не жёстко вписанная Казань.

    Менеджер из Нижнего Новгорода отдавал клиенту КП, где компания
    представлялась казанской.
    """

    def make_order(self, city_name, salon_name='Салон'):
        city = City.objects.create(name=city_name)
        salon = Salon.objects.create(
            name=salon_name, city=city, address='Бекетова, 13', phone='+7 (986) 762-97-12',
        )
        manager = User.objects.create_user(
            username=f'mgr-{city_name}', password='x', role='manager',
            city=city, salon=salon, first_name='Мария', last_name='Демина',
        )
        order = Order.objects.create(
            manager=manager, salon=salon, client_name='Клиент',
            status=OrderStatus.ACTIVE,
        )
        OrderItem.objects.create(
            order=order, opening_number=1, model_name='Epsilon', quantity=1,
        )
        return order

    def context_for(self, city_name):
        from orders.pdf_pretty_offer import build_context
        from orders.pretty_offer import build_or_refresh

        order = self.make_order(city_name)
        return build_context(build_or_refresh(order))

    def test_city_comes_from_salon(self):
        self.assertEqual(self.context_for('Нижний Новгород')['salon_city'], 'Нижний Новгород')
        self.assertEqual(self.context_for('Казань')['salon_city'], 'Казань')

    def test_contacts_slide_shows_salon_city(self):
        from django.template.loader import render_to_string

        html = render_to_string('orders/pretty_offer.html', self.context_for('Нижний Новгород'))
        self.assertIn('г. Нижний Новгород', html)
        self.assertNotIn('г. Казань', html)
