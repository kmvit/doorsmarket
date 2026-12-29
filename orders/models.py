import uuid
import secrets
import string
from decimal import Decimal

from django.core.validators import MaxValueValidator
from django.db import models
from django.conf import settings

# base62 алфавит для коротких кодов ссылок (без похожих символов не заморачиваемся —
# код генерится и проверяется на уникальность).
_SHORT_ALPHABET = string.ascii_letters + string.digits


def generate_short_code(length: int = 7) -> str:
    return ''.join(secrets.choice(_SHORT_ALPHABET) for _ in range(length))


class Designer(models.Model):
    """
    Дизайнер, который привёл клиента. Карточку заводит менеджер при создании
    заказа; дальше её выбирают из списка — поиском по имени или телефону.
    Список дизайнеров у каждого города свой: дизайнер, работающий в двух
    городах, заводится карточкой в каждом.
    """
    full_name = models.CharField(max_length=255, verbose_name='Фамилия и имя')
    # Хранится в виде +7XXXXXXXXXX — так одного дизайнера не заведут дважды
    # из-за разной записи номера. Уникален в пределах города (см. Meta).
    phone = models.CharField(max_length=20, verbose_name='Телефон')
    city = models.ForeignKey(
        'users.City', on_delete=models.PROTECT, null=True, blank=True,
        related_name='designers', verbose_name='Город',
    )
    studio = models.CharField(max_length=255, blank=True, verbose_name='Студия')
    bonus_percent = models.PositiveSmallIntegerField(
        null=True, blank=True, validators=[MaxValueValidator(99)],
        verbose_name='Бонус, %',
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='Создан')
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='created_designers', verbose_name='Кто завёл',
    )

    class Meta:
        verbose_name = 'Дизайнер'
        verbose_name_plural = 'Дизайнеры'
        ordering = ['full_name']
        constraints = [
            models.UniqueConstraint(fields=['city', 'phone'], name='designer_phone_unique_in_city'),
        ]

    def __str__(self):
        return f'{self.full_name} ({self.phone})'


class OrderProbability(models.TextChoices):
    HIGH = 'high', 'Высокая'
    MEDIUM = 'medium', 'Средняя'
    LOW = 'low', 'Низкая'


class Salon(models.Model):
    name = models.CharField(max_length=255, verbose_name='Название')
    city = models.ForeignKey(
        'users.City',
        on_delete=models.PROTECT,
        related_name='salons',
        verbose_name='Город',
    )
    address = models.CharField(max_length=500, blank=True, verbose_name='Адрес')
    phone = models.CharField(max_length=50, blank=True, verbose_name='Телефон')
    payment_email = models.EmailField(
        blank=True, verbose_name='Email салона для актов на оплату',
        help_text='На этот адрес приходит копия акта монтажа, отправленного на оплату.',
    )
    offer_instagram_url = models.URLField(
        max_length=500, blank=True, verbose_name='Ссылка Instagram для красивого КП',
    )
    offer_map_url = models.URLField(
        max_length=500, blank=True, verbose_name='Ссылка на Яндекс Карты для красивого КП',
        help_text='Вставьте ссылку на карточку салона или точку на карте. Если поле пустое, откроется поиск по адресу салона.',
    )
    offer_instagram_qr = models.ImageField(
        upload_to='salons/offer_qr/', blank=True, verbose_name='QR-код Instagram для красивого КП',
        help_text='Загрузите QR-код, соответствующий ссылке Instagram салона.',
    )
    is_active = models.BooleanField(default=True, verbose_name='Активен')

    class Meta:
        verbose_name = 'Салон'
        verbose_name_plural = 'Салоны'
        ordering = ['city', 'name']

    def __str__(self):
        return f'{self.name} ({self.city})'


class OrderStatus(models.TextChoices):
    DRAFT = 'draft', 'Черновик'
    ACTIVE = 'active', 'Создан'
    MEASUREMENT_REQUESTED = 'measurement_requested', 'Заявка на замер'
    MEASUREMENT_SCHEDULED = 'measurement_scheduled', 'Замер запланирован'
    MEASUREMENT_DONE = 'measurement_done', 'Замер выполнен'
    MEASUREMENT_PROCESSED = 'measurement_processed', 'Замер обработан'
    PAID = 'paid', 'Оплачен'
    IN_PRODUCTION = 'in_production', 'В производстве'
    ON_WAREHOUSE = 'on_warehouse', 'На складе'
    SHIPPED = 'shipped', 'Отгружен'
    COMPLETED = 'completed', 'Выполнен'
    INSTALLATION_SCHEDULED = 'installation_scheduled', 'Монтаж запланирован'
    INSTALLATION_PARTIALLY_COMPLETED = 'installation_partially_completed', 'Монтаж завершён частично'
    INSTALLATION_AWAITING_SIGNATURE = 'installation_awaiting_signature', 'Монтаж ожидает подписи клиента'
    INSTALLATION_COMPLETED = 'installation_completed', 'Монтаж завершён'
    CANCELLED = 'cancelled', 'Не актуален'
    # Просрочки (выставляются кронами, отображаются красным)
    MEASUREMENT_NOT_PLANNED = 'measurement_not_planned', 'Замер не запланирован'
    MEASUREMENT_NOT_DONE = 'measurement_not_done', 'Замер не выполнен'
    MEASUREMENT_NOT_PROCESSED = 'measurement_not_processed', 'Замер не обработан'


# Статусы-просрочки — для красной разметки в списках
OVERDUE_STATUSES = frozenset({
    OrderStatus.MEASUREMENT_NOT_PLANNED,
    OrderStatus.MEASUREMENT_NOT_DONE,
    OrderStatus.MEASUREMENT_NOT_PROCESSED,
})

INSTALLATION_ORDER_STATUSES = frozenset({
    OrderStatus.INSTALLATION_SCHEDULED,
    OrderStatus.INSTALLATION_PARTIALLY_COMPLETED,
    OrderStatus.INSTALLATION_AWAITING_SIGNATURE,
    OrderStatus.INSTALLATION_COMPLETED,
})


# Статусы, с которых дизайнеру положена выплата: заказ ушёл в производство и дальше
DESIGNER_PAYOUT_STATUSES = frozenset({
    OrderStatus.IN_PRODUCTION,
    OrderStatus.ON_WAREHOUSE,
    OrderStatus.SHIPPED,
    OrderStatus.COMPLETED,
})


class ActivityKind(models.TextChoices):
    """Виды активности по заказу — отображаются в Наработках"""
    CREATED = 'created', 'Заказ создан'
    UPDATED = 'updated', 'Заказ обновлён'
    ITEMS_CHANGED = 'items_changed', 'Изменены позиции'
    STATUS_CHANGED = 'status_changed', 'Изменён статус'
    FILE_ATTACHED = 'file_attached', 'Загружен файл'
    COMMENT_ADDED = 'comment_added', 'Добавлен комментарий'
    MEASUREMENT_REQUESTED = 'measurement_requested', 'Заявка на замер'
    MEASUREMENT_SCHEDULED = 'measurement_scheduled', 'Замер запланирован'
    MEASUREMENT_DONE = 'measurement_done', 'Замер выполнен'
    MEASUREMENT_PROCESSED = 'measurement_processed', 'Замер обработан'
    SMS_SENT = 'sms_sent', 'Отправлено SMS клиенту'
    DESIGNER_PAID = 'designer_paid', 'Выплата дизайнеру'
    INSTALLATION_CREATED = 'installation_created', 'Оформлен монтаж'
    INSTALLATION_NOT_NEEDED = 'installation_not_needed', 'Монтаж не нужен'


class Order(models.Model):
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='Создан')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='Обновлён')
    manager = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='orders',
        verbose_name='Менеджер',
    )
    salon = models.ForeignKey(
        Salon,
        on_delete=models.PROTECT,
        related_name='orders',
        verbose_name='Салон',
    )
    kp_number = models.CharField(max_length=100, blank=True, verbose_name='Номер КП')
    kp_date = models.DateField(null=True, blank=True, verbose_name='Дата КП')
    client_name = models.CharField(max_length=255, verbose_name='Клиент')
    contact_phone = models.CharField(max_length=50, blank=True, verbose_name='Телефон контакта')
    address = models.CharField(max_length=500, blank=True, verbose_name='Адрес')
    lift_available = models.BooleanField(null=True, blank=True, verbose_name='Есть лифт')
    stairs_available = models.BooleanField(null=True, blank=True, verbose_name='Есть лестница')
    carry_to_entrance = models.BooleanField(null=True, blank=True, verbose_name='Нужен пронос до подъезда')
    floor_number = models.CharField(max_length=20, blank=True, verbose_name='Этаж')
    floor_readiness = models.TextField(blank=True, verbose_name='Готовность пола')
    comment = models.TextField(blank=True, verbose_name='Комментарий')
    status = models.CharField(
        max_length=40,
        choices=OrderStatus.choices,
        default=OrderStatus.DRAFT,
        verbose_name='Статус',
    )
    status_before_installation = models.CharField(
        max_length=40, blank=True, verbose_name='Статус до монтажа',
        help_text='Сохраняет этап заказа, пока поле «Статус» отражает состояние монтажа.',
    )
    # Итоговые суммы, как они посчитаны в самом КП. Хранятся отдельными
    # полями, а не одной суммой, потому что красивое КП показывает их
    # раздельно: товар с изделиями, услуги, итого до и после скидки.
    goods_amount = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True,
        verbose_name='Стоимость товара',
    )
    glass_amount = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True,
        verbose_name='Стоимость стекла',
    )
    products_amount = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True,
        verbose_name='Стоимость изделий',
    )
    services_amount = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True,
        verbose_name='Стоимость услуг',
    )
    total_amount = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True,
        verbose_name='Итого без скидки',
    )
    discount_amount = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True,
        verbose_name='Скидка',
    )
    total_with_discount = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True,
        verbose_name='Итого со скидкой',
    )
    refusal = models.JSONField(default=dict, blank=True, verbose_name='Причина отказа от заказа')
    manual_order_amount = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True,
        verbose_name='Сумма заказа при ручном создании',
    )
    commercial_offer = models.FileField(
        upload_to='orders/commercial_offers/',
        null=True,
        blank=True,
        verbose_name='Коммерческое предложение',
    )
    last_activity_at = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name='Дата последней активности',
    )
    last_activity_kind = models.CharField(
        max_length=40,
        choices=ActivityKind.choices,
        blank=True,
        default='',
        verbose_name='Вид активности',
    )
    # Дизайнер: при создании заказа обязателен ответ «да/нет». null — у заказов,
    # созданных до появления поля.
    has_designer = models.BooleanField(null=True, blank=True, verbose_name='Есть дизайнер')
    designer = models.ForeignKey(
        Designer, on_delete=models.PROTECT, null=True, blank=True,
        related_name='orders', verbose_name='Дизайнер',
    )
    # Месяц, в который клиент планирует оплатить; храним первым числом месяца
    payment_month = models.DateField(null=True, blank=True, verbose_name='Планируемый месяц оплаты')
    order_probability = models.CharField(
        max_length=10, choices=OrderProbability.choices, blank=True,
        verbose_name='Вероятность оформления',
    )
    # Выплата дизайнеру: менеджер отмечает её в папке «Выплаты дизайнерам»,
    # когда заказ ушёл в производство и дальше
    designer_paid_amount = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True,
        verbose_name='Выплачено дизайнеру',
    )
    designer_paid_at = models.DateTimeField(null=True, blank=True, verbose_name='Когда выплачено дизайнеру')
    # Замер для связки позиций КП с проёмами. Пусто — берётся последний замер заказа.
    link_measurement = models.ForeignKey(
        'Measurement',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
        verbose_name='Замер для связки с позициями',
    )
    designer_paid_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='designer_payouts', verbose_name='Кто отметил выплату',
    )
    # Фаза 5: даты производства
    production_start_date = models.DateField(
        null=True, blank=True, verbose_name='Дата запуска в производство',
    )
    production_deadline = models.DateField(
        null=True, blank=True, verbose_name='Дата готовности',
    )
    # «Монтаж не нужен»: заказ на складе / отгружен, но монтаж не оформляем —
    # он уходит из папки «Оформить монтаж». Менеджер может решение отменить.
    installation_not_needed_at = models.DateTimeField(
        null=True, blank=True, verbose_name='Монтаж не нужен (когда отмечено)',
    )
    installation_not_needed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='+', verbose_name='Кто отметил «Монтаж не нужен»',
    )

    class Meta:
        verbose_name = 'Заказ'
        verbose_name_plural = 'Заказы'
        ordering = ['-created_at']

    def __str__(self):
        return f'Заказ #{self.id} — {self.client_name}'

    def touch_activity(self, kind: str, save: bool = True):
        """Обновить дату/вид последней активности."""
        from django.utils import timezone
        self.last_activity_at = timezone.now()
        self.last_activity_kind = kind
        if save:
            self.save(update_fields=['last_activity_at', 'last_activity_kind', 'updated_at'])

    # ==================== Фаза 5: журнал + переходы статусов ====================

    def log_activity(self, kind, actor=None, description='', old_status='', new_status='', meta=None):
        """Записать событие в общий журнал OrderActivityLog (Лист 6)."""
        return OrderActivityLog.objects.create(
            order=self,
            kind=kind,
            actor=actor,
            description=description or '',
            old_status=old_status or '',
            new_status=new_status or '',
            meta=meta or {},
        )

    def _notify_status_change(self, old_status, new_status, actor=None):
        """Push менеджеру (и СМ) о смене статуса заказа. Актора не уведомляем."""
        import logging
        from users.push_utils import send_push_notification
        logger = logging.getLogger(__name__)
        recipients = set()
        if self.manager_id:
            recipients.add(self.manager)
        for user in recipients:
            if actor is not None and user.pk == actor.pk:
                continue
            try:
                send_push_notification(
                    user=user,
                    title=f'Заказ #{self.id}: {self.get_status_display()}',
                    body=f'Статус изменён на «{self.get_status_display()}»',
                    url=f'/orders/{self.id}',
                    data={'orderId': self.id},
                )
            except Exception as exc:  # noqa: BLE001
                logger.error('Ошибка push о смене статуса заказа #%s: %s', self.id, exc)

    def change_status(self, new_status, actor=None, description='', extra_update_fields=None, notify=True):
        """
        Базовый переход статуса: пишет в журнал и шлёт уведомления.
        Используется методами mark_* и кронами просрочек.
        """
        from django.utils import timezone
        old_status = self.status
        if old_status in INSTALLATION_ORDER_STATUSES and new_status != OrderStatus.CANCELLED:
            # Этап продажи/производства обновляется под монтажным статусом,
            # чтобы после снятия монтажа восстановить актуальное значение.
            old_base_status = self.status_before_installation or OrderStatus.ACTIVE
            self.status_before_installation = new_status
            fields = ['status_before_installation', 'last_activity_at', 'last_activity_kind', 'updated_at']
            if extra_update_fields:
                fields.extend(f for f in extra_update_fields if f not in fields)
            from django.utils import timezone
            self.last_activity_at = timezone.now()
            self.last_activity_kind = ActivityKind.STATUS_CHANGED
            self.save(update_fields=fields)
            self.log_activity(
                ActivityKind.STATUS_CHANGED, actor=actor, description=description,
                old_status=old_base_status, new_status=new_status,
            )
            if notify:
                self._notify_status_change(old_status, old_status, actor=actor)
            return old_status

        self.status = new_status
        if old_status == OrderStatus.CANCELLED and new_status != OrderStatus.CANCELLED:
            self.refusal = {}
            extra_update_fields = [*(extra_update_fields or []), 'refusal']
        if new_status == OrderStatus.CANCELLED:
            self.status_before_installation = ''
        self.last_activity_at = timezone.now()
        self.last_activity_kind = ActivityKind.STATUS_CHANGED
        fields = ['status', 'last_activity_at', 'last_activity_kind', 'updated_at']
        if new_status == OrderStatus.CANCELLED:
            fields.append('status_before_installation')
        if extra_update_fields:
            fields.extend(f for f in extra_update_fields if f not in fields)
        self.save(update_fields=fields)
        self.log_activity(
            ActivityKind.STATUS_CHANGED,
            actor=actor,
            description=description,
            old_status=old_status,
            new_status=new_status,
            meta={'refusal': self.refusal} if new_status == OrderStatus.CANCELLED else None,
        )
        if notify:
            self._notify_status_change(old_status, new_status, actor=actor)
        return old_status

    def set_installation_status(self, new_status, actor=None, description='', *, notify=True):
        """Синхронизирует поле статуса заказа с текущим состоянием монтажей."""
        from django.utils import timezone

        old_status = self.status
        if new_status == old_status:
            return
        fields = ['status', 'status_before_installation', 'last_activity_at', 'last_activity_kind', 'updated_at']
        if new_status:
            if old_status not in INSTALLATION_ORDER_STATUSES:
                self.status_before_installation = old_status
            self.status = new_status
        else:
            if old_status not in INSTALLATION_ORDER_STATUSES:
                return
            self.status = self.status_before_installation or OrderStatus.ACTIVE
            self.status_before_installation = ''

        self.last_activity_at = timezone.now()
        self.last_activity_kind = ActivityKind.STATUS_CHANGED
        self.save(update_fields=fields)
        self.log_activity(
            ActivityKind.STATUS_CHANGED, actor=actor,
            description=description or f'Статус заказа изменён на «{self.get_status_display()}»',
            old_status=old_status, new_status=self.status,
        )
        if notify:
            self._notify_status_change(old_status, self.status, actor=actor)

    def get_status_display_for_ui(self):
        """Показывает последнее назначение, в том числе повторный выезд."""
        if self.status in (OrderStatus.INSTALLATION_SCHEDULED, OrderStatus.INSTALLATION_PARTIALLY_COMPLETED):
            from django.utils import timezone
            from installations.models import InstallationStatus, InstallationVisit

            today = timezone.localdate()
            latest_for_installation = InstallationVisit.objects.filter(
                installation_id=models.OuterRef('installation_id'),
            ).order_by('-pk').values('pk')[:1]
            visit = InstallationVisit.objects.filter(
                installation__order_id=self.pk, installation__complaint__isnull=True, installation__status=InstallationStatus.PLANNED,
                pk=models.Subquery(latest_for_installation),
            ).order_by(
                models.Case(models.When(date_to__gte=today, then=0), default=1), '-pk',
            ).values_list('date_from', 'date_to').first()
            if visit:
                start, end = visit
                label = f'Монтаж запланирован на {start:%d.%m.%Y}'
                if self.status == OrderStatus.INSTALLATION_PARTIALLY_COMPLETED:
                    label = f'{self.get_status_display()} · {label}'
                if end < today:
                    from projects.models import ComplaintStatus

                    complaint = self.complaints.exclude(status__in=(
                        ComplaintStatus.COMPLETED, ComplaintStatus.CLOSED,
                        ComplaintStatus.RESOLVED, ComplaintStatus.REJECTED,
                    )).only('id', 'status').order_by('-pk').first()
                    if complaint:
                        return (f'Рекламация №{complaint.pk} · {complaint.get_status_display()}. '
                                f'Монтаж был назначен на {start:%d.%m.%Y}')
                return label
        return self.get_status_display()

    def mark_paid(self, actor=None):
        return self.change_status(OrderStatus.PAID, actor=actor, description='Заказ оплачен')

    def mark_in_production(self, deadline=None, start_date=None, actor=None):
        from django.utils import timezone
        extra = []
        if start_date is not None:
            self.production_start_date = start_date
            extra.append('production_start_date')
        elif self.production_start_date is None:
            self.production_start_date = timezone.localdate()
            extra.append('production_start_date')
        if deadline is not None:
            self.production_deadline = deadline
            extra.append('production_deadline')
        return self.change_status(
            OrderStatus.IN_PRODUCTION, actor=actor,
            description='Запущен в производство', extra_update_fields=extra,
        )

    def mark_on_warehouse(self, actor=None):
        return self.change_status(OrderStatus.ON_WAREHOUSE, actor=actor, description='Поступил на склад')

    def mark_shipped(self, actor=None):
        return self.change_status(OrderStatus.SHIPPED, actor=actor, description='Отгружен')

    def mark_completed(self, actor=None):
        return self.change_status(OrderStatus.COMPLETED, actor=actor, description='Заказ выполнен')

    def mark_cancelled(self, refusal, actor=None):
        if self.status == OrderStatus.CANCELLED and self.refusal == refusal:
            return self.status
        self.refusal = refusal
        return self.change_status(OrderStatus.CANCELLED, actor=actor, description='Заказ не актуален',
                                  extra_update_fields=['refusal'])

    def measurements(self):
        """Все замеры заказа по порядку (первичный, затем повторные)."""
        return Measurement.objects.filter(request__order=self).order_by('id')

    def measurement_for_linking(self):
        """Замер для связки позиций с проёмами: выбранный менеджером, иначе последний."""
        if self.link_measurement_id:
            m = self.measurements().filter(id=self.link_measurement_id).first()
            if m:
                return m
        return self.measurements().last()

    def mark_restored(self, actor=None):
        """Возврат из «Не актуален» или «Выполнен» в «Создан». Подтверждённую неактуальность
        замера тоже снимаем — иначе заказ так и не вернётся в рабочие списки."""
        mr = MeasurementRequest.objects.filter(order=self, is_irrelevant=True).first()
        if mr:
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
        return self.change_status(
            OrderStatus.ACTIVE, actor=actor, description=f'Заказ возвращён из «{self.get_status_display()}»',
        )


class DoorType(models.TextChoices):
    ENTRANCE = 'entrance', 'Входная'
    INTERIOR = 'interior', 'Межкомнатная'
    SLIDING = 'sliding', 'Сдвижная'
    DOUBLE = 'double', 'Двустворчатая'
    OPENING_FRAME = 'opening_frame', 'Обрамление проёма'
    ENTRANCE_SLOPES = 'entrance_slopes', 'Откосы на входную дверь'
    POCKET = 'pocket', 'Пенал'
    PARTITION = 'partition', 'Перегородка'
    OVERLAY = 'entrance_overlay', 'Накладка на входную дверь'
    OTHER = 'other', 'Другое'


class OpeningType(models.TextChoices):
    A = 'A', 'A — правое наружнее, лицо снаружи'
    B = 'B', 'B — правое внутреннее, лицо внутри'
    B_INVERSO = 'B_INVERSO', 'B Inverso — правое внутреннее, лицо снаружи'
    C = 'C', 'C — левое наружнее, лицо снаружи'
    D = 'D', 'D — левое внутреннее, лицо внутри'
    D_INVERSO = 'D_INVERSO', 'D Inverso — левое внутреннее, лицо снаружи'
    # Только для двустворчатых дверей
    A_C = 'A_C', 'A+C'
    B_D = 'B_D', 'B+D'
    B_D_INVERSO = 'B_D_INVERSO', 'B+D Inverso'
    # Только для сдвижных дверей
    RIGHT = 'right', 'Вправо'
    LEFT = 'left', 'Влево'


# Заказ закрыт: задачи («Следующее действие») по нему не ведутся и не напоминаются
CLOSED_ORDER_STATUSES = frozenset({
    OrderStatus.COMPLETED, OrderStatus.INSTALLATION_COMPLETED, OrderStatus.CANCELLED,
})


# Двустворчатой двери доступны только эти открывания, сдвижной — только вправо/влево,
# остальным дверям — только одиночные
DOUBLE_OPENING_TYPES = frozenset({OpeningType.A_C, OpeningType.B_D, OpeningType.B_D_INVERSO})
SLIDING_OPENING_TYPES = frozenset({OpeningType.RIGHT, OpeningType.LEFT})


class WorkingLeaf(models.TextChoices):
    """Рабочая створка двустворчатой двери."""
    A = 'A', 'A'
    B = 'B', 'B'
    C = 'C', 'C'
    D = 'D', 'D'


class OrderItem(models.Model):
    order = models.ForeignKey(
        Order, on_delete=models.CASCADE, related_name='items', verbose_name='Заказ'
    )
    opening_number = models.PositiveSmallIntegerField(verbose_name='Номер проёма')
    room_name = models.CharField(max_length=255, blank=True, verbose_name='Помещение')
    model_name = models.CharField(max_length=500, blank=True, verbose_name='Модель')
    quantity = models.PositiveSmallIntegerField(default=1, verbose_name='Количество')
    price = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True, verbose_name='Цена'
    )
    amount = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True, verbose_name='Сумма'
    )
    door_type = models.CharField(
        max_length=30, choices=DoorType.choices, blank=True, verbose_name='Тип двери'
    )
    opening_type = models.CharField(
        max_length=30, choices=OpeningType.choices, blank=True, verbose_name='Тип открывания'
    )
    door_height = models.PositiveIntegerField(
        null=True, blank=True, verbose_name='Высота полотна, мм'
    )
    door_width = models.PositiveIntegerField(
        null=True, blank=True, verbose_name='Ширина полотна, мм'
    )
    # Двустворчатая дверь: ширины полотен строкой-суммой («800 + 800»);
    # door_width при этом хранит их сумму.
    door_width_parts = models.CharField(
        max_length=50, blank=True, verbose_name='Ширина полотен (сумма)',
    )
    recommended_opening_height = models.PositiveIntegerField(
        null=True, blank=True, verbose_name='Рекомендуемая высота проёма, мм'
    )
    recommended_opening_width = models.PositiveIntegerField(
        null=True, blank=True, verbose_name='Рекомендуемая ширина проёма, мм'
    )
    notes = models.TextField(blank=True, verbose_name='Примечания')
    position = models.PositiveSmallIntegerField(default=0, verbose_name='Порядок')

    class Meta:
        verbose_name = 'Позиция заказа'
        verbose_name_plural = 'Позиции заказа'
        ordering = ['position', 'opening_number']

    def __str__(self):
        return f'Проём {self.opening_number} — {self.model_name}'


class AddonKind(models.TextChoices):
    BOX = 'box', 'Короб'
    PLATBAND = 'platband', 'Наличник'
    EXTENSION = 'extension', 'Добор'
    HINGES = 'hinges', 'Петли'
    HANDLE = 'handle', 'Ручки'
    MECHANISM = 'mechanism', 'Механизм'
    GLASS = 'glass', 'Стекло'
    EXTRA = 'extra', 'Доп. к заказу'
    SERVICE = 'service', 'Услуга'


class OrderAddon(models.Model):
    """
    Сопутствующие позиции (короб, наличник, добор, петли, ручки, механизм,
    стекло, доп. к заказу, услуги). Привязаны к заказу в целом — общим списком,
    как они идут в КП. По ТЗ менеджер может удалять / добавлять / копировать.
    """
    order = models.ForeignKey(
        Order, on_delete=models.CASCADE, related_name='addons', verbose_name='Заказ'
    )
    kind = models.CharField(max_length=30, choices=AddonKind.choices, verbose_name='Вид')
    name = models.CharField(max_length=500, verbose_name='Наименование')
    quantity = models.DecimalField(
        max_digits=10, decimal_places=2, default=1, verbose_name='Количество',
        help_text='Поддерживаются дробные значения (наличников может быть 1.5)',
    )
    size = models.CharField(max_length=100, blank=True, verbose_name='Размер')
    opening_type = models.CharField(
        max_length=30, choices=OpeningType.choices, blank=True,
        verbose_name='Открывание (для коробов)',
    )
    price = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True, verbose_name='Цена'
    )
    amount = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True, verbose_name='Сумма'
    )
    comment = models.TextField(blank=True, verbose_name='Комментарий')
    position = models.PositiveSmallIntegerField(default=0, verbose_name='Порядок')

    class Meta:
        verbose_name = 'Сопутствующая позиция'
        verbose_name_plural = 'Сопутствующие позиции'
        ordering = ['position', 'id']

    def __str__(self):
        return f'{self.get_kind_display()} — {self.name}'


class OrderAttachment(models.Model):
    order = models.ForeignKey(
        Order,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='attachments',
        verbose_name='Заказ',
    )
    order_item = models.ForeignKey(
        OrderItem,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='attachments',
        verbose_name='Позиция',
    )
    file = models.FileField(upload_to='orders/attachments/', verbose_name='Файл')
    name = models.CharField(max_length=255, blank=True, verbose_name='Имя файла')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Вложение заказа'
        verbose_name_plural = 'Вложения заказов'

    def __str__(self):
        return self.name or self.file.name


class MeasurementPayer(models.TextChoices):
    CLIENT = 'client', 'Клиент'
    SALON = 'salon', 'Салон'


class MeasurementRequest(models.Model):
    """Заявка на замер (одна на заказ)."""
    order = models.OneToOneField(
        Order,
        on_delete=models.CASCADE,
        related_name='measurement_request',
        verbose_name='Заказ',
    )
    contact_name = models.CharField(max_length=255, verbose_name='Контактное лицо ФИО')
    contact_position = models.CharField(max_length=255, blank=True, verbose_name='Должность')
    contact_phone = models.CharField(max_length=50, verbose_name='Телефон контактного лица')
    desired_date = models.DateField(null=True, blank=True, verbose_name='Желаемая дата замера')
    payer = models.CharField(
        max_length=20,
        choices=MeasurementPayer.choices,
        default=MeasurementPayer.CLIENT,
        verbose_name='Кто оплачивает замер',
    )
    # Первый (или единственный) файл плана открывания. Исторически заявка
    # позволяла приложить ровно один файл; остальные лежат в MeasurementRequestFile.
    opening_plan = models.FileField(
        upload_to='orders/opening_plans/',
        null=True,
        blank=True,
        verbose_name='План открывания',
    )
    comment = models.TextField(blank=True, verbose_name='Комментарий')
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='Создана')
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name='created_measurement_requests',
        verbose_name='Создал',
    )

    # «Неактуален»: клиент отказался от замера. Признак живёт на заявке, а не
    # на самом замере: отказаться могут ещё до того, как СМ назначил дату и
    # замер вообще появился. Решение принимает менеджер — до его подтверждения
    # заявка остаётся в работе, иначе она тихо исчезала бы у него из-под носа.
    irrelevant_requested_at = models.DateTimeField(
        null=True, blank=True, verbose_name='Помечена неактуальной',
    )
    irrelevant_requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='irrelevant_measurement_requests', verbose_name='Кто пометил',
    )
    irrelevant_reason = models.CharField(
        max_length=500, blank=True, verbose_name='Причина неактуальности',
    )
    is_irrelevant = models.BooleanField(
        default=False, verbose_name='Неактуальна',
        help_text='Менеджер подтвердил неактуальность — заявка уходит из работы.',
    )
    irrelevant_confirmed_at = models.DateTimeField(
        null=True, blank=True, verbose_name='Неактуальность подтверждена',
    )
    irrelevant_confirmed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='confirmed_irrelevant_measurements', verbose_name='Кто подтвердил',
    )

    class Meta:
        verbose_name = 'Заявка на замер'
        verbose_name_plural = 'Заявки на замер'
        ordering = ['-created_at']

    def __str__(self):
        return f'Заявка на замер по заказу #{self.order_id}'

    @property
    def measurement(self):
        """
        Текущий замер заявки — последний созданный (повторный замер — новый
        замер рядом с прежним). None — замер ещё не создан. Берёт подгруженные
        prefetch_related('measurements') данные, если они есть.
        """
        return max(self.measurements.all(), key=lambda m: m.id, default=None)


class MeasurementRequestFile(models.Model):
    """
    Дополнительные файлы заявки на замер (планы открывания, схемы, фото).
    Первый файл исторически хранится в MeasurementRequest.opening_plan —
    он остаётся там, чтобы не ломать старые заявки и ссылки на них.
    """
    request = models.ForeignKey(
        MeasurementRequest,
        on_delete=models.CASCADE,
        related_name='files',
        verbose_name='Заявка на замер',
    )
    file = models.FileField(upload_to='orders/opening_plans/', verbose_name='Файл')
    name = models.CharField(max_length=255, blank=True, verbose_name='Имя файла')
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='Загружен')

    class Meta:
        verbose_name = 'Файл заявки на замер'
        verbose_name_plural = 'Файлы заявки на замер'
        ordering = ['id']

    def __str__(self):
        return self.name or self.file.name


class OrderActionReminder(models.Model):
    """Наработка / напоминание о следующем действии по заказу."""
    order = models.ForeignKey(
        Order,
        on_delete=models.CASCADE,
        related_name='action_reminders',
        verbose_name='Заказ',
    )
    due_at = models.DateTimeField(verbose_name='Срок')
    action_text = models.CharField(max_length=500, verbose_name='Действие')
    done = models.BooleanField(default=False, verbose_name='Выполнено')
    done_at = models.DateTimeField(null=True, blank=True, verbose_name='Выполнено в')
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='Создано')
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name='created_action_reminders',
        verbose_name='Создал',
    )
    notified = models.BooleanField(
        default=False,
        verbose_name='Уведомление отправлено',
        help_text='True после отправки in-app уведомления при наступлении due_at',
    )

    class Meta:
        verbose_name = 'Наработка'
        verbose_name_plural = 'Наработки'
        ordering = ['done', 'due_at']
        indexes = [
            models.Index(fields=['done', 'due_at']),
            models.Index(fields=['order', 'done']),
        ]

    def __str__(self):
        return f'{self.action_text} (до {self.due_at})'


# ==================== Phase 3: Замер ====================


class DistancePayment(models.TextChoices):
    ON_SITE = 'on_site', 'Оплата на месте'
    INVOICE = 'invoice', 'Включить в счёт'


class Measurement(models.Model):
    """
    Замер по заявке. Создаётся СМ при назначении даты. Повторный замер —
    новый замер той же заявки (копия предыдущего, previous → на него), прежний
    сохраняется. Текущий замер заявки — последний (MeasurementRequest.measurement).
    """
    request = models.ForeignKey(
        MeasurementRequest,
        on_delete=models.CASCADE,
        related_name='measurements',
        verbose_name='Заявка на замер',
    )
    previous = models.ForeignKey(
        'self',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='repeats',
        verbose_name='Повтор замера',
    )
    service_manager = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='measurements',
        verbose_name='Сервис-менеджер',
    )
    measurement_date = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name='Дата и время замера',
    )
    measurement_end = models.DateTimeField(null=True, blank=True, verbose_name='Окончание интервала замера')
    signature_photo = models.FileField(
        upload_to='orders/signatures/',
        null=True,
        blank=True,
        verbose_name='Фото подписанного бланка',
    )
    client_access_token = models.UUIDField(
        default=uuid.uuid4,
        unique=True,
        editable=False,
        verbose_name='Публичный токен для PDF',
        help_text='Используется в публичной ссылке на PDF без авторизации',
    )
    short_code = models.CharField(
        max_length=12,
        unique=True,
        null=True,
        blank=True,
        editable=False,
        verbose_name='Короткий код для SMS-ссылки',
        help_text='Короткая ссылка /z/{код} → PDF-бланк (для SMS клиенту)',
    )
    is_draft = models.BooleanField(
        default=False,
        verbose_name='Черновик',
        help_text='СМ сохранил замер в черновиках, чтобы проверить и отправить позже',
    )
    draft_saved_at = models.DateTimeField(null=True, blank=True, verbose_name='Сохранён в черновиках')
    is_done = models.BooleanField(default=False, verbose_name='Замер выполнен')
    done_at = models.DateTimeField(null=True, blank=True, verbose_name='Дата выполнения')
    is_processed = models.BooleanField(default=False, verbose_name='Замер обработан менеджером')
    processed_at = models.DateTimeField(null=True, blank=True, verbose_name='Дата обработки')
    # СМ дополняет замер после нажатия «Замер выполнен» — например, доснимает
    # проём, который пропустил. Отмечаем это, чтобы менеджер видел: данные
    # изменились уже после того, как замер был закрыт.
    updated_after_done_at = models.DateTimeField(
        null=True, blank=True, verbose_name='Дополнен после выполнения',
    )
    # Повторный замер: менеджер возвращает выполненный замер СМ на доработку.
    # Замер тот же (СМ корректирует существующие проёмы), счётчик — сколько раз возвращали.
    repeat_count = models.PositiveSmallIntegerField(default=0, verbose_name='Повторных замеров')
    # Удалённость объекта (условия объекта, заполняет СМ). «Включить в счёт» —
    # километры идут в ежемесячный расчёт СМ; «на месте» — клиент платит сам.
    distance_payment = models.CharField(
        max_length=10, choices=DistancePayment.choices, blank=True,
        verbose_name='Оплата удалённости',
    )
    distance_km = models.DecimalField(
        max_digits=6, decimal_places=1, null=True, blank=True,
        verbose_name='Расстояние, км',
    )
    # Клиент оплатил замер СМ на месте: в отчёте по зарплате замер виден,
    # но в расчёт не идёт
    paid_on_site = models.BooleanField(default=False, verbose_name='Замер оплачен на месте')
    repeat_requested_at = models.DateTimeField(
        null=True, blank=True, verbose_name='Повторный замер назначен',
    )
    repeat_reason = models.CharField(
        max_length=500, blank=True, verbose_name='Причина повторного замера',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)


    # При повторной подаче подтверждение остаётся у прежнего замера.
    archived_irrelevant_at = models.DateTimeField(null=True, blank=True)

    # Текущую заявку можно признать неактуальной ещё до появления замера.
    @property
    def is_irrelevant(self):
        return self.archived_irrelevant_at is not None or self.request.is_irrelevant

    @property
    def irrelevant_requested_at(self):
        return self.request.irrelevant_requested_at

    @property
    def irrelevant_reason(self):
        return self.request.irrelevant_reason

    @property
    def irrelevant_confirmed_at(self):
        return self.archived_irrelevant_at or self.request.irrelevant_confirmed_at

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(measurement_end__isnull=True) | (
                    models.Q(measurement_date__isnull=False) & models.Q(measurement_end__gt=models.F('measurement_date'))
                ),
                name='measurement_end_after_start',
                violation_error_message='Окончание интервала должно быть позже начала.',
            ),
        ]
        verbose_name = 'Замер'
        verbose_name_plural = 'Замеры'
        ordering = ['-created_at']

    def __str__(self):
        return f'Замер по заказу #{self.request.order_id}'

    # Поля замера, которые не переносятся в повторный: своя дата, статус
    # выполнения/обработки, подпись и ссылки — у нового замера свои
    REPEAT_SKIP_FIELDS = {
        'id', 'previous', 'measurement_date', 'measurement_end', 'signature_photo', 'client_access_token',
        'short_code', 'is_draft', 'draft_saved_at', 'is_done', 'done_at', 'is_processed',
        'processed_at', 'updated_after_done_at', 'repeat_count', 'repeat_requested_at',
        'repeat_reason', 'archived_irrelevant_at', 'created_at', 'updated_at',
    }

    def make_repeat(self, reason=''):
        """
        Повторный замер — новый замер той же заявки, заполненный копией этого:
        условия объекта, проёмы (со связками с позициями КП), фото и файлы.
        Подписи не копируются: новый бланк клиент подписывает заново. Этот замер
        остаётся как был. Файлы не дублируются на диске — копии ссылаются на те же
        (удаление вложения файл не стирает).
        """
        from django.utils import timezone

        new = Measurement(
            previous=self,
            repeat_count=(self.repeat_count or 0) + 1,
            repeat_requested_at=timezone.now(),
            repeat_reason=reason,
        )
        for field in self._meta.concrete_fields:
            if field.name not in self.REPEAT_SKIP_FIELDS:
                setattr(new, field.attname, getattr(self, field.attname))
        new.save()

        opening_map = {}
        for op in self.openings.all().order_by('id'):
            old_id = op.id
            op.pk = None
            op.id = None
            op.measurement = new
            op.client_uid = ''
            op.save()
            opening_map[old_id] = op
        for att in self.attachments.all().order_by('id'):
            att.pk = None
            att.id = None
            att.measurement = new
            att.opening = opening_map.get(att.opening_id) if att.opening_id else None
            att.save()
        return new

    def save(self, *args, **kwargs):
        # Генерируем уникальный короткий код при первом сохранении
        if not self.short_code:
            for _ in range(10):
                code = generate_short_code()
                if not Measurement.objects.filter(short_code=code).exists():
                    self.short_code = code
                    break
        super().save(*args, **kwargs)

    @property
    def order(self):
        return self.request.order


class MeasurementOpening(models.Model):
    """
    Замерные данные по одному проёму. Привязан к Measurement и опционально
    к OrderItem (с какой именно дверью соответствует).
    """
    measurement = models.ForeignKey(
        Measurement,
        on_delete=models.CASCADE,
        related_name='openings',
        verbose_name='Замер',
    )
    order_item = models.ForeignKey(
        OrderItem,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='measurement_openings',
        verbose_name='Позиция заказа',
    )
    opening_number = models.PositiveSmallIntegerField(verbose_name='Номер проёма')
    room_name = models.CharField(max_length=255, blank=True, verbose_name='Помещение')

    # Тип двери (выбирает СМ — раньше копировался из заказа)
    door_type = models.CharField(
        max_length=30, choices=DoorType.choices, blank=True, verbose_name='Тип двери',
    )

    # Фактические размеры проёма (вводит СМ)
    actual_height = models.PositiveIntegerField(null=True, blank=True, verbose_name='Фактическая высота, мм')
    actual_width = models.PositiveIntegerField(null=True, blank=True, verbose_name='Фактическая ширина, мм')
    actual_depth = models.PositiveIntegerField(null=True, blank=True, verbose_name='Фактическая глубина, мм')

    # Рекомендации: рек. дверь считается автоматически (проём −70/−100),
    # но СМ может отредактировать её вручную — тогда авторасчёт двери отключается,
    # а рек. проём и все рекомендации считаются от размера, заданного СМ.
    recommended_door_height = models.PositiveIntegerField(null=True, blank=True, verbose_name='Рек. высота двери')
    recommended_door_width = models.PositiveIntegerField(null=True, blank=True, verbose_name='Рек. ширина двери')
    # Двустворчатая дверь: ширины полотен строкой-суммой («800 + 800»).
    # Числовая recommended_door_width хранит их сумму — от неё считается рек. проём.
    recommended_door_width_parts = models.CharField(
        max_length=50, blank=True, verbose_name='Рек. ширина полотен (сумма)',
    )
    recommended_door_is_manual = models.BooleanField(
        default=False,
        verbose_name='Рек. размер двери задан СМ вручную',
    )
    recommended_opening_height = models.PositiveIntegerField(null=True, blank=True, verbose_name='Рек. высота проёма')
    recommended_opening_width = models.PositiveIntegerField(null=True, blank=True, verbose_name='Рек. ширина проёма')

    # Открывание (может переопределять КП-открывание)
    opening_type = models.CharField(
        max_length=30,
        choices=OpeningType.choices,
        blank=True,
        verbose_name='Открывание',
    )
    # Рабочая створка — только у двустворчатой двери
    working_leaf = models.CharField(
        max_length=1, choices=WorkingLeaf.choices, blank=True, verbose_name='Рабочая створка',
    )
    # Историческое поле: раньше по добору записывали ширину в мм. Оставлено для
    # уже выполненных замеров (показывается в бланке с пометкой «мм»), новые
    # замеры заполняют addon_qty.
    addon_width = models.PositiveIntegerField(null=True, blank=True, verbose_name='Ширина добора, мм (устар.)')
    addon_qty = models.DecimalField(
        max_digits=6, decimal_places=2, null=True, blank=True,
        verbose_name='Добор, количество',
    )

    # Наличники — поддерживаем дробные значения (по Excel «число, в т.ч. дробное»)
    face_trim_qty = models.DecimalField(
        max_digits=6, decimal_places=2, null=True, blank=True,
        verbose_name='Наличник лицевой, кол-во',
    )
    face_trim_comment = models.TextField(blank=True, verbose_name='Комментарий лицевой')
    back_trim_qty = models.DecimalField(
        max_digits=6, decimal_places=2, null=True, blank=True,
        verbose_name='Наличник оборотный, кол-во',
    )
    back_trim_comment = models.TextField(blank=True, verbose_name='Комментарий оборотный')
    # Панели по проёму: в замер не входят, но в расчёте зарплаты СМ каждая
    # панель считается как ещё один проём
    has_panels = models.BooleanField(default=False, verbose_name='Панели')
    # Метка, которую телефон даёт создаваемому проёму. При плохой связи запрос на
    # создание может дойти до сервера, а ответ потеряться — телефон отправит его
    # повторно из очереди. По метке сервер узнаёт уже созданный проём и не делает дубль.
    client_uid = models.CharField(max_length=64, blank=True, db_index=True, verbose_name='Метка создания')
    panels_count = models.PositiveSmallIntegerField(null=True, blank=True, verbose_name='Панели, кол-во')

    extra_hardware = models.TextField(blank=True, verbose_name='Доп. фурнитура')
    threshold = models.TextField(blank=True, verbose_name='Порог')
    notes = models.TextField(blank=True, verbose_name='Примечания / рекомендации')

    class Meta:
        verbose_name = 'Проём (замер)'
        verbose_name_plural = 'Проёмы (замер)'
        ordering = ['opening_number']

    def __str__(self):
        return f'Проём #{self.opening_number} замера #{self.measurement_id}'

    @property
    def opening_display_full(self):
        """Открывание для бланка: у двустворчатой двери — с рабочей створкой («B+D, рабочая A»)."""
        text = self.get_opening_type_display() if self.opening_type else ''
        if self.door_type == DoorType.DOUBLE and self.working_leaf:
            text = f'{text}, рабочая {self.working_leaf}' if text else f'Рабочая {self.working_leaf}'
        return text


class MeasurementAttachment(models.Model):
    """Фото/документы по замеру в целом или по конкретному проёму."""
    measurement = models.ForeignKey(
        Measurement,
        on_delete=models.CASCADE,
        related_name='attachments',
        verbose_name='Замер',
    )
    opening = models.ForeignKey(
        MeasurementOpening,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='attachments',
        verbose_name='Проём',
    )
    file = models.FileField(upload_to='orders/measurements/', verbose_name='Файл')
    name = models.CharField(max_length=255, blank=True, verbose_name='Имя файла')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Вложение замера'
        verbose_name_plural = 'Вложения замера'

    def __str__(self):
        return self.name or self.file.name


class MeasurementSignature(models.Model):
    """
    Фото подписанного бланка замера. Бланков с подписью бывает несколько
    (например, по разным этажам или после допзамера), поэтому их — список.
    Старое одиночное поле Measurement.signature_photo перенесено сюда миграцией.
    """
    measurement = models.ForeignKey(
        Measurement,
        on_delete=models.CASCADE,
        related_name='signatures',
        verbose_name='Замер',
    )
    file = models.FileField(upload_to='orders/signatures/', verbose_name='Фото подписанного бланка')
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='+', verbose_name='Загрузил',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['created_at', 'id']
        verbose_name = 'Фото подписи замера'
        verbose_name_plural = 'Фото подписей замера'

    def __str__(self):
        return self.file.name


# ==================== Красивое КП ====================


class OfferTextPreset(models.Model):
    """
    Постоянные тексты слайда красивого КП: заголовок покрытия, состав
    комплекта и список преимуществ.

    В шаблоне они фиксированные, но разные для разных покрытий: у Secret свой
    состав комплекта, у EVO — свой. Поэтому это справочник, а не константы
    в коде: менеджер меняет тексты в админке, не трогая шаблон.
    """
    name = models.CharField(max_length=100, unique=True, verbose_name='Название')
    is_default = models.BooleanField(default=False, verbose_name='По умолчанию')
    header_text = models.TextField(
        blank=True, verbose_name='Заголовок слайда (не печатается)',
        help_text='В красивое КП больше не выводится: шапку слайда убрали, '
                  'место отдано колонкам. Поле оставлено, чтобы не терять тексты.',
    )
    included_text = models.TextField(
        blank=True, verbose_name='В стоимость комплекта входит (не печатается)',
        help_text='В красивое КП больше не выводится: в блоке «Комплектация и описание» '
                  'теперь только набранное менеджером и выбранные позиции заказа.',
    )
    features_text = models.TextField(
        blank=True, verbose_name='Преимущества (не печатается)',
        help_text='В красивое КП больше не выводится — по той же причине, что и состав комплекта.',
    )
    position = models.PositiveSmallIntegerField(default=0, verbose_name='Порядок')

    class Meta:
        verbose_name = 'Текстовый блок КП'
        verbose_name_plural = 'Текстовые блоки КП'
        ordering = ['position', 'name']

    def __str__(self):
        return self.name

    @staticmethod
    def _lines(text):
        return [line.strip() for line in (text or '').splitlines() if line.strip()]

    def included_lines(self):
        return self._lines(self.included_text)

    def feature_lines(self):
        return self._lines(self.features_text)

    def header_lines(self):
        return self._lines(self.header_text)

    @classmethod
    def get_default(cls):
        return cls.objects.filter(is_default=True).first() or cls.objects.first()


class PrettyOffer(models.Model):
    """
    Красивое КП по заказу — презентационная версия для клиента.

    Позиции и суммы берутся из заказа, но менеджер может их дополнить и
    поправить, поэтому правки живут здесь, а не в самом заказе: заказ
    остаётся тем, что распарсили из КП фабрики.
    """
    order = models.OneToOneField(
        Order, on_delete=models.CASCADE, related_name='pretty_offer',
        verbose_name='Заказ',
    )
    preset = models.ForeignKey(
        OfferTextPreset, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='offers', verbose_name='Текстовый блок',
    )
    comment = models.TextField(
        blank=True, verbose_name='Комментарий к КП',
        help_text='Выводится внизу, под всеми проёмами.',
    )
    # Суммы: пусто — берём из заказа как есть; заполнено — менеджер поправил.
    goods_amount_override = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True,
        verbose_name='Стоимость товара и изделий (правка)',
    )
    services_amount_override = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True,
        verbose_name='Стоимость услуг (правка)',
    )
    total_amount_override = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True,
        verbose_name='Итого без скидки (правка)',
    )
    total_with_discount_override = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True,
        verbose_name='Итого со скидкой (правка)',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='pretty_offers', verbose_name='Кто сформировал',
    )

    class Meta:
        verbose_name = 'Красивое КП'
        verbose_name_plural = 'Красивые КП'

    def __str__(self):
        return f'Красивое КП по заказу #{self.order_id}'

    def source_totals(self):
        """Суммы исходных КП до ручных правок в редакторе."""
        from .kp_totals import PARTS, legacy_append, legacy_totals
        if legacy_append(self.order):
            return legacy_totals(self.order)
        return {key: getattr(self.order, key) for key in (*PARTS, 'total_amount', 'total_with_discount')}

    def resolved_totals(self, *, amounts=None):
        """
        Четыре суммы для подвала КП (п.10 ТЗ). Товар и изделия показываются
        одной строкой, поэтому складываем их со стеклом; правка менеджера,
        если она есть, перебивает посчитанное.
        """
        if amounts is None:
            amounts = self.source_totals()
        goods_parts = [amounts[key] for key in ('goods_amount', 'products_amount', 'glass_amount')]
        goods = sum((part for part in goods_parts if part is not None), Decimal('0'))
        if all(part is None for part in goods_parts):
            goods = None
        return {
            'goods_amount': self.goods_amount_override if self.goods_amount_override is not None else goods,
            'services_amount': (
                self.services_amount_override
                if self.services_amount_override is not None else amounts['services_amount']
            ),
            'total_amount': (
                self.total_amount_override
                if self.total_amount_override is not None else amounts['total_amount']
            ),
            'total_with_discount': (
                self.total_with_discount_override
                if self.total_with_discount_override is not None else amounts['total_with_discount']
            ),
        }


class PrettyOfferItem(models.Model):
    """Проём в красивом КП: что показать на его слайде."""
    offer = models.ForeignKey(
        PrettyOffer, on_delete=models.CASCADE, related_name='items', verbose_name='КП',
    )
    order_item = models.ForeignKey(
        OrderItem, on_delete=models.CASCADE, related_name='pretty_offer_items',
        verbose_name='Позиция заказа',
    )
    description = models.TextField(
        blank=True, verbose_name='Комплектация и описание проёма',
        help_text='Выводится отдельным полем рядом с моделью.',
    )
    addons = models.ManyToManyField(
        OrderAddon, through='PrettyOfferItemAddon', blank=True,
        related_name='pretty_offer_items', verbose_name='Позиции комплектации',
        help_text='Сопутствующие позиции заказа, которые показать на слайде проёма.',
    )
    preset = models.ForeignKey(
        OfferTextPreset, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='offer_items', verbose_name='Текстовый блок',
        help_text='Пусто — берётся блок всего КП.',
    )
    two_sided = models.BooleanField(default=False, verbose_name='Двусторонняя дверь')
    front_image = models.ForeignKey(
        'catalog.DoorImage', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='+', verbose_name='Картинка (лицо)',
    )
    back_image = models.ForeignKey(
        'catalog.DoorImage', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='+', verbose_name='Картинка (оборот)',
    )
    # Картинки, загруженные менеджером со стороны, когда в каталоге нужной нет.
    front_custom_image = models.ImageField(
        upload_to='orders/pretty_offer/', blank=True, verbose_name='Своя картинка (лицо)',
    )
    back_custom_image = models.ImageField(
        upload_to='orders/pretty_offer/', blank=True, verbose_name='Своя картинка (оборот)',
    )
    position = models.PositiveSmallIntegerField(default=0, verbose_name='Порядок')

    class Meta:
        verbose_name = 'Проём красивого КП'
        verbose_name_plural = 'Проёмы красивого КП'
        ordering = ['position', 'id']
        constraints = [
            models.UniqueConstraint(
                fields=['offer', 'order_item'], name='orders_prettyofferitem_unique_order_item',
            ),
        ]

    def __str__(self):
        return f'Проём {self.order_item.opening_number} в КП #{self.offer_id}'

    def effective_preset(self):
        return self.preset or self.offer.preset

    def _side_image_url(self, custom, catalog_image):
        if custom:
            return custom.url
        if catalog_image and catalog_image.image:
            return catalog_image.image.url
        return ''

    @property
    def front_image_url(self):
        return self._side_image_url(self.front_custom_image, self.front_image)

    @property
    def back_image_url(self):
        return self._side_image_url(self.back_custom_image, self.back_image)

    def kit_amount(self):
        """
        Стоимость комплекта по проёму для красивого КП: полотно (сумма позиции
        КП) плюс отмеченные в комплектации сопутствующие позиции × количество,
        которое менеджер отвёл этому проёму. Цена единицы — из позиции; если её
        нет, берём сумму позиции, делённую на её количество в КП.
        None — ни у полотна, ни у позиций цены нет: показывать нечего.
        """
        total = None
        if self.order_item.amount is not None:
            total = Decimal(self.order_item.amount)
        for link in self.item_addons.all():
            unit = addon_unit_price(link.addon)
            if unit is None or link.quantity is None:
                continue
            total = (total or Decimal(0)) + unit * Decimal(link.quantity)
        return total.quantize(Decimal('0.01')) if total is not None else None

    @property
    def needs_clarification(self):
        """
        Картинки не хватает — менеджеру надо уточнить модель и цвет по проёму
        (п.5 ТЗ). Для двусторонней двери нужны обе стороны.
        """
        if not self.front_image_url:
            return True
        return self.two_sided and not self.back_image_url


def addon_unit_price(addon):
    """Цена единицы сопутствующей позиции: «Цена», иначе «Сумма» / количество."""
    if addon.price is not None:
        return Decimal(addon.price)
    if addon.amount is not None and addon.quantity:
        return Decimal(addon.amount) / Decimal(addon.quantity)
    return None


class PrettyOfferItemAddon(models.Model):
    """
    Сопутствующая позиция в комплектации проёма — со своим количеством.

    Количество живёт здесь, а не берётся из позиции заказа: в КП оно общее на
    весь заказ («петли 12 шт.»), а на слайде проёма нужно столько, сколько
    уходит в этот проём. Сколько именно — знает менеджер, он и проставляет.
    """
    offer_item = models.ForeignKey(
        PrettyOfferItem, on_delete=models.CASCADE, related_name='item_addons',
        verbose_name='Проём КП',
    )
    addon = models.ForeignKey(
        OrderAddon, on_delete=models.CASCADE, related_name='pretty_offer_links',
        verbose_name='Позиция заказа',
    )
    quantity = models.DecimalField(
        max_digits=10, decimal_places=2, default=1, verbose_name='Количество',
        help_text='Сколько уходит в этот проём. Дробные значения поддерживаются.',
    )
    position = models.PositiveSmallIntegerField(default=0, verbose_name='Порядок')

    class Meta:
        verbose_name = 'Позиция комплектации проёма'
        verbose_name_plural = 'Позиции комплектации проёма'
        ordering = ['position', 'id']
        constraints = [
            models.UniqueConstraint(
                fields=['offer_item', 'addon'],
                name='orders_prettyofferitemaddon_unique_addon',
            ),
        ]

    def __str__(self):
        return f'{self.addon} — {self.quantity}'


class PrettyOfferAttachment(models.Model):
    """
    Дополнительная картинка в красивом КП: чертёж, схема, фото.

    Привязана либо к проёму, либо ко всему КП (offer_item пустой).
    Файл всегда копируется к себе — исходное вложение заказа или замера
    могут удалить, а КП должно остаться целым.
    """
    offer = models.ForeignKey(
        PrettyOffer, on_delete=models.CASCADE, related_name='attachments', verbose_name='КП',
    )
    offer_item = models.ForeignKey(
        PrettyOfferItem, on_delete=models.CASCADE, null=True, blank=True,
        related_name='attachments', verbose_name='Проём',
    )
    image = models.ImageField(upload_to='orders/pretty_offer/', verbose_name='Картинка')
    caption = models.CharField(max_length=255, blank=True, verbose_name='Подпись')
    position = models.PositiveSmallIntegerField(default=0, verbose_name='Порядок')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Картинка красивого КП'
        verbose_name_plural = 'Картинки красивого КП'
        ordering = ['position', 'id']

    def __str__(self):
        return self.caption or self.image.name


# ==================== Phase 5: журнал событий заказа ====================


class OrderActivityLog(models.Model):
    """
    Общий журнал «кто/когда/что» по любому событию заказа (Лист 6 ТЗ).
    Пишется на: создание/правки заказа, смену позиций, загрузку файлов,
    смену статуса, события замера и отправку SMS клиенту.
    Заменяет узкий OrderStatusHistory.
    """
    order = models.ForeignKey(
        Order,
        on_delete=models.CASCADE,
        related_name='activity_logs',
        verbose_name='Заказ',
    )
    kind = models.CharField(
        max_length=40,
        choices=ActivityKind.choices,
        verbose_name='Вид события',
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='order_activity_logs',
        verbose_name='Кто',
        help_text='Пусто = системное событие (cron)',
    )
    description = models.CharField(max_length=500, blank=True, verbose_name='Описание')
    old_status = models.CharField(max_length=40, blank=True, verbose_name='Старый статус')
    new_status = models.CharField(max_length=40, blank=True, verbose_name='Новый статус')
    meta = models.JSONField(default=dict, blank=True, verbose_name='Доп. данные')
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='Когда')

    class Meta:
        verbose_name = 'Событие заказа'
        verbose_name_plural = 'Журнал событий заказа'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['order', '-created_at']),
        ]

    def __str__(self):
        return f'#{self.order_id} {self.get_kind_display()} ({self.created_at:%d.%m.%Y %H:%M})'
