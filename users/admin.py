from django import forms
from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from .models import City, OPENING_LIMITS, User
from orders.models import Salon


@admin.register(City)
class CityAdmin(admin.ModelAdmin):
    list_display = ('id', 'name', 'warehouse_notification_email', 'accountant_email')
    search_fields = ('name',)
    fieldsets = (
        (None, {'fields': ('name', 'warehouse_notification_email', 'accountant_email')}),
        ('Расценки сервис-менеджера', {
            'description': 'Изменения пересчитывают отчёты этого города за все периоды.',
            'fields': ('measurement_pay_scheme', 'measurement_weekend_rate', 'measurement_km_rate'),
        }),
        ('По диапазонам количества проёмов', {
            'description': 'В количество проёмов входят панели. При количестве свыше 60 применяется последняя ставка.',
            'fields': [f'measurement_rate_{limit}' for limit in OPENING_LIMITS],
        }),
        ('За замер и каждый проём', {
            'description': 'За каждый проём применяется одна ставка по типу двери. Панели учитываются по ставке обычного проёма.',
            'fields': ('measurement_base_rate', 'measurement_opening_rate', 'measurement_pocket_rate',
                       'measurement_partition_rate', 'measurement_overlay_rate'),
        }),
    )


@admin.register(User)
class UserAdmin(BaseUserAdmin):
    list_display = ('username', 'email', 'first_name', 'last_name', 'phone_number', 'role', 'city', 'is_staff')
    list_filter = ('role', 'measurements_only', 'performs_service_manager_duties', 'city', 'is_staff', 'is_superuser', 'is_active')
    search_fields = ('username', 'email', 'first_name', 'last_name', 'phone_number')
    
    fieldsets = BaseUserAdmin.fieldsets + (
        ('Дополнительная информация', {'fields': (
            'role', 'measurements_only', 'performs_service_manager_duties', 'city', 'phone_number', 'salon',
        )}),
        ('Красивое КП', {'fields': ('offer_photo', 'offer_max_url')}),
        ('Руководитель группы салонов', {
            'fields': ('managed_salons',),
            'description': 'Только для роли «Руководитель группы салонов»: какие салоны он видит.',
        }),
    )

    fieldsets += (('Руководитель нескольких подразделений', {'fields': ('managed_cities',)}),)
    add_fieldsets = BaseUserAdmin.add_fieldsets + (
        ('Доступ', {'fields': ('role', 'city', 'managed_cities')}),
    )

    def formfield_for_manytomany(self, db_field, request, **kwargs):
        # Салоны группы — простыми галочками: двухсписочный виджет на телефоне
        # неудобен (галочка в системном списке только выделяет, переносить надо стрелкой)
        if db_field.name == 'managed_cities':
            kwargs['widget'] = forms.CheckboxSelectMultiple
            kwargs['queryset'] = City.objects.order_by('name')
        if db_field.name == 'managed_salons':
            kwargs['widget'] = forms.CheckboxSelectMultiple
            kwargs['queryset'] = Salon.objects.select_related('city').order_by('city__name', 'name')
        return super().formfield_for_manytomany(db_field, request, **kwargs)
