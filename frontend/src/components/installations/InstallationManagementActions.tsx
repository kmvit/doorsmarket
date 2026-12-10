import { useState } from 'react'
import { apiErrorText, installationsAPI } from '../../api/installations'
import { formatDate, type Installation } from '../../types/installations'

interface Props {
  installation: Installation
  canRepeat: boolean
  onRepeated: (updated: Installation) => void
  onDeleted: () => void
}

export default function InstallationManagementActions({ installation, canRepeat, onRepeated, onDeleted }: Props) {
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')
  const { id, repeat_requested_at, can_delete } = installation
  const showReceipt = repeat_requested_at && installation.status !== 'partially_done'
  if (!canRepeat && !can_delete && !showReceipt) return null

  const submit = async (action: 'repeat' | 'delete') => {
    if (pending) return
    if (action === 'delete' && !window.confirm(`Удалить монтаж #${id} и его пакет документов? Это действие нельзя отменить.`)) return
    setPending(true)
    setError('')
    try {
      if (action === 'repeat') {
        onRepeated(await installationsAPI.action(id, 'repeat'))
      } else {
        await installationsAPI.delete(id)
        onDeleted()
      }
    } catch (err) {
      setError(apiErrorText(err, action === 'repeat' ? 'Не удалось оформить повторный монтаж' : 'Не удалось удалить монтаж'))
    } finally {
      setPending(false)
    }
  }

  return (
    <div className="mt-2 flex flex-wrap items-center gap-2">
      {canRepeat && <button type="button" disabled={pending} onClick={() => submit('repeat')}
        className="rounded-xl bg-primary-600 px-4 py-2 text-sm font-semibold text-white shadow-sm hover:bg-primary-700 disabled:opacity-50">
        Оформить повторный монтаж
      </button>}
      {showReceipt && <span role="status" className="rounded-lg bg-green-50 px-3 py-2 text-sm font-medium text-green-800">
        Повторный монтаж оформлен · {formatDate(repeat_requested_at)}
      </span>}
      {can_delete && <button type="button" disabled={pending} onClick={() => submit('delete')}
        className="rounded-xl border border-red-300 px-3 py-2 text-sm font-medium text-red-700 hover:bg-red-50 disabled:opacity-50">
        Удалить монтаж
      </button>}
      {error && <p role="alert" className="w-full text-sm text-red-700">{error}</p>}
    </div>
  )
}
