from django.core.validators import MinValueValidator
from django.db import models
from django.contrib.auth.models import AbstractUser


OPENING_LIMITS = (5, 9, 14, 19, 29, 40, 60)


def payroll_rate(label, default):
    return models.DecimalField(label, max_digits=10, decimal_places=2, default=default,
                               validators=[MinValueValidator(0)])


class MeasurementPayScheme(models.TextChoices):
    TIERS = 'tiers', 'По диапазонам количества проёмов'
    PER_OPENING = 'per_opening', 'За замер и каждый проём'


class City(models.Model):
    """
    Города, в которых работают пользователи
    """
    name = models.CharField(max_length=255)
    warehouse_notification_email = models.EmailField(
        blank=True,
        null=True,
        verbose_name='Email уведомления "Товар на складе"',
        help_text='Если указан, при нажатии кнопки "Товар на складе" ОР этого города будет отправлено письмо на этот адрес'
    )
    accountant_email = models.EmailField(
        blank=True,
        verbose_name='Email бухгалтера (акты монтажей на оплату)',
        help_text='Сюда монтажник отправляет акт выполненных работ на оплату.',
    )

    measurement_pay_scheme = models.CharField(
        'Схема расчёта зарплаты за замеры', max_length=16, choices=MeasurementPayScheme.choices,
        default=MeasurementPayScheme.TIERS,
    )
    measurement_base_rate = payroll_rate('За замер, ₽', 0)
    measurement_opening_rate = payroll_rate('За обычный проём, ₽', 0)
    measurement_pocket_rate = payroll_rate('За проём с пеналом, ₽', 0)
    measurement_partition_rate = payroll_rate('За проём с перегородкой, ₽', 0)
    measurement_overlay_rate = payroll_rate('За проём с накладкой на входную дверь, ₽', 0)
    measurement_weekend_rate = payroll_rate('Доплата за замер в субботу или воскресенье, ₽', 250)

    measurement_rate_5 = payroll_rate('1–5 проёмов, ₽', 750)
    measurement_rate_9 = payroll_rate('6–9 проёмов, ₽', 900)
    measurement_rate_14 = payroll_rate('10–14 проёмов, ₽', 1200)
    measurement_rate_19 = payroll_rate('15–19 проёмов, ₽', 1800)
    measurement_rate_29 = payroll_rate('20–29 проёмов, ₽', 2400)
    measurement_rate_40 = payroll_rate('30–40 проёмов, ₽', 3600)
    measurement_rate_60 = payroll_rate('41–60 проёмов, ₽', 4800)
    measurement_km_rate = payroll_rate('Удалённость, ₽/км', 30)

    def measurement_tariff(self):
        return [(limit, getattr(self, f'measurement_rate_{limit}')) for limit in OPENING_LIMITS]

    def __str__(self):
        return self.name


class Role(models.TextChoices):
    """
    - Сервис-менеджеров
    - менеджеров 
    - монтажников 
    - отдел рекламаций 
    - администратор 
    - руководитель подразделения, который видит все по своему городу
    - руководитель группы салонов — права руководителя, но видит только
      закреплённые за ним салоны (User.managed_salons)
    """
    SERVICE_MANAGER = "service_manager", "Сервис-менеджер"
    MANAGER = "manager", "Менеджер"
    INSTALLER = "installer", "Монтажник"
    COMPLAINT_DEPARTMENT = "complaint_department", "Отдел рекламаций"
    ADMIN = "admin", "Администратор"
    LEADER = "leader", "Руководитель подразделения"
    MULTI_CITY_LEADER = "multi_city_leader", "Руководитель нескольких подразделений"
    GROUP_LEADER = "group_leader", "Руководитель группы салонов"


# Роли с правами руководителя. Видимость у них разная: у руководителя
# подразделения — весь город, у руководителя группы — его салоны.
CITY_LEADER_ROLES = (Role.LEADER, Role.MULTI_CITY_LEADER)
LEADER_ROLES = (*CITY_LEADER_ROLES, Role.GROUP_LEADER)


class User(AbstractUser):
    """
    Пользователи
    """
    role = models.CharField(max_length=50, choices=Role.choices, default=Role.SERVICE_MANAGER)
    city = models.ForeignKey(City, on_delete=models.PROTECT, null=True, blank=True)
    phone_number = models.CharField(
        max_length=20,
        blank=True,
        null=True,
        verbose_name='Номер телефона',
        help_text='Формат: +7XXXXXXXXXX'
    )
    offer_photo = models.ImageField(
        upload_to='users/offer_photos/', blank=True, verbose_name='Фото для красивого КП',
    )
    offer_max_url = models.URLField(
        max_length=500, blank=True, verbose_name='Ссылка MAX для красивого КП',
        help_text='Полная ссылка на контакт сотрудника в MAX.',
    )
    salon = models.ForeignKey(
        'orders.Salon',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='users',
        verbose_name='Салон',
    )
    # Салоны руководителя группы: только их заказы, замеры, рекламации и реестры он видит
    managed_salons = models.ManyToManyField(
        'orders.Salon',
        blank=True,
        related_name='group_leaders',
        verbose_name='Салоны руководителя группы',
    )

    # СМ, который только делает замеры (в Питере их два): роль та же, вся логика
    # замеров для него работает, а рекламаций он не видит и не получает
    measurements_only = models.BooleanField(
        default=False,
        verbose_name='Только замеры',
        help_text='Для сервис-менеджера: только замеры, без доступа к рекламациям, отгрузке и возвратам.',
    )
    performs_service_manager_duties = models.BooleanField(
        default=False,
        verbose_name='Выполняет функции сервис-менеджера',
        help_text='Для менеджера: действия сервис-менеджера по замерам, монтажам и рекламациям своего салона.',
    )

    @property
    def is_leader(self):
        return self.role in LEADER_ROLES

    @property
    def has_manager_permissions(self):
        return self.role in (Role.MANAGER, Role.GROUP_LEADER)

    @property
    def can_create_complaint(self):
        return self.is_authenticated

    @property
    def combines_service_roles(self):
        return self.role == Role.MANAGER and self.performs_service_manager_duties and not self.measurements_only

    @property
    def can_manage_service(self):
        return self.role == Role.SERVICE_MANAGER or self.combines_service_roles

    @property
    def can_assign_complaint_installer(self):
        return self.can_manage_service and not self.measurements_only

    managed_cities = models.ManyToManyField(
        City, blank=True, related_name='multi_city_leaders',
        verbose_name='Города руководителя подразделений',
    )

    def leadership_city_ids(self):
        if self.role == Role.MULTI_CITY_LEADER:
            if not hasattr(self, '_leadership_city_ids'):
                self._leadership_city_ids = list(self.managed_cities.values_list('pk', flat=True))
            return self._leadership_city_ids
        return [self.city_id] if self.city_id else []

    def managed_salon_ids(self):
        """Салоны руководителя группы (кешируется на объекте до конца запроса)."""
        if not hasattr(self, '_managed_salon_ids'):
            self._managed_salon_ids = list(self.managed_salons.values_list('id', flat=True))
        return self._managed_salon_ids
    
    def __str__(self):
        return self.username


class PushSubscription(models.Model):
    """
    Push-подписки пользователей для Web Push уведомлений
    """
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='push_subscriptions')
    endpoint = models.URLField(max_length=500)
    p256dh = models.CharField(max_length=200)  # p256dh ключ
    auth = models.CharField(max_length=200)  # auth ключ
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    is_active = models.BooleanField(default=True)
    
    class Meta:
        unique_together = ['user', 'endpoint']
        indexes = [
            models.Index(fields=['user', 'is_active']),
        ]
    
    def __str__(self):
        return f'Push подписка для {self.user.username}'
