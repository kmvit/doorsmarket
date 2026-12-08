import { canManageService } from '../../types/auth'
import { useEffect, useState, useRef } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'
import { useComplaintsStore, stripFolderScope } from '../../store/complaintsStore'
import { selectCanCreateComplaint, useAuthStore } from '../../store/authStore'
import { ComplaintFilters, ComplaintStatus } from '../../types/complaints'
import { referencesAPI } from '../../api/references'
import { ComplaintReason } from '../../types/complaints'
import { City } from '../../types/auth'
import apiClient from '../../api/client'
import Button from '../../components/common/Button'
import HScrollSync from '../../components/common/HScrollSync'
import PhoneLink from '../../components/common/PhoneLink'
import MultiSelect, { toArray } from '../../components/common/MultiSelect'
import { formatInstallationWindow } from '../../utils/installationWindow'

const COMPLAINT_STATUS_OPTIONS: { value: ComplaintStatus; label: string }[] = [
  { value: 'new', label: 'Новая' },
  { value: 'in_progress', label: 'В работе' },
  { value: 'in_production', label: 'В производстве' },
  { value: 'on_warehouse', label: 'На складе' },
  { value: 'shipping_planned', label: 'Отгрузка запланирована' },
  { value: 'shipping_overdue', label: 'Отгрузка просрочена' },
  { value: 'waiting_installer_date', label: 'Ожидает дату от монтажника' },
  { value: 'needs_planning', label: 'Нужно запланировать' },
  { value: 'installation_planned', label: 'Монтаж запланирован' },
  { value: 'installer_not_planned', label: 'Монтажник не запланировал' },
  { value: 'installer_overdue', label: 'Просрочена монтажником' },
  { value: 'both_planned', label: 'Отгрузка и монтаж запланированы' },
  { value: 'sent', label: 'Отправлена' },
  { value: 'factory_dispute', label: 'Спор с фабрикой' },
  { value: 'factory_response_overdue', label: 'Ответ фабрики просрочен' },
  { value: 'factory_approved', label: 'Ответ получен' },
  { value: 'factory_rejected', label: 'Отказ' },
  { value: 'production_review', label: 'На рассмотрении у производства' },
  { value: 'sm_response_overdue', label: 'СМ просрочил ответ' },
  { value: 'moscow_service', label: 'Сервисная заявка Москва' },
  { value: 'moscow_service_overdue', label: 'Просрочка сервиса Москва' },
  { value: 'under_sm_review', label: 'На проверке у СМ' },
  { value: 'completed', label: 'Выполнена' },
  { value: 'resolved', label: 'Решена' },
  { value: 'closed', label: 'Закрыта' },
  { value: 'rejected', label: 'Отклонена' },
]

const ComplaintList = () => {
  const navigate = useNavigate()
  const [searchParams] = useSearchParams()
  const { user } = useAuthStore()
  const canCreateComplaint = useAuthStore(selectCanCreateComplaint)
  const {
    complaints, isLoading, error, fetchComplaints,
    filters, setFilters, replaceFilters, clearFilters,
  } = useComplaintsStore()
  const [reasons, setReasons] = useState<ComplaintReason[]>([])
  const [cities, setCities] = useState<City[]>([])
  const [localFilters, setLocalFilters] = useState<ComplaintFilters>(filters)
  const [showFilters, setShowFilters] = useState(false)

  useEffect(() => {
    // Проверяем наличие токена перед загрузкой данных
    const token = localStorage.getItem('access_token')
    if (!token) {
      return
    }

    // Обработка параметров URL
    const myTasks = searchParams.get('my_tasks')
    const needsPlanning = searchParams.get('needs_planning')
    const filter = searchParams.get('filter')
    
    const urlFilters: ComplaintFilters = {
      exclude_closed: true,
      ordering: '-created_at',
    } as any // Используем any, так как my_tasks не в типе ComplaintFilters
    
    if (myTasks) {
      // Передаем my_tasks в API, который обработает его самостоятельно
      ;(urlFilters as any).my_tasks = myTasks
      
      // API обрабатывает my_tasks самостоятельно, но для некоторых ролей нужны дополнительные фильтры
      if (myTasks === 'in_work') {
        urlFilters.exclude_closed = true
        // ВАЖНО: для менеджера НЕ добавляем my_orders — иначе список сужается до
        // (manager|recipient), а дашборд считает (manager|initiator|recipient),
        // и число в папке не совпадает со списком. API уже корректно фильтрует my_tasks=in_work.
      } else if (myTasks === 'in_progress') {
        if (user?.role === 'manager') {
          urlFilters.my_orders = true
        }
      } else if (myTasks === 'on_warehouse') {
        if (user?.role === 'manager') {
          urlFilters.my_orders = true
        }
      }
      // Для остальных my_tasks (new, review, overdue и т.д.) API обрабатывает самостоятельно
      // Не устанавливаем status, так как API знает правильные фильтры для каждой роли
    }
    
    if (needsPlanning === '1') {
      urlFilters.needs_planning = true
    }
    
    if (filter) {
      // Обработка фильтров для монтажника (как в Django installer_planning)
      if (filter === 'needs_planning') {
        urlFilters.needs_planning = true
      } else if (filter === 'planned') {
        urlFilters.status = 'installation_planned'
      } else if (filter === 'completed') {
        urlFilters.status = 'under_sm_review' // В Django это ['under_sm_review', 'completed']
        urlFilters.exclude_closed = false
      } else if (filter === 'closed') {
        urlFilters.status = 'closed'
        urlFilters.exclude_closed = false
      }
    }
    
    // Применяем фильтры из URL. Папка задаёт выборку целиком — сохранённые
    // фильтры пользователя заменяем, а не дополняем ими (replaceFilters).
    if (myTasks || needsPlanning || filter) {
      replaceFilters(urlFilters)
      setLocalFilters(urlFilters)
      fetchComplaints(urlFilters)
    } else {
      fetchComplaints()
    }
    
    loadReferences()
  }, [searchParams])

  const loadReferences = async () => {
    try {
      const promises: Promise<any>[] = [
        referencesAPI.getComplaintReasons(),
      ]
      
      // Загружаем города только для админа и ОР
      if (user?.role === 'admin' || user?.role === 'multi_city_leader' || user?.role === 'complaint_department') {
        promises.push(apiClient.get('/cities/').then(r => r.data))
      }
      
      const results = await Promise.all(promises)
      setReasons(results[0])
      if (user?.role === 'admin' || user?.role === 'multi_city_leader' || user?.role === 'complaint_department') {
        setCities(results[1] || [])
      }
    } catch (error) {
      console.error('Error loading references:', error)
    }
  }

  const handleFilterChange = (key: keyof ComplaintFilters, value: any) => {
    setLocalFilters((prev) => ({ ...prev, [key]: value }))
  }

  // «Папочные» параметры приходят из URL при заходе с дашборда (например,
  // ?my_tasks=review — «Ожидают ответа»). Они сужают выборку и НЕ управляются
  // панелью фильтров. При ручном применении/сбросе их нужно снять (stripFolderScope
  // из стора), иначе они залипают в localFilters и сторе (setFilters мержит) и
  // любой выбранный фильтр не работает — список остаётся в рамках папки.

  // Поиск применяется сразу при наборе (как в заказах) — с задержкой 300 мс,
  // чтобы не дёргать сервер на каждую букву. Остальные фильтры — по кнопке
  // «Применить фильтры»: их меняют реже и обычно несколько сразу.
  const searchDebutRef = useRef(true)
  useEffect(() => {
    if (searchDebutRef.current) {
      searchDebutRef.current = false
      return
    }
    const timer = setTimeout(() => {
      // Берём применённые фильтры из стора: живой поиск только сужает текущую
      // выборку и не должен сбрасывать выбранные в панели значения
      const current = useComplaintsStore.getState().filters
      const applied = { ...current, search: localFilters.search || undefined }
      setFilters(applied)
      fetchComplaints(applied)
    }, 300)
    return () => clearTimeout(timer)
  }, [localFilters.search])

  const handleApplyFilters = () => {
    const applied = stripFolderScope(localFilters)
    setLocalFilters(applied)
    setFilters(applied)
    fetchComplaints(applied)
  }

  const handleResetFilters = () => {
    clearFilters()
    setLocalFilters({
      exclude_closed: true,
      ordering: '-created_at',
    })
    fetchComplaints()
  }

  const getStatusBadge = (complaint: any) => {
    const status = complaint.status
    const statusDisplay = complaint.status_display

    // Просрочка сервиса Москва — горит красным
    if (status === 'moscow_service_overdue') {
      return (
        <span className="px-3 py-1 inline-flex text-xs leading-5 font-semibold rounded-full bg-red-600 text-white border-2 border-red-800 animate-pulse">
          🔴 {statusDisplay}
        </span>
      )
    }

    // Сервисная заявка Москва — синий со сроком решения
    if (status === 'moscow_service') {
      return (
        <span className="px-3 py-1 inline-flex text-xs leading-5 font-semibold rounded-full bg-blue-100 text-blue-800">
          🔧 {statusDisplay}
          {complaint.moscow_service_deadline && ` до ${new Date(complaint.moscow_service_deadline).toLocaleDateString('ru-RU')}`}
        </span>
      )
    }

    // Просроченные статусы - красный
    if (['installer_not_planned', 'factory_response_overdue', 'factory_rejected', 'factory_dispute',
         'sm_response_overdue', 'shipping_overdue'].includes(status)) {
      return (
        <span className="px-3 py-1 inline-flex text-xs leading-5 font-semibold rounded-full bg-red-100 text-red-800 border border-red-200">
          {statusDisplay}
        </span>
      )
    }

    // Оба запланированы
    if (status === 'both_planned') {
      return (
        <div className="text-xs">
          <div className="font-semibold text-gray-800">
            Отгрузка {complaint.planned_shipping_date ? new Date(complaint.planned_shipping_date).toLocaleDateString('ru-RU') : '—'}, 
            монтаж {complaint.planned_installation_date ? (complaint.installation_window_text || formatInstallationWindow(complaint.planned_installation_date, complaint.planned_installation_end)) : '—'}
            {complaint.installer_assigned && `, монтажник ${complaint.installer_assigned.first_name || complaint.installer_assigned.username}`}
          </div>
        </div>
      )
    }

    // Только монтаж запланирован
    if (status === 'installation_planned') {
      return (
        <span className="px-3 py-1 inline-flex text-xs leading-5 font-semibold rounded-full bg-yellow-100 text-yellow-800">
          Монтаж запланирован на {complaint.planned_installation_date ? (complaint.installation_window_text || formatInstallationWindow(complaint.planned_installation_date, complaint.planned_installation_end)) : '—'}
          {complaint.installer_assigned && `, монтажник ${complaint.installer_assigned.first_name || complaint.installer_assigned.username}`}
        </span>
      )
    }

    // Только отгрузка запланирована
    if (status === 'shipping_planned') {
      return (
        <span className="px-3 py-1 inline-flex text-xs leading-5 font-semibold rounded-full bg-purple-100 text-purple-800">
          Отгрузка запланирована на {complaint.planned_shipping_date ? new Date(complaint.planned_shipping_date).toLocaleDateString('ru-RU') : '—'}
        </span>
      )
    }

    // В производстве
    if (status === 'in_production') {
      return (
        <div className="text-xs">
          <div className="font-semibold text-purple-800">Заказ в производстве</div>
          {complaint.production_deadline && (
            <div className="text-gray-600 mt-1">
              Срок готовности: {new Date(complaint.production_deadline).toLocaleDateString('ru-RU')}
            </div>
          )}
        </div>
      )
    }

    // Просроченные статусы (красные)
    if (status === 'installer_overdue') {
      return (
        <span className="px-3 py-1 inline-flex text-xs leading-5 font-semibold rounded-full bg-red-600 text-white border-2 border-red-800 animate-pulse">
          ⚠️ ПРОСРОЧЕНА! {statusDisplay}
        </span>
      )
    }

    // Остальные статусы
    const statusColors: Record<string, string> = {
      new: 'bg-green-100 text-green-800',
      in_progress: 'bg-yellow-100 text-yellow-800',
      completed: 'bg-green-100 text-green-800',
      factory_approved: 'bg-green-100 text-green-800',
      resolved: 'bg-purple-100 text-purple-800',
      closed: 'bg-gray-100 text-gray-800',
      factory_response_overdue: 'bg-red-100 text-red-800',
      production_review: 'bg-amber-100 text-amber-800',
      sm_response_overdue: 'bg-red-100 text-red-800',
      shipping_overdue: 'bg-red-100 text-red-800',
    }

    const colorClass = statusColors[status] || 'bg-blue-100 text-blue-800'

    return (
      <span className={`px-3 py-1 inline-flex text-xs leading-5 font-semibold rounded-full ${colorClass}`}>
        {status === 'factory_approved' ? `✓ ${statusDisplay}` : statusDisplay}
      </span>
    )
  }

  const truncateText = (text: string, maxWords: number) => {
    const words = text.split(' ')
    if (words.length <= maxWords) return text
    return words.slice(0, maxWords).join(' ') + '...'
  }


  const tableHeader = (
    <>
      <th className="sticky top-0 z-10 bg-gray-50 px-4 py-3 text-left text-xs font-medium text-gray-500 uppercase tracking-wider">№</th>
      <th className="sticky top-0 z-10 bg-gray-50 px-4 py-3 text-left text-xs font-medium text-gray-500 uppercase tracking-wider">Дата создания</th>
      <th className="sticky top-0 z-10 bg-gray-50 px-4 py-3 text-left text-xs font-medium text-gray-500 uppercase tracking-wider">Номер заказа</th>
      <th className="sticky top-0 z-10 bg-gray-50 px-4 py-3 text-left text-xs font-medium text-gray-500 uppercase tracking-wider">Клиент</th>
      <th className="sticky top-0 z-10 bg-gray-50 px-4 py-3 text-left text-xs font-medium text-gray-500 uppercase tracking-wider">Адрес</th>
      <th className="sticky top-0 z-10 bg-gray-50 px-4 py-3 text-left text-xs font-medium text-gray-500 uppercase tracking-wider">Статус</th>
      <th className="sticky top-0 z-10 bg-gray-50 px-4 py-3 text-left text-xs font-medium text-gray-500 uppercase tracking-wider">Контактное лицо</th>
      <th className="sticky top-0 z-10 bg-gray-50 px-4 py-3 text-left text-xs font-medium text-gray-500 uppercase tracking-wider">Телефон</th>
      <th className="sticky top-0 z-10 bg-gray-50 px-4 py-3 text-left text-xs font-medium text-gray-500 uppercase tracking-wider">Инициатор</th>
      <th className="sticky top-0 z-10 bg-gray-50 px-4 py-3 text-left text-xs font-medium text-gray-500 uppercase tracking-wider">Менеджер</th>
    </>
  )

  return (
    <div className="min-h-screen py-8 px-4">
      <div className="max-w-7xl mx-auto">
        {/* Заголовок */}
        <div className="mb-6 flex items-center justify-between">
          <div>
            <h1 className="text-3xl font-bold text-gray-900">Список рекламаций</h1>
            <p className="text-sm text-gray-600 mt-1">Управление заявками на рекламацию</p>
          </div>
          {canCreateComplaint ? (
            <Link to="/complaints/create">
              <Button>
                <svg className="h-5 w-5 mr-2 inline" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                  <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M12 4v16m8-8H4" />
                </svg>
                Создать рекламацию
              </Button>
            </Link>
          ) : null}
        </div>

        {/* Выпадающие фильтры должны быть выше таблицы с backdrop-blur. */}
        <div className="relative z-10 bg-white/80 backdrop-blur-sm rounded-3xl shadow-2xl p-6 mb-6 border border-gray-100">
          <div className="flex items-center justify-between mb-4">
            <h3 className="text-lg font-semibold text-gray-900">Фильтры</h3>
            <Button
              variant="outline"
              size="sm"
              onClick={() => setShowFilters(!showFilters)}
            >
              {showFilters ? 'Скрыть фильтры' : 'Показать фильтры'}
            </Button>
          </div>

          {showFilters && (
            <div className="space-y-4">
              <div className="grid grid-cols-1 md:grid-cols-4 gap-4">
              <div className="md:col-span-2">
                <label className="block text-sm font-medium text-gray-700 mb-2">Поиск</label>
                <input
                  type="text"
                  value={localFilters.search || ''}
                  onChange={(e) => handleFilterChange('search', e.target.value)}
                  placeholder="№ рекламации, номер заказа, клиент, адрес..."
                  className="w-full px-4 py-2 border border-gray-300 rounded-xl focus:outline-none focus:ring-2 focus:ring-primary-500"
                />
              </div>
              <div className="min-w-0">
                <label className="block text-sm font-medium text-gray-700 mb-2">Статус</label>
                <MultiSelect
                  options={COMPLAINT_STATUS_OPTIONS}
                  value={toArray<ComplaintStatus>(localFilters.status)}
                  onChange={(next) => handleFilterChange('status', next.length ? next : undefined)}
                  placeholder="Все статусы"
                  className="w-full px-4 py-2 border border-gray-300 rounded-xl focus:outline-none focus:ring-2 focus:ring-primary-500"
                />
              </div>
              <div>
                <label className="block text-sm font-medium text-gray-700 mb-2">Причина</label>
                <select
                  value={localFilters.reason || ''}
                  onChange={(e) => handleFilterChange('reason', e.target.value ? Number(e.target.value) : undefined)}
                  className="w-full px-4 py-2 border border-gray-300 rounded-xl focus:outline-none focus:ring-2 focus:ring-primary-500 bg-white"
                >
                  <option value="">Все причины</option>
                  {reasons.map((reason) => (
                    <option key={reason.id} value={reason.id}>
                      {reason.name}
                    </option>
                  ))}
                </select>
              </div>
            </div>

            {/* Фильтр по городу только для админа и ОР */}
            {(user?.role === 'admin' || user?.role === 'multi_city_leader' || user?.role === 'complaint_department') && cities.length > 0 && (
              <div className="grid grid-cols-1 md:grid-cols-4 gap-4">
                <div>
                  <label className="block text-sm font-medium text-gray-700 mb-2">Город</label>
                  <select
                    value={localFilters.city || ''}
                    onChange={(e) => handleFilterChange('city', e.target.value ? Number(e.target.value) : undefined)}
                    className="w-full px-4 py-2 border border-gray-300 rounded-xl focus:outline-none focus:ring-2 focus:ring-primary-500 bg-white"
                  >
                    <option value="">Все города</option>
                    {cities.map((city) => (
                      <option key={city.id} value={city.id}>
                        {city.name}
                      </option>
                    ))}
                  </select>
                </div>
              </div>
            )}

            <div className="flex flex-wrap gap-2">
              <label className="inline-flex items-center px-4 py-2 bg-purple-50 text-purple-700 rounded-xl cursor-pointer hover:bg-purple-100 transition-colors">
                <input
                  type="checkbox"
                  checked={localFilters.exclude_closed !== false}
                  onChange={(e) => handleFilterChange('exclude_closed', e.target.checked)}
                  className="mr-2"
                />
                Кроме завершенных
              </label>
              <label className="inline-flex items-center px-4 py-2 bg-red-50 text-red-700 rounded-xl cursor-pointer hover:bg-red-100 transition-colors">
                <input
                  type="checkbox"
                  checked={Boolean(localFilters.overdue)}
                  onChange={(e) => handleFilterChange('overdue', e.target.checked || undefined)}
                  className="mr-2"
                />
                Просрочено
              </label>
              <button
                onClick={handleApplyFilters}
                className="px-6 py-2 bg-primary-600 text-white rounded-xl hover:bg-primary-700 transition-colors"
              >
                Применить фильтры
              </button>
              <button
                onClick={handleResetFilters}
                className="px-6 py-2 bg-gray-200 text-gray-700 rounded-xl hover:bg-gray-300 transition-colors"
              >
                Сбросить
              </button>
              <label className="inline-flex items-center px-4 py-2 bg-blue-50 text-blue-700 rounded-xl cursor-pointer hover:bg-blue-100 transition-colors">
                <input
                  type="checkbox"
                  checked={localFilters.my_complaints || false}
                  onChange={(e) => handleFilterChange('my_complaints', e.target.checked || undefined)}
                  className="mr-2"
                />
                Созданные мной
              </label>
              {!canManageService(user) && (
                <label className="inline-flex items-center px-4 py-2 bg-green-50 text-green-700 rounded-xl cursor-pointer hover:bg-green-100 transition-colors">
                  <input
                    type="checkbox"
                    checked={localFilters.my_orders || false}
                    onChange={(e) => handleFilterChange('my_orders', e.target.checked || undefined)}
                    className="mr-2"
                  />
                  Все по моим заказам
                </label>
              )}
            </div>
            </div>
          )}
        </div>

        {/* Таблица рекламаций */}
        <div className="bg-white/80 backdrop-blur-sm rounded-3xl shadow-2xl border border-gray-100 overflow-hidden">
          {error && (
            <div className="p-4 bg-red-50 border-l-4 border-red-500 text-red-700">
              <p className="font-medium">{error}</p>
            </div>
          )}

          {isLoading && complaints.length === 0 ? (
            <div className="p-12 text-center">
              <div className="animate-spin rounded-full h-12 w-12 border-b-2 border-primary-600 mx-auto"></div>
            </div>
          ) : complaints.length === 0 ? (
            <div className="text-center py-12">
              <svg className="mx-auto h-12 w-12 text-gray-400" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M9 12h6m-6 4h6m2 5H7a2 2 0 01-2-2V5a2 2 0 012-2h5.586a1 1 0 01.707.293l5.414 5.414a1 1 0 01.293.707V19a2 2 0 01-2 2z" />
              </svg>
              <h3 className="mt-2 text-sm font-medium text-gray-900">Рекламации не найдены</h3>
              <p className="mt-1 text-sm text-gray-500">Попробуйте изменить параметры фильтрации</p>
              {canCreateComplaint ? (
                <div className="mt-6">
                  <Link
                    to="/complaints/create"
                    className="inline-flex items-center px-4 py-2 border border-transparent shadow-sm text-sm font-medium rounded-xl text-white bg-primary-600 hover:bg-primary-700"
                  >
                    <svg className="h-5 w-5 mr-2" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                      <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M12 4v16m8-8H4" />
                    </svg>
                    Создать первую рекламацию
                  </Link>
                </div>
              ) : null}
            </div>
          ) : (
            <>
              {/* Как в таблице позиций заказа: таблица листается внутри блока, а верхняя
                  полоса прокрутки и заголовки колонок всегда на виду */}
              <HScrollSync className="max-h-[calc(100vh-12rem)]">
                <table className="min-w-full divide-y divide-gray-200">
                <thead className="bg-gray-50">
                  <tr>{tableHeader}</tr>
                </thead>
                <tbody className="bg-white divide-y divide-gray-200">
                  {complaints.map((complaint) => (
                    <tr
                      key={complaint.id}
                      className="hover:bg-gray-50 transition-colors cursor-pointer"
                      onClick={() => navigate(`/complaints/${complaint.id}`)}
                    >
                      <td className="px-4 py-3 whitespace-nowrap text-sm font-medium text-gray-900">
                        #{complaint.id}
                      </td>
                      <td className="px-4 py-3 whitespace-nowrap text-sm text-gray-900">
                        {new Date(complaint.created_at).toLocaleString('ru-RU', {
                          day: '2-digit',
                          month: '2-digit',
                          year: 'numeric',
                          hour: '2-digit',
                          minute: '2-digit',
                        })}
                      </td>
                      <td className="px-4 py-3 whitespace-nowrap text-sm font-medium text-gray-900">
                        {complaint.order_number}
                      </td>
                      <td className="px-4 py-3 text-sm text-gray-900">
                        {complaint.client_name}
                      </td>
                      <td className="px-4 py-3 text-sm text-gray-700">
                        {truncateText(complaint.address || '', 8)}
                      </td>
                      <td className="px-6 py-4 whitespace-nowrap">
                        {getStatusBadge(complaint)}
                      </td>
                      <td className="px-4 py-3 whitespace-nowrap text-sm text-gray-900">
                        {complaint.contact_person}
                      </td>
                      <td className="px-4 py-3 whitespace-nowrap text-sm text-gray-900" onClick={(e) => e.stopPropagation()}>
                        <PhoneLink phone={complaint.contact_phone} stopPropagation />
                      </td>
                      <td className="px-4 py-3 whitespace-nowrap text-sm text-gray-900">
                        {complaint.initiator.first_name && complaint.initiator.last_name
                          ? `${complaint.initiator.first_name} ${complaint.initiator.last_name}`
                          : complaint.initiator.username}
                      </td>
                      <td className="px-4 py-3 whitespace-nowrap text-sm text-gray-900">
                        {complaint.manager ? (
                          complaint.manager.first_name && complaint.manager.last_name
                            ? `${complaint.manager.first_name} ${complaint.manager.last_name}`
                            : complaint.manager.username
                        ) : (
                          <span className="text-orange-600 font-medium">Не назначен</span>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
              </HScrollSync>
            </>
          )}
        </div>
      </div>
    </div>
  )
}

export default ComplaintList
