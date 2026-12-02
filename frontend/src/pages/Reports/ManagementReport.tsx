import { Fragment, useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import {
  getManagementReport, ManagementDetailMetric, ManagementDetailSelection, ManagementFilters,
  ManagementMetric, ManagementReportData, ManagementRow,
} from '../../api/managementReport'
import { apiErrorText } from '../../api/installations'
import MultiSelect from '../../components/common/MultiSelect'
import { useAuthStore } from '../../store/authStore'
import ManagementReportDetails from './ManagementReportDetails'

const LEVELS = [
  ['month', 'По месяцам'],
  ['city', 'До городов'],
  ['salon', 'До салонов'],
  ['manager', 'До менеджеров'],
]
const HEADERS: { label: string; columns: [ManagementMetric, string][] }[] = [
  { label: 'Наработки до оплаты на дату отчёта', columns: [['pipeline_count', 'Кол-во'], ['pipeline_amount', 'Сумма, ₽']] },
  { label: 'Новые наработки за период', columns: [
    ['new_count', 'Кол-во'], ['new_amount', 'Сумма, ₽'],
    ['cancelled_pct', 'Неактуальные, %'], ['measured_pct', 'С замером, %'],
  ] },
  { label: 'Выполненные замеры', columns: [['measurements_count', 'Кол-во'], ['measurements_amount', 'Сумма заказов, ₽']] },
  { label: 'Дизайнеры всего, накопительно', columns: [['designers_count', 'Кол-во']] },
  { label: 'Дизайнеры с новыми заказами', columns: [['active_designers_count', 'Кол-во'], ['active_designers_amount', 'Сумма заказов, ₽']] },
  { label: 'Новые дизайнеры', columns: [['new_designers_count', 'Кол-во'], ['new_designers_amount', 'Сумма заказов, ₽']] },
]
const COLUMNS = HEADERS.flatMap(({ columns }) => columns)
const DRILL_TITLES: Record<ManagementDetailMetric, string> = {
  pipeline_count: 'Наработки до оплаты',
  new_count: 'Новые наработки',
  designers_count: 'Дизайнеры на конец периода',
  active_designers_count: 'Дизайнеры с новыми заказами',
  new_designers_count: 'Новые дизайнеры',
}

function supportsDetails(key: ManagementMetric): key is ManagementDetailMetric {
  return Object.prototype.hasOwnProperty.call(DRILL_TITLES, key)
}
const MONTH_FORMAT = new Intl.DateTimeFormat('ru-RU', { month: 'long', year: 'numeric', timeZone: 'UTC' })
const NUMBER_FORMAT = new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 2 })
const CHANGE_FORMAT = new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 2, signDisplay: 'exceptZero' })
const INPUT = 'mt-1 block min-w-0 w-full rounded-lg border border-gray-300 bg-white px-2 py-2 text-sm'
const FILTER = 'mt-1 w-full rounded-lg border-gray-300 px-2 py-2 text-sm'
const monthLabel = (month: string) => MONTH_FORMAT.format(new Date(`${month}-01T00:00:00Z`))
const option = (item: { id: number; name: string }) => ({ value: String(item.id), label: item.name })

function defaultFilters(): ManagementFilters {
  const now = new Date()
  const year = now.getFullYear()
  return {
    month_from: `${year}-01`,
    month_to: `${year}-${String(now.getMonth() + 1).padStart(2, '0')}`,
    compare_from: '', level: 'month', city: [], salon: [], manager: [],
  }
}

interface ReportRowsProps {
  rows: ManagementRow[]
  label: string
  compare?: string
  onDetails: (metric: ManagementDetailMetric, row: ManagementRow) => void
}

function ReportRows({ rows, label, compare, onDetails }: ReportRowsProps) {
  return rows.map((row) => {
    const depth = row.key.length
    const comparison = depth === 0 && compare
    return (
      <tr key={row.key.join('/')} className={depth === 0 ? 'bg-primary-50 font-semibold' : 'bg-white'}>
        <th scope="row" className="sticky left-0 bg-inherit px-3 py-2 text-left whitespace-nowrap border-r border-gray-200"
          style={{ paddingLeft: 12 + depth * 16 }}>
          <span className="block max-w-40 whitespace-normal break-words">{depth ? row.labels[depth - 1] : label}</span>
          {comparison && <div className="max-w-40 whitespace-normal text-xs font-normal text-gray-600">База · {comparison}</div>}
        </th>
        {COLUMNS.map(([key]) => {
          const value = row.values[key]
          const change = row.change?.[key]
          const displayValue = value == null ? '—' : NUMBER_FORMAT.format(Number(value))
          return (
            <td key={key} className="px-3 py-2 text-right whitespace-nowrap tabular-nums">
              {supportsDetails(key) && typeof value === 'number' && value > 0 ? (
                <button type="button" onClick={() => onDetails(key, row)}
                  aria-label={`${DRILL_TITLES[key]}, ${label}, ${row.labels.join(', ') || 'все доступные группы'}, ${displayValue}`}
                  className="min-h-6 text-primary-700 underline underline-offset-2 hover:text-primary-900">
                  {displayValue}
                </button>
              ) : displayValue}
              {row.change && (
                <div className="text-xs font-normal text-gray-600">
                  {change == null ? '—' : `${CHANGE_FORMAT.format(change)}%`}
                </div>
              )}
            </td>
          )
        })}
      </tr>
    )
  })
}

function ManagementReport() {
  const role = useAuthStore((state) => state.user?.role)
  const allowed = role != null && ['admin', 'leader', 'multi_city_leader', 'group_leader', 'manager'].includes(role)
  const [filters, setFilters] = useState(defaultFilters)
  const [submitted, setSubmitted] = useState(filters)
  const [report, setReport] = useState<ManagementReportData | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [details, setDetails] = useState<ManagementDetailSelection | null>(null)

  useEffect(() => {
    if (!allowed) return
    const controller = new AbortController()
    setLoading(true)
    setError('')
    getManagementReport(submitted, controller.signal)
      .then((data) => { if (!controller.signal.aborted) setReport(data) })
      .catch((err) => { if (!controller.signal.aborted) setError(apiErrorText(err, 'Не удалось построить отчёт')) })
      .finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [allowed, submitted])

  if (!allowed) return <div className="container mx-auto px-4 py-6">Отчёт вам недоступен.</div>

  const cities = report?.options.cities ?? []
  const salons = (report?.options.salons ?? []).filter((salon) =>
    !filters.city.length || filters.city.includes(String(salon.city_id)))
  const shownSalonIds = new Set(salons.filter((salon) =>
    !filters.salon.length || filters.salon.includes(String(salon.id))).map((salon) => salon.id))
  const managers = (report?.options.managers ?? []).filter((manager) =>
    manager.salon_ids.some((id) => shownSalonIds.has(id)))
  const firstComparison = report?.months[0]?.compare_month
  const lastComparison = report?.months[report.months.length - 1]?.compare_month
  const comparisonLabel = firstComparison && lastComparison
    ? firstComparison === lastComparison ? monthLabel(firstComparison) : `${monthLabel(firstComparison)} – ${monthLabel(lastComparison)}`
    : undefined

  const clearComparison = () => {
    setFilters((current) => ({ ...current, compare_from: '' }))
    setSubmitted((current) => current.compare_from ? { ...current, compare_from: '' } : current)
  }

  const openDetails = (metric: ManagementDetailMetric, row: ManagementRow, month?: string) => {
    const from = month ?? submitted.month_from
    const to = month ?? submitted.month_to
    const period = from === to ? monthLabel(from) : `${monthLabel(from)} – ${monthLabel(to)}`
    setDetails({
      metric,
      group: row.key,
      title: DRILL_TITLES[metric],
      subtitle: [period, ...row.labels].join(' · '),
      filters: { ...submitted, month_from: from, month_to: to },
      statusMonthTo: submitted.month_to,
      sumMonths: month == null,
    })
  }

  return (
    <main className="container mx-auto max-w-screen-2xl px-4 py-6">
      <Link to="/orders/reports" className="text-sm text-primary-600 hover:underline">← Отчёты</Link>
      <h1 className="mt-3 mb-5 text-2xl font-bold text-gray-900">Наработки, замеры и дизайнеры</h1>

      <form className="mb-4 grid grid-cols-2 items-end gap-3 rounded-xl border border-gray-200 bg-white p-4 shadow-sm md:grid-cols-4"
        onSubmit={(event) => { event.preventDefault(); setSubmitted({ ...filters }) }}>
        {([
          ['month_from', 'Первый месяц'],
          ['month_to', 'Последний месяц'],
        ] as const).map(([key, label]) => (
          <label key={key} className="min-w-0 text-xs font-medium text-gray-700">
            {label}
            <input type="month" className={INPUT} value={filters[key]} required
              placeholder="ГГГГ-ММ" pattern="[0-9]{4}-[0-9]{2}"
              onChange={(e) => setFilters({ ...filters, [key]: e.target.value })} />
          </label>
        ))}
        <div className="col-span-2 min-w-0 text-xs font-medium text-gray-700 md:col-span-1">
          <div className="flex items-baseline justify-between gap-2">
            <label htmlFor="management-report-comparison">Первый месяц сравнения</label>
            {(filters.compare_from || submitted.compare_from) && (
              <button type="button" aria-label="Сбросить сравнение" onClick={clearComparison}
                className="min-h-8 shrink-0 text-primary-700 hover:underline">
                Сбросить
              </button>
            )}
          </div>
          <input id="management-report-comparison" type="month" className={INPUT} value={filters.compare_from}
            placeholder="ГГГГ-ММ" pattern="[0-9]{4}-[0-9]{2}"
            onChange={(e) => {
              const month = e.target.value
              if (month) setFilters((current) => ({ ...current, compare_from: month }))
              else clearComparison()
            }} />
        </div>
        <label className="col-span-2 min-w-0 text-xs font-medium text-gray-700 md:col-span-1">
          Детализация
          <select className={INPUT} value={filters.level} onChange={(e) => setFilters({ ...filters, level: e.target.value })}>
            {LEVELS.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select>
        </label>
        <div className="min-w-0 text-xs font-medium text-gray-700" role="group" aria-label="Города">
          Города
          <MultiSelect options={cities.map(option)} value={filters.city} placeholder="Все города" className={FILTER}
            onChange={(city) => setFilters({ ...filters, city, salon: [], manager: [] })} />
        </div>
        <div className="min-w-0 text-xs font-medium text-gray-700" role="group" aria-label="Салоны">
          Салоны
          <MultiSelect options={salons.map(option)} value={filters.salon} placeholder="Все салоны" className={FILTER}
            onChange={(salon) => setFilters({ ...filters, salon, manager: [] })} />
        </div>
        <div className="min-w-0 text-xs font-medium text-gray-700" role="group" aria-label="Менеджеры">
          Менеджеры
          <MultiSelect options={managers.map(option)} value={filters.manager} placeholder="Все менеджеры" className={FILTER}
            onChange={(manager) => setFilters({ ...filters, manager })} />
        </div>
        <button type="submit" disabled={loading}
          className="justify-self-start rounded-lg bg-primary-600 px-4 py-2 text-sm font-medium text-white hover:bg-primary-700 disabled:opacity-60">
          Построить
        </button>
      </form>

      {loading && <p role="status" className="mb-4 text-sm text-gray-600">Загружаем отчёт…</p>}
      {error && <p role="alert" className="mb-4 rounded-xl bg-red-50 px-4 py-3 text-sm text-red-700">{error}</p>}
      {report && !loading && !error && (
        <>
          <p className="mb-2 text-sm text-gray-600">Нажмите на подчёркнутое число, чтобы открыть список заказов или дизайнеров.</p>
          <div className="overflow-x-auto rounded-xl border border-gray-200 bg-white shadow-sm" tabIndex={0}
            role="region" aria-label="Помесячный отчёт по наработкам, замерам и дизайнерам">
            <table className="min-w-full text-sm text-gray-900">
              <thead className="bg-gray-50 text-xs text-gray-700">
                <tr className="divide-x divide-gray-200 border-b border-gray-200">
                  <th rowSpan={2} scope="col" className="sticky left-0 bg-gray-50 px-3 py-2 text-left min-w-48">Период</th>
                  {HEADERS.map(({ label, columns }) => (
                    <th key={label} colSpan={columns.length} scope="colgroup" className="px-3 py-2 text-center">{label}</th>
                  ))}
                </tr>
                <tr className="divide-x divide-gray-200">
                  {COLUMNS.map(([key, label]) => <th key={key} scope="col" className="px-3 py-2 text-right whitespace-nowrap">{label}</th>)}
                </tr>
              </thead>
              <tbody className="divide-y divide-gray-100">
                <ReportRows rows={report.totals} label="Итого" compare={comparisonLabel} onDetails={openDetails} />
                {report.months.map(({ month, compare_month, rows }) => (
                  <Fragment key={month}>
                    <ReportRows rows={rows} label={monthLabel(month)} compare={compare_month ? monthLabel(compare_month) : undefined}
                      onDetails={(metric, row) => openDetails(metric, row, month)} />
                  </Fragment>
                ))}
              </tbody>
            </table>
          </div>
          <details className="mt-4 text-sm text-gray-600">
            <summary className="cursor-pointer font-medium">Как считаются показатели</summary>
            <ul className="mt-2 list-disc space-y-1 pl-5">
              <li>Наработки до оплаты считаются по текущим статусам. В строке месяца учитываются заказы, созданные до конца этого месяца включительно. В итоге учитываются заказы, созданные до конца выбранного периода включительно.</li>
              <li>Новые наработки группируются по дате создания заказа. Доля неактуальных — количество этих заказов, неактуальных на дату формирования отчёта, делённое на количество созданных заказов. Итог рассчитывается по всем заказам выбранного периода.</li>
              <li>Суммы и принадлежность заказов берутся из текущих карточек.</li>
              <li>Доли неактуальных и заказов с замером считаются от новых заказов. Повторные выполненные замеры входят в количество замеров, сумма каждого заказа учитывается один раз за период.</li>
              <li>Дизайнеры всего — уникальные карточки к концу каждого месяца, включая заведённые до начала выбранного периода. На уровне салона и менеджера учитываются карточки, заведённые в этой группе или связанные с её заказами.</li>
              <li>Итого в колонке «Дизайнеры всего» — сумма месячных значений. В расшифровке один дизайнер может присутствовать в нескольких месяцах.</li>
              <li>Сравнение сопоставляет месяцы по порядку. Для итога берётся период той же длины. Нижняя строка в ячейке показывает изменение в процентах. Прочерк означает, что изменение не рассчитывается.</li>
            </ul>
          </details>
        </>
      )}
      {details && <ManagementReportDetails selection={details} onClose={() => setDetails(null)} />}
    </main>
  )
}

export default ManagementReport
