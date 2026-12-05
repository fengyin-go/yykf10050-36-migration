/** 工作台的记录、分页结果与操作回执。 */

export type EntryRow = {
  id: number
  status: string
  pending: boolean
  abnormal: boolean
  '分值可用性回执'?: ConfidenceReceipt | null
  [field: string]: unknown
}

/** 按评估编号关联的分值可用性回执。 */
export type ConfidenceReceipt = {
  id: number | null
  '评估编号': string
  '分值可用': boolean
  '回执状态': string
  '置信度分值': number | null
  '原始置信度文本': string | number | null
  '原因': string | null
}

export type ModuleMeta = {
  key: string
  name: string
  entity: string
  desc: string
  fields: string[]
  statuses: string[]
  actions: string[]
  actionTargets: Record<string, string>
  hold?: { action: string; source: string; match_field: string; source_status: string; message: string } | null
  metrics: string[]
}

export type PageResult = {
  items: EntryRow[]
  total: number
  page: number
  size: number
}

export type ActionResult = {
  ok: boolean
  message: string
}

export type OverviewResult = {
  cards: { label: string; value: number }[]
  modules: { name: string; created: number; pending: number; abnormal: number }[]
}
