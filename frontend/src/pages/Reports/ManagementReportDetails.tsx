import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { apiErrorText } from '../../api/installations'
import { getManagementDetails, ManagementDetailSelection } from '../../api/managementReport'
import { formatRub } from './DesignerReportFilters'

const dateLabel = (date: string) => date.split('-').reverse().join('.')

function ManagementReportDetails({ selection, onClose }: { selection: ManagementDetailSelection; onClose: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null)
  const [page, setPage] = useState(1)
  const [result, setResult] = useState<Awaited<ReturnType<typeof getManagementDetails>> | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')

  useEffect(() => { dialog.current?.showModal() }, [])

  useEffect(() => {
    const controller = new AbortController()
    setLoading(true)
    setError('')
    getManagementDetails(selection, page, controller.signal)
      .then((data) => { if (!controller.signal.aborted) setResult(data) })
      .catch((err) => { if (!controller.signal.aborted) setError(apiErrorText(err, 'Не удалось загрузить детализацию')) })
      .finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [selection, page])

  return (
    <dialog ref={dialog} onClose={onClose} aria-labelledby="management-details-title"
      className="m-auto max-h-[85dvh] w-[calc(100%-2rem)] max-w-2xl rounded-xl border border-gray-200 bg-white p-0 text-gray-900 shadow-xl backdrop:bg-gray-900/40">
      <header className="sticky top-0 z-10 flex items-start justify-between gap-3 border-b border-gray-200 bg-white p-4">
        <div>
          <h2 id="management-details-title" className="font-semibold">{selection.title}</h2>
          <p className="mt-1 text-sm text-gray-600">{selection.subtitle}</p>
        </div>
        <button type="button" onClick={() => dialog.current?.close()}
          className="shrink-0 rounded-lg border border-gray-200 px-3 py-2 text-sm">Закрыть</button>
      </header>

      {loading && <p role="status" className="p-4 text-sm text-gray-600">Загружаем детализацию…</p>}
      {error && <p role="alert" className="p-4 text-sm text-red-700">{error}</p>}
      {!loading && !error && result && (
        result.items.length === 0
          ? <p className="p-4 text-sm text-gray-600">Записей за этот период нет.</p>
          : <>
            <ul className="divide-y divide-gray-100">
              {result.kind === 'orders' ? result.items.map((order) => (
                <li key={order.id} className="flex flex-wrap items-start justify-between gap-2 px-4 py-3 text-sm">
                  <div className="min-w-0 break-words">
                    <Link to={`/orders/${order.id}`} className="font-medium text-primary-700 hover:underline">
                      Заказ №{order.id}{order.client_name && ` · ${order.client_name}`}
                    </Link>
                    <div className="mt-1 text-gray-600">
                      {dateLabel(order.created_on)} · {order.status}{order.kp_number && ` · КП ${order.kp_number}`}
                    </div>
                  </div>
                  <span className="whitespace-nowrap tabular-nums">{formatRub(order.amount)}</span>
                </li>
              )) : result.items.map((designer) => (
                <li key={`${designer.month ?? ''}-${designer.id}`} className="flex flex-wrap items-start justify-between gap-2 px-4 py-3 text-sm">
                  <div className="min-w-0 break-words">
                    <div className="font-medium">{designer.full_name}</div>
                    <div className="mt-1 text-gray-600">
                      В справочнике с {dateLabel(designer.created_on)}{designer.studio && ` · ${designer.studio}`}
                      {designer.month && ` · Месяц отчёта ${designer.month.split('-').reverse().join('.')}`}
                    </div>
                  </div>
                  {designer.orders_count != null && <div className="whitespace-nowrap tabular-nums">
                    {designer.orders_count} · {formatRub(designer.orders_amount)}
                    <div className="mt-1 text-xs text-gray-600">Новые заказы за период</div>
                  </div>}
                </li>
              ))}
            </ul>
            {result.count > result.page_size && (
              <footer className="flex flex-wrap items-center justify-between gap-2 border-t border-gray-200 p-4 text-sm">
                <button type="button" disabled={page === 1} onClick={() => setPage(page - 1)}
                  className="rounded-lg border border-gray-200 px-3 py-2 disabled:opacity-40">Назад</button>
                <span>{page} из {Math.ceil(result.count / result.page_size)}</span>
                <button type="button" disabled={page * result.page_size >= result.count} onClick={() => setPage(page + 1)}
                  className="rounded-lg border border-gray-200 px-3 py-2 disabled:opacity-40">Далее</button>
              </footer>
            )}
          </>
      )}
    </dialog>
  )
}

export default ManagementReportDetails
