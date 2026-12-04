<template>
  <section class="page missed-audit-page" data-module="missed_audit">
    <header class="page-head">
      <div>
        <h2>漏审抽检凭据</h2>
        <p class="page-desc">
          模型统计的漏审样本抽查视图：列出已确认预测中还没有对应人工结论的候选；主管按登记日期选中一笔生成凭据交质检，
          质检可核对晚到复核是否属于同一预测，并据此完成或终止抽查。
        </p>
      </div>
      <div class="page-actions">
        <button class="btn" data-testid="missed-refresh" type="button" @click="reloadAll">刷新视图</button>
      </div>
    </header>

    <div class="stat-row">
      <article class="stat-card">
        <span class="stat-label">当前漏审候选</span>
        <strong class="stat-value" data-testid="candidate-count">{{ candidates.length }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">进行中凭据</span>
        <strong class="stat-value" data-testid="open-credential-count">{{ openCredentials.length }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">已完成抽查</span>
        <strong class="stat-value">{{ credentials.filter((c) => c.status === '已完成').length }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">已终止抽查</span>
        <strong class="stat-value">{{ credentials.filter((c) => c.status === '已终止').length }}</strong>
      </article>
    </div>

    <p v-if="errorMessage" class="error-text" data-testid="missed-error">{{ errorMessage }}</p>

    <!-- 主管视图：按某日实际登记的预测挑选漏审候选 -->
    <section class="panel" data-testid="candidate-panel">
      <h3>漏审候选（已确认且无人工结论覆盖，同一预测仅一项）</h3>
      <form class="filter-bar" @submit.prevent="loadCandidates">
        <label class="filter-item">
          <span>预测登记日期</span>
          <input v-model="dateFilter" type="date" data-testid="candidate-date" placeholder="按某日筛选" />
        </label>
        <label class="filter-item">
          <span>主管姓名</span>
          <input v-model="supervisor" data-testid="supervisor-name" placeholder="发起凭据的主管" />
        </label>
        <button class="btn primary" data-testid="candidate-query" type="submit">查询候选</button>
        <button class="btn ghost" type="button" @click="resetDate">重置日期</button>
      </form>

      <div class="table-scroll">
        <table class="data-table">
          <thead>
            <tr>
              <th>预测编号</th>
              <th>登记日期</th>
              <th>原始咨询</th>
              <th>预测分类</th>
              <th>置信度</th>
              <th>预测状态</th>
              <th>已有凭据</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="item in candidates" :key="item.candidate_key" :data-testid="`candidate-row-${item.预测编号}`">
              <td>{{ item.预测编号 }}</td>
              <td>{{ item.预测日期 || '—' }}</td>
              <td class="text-cell">{{ item.原始咨询 }}</td>
              <td>{{ item.预测分类 }}</td>
              <td>{{ item.置信度分数 }}</td>
              <td>{{ item.预测状态 }}</td>
              <td>
                <template v-if="item.open_credential">
                  <span class="badge" :class="`badge-${item.open_credential.status}`">
                    {{ item.open_credential.凭据编号 }} · {{ item.open_credential.status }}
                  </span>
                </template>
                <span v-else>—</span>
              </td>
              <td class="row-actions">
                <button
                  class="link"
                  type="button"
                  :data-testid="`issue-${item.预测编号}`"
                  :disabled="busyKey === `issue-${item.预测编号}`"
                  @click="issueFromCandidate(item)"
                >
                  {{ item.open_credential ? '复用凭据' : '选中发起抽查' }}
                </button>
              </td>
            </tr>
            <tr v-if="!candidates.length">
              <td colspan="8" class="empty-state" data-testid="candidate-empty">
                当前条件下没有漏审候选：已确认预测均有人工结论覆盖，或日期内没有已确认预测。
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <!-- 质检视图：凭据队列与办理 -->
    <section class="panel" data-testid="credential-panel">
      <h3>漏审抽检凭据队列（质检办理）</h3>
      <div class="table-scroll">
        <table class="data-table">
          <thead>
            <tr>
              <th>凭据编号</th>
              <th>预测</th>
              <th>预测主题</th>
              <th>主管</th>
              <th>质检人</th>
              <th>状态</th>
              <th>创建时间</th>
              <th>结论 / 终止原因</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="cred in credentials"
              :key="cred.id"
              :data-testid="`credential-row-${cred.id}`"
              :data-status="cred.status"
            >
              <td>{{ cred.凭据编号 }}</td>
              <td>{{ cred.预测编号 }}</td>
              <td>{{ cred.预测分类 || '—' }}</td>
              <td>{{ cred.主管 || '—' }}</td>
              <td>{{ cred.质检人 || cred.领取人 || '—' }}</td>
              <td><span class="badge" :class="`badge-${cred.status}`">{{ cred.status }}</span></td>
              <td>{{ cred.创建时间 }}</td>
              <td class="text-cell">
                {{ cred.status === '已终止' ? cred.终止原因 : cred.复查结论 || '—' }}
              </td>
              <td class="row-actions credential-actions">
                <button
                  v-if="cred.status === '待领取'"
                  class="link"
                  type="button"
                  :data-testid="`claim-${cred.id}`"
                  @click="claim(cred)"
                >领取</button>
                <button class="link" type="button" :data-testid="`verify-${cred.id}`" @click="verify(cred)">
                  核对晚到复核
                </button>
                <button class="link" type="button" :data-testid="`reconstruct-${cred.id}`" @click="reconstruct(cred)">
                  还原选中条件
                </button>
                <button
                  v-if="cred.status !== '已完成' && cred.status !== '已终止'"
                  class="link"
                  type="button"
                  :data-testid="`complete-${cred.id}`"
                  @click="openComplete(cred)"
                >完成抽查</button>
                <button
                  v-if="cred.status !== '已完成' && cred.status !== '已终止'"
                  class="link danger"
                  type="button"
                  :data-testid="`terminate-${cred.id}`"
                  @click="openTerminate(cred)"
                >终止</button>
                <button class="link" type="button" :data-testid="`detail-${cred.id}`" @click="showDetail(cred)">
                  详情
                </button>
              </td>
            </tr>
            <tr v-if="!credentials.length">
              <td colspan="9" class="empty-state" data-testid="credential-empty">
                还没有漏审抽检凭据，请主管先从上方候选中选一笔发起。
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <!-- 核对结果 / 快照详情 -->
    <section v-if="detail" class="panel detail-panel" data-testid="credential-detail">
      <div class="detail-head">
        <h3>凭据 {{ detail.凭据编号 }} 详情与选中时漏审条件</h3>
        <button class="btn ghost" type="button" @click="detail = null; verifyReport = null">关闭</button>
      </div>

      <div v-if="verifyReport" class="verify-box" :data-testid="`verify-report-${detail.id}`">
        <p class="verify-message">{{ verifyReport.message }}</p>
        <template v-if="verifyReport.target_review_check">
          <dl class="kv-grid">
            <dt>晚到复核</dt>
            <dd>{{ verifyReport.target_review_check.复核编号 || verifyReport.target_review_check.复核id }}</dd>
            <dt>属于同一预测</dt>
            <dd :class="verifyReport.target_review_check.same_prediction ? 'ok-text' : 'danger-text'">
              {{ verifyReport.target_review_check.same_prediction ? '是' : '否' }}
              （{{ verifyReport.target_review_check.match_basis || '无强键匹配' }}）
            </dd>
            <dt>人工判定 / 原分类</dt>
            <dd>{{ verifyReport.target_review_check.人工判定 || '—' }} / {{ verifyReport.target_review_check.原预测分类 || '—' }}</dd>
            <dt>同意模型主题</dt>
            <dd>{{ verifyReport.target_review_check.同意模型主题 ? '是' : '否' }}</dd>
            <dt>当前漏审条件</dt>
            <dd>{{ verifyReport.missed_condition_now ? '仍成立' : '已被复核覆盖' }}</dd>
            <dt>办理建议</dt>
            <dd>{{ verifyReport.recommendation === 'terminate' ? '终止本笔抽查并注明依据' : '继续完成抽查' }}</dd>
          </dl>
        </template>
        <p v-else class="muted">未指定复核编号时，已核对全部与该预测匹配的复核记录。</p>
      </div>

      <pre class="snapshot-pre" data-testid="selection-snapshot">{{ snapshotText }}</pre>
    </section>

    <!-- 完成抽查弹窗 -->
    <div v-if="completeModal" class="modal-backdrop" data-testid="complete-modal">
      <form class="modal" @submit.prevent="submitComplete">
        <h3>完成漏审抽查 · {{ completeModal.凭据编号 }}</h3>
        <label class="create-field">
          <span>抽检评分（0-100）</span>
          <input v-model="completeForm.score" type="number" min="0" max="100" data-testid="complete-score" required />
        </label>
        <label class="create-field">
          <span>质检标准</span>
          <select v-model="completeForm.standard" data-testid="complete-standard">
            <option v-for="s in standards" :key="s" :value="s">{{ s }}</option>
          </select>
        </label>
        <label class="create-field">
          <span>复查结论</span>
          <input v-model="completeForm.conclusion" data-testid="complete-conclusion" placeholder="例如：预测主题准确，复核无误" />
        </label>
        <label class="create-field">
          <span>质检人</span>
          <input v-model="completeForm.operator" data-testid="complete-operator" placeholder="质检姓名" />
        </label>
        <p v-if="actionError" class="error-text">{{ actionError }}</p>
        <div class="page-actions">
          <button class="btn" type="button" @click="completeModal = null">取消</button>
          <button class="btn primary" data-testid="complete-submit" type="submit" :disabled="submitting">
            {{ submitting ? '提交中…' : '确认完成' }}
          </button>
        </div>
      </form>
    </div>

    <!-- 终止抽查弹窗（必须填写原因） -->
    <div v-if="terminateModal" class="modal-backdrop" data-testid="terminate-modal">
      <form class="modal" @submit.prevent="submitTerminate">
        <h3>终止漏审抽查 · {{ terminateModal.凭据编号 }}</h3>
        <p class="page-desc">
          若晚到复核经核对属于同一预测并已形成人工结论（例如坐席补录的更正同意模型主题），
          选中时的漏审条件消失，可终止本笔抽查，但必须写明原因。
        </p>
        <label class="create-field">
          <span>终止原因（必填）</span>
          <input v-model="terminateReason" data-testid="terminate-reason" placeholder="例如：晚到复核 P12 已覆盖同一预测" required />
        </label>
        <label class="create-field">
          <span>操作人</span>
          <input v-model="terminateOperator" data-testid="terminate-operator" placeholder="质检姓名" />
        </label>
        <p v-if="actionError" class="error-text">{{ actionError }}</p>
        <div class="page-actions">
          <button class="btn" type="button" @click="terminateModal = null">取消</button>
          <button class="btn primary danger-btn" data-testid="terminate-submit" type="submit" :disabled="submitting">
            {{ submitting ? '提交中…' : '说明原因并终止' }}
          </button>
        </div>
      </form>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import {
  claimMissedCredential,
  completeMissedCredential,
  listMissedCandidates,
  listMissedCredentials,
  issueMissedCredential,
  reconstructSelection,
  terminateMissedCredential,
  verifyLateReview,
  type Credential,
  type MissedCandidate,
  type VerifyReport,
} from '@/api/missed-audit'

const standards = ['话术规范', '响应时效', '处理准确性', '客户满意度', '安全保障']

const dateFilter = ref('')
const supervisor = ref('')
const candidates = ref<MissedCandidate[]>([])
const credentials = ref<Credential[]>([])
const errorMessage = ref('')
const actionError = ref('')
const busyKey = ref('')
const submitting = ref(false)

const detail = ref<Credential | null>(null)
const verifyReport = ref<VerifyReport | null>(null)
const snapshotText = ref('')

const completeModal = ref<Credential | null>(null)
const terminateModal = ref<Credential | null>(null)
const completeForm = ref({ score: '85', standard: '处理准确性', conclusion: '', operator: '' })
const terminateReason = ref('')
const terminateOperator = ref('')

const openCredentials = computed(() => credentials.value.filter((c) => ['待领取', '已领取', '办理中'].includes(c.status)))

function errorOf(error: unknown, fallback: string): string {
  return error instanceof Error ? error.message : fallback
}

async function loadCandidates(): Promise<void> {
  errorMessage.value = ''
  try {
    const payload = await listMissedCandidates(dateFilter.value || undefined)
    candidates.value = payload.items
  } catch (error) {
    errorMessage.value = errorOf(error, '漏审候选读取失败')
    candidates.value = []
  }
}

async function loadCredentials(): Promise<void> {
  try {
    const payload = await listMissedCredentials()
    credentials.value = payload.items
  } catch (error) {
    errorMessage.value = errorOf(error, '凭据队列读取失败')
  }
}

async function reloadAll(): Promise<void> {
  await Promise.all([loadCandidates(), loadCredentials()])
}

function resetDate(): void {
  dateFilter.value = ''
  void loadCandidates()
}

async function issueFromCandidate(item: MissedCandidate): Promise<void> {
  const key = `issue-${item.预测编号}`
  busyKey.value = key
  errorMessage.value = ''
  try {
    const result = await issueMissedCredential(item.预测编号, supervisor.value || undefined)
    if (!result.ok) throw new Error(result.message || '发起凭据失败')
    await reloadAll()
  } catch (error) {
    errorMessage.value = errorOf(error, '发起凭据失败')
  } finally {
    busyKey.value = ''
  }
}

async function claim(cred: Credential): Promise<void> {
  errorMessage.value = ''
  try {
    const result = await claimMissedCredential(cred.id, '质检')
    if (!result.ok) throw new Error(result.message || '领取失败')
    await loadCredentials()
  } catch (error) {
    errorMessage.value = errorOf(error, '领取失败')
  }
}

async function verify(cred: Credential): Promise<void> {
  errorMessage.value = ''
  try {
    const report = await verifyLateReview(cred.id)
    if (report.ok === false) throw new Error(report.message || '核对失败')
    verifyReport.value = report as VerifyReport
    detail.value = cred
    snapshotText.value = JSON.stringify(report.selection_snapshot ?? cred.漏审条件快照, null, 2)
    await loadCredentials()
  } catch (error) {
    errorMessage.value = errorOf(error, '晚到复核核对失败')
  }
}

async function reconstruct(cred: Credential): Promise<void> {
  errorMessage.value = ''
  try {
    const result = await reconstructSelection(cred.id)
    detail.value = cred
    verifyReport.value = null
    snapshotText.value = JSON.stringify({
      选中时漏审条件: result.选中时漏审条件,
      当前复算: result.current_recheck,
    }, null, 2)
  } catch (error) {
    errorMessage.value = errorOf(error, '选中条件还原失败')
  }
}

async function showDetail(cred: Credential): Promise<void> {
  detail.value = cred
  verifyReport.value = null
  snapshotText.value = JSON.stringify(cred.漏审条件快照 ?? cred.selection_snapshot ?? {}, null, 2)
}

function openComplete(cred: Credential): void {
  actionError.value = ''
  completeForm.value = { score: '85', standard: '处理准确性', conclusion: '', operator: '' }
  completeModal.value = cred
}

function openTerminate(cred: Credential): void {
  actionError.value = ''
  terminateReason.value = ''
  terminateOperator.value = ''
  terminateModal.value = cred
}

async function submitComplete(): Promise<void> {
  if (!completeModal.value) return
  submitting.value = true
  actionError.value = ''
  try {
    const result = await completeMissedCredential(completeModal.value.id, { ...completeForm.value })
    if (!result.ok) throw new Error(result.message || '完成失败')
    completeModal.value = null
    await reloadAll()
  } catch (error) {
    actionError.value = errorOf(error, '完成抽查失败')
  } finally {
    submitting.value = false
  }
}

async function submitTerminate(): Promise<void> {
  if (!terminateModal.value) return
  if (!terminateReason.value.trim()) {
    actionError.value = '终止原因不能为空'
    return
  }
  submitting.value = true
  actionError.value = ''
  try {
    const result = await terminateMissedCredential(
      terminateModal.value.id,
      terminateReason.value.trim(),
      terminateOperator.value || '质检',
    )
    if (!result.ok) throw new Error(result.message || '终止失败')
    terminateModal.value = null
    await reloadAll()
  } catch (error) {
    actionError.value = errorOf(error, '终止抽查失败')
  } finally {
    submitting.value = false
  }
}

onMounted(reloadAll)
</script>

<style scoped>
.panel {
  background: #fff;
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 16px;
  margin: 18px 0;
}
.panel h3 {
  margin: 0 0 12px;
  font-size: 17px;
  color: #173c32;
}
.text-cell {
  min-width: 18em;
  max-width: 32em;
  white-space: normal;
  word-break: break-all;
}
.badge {
  display: inline-block;
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 12px;
  background: #e6ede7;
  color: #344e40;
  white-space: nowrap;
}
.badge-待领取 { background: #fff3e0; color: #9a5b00; }
.badge-已领取, .badge-办理中 { background: #e3edff; color: #1d4ed8; }
.badge-已完成 { background: #e4f6ec; color: #166534; }
.badge-已终止 { background: #fde8e8; color: #b42318; }
.credential-actions .danger { color: #b42318; }
.danger-btn { background: #b42318; border-color: #b42318; }
.detail-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
}
.verify-box {
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 12px 14px;
  background: #f8faf8;
  margin-bottom: 12px;
}
.verify-message { margin: 0 0 8px; font-size: 13px; line-height: 1.7; }
.kv-grid {
  display: grid;
  grid-template-columns: 10em 1fr;
  gap: 6px 12px;
  margin: 0;
  font-size: 13px;
}
.kv-grid dt { color: var(--muted); }
.kv-grid dd { margin: 0; }
.ok-text { color: #166534; font-weight: 600; }
.danger-text { color: #b42318; font-weight: 600; }
.muted { color: var(--muted); font-size: 13px; }
.snapshot-pre {
  background: #1e293b;
  color: #e2e8f0;
  border-radius: 8px;
  padding: 12px;
  font-size: 12px;
  line-height: 1.6;
  overflow-x: auto;
  max-height: 420px;
  overflow-y: auto;
  margin: 0;
}
.modal select {
  width: 100%;
  font: inherit;
  border: 1px solid #9eafa4;
  border-radius: 6px;
  padding: 8px;
  background: #fff;
}
</style>
