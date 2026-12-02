import InstallerWorkPanel from '../../components/installations/InstallerWorkPanel'
import PaymentBlock from '../../components/installations/PaymentBlock'
import InstallerPaymentChoice from '../../components/complaints/InstallerPaymentChoice'
import { installationsAPI } from '../../api/installations'
import type { Installation } from '../../types/installations'
import { canPlanComplaintStatus } from '../../types/complaints'
import AssignModal from '../../components/installations/AssignModal'
import { formatPeriod } from '../../types/installations'
import { canManageService, hasManagerPermissions } from '../../types/auth'
import { useEffect, useState } from 'react'
import { useParams, Link, useLocation, useNavigate } from 'react-router-dom'
import { useComplaintsStore } from '../../store/complaintsStore'
import { useAuthStore } from '../../store/authStore'
import { complaintsAPI } from '../../api/complaints'
import { referencesAPI } from '../../api/references'
import { User } from '../../types/auth'
import Button from '../../components/common/Button'
import { ROLE_DISPLAY } from '../../utils/constants'
import AttachmentUpload from '../../components/complaints/AttachmentUpload'
import FileViewer from '../../components/common/FileViewer'
import { downloadFile } from '../../utils/download'
import PhoneLink from '../../components/common/PhoneLink'
import InstallationWindowInput from '../../components/complaints/InstallationWindowInput'
import {
  emptyInstallationWindow, formatInstallationTime, formatInstallationWindow,
  installationWindowFromDates, installationWindowToApi, validateInstallationWindow,
} from '../../utils/installationWindow'

const ComplaintDetail = () => {
  const { id } = useParams<{ id: string }>()
  const navigate = useNavigate()
  const { state } = useLocation()
  const scheduleSearch = typeof state?.installationScheduleSearch === 'string' ? state.installationScheduleSearch : null
  const { currentComplaint, fetchComplaint, isLoading, error } = useComplaintsStore()
  const { user } = useAuthStore()
  const [paidWork, setPaidWork] = useState<Installation | null>(null)
  const [replacementPaid, setReplacementPaid] = useState<boolean | null>(null)
  const [isProcessing, setIsProcessing] = useState(false)
  // Интервал монтажа «дата, с … до …» — общий для всех трёх форм (одновременно открыта одна)
  const [installationWindow, setInstallationWindow] = useState(emptyInstallationWindow)
  const [showEditContactForm, setShowEditContactForm] = useState(false)
  const [contactFormData, setContactFormData] = useState({
    contact_person: '',
    contact_phone: '',
    address: ''
  })
  const [isUpdatingContact, setIsUpdatingContact] = useState(false)
  const [installers, setInstallers] = useState<User[]>([])
  const [showForms, setShowForms] = useState<{
    planInstallation?: boolean
    changeInstaller?: boolean
    clientAgreement?: boolean
    dispute?: boolean
    reject?: boolean
    approve?: boolean
    reschedule?: boolean
    requestReorder?: boolean
    requestReturn?: boolean
    moscowService?: boolean
    moscowServiceReschedule?: boolean
    productionReview?: boolean
  }>({})
  const [formData, setFormData] = useState<{
    newInstallerId?: string
    productionDeadline?: string
    shippingDate?: string
    disputeArguments?: string
    rejectReason?: string
    approveComment?: string
    productionReviewDeadline?: string
    reorderComment?: string
    returnProductName?: string
    returnDate?: string
    moscowServiceDeadline?: string
  }>({})
  const [viewingFile, setViewingFile] = useState<{ url: string; name?: string } | null>(null)

  useEffect(() => {
    if (id) {
      setPaidWork(null)
      fetchComplaint(Number(id))
    }
  }, [id, fetchComplaint])

  useEffect(() => {
    const loadUsers = async () => {
      try {
        const installersData = await referencesAPI.getUsersByRole('installer')
        const allInstallers = installersData || []
        const isServiceManager = canManageService(user)
        const userCityId = user?.city?.id ?? user?.city_id

        if (isServiceManager && userCityId) {
          setInstallers(allInstallers.filter(installer => installer.city?.id === userCityId))
        } else {
          setInstallers(allInstallers)
        }
      } catch (error) {
        console.error('Ошибка загрузки пользователей:', error)
      }
    }
    loadUsers()
  }, [user?.role, user?.can_manage_service, user?.city?.id, user?.city_id])

  useEffect(() => {
    if (currentComplaint) {
      setContactFormData({
        contact_person: currentComplaint.contact_person || '',
        contact_phone: currentComplaint.contact_phone || '',
        address: currentComplaint.address || ''
      })
    }
  }, [currentComplaint])

  const getStatusBadgeClass = (status: string) => {
    if (status === 'new') {
      return 'px-4 py-2 inline-flex text-sm font-semibold rounded-xl bg-green-100 text-green-800'
    } else if (status === 'installer_not_planned' || status === 'installer_overdue') {
      return 'px-4 py-2 inline-flex text-sm font-semibold rounded-xl bg-red-600 text-white border-2 border-red-800 animate-pulse'
    } else if (status === 'in_progress') {
      return 'px-4 py-2 inline-flex text-sm font-semibold rounded-xl bg-yellow-100 text-yellow-800'
    } else if (status === 'resolved') {
      return 'px-4 py-2 inline-flex text-sm font-semibold rounded-xl bg-purple-100 text-purple-800'
    } else if (['factory_response_overdue', 'sm_response_overdue', 'shipping_overdue', 'moscow_service_overdue'].includes(status)) {
      return 'px-4 py-2 inline-flex text-sm font-semibold rounded-xl bg-red-100 text-red-800'
    } else if (status === 'production_review') {
      return 'px-4 py-2 inline-flex text-sm font-semibold rounded-xl bg-amber-100 text-amber-800'
    } else if (status === 'moscow_service') {
      return 'px-4 py-2 inline-flex text-sm font-semibold rounded-xl bg-blue-100 text-blue-800'
    } else {
      return 'px-4 py-2 inline-flex text-sm font-semibold rounded-xl bg-gray-100 text-gray-800'
    }
  }

  const formatDate = (dateString: string | null) => {
    if (!dateString) return null
    return new Date(dateString).toLocaleString('ru-RU', {
      day: '2-digit',
      month: '2-digit',
      year: 'numeric',
      hour: '2-digit',
      minute: '2-digit'
    })
  }

  const formatDateOnly = (dateString: string | null) => {
    if (!dateString) return null
    return new Date(dateString).toLocaleDateString('ru-RU', {
      day: '2-digit',
      month: '2-digit',
      year: 'numeric'
    })
  }

  if (isLoading) {
    return (
      <div className="min-h-screen py-8 px-4 flex items-center justify-center">
        <div className="animate-spin rounded-full h-12 w-12 border-b-2 border-primary-600"></div>
      </div>
    )
  }

  if (error || !currentComplaint) {
    return (
      <div className="min-h-screen py-8 px-4">
        <div className="max-w-6xl mx-auto">
          <div className="bg-red-50 border-l-4 border-red-500 text-red-700 p-4 rounded-lg">
            <p className="font-medium">{error || 'Рекламация не найдена'}</p>
          </div>
          <Link to="/complaints">
            <Button className="mt-4">Вернуться к списку</Button>
          </Link>
        </div>
      </div>
    )
  }

  const canDoManagerActions = user?.role === 'group_leader' || (user?.role === 'manager' && (
    currentComplaint.manager?.id === user.id ||
    (user.city?.id && currentComplaint.manager?.city?.id === user.city?.id) ||
    (user.city?.id && !currentComplaint.manager && currentComplaint.initiator?.city?.id === user.city?.id)
  ))

  const canEdit = user && (
    currentComplaint.initiator.id === user.id ||
    user.role === 'admin' ||
    canManageService(user) ||
    (user.role === 'leader' || user.role === 'multi_city_leader' || user.role === 'group_leader') ||
    canDoManagerActions
  )


  const canEditContact = user && (
    canManageService(user) ||
    hasManagerPermissions(user) ||
    user.role === 'admin' ||
    (user.role === 'leader' || user.role === 'multi_city_leader' || user.role === 'group_leader')
  )

  // ОР-действия (сервисная заявка Москва, возврат товара) сервер разрешает
  // только отделу рекламаций и админу — руководителю их показывать нельзя
  const canDoComplaintDeptActions = user?.role === 'complaint_department' || user?.role === 'admin'

  // Текст ошибки от сервера: DRF отдаёт 'error' в наших действиях, 'detail' —
  // при отказе доступа/404/ошибке авторизации. Без разбора обоих пользователь
  // видел безликое «Ошибка выполнения действия» и не понимал причину.
  const getErrorMessage = (error: any, fallback: string): string => {
    const data = error?.response?.data
    if (typeof data === 'string' && data.trim() && !data.trim().startsWith('<')) {
      return data.trim().slice(0, 300)
    }
    if (data && typeof data === 'object') {
      const message =
        data.error ||
        data.detail ||
        (Array.isArray(data.non_field_errors) ? data.non_field_errors[0] : null)
      if (message) return String(message)
    }
    if (!error?.response) {
      return 'Нет связи с сервером — действие не выполнено. Проверьте интернет и повторите.'
    }
    return `${fallback} (код ответа ${error.response.status})`
  }

  const handleUpdateContact = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!id) return

    setIsUpdatingContact(true)
    try {
      await complaintsAPI.updateClientContact(
        Number(id),
        contactFormData.contact_person,
        contactFormData.contact_phone,
        contactFormData.address
      )
      await fetchComplaint(Number(id))
      setShowEditContactForm(false)
      alert('Контактные данные успешно обновлены. Уведомления отправлены всем участникам.')
    } catch (error: any) {
      alert(getErrorMessage(error, 'Ошибка обновления контактных данных'))
    } finally {
      setIsUpdatingContact(false)
    }
  }

  const handleAction = async (action: string) => {
    if (!id) return

    setIsProcessing(true)
    try {
      switch (action) {
        case 'process':
          navigate(`/complaints/${id}/process`)
          return
        case 'approve':
          if (!confirm('Вы подтверждаете, что работа выполнена качественно?')) return
          await complaintsAPI.approve(Number(id))
          break
        case 'plan_installation':
          if (user?.role === 'installer') {
            // Монтажник планирует сам
            const windowError = validateInstallationWindow(installationWindow)
            if (windowError) {
              alert(windowError)
              return
            }
            const installerWindow = installationWindowToApi(installationWindow)
            await complaintsAPI.planInstallation(
              Number(id),
              user.id,
              installerWindow.start,
              false,
              installerWindow.end,
            )
            setInstallationWindow(emptyInstallationWindow)
          }
          break
        case 'change_installer':
          if (!formData.newInstallerId) {
            alert('Выберите нового монтажника')
            return
          }
          await complaintsAPI.changeInstaller(Number(id), Number(formData.newInstallerId), replacementPaid ?? undefined)
          setShowForms({ ...showForms, changeInstaller: false })
          setFormData({ ...formData, newInstallerId: '' })
          break
        case 'reschedule_installation':
          {
            const windowError = validateInstallationWindow(installationWindow)
            if (windowError) {
              alert(windowError)
              return
            }
            const newWindow = installationWindowToApi(installationWindow)
            await complaintsAPI.rescheduleInstallation(Number(id), newWindow.start, newWindow.end)
          }
          setPaidWork(null)
          setShowForms({ ...showForms, reschedule: false })
          setInstallationWindow(emptyInstallationWindow)
          break
        case 'paid_work':
          setPaidWork(await complaintsAPI.paidWork(Number(id)))
          return
        case 'complete':
          if (currentComplaint?.installer_work_paid) {
            setPaidWork(await complaintsAPI.paidWork(Number(id)))
            return
          }
          if (!confirm('Работы по рекламации выполнены? Рекламация будет отправлена на проверку сервис-менеджеру.')) return
          await complaintsAPI.complete(Number(id))
          break
        case 'request_reorder':
          if (!formData.reorderComment || !formData.reorderComment.trim()) {
            alert('Опишите, какой товар необходимо перезаказать')
            return
          }
          if (!confirm('Подтвердите запрос на перезаказ. Рекламация вернётся к сервис-менеджеру для повторной обработки.')) return
          await complaintsAPI.requestReorder(Number(id), formData.reorderComment)
          setShowForms({ ...showForms, requestReorder: false })
          setFormData({ ...formData, reorderComment: '' })
          break
        case 'start_production':
          if (!formData.productionDeadline) {
            alert('Укажите дату готовности')
            return
          }
          await complaintsAPI.startProduction(Number(id), formData.productionDeadline)
          setFormData({ ...formData, productionDeadline: '' })
          break
        case 'mark_warehouse':
          await complaintsAPI.markWarehouse(Number(id))
          break
        case 'mark_warehouse_or':
          if (!confirm('Подтвердите, что товар готов и находится на складе?')) return
          await complaintsAPI.markWarehouseOR(Number(id))
          break
        case 'plan_shipping':
          if (!formData.shippingDate) {
            alert('Укажите дату отгрузки')
            return
          }
          await complaintsAPI.planShipping(Number(id), formData.shippingDate)
          setFormData({ ...formData, shippingDate: '' })
          break
        case 'production_review':
          if (!formData.productionReviewDeadline) {
            alert('Укажите срок ответа производства')
            return
          }
          await complaintsAPI.productionReview(Number(id), formData.productionReviewDeadline)
          setShowForms({ ...showForms, productionReview: false })
          setFormData({ ...formData, productionReviewDeadline: '' })
          break
        case 'factory_approve':
          if (!confirm('Вы одобряете рекламацию? Статус станет «Ответ получен», а СМ получит задачу озвучить решение клиенту и назначить дату готовности.')) return
          await complaintsAPI.factoryApprove(Number(id), formData.approveComment || '')
          setShowForms({ ...showForms, approve: false })
          setFormData({ ...formData, approveComment: '' })
          break
        case 'factory_reject':
          if (!formData.rejectReason) {
            alert('Укажите причину отказа')
            return
          }
          await complaintsAPI.factoryReject(Number(id), formData.rejectReason)
          setShowForms({ ...showForms, reject: false })
          setFormData({ ...formData, rejectReason: '' })
          break
        case 'agree_client':
          if (!formData.productionDeadline) {
            alert('Укажите дату готовности заказа')
            return
          }
          await complaintsAPI.agreeClient(Number(id), formData.productionDeadline)
          setShowForms({ ...showForms, clientAgreement: false })
          setFormData({ ...formData, productionDeadline: '' })
          break
        case 'moscow_service':
          if (!confirm('Оформить сервисную заявку Москва? Запуск в производство и отгрузка не потребуются.' + (formData.moscowServiceDeadline ? '' : ' Срок решения будет установлен автоматически — 2 недели.'))) return
          await complaintsAPI.setMoscowService(Number(id), formData.moscowServiceDeadline)
          setShowForms({ ...showForms, moscowService: false })
          setFormData({ ...formData, moscowServiceDeadline: '' })
          break
        case 'moscow_service_reschedule':
          if (!formData.moscowServiceDeadline) {
            alert('Укажите новый срок решения')
            return
          }
          await complaintsAPI.setMoscowService(Number(id), formData.moscowServiceDeadline)
          setShowForms({ ...showForms, moscowServiceReschedule: false })
          setFormData({ ...formData, moscowServiceDeadline: '' })
          break
        case 'moscow_service_resolve':
          if (!confirm('Подтвердите, что проблема по сервисной заявке Москва решена?')) return
          await complaintsAPI.resolveMoscowService(Number(id))
          break
        case 'request_return':
          if (!formData.returnProductName || !formData.returnProductName.trim()) {
            alert('Укажите наименование товара для возврата')
            return
          }
          if (!confirm('Создать менеджеру задачу на отправку товара на фабрику?')) return
          await complaintsAPI.requestReturn(Number(id), formData.returnProductName.trim())
          setShowForms({ ...showForms, requestReturn: false })
          setFormData({ ...formData, returnProductName: '' })
          break
        case 'plan_return_shipping':
          if (!formData.returnDate) {
            alert('Укажите дату отгрузки возврата')
            return
          }
          await complaintsAPI.planReturnShipping(Number(id), formData.returnDate)
          setFormData({ ...formData, returnDate: '' })
          break
        case 'dispute_decision':
          if (!formData.disputeArguments) {
            alert('Укажите аргументы для фабрики')
            return
          }
          await complaintsAPI.disputeDecision(Number(id), formData.disputeArguments)
          setShowForms({ ...showForms, dispute: false })
          setFormData({ ...formData, disputeArguments: '' })
          break
        default:
          break
      }
      await fetchComplaint(Number(id))
    } catch (error: any) {
      alert(getErrorMessage(error, 'Ошибка выполнения действия'))
    } finally {
      setIsProcessing(false)
    }
  }

  const canOpenPaidWork = currentComplaint.installer_work_paid
    && (canManageService(user) || (user?.role === 'installer' && currentComplaint.installer_assigned?.id === user.id))
  const activeWork = paidWork?.status === 'planned' || paidWork?.status === 'awaiting_signature'
  const reloadPaidWork = async () => {
    setPaidWork(await complaintsAPI.paidWork(currentComplaint.id))
  }

  const regularAttachments = currentComplaint.attachments?.filter(a => a.attachment_type !== 'commercial_offer') || []
  const commercialOffers = currentComplaint.attachments?.filter(a => a.attachment_type === 'commercial_offer') || []

  return (
    <div className="min-h-screen py-8 px-4">
      <div className="max-w-6xl mx-auto">
        {/* Заголовок страницы */}
        <div className="mb-6 flex items-center justify-between">
          <div>
            <h1 className="text-3xl font-bold text-gray-900">Рекламация #{currentComplaint.id}</h1>
            <p className="text-sm text-gray-600 mt-1">
              {formatDate(currentComplaint.created_at)} | {currentComplaint.order_number}
            </p>
          </div>
          <div className="flex items-center space-x-3">
            <span className={getStatusBadgeClass(currentComplaint.status)}>
              {currentComplaint.status === 'installer_not_planned' && '⚠️ '}
              {currentComplaint.status_display}
            </span>
          </div>
        </div>

        <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
          {/* Основная информация */}
          <div className="lg:col-span-2 space-y-6">
            {/* Информация о заказе */}
            <div className="bg-white/80 backdrop-blur-sm rounded-3xl shadow-2xl p-6 border border-gray-100">
              <div className="flex items-center justify-between mb-4">
                <h2 className="text-xl font-bold text-gray-900">Информация о заказе</h2>
                {canEditContact && (
                  <button
                    onClick={() => setShowEditContactForm(!showEditContactForm)}
                    className="px-4 py-2 bg-gradient-to-r from-blue-500 to-cyan-500 text-white text-sm font-semibold rounded-xl hover:shadow-lg transition-all"
                  >
                    <svg className="inline h-4 w-4 mr-1" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                      <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M11 5H6a2 2 0 00-2 2v11a2 2 0 002 2h11a2 2 0 002-2v-5m-1.414-9.414a2 2 0 112.828 2.828L11.828 15H9v-2.828l8.586-8.586z" />
                    </svg>
                    Изменить контактные данные
                  </button>
                )}
              </div>

              {/* Форма редактирования (скрыта по умолчанию) */}
              {showEditContactForm && (
                <div className="mb-6 p-4 bg-blue-50 border-2 border-blue-200 rounded-xl">
                  <h3 className="text-lg font-semibold text-gray-900 mb-4">Изменить контактные данные клиента</h3>
                  <form onSubmit={handleUpdateContact}>
                    <div className="space-y-4">
                      <div>
                        <label className="block text-sm font-medium text-gray-700 mb-1">Контактное лицо *</label>
                        <input
                          type="text"
                          value={contactFormData.contact_person}
                          onChange={(e) => setContactFormData({ ...contactFormData, contact_person: e.target.value })}
                          required
                          className="w-full px-4 py-2 border border-gray-300 rounded-lg focus:ring-2 focus:ring-blue-500 focus:border-blue-500"
                        />
                      </div>
                      <div>
                        <label className="block text-sm font-medium text-gray-700 mb-1">Телефон *</label>
                        <input
                          type="text"
                          value={contactFormData.contact_phone}
                          onChange={(e) => setContactFormData({ ...contactFormData, contact_phone: e.target.value })}
                          required
                          className="w-full px-4 py-2 border border-gray-300 rounded-lg focus:ring-2 focus:ring-blue-500 focus:border-blue-500"
                        />
                      </div>
                      <div>
                        <label className="block text-sm font-medium text-gray-700 mb-1">Адрес</label>
                        <textarea
                          rows={2}
                          value={contactFormData.address}
                          onChange={(e) => setContactFormData({ ...contactFormData, address: e.target.value })}
                          className="w-full px-4 py-2 border border-gray-300 rounded-lg focus:ring-2 focus:ring-blue-500 focus:border-blue-500"
                        />
                      </div>
                      <div className="flex space-x-3">
                        <button
                          type="submit"
                          disabled={isUpdatingContact}
                          className="px-6 py-2 bg-gradient-to-r from-green-500 to-emerald-500 text-white font-semibold rounded-lg hover:shadow-lg transition-all disabled:opacity-50"
                        >
                          Сохранить изменения
                        </button>
                        <button
                          type="button"
                          onClick={() => {
                            setShowEditContactForm(false)
                            if (currentComplaint) {
                              setContactFormData({
                                contact_person: currentComplaint.contact_person || '',
                                contact_phone: currentComplaint.contact_phone || '',
                                address: currentComplaint.address || ''
                              })
                            }
                          }}
                          className="px-6 py-2 bg-gray-200 text-gray-700 font-semibold rounded-lg hover:bg-gray-300 transition-all"
                        >
                          Отмена
                        </button>
                      </div>
                      <p className="text-xs text-gray-600">
                        <svg className="inline h-4 w-4 mr-1" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                          <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M13 16h-1v-4h-1m1-4h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z" />
                        </svg>
                        После сохранения все участники рекламации получат уведомление об изменении контактных данных.
                      </p>
                    </div>
                  </form>
                </div>
              )}
              
              <div className="grid grid-cols-2 gap-4">
                <div>
                  <p className="text-sm text-gray-600">Номер заказа</p>
                  <p className="text-base font-semibold text-gray-900">{currentComplaint.order_number}</p>
                </div>
                <div>
                  <p className="text-sm text-gray-600">Причина рекламации</p>
                  <p className="text-base font-semibold text-gray-900">{currentComplaint.reason.name}</p>
                </div>
                <div>
                  <p className="text-sm text-gray-600">Клиент</p>
                  <p className="text-base font-semibold text-gray-900">{currentComplaint.client_name}</p>
                </div>
                <div>
                  <p className="text-sm text-gray-600">Контактное лицо</p>
                  <p className="text-base font-semibold text-gray-900">{currentComplaint.contact_person}</p>
                </div>
                <div>
                  <p className="text-sm text-gray-600">Телефон</p>
                  <p className="text-base font-semibold text-gray-900">
                    <PhoneLink phone={currentComplaint.contact_phone} />
                  </p>
                </div>
                <div>
                  <p className="text-sm text-gray-600">Площадка</p>
                  <p className="text-base font-semibold text-gray-900">{currentComplaint.production_site.name}</p>
                </div>
                <div className="col-span-2">
                  <p className="text-sm text-gray-600">Адрес</p>
                  <p className="text-base font-semibold text-gray-900">{currentComplaint.address}</p>
                </div>
                {currentComplaint.additional_info && (
                  <div className="col-span-2">
                    <p className="text-sm text-gray-600">Дополнительная информация</p>
                    <p className="text-base text-gray-900 whitespace-pre-line">{currentComplaint.additional_info}</p>
                  </div>
                )}
                {currentComplaint.assignee_comment && (
                  <div className="col-span-2">
                    <p className="text-sm text-gray-600">Комментарий для исполнителя</p>
                    <div className="text-base text-gray-900 whitespace-pre-line bg-blue-50 border border-blue-200 rounded-2xl px-4 py-3">
                      {currentComplaint.assignee_comment}
                    </div>
                  </div>
                )}
              </div>
            </div>

            {/* Бракованные изделия */}
            {currentComplaint.defective_products && currentComplaint.defective_products.length > 0 && (
              <div className="bg-white/80 backdrop-blur-sm rounded-3xl shadow-2xl p-6 border border-gray-100">
                <h2 className="text-xl font-bold text-gray-900 mb-4">Бракованные изделия</h2>
                <div className="space-y-4">
                  {currentComplaint.defective_products.map((product) => (
                    <div key={product.id} className="border border-gray-200 rounded-xl p-4">
                      <div className="grid grid-cols-2 gap-3">
                        <div>
                          <p className="text-sm text-gray-600">Наименование</p>
                          <p className="text-base font-semibold text-gray-900">{product.product_name}</p>
                        </div>
                        <div>
                          <p className="text-sm text-gray-600">Размер</p>
                          <p className="text-base font-semibold text-gray-900">{product.size}</p>
                        </div>
                        {product.opening_type && (
                          <div>
                            <p className="text-sm text-gray-600">Открывание</p>
                            <p className="text-base font-semibold text-gray-900">{product.opening_type}</p>
                          </div>
                        )}
                        <div className="col-span-2">
                          <p className="text-sm text-gray-600">Описание проблемы</p>
                          <p className="text-base text-gray-900">{product.problem_description}</p>
                        </div>
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            )}

            {/* Информация о решении фабрики */}
            {currentComplaint.complaint_type === 'factory' && (
              <>
                {currentComplaint.factory_reject_reason && (
                  <div className="bg-red-50 border-2 border-red-300 rounded-3xl shadow-2xl p-6">
                    <h2 className="text-xl font-bold text-red-900 mb-4 flex items-center">
                      <svg className="h-6 w-6 mr-2" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M6 18L18 6M6 6l12 12" />
                      </svg>
                      Отказ фабрики
                    </h2>
                    <div>
                      <p className="text-sm text-gray-600 mb-1">Причина отказа:</p>
                      <p className="text-base text-gray-900">{currentComplaint.factory_reject_reason}</p>
                    </div>
                    {currentComplaint.factory_response_date && (
                      <div className="mt-3 text-xs text-gray-600">
                        Дата ответа: {formatDate(currentComplaint.factory_response_date)}
                      </div>
                    )}
                  </div>
                )}
                {currentComplaint.factory_approve_comment && (
                  <div className="bg-green-50 border-2 border-green-300 rounded-3xl shadow-2xl p-6">
                    <h2 className="text-xl font-bold text-green-900 mb-4 flex items-center">
                      <svg className="h-6 w-6 mr-2" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M5 13l4 4L19 7" />
                      </svg>
                      Комментарий при одобрении
                    </h2>
                    <div>
                      <p className="text-sm text-gray-600 mb-1">Комментарий от ОР:</p>
                      <p className="text-base text-gray-900">{currentComplaint.factory_approve_comment}</p>
                    </div>
                    {currentComplaint.factory_response_date && (
                      <div className="mt-3 text-xs text-gray-600">
                        Дата ответа: {formatDate(currentComplaint.factory_response_date)}
                      </div>
                    )}
                  </div>
                )}

                {currentComplaint.dispute_arguments && (
                  <div className="bg-orange-50 border-2 border-orange-300 rounded-3xl shadow-2xl p-6">
                    <h2 className="text-xl font-bold text-orange-900 mb-4 flex items-center">
                      <svg className="h-6 w-6 mr-2" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M12 9v2m0 4h.01m-6.938 4h13.856c1.54 0 2.502-1.667 1.732-3L13.732 4c-.77-1.333-2.694-1.333-3.464 0L3.34 16c-.77 1.333.192 3 1.732 3z" />
                      </svg>
                      Спор с фабрикой
                    </h2>
                    <div>
                      <p className="text-sm text-gray-600 mb-1">Аргументы СМ:</p>
                      <p className="text-base text-gray-900">{currentComplaint.dispute_arguments}</p>
                    </div>
                  </div>
                )}
              </>
            )}

            {user?.role === 'installer' && currentComplaint.source_order
              && (currentComplaint.installer_assigned?.id === user.id
                || currentComplaint.installation_assignments?.some((visit) => visit.installer_id === user.id)) && (
              <section className="bg-white rounded-2xl border border-gray-200 p-5">
                <h2 className="text-lg font-semibold mb-2">Заказ №{currentComplaint.source_order}</h2>
                <p className="text-sm text-gray-700">{currentComplaint.client_name} · {currentComplaint.address}</p>
                <h3 className="text-sm font-semibold mt-4 mb-2">Пакет документов</h3>
                {currentComplaint.installer_order_documents?.length ? (
                  <ul className="space-y-2">
                    {currentComplaint.installer_order_documents.map((doc) => (
                      <li key={doc.file_url}>
                        <span className="block text-xs text-gray-500">{doc.kind_display}</span>
                        <button type="button" className="text-left text-primary-700 break-all hover:underline"
                          onClick={() => setViewingFile({ url: doc.file_url, name: doc.name })}>
                          {doc.name}
                        </button>
                      </li>
                    ))}
                  </ul>
                ) : <p className="text-sm text-gray-500">Нет документов</p>}
              </section>
            )}

            {/* Вложения */}
            {regularAttachments.length > 0 && (
              <div className="bg-white/80 backdrop-blur-sm rounded-3xl shadow-2xl p-6 border border-gray-100">
                <h2 className="text-xl font-bold text-gray-900 mb-4">Вложения</h2>
                <div className="grid grid-cols-2 md:grid-cols-3 gap-4">
                  {regularAttachments.map((attachment) => (
                    <button
                      key={attachment.id}
                      onClick={() => setViewingFile({
                        url: attachment.file_url || attachment.file || '',
                        name: attachment.file?.split('/').pop() || 'Файл'
                      })}
                      className="border border-gray-200 rounded-xl p-4 hover:bg-gray-50 transition-colors cursor-pointer text-left w-full"
                    >
                      <div className="text-center">
                        {attachment.attachment_type === 'photo' ? (
                          <svg className="h-12 w-12 mx-auto text-blue-500" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M4 16l4.586-4.586a2 2 0 012.828 0L16 16m-2-2l1.586-1.586a2 2 0 012.828 0L20 14m-6-6h.01M6 20h12a2 2 0 002-2V6a2 2 0 00-2-2H6a2 2 0 00-2 2v12a2 2 0 002 2z" />
                          </svg>
                        ) : attachment.attachment_type === 'video' ? (
                          <svg className="h-12 w-12 mx-auto text-red-500" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M15 10l4.553-2.276A1 1 0 0121 8.618v6.764a1 1 0 01-1.447.894L15 14M5 18h8a2 2 0 002-2V8a2 2 0 00-2-2H5a2 2 0 00-2 2v8a2 2 0 002 2z" />
                          </svg>
                        ) : (
                          <svg className="h-12 w-12 mx-auto text-gray-500" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M7 21h10a2 2 0 002-2V9.414a1 1 0 00-.293-.707l-5.414-5.414A1 1 0 0012.586 3H7a2 2 0 00-2 2v14a2 2 0 002 2z" />
                          </svg>
                        )}
                        <p className="text-xs text-gray-600 mt-2">
                          {attachment.attachment_type === 'photo' ? 'Фото' :
                           attachment.attachment_type === 'video' ? 'Видео' :
                           attachment.attachment_type === 'document' ? 'Документ' :
                           'Вложение'}
                        </p>
                        <p className="text-xs text-gray-500">{attachment.file_size}</p>
                      </div>
                    </button>
                  ))}
                </div>
              </div>
            )}

            {/* Загрузка новых вложений */}
            {canEdit && (
              <AttachmentUpload
                complaintId={currentComplaint.id}
                onUploaded={() => {
                  if (id) fetchComplaint(Number(id))
                }}
              />
            )}
          </div>

          {/* Боковая панель */}
          <div className="space-y-6">
            {/* Участники */}
            <div className="bg-white/80 backdrop-blur-sm rounded-3xl shadow-2xl p-6 border border-gray-100">
              <h2 className="text-lg font-bold text-gray-900 mb-4">Участники</h2>
              <div className="space-y-3">
                <div>
                  <p className="text-xs text-gray-600">Инициатор</p>
                  <p className="text-sm font-semibold text-gray-900">
                    {currentComplaint.initiator.first_name && currentComplaint.initiator.last_name
                      ? `${currentComplaint.initiator.first_name} ${currentComplaint.initiator.last_name}`
                      : currentComplaint.initiator.username}
                  </p>
                  <p className="text-xs text-gray-500">
                    {ROLE_DISPLAY[currentComplaint.initiator.role] || currentComplaint.initiator.role}
                  </p>
                </div>
                <div>
                  <p className="text-xs text-gray-600">Получатель</p>
                  <p className="text-sm font-semibold text-gray-900">
                    {currentComplaint.recipient.first_name && currentComplaint.recipient.last_name
                      ? `${currentComplaint.recipient.first_name} ${currentComplaint.recipient.last_name}`
                      : currentComplaint.recipient.username}
                  </p>
                  <p className="text-xs text-gray-500">
                    {ROLE_DISPLAY[currentComplaint.recipient.role] || currentComplaint.recipient.role}
                  </p>
                </div>
                {currentComplaint.manager ? (
                  <div>
                    <p className="text-xs text-gray-600">Менеджер</p>
                    <p className="text-sm font-semibold text-gray-900">
                      {currentComplaint.manager.first_name && currentComplaint.manager.last_name
                        ? `${currentComplaint.manager.first_name} ${currentComplaint.manager.last_name}`
                        : currentComplaint.manager.username}
                    </p>
                    <p className="text-xs text-gray-500">
                      {ROLE_DISPLAY[currentComplaint.manager.role] || currentComplaint.manager.role}
                    </p>
                  </div>
                ) : (
                  <div>
                    <p className="text-xs text-gray-600">Менеджер</p>
                    <p className="text-sm font-semibold text-orange-600">Не назначен</p>
                    <p className="text-xs text-gray-500">Будет назначен при обработке</p>
                  </div>
                )}
                {currentComplaint.installer_assigned && (
                  <div className="pt-2 border-t border-gray-200">
                    <p className="text-xs text-gray-600">Монтажник</p>
                    {currentComplaint.installer_work_paid != null && (
                      <p className="text-xs text-gray-600">
                        {currentComplaint.installer_work_paid ? 'Работа оплачивается' : 'Работа не оплачивается'}
                      </p>
                    )}
                    <p className="text-sm font-semibold text-gray-900">
                      {currentComplaint.installer_assigned.first_name && currentComplaint.installer_assigned.last_name
                        ? `${currentComplaint.installer_assigned.first_name} ${currentComplaint.installer_assigned.last_name}`
                        : currentComplaint.installer_assigned.username}
                    </p>
                    <p className="text-xs text-gray-500">
                      {currentComplaint.installer_assigned.phone_number ? (
                        <PhoneLink phone={currentComplaint.installer_assigned.phone_number} />
                      ) : (
                        'Телефон не указан'
                      )}
                    </p>
                  </div>
                )}
              </div>
            </div>

            {/* Информация о монтаже */}
            {(currentComplaint.status === 'under_sm_review' || currentComplaint.status === 'completed') && (
              <div className="bg-gradient-to-br from-green-50 to-emerald-50 rounded-3xl shadow-2xl p-6 border border-green-200">
                <div className="flex items-start">
                  <div className="flex-shrink-0">
                    <div className="h-10 w-10 bg-gradient-to-br from-green-500 to-emerald-500 rounded-xl flex items-center justify-center">
                      <svg className="h-6 w-6 text-white" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M5 13l4 4L19 7" />
                      </svg>
                    </div>
                  </div>
                  <div className="ml-4">
                    <h3 className="text-sm font-semibold text-green-900 mb-1">Выполнено монтажником</h3>
                    {currentComplaint.installer_assigned && (
                      <p className="text-sm text-gray-700">
                        {currentComplaint.installer_assigned.first_name && currentComplaint.installer_assigned.last_name
                          ? `${currentComplaint.installer_assigned.first_name} ${currentComplaint.installer_assigned.last_name}`
                          : currentComplaint.installer_assigned.username}
                      </p>
                    )}
                    {currentComplaint.status === 'under_sm_review' ? (
                      <p className="text-xs text-gray-600 mt-2">Ожидает проверки СМ</p>
                    ) : currentComplaint.status === 'completed' ? (
                      <p className="text-xs text-green-700 mt-2">✓ Одобрено СМ</p>
                    ) : null}
                  </div>
                </div>
              </div>
            )}

            {currentComplaint.planned_installation_date && 
             currentComplaint.status !== 'under_sm_review' && 
             currentComplaint.status !== 'completed' && (
              <div className="bg-gradient-to-br from-yellow-50 to-orange-50 rounded-3xl shadow-2xl p-6 border border-yellow-200">
                <div className="flex items-start">
                  <div className="flex-shrink-0">
                    <div className="h-10 w-10 bg-gradient-to-br from-yellow-500 to-orange-500 rounded-xl flex items-center justify-center">
                      <svg className="h-6 w-6 text-white" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M8 7V3m8 4V3m-9 8h10M5 21h14a2 2 0 002-2V7a2 2 0 00-2-2H5a2 2 0 00-2 2v12a2 2 0 002 2z" />
                      </svg>
                    </div>
                  </div>
                  <div className="ml-4">
                    <h3 className="text-sm font-semibold text-gray-900 mb-1">Монтаж запланирован</h3>
                    {currentComplaint.installation_dates_only || (currentComplaint.installation_assignments?.length ?? 0) > 1 ? currentComplaint.installation_assignments?.map(row =>
                      <p key={row.installer_id} className="text-sm text-gray-800">{row.name} · {formatPeriod(row.date_from, row.date_to)}</p>
                    ) : <>
                    <p className="text-lg font-bold text-gray-900">{formatDateOnly(currentComplaint.planned_installation_date)}</p>
                    <p className="text-sm text-gray-600">{formatInstallationTime(currentComplaint.planned_installation_date, currentComplaint.planned_installation_end)}</p>
                    {currentComplaint.installer_assigned && (
                      <p className="text-xs text-gray-500 mt-2">
                        {currentComplaint.installer_assigned.first_name && currentComplaint.installer_assigned.last_name
                          ? `${currentComplaint.installer_assigned.first_name} ${currentComplaint.installer_assigned.last_name}`
                          : currentComplaint.installer_assigned.username}
                      </p>
                    )}
                    </>}
                  </div>
                </div>
              </div>
            )}

            {/* Возврат товара на фабрику */}
            {currentComplaint.return_required && (
              <div className="bg-gradient-to-br from-rose-50 to-orange-50 rounded-3xl shadow-2xl p-6 border border-rose-200">
                <div className="flex items-start">
                  <div className="flex-shrink-0">
                    <div className="h-10 w-10 bg-gradient-to-br from-rose-500 to-orange-500 rounded-xl flex items-center justify-center">
                      <svg className="h-6 w-6 text-white" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M16 15v-1a4 4 0 00-4-4H8m0 0l3 3m-3-3l3-3m9 14V5a2 2 0 00-2-2H6a2 2 0 00-2 2v16l4-2 4 2 4-2 4 2z" />
                      </svg>
                    </div>
                  </div>
                  <div className="ml-4">
                    <h3 className="text-sm font-semibold text-rose-900 mb-1">Требуется возврат товара на фабрику</h3>
                    <p className="text-sm text-gray-900">
                      Товар: <span className="font-semibold">{currentComplaint.return_product_name}</span>
                    </p>
                    {currentComplaint.return_planned_date ? (
                      <p className="text-sm text-gray-700 mt-1">
                        Отгрузка возврата запланирована на{' '}
                        <span className="font-bold">{formatDateOnly(currentComplaint.return_planned_date)}</span>
                        {' '}— рекламация в реестре на возврат
                      </p>
                    ) : (
                      <p className="text-xs text-gray-600 mt-1">
                        Ожидает планирования отгрузки менеджером
                      </p>
                    )}
                    {currentComplaint.return_requested_at && (
                      <p className="text-xs text-gray-500 mt-2">
                        Запрошено: {formatDate(currentComplaint.return_requested_at)}
                      </p>
                    )}
                  </div>
                </div>
              </div>
            )}

            {/* Действия */}
            <div className="bg-white/80 backdrop-blur-sm rounded-3xl shadow-2xl p-6 border border-gray-100">
              <h2 className="text-lg font-bold text-gray-900 mb-4">Действия</h2>
              <div className="space-y-2">
                {/* Общие действия */}
                {(canManageService(user) || hasManagerPermissions(user) || user?.role === 'admin' || (user?.role === 'leader' || user?.role === 'multi_city_leader' || user?.role === 'group_leader') || user?.role === 'complaint_department') && (
                  <Link to={`/complaints/${id}/history`}>
                    <Button variant="outline" className="w-full bg-gradient-to-r from-purple-500 to-indigo-500 text-white border-0">
                      <svg className="h-5 w-5 inline mr-2" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M12 8v4l3 3m6-3a9 9 0 11-18 0 9 9 0 0118 0z" />
                      </svg>
                      История
                    </Button>
                  </Link>
                )}

                {user?.role !== 'installer' && (canEdit || user?.id === currentComplaint.initiator.id) && (
                  <Link to={`/complaints/${id}/edit`}>
                    <Button variant="outline" className="w-full">
                      <svg className="h-5 w-5 inline mr-2" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M11 5H6a2 2 0 00-2 2v11a2 2 0 002 2h11a2 2 0 002-2v-5m-1.414-9.414a2 2 0 112.828 2.828L11.828 15H9v-2.828l8.586-8.586z" />
                      </svg>
                      Редактировать рекламацию
                    </Button>
                  </Link>
                )}

                {(canManageService(user) || currentComplaint.status === 'new') && (
                  <Button
                    onClick={() => handleAction('process')}
                    className="w-full bg-blue-600 text-white hover:bg-blue-700"
                  >
                    <svg className="h-5 w-5 inline mr-2" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                      <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M9 5H7a2 2 0 00-2 2v12a2 2 0 002 2h10a2 2 0 002-2V7a2 2 0 00-2-2h-2M9 5a2 2 0 002 2h2a2 2 0 002-2M9 5a2 2 0 012-2h2a2 2 0 012 2m-6 9l2 2 4-4" />
                    </svg>
                    Обработать рекламацию
                  </Button>
                )}

                {/* Действия для СМ */}
                {canManageService(user) && (
                  <>
                    {canPlanComplaintStatus(currentComplaint.status) && <>
                      <Button onClick={() => setShowForms({ ...showForms, planInstallation: true })}
                        className="w-full bg-primary-600 text-white hover:bg-primary-700">
                        {currentComplaint.planned_installation_date ? 'Изменить назначение' : 'Назначить монтаж'}
                      </Button>
                      {showForms.planInstallation && <AssignModal complaint={currentComplaint}
                        onClose={() => setShowForms({ ...showForms, planInstallation: false })}
                        onDone={() => {
                          setShowForms({ ...showForms, planInstallation: false })
                          setPaidWork(null)
                          fetchComplaint(currentComplaint.id)
                        }} />}
                    </>}

                    {/* Заменить монтажника */}
                    {currentComplaint.installer_assigned && !canPlanComplaintStatus(currentComplaint.status) &&
                     !['completed', 'closed', 'resolved'].includes(currentComplaint.status) && (
                      <>
                        {!showForms.changeInstaller ? (
                          <Button
                            onClick={() => setShowForms({ ...showForms, changeInstaller: true })}
                            className="w-full bg-blue-600 text-white hover:bg-blue-700"
                          >
                            <svg className="h-4 w-4 inline mr-2" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M8 7h12m0 0l-4-4m4 4l-4 4m0 6H4m0 0l4 4m-4-4l4-4" />
                            </svg>
                            Заменить монтажника
                          </Button>
                        ) : (
                          <div className="p-4 border-2 border-blue-200 rounded-xl bg-blue-50">
                            <h4 className="text-sm font-semibold text-gray-900 mb-2">
                              <svg className="inline h-4 w-4 mr-1 text-blue-600" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M8 7h12m0 0l-4-4m4 4l-4 4m0 6H4m0 0l4 4m-4-4l4-4" />
                              </svg>
                              Заменить монтажника
                            </h4>
                            <p className="text-xs text-gray-600 mb-3">
                              Текущий монтажник: <strong>
                                {currentComplaint.installer_assigned.first_name && currentComplaint.installer_assigned.last_name
                                  ? `${currentComplaint.installer_assigned.first_name} ${currentComplaint.installer_assigned.last_name}`
                                  : currentComplaint.installer_assigned.username}
                              </strong>
                            </p>
                            {currentComplaint.installer_work_paid == null && (
                              <InstallerPaymentChoice value={replacementPaid} onChange={setReplacementPaid} />
                            )}
                            <select
                              value={formData.newInstallerId || ''}
                              onChange={(e) => setFormData({ ...formData, newInstallerId: e.target.value })}
                              required
                              className="w-full px-3 py-2 mb-3 border border-gray-300 rounded-lg text-sm focus:ring-2 focus:ring-blue-500 focus:border-blue-500"
                            >
                              <option value="">Выберите нового монтажника</option>
                              {installers.map((installer) => (
                                <option
                                  key={installer.id}
                                  value={installer.id}
                                  disabled={installer.id === currentComplaint.installer_assigned?.id}
                                >
                                  {installer.first_name && installer.last_name
                                    ? `${installer.first_name} ${installer.last_name}`
                                    : installer.username}
                                  {installer.id === currentComplaint.installer_assigned?.id ? ' (текущий)' : ''}
                                </option>
                              ))}
                            </select>
                            <div className="flex space-x-2">
                              <Button
                                onClick={() => handleAction('change_installer')}
                                disabled={isProcessing}
                                className="flex-1 bg-blue-600 text-white hover:bg-blue-700"
                              >
                                Заменить
                              </Button>
                              <Button
                                onClick={() => setShowForms({ ...showForms, changeInstaller: false })}
                                variant="outline"
                                className="flex-1"
                              >
                                Отмена
                              </Button>
                            </div>
                          </div>
                        )}
                      </>
                    )}

                    {/* Проверить и завершить рекламацию (СМ) */}
                    {currentComplaint.status === 'under_sm_review' && (
                      <div className="p-4 border-2 border-green-300 rounded-xl bg-gradient-to-br from-green-50 to-emerald-50">
                        <p className="text-xs text-gray-700 mb-3 flex items-start">
                          <svg className="inline h-4 w-4 mr-2 text-green-600 flex-shrink-0 mt-0.5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M13 16h-1v-4h-1m1-4h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z" />
                          </svg>
                          Монтажник отметил работу как выполненную. После проверки статус изменится на "Выполнена", а клиенту будет отправлено SMS для оценки работы.
                        </p>
                        <Button
                          onClick={() => handleAction('approve')}
                          disabled={isProcessing}
                          className="w-full bg-gradient-to-r from-green-500 to-emerald-500 text-white"
                        >
                          <svg className="h-5 w-5 inline mr-2" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M9 12l2 2 4-4m6 2a9 9 0 11-18 0 9 9 0 0118 0z" />
                          </svg>
                          ✓ Проверено
                        </Button>
                      </div>
                    )}

                    {/* Действия для СМ по фабричным рекламациям */}
                    {currentComplaint.complaint_type === 'factory' && (
                      <>
                        {(currentComplaint.status === 'factory_approved' || 
                          currentComplaint.status === 'sm_response_overdue' || 
                          currentComplaint.status === 'factory_rejected') && (
                          <div className={`p-4 border-2 rounded-xl mb-3 ${
                            currentComplaint.status === 'factory_rejected'
                              ? 'border-red-300 bg-gradient-to-br from-red-50 to-rose-50'
                              : 'border-blue-300 bg-gradient-to-br from-blue-50 to-cyan-50'
                          }`}>
                            <h4 className="text-sm font-semibold text-gray-900 mb-2 flex items-center">
                              {currentComplaint.status === 'factory_rejected' ? (
                                <>
                                  <svg className="h-5 w-5 mr-2 text-red-600" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                                    <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M18.364 5.636l-12.728 12.728m0-12.728L18.364 18.364" />
                                  </svg>
                                  Ответ на отказ фабрики
                                </>
                              ) : (
                                <>
                                  <svg className="h-5 w-5 mr-2 text-blue-600" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                                    <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M17 20h5v-2a3 3 0 00-5.356-1.857M17 20H7m10 0v-2c0-.656-.126-1.283-.356-1.857M7 20H2v-2a3 3 0 015.356-1.857M7 20v-2c0-.656.126-1.283.356-1.857m0 0a5.002 5.002 0 019.288 0M15 7a3 3 0 11-6 0 3 3 0 016 0zm6 3a2 2 0 11-4 0 2 2 0 014 0zM7 10a2 2 0 11-4 0 2 2 0 014 0z" />
                                  </svg>
                                  Назначение даты готовности
                                </>
                              )}
                            </h4>
                            <p className="text-xs text-gray-700 mb-3">
                              {currentComplaint.status === 'factory_rejected' ? (
                                <>
                                  <span className="text-red-600 font-semibold">Фабрика отклонила рекламацию.</span>
                                  {' '}Подготовьте аргументы и при необходимости вложения, чтобы вернуть заявку на повторное рассмотрение.
                                </>
                              ) : currentComplaint.status === 'sm_response_overdue' ? (
                                <>
                                  <span className="text-red-600 font-semibold">⚠️ СМ просрочил ответ!</span>
                                  {' '}В течение 2 р.д. нужно было озвучить клиенту решение и назначить дату. Назначьте дату готовности — клиенту уйдёт SMS.
                                </>
                              ) : (
                                <>
                                  <span className="text-green-600 font-semibold">✓ Ответ получен от фабрики</span>
                                  {' '}В течение 2 р.д. озвучьте клиенту решение и предварительный срок готовности. Выберите дату — клиенту уйдёт SMS.
                                </>
                              )}
                            </p>

                            {currentComplaint.status !== 'factory_rejected' && (
                              <>
                                {!showForms.clientAgreement ? (
                                  <Button
                                    onClick={() => setShowForms({ ...showForms, clientAgreement: true })}
                                    className="w-full mb-2 bg-gradient-to-r from-green-500 to-emerald-500 text-white"
                                  >
                                    <svg className="h-5 w-5 inline mr-2" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                                      <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M8 7V3m8 4V3m-9 8h10M5 21h14a2 2 0 002-2V7a2 2 0 00-2-2H5a2 2 0 00-2 2v12a2 2 0 002 2z" />
                                    </svg>
                                    Выбор даты
                                  </Button>
                                ) : (
                                  <div className="mb-2 p-3 bg-white border-2 border-green-200 rounded-xl">
                                    <div className="mb-3">
                                      <label className="block text-sm font-medium text-gray-700 mb-2">Дата готовности заказа <span className="text-red-500">*</span></label>
                                      <input
                                        type="date"
                                        value={formData.productionDeadline || ''}
                                        onChange={(e) => setFormData({ ...formData, productionDeadline: e.target.value })}
                                        required
                                        min={new Date().toISOString().split('T')[0]}
                                        className="w-full px-3 py-2 border border-gray-300 rounded-lg focus:ring-2 focus:ring-green-500 focus:border-green-500"
                                      />
                                      <p className="text-xs text-gray-500 mt-1">После подтверждения клиенту будет отправлено SMS с датой готовности</p>
                                    </div>
                                    <div className="flex space-x-2">
                                      <Button
                                        onClick={() => handleAction('agree_client')}
                                        disabled={isProcessing}
                                        className="flex-1 bg-green-600 text-white hover:bg-green-700"
                                      >
                                        Подтвердить
                                      </Button>
                                      <Button
                                        onClick={() => setShowForms({ ...showForms, clientAgreement: false })}
                                        variant="outline"
                                        className="flex-1"
                                      >
                                        Отмена
                                      </Button>
                                    </div>
                                  </div>
                                )}
                              </>
                            )}

                            {!showForms.dispute ? (
                              <Button
                                onClick={() => setShowForms({ ...showForms, dispute: true })}
                                className="w-full bg-gradient-to-r from-red-500 to-rose-500 text-white"
                              >
                                <svg className="h-5 w-5 inline mr-2" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                                  <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M12 9v2m0 4h.01m-6.938 4h13.856c1.54 0 2.502-1.667 1.732-3L13.732 4c-.77-1.333-2.694-1.333-3.464 0L3.34 16c-.77 1.333.192 3 1.732 3z" />
                                </svg>
                                {currentComplaint.status === 'factory_rejected' ? '↺ Вернуть фабрике' : '⚠ Оспорить решение'}
                              </Button>
                            ) : (
                              <div className="mt-3 p-3 bg-white border-2 border-red-200 rounded-xl">
                                <div className="mb-3">
                                  <label className="block text-sm font-medium text-gray-700 mb-2">Аргументы для фабрики <span className="text-red-500">*</span></label>
                                  <textarea
                                    rows={4}
                                    value={formData.disputeArguments || ''}
                                    onChange={(e) => setFormData({ ...formData, disputeArguments: e.target.value })}
                                    required
                                    placeholder="Опишите детали и аргументы, почему решение фабрики нужно пересмотреть..."
                                    className="w-full px-3 py-2 border border-gray-300 rounded-lg focus:ring-2 focus:ring-red-500 focus:border-red-500"
                                  />
                                </div>
                                <div className="flex space-x-2">
                                  <Button
                                    onClick={() => handleAction('dispute_decision')}
                                    disabled={isProcessing}
                                    className="flex-1 bg-red-600 text-white hover:bg-red-700"
                                  >
                                    {currentComplaint.status === 'factory_rejected' ? 'Отправить фабрике' : 'Оспорить решение'}
                                  </Button>
                                  <Button
                                    onClick={() => setShowForms({ ...showForms, dispute: false })}
                                    variant="outline"
                                    className="flex-1"
                                  >
                                    Отмена
                                  </Button>
                                </div>
                              </div>
                            )}
                          </div>
                        )}

                        {currentComplaint.status === 'in_production' && (
                          <div className="p-4 border-2 border-green-200 rounded-xl bg-gradient-to-br from-green-50 to-emerald-50 mb-3">
                            <h4 className="text-sm font-semibold text-gray-900 mb-2 flex items-center">
                              <svg className="h-5 w-5 mr-2 text-green-600" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M9 12l2 2 4-4m6 2a9 9 0 11-18 0 9 9 0 0118 0z" />
                              </svg>
                              Заказ в производстве
                            </h4>
                            <p className="text-xs text-gray-700">
                              Дата готовности назначена, клиенту отправлено SMS. Заказ в производстве. Следите за сроками.
                            </p>
                          </div>
                        )}
                      </>
                    )}
                  </>
                )}

                {/* Действия для ОР */}
                {(user?.role === 'complaint_department' || user?.role === 'admin' || (user?.role === 'leader' || user?.role === 'multi_city_leader' || user?.role === 'group_leader')) && (
                  <>
                    {currentComplaint.complaint_type === 'factory' && 
                     ['sent', 'factory_response_overdue', 'factory_dispute', 'production_review'].includes(currentComplaint.status) && (
                      <div className="p-4 border-2 border-orange-300 rounded-xl bg-gradient-to-br from-orange-50 to-amber-50 mb-3">
                        <h4 className="text-sm font-semibold text-gray-900 mb-2 flex items-center">
                          <svg className="h-5 w-5 mr-2 text-orange-600" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M19.428 15.428a2 2 0 00-1.022-.547l-2.387-.477a6 6 0 00-3.86.517l-.318.158a6 6 0 01-3.86.517L6.05 15.21a2 2 0 00-1.806.547M8 4h8l-1 1v5.172a2 2 0 00.586 1.414l5 5c1.26 1.26.367 3.414-1.415 3.414H4.828c-1.782 0-2.674-2.154-1.414-3.414l5-5A2 2 0 009 10.172V5L8 4z" />
                          </svg>
                          Решение отдела рекламаций
                        </h4>
                        {currentComplaint.status === 'production_review' ? (
                          <p className={`text-xs mb-3 ${
                            currentComplaint.production_review_deadline &&
                            currentComplaint.production_review_deadline < new Date().toISOString().slice(0, 10)
                              ? 'text-red-700 font-semibold' : 'text-gray-700'
                          }`}>
                            На рассмотрении у производства. Срок ответа:{' '}
                            {currentComplaint.production_review_deadline
                              ? new Date(currentComplaint.production_review_deadline).toLocaleDateString('ru-RU')
                              : '—'}
                            . Когда производство ответит — дайте решение по рекламации.
                          </p>
                        ) : (
                          <p className="text-xs text-gray-700 mb-3">
                            Рассмотрите рекламацию и примите решение в течение 2 рабочих дней
                          </p>
                        )}

                        {user?.role === 'complaint_department' && (
                          !showForms.productionReview ? (
                            <Button
                              onClick={() => setShowForms({ ...showForms, productionReview: true })}
                              disabled={isProcessing}
                              variant="outline"
                              className="w-full mb-2 border-amber-400 text-amber-800 hover:bg-amber-50"
                            >
                              {currentComplaint.status === 'production_review'
                                ? 'Перенести срок ответа производства'
                                : 'На рассмотрении у производства'}
                            </Button>
                          ) : (
                            <div className="mb-2 p-3 bg-white border-2 border-amber-200 rounded-xl">
                              <label className="block text-sm font-medium text-gray-700 mb-2">
                                Срок ответа производства <span className="text-red-500">*</span>
                              </label>
                              <input
                                type="date"
                                min={new Date().toISOString().slice(0, 10)}
                                value={formData.productionReviewDeadline || ''}
                                onChange={(e) => setFormData({ ...formData, productionReviewDeadline: e.target.value })}
                                className="w-full px-3 py-2 border border-gray-300 rounded-lg mb-3 focus:outline-none focus:ring-2 focus:ring-amber-500"
                              />
                              <div className="flex space-x-2">
                                <Button
                                  onClick={() => handleAction('production_review')}
                                  disabled={isProcessing}
                                  className="flex-1 bg-amber-500 text-white hover:bg-amber-600"
                                >
                                  Сохранить
                                </Button>
                                <Button
                                  onClick={() => setShowForms({ ...showForms, productionReview: false })}
                                  variant="outline"
                                  className="flex-1"
                                >
                                  Отмена
                                </Button>
                              </div>
                            </div>
                          )
                        )}
                        
                        {!showForms.approve ? (
                          <Button
                            onClick={() => setShowForms({ ...showForms, approve: true })}
                            disabled={isProcessing}
                            className="w-full mb-2 bg-gradient-to-r from-green-500 to-emerald-500 text-white"
                          >
                            <svg className="h-5 w-5 inline mr-2" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M5 13l4 4L19 7" />
                            </svg>
                            ✓ Запуск в производство
                          </Button>
                        ) : (
                          <div className="mb-2 p-3 bg-white border-2 border-green-200 rounded-xl">
                            <div className="mb-3">
                              <label className="block text-sm font-medium text-gray-700 mb-2">Комментарий для сервис-менеджера</label>
                              <textarea
                                rows={3}
                                value={formData.approveComment || ''}
                                onChange={(e) => setFormData({ ...formData, approveComment: e.target.value })}
                                placeholder="Укажите комментарий для сервис-менеджера (необязательно)..."
                                className="w-full px-3 py-2 border border-gray-300 rounded-lg focus:ring-2 focus:ring-green-500 focus:border-green-500"
                              />
                            </div>
                            <div className="flex space-x-2">
                              <Button
                                onClick={() => handleAction('factory_approve')}
                                disabled={isProcessing}
                                className="flex-1 bg-green-600 text-white hover:bg-green-700"
                              >
                                Отправить одобрение
                              </Button>
                              <Button
                                onClick={() => setShowForms({ ...showForms, approve: false })}
                                variant="outline"
                                className="flex-1"
                              >
                                Отмена
                              </Button>
                            </div>
                          </div>
                        )}
                        
                        {!showForms.reject ? (
                          <Button
                            onClick={() => setShowForms({ ...showForms, reject: true })}
                            className="w-full bg-gradient-to-r from-red-500 to-rose-500 text-white"
                          >
                            <svg className="h-5 w-5 inline mr-2" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M6 18L18 6M6 6l12 12" />
                            </svg>
                            ✗ Отказ
                          </Button>
                        ) : (
                          <div className="mt-3 p-3 bg-white border-2 border-red-200 rounded-xl">
                            <div className="mb-3">
                              <label className="block text-sm font-medium text-gray-700 mb-2">Причина отказа <span className="text-red-500">*</span></label>
                              <textarea
                                rows={3}
                                value={formData.rejectReason || ''}
                                onChange={(e) => setFormData({ ...formData, rejectReason: e.target.value })}
                                required
                                placeholder="Укажите причину отказа в рекламации..."
                                className="w-full px-3 py-2 border border-gray-300 rounded-lg focus:ring-2 focus:ring-red-500 focus:border-red-500"
                              />
                            </div>
                            <div className="flex space-x-2">
                              <Button
                                onClick={() => handleAction('factory_reject')}
                                disabled={isProcessing}
                                className="flex-1 bg-red-600 text-white hover:bg-red-700"
                              >
                                Отправить отказ
                              </Button>
                              <Button
                                onClick={() => setShowForms({ ...showForms, reject: false })}
                                variant="outline"
                                className="flex-1"
                              >
                                Отмена
                              </Button>
                            </div>
                          </div>
                        )}

                        {canDoComplaintDeptActions && (!showForms.moscowService ? (
                          <Button
                            onClick={() => setShowForms({ ...showForms, moscowService: true })}
                            className="w-full mt-2 bg-gradient-to-r from-blue-500 to-indigo-500 text-white"
                          >
                            <svg className="h-5 w-5 inline mr-2" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M10.325 4.317c.426-1.756 2.924-1.756 3.35 0a1.724 1.724 0 002.573 1.066c1.543-.94 3.31.826 2.37 2.37a1.724 1.724 0 001.065 2.572c1.756.426 1.756 2.924 0 3.35a1.724 1.724 0 00-1.066 2.573c.94 1.543-.826 3.31-2.37 2.37a1.724 1.724 0 00-2.572 1.065c-.426 1.756-2.924 1.756-3.35 0a1.724 1.724 0 00-2.573-1.066c-1.543.94-3.31-.826-2.37-2.37a1.724 1.724 0 00-1.065-2.572c-1.756-.426-1.756-2.924 0-3.35a1.724 1.724 0 001.066-2.573c-.94-1.543.826-3.31 2.37-2.37.996.608 2.296.07 2.572-1.065z" />
                              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M15 12a3 3 0 11-6 0 3 3 0 016 0z" />
                            </svg>
                            🔧 Сервисная заявка Москва
                          </Button>
                        ) : (
                          <div className="mt-2 p-3 bg-white border-2 border-blue-200 rounded-xl">
                            <p className="text-xs text-gray-700 mb-3">
                              Проблема будет решаться сервисом Москвы — запуск в производство, склад и отгрузка не потребуются.
                            </p>
                            <div className="mb-3">
                              <label className="block text-sm font-medium text-gray-700 mb-2">Срок решения проблемы</label>
                              <input
                                type="date"
                                value={formData.moscowServiceDeadline || ''}
                                onChange={(e) => setFormData({ ...formData, moscowServiceDeadline: e.target.value })}
                                min={new Date().toISOString().split('T')[0]}
                                className="w-full px-3 py-2 border border-gray-300 rounded-lg focus:ring-2 focus:ring-blue-500 focus:border-blue-500"
                              />
                              <p className="text-xs text-gray-500 mt-1">
                                Если не указать дату, срок будет установлен автоматически — 2 недели с этого момента.
                              </p>
                            </div>
                            <div className="flex space-x-2">
                              <Button
                                onClick={() => handleAction('moscow_service')}
                                disabled={isProcessing}
                                className="flex-1 bg-blue-600 text-white hover:bg-blue-700"
                              >
                                Оформить заявку
                              </Button>
                              <Button
                                onClick={() => setShowForms({ ...showForms, moscowService: false })}
                                variant="outline"
                                className="flex-1"
                              >
                                Отмена
                              </Button>
                            </div>
                          </div>
                        ))}
                      </div>
                    )}

                    {/* Сервисная заявка Москва: управление (ОР) */}
                    {canDoComplaintDeptActions && ['moscow_service', 'moscow_service_overdue'].includes(currentComplaint.status) && (
                      <div className={`p-4 border-2 rounded-xl mb-3 ${
                        currentComplaint.status === 'moscow_service_overdue'
                          ? 'border-red-300 bg-gradient-to-br from-red-50 to-rose-50'
                          : 'border-blue-300 bg-gradient-to-br from-blue-50 to-indigo-50'
                      }`}>
                        <h4 className="text-sm font-semibold text-gray-900 mb-2 flex items-center">
                          {currentComplaint.status === 'moscow_service_overdue' ? '🔴' : '🔧'}
                          <span className="ml-2">Сервисная заявка Москва</span>
                        </h4>
                        <p className="text-xs text-gray-700 mb-3">
                          {currentComplaint.status === 'moscow_service_overdue' ? (
                            <>
                              <span className="text-red-600 font-semibold">⚠️ Просрочка сервиса Москва!</span>
                              {' '}Срок решения истёк{currentComplaint.moscow_service_deadline ? ` ${formatDateOnly(currentComplaint.moscow_service_deadline)}` : ''}.
                              Решите проблему или перенесите срок.
                            </>
                          ) : (
                            <>
                              Срок решения проблемы:{' '}
                              <span className="font-bold">{formatDateOnly(currentComplaint.moscow_service_deadline)}</span>
                            </>
                          )}
                        </p>
                        <Button
                          onClick={() => handleAction('moscow_service_resolve')}
                          disabled={isProcessing}
                          className="w-full mb-2 bg-gradient-to-r from-green-500 to-emerald-500 text-white"
                        >
                          <svg className="h-5 w-5 inline mr-2" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M5 13l4 4L19 7" />
                          </svg>
                          ✓ Проблема решена
                        </Button>
                        {!showForms.moscowServiceReschedule ? (
                          <Button
                            onClick={() => setShowForms({ ...showForms, moscowServiceReschedule: true })}
                            variant="outline"
                            className="w-full border-blue-400 text-blue-700 hover:bg-blue-50"
                          >
                            <svg className="h-4 w-4 inline mr-2" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M8 7V3m8 4V3m-9 8h10M5 21h14a2 2 0 002-2V7a2 2 0 00-2-2H5a2 2 0 00-2 2v12a2 2 0 002 2z" />
                            </svg>
                            Перенести срок решения
                          </Button>
                        ) : (
                          <div className="p-3 bg-white border-2 border-blue-200 rounded-xl">
                            <div className="mb-3">
                              <label className="block text-sm font-medium text-gray-700 mb-2">Новый срок решения <span className="text-red-500">*</span></label>
                              <input
                                type="date"
                                value={formData.moscowServiceDeadline || ''}
                                onChange={(e) => setFormData({ ...formData, moscowServiceDeadline: e.target.value })}
                                required
                                min={new Date().toISOString().split('T')[0]}
                                className="w-full px-3 py-2 border border-gray-300 rounded-lg focus:ring-2 focus:ring-blue-500 focus:border-blue-500"
                              />
                            </div>
                            <div className="flex space-x-2">
                              <Button
                                onClick={() => handleAction('moscow_service_reschedule')}
                                disabled={isProcessing}
                                className="flex-1 bg-blue-600 text-white hover:bg-blue-700"
                              >
                                Перенести
                              </Button>
                              <Button
                                onClick={() => setShowForms({ ...showForms, moscowServiceReschedule: false })}
                                variant="outline"
                                className="flex-1"
                              >
                                Отмена
                              </Button>
                            </div>
                          </div>
                        )}
                      </div>
                    )}

                    {/* Кнопка "Заказ на складе, можно забирать" для ОР */}
                    {currentComplaint.complaint_type === 'factory' && 
                     ['in_production', 'factory_approved', 'sm_response_overdue'].includes(currentComplaint.status) && (
                      <Button
                        onClick={() => handleAction('mark_warehouse_or')}
                        disabled={isProcessing}
                        className="w-full bg-gradient-to-r from-green-500 to-emerald-500 text-white"
                      >
                        <svg className="h-5 w-5 inline mr-2" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                          <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M5 8h14M5 8a2 2 0 110-4h14a2 2 0 110 4M5 8v10a2 2 0 002 2h10a2 2 0 002-2V8m-9 4h4" />
                        </svg>
                        Заказ на складе, можно забирать
                      </Button>
                    )}

                    {/* Возврат товара на фабрику (ОР) */}
                    {canDoComplaintDeptActions &&
                     currentComplaint.complaint_type === 'factory' &&
                     !currentComplaint.return_required &&
                     !['closed', 'completed', 'resolved', 'rejected'].includes(currentComplaint.status) && (
                      <div className="p-4 border-2 border-rose-200 rounded-xl bg-rose-50">
                        <label className="flex items-center gap-2 text-sm font-semibold text-gray-900 cursor-pointer select-none">
                          <input
                            type="checkbox"
                            checked={!!showForms.requestReturn}
                            onChange={(e) => setShowForms({ ...showForms, requestReturn: e.target.checked })}
                            className="h-4 w-4 rounded border-gray-300 text-rose-600 focus:ring-rose-500"
                          />
                          Требуется возврат товара
                        </label>
                        {showForms.requestReturn && (
                          <div className="mt-3 space-y-3">
                            <div>
                              <label className="block text-sm font-medium text-gray-700 mb-2">
                                Наименование товара <span className="text-red-500">*</span>
                              </label>
                              <input
                                type="text"
                                value={formData.returnProductName || ''}
                                onChange={(e) => setFormData({ ...formData, returnProductName: e.target.value })}
                                required
                                placeholder="Например: полотно 800x2000, наличники..."
                                className="w-full px-3 py-2 border border-gray-300 rounded-lg focus:outline-none focus:ring-2 focus:ring-rose-500"
                              />
                            </div>
                            <p className="text-xs text-gray-600">
                              Менеджеру рекламации будет поставлена задача отправить товар на фабрику.
                            </p>
                            <Button
                              onClick={() => handleAction('request_return')}
                              disabled={isProcessing}
                              className="w-full bg-gradient-to-r from-rose-500 to-orange-500 text-white"
                            >
                              <svg className="h-5 w-5 inline mr-2" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M16 15v-1a4 4 0 00-4-4H8m0 0l3 3m-3-3l3-3m9 14V5a2 2 0 00-2-2H6a2 2 0 00-2 2v16l4-2 4 2 4-2 4 2z" />
                              </svg>
                              Создать задачу на возврат
                            </Button>
                          </div>
                        )}
                      </div>
                    )}
                  </>
                )}

                {/* Действия для монтажника */}
                {user?.role === 'installer' && currentComplaint.installer_assigned?.id === user.id && (
                  <>
                    {['waiting_installer_date', 'needs_planning', 'installer_not_planned'].includes(currentComplaint.status) && (
                      <div className="p-4 border-2 border-orange-200 rounded-xl bg-orange-50">
                        <h4 className="text-sm font-semibold text-gray-900 mb-3">Назначить дату монтажа</h4>
                        <div className="mb-3">
                          <InstallationWindowInput
                            value={installationWindow}
                            onChange={setInstallationWindow}
                            focusClass="focus:ring-primary-500"
                          />
                        </div>
                        <Button
                          onClick={() => handleAction('plan_installation')}
                          disabled={isProcessing}
                          className="w-full bg-orange-600 text-white hover:bg-orange-700"
                        >
                          <svg className="h-5 w-5 inline mr-2" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M8 7V3m8 4V3m-9 8h10M5 21h14a2 2 0 002-2V7a2 2 0 00-2-2H5a2 2 0 00-2 2v12a2 2 0 002 2z" />
                          </svg>
                          Назначить дату монтажа
                        </Button>
                      </div>
                    )}
                    
                    {/* Перенос даты монтажа */}
                    {currentComplaint.planned_installation_date && 
                     !['under_sm_review', 'completed', 'closed', 'resolved'].includes(currentComplaint.status) && (
                      <>
                        {!showForms.reschedule ? (
                          <Button
                            onClick={() => {
                              setShowForms({ ...showForms, reschedule: true })
                              setInstallationWindow(installationWindowFromDates(
                                currentComplaint.planned_installation_date,
                                currentComplaint.planned_installation_end,
                              ))
                            }}
                            className="w-full bg-yellow-600 text-white hover:bg-yellow-700"
                          >
                            <svg className="h-4 w-4 inline mr-2" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M8 7V3m8 4V3m-9 8h10M5 21h14a2 2 0 002-2V7a2 2 0 00-2-2H5a2 2 0 00-2 2v12a2 2 0 002 2z" />
                            </svg>
                            Перенести дату монтажа
                          </Button>
                        ) : (
                          <div className="p-4 border-2 border-yellow-200 rounded-xl bg-yellow-50">
                            <h4 className="text-sm font-semibold text-gray-900 mb-2">
                              <svg className="inline h-4 w-4 mr-1 text-yellow-600" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M8 7V3m8 4V3m-9 8h10M5 21h14a2 2 0 002-2V7a2 2 0 00-2-2H5a2 2 0 00-2 2v12a2 2 0 002 2z" />
                              </svg>
                              Перенести дату монтажа
                            </h4>
                            <p className="text-xs text-gray-600 mb-3">
                              Текущая дата: <strong>{currentComplaint.installation_window_text || formatInstallationWindow(currentComplaint.planned_installation_date, currentComplaint.planned_installation_end)}</strong>
                            </p>
                            <div className="mb-3">
                              <InstallationWindowInput
                                value={installationWindow}
                                onChange={setInstallationWindow}
                                label="Новая дата и время"
                                focusClass="focus:ring-yellow-500"
                              />
                            </div>
                            <div className="flex space-x-2">
                              <Button
                                onClick={() => handleAction('reschedule_installation')}
                                disabled={isProcessing}
                                className="flex-1 bg-yellow-600 text-white hover:bg-yellow-700"
                              >
                                Перенести дату
                              </Button>
                              <Button
                                onClick={() => setShowForms({ ...showForms, reschedule: false })}
                                variant="outline"
                                className="flex-1"
                              >
                                Отмена
                              </Button>
                            </div>
                          </div>
                        )}
                      </>
                    )}
                    
                    {/* Отметить выполненным */}
                    {!paidWork && ['installation_planned', 'both_planned', 'installer_overdue'].includes(currentComplaint.status) && (
                      <Button
                        onClick={() => handleAction('complete')}
                        disabled={isProcessing}
                        className="w-full bg-gradient-to-r from-green-500 to-emerald-500 text-white"
                      >
                        <svg className="h-5 w-5 inline mr-2" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                          <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M5 13l4 4L19 7" />
                        </svg>
                        ✓ Отметить выполненной
                      </Button>
                    )}

                    {/* Оформить товар на заказ (перезаказ) */}
                    {['installation_planned', 'both_planned'].includes(currentComplaint.status) && (
                      !showForms.requestReorder ? (
                        <Button
                          onClick={() => setShowForms({ ...showForms, requestReorder: true })}
                          disabled={isProcessing}
                          variant="outline"
                          className="w-full border-orange-400 text-orange-700 hover:bg-orange-50"
                        >
                          <svg className="h-5 w-5 inline mr-2" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M9 5H7a2 2 0 00-2 2v12a2 2 0 002 2h10a2 2 0 002-2V7a2 2 0 00-2-2h-2M9 5a2 2 0 002 2h2a2 2 0 002-2M9 5a2 2 0 012-2h2a2 2 0 012 2m-3 7h3m-3 4h3m-6-4h.01M9 16h.01" />
                          </svg>
                          Оформить товар на заказ
                        </Button>
                      ) : (
                        <div className="p-4 border-2 border-orange-200 rounded-xl bg-orange-50">
                          <h4 className="text-sm font-semibold text-gray-900 mb-2">Запрос на перезаказ товара</h4>
                          <p className="text-xs text-gray-700 mb-3">
                            Опишите, какой дополнительный товар необходимо заказать. Рекламация вернётся к сервис-менеджеру для повторной обработки.
                          </p>
                          <textarea
                            value={formData.reorderComment || ''}
                            onChange={(e) => setFormData({ ...formData, reorderComment: e.target.value })}
                            rows={4}
                            placeholder="Например: требуется дозаказать створку 800x2000, фурнитуру и уплотнитель…"
                            className="w-full px-3 py-2 border border-gray-300 rounded-lg focus:outline-none focus:ring-2 focus:ring-orange-500 mb-3"
                          />
                          <div className="flex space-x-2">
                            <Button
                              onClick={() => handleAction('request_reorder')}
                              disabled={isProcessing}
                              className="flex-1 bg-orange-600 text-white hover:bg-orange-700"
                            >
                              Отправить СМ
                            </Button>
                            <Button
                              onClick={() => {
                                setShowForms({ ...showForms, requestReorder: false })
                                setFormData({ ...formData, reorderComment: '' })
                              }}
                              variant="outline"
                              className="flex-1"
                            >
                              Отмена
                            </Button>
                          </div>
                        </div>
                      )
                    )}
                  </>
                )}

                {canOpenPaidWork && !paidWork && (
                  ['under_sm_review', 'completed', 'closed'].includes(currentComplaint.status)
                  || (canManageService(user) && ['installation_planned', 'both_planned', 'installer_overdue'].includes(currentComplaint.status))
                ) && (
                  <Button onClick={() => handleAction('paid_work')} disabled={isProcessing} variant="outline">
                    Акт и оплата работ
                  </Button>
                )}

                {canOpenPaidWork && paidWork && activeWork && (
                  <InstallerWorkPanel
                    key={paidWork.current_visit?.id}
                    inst={paidWork}
                    complaintWork
                    onReschedule={() => {
                      setInstallationWindow(installationWindowFromDates(
                        currentComplaint.planned_installation_date, currentComplaint.planned_installation_end,
                      ))
                      setShowForms((forms) => ({ ...forms, reschedule: true }))
                    }}
                    onRemove={async (fileId, name) => {
                      if (!confirm(`Удалить файл «${name}»?`)) return
                      try {
                        await installationsAPI.deleteFile(fileId)
                        await reloadPaidWork()
                      } catch (error) {
                        alert(getErrorMessage(error, 'Не удалось удалить файл'))
                      }
                    }}
                    onFilesChanged={reloadPaidWork}
                    onChanged={(updated) => {
                      if (updated) setPaidWork(updated)
                      void fetchComplaint(currentComplaint.id)
                    }}
                  />
                )}
                {canOpenPaidWork && paidWork && ['done', 'partially_done'].includes(paidWork.status) && (
                  <PaymentBlock inst={paidWork} onChanged={setPaidWork} />
                )}

                {/* Действия для менеджера */}
                {canDoManagerActions && (
                  <>
                    {(currentComplaint.status === 'new' || !currentComplaint.complaint_type) && (
                      <div className="p-4 border-2 border-yellow-200 rounded-xl bg-yellow-50">
                        <div className="flex items-start">
                          <svg className="h-5 w-5 text-yellow-600 mr-2 flex-shrink-0 mt-0.5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M12 8v4l3 3m6-3a9 9 0 11-18 0 9 9 0 0118 0z" />
                          </svg>
                          <div>
                            <h4 className="text-sm font-semibold text-gray-900 mb-1">Ожидает обработки</h4>
                            <p className="text-xs text-gray-700">
                              Рекламация отправлена сервис-менеджеру на обработку. После того как СМ назначит тип рекламации "Менеджер", вы получите уведомление и сможете оформить заказ в производство.
                            </p>
                          </div>
                        </div>
                      </div>
                    )}

                    {currentComplaint.status === 'in_progress' && currentComplaint.complaint_type === 'manager' && (
                      <div className="p-4 border-2 border-purple-200 rounded-xl bg-gradient-to-br from-purple-50 to-indigo-50 mb-3">
                        <p className="text-xs text-gray-700 flex items-start mb-3">
                          <svg className="inline h-4 w-4 mr-2 text-purple-600 flex-shrink-0 mt-0.5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M13 16h-1v-4h-1m1-4h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z" />
                          </svg>
                          Оформите заказ на производство за счет филиала, затем нажмите кнопку "Заказ в производстве" и укажите предварительную дату готовности.
                        </p>
                        <div className="mb-3">
                          <label className="block text-sm font-medium text-gray-700 mb-2">Предварительная дата готовности <span className="text-red-500">*</span></label>
                          <input
                            type="date"
                            value={formData.productionDeadline || ''}
                            onChange={(e) => setFormData({ ...formData, productionDeadline: e.target.value })}
                            required
                            min={new Date().toISOString().split('T')[0]}
                            className="w-full px-3 py-2 border border-gray-300 rounded-lg focus:outline-none focus:ring-2 focus:ring-purple-500"
                          />
                        </div>
                        <Button
                          onClick={() => handleAction('start_production')}
                          disabled={isProcessing}
                          className="w-full bg-gradient-to-r from-purple-600 to-indigo-600 text-white"
                        >
                          <svg className="h-5 w-5 inline mr-2" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M19.428 15.428a2 2 0 00-1.022-.547l-2.387-.477a6 6 0 00-3.86.517l-.318.158a6 6 0 01-3.86.517L6.05 15.21a2 2 0 00-1.806.547M8 4h8l-1 1v5.172a2 2 0 00.586 1.414l5 5c1.26 1.26.367 3.414-1.415 3.414H4.828c-1.782 0-2.674-2.154-1.414-3.414l5-5A2 2 0 009 10.172V5L8 4z" />
                          </svg>
                          Заказ в производстве
                        </Button>
                      </div>
                    )}

                    {currentComplaint.status === 'in_production' && currentComplaint.complaint_type === 'manager' && (
                      <Button
                        onClick={() => handleAction('mark_warehouse')}
                        disabled={isProcessing}
                        className="w-full bg-green-600 text-white hover:bg-green-700"
                      >
                        <svg className="h-5 w-5 inline mr-2" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                          <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M5 13l4 4L19 7" />
                        </svg>
                        Товар на складе
                      </Button>
                    )}

                    {(currentComplaint.status === 'on_warehouse' || currentComplaint.status === 'installation_planned') && !currentComplaint.planned_shipping_date && (
                      <div className="p-4 border-2 border-blue-200 rounded-xl bg-blue-50">
                        <h4 className="text-sm font-semibold text-gray-900 mb-3">Планирование отгрузки</h4>
                        <div className="mb-3">
                          <label className="block text-sm font-medium text-gray-700 mb-2">Дата отгрузки</label>
                          <input
                            type="date"
                            value={formData.shippingDate || ''}
                            onChange={(e) => setFormData({ ...formData, shippingDate: e.target.value })}
                            required
                            min={new Date().toISOString().split('T')[0]}
                            className="w-full px-3 py-2 border border-gray-300 rounded-lg focus:outline-none focus:ring-2 focus:ring-primary-500"
                          />
                        </div>
                        <Button
                          onClick={() => handleAction('plan_shipping')}
                          disabled={isProcessing}
                          className="w-full bg-blue-600 text-white hover:bg-blue-700"
                        >
                          <svg className="h-5 w-5 inline mr-2" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M8 7V3m8 4V3m-9 8h10M5 21h14a2 2 0 002-2V7a2 2 0 00-2-2H5a2 2 0 00-2 2v12a2 2 0 002 2z" />
                          </svg>
                          Отгрузка запланирована
                        </Button>
                      </div>
                    )}

                    {/* Возврат товара на фабрику: планирование отгрузки */}
                    {currentComplaint.return_required && !currentComplaint.return_planned_date && (
                      <div className="p-4 border-2 border-rose-200 rounded-xl bg-rose-50">
                        <h4 className="text-sm font-semibold text-gray-900 mb-2">Отправить товар на фабрику</h4>
                        <p className="text-xs text-gray-700 mb-3">
                          Отдел рекламаций запросил возврат товара:{' '}
                          <span className="font-semibold">{currentComplaint.return_product_name}</span>.
                          Запланируйте отгрузку — рекламация попадёт в реестр на возврат.
                        </p>
                        <div className="mb-3">
                          <label className="block text-sm font-medium text-gray-700 mb-2">
                            Дата отгрузки возврата <span className="text-red-500">*</span>
                          </label>
                          <input
                            type="date"
                            value={formData.returnDate || ''}
                            onChange={(e) => setFormData({ ...formData, returnDate: e.target.value })}
                            required
                            min={new Date().toISOString().split('T')[0]}
                            className="w-full px-3 py-2 border border-gray-300 rounded-lg focus:outline-none focus:ring-2 focus:ring-rose-500"
                          />
                        </div>
                        <Button
                          onClick={() => handleAction('plan_return_shipping')}
                          disabled={isProcessing}
                          className="w-full bg-gradient-to-r from-rose-500 to-orange-500 text-white"
                        >
                          <svg className="h-5 w-5 inline mr-2" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M8 7V3m8 4V3m-9 8h10M5 21h14a2 2 0 002-2V7a2 2 0 00-2-2H5a2 2 0 00-2 2v12a2 2 0 002 2z" />
                          </svg>
                          Запланировать отгрузку
                        </Button>
                      </div>
                    )}
                  </>
                )}

                {/* Кнопка назад */}
                <Link to={user?.role === 'installer' && scheduleSearch !== null
                  ? { pathname: '/orders/installations/installers', search: scheduleSearch }
                  : user?.role === 'installer' ? '/installer/planning' : '/complaints'}>
                  <Button variant="outline" className="w-full">
                    <svg className="h-5 w-5 inline mr-2" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                      <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M10 19l-7-7m0 0l7-7m-7 7h18" />
                    </svg>
                    {user?.role === 'installer'
                      ? scheduleSearch !== null ? 'Вернуться в график монтажей' : 'Вернуться к задачам'
                      : 'Вернуться к списку'}
                  </Button>
                </Link>
              </div>
            </div>

            {/* Документы */}
            {(currentComplaint.document_package_link || commercialOffers.length > 0 || currentComplaint.commercial_offer_url) && (
              <div className="bg-white/80 backdrop-blur-sm rounded-3xl shadow-2xl p-6 border border-gray-100">
                <h2 className="text-lg font-bold text-gray-900 mb-4">Документы</h2>
                <div className="space-y-2">
                  {currentComplaint.document_package_link && (
                    <button
                      onClick={() => setViewingFile({
                        url: currentComplaint.document_package_link || '',
                        name: 'Пакет документов'
                      })}
                      className="flex items-center text-sm text-primary-600 hover:text-primary-700 p-2 rounded-lg hover:bg-blue-50 transition-colors w-full text-left"
                    >
                      <svg className="h-5 w-5 mr-2" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M5 19a2 2 0 01-2-2V7a2 2 0 012-2h4l2 2h4a2 2 0 012 2v1M5 19h14a2 2 0 002-2v-5a2 2 0 00-2-2H9a2 2 0 00-2 2v5a2 2 0 01-2 2z" />
                      </svg>
                      Пакет документов
                    </button>
                  )}
                  
                  {commercialOffers.map((attachment, index) => (
                    <button
                      key={attachment.id}
                      onClick={() => downloadFile(
                        attachment.file_url || attachment.file || '',
                        attachment.file?.split('/').pop() || `КП-${index + 1}`,
                      )}
                      title="Скачать КП"
                      className="flex items-center text-sm text-primary-600 hover:text-primary-700 p-2 rounded-lg hover:bg-blue-50 transition-colors w-full text-left"
                    >
                      <svg className="h-5 w-5 mr-2" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M4 16v1a3 3 0 003 3h10a3 3 0 003-3v-1m-4-4l-4 4m0 0l-4-4m4 4V4" />
                      </svg>
                      Скачать КП #{index + 1}
                      {attachment.file_size && (
                        <span className="ml-auto text-xs text-gray-500">{attachment.file_size}</span>
                      )}
                    </button>
                  ))}

                  {currentComplaint.commercial_offer_url && (
                    <button
                      onClick={() => downloadFile(currentComplaint.commercial_offer_url || '', 'КП')}
                      title="Скачать КП"
                      className="flex items-center text-sm text-primary-600 hover:text-primary-700 p-2 rounded-lg hover:bg-blue-50 transition-colors w-full text-left"
                    >
                      <svg className="h-5 w-5 mr-2" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M4 16v1a3 3 0 003 3h10a3 3 0 003-3v-1m-4-4l-4 4m0 0l-4-4m4 4V4" />
                      </svg>
                      Скачать КП (старое)
                    </button>
                  )}
                </div>
              </div>
            )}
          </div>
        </div>
      </div>

      {/* Модальное окно для просмотра файлов */}
      <FileViewer
        fileUrl={viewingFile?.url || null}
        fileName={viewingFile?.name}
        onClose={() => setViewingFile(null)}
      />
    </div>
  )
}

export default ComplaintDetail

