export interface Salon {
  id: number
  name: string
  city: number
  city_name: string
  address: string
  phone: string
  is_active: boolean
}

export type OrderStatus =
  | 'draft' | 'active' | 'measurement_requested'
  | 'measurement_scheduled' | 'measurement_done' | 'measurement_processed'
  | 'paid' | 'in_production' | 'on_warehouse' | 'shipped' | 'completed'
  | 'installation_scheduled' | 'installation_partially_completed'
  | 'installation_awaiting_signature' | 'installation_completed'
  | 'cancelled'
  | 'measurement_not_planned' | 'measurement_not_done' | 'measurement_not_processed'

export const ORDER_STATUS_DISPLAY: Record<OrderStatus, string> = {
  draft: 'Черновик',
  active: 'Создан',
  measurement_requested: 'Заявка на замер',
  measurement_scheduled: 'Замер запланирован',
  measurement_done: 'Замер выполнен',
  measurement_processed: 'Замер обработан',
  paid: 'Оплачен',
  in_production: 'В производстве',
  on_warehouse: 'На складе',
  shipped: 'Отгружен',
  completed: 'Выполнен',
  installation_scheduled: 'Монтаж запланирован',
  installation_partially_completed: 'Монтаж завершён частично',
  installation_awaiting_signature: 'Монтаж ожидает подписи клиента',
  installation_completed: 'Монтаж завершён',
  cancelled: 'Не актуален',
  measurement_not_planned: 'Замер не запланирован',
  measurement_not_done: 'Замер не выполнен',
  measurement_not_processed: 'Замер не обработан',
}

// Порядок статусов в фильтрах — по ходу жизни заказа
export const ORDER_STATUS_ORDER: OrderStatus[] = [
  'draft', 'active',
  'measurement_requested', 'measurement_scheduled', 'measurement_done', 'measurement_processed',
  'measurement_not_planned', 'measurement_not_done', 'measurement_not_processed',
  'paid', 'in_production', 'on_warehouse', 'shipped', 'completed',
  'installation_scheduled', 'installation_partially_completed', 'installation_awaiting_signature', 'installation_completed', 'cancelled',
]

export const ORDER_STATUS_COLOR: Record<OrderStatus, string> = {
  draft: 'bg-gray-100 text-gray-700',
  active: 'bg-green-100 text-green-700',
  measurement_requested: 'bg-blue-100 text-blue-700',
  measurement_scheduled: 'bg-cyan-100 text-cyan-700',
  measurement_done: 'bg-teal-100 text-teal-700',
  measurement_processed: 'bg-emerald-100 text-emerald-700',
  paid: 'bg-emerald-100 text-emerald-700',
  in_production: 'bg-orange-100 text-orange-700',
  on_warehouse: 'bg-cyan-100 text-cyan-700',
  shipped: 'bg-indigo-100 text-indigo-700',
  completed: 'bg-green-200 text-green-800',
  installation_scheduled: 'bg-blue-100 text-blue-800',
  installation_partially_completed: 'bg-cyan-100 text-cyan-800',
  installation_awaiting_signature: 'bg-purple-100 text-purple-800',
  installation_completed: 'bg-green-200 text-green-800',
  cancelled: 'bg-red-100 text-red-700',
  measurement_not_planned: 'bg-red-100 text-red-700',
  measurement_not_done: 'bg-red-100 text-red-700',
  measurement_not_processed: 'bg-red-100 text-red-700',
}

// Статусы-просрочки (красная разметка в списках)
export const OVERDUE_STATUSES: OrderStatus[] = [
  'measurement_not_planned', 'measurement_not_done', 'measurement_not_processed',
]

// Подсказка менеджеру по текущему статусу (Лист 1 ТЗ)
export const ORDER_STATUS_HINT: Partial<Record<OrderStatus, string>> = {
  paid: 'Установите дату запуска в производство',
  in_production: 'Установите дату готовности',
  on_warehouse: 'Поставьте в реестр на отгрузку',
  shipped: 'Поставьте в график монтажа',
}

export type DoorType = 'entrance' | 'interior' | 'sliding' | 'double' | 'opening_frame' | 'entrance_slopes' | 'pocket' | 'partition' | 'entrance_overlay' | 'other' | ''
export type OpeningType = 'A' | 'B' | 'B_INVERSO' | 'C' | 'D' | 'D_INVERSO' | 'A_C' | 'B_D' | 'B_D_INVERSO' | 'right' | 'left' | ''
export type AddonKind = 'box' | 'platband' | 'extension' | 'hinges' | 'handle' | 'mechanism' | 'glass' | 'extra' | 'service'

export const DOOR_TYPE_DISPLAY: Record<string, string> = {
  entrance: 'Входная',
  interior: 'Межкомнатная',
  sliding: 'Сдвижная',
  double: 'Двустворчатая',
  opening_frame: 'Обрамление проёма',
  entrance_slopes: 'Откосы на входную дверь',
  pocket: 'Пенал',
  partition: 'Перегородка',
  entrance_overlay: 'Накладка на входную дверь',
  other: 'Другое',
}

// Типы дверей без авторасчёта рекомендаций — СМ заполняет их вручную,
// и поля не обязательны
export const NO_AUTO_RECOMMENDATION_DOOR_TYPES: DoorType[] = ['sliding', 'opening_frame', 'entrance_slopes', 'pocket', 'partition', 'entrance_overlay', 'other']
// Двустворчатая: ширина задаётся суммой ширин двух полотен («800 + 800»)
export const DOUBLE_DOOR_TYPE: DoorType = 'double'

// Сумма ширин полотен из строки-суммы: «800 + 800» → 1600
export const sumDoorWidthParts = (text?: string | null): number | null => {
  const nums = String(text ?? '').match(/\d+/g)
  if (!nums) return null
  const total = nums.reduce((acc, n) => acc + Number(n), 0)
  return total > 0 ? total : null
}

// Делит суммарную ширину на два полотна: 1600 → «800 + 800»
export const splitDoubleDoorWidth = (total?: number | null): string => {
  if (!total || total <= 0) return ''
  const half = Math.floor(total / 2)
  return `${total - half} + ${half}`
}

export const OPENING_TYPE_DISPLAY: Record<string, string> = {
  A: 'A — правое наружнее, лицо снаружи',
  B: 'B — правое внутреннее, лицо внутри',
  B_INVERSO: 'B Inverso — правое внутреннее, лицо снаружи',
  C: 'C — левое наружнее, лицо снаружи',
  D: 'D — левое внутреннее, лицо внутри',
  D_INVERSO: 'D Inverso — левое внутреннее, лицо снаружи',
  A_C: 'A+C',
  B_D: 'B+D',
  B_D_INVERSO: 'B+D Inverso',
  right: 'Вправо',
  left: 'Влево',
}

export const OPENING_TYPE_SHORT: Record<string, string> = {
  A: 'A',
  B: 'B',
  B_INVERSO: 'B Inverso',
  C: 'C',
  D: 'D',
  D_INVERSO: 'D Inverso',
  A_C: 'A+C',
  B_D: 'B+D',
  B_D_INVERSO: 'B+D Inverso',
  right: 'Вправо',
  left: 'Влево',
}

// Открывания одностворчатых, двустворчатых и сдвижных дверей — наборы не пересекаются
export const SINGLE_OPENING_TYPES: OpeningType[] = ['A', 'B', 'B_INVERSO', 'C', 'D', 'D_INVERSO']
export const DOUBLE_OPENING_TYPES: OpeningType[] = ['A_C', 'B_D', 'B_D_INVERSO']
export const SLIDING_OPENING_TYPES: OpeningType[] = ['right', 'left']

// Какие открывания доступны двери этого типа
export const openingTypesForDoor = (doorType?: string | null): OpeningType[] => {
  if (doorType === DOUBLE_DOOR_TYPE) return DOUBLE_OPENING_TYPES
  if (doorType === 'sliding') return SLIDING_OPENING_TYPES
  return SINGLE_OPENING_TYPES
}

// Рабочая створка двустворчатой двери
export const WORKING_LEAVES = ['A', 'B', 'C', 'D'] as const
export type WorkingLeaf = typeof WORKING_LEAVES[number] | ''

export type ActivityKind =
  | 'created' | 'updated' | 'items_changed' | 'status_changed'
  | 'file_attached' | 'comment_added'
  | 'measurement_requested' | 'measurement_scheduled' | 'measurement_done' | 'measurement_processed'
  | 'sms_sent' | 'designer_paid'
  | ''

export const ACTIVITY_KIND_DISPLAY: Record<string, string> = {
  created: 'Заказ создан',
  updated: 'Заказ обновлён',
  items_changed: 'Изменены позиции',
  status_changed: 'Изменён статус',
  file_attached: 'Загружен файл',
  comment_added: 'Добавлен комментарий',
  measurement_requested: 'Заявка на замер',
  measurement_scheduled: 'Замер запланирован',
  measurement_done: 'Замер выполнен',
  measurement_processed: 'Замер обработан',
  sms_sent: 'Отправлено SMS клиенту',
  designer_paid: 'Выплата дизайнеру',
}

export interface OrderActivityLog {
  id: number
  order: number
  kind: ActivityKind
  kind_display: string
  actor: number | null
  actor_name: string
  description: string
  old_status: string
  new_status: string
  meta: Record<string, any>
  created_at: string
}

export const ADDON_KIND_DISPLAY: Record<AddonKind, string> = {
  box: 'Короб',
  platband: 'Наличник',
  extension: 'Добор',
  hinges: 'Петли',
  handle: 'Ручки',
  mechanism: 'Механизм',
  glass: 'Стекло',
  extra: 'Доп. к заказу',
  service: 'Услуга',
}

export interface OrderAddon {
  id: number
  order: number
  kind: AddonKind
  kind_display: string
  name: string
  quantity: number | string
  size: string
  opening_type: OpeningType | ''
  opening_type_display: string
  price: number | string | null
  amount: number | string | null
  comment: string
  position: number
}

export interface CreateOrderAddonData {
  kind: AddonKind
  name: string
  quantity?: number | string
  size?: string
  opening_type?: OpeningType | ''
  price?: number | string | null
  amount?: number | string | null
  comment?: string
  position?: number
}

export type OrderAttachmentType = 'photo' | 'video' | 'document'

export interface OrderAttachment {
  id: number
  order: number | null
  order_item: number | null
  file_url: string | null
  file_size: string
  attachment_type: OrderAttachmentType
  name: string
  created_at: string
}

export interface MeasurementData {
  opening_id: number
  opening_number: number
  room_name: string
  door_type: string
  actual_height: number | null
  actual_width: number | null
  actual_depth: number | null
  recommended_door_height: number | null
  recommended_door_width: number | null
  recommended_door_width_parts: string
  recommended_opening_height: number | null
  recommended_opening_width: number | null
  opening_type: string
  notes: string
  recommendation_text: string
}

export interface OrderItem {
  id: number
  order: number
  opening_number: number
  room_name: string
  model_name: string
  quantity: number
  price: number | null
  amount: number | null
  door_type: DoorType
  door_type_display: string
  opening_type: OpeningType
  opening_type_display: string
  door_height: number | null
  door_width: number | null
  // Двустворчатая: ширины полотен строкой-суммой («800 + 800»), door_width — их сумма
  door_width_parts: string
  recommended_opening_height: number | null
  recommended_opening_width: number | null
  notes: string
  position: number
  attachments?: OrderAttachment[]
  measurement_data: MeasurementData | null
}

export interface OrderManager {
  id: number
  username: string
  full_name: string
  phone_number: string | null
}

// ===== Дизайнер и поля продаж =====

export interface Designer {
  id: number
  full_name: string
  phone: string
  studio: string
  bonus_percent: number | null
  // Город карточки: у каждого города свой список дизайнеров
  city: number | null
  city_name: string
  // Только в справочнике: сколько заказов через дизайнера
  orders_count?: number
}

export type CreateDesignerData = Omit<Designer, 'id' | 'city' | 'city_name'> & { city?: number | null }

export type OrderProbability = 'high' | 'medium' | 'low'

export const ORDER_PROBABILITY_DISPLAY: Record<OrderProbability, string> = {
  high: 'Высокая',
  medium: 'Средняя',
  low: 'Низкая',
}

// Поля заказа: дизайнер, когда клиент планирует оплатить, вероятность оформления
export interface OrderSalesFields {
  // null — не ответили (у старых заказов); при создании ответ обязателен
  has_designer: boolean | null
  designer: number | null
  // Первое число месяца, YYYY-MM-01
  payment_month: string | null
  order_probability: OrderProbability | ''
}

export interface OrderMeasurementBrief {
  id: number
  previous_id: number | null
  measurement_date: string | null
  measurement_end?: string | null
  is_done: boolean
  done_at: string | null
  is_processed: boolean
  repeat_reason: string
  service_manager_name: string | null
}

export const REFUSAL_REASONS = {
  bought_elsewhere: 'Купил в другом месте',
  postponed: 'Отложил покупку на неопределённый срок',
  other: 'Другое',
} as const

export const PURCHASE_REASONS = {
  price: 'Дорого', lead_time: 'Долго', in_stock: 'Нужно в наличии', color: 'Не выбрал цвет',
  model: 'Не выбрал модель', service: 'Не понравилось обслуживание', other: 'Другое',
} as const

export interface OrderRefusal {
  reason?: keyof typeof REFUSAL_REASONS
  store?: string
  purchase_reason?: keyof typeof PURCHASE_REASONS
  detail?: string
}

export interface Order {
  refusal?: OrderRefusal
  id: number
  created_at: string
  updated_at: string
  manager: OrderManager
  salon: Salon | number
  salon_name?: string
  kp_number: string
  kp_date: string | null
  client_name: string
  contact_phone: string
  address: string
  lift_available: boolean | null
  stairs_available: boolean | null
  has_designer: boolean | null
  designer: Designer | null
  payment_month: string | null
  order_probability: OrderProbability | ''
  order_probability_display: string
  designer_paid_amount?: string | null
  designer_paid_at?: string | null
  designer_paid_by_name?: string | null
  // Все замеры заказа по порядку (повторный замер — отдельный замер рядом)
  measurements?: OrderMeasurementBrief[]
  // Замер для связки позиций с проёмами: выбранный менеджером или последний
  link_measurement_id?: number | null
  floor_readiness: string
  comment: string
  status: OrderStatus
  status_display: string
  status_before_installation?: OrderStatus | ''
  is_overdue?: boolean
  production_start_date: string | null
  production_deadline: string | null
  commercial_offer_url: string | null
  items?: OrderItem[]
  addons?: OrderAddon[]
  attachments?: OrderAttachment[]
  last_activity_at: string | null
  last_activity_kind: ActivityKind
  last_activity_kind_display: string
  lift_impossible_warning: string | null
  // «Монтаж не нужен» — когда менеджер это отметил (null — не отмечено)
  installation_not_needed_at?: string | null
}

export interface OrderListItem {
  id: number
  created_at: string
  updated_at: string
  manager: OrderManager
  salon: number
  salon_name: string
  kp_number: string
  kp_date: string | null
  client_name: string
  contact_phone: string
  address: string
  status: OrderStatus
  status_display: string
  is_overdue?: boolean
  /** Назначенное время выезда на замер (null — замер ещё не назначен) */
  measurement_date?: string | null
  measurement_end?: string | null
  service_manager_name?: string | null
  last_activity_at: string | null
  last_activity_kind: ActivityKind
  last_activity_kind_display: string
  // Для папки «Выплаты дизайнерам» (в старом офлайн-кеше полей может не быть)
  has_designer?: boolean | null
  designer?: Designer | null
  designer_paid_amount?: string | null
  designer_paid_at?: string | null
}

export interface CreateOrderItemData {
  id?: number
  opening_number: number
  room_name?: string
  model_name?: string
  quantity?: number
  price?: number | null
  amount?: number | null
  door_type?: DoorType
  opening_type?: OpeningType
  door_height?: number | null
  door_width?: number | null
  door_width_parts?: string
  recommended_opening_height?: number | null
  recommended_opening_width?: number | null
  notes?: string
  position?: number
}

export interface CreateOrderData extends Partial<OrderSalesFields> {
  refusal?: OrderRefusal
  manual_order_amount?: string | null
  next_action_text?: string
  next_action_due_at?: string
  salon: number
  kp_number?: string
  kp_date?: string | null
  client_name: string
  contact_phone?: string
  address?: string
  lift_available?: boolean | null
  stairs_available?: boolean | null
  floor_readiness?: string
  comment?: string
  status?: OrderStatus
  production_start_date?: string | null
  production_deadline?: string | null
  items?: CreateOrderItemData[]
  addons?: CreateOrderAddonData[]
}

export interface OrderFilters {
  status?: OrderStatus[]
  salon?: number | ''
  manager_id?: number | ''
  // Фильтры руководителя и админа: несколько менеджеров, салонов, городов (id строками)
  managers?: string[]
  salons?: string[]
  cities?: string[]
  search?: string
  my_orders?: boolean
  exclude_cancelled?: boolean
  // «Кроме выполненных и неактуальных» — скрыть завершённые заказы (completed + cancelled)
  exclude_finished?: boolean
  folder?: string
}

export interface OrderFolderCount {
  folder: string
  label: string
  count: number
  overdue: boolean
}

export interface MeasurementFolderCount {
  folder: string
  label: string
  count: number
}

// ===== Phase 2 =====

export type MeasurementPayer = 'client' | 'salon'

export const MEASUREMENT_PAYER_DISPLAY: Record<MeasurementPayer, string> = {
  client: 'Клиент',
  salon: 'Салон',
}

export interface MeasurementRequest {
  id: number
  order: number
  contact_name: string
  contact_position: string
  contact_phone: string
  desired_date: string | null
  payer: MeasurementPayer
  payer_display: string
  opening_plan_url: string | null
  // Все файлы заявки (планов открывания может быть несколько).
  // id === null — это исторический файл в поле opening_plan самой заявки.
  files: MeasurementRequestFile[]
  comment: string
  created_at: string
  created_by: number | null
  created_by_name: string | null
  /** Заявка признана неактуальной — менеджер подтвердил отказ клиента */
  is_irrelevant: boolean
  /** СМ пометил заявку неактуальной; до решения менеджера она остаётся в работе */
  irrelevant_requested_at: string | null
  irrelevant_reason: string
  irrelevant_requested_by_name: string
  irrelevant_confirmed_at: string | null
}

export interface MeasurementRequestFile {
  id: number | null
  url: string
  name: string
}

export interface CreateMeasurementRequestData {
  contact_name: string
  contact_position?: string
  contact_phone: string
  desired_date?: string | null
  payer: MeasurementPayer
  comment?: string
  // Адрес заказа: подтягивается из КП, менеджер может поправить; сохраняется в заказ
  address?: string
}

export interface OrderActionReminder {
  id: number
  order: number
  due_at: string
  action_text: string
  done: boolean
  done_at: string | null
  created_at: string
  created_by: number | null
  created_by_name: string | null
  notified: boolean
  is_overdue: boolean
}

export interface CreateActionReminderData {
  order: number
  due_at: string
  action_text: string
}

export interface WorkshopOrder {
  refusal?: OrderRefusal
  order_amount: string | null
  id: number
  created_at: string
  client_name: string
  address: string
  status: OrderStatus
  status_display: string
  last_activity_at: string | null
  last_activity_kind: string
  last_activity_kind_display: string
  contact_phone: string
  kp_number: string
  manager: OrderManager
  salon_name: string
  comment: string
  next_action_at: string | null
  next_action_text: string
  last_comment: string
  has_designer: boolean | null
  designer: Designer | null
  payment_month: string | null
  order_probability: OrderProbability | ''
  order_probability_display: string
}

// ===== Парсинг КП =====

export interface ParsedKpItem {
  opening_number: number
  room_name: string
  model_name: string
  quantity: number
  price: string | number | null
  amount: string | number | null
  door_type: string
  opening_type: string
  door_height: number | null
  door_width: number | null
  door_width_parts?: string
  recommended_opening_height: number | null
  recommended_opening_width: number | null
  notes?: string
}

export interface ParsedKpAddon {
  kind: AddonKind
  name: string
  quantity: string | number
  size: string
  opening_type: string
  price: string | number | null
  amount: string | number | null
  comment: string
}

export interface ParsedKpData {
  kp_number: string
  kp_date: string | null
  client_name: string
  contact_phone: string
  address: string
  manager_name: string
  items: ParsedKpItem[]
  addons: ParsedKpAddon[]
}
