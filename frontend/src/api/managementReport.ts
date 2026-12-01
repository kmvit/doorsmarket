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

export async function getManagementReport(filters: ManagementFilters, signal: AbortSignal) {
  const { city, salon, manager, ...period } = filters
  const response = await apiClient.get<ManagementReportData>('/reports/management/', {
    params: { ...period, city: city.join(','), salon: salon.join(','), manager: manager.join(',') },
    signal,
  })
  return response.data
}
