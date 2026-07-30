import { computed, onMounted, onUnmounted, reactive, ref } from 'vue';
import { ElMessage, ElMessageBox } from 'element-plus';
import { DataAnalysis, Document, Download, List, Lock, Monitor, Refresh, Search, Setting, Tickets, User, VideoPause, VideoPlay, Warning } from '@element-plus/icons-vue';
import { api } from './api';
const authenticated = ref(Boolean(localStorage.getItem('kydw_token')));
const loginForm = reactive({ username: 'admin', password: '' });
const loginLoading = ref(false);
const active = ref('dashboard');
const loading = ref(false);
const dashboard = reactive({});
const tasks = ref([]);
const runs = ref([]);
const projects = reactive({ items: [], total: 0 });
const projectQuery = reactive({ page: 1, page_size: 20, keyword: '', status: '' });
const failures = ref([]);
const selectedFailures = ref([]);
const nodes = ref([]);
const logLines = ref([]);
const timeline = ref([]);
const calibration = ref({});
const selectedCalibrationKeys = ref([]);
const showPhones = ref(false);
const taskDialog = ref(false);
const taskForm = reactive({ name: '', industry: '医药', subcategory: '化学原料药及制剂', project_version: '最后一个版本', investment_min: 5000, investment_max: null, investment_unit: '万', process_route: '原料--反应' });
const failureDetail = ref(null);
let timer;
let calibrationTimer;
const latestRun = computed(() => dashboard.latest_run);
const runtime = computed(() => dashboard.runtime || {});
const canControl = computed(() => latestRun.value && ['running', 'pending'].includes(latestRun.value.status));
const canControlProbe = computed(() => dashboard.probe_status === 'running');
const canResume = computed(() => latestRun.value && ['paused', 'stopped', 'quota_paused', 'safe_paused', 'waiting_login', 'waiting_human'].includes(latestRun.value.status));
const calibrationSteps = computed(() => calibration.value?.steps || []);
const calibrationBatchRunning = computed(() => ['running', 'stopping'].includes(calibration.value?.batch_status));
const calibrationStep = computed(() => {
    const state = calibration.value || dashboard.calibration || {};
    const steps = state.steps || [];
    return steps[state.current_index || 0] || null;
});
const calibrationContactGroups = computed(() => {
    const rows = calibrationStep.value?.node_results || [];
    return rows.find((item) => item.label === '单位及全部联系人')?.groups || [];
});
const calibrationContactResults = computed(() => {
    const rows = calibrationStep.value?.node_results || [];
    return rows.find((item) => item.label === '联系人补全明细')?.items || [];
});
const calibrationProjectSummary = computed(() => {
    const rows = calibrationStep.value?.node_results || [];
    return rows.find((item) => ['提取汇总', '项目处理结果', '项目结果'].includes(item.label)) || null;
});
async function login() {
    loginLoading.value = true;
    try {
        const { data } = await api.post('/auth/login', loginForm);
        localStorage.setItem('kydw_token', data.token);
        authenticated.value = true;
        ElMessage.success(`欢迎回来，${data.username}`);
        await refreshAll();
    }
    catch (error) {
        ElMessage.error(error.response?.data?.detail || '登录失败');
    }
    finally {
        loginLoading.value = false;
    }
}
function logout() {
    localStorage.removeItem('kydw_token');
    authenticated.value = false;
}
async function refreshAll() {
    if (!authenticated.value)
        return;
    loading.value = true;
    try {
        const [d, t, r, tl, c] = await Promise.all([api.get('/dashboard'), api.get('/tasks'), api.get('/runs'), api.get('/timeline'), api.get('/calibration')]);
        Object.assign(dashboard, d.data);
        tasks.value = t.data;
        runs.value = r.data;
        timeline.value = tl.data;
        calibration.value = c.data;
        if (active.value === 'projects')
            await loadProjects();
        if (active.value === 'failures')
            failures.value = (await api.get('/failures')).data;
        if (active.value === 'nodes')
            nodes.value = (await api.get('/nodes')).data;
        if (active.value === 'logs')
            logLines.value = (await api.get('/logs')).data.lines;
    }
    catch (error) {
        if (error.response?.status !== 401)
            ElMessage.error(error.response?.data?.detail || '刷新失败');
    }
    finally {
        loading.value = false;
    }
}
async function changeView(view) {
    active.value = view;
    await refreshAll();
}
async function loadProjects() {
    const { data } = await api.get('/projects', { params: projectQuery });
    Object.assign(projects, data);
}
async function startRun() {
    try {
        const { data } = await api.post('/runs/start', { task_id: tasks.value[0]?.id });
        ElMessage.success(`任务 #${data.run_id} 已启动`);
        await refreshAll();
    }
    catch (error) {
        ElMessage.error(error.response?.data?.detail || '启动失败');
    }
}
async function runAction(action) {
    if (!latestRun.value)
        return;
    await api.post(`/runs/${latestRun.value.id}/${action}`);
    ElMessage.success(action === 'pause' ? '已请求安全暂停' : action === 'stop' ? '已请求停止' : '已继续任务');
    await refreshAll();
}
async function startBrowserLogin() {
    await api.post('/browser/login');
    ElMessage.info('请在弹出的 Edge 中完成人工验证码登录');
    await refreshAll();
}
async function startProbe() {
    try {
        await api.post('/browser/probe');
        ElMessage.info('页面节点探测已启动，不会点击联系方式解密按钮');
        await refreshAll();
    }
    catch (error) {
        ElMessage.error(error.response?.data?.detail || '探测启动失败');
    }
}
async function probeAction(action) {
    await api.post(`/browser/probe/${action}`);
    ElMessage.success(action === 'pause' ? '已请求暂停探测' : '已请求停止探测');
    await refreshAll();
}
async function calibrationAction(action) {
    const paths = {
        start: '/calibration/start',
        run: '/calibration/step/run',
        confirm: '/calibration/step/confirm',
        retry: '/calibration/step/retry',
        stop: '/calibration/stop',
    };
    try {
        const { data } = await api.post(paths[action]);
        calibration.value = data;
        const messages = {
            start: '打点校准已开始',
            run: '当前步骤已执行，状态由你手动判断',
            confirm: '已确认当前步骤并进入下一步',
            retry: '已准备重试当前步骤',
            stop: '打点校准已停止',
        };
        ElMessage.success(messages[action]);
        await refreshAll();
    }
    catch (error) {
        ElMessage.error(error.response?.data?.detail || '校准操作失败');
    }
}
async function executeCalibrationStep(row, index) {
    await setCalibrationStep(row, index, false);
    await calibrationAction('run');
}
function selectCalibrationPreset(type) {
    if (type === 'clear') {
        selectedCalibrationKeys.value = [];
        return;
    }
    const ranges = {
        filter: ['open_filter', 'select_medicine_api_preparation', 'select_version', 'fill_investment', 'fill_process_route', 'submit_search', 'verify_list'],
        project: ['open_next_pending_project', 'open_and_read_project_detail', 'unlock_and_save_contacts', 'verify_project_result', 'close_detail_return_list', 'check_page_remaining', 'next_page', 'verify_next_page'],
        all: calibrationSteps.value.map((step) => step.key),
    };
    selectedCalibrationKeys.value = ranges[type];
}
async function runSelectedCalibration(loop = false) {
    if (!selectedCalibrationKeys.value.length)
        return ElMessage.warning('请先勾选要执行的流程节点');
    const ordered = calibrationSteps.value.filter((step) => selectedCalibrationKeys.value.includes(step.key));
    const includesReveal = ordered.some((step) => step.key === 'unlock_and_save_contacts');
    const summary = ordered.map((step) => step.label).join(' → ');
    try {
        await ElMessageBox.confirm(`${loop ? '将持续循环执行，直到人工停止或检测到异常。' : '将执行一次。'}${includesReveal ? '所选范围包含“联系TA”付费解锁节点，请确认额度设置。' : ''}\n执行顺序：${summary}`, loop ? '确认循环执行所选节点' : '确认顺序执行所选节点', { type: includesReveal || loop ? 'warning' : 'info', confirmButtonText: loop ? '开始循环' : '开始执行', cancelButtonText: '取消' });
        const { data } = await api.post('/calibration/steps/run', { keys: selectedCalibrationKeys.value, repeat: loop ? 0 : 1 });
        calibration.value = data;
        ElMessage.success(loop ? '所选节点已开始循环执行' : '所选节点已开始按顺序执行');
        await refreshAll();
    }
    catch (error) {
        if (error === 'cancel' || error === 'close')
            return;
        ElMessage.error(error.response?.data?.detail || '启动节点队列失败');
    }
}
async function syncCalibrationState() {
    try {
        const { data } = await api.post('/calibration/sync');
        calibration.value = data;
        ElMessage.success('已根据浏览器现场同步当前步骤');
        await refreshAll();
    }
    catch (error) {
        ElMessage.error(error.response?.data?.detail || '同步当前状态失败');
    }
}
async function setCalibrationStep(row, index, notify = true) {
    try {
        const { data } = await api.post('/calibration/step/set', { key: row.key, index });
        calibration.value = data;
        if (notify)
            ElMessage.success(`已切换到：${row.label}`);
        await refreshAll();
    }
    catch (error) {
        ElMessage.error(error.response?.data?.detail || '切换步骤失败');
    }
}
async function markCalibrationOk(row, index) {
    try {
        if (row && typeof index === 'number') {
            await setCalibrationStep(row, index, false);
        }
        const { data } = await api.post('/calibration/step/mark-ok', { note: '' });
        calibration.value = data;
        ElMessage.success('已标记正确');
        await refreshAll();
    }
    catch (error) {
        ElMessage.error(error.response?.data?.detail || '标记正确失败');
    }
}
async function markCalibrationNeedsFix(row) {
    try {
        if (row) {
            await api.post('/calibration/step/set', { key: row.key });
        }
        const { value } = await ElMessageBox.prompt('请简单描述这个节点哪里错了，方便后续修复', '标记节点有误', {
            confirmButtonText: '标记',
            cancelButtonText: '取消',
            inputPlaceholder: '例如：这里不该勾选医药大类，只能选子项',
        });
        const { data } = await api.post('/calibration/step/needs-fix', { reason: value || '' });
        calibration.value = data;
        ElMessage.warning('已标记节点有误');
        await refreshAll();
    }
    catch (error) {
        if (error === 'cancel')
            return;
        ElMessage.error(error.response?.data?.detail || '标记节点有误失败');
    }
}
async function noteCalibrationStep(row, index) {
    try {
        if (row && typeof index === 'number') {
            await setCalibrationStep(row, index, false);
        }
        const current = row?.note || calibrationStep.value?.note || '';
        const { value } = await ElMessageBox.prompt('给这个节点添加备注，方便后续 AI 调整', '节点备注', {
            confirmButtonText: '保存',
            cancelButtonText: '取消',
            inputValue: current,
            inputPlaceholder: '例如：执行没问题；但标题要去掉 V1',
        });
        const { data } = await api.post('/calibration/step/note', { note: value || '' });
        calibration.value = data;
        ElMessage.success('备注已保存');
        await refreshAll();
    }
    catch (error) {
        if (error === 'cancel')
            return;
        ElMessage.error(error.response?.data?.detail || '保存备注失败');
    }
}
function calibrationRowClass({ rowIndex }) {
    return rowIndex === (calibration.value?.current_index || 0) ? 'current-calibration-row' : '';
}
function briefText(value, length = 80) {
    const text = String(value || '').replace(/\s+/g, ' ').trim();
    return text.length > length ? `${text.slice(0, length)}…` : text;
}
function formatJson(value) {
    if (!value || (Array.isArray(value) && !value.length))
        return '-';
    try {
        return JSON.stringify(value, null, 2);
    }
    catch {
        return String(value);
    }
}
function formatDateTime(value) {
    if (!value)
        return '-';
    const date = new Date(value);
    if (Number.isNaN(date.getTime()))
        return value;
    return date.toLocaleString('zh-CN', { hour12: false });
}
async function terminateAutomation() {
    await ElMessageBox.confirm('将终结当前自动化控制。浏览器窗口会尽量保留给人工处理，程序不会继续点击页面。', '终结自动化', { type: 'warning', confirmButtonText: '终结自动化', cancelButtonText: '取消' });
    await api.post('/automation/terminate');
    ElMessage.success('已请求终结自动化');
    await refreshAll();
}
async function retrySelected() {
    if (!selectedFailures.value.length)
        return ElMessage.warning('请人工选择要重试的记录');
    const names = selectedFailures.value.slice(0, 5).map(item => item.project_name).join('、');
    await ElMessageBox.confirm(`将严格按照当前选择顺序重试 ${selectedFailures.value.length} 个项目：${names}${selectedFailures.value.length > 5 ? '…' : ''}`, '确认人工批量重试', { type: 'warning', confirmButtonText: '开始重试' });
    const ids = selectedFailures.value.map(item => item.project_id);
    const { data } = await api.post('/failures/retry', { project_ids: ids, task_id: tasks.value[0]?.id });
    ElMessage.success(`人工重试任务 #${data.run_id} 已启动`);
    await refreshAll();
}
async function retryOne(row) {
    selectedFailures.value = [row];
    await retrySelected();
}
async function createTask() {
    try {
        await api.post('/tasks', taskForm);
        taskDialog.value = false;
        ElMessage.success('筛选任务已创建，首次运行前会严格探测页面条件');
        await refreshAll();
    }
    catch (error) {
        ElMessage.error(error.response?.data?.detail || '创建失败');
    }
}
async function openEvidence(path) {
    if (!path)
        return;
    const response = await api.get('/evidence', { params: { path }, responseType: 'blob' });
    window.open(URL.createObjectURL(response.data), '_blank');
}
function maskPhone(phone) {
    if (showPhones.value || !phone)
        return phone;
    return phone.replace(/(1\d{2})\d{4}(\d{4})/, '$1****$2');
}
async function exportExcel() {
    const response = await api.get('/export', { responseType: 'blob' });
    const url = URL.createObjectURL(response.data);
    const link = document.createElement('a');
    link.href = url;
    link.download = `contacts-${new Date().toISOString().slice(0, 10)}.xlsx`;
    link.click();
    URL.revokeObjectURL(url);
}
function statusType(status) {
    if (['completed', 'ready', 'ok'].includes(status))
        return 'success';
    if (['failed', 'filter_blocked', 'missing'].includes(status))
        return 'danger';
    if (['running', 'pending'].includes(status))
        return 'primary';
    return 'warning';
}
function stageStatus(step) {
    if (!runtime.value?.current_stage)
        return 'wait';
    if (step.key === runtime.value.current_stage)
        return 'process';
    const steps = runtime.value.flow_steps || [];
    const currentIndex = steps.findIndex((item) => item.key === runtime.value.current_stage);
    const stepIndex = steps.findIndex((item) => item.key === step.key);
    return currentIndex >= 0 && stepIndex >= 0 && stepIndex < currentIndex ? 'finish' : 'wait';
}
function timelineType(level) {
    if (level === '错误' || level === '严重')
        return 'danger';
    if (level === '警告')
        return 'warning';
    return 'primary';
}
function openRuntimeUrl() {
    const url = runtime.value?.current_project_url || runtime.value?.current_url;
    if (url)
        window.open(url, '_blank');
}
function onAuthExpired() { authenticated.value = false; }
onMounted(async () => {
    window.addEventListener('kydw-auth-expired', onAuthExpired);
    if (authenticated.value)
        await refreshAll();
    timer = window.setInterval(() => authenticated.value && refreshAll(), 5000);
    calibrationTimer = window.setInterval(async () => {
        if (!authenticated.value || !calibrationBatchRunning.value)
            return;
        try {
            calibration.value = (await api.get('/calibration')).data;
        }
        catch { /* 常规刷新会统一处理认证及错误 */ }
    }, 750);
});
onUnmounted(() => {
    window.removeEventListener('kydw-auth-expired', onAuthExpired);
    if (timer)
        window.clearInterval(timer);
    if (calibrationTimer)
        window.clearInterval(calibrationTimer);
});
debugger; /* PartiallyEnd: #3632/scriptSetup.vue */
const __VLS_ctx = {};
let __VLS_components;
let __VLS_directives;
if (!__VLS_ctx.authenticated) {
    __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
        ...{ class: "login-shell" },
    });
    __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
        ...{ class: "login-art" },
    });
    __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
        ...{ class: "brand-mark" },
    });
    __VLS_asFunctionalElement(__VLS_intrinsicElements.h1, __VLS_intrinsicElements.h1)({});
    __VLS_asFunctionalElement(__VLS_intrinsicElements.p, __VLS_intrinsicElements.p)({});
    __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
        ...{ class: "login-feature" },
    });
    const __VLS_0 = {}.Lock;
    /** @type {[typeof __VLS_components.Lock, ]} */ ;
    // @ts-ignore
    const __VLS_1 = __VLS_asFunctionalComponent(__VLS_0, new __VLS_0({}));
    const __VLS_2 = __VLS_1({}, ...__VLS_functionalComponentArgsRest(__VLS_1));
    const __VLS_4 = {}.ElCard;
    /** @type {[typeof __VLS_components.ElCard, typeof __VLS_components.elCard, typeof __VLS_components.ElCard, typeof __VLS_components.elCard, ]} */ ;
    // @ts-ignore
    const __VLS_5 = __VLS_asFunctionalComponent(__VLS_4, new __VLS_4({
        ...{ class: "login-card" },
        shadow: "always",
    }));
    const __VLS_6 = __VLS_5({
        ...{ class: "login-card" },
        shadow: "always",
    }, ...__VLS_functionalComponentArgsRest(__VLS_5));
    __VLS_7.slots.default;
    __VLS_asFunctionalElement(__VLS_intrinsicElements.h2, __VLS_intrinsicElements.h2)({});
    __VLS_asFunctionalElement(__VLS_intrinsicElements.p, __VLS_intrinsicElements.p)({
        ...{ class: "muted" },
    });
    const __VLS_8 = {}.ElForm;
    /** @type {[typeof __VLS_components.ElForm, typeof __VLS_components.elForm, typeof __VLS_components.ElForm, typeof __VLS_components.elForm, ]} */ ;
    // @ts-ignore
    const __VLS_9 = __VLS_asFunctionalComponent(__VLS_8, new __VLS_8({
        ...{ 'onSubmit': {} },
        labelPosition: "top",
    }));
    const __VLS_10 = __VLS_9({
        ...{ 'onSubmit': {} },
        labelPosition: "top",
    }, ...__VLS_functionalComponentArgsRest(__VLS_9));
    let __VLS_12;
    let __VLS_13;
    let __VLS_14;
    const __VLS_15 = {
        onSubmit: (__VLS_ctx.login)
    };
    __VLS_11.slots.default;
    const __VLS_16 = {}.ElFormItem;
    /** @type {[typeof __VLS_components.ElFormItem, typeof __VLS_components.elFormItem, typeof __VLS_components.ElFormItem, typeof __VLS_components.elFormItem, ]} */ ;
    // @ts-ignore
    const __VLS_17 = __VLS_asFunctionalComponent(__VLS_16, new __VLS_16({
        label: "账号",
    }));
    const __VLS_18 = __VLS_17({
        label: "账号",
    }, ...__VLS_functionalComponentArgsRest(__VLS_17));
    __VLS_19.slots.default;
    const __VLS_20 = {}.ElInput;
    /** @type {[typeof __VLS_components.ElInput, typeof __VLS_components.elInput, ]} */ ;
    // @ts-ignore
    const __VLS_21 = __VLS_asFunctionalComponent(__VLS_20, new __VLS_20({
        modelValue: (__VLS_ctx.loginForm.username),
        size: "large",
        prefixIcon: (__VLS_ctx.User),
    }));
    const __VLS_22 = __VLS_21({
        modelValue: (__VLS_ctx.loginForm.username),
        size: "large",
        prefixIcon: (__VLS_ctx.User),
    }, ...__VLS_functionalComponentArgsRest(__VLS_21));
    var __VLS_19;
    const __VLS_24 = {}.ElFormItem;
    /** @type {[typeof __VLS_components.ElFormItem, typeof __VLS_components.elFormItem, typeof __VLS_components.ElFormItem, typeof __VLS_components.elFormItem, ]} */ ;
    // @ts-ignore
    const __VLS_25 = __VLS_asFunctionalComponent(__VLS_24, new __VLS_24({
        label: "密码",
    }));
    const __VLS_26 = __VLS_25({
        label: "密码",
    }, ...__VLS_functionalComponentArgsRest(__VLS_25));
    __VLS_27.slots.default;
    const __VLS_28 = {}.ElInput;
    /** @type {[typeof __VLS_components.ElInput, typeof __VLS_components.elInput, ]} */ ;
    // @ts-ignore
    const __VLS_29 = __VLS_asFunctionalComponent(__VLS_28, new __VLS_28({
        modelValue: (__VLS_ctx.loginForm.password),
        type: "password",
        showPassword: true,
        size: "large",
        prefixIcon: (__VLS_ctx.Lock),
    }));
    const __VLS_30 = __VLS_29({
        modelValue: (__VLS_ctx.loginForm.password),
        type: "password",
        showPassword: true,
        size: "large",
        prefixIcon: (__VLS_ctx.Lock),
    }, ...__VLS_functionalComponentArgsRest(__VLS_29));
    var __VLS_27;
    const __VLS_32 = {}.ElButton;
    /** @type {[typeof __VLS_components.ElButton, typeof __VLS_components.elButton, typeof __VLS_components.ElButton, typeof __VLS_components.elButton, ]} */ ;
    // @ts-ignore
    const __VLS_33 = __VLS_asFunctionalComponent(__VLS_32, new __VLS_32({
        type: "primary",
        size: "large",
        nativeType: "submit",
        loading: (__VLS_ctx.loginLoading),
        ...{ class: "full" },
    }));
    const __VLS_34 = __VLS_33({
        type: "primary",
        size: "large",
        nativeType: "submit",
        loading: (__VLS_ctx.loginLoading),
        ...{ class: "full" },
    }, ...__VLS_functionalComponentArgsRest(__VLS_33));
    __VLS_35.slots.default;
    var __VLS_35;
    var __VLS_11;
    var __VLS_7;
}
else {
    const __VLS_36 = {}.ElContainer;
    /** @type {[typeof __VLS_components.ElContainer, typeof __VLS_components.elContainer, typeof __VLS_components.ElContainer, typeof __VLS_components.elContainer, ]} */ ;
    // @ts-ignore
    const __VLS_37 = __VLS_asFunctionalComponent(__VLS_36, new __VLS_36({
        ...{ class: "app-shell" },
    }));
    const __VLS_38 = __VLS_37({
        ...{ class: "app-shell" },
    }, ...__VLS_functionalComponentArgsRest(__VLS_37));
    var __VLS_40 = {};
    __VLS_39.slots.default;
    const __VLS_41 = {}.ElAside;
    /** @type {[typeof __VLS_components.ElAside, typeof __VLS_components.elAside, typeof __VLS_components.ElAside, typeof __VLS_components.elAside, ]} */ ;
    // @ts-ignore
    const __VLS_42 = __VLS_asFunctionalComponent(__VLS_41, new __VLS_41({
        width: "224px",
        ...{ class: "sidebar" },
    }));
    const __VLS_43 = __VLS_42({
        width: "224px",
        ...{ class: "sidebar" },
    }, ...__VLS_functionalComponentArgsRest(__VLS_42));
    __VLS_44.slots.default;
    __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
        ...{ class: "logo" },
    });
    __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
        ...{ class: "brand-mark small" },
    });
    __VLS_asFunctionalElement(__VLS_intrinsicElements.span, __VLS_intrinsicElements.span)({});
    const __VLS_45 = {}.ElMenu;
    /** @type {[typeof __VLS_components.ElMenu, typeof __VLS_components.elMenu, typeof __VLS_components.ElMenu, typeof __VLS_components.elMenu, ]} */ ;
    // @ts-ignore
    const __VLS_46 = __VLS_asFunctionalComponent(__VLS_45, new __VLS_45({
        ...{ 'onSelect': {} },
        defaultActive: (__VLS_ctx.active),
        ...{ class: "nav" },
        backgroundColor: "transparent",
        textColor: "#b7c3d4",
        activeTextColor: "#fff",
    }));
    const __VLS_47 = __VLS_46({
        ...{ 'onSelect': {} },
        defaultActive: (__VLS_ctx.active),
        ...{ class: "nav" },
        backgroundColor: "transparent",
        textColor: "#b7c3d4",
        activeTextColor: "#fff",
    }, ...__VLS_functionalComponentArgsRest(__VLS_46));
    let __VLS_49;
    let __VLS_50;
    let __VLS_51;
    const __VLS_52 = {
        onSelect: (__VLS_ctx.changeView)
    };
    __VLS_48.slots.default;
    const __VLS_53 = {}.ElMenuItem;
    /** @type {[typeof __VLS_components.ElMenuItem, typeof __VLS_components.elMenuItem, typeof __VLS_components.ElMenuItem, typeof __VLS_components.elMenuItem, ]} */ ;
    // @ts-ignore
    const __VLS_54 = __VLS_asFunctionalComponent(__VLS_53, new __VLS_53({
        index: "dashboard",
    }));
    const __VLS_55 = __VLS_54({
        index: "dashboard",
    }, ...__VLS_functionalComponentArgsRest(__VLS_54));
    __VLS_56.slots.default;
    const __VLS_57 = {}.ElIcon;
    /** @type {[typeof __VLS_components.ElIcon, typeof __VLS_components.elIcon, typeof __VLS_components.ElIcon, typeof __VLS_components.elIcon, ]} */ ;
    // @ts-ignore
    const __VLS_58 = __VLS_asFunctionalComponent(__VLS_57, new __VLS_57({}));
    const __VLS_59 = __VLS_58({}, ...__VLS_functionalComponentArgsRest(__VLS_58));
    __VLS_60.slots.default;
    const __VLS_61 = {}.DataAnalysis;
    /** @type {[typeof __VLS_components.DataAnalysis, ]} */ ;
    // @ts-ignore
    const __VLS_62 = __VLS_asFunctionalComponent(__VLS_61, new __VLS_61({}));
    const __VLS_63 = __VLS_62({}, ...__VLS_functionalComponentArgsRest(__VLS_62));
    var __VLS_60;
    var __VLS_56;
    const __VLS_65 = {}.ElMenuItem;
    /** @type {[typeof __VLS_components.ElMenuItem, typeof __VLS_components.elMenuItem, typeof __VLS_components.ElMenuItem, typeof __VLS_components.elMenuItem, ]} */ ;
    // @ts-ignore
    const __VLS_66 = __VLS_asFunctionalComponent(__VLS_65, new __VLS_65({
        index: "tasks",
    }));
    const __VLS_67 = __VLS_66({
        index: "tasks",
    }, ...__VLS_functionalComponentArgsRest(__VLS_66));
    __VLS_68.slots.default;
    const __VLS_69 = {}.ElIcon;
    /** @type {[typeof __VLS_components.ElIcon, typeof __VLS_components.elIcon, typeof __VLS_components.ElIcon, typeof __VLS_components.elIcon, ]} */ ;
    // @ts-ignore
    const __VLS_70 = __VLS_asFunctionalComponent(__VLS_69, new __VLS_69({}));
    const __VLS_71 = __VLS_70({}, ...__VLS_functionalComponentArgsRest(__VLS_70));
    __VLS_72.slots.default;
    const __VLS_73 = {}.Tickets;
    /** @type {[typeof __VLS_components.Tickets, ]} */ ;
    // @ts-ignore
    const __VLS_74 = __VLS_asFunctionalComponent(__VLS_73, new __VLS_73({}));
    const __VLS_75 = __VLS_74({}, ...__VLS_functionalComponentArgsRest(__VLS_74));
    var __VLS_72;
    var __VLS_68;
    const __VLS_77 = {}.ElMenuItem;
    /** @type {[typeof __VLS_components.ElMenuItem, typeof __VLS_components.elMenuItem, typeof __VLS_components.ElMenuItem, typeof __VLS_components.elMenuItem, ]} */ ;
    // @ts-ignore
    const __VLS_78 = __VLS_asFunctionalComponent(__VLS_77, new __VLS_77({
        index: "projects",
    }));
    const __VLS_79 = __VLS_78({
        index: "projects",
    }, ...__VLS_functionalComponentArgsRest(__VLS_78));
    __VLS_80.slots.default;
    const __VLS_81 = {}.ElIcon;
    /** @type {[typeof __VLS_components.ElIcon, typeof __VLS_components.elIcon, typeof __VLS_components.ElIcon, typeof __VLS_components.elIcon, ]} */ ;
    // @ts-ignore
    const __VLS_82 = __VLS_asFunctionalComponent(__VLS_81, new __VLS_81({}));
    const __VLS_83 = __VLS_82({}, ...__VLS_functionalComponentArgsRest(__VLS_82));
    __VLS_84.slots.default;
    const __VLS_85 = {}.List;
    /** @type {[typeof __VLS_components.List, ]} */ ;
    // @ts-ignore
    const __VLS_86 = __VLS_asFunctionalComponent(__VLS_85, new __VLS_85({}));
    const __VLS_87 = __VLS_86({}, ...__VLS_functionalComponentArgsRest(__VLS_86));
    var __VLS_84;
    var __VLS_80;
    const __VLS_89 = {}.ElMenuItem;
    /** @type {[typeof __VLS_components.ElMenuItem, typeof __VLS_components.elMenuItem, typeof __VLS_components.ElMenuItem, typeof __VLS_components.elMenuItem, ]} */ ;
    // @ts-ignore
    const __VLS_90 = __VLS_asFunctionalComponent(__VLS_89, new __VLS_89({
        index: "failures",
    }));
    const __VLS_91 = __VLS_90({
        index: "failures",
    }, ...__VLS_functionalComponentArgsRest(__VLS_90));
    __VLS_92.slots.default;
    const __VLS_93 = {}.ElIcon;
    /** @type {[typeof __VLS_components.ElIcon, typeof __VLS_components.elIcon, typeof __VLS_components.ElIcon, typeof __VLS_components.elIcon, ]} */ ;
    // @ts-ignore
    const __VLS_94 = __VLS_asFunctionalComponent(__VLS_93, new __VLS_93({}));
    const __VLS_95 = __VLS_94({}, ...__VLS_functionalComponentArgsRest(__VLS_94));
    __VLS_96.slots.default;
    const __VLS_97 = {}.Warning;
    /** @type {[typeof __VLS_components.Warning, ]} */ ;
    // @ts-ignore
    const __VLS_98 = __VLS_asFunctionalComponent(__VLS_97, new __VLS_97({}));
    const __VLS_99 = __VLS_98({}, ...__VLS_functionalComponentArgsRest(__VLS_98));
    var __VLS_96;
    if (__VLS_ctx.dashboard.projects_failed) {
        const __VLS_101 = {}.ElBadge;
        /** @type {[typeof __VLS_components.ElBadge, typeof __VLS_components.elBadge, ]} */ ;
        // @ts-ignore
        const __VLS_102 = __VLS_asFunctionalComponent(__VLS_101, new __VLS_101({
            value: (__VLS_ctx.dashboard.projects_failed),
        }));
        const __VLS_103 = __VLS_102({
            value: (__VLS_ctx.dashboard.projects_failed),
        }, ...__VLS_functionalComponentArgsRest(__VLS_102));
    }
    var __VLS_92;
    const __VLS_105 = {}.ElMenuItem;
    /** @type {[typeof __VLS_components.ElMenuItem, typeof __VLS_components.elMenuItem, typeof __VLS_components.ElMenuItem, typeof __VLS_components.elMenuItem, ]} */ ;
    // @ts-ignore
    const __VLS_106 = __VLS_asFunctionalComponent(__VLS_105, new __VLS_105({
        index: "nodes",
    }));
    const __VLS_107 = __VLS_106({
        index: "nodes",
    }, ...__VLS_functionalComponentArgsRest(__VLS_106));
    __VLS_108.slots.default;
    const __VLS_109 = {}.ElIcon;
    /** @type {[typeof __VLS_components.ElIcon, typeof __VLS_components.elIcon, typeof __VLS_components.ElIcon, typeof __VLS_components.elIcon, ]} */ ;
    // @ts-ignore
    const __VLS_110 = __VLS_asFunctionalComponent(__VLS_109, new __VLS_109({}));
    const __VLS_111 = __VLS_110({}, ...__VLS_functionalComponentArgsRest(__VLS_110));
    __VLS_112.slots.default;
    const __VLS_113 = {}.Monitor;
    /** @type {[typeof __VLS_components.Monitor, ]} */ ;
    // @ts-ignore
    const __VLS_114 = __VLS_asFunctionalComponent(__VLS_113, new __VLS_113({}));
    const __VLS_115 = __VLS_114({}, ...__VLS_functionalComponentArgsRest(__VLS_114));
    var __VLS_112;
    var __VLS_108;
    const __VLS_117 = {}.ElMenuItem;
    /** @type {[typeof __VLS_components.ElMenuItem, typeof __VLS_components.elMenuItem, typeof __VLS_components.ElMenuItem, typeof __VLS_components.elMenuItem, ]} */ ;
    // @ts-ignore
    const __VLS_118 = __VLS_asFunctionalComponent(__VLS_117, new __VLS_117({
        index: "logs",
    }));
    const __VLS_119 = __VLS_118({
        index: "logs",
    }, ...__VLS_functionalComponentArgsRest(__VLS_118));
    __VLS_120.slots.default;
    const __VLS_121 = {}.ElIcon;
    /** @type {[typeof __VLS_components.ElIcon, typeof __VLS_components.elIcon, typeof __VLS_components.ElIcon, typeof __VLS_components.elIcon, ]} */ ;
    // @ts-ignore
    const __VLS_122 = __VLS_asFunctionalComponent(__VLS_121, new __VLS_121({}));
    const __VLS_123 = __VLS_122({}, ...__VLS_functionalComponentArgsRest(__VLS_122));
    __VLS_124.slots.default;
    const __VLS_125 = {}.Document;
    /** @type {[typeof __VLS_components.Document, ]} */ ;
    // @ts-ignore
    const __VLS_126 = __VLS_asFunctionalComponent(__VLS_125, new __VLS_125({}));
    const __VLS_127 = __VLS_126({}, ...__VLS_functionalComponentArgsRest(__VLS_126));
    var __VLS_124;
    var __VLS_120;
    var __VLS_48;
    __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
        ...{ class: "sidebar-footer" },
    });
    const __VLS_129 = {}.ElButton;
    /** @type {[typeof __VLS_components.ElButton, typeof __VLS_components.elButton, typeof __VLS_components.ElButton, typeof __VLS_components.elButton, ]} */ ;
    // @ts-ignore
    const __VLS_130 = __VLS_asFunctionalComponent(__VLS_129, new __VLS_129({
        ...{ 'onClick': {} },
        text: true,
    }));
    const __VLS_131 = __VLS_130({
        ...{ 'onClick': {} },
        text: true,
    }, ...__VLS_functionalComponentArgsRest(__VLS_130));
    let __VLS_133;
    let __VLS_134;
    let __VLS_135;
    const __VLS_136 = {
        onClick: (__VLS_ctx.logout)
    };
    __VLS_132.slots.default;
    var __VLS_132;
    var __VLS_44;
    const __VLS_137 = {}.ElContainer;
    /** @type {[typeof __VLS_components.ElContainer, typeof __VLS_components.elContainer, typeof __VLS_components.ElContainer, typeof __VLS_components.elContainer, ]} */ ;
    // @ts-ignore
    const __VLS_138 = __VLS_asFunctionalComponent(__VLS_137, new __VLS_137({}));
    const __VLS_139 = __VLS_138({}, ...__VLS_functionalComponentArgsRest(__VLS_138));
    __VLS_140.slots.default;
    const __VLS_141 = {}.ElHeader;
    /** @type {[typeof __VLS_components.ElHeader, typeof __VLS_components.elHeader, typeof __VLS_components.ElHeader, typeof __VLS_components.elHeader, ]} */ ;
    // @ts-ignore
    const __VLS_142 = __VLS_asFunctionalComponent(__VLS_141, new __VLS_141({
        ...{ class: "topbar" },
    }));
    const __VLS_143 = __VLS_142({
        ...{ class: "topbar" },
    }, ...__VLS_functionalComponentArgsRest(__VLS_142));
    __VLS_144.slots.default;
    __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({});
    __VLS_asFunctionalElement(__VLS_intrinsicElements.h2, __VLS_intrinsicElements.h2)({});
    (__VLS_ctx.active === 'dashboard' ? '运行总览' : __VLS_ctx.active === 'tasks' ? '任务与筛选' : __VLS_ctx.active === 'projects' ? '项目联系人' : __VLS_ctx.active === 'failures' ? '失败中心' : __VLS_ctx.active === 'nodes' ? '节点健康' : '运行日志');
    __VLS_asFunctionalElement(__VLS_intrinsicElements.span, __VLS_intrinsicElements.span)({
        ...{ class: "muted" },
    });
    (new Date().toLocaleDateString('zh-CN'));
    __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
        ...{ class: "top-actions" },
    });
    const __VLS_145 = {}.ElTag;
    /** @type {[typeof __VLS_components.ElTag, typeof __VLS_components.elTag, typeof __VLS_components.ElTag, typeof __VLS_components.elTag, ]} */ ;
    // @ts-ignore
    const __VLS_146 = __VLS_asFunctionalComponent(__VLS_145, new __VLS_145({
        type: (__VLS_ctx.dashboard.login_status === 'ready' ? 'success' : 'warning'),
    }));
    const __VLS_147 = __VLS_146({
        type: (__VLS_ctx.dashboard.login_status === 'ready' ? 'success' : 'warning'),
    }, ...__VLS_functionalComponentArgsRest(__VLS_146));
    __VLS_148.slots.default;
    (__VLS_ctx.dashboard.login_status || '未知');
    var __VLS_148;
    const __VLS_149 = {}.ElButton;
    /** @type {[typeof __VLS_components.ElButton, typeof __VLS_components.elButton, typeof __VLS_components.ElButton, typeof __VLS_components.elButton, ]} */ ;
    // @ts-ignore
    const __VLS_150 = __VLS_asFunctionalComponent(__VLS_149, new __VLS_149({
        ...{ 'onClick': {} },
        icon: (__VLS_ctx.Refresh),
    }));
    const __VLS_151 = __VLS_150({
        ...{ 'onClick': {} },
        icon: (__VLS_ctx.Refresh),
    }, ...__VLS_functionalComponentArgsRest(__VLS_150));
    let __VLS_153;
    let __VLS_154;
    let __VLS_155;
    const __VLS_156 = {
        onClick: (__VLS_ctx.refreshAll)
    };
    __VLS_152.slots.default;
    var __VLS_152;
    var __VLS_144;
    const __VLS_157 = {}.ElMain;
    /** @type {[typeof __VLS_components.ElMain, typeof __VLS_components.elMain, typeof __VLS_components.ElMain, typeof __VLS_components.elMain, ]} */ ;
    // @ts-ignore
    const __VLS_158 = __VLS_asFunctionalComponent(__VLS_157, new __VLS_157({
        ...{ class: "content" },
    }));
    const __VLS_159 = __VLS_158({
        ...{ class: "content" },
    }, ...__VLS_functionalComponentArgsRest(__VLS_158));
    __VLS_asFunctionalDirective(__VLS_directives.vLoading)(null, { ...__VLS_directiveBindingRestFields, value: (__VLS_ctx.loading) }, null, null);
    __VLS_160.slots.default;
    if (__VLS_ctx.active === 'dashboard') {
        if (!__VLS_ctx.dashboard.reveal_enabled) {
            const __VLS_161 = {}.ElAlert;
            /** @type {[typeof __VLS_components.ElAlert, typeof __VLS_components.elAlert, ]} */ ;
            // @ts-ignore
            const __VLS_162 = __VLS_asFunctionalComponent(__VLS_161, new __VLS_161({
                title: "当前为安全调试模式：不会点击联系方式解密按钮",
                type: "warning",
                showIcon: true,
                closable: (false),
            }));
            const __VLS_163 = __VLS_162({
                title: "当前为安全调试模式：不会点击联系方式解密按钮",
                type: "warning",
                showIcon: true,
                closable: (false),
            }, ...__VLS_functionalComponentArgsRest(__VLS_162));
        }
        __VLS_asFunctionalElement(__VLS_intrinsicElements.details, __VLS_intrinsicElements.details)({
            ...{ class: "dashboard-section" },
            open: true,
        });
        __VLS_asFunctionalElement(__VLS_intrinsicElements.summary, __VLS_intrinsicElements.summary)({});
        __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
            ...{ class: "stats-grid" },
        });
        const __VLS_165 = {}.ElCard;
        /** @type {[typeof __VLS_components.ElCard, typeof __VLS_components.elCard, typeof __VLS_components.ElCard, typeof __VLS_components.elCard, ]} */ ;
        // @ts-ignore
        const __VLS_166 = __VLS_asFunctionalComponent(__VLS_165, new __VLS_165({}));
        const __VLS_167 = __VLS_166({}, ...__VLS_functionalComponentArgsRest(__VLS_166));
        __VLS_168.slots.default;
        __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
            ...{ class: "stat-label" },
        });
        __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
            ...{ class: "stat-value" },
        });
        (__VLS_ctx.dashboard.projects_total || 0);
        __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
            ...{ class: "stat-foot" },
        });
        var __VLS_168;
        const __VLS_169 = {}.ElCard;
        /** @type {[typeof __VLS_components.ElCard, typeof __VLS_components.elCard, typeof __VLS_components.ElCard, typeof __VLS_components.elCard, ]} */ ;
        // @ts-ignore
        const __VLS_170 = __VLS_asFunctionalComponent(__VLS_169, new __VLS_169({}));
        const __VLS_171 = __VLS_170({}, ...__VLS_functionalComponentArgsRest(__VLS_170));
        __VLS_172.slots.default;
        __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
            ...{ class: "stat-label" },
        });
        __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
            ...{ class: "stat-value success" },
        });
        (__VLS_ctx.dashboard.projects_completed || 0);
        __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
            ...{ class: "stat-foot" },
        });
        (__VLS_ctx.dashboard.projects_partial || 0);
        var __VLS_172;
        const __VLS_173 = {}.ElCard;
        /** @type {[typeof __VLS_components.ElCard, typeof __VLS_components.elCard, typeof __VLS_components.ElCard, typeof __VLS_components.elCard, ]} */ ;
        // @ts-ignore
        const __VLS_174 = __VLS_asFunctionalComponent(__VLS_173, new __VLS_173({}));
        const __VLS_175 = __VLS_174({}, ...__VLS_functionalComponentArgsRest(__VLS_174));
        __VLS_176.slots.default;
        __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
            ...{ class: "stat-label" },
        });
        __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
            ...{ class: "stat-value primary" },
        });
        (__VLS_ctx.dashboard.projects_pending || 0);
        __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
            ...{ class: "stat-foot" },
        });
        var __VLS_176;
        const __VLS_177 = {}.ElCard;
        /** @type {[typeof __VLS_components.ElCard, typeof __VLS_components.elCard, typeof __VLS_components.ElCard, typeof __VLS_components.elCard, ]} */ ;
        // @ts-ignore
        const __VLS_178 = __VLS_asFunctionalComponent(__VLS_177, new __VLS_177({}));
        const __VLS_179 = __VLS_178({}, ...__VLS_functionalComponentArgsRest(__VLS_178));
        __VLS_180.slots.default;
        __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
            ...{ class: "stat-label" },
        });
        __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
            ...{ class: "stat-value danger" },
        });
        (__VLS_ctx.dashboard.projects_failed || 0);
        __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
            ...{ class: "stat-foot" },
        });
        var __VLS_180;
        __VLS_asFunctionalElement(__VLS_intrinsicElements.details, __VLS_intrinsicElements.details)({
            ...{ class: "dashboard-section" },
            open: true,
        });
        __VLS_asFunctionalElement(__VLS_intrinsicElements.summary, __VLS_intrinsicElements.summary)({});
        const __VLS_181 = {}.ElCard;
        /** @type {[typeof __VLS_components.ElCard, typeof __VLS_components.elCard, typeof __VLS_components.ElCard, typeof __VLS_components.elCard, ]} */ ;
        // @ts-ignore
        const __VLS_182 = __VLS_asFunctionalComponent(__VLS_181, new __VLS_181({
            ...{ class: "run-card" },
        }));
        const __VLS_183 = __VLS_182({
            ...{ class: "run-card" },
        }, ...__VLS_functionalComponentArgsRest(__VLS_182));
        __VLS_184.slots.default;
        {
            const { header: __VLS_thisSlot } = __VLS_184.slots;
            __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
                ...{ class: "card-head" },
            });
            __VLS_asFunctionalElement(__VLS_intrinsicElements.span, __VLS_intrinsicElements.span)({});
            const __VLS_185 = {}.ElTag;
            /** @type {[typeof __VLS_components.ElTag, typeof __VLS_components.elTag, typeof __VLS_components.ElTag, typeof __VLS_components.elTag, ]} */ ;
            // @ts-ignore
            const __VLS_186 = __VLS_asFunctionalComponent(__VLS_185, new __VLS_185({
                type: (__VLS_ctx.statusType(__VLS_ctx.runtime.status || 'idle')),
            }));
            const __VLS_187 = __VLS_186({
                type: (__VLS_ctx.statusType(__VLS_ctx.runtime.status || 'idle')),
            }, ...__VLS_functionalComponentArgsRest(__VLS_186));
            __VLS_188.slots.default;
            (__VLS_ctx.runtime.mode || 'idle');
            (__VLS_ctx.runtime.status || 'idle');
            var __VLS_188;
        }
        const __VLS_189 = {}.ElDescriptions;
        /** @type {[typeof __VLS_components.ElDescriptions, typeof __VLS_components.elDescriptions, typeof __VLS_components.ElDescriptions, typeof __VLS_components.elDescriptions, ]} */ ;
        // @ts-ignore
        const __VLS_190 = __VLS_asFunctionalComponent(__VLS_189, new __VLS_189({
            column: (3),
            border: true,
        }));
        const __VLS_191 = __VLS_190({
            column: (3),
            border: true,
        }, ...__VLS_functionalComponentArgsRest(__VLS_190));
        __VLS_192.slots.default;
        const __VLS_193 = {}.ElDescriptionsItem;
        /** @type {[typeof __VLS_components.ElDescriptionsItem, typeof __VLS_components.elDescriptionsItem, typeof __VLS_components.ElDescriptionsItem, typeof __VLS_components.elDescriptionsItem, ]} */ ;
        // @ts-ignore
        const __VLS_194 = __VLS_asFunctionalComponent(__VLS_193, new __VLS_193({
            label: "当前节点",
        }));
        const __VLS_195 = __VLS_194({
            label: "当前节点",
        }, ...__VLS_functionalComponentArgsRest(__VLS_194));
        __VLS_196.slots.default;
        (__VLS_ctx.runtime.current_step || '空闲');
        var __VLS_196;
        const __VLS_197 = {}.ElDescriptionsItem;
        /** @type {[typeof __VLS_components.ElDescriptionsItem, typeof __VLS_components.elDescriptionsItem, typeof __VLS_components.ElDescriptionsItem, typeof __VLS_components.elDescriptionsItem, ]} */ ;
        // @ts-ignore
        const __VLS_198 = __VLS_asFunctionalComponent(__VLS_197, new __VLS_197({
            label: "阶段",
        }));
        const __VLS_199 = __VLS_198({
            label: "阶段",
        }, ...__VLS_functionalComponentArgsRest(__VLS_198));
        __VLS_200.slots.default;
        (__VLS_ctx.runtime.current_stage || 'idle');
        var __VLS_200;
        const __VLS_201 = {}.ElDescriptionsItem;
        /** @type {[typeof __VLS_components.ElDescriptionsItem, typeof __VLS_components.elDescriptionsItem, typeof __VLS_components.ElDescriptionsItem, typeof __VLS_components.elDescriptionsItem, ]} */ ;
        // @ts-ignore
        const __VLS_202 = __VLS_asFunctionalComponent(__VLS_201, new __VLS_201({
            label: "控制权",
        }));
        const __VLS_203 = __VLS_202({
            label: "控制权",
        }, ...__VLS_functionalComponentArgsRest(__VLS_202));
        __VLS_204.slots.default;
        const __VLS_205 = {}.ElTag;
        /** @type {[typeof __VLS_components.ElTag, typeof __VLS_components.elTag, typeof __VLS_components.ElTag, typeof __VLS_components.elTag, ]} */ ;
        // @ts-ignore
        const __VLS_206 = __VLS_asFunctionalComponent(__VLS_205, new __VLS_205({
            type: (__VLS_ctx.runtime.control_released ? 'success' : 'warning'),
        }));
        const __VLS_207 = __VLS_206({
            type: (__VLS_ctx.runtime.control_released ? 'success' : 'warning'),
        }, ...__VLS_functionalComponentArgsRest(__VLS_206));
        __VLS_208.slots.default;
        (__VLS_ctx.runtime.control_released ? '已释放' : '自动化接管中');
        var __VLS_208;
        var __VLS_204;
        const __VLS_209 = {}.ElDescriptionsItem;
        /** @type {[typeof __VLS_components.ElDescriptionsItem, typeof __VLS_components.elDescriptionsItem, typeof __VLS_components.ElDescriptionsItem, typeof __VLS_components.elDescriptionsItem, ]} */ ;
        // @ts-ignore
        const __VLS_210 = __VLS_asFunctionalComponent(__VLS_209, new __VLS_209({
            label: "页码",
        }));
        const __VLS_211 = __VLS_210({
            label: "页码",
        }, ...__VLS_functionalComponentArgsRest(__VLS_210));
        __VLS_212.slots.default;
        (__VLS_ctx.runtime.current_page || '-');
        var __VLS_212;
        const __VLS_213 = {}.ElDescriptionsItem;
        /** @type {[typeof __VLS_components.ElDescriptionsItem, typeof __VLS_components.elDescriptionsItem, typeof __VLS_components.ElDescriptionsItem, typeof __VLS_components.elDescriptionsItem, ]} */ ;
        // @ts-ignore
        const __VLS_214 = __VLS_asFunctionalComponent(__VLS_213, new __VLS_213({
            label: "项目序号",
        }));
        const __VLS_215 = __VLS_214({
            label: "项目序号",
        }, ...__VLS_functionalComponentArgsRest(__VLS_214));
        __VLS_216.slots.default;
        (__VLS_ctx.runtime.current_page_item_index ? `${__VLS_ctx.runtime.current_page_item_index}/${__VLS_ctx.runtime.current_page_item_total || '?'}` : '-');
        var __VLS_216;
        const __VLS_217 = {}.ElDescriptionsItem;
        /** @type {[typeof __VLS_components.ElDescriptionsItem, typeof __VLS_components.elDescriptionsItem, typeof __VLS_components.ElDescriptionsItem, typeof __VLS_components.elDescriptionsItem, ]} */ ;
        // @ts-ignore
        const __VLS_218 = __VLS_asFunctionalComponent(__VLS_217, new __VLS_217({
            label: "解锁次数",
        }));
        const __VLS_219 = __VLS_218({
            label: "解锁次数",
        }, ...__VLS_functionalComponentArgsRest(__VLS_218));
        __VLS_220.slots.default;
        (__VLS_ctx.runtime.reveal_count || 0);
        (__VLS_ctx.runtime.reveal_limit || __VLS_ctx.dashboard.reveal_limit_per_run || 0);
        var __VLS_220;
        const __VLS_221 = {}.ElDescriptionsItem;
        /** @type {[typeof __VLS_components.ElDescriptionsItem, typeof __VLS_components.elDescriptionsItem, typeof __VLS_components.ElDescriptionsItem, typeof __VLS_components.elDescriptionsItem, ]} */ ;
        // @ts-ignore
        const __VLS_222 = __VLS_asFunctionalComponent(__VLS_221, new __VLS_221({
            label: "当前项目",
            span: (2),
        }));
        const __VLS_223 = __VLS_222({
            label: "当前项目",
            span: (2),
        }, ...__VLS_functionalComponentArgsRest(__VLS_222));
        __VLS_224.slots.default;
        (__VLS_ctx.runtime.current_project || '-');
        var __VLS_224;
        const __VLS_225 = {}.ElDescriptionsItem;
        /** @type {[typeof __VLS_components.ElDescriptionsItem, typeof __VLS_components.elDescriptionsItem, typeof __VLS_components.ElDescriptionsItem, typeof __VLS_components.elDescriptionsItem, ]} */ ;
        // @ts-ignore
        const __VLS_226 = __VLS_asFunctionalComponent(__VLS_225, new __VLS_225({
            label: "URL",
        }));
        const __VLS_227 = __VLS_226({
            label: "URL",
        }, ...__VLS_functionalComponentArgsRest(__VLS_226));
        __VLS_228.slots.default;
        const __VLS_229 = {}.ElButton;
        /** @type {[typeof __VLS_components.ElButton, typeof __VLS_components.elButton, typeof __VLS_components.ElButton, typeof __VLS_components.elButton, ]} */ ;
        // @ts-ignore
        const __VLS_230 = __VLS_asFunctionalComponent(__VLS_229, new __VLS_229({
            ...{ 'onClick': {} },
            link: true,
            disabled: (!(__VLS_ctx.runtime.current_project_url || __VLS_ctx.runtime.current_url)),
        }));
        const __VLS_231 = __VLS_230({
            ...{ 'onClick': {} },
            link: true,
            disabled: (!(__VLS_ctx.runtime.current_project_url || __VLS_ctx.runtime.current_url)),
        }, ...__VLS_functionalComponentArgsRest(__VLS_230));
        let __VLS_233;
        let __VLS_234;
        let __VLS_235;
        const __VLS_236 = {
            onClick: (__VLS_ctx.openRuntimeUrl)
        };
        __VLS_232.slots.default;
        var __VLS_232;
        var __VLS_228;
        const __VLS_237 = {}.ElDescriptionsItem;
        /** @type {[typeof __VLS_components.ElDescriptionsItem, typeof __VLS_components.elDescriptionsItem, typeof __VLS_components.ElDescriptionsItem, typeof __VLS_components.elDescriptionsItem, ]} */ ;
        // @ts-ignore
        const __VLS_238 = __VLS_asFunctionalComponent(__VLS_237, new __VLS_237({
            label: "说明",
            span: (3),
        }));
        const __VLS_239 = __VLS_238({
            label: "说明",
            span: (3),
        }, ...__VLS_functionalComponentArgsRest(__VLS_238));
        __VLS_240.slots.default;
        (__VLS_ctx.runtime.message || __VLS_ctx.latestRun?.message || '运行正常');
        var __VLS_240;
        var __VLS_192;
        __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
            ...{ class: "action-row" },
        });
        const __VLS_241 = {}.ElButton;
        /** @type {[typeof __VLS_components.ElButton, typeof __VLS_components.elButton, typeof __VLS_components.ElButton, typeof __VLS_components.elButton, ]} */ ;
        // @ts-ignore
        const __VLS_242 = __VLS_asFunctionalComponent(__VLS_241, new __VLS_241({
            ...{ 'onClick': {} },
            type: "primary",
            icon: (__VLS_ctx.VideoPlay),
            disabled: (__VLS_ctx.canControl),
        }));
        const __VLS_243 = __VLS_242({
            ...{ 'onClick': {} },
            type: "primary",
            icon: (__VLS_ctx.VideoPlay),
            disabled: (__VLS_ctx.canControl),
        }, ...__VLS_functionalComponentArgsRest(__VLS_242));
        let __VLS_245;
        let __VLS_246;
        let __VLS_247;
        const __VLS_248 = {
            onClick: (__VLS_ctx.startRun)
        };
        __VLS_244.slots.default;
        (__VLS_ctx.canControl ? '任务运行中' : '启动任务');
        var __VLS_244;
        const __VLS_249 = {}.ElButton;
        /** @type {[typeof __VLS_components.ElButton, typeof __VLS_components.elButton, typeof __VLS_components.ElButton, typeof __VLS_components.elButton, ]} */ ;
        // @ts-ignore
        const __VLS_250 = __VLS_asFunctionalComponent(__VLS_249, new __VLS_249({
            ...{ 'onClick': {} },
            icon: (__VLS_ctx.VideoPause),
            disabled: (!__VLS_ctx.canControl),
        }));
        const __VLS_251 = __VLS_250({
            ...{ 'onClick': {} },
            icon: (__VLS_ctx.VideoPause),
            disabled: (!__VLS_ctx.canControl),
        }, ...__VLS_functionalComponentArgsRest(__VLS_250));
        let __VLS_253;
        let __VLS_254;
        let __VLS_255;
        const __VLS_256 = {
            onClick: (...[$event]) => {
                if (!!(!__VLS_ctx.authenticated))
                    return;
                if (!(__VLS_ctx.active === 'dashboard'))
                    return;
                __VLS_ctx.runAction('pause');
            }
        };
        __VLS_252.slots.default;
        var __VLS_252;
        const __VLS_257 = {}.ElButton;
        /** @type {[typeof __VLS_components.ElButton, typeof __VLS_components.elButton, typeof __VLS_components.ElButton, typeof __VLS_components.elButton, ]} */ ;
        // @ts-ignore
        const __VLS_258 = __VLS_asFunctionalComponent(__VLS_257, new __VLS_257({
            ...{ 'onClick': {} },
            type: "danger",
            plain: true,
            disabled: (!__VLS_ctx.canControl),
        }));
        const __VLS_259 = __VLS_258({
            ...{ 'onClick': {} },
            type: "danger",
            plain: true,
            disabled: (!__VLS_ctx.canControl),
        }, ...__VLS_functionalComponentArgsRest(__VLS_258));
        let __VLS_261;
        let __VLS_262;
        let __VLS_263;
        const __VLS_264 = {
            onClick: (...[$event]) => {
                if (!!(!__VLS_ctx.authenticated))
                    return;
                if (!(__VLS_ctx.active === 'dashboard'))
                    return;
                __VLS_ctx.runAction('stop');
            }
        };
        __VLS_260.slots.default;
        var __VLS_260;
        var __VLS_184;
        __VLS_asFunctionalElement(__VLS_intrinsicElements.details, __VLS_intrinsicElements.details)({
            ...{ class: "debug-section" },
        });
        __VLS_asFunctionalElement(__VLS_intrinsicElements.summary, __VLS_intrinsicElements.summary)({});
        const __VLS_265 = {}.ElCard;
        /** @type {[typeof __VLS_components.ElCard, typeof __VLS_components.elCard, typeof __VLS_components.ElCard, typeof __VLS_components.elCard, ]} */ ;
        // @ts-ignore
        const __VLS_266 = __VLS_asFunctionalComponent(__VLS_265, new __VLS_265({
            ...{ class: "run-card calibration-card" },
        }));
        const __VLS_267 = __VLS_266({
            ...{ class: "run-card calibration-card" },
        }, ...__VLS_functionalComponentArgsRest(__VLS_266));
        __VLS_268.slots.default;
        {
            const { header: __VLS_thisSlot } = __VLS_268.slots;
            __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
                ...{ class: "card-head" },
            });
            __VLS_asFunctionalElement(__VLS_intrinsicElements.span, __VLS_intrinsicElements.span)({});
            const __VLS_269 = {}.ElTag;
            /** @type {[typeof __VLS_components.ElTag, typeof __VLS_components.elTag, typeof __VLS_components.ElTag, typeof __VLS_components.elTag, ]} */ ;
            // @ts-ignore
            const __VLS_270 = __VLS_asFunctionalComponent(__VLS_269, new __VLS_269({
                type: (__VLS_ctx.statusType(__VLS_ctx.calibration.status || 'idle')),
            }));
            const __VLS_271 = __VLS_270({
                type: (__VLS_ctx.statusType(__VLS_ctx.calibration.status || 'idle')),
            }, ...__VLS_functionalComponentArgsRest(__VLS_270));
            __VLS_272.slots.default;
            (__VLS_ctx.calibration.status || 'idle');
            var __VLS_272;
        }
        const __VLS_273 = {}.ElAlert;
        /** @type {[typeof __VLS_components.ElAlert, typeof __VLS_components.elAlert, ]} */ ;
        // @ts-ignore
        const __VLS_274 = __VLS_asFunctionalComponent(__VLS_273, new __VLS_273({
            title: "既可执行单个节点，也可多选后按流程顺序执行或循环。每个原子步骤前后只读取当前页面登录状态；异常时立即停止队列、释放 CDP 并保留现场。",
            type: "info",
            showIcon: true,
            closable: (false),
        }));
        const __VLS_275 = __VLS_274({
            title: "既可执行单个节点，也可多选后按流程顺序执行或循环。每个原子步骤前后只读取当前页面登录状态；异常时立即停止队列、释放 CDP 并保留现场。",
            type: "info",
            showIcon: true,
            closable: (false),
        }, ...__VLS_functionalComponentArgsRest(__VLS_274));
        __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
            ...{ class: "calibration-workbench" },
        });
        __VLS_asFunctionalElement(__VLS_intrinsicElements.aside, __VLS_intrinsicElements.aside)({
            ...{ class: "calibration-flow" },
        });
        __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
            ...{ class: "flow-head" },
        });
        __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({});
        __VLS_asFunctionalElement(__VLS_intrinsicElements.strong, __VLS_intrinsicElements.strong)({});
        __VLS_asFunctionalElement(__VLS_intrinsicElements.p, __VLS_intrinsicElements.p)({
            ...{ class: "muted" },
        });
        const __VLS_277 = {}.ElButton;
        /** @type {[typeof __VLS_components.ElButton, typeof __VLS_components.elButton, typeof __VLS_components.ElButton, typeof __VLS_components.elButton, ]} */ ;
        // @ts-ignore
        const __VLS_278 = __VLS_asFunctionalComponent(__VLS_277, new __VLS_277({
            ...{ 'onClick': {} },
            size: "small",
            type: "primary",
            plain: true,
        }));
        const __VLS_279 = __VLS_278({
            ...{ 'onClick': {} },
            size: "small",
            type: "primary",
            plain: true,
        }, ...__VLS_functionalComponentArgsRest(__VLS_278));
        let __VLS_281;
        let __VLS_282;
        let __VLS_283;
        const __VLS_284 = {
            onClick: (...[$event]) => {
                if (!!(!__VLS_ctx.authenticated))
                    return;
                if (!(__VLS_ctx.active === 'dashboard'))
                    return;
                __VLS_ctx.calibrationAction('start');
            }
        };
        __VLS_280.slots.default;
        var __VLS_280;
        __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
            ...{ class: "flow-presets" },
        });
        const __VLS_285 = {}.ElButton;
        /** @type {[typeof __VLS_components.ElButton, typeof __VLS_components.elButton, typeof __VLS_components.ElButton, typeof __VLS_components.elButton, ]} */ ;
        // @ts-ignore
        const __VLS_286 = __VLS_asFunctionalComponent(__VLS_285, new __VLS_285({
            ...{ 'onClick': {} },
            size: "small",
        }));
        const __VLS_287 = __VLS_286({
            ...{ 'onClick': {} },
            size: "small",
        }, ...__VLS_functionalComponentArgsRest(__VLS_286));
        let __VLS_289;
        let __VLS_290;
        let __VLS_291;
        const __VLS_292 = {
            onClick: (...[$event]) => {
                if (!!(!__VLS_ctx.authenticated))
                    return;
                if (!(__VLS_ctx.active === 'dashboard'))
                    return;
                __VLS_ctx.selectCalibrationPreset('filter');
            }
        };
        __VLS_288.slots.default;
        var __VLS_288;
        const __VLS_293 = {}.ElButton;
        /** @type {[typeof __VLS_components.ElButton, typeof __VLS_components.elButton, typeof __VLS_components.ElButton, typeof __VLS_components.elButton, ]} */ ;
        // @ts-ignore
        const __VLS_294 = __VLS_asFunctionalComponent(__VLS_293, new __VLS_293({
            ...{ 'onClick': {} },
            size: "small",
        }));
        const __VLS_295 = __VLS_294({
            ...{ 'onClick': {} },
            size: "small",
        }, ...__VLS_functionalComponentArgsRest(__VLS_294));
        let __VLS_297;
        let __VLS_298;
        let __VLS_299;
        const __VLS_300 = {
            onClick: (...[$event]) => {
                if (!!(!__VLS_ctx.authenticated))
                    return;
                if (!(__VLS_ctx.active === 'dashboard'))
                    return;
                __VLS_ctx.selectCalibrationPreset('project');
            }
        };
        __VLS_296.slots.default;
        var __VLS_296;
        const __VLS_301 = {}.ElButton;
        /** @type {[typeof __VLS_components.ElButton, typeof __VLS_components.elButton, typeof __VLS_components.ElButton, typeof __VLS_components.elButton, ]} */ ;
        // @ts-ignore
        const __VLS_302 = __VLS_asFunctionalComponent(__VLS_301, new __VLS_301({
            ...{ 'onClick': {} },
            size: "small",
        }));
        const __VLS_303 = __VLS_302({
            ...{ 'onClick': {} },
            size: "small",
        }, ...__VLS_functionalComponentArgsRest(__VLS_302));
        let __VLS_305;
        let __VLS_306;
        let __VLS_307;
        const __VLS_308 = {
            onClick: (...[$event]) => {
                if (!!(!__VLS_ctx.authenticated))
                    return;
                if (!(__VLS_ctx.active === 'dashboard'))
                    return;
                __VLS_ctx.selectCalibrationPreset('all');
            }
        };
        __VLS_304.slots.default;
        var __VLS_304;
        const __VLS_309 = {}.ElButton;
        /** @type {[typeof __VLS_components.ElButton, typeof __VLS_components.elButton, typeof __VLS_components.ElButton, typeof __VLS_components.elButton, ]} */ ;
        // @ts-ignore
        const __VLS_310 = __VLS_asFunctionalComponent(__VLS_309, new __VLS_309({
            ...{ 'onClick': {} },
            size: "small",
            text: true,
        }));
        const __VLS_311 = __VLS_310({
            ...{ 'onClick': {} },
            size: "small",
            text: true,
        }, ...__VLS_functionalComponentArgsRest(__VLS_310));
        let __VLS_313;
        let __VLS_314;
        let __VLS_315;
        const __VLS_316 = {
            onClick: (...[$event]) => {
                if (!!(!__VLS_ctx.authenticated))
                    return;
                if (!(__VLS_ctx.active === 'dashboard'))
                    return;
                __VLS_ctx.selectCalibrationPreset('clear');
            }
        };
        __VLS_312.slots.default;
        var __VLS_312;
        __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
            ...{ class: "batch-panel" },
        });
        __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
            ...{ class: "batch-summary" },
        });
        __VLS_asFunctionalElement(__VLS_intrinsicElements.span, __VLS_intrinsicElements.span)({});
        (__VLS_ctx.selectedCalibrationKeys.length);
        if (__VLS_ctx.calibration.batch_status && __VLS_ctx.calibration.batch_status !== 'idle') {
            const __VLS_317 = {}.ElTag;
            /** @type {[typeof __VLS_components.ElTag, typeof __VLS_components.elTag, typeof __VLS_components.ElTag, typeof __VLS_components.elTag, ]} */ ;
            // @ts-ignore
            const __VLS_318 = __VLS_asFunctionalComponent(__VLS_317, new __VLS_317({
                size: "small",
                type: (__VLS_ctx.statusType(__VLS_ctx.calibration.batch_status)),
            }));
            const __VLS_319 = __VLS_318({
                size: "small",
                type: (__VLS_ctx.statusType(__VLS_ctx.calibration.batch_status)),
            }, ...__VLS_functionalComponentArgsRest(__VLS_318));
            __VLS_320.slots.default;
            (__VLS_ctx.calibration.batch_status);
            var __VLS_320;
        }
        if (__VLS_ctx.calibration.batch_status && __VLS_ctx.calibration.batch_status !== 'idle') {
            __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
                ...{ class: "batch-message" },
            });
            (__VLS_ctx.calibration.batch_cycle || 0);
            (__VLS_ctx.calibration.batch_completed || 0);
            (__VLS_ctx.calibration.batch_total ? `/${__VLS_ctx.calibration.batch_total}` : '');
            __VLS_asFunctionalElement(__VLS_intrinsicElements.br)({});
            (__VLS_ctx.calibration.batch_message);
        }
        __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
            ...{ class: "batch-actions" },
        });
        const __VLS_321 = {}.ElButton;
        /** @type {[typeof __VLS_components.ElButton, typeof __VLS_components.elButton, typeof __VLS_components.ElButton, typeof __VLS_components.elButton, ]} */ ;
        // @ts-ignore
        const __VLS_322 = __VLS_asFunctionalComponent(__VLS_321, new __VLS_321({
            ...{ 'onClick': {} },
            size: "small",
            type: "primary",
            disabled: (__VLS_ctx.calibrationBatchRunning || !__VLS_ctx.selectedCalibrationKeys.length),
        }));
        const __VLS_323 = __VLS_322({
            ...{ 'onClick': {} },
            size: "small",
            type: "primary",
            disabled: (__VLS_ctx.calibrationBatchRunning || !__VLS_ctx.selectedCalibrationKeys.length),
        }, ...__VLS_functionalComponentArgsRest(__VLS_322));
        let __VLS_325;
        let __VLS_326;
        let __VLS_327;
        const __VLS_328 = {
            onClick: (...[$event]) => {
                if (!!(!__VLS_ctx.authenticated))
                    return;
                if (!(__VLS_ctx.active === 'dashboard'))
                    return;
                __VLS_ctx.runSelectedCalibration(false);
            }
        };
        __VLS_324.slots.default;
        var __VLS_324;
        const __VLS_329 = {}.ElButton;
        /** @type {[typeof __VLS_components.ElButton, typeof __VLS_components.elButton, typeof __VLS_components.ElButton, typeof __VLS_components.elButton, ]} */ ;
        // @ts-ignore
        const __VLS_330 = __VLS_asFunctionalComponent(__VLS_329, new __VLS_329({
            ...{ 'onClick': {} },
            size: "small",
            type: "warning",
            disabled: (__VLS_ctx.calibrationBatchRunning || !__VLS_ctx.selectedCalibrationKeys.length),
        }));
        const __VLS_331 = __VLS_330({
            ...{ 'onClick': {} },
            size: "small",
            type: "warning",
            disabled: (__VLS_ctx.calibrationBatchRunning || !__VLS_ctx.selectedCalibrationKeys.length),
        }, ...__VLS_functionalComponentArgsRest(__VLS_330));
        let __VLS_333;
        let __VLS_334;
        let __VLS_335;
        const __VLS_336 = {
            onClick: (...[$event]) => {
                if (!!(!__VLS_ctx.authenticated))
                    return;
                if (!(__VLS_ctx.active === 'dashboard'))
                    return;
                __VLS_ctx.runSelectedCalibration(true);
            }
        };
        __VLS_332.slots.default;
        var __VLS_332;
        const __VLS_337 = {}.ElButton;
        /** @type {[typeof __VLS_components.ElButton, typeof __VLS_components.elButton, typeof __VLS_components.ElButton, typeof __VLS_components.elButton, ]} */ ;
        // @ts-ignore
        const __VLS_338 = __VLS_asFunctionalComponent(__VLS_337, new __VLS_337({
            ...{ 'onClick': {} },
            size: "small",
            type: "danger",
            plain: true,
            disabled: (!__VLS_ctx.calibrationBatchRunning),
        }));
        const __VLS_339 = __VLS_338({
            ...{ 'onClick': {} },
            size: "small",
            type: "danger",
            plain: true,
            disabled: (!__VLS_ctx.calibrationBatchRunning),
        }, ...__VLS_functionalComponentArgsRest(__VLS_338));
        let __VLS_341;
        let __VLS_342;
        let __VLS_343;
        const __VLS_344 = {
            onClick: (...[$event]) => {
                if (!!(!__VLS_ctx.authenticated))
                    return;
                if (!(__VLS_ctx.active === 'dashboard'))
                    return;
                __VLS_ctx.calibrationAction('stop');
            }
        };
        __VLS_340.slots.default;
        var __VLS_340;
        __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
            ...{ class: "flow-list" },
        });
        for (const [step, index] of __VLS_getVForSourceType((__VLS_ctx.calibrationSteps))) {
            __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
                ...{ onClick: (...[$event]) => {
                        if (!!(!__VLS_ctx.authenticated))
                            return;
                        if (!(__VLS_ctx.active === 'dashboard'))
                            return;
                        __VLS_ctx.setCalibrationStep(step, index, false);
                    } },
                key: (step.key),
                ...{ class: "flow-node" },
                ...{ class: ({
                        active: step.key === __VLS_ctx.calibration.batch_current_key || (!__VLS_ctx.calibration.batch_current_key && index === (__VLS_ctx.calibration.current_index || 0)),
                        processing: step.key === __VLS_ctx.calibration.batch_current_key && __VLS_ctx.calibrationBatchRunning,
                        danger: step.status === 'failed' || step.status === 'needs_fix'
                    }) },
            });
            const __VLS_345 = {}.ElCheckbox;
            /** @type {[typeof __VLS_components.ElCheckbox, typeof __VLS_components.elCheckbox, ]} */ ;
            // @ts-ignore
            const __VLS_346 = __VLS_asFunctionalComponent(__VLS_345, new __VLS_345({
                ...{ 'onClick': {} },
                modelValue: (__VLS_ctx.selectedCalibrationKeys),
                value: (step.key),
                ...{ class: "flow-check" },
            }));
            const __VLS_347 = __VLS_346({
                ...{ 'onClick': {} },
                modelValue: (__VLS_ctx.selectedCalibrationKeys),
                value: (step.key),
                ...{ class: "flow-check" },
            }, ...__VLS_functionalComponentArgsRest(__VLS_346));
            let __VLS_349;
            let __VLS_350;
            let __VLS_351;
            const __VLS_352 = {
                onClick: () => { }
            };
            var __VLS_348;
            __VLS_asFunctionalElement(__VLS_intrinsicElements.span, __VLS_intrinsicElements.span)({
                ...{ class: "flow-index" },
            });
            (index + 1);
            __VLS_asFunctionalElement(__VLS_intrinsicElements.span, __VLS_intrinsicElements.span)({
                ...{ class: "flow-content" },
            });
            __VLS_asFunctionalElement(__VLS_intrinsicElements.span, __VLS_intrinsicElements.span)({
                ...{ class: "flow-title" },
            });
            (step.label);
            __VLS_asFunctionalElement(__VLS_intrinsicElements.span, __VLS_intrinsicElements.span)({
                ...{ class: "flow-summary" },
            });
            (__VLS_ctx.briefText(step.last_error || step.human_note || step.message || step.description, 38));
            __VLS_asFunctionalElement(__VLS_intrinsicElements.span, __VLS_intrinsicElements.span)({
                ...{ class: "flow-tags" },
            });
            const __VLS_353 = {}.ElTag;
            /** @type {[typeof __VLS_components.ElTag, typeof __VLS_components.elTag, typeof __VLS_components.ElTag, typeof __VLS_components.elTag, ]} */ ;
            // @ts-ignore
            const __VLS_354 = __VLS_asFunctionalComponent(__VLS_353, new __VLS_353({
                size: "small",
                type: (__VLS_ctx.statusType(step.status)),
            }));
            const __VLS_355 = __VLS_354({
                size: "small",
                type: (__VLS_ctx.statusType(step.status)),
            }, ...__VLS_functionalComponentArgsRest(__VLS_354));
            __VLS_356.slots.default;
            (step.status);
            var __VLS_356;
            if (step.last_run_status) {
                const __VLS_357 = {}.ElTag;
                /** @type {[typeof __VLS_components.ElTag, typeof __VLS_components.elTag, typeof __VLS_components.ElTag, typeof __VLS_components.elTag, ]} */ ;
                // @ts-ignore
                const __VLS_358 = __VLS_asFunctionalComponent(__VLS_357, new __VLS_357({
                    size: "small",
                    effect: "plain",
                }));
                const __VLS_359 = __VLS_358({
                    size: "small",
                    effect: "plain",
                }, ...__VLS_functionalComponentArgsRest(__VLS_358));
                __VLS_360.slots.default;
                (step.last_run_status);
                var __VLS_360;
            }
        }
        if (__VLS_ctx.calibrationStep) {
            __VLS_asFunctionalElement(__VLS_intrinsicElements.section, __VLS_intrinsicElements.section)({
                ...{ class: "calibration-detail" },
            });
            __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
                ...{ class: "detail-hero" },
            });
            __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({});
            __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
                ...{ class: "detail-kicker" },
            });
            __VLS_asFunctionalElement(__VLS_intrinsicElements.h3, __VLS_intrinsicElements.h3)({});
            (__VLS_ctx.calibrationStep.label);
            __VLS_asFunctionalElement(__VLS_intrinsicElements.p, __VLS_intrinsicElements.p)({});
            (__VLS_ctx.calibrationStep.description);
            __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
                ...{ class: "detail-status" },
            });
            const __VLS_361 = {}.ElTag;
            /** @type {[typeof __VLS_components.ElTag, typeof __VLS_components.elTag, typeof __VLS_components.ElTag, typeof __VLS_components.elTag, ]} */ ;
            // @ts-ignore
            const __VLS_362 = __VLS_asFunctionalComponent(__VLS_361, new __VLS_361({
                type: (__VLS_ctx.statusType(__VLS_ctx.calibrationStep.status)),
                size: "large",
            }));
            const __VLS_363 = __VLS_362({
                type: (__VLS_ctx.statusType(__VLS_ctx.calibrationStep.status)),
                size: "large",
            }, ...__VLS_functionalComponentArgsRest(__VLS_362));
            __VLS_364.slots.default;
            (__VLS_ctx.calibrationStep.status);
            var __VLS_364;
            const __VLS_365 = {}.ElTag;
            /** @type {[typeof __VLS_components.ElTag, typeof __VLS_components.elTag, typeof __VLS_components.ElTag, typeof __VLS_components.elTag, ]} */ ;
            // @ts-ignore
            const __VLS_366 = __VLS_asFunctionalComponent(__VLS_365, new __VLS_365({
                type: (__VLS_ctx.calibration.control_released !== false ? 'success' : 'warning'),
                size: "large",
            }));
            const __VLS_367 = __VLS_366({
                type: (__VLS_ctx.calibration.control_released !== false ? 'success' : 'warning'),
                size: "large",
            }, ...__VLS_functionalComponentArgsRest(__VLS_366));
            __VLS_368.slots.default;
            (__VLS_ctx.calibration.control_released !== false ? '已释放控制' : '执行中');
            var __VLS_368;
            __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
                ...{ class: "detail-card action-panel" },
            });
            __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
                ...{ class: "section-title" },
            });
            __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
                ...{ class: "action-row" },
            });
            const __VLS_369 = {}.ElButton;
            /** @type {[typeof __VLS_components.ElButton, typeof __VLS_components.elButton, typeof __VLS_components.ElButton, typeof __VLS_components.elButton, ]} */ ;
            // @ts-ignore
            const __VLS_370 = __VLS_asFunctionalComponent(__VLS_369, new __VLS_369({
                ...{ 'onClick': {} },
                type: "success",
            }));
            const __VLS_371 = __VLS_370({
                ...{ 'onClick': {} },
                type: "success",
            }, ...__VLS_functionalComponentArgsRest(__VLS_370));
            let __VLS_373;
            let __VLS_374;
            let __VLS_375;
            const __VLS_376 = {
                onClick: (...[$event]) => {
                    if (!!(!__VLS_ctx.authenticated))
                        return;
                    if (!(__VLS_ctx.active === 'dashboard'))
                        return;
                    if (!(__VLS_ctx.calibrationStep))
                        return;
                    __VLS_ctx.calibrationAction('run');
                }
            };
            __VLS_372.slots.default;
            var __VLS_372;
            const __VLS_377 = {}.ElButton;
            /** @type {[typeof __VLS_components.ElButton, typeof __VLS_components.elButton, typeof __VLS_components.ElButton, typeof __VLS_components.elButton, ]} */ ;
            // @ts-ignore
            const __VLS_378 = __VLS_asFunctionalComponent(__VLS_377, new __VLS_377({
                ...{ 'onClick': {} },
                type: "primary",
                plain: true,
            }));
            const __VLS_379 = __VLS_378({
                ...{ 'onClick': {} },
                type: "primary",
                plain: true,
            }, ...__VLS_functionalComponentArgsRest(__VLS_378));
            let __VLS_381;
            let __VLS_382;
            let __VLS_383;
            const __VLS_384 = {
                onClick: (...[$event]) => {
                    if (!!(!__VLS_ctx.authenticated))
                        return;
                    if (!(__VLS_ctx.active === 'dashboard'))
                        return;
                    if (!(__VLS_ctx.calibrationStep))
                        return;
                    __VLS_ctx.markCalibrationOk();
                }
            };
            __VLS_380.slots.default;
            var __VLS_380;
            const __VLS_385 = {}.ElButton;
            /** @type {[typeof __VLS_components.ElButton, typeof __VLS_components.elButton, typeof __VLS_components.ElButton, typeof __VLS_components.elButton, ]} */ ;
            // @ts-ignore
            const __VLS_386 = __VLS_asFunctionalComponent(__VLS_385, new __VLS_385({
                ...{ 'onClick': {} },
                type: "danger",
                plain: true,
            }));
            const __VLS_387 = __VLS_386({
                ...{ 'onClick': {} },
                type: "danger",
                plain: true,
            }, ...__VLS_functionalComponentArgsRest(__VLS_386));
            let __VLS_389;
            let __VLS_390;
            let __VLS_391;
            const __VLS_392 = {
                onClick: (...[$event]) => {
                    if (!!(!__VLS_ctx.authenticated))
                        return;
                    if (!(__VLS_ctx.active === 'dashboard'))
                        return;
                    if (!(__VLS_ctx.calibrationStep))
                        return;
                    __VLS_ctx.markCalibrationNeedsFix();
                }
            };
            __VLS_388.slots.default;
            var __VLS_388;
            const __VLS_393 = {}.ElButton;
            /** @type {[typeof __VLS_components.ElButton, typeof __VLS_components.elButton, typeof __VLS_components.ElButton, typeof __VLS_components.elButton, ]} */ ;
            // @ts-ignore
            const __VLS_394 = __VLS_asFunctionalComponent(__VLS_393, new __VLS_393({
                ...{ 'onClick': {} },
                plain: true,
            }));
            const __VLS_395 = __VLS_394({
                ...{ 'onClick': {} },
                plain: true,
            }, ...__VLS_functionalComponentArgsRest(__VLS_394));
            let __VLS_397;
            let __VLS_398;
            let __VLS_399;
            const __VLS_400 = {
                onClick: (...[$event]) => {
                    if (!!(!__VLS_ctx.authenticated))
                        return;
                    if (!(__VLS_ctx.active === 'dashboard'))
                        return;
                    if (!(__VLS_ctx.calibrationStep))
                        return;
                    __VLS_ctx.noteCalibrationStep();
                }
            };
            __VLS_396.slots.default;
            var __VLS_396;
            const __VLS_401 = {}.ElButton;
            /** @type {[typeof __VLS_components.ElButton, typeof __VLS_components.elButton, typeof __VLS_components.ElButton, typeof __VLS_components.elButton, ]} */ ;
            // @ts-ignore
            const __VLS_402 = __VLS_asFunctionalComponent(__VLS_401, new __VLS_401({
                ...{ 'onClick': {} },
            }));
            const __VLS_403 = __VLS_402({
                ...{ 'onClick': {} },
            }, ...__VLS_functionalComponentArgsRest(__VLS_402));
            let __VLS_405;
            let __VLS_406;
            let __VLS_407;
            const __VLS_408 = {
                onClick: (...[$event]) => {
                    if (!!(!__VLS_ctx.authenticated))
                        return;
                    if (!(__VLS_ctx.active === 'dashboard'))
                        return;
                    if (!(__VLS_ctx.calibrationStep))
                        return;
                    __VLS_ctx.calibrationAction('retry');
                }
            };
            __VLS_404.slots.default;
            var __VLS_404;
            const __VLS_409 = {}.ElButton;
            /** @type {[typeof __VLS_components.ElButton, typeof __VLS_components.elButton, typeof __VLS_components.ElButton, typeof __VLS_components.elButton, ]} */ ;
            // @ts-ignore
            const __VLS_410 = __VLS_asFunctionalComponent(__VLS_409, new __VLS_409({
                ...{ 'onClick': {} },
                type: "warning",
                plain: true,
            }));
            const __VLS_411 = __VLS_410({
                ...{ 'onClick': {} },
                type: "warning",
                plain: true,
            }, ...__VLS_functionalComponentArgsRest(__VLS_410));
            let __VLS_413;
            let __VLS_414;
            let __VLS_415;
            const __VLS_416 = {
                onClick: (__VLS_ctx.syncCalibrationState)
            };
            __VLS_412.slots.default;
            var __VLS_412;
            const __VLS_417 = {}.ElButton;
            /** @type {[typeof __VLS_components.ElButton, typeof __VLS_components.elButton, typeof __VLS_components.ElButton, typeof __VLS_components.elButton, ]} */ ;
            // @ts-ignore
            const __VLS_418 = __VLS_asFunctionalComponent(__VLS_417, new __VLS_417({
                ...{ 'onClick': {} },
                type: "primary",
                plain: true,
            }));
            const __VLS_419 = __VLS_418({
                ...{ 'onClick': {} },
                type: "primary",
                plain: true,
            }, ...__VLS_functionalComponentArgsRest(__VLS_418));
            let __VLS_421;
            let __VLS_422;
            let __VLS_423;
            const __VLS_424 = {
                onClick: (...[$event]) => {
                    if (!!(!__VLS_ctx.authenticated))
                        return;
                    if (!(__VLS_ctx.active === 'dashboard'))
                        return;
                    if (!(__VLS_ctx.calibrationStep))
                        return;
                    __VLS_ctx.calibrationAction('confirm');
                }
            };
            __VLS_420.slots.default;
            var __VLS_420;
            const __VLS_425 = {}.ElButton;
            /** @type {[typeof __VLS_components.ElButton, typeof __VLS_components.elButton, typeof __VLS_components.ElButton, typeof __VLS_components.elButton, ]} */ ;
            // @ts-ignore
            const __VLS_426 = __VLS_asFunctionalComponent(__VLS_425, new __VLS_425({
                ...{ 'onClick': {} },
                type: "danger",
                plain: true,
            }));
            const __VLS_427 = __VLS_426({
                ...{ 'onClick': {} },
                type: "danger",
                plain: true,
            }, ...__VLS_functionalComponentArgsRest(__VLS_426));
            let __VLS_429;
            let __VLS_430;
            let __VLS_431;
            const __VLS_432 = {
                onClick: (...[$event]) => {
                    if (!!(!__VLS_ctx.authenticated))
                        return;
                    if (!(__VLS_ctx.active === 'dashboard'))
                        return;
                    if (!(__VLS_ctx.calibrationStep))
                        return;
                    __VLS_ctx.calibrationAction('stop');
                }
            };
            __VLS_428.slots.default;
            var __VLS_428;
            __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
                ...{ class: "detail-grid" },
            });
            __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
                ...{ class: "detail-card" },
            });
            __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
                ...{ class: "section-title" },
            });
            __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
                ...{ class: "kv" },
            });
            __VLS_asFunctionalElement(__VLS_intrinsicElements.span, __VLS_intrinsicElements.span)({});
            __VLS_asFunctionalElement(__VLS_intrinsicElements.strong, __VLS_intrinsicElements.strong)({});
            (__VLS_ctx.calibrationStep.last_run_status || '-');
            __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
                ...{ class: "kv" },
            });
            __VLS_asFunctionalElement(__VLS_intrinsicElements.span, __VLS_intrinsicElements.span)({});
            __VLS_asFunctionalElement(__VLS_intrinsicElements.p, __VLS_intrinsicElements.p)({});
            (__VLS_ctx.calibrationStep.message || __VLS_ctx.calibration.message || '-');
            __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
                ...{ class: "kv error" },
            });
            __VLS_asFunctionalElement(__VLS_intrinsicElements.span, __VLS_intrinsicElements.span)({});
            __VLS_asFunctionalElement(__VLS_intrinsicElements.p, __VLS_intrinsicElements.p)({});
            (__VLS_ctx.calibrationStep.last_error || '暂无程序错误');
            if (__VLS_ctx.calibrationProjectSummary) {
                __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
                    ...{ class: "business-summary" },
                });
                if (__VLS_ctx.calibrationProjectSummary.company_count !== undefined) {
                    __VLS_asFunctionalElement(__VLS_intrinsicElements.span, __VLS_intrinsicElements.span)({});
                    __VLS_asFunctionalElement(__VLS_intrinsicElements.strong, __VLS_intrinsicElements.strong)({});
                    (__VLS_ctx.calibrationProjectSummary.company_count);
                }
                __VLS_asFunctionalElement(__VLS_intrinsicElements.span, __VLS_intrinsicElements.span)({});
                __VLS_asFunctionalElement(__VLS_intrinsicElements.strong, __VLS_intrinsicElements.strong)({});
                (__VLS_ctx.calibrationProjectSummary.resolved_contacts !== undefined ? `${__VLS_ctx.calibrationProjectSummary.resolved_contacts}/${__VLS_ctx.calibrationProjectSummary.total_contacts}` : __VLS_ctx.calibrationProjectSummary.contact_count);
                if (__VLS_ctx.calibrationProjectSummary.reveal_button_count !== undefined) {
                    __VLS_asFunctionalElement(__VLS_intrinsicElements.span, __VLS_intrinsicElements.span)({});
                    __VLS_asFunctionalElement(__VLS_intrinsicElements.strong, __VLS_intrinsicElements.strong)({});
                    (__VLS_ctx.calibrationProjectSummary.reveal_button_count);
                }
                if (__VLS_ctx.calibrationProjectSummary.status_label) {
                    const __VLS_433 = {}.ElTag;
                    /** @type {[typeof __VLS_components.ElTag, typeof __VLS_components.elTag, typeof __VLS_components.ElTag, typeof __VLS_components.elTag, ]} */ ;
                    // @ts-ignore
                    const __VLS_434 = __VLS_asFunctionalComponent(__VLS_433, new __VLS_433({
                        type: (__VLS_ctx.statusType(__VLS_ctx.calibrationProjectSummary.status)),
                    }));
                    const __VLS_435 = __VLS_434({
                        type: (__VLS_ctx.statusType(__VLS_ctx.calibrationProjectSummary.status)),
                    }, ...__VLS_functionalComponentArgsRest(__VLS_434));
                    __VLS_436.slots.default;
                    (__VLS_ctx.calibrationProjectSummary.status_label);
                    var __VLS_436;
                }
            }
            if (__VLS_ctx.calibrationContactGroups.length) {
                __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
                    ...{ class: "contact-groups" },
                });
                for (const [group] of __VLS_getVForSourceType((__VLS_ctx.calibrationContactGroups))) {
                    __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
                        key: (group.organization),
                        ...{ class: "contact-group-card" },
                    });
                    __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
                        ...{ class: "contact-group-head" },
                    });
                    __VLS_asFunctionalElement(__VLS_intrinsicElements.strong, __VLS_intrinsicElements.strong)({});
                    (group.organization);
                    if (group.unit_type) {
                        const __VLS_437 = {}.ElTag;
                        /** @type {[typeof __VLS_components.ElTag, typeof __VLS_components.elTag, typeof __VLS_components.ElTag, typeof __VLS_components.elTag, ]} */ ;
                        // @ts-ignore
                        const __VLS_438 = __VLS_asFunctionalComponent(__VLS_437, new __VLS_437({
                            size: "small",
                            type: "info",
                        }));
                        const __VLS_439 = __VLS_438({
                            size: "small",
                            type: "info",
                        }, ...__VLS_functionalComponentArgsRest(__VLS_438));
                        __VLS_440.slots.default;
                        (group.unit_type);
                        var __VLS_440;
                    }
                    const __VLS_441 = {}.ElTag;
                    /** @type {[typeof __VLS_components.ElTag, typeof __VLS_components.elTag, typeof __VLS_components.ElTag, typeof __VLS_components.elTag, ]} */ ;
                    // @ts-ignore
                    const __VLS_442 = __VLS_asFunctionalComponent(__VLS_441, new __VLS_441({
                        size: "small",
                    }));
                    const __VLS_443 = __VLS_442({
                        size: "small",
                    }, ...__VLS_functionalComponentArgsRest(__VLS_442));
                    __VLS_444.slots.default;
                    (group.contact_count);
                    var __VLS_444;
                    const __VLS_445 = {}.ElTable;
                    /** @type {[typeof __VLS_components.ElTable, typeof __VLS_components.elTable, typeof __VLS_components.ElTable, typeof __VLS_components.elTable, ]} */ ;
                    // @ts-ignore
                    const __VLS_446 = __VLS_asFunctionalComponent(__VLS_445, new __VLS_445({
                        data: (group.contacts),
                        size: "small",
                        stripe: true,
                    }));
                    const __VLS_447 = __VLS_446({
                        data: (group.contacts),
                        size: "small",
                        stripe: true,
                    }, ...__VLS_functionalComponentArgsRest(__VLS_446));
                    __VLS_448.slots.default;
                    const __VLS_449 = {}.ElTableColumn;
                    /** @type {[typeof __VLS_components.ElTableColumn, typeof __VLS_components.elTableColumn, ]} */ ;
                    // @ts-ignore
                    const __VLS_450 = __VLS_asFunctionalComponent(__VLS_449, new __VLS_449({
                        type: "index",
                        label: "#",
                        width: "46",
                    }));
                    const __VLS_451 = __VLS_450({
                        type: "index",
                        label: "#",
                        width: "46",
                    }, ...__VLS_functionalComponentArgsRest(__VLS_450));
                    const __VLS_453 = {}.ElTableColumn;
                    /** @type {[typeof __VLS_components.ElTableColumn, typeof __VLS_components.elTableColumn, ]} */ ;
                    // @ts-ignore
                    const __VLS_454 = __VLS_asFunctionalComponent(__VLS_453, new __VLS_453({
                        prop: "name",
                        label: "联系人（脱敏）",
                        minWidth: "120",
                    }));
                    const __VLS_455 = __VLS_454({
                        prop: "name",
                        label: "联系人（脱敏）",
                        minWidth: "120",
                    }, ...__VLS_functionalComponentArgsRest(__VLS_454));
                    const __VLS_457 = {}.ElTableColumn;
                    /** @type {[typeof __VLS_components.ElTableColumn, typeof __VLS_components.elTableColumn, ]} */ ;
                    // @ts-ignore
                    const __VLS_458 = __VLS_asFunctionalComponent(__VLS_457, new __VLS_457({
                        prop: "phone",
                        label: "联系电话（脱敏）",
                        minWidth: "145",
                    }));
                    const __VLS_459 = __VLS_458({
                        prop: "phone",
                        label: "联系电话（脱敏）",
                        minWidth: "145",
                    }, ...__VLS_functionalComponentArgsRest(__VLS_458));
                    const __VLS_461 = {}.ElTableColumn;
                    /** @type {[typeof __VLS_components.ElTableColumn, typeof __VLS_components.elTableColumn, ]} */ ;
                    // @ts-ignore
                    const __VLS_462 = __VLS_asFunctionalComponent(__VLS_461, new __VLS_461({
                        prop: "department",
                        label: "部门",
                        minWidth: "110",
                        showOverflowTooltip: true,
                    }));
                    const __VLS_463 = __VLS_462({
                        prop: "department",
                        label: "部门",
                        minWidth: "110",
                        showOverflowTooltip: true,
                    }, ...__VLS_functionalComponentArgsRest(__VLS_462));
                    const __VLS_465 = {}.ElTableColumn;
                    /** @type {[typeof __VLS_components.ElTableColumn, typeof __VLS_components.elTableColumn, ]} */ ;
                    // @ts-ignore
                    const __VLS_466 = __VLS_asFunctionalComponent(__VLS_465, new __VLS_465({
                        prop: "role",
                        label: "岗位",
                        minWidth: "110",
                        showOverflowTooltip: true,
                    }));
                    const __VLS_467 = __VLS_466({
                        prop: "role",
                        label: "岗位",
                        minWidth: "110",
                        showOverflowTooltip: true,
                    }, ...__VLS_functionalComponentArgsRest(__VLS_466));
                    const __VLS_469 = {}.ElTableColumn;
                    /** @type {[typeof __VLS_components.ElTableColumn, typeof __VLS_components.elTableColumn, ]} */ ;
                    // @ts-ignore
                    const __VLS_470 = __VLS_asFunctionalComponent(__VLS_469, new __VLS_469({
                        prop: "responsibility",
                        label: "负责内容",
                        minWidth: "150",
                        showOverflowTooltip: true,
                    }));
                    const __VLS_471 = __VLS_470({
                        prop: "responsibility",
                        label: "负责内容",
                        minWidth: "150",
                        showOverflowTooltip: true,
                    }, ...__VLS_functionalComponentArgsRest(__VLS_470));
                    const __VLS_473 = {}.ElTableColumn;
                    /** @type {[typeof __VLS_components.ElTableColumn, typeof __VLS_components.elTableColumn, ]} */ ;
                    // @ts-ignore
                    const __VLS_474 = __VLS_asFunctionalComponent(__VLS_473, new __VLS_473({
                        prop: "landline",
                        label: "座机",
                        minWidth: "120",
                    }));
                    const __VLS_475 = __VLS_474({
                        prop: "landline",
                        label: "座机",
                        minWidth: "120",
                    }, ...__VLS_functionalComponentArgsRest(__VLS_474));
                    const __VLS_477 = {}.ElTableColumn;
                    /** @type {[typeof __VLS_components.ElTableColumn, typeof __VLS_components.elTableColumn, ]} */ ;
                    // @ts-ignore
                    const __VLS_478 = __VLS_asFunctionalComponent(__VLS_477, new __VLS_477({
                        prop: "wechat",
                        label: "微信",
                        minWidth: "110",
                    }));
                    const __VLS_479 = __VLS_478({
                        prop: "wechat",
                        label: "微信",
                        minWidth: "110",
                    }, ...__VLS_functionalComponentArgsRest(__VLS_478));
                    const __VLS_481 = {}.ElTableColumn;
                    /** @type {[typeof __VLS_components.ElTableColumn, typeof __VLS_components.elTableColumn, ]} */ ;
                    // @ts-ignore
                    const __VLS_482 = __VLS_asFunctionalComponent(__VLS_481, new __VLS_481({
                        prop: "company_address",
                        label: "公司地址",
                        minWidth: "180",
                        showOverflowTooltip: true,
                    }));
                    const __VLS_483 = __VLS_482({
                        prop: "company_address",
                        label: "公司地址",
                        minWidth: "180",
                        showOverflowTooltip: true,
                    }, ...__VLS_functionalComponentArgsRest(__VLS_482));
                    const __VLS_485 = {}.ElTableColumn;
                    /** @type {[typeof __VLS_components.ElTableColumn, typeof __VLS_components.elTableColumn, ]} */ ;
                    // @ts-ignore
                    const __VLS_486 = __VLS_asFunctionalComponent(__VLS_485, new __VLS_485({
                        prop: "email",
                        label: "邮箱",
                        minWidth: "150",
                        showOverflowTooltip: true,
                    }));
                    const __VLS_487 = __VLS_486({
                        prop: "email",
                        label: "邮箱",
                        minWidth: "150",
                        showOverflowTooltip: true,
                    }, ...__VLS_functionalComponentArgsRest(__VLS_486));
                    const __VLS_489 = {}.ElTableColumn;
                    /** @type {[typeof __VLS_components.ElTableColumn, typeof __VLS_components.elTableColumn, typeof __VLS_components.ElTableColumn, typeof __VLS_components.elTableColumn, ]} */ ;
                    // @ts-ignore
                    const __VLS_490 = __VLS_asFunctionalComponent(__VLS_489, new __VLS_489({
                        label: "联系TA",
                        width: "90",
                    }));
                    const __VLS_491 = __VLS_490({
                        label: "联系TA",
                        width: "90",
                    }, ...__VLS_functionalComponentArgsRest(__VLS_490));
                    __VLS_492.slots.default;
                    {
                        const { default: __VLS_thisSlot } = __VLS_492.slots;
                        const [scope] = __VLS_getSlotParams(__VLS_thisSlot);
                        const __VLS_493 = {}.ElTag;
                        /** @type {[typeof __VLS_components.ElTag, typeof __VLS_components.elTag, typeof __VLS_components.ElTag, typeof __VLS_components.elTag, ]} */ ;
                        // @ts-ignore
                        const __VLS_494 = __VLS_asFunctionalComponent(__VLS_493, new __VLS_493({
                            type: (scope.row.has_reveal ? 'success' : 'info'),
                        }));
                        const __VLS_495 = __VLS_494({
                            type: (scope.row.has_reveal ? 'success' : 'info'),
                        }, ...__VLS_functionalComponentArgsRest(__VLS_494));
                        __VLS_496.slots.default;
                        (scope.row.has_reveal ? `按钮${Number(scope.row.reveal_index) + 1}` : '无');
                        var __VLS_496;
                    }
                    var __VLS_492;
                    var __VLS_448;
                }
            }
            if (__VLS_ctx.calibrationContactResults.length) {
                const __VLS_497 = {}.ElTable;
                /** @type {[typeof __VLS_components.ElTable, typeof __VLS_components.elTable, typeof __VLS_components.ElTable, typeof __VLS_components.elTable, ]} */ ;
                // @ts-ignore
                const __VLS_498 = __VLS_asFunctionalComponent(__VLS_497, new __VLS_497({
                    data: (__VLS_ctx.calibrationContactResults),
                    size: "small",
                    stripe: true,
                    ...{ class: "contact-result-table" },
                }));
                const __VLS_499 = __VLS_498({
                    data: (__VLS_ctx.calibrationContactResults),
                    size: "small",
                    stripe: true,
                    ...{ class: "contact-result-table" },
                }, ...__VLS_functionalComponentArgsRest(__VLS_498));
                __VLS_500.slots.default;
                const __VLS_501 = {}.ElTableColumn;
                /** @type {[typeof __VLS_components.ElTableColumn, typeof __VLS_components.elTableColumn, ]} */ ;
                // @ts-ignore
                const __VLS_502 = __VLS_asFunctionalComponent(__VLS_501, new __VLS_501({
                    prop: "card_index",
                    label: "#",
                    width: "48",
                }));
                const __VLS_503 = __VLS_502({
                    prop: "card_index",
                    label: "#",
                    width: "48",
                }, ...__VLS_functionalComponentArgsRest(__VLS_502));
                const __VLS_505 = {}.ElTableColumn;
                /** @type {[typeof __VLS_components.ElTableColumn, typeof __VLS_components.elTableColumn, ]} */ ;
                // @ts-ignore
                const __VLS_506 = __VLS_asFunctionalComponent(__VLS_505, new __VLS_505({
                    prop: "organization",
                    label: "单位",
                    minWidth: "150",
                    showOverflowTooltip: true,
                }));
                const __VLS_507 = __VLS_506({
                    prop: "organization",
                    label: "单位",
                    minWidth: "150",
                    showOverflowTooltip: true,
                }, ...__VLS_functionalComponentArgsRest(__VLS_506));
                const __VLS_509 = {}.ElTableColumn;
                /** @type {[typeof __VLS_components.ElTableColumn, typeof __VLS_components.elTableColumn, ]} */ ;
                // @ts-ignore
                const __VLS_510 = __VLS_asFunctionalComponent(__VLS_509, new __VLS_509({
                    prop: "masked_name",
                    label: "原脱敏姓名",
                    minWidth: "110",
                }));
                const __VLS_511 = __VLS_510({
                    prop: "masked_name",
                    label: "原脱敏姓名",
                    minWidth: "110",
                }, ...__VLS_functionalComponentArgsRest(__VLS_510));
                const __VLS_513 = {}.ElTableColumn;
                /** @type {[typeof __VLS_components.ElTableColumn, typeof __VLS_components.elTableColumn, ]} */ ;
                // @ts-ignore
                const __VLS_514 = __VLS_asFunctionalComponent(__VLS_513, new __VLS_513({
                    prop: "masked_phone",
                    label: "原脱敏电话",
                    minWidth: "135",
                }));
                const __VLS_515 = __VLS_514({
                    prop: "masked_phone",
                    label: "原脱敏电话",
                    minWidth: "135",
                }, ...__VLS_functionalComponentArgsRest(__VLS_514));
                const __VLS_517 = {}.ElTableColumn;
                /** @type {[typeof __VLS_components.ElTableColumn, typeof __VLS_components.elTableColumn, ]} */ ;
                // @ts-ignore
                const __VLS_518 = __VLS_asFunctionalComponent(__VLS_517, new __VLS_517({
                    prop: "full_name",
                    label: "完整姓名",
                    minWidth: "100",
                }));
                const __VLS_519 = __VLS_518({
                    prop: "full_name",
                    label: "完整姓名",
                    minWidth: "100",
                }, ...__VLS_functionalComponentArgsRest(__VLS_518));
                const __VLS_521 = {}.ElTableColumn;
                /** @type {[typeof __VLS_components.ElTableColumn, typeof __VLS_components.elTableColumn, ]} */ ;
                // @ts-ignore
                const __VLS_522 = __VLS_asFunctionalComponent(__VLS_521, new __VLS_521({
                    prop: "full_phone",
                    label: "完整电话",
                    minWidth: "130",
                }));
                const __VLS_523 = __VLS_522({
                    prop: "full_phone",
                    label: "完整电话",
                    minWidth: "130",
                }, ...__VLS_functionalComponentArgsRest(__VLS_522));
                const __VLS_525 = {}.ElTableColumn;
                /** @type {[typeof __VLS_components.ElTableColumn, typeof __VLS_components.elTableColumn, typeof __VLS_components.ElTableColumn, typeof __VLS_components.elTableColumn, ]} */ ;
                // @ts-ignore
                const __VLS_526 = __VLS_asFunctionalComponent(__VLS_525, new __VLS_525({
                    prop: "status",
                    label: "保存状态",
                    minWidth: "120",
                }));
                const __VLS_527 = __VLS_526({
                    prop: "status",
                    label: "保存状态",
                    minWidth: "120",
                }, ...__VLS_functionalComponentArgsRest(__VLS_526));
                __VLS_528.slots.default;
                {
                    const { default: __VLS_thisSlot } = __VLS_528.slots;
                    const [scope] = __VLS_getSlotParams(__VLS_thisSlot);
                    const __VLS_529 = {}.ElTag;
                    /** @type {[typeof __VLS_components.ElTag, typeof __VLS_components.elTag, typeof __VLS_components.ElTag, typeof __VLS_components.elTag, ]} */ ;
                    // @ts-ignore
                    const __VLS_530 = __VLS_asFunctionalComponent(__VLS_529, new __VLS_529({
                        type: (scope.row.status === 'saved' || scope.row.status === 'visible_saved' ? 'success' : 'danger'),
                    }));
                    const __VLS_531 = __VLS_530({
                        type: (scope.row.status === 'saved' || scope.row.status === 'visible_saved' ? 'success' : 'danger'),
                    }, ...__VLS_functionalComponentArgsRest(__VLS_530));
                    __VLS_532.slots.default;
                    (scope.row.status);
                    var __VLS_532;
                }
                var __VLS_528;
                var __VLS_500;
            }
            __VLS_asFunctionalElement(__VLS_intrinsicElements.details, __VLS_intrinsicElements.details)({
                ...{ class: "raw-result" },
            });
            __VLS_asFunctionalElement(__VLS_intrinsicElements.summary, __VLS_intrinsicElements.summary)({});
            __VLS_asFunctionalElement(__VLS_intrinsicElements.pre, __VLS_intrinsicElements.pre)({
                ...{ class: "code-box" },
            });
            (__VLS_ctx.formatJson(__VLS_ctx.calibrationStep.node_results));
            __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
                ...{ class: "detail-card" },
            });
            __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
                ...{ class: "section-title" },
            });
            __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
                ...{ class: "kv" },
            });
            __VLS_asFunctionalElement(__VLS_intrinsicElements.span, __VLS_intrinsicElements.span)({});
            __VLS_asFunctionalElement(__VLS_intrinsicElements.p, __VLS_intrinsicElements.p)({});
            (__VLS_ctx.calibrationStep.human_note || __VLS_ctx.calibrationStep.note || '暂无人工备注');
            __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
                ...{ class: "kv" },
            });
            __VLS_asFunctionalElement(__VLS_intrinsicElements.span, __VLS_intrinsicElements.span)({});
            if (__VLS_ctx.calibrationStep.url) {
                __VLS_asFunctionalElement(__VLS_intrinsicElements.a, __VLS_intrinsicElements.a)({
                    href: (__VLS_ctx.calibrationStep.url),
                    target: "_blank",
                });
                (__VLS_ctx.calibrationStep.url);
            }
            else {
                __VLS_asFunctionalElement(__VLS_intrinsicElements.p, __VLS_intrinsicElements.p)({});
            }
            __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
                ...{ class: "evidence-actions" },
            });
            if (__VLS_ctx.calibrationStep.screenshot_path) {
                const __VLS_533 = {}.ElButton;
                /** @type {[typeof __VLS_components.ElButton, typeof __VLS_components.elButton, typeof __VLS_components.ElButton, typeof __VLS_components.elButton, ]} */ ;
                // @ts-ignore
                const __VLS_534 = __VLS_asFunctionalComponent(__VLS_533, new __VLS_533({
                    ...{ 'onClick': {} },
                }));
                const __VLS_535 = __VLS_534({
                    ...{ 'onClick': {} },
                }, ...__VLS_functionalComponentArgsRest(__VLS_534));
                let __VLS_537;
                let __VLS_538;
                let __VLS_539;
                const __VLS_540 = {
                    onClick: (...[$event]) => {
                        if (!!(!__VLS_ctx.authenticated))
                            return;
                        if (!(__VLS_ctx.active === 'dashboard'))
                            return;
                        if (!(__VLS_ctx.calibrationStep))
                            return;
                        if (!(__VLS_ctx.calibrationStep.screenshot_path))
                            return;
                        __VLS_ctx.openEvidence(__VLS_ctx.calibrationStep.screenshot_path);
                    }
                };
                __VLS_536.slots.default;
                var __VLS_536;
            }
            if (__VLS_ctx.calibrationStep.snapshot_path) {
                const __VLS_541 = {}.ElButton;
                /** @type {[typeof __VLS_components.ElButton, typeof __VLS_components.elButton, typeof __VLS_components.ElButton, typeof __VLS_components.elButton, ]} */ ;
                // @ts-ignore
                const __VLS_542 = __VLS_asFunctionalComponent(__VLS_541, new __VLS_541({
                    ...{ 'onClick': {} },
                }));
                const __VLS_543 = __VLS_542({
                    ...{ 'onClick': {} },
                }, ...__VLS_functionalComponentArgsRest(__VLS_542));
                let __VLS_545;
                let __VLS_546;
                let __VLS_547;
                const __VLS_548 = {
                    onClick: (...[$event]) => {
                        if (!!(!__VLS_ctx.authenticated))
                            return;
                        if (!(__VLS_ctx.active === 'dashboard'))
                            return;
                        if (!(__VLS_ctx.calibrationStep))
                            return;
                        if (!(__VLS_ctx.calibrationStep.snapshot_path))
                            return;
                        __VLS_ctx.openEvidence(__VLS_ctx.calibrationStep.snapshot_path);
                    }
                };
                __VLS_544.slots.default;
                var __VLS_544;
            }
            if (__VLS_ctx.calibrationStep.screenshot_path) {
                __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
                    ...{ class: "path-line" },
                });
                (__VLS_ctx.calibrationStep.screenshot_path);
            }
            if (__VLS_ctx.calibrationStep.snapshot_path) {
                __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
                    ...{ class: "path-line" },
                });
                (__VLS_ctx.calibrationStep.snapshot_path);
            }
            __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
                ...{ class: "detail-card" },
            });
            __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
                ...{ class: "section-title" },
            });
            __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
                ...{ class: "node-timeline-scroll" },
            });
            if (__VLS_ctx.calibrationStep.events?.length) {
                const __VLS_549 = {}.ElTimeline;
                /** @type {[typeof __VLS_components.ElTimeline, typeof __VLS_components.elTimeline, typeof __VLS_components.ElTimeline, typeof __VLS_components.elTimeline, ]} */ ;
                // @ts-ignore
                const __VLS_550 = __VLS_asFunctionalComponent(__VLS_549, new __VLS_549({}));
                const __VLS_551 = __VLS_550({}, ...__VLS_functionalComponentArgsRest(__VLS_550));
                __VLS_552.slots.default;
                for (const [item] of __VLS_getVForSourceType((__VLS_ctx.calibrationStep.events.slice().reverse()))) {
                    const __VLS_553 = {}.ElTimelineItem;
                    /** @type {[typeof __VLS_components.ElTimelineItem, typeof __VLS_components.elTimelineItem, typeof __VLS_components.ElTimelineItem, typeof __VLS_components.elTimelineItem, ]} */ ;
                    // @ts-ignore
                    const __VLS_554 = __VLS_asFunctionalComponent(__VLS_553, new __VLS_553({
                        key: (`${item.time}-${item.type}-${item.message}`),
                        timestamp: (item.time),
                        type: (item.type?.includes('error') || item.type?.includes('blocked') || item.type?.includes('needs_fix') ? 'danger' : 'primary'),
                    }));
                    const __VLS_555 = __VLS_554({
                        key: (`${item.time}-${item.type}-${item.message}`),
                        timestamp: (item.time),
                        type: (item.type?.includes('error') || item.type?.includes('blocked') || item.type?.includes('needs_fix') ? 'danger' : 'primary'),
                    }, ...__VLS_functionalComponentArgsRest(__VLS_554));
                    __VLS_556.slots.default;
                    __VLS_asFunctionalElement(__VLS_intrinsicElements.strong, __VLS_intrinsicElements.strong)({});
                    (item.type);
                    __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({});
                    (item.message);
                    if (item.fields && Object.keys(item.fields).length) {
                        __VLS_asFunctionalElement(__VLS_intrinsicElements.pre, __VLS_intrinsicElements.pre)({
                            ...{ class: "event-fields" },
                        });
                        (__VLS_ctx.formatJson(item.fields));
                    }
                    var __VLS_556;
                }
                var __VLS_552;
            }
            else {
                const __VLS_557 = {}.ElEmpty;
                /** @type {[typeof __VLS_components.ElEmpty, typeof __VLS_components.elEmpty, ]} */ ;
                // @ts-ignore
                const __VLS_558 = __VLS_asFunctionalComponent(__VLS_557, new __VLS_557({
                    description: "这个节点还没有事件记录",
                    imageSize: (70),
                }));
                const __VLS_559 = __VLS_558({
                    description: "这个节点还没有事件记录",
                    imageSize: (70),
                }, ...__VLS_functionalComponentArgsRest(__VLS_558));
            }
        }
        else {
            __VLS_asFunctionalElement(__VLS_intrinsicElements.section, __VLS_intrinsicElements.section)({
                ...{ class: "calibration-detail" },
            });
            const __VLS_561 = {}.ElEmpty;
            /** @type {[typeof __VLS_components.ElEmpty, typeof __VLS_components.elEmpty, ]} */ ;
            // @ts-ignore
            const __VLS_562 = __VLS_asFunctionalComponent(__VLS_561, new __VLS_561({
                description: "还没有校准节点，请先开始校准",
            }));
            const __VLS_563 = __VLS_562({
                description: "还没有校准节点，请先开始校准",
            }, ...__VLS_functionalComponentArgsRest(__VLS_562));
        }
        var __VLS_268;
        __VLS_asFunctionalElement(__VLS_intrinsicElements.details, __VLS_intrinsicElements.details)({
            ...{ class: "dashboard-section" },
            open: true,
        });
        __VLS_asFunctionalElement(__VLS_intrinsicElements.summary, __VLS_intrinsicElements.summary)({});
        const __VLS_565 = {}.ElCard;
        /** @type {[typeof __VLS_components.ElCard, typeof __VLS_components.elCard, typeof __VLS_components.ElCard, typeof __VLS_components.elCard, ]} */ ;
        // @ts-ignore
        const __VLS_566 = __VLS_asFunctionalComponent(__VLS_565, new __VLS_565({
            ...{ class: "run-card" },
        }));
        const __VLS_567 = __VLS_566({
            ...{ class: "run-card" },
        }, ...__VLS_functionalComponentArgsRest(__VLS_566));
        __VLS_568.slots.default;
        {
            const { header: __VLS_thisSlot } = __VLS_568.slots;
            __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
                ...{ class: "card-head" },
            });
            __VLS_asFunctionalElement(__VLS_intrinsicElements.span, __VLS_intrinsicElements.span)({});
            __VLS_asFunctionalElement(__VLS_intrinsicElements.span, __VLS_intrinsicElements.span)({
                ...{ class: "muted" },
            });
        }
        const __VLS_569 = {}.ElSteps;
        /** @type {[typeof __VLS_components.ElSteps, typeof __VLS_components.elSteps, typeof __VLS_components.ElSteps, typeof __VLS_components.elSteps, ]} */ ;
        // @ts-ignore
        const __VLS_570 = __VLS_asFunctionalComponent(__VLS_569, new __VLS_569({
            active: ((__VLS_ctx.runtime.flow_steps || []).findIndex((step) => step.key === __VLS_ctx.runtime.current_stage)),
            finishStatus: "success",
            processStatus: "process",
            alignCenter: true,
        }));
        const __VLS_571 = __VLS_570({
            active: ((__VLS_ctx.runtime.flow_steps || []).findIndex((step) => step.key === __VLS_ctx.runtime.current_stage)),
            finishStatus: "success",
            processStatus: "process",
            alignCenter: true,
        }, ...__VLS_functionalComponentArgsRest(__VLS_570));
        __VLS_572.slots.default;
        for (const [step] of __VLS_getVForSourceType((__VLS_ctx.runtime.flow_steps || []))) {
            const __VLS_573 = {}.ElStep;
            /** @type {[typeof __VLS_components.ElStep, typeof __VLS_components.elStep, ]} */ ;
            // @ts-ignore
            const __VLS_574 = __VLS_asFunctionalComponent(__VLS_573, new __VLS_573({
                key: (step.key),
                title: (step.label),
                status: (__VLS_ctx.stageStatus(step)),
            }));
            const __VLS_575 = __VLS_574({
                key: (step.key),
                title: (step.label),
                status: (__VLS_ctx.stageStatus(step)),
            }, ...__VLS_functionalComponentArgsRest(__VLS_574));
        }
        var __VLS_572;
        var __VLS_568;
        __VLS_asFunctionalElement(__VLS_intrinsicElements.details, __VLS_intrinsicElements.details)({
            ...{ class: "dashboard-section" },
            open: true,
        });
        __VLS_asFunctionalElement(__VLS_intrinsicElements.summary, __VLS_intrinsicElements.summary)({});
        const __VLS_577 = {}.ElCard;
        /** @type {[typeof __VLS_components.ElCard, typeof __VLS_components.elCard, typeof __VLS_components.ElCard, typeof __VLS_components.elCard, ]} */ ;
        // @ts-ignore
        const __VLS_578 = __VLS_asFunctionalComponent(__VLS_577, new __VLS_577({
            ...{ class: "run-card" },
        }));
        const __VLS_579 = __VLS_578({
            ...{ class: "run-card" },
        }, ...__VLS_functionalComponentArgsRest(__VLS_578));
        __VLS_580.slots.default;
        {
            const { header: __VLS_thisSlot } = __VLS_580.slots;
            __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
                ...{ class: "card-head" },
            });
            __VLS_asFunctionalElement(__VLS_intrinsicElements.span, __VLS_intrinsicElements.span)({});
            const __VLS_581 = {}.ElButton;
            /** @type {[typeof __VLS_components.ElButton, typeof __VLS_components.elButton, typeof __VLS_components.ElButton, typeof __VLS_components.elButton, ]} */ ;
            // @ts-ignore
            const __VLS_582 = __VLS_asFunctionalComponent(__VLS_581, new __VLS_581({
                ...{ 'onClick': {} },
                icon: (__VLS_ctx.Refresh),
            }));
            const __VLS_583 = __VLS_582({
                ...{ 'onClick': {} },
                icon: (__VLS_ctx.Refresh),
            }, ...__VLS_functionalComponentArgsRest(__VLS_582));
            let __VLS_585;
            let __VLS_586;
            let __VLS_587;
            const __VLS_588 = {
                onClick: (__VLS_ctx.refreshAll)
            };
            __VLS_584.slots.default;
            var __VLS_584;
        }
        __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
            ...{ class: "runtime-timeline-scroll" },
        });
        const __VLS_589 = {}.ElTimeline;
        /** @type {[typeof __VLS_components.ElTimeline, typeof __VLS_components.elTimeline, typeof __VLS_components.ElTimeline, typeof __VLS_components.elTimeline, ]} */ ;
        // @ts-ignore
        const __VLS_590 = __VLS_asFunctionalComponent(__VLS_589, new __VLS_589({}));
        const __VLS_591 = __VLS_590({}, ...__VLS_functionalComponentArgsRest(__VLS_590));
        __VLS_592.slots.default;
        for (const [item] of __VLS_getVForSourceType((__VLS_ctx.timeline.slice().reverse().slice(0, 80)))) {
            const __VLS_593 = {}.ElTimelineItem;
            /** @type {[typeof __VLS_components.ElTimelineItem, typeof __VLS_components.elTimelineItem, typeof __VLS_components.ElTimelineItem, typeof __VLS_components.elTimelineItem, ]} */ ;
            // @ts-ignore
            const __VLS_594 = __VLS_asFunctionalComponent(__VLS_593, new __VLS_593({
                key: (`${item.time}-${item.stage}-${item.message}`),
                timestamp: (item.time),
                type: (__VLS_ctx.timelineType(item.level)),
            }));
            const __VLS_595 = __VLS_594({
                key: (`${item.time}-${item.stage}-${item.message}`),
                timestamp: (item.time),
                type: (__VLS_ctx.timelineType(item.level)),
            }, ...__VLS_functionalComponentArgsRest(__VLS_594));
            __VLS_596.slots.default;
            __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({});
            const __VLS_597 = {}.ElTag;
            /** @type {[typeof __VLS_components.ElTag, typeof __VLS_components.elTag, typeof __VLS_components.ElTag, typeof __VLS_components.elTag, ]} */ ;
            // @ts-ignore
            const __VLS_598 = __VLS_asFunctionalComponent(__VLS_597, new __VLS_597({
                size: "small",
                type: (__VLS_ctx.timelineType(item.level)),
            }));
            const __VLS_599 = __VLS_598({
                size: "small",
                type: (__VLS_ctx.timelineType(item.level)),
            }, ...__VLS_functionalComponentArgsRest(__VLS_598));
            __VLS_600.slots.default;
            (item.level);
            var __VLS_600;
            __VLS_asFunctionalElement(__VLS_intrinsicElements.strong, __VLS_intrinsicElements.strong)({});
            (item.module);
            (item.message);
            __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
                ...{ class: "muted" },
            });
            (item.stage);
            if (item.fields && Object.keys(item.fields).length) {
                __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
                    ...{ class: "timeline-fields" },
                });
                for (const [value, key] of __VLS_getVForSourceType((item.fields))) {
                    const __VLS_601 = {}.ElTag;
                    /** @type {[typeof __VLS_components.ElTag, typeof __VLS_components.elTag, typeof __VLS_components.ElTag, typeof __VLS_components.elTag, ]} */ ;
                    // @ts-ignore
                    const __VLS_602 = __VLS_asFunctionalComponent(__VLS_601, new __VLS_601({
                        key: (String(key)),
                        size: "small",
                        effect: "plain",
                    }));
                    const __VLS_603 = __VLS_602({
                        key: (String(key)),
                        size: "small",
                        effect: "plain",
                    }, ...__VLS_functionalComponentArgsRest(__VLS_602));
                    __VLS_604.slots.default;
                    (key);
                    (value);
                    var __VLS_604;
                }
            }
            var __VLS_596;
        }
        var __VLS_592;
        var __VLS_580;
    }
    else if (__VLS_ctx.active === 'tasks') {
        __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
            ...{ class: "page-actions" },
        });
        const __VLS_605 = {}.ElButton;
        /** @type {[typeof __VLS_components.ElButton, typeof __VLS_components.elButton, typeof __VLS_components.ElButton, typeof __VLS_components.elButton, ]} */ ;
        // @ts-ignore
        const __VLS_606 = __VLS_asFunctionalComponent(__VLS_605, new __VLS_605({
            ...{ 'onClick': {} },
            type: "primary",
            icon: (__VLS_ctx.Setting),
        }));
        const __VLS_607 = __VLS_606({
            ...{ 'onClick': {} },
            type: "primary",
            icon: (__VLS_ctx.Setting),
        }, ...__VLS_functionalComponentArgsRest(__VLS_606));
        let __VLS_609;
        let __VLS_610;
        let __VLS_611;
        const __VLS_612 = {
            onClick: (...[$event]) => {
                if (!!(!__VLS_ctx.authenticated))
                    return;
                if (!!(__VLS_ctx.active === 'dashboard'))
                    return;
                if (!(__VLS_ctx.active === 'tasks'))
                    return;
                __VLS_ctx.taskDialog = true;
            }
        };
        __VLS_608.slots.default;
        var __VLS_608;
        for (const [task] of __VLS_getVForSourceType((__VLS_ctx.tasks))) {
            __VLS_asFunctionalElement(__VLS_intrinsicElements.details, __VLS_intrinsicElements.details)({
                key: (task.id),
                ...{ class: "dashboard-section" },
                open: true,
            });
            __VLS_asFunctionalElement(__VLS_intrinsicElements.summary, __VLS_intrinsicElements.summary)({});
            (task.name);
            const __VLS_613 = {}.ElCard;
            /** @type {[typeof __VLS_components.ElCard, typeof __VLS_components.elCard, typeof __VLS_components.ElCard, typeof __VLS_components.elCard, ]} */ ;
            // @ts-ignore
            const __VLS_614 = __VLS_asFunctionalComponent(__VLS_613, new __VLS_613({
                ...{ class: "task-card" },
            }));
            const __VLS_615 = __VLS_614({
                ...{ class: "task-card" },
            }, ...__VLS_functionalComponentArgsRest(__VLS_614));
            __VLS_616.slots.default;
            {
                const { header: __VLS_thisSlot } = __VLS_616.slots;
                __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
                    ...{ class: "card-head" },
                });
                __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({});
                __VLS_asFunctionalElement(__VLS_intrinsicElements.strong, __VLS_intrinsicElements.strong)({});
                (task.name);
                __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
                    ...{ class: "muted" },
                });
                (task.id);
                const __VLS_617 = {}.ElTag;
                /** @type {[typeof __VLS_components.ElTag, typeof __VLS_components.elTag, typeof __VLS_components.ElTag, typeof __VLS_components.elTag, ]} */ ;
                // @ts-ignore
                const __VLS_618 = __VLS_asFunctionalComponent(__VLS_617, new __VLS_617({
                    type: "success",
                }));
                const __VLS_619 = __VLS_618({
                    type: "success",
                }, ...__VLS_functionalComponentArgsRest(__VLS_618));
                __VLS_620.slots.default;
                var __VLS_620;
            }
            const __VLS_621 = {}.ElDescriptions;
            /** @type {[typeof __VLS_components.ElDescriptions, typeof __VLS_components.elDescriptions, typeof __VLS_components.ElDescriptions, typeof __VLS_components.elDescriptions, ]} */ ;
            // @ts-ignore
            const __VLS_622 = __VLS_asFunctionalComponent(__VLS_621, new __VLS_621({
                column: (3),
                border: true,
            }));
            const __VLS_623 = __VLS_622({
                column: (3),
                border: true,
            }, ...__VLS_functionalComponentArgsRest(__VLS_622));
            __VLS_624.slots.default;
            const __VLS_625 = {}.ElDescriptionsItem;
            /** @type {[typeof __VLS_components.ElDescriptionsItem, typeof __VLS_components.elDescriptionsItem, typeof __VLS_components.ElDescriptionsItem, typeof __VLS_components.elDescriptionsItem, ]} */ ;
            // @ts-ignore
            const __VLS_626 = __VLS_asFunctionalComponent(__VLS_625, new __VLS_625({
                label: "行业",
            }));
            const __VLS_627 = __VLS_626({
                label: "行业",
            }, ...__VLS_functionalComponentArgsRest(__VLS_626));
            __VLS_628.slots.default;
            (task.definition.industry);
            var __VLS_628;
            const __VLS_629 = {}.ElDescriptionsItem;
            /** @type {[typeof __VLS_components.ElDescriptionsItem, typeof __VLS_components.elDescriptionsItem, typeof __VLS_components.ElDescriptionsItem, typeof __VLS_components.elDescriptionsItem, ]} */ ;
            // @ts-ignore
            const __VLS_630 = __VLS_asFunctionalComponent(__VLS_629, new __VLS_629({
                label: "细分类",
            }));
            const __VLS_631 = __VLS_630({
                label: "细分类",
            }, ...__VLS_functionalComponentArgsRest(__VLS_630));
            __VLS_632.slots.default;
            (task.definition.subcategory);
            var __VLS_632;
            const __VLS_633 = {}.ElDescriptionsItem;
            /** @type {[typeof __VLS_components.ElDescriptionsItem, typeof __VLS_components.elDescriptionsItem, typeof __VLS_components.ElDescriptionsItem, typeof __VLS_components.elDescriptionsItem, ]} */ ;
            // @ts-ignore
            const __VLS_634 = __VLS_asFunctionalComponent(__VLS_633, new __VLS_633({
                label: "项目版本",
            }));
            const __VLS_635 = __VLS_634({
                label: "项目版本",
            }, ...__VLS_functionalComponentArgsRest(__VLS_634));
            __VLS_636.slots.default;
            (task.definition.project_version);
            var __VLS_636;
            const __VLS_637 = {}.ElDescriptionsItem;
            /** @type {[typeof __VLS_components.ElDescriptionsItem, typeof __VLS_components.elDescriptionsItem, typeof __VLS_components.ElDescriptionsItem, typeof __VLS_components.elDescriptionsItem, ]} */ ;
            // @ts-ignore
            const __VLS_638 = __VLS_asFunctionalComponent(__VLS_637, new __VLS_637({
                label: "投资金额",
            }));
            const __VLS_639 = __VLS_638({
                label: "投资金额",
            }, ...__VLS_functionalComponentArgsRest(__VLS_638));
            __VLS_640.slots.default;
            (task.definition.investment_min);
            (task.definition.investment_unit);
            var __VLS_640;
            const __VLS_641 = {}.ElDescriptionsItem;
            /** @type {[typeof __VLS_components.ElDescriptionsItem, typeof __VLS_components.elDescriptionsItem, typeof __VLS_components.ElDescriptionsItem, typeof __VLS_components.elDescriptionsItem, ]} */ ;
            // @ts-ignore
            const __VLS_642 = __VLS_asFunctionalComponent(__VLS_641, new __VLS_641({
                label: "工艺路线",
            }));
            const __VLS_643 = __VLS_642({
                label: "工艺路线",
            }, ...__VLS_functionalComponentArgsRest(__VLS_642));
            __VLS_644.slots.default;
            (task.definition.process_route);
            var __VLS_644;
            const __VLS_645 = {}.ElDescriptionsItem;
            /** @type {[typeof __VLS_components.ElDescriptionsItem, typeof __VLS_components.elDescriptionsItem, typeof __VLS_components.ElDescriptionsItem, typeof __VLS_components.elDescriptionsItem, ]} */ ;
            // @ts-ignore
            const __VLS_646 = __VLS_asFunctionalComponent(__VLS_645, new __VLS_645({
                label: "安全校验",
            }));
            const __VLS_647 = __VLS_646({
                label: "安全校验",
            }, ...__VLS_functionalComponentArgsRest(__VLS_646));
            __VLS_648.slots.default;
            const __VLS_649 = {}.ElTag;
            /** @type {[typeof __VLS_components.ElTag, typeof __VLS_components.elTag, typeof __VLS_components.ElTag, typeof __VLS_components.elTag, ]} */ ;
            // @ts-ignore
            const __VLS_650 = __VLS_asFunctionalComponent(__VLS_649, new __VLS_649({
                type: (task.last_verified?.ok ? 'success' : 'warning'),
            }));
            const __VLS_651 = __VLS_650({
                type: (task.last_verified?.ok ? 'success' : 'warning'),
            }, ...__VLS_functionalComponentArgsRest(__VLS_650));
            __VLS_652.slots.default;
            (task.last_verified?.ok ? '最近验证通过' : '等待首次验证');
            var __VLS_652;
            var __VLS_648;
            var __VLS_624;
            var __VLS_616;
        }
        __VLS_asFunctionalElement(__VLS_intrinsicElements.details, __VLS_intrinsicElements.details)({
            ...{ class: "dashboard-section" },
            open: true,
        });
        __VLS_asFunctionalElement(__VLS_intrinsicElements.summary, __VLS_intrinsicElements.summary)({});
        const __VLS_653 = {}.ElCard;
        /** @type {[typeof __VLS_components.ElCard, typeof __VLS_components.elCard, typeof __VLS_components.ElCard, typeof __VLS_components.elCard, ]} */ ;
        // @ts-ignore
        const __VLS_654 = __VLS_asFunctionalComponent(__VLS_653, new __VLS_653({}));
        const __VLS_655 = __VLS_654({}, ...__VLS_functionalComponentArgsRest(__VLS_654));
        __VLS_656.slots.default;
        {
            const { header: __VLS_thisSlot } = __VLS_656.slots;
        }
        const __VLS_657 = {}.ElTable;
        /** @type {[typeof __VLS_components.ElTable, typeof __VLS_components.elTable, typeof __VLS_components.ElTable, typeof __VLS_components.elTable, ]} */ ;
        // @ts-ignore
        const __VLS_658 = __VLS_asFunctionalComponent(__VLS_657, new __VLS_657({
            data: (__VLS_ctx.runs),
            stripe: true,
        }));
        const __VLS_659 = __VLS_658({
            data: (__VLS_ctx.runs),
            stripe: true,
        }, ...__VLS_functionalComponentArgsRest(__VLS_658));
        __VLS_660.slots.default;
        const __VLS_661 = {}.ElTableColumn;
        /** @type {[typeof __VLS_components.ElTableColumn, typeof __VLS_components.elTableColumn, ]} */ ;
        // @ts-ignore
        const __VLS_662 = __VLS_asFunctionalComponent(__VLS_661, new __VLS_661({
            prop: "id",
            label: "编号",
            width: "80",
        }));
        const __VLS_663 = __VLS_662({
            prop: "id",
            label: "编号",
            width: "80",
        }, ...__VLS_functionalComponentArgsRest(__VLS_662));
        const __VLS_665 = {}.ElTableColumn;
        /** @type {[typeof __VLS_components.ElTableColumn, typeof __VLS_components.elTableColumn, typeof __VLS_components.ElTableColumn, typeof __VLS_components.elTableColumn, ]} */ ;
        // @ts-ignore
        const __VLS_666 = __VLS_asFunctionalComponent(__VLS_665, new __VLS_665({
            prop: "status",
            label: "状态",
            width: "140",
        }));
        const __VLS_667 = __VLS_666({
            prop: "status",
            label: "状态",
            width: "140",
        }, ...__VLS_functionalComponentArgsRest(__VLS_666));
        __VLS_668.slots.default;
        {
            const { default: __VLS_thisSlot } = __VLS_668.slots;
            const [scope] = __VLS_getSlotParams(__VLS_thisSlot);
            const __VLS_669 = {}.ElTag;
            /** @type {[typeof __VLS_components.ElTag, typeof __VLS_components.elTag, typeof __VLS_components.ElTag, typeof __VLS_components.elTag, ]} */ ;
            // @ts-ignore
            const __VLS_670 = __VLS_asFunctionalComponent(__VLS_669, new __VLS_669({
                type: (__VLS_ctx.statusType(scope.row.status)),
            }));
            const __VLS_671 = __VLS_670({
                type: (__VLS_ctx.statusType(scope.row.status)),
            }, ...__VLS_functionalComponentArgsRest(__VLS_670));
            __VLS_672.slots.default;
            (scope.row.status);
            var __VLS_672;
        }
        var __VLS_668;
        const __VLS_673 = {}.ElTableColumn;
        /** @type {[typeof __VLS_components.ElTableColumn, typeof __VLS_components.elTableColumn, ]} */ ;
        // @ts-ignore
        const __VLS_674 = __VLS_asFunctionalComponent(__VLS_673, new __VLS_673({
            prop: "current_page",
            label: "断点页",
            width: "90",
        }));
        const __VLS_675 = __VLS_674({
            prop: "current_page",
            label: "断点页",
            width: "90",
        }, ...__VLS_functionalComponentArgsRest(__VLS_674));
        const __VLS_677 = {}.ElTableColumn;
        /** @type {[typeof __VLS_components.ElTableColumn, typeof __VLS_components.elTableColumn, ]} */ ;
        // @ts-ignore
        const __VLS_678 = __VLS_asFunctionalComponent(__VLS_677, new __VLS_677({
            prop: "success_count",
            label: "成功",
            width: "90",
        }));
        const __VLS_679 = __VLS_678({
            prop: "success_count",
            label: "成功",
            width: "90",
        }, ...__VLS_functionalComponentArgsRest(__VLS_678));
        const __VLS_681 = {}.ElTableColumn;
        /** @type {[typeof __VLS_components.ElTableColumn, typeof __VLS_components.elTableColumn, ]} */ ;
        // @ts-ignore
        const __VLS_682 = __VLS_asFunctionalComponent(__VLS_681, new __VLS_681({
            prop: "failure_count",
            label: "失败",
            width: "90",
        }));
        const __VLS_683 = __VLS_682({
            prop: "failure_count",
            label: "失败",
            width: "90",
        }, ...__VLS_functionalComponentArgsRest(__VLS_682));
        const __VLS_685 = {}.ElTableColumn;
        /** @type {[typeof __VLS_components.ElTableColumn, typeof __VLS_components.elTableColumn, ]} */ ;
        // @ts-ignore
        const __VLS_686 = __VLS_asFunctionalComponent(__VLS_685, new __VLS_685({
            prop: "message",
            label: "说明",
            showOverflowTooltip: true,
        }));
        const __VLS_687 = __VLS_686({
            prop: "message",
            label: "说明",
            showOverflowTooltip: true,
        }, ...__VLS_functionalComponentArgsRest(__VLS_686));
        var __VLS_660;
        var __VLS_656;
    }
    else if (__VLS_ctx.active === 'projects') {
        __VLS_asFunctionalElement(__VLS_intrinsicElements.details, __VLS_intrinsicElements.details)({
            ...{ class: "dashboard-section" },
            open: true,
        });
        __VLS_asFunctionalElement(__VLS_intrinsicElements.summary, __VLS_intrinsicElements.summary)({});
        const __VLS_689 = {}.ElCard;
        /** @type {[typeof __VLS_components.ElCard, typeof __VLS_components.elCard, typeof __VLS_components.ElCard, typeof __VLS_components.elCard, ]} */ ;
        // @ts-ignore
        const __VLS_690 = __VLS_asFunctionalComponent(__VLS_689, new __VLS_689({}));
        const __VLS_691 = __VLS_690({}, ...__VLS_functionalComponentArgsRest(__VLS_690));
        __VLS_692.slots.default;
        __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
            ...{ class: "toolbar" },
        });
        const __VLS_693 = {}.ElInput;
        /** @type {[typeof __VLS_components.ElInput, typeof __VLS_components.elInput, ]} */ ;
        // @ts-ignore
        const __VLS_694 = __VLS_asFunctionalComponent(__VLS_693, new __VLS_693({
            ...{ 'onKeyup': {} },
            modelValue: (__VLS_ctx.projectQuery.keyword),
            placeholder: "搜索项目名称或 URL",
            clearable: true,
            prefixIcon: (__VLS_ctx.Search),
        }));
        const __VLS_695 = __VLS_694({
            ...{ 'onKeyup': {} },
            modelValue: (__VLS_ctx.projectQuery.keyword),
            placeholder: "搜索项目名称或 URL",
            clearable: true,
            prefixIcon: (__VLS_ctx.Search),
        }, ...__VLS_functionalComponentArgsRest(__VLS_694));
        let __VLS_697;
        let __VLS_698;
        let __VLS_699;
        const __VLS_700 = {
            onKeyup: (__VLS_ctx.loadProjects)
        };
        var __VLS_696;
        const __VLS_701 = {}.ElSelect;
        /** @type {[typeof __VLS_components.ElSelect, typeof __VLS_components.elSelect, typeof __VLS_components.ElSelect, typeof __VLS_components.elSelect, ]} */ ;
        // @ts-ignore
        const __VLS_702 = __VLS_asFunctionalComponent(__VLS_701, new __VLS_701({
            modelValue: (__VLS_ctx.projectQuery.status),
            placeholder: "全部状态",
            clearable: true,
        }));
        const __VLS_703 = __VLS_702({
            modelValue: (__VLS_ctx.projectQuery.status),
            placeholder: "全部状态",
            clearable: true,
        }, ...__VLS_functionalComponentArgsRest(__VLS_702));
        __VLS_704.slots.default;
        const __VLS_705 = {}.ElOption;
        /** @type {[typeof __VLS_components.ElOption, typeof __VLS_components.elOption, ]} */ ;
        // @ts-ignore
        const __VLS_706 = __VLS_asFunctionalComponent(__VLS_705, new __VLS_705({
            label: "全部联系人完整",
            value: "completed",
        }));
        const __VLS_707 = __VLS_706({
            label: "全部联系人完整",
            value: "completed",
        }, ...__VLS_functionalComponentArgsRest(__VLS_706));
        const __VLS_709 = {}.ElOption;
        /** @type {[typeof __VLS_components.ElOption, typeof __VLS_components.elOption, ]} */ ;
        // @ts-ignore
        const __VLS_710 = __VLS_asFunctionalComponent(__VLS_709, new __VLS_709({
            label: "半成功（至少一人可联系）",
            value: "partial",
        }));
        const __VLS_711 = __VLS_710({
            label: "半成功（至少一人可联系）",
            value: "partial",
        }, ...__VLS_functionalComponentArgsRest(__VLS_710));
        const __VLS_713 = {}.ElOption;
        /** @type {[typeof __VLS_components.ElOption, typeof __VLS_components.elOption, ]} */ ;
        // @ts-ignore
        const __VLS_714 = __VLS_asFunctionalComponent(__VLS_713, new __VLS_713({
            label: "失败",
            value: "failed",
        }));
        const __VLS_715 = __VLS_714({
            label: "失败",
            value: "failed",
        }, ...__VLS_functionalComponentArgsRest(__VLS_714));
        const __VLS_717 = {}.ElOption;
        /** @type {[typeof __VLS_components.ElOption, typeof __VLS_components.elOption, ]} */ ;
        // @ts-ignore
        const __VLS_718 = __VLS_asFunctionalComponent(__VLS_717, new __VLS_717({
            label: "待处理",
            value: "discovered",
        }));
        const __VLS_719 = __VLS_718({
            label: "待处理",
            value: "discovered",
        }, ...__VLS_functionalComponentArgsRest(__VLS_718));
        var __VLS_704;
        const __VLS_721 = {}.ElButton;
        /** @type {[typeof __VLS_components.ElButton, typeof __VLS_components.elButton, typeof __VLS_components.ElButton, typeof __VLS_components.elButton, ]} */ ;
        // @ts-ignore
        const __VLS_722 = __VLS_asFunctionalComponent(__VLS_721, new __VLS_721({
            ...{ 'onClick': {} },
            type: "primary",
        }));
        const __VLS_723 = __VLS_722({
            ...{ 'onClick': {} },
            type: "primary",
        }, ...__VLS_functionalComponentArgsRest(__VLS_722));
        let __VLS_725;
        let __VLS_726;
        let __VLS_727;
        const __VLS_728 = {
            onClick: (__VLS_ctx.loadProjects)
        };
        __VLS_724.slots.default;
        var __VLS_724;
        const __VLS_729 = {}.ElButton;
        /** @type {[typeof __VLS_components.ElButton, typeof __VLS_components.elButton, typeof __VLS_components.ElButton, typeof __VLS_components.elButton, ]} */ ;
        // @ts-ignore
        const __VLS_730 = __VLS_asFunctionalComponent(__VLS_729, new __VLS_729({
            ...{ 'onClick': {} },
        }));
        const __VLS_731 = __VLS_730({
            ...{ 'onClick': {} },
        }, ...__VLS_functionalComponentArgsRest(__VLS_730));
        let __VLS_733;
        let __VLS_734;
        let __VLS_735;
        const __VLS_736 = {
            onClick: (...[$event]) => {
                if (!!(!__VLS_ctx.authenticated))
                    return;
                if (!!(__VLS_ctx.active === 'dashboard'))
                    return;
                if (!!(__VLS_ctx.active === 'tasks'))
                    return;
                if (!(__VLS_ctx.active === 'projects'))
                    return;
                __VLS_ctx.showPhones = !__VLS_ctx.showPhones;
            }
        };
        __VLS_732.slots.default;
        (__VLS_ctx.showPhones ? '隐藏完整电话' : '显示完整电话');
        var __VLS_732;
        const __VLS_737 = {}.ElButton;
        /** @type {[typeof __VLS_components.ElButton, typeof __VLS_components.elButton, typeof __VLS_components.ElButton, typeof __VLS_components.elButton, ]} */ ;
        // @ts-ignore
        const __VLS_738 = __VLS_asFunctionalComponent(__VLS_737, new __VLS_737({
            ...{ 'onClick': {} },
            icon: (__VLS_ctx.Download),
        }));
        const __VLS_739 = __VLS_738({
            ...{ 'onClick': {} },
            icon: (__VLS_ctx.Download),
        }, ...__VLS_functionalComponentArgsRest(__VLS_738));
        let __VLS_741;
        let __VLS_742;
        let __VLS_743;
        const __VLS_744 = {
            onClick: (__VLS_ctx.exportExcel)
        };
        __VLS_740.slots.default;
        var __VLS_740;
        const __VLS_745 = {}.ElTable;
        /** @type {[typeof __VLS_components.ElTable, typeof __VLS_components.elTable, typeof __VLS_components.ElTable, typeof __VLS_components.elTable, ]} */ ;
        // @ts-ignore
        const __VLS_746 = __VLS_asFunctionalComponent(__VLS_745, new __VLS_745({
            data: (__VLS_ctx.projects.items),
            stripe: true,
        }));
        const __VLS_747 = __VLS_746({
            data: (__VLS_ctx.projects.items),
            stripe: true,
        }, ...__VLS_functionalComponentArgsRest(__VLS_746));
        __VLS_748.slots.default;
        const __VLS_749 = {}.ElTableColumn;
        /** @type {[typeof __VLS_components.ElTableColumn, typeof __VLS_components.elTableColumn, typeof __VLS_components.ElTableColumn, typeof __VLS_components.elTableColumn, ]} */ ;
        // @ts-ignore
        const __VLS_750 = __VLS_asFunctionalComponent(__VLS_749, new __VLS_749({
            prop: "name",
            label: "项目名称",
            minWidth: "360",
        }));
        const __VLS_751 = __VLS_750({
            prop: "name",
            label: "项目名称",
            minWidth: "360",
        }, ...__VLS_functionalComponentArgsRest(__VLS_750));
        __VLS_752.slots.default;
        {
            const { default: __VLS_thisSlot } = __VLS_752.slots;
            const [scope] = __VLS_getSlotParams(__VLS_thisSlot);
            if (scope.row.url) {
                __VLS_asFunctionalElement(__VLS_intrinsicElements.a, __VLS_intrinsicElements.a)({
                    href: (scope.row.url),
                    target: "_blank",
                });
                (scope.row.name);
            }
            else {
                __VLS_asFunctionalElement(__VLS_intrinsicElements.span, __VLS_intrinsicElements.span)({});
                (scope.row.name);
            }
        }
        var __VLS_752;
        const __VLS_753 = {}.ElTableColumn;
        /** @type {[typeof __VLS_components.ElTableColumn, typeof __VLS_components.elTableColumn, typeof __VLS_components.ElTableColumn, typeof __VLS_components.elTableColumn, ]} */ ;
        // @ts-ignore
        const __VLS_754 = __VLS_asFunctionalComponent(__VLS_753, new __VLS_753({
            label: "联系人",
            minWidth: "640",
        }));
        const __VLS_755 = __VLS_754({
            label: "联系人",
            minWidth: "640",
        }, ...__VLS_functionalComponentArgsRest(__VLS_754));
        __VLS_756.slots.default;
        {
            const { default: __VLS_thisSlot } = __VLS_756.slots;
            const [scope] = __VLS_getSlotParams(__VLS_thisSlot);
            for (const [contact] of __VLS_getVForSourceType((scope.row.contacts))) {
                __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
                    key: (contact.id),
                    ...{ class: "contact-record" },
                });
                __VLS_asFunctionalElement(__VLS_intrinsicElements.span, __VLS_intrinsicElements.span)({
                    ...{ class: "contact-company" },
                });
                (contact.organization || '-');
                __VLS_asFunctionalElement(__VLS_intrinsicElements.strong, __VLS_intrinsicElements.strong)({});
                (contact.name);
                __VLS_asFunctionalElement(__VLS_intrinsicElements.span, __VLS_intrinsicElements.span)({});
                (contact.department || '-');
                __VLS_asFunctionalElement(__VLS_intrinsicElements.span, __VLS_intrinsicElements.span)({});
                (contact.role || '-');
                __VLS_asFunctionalElement(__VLS_intrinsicElements.span, __VLS_intrinsicElements.span)({});
                (__VLS_ctx.maskPhone(contact.phone));
                __VLS_asFunctionalElement(__VLS_intrinsicElements.small, __VLS_intrinsicElements.small)({
                    title: (contact.company_address),
                });
                (contact.company_address || '-');
            }
        }
        var __VLS_756;
        const __VLS_757 = {}.ElTableColumn;
        /** @type {[typeof __VLS_components.ElTableColumn, typeof __VLS_components.elTableColumn, ]} */ ;
        // @ts-ignore
        const __VLS_758 = __VLS_asFunctionalComponent(__VLS_757, new __VLS_757({
            prop: "source",
            label: "来源",
            width: "120",
        }));
        const __VLS_759 = __VLS_758({
            prop: "source",
            label: "来源",
            width: "120",
        }, ...__VLS_functionalComponentArgsRest(__VLS_758));
        const __VLS_761 = {}.ElTableColumn;
        /** @type {[typeof __VLS_components.ElTableColumn, typeof __VLS_components.elTableColumn, typeof __VLS_components.ElTableColumn, typeof __VLS_components.elTableColumn, ]} */ ;
        // @ts-ignore
        const __VLS_762 = __VLS_asFunctionalComponent(__VLS_761, new __VLS_761({
            prop: "status",
            label: "状态",
            width: "120",
        }));
        const __VLS_763 = __VLS_762({
            prop: "status",
            label: "状态",
            width: "120",
        }, ...__VLS_functionalComponentArgsRest(__VLS_762));
        __VLS_764.slots.default;
        {
            const { default: __VLS_thisSlot } = __VLS_764.slots;
            const [scope] = __VLS_getSlotParams(__VLS_thisSlot);
            const __VLS_765 = {}.ElTag;
            /** @type {[typeof __VLS_components.ElTag, typeof __VLS_components.elTag, typeof __VLS_components.ElTag, typeof __VLS_components.elTag, ]} */ ;
            // @ts-ignore
            const __VLS_766 = __VLS_asFunctionalComponent(__VLS_765, new __VLS_765({
                type: (__VLS_ctx.statusType(scope.row.status)),
            }));
            const __VLS_767 = __VLS_766({
                type: (__VLS_ctx.statusType(scope.row.status)),
            }, ...__VLS_functionalComponentArgsRest(__VLS_766));
            __VLS_768.slots.default;
            (scope.row.status);
            var __VLS_768;
        }
        var __VLS_764;
        const __VLS_769 = {}.ElTableColumn;
        /** @type {[typeof __VLS_components.ElTableColumn, typeof __VLS_components.elTableColumn, typeof __VLS_components.ElTableColumn, typeof __VLS_components.elTableColumn, ]} */ ;
        // @ts-ignore
        const __VLS_770 = __VLS_asFunctionalComponent(__VLS_769, new __VLS_769({
            label: "采集批次",
            minWidth: "250",
        }));
        const __VLS_771 = __VLS_770({
            label: "采集批次",
            minWidth: "250",
        }, ...__VLS_functionalComponentArgsRest(__VLS_770));
        __VLS_772.slots.default;
        {
            const { default: __VLS_thisSlot } = __VLS_772.slots;
            const [scope] = __VLS_getSlotParams(__VLS_thisSlot);
            __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
                ...{ class: "batch-cell" },
            });
            __VLS_asFunctionalElement(__VLS_intrinsicElements.strong, __VLS_intrinsicElements.strong)({});
            (scope.row.batch_name);
            if (scope.row.batch_signature) {
                __VLS_asFunctionalElement(__VLS_intrinsicElements.small, __VLS_intrinsicElements.small)({});
                (scope.row.batch_signature.slice(0, 12));
            }
        }
        var __VLS_772;
        const __VLS_773 = {}.ElTableColumn;
        /** @type {[typeof __VLS_components.ElTableColumn, typeof __VLS_components.elTableColumn, typeof __VLS_components.ElTableColumn, typeof __VLS_components.elTableColumn, ]} */ ;
        // @ts-ignore
        const __VLS_774 = __VLS_asFunctionalComponent(__VLS_773, new __VLS_773({
            label: "采集时间",
            width: "180",
        }));
        const __VLS_775 = __VLS_774({
            label: "采集时间",
            width: "180",
        }, ...__VLS_functionalComponentArgsRest(__VLS_774));
        __VLS_776.slots.default;
        {
            const { default: __VLS_thisSlot } = __VLS_776.slots;
            const [scope] = __VLS_getSlotParams(__VLS_thisSlot);
            (__VLS_ctx.formatDateTime(scope.row.collection_time));
        }
        var __VLS_776;
        var __VLS_748;
        const __VLS_777 = {}.ElPagination;
        /** @type {[typeof __VLS_components.ElPagination, typeof __VLS_components.elPagination, ]} */ ;
        // @ts-ignore
        const __VLS_778 = __VLS_asFunctionalComponent(__VLS_777, new __VLS_777({
            ...{ 'onCurrentChange': {} },
            currentPage: (__VLS_ctx.projectQuery.page),
            pageSize: (__VLS_ctx.projectQuery.page_size),
            total: (__VLS_ctx.projects.total),
            layout: "total, prev, pager, next",
        }));
        const __VLS_779 = __VLS_778({
            ...{ 'onCurrentChange': {} },
            currentPage: (__VLS_ctx.projectQuery.page),
            pageSize: (__VLS_ctx.projectQuery.page_size),
            total: (__VLS_ctx.projects.total),
            layout: "total, prev, pager, next",
        }, ...__VLS_functionalComponentArgsRest(__VLS_778));
        let __VLS_781;
        let __VLS_782;
        let __VLS_783;
        const __VLS_784 = {
            onCurrentChange: (__VLS_ctx.loadProjects)
        };
        var __VLS_780;
        var __VLS_692;
    }
    else if (__VLS_ctx.active === 'failures') {
        const __VLS_785 = {}.ElAlert;
        /** @type {[typeof __VLS_components.ElAlert, typeof __VLS_components.elAlert, ]} */ ;
        // @ts-ignore
        const __VLS_786 = __VLS_asFunctionalComponent(__VLS_785, new __VLS_785({
            title: "失败项目不会自动批量重试。请先人工选择单条验证，确认后再自行多选。",
            type: "info",
            showIcon: true,
            closable: (false),
        }));
        const __VLS_787 = __VLS_786({
            title: "失败项目不会自动批量重试。请先人工选择单条验证，确认后再自行多选。",
            type: "info",
            showIcon: true,
            closable: (false),
        }, ...__VLS_functionalComponentArgsRest(__VLS_786));
        __VLS_asFunctionalElement(__VLS_intrinsicElements.details, __VLS_intrinsicElements.details)({
            ...{ class: "dashboard-section" },
            open: true,
        });
        __VLS_asFunctionalElement(__VLS_intrinsicElements.summary, __VLS_intrinsicElements.summary)({});
        const __VLS_789 = {}.ElCard;
        /** @type {[typeof __VLS_components.ElCard, typeof __VLS_components.elCard, typeof __VLS_components.ElCard, typeof __VLS_components.elCard, ]} */ ;
        // @ts-ignore
        const __VLS_790 = __VLS_asFunctionalComponent(__VLS_789, new __VLS_789({}));
        const __VLS_791 = __VLS_790({}, ...__VLS_functionalComponentArgsRest(__VLS_790));
        __VLS_792.slots.default;
        __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
            ...{ class: "toolbar" },
        });
        const __VLS_793 = {}.ElButton;
        /** @type {[typeof __VLS_components.ElButton, typeof __VLS_components.elButton, typeof __VLS_components.ElButton, typeof __VLS_components.elButton, ]} */ ;
        // @ts-ignore
        const __VLS_794 = __VLS_asFunctionalComponent(__VLS_793, new __VLS_793({
            ...{ 'onClick': {} },
            type: "primary",
            disabled: (!__VLS_ctx.selectedFailures.length),
        }));
        const __VLS_795 = __VLS_794({
            ...{ 'onClick': {} },
            type: "primary",
            disabled: (!__VLS_ctx.selectedFailures.length),
        }, ...__VLS_functionalComponentArgsRest(__VLS_794));
        let __VLS_797;
        let __VLS_798;
        let __VLS_799;
        const __VLS_800 = {
            onClick: (__VLS_ctx.retrySelected)
        };
        __VLS_796.slots.default;
        (__VLS_ctx.selectedFailures.length);
        var __VLS_796;
        __VLS_asFunctionalElement(__VLS_intrinsicElements.span, __VLS_intrinsicElements.span)({
            ...{ class: "muted" },
        });
        const __VLS_801 = {}.ElTable;
        /** @type {[typeof __VLS_components.ElTable, typeof __VLS_components.elTable, typeof __VLS_components.ElTable, typeof __VLS_components.elTable, ]} */ ;
        // @ts-ignore
        const __VLS_802 = __VLS_asFunctionalComponent(__VLS_801, new __VLS_801({
            ...{ 'onSelectionChange': {} },
            data: (__VLS_ctx.failures),
            rowKey: "project_id",
            stripe: true,
        }));
        const __VLS_803 = __VLS_802({
            ...{ 'onSelectionChange': {} },
            data: (__VLS_ctx.failures),
            rowKey: "project_id",
            stripe: true,
        }, ...__VLS_functionalComponentArgsRest(__VLS_802));
        let __VLS_805;
        let __VLS_806;
        let __VLS_807;
        const __VLS_808 = {
            onSelectionChange: (...[$event]) => {
                if (!!(!__VLS_ctx.authenticated))
                    return;
                if (!!(__VLS_ctx.active === 'dashboard'))
                    return;
                if (!!(__VLS_ctx.active === 'tasks'))
                    return;
                if (!!(__VLS_ctx.active === 'projects'))
                    return;
                if (!(__VLS_ctx.active === 'failures'))
                    return;
                __VLS_ctx.selectedFailures = $event;
            }
        };
        __VLS_804.slots.default;
        const __VLS_809 = {}.ElTableColumn;
        /** @type {[typeof __VLS_components.ElTableColumn, typeof __VLS_components.elTableColumn, ]} */ ;
        // @ts-ignore
        const __VLS_810 = __VLS_asFunctionalComponent(__VLS_809, new __VLS_809({
            type: "selection",
            width: "48",
        }));
        const __VLS_811 = __VLS_810({
            type: "selection",
            width: "48",
        }, ...__VLS_functionalComponentArgsRest(__VLS_810));
        const __VLS_813 = {}.ElTableColumn;
        /** @type {[typeof __VLS_components.ElTableColumn, typeof __VLS_components.elTableColumn, typeof __VLS_components.ElTableColumn, typeof __VLS_components.elTableColumn, ]} */ ;
        // @ts-ignore
        const __VLS_814 = __VLS_asFunctionalComponent(__VLS_813, new __VLS_813({
            prop: "project_name",
            label: "项目",
            minWidth: "320",
        }));
        const __VLS_815 = __VLS_814({
            prop: "project_name",
            label: "项目",
            minWidth: "320",
        }, ...__VLS_functionalComponentArgsRest(__VLS_814));
        __VLS_816.slots.default;
        {
            const { default: __VLS_thisSlot } = __VLS_816.slots;
            const [scope] = __VLS_getSlotParams(__VLS_thisSlot);
            __VLS_asFunctionalElement(__VLS_intrinsicElements.a, __VLS_intrinsicElements.a)({
                href: (scope.row.project_url),
                target: "_blank",
            });
            (scope.row.project_name);
        }
        var __VLS_816;
        const __VLS_817 = {}.ElTableColumn;
        /** @type {[typeof __VLS_components.ElTableColumn, typeof __VLS_components.elTableColumn, typeof __VLS_components.ElTableColumn, typeof __VLS_components.elTableColumn, ]} */ ;
        // @ts-ignore
        const __VLS_818 = __VLS_asFunctionalComponent(__VLS_817, new __VLS_817({
            prop: "error_code",
            label: "错误类型",
            width: "170",
        }));
        const __VLS_819 = __VLS_818({
            prop: "error_code",
            label: "错误类型",
            width: "170",
        }, ...__VLS_functionalComponentArgsRest(__VLS_818));
        __VLS_820.slots.default;
        {
            const { default: __VLS_thisSlot } = __VLS_820.slots;
            const [scope] = __VLS_getSlotParams(__VLS_thisSlot);
            const __VLS_821 = {}.ElTag;
            /** @type {[typeof __VLS_components.ElTag, typeof __VLS_components.elTag, typeof __VLS_components.ElTag, typeof __VLS_components.elTag, ]} */ ;
            // @ts-ignore
            const __VLS_822 = __VLS_asFunctionalComponent(__VLS_821, new __VLS_821({
                type: "danger",
            }));
            const __VLS_823 = __VLS_822({
                type: "danger",
            }, ...__VLS_functionalComponentArgsRest(__VLS_822));
            __VLS_824.slots.default;
            (scope.row.error_code);
            var __VLS_824;
        }
        var __VLS_820;
        const __VLS_825 = {}.ElTableColumn;
        /** @type {[typeof __VLS_components.ElTableColumn, typeof __VLS_components.elTableColumn, ]} */ ;
        // @ts-ignore
        const __VLS_826 = __VLS_asFunctionalComponent(__VLS_825, new __VLS_825({
            prop: "stage",
            label: "失败步骤",
            width: "130",
        }));
        const __VLS_827 = __VLS_826({
            prop: "stage",
            label: "失败步骤",
            width: "130",
        }, ...__VLS_functionalComponentArgsRest(__VLS_826));
        const __VLS_829 = {}.ElTableColumn;
        /** @type {[typeof __VLS_components.ElTableColumn, typeof __VLS_components.elTableColumn, ]} */ ;
        // @ts-ignore
        const __VLS_830 = __VLS_asFunctionalComponent(__VLS_829, new __VLS_829({
            prop: "error_message",
            label: "原因",
            minWidth: "260",
            showOverflowTooltip: true,
        }));
        const __VLS_831 = __VLS_830({
            prop: "error_message",
            label: "原因",
            minWidth: "260",
            showOverflowTooltip: true,
        }, ...__VLS_functionalComponentArgsRest(__VLS_830));
        const __VLS_833 = {}.ElTableColumn;
        /** @type {[typeof __VLS_components.ElTableColumn, typeof __VLS_components.elTableColumn, typeof __VLS_components.ElTableColumn, typeof __VLS_components.elTableColumn, ]} */ ;
        // @ts-ignore
        const __VLS_834 = __VLS_asFunctionalComponent(__VLS_833, new __VLS_833({
            label: "操作",
            width: "150",
        }));
        const __VLS_835 = __VLS_834({
            label: "操作",
            width: "150",
        }, ...__VLS_functionalComponentArgsRest(__VLS_834));
        __VLS_836.slots.default;
        {
            const { default: __VLS_thisSlot } = __VLS_836.slots;
            const [scope] = __VLS_getSlotParams(__VLS_thisSlot);
            const __VLS_837 = {}.ElButton;
            /** @type {[typeof __VLS_components.ElButton, typeof __VLS_components.elButton, typeof __VLS_components.ElButton, typeof __VLS_components.elButton, ]} */ ;
            // @ts-ignore
            const __VLS_838 = __VLS_asFunctionalComponent(__VLS_837, new __VLS_837({
                ...{ 'onClick': {} },
                link: true,
            }));
            const __VLS_839 = __VLS_838({
                ...{ 'onClick': {} },
                link: true,
            }, ...__VLS_functionalComponentArgsRest(__VLS_838));
            let __VLS_841;
            let __VLS_842;
            let __VLS_843;
            const __VLS_844 = {
                onClick: (...[$event]) => {
                    if (!!(!__VLS_ctx.authenticated))
                        return;
                    if (!!(__VLS_ctx.active === 'dashboard'))
                        return;
                    if (!!(__VLS_ctx.active === 'tasks'))
                        return;
                    if (!!(__VLS_ctx.active === 'projects'))
                        return;
                    if (!(__VLS_ctx.active === 'failures'))
                        return;
                    __VLS_ctx.failureDetail = scope.row;
                }
            };
            __VLS_840.slots.default;
            var __VLS_840;
            const __VLS_845 = {}.ElButton;
            /** @type {[typeof __VLS_components.ElButton, typeof __VLS_components.elButton, typeof __VLS_components.ElButton, typeof __VLS_components.elButton, ]} */ ;
            // @ts-ignore
            const __VLS_846 = __VLS_asFunctionalComponent(__VLS_845, new __VLS_845({
                ...{ 'onClick': {} },
                link: true,
                type: "primary",
            }));
            const __VLS_847 = __VLS_846({
                ...{ 'onClick': {} },
                link: true,
                type: "primary",
            }, ...__VLS_functionalComponentArgsRest(__VLS_846));
            let __VLS_849;
            let __VLS_850;
            let __VLS_851;
            const __VLS_852 = {
                onClick: (...[$event]) => {
                    if (!!(!__VLS_ctx.authenticated))
                        return;
                    if (!!(__VLS_ctx.active === 'dashboard'))
                        return;
                    if (!!(__VLS_ctx.active === 'tasks'))
                        return;
                    if (!!(__VLS_ctx.active === 'projects'))
                        return;
                    if (!(__VLS_ctx.active === 'failures'))
                        return;
                    __VLS_ctx.retryOne(scope.row);
                }
            };
            __VLS_848.slots.default;
            var __VLS_848;
        }
        var __VLS_836;
        var __VLS_804;
        var __VLS_792;
    }
    else if (__VLS_ctx.active === 'nodes') {
        __VLS_asFunctionalElement(__VLS_intrinsicElements.details, __VLS_intrinsicElements.details)({
            ...{ class: "dashboard-section" },
            open: true,
        });
        __VLS_asFunctionalElement(__VLS_intrinsicElements.summary, __VLS_intrinsicElements.summary)({});
        const __VLS_853 = {}.ElCard;
        /** @type {[typeof __VLS_components.ElCard, typeof __VLS_components.elCard, typeof __VLS_components.ElCard, typeof __VLS_components.elCard, ]} */ ;
        // @ts-ignore
        const __VLS_854 = __VLS_asFunctionalComponent(__VLS_853, new __VLS_853({}));
        const __VLS_855 = __VLS_854({}, ...__VLS_functionalComponentArgsRest(__VLS_854));
        __VLS_856.slots.default;
        {
            const { header: __VLS_thisSlot } = __VLS_856.slots;
            __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
                ...{ class: "card-head" },
            });
            __VLS_asFunctionalElement(__VLS_intrinsicElements.span, __VLS_intrinsicElements.span)({});
            __VLS_asFunctionalElement(__VLS_intrinsicElements.span, __VLS_intrinsicElements.span)({
                ...{ class: "muted" },
            });
        }
        const __VLS_857 = {}.ElTable;
        /** @type {[typeof __VLS_components.ElTable, typeof __VLS_components.elTable, typeof __VLS_components.ElTable, typeof __VLS_components.elTable, ]} */ ;
        // @ts-ignore
        const __VLS_858 = __VLS_asFunctionalComponent(__VLS_857, new __VLS_857({
            data: (__VLS_ctx.nodes),
            stripe: true,
        }));
        const __VLS_859 = __VLS_858({
            data: (__VLS_ctx.nodes),
            stripe: true,
        }, ...__VLS_functionalComponentArgsRest(__VLS_858));
        __VLS_860.slots.default;
        const __VLS_861 = {}.ElTableColumn;
        /** @type {[typeof __VLS_components.ElTableColumn, typeof __VLS_components.elTableColumn, ]} */ ;
        // @ts-ignore
        const __VLS_862 = __VLS_asFunctionalComponent(__VLS_861, new __VLS_861({
            prop: "page",
            label: "页面",
            width: "160",
        }));
        const __VLS_863 = __VLS_862({
            prop: "page",
            label: "页面",
            width: "160",
        }, ...__VLS_functionalComponentArgsRest(__VLS_862));
        const __VLS_865 = {}.ElTableColumn;
        /** @type {[typeof __VLS_components.ElTableColumn, typeof __VLS_components.elTableColumn, ]} */ ;
        // @ts-ignore
        const __VLS_866 = __VLS_asFunctionalComponent(__VLS_865, new __VLS_865({
            prop: "node",
            label: "节点",
            width: "200",
        }));
        const __VLS_867 = __VLS_866({
            prop: "node",
            label: "节点",
            width: "200",
        }, ...__VLS_functionalComponentArgsRest(__VLS_866));
        const __VLS_869 = {}.ElTableColumn;
        /** @type {[typeof __VLS_components.ElTableColumn, typeof __VLS_components.elTableColumn, typeof __VLS_components.ElTableColumn, typeof __VLS_components.elTableColumn, ]} */ ;
        // @ts-ignore
        const __VLS_870 = __VLS_asFunctionalComponent(__VLS_869, new __VLS_869({
            prop: "status",
            label: "状态",
            width: "140",
        }));
        const __VLS_871 = __VLS_870({
            prop: "status",
            label: "状态",
            width: "140",
        }, ...__VLS_functionalComponentArgsRest(__VLS_870));
        __VLS_872.slots.default;
        {
            const { default: __VLS_thisSlot } = __VLS_872.slots;
            const [scope] = __VLS_getSlotParams(__VLS_thisSlot);
            const __VLS_873 = {}.ElTag;
            /** @type {[typeof __VLS_components.ElTag, typeof __VLS_components.elTag, typeof __VLS_components.ElTag, typeof __VLS_components.elTag, ]} */ ;
            // @ts-ignore
            const __VLS_874 = __VLS_asFunctionalComponent(__VLS_873, new __VLS_873({
                type: (__VLS_ctx.statusType(scope.row.status)),
            }));
            const __VLS_875 = __VLS_874({
                type: (__VLS_ctx.statusType(scope.row.status)),
            }, ...__VLS_functionalComponentArgsRest(__VLS_874));
            __VLS_876.slots.default;
            (scope.row.status);
            var __VLS_876;
        }
        var __VLS_872;
        const __VLS_877 = {}.ElTableColumn;
        /** @type {[typeof __VLS_components.ElTableColumn, typeof __VLS_components.elTableColumn, ]} */ ;
        // @ts-ignore
        const __VLS_878 = __VLS_asFunctionalComponent(__VLS_877, new __VLS_877({
            prop: "match_count",
            label: "匹配数",
            width: "100",
        }));
        const __VLS_879 = __VLS_878({
            prop: "match_count",
            label: "匹配数",
            width: "100",
        }, ...__VLS_functionalComponentArgsRest(__VLS_878));
        const __VLS_881 = {}.ElTableColumn;
        /** @type {[typeof __VLS_components.ElTableColumn, typeof __VLS_components.elTableColumn, ]} */ ;
        // @ts-ignore
        const __VLS_882 = __VLS_asFunctionalComponent(__VLS_881, new __VLS_881({
            prop: "details",
            label: "定位策略/错误",
            showOverflowTooltip: true,
        }));
        const __VLS_883 = __VLS_882({
            prop: "details",
            label: "定位策略/错误",
            showOverflowTooltip: true,
        }, ...__VLS_functionalComponentArgsRest(__VLS_882));
        var __VLS_860;
        var __VLS_856;
    }
    else {
        __VLS_asFunctionalElement(__VLS_intrinsicElements.details, __VLS_intrinsicElements.details)({
            ...{ class: "dashboard-section" },
            open: true,
        });
        __VLS_asFunctionalElement(__VLS_intrinsicElements.summary, __VLS_intrinsicElements.summary)({});
        const __VLS_885 = {}.ElCard;
        /** @type {[typeof __VLS_components.ElCard, typeof __VLS_components.elCard, typeof __VLS_components.ElCard, typeof __VLS_components.elCard, ]} */ ;
        // @ts-ignore
        const __VLS_886 = __VLS_asFunctionalComponent(__VLS_885, new __VLS_885({
            ...{ class: "log-card" },
        }));
        const __VLS_887 = __VLS_886({
            ...{ class: "log-card" },
        }, ...__VLS_functionalComponentArgsRest(__VLS_886));
        __VLS_888.slots.default;
        {
            const { header: __VLS_thisSlot } = __VLS_888.slots;
            __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
                ...{ class: "card-head" },
            });
            __VLS_asFunctionalElement(__VLS_intrinsicElements.span, __VLS_intrinsicElements.span)({});
            const __VLS_889 = {}.ElButton;
            /** @type {[typeof __VLS_components.ElButton, typeof __VLS_components.elButton, typeof __VLS_components.ElButton, typeof __VLS_components.elButton, ]} */ ;
            // @ts-ignore
            const __VLS_890 = __VLS_asFunctionalComponent(__VLS_889, new __VLS_889({
                ...{ 'onClick': {} },
                icon: (__VLS_ctx.Refresh),
            }));
            const __VLS_891 = __VLS_890({
                ...{ 'onClick': {} },
                icon: (__VLS_ctx.Refresh),
            }, ...__VLS_functionalComponentArgsRest(__VLS_890));
            let __VLS_893;
            let __VLS_894;
            let __VLS_895;
            const __VLS_896 = {
                onClick: (__VLS_ctx.refreshAll)
            };
            __VLS_892.slots.default;
            var __VLS_892;
        }
        __VLS_asFunctionalElement(__VLS_intrinsicElements.pre, __VLS_intrinsicElements.pre)({});
        (__VLS_ctx.logLines.join('\n') || '暂无日志');
        var __VLS_888;
    }
    var __VLS_160;
    var __VLS_140;
    const __VLS_897 = {}.ElDialog;
    /** @type {[typeof __VLS_components.ElDialog, typeof __VLS_components.elDialog, typeof __VLS_components.ElDialog, typeof __VLS_components.elDialog, ]} */ ;
    // @ts-ignore
    const __VLS_898 = __VLS_asFunctionalComponent(__VLS_897, new __VLS_897({
        modelValue: (__VLS_ctx.taskDialog),
        title: "新建筛选任务",
        width: "640px",
    }));
    const __VLS_899 = __VLS_898({
        modelValue: (__VLS_ctx.taskDialog),
        title: "新建筛选任务",
        width: "640px",
    }, ...__VLS_functionalComponentArgsRest(__VLS_898));
    __VLS_900.slots.default;
    const __VLS_901 = {}.ElForm;
    /** @type {[typeof __VLS_components.ElForm, typeof __VLS_components.elForm, typeof __VLS_components.ElForm, typeof __VLS_components.elForm, ]} */ ;
    // @ts-ignore
    const __VLS_902 = __VLS_asFunctionalComponent(__VLS_901, new __VLS_901({
        labelPosition: "top",
    }));
    const __VLS_903 = __VLS_902({
        labelPosition: "top",
    }, ...__VLS_functionalComponentArgsRest(__VLS_902));
    __VLS_904.slots.default;
    const __VLS_905 = {}.ElFormItem;
    /** @type {[typeof __VLS_components.ElFormItem, typeof __VLS_components.elFormItem, typeof __VLS_components.ElFormItem, typeof __VLS_components.elFormItem, ]} */ ;
    // @ts-ignore
    const __VLS_906 = __VLS_asFunctionalComponent(__VLS_905, new __VLS_905({
        label: "任务名称",
    }));
    const __VLS_907 = __VLS_906({
        label: "任务名称",
    }, ...__VLS_functionalComponentArgsRest(__VLS_906));
    __VLS_908.slots.default;
    const __VLS_909 = {}.ElInput;
    /** @type {[typeof __VLS_components.ElInput, typeof __VLS_components.elInput, ]} */ ;
    // @ts-ignore
    const __VLS_910 = __VLS_asFunctionalComponent(__VLS_909, new __VLS_909({
        modelValue: (__VLS_ctx.taskForm.name),
        placeholder: "例如：医药原料药重点项目",
    }));
    const __VLS_911 = __VLS_910({
        modelValue: (__VLS_ctx.taskForm.name),
        placeholder: "例如：医药原料药重点项目",
    }, ...__VLS_functionalComponentArgsRest(__VLS_910));
    var __VLS_908;
    __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
        ...{ class: "form-grid" },
    });
    const __VLS_913 = {}.ElFormItem;
    /** @type {[typeof __VLS_components.ElFormItem, typeof __VLS_components.elFormItem, typeof __VLS_components.ElFormItem, typeof __VLS_components.elFormItem, ]} */ ;
    // @ts-ignore
    const __VLS_914 = __VLS_asFunctionalComponent(__VLS_913, new __VLS_913({
        label: "行业",
    }));
    const __VLS_915 = __VLS_914({
        label: "行业",
    }, ...__VLS_functionalComponentArgsRest(__VLS_914));
    __VLS_916.slots.default;
    const __VLS_917 = {}.ElInput;
    /** @type {[typeof __VLS_components.ElInput, typeof __VLS_components.elInput, ]} */ ;
    // @ts-ignore
    const __VLS_918 = __VLS_asFunctionalComponent(__VLS_917, new __VLS_917({
        modelValue: (__VLS_ctx.taskForm.industry),
    }));
    const __VLS_919 = __VLS_918({
        modelValue: (__VLS_ctx.taskForm.industry),
    }, ...__VLS_functionalComponentArgsRest(__VLS_918));
    var __VLS_916;
    const __VLS_921 = {}.ElFormItem;
    /** @type {[typeof __VLS_components.ElFormItem, typeof __VLS_components.elFormItem, typeof __VLS_components.ElFormItem, typeof __VLS_components.elFormItem, ]} */ ;
    // @ts-ignore
    const __VLS_922 = __VLS_asFunctionalComponent(__VLS_921, new __VLS_921({
        label: "细分类",
    }));
    const __VLS_923 = __VLS_922({
        label: "细分类",
    }, ...__VLS_functionalComponentArgsRest(__VLS_922));
    __VLS_924.slots.default;
    const __VLS_925 = {}.ElInput;
    /** @type {[typeof __VLS_components.ElInput, typeof __VLS_components.elInput, ]} */ ;
    // @ts-ignore
    const __VLS_926 = __VLS_asFunctionalComponent(__VLS_925, new __VLS_925({
        modelValue: (__VLS_ctx.taskForm.subcategory),
    }));
    const __VLS_927 = __VLS_926({
        modelValue: (__VLS_ctx.taskForm.subcategory),
    }, ...__VLS_functionalComponentArgsRest(__VLS_926));
    var __VLS_924;
    const __VLS_929 = {}.ElFormItem;
    /** @type {[typeof __VLS_components.ElFormItem, typeof __VLS_components.elFormItem, typeof __VLS_components.ElFormItem, typeof __VLS_components.elFormItem, ]} */ ;
    // @ts-ignore
    const __VLS_930 = __VLS_asFunctionalComponent(__VLS_929, new __VLS_929({
        label: "项目版本",
    }));
    const __VLS_931 = __VLS_930({
        label: "项目版本",
    }, ...__VLS_functionalComponentArgsRest(__VLS_930));
    __VLS_932.slots.default;
    const __VLS_933 = {}.ElInput;
    /** @type {[typeof __VLS_components.ElInput, typeof __VLS_components.elInput, ]} */ ;
    // @ts-ignore
    const __VLS_934 = __VLS_asFunctionalComponent(__VLS_933, new __VLS_933({
        modelValue: (__VLS_ctx.taskForm.project_version),
    }));
    const __VLS_935 = __VLS_934({
        modelValue: (__VLS_ctx.taskForm.project_version),
    }, ...__VLS_functionalComponentArgsRest(__VLS_934));
    var __VLS_932;
    const __VLS_937 = {}.ElFormItem;
    /** @type {[typeof __VLS_components.ElFormItem, typeof __VLS_components.elFormItem, typeof __VLS_components.ElFormItem, typeof __VLS_components.elFormItem, ]} */ ;
    // @ts-ignore
    const __VLS_938 = __VLS_asFunctionalComponent(__VLS_937, new __VLS_937({
        label: "投资下限（万）",
    }));
    const __VLS_939 = __VLS_938({
        label: "投资下限（万）",
    }, ...__VLS_functionalComponentArgsRest(__VLS_938));
    __VLS_940.slots.default;
    const __VLS_941 = {}.ElInputNumber;
    /** @type {[typeof __VLS_components.ElInputNumber, typeof __VLS_components.elInputNumber, ]} */ ;
    // @ts-ignore
    const __VLS_942 = __VLS_asFunctionalComponent(__VLS_941, new __VLS_941({
        modelValue: (__VLS_ctx.taskForm.investment_min),
        min: (0),
        controlsPosition: "right",
    }));
    const __VLS_943 = __VLS_942({
        modelValue: (__VLS_ctx.taskForm.investment_min),
        min: (0),
        controlsPosition: "right",
    }, ...__VLS_functionalComponentArgsRest(__VLS_942));
    var __VLS_940;
    const __VLS_945 = {}.ElFormItem;
    /** @type {[typeof __VLS_components.ElFormItem, typeof __VLS_components.elFormItem, typeof __VLS_components.ElFormItem, typeof __VLS_components.elFormItem, ]} */ ;
    // @ts-ignore
    const __VLS_946 = __VLS_asFunctionalComponent(__VLS_945, new __VLS_945({
        label: "工艺路线",
    }));
    const __VLS_947 = __VLS_946({
        label: "工艺路线",
    }, ...__VLS_functionalComponentArgsRest(__VLS_946));
    __VLS_948.slots.default;
    const __VLS_949 = {}.ElInput;
    /** @type {[typeof __VLS_components.ElInput, typeof __VLS_components.elInput, ]} */ ;
    // @ts-ignore
    const __VLS_950 = __VLS_asFunctionalComponent(__VLS_949, new __VLS_949({
        modelValue: (__VLS_ctx.taskForm.process_route),
    }));
    const __VLS_951 = __VLS_950({
        modelValue: (__VLS_ctx.taskForm.process_route),
    }, ...__VLS_functionalComponentArgsRest(__VLS_950));
    var __VLS_948;
    const __VLS_953 = {}.ElAlert;
    /** @type {[typeof __VLS_components.ElAlert, typeof __VLS_components.elAlert, ]} */ ;
    // @ts-ignore
    const __VLS_954 = __VLS_asFunctionalComponent(__VLS_953, new __VLS_953({
        title: "首次执行会先读取页面真实选择状态；无法精确匹配时任务会停止。",
        type: "info",
        closable: (false),
    }));
    const __VLS_955 = __VLS_954({
        title: "首次执行会先读取页面真实选择状态；无法精确匹配时任务会停止。",
        type: "info",
        closable: (false),
    }, ...__VLS_functionalComponentArgsRest(__VLS_954));
    var __VLS_904;
    {
        const { footer: __VLS_thisSlot } = __VLS_900.slots;
        const __VLS_957 = {}.ElButton;
        /** @type {[typeof __VLS_components.ElButton, typeof __VLS_components.elButton, typeof __VLS_components.ElButton, typeof __VLS_components.elButton, ]} */ ;
        // @ts-ignore
        const __VLS_958 = __VLS_asFunctionalComponent(__VLS_957, new __VLS_957({
            ...{ 'onClick': {} },
        }));
        const __VLS_959 = __VLS_958({
            ...{ 'onClick': {} },
        }, ...__VLS_functionalComponentArgsRest(__VLS_958));
        let __VLS_961;
        let __VLS_962;
        let __VLS_963;
        const __VLS_964 = {
            onClick: (...[$event]) => {
                if (!!(!__VLS_ctx.authenticated))
                    return;
                __VLS_ctx.taskDialog = false;
            }
        };
        __VLS_960.slots.default;
        var __VLS_960;
        const __VLS_965 = {}.ElButton;
        /** @type {[typeof __VLS_components.ElButton, typeof __VLS_components.elButton, typeof __VLS_components.ElButton, typeof __VLS_components.elButton, ]} */ ;
        // @ts-ignore
        const __VLS_966 = __VLS_asFunctionalComponent(__VLS_965, new __VLS_965({
            ...{ 'onClick': {} },
            type: "primary",
        }));
        const __VLS_967 = __VLS_966({
            ...{ 'onClick': {} },
            type: "primary",
        }, ...__VLS_functionalComponentArgsRest(__VLS_966));
        let __VLS_969;
        let __VLS_970;
        let __VLS_971;
        const __VLS_972 = {
            onClick: (__VLS_ctx.createTask)
        };
        __VLS_968.slots.default;
        var __VLS_968;
    }
    var __VLS_900;
    const __VLS_973 = {}.ElDrawer;
    /** @type {[typeof __VLS_components.ElDrawer, typeof __VLS_components.elDrawer, typeof __VLS_components.ElDrawer, typeof __VLS_components.elDrawer, ]} */ ;
    // @ts-ignore
    const __VLS_974 = __VLS_asFunctionalComponent(__VLS_973, new __VLS_973({
        modelValue: (__VLS_ctx.failureDetail),
        title: "失败诊断详情",
        size: "520px",
    }));
    const __VLS_975 = __VLS_974({
        modelValue: (__VLS_ctx.failureDetail),
        title: "失败诊断详情",
        size: "520px",
    }, ...__VLS_functionalComponentArgsRest(__VLS_974));
    __VLS_976.slots.default;
    if (__VLS_ctx.failureDetail) {
        const __VLS_977 = {}.ElDescriptions;
        /** @type {[typeof __VLS_components.ElDescriptions, typeof __VLS_components.elDescriptions, typeof __VLS_components.ElDescriptions, typeof __VLS_components.elDescriptions, ]} */ ;
        // @ts-ignore
        const __VLS_978 = __VLS_asFunctionalComponent(__VLS_977, new __VLS_977({
            column: (1),
            border: true,
        }));
        const __VLS_979 = __VLS_978({
            column: (1),
            border: true,
        }, ...__VLS_functionalComponentArgsRest(__VLS_978));
        __VLS_980.slots.default;
        const __VLS_981 = {}.ElDescriptionsItem;
        /** @type {[typeof __VLS_components.ElDescriptionsItem, typeof __VLS_components.elDescriptionsItem, typeof __VLS_components.ElDescriptionsItem, typeof __VLS_components.elDescriptionsItem, ]} */ ;
        // @ts-ignore
        const __VLS_982 = __VLS_asFunctionalComponent(__VLS_981, new __VLS_981({
            label: "项目",
        }));
        const __VLS_983 = __VLS_982({
            label: "项目",
        }, ...__VLS_functionalComponentArgsRest(__VLS_982));
        __VLS_984.slots.default;
        (__VLS_ctx.failureDetail.project_name);
        var __VLS_984;
        const __VLS_985 = {}.ElDescriptionsItem;
        /** @type {[typeof __VLS_components.ElDescriptionsItem, typeof __VLS_components.elDescriptionsItem, typeof __VLS_components.ElDescriptionsItem, typeof __VLS_components.elDescriptionsItem, ]} */ ;
        // @ts-ignore
        const __VLS_986 = __VLS_asFunctionalComponent(__VLS_985, new __VLS_985({
            label: "错误类型",
        }));
        const __VLS_987 = __VLS_986({
            label: "错误类型",
        }, ...__VLS_functionalComponentArgsRest(__VLS_986));
        __VLS_988.slots.default;
        (__VLS_ctx.failureDetail.error_code);
        var __VLS_988;
        const __VLS_989 = {}.ElDescriptionsItem;
        /** @type {[typeof __VLS_components.ElDescriptionsItem, typeof __VLS_components.elDescriptionsItem, typeof __VLS_components.ElDescriptionsItem, typeof __VLS_components.elDescriptionsItem, ]} */ ;
        // @ts-ignore
        const __VLS_990 = __VLS_asFunctionalComponent(__VLS_989, new __VLS_989({
            label: "失败步骤",
        }));
        const __VLS_991 = __VLS_990({
            label: "失败步骤",
        }, ...__VLS_functionalComponentArgsRest(__VLS_990));
        __VLS_992.slots.default;
        (__VLS_ctx.failureDetail.stage);
        var __VLS_992;
        const __VLS_993 = {}.ElDescriptionsItem;
        /** @type {[typeof __VLS_components.ElDescriptionsItem, typeof __VLS_components.elDescriptionsItem, typeof __VLS_components.ElDescriptionsItem, typeof __VLS_components.elDescriptionsItem, ]} */ ;
        // @ts-ignore
        const __VLS_994 = __VLS_asFunctionalComponent(__VLS_993, new __VLS_993({
            label: "错误原因",
        }));
        const __VLS_995 = __VLS_994({
            label: "错误原因",
        }, ...__VLS_functionalComponentArgsRest(__VLS_994));
        __VLS_996.slots.default;
        (__VLS_ctx.failureDetail.error_message);
        var __VLS_996;
        const __VLS_997 = {}.ElDescriptionsItem;
        /** @type {[typeof __VLS_components.ElDescriptionsItem, typeof __VLS_components.elDescriptionsItem, typeof __VLS_components.ElDescriptionsItem, typeof __VLS_components.elDescriptionsItem, ]} */ ;
        // @ts-ignore
        const __VLS_998 = __VLS_asFunctionalComponent(__VLS_997, new __VLS_997({
            label: "失败时间",
        }));
        const __VLS_999 = __VLS_998({
            label: "失败时间",
        }, ...__VLS_functionalComponentArgsRest(__VLS_998));
        __VLS_1000.slots.default;
        (__VLS_ctx.failureDetail.created_at);
        var __VLS_1000;
        var __VLS_980;
        __VLS_asFunctionalElement(__VLS_intrinsicElements.div, __VLS_intrinsicElements.div)({
            ...{ class: "drawer-actions" },
        });
        if (__VLS_ctx.failureDetail.screenshot_path) {
            const __VLS_1001 = {}.ElButton;
            /** @type {[typeof __VLS_components.ElButton, typeof __VLS_components.elButton, typeof __VLS_components.ElButton, typeof __VLS_components.elButton, ]} */ ;
            // @ts-ignore
            const __VLS_1002 = __VLS_asFunctionalComponent(__VLS_1001, new __VLS_1001({
                ...{ 'onClick': {} },
            }));
            const __VLS_1003 = __VLS_1002({
                ...{ 'onClick': {} },
            }, ...__VLS_functionalComponentArgsRest(__VLS_1002));
            let __VLS_1005;
            let __VLS_1006;
            let __VLS_1007;
            const __VLS_1008 = {
                onClick: (...[$event]) => {
                    if (!!(!__VLS_ctx.authenticated))
                        return;
                    if (!(__VLS_ctx.failureDetail))
                        return;
                    if (!(__VLS_ctx.failureDetail.screenshot_path))
                        return;
                    __VLS_ctx.openEvidence(__VLS_ctx.failureDetail.screenshot_path);
                }
            };
            __VLS_1004.slots.default;
            var __VLS_1004;
        }
        if (__VLS_ctx.failureDetail.snapshot_path) {
            const __VLS_1009 = {}.ElButton;
            /** @type {[typeof __VLS_components.ElButton, typeof __VLS_components.elButton, typeof __VLS_components.ElButton, typeof __VLS_components.elButton, ]} */ ;
            // @ts-ignore
            const __VLS_1010 = __VLS_asFunctionalComponent(__VLS_1009, new __VLS_1009({
                ...{ 'onClick': {} },
            }));
            const __VLS_1011 = __VLS_1010({
                ...{ 'onClick': {} },
            }, ...__VLS_functionalComponentArgsRest(__VLS_1010));
            let __VLS_1013;
            let __VLS_1014;
            let __VLS_1015;
            const __VLS_1016 = {
                onClick: (...[$event]) => {
                    if (!!(!__VLS_ctx.authenticated))
                        return;
                    if (!(__VLS_ctx.failureDetail))
                        return;
                    if (!(__VLS_ctx.failureDetail.snapshot_path))
                        return;
                    __VLS_ctx.openEvidence(__VLS_ctx.failureDetail.snapshot_path);
                }
            };
            __VLS_1012.slots.default;
            var __VLS_1012;
        }
        const __VLS_1017 = {}.ElButton;
        /** @type {[typeof __VLS_components.ElButton, typeof __VLS_components.elButton, typeof __VLS_components.ElButton, typeof __VLS_components.elButton, ]} */ ;
        // @ts-ignore
        const __VLS_1018 = __VLS_asFunctionalComponent(__VLS_1017, new __VLS_1017({
            ...{ 'onClick': {} },
            type: "primary",
        }));
        const __VLS_1019 = __VLS_1018({
            ...{ 'onClick': {} },
            type: "primary",
        }, ...__VLS_functionalComponentArgsRest(__VLS_1018));
        let __VLS_1021;
        let __VLS_1022;
        let __VLS_1023;
        const __VLS_1024 = {
            onClick: (...[$event]) => {
                if (!!(!__VLS_ctx.authenticated))
                    return;
                if (!(__VLS_ctx.failureDetail))
                    return;
                __VLS_ctx.retryOne(__VLS_ctx.failureDetail);
            }
        };
        __VLS_1020.slots.default;
        var __VLS_1020;
    }
    var __VLS_976;
    var __VLS_39;
}
/** @type {__VLS_StyleScopedClasses['login-shell']} */ ;
/** @type {__VLS_StyleScopedClasses['login-art']} */ ;
/** @type {__VLS_StyleScopedClasses['brand-mark']} */ ;
/** @type {__VLS_StyleScopedClasses['login-feature']} */ ;
/** @type {__VLS_StyleScopedClasses['login-card']} */ ;
/** @type {__VLS_StyleScopedClasses['muted']} */ ;
/** @type {__VLS_StyleScopedClasses['full']} */ ;
/** @type {__VLS_StyleScopedClasses['app-shell']} */ ;
/** @type {__VLS_StyleScopedClasses['sidebar']} */ ;
/** @type {__VLS_StyleScopedClasses['logo']} */ ;
/** @type {__VLS_StyleScopedClasses['brand-mark']} */ ;
/** @type {__VLS_StyleScopedClasses['small']} */ ;
/** @type {__VLS_StyleScopedClasses['nav']} */ ;
/** @type {__VLS_StyleScopedClasses['sidebar-footer']} */ ;
/** @type {__VLS_StyleScopedClasses['topbar']} */ ;
/** @type {__VLS_StyleScopedClasses['muted']} */ ;
/** @type {__VLS_StyleScopedClasses['top-actions']} */ ;
/** @type {__VLS_StyleScopedClasses['content']} */ ;
/** @type {__VLS_StyleScopedClasses['dashboard-section']} */ ;
/** @type {__VLS_StyleScopedClasses['stats-grid']} */ ;
/** @type {__VLS_StyleScopedClasses['stat-label']} */ ;
/** @type {__VLS_StyleScopedClasses['stat-value']} */ ;
/** @type {__VLS_StyleScopedClasses['stat-foot']} */ ;
/** @type {__VLS_StyleScopedClasses['stat-label']} */ ;
/** @type {__VLS_StyleScopedClasses['stat-value']} */ ;
/** @type {__VLS_StyleScopedClasses['success']} */ ;
/** @type {__VLS_StyleScopedClasses['stat-foot']} */ ;
/** @type {__VLS_StyleScopedClasses['stat-label']} */ ;
/** @type {__VLS_StyleScopedClasses['stat-value']} */ ;
/** @type {__VLS_StyleScopedClasses['primary']} */ ;
/** @type {__VLS_StyleScopedClasses['stat-foot']} */ ;
/** @type {__VLS_StyleScopedClasses['stat-label']} */ ;
/** @type {__VLS_StyleScopedClasses['stat-value']} */ ;
/** @type {__VLS_StyleScopedClasses['danger']} */ ;
/** @type {__VLS_StyleScopedClasses['stat-foot']} */ ;
/** @type {__VLS_StyleScopedClasses['dashboard-section']} */ ;
/** @type {__VLS_StyleScopedClasses['run-card']} */ ;
/** @type {__VLS_StyleScopedClasses['card-head']} */ ;
/** @type {__VLS_StyleScopedClasses['action-row']} */ ;
/** @type {__VLS_StyleScopedClasses['debug-section']} */ ;
/** @type {__VLS_StyleScopedClasses['run-card']} */ ;
/** @type {__VLS_StyleScopedClasses['calibration-card']} */ ;
/** @type {__VLS_StyleScopedClasses['card-head']} */ ;
/** @type {__VLS_StyleScopedClasses['calibration-workbench']} */ ;
/** @type {__VLS_StyleScopedClasses['calibration-flow']} */ ;
/** @type {__VLS_StyleScopedClasses['flow-head']} */ ;
/** @type {__VLS_StyleScopedClasses['muted']} */ ;
/** @type {__VLS_StyleScopedClasses['flow-presets']} */ ;
/** @type {__VLS_StyleScopedClasses['batch-panel']} */ ;
/** @type {__VLS_StyleScopedClasses['batch-summary']} */ ;
/** @type {__VLS_StyleScopedClasses['batch-message']} */ ;
/** @type {__VLS_StyleScopedClasses['batch-actions']} */ ;
/** @type {__VLS_StyleScopedClasses['flow-list']} */ ;
/** @type {__VLS_StyleScopedClasses['flow-node']} */ ;
/** @type {__VLS_StyleScopedClasses['active']} */ ;
/** @type {__VLS_StyleScopedClasses['processing']} */ ;
/** @type {__VLS_StyleScopedClasses['danger']} */ ;
/** @type {__VLS_StyleScopedClasses['flow-check']} */ ;
/** @type {__VLS_StyleScopedClasses['flow-index']} */ ;
/** @type {__VLS_StyleScopedClasses['flow-content']} */ ;
/** @type {__VLS_StyleScopedClasses['flow-title']} */ ;
/** @type {__VLS_StyleScopedClasses['flow-summary']} */ ;
/** @type {__VLS_StyleScopedClasses['flow-tags']} */ ;
/** @type {__VLS_StyleScopedClasses['calibration-detail']} */ ;
/** @type {__VLS_StyleScopedClasses['detail-hero']} */ ;
/** @type {__VLS_StyleScopedClasses['detail-kicker']} */ ;
/** @type {__VLS_StyleScopedClasses['detail-status']} */ ;
/** @type {__VLS_StyleScopedClasses['detail-card']} */ ;
/** @type {__VLS_StyleScopedClasses['action-panel']} */ ;
/** @type {__VLS_StyleScopedClasses['section-title']} */ ;
/** @type {__VLS_StyleScopedClasses['action-row']} */ ;
/** @type {__VLS_StyleScopedClasses['detail-grid']} */ ;
/** @type {__VLS_StyleScopedClasses['detail-card']} */ ;
/** @type {__VLS_StyleScopedClasses['section-title']} */ ;
/** @type {__VLS_StyleScopedClasses['kv']} */ ;
/** @type {__VLS_StyleScopedClasses['kv']} */ ;
/** @type {__VLS_StyleScopedClasses['kv']} */ ;
/** @type {__VLS_StyleScopedClasses['error']} */ ;
/** @type {__VLS_StyleScopedClasses['business-summary']} */ ;
/** @type {__VLS_StyleScopedClasses['contact-groups']} */ ;
/** @type {__VLS_StyleScopedClasses['contact-group-card']} */ ;
/** @type {__VLS_StyleScopedClasses['contact-group-head']} */ ;
/** @type {__VLS_StyleScopedClasses['contact-result-table']} */ ;
/** @type {__VLS_StyleScopedClasses['raw-result']} */ ;
/** @type {__VLS_StyleScopedClasses['code-box']} */ ;
/** @type {__VLS_StyleScopedClasses['detail-card']} */ ;
/** @type {__VLS_StyleScopedClasses['section-title']} */ ;
/** @type {__VLS_StyleScopedClasses['kv']} */ ;
/** @type {__VLS_StyleScopedClasses['kv']} */ ;
/** @type {__VLS_StyleScopedClasses['evidence-actions']} */ ;
/** @type {__VLS_StyleScopedClasses['path-line']} */ ;
/** @type {__VLS_StyleScopedClasses['path-line']} */ ;
/** @type {__VLS_StyleScopedClasses['detail-card']} */ ;
/** @type {__VLS_StyleScopedClasses['section-title']} */ ;
/** @type {__VLS_StyleScopedClasses['node-timeline-scroll']} */ ;
/** @type {__VLS_StyleScopedClasses['event-fields']} */ ;
/** @type {__VLS_StyleScopedClasses['calibration-detail']} */ ;
/** @type {__VLS_StyleScopedClasses['dashboard-section']} */ ;
/** @type {__VLS_StyleScopedClasses['run-card']} */ ;
/** @type {__VLS_StyleScopedClasses['card-head']} */ ;
/** @type {__VLS_StyleScopedClasses['muted']} */ ;
/** @type {__VLS_StyleScopedClasses['dashboard-section']} */ ;
/** @type {__VLS_StyleScopedClasses['run-card']} */ ;
/** @type {__VLS_StyleScopedClasses['card-head']} */ ;
/** @type {__VLS_StyleScopedClasses['runtime-timeline-scroll']} */ ;
/** @type {__VLS_StyleScopedClasses['muted']} */ ;
/** @type {__VLS_StyleScopedClasses['timeline-fields']} */ ;
/** @type {__VLS_StyleScopedClasses['page-actions']} */ ;
/** @type {__VLS_StyleScopedClasses['dashboard-section']} */ ;
/** @type {__VLS_StyleScopedClasses['task-card']} */ ;
/** @type {__VLS_StyleScopedClasses['card-head']} */ ;
/** @type {__VLS_StyleScopedClasses['muted']} */ ;
/** @type {__VLS_StyleScopedClasses['dashboard-section']} */ ;
/** @type {__VLS_StyleScopedClasses['dashboard-section']} */ ;
/** @type {__VLS_StyleScopedClasses['toolbar']} */ ;
/** @type {__VLS_StyleScopedClasses['contact-record']} */ ;
/** @type {__VLS_StyleScopedClasses['contact-company']} */ ;
/** @type {__VLS_StyleScopedClasses['batch-cell']} */ ;
/** @type {__VLS_StyleScopedClasses['dashboard-section']} */ ;
/** @type {__VLS_StyleScopedClasses['toolbar']} */ ;
/** @type {__VLS_StyleScopedClasses['muted']} */ ;
/** @type {__VLS_StyleScopedClasses['dashboard-section']} */ ;
/** @type {__VLS_StyleScopedClasses['card-head']} */ ;
/** @type {__VLS_StyleScopedClasses['muted']} */ ;
/** @type {__VLS_StyleScopedClasses['dashboard-section']} */ ;
/** @type {__VLS_StyleScopedClasses['log-card']} */ ;
/** @type {__VLS_StyleScopedClasses['card-head']} */ ;
/** @type {__VLS_StyleScopedClasses['form-grid']} */ ;
/** @type {__VLS_StyleScopedClasses['drawer-actions']} */ ;
var __VLS_dollars;
const __VLS_self = (await import('vue')).defineComponent({
    setup() {
        return {
            DataAnalysis: DataAnalysis,
            Document: Document,
            Download: Download,
            List: List,
            Lock: Lock,
            Monitor: Monitor,
            Refresh: Refresh,
            Search: Search,
            Setting: Setting,
            Tickets: Tickets,
            User: User,
            VideoPause: VideoPause,
            VideoPlay: VideoPlay,
            Warning: Warning,
            authenticated: authenticated,
            loginForm: loginForm,
            loginLoading: loginLoading,
            active: active,
            loading: loading,
            dashboard: dashboard,
            tasks: tasks,
            runs: runs,
            projects: projects,
            projectQuery: projectQuery,
            failures: failures,
            selectedFailures: selectedFailures,
            nodes: nodes,
            logLines: logLines,
            timeline: timeline,
            calibration: calibration,
            selectedCalibrationKeys: selectedCalibrationKeys,
            showPhones: showPhones,
            taskDialog: taskDialog,
            taskForm: taskForm,
            failureDetail: failureDetail,
            latestRun: latestRun,
            runtime: runtime,
            canControl: canControl,
            calibrationSteps: calibrationSteps,
            calibrationBatchRunning: calibrationBatchRunning,
            calibrationStep: calibrationStep,
            calibrationContactGroups: calibrationContactGroups,
            calibrationContactResults: calibrationContactResults,
            calibrationProjectSummary: calibrationProjectSummary,
            login: login,
            logout: logout,
            refreshAll: refreshAll,
            changeView: changeView,
            loadProjects: loadProjects,
            startRun: startRun,
            runAction: runAction,
            calibrationAction: calibrationAction,
            selectCalibrationPreset: selectCalibrationPreset,
            runSelectedCalibration: runSelectedCalibration,
            syncCalibrationState: syncCalibrationState,
            setCalibrationStep: setCalibrationStep,
            markCalibrationOk: markCalibrationOk,
            markCalibrationNeedsFix: markCalibrationNeedsFix,
            noteCalibrationStep: noteCalibrationStep,
            briefText: briefText,
            formatJson: formatJson,
            formatDateTime: formatDateTime,
            retrySelected: retrySelected,
            retryOne: retryOne,
            createTask: createTask,
            openEvidence: openEvidence,
            maskPhone: maskPhone,
            exportExcel: exportExcel,
            statusType: statusType,
            stageStatus: stageStatus,
            timelineType: timelineType,
            openRuntimeUrl: openRuntimeUrl,
        };
    },
});
export default (await import('vue')).defineComponent({
    setup() {
        return {};
    },
});
; /* PartiallyEnd: #4569/main.vue */
