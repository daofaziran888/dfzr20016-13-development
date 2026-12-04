/** 漏审抽检凭据接口封装：候选视图、凭据生命周期与晚到复核核对。 */
import { request } from './client'

export interface MissedCandidate {
  id: number
  prediction_id: number
  prediction_ref: string
  预测编号: string
  prediction_code: string
  登记编号: string
  预测日期: string
  预测时间: string
  原始咨询: string
  预测分类: string
  置信度分数: string | number
  预测状态: string
  status: string
  recomputable: boolean
  missed: boolean
  覆盖复核数: number
  匹配复核数: number
  覆盖复核: ReviewBrief[]
  已有凭据: boolean
  open_credential: CredentialBrief | null
  credential_id: number | null
  凭据编号: string | null
  credential_status: string | null
  candidate_key: string
  [key: string]: unknown
}

export interface ReviewBrief {
  复核id: number
  复核编号: string
  原预测分类: string
  人工判定: string
  复核人: string
  状态: string
  匹配依据: string
  同意模型主题: boolean
  [key: string]: unknown
}

export interface CredentialBrief {
  id: number
  凭据编号: string
  credential_code: string
  prediction_code: string
  预测编号: string
  status: string
  状态: string
  主管: string
  领取人: string
  终止原因: string
  创建时间: string
}

export interface Credential extends CredentialBrief {
  登记编号: string
  source: string
  来源: string
  pending: boolean
  abnormal: boolean
  预测id: number
  prediction_id: number
  预测日期: string
  原始咨询: string
  预测分类: string
  置信度分数: string
  质检人: string
  领取时间: string
  完成时间: string
  选中日期: string
  漏审条件快照: SelectionSnapshot
  selection_snapshot: SelectionSnapshot
  晚到复核核对: Record<string, unknown> | null
  核查记录: Array<Record<string, unknown>>
  质检记录id: number | null
  质检登记编号: string
  抽检评分: string
  复查结论: string
  终止时间: string
  终止依据?: Record<string, unknown>
  负责人: string
  生效版本: string
  备注说明: string
  reused?: boolean
  [key: string]: unknown
}

export interface SelectionSnapshot {
  snapshot_version: number
  selected_at: string
  selection_date: string
  day_filter: string | null
  rule: string
  selected_by: string
  prediction_key: string
  prediction_ref: string
  prediction: Record<string, unknown>
  prediction_status_at_selection: string
  coverage_reviews_at_selection: ReviewBrief[]
  matching_reviews_at_selection: ReviewBrief[]
  covered_at_selection: boolean
  missing_conclusion_at_selection: boolean
  candidate_reason: string
  [key: string]: unknown
}

export interface CandidatePayload {
  ok: boolean
  items: MissedCandidate[]
  candidates: MissedCandidate[]
  total: number
  date: string | null
  rule: string
  generated_at: string
}

export interface ActionEnvelope<T = Record<string, unknown>> {
  ok: boolean
  message?: string
  credential?: Credential
  entry?: Credential
  report?: VerifyReport
  [key: string]: unknown
}

export interface VerifyReport {
  ok: boolean
  message: string
  credential_id: number
  凭据编号: string
  status: string
  prediction: Record<string, unknown>
  target_review_check: {
    复核id?: number
    复核编号?: string
    same_prediction: boolean
    同一预测: boolean
    match_basis: string
    匹配依据: string
    复核状态: string
    原预测分类: string
    人工判定: string
    复核人: string
    同意模型主题: boolean
    与凭据预测主题一致: boolean
  } | null
  matching_reviews: ReviewBrief[]
  covering_reviews: ReviewBrief[]
  late_covering_reviews: ReviewBrief[]
  missed_condition_now: boolean
  漏审条件当前仍成立: boolean
  selection_snapshot: SelectionSnapshot
  recommendation: 'complete' | 'terminate'
  建议动作: string
  checked_at: string
}

async function getJson<T>(path: string): Promise<T> {
  const response = await request(path)
  if (!response.ok) throw new Error(`接口返回 ${response.status}`)
  return (await response.json()) as T
}

async function postJson<T>(path: string, body: Record<string, unknown> = {}): Promise<T> {
  const response = await request(path, { method: 'POST', body: JSON.stringify(body) })
  const data = (await response.json().catch(() => ({}))) as T & { detail?: string }
  if (!response.ok) {
    throw new Error(typeof data.detail === 'string' ? data.detail : `接口返回 ${response.status}`)
  }
  return data
}

export function listMissedCandidates(date?: string): Promise<CandidatePayload> {
  const query = new URLSearchParams()
  if (date) query.set('date', date)
  const suffix = query.toString() ? `?${query.toString()}` : ''
  return getJson<CandidatePayload>(`/api/missed-audit/candidates${suffix}`)
}

export function listMissedCredentials(status?: string): Promise<{ ok: boolean; items: Credential[]; total: number }> {
  const query = new URLSearchParams()
  if (status) query.set('status', status)
  const suffix = query.toString() ? `?${query.toString()}` : ''
  return getJson(`/api/missed-audit/credentials${suffix}`)
}

export function issueMissedCredential(predictionRef: string, supervisor?: string): Promise<ActionEnvelope<Credential>> {
  return postJson('/api/missed-audit/credentials', {
    prediction_ref: predictionRef,
    supervisor: supervisor || undefined,
  })
}

export function claimMissedCredential(id: number, operator?: string): Promise<ActionEnvelope<Credential>> {
  return postJson(`/api/missed-audit/credentials/${id}/claim`, { operator: operator || '质检' })
}

export function verifyLateReview(id: number, reviewRef?: string | number): Promise<VerifyReport & { ok: boolean; message?: string }> {
  return postJson(`/api/missed-audit/credentials/${id}/verify`, {
    review_ref: reviewRef || undefined,
  })
}

export function reconstructSelection(id: number): Promise<{
  ok: boolean
  credential_id: number
  凭据编号: string
  current_status: string
  selection_snapshot: SelectionSnapshot
  选中时漏审条件: Record<string, unknown>
  current_recheck: Record<string, unknown>
}> {
  return postJson(`/api/missed-audit/credentials/${id}/reconstruct`, {})
}

export function completeMissedCredential(
  id: number,
  payload: { score?: string; conclusion?: string; operator?: string; standard?: string },
): Promise<ActionEnvelope<Credential>> {
  return postJson(`/api/missed-audit/credentials/${id}/complete`, payload)
}

export function terminateMissedCredential(id: number, reason: string, operator?: string): Promise<ActionEnvelope<Credential>> {
  return postJson(`/api/missed-audit/credentials/${id}/terminate`, { reason, operator: operator || '质检' })
}
