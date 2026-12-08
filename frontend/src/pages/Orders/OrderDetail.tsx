import { formatMeasurementTime } from '../../utils/measurementTime'
import { canManageService, hasManagerPermissions } from '../../types/auth'
import { useEffect, useRef, useState, Fragment } from 'react'
import { useParams, Link, useNavigate } from 'react-router-dom'
import { useAuthStore } from '../../store/authStore'
import { ordersAPI } from '../../api/orders'
import { Order, MeasurementRequest, ORDER_STATUS_COLOR, DOOR_TYPE_DISPLAY, OPENING_TYPE_SHORT, OPENING_TYPE_DISPLAY, ADDON_KIND_DISPLAY, AddonKind, OpeningType } from '../../types/orders'
import NextActionBlock, { NextActionBlockHandle } from './NextActionBlock'
import OrderAssignmentForm from './OrderAssignmentForm'
import OrderStatusWorkflow from './OrderStatusWorkflow'
import MeasurementRequestForm from './MeasurementRequestForm'
import { measurementsAPI, buildRecommendationText } from '../../api/measurements'
import { Measurement, DISTANCE_PAYMENT_DISPLAY, DistancePayment } from '../../types/measurements'
import ScheduleMeasurementModal from '../Measurements/ScheduleMeasurementModal'
import OrderAttachmentsBlock from '../../components/orders/OrderAttachmentsBlock'
import MeasurementLinkSection from './MeasurementLinkSection'
import HScrollSync from '../../components/common/HScrollSync'
import LoadingOverlay from '../../components/common/LoadingOverlay'
import FileViewer from '../../components/common/FileViewer'
import { isVideoFile } from '../../utils/videoFiles'
import { formatPaymentMonth } from '../../components/orders/OrderSalesFieldsBlock'
import OrderInstallationsBlock from '../../components/installations/OrderInstallationsBlock'
import { canCreateInstallation, canSeeInstallations } from '../../types/installations'

const yesNo = (v: boolean | null | undefined, yes = 'Да', no = 'Нет') =>
  v === true ? yes : v === false ? no : '—'

const OrderDetail = () => {
  const { id } = useParams<{ id: string }>()
  const navigate = useNavigate()
  const { user } = useAuthStore()
  const [order, setOrder] = useState<Order | null>(null)
  const [isLoading, setIsLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [isDeleting, setIsDeleting] = useState(false)
  const [measurementRequest, setMeasurementRequest] = useState<MeasurementRequest | null>(null)
  const [showMrModal, setShowMrModal] = useState(false)
  // Текущий (последний) замер заказа; повторный замер — новый замер рядом с прежним
  const [measurement, setMeasurement] = useState<Measurement | null>(null)
  // Замер для связки позиций с проёмами: выбранный менеджером, по умолчанию последний
  const [linkMeasurement, setLinkMeasurement] = useState<Measurement | null>(null)
  const [showScheduleModal, setShowScheduleModal] = useState(false)
  const [viewerFile, setViewerFile] = useState<{ url: string; name: string } | null>(null)
  const [pdfGenerating, setPdfGenerating] = useState(false)
  const [recPdfGenerating, setRecPdfGenerating] = useState(false)
  const [requestingRepeat, setRequestingRepeat] = useState(false)
  const nextActionRef = useRef<NextActionBlockHandle>(null)

  const canEdit = hasManagerPermissions(user) || user?.role === 'admin'
  const canManage = canEdit || (user?.role === 'leader' || user?.role === 'multi_city_leader' || user?.role === 'group_leader')
  const canUploadAttachments = canEdit || canManageService(user) || (user?.role === 'leader' || user?.role === 'multi_city_leader' || user?.role === 'group_leader')
  // «Неактуален» доступен с момента заявки: клиент может отказаться до того,
  // как СМ назначил дату и замер вообще появился.
  const irrelevantPending = Boolean(
    measurementRequest?.irrelevant_requested_at && !measurementRequest?.is_irrelevant,
  )
  const canMarkIrrelevant = Boolean(
    measurementRequest && !measurementRequest.is_irrelevant && !irrelevantPending &&
    !measurement?.is_done &&
    (canManageService(user) || ['admin', 'leader', 'multi_city_leader', 'group_leader'].includes(user?.role || '')),
  )
  const canDecideIrrelevant = Boolean(
    irrelevantPending && ['manager', 'admin', 'leader', 'multi_city_leader', 'group_leader'].includes(user?.role || ''),
  )
  const [notifyingClient, setNotifyingClient] = useState(false)
  const [markingIrrelevant, setMarkingIrrelevant] = useState(false)
  const [irrelevantBusy, setIrrelevantBusy] = useState(false)
  const [showIrrelevantModal, setShowIrrelevantModal] = useState(false)
  // Окно показываем один раз за загрузку: менеджер мог закрыть его, чтобы
  // сперва посмотреть заказ, и повторно оно лезть не должно.
  const irrelevantModalShown = useRef(false)
  const [callNotifySent, setCallNotifySent] = useState(false)

  const handleNotifyClientCallFailed = async () => {
    if (!order || notifyingClient) return
    setNotifyingClient(true)
    try {
      // Шлём через заказ: работает с момента заявки, замер может быть ещё не создан
      const res = await ordersAPI.notifyClientCallFailed(order.id)
      setCallNotifySent(true)
      alert(`SMS отправлено${res.phone ? ` на ${res.phone}` : ''}`)
    } catch (e: any) {
      alert(e?.response?.data?.detail || 'Не удалось отправить уведомление')
    } finally {
      setNotifyingClient(false)
    }
  }

  const loadMeasurement = async (mr: MeasurementRequest | null, ord: Order | null = order) => {
    const list = ord?.measurements || []
    const current = list[list.length - 1]
    if (!mr || !current) {
      setMeasurement(null)
      setLinkMeasurement(null)
      return
    }
    try {
      const full = await measurementsAPI.getById(current.id)
      setMeasurement(full)
      const linkId = ord?.link_measurement_id
      setLinkMeasurement(
        linkId && linkId !== full.id ? await measurementsAPI.getById(linkId) : full,
      )
    } catch {
      setMeasurement(null)
      setLinkMeasurement(null)
    }
  }

  const handleSelectLinkMeasurement = async (measurementId: number) => {
    if (!order) return
    try {
      const data = await ordersAPI.setLinkMeasurement(order.id, measurementId)
      setOrder(data)
      await loadMeasurement(measurementRequest, data)
    } catch (err: any) {
      alert(err?.response?.data?.detail || 'Не удалось выбрать замер')
    }
  }

  useEffect(() => {
    const load = async () => {
      setIsLoading(true)
      try {
        const [data, mr] = await Promise.all([
          ordersAPI.getById(Number(id)),
          ordersAPI.getMeasurementRequest(Number(id)).catch(() => null),
        ])
        setOrder(data)
        setMeasurementRequest(mr)
        await loadMeasurement(mr, data)
      } catch (err: any) {
        setError('Заказ не найден или нет доступа')
      } finally {
        setIsLoading(false)
      }
    }
    load()
  }, [id])

  // Менеджеру сразу показываем окно: СМ пометил замер неактуальным.
  useEffect(() => {
    if (canDecideIrrelevant && !irrelevantModalShown.current) {
      irrelevantModalShown.current = true
      setShowIrrelevantModal(true)
    }
  }, [canDecideIrrelevant])

  const reloadOrder = async () => {
    try {
      const data = await ordersAPI.getById(Number(id))
      setOrder(data)
      await loadMeasurement(measurementRequest, data)
    } catch {}
  }

  const handleMarkProcessed = async () => {
    if (!measurement) return
    if (!window.confirm('Отметить замер как обработанный?')) return
    try {
      await measurementsAPI.markProcessed(measurement.id)
      await reloadOrder()
      // По ТЗ: после обработки замера сразу предлагаем указать следующее действие.
      nextActionRef.current?.promptNextAction()
    } catch (err: any) {
      alert(err.response?.data?.detail || 'Не удалось отметить как обработанный')
    }
  }

  // Повторный замер: создаётся новый замер (копия этого) тому же СМ, прежний
  // остаётся; заказ снова в «Заявка на замер»
  const handleRequestRepeat = async () => {
    if (!order || requestingRepeat || (!measurement && !measurementRequest?.is_irrelevant)) return
    const confirmation = measurement
      ? 'Назначить повторный замер? Будет создан новый замер с данными этого — он попадёт сервис-менеджеру в «Назначить замер». Этот замер сохранится.'
      : 'Подать заявку на замер повторно? Она вернётся в «Назначить замер».'
    if (!window.confirm(confirmation)) return
    const reason = measurement ? (window.prompt('Причина повторного замера (необязательно):', '') ?? '') : ''
    setRequestingRepeat(true)
    try {
      if (measurement) await measurementsAPI.requestRepeat(measurement.id, reason.trim())
      else await measurementsAPI.resubmitIrrelevantRequest(order.id)
      await reloadOrder()
    } catch (err: any) {
      alert(err?.response?.data?.detail || 'Не удалось назначить повторный замер')
    } finally {
      setRequestingRepeat(false)
    }
  }

  const handleMarkIrrelevant = async () => {
    if (!order || markingIrrelevant) return
    if (!confirm('Пометить замер как неактуальный? Решение примет менеджер — до этого заявка останется в работе.')) return
    const reason = prompt('Причина (её увидит менеджер):', '') ?? ''
    setMarkingIrrelevant(true)
    try {
      await measurementsAPI.markIrrelevant(order.id, reason.trim())
      await reloadOrder()
    } catch (err: any) {
      alert(err?.response?.data?.detail || 'Не удалось пометить замер неактуальным')
    } finally {
      setMarkingIrrelevant(false)
    }
  }

  const handleIrrelevantDecision = async (confirmed: boolean) => {
    if (!order || irrelevantBusy) return
    setIrrelevantBusy(true)
    try {
      if (confirmed) {
        await measurementsAPI.confirmIrrelevant(order.id)
      } else {
        await measurementsAPI.keepRelevant(order.id)
      }
      setShowIrrelevantModal(false)
      await reloadOrder()
    } catch (err: any) {
      alert(err?.response?.data?.detail || 'Не удалось сохранить решение')
    } finally {
      setIrrelevantBusy(false)
    }
  }

  const handleDownloadMeasurementPdf = async () => {
    if (!measurement || pdfGenerating) return
    setPdfGenerating(true)
    try {
      await measurementsAPI.openBlankPdf(measurement.id)
    } catch {
      alert('Не удалось сформировать PDF замера')
    } finally {
      setPdfGenerating(false)
    }
  }

  const handleDownloadRecommendationsPdf = async () => {
    if (!measurement || recPdfGenerating) return
    setRecPdfGenerating(true)
    try {
      await measurementsAPI.openRecommendationsPdf(measurement.id)
    } catch (err: any) {
      alert(err.response?.data?.detail || 'Не удалось сформировать PDF рекомендаций')
    } finally {
      setRecPdfGenerating(false)
    }
  }

  const handleCopyRecommendationsLink = async () => {
    if (!measurement?.client_access_token) return
    const url = measurementsAPI.getRecommendationsLink(measurement)
    try {
      await navigator.clipboard.writeText(url)
      alert('Ссылка на рекомендации скопирована:\n' + url)
    } catch {
      window.prompt('Ссылка на рекомендации (скопируйте):', url)
    }
  }

  const handleCopyClientLink = async () => {
    if (!measurement?.client_access_token) return
    const url = measurementsAPI.getClientLink(measurement)
    try {
      await navigator.clipboard.writeText(url)
      alert('Ссылка для клиента скопирована:\n' + url)
    } catch {
      window.prompt('Ссылка для клиента (скопируйте):', url)
    }
  }

  const handleAdjustDoor = async (
    itemId: number,
    recDoorH: number | null,
    recDoorW: number | null,
    // Двустворчатая: ширины полотен строкой-суммой («800 + 800»)
    recDoorWParts?: string,
  ) => {
    if (!recDoorH && !recDoorW) {
      alert('Нет данных рекомендованной двери в замере')
      return
    }
    if (!window.confirm(
      `Установить размер двери ${recDoorH ?? '—'}×${recDoorWParts || recDoorW || '—'} (из замера)? Рек. проём пересчитается.`,
    )) return
    try {
      await ordersAPI.updateItem(itemId, {
        door_height: recDoorH,
        door_width: recDoorW,
        ...(recDoorWParts ? { door_width_parts: recDoorWParts } : {}),
        recommended_opening_height: recDoorH ? recDoorH + 70 : null,
        recommended_opening_width: recDoorW ? recDoorW + 100 : null,
      })
      await reloadOrder()
    } catch (e: any) {
      alert(e?.response?.data?.detail || 'Не удалось изменить размер двери')
    }
  }

  const handleDelete = async () => {
    if (!order || !window.confirm(`Удалить заказ #${order.id}?`)) return
    setIsDeleting(true)
    try {
      await ordersAPI.delete(order.id)
      navigate('/orders')
    } catch {
      alert('Не удалось удалить заказ')
      setIsDeleting(false)
    }
  }

  const formatDate = (d: string | null) => {
    if (!d) return '—'
    return new Date(d).toLocaleDateString('ru-RU', { day: 'numeric', month: 'long', year: 'numeric' })
  }

  const formatDateTime = (d: string) => {
    return new Date(d).toLocaleString('ru-RU', {
      day: 'numeric', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit',
    })
  }

  if (isLoading) {
    return (
      <div className="flex justify-center items-center h-64">
        <div className="animate-spin rounded-full h-12 w-12 border-b-2 border-primary-600" />
      </div>
    )
  }

  if (error || !order) {
    return (
      <div className="container mx-auto px-4 py-8">
        <div className="bg-red-50 border border-red-200 text-red-700 px-4 py-6 rounded-xl">
          <h2 className="text-lg font-semibold mb-2">Ошибка</h2>
          <p>{error}</p>
          <Link to="/orders" className="mt-3 inline-block text-sm text-red-600 hover:underline">← К списку заказов</Link>
        </div>
      </div>
    )
  }

  const salon = order.salon as any
  const planUrl = measurement?.opening_plan_url
  const planName = measurement?.opening_plan_urls?.find((file) => file.url === planUrl)?.name
  const planLabel = planUrl && isVideoFile(planUrl) ? 'Видео из заявки' : 'План открывания'

  return (
    <div className="container mx-auto px-4 py-6 max-w-5xl">
      {/* Хлебные крошки */}
      <div className="flex items-center gap-2 text-sm text-gray-500 mb-4">
        <Link to="/orders" className="hover:text-primary-600">Заказы</Link>
        <span>/</span>
        <span className="text-gray-900">Заказ #{order.id}</span>
      </div>

      {/* Предупреждение о невозможности подъёма */}
      {order.lift_impossible_warning && (
        <div className="bg-red-50 border border-red-200 text-red-700 px-4 py-3 rounded-xl mb-4 font-medium flex items-center gap-2">
          <svg className="h-5 w-5 flex-shrink-0" fill="none" stroke="currentColor" viewBox="0 0 24 24">
            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M12 9v2m0 4h.01m-6.938 4h13.856c1.54 0 2.502-1.667 1.732-3L13.732 4c-.77-1.333-2.694-1.333-3.464 0L3.34 16c-.77 1.333.192 3 1.732 3z" />
          </svg>
          {order.lift_impossible_warning}
        </div>
      )}

      {/* Шапка */}
      <div className="flex flex-wrap items-start justify-between gap-3 mb-6">
        <div className="min-w-0">
          <h1 className="text-2xl font-bold text-gray-900">{order.client_name}</h1>
          <div className="flex items-center gap-3 mt-2">
            <span className={`inline-flex px-3 py-1 text-sm font-medium rounded-full ${ORDER_STATUS_COLOR[order.status]}`}>
              {order.status_display}
            </span>
            {order.kp_number && (
              <span className="text-sm text-gray-500">КП: {order.kp_number}</span>
            )}
          </div>
        </div>
        {canEdit && (
          <div className="flex flex-wrap items-center gap-2">
            {measurement?.is_done && (
              <button
                onClick={handleDownloadMeasurementPdf}
                disabled={pdfGenerating}
                className="inline-flex items-center px-3 py-2 text-sm font-medium text-gray-700 bg-gray-100 hover:bg-gray-200 rounded-xl transition-all disabled:opacity-60 disabled:cursor-not-allowed"
              >
                <svg className="h-4 w-4 mr-1.5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                  <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M4 16v1a3 3 0 003 3h10a3 3 0 003-3v-1m-4-4l-4 4m0 0l-4-4m4 4V4" />
                </svg>
                {pdfGenerating ? 'Формируем PDF…' : 'Скачать замер PDF'}
              </button>
            )}
            <Link
              to={`/orders/${order.id}/pretty-offer`}
              className="inline-flex items-center px-3 py-2 text-sm font-medium text-white bg-primary-600 hover:bg-primary-700 rounded-xl transition-all"
              title="Презентационное КП для клиента: слайд на каждый проём с картинкой двери"
            >
              <svg className="h-4 w-4 mr-1.5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M4 16l4.586-4.586a2 2 0 012.828 0L16 16m-2-2l1.586-1.586a2 2 0 012.828 0L20 14m-6-6h.01M6 20h12a2 2 0 002-2V6a2 2 0 00-2-2H6a2 2 0 00-2 2v12a2 2 0 002 2z" />
              </svg>
              Красивое КП
            </Link>
            <Link
              to={`/orders/${order.id}/replace-kp`}
              className="inline-flex items-center px-3 py-2 text-sm font-medium text-orange-700 bg-orange-50 hover:bg-orange-100 rounded-xl transition-all"
              title="Загрузить другое КП через парсинг: шапка и позиции будут заменены, замер сохранится"
            >
              <svg className="h-4 w-4 mr-1.5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15" />
              </svg>
              Заменить КП
            </Link>
            <Link
              to={`/orders/${order.id}/add-kp`}
              className="inline-flex items-center px-3 py-2 text-sm font-medium text-emerald-700 bg-emerald-50 hover:bg-emerald-100 rounded-xl transition-all"
              title="Прикрепить ещё одно КП: его позиции добавятся к имеющимся по категориям, ничего не удаляется"
            >
              <svg className="h-4 w-4 mr-1.5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M12 4v16m8-8H4" />
              </svg>
              Добавить КП
            </Link>
            {/* Заявку можно создавать/редактировать только пока замер не выполнен.
                Заказ вернули из «Не актуален» в «Создан» — заявку подают заново,
                даже если прежний замер выполнен: по ней будет новый замер */}
            {(!measurement?.is_done || ['draft', 'active'].includes(order.status)) && (
              <button
                onClick={() => setShowMrModal(true)}
                className="inline-flex items-center px-3 py-2 text-sm font-medium text-blue-700 bg-blue-50 hover:bg-blue-100 rounded-xl transition-all"
              >
                <svg className="h-4 w-4 mr-1.5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                  <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M9 5H7a2 2 0 00-2 2v12a2 2 0 002 2h10a2 2 0 002-2V7a2 2 0 00-2-2h-2M9 5a2 2 0 002 2h2a2 2 0 002-2M9 5a2 2 0 012-2h2a2 2 0 012 2" />
                </svg>
                {/* У заказа в «Создан» заявка может остаться с прошлого раза (вернули из
                    «Не актуален») — её сохранение подаёт заявку заново */}
                {measurementRequest && !['draft', 'active'].includes(order.status)
                  ? 'Изменить заявку на замер'
                  : 'Заявка на замер'}
              </button>
            )}
            <Link
              to={`/complaints/create?order=${order.id}`}
              className="inline-flex items-center px-3 py-2 text-sm font-medium text-red-700 bg-red-50 hover:bg-red-100 rounded-xl transition-all"
            >
              Создать рекламацию
            </Link>
            <Link
              to={`/orders/${order.id}/history`}
              className="inline-flex items-center px-3 py-2 text-sm font-medium text-purple-700 bg-purple-50 hover:bg-purple-100 rounded-xl transition-all"
            >
              <svg className="h-4 w-4 mr-1.5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M12 8v4l3 3m6-3a9 9 0 11-18 0 9 9 0 0118 0z" />
              </svg>
              История
            </Link>
            <Link
              to={`/orders/${order.id}/edit`}
              className="inline-flex items-center px-4 py-2 text-sm font-medium text-white bg-primary-600 hover:bg-primary-700 rounded-xl transition-all"
            >
              <svg className="h-4 w-4 mr-1.5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M11 5H6a2 2 0 00-2 2v11a2 2 0 002 2h11a2 2 0 002-2v-5m-1.414-9.414a2 2 0 112.828 2.828L11.828 15H9v-2.828l8.586-8.586z" />
              </svg>
              Редактировать
            </Link>
            <button
              onClick={handleDelete}
              disabled={isDeleting}
              className="inline-flex items-center px-3 py-2 text-sm font-medium text-red-600 hover:bg-red-50 rounded-xl transition-all"
            >
              <svg className="h-4 w-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M19 7l-.867 12.142A2 2 0 0116.138 21H7.862a2 2 0 01-1.995-1.858L5 7m5 4v6m4-6v6m1-10V4a1 1 0 00-1-1h-4a1 1 0 00-1 1v3M4 7h16" />
              </svg>
            </button>
          </div>
        )}
      </div>

      {/* Воркфлоу статусов + подсказки + даты производства */}
      <div className="mb-6">
        <OrderStatusWorkflow order={order} canManage={canManage} onChanged={reloadOrder} />
      </div>

      {/* Статус и дата монтажа из ТЗ — отдельно от статуса жизненного цикла заказа */}
      {canSeeInstallations(user?.role) && !user?.measurements_only && (
        <OrderInstallationsBlock
          orderId={order.id}
          orderStatus={order.status}
          notNeededAt={order.installation_not_needed_at}
          canCreate={canCreateInstallation(user?.role)}
          onChanged={reloadOrder}
        />
      )}

      <div className="grid grid-cols-1 md:grid-cols-2 gap-4 mb-6">
        {/* Основная информация */}
        <div className="bg-white rounded-xl shadow-sm border border-gray-200 p-4">
          <h2 className="text-sm font-semibold text-gray-700 mb-3 uppercase tracking-wider">Клиент</h2>
          <dl className="space-y-2 text-sm">
            <div className="flex justify-between">
              <dt className="text-gray-500">Имя</dt>
              <dd className="font-medium text-gray-900">{order.client_name}</dd>
            </div>
            {order.contact_phone && (
              <div className="flex justify-between">
                <dt className="text-gray-500">Телефон</dt>
                <dd className="font-medium">
                  <a href={`tel:${order.contact_phone}`} className="text-primary-600 hover:underline">
                    {order.contact_phone}
                  </a>
                </dd>
              </div>
            )}
            {order.address && (
              <div className="flex justify-between">
                <dt className="text-gray-500">Адрес</dt>
                <dd className="font-medium text-gray-900 text-right max-w-[250px]">{order.address}</dd>
              </div>
            )}
          </dl>
        </div>

        {/* Салон и менеджер */}
        <div className="bg-white rounded-xl shadow-sm border border-gray-200 p-4">
          <h2 className="text-sm font-semibold text-gray-700 mb-3 uppercase tracking-wider">Салон и менеджер</h2>
          <dl className="space-y-2 text-sm">
            <div className="flex justify-between">
              <dt className="text-gray-500">Салон</dt>
              <dd className="font-medium text-gray-900">{typeof salon === 'object' ? salon.name : '—'}</dd>
            </div>
            {typeof salon === 'object' && salon.address && (
              <div className="flex justify-between">
                <dt className="text-gray-500">Адрес салона</dt>
                <dd className="text-gray-700">{salon.address}</dd>
              </div>
            )}
            <div className="flex justify-between">
              <dt className="text-gray-500">Менеджер</dt>
              <dd className="font-medium text-gray-900">{order.manager.full_name}</dd>
            </div>
            {order.has_designer != null && (
              <div className="flex justify-between gap-3">
                <dt className="text-gray-500">Дизайнер</dt>
                <dd className="text-right text-gray-900">
                  {order.has_designer && order.designer ? (
                    <>
                      <div className="font-medium">{order.designer.full_name}</div>
                      <div className="text-xs text-gray-500">
                        {order.designer.phone}
                        {order.designer.studio && <> · {order.designer.studio}</>}
                        {order.designer.bonus_percent != null && <> · бонус {order.designer.bonus_percent}%</>}
                      </div>
                    </>
                  ) : 'Нет'}
                </dd>
              </div>
            )}
            {order.payment_month && (
              <div className="flex justify-between">
                <dt className="text-gray-500">Оплата планируется</dt>
                <dd className="text-gray-900">{formatPaymentMonth(order.payment_month)}</dd>
              </div>
            )}
            {order.order_probability && (
              <div className="flex justify-between">
                <dt className="text-gray-500">Вероятность оформления</dt>
                <dd className="text-gray-900">{order.order_probability_display}</dd>
              </div>
            )}
            {order.designer_paid_at && (
              <div className="flex justify-between gap-3">
                <dt className="text-gray-500">Выплачено дизайнеру</dt>
                <dd className="text-right text-gray-900">
                  <div className="font-medium">
                    {Number(order.designer_paid_amount).toLocaleString('ru-RU', { maximumFractionDigits: 2 })} ₽
                  </div>
                  <div className="text-xs text-gray-500">
                    {formatDate(order.designer_paid_at)}
                    {order.designer_paid_by_name && <> · {order.designer_paid_by_name}</>}
                  </div>
                </dd>
              </div>
            )}
          </dl>
          {(user?.role === 'leader' || user?.role === 'multi_city_leader' || user?.role === 'group_leader') && (
            <OrderAssignmentForm key={order.id} order={order} onSaved={reloadOrder} />
          )}
        </div>

        {/* КП и условия */}
        <div className="bg-white rounded-xl shadow-sm border border-gray-200 p-4">
          <h2 className="text-sm font-semibold text-gray-700 mb-3 uppercase tracking-wider">КП и объект</h2>
          <dl className="space-y-2 text-sm">
            {order.kp_number && (
              <div className="flex justify-between">
                <dt className="text-gray-500">Номер КП</dt>
                <dd className="font-medium text-gray-900">{order.kp_number}</dd>
              </div>
            )}
            {order.kp_date && (
              <div className="flex justify-between">
                <dt className="text-gray-500">Дата КП</dt>
                <dd className="text-gray-900">{formatDate(order.kp_date)}</dd>
              </div>
            )}
            <div className="flex justify-between">
              <dt className="text-gray-500">Лифт</dt>
              <dd className="text-gray-900">
                {order.lift_available === true ? 'Есть' : order.lift_available === false ? 'Нет' : '—'}
              </dd>
            </div>
            <div className="flex justify-between">
              <dt className="text-gray-500">Лестница</dt>
              <dd className="text-gray-900">
                {order.stairs_available === true ? 'Есть' : order.stairs_available === false ? 'Нет' : '—'}
              </dd>
            </div>
            {order.floor_readiness && (
              <div className="flex justify-between">
                <dt className="text-gray-500">Готовность пола</dt>
                <dd className="text-gray-900">{order.floor_readiness}</dd>
              </div>
            )}
          </dl>
          {order.commercial_offer_url && (
            <div className="mt-3 pt-3 border-t border-gray-100">
              {/* Через FileViewer, а не target="_blank": в PWA на iOS файл открывался без кнопки закрытия */}
              <button
                type="button"
                onClick={() => setViewerFile({ url: order.commercial_offer_url!, name: 'Коммерческое предложение' })}
                className="inline-flex items-center text-sm text-primary-600 hover:underline"
              >
                <svg className="h-4 w-4 mr-1" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                  <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M9 12h6m-6 4h6m2 5H7a2 2 0 01-2-2V5a2 2 0 012-2h5.586a1 1 0 01.707.293l5.414 5.414a1 1 0 01.293.707V19a2 2 0 01-2 2z" />
                </svg>
                Коммерческое предложение
              </button>
            </div>
          )}
        </div>

        {/* Служебная */}
        <div className="bg-white rounded-xl shadow-sm border border-gray-200 p-4">
          <h2 className="text-sm font-semibold text-gray-700 mb-3 uppercase tracking-wider">Служебная</h2>
          <dl className="space-y-2 text-sm">
            <div className="flex justify-between">
              <dt className="text-gray-500">Создан</dt>
              <dd className="text-gray-900">{formatDateTime(order.created_at)}</dd>
            </div>
            <div className="flex justify-between">
              <dt className="text-gray-500">Обновлён</dt>
              <dd className="text-gray-900">{formatDateTime(order.updated_at)}</dd>
            </div>
            {order.last_activity_at && (
              <>
                <div className="flex justify-between">
                  <dt className="text-gray-500">Последняя активность</dt>
                  <dd className="text-gray-900">{formatDateTime(order.last_activity_at)}</dd>
                </div>
                <div className="flex justify-between">
                  <dt className="text-gray-500">Вид активности</dt>
                  <dd className="text-gray-700">{order.last_activity_kind_display}</dd>
                </div>
              </>
            )}
          </dl>
          {order.comment && (
            <div className="mt-3 pt-3 border-t border-gray-100">
              <p className="text-xs text-gray-500 mb-1">Комментарий</p>
              <p className="text-sm text-gray-700">{order.comment}</p>
            </div>
          )}
        </div>
      </div>

      {/* Документы и фото/видео по заказу (лист «Заказ» в ТЗ) */}
      <div className="bg-white rounded-xl shadow-sm border border-gray-200 p-4 mb-6">
        <h2 className="text-sm font-semibold text-gray-700 mb-3 uppercase tracking-wider">
          Документы и фото / видео
        </h2>
        <p className="text-xs text-gray-500 mb-3">
          Вложения по всему заказу. По проёмам — в таблице позиций ниже.
        </p>
        <OrderAttachmentsBlock
          orderId={order.id}
          attachments={order.attachments || []}
          canEdit={canUploadAttachments}
          onUpdate={reloadOrder}
        />

        {/* Документы и фото из замера (загружены СМ) */}
        {measurement && measurement.attachments && measurement.attachments.length > 0 && (
          <div className="mt-4 pt-4 border-t border-gray-100">
            <h3 className="text-xs font-semibold text-cyan-700 uppercase tracking-wider mb-2">
              Документы из замера ({measurement.attachments.length})
            </h3>
            <ul className="flex flex-wrap gap-2">
              {measurement.attachments.map((a) => (
                <li key={a.id}>
                  <button
                    type="button"
                    onClick={() => a.file_url && setViewerFile({ url: a.file_url, name: a.name || 'Файл из замера' })}
                    className="inline-flex items-center gap-1.5 px-3 py-1.5 text-xs text-cyan-700 bg-cyan-50 border border-cyan-200 rounded-lg hover:bg-cyan-100"
                  >
                    <svg className="h-4 w-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                      <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M7 21h10a2 2 0 002-2V9.414a1 1 0 00-.293-.707l-5.414-5.414A1 1 0 0012.586 3H7a2 2 0 00-2 2v14a2 2 0 002 2z" />
                    </svg>
                    {a.name || 'файл'}
                    {a.opening != null && <span className="text-cyan-500">(проём)</span>}
                  </button>
                </li>
              ))}
            </ul>
            {planUrl && (
              <button
                type="button"
                onClick={() => setViewerFile({ url: planUrl, name: planName || planLabel })}
                className="mt-2 inline-flex items-center gap-1.5 px-3 py-1.5 text-xs text-cyan-700 bg-cyan-50 border border-cyan-200 rounded-lg hover:bg-cyan-100"
              >
                {planLabel}
              </button>
            )}
          </div>
        )}
      </div>

      {/* Заявка на замер (если создана) + Следующее действие */}
      <div className="grid grid-cols-1 md:grid-cols-2 gap-4 mb-4">
        {measurementRequest && (
          <div className="bg-white rounded-xl shadow-sm border border-blue-200 p-4 ring-1 ring-blue-100">
            <div className="flex items-center justify-between mb-3">
              <h2 className="text-sm font-semibold text-blue-700 uppercase tracking-wider">Заявка на замер</h2>
              {/* Менеджер может редактировать заявку, пока замер не выполнен */}
              {canEdit && !measurement?.is_done && (
                <button
                  onClick={() => setShowMrModal(true)}
                  className="inline-flex items-center gap-1 text-xs font-medium text-blue-700 hover:text-blue-900"
                >
                  <svg className="h-4 w-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                    <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M11 5H6a2 2 0 00-2 2v11a2 2 0 002 2h11a2 2 0 002-2v-5m-1.414-9.414a2 2 0 112.828 2.828L11.828 15H9v-2.828l8.586-8.586z" />
                  </svg>
                  Изменить
                </button>
              )}
            </div>
            <dl className="space-y-1.5 text-sm">
              <div className="flex justify-between">
                <dt className="text-gray-500">Контактное лицо</dt>
                <dd className="font-medium text-gray-900">{measurementRequest.contact_name}</dd>
              </div>
              {measurementRequest.contact_position && (
                <div className="flex justify-between">
                  <dt className="text-gray-500">Должность</dt>
                  <dd className="text-gray-700">{measurementRequest.contact_position}</dd>
                </div>
              )}
              <div className="flex justify-between">
                <dt className="text-gray-500">Телефон</dt>
                <dd>
                  <a href={`tel:${measurementRequest.contact_phone}`} className="text-primary-600 hover:underline">
                    {measurementRequest.contact_phone}
                  </a>
                </dd>
              </div>
              {measurementRequest.desired_date && (
                <div className="flex justify-between">
                  <dt className="text-gray-500">Желаемая дата</dt>
                  <dd className="text-gray-900">{formatDate(measurementRequest.desired_date)}</dd>
                </div>
              )}
              <div className="flex justify-between">
                <dt className="text-gray-500">Кто оплачивает</dt>
                <dd className="text-gray-900">{measurementRequest.payer_display}</dd>
              </div>
              {(measurementRequest.files || []).length > 0 && (
                <div className="flex justify-between gap-3">
                  <dt className="text-gray-500 shrink-0">Вложения</dt>
                  <dd className="text-right">
                    {/* Открываем через FileViewer, а не target="_blank": в PWA на iOS
                        новая вкладка открывается без браузерных кнопок и файл нельзя закрыть */}
                    {measurementRequest.files.map((f, idx) => (
                      <button
                        key={f.id ?? `plan-${idx}`}
                        type="button"
                        onClick={() => setViewerFile({ url: f.url, name: f.name })}
                        className="text-primary-600 hover:underline block truncate max-w-[220px] ml-auto"
                      >
                        {f.name}
                      </button>
                    ))}
                  </dd>
                </div>
              )}
              {measurementRequest.comment && (
                <div className="pt-2 border-t border-blue-100 mt-2">
                  <p className="text-xs text-gray-500 mb-1">Комментарий</p>
                  <p className="text-sm text-gray-700">{measurementRequest.comment}</p>
                </div>
              )}
            </dl>
          </div>
        )}
        <NextActionBlock
          ref={nextActionRef}
          orderId={order.id}
          canEdit={canEdit}
          onStatusChanged={() => reloadOrder()}
          inactiveReason={
            order.status === 'completed' ? 'Заказ выполнен — задачи по нему больше не ведутся.'
              : order.status === 'cancelled' ? 'Заказ не актуален — задачи по нему не ведутся.'
              : null
          }
        />
      </div>

      {/* Замер */}
      {measurementRequest && (
        <div className="bg-white rounded-xl shadow-sm border border-cyan-200 ring-1 ring-cyan-100 p-4 mb-4">
          <div className="flex items-center justify-between mb-3">
            <div className="flex items-center gap-2 flex-wrap">
              <h2 className="text-sm font-semibold text-cyan-700 uppercase tracking-wider">Замер</h2>
              {measurementRequest?.is_irrelevant && (
                <span className="px-2 py-0.5 text-xs font-medium rounded-full bg-gray-300 text-gray-800">
                  Неактуален
                </span>
              )}
              {irrelevantPending && (
                <span className="px-2 py-0.5 text-xs font-medium rounded-full bg-orange-100 text-orange-800">
                  Помечен неактуальным — ждёт решения менеджера
                </span>
              )}
            </div>
            <div className="flex items-center gap-2">
              {measurement ? (
                <>
                  <Link
                    to={`/measurements/${measurement.id}`}
                    className="px-3 py-1.5 text-sm font-medium text-white bg-cyan-600 hover:bg-cyan-700 rounded-lg"
                  >
                    Открыть замер →
                  </Link>
                  {/* Перенос даты уже назначенного, но ещё не выполненного замера */}
                  {!measurement.is_done && !measurementRequest.is_irrelevant && (canManage || canManageService(user)) && (
                    <button
                      onClick={() => setShowScheduleModal(true)}
                      className="px-3 py-1.5 text-sm font-medium text-blue-700 bg-blue-50 border border-blue-200 hover:bg-blue-100 rounded-lg"
                      title="Изменить дату и время замера (клиенту уйдёт SMS)"
                    >
                      {measurement.measurement_date ? '📅 Перенести замер' : '📅 Назначить дату замера'}
                    </button>
                  )}
                </>
              ) : (
                !measurementRequest.is_irrelevant && (canManageService(user) || ['admin', 'leader', 'multi_city_leader', 'group_leader'].includes(user?.role || '')) && (
                  <button
                    onClick={() => setShowScheduleModal(true)}
                    className="px-3 py-1.5 text-sm font-medium text-white bg-blue-600 hover:bg-blue-700 rounded-lg"
                  >
                    Назначить дату замера
                  </button>
                )
              )}
              {/* «Неактуален» — тоже с момента заявки: клиент может отказаться
                  до того, как СМ назначил дату */}
              {canMarkIrrelevant && (
                <button
                  onClick={handleMarkIrrelevant}
                  disabled={markingIrrelevant}
                  className="px-3 py-1.5 text-sm font-medium text-gray-700 bg-gray-100 border border-gray-300 hover:bg-gray-200 rounded-lg disabled:opacity-60"
                  title="Замер не нужен: клиент отказался, объект не готов. Решение примет менеджер"
                >
                  {markingIrrelevant ? 'Помечаем…' : 'Неактуален'}
                </button>
              )}
              {canDecideIrrelevant && (
                <button
                  onClick={() => setShowIrrelevantModal(true)}
                  className="px-3 py-1.5 text-sm font-medium text-orange-800 bg-orange-100 border border-orange-300 hover:bg-orange-200 rounded-lg"
                >
                  Решить по неактуальности
                </button>
              )}
              {/* Недозвон: кнопка у СМ с момента заявки (замер может быть ещё не создан) */}
              {!measurement?.is_done && (canManageService(user) || user?.role === 'admin') && (
                <button
                  onClick={handleNotifyClientCallFailed}
                  disabled={notifyingClient}
                  className="px-3 py-1.5 text-sm font-medium text-amber-700 bg-amber-50 border border-amber-200 hover:bg-amber-100 rounded-lg disabled:opacity-60"
                  title="SMS клиенту: «Не дозвонились по замеру»"
                >
                  {notifyingClient ? 'Отправляем…' : callNotifySent ? '↻ Повторно отправить' : '📵 Не дозвонились — уведомить'}
                </button>
              )}
              {measurement && measurement.is_done && !measurement.is_processed && canEdit && (
                <button
                  onClick={handleMarkProcessed}
                  className="px-3 py-1.5 text-sm font-medium text-white bg-emerald-700 hover:bg-emerald-800 rounded-lg"
                >
                  ✓ Замер обработан
                </button>
              )}
              {(measurement?.is_done || measurementRequest.is_irrelevant) && canManage && (
                <button
                  onClick={handleRequestRepeat}
                  disabled={requestingRepeat}
                  className="px-3 py-1.5 text-sm font-medium text-amber-800 bg-amber-100 border border-amber-300 hover:bg-amber-200 rounded-lg disabled:opacity-60"
                  title="Вернуть замер сервис-менеджеру на повторный выезд"
                >
                  {requestingRepeat ? 'Назначаем…' : '↻ Повторный замер'}
                </button>
              )}
              {measurement && measurement.is_done && (
                <>
                  <button
                    onClick={handleDownloadMeasurementPdf}
                    disabled={pdfGenerating}
                    className="px-3 py-1.5 text-sm font-medium text-gray-700 bg-gray-100 hover:bg-gray-200 rounded-lg disabled:opacity-60 disabled:cursor-not-allowed"
                  >
                    {pdfGenerating ? '⏳ Формируем PDF…' : '📄 Скачать замер PDF'}
                  </button>
                  <button
                    onClick={handleCopyClientLink}
                    className="px-3 py-1.5 text-sm font-medium text-gray-700 bg-gray-100 hover:bg-gray-200 rounded-lg"
                  >
                    🔗 Ссылка для клиента
                  </button>
                </>
              )}
              {/* Финальный бланк «Рекомендации» — только после обработки замера менеджером */}
              {measurement && measurement.is_processed && canEdit && (
                <>
                  <button
                    onClick={handleDownloadRecommendationsPdf}
                    disabled={recPdfGenerating}
                    className="px-3 py-1.5 text-sm font-medium text-white bg-indigo-600 hover:bg-indigo-700 rounded-lg disabled:opacity-60 disabled:cursor-not-allowed"
                    title="Скачать/распечатать бланк «Рекомендации по подготовке дверных проёмов»"
                  >
                    {recPdfGenerating ? '⏳ Формируем…' : '📋 Рекомендации PDF'}
                  </button>
                  <button
                    onClick={handleCopyRecommendationsLink}
                    className="px-3 py-1.5 text-sm font-medium text-indigo-700 bg-indigo-50 border border-indigo-200 hover:bg-indigo-100 rounded-lg"
                    title="Скопировать ссылку на рекомендации для отправки клиенту"
                  >
                    🔗 Отправить рекомендации
                  </button>
                </>
              )}
            </div>
          </div>
          {measurement ? (
            <dl className="grid grid-cols-1 md:grid-cols-2 gap-2 text-sm">
              <div className="flex justify-between">
                <dt className="text-gray-500">Дата замера</dt>
                <dd className="font-medium text-gray-900">
                  {measurement.measurement_date
                    ? formatMeasurementTime(measurement.measurement_date, measurement.measurement_end)
                    : 'не назначена'}
                </dd>
              </div>
              <div className="flex justify-between">
                <dt className="text-gray-500">Сервис-менеджер</dt>
                <dd className="text-gray-900">{measurement.service_manager_name || '—'}</dd>
              </div>
              <div className="flex justify-between">
                <dt className="text-gray-500">Проёмы</dt>
                <dd className="text-gray-900">{measurement.openings.length} шт</dd>
              </div>
              {measurement.previous && (
                <div className="flex justify-between">
                  <dt className="text-gray-500">Повторный замер</dt>
                  <dd className="text-amber-700 font-medium text-right">
                    к замеру №{measurement.previous}
                    {measurement.repeat_reason ? ` — ${measurement.repeat_reason}` : ''}
                  </dd>
                </div>
              )}
              <div className="flex justify-between">
                <dt className="text-gray-500">Статус</dt>
                <dd>
                  {measurement.is_processed
                    ? <span className="text-emerald-700 font-medium">✓ обработан</span>
                    : measurement.is_done
                      ? <span className="text-green-700 font-medium">✓ выполнен</span>
                      : measurement.measurement_date
                        ? <span className="text-cyan-700">запланирован</span>
                        : <span className="text-amber-700">ожидает назначения</span>}
                </dd>
              </div>
            </dl>
          ) : (
            <p className="text-sm text-gray-500">Замер ещё не создан. Когда СМ назначит дату, замер появится здесь.</p>
          )}
          {/* Все замеры заказа по порядку: прежние сохраняются, повторный — отдельный замер */}
          {(order.measurements?.length || 0) > 1 && (
            <div className="mt-3 pt-3 border-t border-gray-100">
              <div className="text-xs font-semibold text-gray-500 uppercase tracking-wider mb-2">Замеры по заказу</div>
              <ol className="space-y-1 text-sm">
                {order.measurements!.map((mb, i) => (
                  <li key={mb.id} className="flex flex-wrap items-center gap-x-2">
                    <span className="text-gray-400">{i + 1}.</span>
                    <Link to={`/measurements/${mb.id}`} className="font-medium text-primary-600 hover:underline">
                      Замер №{mb.id}
                    </Link>
                    {mb.previous_id && <span className="text-xs text-amber-700">повторный к №{mb.previous_id}</span>}
                    <span className="text-xs text-gray-500">
                      {mb.is_processed ? 'обработан' : mb.is_done ? 'выполнен' : mb.measurement_date ? 'запланирован' : 'ожидает назначения'}
                      {mb.done_at ? ` · ${new Date(mb.done_at).toLocaleDateString('ru-RU')}` : ''}
                      {mb.service_manager_name ? ` · ${mb.service_manager_name}` : ''}
                    </span>
                  </li>
                ))}
              </ol>
            </div>
          )}
        </div>
      )}

      {/* Условия объекта — заполняет СМ в замере; менеджеру видно здесь, не открывая замер */}
      {measurement && (
        <div className="bg-white rounded-xl shadow-sm border border-gray-200 p-4 mb-4">
          <h2 className="text-sm font-semibold text-gray-700 uppercase tracking-wider mb-3">Условия объекта</h2>
          <dl className="grid grid-cols-1 md:grid-cols-2 gap-x-8 gap-y-2 text-sm">
            {([
              ['Подъём на лифте', yesNo(measurement.lift_available)],
              ['Подъём по лестнице', yesNo(measurement.stairs_available)],
              ['Пронос до подъезда', yesNo(measurement.carry_to_entrance, 'Нужен', 'Не нужен')],
              ['Этаж', measurement.floor_number || '—'],
              ['Готовность пола', measurement.floor_readiness || '—'],
              ['Оплата удалённости', measurement.distance_payment
                ? DISTANCE_PAYMENT_DISPLAY[measurement.distance_payment as DistancePayment] : '—'],
              ['Расстояние', measurement.distance_km ? `${Number(measurement.distance_km)} км` : '—'],
              ['Замер оплачен на месте', measurement.paid_on_site ? 'Да' : 'Нет'],
            ] as [string, string][]).map(([label, value]) => (
              <div key={label} className="flex justify-between gap-3">
                <dt className="text-gray-500">{label}</dt>
                <dd className="text-gray-900 text-right">{value}</dd>
              </div>
            ))}
          </dl>
          {measurement.lift_impossible_warning && (
            <div className="mt-3 bg-red-50 border border-red-200 text-red-700 px-3 py-2 rounded-lg text-sm font-medium">
              ⚠️ {measurement.lift_impossible_warning}
            </div>
          )}
        </div>
      )}

      {/* Связка позиций КП с проёмами замера — только менеджер/admin (СМ не имеет прав) */}
      {linkMeasurement && canEdit && (order.measurements || []).some((mb) => mb.is_done) && (
        <MeasurementLinkSection
          order={order}
          measurement={linkMeasurement}
          measurements={order.measurements || []}
          onSelectMeasurement={handleSelectLinkMeasurement}
          onApplied={reloadOrder}
          onLinksSaved={() => loadMeasurement(measurementRequest)}
        />
      )}

      {/* Позиции */}
      <div className="bg-white rounded-xl shadow-sm border border-gray-200 p-4">
        <div className="flex items-center justify-between mb-4">
          <h2 className="text-sm font-semibold text-gray-700 uppercase tracking-wider">
            Позиции ({order.items?.length || 0})
          </h2>
          {canEdit && (
            <Link
              to={`/orders/${order.id}/edit`}
              className="text-sm text-primary-600 hover:underline"
            >
              Редактировать позиции
            </Link>
          )}
        </div>

        {!order.items || order.items.length === 0 ? (
          <p className="text-gray-500 text-sm text-center py-6">Позиции не добавлены</p>
        ) : (
          <HScrollSync className="max-h-[70vh]">
            <table className="min-w-full text-sm">
              <thead>
                <tr>
                  <th className="px-3 py-2 text-left text-xs font-medium text-gray-500 uppercase sticky top-0 z-30 bg-white border-b border-gray-200" style={{ left: 0, width: 48, minWidth: 48, maxWidth: 48 }}>№</th>
                  <th className="px-3 py-2 text-left text-xs font-medium text-gray-500 uppercase sticky top-0 z-30 bg-white border-b border-gray-200" style={{ left: 48, width: 120, minWidth: 120, maxWidth: 120 }}>Помещение</th>
                  <th className="px-3 py-2 text-left text-xs font-medium text-gray-500 uppercase sticky top-0 z-30 bg-white border-r border-b border-gray-200" style={{ left: 168, width: 180, minWidth: 180, maxWidth: 180 }}>Модель</th>
                  <th className="px-3 py-2 text-right text-xs font-medium text-gray-500 uppercase sticky top-0 z-20 bg-white border-b border-gray-200">Кол.</th>
                  <th className="px-3 py-2 text-right text-xs font-medium text-gray-500 uppercase sticky top-0 z-20 bg-white border-b border-gray-200">Цена</th>
                  <th className="px-3 py-2 text-right text-xs font-medium text-gray-500 uppercase sticky top-0 z-20 bg-white border-b border-gray-200">Сумма</th>
                  <th className="px-3 py-2 text-left text-xs font-medium text-gray-500 uppercase sticky top-0 z-20 bg-white border-b border-gray-200">Тип двери</th>
                  <th className="px-3 py-2 text-left text-xs font-medium text-gray-500 uppercase sticky top-0 z-20 bg-white border-b border-gray-200">Откр.</th>
                  <th className="px-3 py-2 text-right text-xs font-medium text-gray-500 uppercase sticky top-0 z-20 bg-white border-b border-gray-200">Выс. полотна</th>
                  <th className="px-3 py-2 text-right text-xs font-medium text-gray-500 uppercase sticky top-0 z-20 bg-white border-b border-gray-200">Шир. полотна</th>
                  <th className="px-3 py-2 text-right text-xs font-medium text-gray-500 uppercase sticky top-0 z-20 bg-white border-b border-gray-200">Рек. выс. проёма</th>
                  <th className="px-3 py-2 text-right text-xs font-medium text-gray-500 uppercase sticky top-0 z-20 bg-white border-b border-gray-200">Рек. шир. проёма</th>
                  <th className="px-3 py-2 text-right text-xs font-medium text-cyan-600 uppercase sticky top-0 z-20 bg-white border-b border-gray-200">Факт. выс.</th>
                  <th className="px-3 py-2 text-right text-xs font-medium text-cyan-600 uppercase sticky top-0 z-20 bg-white border-b border-gray-200">Факт. шир.</th>
                  <th className="px-3 py-2 text-right text-xs font-medium text-cyan-600 uppercase sticky top-0 z-20 bg-white border-b border-gray-200">Факт. глуб.</th>
                  <th className="px-3 py-2 text-right text-xs font-medium text-cyan-600 uppercase sticky top-0 z-20 bg-white border-b border-gray-200">Рек. дверь</th>
                  <th className="px-3 py-2 text-right text-xs font-medium text-cyan-600 uppercase sticky top-0 z-20 bg-white border-b border-gray-200">Рек. проём</th>
                  <th className="px-3 py-2 text-left text-xs font-medium text-cyan-600 uppercase sticky top-0 z-20 bg-white border-b border-gray-200">Откр. (замер)</th>
                  <th className="px-3 py-2 text-left text-xs font-medium text-orange-600 uppercase min-w-[260px] sticky top-0 z-20 bg-white border-b border-gray-200">Рекомендация по проёму</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-gray-100">
                {order.items.map((item) => (
                  <Fragment key={item.id}>
                  <tr className="group hover:bg-gray-50">
                    <td className="px-3 py-2 font-medium align-top sticky z-10 bg-white group-hover:bg-gray-50" style={{ left: 0, width: 48, minWidth: 48, maxWidth: 48 }}>{item.opening_number}</td>
                    <td className="px-3 py-2 text-gray-600 align-top break-words sticky z-10 bg-white group-hover:bg-gray-50" style={{ left: 48, width: 120, minWidth: 120, maxWidth: 120 }}>{item.room_name || '—'}</td>
                    <td className="px-3 py-2 text-gray-900 align-top whitespace-pre-wrap break-words sticky z-10 bg-white group-hover:bg-gray-50 border-r border-gray-200" style={{ left: 168, width: 180, minWidth: 180, maxWidth: 180 }}>{item.model_name || '—'}</td>
                    <td className="px-3 py-2 text-right align-top">{item.quantity}</td>
                    <td className="px-3 py-2 text-right align-top">{item.price != null ? Number(item.price).toLocaleString('ru-RU') : '—'}</td>
                    <td className="px-3 py-2 text-right font-medium align-top">{item.amount != null ? Number(item.amount).toLocaleString('ru-RU') : '—'}</td>
                    <td className="px-3 py-2 text-gray-600 align-top">{item.door_type ? DOOR_TYPE_DISPLAY[item.door_type] : '—'}</td>
                    <td className="px-3 py-2 text-gray-600 align-top" title={item.opening_type ? OPENING_TYPE_DISPLAY[item.opening_type] : ''}>
                      {item.opening_type ? OPENING_TYPE_SHORT[item.opening_type] : '—'}
                    </td>
                    <td className="px-3 py-2 text-right text-gray-600 align-top">{item.door_height ?? '—'}</td>
                    <td className="px-3 py-2 text-right text-gray-600 align-top">{item.door_width_parts || item.door_width || '—'}</td>
                    <td className="px-3 py-2 text-right text-gray-600 align-top">{item.recommended_opening_height ?? '—'}</td>
                    <td className="px-3 py-2 text-right text-gray-600 align-top">{item.recommended_opening_width ?? '—'}</td>
                    {/* Колонки 13–18 из Замера */}
                    <td className="px-3 py-2 text-right text-cyan-800 align-top">{item.measurement_data?.actual_height ?? '—'}</td>
                    <td className="px-3 py-2 text-right text-cyan-800 align-top">{item.measurement_data?.actual_width ?? '—'}</td>
                    <td className="px-3 py-2 text-right text-cyan-800 align-top">{item.measurement_data?.actual_depth ?? '—'}</td>
                    <td className="px-3 py-2 text-right text-cyan-800 align-top text-xs">
                      {item.measurement_data?.recommended_door_height != null && item.measurement_data?.recommended_door_width != null
                        ? `${item.measurement_data.recommended_door_height}×${item.measurement_data.recommended_door_width_parts || item.measurement_data.recommended_door_width}`
                        : '—'}
                    </td>
                    <td className="px-3 py-2 text-right text-cyan-800 align-top text-xs">
                      {item.measurement_data?.recommended_opening_height != null && item.measurement_data?.recommended_opening_width != null
                        ? `${item.measurement_data.recommended_opening_height}×${item.measurement_data.recommended_opening_width}`
                        : '—'}
                    </td>
                    <td className="px-3 py-2 text-cyan-800 align-top text-xs">
                      {item.measurement_data?.opening_type ? OPENING_TYPE_SHORT[item.measurement_data.opening_type as OpeningType] ?? item.measurement_data.opening_type : '—'}
                    </td>
                    <td className="px-3 py-2 align-top text-xs">
                      {(() => {
                        const md = item.measurement_data
                        if (!md) return <span className="text-gray-400">—</span>
                        // Рекомендация считается от ФАКТ. проёма (из замера) и текущего
                        // размера двери В ЗАКАЗЕ. Так при правке размеров менеджером она
                        // сразу обновляется — его размер приоритетнее КП/замера.
                        const text = buildRecommendationText(
                          md.actual_height, md.actual_width, item.door_height, item.door_width, item.door_type,
                          // Если СМ не снял факт. размеры, но задал рек. проём —
                          // выводится «Привести размеры проёма к рекомендованным»
                          item.recommended_opening_height ?? md.recommended_opening_height,
                          item.recommended_opening_width ?? md.recommended_opening_width,
                        )
                        const canAdjust = canEdit && md.recommended_door_height && md.recommended_door_width
                          && (md.recommended_door_height !== item.door_height || md.recommended_door_width !== item.door_width)
                        return (
                          <div className="space-y-1.5">
                            {text ? (
                              <div className="text-orange-700">💡 {text}</div>
                            ) : (
                              <div className="text-gray-400">Проём в норме</div>
                            )}
                            {text && canEdit && (
                              <div className="flex flex-wrap gap-1.5">
                                <span className="inline-block px-2 py-0.5 text-[11px] rounded bg-amber-100 text-amber-800">
                                  Доработать проём
                                </span>
                                {canAdjust && (
                                  <button
                                    onClick={() => handleAdjustDoor(item.id, md.recommended_door_height, md.recommended_door_width, md.recommended_door_width_parts)}
                                    className="px-2 py-0.5 text-[11px] rounded bg-emerald-100 text-emerald-800 hover:bg-emerald-200"
                                  >
                                    Изменить размер двери → {md.recommended_door_height}×{md.recommended_door_width_parts || md.recommended_door_width}
                                  </button>
                                )}
                              </div>
                            )}
                          </div>
                        )
                      })()}
                    </td>
                  </tr>
                  {(item.notes || item.measurement_data?.notes) && (
                    <tr className="bg-amber-50/40">
                      <td colSpan={2} className="px-3 py-1 text-xs text-right text-amber-700">Примечания:</td>
                      <td colSpan={17} className="px-3 py-1 text-xs text-amber-900 whitespace-pre-wrap space-y-0.5">
                        {item.notes && <div>{item.notes}</div>}
                        {item.measurement_data?.notes && <div className="text-cyan-800">Замер: {item.measurement_data.notes}</div>}
                      </td>
                    </tr>
                  )}
                  <tr className="bg-gray-50/80">
                    <td colSpan={19} className="px-3 py-2">
                      <OrderAttachmentsBlock
                        orderId={order.id}
                        attachments={item.attachments || []}
                        canEdit={canUploadAttachments}
                        orderItemId={item.id}
                        title={`Проём #${item.opening_number}${item.room_name ? ` — ${item.room_name}` : ''}: документы, фото/видео`}
                        onUpdate={reloadOrder}
                      />
                    </td>
                  </tr>
                  </Fragment>
                ))}
              </tbody>
            </table>
          </HScrollSync>
        )}
      </div>

      {/* Сопутствующие позиции */}
      {order.addons && order.addons.length > 0 && (
        <div className="bg-white rounded-xl shadow-sm border border-gray-200 p-4 mt-4">
          <div className="flex items-center justify-between mb-4">
            <h2 className="text-sm font-semibold text-gray-700 uppercase tracking-wider">
              Сопутствующие позиции ({order.addons.length})
            </h2>
            {canEdit && (
              <Link to={`/orders/${order.id}/edit`} className="text-sm text-primary-600 hover:underline">
                Редактировать
              </Link>
            )}
          </div>
          <div className="overflow-x-auto">
            <table className="min-w-full text-sm">
              <thead>
                <tr className="border-b border-gray-200">
                  <th className="px-3 py-2 text-left text-xs font-medium text-gray-500 uppercase">Тип</th>
                  <th className="px-3 py-2 text-left text-xs font-medium text-gray-500 uppercase">Наименование</th>
                  <th className="px-3 py-2 text-right text-xs font-medium text-gray-500 uppercase">Кол.</th>
                  <th className="px-3 py-2 text-left text-xs font-medium text-gray-500 uppercase">Размер</th>
                  <th className="px-3 py-2 text-left text-xs font-medium text-gray-500 uppercase">Откр.</th>
                  <th className="px-3 py-2 text-right text-xs font-medium text-gray-500 uppercase">Цена</th>
                  <th className="px-3 py-2 text-right text-xs font-medium text-gray-500 uppercase">Сумма</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-gray-100">
                {order.addons.map((addon) => (
                  <tr key={addon.id} className="hover:bg-gray-50">
                    <td className="px-3 py-2 align-top">
                      <span className="inline-flex px-2 py-0.5 text-xs font-medium rounded bg-blue-100 text-blue-700">
                        {ADDON_KIND_DISPLAY[addon.kind as AddonKind] || addon.kind_display || addon.kind}
                      </span>
                    </td>
                    <td className="px-3 py-2 text-gray-900 align-top whitespace-pre-wrap break-words max-w-[400px]">{addon.name || '—'}</td>
                    <td className="px-3 py-2 text-right align-top">{addon.quantity}</td>
                    <td className="px-3 py-2 text-gray-600 align-top">{addon.size || '—'}</td>
                    <td className="px-3 py-2 text-gray-600 align-top">{addon.opening_type ? OPENING_TYPE_SHORT[addon.opening_type] : '—'}</td>
                    <td className="px-3 py-2 text-right align-top">{addon.price != null ? Number(addon.price).toLocaleString('ru-RU') : '—'}</td>
                    <td className="px-3 py-2 text-right font-medium align-top">{addon.amount != null ? Number(addon.amount).toLocaleString('ru-RU') : '—'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {showMrModal && (
        <MeasurementRequestForm
          orderId={order.id}
          defaultClientName={order.client_name}
          defaultPhone={order.contact_phone}
          defaultAddress={order.address}
          existing={measurementRequest}
          onClose={() => setShowMrModal(false)}
          onSaved={(mr) => {
            setMeasurementRequest(mr)
            reloadOrder()
          }}
        />
      )}

      {showScheduleModal && measurementRequest && (
        <ScheduleMeasurementModal
          measurementId={measurement?.id}
          requestId={measurementRequest.id}
          initialDate={measurement?.measurement_date}
          initialEnd={measurement?.measurement_end}
          contactName={measurementRequest.contact_name}
          onClose={() => setShowScheduleModal(false)}
          onScheduled={(mid) => {
            setShowScheduleModal(false)
            reloadOrder()
            // При переносе остаёмся в заказе, при создании замера — открываем его
            if (!measurement) navigate(`/measurements/${mid}`)
          }}
        />
      )}

      {viewerFile && (
        <FileViewer
          fileUrl={viewerFile.url}
          fileName={viewerFile.name}
          onClose={() => setViewerFile(null)}
        />
      )}
      {pdfGenerating && (
        <LoadingOverlay message="Формируем PDF замера…" hint="Это может занять несколько секунд, не закрывайте страницу." />
      )}
      {/* Окно менеджеру: СМ пометил замер неактуальным. Закрыть можно, не
          решая, — тогда заявка просто остаётся в работе. */}
      {showIrrelevantModal && measurementRequest?.irrelevant_requested_at && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4">
          <div className="bg-white rounded-2xl shadow-xl w-full max-w-lg p-5">
            <h3 className="text-lg font-semibold text-gray-900">
              Сервис-менеджер пометил замер как неактуальный
            </h3>
            <div className="mt-3 text-sm text-gray-700 space-y-1">
              <p>
                {measurementRequest.irrelevant_requested_by_name || 'Сервис-менеджер'} ·{' '}
                {new Date(measurementRequest.irrelevant_requested_at).toLocaleString('ru-RU')}
              </p>
              {measurementRequest.irrelevant_reason ? (
                <p className="rounded-lg bg-gray-50 border border-gray-200 p-3">
                  {measurementRequest.irrelevant_reason}
                </p>
              ) : (
                <p className="text-gray-500">Причина не указана.</p>
              )}
            </div>
            <p className="mt-3 text-xs text-gray-500">
              Подтвердите — замер уйдёт в «Неактуальные» и пропадёт из заявок. Оставите
              актуальным — пометка снимется, замер останется в работе у сервис-менеджера.
            </p>
            <div className="mt-5 flex flex-wrap justify-end gap-2">
              <button
                type="button"
                onClick={() => setShowIrrelevantModal(false)}
                disabled={irrelevantBusy}
                className="px-3 py-2 text-sm font-medium text-gray-600 hover:bg-gray-100 rounded-xl disabled:opacity-60"
              >
                Решу позже
              </button>
              <button
                type="button"
                onClick={() => handleIrrelevantDecision(false)}
                disabled={irrelevantBusy}
                className="px-4 py-2 text-sm font-medium text-green-800 bg-green-100 border border-green-300 hover:bg-green-200 rounded-xl disabled:opacity-60"
              >
                Оставить актуальным
              </button>
              <button
                type="button"
                onClick={() => handleIrrelevantDecision(true)}
                disabled={irrelevantBusy}
                className="px-4 py-2 text-sm font-medium text-white bg-gray-700 hover:bg-gray-800 rounded-xl disabled:opacity-60"
              >
                {irrelevantBusy ? 'Сохраняем…' : 'Подтвердить неактуальность'}
              </button>
            </div>
          </div>
        </div>
      )}

    </div>
  )
}

export default OrderDetail
