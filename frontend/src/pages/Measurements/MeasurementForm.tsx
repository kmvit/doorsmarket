import { formatMeasurementTime } from '../../utils/measurementTime'
import { canManageService, hasManagerPermissions } from '../../types/auth'
import { useEffect, useRef, useState } from 'react'
import { useParams, Link, useNavigate } from 'react-router-dom'
import { useAuthStore } from '../../store/authStore'
import {
  measurementsAPI,
  measurementOpeningsAPI,
  measurementAttachmentsAPI,
  buildRecommendationText,
  isInverso,
  validateLiftRequired,
} from '../../api/measurements'
import { Measurement, MeasurementOpening, MeasurementAttachment, DistancePayment, DISTANCE_PAYMENT_DISPLAY } from '../../types/measurements'
import {
  DOOR_TYPE_DISPLAY, OPENING_TYPE_DISPLAY, OPENING_TYPE_SHORT, DoorType, DOUBLE_DOOR_TYPE,
  NO_AUTO_RECOMMENDATION_DOOR_TYPES, splitDoubleDoorWidth, sumDoorWidthParts,
  OpeningType, openingTypesForDoor, WORKING_LEAVES, WorkingLeaf,
} from '../../types/orders'
import { isQueuedError } from '../../services/sync'
import ScheduleMeasurementModal from './ScheduleMeasurementModal'
import OrderAttachmentsBlock from '../../components/orders/OrderAttachmentsBlock'
import FileViewer from '../../components/common/FileViewer'
import FloatingFileViewer, { FloatingFile } from '../../components/common/FloatingFileViewer'
import AutoResizeTextarea from '../../components/common/AutoResizeTextarea'
import LoadingOverlay from '../../components/common/LoadingOverlay'
import { isVideoFile } from '../../utils/videoFiles'

const fieldCls = 'block w-full rounded-lg border-gray-300 shadow-sm text-sm focus:border-primary-500 focus:ring-primary-500'
const labelCls = 'block text-xs font-medium text-gray-600 mb-1'

// Замерщики привычно вводят дробные значения через запятую («1,5»), но сервер
// (Django DecimalField) принимает только точку. Нормализуем сразу при вводе,
// чтобы «1,5» и «1.5» сохранялись одинаково и не ломали замер (в т.ч. офлайн).
const normalizeDecimal = (value: string): string => value.replace(',', '.')

// Двустворчатой двери — свои открывания (A+C / B+D / B+D Inverso), сдвижной — вправо/влево,
// остальным — одиночные. Старое значение, не подходящее к типу двери, оставляем
// в списке, чтобы оно не пропало молча.
const openingOptions = (op: MeasurementOpening): OpeningType[] => {
  const options = openingTypesForDoor(op.door_type)
  return op.opening_type && !options.includes(op.opening_type) ? [op.opening_type, ...options] : options
}

// Смена типа двери: открывание из «чужого» набора и рабочую створку сбрасываем
const openingResetForDoorType = (op: MeasurementOpening, doorType: string) => {
  const isDouble = doorType === DOUBLE_DOOR_TYPE
  const allowed = openingTypesForDoor(doorType)
  return {
    opening_type: op.opening_type && !allowed.includes(op.opening_type) ? '' as OpeningType : op.opening_type,
    working_leaf: isDouble ? op.working_leaf : '' as WorkingLeaf,
  }
}

const MeasurementForm = () => {
  const { id } = useParams<{ id: string }>()
  const navigate = useNavigate()
  const { user } = useAuthStore()
  const [m, setM] = useState<Measurement | null>(null)
  const [isLoading, setIsLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [savingOpeningId, setSavingOpeningId] = useState<number | null>(null)
  const [showSchedule, setShowSchedule] = useState(false)
  const [actionError, setActionError] = useState<string | null>(null)
  // Уведомление о работе офлайн (действие поставлено в очередь синхронизации)
  const [offlineNotice, setOfflineNotice] = useState<string | null>(null)
  const [viewerFile, setViewerFile] = useState<{ url: string; name: string } | null>(null)
  // План открывания показываем в плавающем окне: оно не закрывает форму,
  // и СМ вводит размеры, глядя на план
  const [planFile, setPlanFile] = useState<FloatingFile | null>(null)
  const [planPanelVh, setPlanPanelVh] = useState(0)
  const [savingConditions, setSavingConditions] = useState(false)
  const [pdfGenerating, setPdfGenerating] = useState(false)
  const [draftNotice, setDraftNotice] = useState<string | null>(null)
  const [requestingRepeat, setRequestingRepeat] = useState(false)
  const [markingIrrelevant, setMarkingIrrelevant] = useState(false)
  const [irrelevantBusy, setIrrelevantBusy] = useState(false)
  const [showIrrelevantModal, setShowIrrelevantModal] = useState(false)
  // Окно показываем один раз за загрузку карточки: менеджер мог его закрыть,
  // чтобы сперва посмотреть замер, и повторно оно лезть не должно.
  const irrelevantModalShown = useRef(false)

  // Проёмы редактируются и после «Замер выполнен»: СМ часто дозаполняет данные
  // или доснимает пропущенный проём уже после закрытия замера. Граница —
  // обработка менеджером: после неё размеры перенесены в заказ, и правки идут
  // только через повторный замер.
  const canEditOpenings = !m?.is_processed && !m?.is_irrelevant && (
    canManageService(user) || user?.role === 'admin' || (user?.role === 'leader' || user?.role === 'multi_city_leader' || user?.role === 'group_leader')
  )
  // Закрыть замер можно только один раз — кнопка живёт до «выполнен».
  const canMarkDone = !m?.is_done && canEditOpenings
  // Замер закрыт, но менеджер ещё не обработал — СМ может дополнить.
  const canAmendAfterDone = Boolean(m?.is_done) && canEditOpenings
  // Предупреждение про правки после закрытия нужно тем, кто замер обрабатывает,
  // а не тому, кто их только что внёс.
  const showAmendedNotice = Boolean(m?.updated_after_done_at) && ['manager', 'admin', 'leader', 'multi_city_leader', 'group_leader'].includes(user?.role || '')
  const canUploadSignature = canManageService(user) || user?.role === 'admin'
  // Старый сервер / офлайн-кеш без списка — показываем одиночное фото как раньше
  const signatures = m?.signatures
    ?? (m?.signature_photo_url ? [{ id: 0, url: m.signature_photo_url, created_at: '' }] : [])
  // По заказу назначен повторный замер — обрабатывают и повторяют уже его
  const supersededBy = m?.newer_measurement_id || null
  const canMarkProcessed = m?.is_done && !m?.is_processed && !supersededBy
    && (hasManagerPermissions(user) || user?.role === 'admin')
  // Повторный замер назначает менеджер (тот же список ролей, что проверяет сервер)
  const canRequestRepeat = Boolean(
    (m?.is_done || m?.is_irrelevant) && !supersededBy && ['manager', 'admin', 'leader', 'multi_city_leader', 'group_leader'].includes(user?.role || ''),
  )
  // «Неактуален»: помечает СМ, решает менеджер. Пока решения нет, замер
  // остаётся в работе — поэтому пометка это заявка, а не факт.
  const irrelevantPending = Boolean(m?.irrelevant_requested_at && !m?.is_irrelevant)
  // Пока решения менеджера нет, кнопку прячем: повторное нажатие только
  // ещё раз дёрнет менеджера, состояние объясняет бейдж.
  const canMarkIrrelevant = Boolean(
    !supersededBy && !m?.is_done && !m?.is_irrelevant && !irrelevantPending &&
    (canManageService(user) || ['admin', 'leader', 'multi_city_leader', 'group_leader'].includes(user?.role || '')),
  )
  const canDecideIrrelevant = Boolean(
    irrelevantPending && ['manager', 'admin', 'leader', 'multi_city_leader', 'group_leader'].includes(user?.role || ''),
  )

  const load = async () => {
    setIsLoading(true)
    try {
      const data = await measurementsAPI.getById(Number(id))
      setM(data)
    } catch {
      setError('Замер не найден или нет доступа')
    } finally {
      setIsLoading(false)
    }
  }

  useEffect(() => { load() }, [id])

  // Менеджеру сразу показываем окно: СМ пометил замер неактуальным, нужно решение.
  useEffect(() => {
    if (canDecideIrrelevant && !irrelevantModalShown.current) {
      irrelevantModalShown.current = true
      setShowIrrelevantModal(true)
    }
  }, [canDecideIrrelevant])

  const updateOpeningLocal = (openingId: number, field: keyof MeasurementOpening, value: any) => {
    if (!m) return
    setM({
      ...m,
      openings: m.openings.map((o) => {
        if (o.id !== openingId) return o
        const next = { ...o, [field]: value }
        if (field === 'door_type') Object.assign(next, openingResetForDoorType(o, value))
        const isDouble = next.door_type === DOUBLE_DOOR_TYPE
        const noAuto = NO_AUTO_RECOMMENDATION_DOOR_TYPES.includes(next.door_type as DoorType)
        // СМ редактирует рек. дверь → ручной режим (пустые значения возвращают авторасчёт)
        if (field === 'recommended_door_height' || field === 'recommended_door_width'
          || field === 'recommended_door_width_parts') {
          next.recommended_door_is_manual = Boolean(
            next.recommended_door_height || next.recommended_door_width || next.recommended_door_width_parts,
          )
        }
        // Сдвижная / «другое»: рек. проём вводит СМ — его правки не пересчитываем
        if (noAuto && (field === 'recommended_opening_height' || field === 'recommended_opening_width')) {
          return next
        }
        // Двустворчатая: числовая ширина = сумма ширин полотен («800 + 800»)
        if (isDouble && next.recommended_door_width_parts) {
          next.recommended_door_width = sumDoorWidthParts(next.recommended_door_width_parts)
        }
        if (!isDouble) next.recommended_door_width_parts = ''
        // Рек. дверь = факт. проём − 70/100, если СМ не задал её вручную
        if (!next.recommended_door_is_manual) {
          const h = next.actual_height ? Number(next.actual_height) : null
          const w = next.actual_width ? Number(next.actual_width) : null
          next.recommended_door_height = noAuto ? null : (h ? h - 70 : null)
          next.recommended_door_width = noAuto ? null : (w ? w - 100 : null)
          if (isDouble) next.recommended_door_width_parts = splitDoubleDoorWidth(next.recommended_door_width)
        }
        // Рек. проём = рек. дверь + 70/100 (для двустворчатой — от суммы полотен)
        if (!noAuto) {
          next.recommended_opening_height = next.recommended_door_height ? Number(next.recommended_door_height) + 70 : null
          next.recommended_opening_width = next.recommended_door_width ? Number(next.recommended_door_width) + 100 : null
        }
        return next
      }),
    })
  }

  const saveOpening = async (op: MeasurementOpening) => {
    setSavingOpeningId(op.id)
    try {
      const payload: Partial<MeasurementOpening> = {
        opening_number: op.opening_number,
        room_name: op.room_name,
        door_type: op.door_type,
        actual_height: op.actual_height,
        actual_width: op.actual_width,
        actual_depth: op.actual_depth,
        opening_type: op.opening_type,
        addon_qty: op.addon_qty,
        face_trim_qty: op.face_trim_qty,
        face_trim_comment: op.face_trim_comment,
        back_trim_qty: op.back_trim_qty,
        back_trim_comment: op.back_trim_comment,
        working_leaf: op.working_leaf,
        has_panels: op.has_panels,
        panels_count: op.has_panels ? op.panels_count : null,
        extra_hardware: op.extra_hardware,
        threshold: op.threshold,
        notes: op.notes,
      }
      // Рек. размер двери передаём только в ручном режиме — иначе сервер считает его сам.
      // Пустые значения в ручном режиме возвращают проём к авторасчёту.
      if (op.recommended_door_is_manual) {
        payload.recommended_door_height = op.recommended_door_height
        payload.recommended_door_width = op.recommended_door_width
      }
      if (op.door_type === DOUBLE_DOOR_TYPE) {
        payload.recommended_door_width_parts = op.recommended_door_width_parts
      }
      // Сдвижная / «другое»: рек. проём заполняет СМ вручную — отправляем как есть
      if (NO_AUTO_RECOMMENDATION_DOOR_TYPES.includes(op.door_type as DoorType)) {
        payload.recommended_opening_height = op.recommended_opening_height
        payload.recommended_opening_width = op.recommended_opening_width
      }
      const updated = await measurementOpeningsAPI.update(op.id, payload)
      // Обновляем только этот проём из ответа сервера — без спиннера и скролла
      setM((prev) => prev ? { ...prev, openings: prev.openings.map((o) => o.id === op.id ? updated : o) } : prev)
    } catch {
      alert('Не удалось сохранить проём')
    } finally {
      setSavingOpeningId(null)
    }
  }

  // Сохранение рек. размера двери: поля передаются всегда (в т.ч. пустые) —
  // непустые включают ручной режим, пустые возвращают авторасчёт от факт. проёма.
  const saveRecommendedDoor = async (op: MeasurementOpening, patch?: { h?: number | null; w?: number | null }) => {
    setSavingOpeningId(op.id)
    try {
      const updated = await measurementOpeningsAPI.update(op.id, {
        recommended_door_height: patch ? (patch.h ?? null) : op.recommended_door_height,
        recommended_door_width: patch ? (patch.w ?? null) : op.recommended_door_width,
        // Двустворчатая: ширины полотен строкой-суммой; «↺ авто» их тоже сбрасывает
        ...(op.door_type === DOUBLE_DOOR_TYPE
          ? { recommended_door_width_parts: patch ? '' : op.recommended_door_width_parts }
          : {}),
      })
      setM((prev) => prev ? { ...prev, openings: prev.openings.map((o) => o.id === op.id ? updated : o) } : prev)
    } catch {
      alert('Не удалось сохранить рекомендуемый размер двери')
    } finally {
      setSavingOpeningId(null)
    }
  }

  // Защита от двойного нажатия: на телефоне второй тап по «Добавить проём»
  // или «Копировать», пока первый ещё сохраняется, создавал проём-дубль
  const creatingOpeningRef = useRef(false)

  const addOpening = async () => {
    if (!m || creatingOpeningRef.current) return
    creatingOpeningRef.current = true
    const maxNum = m.openings.reduce((acc, o) => Math.max(acc, o.opening_number || 0), 0)
    try {
      const created = await measurementOpeningsAPI.create({
        measurement: m.id,
        opening_number: maxNum + 1,
      })
      setM((prev) => prev ? { ...prev, openings: [...prev.openings, created] } : prev)
    } catch {
      alert('Не удалось добавить проём')
    } finally {
      creatingOpeningRef.current = false
    }
  }

  const copyOpening = async (op: MeasurementOpening) => {
    if (!m || creatingOpeningRef.current) return
    // Кнопка стоит рядом с «Удалить» в шапке проёма — её легко задеть, а копия
    // появляется в самом низу списка, и её не замечают
    if (!confirm(`Скопировать проём №${op.opening_number}${op.room_name ? ` (${op.room_name})` : ''} в новый проём?`)) return
    creatingOpeningRef.current = true
    const maxNum = m.openings.reduce((acc, o) => Math.max(acc, o.opening_number || 0), 0)
    try {
      const created = await measurementOpeningsAPI.create({
        measurement: m.id,
        opening_number: maxNum + 1,
        room_name: op.room_name,
        door_type: op.door_type,
        actual_height: op.actual_height,
        actual_width: op.actual_width,
        actual_depth: op.actual_depth,
        // Ручной рек. размер двери переносим в копию (сервер включит ручной режим)
        ...(op.recommended_door_is_manual
          ? {
              recommended_door_height: op.recommended_door_height,
              recommended_door_width: op.recommended_door_width,
              ...(op.door_type === DOUBLE_DOOR_TYPE
                ? { recommended_door_width_parts: op.recommended_door_width_parts }
                : {}),
            }
          : {}),
        opening_type: op.opening_type,
        addon_qty: op.addon_qty,
        face_trim_qty: op.face_trim_qty,
        face_trim_comment: op.face_trim_comment,
        back_trim_qty: op.back_trim_qty,
        back_trim_comment: op.back_trim_comment,
        working_leaf: op.working_leaf,
        has_panels: op.has_panels,
        panels_count: op.has_panels ? op.panels_count : null,
        extra_hardware: op.extra_hardware,
        threshold: op.threshold,
        notes: op.notes,
      })
      setM((prev) => prev ? { ...prev, openings: [...prev.openings, created] } : prev)
      // Сразу показываем копию: она добавляется в конец списка
      setTimeout(() => document.getElementById(`opening-${created.id}`)?.scrollIntoView({ behavior: 'smooth', block: 'start' }), 100)
    } catch {
      alert('Не удалось скопировать проём')
    } finally {
      creatingOpeningRef.current = false
    }
  }

  const deleteOpening = async (op: MeasurementOpening) => {
    if (!m) return
    if (!confirm(`Удалить проём #${op.opening_number}?`)) return
    try {
      await measurementOpeningsAPI.delete(op.id)
      setM((prev) => prev ? { ...prev, openings: prev.openings.filter((o) => o.id !== op.id) } : prev)
    } catch {
      alert('Не удалось удалить проём')
    }
  }

  const handleUploadFile = async (openingId: number | null, e: React.ChangeEvent<HTMLInputElement>) => {
    if (!m) return
    const file = e.target.files?.[0]
    if (!file) return
    try {
      // upload возвращает вложение (с сервера онлайн, либо локальное с blob-ссылкой офлайн) —
      // добавляем его в состояние сразу, чтобы файл был виден и офлайн, и онлайн.
      const attachment = await measurementAttachmentsAPI.upload(m.id, file, openingId)
      setM((prev) => {
        if (!prev) return prev
        if (openingId) {
          return {
            ...prev,
            openings: prev.openings.map((o) =>
              o.id === openingId
                ? { ...o, attachments: [...(o.attachments || []), attachment] }
                : o,
            ),
          }
        }
        return { ...prev, attachments: [...(prev.attachments || []), attachment] }
      })
      if (!navigator.onLine) {
        setOfflineNotice('Нет сети: файл прикреплён локально и будет загружен на сервер при появлении интернета.')
      }
    } catch (err: any) {
      if (isQueuedError(err)) {
        setOfflineNotice('Нет сети: файл сохранён и будет загружен при появлении интернета.')
      } else {
        alert('Не удалось загрузить файл')
      }
    } finally {
      e.target.value = ''
    }
  }

  const handleDeleteFile = async (openingId: number | null, a: MeasurementAttachment) => {
    if (!m) return
    if (!confirm(`Удалить файл «${a.name || 'файл'}»?`)) return
    try {
      await measurementAttachmentsAPI.delete(m.id, a.id)
      setM((prev) => {
        if (!prev) return prev
        if (openingId) {
          return {
            ...prev,
            openings: prev.openings.map((o) =>
              o.id === openingId
                ? { ...o, attachments: (o.attachments || []).filter((x) => x.id !== a.id) }
                : o,
            ),
          }
        }
        return { ...prev, attachments: (prev.attachments || []).filter((x) => x.id !== a.id) }
      })
      if (!navigator.onLine) {
        setOfflineNotice('Нет сети: файл убран локально, удаление на сервере произойдёт при появлении интернета.')
      }
    } catch (err: any) {
      if (isQueuedError(err)) {
        setOfflineNotice('Нет сети: удаление сохранено и выполнится при появлении интернета.')
      } else {
        alert('Не удалось удалить файл')
      }
    }
  }

  // Повторный замер: замер снова становится невыполненным и попадает СМ
  // в «Назначить замер»; проёмы сохраняются, СМ их корректирует
  const handleMarkIrrelevant = async () => {
    if (!m || markingIrrelevant) return
    if (!confirm('Пометить замер как неактуальный? Решение примет менеджер — до этого замер останется в заявках.')) return
    const reason = prompt('Причина (её увидит менеджер):', '') ?? ''
    setMarkingIrrelevant(true)
    setActionError(null)
    try {
      await measurementsAPI.markIrrelevant(m.order_id, reason.trim())
      await load()
    } catch (err: any) {
      if (isQueuedError(err)) {
        setOfflineNotice('Нет сети: пометка сохранена и уйдёт менеджеру при появлении интернета.')
        return
      }
      setActionError(err.response?.data?.detail || 'Не удалось пометить замер неактуальным')
    } finally {
      setMarkingIrrelevant(false)
    }
  }

  const handleIrrelevantDecision = async (confirmed: boolean) => {
    if (!m || irrelevantBusy) return
    setIrrelevantBusy(true)
    setActionError(null)
    try {
      if (confirmed) {
        await measurementsAPI.confirmIrrelevant(m.order_id)
      } else {
        await measurementsAPI.keepRelevant(m.order_id)
      }
      await load()
      setShowIrrelevantModal(false)
    } catch (err: any) {
      setActionError(err.response?.data?.detail || 'Не удалось сохранить решение')
    } finally {
      setIrrelevantBusy(false)
    }
  }

  const handleRequestRepeat = async () => {
    if (!m || requestingRepeat) return
    if (!confirm('Назначить повторный замер? Будет создан новый замер с данными этого — он попадёт сервис-менеджеру в «Назначить замер». Этот замер сохранится.')) return
    const reason = prompt('Причина повторного замера (необязательно):', '') ?? ''
    setRequestingRepeat(true)
    setActionError(null)
    try {
      // Повторный замер — новый замер со своим номером: переходим на него
      const created = await measurementsAPI.requestRepeat(m.id, reason.trim())
      navigate(`/measurements/${created.id}`)
    } catch (err: any) {
      setActionError(err?.response?.data?.detail || 'Не удалось назначить повторный замер')
    } finally {
      setRequestingRepeat(false)
    }
  }

  const handleSaveDraft = async () => {
    if (!m) return
    setActionError(null)
    setDraftNotice(null)
    // Черновик имеет смысл только для запланированного и ещё не выполненного замера.
    // Не запланирован → замер не выполнялся → черновика быть не может. Проверяем на
    // клиенте, чтобы заведомо невыполнимый запрос не уходил в очередь синхронизации
    // (иначе он падал на сервере с «Замер уже выполнен» и висел среди неотправленных).
    if (m.is_done) {
      setActionError('Замер уже выполнен — черновик недоступен.')
      return
    }
    if (!m.measurement_date) {
      setActionError('Замер не запланирован — сохранить в черновик нельзя. Сначала запланируйте замер.')
      return
    }
    try {
      const updated = await measurementsAPI.saveDraft(m.id)
      setM(updated)
      setDraftNotice('Замер сохранён в черновиках. Вы можете вернуться к нему позже, проверить данные и нажать «Замер выполнен».')
    } catch (err: any) {
      if (isQueuedError(err)) {
        setOfflineNotice('Нет сети: замер сохранён в черновиках и будет синхронизирован при появлении интернета.')
        return
      }
      setActionError(err.response?.data?.detail || 'Не удалось сохранить черновик')
    }
  }

  // Те же условия закрытия замера, что проверяет сервер. Нужны на клиенте, потому что
  // офлайн запрос уходит в очередь: без проверки СМ уверен, что замер выполнен, а при
  // синхронизации сервер его отклоняет и замер навсегда остаётся в черновиках.
  const validateCanMarkDone = async (): Promise<string | null> => {
    if (!m) return null
    // План открывания не обязателен: бывают замеры на одну дверь, где схема не нужна
    const missing: string[] = []
    if (m.lift_available === null || m.lift_available === undefined) missing.push('возможен ли подъём на лифте')
    if (m.stairs_available === null || m.stairs_available === undefined) missing.push('возможен ли подъём по лестнице')
    if (m.carry_to_entrance === null || m.carry_to_entrance === undefined) missing.push('нужен ли пронос до подъезда')
    if (!(m.floor_number || '').trim()) missing.push('этаж')
    // То же правило, что на сервере: выбрали оплату удалённости — укажите километры
    if (m.distance_payment && !(Number(m.distance_km) > 0)) missing.push('расстояние в километрах')
    if (missing.length) {
      return `Перед закрытием замера заполните условия объекта: ${missing.join(', ')}.`
    }
    return null
  }

  const handleMarkDone = async () => {
    if (!m) return
    setActionError(null)
    setDraftNotice(null)
    const validationError = await validateCanMarkDone()
    if (validationError) {
      setActionError(validationError)
      return
    }
    try {
      const updated = await measurementsAPI.markDone(m.id)
      setM(updated)
    } catch (err: any) {
      if (isQueuedError(err)) {
        setOfflineNotice('Нет сети: отметка «Замер выполнен» сохранена и будет отправлена при появлении интернета.')
        return
      }
      setActionError(err.response?.data?.detail || 'Не удалось закрыть замер')
    }
  }

  const handleDownloadPdf = async () => {
    if (!m || pdfGenerating) return
    // Офлайн: серверный PDF недоступен — открываем печатную версию бланка,
    // она рендерится из локальных данных и печатается через системный диалог.
    if (!navigator.onLine) {
      navigate(`/measurements/${m.id}/print`)
      return
    }
    setActionError(null)
    setPdfGenerating(true)
    try {
      await measurementsAPI.openBlankPdf(m.id)
    } catch {
      setActionError('Не удалось сформировать PDF-бланк замера')
    } finally {
      setPdfGenerating(false)
    }
  }

  // Бланков с подписью бывает несколько — каждое фото добавляется к списку
  const handleUploadSignature = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const files = Array.from(e.target.files || [])
    if (!m || files.length === 0) return
    setActionError(null)
    try {
      for (const file of files) {
        const updated = await measurementsAPI.uploadSignature(m.id, file)
        setM(updated)
      }
    } catch (err: any) {
      if (isQueuedError(err)) {
        setOfflineNotice('Нет сети: фото подписи сохранено и будет загружено при появлении интернета.')
        return
      }
      setActionError(err.response?.data?.detail || 'Не удалось загрузить фото подписи')
    } finally {
      e.target.value = ''
    }
  }

  const handleDeleteSignature = async (signatureId: number, index: number) => {
    if (!m) return
    if (!confirm(`Удалить фото подписи ${index + 1}?`)) return
    setActionError(null)
    try {
      const updated = await measurementsAPI.deleteSignature(m.id, signatureId)
      setM(updated)
    } catch (err: any) {
      if (isQueuedError(err)) {
        setM((prev) => prev && {
          ...prev, signatures: (prev.signatures || []).filter((s) => s.id !== signatureId),
        })
        setOfflineNotice('Нет сети: удаление сохранено и выполнится при появлении интернета.')
        return
      }
      setActionError(err.response?.data?.detail || 'Не удалось удалить фото подписи')
    }
  }

  const saveConditions = async (patch: {
    lift_available?: boolean | null
    stairs_available?: boolean | null
    carry_to_entrance?: boolean | null
    floor_number?: string
    floor_readiness?: string
    distance_payment?: DistancePayment | ''
    distance_km?: string | null
    paid_on_site?: boolean
  }) => {
    if (!m) return
    // Оптимистично обновляем локально
    setM({ ...m, ...patch } as Measurement)
    setSavingConditions(true)
    try {
      const updated = await measurementsAPI.setSiteConditions(m.id, patch)
      setM(updated)
    } catch (err: any) {
      if (isQueuedError(err)) {
        setOfflineNotice('Нет сети: условия объекта сохранены и будут отправлены при появлении интернета.')
        return
      }
      setActionError(err.response?.data?.detail || 'Не удалось сохранить условия объекта')
    } finally {
      setSavingConditions(false)
    }
  }

  const handleMarkProcessed = async () => {
    if (!m) return
    setActionError(null)
    try {
      const updated = await measurementsAPI.markProcessed(m.id)
      setM(updated)
    } catch (err: any) {
      if (isQueuedError(err)) {
        setOfflineNotice('Нет сети: отметка «Замер обработан» сохранена и будет отправлена при появлении интернета.')
        return
      }
      setActionError(err.response?.data?.detail || 'Не удалось отметить как обработанный')
    }
  }

  if (isLoading) {
    return (
      <div className="flex justify-center items-center h-64">
        <div className="animate-spin rounded-full h-12 w-12 border-b-2 border-primary-600" />
      </div>
    )
  }

  if (error || !m) {
    return (
      <div className="container mx-auto px-4 py-8">
        <div className="bg-red-50 border border-red-200 text-red-700 px-4 py-6 rounded-xl">
          <h2 className="text-lg font-semibold mb-2">Ошибка</h2>
          <p>{error}</p>
          <Link to="/measurements" className="mt-3 inline-block text-sm text-red-600 hover:underline">← К списку замеров</Link>
        </div>
      </div>
    )
  }

  const liftRequired = validateLiftRequired(m.openings)

  return (
    <div
      className="container mx-auto px-4 py-6 max-w-5xl"
      style={planPanelVh ? { paddingBottom: `calc(${planPanelVh}vh + 1.5rem)` } : undefined}
    >
      {/* Хлебные крошки */}
      <div className="flex items-center gap-2 text-sm text-gray-500 mb-4">
        <Link to="/measurements" className="hover:text-primary-600">Замеры</Link>
        <span>/</span>
        {user?.role === 'installer' ? (
          <span>Заказ #{m.order_id}</span>
        ) : (
          <Link to={`/orders/${m.order_id}`} className="hover:text-primary-600">Заказ #{m.order_id}</Link>
        )}
        <span>/</span>
        <span className="text-gray-900">Замер #{m.id}</span>
      </div>

      {/* Шапка */}
      <div className="flex flex-wrap items-start justify-between gap-3 mb-6">
        <div>
          <h1 className="text-2xl font-bold text-gray-900">Замер: {m.client_name}</h1>
          <div className="flex items-center gap-3 mt-2 text-sm">
            {m.measurement_date ? (
              <span className="px-3 py-1 rounded-full bg-cyan-100 text-cyan-800 font-medium">
                Назначен на {formatMeasurementTime(m.measurement_date, m.measurement_end)}
              </span>
            ) : (
              <span className="px-3 py-1 rounded-full bg-amber-100 text-amber-800 font-medium">
                Дата не назначена
              </span>
            )}
            {m.is_draft && !m.is_done && (
              <span className="px-3 py-1 rounded-full bg-yellow-100 text-yellow-800 font-medium">📝 Черновик</span>
            )}
            {m.is_done && (
              <span className="px-3 py-1 rounded-full bg-green-100 text-green-800 font-medium">✓ Выполнен</span>
            )}
            {m.is_processed && (
              <span className="px-3 py-1 rounded-full bg-emerald-200 text-emerald-900 font-medium">✓ Обработан</span>
            )}
            {m.is_irrelevant && (
              <span className="px-3 py-1 rounded-full bg-gray-300 text-gray-800 font-medium">Неактуален</span>
            )}
            {irrelevantPending && (
              <span className="px-3 py-1 rounded-full bg-orange-100 text-orange-800 font-medium">
                Помечен неактуальным — ждёт решения менеджера
              </span>
            )}
          </div>
        </div>
        <div className="flex items-center gap-2">
          {!m.is_done && canEditOpenings && (
            <button
              onClick={() => setShowSchedule(true)}
              className="px-3 py-1.5 text-sm font-medium text-blue-700 bg-blue-50 hover:bg-blue-100 rounded-xl"
            >
              {m.measurement_date ? 'Перенести' : 'Назначить дату'}
            </button>
          )}
          {canMarkDone && (
            <button
              onClick={handleSaveDraft}
              className="px-4 py-1.5 text-sm font-medium text-yellow-800 bg-yellow-100 hover:bg-yellow-200 rounded-xl"
            >
              📝 Сохранить в черновик
            </button>
          )}
          {canMarkDone && (
            <button
              onClick={handleMarkDone}
              className="px-4 py-1.5 text-sm font-medium text-white bg-green-600 hover:bg-green-700 rounded-xl"
            >
              ✓ Замер выполнен
            </button>
          )}
          {canMarkProcessed && (
            <button
              onClick={handleMarkProcessed}
              className="px-4 py-1.5 text-sm font-medium text-white bg-emerald-700 hover:bg-emerald-800 rounded-xl"
            >
              ✓ Замер обработан
            </button>
          )}
          {canMarkIrrelevant && (
            <button
              onClick={handleMarkIrrelevant}
              disabled={markingIrrelevant}
              className="px-4 py-1.5 text-sm font-medium text-gray-700 bg-gray-100 border border-gray-300 hover:bg-gray-200 rounded-xl disabled:opacity-60"
              title="Замер не нужен: клиент передумал, объект не готов. Решение примет менеджер"
            >
              {markingIrrelevant ? 'Помечаем…' : 'Неактуален'}
            </button>
          )}
          {canDecideIrrelevant && (
            <button
              onClick={() => setShowIrrelevantModal(true)}
              className="px-4 py-1.5 text-sm font-medium text-orange-800 bg-orange-100 border border-orange-300 hover:bg-orange-200 rounded-xl"
            >
              Решить по неактуальности
            </button>
          )}
          {canRequestRepeat && (
            <button
              onClick={handleRequestRepeat}
              disabled={requestingRepeat}
              className="px-4 py-1.5 text-sm font-medium text-amber-800 bg-amber-100 border border-amber-300 hover:bg-amber-200 rounded-xl disabled:opacity-60"
              title="Вернуть замер сервис-менеджеру на повторный выезд"
            >
              {requestingRepeat ? 'Назначаем…' : '↻ Повторный замер'}
            </button>
          )}
          <button
            onClick={handleDownloadPdf}
            disabled={pdfGenerating}
            className="px-3 py-1.5 text-sm font-medium text-gray-700 bg-gray-100 hover:bg-gray-200 rounded-xl disabled:opacity-60 disabled:cursor-not-allowed"
          >
            {pdfGenerating ? '⏳ Формируем PDF…' : '📄 Бланк PDF'}
          </button>
          <button
            onClick={() => navigate(`/measurements/${m.id}/print`)}
            title="Печатная версия бланка — работает без интернета"
            className="px-3 py-1.5 text-sm font-medium text-gray-700 bg-gray-100 hover:bg-gray-200 rounded-xl"
          >
            🖨 Печать бланка
          </button>
          {canUploadSignature && (
            <label className="px-3 py-1.5 text-sm font-medium text-gray-700 bg-gray-100 hover:bg-gray-200 rounded-xl cursor-pointer">
              {signatures.length > 0 ? '＋ Добавить фото подписи' : '✍ Загрузить фото подписи'}
              <input type="file" accept="image/*,.jfif" multiple onChange={handleUploadSignature} className="hidden" />
            </label>
          )}
        </div>
      </div>

      {actionError && (
        <div className="bg-red-50 border border-red-200 text-red-700 px-4 py-3 rounded-xl mb-4">{actionError}</div>
      )}
      {/* Замер закрыт, но ещё не обработан — СМ может дополнить его, не дожидаясь
          повторного замера. Менеджеру же важно видеть, что данные поменялись
          уже после закрытия. */}
      {canAmendAfterDone && (
        <div className="bg-blue-50 border border-blue-200 text-blue-900 px-4 py-3 rounded-xl mb-4">
          <span className="font-semibold">Замер выполнен.</span>{' '}
          Проёмы ещё можно дополнить и поправить — пока менеджер не обработал замер.
        </div>
      )}
      {showAmendedNotice && (
        <div className="bg-amber-50 border border-amber-300 text-amber-900 px-4 py-3 rounded-xl mb-4">
          <span className="font-semibold">Замер дополнялся после выполнения:</span>{' '}
          {new Date(m.updated_after_done_at!).toLocaleString('ru-RU')}. Проверьте проёмы перед обработкой.
        </div>
      )}
      {/* Менеджер вернул замер на повторный выезд — СМ должен видеть это и причину */}
      {m.previous && !m.is_done && (
        <div className="bg-amber-50 border border-amber-300 text-amber-900 px-4 py-3 rounded-xl mb-4">
          <span className="font-semibold">↻ Повторный замер к </span>
          <Link to={`/measurements/${m.previous}`} className="font-semibold underline">замеру №{m.previous}</Link>.{' '}
          {m.repeat_reason ? `Причина: ${m.repeat_reason}. ` : ''}
          Данные скопированы из прежнего замера — проверьте и скорректируйте их, затем нажмите «Замер выполнен».
        </div>
      )}
      {supersededBy && (
        <div className="bg-gray-50 border border-gray-300 text-gray-800 px-4 py-3 rounded-xl mb-4">
          По заказу назначен повторный замер —{' '}
          <Link to={`/measurements/${supersededBy}`} className="font-semibold text-primary-600 underline">
            замер №{supersededBy}
          </Link>. Этот замер сохранён как был.
        </div>
      )}
      {draftNotice && (
        <div className="bg-green-50 border border-green-200 text-green-800 px-4 py-3 rounded-xl mb-4 flex items-center justify-between gap-3">
          <span>📝 {draftNotice}</span>
          <button onClick={() => setDraftNotice(null)} className="text-green-700 hover:text-green-900 text-sm font-medium shrink-0">✕</button>
        </div>
      )}
      {offlineNotice && (
        <div className="bg-amber-50 border border-amber-200 text-amber-800 px-4 py-3 rounded-xl mb-4 flex items-center justify-between gap-3">
          <span>📡 {offlineNotice}</span>
          <button onClick={() => setOfflineNotice(null)} className="text-amber-700 hover:text-amber-900 text-sm font-medium shrink-0">✕</button>
        </div>
      )}
      {m.lift_impossible_warning && (
        <div className="bg-red-50 border border-red-200 text-red-700 px-4 py-3 rounded-xl mb-4 font-medium">
          ⚠️ {m.lift_impossible_warning}
        </div>
      )}
      {liftRequired && (m.lift_available === null || m.lift_available === undefined) && (
        <div className="bg-amber-50 border border-amber-200 text-amber-800 px-4 py-3 rounded-xl mb-4">
          ⚠️ Высота хотя бы одного проёма больше 2300 — поле «лифт» в заказе обязательно к заполнению.
        </div>
      )}

      {/* Комментарий менеджера из заявки — указания к выезду, СМ должен их видеть */}
      {m.request_comment && (
        <div className="bg-blue-50 border border-blue-200 text-blue-900 px-4 py-3 rounded-xl mb-4">
          <p className="text-xs font-semibold uppercase tracking-wider text-blue-700 mb-1">
            Комментарий к заявке
          </p>
          <p className="text-sm whitespace-pre-line">{m.request_comment}</p>
        </div>
      )}

      {/* Шапка-инфо */}
      <div className="grid grid-cols-1 md:grid-cols-2 gap-4 mb-4">
        <div className="bg-white rounded-xl shadow-sm border border-gray-200 p-4">
          <h2 className="text-sm font-semibold text-gray-700 uppercase tracking-wider mb-3">Контактное лицо</h2>
          <dl className="space-y-1.5 text-sm">
            <div className="flex justify-between">
              <dt className="text-gray-500">ФИО</dt><dd className="font-medium">{m.contact_name}</dd>
            </div>
            {m.contact_position && (
              <div className="flex justify-between">
                <dt className="text-gray-500">Должность</dt><dd>{m.contact_position}</dd>
              </div>
            )}
            <div className="flex justify-between">
              <dt className="text-gray-500">Телефон</dt>
              <dd><a href={`tel:${m.contact_phone}`} className="text-primary-600 hover:underline">{m.contact_phone}</a></dd>
            </div>
            <div className="flex justify-between">
              <dt className="text-gray-500">Адрес</dt><dd className="text-right max-w-[280px]">{m.address || '—'}</dd>
            </div>
          </dl>
        </div>
        <div className="bg-white rounded-xl shadow-sm border border-gray-200 p-4">
          <h2 className="text-sm font-semibold text-gray-700 uppercase tracking-wider mb-3">Документы</h2>
          <div className="space-y-2 text-sm">
            <div>
              <span className="text-gray-500 block mb-1">Документы, фото/видео из заказа (весь заказ):</span>
              <OrderAttachmentsBlock
                orderId={m.order_id}
                attachments={(m.order_attachments || []).filter((a) => !a.order_item)}
                readOnly
              />
            </div>
            <div>
              <span className="text-gray-500">Вложения заявки: </span>
              {(m.opening_plan_urls || []).length > 0 ? (
                <span className="inline-flex flex-wrap gap-x-3 gap-y-0.5 align-top">
                  {m.opening_plan_urls.map((f, idx) => (
                    <button
                      key={`${f.url}-${idx}`}
                      type="button"
                      onClick={() => {
                        if (isVideoFile(f.name) || isVideoFile(f.url)) {
                          setPlanFile(null)
                          setViewerFile(f)
                        } else {
                          setPlanFile((prev) => (prev?.url === f.url ? null : f))
                        }
                      }}
                      className={`hover:underline ${planFile?.url === f.url ? 'text-primary-800 font-semibold' : 'text-primary-600'}`}
                    >
                      {f.name}
                    </button>
                  ))}
                </span>
              ) : (
                <span className="text-gray-500">Нет файлов</span>
              )}
            </div>
            <div>
              <span className="text-gray-500">Общие вложения замера ({m.attachments.length}):</span>
              <ul className="mt-1 space-y-0.5">
                {m.attachments.filter((a) => !a.opening).map((a) => (
                  <li key={a.id} className="text-xs flex items-center gap-2">
                    <button
                      type="button"
                      onClick={() => a.file_url && setViewerFile({ url: a.file_url, name: a.name || 'Файл' })}
                      className="text-primary-600 hover:underline text-left"
                    >
                      {a.name || 'файл'}
                    </button>
                    {canEditOpenings && (
                      <button
                        type="button"
                        onClick={() => handleDeleteFile(null, a)}
                        className="text-red-500 hover:text-red-700"
                        title="Удалить файл"
                      >
                        ✕
                      </button>
                    )}
                  </li>
                ))}
              </ul>
              {canEditOpenings && (
                <label className="inline-block mt-2">
                  <span className="text-xs text-primary-600 cursor-pointer hover:underline">+ Загрузить файл</span>
                  <input
                    type="file"
                    onChange={(e) => handleUploadFile(null, e)}
                    className="hidden"
                  />
                </label>
              )}
            </div>
            {signatures.length > 0 && (
              <div>
                <span className="text-gray-500">Подпись клиента: </span>
                {signatures.map((s, i) => (
                  <span key={s.id} className="inline-flex items-center gap-1 mr-3">
                    <button
                      type="button"
                      onClick={() => setViewerFile({ url: s.url, name: `Подпись клиента ${i + 1}` })}
                      className="text-primary-600 hover:underline"
                    >
                      {signatures.length > 1 ? `Открыть ${i + 1}` : 'Открыть'}
                    </button>
                    {canUploadSignature && s.id > 0 && (
                      <button
                        type="button"
                        onClick={() => handleDeleteSignature(s.id, i)}
                        title="Удалить фото подписи"
                        className="text-gray-400 hover:text-red-600"
                      >
                        ✕
                      </button>
                    )}
                  </span>
                ))}
              </div>
            )}
          </div>
        </div>
      </div>

      {/* Условия объекта — заполняет СМ */}
      <div className="bg-white rounded-xl shadow-sm border border-gray-200 p-4 mb-4">
        <div className="flex items-center justify-between mb-3">
          <h2 className="text-sm font-semibold text-gray-700 uppercase tracking-wider">Условия объекта</h2>
          {savingConditions && <span className="text-xs text-gray-400">сохранение...</span>}
        </div>
        <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
          <div>
            <label className={labelCls}>
              Возможен подъём на лифте? <span className="text-red-600">*</span>
              {liftRequired && <span className="text-red-600"> (высота &gt; 2300)</span>}
            </label>
            <select
              value={m.lift_available === null || m.lift_available === undefined ? '' : String(m.lift_available)}
              onChange={(e) => saveConditions({ lift_available: e.target.value === '' ? null : e.target.value === 'true' })}
              disabled={!canEditOpenings}
              className={fieldCls}
            >
              <option value="">— не указано —</option>
              <option value="true">Да</option>
              <option value="false">Нет</option>
            </select>
          </div>
          <div>
            <label className={labelCls}>Возможен подъём по лестнице? <span className="text-red-600">*</span></label>
            <select
              value={m.stairs_available === null || m.stairs_available === undefined ? '' : String(m.stairs_available)}
              onChange={(e) => saveConditions({ stairs_available: e.target.value === '' ? null : e.target.value === 'true' })}
              disabled={!canEditOpenings}
              className={fieldCls}
            >
              <option value="">— не указано —</option>
              <option value="true">Да</option>
              <option value="false">Нет</option>
            </select>
          </div>
          <div>
            <label className={labelCls}>Нужен пронос до подъезда? <span className="text-red-600">*</span></label>
            <select
              value={m.carry_to_entrance === null || m.carry_to_entrance === undefined ? '' : String(m.carry_to_entrance)}
              onChange={(e) => saveConditions({ carry_to_entrance: e.target.value === '' ? null : e.target.value === 'true' })}
              disabled={!canEditOpenings}
              className={fieldCls}
            >
              <option value="">— не указано —</option>
              <option value="true">Нужен</option>
              <option value="false">Не нужен</option>
            </select>
          </div>
          <div>
            <label className={labelCls}>Этаж <span className="text-red-600">*</span></label>
            <input
              type="text"
              defaultValue={m.floor_number || ''}
              onBlur={(e) => { if (e.target.value !== (m.floor_number || '')) saveConditions({ floor_number: e.target.value }) }}
              disabled={!canEditOpenings}
              className={fieldCls}
              placeholder="Например: 5"
              maxLength={20}
              required
            />
          </div>
          <div>
            <label className={labelCls}>Готовность пола</label>
            <input
              type="text"
              defaultValue={m.floor_readiness || ''}
              onBlur={(e) => { if (e.target.value !== (m.floor_readiness || '')) saveConditions({ floor_readiness: e.target.value }) }}
              disabled={!canEditOpenings}
              className={fieldCls}
              placeholder="Например: готов / черновой / стяжка"
            />
          </div>
          <div>
            <label className={labelCls}>Оплата удалённости</label>
            <select
              value={m.distance_payment || ''}
              onChange={(e) => saveConditions({ distance_payment: e.target.value as DistancePayment | '' })}
              disabled={!canEditOpenings}
              className={fieldCls}
            >
              <option value="">— не указано —</option>
              {(Object.keys(DISTANCE_PAYMENT_DISPLAY) as DistancePayment[]).map((p) => (
                <option key={p} value={p}>{DISTANCE_PAYMENT_DISPLAY[p]}</option>
              ))}
            </select>
          </div>
          <div>
            <label className={labelCls}>
              Расстояние, км{m.distance_payment && <span className="text-red-600"> *</span>}
            </label>
            <input
              type="text"
              inputMode="decimal"
              defaultValue={m.distance_km ? String(Number(m.distance_km)) : ''}
              onBlur={(e) => {
                const value = e.target.value.trim().replace(',', '.')
                const current = m.distance_km ? String(Number(m.distance_km)) : ''
                if (value !== current) saveConditions({ distance_km: value || null })
              }}
              disabled={!canEditOpenings}
              className={fieldCls}
              placeholder="Например: 25"
            />
          </div>
          {/* Замер оплачен клиентом на месте: в отчёте по зарплате он есть, но в расчёт не идёт */}
          <label className="flex items-center gap-2 text-sm font-medium text-gray-700 cursor-pointer md:col-span-2">
            <input
              type="checkbox"
              checked={!!m.paid_on_site}
              onChange={(e) => saveConditions({ paid_on_site: e.target.checked })}
              disabled={!canEditOpenings}
              className="h-5 w-5 rounded border-gray-300 text-primary-600 focus:ring-primary-500"
            />
            Замер оплачен на месте
          </label>
        </div>
        {m.lift_impossible_warning && (
          <div className="mt-3 bg-red-50 border border-red-200 text-red-700 px-3 py-2 rounded-lg text-sm font-medium">
            ⚠️ {m.lift_impossible_warning}
          </div>
        )}
      </div>

      {/* Проёмы */}
      <div className="space-y-4">
        <div className="flex items-center justify-between">
          <h2 className="text-lg font-bold text-gray-900">Проёмы ({m.openings.length})</h2>
          {canEditOpenings && (
            <button
              onClick={addOpening}
              className="px-3 py-1.5 text-sm font-medium text-white bg-primary-600 hover:bg-primary-700 rounded-xl"
            >
              + Добавить проём
            </button>
          )}
        </div>
        {m.openings.length === 0 && (
          <div className="bg-white rounded-xl shadow-sm border border-gray-200 p-6 text-center text-sm text-gray-500">
            Проёмы ещё не добавлены{canEditOpenings ? '. Нажмите «+ Добавить проём».' : ''}
          </div>
        )}
        {m.openings.map((op) => (
          <div key={op.id} id={`opening-${op.id}`} className="bg-white rounded-xl shadow-sm border border-gray-200 p-4 scroll-mt-20">
            <div className="flex items-center justify-between gap-2 mb-3 pb-2 border-b border-gray-200">
              <h3 className="text-base font-semibold text-gray-900">
                Проём #{op.opening_number}{op.room_name && ` — ${op.room_name}`}
              </h3>
              <div className="flex items-center gap-2">
                {savingOpeningId === op.id && <span className="text-xs text-gray-400">сохранение...</span>}
                {canEditOpenings && (
                  <>
                    <button
                      onClick={() => copyOpening(op)}
                      className="px-2 py-1 text-xs text-gray-700 bg-gray-100 hover:bg-gray-200 rounded-lg"
                    >
                      Копировать
                    </button>
                    <button
                      onClick={() => deleteOpening(op)}
                      className="px-2 py-1 text-xs text-red-700 bg-red-50 hover:bg-red-100 rounded-lg"
                    >
                      Удалить
                    </button>
                  </>
                )}
              </div>
            </div>

            {op.inverso_warning && (
              <div className="bg-red-50 border border-red-200 text-red-700 px-3 py-2 rounded-lg mb-3 text-sm font-medium">
                ⚠️ {op.inverso_warning}
              </div>
            )}

            {/* Идентификация проёма (СМ заполняет сам — раньше копировалось из заказа) */}
            <div className="mb-3 grid grid-cols-2 md:grid-cols-3 gap-3">
              <div>
                <label className={labelCls}>№ проёма</label>
                <input
                  type="number"
                  value={op.opening_number ?? ''}
                  onChange={(e) => updateOpeningLocal(op.id, 'opening_number', e.target.value ? Number(e.target.value) : 0)}
                  onBlur={() => saveOpening(op)}
                  disabled={!canEditOpenings}
                  className={fieldCls}
                />
              </div>
              <div className="col-span-1 md:col-span-1">
                <label className={labelCls}>Помещение</label>
                <input
                  type="text"
                  value={op.room_name}
                  onChange={(e) => updateOpeningLocal(op.id, 'room_name', e.target.value)}
                  onBlur={() => saveOpening(op)}
                  disabled={!canEditOpenings}
                  className={fieldCls}
                  placeholder="напр. Спальня"
                />
              </div>
              <div>
                <label className={labelCls}>Тип двери</label>
                <select
                  value={op.door_type}
                  onChange={(e) => {
                    const doorType = e.target.value as DoorType
                    updateOpeningLocal(op.id, 'door_type', doorType)
                    setTimeout(() => saveOpening({ ...op, door_type: doorType, ...openingResetForDoorType(op, doorType) }), 0)
                  }}
                  disabled={!canEditOpenings}
                  className={fieldCls}
                >
                  <option value="">—</option>
                  {Object.entries(DOOR_TYPE_DISPLAY).map(([value, label]) => (
                    <option key={value} value={value}>{label}</option>
                  ))}
                </select>
              </div>
            </div>

            {/* Фактические размеры проёма */}
            <div className="mb-3">
              <div className="text-xs font-medium text-gray-500 uppercase mb-2">Фактические размеры проёма *</div>
              <div className="grid grid-cols-3 gap-3">
                <div>
                  <label className={labelCls}>Высота, мм</label>
                  <input
                    type="number"
                    value={op.actual_height ?? ''}
                    onChange={(e) => updateOpeningLocal(op.id, 'actual_height', e.target.value ? Number(e.target.value) : null)}
                    onBlur={() => saveOpening(op)}
                    disabled={!canEditOpenings}
                    className={fieldCls}
                  />
                </div>
                <div>
                  <label className={labelCls}>Ширина, мм</label>
                  <input
                    type="number"
                    value={op.actual_width ?? ''}
                    onChange={(e) => updateOpeningLocal(op.id, 'actual_width', e.target.value ? Number(e.target.value) : null)}
                    onBlur={() => saveOpening(op)}
                    disabled={!canEditOpenings}
                    className={fieldCls}
                  />
                </div>
                <div>
                  <label className={labelCls}>Глубина, мм</label>
                  <input
                    type="number"
                    value={op.actual_depth ?? ''}
                    onChange={(e) => updateOpeningLocal(op.id, 'actual_depth', e.target.value ? Number(e.target.value) : null)}
                    onBlur={() => saveOpening(op)}
                    disabled={!canEditOpenings}
                    className={fieldCls}
                  />
                </div>
              </div>
            </div>

            {/* Открывание — до рекомендуемых размеров: СМ выбирает его сразу после
                фактических размеров, а рекомендации смотрит уже с учётом открывания */}
            <div className="mb-3 grid grid-cols-1 md:grid-cols-2 gap-3">
              <div>
                <label className={labelCls}>Открывание *</label>
                <select
                  value={op.opening_type}
                  onChange={(e) => {
                    updateOpeningLocal(op.id, 'opening_type', e.target.value as any)
                    setTimeout(() => saveOpening({ ...op, opening_type: e.target.value as any }), 0)
                  }}
                  disabled={!canEditOpenings}
                  className={fieldCls}
                  title={op.opening_type ? OPENING_TYPE_DISPLAY[op.opening_type] : ''}
                >
                  <option value="">—</option>
                  {openingOptions(op).map((value) => (
                    <option key={value} value={value}>{OPENING_TYPE_SHORT[value]}</option>
                  ))}
                </select>
                {isInverso(op.opening_type) && (
                  <p className="text-xs text-red-600 mt-1">⚠️ Inverso: увеличьте высоту полотна на 1 см.</p>
                )}
              </div>
              {op.door_type === DOUBLE_DOOR_TYPE && (
                <div>
                  <label className={labelCls}>Рабочая створка</label>
                  <select
                    value={op.working_leaf || ''}
                    onChange={(e) => {
                      const leaf = e.target.value as WorkingLeaf
                      updateOpeningLocal(op.id, 'working_leaf', leaf)
                      setTimeout(() => saveOpening({ ...op, working_leaf: leaf }), 0)
                    }}
                    disabled={!canEditOpenings}
                    className={fieldCls}
                  >
                    <option value="">—</option>
                    {WORKING_LEAVES.map((leaf) => <option key={leaf} value={leaf}>{leaf}</option>)}
                  </select>
                </div>
              )}
            </div>

            {/* Рекомендации: рек. дверь редактируется СМ, рек. проём считается от неё */}
            <div className="mb-3 grid grid-cols-1 md:grid-cols-2 gap-3 text-sm">
              <div className="p-3 bg-blue-50 rounded-lg">
                <div className="flex items-center justify-between mb-1">
                  <div className="text-xs font-medium text-blue-700 uppercase">Рекомендуемый размер двери</div>
                  {op.recommended_door_is_manual && (
                    <button
                      type="button"
                      onClick={() => saveRecommendedDoor(op, { h: null, w: null })}
                      disabled={!canEditOpenings}
                      title="Вернуть авторасчёт (проём −70 / −100)"
                      className="text-xs text-blue-600 hover:text-blue-800 hover:underline"
                    >
                      ↺ авто
                    </button>
                  )}
                </div>
                <div className="grid grid-cols-2 gap-2">
                  <input
                    type="number"
                    value={op.recommended_door_height ?? ''}
                    onChange={(e) => updateOpeningLocal(op.id, 'recommended_door_height', e.target.value ? Number(e.target.value) : null)}
                    onBlur={() => saveRecommendedDoor(op)}
                    disabled={!canEditOpenings}
                    className={fieldCls}
                    placeholder="Высота, мм"
                  />
                  {/* Двустворчатая: ширины двух полотен суммой («800 + 800») */}
                  {op.door_type === DOUBLE_DOOR_TYPE ? (
                    <input
                      type="text"
                      value={op.recommended_door_width_parts ?? ''}
                      onChange={(e) => updateOpeningLocal(op.id, 'recommended_door_width_parts', e.target.value)}
                      onBlur={() => saveRecommendedDoor(op)}
                      disabled={!canEditOpenings}
                      className={fieldCls}
                      placeholder="800 + 800"
                    />
                  ) : (
                    <input
                      type="number"
                      value={op.recommended_door_width ?? ''}
                      onChange={(e) => updateOpeningLocal(op.id, 'recommended_door_width', e.target.value ? Number(e.target.value) : null)}
                      onBlur={() => saveRecommendedDoor(op)}
                      disabled={!canEditOpenings}
                      className={fieldCls}
                      placeholder="Ширина, мм"
                    />
                  )}
                </div>
                <div className="text-xs text-blue-600 mt-1">
                  {op.door_type === DOUBLE_DOOR_TYPE
                    ? `ширина — сумма ширин двух полотен${op.recommended_door_width ? ` (итого ${op.recommended_door_width} мм)` : ''}`
                    : NO_AUTO_RECOMMENDATION_DOOR_TYPES.includes(op.door_type as DoorType)
                      ? 'для этого типа двери авторасчёта нет — заполняется вручную (не обязательно)'
                      : op.recommended_door_is_manual
                        ? '✎ задан вручную — рекомендации считаются от этого размера'
                        : 'авторасчёт: проём −70 / −100. Можно отредактировать'}
                </div>
              </div>
              <div className="p-3 bg-cyan-50 rounded-lg">
                <div className="text-xs font-medium text-cyan-700 uppercase mb-1">Рекомендуемый размер проёма</div>
                {/* Сдвижная / «другое»: авторасчёта нет — СМ вводит проём сам */}
                {NO_AUTO_RECOMMENDATION_DOOR_TYPES.includes(op.door_type as DoorType) ? (
                  <>
                    <div className="grid grid-cols-2 gap-2">
                      <input
                        type="number"
                        value={op.recommended_opening_height ?? ''}
                        onChange={(e) => updateOpeningLocal(op.id, 'recommended_opening_height', e.target.value ? Number(e.target.value) : null)}
                        onBlur={() => saveOpening(op)}
                        disabled={!canEditOpenings}
                        className={fieldCls}
                        placeholder="Высота, мм"
                      />
                      <input
                        type="number"
                        value={op.recommended_opening_width ?? ''}
                        onChange={(e) => updateOpeningLocal(op.id, 'recommended_opening_width', e.target.value ? Number(e.target.value) : null)}
                        onBlur={() => saveOpening(op)}
                        disabled={!canEditOpenings}
                        className={fieldCls}
                        placeholder="Ширина, мм"
                      />
                    </div>
                    <div className="text-xs text-cyan-600 mt-1">заполняется вручную (не обязательно)</div>
                  </>
                ) : (
                  <>
                    <div className="text-cyan-900">
                      Высота: <strong>{op.recommended_opening_height ?? '—'}</strong> · Ширина: <strong>{op.recommended_opening_width ?? '—'}</strong>
                    </div>
                    <div className="text-xs text-cyan-600 mt-1">
                      {op.door_type === DOUBLE_DOOR_TYPE
                        ? '(высота +70 / сумма ширин полотен +100)'
                        : '(рек. дверь +70 / +100)'}
                    </div>
                  </>
                )}
              </div>
            </div>

            {/* Текст рекомендации — от рекомендуемой двери */}
            {(() => {
              const text = buildRecommendationText(op.actual_height, op.actual_width, op.recommended_door_height, op.recommended_door_width, op.door_type, op.recommended_opening_height, op.recommended_opening_width)
              if (!text) return null
              return (
                <div className="mb-3 p-3 bg-amber-50 border border-amber-200 rounded-lg text-sm text-amber-900">
                  💡 {text}
                </div>
              )
            })()}

            {/* Добор */}
            <div className="mb-3 grid grid-cols-1 md:grid-cols-2 gap-3">
              <div>
                <label className={labelCls}>Добор, количество (можно дробное)</label>
                <input
                  type="text"
                  inputMode="decimal"
                  value={op.addon_qty ?? ''}
                  onChange={(e) => updateOpeningLocal(op.id, 'addon_qty', normalizeDecimal(e.target.value))}
                  onBlur={() => saveOpening(op)}
                  disabled={!canEditOpenings}
                  className={fieldCls}
                  placeholder="например, 1.5"
                />
                {/* Старые замеры хранят ширину добора в мм — показываем, чтобы не потерять данные */}
                {op.addon_width != null && (
                  <p className="text-xs text-gray-500 mt-1">Ранее указана ширина добора: {op.addon_width} мм</p>
                )}
              </div>
            </div>

            {/* Наличники */}
            <div className="mb-3 grid grid-cols-1 md:grid-cols-2 gap-3">
              <div>
                <label className={labelCls}>Наличник лицевой, кол-во (можно дробное)</label>
                <input
                  type="text"
                  inputMode="decimal"
                  value={op.face_trim_qty ?? ''}
                  onChange={(e) => updateOpeningLocal(op.id, 'face_trim_qty', normalizeDecimal(e.target.value))}
                  onBlur={() => saveOpening(op)}
                  disabled={!canEditOpenings}
                  className={fieldCls}
                  placeholder="например, 1.5"
                />
                <input
                  type="text"
                  value={op.face_trim_comment}
                  onChange={(e) => updateOpeningLocal(op.id, 'face_trim_comment', e.target.value)}
                  onBlur={() => saveOpening(op)}
                  disabled={!canEditOpenings}
                  className={`${fieldCls} mt-1`}
                  placeholder="Комментарий (лицо)"
                />
              </div>
              <div>
                <label className={labelCls}>Наличник оборотный, кол-во</label>
                <input
                  type="text"
                  inputMode="decimal"
                  value={op.back_trim_qty ?? ''}
                  onChange={(e) => updateOpeningLocal(op.id, 'back_trim_qty', normalizeDecimal(e.target.value))}
                  onBlur={() => saveOpening(op)}
                  disabled={!canEditOpenings}
                  className={fieldCls}
                />
                <input
                  type="text"
                  value={op.back_trim_comment}
                  onChange={(e) => updateOpeningLocal(op.id, 'back_trim_comment', e.target.value)}
                  onBlur={() => saveOpening(op)}
                  disabled={!canEditOpenings}
                  className={`${fieldCls} mt-1`}
                  placeholder="Комментарий (оборот)"
                />
              </div>
            </div>

            {/* Панели: галочка открывает количество; в зарплате СМ каждая панель — как проём */}
            <div className="mb-3 flex flex-wrap items-center gap-3">
              <label className="inline-flex items-center gap-2 text-sm font-medium text-gray-700 cursor-pointer">
                <input
                  type="checkbox"
                  checked={!!op.has_panels}
                  onChange={(e) => {
                    const checked = e.target.checked
                    // Сразу 1 шт.: без количества сервер галочку не примет
                    const next = { ...op, has_panels: checked, panels_count: checked ? (op.panels_count || 1) : null }
                    // Одним обновлением: два вызова updateOpeningLocal подряд затёрли бы друг друга
                    setM((prev) => prev ? { ...prev, openings: prev.openings.map((o) => o.id === op.id ? next : o) } : prev)
                    saveOpening(next)
                  }}
                  disabled={!canEditOpenings}
                  className="h-5 w-5 rounded border-gray-300 text-primary-600 focus:ring-primary-500"
                />
                Панели
              </label>
              {op.has_panels && (
                <div className="flex items-center gap-2">
                  <input
                    type="text"
                    inputMode="numeric"
                    value={op.panels_count ?? ''}
                    onChange={(e) => {
                      const digits = e.target.value.replace(/\D/g, '').slice(0, 3)
                      updateOpeningLocal(op.id, 'panels_count', digits ? Number(digits) : null)
                    }}
                    onBlur={() => saveOpening({ ...op, panels_count: op.panels_count || 1 })}
                    disabled={!canEditOpenings}
                    className={`${fieldCls} w-24`}
                    aria-label="Количество панелей"
                  />
                  <span className="text-sm text-gray-500">шт.</span>
                </div>
              )}
            </div>

            {/* Доп. фурнитура / порог / примечания */}
            <div className="mb-3 grid grid-cols-1 md:grid-cols-2 gap-3">
              <div>
                <label className={labelCls}>Доп. фурнитура</label>
                <AutoResizeTextarea
                  value={op.extra_hardware}
                  onChange={(e) => updateOpeningLocal(op.id, 'extra_hardware', e.target.value)}
                  onBlur={() => saveOpening(op)}
                  disabled={!canEditOpenings}
                  className={fieldCls}
                />
              </div>
              <div>
                <label className={labelCls}>Порог</label>
                <AutoResizeTextarea
                  value={op.threshold}
                  onChange={(e) => updateOpeningLocal(op.id, 'threshold', e.target.value)}
                  onBlur={() => saveOpening(op)}
                  disabled={!canEditOpenings}
                  className={fieldCls}
                />
              </div>
            </div>

            <div className="mb-3">
              <label className={labelCls}>Примечания / рекомендации</label>
              <AutoResizeTextarea
                value={op.notes}
                onChange={(e) => updateOpeningLocal(op.id, 'notes', e.target.value)}
                onBlur={() => saveOpening(op)}
                disabled={!canEditOpenings}
                className={fieldCls}
              />
            </div>

            {(() => {
              const fromOrder = (m.order_attachments || []).filter(
                (a) => a.order_item === op.order_item,
              )
              if (fromOrder.length === 0) return null
              return (
                <div className="mb-3 p-3 bg-blue-50/50 rounded-lg border border-blue-100">
                  <p className="text-xs font-medium text-gray-600 mb-2">Из заказа по этому проёму:</p>
                  <OrderAttachmentsBlock
                    orderId={m.order_id}
                    attachments={fromOrder}
                    readOnly
                  />
                </div>
              )
            })()}

            {/* Файлы по проёму (замер) */}
            <div>
              <div className="text-xs font-medium text-gray-500 uppercase mb-1">Файлы / схемы по проёму ({op.attachments.length})</div>
              <ul className="space-y-0.5">
                {op.attachments.map((a) => (
                  <li key={a.id} className="text-xs flex items-center gap-2">
                    <button
                      type="button"
                      onClick={() => a.file_url && setViewerFile({ url: a.file_url, name: a.name || 'Файл' })}
                      className="text-primary-600 hover:underline text-left"
                    >
                      {a.name || 'файл'}
                    </button>
                    {canEditOpenings && (
                      <button
                        type="button"
                        onClick={() => handleDeleteFile(op.id, a)}
                        className="text-red-500 hover:text-red-700"
                        title="Удалить файл"
                      >
                        ✕
                      </button>
                    )}
                  </li>
                ))}
              </ul>
              {canEditOpenings && (
                <label className="inline-block mt-2">
                  <span className="text-xs text-primary-600 cursor-pointer hover:underline">+ Прикрепить файл к проёму</span>
                  <input
                    type="file"
                    onChange={(e) => handleUploadFile(op.id, e)}
                    className="hidden"
                  />
                </label>
              )}
            </div>
          </div>
        ))}

        {/* Дублирующие кнопки снизу — чтобы не прокручивать вверх после длинного списка */}
        {m.openings.length > 0 && (canEditOpenings || canMarkDone) && (
          <div className="flex flex-wrap justify-center items-center gap-3 pt-2">
            {canEditOpenings && (
              <button
                onClick={addOpening}
                className="px-4 py-2 text-sm font-medium text-primary-600 border border-primary-300 hover:bg-primary-50 rounded-xl"
              >
                + Добавить проём
              </button>
            )}
            {canMarkDone && (
              <button
                onClick={handleMarkDone}
                className="px-5 py-2 text-sm font-medium text-white bg-green-600 hover:bg-green-700 rounded-xl"
              >
                ✓ Замер выполнен
              </button>
            )}
          </div>
        )}
      </div>

      {showSchedule && (
        <ScheduleMeasurementModal
          measurementId={m.id}
          initialDate={m.measurement_date}
          initialEnd={m.measurement_end}
          contactName={m.contact_name}
          onClose={() => setShowSchedule(false)}
          onScheduled={() => {
            setShowSchedule(false)
            load()
          }}
        />
      )}

      <FloatingFileViewer
        file={planFile}
        onClose={() => setPlanFile(null)}
        onHeightChange={setPlanPanelVh}
      />

      {viewerFile && (
        <FileViewer
          fileUrl={viewerFile.url}
          fileName={viewerFile.name}
          onClose={() => setViewerFile(null)}
        />
      )}
      {/* Окно менеджеру: СМ пометил замер неактуальным, нужно решение.
          Закрыть можно, не решая, — тогда замер просто остаётся в заявках. */}
      {showIrrelevantModal && m.irrelevant_requested_at && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4">
          <div className="bg-white rounded-2xl shadow-xl w-full max-w-lg p-5">
            <h3 className="text-lg font-semibold text-gray-900">
              Сервис-менеджер пометил замер как неактуальный
            </h3>
            <div className="mt-3 text-sm text-gray-700 space-y-1">
              <p>
                {m.irrelevant_requested_by_name || 'Сервис-менеджер'} ·{' '}
                {new Date(m.irrelevant_requested_at).toLocaleString('ru-RU')}
              </p>
              {m.irrelevant_reason ? (
                <p className="rounded-lg bg-gray-50 border border-gray-200 p-3">
                  {m.irrelevant_reason}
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
      {pdfGenerating && (
        <LoadingOverlay message="Формируем PDF-бланк замера…" hint="Это может занять несколько секунд, не закрывайте страницу." />
      )}
    </div>
  )
}

export default MeasurementForm
