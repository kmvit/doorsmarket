import apiClient from './client'

export interface ManagementFilters {
  month_from: string
  month_to: string
  compare_from: string
  level: string
  city: string[]
  salon: string[]
  manager: string[]
}

export type ManagementMetric =
  | 'pipeline_count' | 'pipeline_amount'
  | 'new_count' | 'new_amount' | 'cancelled_pct' | 'measured_pct'
  | 'measurements_count' | 'measurements_amount'
  | 'designers_count' | 'active_designers_count' | 'active_designers_amount'
  | 'new_designers_count' | 'new_designers_amount'

export interface ManagementRow {
  key: number[]
  labels: string[]
  values: Record<ManagementMetric, number | string | null>
  change: Record<ManagementMetric, number | null> | null
}

interface Option {
  id: number
  name: string
}

export interface ManagementReportData {
  options: {
    cities: Option[]
    salons: (Option & { city_id: number })[]
    managers: (Option & { salon_ids: number[] })[]
  }
  totals: ManagementRow[]
  months: { month: string; compare_month: string | null; rows: ManagementRow[] }[]
}

export type ManagementDetailMetric =
  | 'pipeline_count' | 'new_count' | 'designers_count' | 'active_designers_count' | 'new_designers_count'

export interface ManagementDetailSelection {
  metric: ManagementDetailMetric
  group: number[]
  title: string
  subtitle: string
  filters: ManagementFilters
  statusMonthTo: string
  sumMonths: boolean
}

interface ManagementDetailPage {
  count: number
  page_size: number
}

type ManagementDetails = ManagementDetailPage & (
  | { kind: 'orders'; items: { id: number; client_name: string; kp_number: string; created_on: string; status: string; amount: string }[] }
  | { kind: 'designers'; items: { id: number; month?: string; full_name: string; studio: string; created_on: string; orders_count: number | null; orders_amount: string | null }[] }
)

function reportParams(filters: ManagementFilters) {
  const { city, salon, manager, ...period } = filters
  return { ...period, city: city.join(','), salon: salon.join(','), manager: manager.join(',') }
}

export async function getManagementReport(filters: ManagementFilters, signal: AbortSignal) {
  const response = await apiClient.get<ManagementReportData>('/reports/management/', {
    params: reportParams(filters),
    signal,
  })
  return response.data
}

export async function getManagementDetails(selection: ManagementDetailSelection, page: number, signal: AbortSignal) {
  const response = await apiClient.get<ManagementDetails>('/reports/management/', {
    params: {
      ...reportParams(selection.filters), compare_from: '', detail: selection.metric,
      group: selection.group.join(','), page, status_month_to: selection.statusMonthTo,
      sum_months: selection.sumMonths ? '1' : '',
    },
    signal,
  })
  return response.data
}
