/** 测土样管批量交割专用接口封装：业务拒绝以 200 + ok:false 返回，这里统一抛出可读错误。 */
import { fetchJson, request } from './client'

export type TubeRow = {
  id: number
  position: number
  tube_no: string
  physical_id: string
  condition: string
  status: string
  result?: {
    nutrients?: Record<string, { raw: unknown; numeric: number | null }>
    text?: string | null
  } | null
  result_ready?: boolean
  accepted_by?: string | null
  opened_by?: string | null
  confirmed_by?: string | null
  history?: Array<{ at: string; action: string; actor: string; detail?: string }>
  [key: string]: unknown
}

export type PointState = {
  position: number
  code: string
  status_label: string
  reason: string
  next_action: string
  tube: TubeRow | null
  candidate_count: number
}

export type Readiness = {
  required_points: number
  points: PointState[]
  missing: Array<{ position: number; code: string; label: string; reason: string; next_action: string }>
  adoptable: boolean
  ready_to_adopt: boolean
  authorized: boolean
  adoption_receipt_no: string | null
  accepted_points: number
  tested_points: number
  tube_records: number
}

export type BatchDetail = {
  id: number
  batch_no: string
  list_no: string
  field_id: string
  field_name?: string
  group_key: string
  group_code?: string
  soil_id?: number | null
  soil_code?: string | null
  sampling_leader: string
  sampling_date: string
  required_points: number
  status: string
  note?: string
  tubes: TubeRow[]
  replenishments: Array<Record<string, unknown>>
  adoptions: Array<Record<string, unknown>>
  readiness: Readiness
}

export type BatchSummary = {
  id: number
  交割单号: string
  接收清单号: string
  田块编号: string
  采样组编号: string
  关联测土配方: string
  采样负责人: string
  采样日期: string
  应采点数: number
  已签收数: number
  已出值数: number
  整组状态: string
  status: string
  pending: boolean
  abnormal: boolean
}

export type Receipt = {
  receipt_no: string
  seq: number
  at: string
  action: string
  actor: string
  ok: boolean
  code: string
  message: string
  continuable: boolean
}

export type TubeEnvelope = {
  ok: boolean
  code?: string
  message: string
  receipt?: Receipt
  tube?: TubeRow
  batch?: BatchDetail
  group?: Readiness
  replayed?: boolean
}

export type BatchEnvelope = {
  ok: boolean
  code?: string
  message: string
  receipt?: Receipt
  batch: BatchDetail
  batch_summary?: BatchSummary
  accepted_tube_ids?: number[]
  skipped?: Array<{ tube_id: number; tube_no: string; status: string }>
  replayed?: boolean
}

export type AdoptEnvelope = {
  ok: boolean
  code: string
  message: string
  receipt?: Receipt
  adoption?: Record<string, unknown>
  adoption_attempt?: Record<string, unknown>
  group?: Readiness
  batch?: BatchDetail
  soil?: Record<string, unknown>
  combined?: Record<string, { numeric: number | null; text: string; points: number }>
  already_adopted?: boolean
  replayed?: boolean
}

async function send<T>(path: string, body?: unknown): Promise<T> {
  const response = await request(path, body === undefined ? undefined : {
    method: 'POST',
    body: JSON.stringify(body),
  })
  const text = await response.text()
  const data = text ? (JSON.parse(text) as Record<string, unknown>) : {}
  if (!response.ok) {
    throw new Error(String(data.message ?? `接口返回 ${response.status}`))
  }
  if (data.ok === false) {
    throw new Error(String(data.message ?? '业务校验未通过'))
  }
  return data as T
}

export const tubeApi = {
  listBatches: () => fetchJson<{ items: BatchSummary[]; total: number }>('/api/soil-tube/batches?size=200'),
  getBatch: (id: number) => fetchJson<{ ok: boolean; batch: BatchDetail }>(`/api/soil-tube/batches/${id}`),
  getEvents: (batchId: number) =>
    fetchJson<{ items: Array<Record<string, unknown>>; total: number; seq: number }>(
      `/api/soil-tube/events?batch_id=${batchId}&limit=200`,
    ),
  createBatch: (body: Record<string, unknown>) => send<BatchEnvelope>('/api/soil-tube/batches', body),
  accept: (batchId: number, body: Record<string, unknown>) =>
    send<BatchEnvelope>(`/api/soil-tube/batches/${batchId}/accept`, body),
  acceptTube: (tubeId: number, body: Record<string, unknown>) =>
    send<BatchEnvelope>(`/api/soil-tube/tubes/${tubeId}/accept`, body),
  openTube: (tubeId: number, body: Record<string, unknown>) =>
    send<TubeEnvelope>(`/api/soil-tube/tubes/${tubeId}/open`, body),
  confirmTube: (tubeId: number, body: Record<string, unknown>) =>
    send<TubeEnvelope>(`/api/soil-tube/tubes/${tubeId}/confirm`, body),
  requestReplenish: (tubeId: number, body: Record<string, unknown>) =>
    send<{ ok: boolean; message: string }>(`/api/soil-tube/tubes/${tubeId}/replenish`, body),
  supplement: (batchId: number, body: Record<string, unknown>) =>
    send<BatchEnvelope>(`/api/soil-tube/batches/${batchId}/supplement`, body),
  adoptBySoil: (soilId: number | string, body: Record<string, unknown>) =>
    send<AdoptEnvelope>(`/api/soil/${soilId}/adopt-group`, body),
  adoptBatch: (batchId: number, body: Record<string, unknown>) =>
    send<AdoptEnvelope>(`/api/soil-tube/batches/${batchId}/adopt`, body),
}
