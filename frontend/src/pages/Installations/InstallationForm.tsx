import { useEffect, useState } from 'react'
import { isAxiosError } from 'axios'
import { Link, Navigate, useLocation, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { installationsAPI, apiErrorText } from '../../api/installations'
import {
  CLOSED_INSTALLATION_STATUSES, InstallationFields, InstallationFile, InstallationFileKind,
  INSTALLATION_FILE_KIND_DISPLAY,
} from '../../types/installations'
import { useAuthStore } from '../../store/authStore'
import FileViewer from '../../components/common/FileViewer'
import PhoneInput from '../../components/common/PhoneInput'

const EMPTY: InstallationFields = {
  address: '',
  is_paid: false,
  work_description: '',
  collection_finish: '',
  planned_delivery_date: null,
  planned_delivery_date_end: null,
  already_on_site: false,
  desired_date_comment: '',
  contact_name: '',
  contact_phone: '',
}

// Файлы при оформлении: обязательные помечаются звёздочкой (бланк — только без замера)
const OPTIONAL_KINDS: InstallationFileKind[] = ['drawings', 'extra', 'photo', 'video']

const uploadFiles = async (
  installationId: number, kind: InstallationFileKind, files: File[],
  onUploaded?: (file: InstallationFile) => void,
): Promise<string[]> => {
  const errors: string[] = []
  for (const file of files) {
    try {
      const uploaded = await installationsAPI.uploadFile(installationId, kind, file)
      onUploaded?.(uploaded)
    } catch (err) {
      errors.push(`«${file.name}»: ${apiErrorText(err, 'Не удалось загрузить файл.')}`)
    }
  }
  return errors
}

const inputClass = 'w-full rounded-lg border-gray-300 shadow-sm text-sm focus:border-primary-500 focus:ring-primary-500'
const additionalInstallationPrompt = 'Монтаж уже создан. Создать ещё один?'
const labelClass = 'block text-sm font-medium text-gray-700 mb-1'

/** Оформление монтажа (/orders/installations/new?order=ID) и правка (/orders/installations/:id/edit) */
const InstallationForm = () => {
  const { id } = useParams()
  const [searchParams] = useSearchParams()
  const { state } = useLocation()
  const navigate = useNavigate()
  const isInstaller = useAuthStore((s) => s.user?.role === 'installer')
  const isEdit = !!id
  const orderId = Number(searchParams.get('order')) || null

  const repeatFrom = Number(searchParams.get('repeat_from')) || undefined
  const [fields, setFields] = useState<InstallationFields>(EMPTY)
  const [address, setAddress] = useState('')
  // При оформлении «оплачен / не оплачен» не выбрано, пока менеджер не ответит
  const [paidAnswer, setPaidAnswer] = useState<'' | 'yes' | 'no'>('')
  const [header, setHeader] = useState<{ order: number; client: string; address: string; count: number } | null>(null)
  const [blankRequired, setBlankRequired] = useState(false)
  const [files, setFiles] = useState<Partial<Record<InstallationFileKind, File[]>>>({})
  const [savedFiles, setSavedFiles] = useState<InstallationFile[]>([])
  const [canEdit, setCanEdit] = useState(false)
  const [fileBusy, setFileBusy] = useState(false)
  const [fileError, setFileError] = useState<string | null>(null)
  const [viewing, setViewing] = useState<InstallationFile | null>(null)
  const [isLoading, setIsLoading] = useState(true)
  const [isSaving, setIsSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    let active = true
    setIsLoading(true)
    setHeader(null)
    setError(null)
    setFiles({})
    setSavedFiles([])
    setCanEdit(false)
    setFileError(state?.uploadError ?? null)
    setViewing(null)
    setPaidAnswer('')
    const load = async () => {
      try {
        if (repeatFrom && !isEdit) return
        if (isEdit) {
          const inst = await installationsAPI.getById(Number(id))
          if (!active) return
          setCanEdit(!isInstaller && !CLOSED_INSTALLATION_STATUSES.includes(inst.status))
          setSavedFiles(inst.files)
          setBlankRequired(Boolean(inst.measurement_blank_required))
          setFields({
            address: inst.address || '',
            is_paid: inst.is_paid,
            work_description: inst.work_description,
            collection_finish: inst.collection_finish,
            planned_delivery_date: inst.planned_delivery_date,
            planned_delivery_date_end: inst.planned_delivery_date_end,
            already_on_site: inst.already_on_site,
            desired_date_comment: inst.desired_date_comment,
            contact_name: inst.contact_name,
            contact_phone: inst.contact_phone,
          })
          setPaidAnswer(inst.is_paid ? 'yes' : 'no')
          setAddress(inst.address || '')
          if (inst.order !== null) {
            setHeader({ order: inst.order, client: inst.client_name, address: inst.address, count: 0 })
          }
        } else if (orderId) {
          const p = await installationsAPI.prefill(orderId)
          if (!active) return
          setFields({ ...EMPTY, address: p.address || '', contact_name: p.contact_name, contact_phone: p.contact_phone })
          setBlankRequired(p.measurement_blank_required)
          setAddress(p.address || '')
          setHeader({ order: p.order, client: p.client_name, address: p.address, count: p.installations_count })
        } else {
          setError('Не выбран заказ')
        }
      } catch (err) {
        if (active) setError(apiErrorText(err, 'Не удалось загрузить данные'))
      } finally {
        if (active) setIsLoading(false)
      }
    }
    load()
    return () => { active = false }
  }, [id, orderId, isEdit, repeatFrom, isInstaller, state])

  const set = <K extends keyof InstallationFields>(key: K, value: InstallationFields[K]) =>
    setFields((f) => ({ ...f, [key]: value }))

  const requiredKinds: InstallationFileKind[] = [
    ...(blankRequired ? ['measurement_blank' as const] : []),
    'final_kp', 'installation_kp',
  ]

  // Файлы копируем сразу: после сброса input.value FileList уже пуст, а
  // функция обновления состояния выполняется позже
  const addFiles = (kind: InstallationFileKind, list: FileList | null) => {
    const added = Array.from(list || [])
    if (!added.length) return
    setFiles((prev) => ({ ...prev, [kind]: [...(prev[kind] || []), ...added] }))
  }
  const removeFile = (kind: InstallationFileKind, index: number) =>
    setFiles((prev) => ({ ...prev, [kind]: (prev[kind] || []).filter((_, i) => i !== index) }))

  const addSavedFiles = async (kind: InstallationFileKind, added: File[]) => {
    if (!canEdit || fileBusy || isSaving || !added.length) return
    setFileBusy(true)
    setFileError(null)
    try {
      const errors = await uploadFiles(Number(id), kind, added, (file) => {
        setSavedFiles((prev) => [...prev, file])
      })
      if (errors.length) setFileError(errors.join(' '))
    } finally {
      setFileBusy(false)
    }
  }

  const removeSavedFile = async (file: InstallationFile) => {
    if (!canEdit || fileBusy || isSaving || !window.confirm(`Удалить файл «${file.name}»?`)) return
    setFileBusy(true)
    setFileError(null)
    try {
      await installationsAPI.deleteFile(file.id)
      setSavedFiles((prev) => prev.filter((item) => item.id !== file.id))
    } catch (err) {
      setFileError(apiErrorText(err, 'Не удалось удалить файл.'))
    } finally {
      setFileBusy(false)
    }
  }

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    if (isSaving || fileBusy || (isEdit && !canEdit)) return
    setError(null)
    if (!paidAnswer) {
      setError('Укажите, оплачен монтаж или нет')
      return
    }
    if (!address.trim()) {
      setError('Укажите адрес монтажа')
      return
    }
    if (!isEdit) {
      const missing = requiredKinds.filter((k) => !files[k]?.length)
      if (missing.length) {
        setError(`Приложите: ${missing.map((k) => INSTALLATION_FILE_KIND_DISPLAY[k]).join(', ')}`)
        return
      }
    }
    const payload = { ...fields, address: address.trim(), is_paid: paidAnswer === 'yes' }
    setIsSaving(true)
    try {
      if (isEdit) {
        const inst = await installationsAPI.update(Number(id), payload)
        navigate(`/orders/installations/${inst.id}`, { replace: true })
      } else if (orderId) {
        const hasInstallation = Boolean(header?.count)
        if (hasInstallation && !window.confirm(additionalInstallationPrompt)) return
        const { video = [], ...documents } = files
        const inst = await installationsAPI.create(orderId, payload, documents, hasInstallation).catch((err: unknown) => {
          if (!isAxiosError(err) || err.response?.status !== 409 ||
              err.response.data?.code !== 'installation_already_exists') throw err
          // Монтаж мог появиться, пока форма оставалась открытой.
          if (!window.confirm(additionalInstallationPrompt)) return null
          return installationsAPI.create(orderId, payload, documents, true)
        })
        if (!inst) return
        const errors = await uploadFiles(inst.id, 'video', video)
        const detailUrl = `/orders/installations/${inst.id}`
        if (errors.length) {
          navigate(`${detailUrl}/edit`, {
            replace: true,
            state: { uploadError: `Монтаж №${inst.id} создан. ${errors.join(' ')} Повторите загрузку в разделе «Видео».` },
          })
        } else {
          navigate(detailUrl, { replace: true })
        }
      }
    } catch (err) {
      setError(apiErrorText(err, 'Не удалось сохранить монтаж'))
    } finally {
      setIsSaving(false)
    }
  }

  if (repeatFrom && !isEdit) return <Navigate to={`/orders/installations/${repeatFrom}`} replace />

  if (isLoading) {
    return (
      <div className="flex justify-center items-center h-48">
        <div className="animate-spin rounded-full h-10 w-10 border-b-2 border-primary-600" />
      </div>
    )
  }

  const renderKind = (kind: InstallationFileKind, required: boolean) => (
    <div key={kind} className="py-2">
      <div className="flex items-center justify-between gap-2">
        <span className="text-sm text-gray-700">
          {INSTALLATION_FILE_KIND_DISPLAY[kind]}
          {required && <span className="text-red-500"> *</span>}
        </span>
        {(!isEdit || canEdit) && <label className="text-sm text-primary-600 hover:underline cursor-pointer whitespace-nowrap">
          + Добавить
          <input
            type="file"
            multiple
            className="hidden"
            disabled={fileBusy || isSaving}
            accept={kind === 'photo' ? 'image/*' : kind === 'video' ? 'video/*' : undefined}
            onChange={(e) => {
              if (isEdit) void addSavedFiles(kind, Array.from(e.target.files || []))
              else addFiles(kind, e.target.files)
              e.target.value = ''
            }}
          />
        </label>}
      </div>
      {savedFiles.filter((file) => file.kind === kind).map((file) => (
        <div key={file.id} className="flex items-center gap-2 text-sm mt-1">
          <button type="button" onClick={() => setViewing(file)} disabled={!file.file_url}
            className="text-primary-600 hover:underline truncate text-left flex-1">
            {file.name}
          </button>
          {canEdit && (
            <button type="button" onClick={() => void removeSavedFile(file)} disabled={fileBusy || isSaving}
              className="text-xs text-red-500 hover:underline disabled:opacity-50">
              Удалить
            </button>
          )}
        </div>
      ))}
      {(files[kind] || []).map((f, i) => (
        <div key={i} className="flex items-center gap-2 text-xs text-gray-600 mt-1">
          <span className="truncate flex-1">{f.name}</span>
          <button type="button" onClick={() => window.open(URL.createObjectURL(f), '_blank', 'noopener,noreferrer')}
            className="text-primary-600 hover:underline whitespace-nowrap">
            посмотреть
          </button>
          <button type="button" onClick={() => removeFile(kind, i)} disabled={isSaving}
            className="text-red-500 hover:underline disabled:opacity-50">
            убрать
          </button>
        </div>
      ))}
    </div>
  )

  return (
    <div className="container mx-auto px-4 py-6 max-w-3xl">
      <h1 className="text-2xl font-bold text-gray-900 mb-1">{isEdit ? `Монтаж #${id}` : 'Оформить монтаж'}</h1>
      {header && (
        <p className="text-sm text-gray-500 mb-6">
          Заказ <Link to={`/orders/${header.order}`} className="text-primary-600 hover:underline">#{header.order}</Link>
          {' · '}{header.client}
        </p>
      )}
      {!isEdit && header && header.count > 0 && (
        <div className="mb-4 rounded-xl border border-amber-200 bg-amber-50 px-4 py-2 text-sm text-amber-800">
          По этому заказу уже оформлено монтажей: {header.count}.
        </div>
      )}

      {error && (
        <div className="bg-red-50 border border-red-200 text-red-700 px-4 py-3 rounded-xl mb-4">{error}</div>
      )}

      {(header || isEdit) && (
        <form onSubmit={handleSubmit} className="space-y-4">
          <div className="bg-white rounded-xl shadow-sm border border-gray-200 p-4 space-y-4">
            <div>
              <label className={labelClass}>Адрес монтажа <span className="text-red-500">*</span></label>
              <input required type="text" value={address}
                onChange={(e) => { setAddress(e.target.value); set('address', e.target.value) }} className={inputClass} />
            </div>
            <div>
              <span className={labelClass}>Монтаж оплачен? <span className="text-red-500">*</span></span>
              <div className="flex gap-2">
                {([['yes', 'Оплачен'], ['no', 'Не оплачен']] as const).map(([value, label]) => (
                  <button
                    key={value}
                    type="button"
                    onClick={() => setPaidAnswer(value)}
                    className={`px-4 py-2 text-sm rounded-lg border transition-all ${
                      paidAnswer === value
                        ? 'bg-primary-600 border-primary-600 text-white'
                        : 'bg-white border-gray-300 text-gray-700 hover:border-primary-400'
                    }`}
                  >
                    {label}
                  </button>
                ))}
              </div>
            </div>
            <div>
              <label className={labelClass}>Что нужно смонтировать <span className="text-red-500">*</span></label>
              <textarea
                required
                rows={3}
                value={fields.work_description}
                onChange={(e) => set('work_description', e.target.value)}
                className={inputClass}
              />
            </div>
            <div>
              <label className={labelClass}>Коллекция, покрытие <span className="text-red-500">*</span></label>
              <input
                required
                type="text"
                value={fields.collection_finish}
                onChange={(e) => set('collection_finish', e.target.value)}
                className={inputClass}
              />
            </div>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
              <div>
                <label className={labelClass}>Доставка с {!fields.already_on_site && <span className="text-red-500">*</span>}</label>
                <input
                  required={!fields.already_on_site}
                  disabled={fields.already_on_site}
                  type="date"
                  value={fields.planned_delivery_date || ''}
                  onChange={(e) => setFields((current) => ({
                    ...current,
                    planned_delivery_date: e.target.value || null,
                    planned_delivery_date_end: current.planned_delivery_date_end && e.target.value
                      && current.planned_delivery_date_end < e.target.value ? null : current.planned_delivery_date_end,
                  }))}
                  className={`${inputClass} disabled:bg-gray-100 disabled:text-gray-400`}
                />
                {!fields.already_on_site && (
                  <div className="mt-3">
                    <label className={labelClass}>Доставка по <span className="text-gray-400">(необязательно)</span></label>
                    <input
                      type="date"
                      min={fields.planned_delivery_date || undefined}
                      disabled={!fields.planned_delivery_date}
                      value={fields.planned_delivery_date_end || ''}
                      onChange={(e) => set('planned_delivery_date_end', e.target.value || null)}
                      className={`${inputClass} disabled:bg-gray-100 disabled:text-gray-400`}
                    />
                  </div>
                )}
                <label className="mt-2 flex items-center gap-2 text-sm text-gray-700">
                  <input
                    type="checkbox"
                    checked={fields.already_on_site}
                    onChange={(e) => setFields((current) => ({
                      ...current,
                      already_on_site: e.target.checked,
                      planned_delivery_date: e.target.checked ? null : current.planned_delivery_date,
                      planned_delivery_date_end: e.target.checked ? null : current.planned_delivery_date_end,
                    }))}
                    className="rounded border-gray-300 text-primary-600 focus:ring-primary-500"
                  />
                  Заказ уже на объекте
                </label>
              </div>
            </div>
            <div>
              <label className={labelClass}>Желаемая дата монтажа и прочие комментарии</label>
              <textarea
                rows={2}
                value={fields.desired_date_comment}
                onChange={(e) => set('desired_date_comment', e.target.value)}
                className={inputClass}
              />
            </div>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
              <div>
                <label className={labelClass}>Контактное лицо</label>
                <input
                  type="text"
                  value={fields.contact_name}
                  onChange={(e) => set('contact_name', e.target.value)}
                  className={inputClass}
                />
              </div>
              <div>
                <label className={labelClass}>Телефон контактного лица</label>
                <PhoneInput value={fields.contact_phone} onChange={(v) => set('contact_phone', v)} className={inputClass} />
              </div>
            </div>
          </div>

          {(!isEdit || header) && (
            <div className="bg-white rounded-xl shadow-sm border border-gray-200 p-4">
              <h2 className="text-sm font-semibold text-gray-700 uppercase tracking-wider mb-1">Пакет документов</h2>
              {isEdit ? (
                <p className="text-xs text-gray-500 mb-2">Добавление и удаление файлов сохраняются сразу.</p>
              ) : !blankRequired && (
                <p className="text-xs text-gray-500 mb-2">
                  Бланк выполненного замера и КП заказа попадут в пакет сами.
                </p>
              )}
              {fileBusy && <p role="status" className="text-sm text-gray-600">Обновляем вложения…</p>}
              {fileError && <p role="alert" className="text-sm text-red-700">{fileError}</p>}
              <div className="divide-y divide-gray-100">
                {requiredKinds.map((k) => renderKind(k, true))}
                {isEdit && !blankRequired && renderKind('measurement_blank', false)}
                {OPTIONAL_KINDS.map((k) => renderKind(k, false))}
              </div>
            </div>
          )}

          <div className="flex gap-3 justify-end">
            <button
              type="button"
              onClick={() => isEdit ? navigate(`/orders/installations/${id}`, { replace: true }) : navigate(-1)}
              disabled={isSaving || fileBusy}
              className="px-4 py-2 text-sm rounded-xl border border-gray-300 text-gray-700 hover:bg-gray-50"
            >
              Отмена
            </button>
            <button
              type="submit"
              disabled={isSaving || fileBusy || (isEdit && !canEdit)}
              className="px-5 py-2 text-sm font-medium text-white rounded-xl bg-gradient-to-r from-primary-600 to-cyan-600 hover:from-primary-700 hover:to-cyan-700 shadow-md disabled:opacity-50"
            >
              {isSaving ? 'Сохранение…' : isEdit ? 'Сохранить' : 'Оформить монтаж'}
            </button>
          </div>
        </form>
      )}
      {viewing?.file_url && (
        <FileViewer fileUrl={viewing.file_url} fileName={viewing.name} onClose={() => setViewing(null)} />
      )}
    </div>
  )
}

export default InstallationForm
