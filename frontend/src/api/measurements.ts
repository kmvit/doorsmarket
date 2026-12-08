import apiClient from './client'
import {
  Measurement, MeasurementListItem, MeasurementFolder,
  MeasurementOpening, MeasurementAttachment,
} from '../types/measurements'
import {
  MeasurementFolderCount, MeasurementRequest, DoorType, DOUBLE_DOOR_TYPE,
  NO_AUTO_RECOMMENDATION_DOOR_TYPES, splitDoubleDoorWidth, sumDoorWidthParts,
  DOOR_TYPE_DISPLAY, OPENING_TYPE_DISPLAY,
} from '../types/orders'
import { measurementUtils, cacheUtils, withOfflineFallback, db } from '../services/offline'
import { requestQueue, requestWithQueue, isNetworkError, resolveTempId } from '../services/sync'

// TTL кеша для вспомогательных данных — 7 дней, чтобы пережить длительный офлайн
const LONG_TTL = 7 * 24 * 60 * 60 * 1000

// ===== Офлайн-режим проёмов (полевой сценарий замерщика) =====

// Локальная копия проёма, созданного офлайн, хранит ссылку на отложенный POST
type LocalOpening = MeasurementOpening & { _pendingRequestId?: number }

// Временный отрицательный id для проёмов, созданных офлайн (не пересекается с серверными)
let tempSeq = 0
const nextTempId = (): number => -(Date.now() * 100 + (tempSeq++ % 100))

// Пустой проём с дефолтами под UI (форма обращается к attachments и строковым полям)
const emptyOpening = (measurementId: number, data: Partial<MeasurementOpening>): MeasurementOpening => ({
  id: nextTempId(),
  measurement: measurementId,
  order_item: null,
  opening_number: 1,
  room_name: '',
  door_type: '' as MeasurementOpening['door_type'],
  door_type_display: '',
  actual_height: null,
  actual_width: null,
  actual_depth: null,
  recommended_door_height: null,
  recommended_door_width: null,
  recommended_door_width_parts: '',
  recommended_door_is_manual: false,
  recommended_opening_height: null,
  recommended_opening_width: null,
  opening_type: '' as MeasurementOpening['opening_type'],
  opening_type_display: '',
  addon_width: null,
  addon_qty: null,
  face_trim_qty: null,
  face_trim_comment: '',
  back_trim_qty: null,
  back_trim_comment: '',
  working_leaf: '',
  has_panels: false,
  panels_count: null,
  extra_hardware: '',
  threshold: '',
  notes: '',
  attachments: [],
  inverso_warning: null,
  recommendation_text: '',
  ...data,
})

// Обновить проёмы внутри локальной копии замера (IndexedDB + кеш) —
// чтобы изменения переживали перезагрузку страницы офлайн
const applyOpeningsToLocalDetail = async (
  measurementId: number,
  mutate: (openings: MeasurementOpening[]) => MeasurementOpening[],
): Promise<void> => {
  try {
    const cacheKey = `measurement_detail_${measurementId}`
    const detail: Measurement | undefined =
      (await measurementUtils.getDetail(measurementId)) ||
      (await cacheUtils.getStale(cacheKey)) ||
      undefined
    if (detail) {
      const updated = { ...detail, openings: mutate(detail.openings || []) }
      await measurementUtils.saveDetail(updated)
      await cacheUtils.set(cacheKey, updated)
    }
  } catch (e) {
    console.warn('[Offline] Не удалось обновить локальную копию замера:', e)
  }
}

// Добавить вложение в локальную копию замера (IndexedDB + кеш) — чтобы файл,
// прикреплённый офлайн, сразу был виден в списке и пережил перезагрузку страницы.
const applyAttachmentToLocalDetail = async (
  measurementId: number,
  attachment: MeasurementAttachment,
): Promise<void> => {
  try {
    const cacheKey = `measurement_detail_${measurementId}`
    const detail: Measurement | undefined =
      (await measurementUtils.getDetail(measurementId)) ||
      (await cacheUtils.getStale(cacheKey)) ||
      undefined
    if (!detail) return
    let updated: Measurement
    if (attachment.opening) {
      // Вложение к проёму — кладём в attachments нужного проёма
      updated = {
        ...detail,
        openings: (detail.openings || []).map((o) =>
          o.id === attachment.opening
            ? { ...o, attachments: [...(o.attachments || []), attachment] }
            : o,
        ),
      }
    } else {
      // Общее вложение замера
      updated = { ...detail, attachments: [...(detail.attachments || []), attachment] }
    }
    await measurementUtils.saveDetail(updated)
    await cacheUtils.set(cacheKey, updated)
  } catch (e) {
    console.warn('[Offline] Не удалось добавить вложение в локальную копию замера:', e)
  }
}

const removeAttachmentFromLocalDetail = async (
  measurementId: number,
  attachmentId: number,
): Promise<void> => {
  try {
    const cacheKey = `measurement_detail_${measurementId}`
    const detail: Measurement | undefined =
      (await measurementUtils.getDetail(measurementId)) ||
      (await cacheUtils.getStale(cacheKey)) ||
      undefined
    if (!detail) return
    const updated: Measurement = {
      ...detail,
      attachments: (detail.attachments || []).filter((a) => a.id !== attachmentId),
      openings: (detail.openings || []).map((o) => ({
        ...o,
        attachments: (o.attachments || []).filter((a) => a.id !== attachmentId),
      })),
    }
    await measurementUtils.saveDetail(updated)
    await cacheUtils.set(cacheKey, updated)
  } catch (e) {
    console.warn('[Offline] Не удалось убрать вложение из локальной копии замера:', e)
  }
}

// Текст предупреждения по Inverso — копия серверного inverso_warning_text()
const INVERSO_WARNING_TEXT = 'Inverso: увеличьте высоту полотна на 1 см.'

// Локальный пересчёт рекомендаций проёма — зеркало серверного _recalc_recommendations.
// Нужен в офлайне: сервер недоступен, а рек. размеры и текст должны появляться сразу.
const recalcOpeningLocal = <T extends MeasurementOpening>(op: T, patch?: Partial<MeasurementOpening>): T => {
  const isDouble = op.door_type === DOUBLE_DOOR_TYPE
  const noAuto = NO_AUTO_RECOMMENDATION_DOOR_TYPES.includes(op.door_type as DoorType)
  // СМ прислал рек. размер двери → ручной режим (пустые значения возвращают авторасчёт)
  if (patch && ('recommended_door_height' in patch || 'recommended_door_width' in patch
    || 'recommended_door_width_parts' in patch)) {
    op.recommended_door_is_manual = Boolean(
      op.recommended_door_height || op.recommended_door_width || op.recommended_door_width_parts,
    )
  }
  // Двустворчатая: числовая ширина = сумма ширин полотен из строки «800 + 800»
  if (isDouble && op.recommended_door_width_parts) {
    op.recommended_door_width = sumDoorWidthParts(op.recommended_door_width_parts)
  }
  if (!isDouble) op.recommended_door_width_parts = ''
  if (!op.recommended_door_is_manual) {
    const door = calculateDoorRecommendation(op.actual_height, op.actual_width, op.door_type)
    op.recommended_door_height = door.h
    op.recommended_door_width = door.w
    if (isDouble) op.recommended_door_width_parts = splitDoubleDoorWidth(door.w)
  }
  const opening = calculateOpeningRecommendation(
    op.recommended_door_height, op.recommended_door_width, op.door_type,
  )
  // Сдвижная / «другое»: рек. проём заполняет СМ — не затираем введённое
  if (!noAuto) {
    op.recommended_opening_height = opening.h
    op.recommended_opening_width = opening.w
  }
  op.recommendation_text = buildRecommendationText(
    op.actual_height, op.actual_width, op.recommended_door_height, op.recommended_door_width,
    op.door_type, op.recommended_opening_height, op.recommended_opening_width,
  )
  // Подписи типа двери и открывания считает сервер (get_*_display), и офлайн они
  // оставались пустыми или от прежнего значения: СМ выбирал открывание, оно
  // сохранялось и уезжало на сервер, а в бланке на планшете стоял прочерк.
  // Словари подписей — копия серверных choices, см. types/orders.ts.
  op.door_type_display = op.door_type ? (DOOR_TYPE_DISPLAY[op.door_type] ?? '') : ''
  op.opening_type_display = op.opening_type ? (OPENING_TYPE_DISPLAY[op.opening_type] ?? '') : ''
  // Предупреждение по Inverso приходило тем же ответом сервера — офлайн СМ его
  // не видел, хотя полотно надо поднять на сантиметр
  op.inverso_warning = isInverso(op.opening_type) ? INVERSO_WARNING_TEXT : null
  return op
}

// Метка создания проёма (см. client_uid на сервере)
const newClientUid = (): string => {
  try {
    if (typeof crypto !== 'undefined' && 'randomUUID' in crypto) return crypto.randomUUID()
  } catch { /* старый Safari — ниже запасной вариант */ }
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`
}

// Найти id замера по id проёма (по локальным данным)
const findMeasurementIdByOpening = async (openingId: number): Promise<number | null> => {
  const local = await db.measurementOpenings.get(openingId)
  if (local?.measurement) return local.measurement
  const all = await db.measurements.toArray()
  const found = all.find((mm) => (mm.openings || []).some((o) => o.id === openingId))
  return found?.id ?? null
}

// Достать локальную копию проёма (из таблицы проёмов или из копии замера)
const getLocalOpening = async (openingId: number): Promise<LocalOpening | undefined> => {
  const fromTable = (await db.measurementOpenings.get(openingId)) as LocalOpening | undefined
  if (fromTable) return fromTable
  const measurementId = await findMeasurementIdByOpening(openingId)
  if (!measurementId) return undefined
  const detail = await measurementUtils.getDetail(measurementId)
  return detail?.openings?.find((o) => o.id === openingId) as LocalOpening | undefined
}

// Клиентский фильтр папки — зеркало серверного apply_measurement_folder.
// Нужен офлайн: getList() отдаёт ВСЕ замеры из IndexedDB, без него во вкладке
// «Черновики» показывались подряд и выполненные, и отгружённые.
const filterMeasurementsByFolder = (
  list: MeasurementListItem[],
  folder?: MeasurementFolder,
  currentUserId?: number | null,
): MeasurementListItem[] => {
  if (!folder) return list
  const isToday = (d: string | null): boolean => {
    if (!d) return false
    const dt = new Date(d)
    const now = new Date()
    return dt.getFullYear() === now.getFullYear()
      && dt.getMonth() === now.getMonth()
      && dt.getDate() === now.getDate()
  }
  switch (folder) {
    case 'unscheduled': return list.filter((m) => !m.measurement_date && !m.is_done)
    case 'scheduled': return list.filter((m) => !!m.measurement_date && !m.is_done)
    case 'today': return list.filter((m) => isToday(m.measurement_date) && !m.is_done)
    case 'drafts': return list.filter((m) => m.is_draft && !m.is_done)
    case 'done': return list.filter((m) => m.is_done)
    case 'mine': return currentUserId != null ? list.filter((m) => m.service_manager === currentUserId) : list
    default: return list
  }
}

// Офлайн-сортировка папки «Сегодня замер» — зеркало серверной: по назначенному
// времени, с самого раннего. Онлайн порядок задаёт бэкенд, офлайн список приходит
// из IndexedDB в произвольном порядке.
const sortMeasurementsByFolder = (
  list: MeasurementListItem[],
  folder?: MeasurementFolder,
): MeasurementListItem[] => {
  if (folder !== 'today') return list
  return [...list].sort((a, b) => {
    const ta = a.measurement_date ? new Date(a.measurement_date).getTime() : Infinity
    const tb = b.measurement_date ? new Date(b.measurement_date).getTime() : Infinity
    return ta - tb || (a.id ?? 0) - (b.id ?? 0)
  })
}

// Локальный поиск по тем же полям, что и серверный search_fields — чтобы офлайн
// поиск внутри папки тоже работал, а не игнорировался
const filterMeasurementsBySearch = (list: MeasurementListItem[], search?: string): MeasurementListItem[] => {
  const q = (search || '').trim().toLowerCase()
  if (!q) return list
  return list.filter((m) => [
    String(m.id), String(m.order_id ?? ''), m.client_name, m.address,
    m.contact_name, m.contact_phone,
  ].some((v) => (v || '').toLowerCase().includes(q)))
}

// «Кроме выполненных и неактуальных» офлайн — зеркало серверного exclude_finished:
// прячем выполненные замеры и замеры по отменённым заказам
const filterMeasurementsFinished = (list: MeasurementListItem[]): MeasurementListItem[] =>
  list.filter((m) => !m.is_done && m.order_status !== 'cancelled')

// Текущий пользователь для офлайн-фильтра «Мои». Берём из хранилища zustand
// (ключ auth-storage) — отдельного ключа 'user' в localStorage приложение не пишет,
// из-за чего офлайн во вкладке «Мои» показывались замеры всех СМ.
const currentUserIdFromStorage = (): number | null => {
  try {
    const raw = localStorage.getItem('auth-storage')
    if (raw) {
      const id = JSON.parse(raw)?.state?.user?.id
      if (id != null) return id
    }
    const legacy = localStorage.getItem('user')
    return legacy ? (JSON.parse(legacy)?.id ?? null) : null
  } catch {
    return null
  }
}

export const measurementsAPI = {
  list: async (params?: { folder?: MeasurementFolder; search?: string; service_manager?: number; exclude_finished?: boolean; managers?: string[]; salons?: string[]; cities?: string[] }): Promise<MeasurementListItem[]> => {
    const queryParams: Record<string, any> = {}
    if (params?.folder) queryParams.folder = params.folder
    if (params?.search) queryParams.search = params.search
    if (params?.service_manager) queryParams.service_manager = params.service_manager
    if (params?.exclude_finished) queryParams.exclude_finished = 'true'
    if (params?.managers?.length) queryParams.manager__in = params.managers.join(',')
    if (params?.salons?.length) queryParams.salon__in = params.salons.join(',')
    if (params?.cities?.length) queryParams.city__in = params.cities.join(',')
    return withOfflineFallback({
      cacheKey: `measurements_list_${JSON.stringify(queryParams)}`,
      request: async () => {
        const response = await apiClient.get('/measurements/', { params: queryParams })
        return Array.isArray(response.data) ? response.data : (response.data.results || [])
      },
      saveOffline: (list) => measurementUtils.saveList(list),
      // Офлайн: в IndexedDB лежат все замеры — фильтруем по папке, поиску и «кроме
      // выполненных/неактуальных» на клиенте
      loadOffline: async () => {
        const all = await measurementUtils.getList()
        let result = filterMeasurementsByFolder(all, params?.folder, currentUserIdFromStorage())
        if (params?.exclude_finished) result = filterMeasurementsFinished(result)
        return sortMeasurementsByFolder(
          filterMeasurementsBySearch(result, params?.search), params?.folder,
        )
      },
    })
  },

  getFolderCounts: async (opts?: { mine?: boolean }): Promise<MeasurementFolderCount[]> => {
    const params: Record<string, any> = {}
    if (opts?.mine) params.mine = 'true'
    return withOfflineFallback({
      cacheKey: `measurements_folder_counts_${opts?.mine ? 'mine' : 'all'}`,
      request: async () => {
        const response = await apiClient.get('/measurements/folder_counts/', { params })
        return Array.isArray(response.data) ? response.data : []
      },
      ttl: LONG_TTL,
    })
  },

  getById: async (id: number): Promise<Measurement> => {
    return withOfflineFallback({
      cacheKey: `measurement_detail_${id}`,
      request: async () => {
        const response = await apiClient.get(`/measurements/${id}/`)
        return response.data
      },
      saveOffline: (m) => measurementUtils.saveDetail(m),
      loadOffline: () => measurementUtils.getDetail(id),
    })
  },

  createFromRequest: async (requestId: number, measurementDate?: string | null, measurementEnd?: string | null): Promise<Measurement> => {
    return requestWithQueue('POST', '/measurements/create_from_request/', {
      request_id: requestId,
      measurement_date: measurementDate,
      measurement_end: measurementEnd,
    })
  },

  schedule: async (id: number, measurementDate: string, measurementEnd?: string | null): Promise<Measurement> => {
    return requestWithQueue('POST', `/measurements/${id}/schedule/`, {
      measurement_date: measurementDate,
      measurement_end: measurementEnd,
    })
  },

  saveDraft: async (id: number): Promise<Measurement> => {
    return requestWithQueue('POST', `/measurements/${id}/save_draft/`)
  },

  markDone: async (id: number): Promise<Measurement> => {
    return requestWithQueue('POST', `/measurements/${id}/mark_done/`)
  },

  markProcessed: async (id: number): Promise<Measurement> => {
    return requestWithQueue('POST', `/measurements/${id}/mark_processed/`)
  },

  // Повторный замер: менеджер возвращает выполненный замер СМ на доработку —
  // замер снова становится невыполненным и попадает в «Назначить замер»
  requestRepeat: async (id: number, reason?: string): Promise<Measurement> => {
    return requestWithQueue('POST', `/measurements/${id}/request_repeat/`, { reason: reason || '' })
  },

  resubmitIrrelevantRequest: async (orderId: number): Promise<MeasurementRequest> => {
    const response = await apiClient.post(`/orders/${orderId}/resubmit_irrelevant_measurement_request/`)
    return response.data
  },

  // «Неактуален»: действия висят на заказе, а не на замере — клиент может
  // отказаться ещё до того, как СМ назначил дату и замер появился.
  // Пометка идёт через очередь синхронизации: СМ жмёт кнопку на объекте,
  // где сети может не быть.
  markIrrelevant: async (orderId: number, reason?: string): Promise<MeasurementRequest> => {
    return requestWithQueue(
      'POST', `/orders/${orderId}/mark_measurement_irrelevant/`, { reason: reason || '' },
    )
  },

  // Менеджер подтверждает: заявка уходит в «Неактуальные» и из работы пропадает
  confirmIrrelevant: async (orderId: number): Promise<MeasurementRequest> => {
    const response = await apiClient.post(`/orders/${orderId}/confirm_measurement_irrelevant/`)
    return response.data
  },

  // Менеджер оставляет замер актуальным: пометка снимается
  keepRelevant: async (orderId: number, comment?: string): Promise<MeasurementRequest> => {
    const response = await apiClient.post(`/orders/${orderId}/keep_measurement_relevant/`, {
      comment: comment || '',
    })
    return response.data
  },

  // Phase 5: SMS клиенту о недозвоне («Отправить» / «Повторно отправить»)
  notifyClientCallFailed: async (id: number): Promise<{ detail: string; phone: string }> => {
    const response = await apiClient.post(`/measurements/${id}/notify_client_call_failed/`)
    return response.data
  },

  setSiteConditions: async (
    id: number,
    data: {
      lift_available?: boolean | null
      stairs_available?: boolean | null
      carry_to_entrance?: boolean | null
      floor_number?: string
      floor_readiness?: string
      distance_payment?: string
      distance_km?: string | null
      paid_on_site?: boolean
    },
  ): Promise<Measurement> => {
    try {
      const response = await apiClient.post(`/measurements/${id}/set_site_conditions/`, data)
      await measurementUtils.saveDetail(response.data)
      await cacheUtils.set(`measurement_detail_${id}`, response.data)
      return response.data
    } catch (error: any) {
      if (!isNetworkError(error)) throw error
      // Офлайн: применяем условия к локальной копии, POST — в очередь синхронизации
      await requestQueue.add('POST', `/measurements/${id}/set_site_conditions/`, data)
      const detail =
        (await measurementUtils.getDetail(id)) ||
        (await cacheUtils.getStale(`measurement_detail_${id}`))
      if (detail) {
        const merged = { ...detail, ...data }
        await measurementUtils.saveDetail(merged)
        await cacheUtils.set(`measurement_detail_${id}`, merged)
        return merged
      }
      throw new Error('Запрос добавлен в очередь для синхронизации')
    }
  },

  uploadSignature: async (id: number, file: File): Promise<Measurement> => {
    const fd = new FormData()
    fd.append('signature', file)
    return requestWithQueue('POST', `/measurements/${id}/upload_signature/`, fd, {
      'Content-Type': 'multipart/form-data',
    })
  },

  deleteSignature: async (id: number, signatureId: number): Promise<Measurement> => {
    return requestWithQueue('POST', `/measurements/${id}/delete_signature/`, { signature_id: signatureId })
  },

  // PDF-бланк замера: качаем как blob и открываем/скачиваем (эндпоинт под авторизацией).
  downloadBlankPdf: async (id: number): Promise<Blob> => {
    const response = await apiClient.get(`/measurements/${id}/download_blank_pdf/`, {
      responseType: 'blob',
    })
    return response.data
  },

  openBlankPdf: async (id: number): Promise<void> => {
    const blob = await measurementsAPI.downloadBlankPdf(id)
    // Скачиваем файл через временную ссылку (работает везде, без попап-блокировок
    // и ограничений превью на window.open).
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `zamer_${id}.pdf`
    document.body.appendChild(a)
    a.click()
    a.remove()
    setTimeout(() => URL.revokeObjectURL(url), 60000)
  },

  // PDF «Рекомендации» — финальный бланк менеджера (после обработки замера).
  downloadRecommendationsPdf: async (id: number): Promise<Blob> => {
    const response = await apiClient.get(`/measurements/${id}/download_recommendations_pdf/`, {
      responseType: 'blob',
    })
    return response.data
  },

  openRecommendationsPdf: async (id: number): Promise<void> => {
    const blob = await measurementsAPI.downloadRecommendationsPdf(id)
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `rekomendacii_${id}.pdf`
    document.body.appendChild(a)
    a.click()
    a.remove()
    setTimeout(() => URL.revokeObjectURL(url), 60000)
  },

  // Публичная ссылка на PDF «Рекомендации» (для отправки клиенту).
  getRecommendationsLink: (m: { client_access_token: string }): string =>
    `${window.location.origin}/api/v1/public/measurements/${m.client_access_token}/recommendations/`,

  // Публичная ссылка на PDF для клиента (без авторизации).
  getPublicPdfUrl: (clientAccessToken: string): string =>
    `${window.location.origin}/api/v1/public/measurements/${clientAccessToken}/pdf/`,

  // Короткая ссылка для клиента (/z/{код}). Fallback — полная, если кода нет.
  getClientLink: (m: { short_code?: string | null; client_access_token: string }): string =>
    m.short_code
      ? `${window.location.origin}/z/${m.short_code}/`
      : `${window.location.origin}/api/v1/public/measurements/${m.client_access_token}/pdf/`,
}

export const measurementOpeningsAPI = {
  list: async (measurementId: number): Promise<MeasurementOpening[]> => {
    return withOfflineFallback({
      cacheKey: `measurement_openings_${measurementId}`,
      request: async () => {
        const response = await apiClient.get('/measurement-openings/', { params: { measurement: measurementId } })
        return Array.isArray(response.data) ? response.data : (response.data.results || [])
      },
      saveOffline: (openings) => measurementUtils.saveOpenings(measurementId, openings),
      loadOffline: () => measurementUtils.getOpenings(measurementId),
    })
  },

  update: async (id: number, data: Partial<MeasurementOpening>): Promise<MeasurementOpening> => {
    // Временный проём (создан офлайн), который уже ушёл на сервер: правим его по
    // настоящему id. Раньше правка писалась только в телефон — POST уже отправлен,
    // и изменение (например, открывание) молча терялось.
    if (id < 0) {
      const realId = resolveTempId(id)
      const pendingCreate = (await getLocalOpening(id))?._pendingRequestId
      const stillQueued = pendingCreate != null && (await db.pendingRequests.get(pendingCreate)) != null
      if (realId != null && !stillQueued) {
        return measurementOpeningsAPI.update(realId, data)
      }
    }
    // Временный проём (создан офлайн): правим payload отложенного POST — PATCH
    // по несуществующему серверному id слать нельзя
    if (id < 0) {
      const local = await getLocalOpening(id)
      const measurementId = local?.measurement || Number(data.measurement) || 0
      const merged: LocalOpening = recalcOpeningLocal(
        { ...emptyOpening(measurementId, {}), ...local, ...data, id },
        data,
      )
      if (local?._pendingRequestId) {
        const pending = await db.pendingRequests.get(local._pendingRequestId)
        if (pending) {
          await db.pendingRequests.update(local._pendingRequestId, {
            data: { ...pending.data, ...data },
          })
        }
      }
      await db.measurementOpenings.put(merged)
      await applyOpeningsToLocalDetail(measurementId, (ops) => ops.map((o) => (o.id === id ? merged : o)))
      return merged
    }

    try {
      const response = await apiClient.patch(`/measurement-openings/${id}/`, data)
      const updated: MeasurementOpening = response.data
      await db.measurementOpenings.put(updated)
      await applyOpeningsToLocalDetail(updated.measurement, (ops) => ops.map((o) => (o.id === id ? updated : o)))
      return updated
    } catch (error: any) {
      if (!isNetworkError(error)) throw error
      // Офлайн: применяем изменения локально, PATCH — в очередь синхронизации
      await requestQueue.add('PATCH', `/measurement-openings/${id}/`, data)
      const local = await getLocalOpening(id)
      const measurementId = local?.measurement || (await findMeasurementIdByOpening(id)) || 0
      const merged = recalcOpeningLocal(
        { ...emptyOpening(measurementId, {}), ...local, ...data, id },
        data,
      )
      await db.measurementOpenings.put(merged)
      if (measurementId) {
        await applyOpeningsToLocalDetail(measurementId, (ops) => ops.map((o) => (o.id === id ? merged : o)))
      }
      return merged
    }
  },

  create: async (data: Partial<MeasurementOpening>): Promise<MeasurementOpening> => {
    const measurementId = Number(data.measurement) || 0
    // Метка создания: если ответ потеряется и запрос уйдёт повторно из очереди,
    // сервер по ней узнает уже созданный проём и не сделает дубль
    data = { ...data, client_uid: (data as any).client_uid || newClientUid() } as Partial<MeasurementOpening>
    try {
      const response = await apiClient.post('/measurement-openings/', data)
      const created: MeasurementOpening = response.data
      await db.measurementOpenings.put(created)
      await applyOpeningsToLocalDetail(measurementId, (ops) => [...ops, created])
      return created
    } catch (error: any) {
      if (!isNetworkError(error)) throw error
      // Офлайн: создаём проём локально с временным id, POST — в очередь синхронизации.
      // Временный id передаём в очередь как tempId — при синхронизации она заменит его
      // на настоящий серверный id в запросах, ссылающихся на проём (вложения к нему).
      const local: LocalOpening = recalcOpeningLocal(
        { ...emptyOpening(measurementId, data) },
        data,
      )
      const pending = await requestQueue.add(
        'POST', '/measurement-openings/', data, undefined, local.id,
      )
      local._pendingRequestId = pending.id
      await db.measurementOpenings.put(local)
      await applyOpeningsToLocalDetail(measurementId, (ops) => [...ops, local])
      return local
    }
  },

  delete: async (id: number): Promise<void> => {
    const measurementId = await findMeasurementIdByOpening(id)

    // Временный проём, уже ушедший на сервер, — удаляем настоящий
    if (id < 0) {
      const realId = resolveTempId(id)
      const pendingCreate = (await getLocalOpening(id))?._pendingRequestId
      const stillQueued = pendingCreate != null && (await db.pendingRequests.get(pendingCreate)) != null
      if (realId != null && !stillQueued) {
        const measurementId = await findMeasurementIdByOpening(id)
        await db.measurementOpenings.delete(id)
        if (measurementId) {
          await applyOpeningsToLocalDetail(measurementId, (ops) => ops.filter((o) => o.id !== id))
        }
        return measurementOpeningsAPI.delete(realId)
      }
    }
    // Временный проём: убираем отложенный POST и локальную копию, серверу ничего не шлём
    if (id < 0) {
      const local = await getLocalOpening(id)
      if (local?._pendingRequestId) {
        await requestQueue.remove(local._pendingRequestId)
      }
    } else {
      try {
        await apiClient.delete(`/measurement-openings/${id}/`)
      } catch (error: any) {
        if (!isNetworkError(error)) throw error
        await requestQueue.add('DELETE', `/measurement-openings/${id}/`)
      }
    }

    await db.measurementOpenings.delete(id)
    if (measurementId) {
      await applyOpeningsToLocalDetail(measurementId, (ops) => ops.filter((o) => o.id !== id))
    }
  },

  linkToOrderItem: async (openingId: number, orderItemId: number | null): Promise<MeasurementOpening> => {
    return requestWithQueue('POST', `/measurement-openings/${openingId}/link/`, {
      order_item_id: orderItemId,
    })
  },

  batchLink: async (
    links: { measurement_opening_id: number; order_item_id: number | null }[],
  ): Promise<MeasurementOpening[]> => {
    return requestWithQueue('POST', '/measurement-openings/batch_link/', { links })
  },
}

export const measurementAttachmentsAPI = {
  upload: async (measurementId: number, file: File, openingId?: number | null): Promise<MeasurementAttachment> => {
    const fd = new FormData()
    fd.append('measurement', String(measurementId))
    if (openingId) fd.append('opening', String(openingId))
    fd.append('file', file)
    fd.append('name', file.name)
    try {
      const response = await apiClient.post('/measurement-attachments/', fd, {
        headers: { 'Content-Type': 'multipart/form-data' },
      })
      const created: MeasurementAttachment = response.data
      await applyAttachmentToLocalDetail(measurementId, created)
      return created
    } catch (error: any) {
      if (!isNetworkError(error)) throw error
      // Офлайн: POST — в очередь синхронизации. Если файл прикреплён к проёму,
      // созданному офлайн (отрицательный id), очередь заменит его на настоящий
      // серверный id после синхронизации проёма (см. RequestQueue.remapTempId).
      await requestQueue.add('POST', '/measurement-attachments/', fd, {
        'Content-Type': 'multipart/form-data',
      })
      // Локальный показ: сразу кладём вложение в локальную копию с временным id и
      // blob-ссылкой, чтобы СМ видел, что файл прикреплён (раньше не появлялось ничего).
      const localAttachment: MeasurementAttachment = {
        id: nextTempId(),
        measurement: measurementId,
        opening: openingId ?? null,
        file_url: URL.createObjectURL(file),
        name: file.name,
        created_at: new Date().toISOString(),
      }
      await applyAttachmentToLocalDetail(measurementId, localAttachment)
      return localAttachment
    }
  },

  delete: async (measurementId: number, id: number): Promise<void> => {
    // Вложение, созданное офлайн (временный отрицательный id), ещё не существует на
    // сервере — удаляем только из локальной копии (POST на его создание уйдёт из
    // очереди синхронизации; отдельная отмена не требуется для этого сценария).
    if (id < 0) {
      await removeAttachmentFromLocalDetail(measurementId, id)
      return
    }
    try {
      await apiClient.delete(`/measurement-attachments/${id}/`)
    } catch (error: any) {
      if (!isNetworkError(error)) throw error
      // Офлайн: DELETE — в очередь синхронизации, локально убираем сразу
      await requestQueue.add('DELETE', `/measurement-attachments/${id}/`)
    }
    await removeAttachmentFromLocalDetail(measurementId, id)
  },
}

// Утилиты для расчёта рекомендаций на клиенте (без обращения к серверу)
export const calculateDoorRecommendation = (
  openingH: number | null,
  openingW: number | null,
  doorType: string = '',
): { h: number | null; w: number | null } => {
  // Сдвижная / «другое» — авторасчёта нет, СМ заполняет вручную
  if (NO_AUTO_RECOMMENDATION_DOOR_TYPES.includes(doorType as DoorType)) {
    return { h: null, w: null }
  }
  return {
    h: openingH ? Math.max(0, openingH - 70) : null,
    w: openingW ? Math.max(0, openingW - 100) : null,
  }
}

export const calculateOpeningRecommendation = (
  doorH: number | null,
  doorW: number | null,
  doorType: string = '',
): { h: number | null; w: number | null } => {
  if (NO_AUTO_RECOMMENDATION_DOOR_TYPES.includes(doorType as DoorType)) {
    return { h: null, w: null }
  }
  // Двустворчатая: doorW — сумма ширин полотен, правило то же (+100)
  return {
    h: doorH ? doorH + 70 : null,
    w: doorW ? doorW + 100 : null,
  }
}

// Допуск фактического проёма от рекомендуемого, мм
export const OPENING_TOLERANCE_MM = 10
export const BRING_TO_RECOMMENDED_TEXT = 'Привести размеры проёма к рекомендованным'
export const REWORK_TEXT = 'Доработать проём до рекомендуемого размера'

// Текст столбца «Доработать размеры проёмов» в бланке замера.
// Нет фактических размеров, но задан рекомендуемый проём → «Привести к рекомендованным».
export const openingReworkText = (
  actualH: number | null,
  actualW: number | null,
  recOpeningH: number | null,
  recOpeningW: number | null,
): string => {
  if (!recOpeningH && !recOpeningW) return ''
  if (!actualH && !actualW) return BRING_TO_RECOMMENDED_TEXT
  const offH = Boolean(recOpeningH && actualH && Math.abs(recOpeningH - actualH) > OPENING_TOLERANCE_MM)
  const offW = Boolean(recOpeningW && actualW && Math.abs(recOpeningW - actualW) > OPENING_TOLERANCE_MM)
  return offH || offW ? REWORK_TEXT : ''
}

export const buildRecommendationText = (
  openingH: number | null,
  openingW: number | null,
  doorH: number | null,
  doorW: number | null,
  doorType: string = '',
  recOpeningH: number | null = null,
  recOpeningW: number | null = null,
): string => {
  // СМ не снял фактические размеры, но указал рекомендуемый проём — общее указание.
  // Проверяем ДО отсечки по типу двери: у сдвижной и «другое» это основной сценарий.
  if (openingH == null && openingW == null) {
    return recOpeningH || recOpeningW ? BRING_TO_RECOMMENDED_TEXT : ''
  }
  // Сдвижная / «другое»: рекомендации задаёт СМ вручную, авто-текст не строим
  if (NO_AUTO_RECOMMENDATION_DOOR_TYPES.includes(doorType as DoorType)) return ''
  // Краткий формат: «Увеличить проём по высоте до 2570, уменьшить проём по ширине до 900»
  const parts: string[] = []
  if (openingH != null && doorH != null) {
    const d = openingH - doorH
    if (d < 60) parts.push(`увеличить проём по высоте до ${doorH + 70}`)
    else if (d > 80) parts.push(`уменьшить проём по высоте до ${doorH + 70}`)
  }
  if (openingW != null && doorW != null) {
    const d = openingW - doorW
    // Допуск ±10 мм от рекомендуемого проёма (как по высоте)
    if (d < 90) parts.push(`увеличить проём по ширине до ${doorW + 100}`)
    else if (d > 110) parts.push(`уменьшить проём по ширине до ${doorW + 100}`)
  }
  if (parts.length === 0) return ''
  const text = parts.join(', ')
  return text.charAt(0).toUpperCase() + text.slice(1)
}

export const isInverso = (openingType: string): boolean =>
  openingType === 'B_INVERSO' || openingType === 'D_INVERSO' || openingType === 'B_D_INVERSO'

export const validateLiftRequired = (
  openings: {
    actual_height: number | null
    recommended_door_height?: number | null
  }[],
): boolean =>
  openings.some((o) => {
    const h = o.actual_height || o.recommended_door_height
    return h != null && Number(h) > 2300
  })
