from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Q
from rest_framework.exceptions import ValidationError
from django.utils import timezone

from orders.models import ActivityKind, Measurement, OrderActionReminder

from .models import ActReview, EventKind, Installation, InstallationFile, InstallationFileKind, InstallationStatus, InstallerCalendarBlock, PartialCompletionReason

# Виды файлов, которые можно приложить при оформлении (ключи multipart-формы)
UPLOAD_KINDS = [k for k, _ in InstallationFileKind.choices]


def measurement_blank_required(order):
    """Бланк замера прикладывают, только если по заказу не было выполненного замера."""
    return not Measurement.objects.filter(request__order=order, is_done=True).exists()


def required_file_kinds(order):
    kinds = [InstallationFileKind.FINAL_KP, InstallationFileKind.INSTALLATION_KP]
    if measurement_blank_required(order):
        kinds.insert(0, InstallationFileKind.MEASUREMENT_BLANK)
    return kinds


def prefill(order):
    """Подсказки формы оформления: контактное лицо и какие файлы обязательны."""
    request = getattr(order, 'measurement_request', None)
    if request is not None:
        contact_name, contact_phone = request.contact_name, request.contact_phone
    else:
        contact_name, contact_phone = order.client_name, order.contact_phone
    return {
        'order': order.id,
        'client_name': order.client_name,
        'address': order.address,
        'kp_number': order.kp_number,
        'contact_name': contact_name or '',
        'contact_phone': contact_phone or '',
        'measurement_blank_required': measurement_blank_required(order),
        'installations_count': order.installations.filter(complaint__isnull=True).count(),
    }


def missing_required_files(order, available_kinds):
    """Обязательные виды файлов, которых нет среди загружаемых."""
    labels = dict(InstallationFileKind.choices)
    return [labels[k] for k in required_file_kinds(order) if k not in available_kinds]


@transaction.atomic
def create_installation(*, order, data, files_by_kind, actor):
    inst = Installation.objects.create(order=order, created_by=actor, **data)
    for kind, files in files_by_kind.items():
        for f in files:
            InstallationFile.objects.create(
                installation=inst, kind=kind, file=f, name=f.name[:255], uploaded_by=actor,
            )
    inst.log(EventKind.CREATED, actor=actor, description='Монтаж оформлен', new_status=inst.status)
    order.log_activity(
        ActivityKind.INSTALLATION_CREATED, actor=actor,
        description=f'Оформлен монтаж #{inst.id}', meta={'installation_id': inst.id},
    )
    # Решение «монтаж не нужен» снимается: монтаж всё-таки оформили
    if order.installation_not_needed_at:
        order.installation_not_needed_at = None
        order.installation_not_needed_by = None
        order.save(update_fields=['installation_not_needed_at', 'installation_not_needed_by', 'updated_at'])
    sync_order_status(order, actor=actor)
    return inst


def set_installation_not_needed(order, not_needed, actor):
    if not_needed:
        order.installation_not_needed_at = timezone.now()
        order.installation_not_needed_by = actor
        description = 'Монтаж не нужен'
    else:
        order.installation_not_needed_at = None
        order.installation_not_needed_by = None
        description = 'Монтаж снова нужен'
    order.save(update_fields=['installation_not_needed_at', 'installation_not_needed_by', 'updated_at'])
    order.log_activity(ActivityKind.INSTALLATION_NOT_NEEDED, actor=actor, description=description,
                       meta={'not_needed': bool(not_needed)})


# ==================== Этап 2: график, статусы ====================

def _push(user, title, body, url, actor=None):
    """Push сотруднику; себе не шлём, ошибки отправки не роняют действие."""
    if not user or (actor is not None and user.pk == actor.pk):
        return
    try:
        from users.push_utils import send_push_notification
        send_push_notification(user=user, title=title, body=body, url=url)
    except Exception as exc:  # noqa: BLE001
        import logging
        logging.getLogger(__name__).error('Ошибка push по монтажу: %s', exc)


def _set_status(inst, new_status, actor, kind, description, extra_fields=(), *, meta=None):
    old = inst.status
    inst.status = new_status
    inst.save(update_fields=['status', 'updated_at', *extra_fields])
    inst.log(kind, actor=actor, description=description, old_status=old, new_status=new_status, meta=meta)
    if not inst.complaint_id:
        sync_order_status(inst.order, actor=actor, notify=kind != EventKind.PARTIALLY_COMPLETED)


def sync_order_status(order, actor=None, *, notify=True):
    """Сохраняет монтажный статус в самом заказе, пока монтажи в работе."""
    from orders.models import OrderStatus

    statuses = list(order.installations.filter(complaint__isnull=True).exclude(status=InstallationStatus.IRRELEVANT)
                    .values_list('status', flat=True))
    if not statuses:
        order.set_installation_status(None, actor=actor, notify=notify)
        return

    if InstallationStatus.PARTIALLY_DONE in statuses:
        target = OrderStatus.INSTALLATION_PARTIALLY_COMPLETED
    elif all(value == InstallationStatus.DONE for value in statuses):
        target = OrderStatus.INSTALLATION_COMPLETED
    elif InstallationStatus.PLANNED in statuses:
        target = OrderStatus.INSTALLATION_SCHEDULED
    elif InstallationStatus.AWAITING_SIGNATURE in statuses:
        target = (
            OrderStatus.INSTALLATION_PARTIALLY_COMPLETED
            if InstallationStatus.DONE in statuses
            else OrderStatus.INSTALLATION_AWAITING_SIGNATURE
        )
    elif InstallationStatus.DONE in statuses:
        target = OrderStatus.INSTALLATION_PARTIALLY_COMPLETED
    else:
        target = None

    order.set_installation_status(target, actor=actor, notify=notify)


def city_installers(city_id):
    from django.contrib.auth import get_user_model
    return get_user_model().objects.filter(
        role='installer', is_active=True, city_id=city_id,
    ).order_by('first_name', 'last_name', 'username')


def _format_period(date_from, date_to):
    from .sms import _format_date
    if date_from == date_to:
        return _format_date(date_from)
    return f'{_format_date(date_from)}–{_format_date(date_to)}'


def _period(visit):
    return _format_period(visit.date_from, visit.date_to)


def _installer_names(installers):
    return ', '.join(f'{u.first_name} {u.last_name}'.strip() or u.username for u in installers)


def check_calendar_blocks(periods, *, allow_day_off=False):
    # Создание отметок и назначение монтажей синхронизируются по монтажнику.
    list(get_user_model().objects.select_for_update().filter(pk__in=periods)
         .order_by('pk').values_list('pk', flat=True))
    for installer_id, (start, end) in periods.items():
        blocks = InstallerCalendarBlock.objects.filter(
            installer_id=installer_id, date_from__lte=end, date_to__gte=start,
        )
        if allow_day_off:
            blocks = blocks.exclude(kind=InstallerCalendarBlock.Kind.DAY_OFF)
        block = blocks.first()
        if block:
            raise ValidationError({'detail': f'{block.get_kind_display()}: {_format_period(block.date_from, block.date_to)}.'})


@transaction.atomic
def assign(inst, *, installers, periods, actor, individual_dates=False):
    """
    Назначить монтаж (или поправить назначение). Монтаж «не запланирован» или
    «частично завершён» получает новый выезд, запланированный — правится текущий.
    Клиенту — СМС при первом назначении и при смене даты начала.
    """
    from . import sms
    from .models import InstallationVisit

    visit = inst.current_visit if inst.status == InstallationStatus.PLANNED else None
    check_calendar_blocks(periods, allow_day_off=actor.can_manage_service)
    old_from = visit.date_from if visit else None
    old_installers = set(visit.installers.values_list('id', flat=True)) if visit else set()
    old_periods = {pk: visit.dates_for(pk) for pk in old_installers}
    if visit is None:
        visit = InstallationVisit(installation=inst)
    visit.set_installer_dates(periods)
    if not individual_dates or len(periods) == 1:
        visit.installer_dates = {}
    visit.assigned_by = actor
    # СМ сам выставил даты — запрос монтажника на перенос этим решён
    _clear_reschedule(visit)
    visit.save()
    visit.installers.set(installers)

    description = '; '.join(
        f'{_installer_names([user])}: {_format_period(*periods[user.id])}' for user in installers
    )
    if inst.status != InstallationStatus.PLANNED:
        _set_status(inst, InstallationStatus.PLANNED, actor, EventKind.ASSIGNED, description)
    else:
        inst.log(EventKind.ASSIGNED, actor=actor, description=f'Изменено назначение: {description}')
        sync_order_status(inst.order, actor=actor)

    url = f'/orders/installations/{inst.id}'
    for user in installers:
        if old_periods.get(user.id) != periods[user.id]:
            _push(user, f'Монтаж #{inst.id} на {_format_period(*periods[user.id])}',
                  f'{inst.order.client_name}, {inst.order.address}', url, actor)
    for user_id in old_installers - {u.id for u in installers}:
        from django.contrib.auth import get_user_model
        _push(get_user_model().objects.filter(pk=user_id).first(),
              f'Монтаж #{inst.id} снят с вашего графика', inst.order.client_name, url, actor)

    if old_from is None:
        sms.send(inst, sms.installation_scheduled(visit.date_from), actor=actor, purpose='scheduled')
    elif old_from != visit.date_from:
        sms.send(inst, sms.installation_rescheduled(visit.date_from, actor), actor=actor, purpose='rescheduled')
    return visit


def _drop_current_visit(inst, actor):
    """Убирает текущий выезд запланированного монтажа и сообщает монтажникам."""
    visit = inst.current_visit if inst.status == InstallationStatus.PLANNED else None
    if visit is None:
        return
    for user in visit.installers.all():
        _push(user, f'Монтаж #{inst.id} снят с вашего графика', inst.order.client_name,
              f'/orders/installations/{inst.id}', actor)
    visit.delete()


@transaction.atomic
def unassign(inst, actor):
    visit = inst.current_visit
    # После частичного выполнения назначение создаёт следующий выезд. При его
    # отмене предыдущий этап по-прежнему входит в папку «Назначить монтаж».
    partial = visit is not None and any(v.pk != visit.pk for v in inst.visits.all())
    _drop_current_visit(inst, actor)
    status = InstallationStatus.PARTIALLY_DONE if partial else InstallationStatus.NOT_PLANNED
    _set_status(inst, status, actor, EventKind.UNASSIGNED, 'Выезд снят с графика. Монтаж возвращён на назначение.')


@transaction.atomic
def mark_not_ready(inst, actor):
    _drop_current_visit(inst, actor)
    _set_status(inst, InstallationStatus.NOT_READY, actor, EventKind.NOT_READY, 'Клиент не готов к монтажу')


def mark_ready(inst, actor):
    _set_status(inst, InstallationStatus.NOT_PLANNED, actor, EventKind.READY,
                'Клиент готов — монтаж снова ждёт назначения')


def mark_irrelevant(inst, reason, actor):
    _drop_current_visit(inst, actor)
    reason = reason or inst.irrelevant_reason
    inst.irrelevant_requested_at = None
    inst.irrelevant_requested_by = None
    inst.irrelevant_reason = ''
    _set_status(
        inst, InstallationStatus.IRRELEVANT, actor, EventKind.STATUS_CHANGED,
        f'Монтаж не актуален. Причина: {reason}' if reason else 'Монтаж не актуален',
        extra_fields=('irrelevant_requested_at', 'irrelevant_requested_by', 'irrelevant_reason'),
    )


# ==================== Этап 3: работа монтажника ====================

# Файлы по факту работ — привязаны к выезду
WORK_FILE_KINDS = (InstallationFileKind.ACT, InstallationFileKind.ACT_UNSIGNED, InstallationFileKind.RESULT)


def add_file(inst, *, kind, upload, name, actor, review_status='', log=True):
    """
    Файл в пакет монтажа. Акт и фото/видео результата привязываются к текущему
    выезду и сразу попадают во вложения заказа (тот же файл, без копии).
    """
    visit = None
    if kind in WORK_FILE_KINDS:
        visit = inst.current_visit
    f = InstallationFile.objects.create(
        installation=inst, kind=kind, visit=visit, file=upload, name=name, uploaded_by=actor,
        review_status=review_status,
    )
    # Акт клиента до проверки подписи в заказ не идёт — только подтверждённый
    if visit is not None and kind != InstallationFileKind.ACT_UNSIGNED and review_status != ActReview.PENDING:
        _attach_to_order(inst, f)
    if log:
        inst.log(EventKind.FILE_ADDED, actor=actor, description=f'{f.get_kind_display()}: {f.name}',
                 meta={'file_id': f.id})
    return f


def order_attachment_name(inst, f):
    return f'Монтаж #{inst.id}. {f.get_kind_display()}: {f.name}'[:255]


def _attach_to_order(inst, f):
    if not inst.order_id:
        return
    from orders.models import OrderAttachment
    OrderAttachment.objects.create(
        order=inst.order, file=f.file.name,
        name=order_attachment_name(inst, f),
    )


def city_service_managers(inst):
    from django.contrib.auth import get_user_model
    from django.db.models import Q
    return get_user_model().objects.filter(is_active=True, measurements_only=False).filter(
        Q(role='service_manager', city_id=inst.order.salon.city_id)
        | Q(role='manager', performs_service_manager_duties=True, salon_id=inst.order.salon_id)
        | Q(role='manager', performs_service_manager_duties=True, salon__isnull=True, pk=inst.order.manager_id)
    )


def installer_call_failed(inst, actor):
    from . import sms
    return sms.send(inst, sms.call_failed(actor), actor=actor, purpose='installer_call_failed')


def reschedule_installers(visit, actor_id):
    if visit.installer_dates:
        return {actor_id}
    return {user.pk for user in visit.installers.all()}


def busy_periods(visit, installer_ids, start, end):
    """Занятость без данных клиентов. До решения СМ резервируем обе даты переноса."""
    from .complaints import scheduled_complaints
    from .models import InstallationVisit

    periods = set(InstallerCalendarBlock.objects.filter(
        installer_id__in=installer_ids, date_from__lte=end, date_to__gte=start,
    ).values_list('date_from', 'date_to'))
    visits = InstallationVisit.objects.filter(
        Q(date_from__lte=end, date_to__gte=start) |
        Q(previous_date_from__lte=end, previous_date_to__gte=start),
        installers__in=installer_ids, installation__complaint__isnull=True,
    ).exclude(pk=visit.pk).exclude(
        installation__status=InstallationStatus.IRRELEVANT,
    ).prefetch_related('installers').distinct()
    for other in visits:
        for installer in other.installers.all():
            if installer.pk in installer_ids:
                periods.add(other.dates_for(installer.pk))
        if (other.previous_date_from and other.previous_date_to
                and (not other.installer_dates or other.reschedule_requested_by_id in installer_ids)):
            periods.add((other.previous_date_from, other.previous_date_to))
    complaints = scheduled_complaints(installer_ids, start, end).select_related(
        'installer_assigned',
    ).prefetch_related('additional_visits__installer')
    for complaint in complaints:
        for user, first, last in complaint.installer_periods():
            if user.pk in installer_ids:
                periods.add((first, last))
    return sorted((max(first, start), min(last, end)) for first, last in periods
                  if first <= end and last >= start)


@transaction.atomic
def reschedule_by_installer(inst, *, date_from, date_to, reason, actor):
    visit = inst.current_visit
    if visit.reschedule_requested_at is None:
        visit.previous_date_from, visit.previous_date_to = visit.dates_for(actor.id)
    _move_installer_dates(visit, actor.id, date_from, date_to, check_busy=True)
    visit.reschedule_requested_at = timezone.now()
    visit.reschedule_requested_by = actor
    visit.reschedule_reason = reason
    visit.save()
    period = _format_period(date_from, date_to)
    inst.log(EventKind.RESCHEDULE_REQUESTED, actor=actor,
             description=f'Новая дата {period}. Причина: {reason}',
             meta={'previous_from': str(visit.previous_date_from), 'previous_to': str(visit.previous_date_to)})
    for sm in city_service_managers(inst):
        _push(sm, f'Монтаж #{inst.id}: перенос на {period}',
              f'Подтвердите перенос. Причина: {reason}', f'/orders/installations/{inst.id}', actor)


def _move_installer_dates(visit, installer_id, date_from, date_to, *, check_busy=False):
    affected = reschedule_installers(visit, installer_id)
    check_calendar_blocks({pk: (date_from, date_to) for pk in affected})
    if check_busy and busy_periods(visit, affected, date_from, date_to):
        raise ValidationError({'detail': 'В выбранном периоде есть занятые дни. Выберите другие даты.'})
    if visit.installer_dates:
        periods = {int(pk): visit.dates_for(pk) for pk in visit.installer_dates}
        periods[installer_id] = (date_from, date_to)
        visit.set_installer_dates(periods)
    else:
        visit.date_from, visit.date_to = date_from, date_to


def _clear_reschedule(visit):
    visit.reschedule_requested_at = None
    visit.reschedule_requested_by = None
    visit.reschedule_reason = ''
    visit.previous_date_from = None
    visit.previous_date_to = None


@transaction.atomic
def confirm_reschedule(inst, actor):
    """СМ подтверждает перенос — клиенту СМС с новой датой."""
    from . import sms
    visit = inst.current_visit
    requested_by = visit.reschedule_requested_by
    other_starts = [
        visit.dates_for(pk)[0] for pk in visit.installer_dates
        if pk != str(visit.reschedule_requested_by_id)
    ]
    date_changed = min([visit.previous_date_from, *other_starts]) != visit.date_from
    period = _format_period(*visit.dates_for(visit.reschedule_requested_by_id))
    _clear_reschedule(visit)
    visit.save()
    sync_order_status(inst.order, actor=actor)
    inst.log(EventKind.RESCHEDULE_CONFIRMED, actor=actor, description=f'Монтаж на {period}')
    _push(requested_by, f'Перенос монтажа #{inst.id} подтверждён', period,
          f'/orders/installations/{inst.id}', actor)
    if date_changed:
        sms.send(inst, sms.installation_rescheduled(visit.date_from, actor), actor=actor, purpose='rescheduled')


@transaction.atomic
def reject_reschedule(inst, comment, actor):
    """СМ отклоняет перенос — в графике возвращаются прежние даты."""
    visit = inst.current_visit
    requested_by = visit.reschedule_requested_by
    period = _format_period(visit.previous_date_from, visit.previous_date_to)
    _move_installer_dates(visit, visit.reschedule_requested_by_id, visit.previous_date_from, visit.previous_date_to)
    _clear_reschedule(visit)
    visit.save()
    sync_order_status(inst.order, actor=actor)
    inst.log(EventKind.RESCHEDULE_REJECTED, actor=actor,
             description=f'Остаётся {period}' + (f'. {comment}' if comment else ''))
    _push(requested_by, f'Перенос монтажа #{inst.id} отклонён',
          comment or f'Монтаж остаётся на {period}', f'/orders/installations/{inst.id}', actor)


def has_current_act(inst):
    """Подписанный акт текущего выезда: от сотрудника или клиентский с подтверждённой подписью."""
    visit = inst.current_visit
    return visit is not None and inst.files.filter(
        visit=visit, kind=InstallationFileKind.ACT, review_status__in=['', ActReview.APPROVED],
    ).exists()


def has_unsigned_act(inst):
    visit = inst.current_visit
    return visit is not None and inst.files.filter(visit=visit, kind=InstallationFileKind.ACT_UNSIGNED).exists()


def returned_for_repeat(inst):
    if inst.status != InstallationStatus.NOT_PLANNED:
        return False
    visit = inst.current_visit
    return inst.events.filter(
        kind=EventKind.STATUS_CHANGED, old_status=InstallationStatus.PARTIALLY_DONE,
        new_status=InstallationStatus.NOT_PLANNED, meta__visit_id=visit.pk if visit else None,
    ).exists()


def repeat_installation(inst, actor):
    """Возвращает частично завершённый монтаж на назначение под блокировкой строки."""
    if returned_for_repeat(inst):
        return
    if inst.status != InstallationStatus.PARTIALLY_DONE:
        raise ValidationError({'detail': 'Повторный выезд можно оформить только для частично завершённого монтажа.'})
    visit = inst.current_visit
    _set_status(
        inst, InstallationStatus.NOT_PLANNED, actor, EventKind.STATUS_CHANGED,
        'Монтаж возвращён на назначение повторного выезда.', meta={'visit_id': visit.pk if visit else None},
    )


def can_send_work_for_payment(inst):
    return inst.status in (InstallationStatus.DONE, InstallationStatus.PARTIALLY_DONE) or returned_for_repeat(inst)


def _notify_repeat_installation(reminder, inst):
    from users.push_utils import send_push_notification
    if send_push_notification(
        user=inst.order.manager, title=f'Недопоставка по заказу #{inst.order_id}',
        body=reminder.action_text,
        url=f'/orders/installations/{inst.pk}',
        data={'orderId': inst.order_id, 'reminderId': reminder.pk},
    ):
        OrderActionReminder.objects.filter(pk=reminder.pk).update(notified=True)


def complete(inst, *, partial, actor, reason=None):
    if partial:
        if reason not in PartialCompletionReason.values:
            raise ValidationError({'detail': 'Выберите причину частичного завершения монтажа.'})
        label = PartialCompletionReason(reason).label
        _set_status(inst, InstallationStatus.PARTIALLY_DONE, actor, EventKind.PARTIALLY_COMPLETED,
                    f'Монтаж завершён частично. Причина: {label}',
                    meta={'reason': reason, 'visit_id': inst.current_visit.pk})
        if reason == PartialCompletionReason.SHORT_DELIVERY and not inst.complaint_id:
            reminder = OrderActionReminder.objects.create(
                order=inst.order, created_by=inst.order.manager, due_at=timezone.now(),
                action_text=f'Оформить повторный монтаж по монтажу #{inst.pk}. Причина: недопоставка.',
            )
            transaction.on_commit(lambda: _notify_repeat_installation(reminder, inst), robust=True)
        return
    _set_status(inst, InstallationStatus.DONE, actor, EventKind.COMPLETED, 'Монтаж завершён')
    if inst.complaint_id:
        inst.complaint.mark_completed()
        return
    request_rating(inst, actor)
    _push(inst.order.manager, f'Монтаж #{inst.id}: {inst.get_status_display().lower()}',
          inst.order.client_name, f'/orders/installations/{inst.id}', actor)


# ==================== Этап 4: подпись акта клиентом ====================

def ensure_client_code(inst):
    from orders.models import generate_short_code
    if not inst.client_code:
        while True:
            code = generate_short_code(8)
            if not Installation.objects.filter(client_code=code).exists():
                break
        inst.client_code = code
        inst.save(update_fields=['client_code', 'updated_at'])
    return inst.client_code


def _push_installers(inst, title, body, actor=None):
    visit = inst.current_visit
    path = f'/complaints/{inst.complaint_id}' if inst.complaint_id else f'/orders/installations/{inst.id}'
    for user in (visit.installers.all() if visit else []):
        _push(user, title, body, path, actor)


@transaction.atomic
def send_act_to_client(inst, actor):
    """Работу не приняли: монтаж ждёт подписи, клиенту — ссылка на акт."""
    from . import sms
    ensure_client_code(inst)
    first = inst.status != InstallationStatus.AWAITING_SIGNATURE
    inst.act_sent_at = timezone.now()
    if first:
        _set_status(inst, InstallationStatus.AWAITING_SIGNATURE, actor, EventKind.ACT_SENT,
                    'Работу не приняли на месте — акт отправлен клиенту на подпись', extra_fields=['act_sent_at'])
    else:
        inst.save(update_fields=['act_sent_at', 'updated_at'])
        inst.log(EventKind.ACT_SENT, actor=actor, description='Ссылка на подпись акта отправлена повторно')
    sms.send(inst, sms.act_sign_request(inst), actor=actor, purpose='act_sign_request')


def client_confirm(inst):
    if inst.client_confirmed_at:
        return
    inst.client_confirmed_at = timezone.now()
    inst.save(update_fields=['client_confirmed_at', 'updated_at'])
    inst.log(EventKind.CLIENT_CONFIRMED, description='Клиент подтвердил по ссылке, что работы выполнены')
    _push_installers(inst, f'Клиент подтвердил монтаж #{inst.id}',
                     'Подписанного акта пока нет — монтаж можно завершить только с ним')


@transaction.atomic
def client_upload_act(inst, upload):
    """Клиент приложил подписанный акт — монтажнику задача проверить подпись."""
    f = add_file(inst, kind=InstallationFileKind.ACT, upload=upload, name=upload.name[:255], actor=None,
                 review_status=ActReview.PENDING, log=False)
    if not inst.client_confirmed_at:
        inst.client_confirmed_at = timezone.now()
        inst.save(update_fields=['client_confirmed_at', 'updated_at'])
    inst.log(EventKind.CLIENT_ACT_UPLOADED, description=f'Подписанный акт: {f.name}', meta={'file_id': f.id})
    _push_installers(inst, f'Монтаж #{inst.id}: проверьте акт',
                     'Клиент приложил подписанный акт — проверьте подпись и подтвердите')
    return f


@transaction.atomic
def approve_act(f, actor):
    inst = f.installation
    f.review_status = ActReview.APPROVED
    f.reviewed_by, f.reviewed_at = actor, timezone.now()
    f.save(update_fields=['review_status', 'reviewed_by', 'reviewed_at'])
    _attach_to_order(inst, f)
    inst.log(EventKind.ACT_APPROVED, actor=actor, description=f'{f.name}: подпись на месте')


@transaction.atomic
def reject_act(f, reason, actor):
    """Сохраняет причину отклонения и повторно отправляет клиенту ссылку."""
    from . import sms
    inst = f.installation
    f.review_status = ActReview.REJECTED
    f.review_comment = reason
    f.reviewed_by, f.reviewed_at = actor, timezone.now()
    f.save(update_fields=['review_status', 'review_comment', 'reviewed_by', 'reviewed_at'])
    inst.log(EventKind.ACT_REJECTED, actor=actor, description=f'{f.name}: {reason}')
    sms.send(inst, sms.act_rejected(inst), actor=actor, purpose='act_rejected')


# ==================== Этап 5: оценка клиента, акт на оплату ====================

def request_rating(inst, actor):
    """Монтаж завершён — клиенту ссылка на оценку (та же страница /m/{код})."""
    from . import sms
    ensure_client_code(inst)
    sms.send(inst, sms.rating_request(inst), actor=actor, purpose='rating_request')


def rating_participants(inst):
    """Кто работал с заказом: менеджер, замерщик (выполненные замеры), монтажники всех выездов."""
    from django.contrib.auth import get_user_model
    from orders.models import Measurement
    ids = {inst.order.manager_id}
    ids.update(Measurement.objects.filter(request__order=inst.order, is_done=True)
               .exclude(service_manager__isnull=True).values_list('service_manager_id', flat=True))
    ids.update(inst.visits.values_list('installers', flat=True))
    return get_user_model().objects.filter(id__in=[i for i in ids if i])


@transaction.atomic
def submit_rating(inst, scores, comments):
    from .models import RATING_FIELDS, InstallationRating
    rating = InstallationRating.objects.create(
        installation=inst, comments=comments,
        **{InstallationRating.column(k): v for k, v in scores.items()},
    )
    rating.participants.set(rating_participants(inst))
    overall = f'общее впечатление {scores["overall"]}/5' if scores.get('overall') else 'оценки получены'
    inst.log(EventKind.RATED, description=f'Клиент оценил работу: {overall}')
    labels = dict(RATING_FIELDS)
    body = ', '.join(f'{labels[k]} — {v}' for k, v in scores.items() if v)
    for user in rating.participants.all():
        _push(user, f'Клиент оценил заказ #{inst.order_id}', body, f'/orders/installations/{inst.id}')
    return rating


def payment_acts(inst):
    """Подписанные акты текущего выезда — их и шлём бухгалтеру."""
    visit = inst.current_visit
    if visit is None:
        return InstallationFile.objects.none()
    return inst.files.filter(visit=visit, kind=InstallationFileKind.ACT,
                             review_status__in=['', ActReview.APPROVED])


def payment_subject(inst, installer):
    from .sms import staff_name_phone
    order = inst.order
    if order is None:
        complaint = inst.complaint
        return (f'Акт на оплату: рекламация #{complaint.pk}, заказ {complaint.order_number}, '
                f'{complaint.client_name}, монтажник {staff_name_phone(installer)[0]}')
    kp = f' (КП {order.kp_number})' if order.kp_number else ''
    if inst.complaint_id:
        return (f'Акт на оплату: рекламация #{inst.complaint_id}, заказ #{order.id}{kp}, '
                f'{order.client_name}, монтажник {staff_name_phone(installer)[0]}')
    return (f'Акт на оплату: монтаж #{inst.id}, заказ #{order.id}{kp}, {order.client_name}, '
            f'монтажник {staff_name_phone(installer)[0]}')


class PaymentEmailError(Exception):
    pass


SPB_PAYMENT_EMAILS = ('amtbuh1@yandex.ru', '9111776579@mail.ru')
SAMARA_PAYMENT_EMAILS = ('gerasimova@dveri-academy.ru',)
SHARED_PAYMENT_EMAIL = 'oplata-academy@yandex.ru'
SHARED_PAYMENT_CITIES = {'казань', 'нижний новгород'}


def _payment_city_name(city):
    return city.name.strip().casefold().removeprefix('г.').strip()


def payment_recipients(inst):
    """Почта из карточки города, с прежними адресами для СПб и Самары при пустом поле."""
    city = inst.work_city
    if not city:
        return []
    city_name = _payment_city_name(city)
    address = city.accountant_email.strip()
    if address and (address.casefold() != SHARED_PAYMENT_EMAIL or city_name in SHARED_PAYMENT_CITIES):
        return [address]
    if city_name in {'санкт-петербург', 'санкт петербург', 'спб', 'питер'}:
        return list(SPB_PAYMENT_EMAILS)
    if city_name == 'самара':
        return list(SAMARA_PAYMENT_EMAILS)
    return []


def send_to_payment(inst, estimate, actor):
    """
    Акт и КП на монтаж — бухгалтеру города и в копии салону. Письмо уходит с общего адреса,
    ответ — монтажнику (Reply-To); в теме монтажник, номер заказа и монтажа,
    в теле — смета работ и ссылка на монтаж.
    """
    from django.conf import settings
    from django.core.mail import EmailMessage
    from orders.sms_templates import _base_url
    from .sms import staff_name_phone

    recipients = payment_recipients(inst)
    if not recipients:
        raise PaymentEmailError('У города не указана почта бухгалтера — обратитесь к администратору.')
    salon = inst.work_salon
    salon_email = salon.payment_email.strip() if salon else ""
    excluded_copies = {address.casefold() for address in recipients}
    if _payment_city_name(inst.work_city) not in SHARED_PAYMENT_CITIES:
        excluded_copies.add(SHARED_PAYMENT_EMAIL)
    copies = [salon_email] if salon_email and salon_email.casefold() not in excluded_copies else []
    acts = list(payment_acts(inst))
    if not acts:
        raise PaymentEmailError('Нет подписанного акта — без него на оплату не отправить.')
    offers = inst.files.filter(kind=InstallationFileKind.INSTALLATION_KP)
    name, phone = staff_name_phone(actor)
    path = f'/complaints/{inst.complaint_id}' if inst.complaint_id else f'/orders/installations/{inst.id}'
    body = (
        f'{payment_subject(inst, actor)}\n'
        f'Статус монтажа: {inst.get_status_display()}\n'
        f'Адрес: {inst.work_source.address}\n'
        f'Карточка в программе: {_base_url()}{path}\n\n'
        f'Смета работ:\n{estimate}\n\n'
        f'{name}{", " + phone if phone else ""}'
    )
    email = EmailMessage(
        subject=payment_subject(inst, actor), body=body, from_email=settings.DEFAULT_FROM_EMAIL,
        to=recipients, cc=copies, reply_to=[actor.email] if actor.email else None,
    )
    for attachment in (*acts, *offers):
        try:
            with attachment.file.open('rb') as content:
                email.attach(attachment.name, content.read())
        except Exception as exc:  # noqa: BLE001
            raise PaymentEmailError(f'Не удалось приложить файл «{attachment.name}». Письмо не отправлено.') from exc
    try:
        email.send()
    except Exception as exc:  # noqa: BLE001
        import logging
        logging.getLogger(__name__).error('Не удалось отправить акт монтажа #%s на оплату: %s', inst.id, exc)
        raise PaymentEmailError('Письмо не отправилось — попробуйте ещё раз позже.')
    visit = inst.current_visit
    again = visit.payment_sent_at is not None
    visit.payment_sent_at, visit.payment_sent_by = timezone.now(), actor
    visit.save(update_fields=['payment_sent_at', 'payment_sent_by', 'updated_at'])
    delivered_to = recipients + copies
    inst.log(EventKind.PAYMENT_SENT, actor=actor,
             description=f'{"Повторно: " if again else ""}акт отправлен на {", ".join(delivered_to)}',
             meta={'estimate': estimate, 'recipients': delivered_to})
