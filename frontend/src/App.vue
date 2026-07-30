<script setup lang="ts">
import { computed, onMounted, onUnmounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  DataAnalysis, Document, Download, List, Lock, Monitor, Refresh, Search,
  Setting, Tickets, User, VideoPause, VideoPlay, Warning
} from '@element-plus/icons-vue'
import { api } from './api'

const authenticated = ref(Boolean(localStorage.getItem('kydw_token')))
const loginForm = reactive({ username: 'admin', password: '' })
const loginLoading = ref(false)
const active = ref('dashboard')
const loading = ref(false)
const dashboard = reactive<any>({})
const tasks = ref<any[]>([])
const runs = ref<any[]>([])
const projects = reactive<any>({ items: [], total: 0 })
const projectQuery = reactive({ page: 1, page_size: 20, keyword: '', status: '' })
const selectedProjects = ref<any[]>([])
const failures = ref<any[]>([])
const selectedFailures = ref<any[]>([])
const nodes = ref<any[]>([])
const logLines = ref<string[]>([])
const timeline = ref<any[]>([])
const calibration = ref<any>({})
const selectedCalibrationKeys = ref<string[]>([])
const showPhones = ref(false)
const taskDialog = ref(false)
const taskForm = reactive({ name: '', industry: '医药', subcategory: '化学原料药及制剂', project_version: '最后一个版本', investment_min: 5000, investment_max: null as number | null, investment_unit: '万', process_route: '原料--反应' })
const failureDetail = ref<any>(null)
let timer: number | undefined
let calibrationTimer: number | undefined
let clockTimer: number | undefined
const nowTick = ref(Date.now())

const latestRun = computed(() => dashboard.latest_run)
const runtime = computed(() => dashboard.runtime || {})
const today = computed(() => dashboard.today || {})
const waitRemaining = computed(() => {
  const started = Date.parse(runtime.value.action_started_at || '')
  const duration = Number(runtime.value.action_duration_ms || 0)
  if (!Number.isFinite(started) || !duration) return 0
  return Math.max(0, Math.ceil((started + duration - nowTick.value) / 1000))
})
const processFlow = computed(() => [
  { label: runtime.value.login_ok ? '登录信息正常' : '登录状态检查', ok: Boolean(runtime.value.login_ok) },
  { label: runtime.value.filter_ok ? '筛选条件正确' : '筛选条件检查', ok: Boolean(runtime.value.filter_ok) },
  { label: `第${runtime.value.current_page || '-'}页`, ok: Boolean(runtime.value.current_page) },
  { label: `项目${runtime.value.current_page_item_index || '-'}/${runtime.value.current_page_item_total || '-'}`, ok: Boolean(runtime.value.current_page_item_index) },
  { label: `联系人${runtime.value.current_contact_index || '-'}/${runtime.value.current_contact_total || '-'}`, ok: Boolean(runtime.value.current_contact_index) },
  { label: runtime.value.current_step || '等待任务', active: true },
])
const canControl = computed(() => latestRun.value && ['running', 'pending'].includes(latestRun.value.status))
const canControlProbe = computed(() => dashboard.probe_status === 'running')
const canResume = computed(() => latestRun.value && ['paused','stopped','safe_paused','waiting_login','waiting_human'].includes(latestRun.value.status))
const canContinueLocalLimit = computed(() => latestRun.value && (
  latestRun.value.status === 'local_quota_paused' ||
  (latestRun.value.status === 'quota_paused' && /配置|configured|保护线/.test(latestRun.value.message || ''))
))
const canContinueWebsiteQuota = computed(() => latestRun.value && (
  latestRun.value.status === 'website_quota_paused' ||
  (latestRun.value.status === 'quota_paused' && !/配置|configured|保护线/.test(latestRun.value.message || ''))
))
const calibrationSteps = computed(() => calibration.value?.steps || [])
const calibrationBatchRunning = computed(() => ['running', 'stopping'].includes(calibration.value?.batch_status))
const calibrationStep = computed(() => {
  const state = calibration.value || dashboard.calibration || {}
  const steps = state.steps || []
  return steps[state.current_index || 0] || null
})
const calibrationContactGroups = computed(() => {
  const rows = calibrationStep.value?.node_results || []
  return rows.find((item: any) => item.label === '单位及全部联系人')?.groups || []
})
const calibrationContactResults = computed(() => {
  const rows = calibrationStep.value?.node_results || []
  return rows.find((item: any) => item.label === '联系人补全明细')?.items || []
})
const calibrationProjectSummary = computed(() => {
  const rows = calibrationStep.value?.node_results || []
  return rows.find((item: any) => ['提取汇总', '项目处理结果', '项目结果'].includes(item.label)) || null
})
const activeWorkflowStepKey = computed(() => {
  const stage = String(runtime.value.current_stage || '')
  if (/^login\.|^state\.|^browser\./.test(stage)) return 'open_home_check_login'
  if (stage === 'engineering.open') return 'click_engineering_tab'
  if (/^filter\./.test(stage)) return stage === 'filter.apply' ? 'select_medicine_api_preparation' : 'open_filter'
  if (stage === 'list.discover') return 'verify_list'
  if (stage === 'detail.open') return 'open_next_pending_project'
  if (/^detail\.(wait|ready|extract)/.test(stage)) return 'open_and_read_project_detail'
  if (/^contact\./.test(stage)) return 'unlock_and_save_contacts'
  if (/^result\./.test(stage)) return 'verify_project_result'
  if (stage === 'detail.close') return 'close_detail_return_list'
  if (stage === 'list.next_page') return 'next_page'
  return ''
})

async function login() {
  loginLoading.value = true
  try {
    const { data } = await api.post('/auth/login', loginForm)
    localStorage.setItem('kydw_token', data.token)
    authenticated.value = true
    ElMessage.success(`欢迎回来，${data.username}`)
    await refreshAll()
  } catch (error: any) {
    ElMessage.error(error.response?.data?.detail || '登录失败')
  } finally { loginLoading.value = false }
}

function logout() {
  localStorage.removeItem('kydw_token')
  authenticated.value = false
}

async function refreshAll() {
  if (!authenticated.value) return
  loading.value = true
  try {
    const [d, t, r, tl, c] = await Promise.all([api.get('/dashboard'), api.get('/tasks'), api.get('/runs'), api.get('/timeline'), api.get('/calibration')])
    Object.assign(dashboard, d.data)
    tasks.value = t.data
    runs.value = r.data
    timeline.value = tl.data
    calibration.value = c.data
    // 用户正在勾选补采项目时不替换表格数据，避免五秒轮询清空选择。
    if (active.value === 'projects' && !selectedProjects.value.length) await loadProjects()
    if (active.value === 'failures') failures.value = (await api.get('/failures')).data
    if (active.value === 'nodes') nodes.value = (await api.get('/nodes')).data
    if (active.value === 'logs') logLines.value = (await api.get('/logs')).data.lines
  } catch (error: any) {
    if (error.response?.status !== 401) ElMessage.error(error.response?.data?.detail || '刷新失败')
  } finally { loading.value = false }
}

async function changeView(view: string) {
  active.value = view
  await refreshAll()
}

async function loadProjects() {
  const { data } = await api.get('/projects', { params: projectQuery })
  Object.assign(projects, data)
}

async function queryProjects() {
  selectedProjects.value = []
  await loadProjects()
}

async function recoverSelectedProjects() {
  if (!selectedProjects.value.length) return ElMessage.warning('请先选择需要补采的项目')
  const eligible = selectedProjects.value.filter(item => ['discovered', 'detail_read', 'partial'].includes(item.status))
  if (eligible.length !== selectedProjects.value.length) {
    return ElMessage.warning('补采只支持待处理、已读取详情或半成功项目；失败项目请在失败中心处理')
  }
  const missingUrl = eligible.filter(item => !item.url)
  if (missingUrl.length) return ElMessage.warning(`有 ${missingUrl.length} 个项目缺少URL，暂时无法直接补采`)
  const names = eligible.slice(0, 3).map(item => item.name).join('、')
  try {
    await ElMessageBox.confirm(
      `将按当前选择顺序补采 ${eligible.length} 个项目：${names}${eligible.length > 3 ? '…' : ''}\n单项目最多执行 ${dashboard.reveal_limit_per_project || 20} 次“联系TA”，登录、网站额度或节点异常会立即暂停。`,
      eligible.length === 1 ? '确认单个补采测试' : '确认批量补采',
      { type: 'warning', confirmButtonText: '开始补采', cancelButtonText: '取消' }
    )
    const { data } = await api.post('/projects/recover', {
      project_ids: eligible.map(item => item.id),
      task_id: tasks.value[0]?.id,
    })
    selectedProjects.value = []
    ElMessage.success(`补采任务 #${data.run_id} 已启动，共 ${eligible.length} 个项目`)
    await refreshAll()
  } catch (error: any) {
    if (error === 'cancel' || error === 'close') return
    ElMessage.error(error.response?.data?.detail || '启动补采失败')
  }
}

async function startRun() {
  try {
    const { data } = await api.post('/runs/start', { task_id: tasks.value[0]?.id })
    ElMessage.success(`任务 #${data.run_id} 已启动`)
    await refreshAll()
  } catch (error: any) { ElMessage.error(error.response?.data?.detail || '启动失败') }
}

async function runAction(action: 'pause' | 'stop' | 'resume') {
  if (!latestRun.value) return
  await api.post(`/runs/${latestRun.value.id}/${action}`)
  ElMessage.success(action === 'pause' ? '已请求安全暂停' : action === 'stop' ? '已请求停止' : '已继续任务')
  await refreshAll()
}

async function continueLocalLimit() {
  if (!latestRun.value) return
  try {
    await ElMessageBox.confirm(
      `继续后会把当前项目的保护上限再增加 ${dashboard.reveal_limit_per_project || 20} 次，并从当前项目断点继续。网站额度提示不会被此按钮绕过。`,
      '继续当前项目',
      { type: 'warning', confirmButtonText: '确认继续', cancelButtonText: '取消' }
    )
    await api.post(`/runs/${latestRun.value.id}/continue-local-limit`)
    ElMessage.success('已增加当前项目保护额度并从断点继续')
    await refreshAll()
  } catch (error: any) {
    if (error === 'cancel' || error === 'close') return
    ElMessage.error(error.response?.data?.detail || '继续失败')
  }
}

async function continueWebsiteQuota() {
  if (!latestRun.value) return
  try {
    await ElMessageBox.confirm(
      '程序将从当前断点尝试继续一次，用于确认网站额度提示是否真实。如果网站再次提示额度耗尽，会立即再次暂停，不会自动循环尝试。',
      '尝试继续网站额度任务',
      { type: 'warning', confirmButtonText: '只尝试一次', cancelButtonText: '取消' }
    )
    await api.post(`/runs/${latestRun.value.id}/continue-website-quota`)
    ElMessage.success('已人工授权尝试继续一次')
    await refreshAll()
  } catch (error: any) {
    if (error === 'cancel' || error === 'close') return
    ElMessage.error(error.response?.data?.detail || '继续失败')
  }
}

async function startBrowserLogin() {
  await api.post('/browser/login')
  ElMessage.info('请在弹出的 Edge 中完成人工验证码登录')
  await refreshAll()
}

async function startProbe() {
  try {
    await api.post('/browser/probe')
    ElMessage.info('页面节点探测已启动，不会点击联系方式解密按钮')
    await refreshAll()
  } catch (error: any) { ElMessage.error(error.response?.data?.detail || '探测启动失败') }
}

async function probeAction(action: 'pause' | 'stop') {
  await api.post(`/browser/probe/${action}`)
  ElMessage.success(action === 'pause' ? '已请求暂停探测' : '已请求停止探测')
  await refreshAll()
}

async function calibrationAction(action: 'start' | 'run' | 'stop') {
  const paths: Record<string, string> = {
    start: '/calibration/start',
    run: '/calibration/step/run',
    stop: '/calibration/stop',
  }
  try {
    const { data } = await api.post(paths[action])
    calibration.value = data
    const messages: Record<string, string> = {
      start: '打点校准已开始',
      run: '当前步骤已执行，状态由你手动判断',
      stop: '打点校准已停止',
    }
    ElMessage.success(messages[action])
    await refreshAll()
  } catch (error: any) {
    ElMessage.error(error.response?.data?.detail || '校准操作失败')
  }
}

async function executeCalibrationStep(row: any, index: number) {
  await setCalibrationStep(row, index, false)
  await calibrationAction('run')
}

function selectCalibrationPreset(type: 'filter' | 'project' | 'all' | 'clear') {
  if (type === 'clear') {
    selectedCalibrationKeys.value = []
    return
  }
  const ranges: Record<string, string[]> = {
    filter: ['open_filter', 'select_medicine_api_preparation', 'select_version', 'fill_investment', 'fill_process_route', 'submit_search', 'verify_list'],
    project: ['open_next_pending_project', 'open_and_read_project_detail', 'unlock_and_save_contacts', 'verify_project_result', 'close_detail_return_list', 'check_page_remaining', 'next_page', 'verify_next_page'],
    all: calibrationSteps.value.map((step: any) => step.key),
  }
  selectedCalibrationKeys.value = ranges[type]
}

async function runSelectedCalibration(loop = false) {
  if (!selectedCalibrationKeys.value.length) return ElMessage.warning('请先勾选要执行的流程节点')
  const ordered = calibrationSteps.value.filter((step: any) => selectedCalibrationKeys.value.includes(step.key))
  const includesReveal = ordered.some((step: any) => step.key === 'unlock_and_save_contacts')
  const summary = ordered.map((step: any) => step.label).join(' → ')
  try {
    await ElMessageBox.confirm(
      `${loop ? '将调用正式任务引擎持续循环，直到任务完成、人工暂停或检测到异常。' : '包含完整项目流程时，将调用正式任务引擎完整处理一个项目、返回列表并停止。'}${includesReveal ? '所选范围包含“联系TA”付费解锁节点，请确认额度设置。' : ''}\n执行顺序：${summary}`,
      loop ? '确认循环执行所选节点' : '确认顺序执行所选节点',
      { type: includesReveal || loop ? 'warning' : 'info', confirmButtonText: loop ? '开始循环' : '开始执行', cancelButtonText: '取消' }
    )
    const { data } = await api.post('/calibration/steps/run', { keys: selectedCalibrationKeys.value, repeat: loop ? 0 : 1 })
    calibration.value = data
    ElMessage.success(loop ? '所选节点已开始循环执行' : '所选节点已开始按顺序执行')
    await refreshAll()
  } catch (error: any) {
    if (error === 'cancel' || error === 'close') return
    ElMessage.error(error.response?.data?.detail || '启动节点队列失败')
  }
}

async function setCalibrationStep(row: any, index: number, notify = true) {
  try {
    const { data } = await api.post('/calibration/step/set', { key: row.key, index })
    calibration.value = data
    if (notify) ElMessage.success(`已切换到：${row.label}`)
    await refreshAll()
  } catch (error: any) {
    ElMessage.error(error.response?.data?.detail || '切换步骤失败')
  }
}

async function markCalibrationOk(row?: any, index?: number) {
  try {
    if (row && typeof index === 'number') {
      await setCalibrationStep(row, index, false)
    }
    const { data } = await api.post('/calibration/step/mark-ok', { note: '' })
    calibration.value = data
    ElMessage.success('已标记正确')
    await refreshAll()
  } catch (error: any) {
    ElMessage.error(error.response?.data?.detail || '标记正确失败')
  }
}

async function markCalibrationNeedsFix(row?: any) {
  try {
    if (row) {
      await api.post('/calibration/step/set', { key: row.key })
    }
    const { value } = await ElMessageBox.prompt('请简单描述这个节点哪里错了，方便后续修复', '标记节点有误', {
      confirmButtonText: '标记',
      cancelButtonText: '取消',
      inputPlaceholder: '例如：这里不该勾选医药大类，只能选子项',
    })
    const { data } = await api.post('/calibration/step/needs-fix', { reason: value || '' })
    calibration.value = data
    ElMessage.warning('已标记节点有误')
    await refreshAll()
  } catch (error: any) {
    if (error === 'cancel') return
    ElMessage.error(error.response?.data?.detail || '标记节点有误失败')
  }
}

async function noteCalibrationStep(row?: any, index?: number) {
  try {
    if (row && typeof index === 'number') {
      await setCalibrationStep(row, index, false)
    }
    const current = row?.note || calibrationStep.value?.note || ''
    const { value } = await ElMessageBox.prompt('给这个节点添加备注，方便后续 AI 调整', '节点备注', {
      confirmButtonText: '保存',
      cancelButtonText: '取消',
      inputValue: current,
      inputPlaceholder: '例如：执行没问题；但标题要去掉 V1',
    })
    const { data } = await api.post('/calibration/step/note', { note: value || '' })
    calibration.value = data
    ElMessage.success('备注已保存')
    await refreshAll()
  } catch (error: any) {
    if (error === 'cancel') return
    ElMessage.error(error.response?.data?.detail || '保存备注失败')
  }
}

function calibrationRowClass({ rowIndex }: any) {
  return rowIndex === (calibration.value?.current_index || 0) ? 'current-calibration-row' : ''
}

function briefText(value: any, length = 80) {
  const text = String(value || '').replace(/\s+/g, ' ').trim()
  return text.length > length ? `${text.slice(0, length)}…` : text
}

function formatJson(value: any) {
  if (!value || (Array.isArray(value) && !value.length)) return '-'
  try {
    return JSON.stringify(value, null, 2)
  } catch {
    return String(value)
  }
}

function formatDateTime(value: string | null | undefined) {
  if (!value) return '-'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  return date.toLocaleString('zh-CN', { hour12: false })
}

async function terminateAutomation() {
  await ElMessageBox.confirm(
    '将终结当前自动化控制。浏览器窗口会尽量保留给人工处理，程序不会继续点击页面。',
    '终结自动化',
    { type: 'warning', confirmButtonText: '终结自动化', cancelButtonText: '取消' }
  )
  await api.post('/automation/terminate')
  ElMessage.success('已请求终结自动化')
  await refreshAll()
}

async function retrySelected() {
  if (!selectedFailures.value.length) return ElMessage.warning('请人工选择要重试的记录')
  const names = selectedFailures.value.slice(0, 5).map(item => item.project_name).join('、')
  await ElMessageBox.confirm(
    `将严格按照当前选择顺序重试 ${selectedFailures.value.length} 个项目：${names}${selectedFailures.value.length > 5 ? '…' : ''}`,
    '确认人工批量重试', { type: 'warning', confirmButtonText: '开始重试' }
  )
  const ids = selectedFailures.value.map(item => item.project_id)
  const { data } = await api.post('/failures/retry', { project_ids: ids, task_id: tasks.value[0]?.id })
  ElMessage.success(`人工重试任务 #${data.run_id} 已启动`)
  await refreshAll()
}

async function retryOne(row: any) {
  selectedFailures.value = [row]
  await retrySelected()
}

async function createTask() {
  try {
    await api.post('/tasks', taskForm)
    taskDialog.value = false
    ElMessage.success('筛选任务已创建，首次运行前会严格探测页面条件')
    await refreshAll()
  } catch (error: any) { ElMessage.error(error.response?.data?.detail || '创建失败') }
}

async function openEvidence(path: string) {
  if (!path) return
  const response = await api.get('/evidence', { params: { path }, responseType: 'blob' })
  window.open(URL.createObjectURL(response.data), '_blank')
}

function maskPhone(phone: string) {
  if (showPhones.value || !phone) return phone
  return phone.replace(/(1\d{2})\d{4}(\d{4})/, '$1****$2')
}

async function exportExcel() {
  const response = await api.get('/export', { responseType: 'blob' })
  const url = URL.createObjectURL(response.data)
  const link = document.createElement('a')
  link.href = url
  link.download = `contacts-${new Date().toISOString().slice(0, 10)}.xlsx`
  link.click()
  URL.revokeObjectURL(url)
}

function statusType(status: string) {
  if (['completed', 'ready', 'ok'].includes(status)) return 'success'
  if (['failed', 'filter_blocked', 'missing'].includes(status)) return 'danger'
  if (['running', 'pending'].includes(status)) return 'primary'
  return 'warning'
}

function stageStatus(step: any) {
  if (!runtime.value?.current_stage) return 'wait'
  if (step.key === runtime.value.current_stage) return 'process'
  const steps = runtime.value.flow_steps || []
  const currentIndex = steps.findIndex((item: any) => item.key === runtime.value.current_stage)
  const stepIndex = steps.findIndex((item: any) => item.key === step.key)
  return currentIndex >= 0 && stepIndex >= 0 && stepIndex < currentIndex ? 'finish' : 'wait'
}

function timelineType(level: string) {
  if (level === '错误' || level === '严重') return 'danger'
  if (level === '警告') return 'warning'
  return 'primary'
}

function openRuntimeUrl() {
  const url = runtime.value?.current_project_url || runtime.value?.current_url
  if (url) window.open(url, '_blank')
}

function onAuthExpired() { authenticated.value = false }

onMounted(async () => {
  window.addEventListener('kydw-auth-expired', onAuthExpired)
  if (authenticated.value) await refreshAll()
  timer = window.setInterval(() => authenticated.value && refreshAll(), 5000)
  calibrationTimer = window.setInterval(async () => {
    if (!authenticated.value || !calibrationBatchRunning.value) return
    try {
      calibration.value = (await api.get('/calibration')).data
    } catch { /* 常规刷新会统一处理认证及错误 */ }
  }, 750)
  clockTimer = window.setInterval(() => { nowTick.value = Date.now() }, 250)
})
onUnmounted(() => {
  window.removeEventListener('kydw-auth-expired', onAuthExpired)
  if (timer) window.clearInterval(timer)
  if (calibrationTimer) window.clearInterval(calibrationTimer)
  if (clockTimer) window.clearInterval(clockTimer)
})
</script>

<template>
  <div v-if="!authenticated" class="login-shell">
    <div class="login-art">
      <div class="brand-mark">K</div>
      <h1>科易多闻采集工作台</h1>
      <p>稳定采集 · 严格筛选 · 人工可控</p>
      <div class="login-feature"><Lock />筛选条件异常时自动停止，保护联系方式额度</div>
    </div>
    <el-card class="login-card" shadow="always">
      <h2>登录管理控制台</h2>
      <p class="muted">仅限授权的局域网用户使用</p>
      <el-form label-position="top" @submit.prevent="login">
        <el-form-item label="账号"><el-input v-model="loginForm.username" size="large" :prefix-icon="User" /></el-form-item>
        <el-form-item label="密码"><el-input v-model="loginForm.password" type="password" show-password size="large" :prefix-icon="Lock" /></el-form-item>
        <el-button type="primary" size="large" native-type="submit" :loading="loginLoading" class="full">进入工作台</el-button>
      </el-form>
    </el-card>
  </div>

  <el-container v-else class="app-shell">
    <el-aside width="224px" class="sidebar">
      <div class="logo"><div class="brand-mark small">K</div><span>采集工作台</span></div>
      <el-menu :default-active="active" @select="changeView" class="nav" background-color="transparent" text-color="#b7c3d4" active-text-color="#fff">
        <el-menu-item index="dashboard"><el-icon><DataAnalysis /></el-icon>运行总览</el-menu-item>
        <el-menu-item index="tasks"><el-icon><Tickets /></el-icon>任务与筛选</el-menu-item>
        <el-menu-item index="projects"><el-icon><List /></el-icon>项目联系人</el-menu-item>
        <el-menu-item index="failures"><el-icon><Warning /></el-icon>失败中心<el-badge v-if="dashboard.projects_failed" :value="dashboard.projects_failed" /></el-menu-item>
        <el-menu-item index="nodes"><el-icon><Monitor /></el-icon>节点健康</el-menu-item>
        <el-menu-item index="logs"><el-icon><Document /></el-icon>运行日志</el-menu-item>
      </el-menu>
      <div class="sidebar-footer"><el-button text @click="logout">退出控制台</el-button></div>
    </el-aside>

    <el-container>
      <el-header class="topbar">
        <div><h2>{{ active === 'dashboard' ? '运行总览' : active === 'tasks' ? '任务与筛选' : active === 'projects' ? '项目联系人' : active === 'failures' ? '失败中心' : active === 'nodes' ? '节点健康' : '运行日志' }}</h2><span class="muted">{{ new Date().toLocaleDateString('zh-CN') }}</span></div>
        <div class="top-actions"><el-tag :type="dashboard.login_status === 'ready' ? 'success' : 'warning'">网站会话：{{ dashboard.login_status || '未知' }}</el-tag><el-button :icon="Refresh" @click="refreshAll">刷新</el-button></div>
      </el-header>

      <el-main v-loading="loading" class="content">
        <template v-if="active === 'dashboard'">
          <el-alert v-if="!dashboard.reveal_enabled" title="当前为安全调试模式：不会点击联系方式解密按钮" type="warning" show-icon :closable="false" />
          <details class="dashboard-section" open>
            <summary>数据概览</summary>
            <div class="stats-grid">
              <el-card><div class="stat-label">项目总数</div><div class="stat-value">{{ dashboard.projects_total || 0 }}</div><div class="stat-foot">含旧表去重种子</div></el-card>
              <el-card><div class="stat-label">全部联系人完整</div><div class="stat-value success">{{ dashboard.projects_completed || 0 }}</div><div class="stat-foot">半成功 {{ dashboard.projects_partial || 0 }} 个（至少一人可联系）</div></el-card>
              <el-card><div class="stat-label">待处理</div><div class="stat-value primary">{{ dashboard.projects_pending || 0 }}</div><div class="stat-foot">按断点顺序继续</div></el-card>
              <el-card><div class="stat-label">失败待人工处理</div><div class="stat-value danger">{{ dashboard.projects_failed || 0 }}</div><div class="stat-foot">由人工选择重试</div></el-card>
            </div>
          </details>
          <details class="dashboard-section" open>
            <summary>当前处理</summary>
            <el-card class="run-card monitor-card">
            <template #header>
              <div class="card-head">
                <div><strong>当前处理</strong><span class="monitor-subtitle">无需盯浏览器，也能看到采集走到哪里</span></div>
                <div class="monitor-status">
                  <el-tag :type="runtime.control_released ? 'success' : 'warning'">{{ runtime.control_released ? '浏览器已释放' : '自动化接管中' }}</el-tag>
                  <el-tag :type="statusType(runtime.status || 'idle')">{{ runtime.mode || 'idle' }} / {{ runtime.status || 'idle' }}</el-tag>
                </div>
              </div>
            </template>
            <div class="process-rail">
              <template v-for="(item, index) in processFlow" :key="`${item.label}-${index}`">
                <span class="process-chip" :class="{ ok: item.ok, active: item.active }">{{ item.label }}<b v-if="item.ok">✓</b></span>
                <span v-if="index < processFlow.length - 1" class="process-arrow">→</span>
              </template>
            </div>
            <div class="monitor-body">
              <section class="action-focus">
                <div class="action-eyebrow">正在执行 · {{ runtime.current_stage || 'idle' }}</div>
                <h3>{{ runtime.current_step || '当前没有运行任务' }}</h3>
                <p>{{ runtime.message || latestRun?.message || '等待启动任务' }}</p>
                <div v-if="waitRemaining" class="wait-pill">页面稳定等待中，约 {{ waitRemaining }} 秒</div>
                <div class="context-grid">
                  <div><span>页码</span><strong>{{ runtime.current_page || '-' }}</strong></div>
                  <div><span>项目进度</span><strong>{{ runtime.current_page_item_index || '-' }}/{{ runtime.current_page_item_total || '-' }}</strong></div>
                  <div><span>本页已完成</span><strong>{{ runtime.page_completed_count || 0 }}</strong></div>
                  <div><span>本页待采</span><strong>{{ runtime.page_pending_count || 0 }}</strong></div>
                  <div><span>联系人进度</span><strong>{{ runtime.current_contact_index || '-' }}/{{ runtime.current_contact_total || '-' }}</strong></div>
                  <div><span>当前项目联系TA</span><strong>{{ latestRun?.current_project_reveal_count || runtime.reveal_count || 0 }}/{{ latestRun?.current_project_reveal_limit || runtime.reveal_limit || dashboard.reveal_limit_per_project || 20 }}</strong></div>
                </div>
              </section>
              <section class="entity-focus">
                <div class="entity-row"><span>当前项目</span><a v-if="runtime.current_project_url || runtime.current_url" href="#" @click.prevent="openRuntimeUrl">{{ runtime.current_project || '打开当前项目' }}</a><strong v-else>{{ runtime.current_project || '-' }}</strong></div>
                <div class="entity-row"><span>单位</span><strong>{{ runtime.current_company || '-' }}<small v-if="runtime.current_company_count"> · 共 {{ runtime.current_company_count }} 家</small></strong></div>
                <div class="entity-row"><span>当前联系人</span><strong>{{ runtime.current_contact_name || '-' }} <small>{{ runtime.current_contact_phone || '' }}</small></strong></div>
                <div class="latest-result" :class="runtime.last_result_status || ''">
                  <span>最近结果</span>
                  <strong>{{ runtime.last_result_name || '暂无' }} {{ runtime.last_result_phone || '' }}</strong>
                </div>
              </section>
            </div>
            <div class="today-strip">
              <div><span>今日联系TA</span><strong>{{ today.reveal_clicks || 0 }}</strong></div>
              <div><span>成功解锁</span><strong>{{ today.reveal_success_estimated ? '≈' : '' }}{{ today.reveal_success || 0 }}</strong></div>
              <div><span>今日完成项目</span><strong>{{ today.completed || 0 }}</strong></div>
              <div><span>新增联系人</span><strong>{{ today.contacts || 0 }}</strong></div>
              <div><span>discovered</span><strong>{{ today.discovered || 0 }}</strong></div>
              <div><span>partial</span><strong>{{ today.partial || 0 }}</strong></div>
              <div><span>failed</span><strong>{{ today.failed || 0 }}</strong></div>
              <div><span>额度提示</span><strong>{{ today.quota_prompts || 0 }}</strong></div>
            </div>
            <div class="action-row">
              <el-button type="primary" :icon="VideoPlay" :disabled="canControl" @click="startRun">{{ canControl ? '任务运行中' : '启动任务' }}</el-button>
              <el-button :icon="VideoPause" :disabled="!canControl" @click="runAction('pause')">暂停并释放控制</el-button>
              <el-button type="success" plain :disabled="!canResume || canControl" @click="runAction('resume')">继续任务</el-button>
              <el-button v-if="canContinueLocalLimit" type="warning" @click="continueLocalLimit">继续当前项目（增加保护额度）</el-button>
              <el-button v-if="canContinueWebsiteQuota" type="warning" plain @click="continueWebsiteQuota">尝试继续（网站额度）</el-button>
              <el-button type="danger" plain :disabled="!canControl" @click="runAction('stop')">结束当前任务</el-button>
            </div>
            <div class="embedded-timeline">
              <div class="embedded-head"><strong>运行时间轴</strong><span>显示最近三条，向下滚动查看历史</span></div>
              <div class="runtime-timeline-scroll compact">
                <div v-for="item in timeline.slice().reverse().slice(0, 80)" :key="`${item.time}-${item.stage}-${item.message}`" class="runtime-event">
                  <time>{{ item.time }}</time>
                  <el-tag size="small" :type="timelineType(item.level)">{{ item.level }}</el-tag>
                  <div><strong>【{{ item.module }}】{{ item.message }}</strong><small>{{ item.stage }}</small></div>
                </div>
                <el-empty v-if="!timeline.length" description="暂无运行事件" :image-size="48" />
              </div>
            </div>
            </el-card>
          </details>
          <details class="debug-section">
            <summary>打点校准与调试工具</summary>
            <el-card class="run-card calibration-card">
            <template #header>
              <div class="card-head">
                <span>打点式探测校准</span>
                <el-tag :type="statusType(calibration.status || 'idle')">{{ calibration.status || 'idle' }}</el-tag>
              </div>
            </template>
            <el-alert
              title="单节点用于校准；包含完整项目闭环时，顺序执行会调用正式引擎处理一个项目后停止，循环执行与启动任务使用同一正式引擎。异常会立即暂停并保留现场。"
              type="info"
              show-icon
              :closable="false"
            />
            <div class="calibration-workbench">
              <aside class="calibration-flow">
                <div class="flow-head">
                  <div>
                    <strong>流程节点</strong>
                    <p class="muted">点击节点即可切换当前步骤</p>
                  </div>
                  <el-button size="small" type="primary" plain @click="calibrationAction('start')">开始</el-button>
                </div>
                <div class="flow-presets">
                  <el-button size="small" @click="selectCalibrationPreset('filter')">筛选条件</el-button>
                  <el-button size="small" @click="selectCalibrationPreset('project')">项目循环</el-button>
                  <el-button size="small" @click="selectCalibrationPreset('all')">全选</el-button>
                  <el-button size="small" text @click="selectCalibrationPreset('clear')">清空</el-button>
                </div>
                <div class="batch-panel">
                  <div class="batch-summary">
                    <span>已选 {{ selectedCalibrationKeys.length }} 个</span>
                    <el-tag v-if="calibration.batch_status && calibration.batch_status !== 'idle'" size="small" :type="statusType(calibration.batch_status)">{{ calibration.batch_status }}</el-tag>
                  </div>
                  <div v-if="calibration.batch_status && calibration.batch_status !== 'idle'" class="batch-message">
                    第 {{ calibration.batch_cycle || 0 }} 轮 · 已完成 {{ calibration.batch_completed || 0 }}{{ calibration.batch_total ? `/${calibration.batch_total}` : '' }}<br />
                    {{ calibration.batch_message }}
                  </div>
                  <div class="batch-actions">
                    <el-button size="small" type="primary" :disabled="calibrationBatchRunning || !selectedCalibrationKeys.length" @click="runSelectedCalibration(false)">顺序执行</el-button>
                    <el-button size="small" type="warning" :disabled="calibrationBatchRunning || !selectedCalibrationKeys.length" @click="runSelectedCalibration(true)">循环所选</el-button>
                    <el-button size="small" :disabled="!canControl" @click="runAction('pause')">暂停</el-button>
                    <el-button size="small" type="success" plain :disabled="!canResume" @click="runAction('resume')">继续</el-button>
                    <el-button size="small" type="danger" plain :disabled="!calibrationBatchRunning" @click="calibrationAction('stop')">停止队列</el-button>
                  </div>
                </div>
                <div class="flow-list">
                  <template v-for="(step, index) in calibrationSteps" :key="step.key">
                    <div v-if="index === 0 || calibrationSteps[index - 1]?.phase !== step.phase" class="flow-phase">
                      <strong>{{ step.phase }}</strong>
                      <span v-if="step.phase === 'C 分页循环'">下一页稳定后回到分页入口</span>
                      <span v-else-if="step.phase === 'D 项目循环'">当前页有待采项目时循环</span>
                      <span v-else-if="step.phase === 'D2 项目循环返回'">保存结果并返回项目循环决策</span>
                      <span v-else-if="step.phase === 'E 联系人循环'">当前项目内逐人循环并立即保存</span>
                    </div>
                    <div
                      class="flow-node"
                      :class="{
                        active: step.key === activeWorkflowStepKey || step.key === calibration.batch_current_key || (!activeWorkflowStepKey && !calibration.batch_current_key && index === (calibration.current_index || 0)),
                        processing: (step.key === activeWorkflowStepKey || step.key === calibration.batch_current_key) && (calibrationBatchRunning || canControl),
                        danger: step.status === 'failed' || step.status === 'needs_fix'
                      }"
                      @click="setCalibrationStep(step, index, false)"
                    >
                      <el-checkbox v-model="selectedCalibrationKeys" :value="step.key" class="flow-check" @click.stop />
                      <span class="flow-index">{{ index + 1 }}</span>
                      <span class="flow-content">
                        <span class="flow-title">{{ step.label }}</span>
                        <span class="flow-summary">{{ step.loop_note || briefText(step.last_error || step.human_note || step.message || step.description, 38) }}</span>
                      </span>
                      <span class="flow-tags">
                        <el-tag size="small" effect="plain">{{ step.node_type || '动作' }}</el-tag>
                        <el-tag size="small" :type="statusType(step.status)">{{ step.status }}</el-tag>
                      </span>
                    </div>
                  </template>
                </div>
              </aside>

              <section class="calibration-detail" v-if="calibrationStep">
                <div class="detail-hero">
                  <div>
                    <div class="detail-kicker">当前选中节点</div>
                    <h3>{{ calibrationStep.label }}</h3>
                    <p>{{ calibrationStep.description }}</p>
                    <div class="node-meta">
                      <el-tag size="small">{{ calibrationStep.phase || '未分组' }}</el-tag>
                      <el-tag size="small" effect="plain">{{ calibrationStep.node_type || '动作' }}</el-tag>
                      <span v-if="calibrationStep.loop_note" class="muted">{{ calibrationStep.loop_note }}</span>
                    </div>
                  </div>
                  <div class="detail-status">
                    <el-tag :type="statusType(calibrationStep.status)" size="large">{{ calibrationStep.status }}</el-tag>
                    <el-tag :type="calibration.control_released !== false ? 'success' : 'warning'" size="large">
                      {{ calibration.control_released !== false ? '已释放控制' : '执行中' }}
                    </el-tag>
                  </div>
                </div>

                <div class="detail-card action-panel">
                  <div class="section-title">节点操作</div>
                  <div class="action-row">
                    <el-button type="success" @click="calibrationAction('run')">执行此节点</el-button>
                    <el-button type="primary" plain @click="markCalibrationOk()">标记正确</el-button>
                    <el-button type="danger" plain @click="markCalibrationNeedsFix()">节点错误</el-button>
                    <el-button plain @click="noteCalibrationStep()">备注</el-button>
                  </div>
                </div>

                <div class="detail-grid">
                  <div class="detail-card">
                    <div class="section-title">程序视角</div>
                    <div class="kv"><span>最近执行</span><strong>{{ calibrationStep.last_run_status || '-' }}</strong></div>
                    <div class="kv"><span>结果说明</span><p>{{ calibrationStep.message || calibration.message || '-' }}</p></div>
                    <div class="kv error"><span>程序错误</span><p>{{ calibrationStep.last_error || '暂无程序错误' }}</p></div>
                    <div v-if="calibrationProjectSummary" class="business-summary">
                      <span v-if="calibrationProjectSummary.company_count !== undefined">单位 <strong>{{ calibrationProjectSummary.company_count }}</strong></span>
                      <span>联系人 <strong>{{ calibrationProjectSummary.resolved_contacts !== undefined ? `${calibrationProjectSummary.resolved_contacts}/${calibrationProjectSummary.total_contacts}` : calibrationProjectSummary.contact_count }}</strong></span>
                      <span v-if="calibrationProjectSummary.reveal_button_count !== undefined">联系TA <strong>{{ calibrationProjectSummary.reveal_button_count }}</strong></span>
                      <el-tag v-if="calibrationProjectSummary.status_label" :type="statusType(calibrationProjectSummary.status)">{{ calibrationProjectSummary.status_label }}</el-tag>
                    </div>
                    <div v-if="calibrationContactGroups.length" class="contact-groups">
                      <div v-for="group in calibrationContactGroups" :key="group.organization" class="contact-group-card">
                        <div class="contact-group-head"><strong>{{ group.organization }}</strong><el-tag v-if="group.unit_type" size="small" type="info">{{ group.unit_type }}</el-tag><el-tag size="small">{{ group.contact_count }} 人</el-tag></div>
                        <el-table :data="group.contacts" size="small" stripe>
                          <el-table-column type="index" label="#" width="46" />
                          <el-table-column prop="name" label="联系人（脱敏）" min-width="120" />
                          <el-table-column prop="phone" label="联系电话（脱敏）" min-width="145" />
                          <el-table-column prop="department" label="部门" min-width="110" show-overflow-tooltip />
                          <el-table-column prop="role" label="岗位" min-width="110" show-overflow-tooltip />
                          <el-table-column prop="responsibility" label="负责内容" min-width="150" show-overflow-tooltip />
                          <el-table-column prop="landline" label="座机" min-width="120" />
                          <el-table-column prop="wechat" label="微信" min-width="110" />
                          <el-table-column prop="company_address" label="公司地址" min-width="180" show-overflow-tooltip />
                          <el-table-column prop="email" label="邮箱" min-width="150" show-overflow-tooltip />
                          <el-table-column label="联系TA" width="90"><template #default="scope"><el-tag :type="scope.row.has_reveal ? 'success' : 'info'">{{ scope.row.has_reveal ? `按钮${Number(scope.row.reveal_index) + 1}` : '无' }}</el-tag></template></el-table-column>
                        </el-table>
                      </div>
                    </div>
                    <el-table v-if="calibrationContactResults.length" :data="calibrationContactResults" size="small" stripe class="contact-result-table">
                      <el-table-column prop="card_index" label="#" width="48" />
                      <el-table-column prop="organization" label="单位" min-width="150" show-overflow-tooltip />
                      <el-table-column prop="masked_name" label="原脱敏姓名" min-width="110" />
                      <el-table-column prop="masked_phone" label="原脱敏电话" min-width="135" />
                      <el-table-column prop="full_name" label="完整姓名" min-width="100" />
                      <el-table-column prop="full_phone" label="完整电话" min-width="130" />
                      <el-table-column prop="status" label="保存状态" min-width="120"><template #default="scope"><el-tag :type="scope.row.status === 'saved' || scope.row.status === 'visible_saved' ? 'success' : 'danger'">{{ scope.row.status }}</el-tag></template></el-table-column>
                    </el-table>
                    <details class="raw-result"><summary>查看原始程序结果</summary><pre class="code-box">{{ formatJson(calibrationStep.node_results) }}</pre></details>
                  </div>

                  <div class="detail-card">
                    <div class="section-title">人工视角</div>
                    <div class="kv"><span>人工备注</span><p>{{ calibrationStep.human_note || calibrationStep.note || '暂无人工备注' }}</p></div>
                    <div class="kv"><span>当前URL</span>
                      <a v-if="calibrationStep.url" :href="calibrationStep.url" target="_blank">{{ calibrationStep.url }}</a>
                      <p v-else>-</p>
                    </div>
                    <div class="evidence-actions">
                      <el-button v-if="calibrationStep.screenshot_path" @click="openEvidence(calibrationStep.screenshot_path)">查看截图</el-button>
                      <el-button v-if="calibrationStep.snapshot_path" @click="openEvidence(calibrationStep.snapshot_path)">查看DOM快照</el-button>
                    </div>
                    <div class="path-line" v-if="calibrationStep.screenshot_path">截图：{{ calibrationStep.screenshot_path }}</div>
                    <div class="path-line" v-if="calibrationStep.snapshot_path">快照：{{ calibrationStep.snapshot_path }}</div>
                  </div>
                </div>

                <div class="detail-card">
                  <div class="section-title">节点事件时间线</div>
                  <div class="node-timeline-scroll">
                    <el-timeline v-if="calibrationStep.events?.length">
                      <el-timeline-item
                        v-for="item in calibrationStep.events.slice().reverse()"
                        :key="`${item.time}-${item.type}-${item.message}`"
                        :timestamp="item.time"
                        :type="item.type?.includes('error') || item.type?.includes('blocked') || item.type?.includes('needs_fix') ? 'danger' : 'primary'"
                      >
                        <strong>{{ item.type }}</strong>
                        <div>{{ item.message }}</div>
                        <pre v-if="item.fields && Object.keys(item.fields).length" class="event-fields">{{ formatJson(item.fields) }}</pre>
                      </el-timeline-item>
                    </el-timeline>
                    <el-empty v-else description="这个节点还没有事件记录" :image-size="70" />
                  </div>
                </div>
              </section>

              <section class="calibration-detail" v-else>
                <el-empty description="还没有校准节点，请先开始校准" />
              </section>
            </div>
            </el-card>
          </details>
        </template>

        <template v-else-if="active === 'tasks'">
          <div class="page-actions"><el-button type="primary" :icon="Setting" @click="taskDialog = true">新建筛选任务</el-button></div>
          <details v-for="task in tasks" :key="task.id" class="dashboard-section" open>
            <summary>{{ task.name }}</summary>
            <el-card class="task-card">
            <template #header><div class="card-head"><div><strong>{{ task.name }}</strong><div class="muted">筛选任务 #{{ task.id }}</div></div><el-tag type="success">已启用</el-tag></div></template>
            <el-descriptions :column="3" border>
              <el-descriptions-item label="行业">{{ task.definition.industry }}</el-descriptions-item>
              <el-descriptions-item label="细分类">{{ task.definition.subcategory }}</el-descriptions-item>
              <el-descriptions-item label="项目版本">{{ task.definition.project_version }}</el-descriptions-item>
              <el-descriptions-item label="投资金额">≥ {{ task.definition.investment_min }} {{ task.definition.investment_unit }}</el-descriptions-item>
              <el-descriptions-item label="工艺路线">{{ task.definition.process_route }}</el-descriptions-item>
              <el-descriptions-item label="安全校验"><el-tag :type="task.last_verified?.ok ? 'success' : 'warning'">{{ task.last_verified?.ok ? '最近验证通过' : '等待首次验证' }}</el-tag></el-descriptions-item>
            </el-descriptions>
            </el-card>
          </details>
          <details class="dashboard-section" open><summary>最近运行记录</summary><el-card><template #header>最近运行记录</template><el-table :data="runs" stripe><el-table-column prop="id" label="编号" width="80" /><el-table-column prop="status" label="状态" width="140"><template #default="scope"><el-tag :type="statusType(scope.row.status)">{{ scope.row.status }}</el-tag></template></el-table-column><el-table-column prop="current_page" label="断点页" width="90" /><el-table-column prop="success_count" label="成功" width="90" /><el-table-column prop="failure_count" label="失败" width="90" /><el-table-column prop="message" label="说明" show-overflow-tooltip /></el-table></el-card></details>
        </template>

        <template v-else-if="active === 'projects'">
          <details class="dashboard-section" open><summary>项目联系人</summary><el-card>
            <div class="toolbar project-toolbar"><div class="toolbar-filters"><el-input v-model="projectQuery.keyword" placeholder="搜索项目名称或 URL" clearable :prefix-icon="Search" @keyup.enter="queryProjects" /><el-select v-model="projectQuery.status" placeholder="全部状态" clearable><el-option label="全部联系人完整" value="completed" /><el-option label="半成功（至少一人可联系）" value="partial" /><el-option label="失败" value="failed" /><el-option label="待处理" value="discovered" /></el-select><el-button type="primary" @click="queryProjects">查询</el-button><el-button @click="showPhones = !showPhones">{{ showPhones ? '隐藏完整电话' : '显示完整电话' }}</el-button><el-button :icon="Download" @click="exportExcel">导出 Excel</el-button></div><el-button type="primary" :disabled="!selectedProjects.length" @click="recoverSelectedProjects">补采<span v-if="selectedProjects.length">（已选 {{ selectedProjects.length }} 项）</span></el-button></div>
            <el-table :data="projects.items" row-key="id" stripe @selection-change="selectedProjects = $event">
              <el-table-column type="selection" width="48" />
              <el-table-column prop="name" label="项目名称" min-width="360"><template #default="scope"><a v-if="scope.row.url" :href="scope.row.url" target="_blank">{{ scope.row.name }}</a><span v-else>{{ scope.row.name }}</span></template></el-table-column>
              <el-table-column label="联系人" min-width="640"><template #default="scope"><div v-for="contact in scope.row.contacts" :key="contact.id" class="contact-record"><span class="contact-company">{{ contact.organization || '-' }}</span><strong>{{ contact.name }}</strong><span>{{ contact.department || '-' }}</span><span>{{ contact.role || '-' }}</span><span>{{ maskPhone(contact.phone) }}</span><small :title="contact.company_address">{{ contact.company_address || '-' }}</small></div></template></el-table-column>
              <el-table-column prop="status" label="状态" width="120"><template #default="scope"><el-tag :type="statusType(scope.row.status)">{{ scope.row.status }}</el-tag></template></el-table-column>
              <el-table-column label="采集批次" min-width="250"><template #default="scope"><div class="batch-cell"><strong>{{ scope.row.batch_name }}</strong><small v-if="scope.row.batch_signature">{{ scope.row.batch_signature.slice(0, 12) }}</small></div></template></el-table-column>
              <el-table-column label="采集时间" width="180"><template #default="scope">{{ formatDateTime(scope.row.collection_time) }}</template></el-table-column>
            </el-table>
            <el-pagination v-model:current-page="projectQuery.page" v-model:page-size="projectQuery.page_size" :total="projects.total" layout="total, prev, pager, next" @current-change="queryProjects" />
          </el-card></details>
        </template>

        <template v-else-if="active === 'failures'">
          <el-alert title="失败项目不会自动批量重试。请先人工选择单条验证，确认后再自行多选。" type="info" show-icon :closable="false" />
          <details class="dashboard-section" open><summary>失败项目与人工重试</summary><el-card>
            <div class="toolbar"><el-button type="primary" :disabled="!selectedFailures.length" @click="retrySelected">按选择顺序重试（{{ selectedFailures.length }}）</el-button><span class="muted">复选顺序即重试顺序</span></div>
            <el-table :data="failures" row-key="project_id" @selection-change="selectedFailures = $event" stripe>
              <el-table-column type="selection" width="48" /><el-table-column prop="project_name" label="项目" min-width="320"><template #default="scope"><a :href="scope.row.project_url" target="_blank">{{ scope.row.project_name }}</a></template></el-table-column>
              <el-table-column prop="error_code" label="错误类型" width="170"><template #default="scope"><el-tag type="danger">{{ scope.row.error_code }}</el-tag></template></el-table-column><el-table-column prop="stage" label="失败步骤" width="130" /><el-table-column prop="error_message" label="原因" min-width="260" show-overflow-tooltip /><el-table-column label="操作" width="150"><template #default="scope"><el-button link @click="failureDetail = scope.row">详情</el-button><el-button link type="primary" @click="retryOne(scope.row)">单条重试</el-button></template></el-table-column>
            </el-table>
          </el-card></details>
        </template>

        <template v-else-if="active === 'nodes'">
          <details class="dashboard-section" open><summary>页面节点健康</summary><el-card><template #header><div class="card-head"><span>页面节点健康</span><span class="muted">节点歧义或丢失时停止付费操作</span></div></template><el-table :data="nodes" stripe><el-table-column prop="page" label="页面" width="160" /><el-table-column prop="node" label="节点" width="200" /><el-table-column prop="status" label="状态" width="140"><template #default="scope"><el-tag :type="statusType(scope.row.status)">{{ scope.row.status }}</el-tag></template></el-table-column><el-table-column prop="match_count" label="匹配数" width="100" /><el-table-column prop="details" label="定位策略/错误" show-overflow-tooltip /></el-table></el-card></details>
        </template>

        <template v-else>
          <details class="dashboard-section" open><summary>结构化运行日志</summary><el-card class="log-card"><template #header><div class="card-head"><span>结构化运行日志</span><el-button :icon="Refresh" @click="refreshAll">刷新</el-button></div></template><pre>{{ logLines.join('\n') || '暂无日志' }}</pre></el-card></details>
        </template>
      </el-main>
    </el-container>

    <el-dialog v-model="taskDialog" title="新建筛选任务" width="640px">
      <el-form label-position="top">
        <el-form-item label="任务名称"><el-input v-model="taskForm.name" placeholder="例如：医药原料药重点项目" /></el-form-item>
        <div class="form-grid"><el-form-item label="行业"><el-input v-model="taskForm.industry" /></el-form-item><el-form-item label="细分类"><el-input v-model="taskForm.subcategory" /></el-form-item><el-form-item label="项目版本"><el-input v-model="taskForm.project_version" /></el-form-item><el-form-item label="投资下限（万）"><el-input-number v-model="taskForm.investment_min" :min="0" controls-position="right" /></el-form-item></div>
        <el-form-item label="工艺路线"><el-input v-model="taskForm.process_route" /></el-form-item>
        <el-alert title="首次执行会先读取页面真实选择状态；无法精确匹配时任务会停止。" type="info" :closable="false" />
      </el-form>
      <template #footer><el-button @click="taskDialog = false">取消</el-button><el-button type="primary" @click="createTask">保存任务</el-button></template>
    </el-dialog>

    <el-drawer v-model="failureDetail" title="失败诊断详情" size="520px">
      <template v-if="failureDetail">
        <el-descriptions :column="1" border>
          <el-descriptions-item label="项目">{{ failureDetail.project_name }}</el-descriptions-item><el-descriptions-item label="错误类型">{{ failureDetail.error_code }}</el-descriptions-item><el-descriptions-item label="失败步骤">{{ failureDetail.stage }}</el-descriptions-item><el-descriptions-item label="错误原因">{{ failureDetail.error_message }}</el-descriptions-item><el-descriptions-item label="失败时间">{{ failureDetail.created_at }}</el-descriptions-item>
        </el-descriptions>
        <div class="drawer-actions"><el-button v-if="failureDetail.screenshot_path" @click="openEvidence(failureDetail.screenshot_path)">查看错误截图</el-button><el-button v-if="failureDetail.snapshot_path" @click="openEvidence(failureDetail.snapshot_path)">查看脱敏页面快照</el-button><el-button type="primary" @click="retryOne(failureDetail)">人工单条重试</el-button></div>
      </template>
    </el-drawer>
  </el-container>
</template>
