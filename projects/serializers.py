from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied
from django.contrib.auth import get_user_model
from django.db import transaction
from .access import in_manager_salon
from .models import (
    Complaint,
    DefectiveProduct,
    ComplaintAttachment,
    ComplaintComment,
    ShippingRegistry,
    ReturnRegistry,
    Notification,
    ProductionSite,
    ComplaintReason,
    ComplaintStatus,
    ComplaintType,
)
from users.serializers import UserSerializer, CitySerializer
from orders.models import Order

User = get_user_model()


def validate_installer_payment(paid):
    if paid is None:
        raise serializers.ValidationError({'detail': 'Укажите, оплачивается ли работа монтажника.'})
    return paid


def validate_installer_assignment(serializer, user, field='installer_assigned'):
    actor = getattr(serializer.context.get('request'), 'user', None)
    current_id = getattr(serializer.instance, f'{field}_id', None)
    if actor and not actor.can_assign_complaint_installer and getattr(user, 'pk', None) != current_id:
        raise PermissionDenied('Назначать и менять монтажника может только сервис-менеджер.')
    return keep_or_active(serializer, user, field)


def keep_or_active(serializer, user, attr):
    """
    Отключённого (уволенного) сотрудника можно оставить в записи, как был,
    но нельзя выбрать заново.
    """
    if user is not None and not user.is_active and getattr(serializer.instance, f'{attr}_id', None) != user.pk:
        raise serializers.ValidationError('Сотрудник отключён — выберите другого.')
    if user is not None and getattr(user, 'measurements_only', False):
        raise serializers.ValidationError('Этот сервис-менеджер работает только с замерами.')
    return user


def validate_complaint_manager(serializer, manager):
    manager = keep_or_active(serializer, manager, 'manager')
    request = serializer.context.get('request')
    actor = getattr(request, 'user', None)
    current_manager_id = getattr(serializer.instance, 'manager_id', None)
    if actor and actor.role == 'group_leader' and manager.pk != current_manager_id:
        if manager.pk != actor.pk and manager.salon_id not in actor.managed_salon_ids():
            raise serializers.ValidationError('Выберите менеджера закреплённого салона.')
    if (actor and actor.combines_service_roles and manager.pk != current_manager_id
            and not in_manager_salon(actor, manager)):
        raise serializers.ValidationError('Выберите менеджера своего салона.')
    return manager


class ProductionSiteSerializer(serializers.ModelSerializer):
    """Сериализатор для производственных площадок"""
    
    class Meta:
        model = ProductionSite
        fields = ['id', 'name', 'address', 'is_active', 'created_at']
        read_only_fields = ['id', 'created_at']


class ComplaintReasonSerializer(serializers.ModelSerializer):
    """Сериализатор для причин рекламаций"""
    
    class Meta:
        model = ComplaintReason
        fields = ['id', 'name', 'description', 'is_active', 'order', 'created_at']
        read_only_fields = ['id', 'created_at']


class DefectiveProductSerializer(serializers.ModelSerializer):
    """Сериализатор для бракованных изделий"""
    
    class Meta:
        model = DefectiveProduct
        fields = [
            'id',
            'complaint',
            'product_name',
            'size',
            'opening_type',
            'problem_description',
            'order',
        ]
        read_only_fields = ['id']

class ComplaintProductCreateSerializer(DefectiveProductSerializer):
    class Meta(DefectiveProductSerializer.Meta):
        fields = ['product_name', 'size', 'opening_type', 'problem_description', 'order']


class ComplaintAttachmentSerializer(serializers.ModelSerializer):
    """Сериализатор для вложений рекламаций"""
    file_url = serializers.SerializerMethodField()
    file_size = serializers.SerializerMethodField()
    
    class Meta:
        model = ComplaintAttachment
        fields = [
            'id',
            'complaint',
            'file',
            'file_url',
            'file_size',
            'attachment_type',
            'description',
            'uploaded_at',
        ]
        read_only_fields = ['id', 'uploaded_at']
    
    def get_file_url(self, obj):
        """Возвращает URL файла"""
        if obj.file:
            request = self.context.get('request')
            if request:
                return request.build_absolute_uri(obj.file.url)
            return obj.file.url
        return None
    
    def get_file_size(self, obj):
        """Возвращает размер файла"""
        return obj.file_size


class ComplaintCommentSerializer(serializers.ModelSerializer):
    """Сериализатор для комментариев к рекламациям"""
    author = UserSerializer(read_only=True)
    author_id = serializers.PrimaryKeyRelatedField(
        queryset=User.objects.all(),
        source='author',
        write_only=True
    )
    
    class Meta:
        model = ComplaintComment
        fields = [
            'id',
            'complaint',
            'author',
            'author_id',
            'text',
            'created_at',
        ]
        read_only_fields = ['id', 'created_at']


class ComplaintScheduleSerializer(serializers.ModelSerializer):
    installation_assignments = serializers.SerializerMethodField()
    installation_window_text = serializers.CharField(read_only=True)

    def get_installation_assignments(self, obj):
        return [
            {'installer_id': user.pk, 'name': user.get_full_name() or user.username,
             'date_from': start.isoformat(), 'date_to': end.isoformat()}
            for user, start, end in obj.installer_periods()
        ]


class ComplaintListSerializer(ComplaintScheduleSerializer):
    """Упрощенный сериализатор для списка рекламаций"""
    initiator = UserSerializer(read_only=True)
    recipient = UserSerializer(read_only=True)
    manager = UserSerializer(read_only=True)
    production_site = ProductionSiteSerializer(read_only=True)
    reason = ComplaintReasonSerializer(read_only=True)
    installer_assigned = UserSerializer(read_only=True)
    status_display = serializers.CharField(source='get_status_display', read_only=True)
    complaint_type_display = serializers.CharField(source='get_complaint_type_display', read_only=True)
    
    class Meta:
        model = Complaint
        fields = [
            'id',
            'order_number',
            'client_name',
            'address',
            'contact_person',
            'contact_phone',
            'status',
            'status_display',
            'complaint_type',
            'complaint_type_display',
            'initiator',
            'recipient',
            'manager',
            'production_site',
            'reason',
            'installer_assigned', 'installation_assignments', 'installation_dates_only', 'installation_window_text',
            'created_at',
            'updated_at',
            'planned_installation_date',
            'planned_installation_end',
            'planned_shipping_date',
            'production_deadline',
            'moscow_service_deadline',
            'production_review_deadline',
        ]


class ComplaintDetailSerializer(ComplaintScheduleSerializer):
    installer_order_documents = serializers.SerializerMethodField()

    def get_installer_order_documents(self, obj):
        user = getattr(self.context.get('request'), 'user', None)
        if not obj.source_order_id or not user or user.role != 'installer':
            return []
        if obj.installer_assigned_id != user.pk and not obj.additional_visits.filter(installer=user).exists():
            return []
        from installations.models import InstallationFileKind, InstallationFile
        from installations.serializers import order_documents

        order = obj.source_order
        docs = order_documents(order)
        kinds = (
            InstallationFileKind.MEASUREMENT_BLANK, InstallationFileKind.FINAL_KP,
            InstallationFileKind.INSTALLATION_KP, InstallationFileKind.DRAWINGS, InstallationFileKind.EXTRA,
        )
        package = InstallationFile.objects.filter(
            installation__order=order, installation__complaint__isnull=True, kind__in=kinds,
        ).exclude(file='').order_by('kind', 'id')
        seen = {doc['file_url'] for doc in docs}
        for file in package:
            url = file.file.url
            if url not in seen:
                docs.append({'kind': file.kind, 'kind_display': file.get_kind_display(),
                             'name': file.name, 'file_url': url})
                seen.add(url)
        return docs

    initiator = UserSerializer(read_only=True)
    recipient = UserSerializer(read_only=True)
    manager = UserSerializer(read_only=True)
    production_site = ProductionSiteSerializer(read_only=True)
    reason = ComplaintReasonSerializer(read_only=True)
    installer_assigned = UserSerializer(read_only=True)
    
    # Вложенные объекты
    defective_products = DefectiveProductSerializer(many=True, read_only=True)
    attachments = ComplaintAttachmentSerializer(many=True, read_only=True)
    comments = ComplaintCommentSerializer(many=True, read_only=True)
    
    # Foreign key IDs для записи
    initiator_id = serializers.PrimaryKeyRelatedField(
        queryset=User.objects.all(),
        source='initiator',
        write_only=True,
        required=False
    )
    recipient_id = serializers.PrimaryKeyRelatedField(
        queryset=User.objects.all(),
        source='recipient',
        write_only=True,
        required=False
    )
    manager_id = serializers.PrimaryKeyRelatedField(
        queryset=User.objects.filter(role__in=['manager', 'group_leader']),
        source='manager',
        write_only=True,
        required=False
    )
    production_site_id = serializers.PrimaryKeyRelatedField(
        queryset=ProductionSite.objects.all(),
        source='production_site',
        write_only=True,
        required=False
    )
    reason_id = serializers.PrimaryKeyRelatedField(
        queryset=ComplaintReason.objects.all(),
        source='reason',
        write_only=True,
        required=False
    )
    installer_assigned_id = serializers.PrimaryKeyRelatedField(
        queryset=User.objects.filter(role='installer'),
        source='installer_assigned',
        write_only=True,
        required=False,
        allow_null=True
    )

    def validate_recipient_id(self, user):
        if user.role == 'installer':
            return validate_installer_assignment(self, user, 'recipient')
        return keep_or_active(self, user, 'recipient')

    def validate_manager_id(self, user):
        return validate_complaint_manager(self, user)

    def validate(self, attrs):
        actor = getattr(self.context.get('request'), 'user', None)
        source_order = attrs.get('source_order')
        if actor and actor.role == 'multi_city_leader':
            order = attrs.get('source_order', getattr(self.instance, 'source_order', None))
            manager = attrs.get('manager', getattr(self.instance, 'manager', None))
            initiator = self.instance.initiator if self.instance else actor
            city_id = order.salon.city_id if order else (
                initiator.city_id or (manager.city_id if manager else None)
            )
            if city_id not in actor.leadership_city_ids():
                raise serializers.ValidationError({'detail': 'Выберите заказ или менеджера закреплённого города.'})
        if actor and actor.role == 'group_leader' and source_order:
            if source_order.salon_id not in actor.managed_salon_ids():
                raise serializers.ValidationError({'source_order': 'Выберите заказ закреплённого салона.'})
        if (actor and not actor.can_assign_complaint_installer
                and attrs.get('complaint_type') == ComplaintType.INSTALLER
                and getattr(self.instance, 'complaint_type', None) != ComplaintType.INSTALLER):
            raise PermissionDenied('Направлять рекламацию монтажнику может только сервис-менеджер.')
        if actor and actor.combines_service_roles and 'source_order' in attrs:
            manager = attrs.get('manager', getattr(self.instance, 'manager', None))
            if not in_manager_salon(actor, manager, attrs['source_order']):
                raise serializers.ValidationError({'source_order': 'Выберите заказ своего салона.'})
        instance = self.instance
        if instance and actor and actor.role in ('leader', 'multi_city_leader', 'group_leader'):
            decision_fields = ('factory_response_date', 'factory_reject_reason', 'factory_approve_comment')
            decision_changed = any(
                field in attrs and attrs[field] != getattr(instance, field) for field in decision_fields
            )
            factory_status_changed = (
                attrs.get('status', instance.status) != instance.status
                and (instance.complaint_type == ComplaintType.FACTORY
                     or attrs.get('complaint_type') == ComplaintType.FACTORY)
            )
            if decision_changed or factory_status_changed:
                raise PermissionDenied('Руководитель не может менять решение отдела рекламаций.')
        if source_order and source_order != getattr(instance, 'source_order', None):
            from orders.api_views import get_orders_queryset_for_user
            if not actor or not get_orders_queryset_for_user(actor).filter(pk=source_order.pk).exists():
                raise serializers.ValidationError({'detail': 'У вас нет доступа к этому заказу.'})
        if (attrs.get('complaint_type') == ComplaintType.INSTALLER
                and (not instance or instance.complaint_type != ComplaintType.INSTALLER)
                or 'installer_assigned' in attrs and attrs['installer_assigned']
                and attrs['installer_assigned'].pk != getattr(instance, 'installer_assigned_id', None)):
            validate_installer_payment(
                attrs.get('installer_work_paid', getattr(instance, 'installer_work_paid', None)),
            )
        if instance and (instance.installer_work_paid or attrs.get('installer_work_paid')) and attrs.get('status') in (
            ComplaintStatus.UNDER_SM_REVIEW, ComplaintStatus.COMPLETED,
        ) and attrs['status'] != instance.status:
            raise serializers.ValidationError({'detail': 'Оформите выполнение через акт оплачиваемых работ.'})
        if 'installer_work_paid' in attrs and not (actor and actor.can_assign_complaint_installer):
            raise PermissionDenied('Указывать оплату может только сервис-менеджер.')
        if instance and hasattr(instance, 'paid_installation'):
            if ('installer_work_paid' in attrs and attrs['installer_work_paid'] != instance.installer_work_paid
                    or 'source_order' in attrs and attrs['source_order'] != instance.source_order):
                raise serializers.ValidationError({'detail': 'По рекламации уже оформляются работы. Оплату и заказ менять нельзя.'})
        return attrs

    def validate_installer_assigned_id(self, user):
        return validate_installer_assignment(self, user)
    
    # Display fields
    status_display = serializers.CharField(source='get_status_display', read_only=True)
    complaint_type_display = serializers.CharField(source='get_complaint_type_display', read_only=True)
    commercial_offer_url = serializers.SerializerMethodField()
    
    class Meta:
        model = Complaint
        fields = [
            # Основные поля
            'id',
            'created_at',
            'updated_at',
            
            # Тип и статус
            'complaint_type',
            'complaint_type_display',
            'status',
            'status_display',
            
            # Назначение
            'initiator',
            'initiator_id',
            'recipient',
            'recipient_id',
            'manager',
            'manager_id',
            'installer_assigned',
            'installer_work_paid', 'installer_assigned_id', 'installation_assignments', 'installation_dates_only', 'installation_window_text',
            
            # Производство
            'production_site',
            'production_site_id',
            
            # Информация о заказе
            'reason',
            'reason_id',
            'order_number',
            'client_name',
            'address',
            'contact_person',
            'contact_phone',
            'additional_info',
            'assignee_comment',
            'source_order', 'installer_order_documents',

            # Документы
            'document_package_link',
            'commercial_offer',
            'commercial_offer_url',
            'commercial_offer_text',
            
            # Планирование и даты
            'planned_installation_date',
            'planned_installation_end',
            'planned_shipping_date',
            'production_deadline',
            
            # Фабрика
            'factory_response_date',
            'factory_reject_reason',
            'factory_approve_comment',
            'dispute_arguments',
            'client_agreement_date',
            'completion_date',
            
            # Реестр отгрузки
            'added_to_shipping_registry_at',

            # Возврат товара на фабрику
            'return_required',
            'return_product_name',
            'return_requested_at',
            'return_planned_date',

            # Сервисная заявка Москва
            'moscow_service_at',
            'moscow_service_deadline',

            # На рассмотрении у производства
            'production_review_deadline',

            # Вложенные объекты
            'defective_products',
            'attachments',
            'comments',
        ]
        read_only_fields = [
            'installation_dates_only',
            'id', 'created_at', 'updated_at',
            'return_required', 'return_product_name', 'return_requested_at', 'return_planned_date',
            'moscow_service_at', 'moscow_service_deadline', 'production_review_deadline',
        ]
    
    def get_commercial_offer_url(self, obj):
        """Возвращает URL коммерческого предложения"""
        if obj.commercial_offer:
            request = self.context.get('request')
            if request:
                return request.build_absolute_uri(obj.commercial_offer.url)
            return obj.commercial_offer.url
        return None


class ComplaintCreateSerializer(serializers.ModelSerializer):
    """Сериализатор для создания рекламации"""
    defective_products = serializers.JSONField(write_only=True, required=False)

    initiator_id = serializers.PrimaryKeyRelatedField(
        queryset=User.objects.all(),
        source='initiator',
        write_only=True,
        required=False
    )
    recipient_id = serializers.PrimaryKeyRelatedField(
        queryset=User.objects.all(),
        source='recipient',
        write_only=True,
        required=False
    )
    manager_id = serializers.PrimaryKeyRelatedField(
        queryset=User.objects.filter(role__in=['manager', 'group_leader']),
        source='manager',
        write_only=True,
        required=False
    )
    installer_assigned_id = serializers.PrimaryKeyRelatedField(
        queryset=User.objects.filter(role='installer'),
        source='installer_assigned',
        write_only=True,
        required=False
    )

    def validate_recipient_id(self, user):
        if user.role == 'installer':
            return validate_installer_assignment(self, user, 'recipient')
        return keep_or_active(self, user, 'recipient')

    def validate_manager_id(self, user):
        return validate_complaint_manager(self, user)

    def validate_installer_assigned_id(self, user):
        return validate_installer_assignment(self, user)
    production_site_id = serializers.PrimaryKeyRelatedField(
        queryset=ProductionSite.objects.all(),
        source='production_site',
        write_only=True
    )
    reason_id = serializers.PrimaryKeyRelatedField(
        queryset=ComplaintReason.objects.all(),
        source='reason',
        write_only=True
    )
    source_order_id = serializers.PrimaryKeyRelatedField(
        queryset=Order.objects.all(),
        source='source_order',
        write_only=True,
        required=False,
        allow_null=True,
    )

    class Meta:
        model = Complaint
        fields = [
            'initiator_id',
            'recipient_id',
            'manager_id',
            'installer_assigned_id',
            'production_site_id',
            'reason_id',
            'source_order_id',
            'installer_work_paid',
            'complaint_type',
            'order_number',
            'client_name',
            'address',
            'contact_person',
            'contact_phone',
            'additional_info',
            'assignee_comment',
            'document_package_link',
            'commercial_offer',
            'commercial_offer_text',
            'defective_products',
        ]

    def validate_defective_products(self, value):
        products = ComplaintProductCreateSerializer(data=value, many=True)
        products.is_valid(raise_exception=True)
        return products.validated_data

    def validate(self, attrs):
        """Валидация: для монтажников обязательно описание проблемы (additional_info)"""
        request = self.context.get('request')
        actor = getattr(request, 'user', None)
        if actor and not actor.can_assign_complaint_installer and attrs.get('complaint_type') == ComplaintType.INSTALLER:
            raise PermissionDenied('Направлять рекламацию монтажнику может только сервис-менеджер.')
        source_order = attrs.get('source_order')
        if actor and actor.role == 'multi_city_leader':
            order = attrs.get('source_order', getattr(self.instance, 'source_order', None))
            manager = attrs.get('manager', getattr(self.instance, 'manager', None))
            initiator = self.instance.initiator if self.instance else actor
            city_id = order.salon.city_id if order else (
                initiator.city_id or (manager.city_id if manager else None)
            )
            if city_id not in actor.leadership_city_ids():
                raise serializers.ValidationError({'detail': 'Выберите заказ или менеджера закреплённого города.'})
        if actor and actor.role == 'group_leader' and source_order:
            if source_order.salon_id not in actor.managed_salon_ids():
                raise serializers.ValidationError({'source_order_id': 'Выберите заказ закреплённого салона.'})
        if (actor and actor.combines_service_roles and source_order
                and not in_manager_salon(actor, attrs.get('manager'), source_order)):
            raise serializers.ValidationError({'source_order_id': 'Выберите заказ своего салона.'})
        if attrs.get('complaint_type') == ComplaintType.INSTALLER or attrs.get('installer_assigned'):
            validate_installer_payment(attrs.get('installer_work_paid'))
            if attrs.get('installer_work_paid') and source_order:
                from orders.api_views import get_orders_queryset_for_user
                if not actor or not get_orders_queryset_for_user(actor).filter(pk=source_order.pk).exists():
                    raise serializers.ValidationError({'detail': 'У вас нет доступа к этому заказу.'})
        elif attrs.get('installer_work_paid') is not None:
            raise serializers.ValidationError({'detail': 'Оплата указывается при направлении монтажнику.'})
        if request and request.user and request.user.role == 'installer':
            additional_info = attrs.get('additional_info') or ''
            if not str(additional_info).strip():
                raise serializers.ValidationError({
                    'additional_info': 'Заполните описание проблемы (дополнительную информацию). Поле обязательно для монтажников.'
                })
        return attrs
    
    @transaction.atomic
    def create(self, validated_data):
        """Создание рекламации с автоматической установкой инициатора и получателя"""
        products = validated_data.pop('defective_products', [])
        request = self.context.get('request')
        if request and request.user:
            # Если initiator_id не указан, используем текущего пользователя
            if 'initiator' not in validated_data:
                validated_data['initiator'] = request.user
            
            # Если recipient не указан, назначаем автоматически (логика из views.py)
            if 'recipient' not in validated_data:
                complaint_type = validated_data.get('complaint_type')
                
                # Если СМ создает рекламацию и указан тип
                if request.user.can_assign_complaint_installer and complaint_type:
                    if complaint_type == 'manager':
                        # Получатель - менеджер заказа
                        if 'manager' in validated_data and validated_data['manager']:
                            validated_data['recipient'] = validated_data['manager']
                        else:
                            raise serializers.ValidationError({
                                'manager_id': 'Для типа "Менеджер" нужно указать менеджера заказа'
                            })
                    elif complaint_type == 'installer':
                        # Получатель - выбранный монтажник
                        if 'installer_assigned' in validated_data and validated_data['installer_assigned']:
                            validated_data['recipient'] = validated_data['installer_assigned']
                        else:
                            raise serializers.ValidationError({
                                'installer_assigned_id': 'Для типа "Монтажник" нужно выбрать монтажника'
                            })
                    elif complaint_type == 'factory':
                        # Получатель - первый ОР
                        complaint_dept = User.objects.filter(role='complaint_department', is_active=True).first()
                        if complaint_dept:
                            validated_data['recipient'] = complaint_dept
                        else:
                            raise serializers.ValidationError({
                                'recipient': 'Не найден отдел рекламаций'
                            })
                # Если инициатор - менеджер или монтажник, получатель - сервис-менеджер
                elif request.user.can_assign_complaint_installer:
                    validated_data['recipient'] = request.user
                elif complaint_type != ComplaintType.FACTORY:
                    # Найти первого доступного сервис-менеджера (можно по городу)
                    service_manager = Complaint.service_manager_for(
                        validated_data.get('manager'), request.user.city_id, validated_data.get('source_order'),
                    )
                    validated_data['recipient'] = service_manager or validated_data.get('manager')
                # admin/leader создают с типом "Фабрика" — получатель ОР
                elif complaint_type == 'factory' and request.user.role in ['admin', 'leader', 'multi_city_leader', 'group_leader']:
                    complaint_dept = User.objects.filter(role='complaint_department', is_active=True).first()
                    if complaint_dept:
                        validated_data['recipient'] = complaint_dept
                    else:
                        raise serializers.ValidationError({
                            'recipient': 'Не найден отдел рекламаций'
                        })
                else:
                    # Для других ролей (admin, leader, complaint_department) 
                    # recipient должен быть указан явно
                    raise serializers.ValidationError({
                        'recipient_id': 'Поле обязательно для вашей роли'
                    })
            
            # Валидация: менеджер заказа обязателен для всех (как в views.py)
            if 'manager' not in validated_data or not validated_data['manager']:
                raise serializers.ValidationError({
                    'manager_id': 'Необходимо указать менеджера заказа'
                })
            
            # Устанавливаем complaint_type при создании (если указан)
            if 'complaint_type' in validated_data and validated_data['complaint_type']:
                # complaint_type уже в validated_data, будет установлен автоматически
                pass
        
        complaint = super().create(validated_data)
        DefectiveProduct.objects.bulk_create([
            DefectiveProduct(complaint=complaint, **product) for product in products
        ])
        return complaint


class ShippingRegistrySerializer(serializers.ModelSerializer):
    """Сериализатор для реестра отгрузки"""
    complaint = ComplaintListSerializer(read_only=True)
    complaint_id = serializers.PrimaryKeyRelatedField(
        queryset=Complaint.objects.all(),
        source='complaint',
        write_only=True,
        required=False,
        allow_null=True
    )
    manager = UserSerializer(read_only=True)
    manager_id = serializers.PrimaryKeyRelatedField(
        queryset=User.objects.filter(role__in=['manager', 'group_leader']),
        source='manager',
        write_only=True
    )

    def validate_manager_id(self, user):
        return keep_or_active(self, user, 'manager')

    def validate(self, attrs):
        actor = getattr(self.context.get('request'), 'user', None)
        if actor and actor.role == 'multi_city_leader':
            from .api_views import city_leader_complaints_q
            complaint = attrs.get('complaint', getattr(self.instance, 'complaint', None))
            manager = attrs.get('manager', getattr(self.instance, 'manager', None))
            if complaint:
                allowed = Complaint.objects.filter(city_leader_complaints_q(actor), pk=complaint.pk).exists()
            else:
                allowed = manager and manager.city_id in actor.leadership_city_ids()
            if not allowed:
                raise serializers.ValidationError({'detail': 'Выберите рекламацию или менеджера закреплённого города.'})
        return attrs

    lift_type_display = serializers.CharField(source='get_lift_type_display', read_only=True)
    lift_method_display = serializers.CharField(source='get_lift_method_display', read_only=True)
    order_type_display = serializers.CharField(source='get_order_type_display', read_only=True)
    delivery_destination_display = serializers.CharField(source='get_delivery_destination_display', read_only=True)
    delivery_status_display = serializers.CharField(source='get_delivery_status_display', read_only=True)
    
    class Meta:
        model = ShippingRegistry
        fields = [
            'id',
            'complaint',
            'complaint_id',
            'created_at',
            'order_number',
            'manager',
            'manager_id',
            'client_name',
            'address',
            'contact_person',
            'contact_phone',
            'doors_count',
            'lift_type',
            'lift_type_display',
            'lift_method',
            'lift_method_display',
            'order_type',
            'order_type_display',
            'payment_status',
            'delivery_destination',
            'delivery_destination_display',
            'comments',
            'delivery_status',
            'delivery_status_display',
            'client_rating',
            'planned_shipping_date',
            'actual_shipping_date',
        ]
        read_only_fields = ['id', 'created_at']


class ReturnRegistrySerializer(serializers.ModelSerializer):
    """Сериализатор для реестра на возврат"""
    complaint = ComplaintListSerializer(read_only=True)
    manager = UserSerializer(read_only=True)
    return_status_display = serializers.CharField(source='get_return_status_display', read_only=True)

    class Meta:
        model = ReturnRegistry
        fields = [
            'id',
            'complaint',
            'created_at',
            'order_number',
            'manager',
            'client_name',
            'product_name',
            'return_status',
            'return_status_display',
            'planned_return_date',
            'actual_return_date',
            'comments',
        ]
        read_only_fields = ['id', 'created_at', 'complaint', 'order_number', 'manager', 'client_name']


class NotificationSerializer(serializers.ModelSerializer):
    """Сериализатор для уведомлений"""
    complaint = ComplaintListSerializer(read_only=True)
    complaint_id = serializers.PrimaryKeyRelatedField(
        queryset=Complaint.objects.all(),
        source='complaint',
        write_only=True
    )
    recipient = UserSerializer(read_only=True)
    recipient_id = serializers.PrimaryKeyRelatedField(
        queryset=User.objects.all(),
        source='recipient',
        write_only=True
    )
    notification_type_display = serializers.CharField(source='get_notification_type_display', read_only=True)
    
    class Meta:
        model = Notification
        fields = [
            'id',
            'complaint',
            'complaint_id',
            'recipient',
            'recipient_id',
            'notification_type',
            'notification_type_display',
            'title',
            'message',
            'is_sent',
            'is_read',
            'sent_at',
            'read_at',
            'created_at',
        ]
        read_only_fields = ['id', 'created_at', 'sent_at', 'read_at']

