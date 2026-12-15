from rest_framework import serializers
from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone
from .models import (
    Salon, Designer, Order, OrderItem, DoorType, DOUBLE_OPENING_TYPES, SLIDING_OPENING_TYPES, OrderAddon, OrderAttachment, ActivityKind,
    MeasurementRequest, OrderActionReminder,
    Measurement, MeasurementOpening, MeasurementAttachment,
    OrderActivityLog, CLOSED_ORDER_STATUSES, OVERDUE_STATUSES,
    OfferTextPreset, PrettyOffer, PrettyOfferAttachment, PrettyOfferItem,
    PrettyOfferItemAddon,
)
from catalog.serializers import DoorImageSerializer

User = get_user_model()


def infer_attachment_type(filename: str) -> str:
    ext = (filename or '').lower().rsplit('.', 1)[-1]
    if ext in ('jpg', 'jpeg', 'jfif', 'jpe', 'png', 'gif', 'webp', 'bmp', 'heic', 'heif', 'avif'):
        return 'photo'
    if ext in ('mp4', 'avi', 'mov', 'wmv', 'flv', 'webm', 'mkv'):
        return 'video'
    return 'document'


def format_file_size(size_bytes):
    if not size_bytes:
        return ''
    if size_bytes < 1024:
        return f'{size_bytes} B'
    if size_bytes < 1024 * 1024:
        return f'{size_bytes / 1024:.1f} KB'
    return f'{size_bytes / (1024 * 1024):.1f} MB'


class OrderAttachmentSerializer(serializers.ModelSerializer):
    file_url = serializers.SerializerMethodField()
    file_size = serializers.SerializerMethodField()
    attachment_type = serializers.SerializerMethodField()

    class Meta:
        model = OrderAttachment
        fields = [
            'id', 'order', 'order_item', 'file', 'file_url',
            'file_size', 'attachment_type', 'name', 'created_at',
        ]
        read_only_fields = ['id', 'created_at', 'file_url', 'file_size', 'attachment_type']
        extra_kwargs = {'file': {'write_only': True}}

    def get_file_url(self, obj):
        if obj.file:
            return obj.file.url
        return None

    def get_file_size(self, obj):
        try:
            return format_file_size(obj.file.size)
        except (OSError, ValueError):
            return ''

    def get_attachment_type(self, obj):
        return infer_attachment_type(obj.name or obj.file.name)

    def validate(self, attrs):
        order = attrs.get('order')
        order_item = attrs.get('order_item')
        if not order and not order_item:
            raise serializers.ValidationError('Укажите заказ или позицию (проём).')
        if order_item and not order:
            attrs['order'] = order_item.order
        elif order and order_item and order_item.order_id != order.id:
            raise serializers.ValidationError('Позиция не принадлежит указанному заказу.')
        return attrs

    def create(self, validated_data):
        file = validated_data.get('file')
        if file and not validated_data.get('name'):
            validated_data['name'] = file.name
        return super().create(validated_data)


class SalonSerializer(serializers.ModelSerializer):
    city_name = serializers.CharField(source='city.name', read_only=True)

    class Meta:
        model = Salon
        fields = ['id', 'name', 'city', 'city_name', 'address', 'phone', 'is_active']


class OrderAddonSerializer(serializers.ModelSerializer):
    kind_display = serializers.CharField(source='get_kind_display', read_only=True)
    opening_type_display = serializers.CharField(source='get_opening_type_display', read_only=True)

    class Meta:
        model = OrderAddon
        fields = [
            'id', 'order', 'kind', 'kind_display', 'name', 'quantity',
            'size', 'opening_type', 'opening_type_display',
            'price', 'amount', 'comment', 'position',
        ]
        read_only_fields = ['id']


class OrderItemSerializer(serializers.ModelSerializer):
    door_type_display = serializers.CharField(source='get_door_type_display', read_only=True)
    opening_type_display = serializers.CharField(source='get_opening_type_display', read_only=True)
    attachments = OrderAttachmentSerializer(many=True, read_only=True)
    measurement_data = serializers.SerializerMethodField()

    class Meta:
        model = OrderItem
        fields = [
            'id', 'order', 'opening_number', 'room_name', 'model_name',
            'quantity', 'price', 'amount', 'door_type', 'door_type_display',
            'opening_type', 'opening_type_display',
            'door_height', 'door_width', 'door_width_parts',
            'recommended_opening_height', 'recommended_opening_width',
            'notes', 'position', 'attachments', 'measurement_data',
        ]
        read_only_fields = ['id']

    def get_measurement_data(self, obj):
        """
        Снимок из связанного MeasurementOpening (если менеджер привязал замер).
        Используется в OrderDetail для столбцов «из Замера» и столбца «Рекомендации».
        Замеров по заказу может быть несколько (повторные) — берём проём того
        замера, который выбран для связки (по умолчанию последнего).
        """
        cache = self.context.setdefault('_link_measurement_ids', {})
        if obj.order_id not in cache:
            m = obj.order.measurement_for_linking()
            cache[obj.order_id] = m.id if m else None
        op = obj.measurement_openings.filter(measurement_id=cache[obj.order_id]).order_by('-id').first()
        if op is None:
            return None
        from .recommendations import build_recommendation_text
        return {
            'opening_id': op.id,
            'opening_number': op.opening_number,
            'room_name': op.room_name,
            'door_type': op.door_type,
            'actual_height': op.actual_height,
            'actual_width': op.actual_width,
            'actual_depth': op.actual_depth,
            'recommended_door_height': op.recommended_door_height,
            'recommended_door_width': op.recommended_door_width,
            'recommended_door_width_parts': op.recommended_door_width_parts,
            'recommended_opening_height': op.recommended_opening_height,
            'recommended_opening_width': op.recommended_opening_width,
            'opening_type': op.opening_type,
            'notes': op.notes,
            'recommendation_text': build_recommendation_text(
                op.actual_height, op.actual_width,
                op.recommended_door_height, op.recommended_door_width,
                op.door_type,
                op.recommended_opening_height, op.recommended_opening_width,
            ),
        }


class OrderItemWriteSerializer(serializers.ModelSerializer):
    # id передаётся с фронта при редактировании, чтобы обновлять позиции «на месте»
    # (по id), а не удалять+пересоздавать — иначе рвутся связки замера
    # (MeasurementOpening.order_item) и слетают рекомендации.
    id = serializers.IntegerField(required=False)

    class Meta:
        model = OrderItem
        fields = [
            'id', 'opening_number', 'room_name', 'model_name',
            'quantity', 'price', 'amount', 'door_type', 'opening_type',
            'door_height', 'door_width', 'door_width_parts',
            'recommended_opening_height', 'recommended_opening_width',
            'notes', 'position',
        ]


class OrderAddonWriteSerializer(serializers.ModelSerializer):
    class Meta:
        model = OrderAddon
        fields = [
            'id', 'kind', 'name', 'quantity', 'size', 'opening_type',
            'price', 'amount', 'comment', 'position',
        ]
        read_only_fields = ['id']


class OrderManagerSerializer(serializers.ModelSerializer):
    full_name = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = ['id', 'username', 'full_name', 'phone_number']

    def get_full_name(self, obj):
        name = f'{obj.first_name} {obj.last_name}'.strip()
        return name or obj.username


def normalize_phone(raw):
    """Телефон к виду +7XXXXXXXXXX; None, если это не российский номер."""
    digits = ''.join(ch for ch in (raw or '') if ch.isdigit())
    if len(digits) == 10:
        digits = '7' + digits
    elif len(digits) == 11 and digits[0] == '8':
        digits = '7' + digits[1:]
    return f'+{digits}' if len(digits) == 11 and digits[0] == '7' else None


def user_city_id(user):
    """Город пользователя: его собственный или город его салона (у менеджера)."""
    if not user or not user.is_authenticated:
        return None
    if getattr(user, 'city_id', None):
        return user.city_id
    if getattr(user, 'role', '') == 'group_leader':
        # Город не указан — берём город первого из его салонов
        from .models import Salon
        salon = Salon.objects.filter(id__in=user.managed_salon_ids()).order_by('id').first()
        return salon.city_id if salon is not None else None
    salon = getattr(user, 'salon', None)
    return salon.city_id if salon is not None else None


class DesignerSerializer(serializers.ModelSerializer):
    # Поле объявлено явно: стандартная проверка уникальности сравнивала бы номер
    # в том виде, как его ввели, а не нормализованный
    phone = serializers.CharField(max_length=30)
    city_name = serializers.CharField(source='city.name', read_only=True, default='')
    # Только в справочнике (?all=1): сколько заказов оформлено через дизайнера
    orders_count = serializers.IntegerField(read_only=True, required=False)

    class Meta:
        model = Designer
        fields = ['id', 'full_name', 'phone', 'studio', 'bonus_percent', 'city', 'city_name', 'orders_count']
        # Город ставит сервер: менеджеру и руководителю — их город, админу — переданный
        # (город салона в заказе). Валидаторы уникальности — свои, в validate.
        extra_kwargs = {'city': {'required': False, 'allow_null': True}}
        validators = []

    def resolve_city_id(self, attrs):
        """Город карточки: у не-админа — всегда свой; админ может указать город (салона заказа)."""
        request = self.context.get('request')
        user = getattr(request, 'user', None)
        if self.instance is not None and 'city' not in attrs:
            return self.instance.city_id
        if user is not None and getattr(user, 'role', '') == 'admin':
            city = attrs.get('city')
            return city.id if city else (self.instance.city_id if self.instance else user_city_id(user))
        if user is not None and user.role == 'multi_city_leader':
            allowed = user.leadership_city_ids()
            city = attrs.get('city')
            if city and city.pk in allowed:
                return city.pk
            if not city and len(allowed) == 1:
                return allowed[0]
            raise serializers.ValidationError({'city': 'Выберите один из закреплённых городов.'})
        if user is not None and getattr(user, 'role', '') == 'group_leader':
            # Салоны группы бывают в разных городах: город берём переданный (салона
            # в заказе), но только из городов его салонов
            from .models import Salon
            city = attrs.get('city')
            allowed = set(Salon.objects.filter(id__in=user.managed_salon_ids()).values_list('city_id', flat=True))
            if city and city.id in allowed:
                return city.id
        return user_city_id(user)

    def validate_full_name(self, value):
        value = (value or '').strip()
        if not value:
            raise serializers.ValidationError('Укажите фамилию и имя дизайнера')
        return value

    def validate_phone(self, value):
        phone = normalize_phone(value)
        if not phone:
            raise serializers.ValidationError('Укажите телефон в формате +7 (XXX) XXX-XX-XX')
        return phone

    def validate(self, attrs):
        city_id = self.resolve_city_id(attrs)
        attrs['city_id'] = city_id
        attrs.pop('city', None)
        # Телефон уникален в пределах города: в другом городе этот же дизайнер
        # заводится своей карточкой
        phone = attrs.get('phone') or (self.instance.phone if self.instance else None)
        duplicate = Designer.objects.filter(phone=phone, city_id=city_id)
        if self.instance is not None:
            duplicate = duplicate.exclude(pk=self.instance.pk)
        existing = duplicate.first()
        if existing:
            raise serializers.ValidationError({
                'phone': f'Дизайнер с этим телефоном уже заведён: {existing.full_name}. Выберите его из списка.',
            })
        return attrs


# Поля заказа для продаж: дизайнер, месяц оплаты, вероятность оформления
ORDER_SALES_FIELDS = ['has_designer', 'designer', 'payment_month', 'order_probability']


def validate_order_sales_fields(attrs, instance=None, salon=None):
    """
    При создании заказа (instance=None) ответ «есть ли дизайнер» обязателен,
    а при «да» — сам дизайнер. У старых заказов поле пустое, поэтому при
    редактировании требуем только согласованность: «да» — значит, выбран дизайнер.
    """
    has_designer = attrs.get('has_designer', instance.has_designer if instance else None)
    designer = attrs['designer'] if 'designer' in attrs else (instance.designer if instance else None)
    salon = attrs.get('salon') or (instance.salon if instance else None) or salon
    if has_designer and designer is not None and designer.city_id and salon is not None \
            and salon.city_id and designer.city_id != salon.city_id:
        raise serializers.ValidationError({'designer': 'Дизайнер заведён в другом городе — выберите дизайнера этого города'})
    if instance is None and has_designer is None:
        raise serializers.ValidationError({'has_designer': 'Укажите, есть ли у заказа дизайнер'})
    if has_designer and designer is None:
        raise serializers.ValidationError({'designer': 'Выберите дизайнера или заведите на него карточку'})
    if has_designer is False:
        attrs['designer'] = None
    if attrs.get('payment_month'):
        attrs['payment_month'] = attrs['payment_month'].replace(day=1)
    return attrs


class OrderSalesFieldsSerializer(serializers.ModelSerializer):
    """Проверка полей продаж там, где заказ создаётся не через OrderCreateSerializer (из КП)."""

    class Meta:
        model = Order
        fields = ORDER_SALES_FIELDS

    def validate(self, attrs):
        return validate_order_sales_fields(attrs, self.instance, salon=self.context.get('salon'))


class OrderListSerializer(serializers.ModelSerializer):
    manager = OrderManagerSerializer(read_only=True)
    salon_name = serializers.CharField(source='salon.name', read_only=True)
    status_display = serializers.CharField(source='get_status_display_for_ui', read_only=True)
    status_before_installation = serializers.CharField(read_only=True)
    last_activity_kind_display = serializers.CharField(source='get_last_activity_kind_display', read_only=True)
    is_overdue = serializers.SerializerMethodField()
    measurement_date = serializers.SerializerMethodField()
    measurement_end = serializers.SerializerMethodField()
    service_manager_name = serializers.SerializerMethodField()
    designer = DesignerSerializer(read_only=True)

    class Meta:
        model = Order
        fields = [
            'id', 'created_at', 'updated_at', 'manager', 'salon', 'salon_name',
            'kp_number', 'kp_date', 'client_name', 'contact_phone', 'address',
            'status', 'status_display', 'status_before_installation', 'is_overdue',
            'measurement_date', 'measurement_end', 'service_manager_name',
            # Для папки «Выплаты дизайнерам»
            'has_designer', 'designer', 'designer_paid_amount', 'designer_paid_at',
            'last_activity_at', 'last_activity_kind', 'last_activity_kind_display',
        ]

    def _measurement(self, obj):
        """Замер заказа или None: заявки может не быть, замера по заявке — тоже."""
        request = getattr(obj, 'measurement_request', None)
        return getattr(request, 'measurement', None) if request is not None else None

    def get_measurement_date(self, obj):
        """Назначенное время выезда — списку папок «Сегодня/Завтра замер»."""
        measurement = self._measurement(obj)
        return measurement.measurement_date if measurement else None

    def get_measurement_end(self, obj):
        measurement = self._measurement(obj)
        return measurement.measurement_end if measurement else None

    def get_service_manager_name(self, obj):
        measurement = self._measurement(obj)
        sm = measurement.service_manager if measurement else None
        if not sm:
            return None
        return f'{sm.first_name} {sm.last_name}'.strip() or sm.username

    def get_is_overdue(self, obj):
        """
        Просрочка по замеру. Если замер признан неактуальным, её нет: работать
        по заявке уже не нужно, а статус остаётся как след истории.
        """
        if obj.status not in OVERDUE_STATUSES:
            return False
        request = getattr(obj, 'measurement_request', None)
        return not (request is not None and request.is_irrelevant)


def measurement_brief(m):
    """Короткая карточка замера для списка замеров заказа."""
    sm = m.service_manager
    return {
        'id': m.id,
        'previous_id': m.previous_id,
        'measurement_date': m.measurement_date,
        'measurement_end': m.measurement_end,
        'is_done': m.is_done,
        'done_at': m.done_at,
        'is_processed': m.is_processed,
        'repeat_reason': m.repeat_reason,
        'service_manager_name': (f'{sm.first_name} {sm.last_name}'.strip() or sm.username) if sm else None,
    }


class OrderDetailSerializer(serializers.ModelSerializer):
    manager = OrderManagerSerializer(read_only=True)
    salon = SalonSerializer(read_only=True)
    items = OrderItemSerializer(many=True, read_only=True)
    addons = OrderAddonSerializer(many=True, read_only=True)
    attachments = serializers.SerializerMethodField()
    status_display = serializers.CharField(source='get_status_display_for_ui', read_only=True)
    status_before_installation = serializers.CharField(read_only=True)
    commercial_offer_url = serializers.SerializerMethodField()
    last_activity_kind_display = serializers.CharField(source='get_last_activity_kind_display', read_only=True)
    lift_impossible_warning = serializers.SerializerMethodField()
    is_overdue = serializers.SerializerMethodField()
    designer = DesignerSerializer(read_only=True)
    order_probability_display = serializers.CharField(source='get_order_probability_display', read_only=True)
    designer_paid_by_name = serializers.SerializerMethodField()
    # Все замеры заказа по порядку (повторный замер — отдельный замер рядом)
    measurements = serializers.SerializerMethodField()
    # Замер, по которому связываются позиции с проёмами: выбранный или последний
    link_measurement_id = serializers.SerializerMethodField()

    class Meta:
        model = Order
        fields = [
            'id', 'created_at', 'updated_at', 'manager', 'salon',
            'measurements', 'link_measurement_id',
            *ORDER_SALES_FIELDS, 'order_probability_display',
            'designer_paid_amount', 'designer_paid_at', 'designer_paid_by_name',
            'kp_number', 'kp_date', 'client_name', 'contact_phone', 'address',
            'lift_available', 'stairs_available', 'carry_to_entrance', 'floor_number',
            'floor_readiness', 'comment',
            'goods_amount', 'glass_amount', 'products_amount', 'services_amount',
            'total_amount', 'discount_amount', 'total_with_discount',
            'status', 'status_display', 'status_before_installation', 'refusal', 'commercial_offer_url', 'items', 'addons',
            'attachments',
            'production_start_date', 'production_deadline', 'is_overdue',
            'last_activity_at', 'last_activity_kind', 'last_activity_kind_display',
            'lift_impossible_warning',
            'installation_not_needed_at',
        ]

    def get_is_overdue(self, obj):
        """
        Просрочка по замеру. Если замер признан неактуальным, её нет: работать
        по заявке уже не нужно, а статус остаётся как след истории.
        """
        if obj.status not in OVERDUE_STATUSES:
            return False
        request = getattr(obj, 'measurement_request', None)
        return not (request is not None and request.is_irrelevant)

    def get_measurements(self, obj):
        return [measurement_brief(m) for m in obj.measurements().select_related('service_manager')]

    def get_link_measurement_id(self, obj):
        m = obj.measurement_for_linking()
        return m.id if m else None

    def get_designer_paid_by_name(self, obj):
        u = obj.designer_paid_by
        if not u:
            return None
        return f'{u.first_name} {u.last_name}'.strip() or u.username

    def get_attachments(self, obj):
        qs = obj.attachments.filter(order_item__isnull=True)
        return OrderAttachmentSerializer(qs, many=True, context=self.context).data

    def get_lift_impossible_warning(self, obj):
        """Если подъем невозможен ни на лифте, ни по лестнице — выводим предупреждение."""
        if obj.lift_available is False and obj.stairs_available is False:
            return 'При данных размерах подъем невозможен.'
        return None

    def get_commercial_offer_url(self, obj):
        if obj.commercial_offer:
            return obj.commercial_offer.url
        return None


class OrderRefusalSerializer(serializers.Serializer):
    reason = serializers.ChoiceField(choices=['bought_elsewhere', 'postponed', 'other'])
    store = serializers.CharField(required=False, allow_blank=True, max_length=500)
    purchase_reason = serializers.ChoiceField(
        choices=['price', 'lead_time', 'in_stock', 'color', 'model', 'service', 'other'], required=False,
    )
    detail = serializers.CharField(required=False, allow_blank=True, max_length=1000)

    def validate(self, attrs):
        reason = attrs.get('reason')
        if not reason:
            raise serializers.ValidationError('Укажите причину отказа от заказа.')
        result = {'reason': reason}
        if reason == 'bought_elsewhere':
            if not attrs.get('store'):
                raise serializers.ValidationError('Укажите, где клиент купил.')
            if not attrs.get('purchase_reason'):
                raise serializers.ValidationError('Укажите, почему клиент купил в другом месте.')
            result.update(store=attrs['store'], purchase_reason=attrs['purchase_reason'])
        if reason == 'other' or result.get('purchase_reason') == 'other':
            if not attrs.get('detail'):
                raise serializers.ValidationError('Опишите причину отказа.')
            result['detail'] = attrs['detail']
        return result


def validated_refusal(data):
    if not data:
        raise serializers.ValidationError({'detail': 'Укажите причину отказа от заказа.'})
    serializer = OrderRefusalSerializer(data=data)
    serializer.is_valid(raise_exception=True)
    return serializer.validated_data


class OrderCreateSerializer(serializers.ModelSerializer):
    refusal = OrderRefusalSerializer(required=False, write_only=True)
    items = OrderItemWriteSerializer(many=True, required=False)
    addons = OrderAddonWriteSerializer(many=True, required=False)
    next_action_text = serializers.CharField(write_only=True, required=False, allow_blank=True)
    next_action_due_at = serializers.DateTimeField(write_only=True, required=False, allow_null=True)

    # При создании ответственным становится автор заказа.
    def get_fields(self):
        fields = super().get_fields()
        if self.instance is not None:
            fields['manual_order_amount'].read_only = True
            fields['manager'] = serializers.PrimaryKeyRelatedField(queryset=User.objects.all(), required=False)
        return fields

    class Meta:
        model = Order
        fields = [
            # id — только для ответа: по нему форма создания открывает новый заказ
            'id', 'manual_order_amount', 'refusal',
            'salon', 'kp_number', 'kp_date', 'client_name', 'contact_phone',
            'address', 'lift_available', 'stairs_available', 'carry_to_entrance',
            'floor_number', 'floor_readiness',
            'comment', 'status', 'items', 'addons',
            'production_start_date', 'production_deadline',
            'next_action_text', 'next_action_due_at',
            *ORDER_SALES_FIELDS,
        ]

        extra_kwargs = {'manual_order_amount': {'min_value': 0}}

    def validate(self, attrs):
        attrs = validate_order_sales_fields(attrs, self.instance)
        target = attrs.get('status')
        if target == 'cancelled' and (self.instance is None or self.instance.status != 'cancelled'):
            if not attrs.get('refusal'):
                raise serializers.ValidationError({'detail': 'Укажите причину отказа от заказа.'})
            attrs['status_before_installation'] = ''
        elif self.instance and self.instance.status == 'cancelled' and target and target != 'cancelled':
            attrs['refusal'] = {}
        elif 'refusal' in attrs and (target or getattr(self.instance, 'status', None)) != 'cancelled':
            raise serializers.ValidationError({'detail': 'Причина отказа указывается для неактуального заказа.'})
        # При CREATE — «следующее действие» обязательно
        if self.instance is None:
            if not (attrs.get('next_action_text') or '').strip():
                raise serializers.ValidationError({
                    'next_action_text': 'Укажите следующее действие по заказу',
                })
            if not attrs.get('next_action_due_at'):
                raise serializers.ValidationError({
                    'next_action_due_at': 'Укажите срок следующего действия',
                })
        return attrs

    def create(self, validated_data):
        items_data = validated_data.pop('items', [])
        addons_data = validated_data.pop('addons', [])
        next_action_text = (validated_data.pop('next_action_text', '') or '').strip()
        next_action_due = validated_data.pop('next_action_due_at', None)
        validated_data['manager'] = self.context['request'].user
        validated_data['last_activity_at'] = timezone.now()
        validated_data['last_activity_kind'] = ActivityKind.CREATED
        order = Order.objects.create(**validated_data)
        for idx, item_data in enumerate(items_data):
            # position задаём порядком в списке; убираем возможный дубль из payload,
            # иначе create() упадёт с "multiple values for keyword argument 'position'".
            item_data.pop('position', None)
            item_data.pop('id', None)
            OrderItem.objects.create(order=order, position=idx, **item_data)
        for idx, addon_data in enumerate(addons_data):
            addon_data.setdefault('position', idx)
            OrderAddon.objects.create(order=order, **addon_data)
        if next_action_text and next_action_due:
            OrderActionReminder.objects.create(
                order=order,
                action_text=next_action_text[:500],
                due_at=next_action_due,
                created_by=self.context['request'].user,
            )
        return order

    def update(self, instance, validated_data):
        items_data = validated_data.pop('items', None)
        addons_data = validated_data.pop('addons', None)
        old_status = instance.status
        # Всё обновление — в одной транзакции: позиции удаляются и пересоздаются,
        # и если пересоздание упадёт, удаление откатится. Иначе при любой ошибке
        # заказ остаётся без позиций КП.
        with transaction.atomic():
            for attr, value in validated_data.items():
                setattr(instance, attr, value)
            instance.last_activity_at = timezone.now()
            if 'status' in validated_data and validated_data['status'] != old_status:
                instance.last_activity_kind = ActivityKind.STATUS_CHANGED
            elif items_data is not None or addons_data is not None:
                instance.last_activity_kind = ActivityKind.ITEMS_CHANGED
            else:
                instance.last_activity_kind = ActivityKind.UPDATED
            instance.save()
            if items_data is not None:
                # Обновляем позиции «на месте» по id, сохраняя их первичные ключи.
                # Это критично: на OrderItem ссылается MeasurementOpening.order_item
                # (связки замера по проёмам). Удаление+пересоздание обнуляло бы эти
                # FK (SET_NULL) — связки и рекомендации слетали при каждом сохранении.
                existing = {i.id: i for i in instance.items.all()}
                seen_ids = set()
                for idx, item_data in enumerate(items_data):
                    item_data.pop('position', None)
                    item_id = item_data.pop('id', None)
                    if item_id and item_id in existing:
                        obj = existing[item_id]
                        for attr, value in item_data.items():
                            setattr(obj, attr, value)
                        obj.position = idx
                        obj.save()
                        seen_ids.add(item_id)
                    else:
                        OrderItem.objects.create(order=instance, position=idx, **item_data)
                # Удаляем только реально убранные менеджером позиции.
                for old_id, obj in existing.items():
                    if old_id not in seen_ids:
                        obj.delete()
            if addons_data is not None:
                instance.addons.all().delete()
                for idx, addon_data in enumerate(addons_data):
                    addon_data['position'] = idx
                    OrderAddon.objects.create(order=instance, **addon_data)
        return instance


class MeasurementRequestSerializer(serializers.ModelSerializer):
    payer_display = serializers.CharField(source='get_payer_display', read_only=True)
    opening_plan_url = serializers.SerializerMethodField()
    # Все файлы заявки: исторический opening_plan + дополнительные из MeasurementRequestFile
    files = serializers.SerializerMethodField()
    created_by_name = serializers.SerializerMethodField()

    irrelevant_requested_by_name = serializers.SerializerMethodField()

    class Meta:
        model = MeasurementRequest
        fields = [
            'id', 'order', 'contact_name', 'contact_position', 'contact_phone',
            'desired_date', 'payer', 'payer_display', 'opening_plan', 'opening_plan_url',
            'files',
            'comment', 'created_at', 'created_by', 'created_by_name',
            'is_irrelevant', 'irrelevant_requested_at', 'irrelevant_reason',
            'irrelevant_requested_by_name', 'irrelevant_confirmed_at',
        ]
        read_only_fields = [
            'id', 'created_at', 'created_by', 'order',
            'is_irrelevant', 'irrelevant_requested_at', 'irrelevant_reason',
            'irrelevant_requested_by_name', 'irrelevant_confirmed_at',
        ]
        extra_kwargs = {
            'opening_plan': {'write_only': True, 'required': False, 'allow_null': True},
        }

    def get_irrelevant_requested_by_name(self, obj):
        """Кто пометил замер неактуальным — менеджеру важно видеть автора."""
        user = obj.irrelevant_requested_by
        if not user:
            return ''
        return f'{user.first_name} {user.last_name}'.strip() or user.username

    def get_opening_plan_url(self, obj):
        if obj.opening_plan:
            return obj.opening_plan.url
        return None

    def get_files(self, obj):
        """Все файлы заявки одним списком — первым идёт исторический opening_plan."""
        def absolute(url):
            return url

        result = []
        if obj.opening_plan:
            result.append({
                # id=None → это поле заявки, а не строка MeasurementRequestFile
                'id': None,
                'url': absolute(obj.opening_plan.url),
                'name': obj.opening_plan.name.rsplit('/', 1)[-1],
            })
        for f in obj.files.all():
            result.append({
                'id': f.id,
                'url': absolute(f.file.url),
                'name': f.name or f.file.name.rsplit('/', 1)[-1],
            })
        return result

    def get_created_by_name(self, obj):
        if not obj.created_by:
            return None
        u = obj.created_by
        return f'{u.first_name} {u.last_name}'.strip() or u.username


class OrderActionReminderSerializer(serializers.ModelSerializer):
    created_by_name = serializers.SerializerMethodField()
    is_overdue = serializers.SerializerMethodField()

    def validate_order(self, order):
        actor = self.context['request'].user
        if actor.role == 'group_leader' and order.salon_id not in actor.managed_salon_ids():
            raise serializers.ValidationError('Выберите заказ закреплённого салона.')
        return order

    class Meta:
        model = OrderActionReminder
        fields = [
            'id', 'order', 'due_at', 'action_text', 'done', 'done_at',
            'created_at', 'created_by', 'created_by_name', 'notified', 'is_overdue',
        ]
        read_only_fields = ['id', 'created_at', 'created_by', 'done_at', 'notified']

    def get_created_by_name(self, obj):
        if not obj.created_by:
            return None
        u = obj.created_by
        return f'{u.first_name} {u.last_name}'.strip() or u.username

    def get_is_overdue(self, obj):
        if obj.done:
            return False
        return obj.due_at < timezone.now()


class OrderActivityLogSerializer(serializers.ModelSerializer):
    """Журнал событий заказа (Лист 6)."""
    kind_display = serializers.CharField(source='get_kind_display', read_only=True)
    actor_name = serializers.SerializerMethodField()

    class Meta:
        model = OrderActivityLog
        fields = [
            'id', 'order', 'kind', 'kind_display', 'actor', 'actor_name',
            'description', 'old_status', 'new_status', 'meta', 'created_at',
        ]
        read_only_fields = fields

    def get_actor_name(self, obj):
        if not obj.actor:
            return 'Система'
        u = obj.actor
        return f'{u.first_name} {u.last_name}'.strip() or u.username


class WorkshopAmountRangeSerializer(serializers.Serializer):
    amount_min = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=0, required=False)
    amount_max = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=0, required=False)

    def validate(self, attrs):
        if 'amount_min' in attrs and 'amount_max' in attrs and attrs['amount_min'] > attrs['amount_max']:
            raise serializers.ValidationError('Сумма «от» не может быть больше суммы «до».')
        return attrs


class WorkshopOrderSerializer(serializers.ModelSerializer):
    """Сериализатор для списка наработок (Workshop) — Лист 3 в ТЗ."""
    order_amount = serializers.DecimalField(max_digits=12, decimal_places=2, read_only=True, allow_null=True)
    manager = OrderManagerSerializer(read_only=True)
    salon_name = serializers.CharField(source='salon.name', read_only=True)
    status_display = serializers.CharField(source='get_status_display_for_ui', read_only=True)
    last_activity_kind_display = serializers.CharField(source='get_last_activity_kind_display', read_only=True)
    next_action_at = serializers.SerializerMethodField()
    next_action_text = serializers.SerializerMethodField()
    last_comment = serializers.SerializerMethodField()
    designer = DesignerSerializer(read_only=True)
    order_probability_display = serializers.CharField(source='get_order_probability_display', read_only=True)

    class Meta:
        model = Order
        fields = [
            'id', 'refusal', 'order_amount', 'created_at', 'client_name', 'address', 'status', 'status_display',
            'last_activity_at', 'last_activity_kind', 'last_activity_kind_display',
            'contact_phone', 'kp_number', 'manager', 'salon_name', 'comment',
            'next_action_at', 'next_action_text', 'last_comment',
            'has_designer', 'designer', 'payment_month',
            'order_probability', 'order_probability_display',
        ]

    def _next_reminder(self, obj):
        if obj.status in CLOSED_ORDER_STATUSES:
            return None
        return getattr(obj, '_next_reminder', None) or obj.action_reminders.filter(done=False).order_by('due_at').first()

    def get_next_action_at(self, obj):
        rem = self._next_reminder(obj)
        return rem.due_at if rem else None

    def get_next_action_text(self, obj):
        rem = self._next_reminder(obj)
        return rem.action_text if rem else ''

    def get_last_comment(self, obj):
        return obj.comment or ''


# ==================== Phase 3: Замер ====================

class MeasurementAttachmentSerializer(serializers.ModelSerializer):
    file_url = serializers.SerializerMethodField()

    class Meta:
        model = MeasurementAttachment
        fields = ['id', 'measurement', 'opening', 'file', 'file_url', 'name', 'created_at']
        read_only_fields = ['id', 'created_at', 'file_url']
        extra_kwargs = {'file': {'write_only': True}}

    def get_file_url(self, obj):
        if obj.file:
            return obj.file.url
        return None


def validate_opening_double_door(serializer, attrs):
    """
    Двустворчатой двери — только открывания A+C / B+D / B+D Inverso и рабочая
    створка; сдвижной — только вправо/влево; остальным дверям — только одиночные
    открывания, створки нет.
    Проверяем открывание, только когда его меняют: у старых проёмов могло
    остаться открывание из другого набора, и любая другая правка не должна падать.
    """
    instance = serializer.instance
    door_type = attrs.get('door_type', instance.door_type if instance else '')
    is_double = door_type == DoorType.DOUBLE
    is_sliding = door_type == DoorType.SLIDING
    opening = attrs.get('opening_type')
    opening_changed = 'opening_type' in attrs and (instance is None or opening != instance.opening_type)
    if opening_changed and opening:
        if is_double and opening not in DOUBLE_OPENING_TYPES:
            raise serializers.ValidationError({'opening_type': 'Для двустворчатой двери открывание: A+C, B+D или B+D Inverso'})
        if not is_double and opening in DOUBLE_OPENING_TYPES:
            raise serializers.ValidationError({'opening_type': 'Открывания A+C / B+D — только для двустворчатой двери'})
        if is_sliding and opening not in SLIDING_OPENING_TYPES:
            raise serializers.ValidationError({'opening_type': 'Для сдвижной двери открывание: вправо или влево'})
        if not is_sliding and opening in SLIDING_OPENING_TYPES:
            raise serializers.ValidationError({'opening_type': 'Открывание вправо/влево — только для сдвижной двери'})
    if not is_double:
        attrs['working_leaf'] = ''
    return attrs


def validate_opening_panels(serializer, attrs):
    """Галочка «Панели» — нужно целое количество от 1; без галочки количество не храним."""
    instance = serializer.instance
    has_panels = attrs.get('has_panels', instance.has_panels if instance else False)
    count = attrs['panels_count'] if 'panels_count' in attrs else (instance.panels_count if instance else None)
    if has_panels and not count:
        raise serializers.ValidationError({'panels_count': 'Укажите количество панелей'})
    if not has_panels:
        attrs['panels_count'] = None
    return attrs


class MeasurementOpeningSerializer(serializers.ModelSerializer):
    door_type_display = serializers.CharField(source='get_door_type_display', read_only=True)
    opening_type_display = serializers.CharField(source='get_opening_type_display', read_only=True)
    attachments = MeasurementAttachmentSerializer(many=True, read_only=True)
    inverso_warning = serializers.SerializerMethodField()
    recommendation_text = serializers.SerializerMethodField()
    # Необязателен при создании — если не передан, бэкенд проставит max(opening_number)+1
    opening_number = serializers.IntegerField(required=False)

    class Meta:
        model = MeasurementOpening
        fields = [
            'id', 'measurement', 'order_item', 'opening_number', 'room_name',
            'door_type', 'door_type_display',
            'actual_height', 'actual_width', 'actual_depth',
            'recommended_door_height', 'recommended_door_width',
            'recommended_door_width_parts', 'recommended_door_is_manual',
            'recommended_opening_height', 'recommended_opening_width',
            'opening_type', 'opening_type_display',
            'addon_width', 'addon_qty',
            'face_trim_qty', 'face_trim_comment',
            'back_trim_qty', 'back_trim_comment',
            'working_leaf',
            'has_panels', 'panels_count',
            'extra_hardware', 'threshold', 'notes',
            'attachments', 'inverso_warning', 'recommendation_text',
            'client_uid',
        ]
        read_only_fields = ['id', 'recommended_door_is_manual']
        extra_kwargs = {'client_uid': {'write_only': True, 'required': False}}

    def validate(self, attrs):
        attrs = validate_opening_double_door(self, super().validate(attrs))
        return validate_opening_panels(self, attrs)

    def get_inverso_warning(self, obj):
        from .recommendations import validate_inverso_warning, inverso_warning_text
        return inverso_warning_text() if validate_inverso_warning(obj.opening_type) else None

    def get_recommendation_text(self, obj):
        from .recommendations import build_recommendation_text
        return build_recommendation_text(
            obj.actual_height, obj.actual_width,
            obj.recommended_door_height, obj.recommended_door_width,
            obj.door_type,
            obj.recommended_opening_height, obj.recommended_opening_width,
        )


class MeasurementOpeningWriteSerializer(serializers.ModelSerializer):
    """Для PUT/PATCH массивом проёмов через MeasurementSerializer."""
    class Meta:
        model = MeasurementOpening
        fields = [
            'id', 'order_item', 'opening_number', 'room_name',
            'door_type',
            'actual_height', 'actual_width', 'actual_depth',
            'recommended_door_height', 'recommended_door_width',
            'recommended_door_width_parts',
            'recommended_opening_height', 'recommended_opening_width',
            'opening_type', 'addon_width', 'addon_qty',
            'face_trim_qty', 'face_trim_comment',
            'back_trim_qty', 'back_trim_comment',
            'working_leaf',
            'has_panels', 'panels_count',
            'extra_hardware', 'threshold', 'notes',
        ]

    def validate(self, attrs):
        attrs = validate_opening_double_door(self, super().validate(attrs))
        return validate_opening_panels(self, attrs)


def validate_measurement_window(start, end):
    if end and (not start or end <= start):
        raise serializers.ValidationError({'detail': 'Окончание интервала должно быть позже начала.'})


class MeasurementScheduleSerializer(serializers.Serializer):
    measurement_date = serializers.DateTimeField(allow_null=True, required=False)
    measurement_end = serializers.DateTimeField(allow_null=True, required=False)

    def validate(self, attrs):
        validate_measurement_window(attrs.get('measurement_date'), attrs.get('measurement_end'))
        return attrs


class MeasurementSerializer(serializers.ModelSerializer):
    """Полный сериализатор замера для CRUD."""
    openings = MeasurementOpeningSerializer(many=True, read_only=True)
    attachments = MeasurementAttachmentSerializer(many=True, read_only=True)
    service_manager_name = serializers.SerializerMethodField()
    order_id = serializers.IntegerField(source='request.order_id', read_only=True)
    client_name = serializers.CharField(source='request.order.client_name', read_only=True)
    address = serializers.CharField(source='request.order.address', read_only=True)
    contact_name = serializers.CharField(source='request.contact_name', read_only=True)
    contact_position = serializers.CharField(source='request.contact_position', read_only=True)
    contact_phone = serializers.CharField(source='request.contact_phone', read_only=True)
    # Комментарий менеджера из заявки: СМ должен видеть его прямо в замере,
    # иначе указания к выезду остаются только на странице заказа
    request_comment = serializers.CharField(source='request.comment', read_only=True, allow_blank=True)
    opening_plan_url = serializers.SerializerMethodField()
    signature_photo_url = serializers.SerializerMethodField()
    # Все фото подписанных бланков (их может быть несколько)
    signatures = serializers.SerializerMethodField()
    # Все файлы плана открывания из заявки (их может быть несколько)
    opening_plan_urls = serializers.SerializerMethodField()
    lift_required = serializers.SerializerMethodField()
    lift_impossible_warning = serializers.SerializerMethodField()
    order_status = serializers.CharField(source='request.order.status', read_only=True)
    order_attachments = serializers.SerializerMethodField()
    kp_number = serializers.CharField(source='request.order.kp_number', read_only=True)
    kp_date = serializers.DateField(source='request.order.kp_date', read_only=True)
    # Условия объекта (хранятся в заказе, заполняет СМ при замере)
    lift_available = serializers.BooleanField(source='request.order.lift_available', read_only=True, allow_null=True)
    stairs_available = serializers.BooleanField(source='request.order.stairs_available', read_only=True, allow_null=True)
    carry_to_entrance = serializers.BooleanField(source='request.order.carry_to_entrance', read_only=True, allow_null=True)
    floor_number = serializers.CharField(source='request.order.floor_number', read_only=True, allow_blank=True)
    floor_readiness = serializers.CharField(source='request.order.floor_readiness', read_only=True, allow_blank=True)

    irrelevant_requested_by_name = serializers.SerializerMethodField()
    # Повторные замеры: от какого замера этот и есть ли по заявке замер новее
    newer_measurement_id = serializers.SerializerMethodField()

    def validate(self, attrs):
        validate_measurement_window(
            attrs.get('measurement_date', getattr(self.instance, 'measurement_date', None)),
            attrs.get('measurement_end', getattr(self.instance, 'measurement_end', None)),
        )
        return attrs

    class Meta:
        model = Measurement
        fields = [
            'id', 'request', 'order_id', 'service_manager', 'service_manager_name',
            'measurement_date', 'measurement_end', 'signature_photo', 'signature_photo_url', 'signatures',
            'client_access_token', 'short_code', 'is_draft', 'draft_saved_at',
            'is_done', 'done_at', 'is_processed', 'processed_at', 'updated_after_done_at',
            'repeat_count', 'repeat_requested_at', 'repeat_reason',
            'is_irrelevant', 'irrelevant_requested_at', 'irrelevant_reason',
            'irrelevant_requested_by_name', 'irrelevant_confirmed_at',
            'created_at', 'updated_at', 'previous', 'newer_measurement_id',
            'openings', 'attachments', 'order_attachments',
            'client_name', 'address', 'contact_name', 'contact_position', 'contact_phone',
            'request_comment',
            'opening_plan_url', 'opening_plan_urls',
            'lift_required', 'lift_impossible_warning', 'order_status',
            'lift_available', 'stairs_available', 'carry_to_entrance', 'floor_number', 'floor_readiness',
            'kp_number', 'kp_date',
            'distance_payment', 'distance_km', 'paid_on_site',
        ]
        read_only_fields = [
            'previous',
            'id', 'created_at', 'updated_at', 'is_done', 'done_at',
            # Удалённость и оплата на месте меняются только через set_site_conditions
            'distance_payment', 'distance_km', 'paid_on_site',
            'is_draft', 'draft_saved_at',
            'is_processed', 'processed_at', 'client_access_token', 'short_code',
            'updated_after_done_at',
            'repeat_count', 'repeat_requested_at', 'repeat_reason',
            'is_irrelevant', 'irrelevant_requested_at', 'irrelevant_reason',
            'irrelevant_confirmed_at', 'irrelevant_requested_by_name',
            'service_manager',
        ]
        extra_kwargs = {'signature_photo': {'write_only': True, 'required': False}}

    def get_newer_measurement_id(self, obj):
        """Номер текущего замера заявки, если он не этот (назначен повторный)."""
        current = obj.request.measurement if obj.request_id else None
        return current.id if current is not None and current.id != obj.id else None

    def get_service_manager_name(self, obj):
        u = obj.service_manager
        if not u:
            return None
        return f'{u.first_name} {u.last_name}'.strip() or u.username

    def get_opening_plan_url(self, obj):
        plan = obj.request.opening_plan if obj.request else None
        if plan:
            return plan.url
        return None

    def get_opening_plan_urls(self, obj):
        """Все файлы заявки (план открывания мог быть приложен несколькими файлами)."""
        request = self.context.get('request')
        req = obj.request
        if not req:
            return []
        result = []
        if req.opening_plan:
            url = req.opening_plan.url
            result.append({
                'url': url,
                'name': req.opening_plan.name.rsplit('/', 1)[-1],
            })
        for f in req.files.all():
            url = f.file.url
            result.append({
                'url': url,
                'name': f.name or f.file.name.rsplit('/', 1)[-1],
            })
        return result

    def get_signature_photo_url(self, obj):
        # Первое фото — для старых клиентов (офлайн-кеш, старый бандл)
        first = next(iter(obj.signatures.all()), None)
        return first.file.url if first else None

    def get_signatures(self, obj):
        return [
            {'id': s.id, 'url': s.file.url, 'created_at': s.created_at}
            for s in obj.signatures.all()
        ]

    def get_lift_required(self, obj):
        from .recommendations import validate_lift_required
        ops = list(obj.openings.values(
            'actual_height', 'recommended_door_height',
        ))
        return validate_lift_required(ops)

    def get_lift_impossible_warning(self, obj):
        from .recommendations import lift_impossible_warning
        order = obj.request.order if obj.request else None
        if not order:
            return None
        return lift_impossible_warning(order.lift_available, order.stairs_available)

    def get_order_attachments(self, obj):
        order = obj.request.order if obj.request else None
        if not order:
            return []
        atts = order.attachments.select_related('order_item').all()
        return OrderAttachmentSerializer(atts, many=True, context=self.context).data


    def get_irrelevant_requested_by_name(self, obj):
        """Кто пометил замер неактуальным — менеджеру важно видеть автора."""
        user = obj.request.irrelevant_requested_by
        if not user:
            return ''
        return f'{user.first_name} {user.last_name}'.strip() or user.username

class MeasurementListSerializer(serializers.ModelSerializer):
    """Краткий сериализатор для списка замеров."""
    order_id = serializers.IntegerField(source='request.order_id', read_only=True)
    client_name = serializers.CharField(source='request.order.client_name', read_only=True)
    address = serializers.CharField(source='request.order.address', read_only=True)
    contact_name = serializers.CharField(source='request.contact_name', read_only=True)
    contact_position = serializers.CharField(source='request.contact_position', read_only=True)
    contact_phone = serializers.CharField(source='request.contact_phone', read_only=True)
    desired_date = serializers.DateField(source='request.desired_date', read_only=True)
    payer_display = serializers.CharField(source='request.get_payer_display', read_only=True)
    service_manager_name = serializers.SerializerMethodField()
    order_status = serializers.CharField(source='request.order.status', read_only=True)
    order_status_display = serializers.CharField(source='request.order.get_status_display_for_ui', read_only=True)
    manager_name = serializers.SerializerMethodField()

    class Meta:
        model = Measurement
        fields = [
            'id', 'order_id', 'client_name', 'address',
            'contact_name', 'contact_position', 'contact_phone',
            'desired_date', 'payer_display',
            'measurement_date', 'measurement_end', 'is_draft', 'is_done', 'done_at', 'is_processed', 'processed_at',
            'updated_after_done_at',
            'is_irrelevant', 'irrelevant_requested_at',
            'repeat_count', 'previous',
            'service_manager', 'service_manager_name',
            'order_status', 'order_status_display', 'manager_name', 'created_at',
        ]

    def get_service_manager_name(self, obj):
        u = obj.service_manager
        if not u:
            return None
        return f'{u.first_name} {u.last_name}'.strip() or u.username

    def get_manager_name(self, obj):
        m = obj.request.order.manager if obj.request else None
        if not m:
            return None
        return f'{m.first_name} {m.last_name}'.strip() or m.username


class PendingMeasurementRequestListSerializer(serializers.ModelSerializer):
    """
    Строка списка замеров для заявки, по которой замер ещё НЕ создан.
    Даёт ту же форму, что MeasurementListSerializer, чтобы попасть в общий список
    «Назначить замер»: у СМ видны заявки, которые нужно взять в работу.
    id = null, is_request_only = true — фронт ведёт такую строку в заказ.
    """
    id = serializers.SerializerMethodField()
    is_request_only = serializers.SerializerMethodField()
    request_id = serializers.IntegerField(source='id', read_only=True)
    order_id = serializers.IntegerField(read_only=True)
    client_name = serializers.CharField(source='order.client_name', read_only=True)
    address = serializers.CharField(source='order.address', read_only=True)
    payer_display = serializers.CharField(source='get_payer_display', read_only=True)
    order_status = serializers.CharField(source='order.status', read_only=True)
    order_status_display = serializers.CharField(source='order.get_status_display_for_ui', read_only=True)
    manager_name = serializers.SerializerMethodField()
    # Поля замера, которых у заявки нет — отдаём пустыми, чтобы форма списка не падала
    measurement_date = serializers.SerializerMethodField()
    is_draft = serializers.SerializerMethodField()
    is_done = serializers.SerializerMethodField()
    is_processed = serializers.SerializerMethodField()
    done_at = serializers.SerializerMethodField()
    processed_at = serializers.SerializerMethodField()
    repeat_count = serializers.SerializerMethodField()
    service_manager = serializers.SerializerMethodField()
    service_manager_name = serializers.SerializerMethodField()

    class Meta:
        model = MeasurementRequest
        fields = [
            'id', 'request_id', 'is_request_only', 'order_id', 'client_name', 'address',
            'contact_name', 'contact_position', 'contact_phone',
            'desired_date', 'payer_display',
            'measurement_date', 'is_draft', 'is_done', 'done_at', 'is_processed', 'processed_at',
            'is_irrelevant', 'irrelevant_requested_at',
            'repeat_count',
            'service_manager', 'service_manager_name',
            'order_status', 'order_status_display', 'manager_name', 'created_at',
        ]

    def get_id(self, obj):
        return None

    def get_is_request_only(self, obj):
        return True

    def get_measurement_date(self, obj):
        return None

    def get_is_draft(self, obj):
        return False

    def get_is_done(self, obj):
        return False

    def get_is_processed(self, obj):
        return False

    def get_done_at(self, obj):
        return None

    def get_processed_at(self, obj):
        return None

    def get_repeat_count(self, obj):
        return 0

    def get_service_manager(self, obj):
        return None

    def get_service_manager_name(self, obj):
        return None

    def get_manager_name(self, obj):
        m = obj.order.manager if obj.order_id else None
        if not m:
            return None
        return f'{m.first_name} {m.last_name}'.strip() or m.username


# ==================== Красивое КП ====================


class OfferTextPresetSerializer(serializers.ModelSerializer):
    class Meta:
        model = OfferTextPreset
        fields = ['id', 'name', 'is_default', 'header_text', 'included_text', 'features_text']


class PrettyOfferAttachmentSerializer(serializers.ModelSerializer):
    image_url = serializers.SerializerMethodField()

    class Meta:
        model = PrettyOfferAttachment
        fields = ['id', 'offer', 'offer_item', 'image', 'image_url', 'caption', 'position']
        extra_kwargs = {'image': {'write_only': True}}

    def get_image_url(self, obj):
        if not obj.image:
            return None
        return obj.image.url


class PrettyOfferItemAddonSerializer(serializers.ModelSerializer):
    """
    Позиция комплектации проёма: что за позиция заказа и сколько её здесь.

    Данные самой позиции отдаём рядом — редактору иначе пришлось бы сшивать
    их с заказом самому, а он и так показывает проёмы по одному.
    """
    kind_display = serializers.CharField(source='addon.get_kind_display', read_only=True)
    name = serializers.CharField(source='addon.name', read_only=True)
    size = serializers.CharField(source='addon.size', read_only=True)
    # Количество по заказу целиком — чтобы менеджер видел, из чего раскладывает.
    order_quantity = serializers.DecimalField(
        source='addon.quantity', max_digits=10, decimal_places=2, read_only=True,
    )

    class Meta:
        model = PrettyOfferItemAddon
        fields = [
            'id', 'addon', 'quantity', 'position',
            'kind_display', 'name', 'size', 'order_quantity',
        ]
        read_only_fields = ['id']

    def validate_quantity(self, value):
        if value <= 0:
            raise serializers.ValidationError('Количество должно быть больше нуля.')
        return value


class PrettyOfferItemSerializer(serializers.ModelSerializer):
    """Проём красивого КП: что распознали и что менеджер поправил."""
    opening_number = serializers.IntegerField(source='order_item.opening_number', read_only=True)
    room_name = serializers.CharField(source='order_item.room_name', read_only=True)
    model_name = serializers.CharField(source='order_item.model_name', read_only=True)
    door_height = serializers.IntegerField(source='order_item.door_height', read_only=True)
    door_width = serializers.IntegerField(source='order_item.door_width', read_only=True)
    opening_type_display = serializers.CharField(
        source='order_item.get_opening_type_display', read_only=True,
    )
    amount = serializers.DecimalField(
        source='order_item.amount', max_digits=12, decimal_places=2, read_only=True,
    )
    # Стоимость комплекта: полотно + отмеченные позиции × количество — она и идёт на слайд
    kit_amount = serializers.SerializerMethodField()
    front_image_detail = DoorImageSerializer(source='front_image', read_only=True)
    back_image_detail = DoorImageSerializer(source='back_image', read_only=True)
    front_image_url = serializers.SerializerMethodField()
    back_image_url = serializers.SerializerMethodField()
    needs_clarification = serializers.BooleanField(read_only=True)
    attachments = PrettyOfferAttachmentSerializer(many=True, read_only=True)
    addons = PrettyOfferItemAddonSerializer(source='item_addons', many=True, required=False)

    class Meta:
        model = PrettyOfferItem
        fields = [
            'id', 'offer', 'order_item', 'opening_number', 'room_name', 'model_name',
            'door_height', 'door_width', 'opening_type_display', 'amount', 'kit_amount',
            'description', 'addons', 'preset', 'two_sided',
            'front_image', 'back_image', 'front_image_detail', 'back_image_detail',
            'front_custom_image', 'back_custom_image',
            'front_image_url', 'back_image_url',
            'needs_clarification', 'attachments', 'position',
        ]
        read_only_fields = ['offer', 'order_item']
        extra_kwargs = {
            'front_custom_image': {'write_only': True},
            'back_custom_image': {'write_only': True},
        }

    def get_kit_amount(self, obj):
        value = obj.kit_amount()
        return f'{value:.2f}' if value is not None else None

    def validate_addons(self, rows):
        """
        Комплектовать проём можно только сопутствующими позициями его же
        заказа: список приходит с фронта, и чужой id в нём означал бы утечку
        позиций соседнего заказа в клиентское КП. Дважды одну позицию тоже не
        берём — в базе на это стоит ограничение, но отвечать на него ошибкой
        базы, а не внятным текстом, нечестно.
        """
        if self.instance is None:
            return rows

        order_id = self.instance.offer.order_id
        alien = [row['addon'].pk for row in rows if row['addon'].order_id != order_id]
        if alien:
            raise serializers.ValidationError(
                'Позиции не из этого заказа: ' + ', '.join(str(pk) for pk in alien)
            )

        ids = [row['addon'].pk for row in rows]
        if len(ids) != len(set(ids)):
            raise serializers.ValidationError('Одна и та же позиция выбрана дважды.')
        return rows

    @staticmethod
    def _keep_one_image_per_side(validated_data):
        """
        У стороны полотна одна картинка: выбрали из каталога — своя снимается,
        загрузили свою — снимается каталожная.

        Без этого выбор из каталога молча ничего не менял: своя картинка в
        `PrettyOfferItem._side_image_url` идёт первой, и на слайде оставалась
        она, хотя каталожная уже сохранилась.

        Редактор шлёт что-то одно, но если придут обе сразу, выигрывает
        загруженный файл: его только что выбрали в проводнике, это намерение
        свежее ссылки на каталог.
        """
        for side in ('front', 'back'):
            catalog, custom = f'{side}_image', f'{side}_custom_image'
            if validated_data.get(custom):
                validated_data[catalog] = None
            elif validated_data.get(catalog) is not None:
                # Пустая строка, а не None: колонка ImageField не nullable.
                validated_data[custom] = ''

    def update(self, instance, validated_data):
        """
        Список позиций переписываем целиком: он короткий, а частичная правка
        заставила бы фронт следить за id самих связей.
        """
        self._keep_one_image_per_side(validated_data)
        rows = validated_data.pop('item_addons', None)
        instance = super().update(instance, validated_data)

        if rows is not None:
            instance.item_addons.all().delete()
            PrettyOfferItemAddon.objects.bulk_create([
                PrettyOfferItemAddon(
                    offer_item=instance,
                    addon=row['addon'],
                    quantity=row.get('quantity') or 1,
                    position=position,
                )
                for position, row in enumerate(rows)
            ])
        return instance

    def _absolute(self, url):
        return url or None

    def get_front_image_url(self, obj):
        return self._absolute(obj.front_image_url)

    def get_back_image_url(self, obj):
        return self._absolute(obj.back_image_url)


class PrettyOfferSerializer(serializers.ModelSerializer):
    """
    Красивое КП целиком. Суммы отдаём двумя наборами: `totals` — то, что
    попадёт в PDF (правка менеджера либо посчитанное из заказа), а поля
    `*_override` — собственно правки, чтобы фронт видел, где ручное значение.
    """
    items = PrettyOfferItemSerializer(many=True, read_only=True)
    attachments = serializers.SerializerMethodField()
    totals = serializers.SerializerMethodField()
    needs_clarification_count = serializers.SerializerMethodField()

    class Meta:
        model = PrettyOffer
        fields = [
            'id', 'order', 'preset', 'comment',
            'goods_amount_override', 'services_amount_override',
            'total_amount_override', 'total_with_discount_override',
            'totals', 'items', 'attachments', 'needs_clarification_count',
            'created_at', 'updated_at',
        ]
        read_only_fields = ['order', 'created_at', 'updated_at']

    def get_attachments(self, obj):
        """Только общие картинки КП — по проёмам они лежат внутри проёмов."""
        qs = obj.attachments.filter(offer_item__isnull=True)
        return PrettyOfferAttachmentSerializer(qs, many=True, context=self.context).data

    def get_totals(self, obj):
        amounts = obj.source_totals()
        totals = obj.resolved_totals(amounts=amounts)
        totals['source_total_amount'] = amounts['total_amount']
        return {key: str(value) if value is not None else None for key, value in totals.items()}

    def get_needs_clarification_count(self, obj):
        return sum(1 for item in obj.items.all() if item.needs_clarification)
