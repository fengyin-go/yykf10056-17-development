<template>
  <section class="page soil-tube-page" data-testid="soil-tube-page">
    <header class="page-head">
      <div>
        <h2>测土样管批量交割</h2>
        <p class="page-desc">
          采样负责人按采样位置录入同田成组试管，生成实验室可办理的样管检测接收清单；
          化验台在清单上受理、开检、提交单管结果，三点齐备后从测土配方发起整组采用。
        </p>
      </div>
      <div class="page-actions">
        <button class="btn primary" data-testid="st-open-create" type="button" @click="openCreate">
          新建批量交割
        </button>
        <button class="btn" data-testid="st-reload" type="button" @click="reloadAll">刷新清单</button>
      </div>
    </header>

    <div class="stat-row">
      <article class="stat-card"><span class="stat-label">交割清单</span><strong class="stat-value">{{ summaries.length }}</strong></article>
      <article class="stat-card"><span class="stat-label">已签收采样点</span><strong class="stat-value">{{ totalAcceptedPoints }}</strong></article>
      <article class="stat-card"><span class="stat-label">已出值采样点</span><strong class="stat-value">{{ totalTestedPoints }}</strong></article>
      <article class="stat-card"><span class="stat-label">整组已采用</span><strong class="stat-value">{{ adoptedCount }}</strong></article>
    </div>

    <p v-if="banner" class="banner" :class="banner.ok ? 'banner-ok' : 'banner-err'" role="status" data-testid="st-banner">
      {{ banner.message }}
    </p>
    <p v-if="pageError" class="error-text" role="alert">{{ pageError }}</p>

    <div class="st-layout">
      <aside class="st-list panel">
        <h3>接收清单</h3>
        <div class="table-scroll">
          <table class="data-table st-list-table">
            <thead>
              <tr><th>清单号</th><th>田块/组</th><th>负责人</th><th>签收/出值</th><th>状态</th><th></th></tr>
            </thead>
            <tbody>
              <tr v-for="row in summaries" :key="row.id"
                  :class="{ 'row-active': selectedId === row.id }"
                  :data-testid="`st-batch-row-${row.id}`"
                  @click="selectBatch(row.id)">
                <td>
                  <div class="mono">{{ row.接收清单号 }}</div>
                  <div class="sub">{{ row.交割单号 }}</div>
                </td>
                <td>
                  <div>{{ row.田块编号 }}</div>
                  <div class="sub mono">{{ row.采样组编号 }}</div>
                </td>
                <td>{{ row.采样负责人 }}</td>
                <td>{{ row.已签收数 }}/{{ row.应采点数 }} · {{ row.已出值数 }}</td>
                <td><span class="badge" :data-status="row.整组状态">{{ row.整组状态 }}</span></td>
                <td><button class="link" type="button">打开</button></td>
              </tr>
              <tr v-if="!summaries.length">
                <td colspan="6" class="empty-state">还没有批量交割清单，先新建一批同田样管。</td>
              </tr>
            </tbody>
          </table>
        </div>
      </aside>

      <section class="st-detail panel" v-if="detail">
        <div class="detail-head">
          <div>
            <h3 data-testid="st-detail-title">{{ detail.list_no }}</h3>
            <div class="meta-line">
              <span>交割单 {{ detail.batch_no }}</span>
              <span>田块 {{ detail.field_id }}<template v-if="detail.field_name">（{{ detail.field_name }}）</template></span>
              <span>采样组 <code>{{ detail.group_key }}</code></span>
              <span>采样负责人 {{ detail.sampling_leader }}</span>
              <span>采样日期 {{ detail.sampling_date }}</span>
              <span v-if="detail.soil_code">关联测土配方 {{ detail.soil_code }}</span>
            </div>
          </div>
          <span class="badge big" :data-status="detail.status">{{ detail.status }}</span>
        </div>

        <div class="readiness-grid" data-testid="st-readiness">
          <article v-for="point in detail.readiness.points" :key="point.position"
                   class="point-card" :data-code="point.code">
            <header>
              <strong>第 {{ point.position }} 采样点</strong>
              <span class="badge" :data-status="point.status_label">{{ point.status_label }}</span>
            </header>
            <div v-if="point.tube" class="point-body">
              <div>管号：{{ point.tube.tube_no }}　条码：<code>{{ point.tube.physical_id }}</code></div>
              <div>外观：{{ point.tube.condition }}<span v-if="point.tube.role === 'replacement'" class="tag-repl">补采管</span></div>
              <div v-if="point.tube.result_ready" class="result-line">
                实测：N {{ fmtNutrient(point.tube, '氮') }} / P {{ fmtNutrient(point.tube, '磷') }} / K {{ fmtNutrient(point.tube, '钾') }}
              </div>
              <div v-else-if="point.reason" class="reason">{{ point.reason }}</div>
              <div v-if="point.next_action" class="next">下一步：{{ point.next_action }}</div>
            </div>
            <div v-else class="reason">{{ point.reason }}</div>
          </article>
        </div>

        <div class="adopt-bar">
          <div class="adopt-status">
            <span v-if="detail.readiness.authorized" class="ok-text">
              整组已授权：回执 {{ detail.readiness.adoption_receipt_no }}
            </span>
            <span v-else-if="detail.readiness.adoptable" class="ok-text">三点结果齐备，可以发起整组采用</span>
            <span v-else class="warn-text">
              仅 {{ detail.readiness.tested_points }}/{{ detail.readiness.required_points }} 点有完整结果，尚不能出具三点整组配方结论
            </span>
          </div>
          <div class="page-actions">
            <input v-model="applicant" class="input-small" placeholder="发起岗/经办人" data-testid="st-applicant" />
            <button class="btn primary" data-testid="st-adopt" type="button" :disabled="busy" @click="adoptGroup">
              从测土配方发起采用整组
            </button>
          </div>
        </div>

        <h4 class="block-title">样管检测接收清单（逐管办理）</h4>
        <div class="table-scroll">
          <table class="data-table">
            <thead>
              <tr><th>位置</th><th>管号</th><th>实物条码</th><th>外观</th><th>状态</th><th>实测值</th><th>办理动作</th></tr>
            </thead>
            <tbody>
              <tr v-for="tube in detail.tubes" :key="tube.id" :data-testid="`st-tube-${tube.id}`">
                <td>{{ tube.position }}</td>
                <td>{{ tube.tube_no }}<span v-if="tube.role === 'replacement'" class="tag-repl">补</span></td>
                <td class="mono">{{ tube.physical_id }}</td>
                <td>{{ tube.condition }}</td>
                <td><span class="badge" :data-status="tube.status">{{ tube.status }}</span></td>
                <td class="result-cell">
                  <template v-if="tube.result_ready">
                    N{{ fmtNutrient(tube, '氮') }} P{{ fmtNutrient(tube, '磷') }} K{{ fmtNutrient(tube, '钾') }}
                  </template>
                  <span v-else>—</span>
                </td>
                <td class="row-actions">
                  <button v-if="tube.status === '待受理' && tube.condition !== '破裂'"
                          class="link" :data-testid="`st-accept-${tube.id}`" type="button"
                          :disabled="busy" @click="acceptTube(tube)">受理签收</button>
                  <button v-if="tube.status === '已受理'"
                          class="link" :data-testid="`st-open-${tube.id}`" type="button"
                          :disabled="busy" @click="openTube(tube)">开检</button>
                  <button v-if="tube.status === '检测中'"
                          class="link" :data-testid="`st-confirm-${tube.id}`" type="button"
                          :disabled="busy" @click="openConfirm(tube)">提交检测确认</button>
                  <button v-if="tube.status === '破裂待处理'"
                          class="link warn-link" :data-testid="`st-replenish-${tube.id}`" type="button"
                          :disabled="busy" @click="requestReplenish(tube)">申请破管补采</button>
                  <span v-if="tube.status === '已检测'" class="ok-text">已确认</span>
                </td>
              </tr>
            </tbody>
          </table>
        </div>

        <div class="supplement-panel panel-inner">
          <h4 class="block-title">破管补采 / 补入第三支（必须同田、新实物管）</h4>
          <div class="form-row">
            <label>采样位置
              <input v-model.number="supplement.position" type="number" min="1" max="9" data-testid="st-suppl-position" />
            </label>
            <label>管号
              <input v-model="supplement.tube_no" placeholder="如 3" data-testid="st-suppl-no" />
            </label>
            <label>实物条码
              <input v-model="supplement.physical_id" placeholder="全局唯一，如 PHYS-M3-R" data-testid="st-suppl-code" />
            </label>
            <label>外观
              <select v-model="supplement.condition" data-testid="st-suppl-condition">
                <option value="完整">完整</option>
                <option value="破裂">破裂</option>
              </select>
            </label>
            <button class="btn primary" data-testid="st-suppl-submit" type="button" :disabled="busy" @click="submitSupplement">
              登记补采管
            </button>
          </div>
        </div>

        <h4 class="block-title">办理台账（按提交顺序）</h4>
        <div class="event-log" data-testid="st-events">
          <div v-for="ev in events" :key="ev.seq" class="event-row" :class="{ 'event-bad': ev.ok === false }">
            <span class="event-seq">#{{ ev.seq }}</span>
            <span class="event-at">{{ ev.at }}</span>
            <span class="event-action">{{ ev.action }}</span>
            <span class="event-actor">{{ ev.actor }}</span>
            <span class="event-msg">{{ ev.message }}</span>
          </div>
          <p v-if="!events.length" class="empty-state">暂无台账记录。</p>
        </div>
      </section>

      <section v-else class="st-detail panel st-placeholder">
        <p>从左侧选择一张样管检测接收清单，或新建批量交割。</p>
      </section>
    </div>

    <!-- 新建批量交割 -->
    <div v-if="showCreate" class="modal-backdrop" data-testid="st-create-modal" @click.self="showCreate = false">
      <form class="modal modal-wide" @submit.prevent="submitCreate">
        <h3>新建测土样管批量交割</h3>
        <div class="create-grid">
          <label class="create-field"><span>田块编号 *</span>
            <input v-model="createForm.field_id" required data-testid="st-create-field" placeholder="如 FIEL-0001" /></label>
          <label class="create-field"><span>田块名称</span>
            <input v-model="createForm.field_name" data-testid="st-create-field-name" /></label>
          <label class="create-field"><span>采样负责人 *</span>
            <input v-model="createForm.sampling_leader" required data-testid="st-create-leader" /></label>
          <label class="create-field"><span>采样日期</span>
            <input v-model="createForm.sampling_date" type="date" data-testid="st-create-date" /></label>
          <label class="create-field"><span>采样组编号（留空自动生成）</span>
            <input v-model="createForm.group_code" data-testid="st-create-group" /></label>
          <label class="create-field"><span>关联测土配方 id（可后补）</span>
            <input v-model.number="createForm.soil_id" type="number" data-testid="st-create-soil" /></label>
        </div>

        <table class="data-table tube-edit-table">
          <thead><tr><th>采样位置 *</th><th>管号</th><th>实物条码（全局唯一）</th><th>外观</th><th></th></tr></thead>
          <tbody>
            <tr v-for="(tube, index) in createForm.tubes" :key="index">
              <td><input v-model.number="tube.position" type="number" min="1" data-testid="st-create-pos" /></td>
              <td><input v-model="tube.tube_no" placeholder="如 1/2/3" data-testid="st-create-tubeno" /></td>
              <td><input v-model="tube.physical_id" placeholder="如 PHYS-M1" data-testid="st-create-code" /></td>
              <td>
                <select v-model="tube.condition" data-testid="st-create-condition">
                  <option value="完整">完整</option>
                  <option value="破裂">破裂</option>
                </select>
              </td>
              <td><button class="link warn-link" type="button" @click="removeTubeRow(index)">移除</button></td>
            </tr>
          </tbody>
        </table>
        <button class="btn small" type="button" @click="addTubeRow">+ 增加一支试管</button>

        <div class="page-actions modal-actions">
          <button class="btn" type="button" @click="showCreate = false">取消</button>
          <button class="btn primary" data-testid="st-create-submit" type="submit" :disabled="creating || busy">
            {{ creating ? '提交中…' : '生成接收清单' }}
          </button>
        </div>
      </form>
    </div>

    <!-- 单管检测确认 -->
    <div v-if="confirmTubeRow" class="modal-backdrop" data-testid="st-confirm-modal" @click.self="closeConfirm">
      <form class="modal" @submit.prevent="submitConfirm">
        <h3>提交第 {{ confirmTubeRow.position }} 点管号 {{ confirmTubeRow.tube_no }} 的检测确认</h3>
        <div class="create-grid">
          <label class="create-field"><span>氮 N（mg/kg）</span><input v-model.number="confirmForm.氮" type="number" step="0.01" data-testid="st-confirm-n" /></label>
          <label class="create-field"><span>磷 P（mg/kg）</span><input v-model.number="confirmForm.磷" type="number" step="0.01" data-testid="st-confirm-p" /></label>
          <label class="create-field"><span>钾 K（mg/kg）</span><input v-model.number="confirmForm.钾" type="number" step="0.01" data-testid="st-confirm-k" /></label>
          <label class="create-field"><span>检验员</span><input v-model="confirmForm.confirmed_by" data-testid="st-confirm-by" /></label>
        </div>
        <p class="sub">提交后结果按试管留存；响应丢失时重开原清单即可恢复，重复提交不会新增试管。</p>
        <div class="page-actions modal-actions">
          <button class="btn" type="button" @click="closeConfirm">取消</button>
          <button class="btn primary" data-testid="st-confirm-submit" type="submit" :disabled="busy">确认提交实测值</button>
        </div>
      </form>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import { tubeApi, type BatchDetail, type BatchSummary, type TubeRow } from '@/api/soil-tube'

type EventRow = { seq: number; at: string; action: string; actor: string; message: string; ok: boolean }

const summaries = ref<BatchSummary[]>([])
const selectedId = ref<number | null>(null)
const detail = ref<BatchDetail | null>(null)
const events = ref<EventRow[]>([])
const banner = ref<{ ok: boolean; message: string } | null>(null)
const pageError = ref('')
const busy = ref(false)
const applicant = ref('配方岗乙')

const showCreate = ref(false)
const creating = ref(false)
const createForm = ref({
  field_id: 'FIEL-0001',
  field_name: '',
  sampling_leader: '采样负责人',
  sampling_date: new Date().toISOString().slice(0, 10),
  group_code: '',
  soil_id: null as number | null,
  tubes: [
    { position: 1, tube_no: '1', physical_id: '', condition: '完整' },
    { position: 2, tube_no: '2', physical_id: '', condition: '完整' },
    { position: 3, tube_no: '3', physical_id: '', condition: '破裂' },
  ],
})

const supplement = ref({ position: 3 as number | null, tube_no: '3', physical_id: '', condition: '完整' })

const confirmTubeRow = ref<TubeRow | null>(null)
const confirmForm = ref({ 氮: 0, 磷: 0, 钾: 0, confirmed_by: '检验员' })

const totalAcceptedPoints = computed(() =>
  summaries.value.reduce((sum, row) => sum + Number(row.已签收数 || 0), 0),
)
const totalTestedPoints = computed(() =>
  summaries.value.reduce((sum, row) => sum + Number(row.已出值数 || 0), 0),
)
const adoptedCount = computed(() => summaries.value.filter((row) => row.整组状态 === '整组已采用').length)

function notify(ok: boolean, message: string) {
  banner.value = { ok, message }
}

async function reloadList(keepSelection = true) {
  pageError.value = ''
  try {
    const payload = await tubeApi.listBatches()
    summaries.value = payload.items
    if (keepSelection && selectedId.value != null) {
      await loadDetail(selectedId.value)
    }
  } catch (error) {
    pageError.value = error instanceof Error ? error.message : '清单读取失败'
  }
}

async function loadDetail(id: number) {
  const payload = await tubeApi.getBatch(id)
  detail.value = payload.batch
  supplement.value.position = detail.value.readiness.missing[0]?.position ?? detail.value.required_points
  const ev = await tubeApi.getEvents(id)
  events.value = (ev.items as EventRow[]).slice().reverse()
}

async function selectBatch(id: number) {
  selectedId.value = id
  banner.value = null
  pageError.value = ''
  try {
    await loadDetail(id)
  } catch (error) {
    pageError.value = error instanceof Error ? error.message : '清单打开失败'
  }
}

async function reloadAll() {
  await reloadList()
}

function openCreate() {
  banner.value = null
  showCreate.value = true
}

function addTubeRow() {
  const nextPos = createForm.value.tubes.length + 1
  createForm.value.tubes.push({ position: nextPos, tube_no: String(nextPos), physical_id: '', condition: '完整' })
}

function removeTubeRow(index: number) {
  createForm.value.tubes.splice(index, 1)
}

async function submitCreate() {
  creating.value = true
  pageError.value = ''
  try {
    const form = createForm.value
    const body: Record<string, unknown> = {
      field_id: form.field_id,
      field_name: form.field_name,
      sampling_leader: form.sampling_leader,
      sampling_date: form.sampling_date,
      tubes: form.tubes.map((t) => ({
        position: t.position,
        tube_no: t.tube_no,
        physical_id: t.physical_id || undefined,
        condition: t.condition,
      })),
    }
    if (form.group_code) body.group_code = form.group_code
    if (form.soil_id) body.soil_id = form.soil_id
    const envelope = await tubeApi.createBatch(body)
    showCreate.value = false
    notify(true, envelope.message)
    await reloadList(false)
    selectedId.value = envelope.batch.id
    await loadDetail(envelope.batch.id)
  } catch (error) {
    pageError.value = error instanceof Error ? error.message : '交割登记失败'
  } finally {
    creating.value = false
  }
}

async function withBusy(action: () => Promise<{ message?: string }>, successPrefix = '操作完成') {
  busy.value = true
  pageError.value = ''
  try {
    const result = await action()
    notify(true, result.message || successPrefix)
    if (selectedId.value != null) await loadDetail(selectedId.value)
    await reloadList()
  } catch (error) {
    notify(false, error instanceof Error ? error.message : '操作被拒绝')
  } finally {
    busy.value = false
  }
}

async function acceptTube(tube: TubeRow) {
  await withBusy(() => tubeApi.acceptTube(tube.id, { accepted_by: '化验台签收员' }))
}

async function openTube(tube: TubeRow) {
  await withBusy(() => tubeApi.openTube(tube.id, { opened_by: '检验员' }))
}

function openConfirm(tube: TubeRow) {
  confirmTubeRow.value = tube
  const nutrients = tube.result?.nutrients ?? {}
  confirmForm.value = {
    氮: Number(nutrients['氮']?.numeric ?? 0) || 0,
    磷: Number(nutrients['磷']?.numeric ?? 0) || 0,
    钾: Number(nutrients['钾']?.numeric ?? 0) || 0,
    confirmed_by: '检验员',
  }
}

function closeConfirm() {
  confirmTubeRow.value = null
}

async function submitConfirm() {
  const tube = confirmTubeRow.value
  if (!tube) return
  await withBusy(async () => {
    const envelope = await tubeApi.confirmTube(tube.id, {
      confirmed_by: confirmForm.value.confirmed_by,
      氮: confirmForm.value.氮,
      磷: confirmForm.value.磷,
      钾: confirmForm.value.钾,
    })
    closeConfirm()
    return envelope
  }, '检测确认已提交')
}

async function requestReplenish(tube: TubeRow) {
  await withBusy(() => tubeApi.requestReplenish(tube.id, {
    reason: `第${tube.position}点试管${tube.condition}，申请同田补采`,
    requester: '采样人',
  }), '补采申请已登记')
}

async function submitSupplement() {
  if (!detail.value) return
  if (!supplement.value.position || !supplement.value.physical_id) {
    notify(false, '请填写补采位置与全局唯一实物条码')
    return
  }
  await withBusy(() => tubeApi.supplement(detail.value!.id, {
    position: supplement.value.position,
    tube_no: supplement.value.tube_no || String(supplement.value.position),
    physical_id: supplement.value.physical_id,
    condition: supplement.value.condition,
    sampling_leader: detail.value!.sampling_leader,
  }), '补采管已登记')
  supplement.value.physical_id = ''
}

async function adoptGroup() {
  if (!detail.value) return
  const soilId = detail.value.soil_id
  await withBusy(async () => {
    const body = { applicant: applicant.value || '配方岗' }
    const envelope = soilId
      ? await tubeApi.adoptBySoil(soilId, body)
      : await tubeApi.adoptBatch(detail.value!.id, body)
    // 阻断时 send() 会因 ok:false 抛错；成功时返回信封
    return envelope
  }, '整组采用已回执')
}

function fmtNutrient(tube: TubeRow, key: '氮' | '磷' | '钾'): string {
  const item = tube.result?.nutrients?.[key]
  if (!item) return '—'
  return item.numeric != null ? String(item.numeric) : String(item.raw)
}

onMounted(() => {
  void reloadList(false)
})
</script>

<style scoped>
.soil-tube-page { --st-ok: #15803d; --st-warn: #b45309; --st-err: #b42318; }
.panel { background: #fff; border: 1px solid var(--border); border-radius: 10px; padding: 14px; }
.panel h3 { margin: 0 0 10px; font-size: 16px; }
.st-layout { display: grid; grid-template-columns: minmax(360px, 460px) 1fr; gap: 14px; align-items: start; }
.st-list { position: sticky; top: 12px; max-height: calc(100vh - 120px); overflow: auto; }
.st-list-table tr { cursor: pointer; }
.st-list-table tr.row-active td { background: #e6ede7; }
.mono { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12px; }
.sub { color: var(--muted); font-size: 12px; }
.banner { padding: 10px 12px; border-radius: 8px; font-size: 13px; margin: 8px 0; }
.banner-ok { background: #e9f7ee; color: var(--st-ok); border: 1px solid #bfe3cb; }
.banner-err { background: #fdeceb; color: var(--st-err); border: 1px solid #f3c2bd; }
.badge { display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 12px; background: #eef2f0; color: #344e40; white-space: nowrap; }
.badge.big { font-size: 13px; padding: 4px 12px; }
.badge[data-status='整组已采用'] { background: #dcf3e4; color: var(--st-ok); }
.badge[data-status='检测完成待采用'] { background: #e0ecff; color: #1d4ed8; }
.badge[data-status='检测中'] { background: #e0ecff; color: #1d4ed8; }
.badge[data-status='已受理'] { background: #e7f0ff; color: #1d4ed8; }
.badge[data-status='部分签收'] { background: #fff3e0; color: var(--st-warn); }
.badge[data-status='破裂待补采'], .badge[data-status='破裂待处理'] { background: #fdeceb; color: var(--st-err); }
.badge[data-status='已出值'] { background: #dcf3e4; color: var(--st-ok); }
.detail-head { display: flex; justify-content: space-between; gap: 12px; align-items: flex-start; margin-bottom: 12px; }
.meta-line { display: flex; flex-wrap: wrap; gap: 10px; color: var(--muted); font-size: 12px; margin-top: 6px; }
.readiness-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 10px; margin-bottom: 12px; }
.point-card { border: 1px solid var(--border); border-radius: 8px; padding: 10px; background: #fafbfc; }
.point-card[data-code='tested'] { border-color: #9fd8b3; background: #f3fbf6; }
.point-card[data-code='broken'] { border-color: #f0b8b2; background: #fef6f5; }
.point-card header { display: flex; justify-content: space-between; align-items: center; margin-bottom: 6px; }
.point-body { font-size: 12.5px; line-height: 1.7; }
.reason { color: var(--st-warn); }
.next { color: var(--muted); }
.result-line { color: var(--st-ok); font-weight: 600; }
.tag-repl { display: inline-block; margin-left: 6px; padding: 0 6px; border-radius: 4px; background: #fff3e0; color: var(--st-warn); font-size: 11px; }
.adopt-bar { display: flex; justify-content: space-between; gap: 12px; align-items: center; flex-wrap: wrap; background: #f6f8f6; border: 1px dashed var(--border); border-radius: 8px; padding: 10px 12px; margin-bottom: 14px; }
.adopt-status { font-size: 13px; }
.ok-text { color: var(--st-ok); font-weight: 600; }
.warn-text { color: var(--st-warn); font-weight: 600; }
.input-small { min-height: 36px; border: 1px solid #9eafa4; border-radius: 6px; padding: 6px 10px; font: inherit; width: 150px; }
.block-title { margin: 16px 0 8px; font-size: 14px; }
.result-cell { font-size: 12px; white-space: nowrap; }
.warn-link { color: var(--st-err); }
.supplement-panel { margin-top: 14px; background: #fafbfc; }
.form-row { display: flex; flex-wrap: wrap; gap: 10px; align-items: flex-end; }
.form-row label { display: flex; flex-direction: column; gap: 4px; font-size: 12px; color: var(--muted); }
.form-row input, .form-row select { min-height: 36px; border: 1px solid #9eafa4; border-radius: 6px; padding: 6px 8px; font: inherit; }
.event-log { max-height: 260px; overflow-y: auto; border: 1px solid var(--border); border-radius: 8px; }
.event-row { display: grid; grid-template-columns: 44px 140px 170px 90px 1fr; gap: 8px; padding: 6px 10px; font-size: 12px; border-bottom: 1px solid #f0f2f5; align-items: baseline; }
.event-row.event-bad { background: #fef6f5; }
.event-seq { font-family: monospace; color: var(--muted); }
.event-at { color: var(--muted); }
.event-action { font-weight: 600; }
.event-actor { color: var(--muted); }
.event-msg { color: #374151; }
.st-placeholder { min-height: 240px; display: grid; place-items: center; color: var(--muted); }
.modal-wide { width: min(860px, 100%); }
.create-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 10px; }
.tube-edit-table { margin: 10px 0; }
.tube-edit-table input, .tube-edit-table select { width: 100%; min-height: 34px; border: 1px solid #9eafa4; border-radius: 6px; padding: 4px 8px; font: inherit; }
.modal-actions { justify-content: flex-end; margin-top: 14px; }
@media (max-width: 1100px) { .st-layout { grid-template-columns: 1fr; } .st-list { position: static; max-height: none; } }
@media (max-width: 720px) {
  .event-row { grid-template-columns: 36px 1fr; }
  .event-at, .event-actor { display: none; }
  .form-row label { flex: 1 1 130px; }
}
</style>
