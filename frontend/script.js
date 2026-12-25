const API_BASE = '/api';
const POLL_DELAY_MS = 2000;
const POLL_TIMEOUT_MS = 12000;
const MAX_POLL_ERRORS = 5;
const CUSTOM_MODEL_ID = '__custom__';
// 档案下拉里自定义档案的取值前缀（内置 Provider 直接用 provider 名）。
const CUSTOM_PROFILE_PREFIX = 'custom:';
// 所有偏好集中在一个命名空间对象里写入，"浏览器存储中没有任何密钥"因此是
// 单个函数（persistPrefs）的性质，而不是 13 个散装键的逐处审查结果。
const PREFS_KEY = 'vtn_prefs';
const PREFS_SCHEMA = 2;
const PREFS_DEBOUNCE_MS = 250;
// 旧版本每个设置一个散装键，仅用于一次性迁移，读取后立即删除。
const LEGACY_PREFERENCE_KEYS = [
    'llm_provider',
    'llm_model_id',
    'llm_model',
    'custom_base_url',
    'custom_model_name',
    'whisper_model',
    'screenshot_interval',
    'include_screenshots',
    'use_gpu',
    'summary_style',
    'processing_mode',
    'reasoning_effort',
    'theme'
];
const LEGACY_WHISPER_CONFIRM_PREFIX = 'whisper_confirm_';
// 字段名命中即拒绝写入浏览器存储（API Key 只允许待在当前页面内存中）。
const SECRET_FIELD_PATTERN = /key|token|secret|sessdata|jct|buvid|authorization|cookie/i;
const LEGACY_SENSITIVE_KEYS = [
    'custom_api_key',
    'bili_sessdata',
    'bili_jct',
    'bili_buvid3',
    'deepseek_api_key',
    'openai_api_key',
    'qwen_api_key',
    'zhipu_api_key',
    'moonshot_api_key',
    'save_api_key',
    'llm_api_key'
];

const PROVIDER_CONFIG = {
    deepseek: {
        name: 'DeepSeek',
        baseUrl: 'https://api.deepseek.com',
        defaultModel: 'deepseek-flash',
        models: [
            ['deepseek-flash', 'DeepSeek V4.1 Flash'],
            ['deepseek-v4-pro', 'DeepSeek V4 Pro'],
            // 旧名仍可调用（官方已把它并到 V4.1-Flash 并按 Flash 计价），留着是为了
            // 不砸掉已存过这个 ID 的档案：下拉里找不到值会跳去「手动输入」并清空输入框
            ['deepseek-v4-flash', 'DeepSeek V4 Flash（旧名 · 已并入 V4.1）']
        ]
    },
    openai: {
        name: 'OpenAI',
        baseUrl: 'https://api.openai.com/v1',
        defaultModel: 'gpt-5.6-terra',
        models: [
            ['gpt-5.6-sol', 'GPT-5.6 Sol'],
            ['gpt-5.6-terra', 'GPT-5.6 Terra'],
            ['gpt-5.6-luna', 'GPT-5.6 Luna']
        ]
    },
    glm: {
        name: '智谱 GLM',
        baseUrl: 'https://open.bigmodel.cn/api/paas/v4',
        defaultModel: 'glm-4.7-flash',
        models: [
            ['glm-5.3', 'GLM-5.3'],
            ['glm-5.2', 'GLM-5.2'],
            ['glm-4.7-flash', 'GLM-4.7-Flash（免费）'],
            ['glm-4.5-flash', 'GLM-4.5-Flash（已下线 · 自动转 4.7）']
        ]
    },
    qwen: {
        name: '通义千问',
        baseUrl: 'https://dashscope.aliyuncs.com/compatible-mode/v1',
        defaultModel: 'qwen3.7-plus',
        models: [
            ['qwen3.8-max', 'Qwen3.8 Max'],
            ['qwen3.7-plus', 'Qwen3.7 Plus'],
            ['qwen3.8-flash', 'Qwen3.8 Flash'],
            ['qwen3.7-max', 'Qwen3.7 Max（旧版）'],
            ['qwen3.7-flash', 'Qwen3.7 Flash（旧版）']
        ]
    },
    moonshot: {
        name: '月之暗面 Kimi',
        baseUrl: 'https://api.moonshot.cn/v1',
        defaultModel: 'kimi-k3',
        models: [
            ['kimi-k3', 'Kimi K3'],
            ['kimi-k2.6', 'Kimi K2.6'],
            ['kimi-k2.7-code-highspeed', 'Kimi K2.7 Code Highspeed']
        ]
    },
    custom: {
        name: '自定义接口',
        baseUrl: '',
        defaultModel: CUSTOM_MODEL_ID,
        models: []
    }
};

const LEGACY_PROVIDER_MAP = {
    deepseek: 'deepseek',
    openai: 'openai',
    openai_gpt4: 'openai',
    openai_gpt35: 'openai',
    qwen: 'qwen',
    glm: 'glm',
    moonshot: 'moonshot',
    custom: 'custom'
};

let currentTaskId = null;
// 上传上限以本机后端 /api/health 下发为准；后端未就绪时按这个回退（与后端默认值一致）
const DEFAULT_MAX_UPLOAD_MB = 2048;
const DEFAULT_MAX_SUBTITLE_MB = 20;
let maxUploadBytes = DEFAULT_MAX_UPLOAD_MB * 1024 * 1024;
let maxUploadLabel = `${DEFAULT_MAX_UPLOAD_MB / 1024} GB`;
// 字幕导入的上限同样只由 /api/health 下发（跟媒体上限不是一个数）
let maxSubtitleBytes = DEFAULT_MAX_SUBTITLE_MB * 1024 * 1024;
let maxSubtitleLabel = `${DEFAULT_MAX_SUBTITLE_MB} MB`;
const MEDIA_ACCEPT = 'video/*,audio/*';
const SUBTITLE_ACCEPT = '.srt,.vtt';
const SUBTITLE_NAME_RE = /\.(srt|vtt)$/i;
let currentMarkdown = '';
let currentHtml = '';
// 截图素材源面板状态（P2）；换任务时重置
let shotPanelState = null;
let shotPanelTaskId = '';
let shotPanelPolling = false;
// 后端下发的下载名（含视频标题与 B 站分 P 名），空串时回退成时间戳名
let currentDownloadName = '';
let pollTimer = null;
let pollErrorCount = 0;
let isSubmitting = false;
let isTaskActive = false;
let isDownloading = false;
let isCancelling = false;
// 结果区当前展示的是字幕稿还是笔记：标题、按钮文案与进度步数都跟着它走
let isTranscriptTask = false;
let elapsedTimer = null;
let elapsedBaseSeconds = 0;
let elapsedSyncedAt = 0;
let prefs = defaultPrefs();
let persistTimer = null;
let persistJob = null;
// 在线转写：服务清单来自 /api/asr-providers，前端不自带一份默认值
let asrProviders = [];
let asrKeyMatch = null;
let asrKeyStorage = null;

document.addEventListener('DOMContentLoaded', () => {
    window.__videoToNoReady = false;
    // 每一步单独容错：即使浏览器里残留旧版缓存的 HTML（元素缺失），
    // 也只影响对应功能，不会让整页按钮全部失效。
    safeStep(removeLegacySecrets, '清理旧数据');
    safeStep(initPreferences, '读取偏好设置');
    safeStep(bindEvents, '绑定页面事件');
    safeStep(toggleSourceType, '初始化来源切换');
    safeStep(applyServiceState, '显示本机服务地址');
    safeStep(applyMcpAccess, '初始化 MCP 接入信息');
    loadAsrProviders();
    loadAppVersion();
    refreshBiliSavedState();
    refreshYouTubeSavedState();
    loadRecentTasks(true);
    // 启动自检更新：晚几秒再发，别跟首屏请求抢路；失败静默，托盘里有手动入口
    window.setTimeout(runStartupUpdateCheck, 2500);
    window.__videoToNoReady = true;
});

function safeStep(action, label) {
    try {
        action();
    } catch (error) {
        console.error(`[VideoToNo] ${label} 初始化失败：`, error);
    }
}

function applyServiceState() {
    // 地址由页面自己填：静态 HTML 里写死 localhost:8000 会在第二个实例（8001 起）上说谎，
    // 而 location 在页面加载时就已知，不用等健康检查回来。
    const element = byId('serviceState');
    if (element && window.location.host) {
        element.textContent = `本机服务 · ${window.location.host}`;
    }
}

async function loadAppVersion() {
    try {
        const response = await fetch(`${API_BASE}/health`, { cache: 'no-store' });
        const data = await readResponse(response, '读取版本失败');
        if (data.version) {
            // 端口跟着版本一起露出来：本机同时跑着两个实例、或用户开的是上一个实例
            // 留下的地址时，这是唯一能一眼对上的东西
            const port = window.location.port ? ` · 端口 ${window.location.port}` : '';
            byId('appVersion').textContent = `v${data.version}${port}`;
        }
        applyUploadLimit(data.max_upload_mb, data.max_subtitle_mb);
        applyMcpAccess(data.dependencies?.mcp_sse, data.dependencies?.mcp_streamable);
    } catch {
        // 保留 HTML 中的构建版本，服务短暂未就绪不影响页面使用。
        applyUploadLimit(null, null);
    }
}

function mcpStreamableUrl() {
    return `${location.origin}/mcp`;
}

function mcpSseUrl() {
    return `${location.origin}/mcp/sse`;
}

// 默认给 Streamable HTTP：新客户端（DSH / 新版 Codex / Claude Code）只认它。
// type 字段没有统一叫法，http 与 streamableHttp 都见过，卡片里也提示了这一点。
function mcpJsonConfig() {
    return JSON.stringify(
        { mcpServers: { "video-to-note": { type: "http", url: mcpStreamableUrl() } } },
        null,
        2
    );
}

function mcpSseJsonConfig() {
    return JSON.stringify(
        { mcpServers: { "video-to-note": { type: "sse", url: mcpSseUrl() } } },
        null,
        2
    );
}

// 只有后端明确说两套传输都没挂上才提示"连不通"；老后端没有这两个字段时按可用显示。
function applyMcpAccess(mcpSse, mcpStreamable) {
    const streamable = byId('mcpStreamableUrl');
    if (streamable) streamable.textContent = mcpStreamableUrl();
    const sse = byId('mcpSseUrl');
    if (sse) sse.textContent = mcpSseUrl();
    const known = mcpSse !== undefined || mcpStreamable !== undefined;
    const available = mcpStreamable === true || mcpSse === true || !known;
    const unavailable = byId('mcpUnavailable');
    if (unavailable) unavailable.hidden = available;
    // 芯片和提示条都要等后端确认 MCP 真挂上了才出现，否则等于承诺一个连不通的地址
    const chip = byId('mcpStatusChip');
    if (chip) chip.hidden = !available;
    const hint = byId('mcpHint');
    if (hint) hint.hidden = !(available && !prefs.ui.mcp_hint_seen);
}

function revealMcpAccess() {
    const card = byId('mcpSection');
    if (!card) return;
    card.open = true;
    card.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    const copyButton = byId('copyMcpUrlBtn');
    if (copyButton) copyButton.focus();
    dismissMcpHint();
}

function dismissMcpHint() {
    prefs.ui.mcp_hint_seen = true;
    persistPrefs();
    const hint = byId('mcpHint');
    if (hint) hint.hidden = true;
}

async function copyTextToClipboard(text, successLabel) {
    try {
        if (navigator.clipboard?.writeText) {
            await navigator.clipboard.writeText(text);
        } else {
            copyTextFallback(text);
        }
        showToast(successLabel, 'success');
    } catch {
        try {
            copyTextFallback(text);
            showToast(successLabel, 'success');
        } catch (error) {
            showToast(`复制失败：${error.message}`, 'error');
        }
    }
}

function applyUploadLimit(maxUploadMb, maxSubtitleMb) {
    const mb = Number(maxUploadMb) > 0 ? Math.floor(Number(maxUploadMb)) : DEFAULT_MAX_UPLOAD_MB;
    maxUploadBytes = mb * 1024 * 1024;
    maxUploadLabel = mb >= 1024 && mb % 1024 === 0 ? `${mb / 1024} GB` : `${mb} MB`;
    const subtitleMb = Number(maxSubtitleMb) > 0
        ? Math.floor(Number(maxSubtitleMb))
        : DEFAULT_MAX_SUBTITLE_MB;
    maxSubtitleBytes = subtitleMb * 1024 * 1024;
    maxSubtitleLabel = `${subtitleMb} MB`;
    // 提示语统一由 updateFileInfo 出：上限数字以前在两个函数里各写一份，
    // 后端放到 2GB 时前端那份还留在 500MB
    updateFileInfo();
}

function bindEvents() {
    bindListener('resetConfigBtn', 'click', resetPreferences);
    bindListener('submitBtn', 'click', () => startSummary());
    bindListener('retryBtn', 'click', () => startSummary({ resumeCurrent: true }));
    bindListener('restartBtn', 'click', () => startSummary({ forceRestart: true }));
    // 字幕稿跑完后这个按钮的含义是"改用大模型出笔记"：先把输出类型切回笔记再提交
    bindListener('regenerateBtn', 'click', () => startSummary({
        resumeCurrent: true, outputMode: 'note'
    }));
    document.querySelectorAll('input[name="outputMode"]').forEach((input) => {
        input.addEventListener('change', handleOutputModeChange);
    });
    bindListener('cancelTaskBtn', 'click', cancelCurrentTask);
    bindListener('downloadMdBtn', 'click', downloadSummary);
    bindListener('copyNoteBtn', 'click', copyFullNote);
    bindListener('formatSelect', 'change', toggleImageLayout);
    bindListener('shotQualitySelect', 'change', changeShotQuality);
    bindListener('shotDownloadBtn', 'click', downloadShotSource);
    bindListener('shotPauseBtn', 'click', pauseShotDownload);
    bindListener('shotRevealBtn', 'click', revealShotFolder);
    bindListener('shotCleanupBtn', 'click', cleanupShotPreviews);
    bindListener('shotUploadBtn', 'click', () => {
        const input = byId('blockImageInput');
        if (input) input.click();
    });
    const shotUploadInput = byId('shotUploadInput');
    if (shotUploadInput) {
        shotUploadInput.addEventListener('change', () => {
            const file = shotUploadInput.files && shotUploadInput.files[0];
            shotUploadInput.value = '';
            if (file) uploadShotSource(file);
        });
    }
    bindListener('refreshRecentTasksBtn', 'click', () => loadRecentTasks(false, true));
bindListener('cleanupRecentTasksBtn', 'click', toggleRecentCleanup);
bindListener('recentCleanupExit', 'click', toggleRecentCleanup);
bindListener('recentCleanupDelete', 'click', deleteSelectedRecentTasks);
bindListener('recentSelectAll', 'change', (event) => {
    selectAllRecentTasks(Boolean(event.target && event.target.checked));
});
    const recentTaskList = byId('recentTaskList');
    if (recentTaskList) {
        recentTaskList.addEventListener('click', (event) => {
            const deleteButton = event.target.closest('[data-delete-task-id]');
            if (deleteButton) {
                deleteStoppedTask(deleteButton.dataset.deleteTaskId);
                return;
            }
            const button = event.target.closest('[data-task-id]');
            if (button) openRecentTask(button.dataset.taskId);
        });
    }
    bindListener('llmProfile', 'change', handleProfileChange);
    bindListener('llmProfile', 'change', updateRenameVisibility);
    bindListener('renameProfileBtn', 'click', handleProfileRenameClick);
    bindListener('llmModel', 'change', handleModelChange);
    bindListener('llmTestBtn', 'click', testLlmConnection);
    bindListener('diagBtn', 'click', runDiagnostics);
    bindListener('appVersion', 'click', () => runUpdateCheck({ force: true, manual: true }));
    bindListener('updateAcceptBtn', 'click', acceptUpdateOffer);
    bindListener('updateOpenReleaseBtn', 'click', openUpdateReleasePage);
    bindListener('updateIgnoreBtn', 'click', ignoreUpdateOffer);
    bindListener('updateCancelBtn', 'click', dismissUpdateOffer);
    bindListener('asrAdviceParaformerBtn', 'click', () => chooseAsrAdviceModel('paraformer-zh'));
    bindListener('asrAdviceBelleBtn', 'click', () => chooseAsrAdviceModel('belle-turbo-zh'));
    bindListener('asrAdviceContinueBtn', 'click', dismissAsrModelAdvice);
    bindListener('asrAdviceCloseBtn', 'click', closeAsrAdviceAndCancel);
    bindListener('saveKeyBtn', 'click', saveApiKey);
    bindListener('clearKeyBtn', 'click', clearSavedKey);
    bindListener('customProfileAddBtn', 'click', addCustomProfile);
    bindListener('customProfileDeleteBtn', 'click', deleteCustomProfile);
    bindListener('manualModelBtn', 'click', manualImportWhisperModel);
    bindListener('modelManualBtn', 'click', openModelImportFromDialog);
    bindListener('modelManualResumeBtn', 'click', resumeAfterManualImport);
    bindListener('modelAutoBtn', 'click', startAutoModelDownload);
    bindListener('modelCancelBtn', 'click', cancelModelDownloadDialog);
    bindListener('whisperModel', 'change', showUncachedModelHint);
    bindListener('copyMcpUrlBtn', 'click', () =>
        copyTextToClipboard(mcpStreamableUrl(), 'MCP 地址已复制（Streamable HTTP）'));
    bindListener('copyMcpConfigBtn', 'click', () =>
        copyTextToClipboard(mcpJsonConfig(), 'MCP 配置已复制，到客户端粘贴导入即可'));
    bindListener('copyMcpSseUrlBtn', 'click', () =>
        copyTextToClipboard(mcpSseUrl(), '旧版 SSE 地址已复制'));
    bindListener('copyMcpSseConfigBtn', 'click', () =>
        copyTextToClipboard(mcpSseJsonConfig(), 'SSE 配置已复制（给旧客户端用）'));
    bindListener('mcpStatusChip', 'click', revealMcpAccess);
    bindListener('mcpHintGoBtn', 'click', revealMcpAccess);
    bindListener('mcpHintDismissBtn', 'click', dismissMcpHint);
    bindListener('sourceType', 'change', () => {
        toggleSourceType();
        resetSubmitLabel();
    });
    bindPreferenceAutoSave();
    const videoUrl = byId('videoUrl');
    if (videoUrl) {
        videoUrl.addEventListener('input', () => {
            resetSubmitLabel();
            window.clearTimeout(biliHintDebounce);
            biliHintDebounce = window.setTimeout(() => updateBiliHint(), 300);
            scheduleBiliPagesPreview();
        });
        videoUrl.addEventListener('keydown', (event) => {
            if (event.key === 'Enter' && !event.isComposing) startSummary();
        });
    }
    bindListener('biliHintScanBtn', 'click', startBiliLogin);
    bindListener('biliHintManualBtn', 'click', revealBiliCredentials);
    bindListener('douyinLoginBtn', 'click', startDouyinLogin);
    bindListener('youtubeHintLoginBtn', 'click', startYouTubeLogin);
    bindListener('youtubeHintImportBtn', 'click', revealYouTubeCredentials);
    bindListener('biliHintDismissBtn', 'click', dismissBiliHint);
    bindListener('biliPagesAllBtn', 'click', () => setBiliPagesSelection('all'));
    bindListener('biliPagesNoneBtn', 'click', () => setBiliPagesSelection('none'));
    bindListener('biliPagesInvertBtn', 'click', () => setBiliPagesSelection('invert'));
    initBiliLogin();
    initYouTubeLogin();
    bindListener('screenshotMode', 'change', toggleScreenshotSettings);
    bindListener('localFile', 'change', () => {
        updateFileInfo();
        resetSubmitLabel();
    });
    initThemeControl();
    initSidebarToggle();
    bindListener('asrProvider', 'change', () => {
        // 下拉的值此刻已经是新服务了，而输入框里还是旧服务的地址：
        // 先按旧档案落盘，再切过去，否则旧地址会被写进新服务的档案。
        persistAsrForm(prefs.asr.provider);
        prefs.asr.provider = currentAsrProvider();
        applyAsrProvider();
        persistPrefs();
    });
    ['asrBaseUrl', 'asrModel'].forEach((id) => {
        bindListener(id, 'input', () => schedulePersist(persistAsrForm));
    });
    // 地址定下来（失焦/回车）才去问本机存没存 Key，别每敲一个字符打一次请求
    bindListener('asrBaseUrl', 'change', refreshAsrKeyStatus);
    bindListener('asrApiKey', 'input', updateAsrKeyControls);
    bindListener('saveAsrKeyBtn', 'click', saveAsrKey);
    bindListener('clearAsrKeyBtn', 'click', clearSavedAsrKey);
    window.addEventListener('beforeunload', () => {
        stopPolling();
        stopElapsedTimer();
        stopDouyinLoginPolling();
        stopManualImportPolling();
    });
}

function bindListener(id, event, handler) {
    const element = byId(id);
    if (element) {
        element.addEventListener(event, handler);
    } else {
        console.warn(`[VideoToNo] 页面缺少元素 #${id}，已跳过对应事件绑定`);
    }
}

function byId(id) {
    return document.getElementById(id);
}

const TASK_STATUS_LABELS = {
    uploaded: '待处理',
    pending: '准备中',
    queued: '排队中',
    processing: '处理中',
    cancelling: '取消中',
    completed: '已完成',
    failed: '失败',
    cancelled: '已取消'
};

// 已结束 + 尚未开始处理的任务可以直接删；运行中的任务（queued/processing）只能先取消
const DELETABLE_TASK_STATUSES = ['failed', 'cancelled', 'uploaded', 'pending'];

// 后端给的 elapsed_seconds 从提交起算（含排队），未结束的任务本地继续按秒推进，
// 不必为此多打一轮 /api/tasks
const LIVE_TASK_STATUSES = ['pending', 'queued', 'processing', 'cancelling'];
// 上传后一直没提交的任务：elapsed 同样从创建起算，显示出来只是个虚构的数字，不如不提
const NO_ELAPSED_TASK_STATUSES = ['uploaded'];
let recentTaskRows = new Map();
let recentTasksSyncedAt = 0;
let recentTasksElapsedTimer = null;

function recentTaskMetaText(task, nowSeconds) {
    const created = formatTaskDate(task.created_at);
    if (NO_ELAPSED_TASK_STATUSES.includes(task.status)) return created;
    const live = LIVE_TASK_STATUSES.includes(task.status);
    const base = Number(task.elapsed_seconds) || 0;
    const elapsed = formatElapsedCompact(live ? base + Math.max(0, nowSeconds - recentTasksSyncedAt) : base);
    if (!elapsed) return created;
    return [created, `${live ? '已用时' : '共耗时'} ${elapsed}`].filter(Boolean).join(' · ');
}

function armRecentTasksElapsedTicker() {
    const hasLive = Array.from(recentTaskRows.values()).some(
        (row) => LIVE_TASK_STATUSES.includes(row.task.status)
    );
    if (!hasLive) {
        if (recentTasksElapsedTimer !== null) window.clearInterval(recentTasksElapsedTimer);
        recentTasksElapsedTimer = null;
        return;
    }
    if (recentTasksElapsedTimer !== null) return;
    recentTasksElapsedTimer = window.setInterval(() => {
        const now = Date.now() / 1000;
        recentTaskRows.forEach((row) => {
            row.meta.textContent = recentTaskMetaText(row.task, now);
        });
    }, 1000);
}

async function loadRecentTasks(silent = false, verify = false) {
    const refreshButton = byId('refreshRecentTasksBtn');
    refreshButton.disabled = true;
    try {
        const url = verify ? `${API_BASE}/tasks?verify=1` : `${API_BASE}/tasks`;
        const response = await fetch(url, { cache: 'no-store' });
        const data = await readResponse(response, '读取最近任务失败');
        const items = Array.isArray(data.tasks) ? data.tasks : [];
        recentTasksCache = items;
        if (verify && Array.isArray(data.pruned) && data.pruned.length) {
            showToast(`已移除 ${data.pruned.length} 个本地文件缺失的任务`, 'success');
        }
        renderRecentTasks(items);
    } catch (error) {
        if (!silent) showToast(error.message, 'error');
    } finally {
        refreshButton.disabled = false;
    }
}

function renderRecentTasks(tasks) {
    const panel = byId('recentTasksPanel');
    const list = byId('recentTaskList');
    list.replaceChildren();
    panel.hidden = tasks.length === 0;
    recentTasksSyncedAt = Date.now() / 1000;
    recentTaskRows = new Map();
    tasks.forEach((task) => {
        const row = document.createElement('div');
        row.className = 'recent-task-row';
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'recent-task-item';
        button.dataset.taskId = task.task_id;

        const title = document.createElement('strong');
        if (task.output === 'transcript') {
            // 标签放最前：长标题被省略号截断时，仍能看出这是一条字幕稿
            const kind = document.createElement('span');
            kind.className = 'recent-task-kind';
            kind.textContent = '转录';
            title.append(kind);
        }
        title.append(task.title || '未命名任务');
        const meta = document.createElement('span');
        meta.textContent = recentTaskMetaText(task, recentTasksSyncedAt);
        recentTaskRows.set(task.task_id, { meta, task });
        const status = document.createElement('em');
        status.className = `recent-task-status ${task.status || ''}`;
        status.textContent = TASK_STATUS_LABELS[task.status] || task.step_name || '未知';

        const text = document.createElement('span');
        text.className = 'recent-task-text';
        text.append(title, meta);
        button.append(text, status);
        if (recentCleanupMode) {
            // 清理模式：整行变成勾选开关，避免误打开任务
            button.addEventListener(
                'click',
                (event) => {
                    event.preventDefault();
                    event.stopPropagation();
                    toggleRecentSelected(task.task_id);
                },
                true
            );
            const box = document.createElement('input');
            box.type = 'checkbox';
            box.className = 'recent-task-checkbox';
            box.checked = recentSelected.has(task.task_id);
            box.addEventListener('click', (event) => {
                event.stopPropagation();
                toggleRecentSelected(task.task_id);
            });
            row.classList.toggle('selected', recentSelected.has(task.task_id));
            row.append(box);
        }
        row.append(button);
        // 排队中/处理中只能取消（后端拒绝删除运行中的任务）；未开始的任务可以直接删掉，
        // 否则上传后放弃的孤儿任务会永久占着最近任务列表
        if (DELETABLE_TASK_STATUSES.includes(task.status)) {
            const deleteButton = document.createElement('button');
            deleteButton.type = 'button';
            deleteButton.className = 'recent-task-delete';
            deleteButton.dataset.deleteTaskId = task.task_id;
            const statusLabel = `${TASK_STATUS_LABELS[task.status] || ''}任务`;
            deleteButton.title = `删除${statusLabel}`;
            deleteButton.setAttribute('aria-label', `删除${statusLabel}：${task.title || '未命名任务'}`);
            deleteButton.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 6h18M8 6V4h8v2m-9 0 1 14h8l1-14M10 10v6m4-6v6"/></svg>';
            row.append(deleteButton);
        }
        list.append(row);
    });
    armRecentTasksElapsedTicker();
}

let recentTasksCache = [];
let recentCleanupMode = false;
const recentSelected = new Set();

function recentTaskIsSelectable(task) {
    return !LIVE_TASK_STATUSES.includes(task.status);
}

function updateRecentCleanupBar() {
    const bar = byId('recentCleanupBar');
    if (!bar) return;
    bar.hidden = !recentCleanupMode;
    const button = byId('recentCleanupDelete');
    const count = byId('recentSelectedCount');
    if (button) button.disabled = recentSelected.size === 0;
    if (count) count.textContent = `已选 ${recentSelected.size} 项`;
    byId('cleanupRecentTasksBtn').textContent = recentCleanupMode ? '退出清理' : '清理';
}

function toggleRecentCleanup() {
    recentCleanupMode = !recentCleanupMode;
    if (!recentCleanupMode) recentSelected.clear();
    renderRecentTasks(recentTasksCache);
    updateRecentCleanupBar();
}

function toggleRecentSelected(taskId) {
    const task = recentTasksCache.find((item) => item.task_id === taskId);
    if (task && !recentTaskIsSelectable(task)) {
        showToast('运行中的任务不能直接删除，请先取消', 'error');
        return;
    }
    if (recentSelected.has(taskId)) recentSelected.delete(taskId);
    else recentSelected.add(taskId);
    renderRecentTasks(recentTasksCache);
    updateRecentCleanupBar();
}

async function deleteSelectedRecentTasks() {
    if (!recentSelected.size) return;
    if (!window.confirm(`将删除选中的 ${recentSelected.size} 个任务及其本地文件，删除后无法恢复。确定删除吗？`)) {
        return;
    }
    const ids = [...recentSelected];
    try {
        const response = await fetch(`${API_BASE}/tasks/delete`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ task_ids: ids })
        });
        const data = await readResponse(response, '批量删除失败');
        recentSelected.clear();
        await loadRecentTasks(true, true);
        const skipped = Array.isArray(data.skipped) ? data.skipped.length : 0;
        showToast(
            skipped
                ? `已删除 ${data.deleted.length} 个，跳过 ${skipped} 个（运行中或不存在）`
                : `已删除 ${data.deleted.length} 个任务`,
            skipped ? 'error' : 'success'
        );
    } catch (error) {
        showToast(`删除失败：${error.message}`, 'error');
    }
}

function selectAllRecentTasks(checked) {
    recentSelected.clear();
    if (checked) {
        recentTasksCache.filter(recentTaskIsSelectable).forEach((task) => recentSelected.add(task.task_id));
    }
    renderRecentTasks(recentTasksCache);
    updateRecentCleanupBar();
}

async function deleteStoppedTask(taskId) {
    if (!window.confirm('将删除该任务及其音频、转录和截图，删除后无法继续复用。确定删除吗？')) return;
    try {
        const response = await fetch(`${API_BASE}/task/${encodeURIComponent(taskId)}`, {
            method: 'DELETE'
        });
        await readResponse(response, '删除任务失败');
        if (currentTaskId === taskId) {
            resetTaskView();
            byId('progressArea').hidden = true;
        }
        await loadRecentTasks(true);
        showToast('任务已删除', 'success');
    } catch (error) {
        showToast(`删除失败：${error.message}`, 'error');
        loadRecentTasks(true);
    }
}

function formatTaskDate(value) {
    const date = new Date(value || '');
    if (Number.isNaN(date.getTime())) return '';
    return new Intl.DateTimeFormat('zh-CN', {
        month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit'
    }).format(date);
}

function formatElapsedCompact(value) {
    const total = Math.max(0, Math.floor(Number(value) || 0));
    if (!total) return '';
    const hours = Math.floor(total / 3600);
    const minutes = Math.floor((total % 3600) / 60);
    const seconds = total % 60;
    if (hours) return `${hours}时${minutes}分`;
    if (minutes) return `${minutes}分${seconds}秒`;
    return `${seconds}秒`;
}

async function openRecentTask(taskId) {
    try {
        const response = await fetch(`${API_BASE}/task/${encodeURIComponent(taskId)}`, {
            cache: 'no-store'
        });
        const task = await readResponse(response, '读取任务失败');
        resetTaskView();
        currentTaskId = taskId;
        if (task.source_url) {
            byId('sourceType').value = 'url';
            byId('videoUrl').value = task.source_url;
        } else if (SUBTITLE_NAME_RE.test(task.uploaded_filename || '')) {
            // 字幕导入的任务落地时不改名，后缀就是"这条是导入的"唯一凭据
            byId('sourceType').value = 'subtitle';
        } else if (task.uploaded_filename) {
            byId('sourceType').value = 'local';
        }
        toggleSourceType();
        updateProgress(task.progress || 0);
        updateStep(task.step || 0);
        setTranscriptTaskView(task.output === 'transcript');
        renderTaskAdvisory(task.advisory);
        if (Array.isArray(task.logs)) updateLogs(task.logs);
        maybeShowAsrModelAdvice(task);

        if (task.status === 'completed') {
            await completeTask(task.result, task.elapsed_seconds, task.download_name);
        } else if (['queued', 'processing', 'cancelling'].includes(task.status)) {
            setTaskActive(true);
            startElapsedTimer(task.elapsed_seconds);
            setTaskState('processing', TASK_STATUS_LABELS[task.status]);
            byId('networkState').textContent = task.status === 'cancelling'
                ? '等待当前步骤停止'
                : '已连接到运行任务';
            schedulePoll(taskId, 0);
        } else {
            showStoppedTask(task);
        }
        byId('progressArea').scrollIntoView({ behavior: 'smooth', block: 'start' });
    } catch (error) {
        showToast(error.message, 'error');
        loadRecentTasks(true);
    }
}

function showStoppedTask(task) {
    stopElapsedTimer(task.elapsed_seconds);
    setTaskActive(false);
    const cancelled = task.status === 'cancelled';
    setTaskState(cancelled ? 'cancelled' : 'failed', TASK_STATUS_LABELS[task.status] || '已停止');
    byId('taskError').hidden = false;
    byId('taskErrorMessage').textContent = task.error || (cancelled
        ? '任务已取消；可以复用已有中间文件重新生成。'
        : '任务未完成；可以从已有中间文件继续。');
    byId('retryBtn').disabled = false;
    byId('restartBtn').disabled = false;
    byId('networkState').textContent = '历史任务';
    setSubmitButton(false, '重新提交');
}

function removeLegacySecrets() {
    LEGACY_SENSITIVE_KEYS.forEach((key) => localStorage.removeItem(key));
}

const GLOBAL_PREF_KEYS = [
    'whisper_model',
    'embedding_model',
    'screenshot_mode',
    'screenshot_quality',
    'screenshot_interval',
    'include_screenshots',
    'use_gpu',
    'summary_style',
    'reasoning_effort',
    'processing_mode',
    'output_mode'
];

function defaultProvider() {
    return Object.keys(PROVIDER_CONFIG)[0];
}

function defaultPrefs() {
    return {
        schema: PREFS_SCHEMA,
        provider: defaultProvider(),
        custom_id: '',
        customs: [],
        by_provider: {},
        confirmations: { whisper_download: {} },
        global: {
            whisper_model: 'base',
            embedding_model: 'light',
            screenshot_mode: 'off',
            screenshot_quality: 'readable',
            screenshot_interval: '30',
            attach_gallery: true,
            include_screenshots: false,
            use_gpu: false,
            summary_style: 'detailed',
            reasoning_effort: 'auto',
            source_preference: 'auto',
            processing_mode: 'restart',
            output_mode: 'note'
        },
        ui: { theme: 'system', mcp_hint_seen: false, sidebar_collapsed: false },
        asr: { provider: '', by_provider: {} },
        update: { ignored_version: '' }
    };
}

const SCREENSHOT_MODES = ['off', 'locate', 'interval'];
const SCREENSHOT_QUALITIES = ['preview', 'readable', 'sharp'];

// 1.4.8 及更早只存了「附带定时截图」这一个布尔勾选：勾过的按「定时截图」继续（间隔沿用旧值），
// 没勾的就是「不启用」。老 task.json 由后端做同一套映射，两边口径必须一致。
function normalizeScreenshotPrefs(global) {
    if (!SCREENSHOT_MODES.includes(global.screenshot_mode)) {
        global.screenshot_mode = global.include_screenshots === true ? 'interval' : 'off';
    }
    if (!SCREENSHOT_QUALITIES.includes(global.screenshot_quality)) {
        global.screenshot_quality = 'readable';
    }
    const interval = Number.parseInt(global.screenshot_interval, 10);
    global.screenshot_interval = String(
        Math.min(300, Math.max(5, Number.isFinite(interval) ? interval : 30))
    );
}

function readStoredPrefs() {
    try {
        const raw = localStorage.getItem(PREFS_KEY);
        if (!raw) return null;
        const parsed = JSON.parse(raw);
        return parsed && typeof parsed === 'object' ? parsed : null;
    } catch (_error) {
        return null;
    }
}

// 递归丢弃敏感字段名的值，并把不可序列化的东西剔掉。
function sanitizeForStorage(value) {
    if (Array.isArray(value)) return value.map(sanitizeForStorage);
    if (value && typeof value === 'object') {
        const clean = {};
        Object.entries(value).forEach(([key, item]) => {
            if (SECRET_FIELD_PATTERN.test(key)) {
                console.warn(`[VideoToNo] 拒绝把敏感字段 ${key} 写入浏览器存储`);
                return;
            }
            const sanitized = sanitizeForStorage(item);
            if (sanitized !== undefined) clean[key] = sanitized;
        });
        return clean;
    }
    if (typeof value === 'string' || typeof value === 'boolean' || typeof value === 'number') {
        return value;
    }
    return undefined;
}

// 全文件唯一的存储写入入口。
function persistPrefs() {
    try {
        localStorage.setItem(PREFS_KEY, JSON.stringify(sanitizeForStorage(prefs)));
    } catch (error) {
        console.warn('[VideoToNo] 偏好保存失败（浏览器可能禁用了本地存储）：', error);
    }
}

function schedulePersist(job) {
    window.clearTimeout(persistTimer);
    persistJob = job;
    persistTimer = window.setTimeout(() => {
        persistTimer = null;
        const pending = persistJob;
        persistJob = null;
        if (pending) pending();
    }, PREFS_DEBOUNCE_MS);
}

function flushPendingPrefs() {
    if (!persistTimer) return;
    window.clearTimeout(persistTimer);
    persistTimer = null;
    const pending = persistJob;
    persistJob = null;
    if (pending) pending();
}

function isPresetModel(provider, modelId) {
    const config = PROVIDER_CONFIG[provider];
    return Boolean(config && config.models.some(([id]) => id === modelId));
}

function legacyWhisperConfirms() {
    const confirmed = {};
    try {
        Object.keys(localStorage)
            .filter((key) => key.startsWith(LEGACY_WHISPER_CONFIRM_PREFIX))
            .forEach((key) => {
                if (localStorage.getItem(key) === '1') {
                    confirmed[key.slice(LEGACY_WHISPER_CONFIRM_PREFIX.length)] = true;
                }
                localStorage.removeItem(key);
            });
    } catch (error) {
        console.warn('[VideoToNo] 迁移下载确认记录失败：', error);
    }
    return confirmed;
}

function migrateLegacyPrefs() {
    if (readStoredPrefs()) return null;
    const next = defaultPrefs();
    const legacyProvider = localStorage.getItem('llm_provider')
        || LEGACY_PROVIDER_MAP[localStorage.getItem('llm_model')]
        || '';
    next.provider = PROVIDER_CONFIG[legacyProvider] ? legacyProvider : defaultProvider();
    const legacyModelId = localStorage.getItem('llm_model_id') || '';
    const legacyManual = (localStorage.getItem('custom_model_name') || '').trim();
    const legacyBaseUrl = (localStorage.getItem('custom_base_url') || '').trim();
    // custom 的两个键本来就只属于自定义接口，直接搬进那条档案不会串到别的档案；
    // 真正会串味的是被所有 Provider 共用的 llm_model_id，下面按档案逐个甄别。
    const customEntry = {
        id: 'c-1',
        label: '自定义接口',
        base_url: legacyBaseUrl,
        model_id: CUSTOM_MODEL_ID,
        manual_model: legacyManual
    };
    next.customs.push(customEntry);
    if (next.provider === 'custom') {
        next.custom_id = customEntry.id;
    } else if (isPresetModel(next.provider, legacyModelId)) {
        next.by_provider[next.provider] = { model_id: legacyModelId, manual_model: '' };
    } else if (legacyModelId === CUSTOM_MODEL_ID && legacyManual) {
        // 内置 Provider + 手填模型 ID：这两个键本来就成对使用，不属于串味的数据。
        next.by_provider[next.provider] = { model_id: CUSTOM_MODEL_ID, manual_model: legacyManual };
    }
    // 其余情况（llm_model_id 属于别的 Provider，即旧版共用单键造成的串写）直接丢弃：
    // 宁可让用户重选一次，也不会把 A 档案的模型 ID 变成 B 档案输入框里的内容。
    GLOBAL_PREF_KEYS.forEach((key) => {
        const value = localStorage.getItem(key);
        if (value !== null) next.global[key] = value;
    });
    next.global.include_screenshots = next.global.include_screenshots === 'true';
    next.global.use_gpu = next.global.use_gpu === 'true';
    normalizeScreenshotPrefs(next.global);
    // 「最大」这一档已从界面上去掉（实测对笔记任务是净伤害，见后端 generate_summary 那条）；
    // 存过它的旧偏好按「质量」处理，不要静默变成"自动"
    if (next.global.reasoning_effort === 'max') {
        next.global.reasoning_effort = 'high';
    }
    if (!['auto', 'off', 'high'].includes(next.global.reasoning_effort)) {
        next.global.reasoning_effort = 'auto';
    }
    const theme = localStorage.getItem('theme');
    if (theme) next.ui.theme = theme;
    next.confirmations.whisper_download = legacyWhisperConfirms();
    LEGACY_PREFERENCE_KEYS.forEach((key) => localStorage.removeItem(key));
    return next;
}

function mergePrefs(stored) {
    if (!stored) return null;
    const next = defaultPrefs();
    if (typeof stored.provider === 'string') next.provider = stored.provider;
    if (typeof stored.custom_id === 'string') next.custom_id = stored.custom_id;
    if (Array.isArray(stored.customs)) {
        next.customs = stored.customs
            .filter((entry) => entry && typeof entry === 'object' && typeof entry.id === 'string')
            .map((entry) => ({
                id: entry.id,
                label: String(entry.label || ''),
                base_url: String(entry.base_url || ''),
                model_id: String(entry.model_id || ''),
                manual_model: String(entry.manual_model || '')
            }));
    }
    if (stored.by_provider && typeof stored.by_provider === 'object') {
        Object.entries(stored.by_provider).forEach(([provider, record]) => {
            if (!PROVIDER_CONFIG[provider] || !record || typeof record !== 'object') return;
            next.by_provider[provider] = {
                model_id: String(record.model_id || ''),
                manual_model: String(record.manual_model || '')
            };
        });
    }
    if (stored.global && typeof stored.global === 'object') {
        // 老版 schema 2 只存了 include_screenshots：先抹掉默认的 off，
        // 才能让下面那条旧布尔勾选真正生效（否则会被当成"用户选过 off"）。
        if (stored.global.screenshot_mode === undefined) delete next.global.screenshot_mode;
        GLOBAL_PREF_KEYS.forEach((key) => {
            const value = stored.global[key];
            if (value !== undefined && value !== null) next.global[key] = value;
        });
        normalizeScreenshotPrefs(next.global);
    }
    if (stored.confirmations && typeof stored.confirmations === 'object') {
        const confirmed = stored.confirmations.whisper_download;
        if (confirmed && typeof confirmed === 'object') {
            Object.entries(confirmed).forEach(([model, value]) => {
                if (value === true) next.confirmations.whisper_download[model] = true;
            });
        }
    }
    if (stored.ui && typeof stored.ui.theme === 'string') next.ui.theme = stored.ui.theme;
    if (stored.ui && stored.ui.mcp_hint_seen === true) next.ui.mcp_hint_seen = true;
    if (stored.ui && stored.ui.sidebar_collapsed === true) next.ui.sidebar_collapsed = true;
    if (stored.asr && typeof stored.asr === 'object') {
        if (typeof stored.asr.provider === 'string') next.asr.provider = stored.asr.provider;
        Object.entries(stored.asr.by_provider || {}).forEach(([id, record]) => {
            if (!record || typeof record !== 'object') return;
            next.asr.by_provider[id] = {
                base_url: String(record.base_url || ''),
                model: String(record.model || '')
            };
        });
    }
    if (stored.update && typeof stored.update === 'object') {
        if (typeof stored.update.ignored_version === 'string') {
            next.update.ignored_version = stored.update.ignored_version;
        }
    }
    return next;
}

function initPreferences() {
    let stored = null;
    try {
        stored = migrateLegacyPrefs() || mergePrefs(readStoredPrefs());
    } catch (error) {
        // 隐私模式等禁用本地存储时，只丢"记住上次的选择"，页面必须照常可用。
        console.warn('[VideoToNo] 读取历史偏好失败，改用默认设置：', error);
    }
    prefs = stored || defaultPrefs();
    if (!PROVIDER_CONFIG[prefs.provider]) prefs.provider = defaultProvider();
    applyPreferencesToForm();
    persistPrefs();
}

function providerRecord(provider) {
    if (!prefs.by_provider[provider]) {
        prefs.by_provider[provider] = { model_id: '', manual_model: '' };
    }
    return prefs.by_provider[provider];
}

function newCustomEntry(label) {
    return {
        id: `c-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 6)}`,
        label: label || '自定义接口',
        base_url: '',
        model_id: '',
        manual_model: ''
    };
}

function ensureCustoms() {
    if (!prefs.customs.length) prefs.customs.push(newCustomEntry());
    return prefs.customs;
}

function activeCustom() {
    if (prefs.provider !== 'custom') return null;
    const entries = ensureCustoms();
    const entry = entries.find((item) => item.id === prefs.custom_id) || entries[0];
    prefs.custom_id = entry.id;
    return entry;
}

// 当前档案自己的记录：模型选择和手填地址都只属于它，不与其他档案共用字段。
function activeRecord() {
    return prefs.provider === 'custom' ? activeCustom() : providerRecord(prefs.provider);
}

function profileSelectValue() {
    return prefs.provider === 'custom'
        ? `${CUSTOM_PROFILE_PREFIX}${prefs.custom_id}`
        : prefs.provider;
}

function selectProfileByValue(value) {
    if (value.startsWith(CUSTOM_PROFILE_PREFIX)) {
        prefs.provider = 'custom';
        const id = value.slice(CUSTOM_PROFILE_PREFIX.length);
        if (prefs.customs.some((item) => item.id === id)) prefs.custom_id = id;
    } else if (PROVIDER_CONFIG[value]) {
        prefs.provider = value;
    }
}

function renderProfileOptions() {
    const select = byId('llmProfile');
    if (!select) return null;
    ensureCustoms();
    select.replaceChildren();
    Object.entries(PROVIDER_CONFIG).forEach(([provider, config]) => {
        if (provider === 'custom') return;
        select.add(new Option(config.name, provider));
    });
    prefs.customs.forEach((entry) => {
        const option = new Option(entry.label || '自定义接口', `${CUSTOM_PROFILE_PREFIX}${entry.id}`);
        option.title = entry.base_url || '尚未填写接口地址';
        select.add(option);
    });
    const wanted = profileSelectValue();
    const available = Array.from(select.options).map((option) => option.value);
    // 档案被删除或旧版 HTML 缺少选项时退回可用项，但用户选过的档案仍留在偏好里。
    select.value = available.includes(wanted) ? wanted : available[0];
    if (select.value !== wanted) selectProfileByValue(select.value);
    updateRenameVisibility();
    return select;
}

function applyPreferencesToForm() {
    renderProfileOptions();
    renderProfileForm();
    byId('whisperModel').value = prefs.global.whisper_model;
    snapshotWhisperLabels();
    refreshWhisperModelHints();
    byId('screenshotMode').value = prefs.global.screenshot_mode;
    byId('screenshotQuality').value = prefs.global.screenshot_quality;
    byId('screenshotInterval').value = prefs.global.screenshot_interval;
    byId('skipSubtitles').checked = prefs.global.source_preference === 'asr';
    byId('attachGallery').checked = prefs.global.attach_gallery !== false;
    byId('useGpu').checked = prefs.global.use_gpu === true;
    byId('embeddingModel').value = prefs.global.embedding_model || 'light';
    snapshotEmbeddingLabels();
    refreshEmbeddingModelHints();
    byId('summaryStyle').value = prefs.global.summary_style;
    // 存过「最大」的旧偏好落到「质量」而不是被判成非法值退回 auto：
    // 这个 select 的值就是提交给后端的 reasoning_effort，静默变 auto 会改变实际档位
    byId('reasoningEffort').value = prefs.global.reasoning_effort === 'max'
        ? 'high'
        : (['auto', 'off', 'high'].includes(prefs.global.reasoning_effort)
            ? prefs.global.reasoning_effort : 'auto');
    const processingModeInput = document.querySelector(
        `input[name="processingMode"][value="${prefs.global.processing_mode}"]`
    );
    if (processingModeInput) processingModeInput.checked = true;
    // 旧版 HTML 缓存里没有这组单选时，selectedOutputMode() 自然回落到笔记路线
    const outputModeInput = document.querySelector(
        `input[name="outputMode"][value="${prefs.global.output_mode}"]`
    );
    if (outputModeInput) outputModeInput.checked = true;
    applyOutputMode();
    toggleScreenshotSettings();
    applyTheme(prefs.ui.theme);
    refreshKeyStatus();
}

function initThemeControl() {
    byId('themeControl').addEventListener('click', (event) => {
        const button = event.target.closest('[data-theme-option]');
        if (!button) return;
        prefs.ui.theme = button.dataset.themeOption;
        persistPrefs();
        applyTheme(prefs.ui.theme);
    });
}

function initSidebarToggle() {
    const toggle = () => {
        prefs.ui.sidebar_collapsed = prefs.ui.sidebar_collapsed !== true;
        persistPrefs();
        applySidebarCollapsed();
    };
    bindListener('sidebarToggleBtn', 'click', toggle);
    bindListener('sidebarExpandBtn', 'click', toggle);
    applySidebarCollapsed();
}

function currentAsrProvider() {
    return byId('asrProvider')?.value || '';
}

function asrSpec(provider) {
    return asrProviders.find((item) => item.id === provider) || null;
}

// 每个在线服务各自记住地址与模型：换服务不该把上一家的地址带过去。
function asrRecord(provider) {
    if (!prefs.asr.by_provider[provider]) {
        prefs.asr.by_provider[provider] = { base_url: '', model: '' };
    }
    return prefs.asr.by_provider[provider];
}

async function loadAsrProviders() {
    try {
        const response = await fetchWithTimeout(
            `${API_BASE}/asr-providers`, { cache: 'no-store' }, 8000
        );
        const data = await readResponse(response, '读取在线转写服务失败');
        asrProviders = Array.isArray(data.providers) ? data.providers : [];
    } catch (error) {
        // 拿不到清单就只留本机模型：在线转写是可选能力，不该让整页失活
        asrProviders = [];
    }
    renderAsrProviderOptions();
    applyAsrProvider();
}

function renderAsrProviderOptions() {
    const select = byId('asrProvider');
    if (!select) return;
    select.replaceChildren(new Option('本机模型（默认）', ''));
    asrProviders.forEach((item) => select.add(new Option(`在线 · ${item.label}`, item.id)));
    const wanted = prefs.asr.provider;
    select.value = asrProviders.some((item) => item.id === wanted) ? wanted : '';
}

function applyAsrProvider() {
    const provider = currentAsrProvider();
    const online = Boolean(provider);
    const localFields = byId('localAsrFields');
    const onlineFields = byId('onlineAsrFields');
    if (!localFields || !onlineFields) return;
    localFields.hidden = online;
    onlineFields.hidden = !online;
    if (!online) return;
    const spec = asrSpec(provider);
    if (!spec) return;
    const record = asrRecord(provider);
    const baseUrl = byId('asrBaseUrl');
    baseUrl.value = record.base_url || spec.base_url;
    baseUrl.disabled = !spec.editable_base_url;
    byId('asrModel').value = record.model || spec.model;
    byId('asrKeyHint').textContent =
        `${spec.key_hint}；「保存到本机」只写进本机加密档案，不会进浏览器存储。`;
    refreshAsrKeyStatus();
}

function persistAsrForm(provider = currentAsrProvider()) {
    if (!provider) return;
    const record = asrRecord(provider);
    record.base_url = byId('asrBaseUrl').value.trim();
    record.model = byId('asrModel').value.trim();
}

function currentAsrBaseUrl() {
    const provider = currentAsrProvider();
    if (!provider) return '';
    const spec = asrSpec(provider);
    return byId('asrBaseUrl').value.trim() || (spec ? spec.base_url : '');
}

async function refreshAsrKeyStatus() {
    const baseUrl = currentAsrBaseUrl();
    if (!baseUrl) return;
    const params = new URLSearchParams({ base_url: baseUrl });
    try {
        const response = await fetchWithTimeout(
            `${API_BASE}/llm-keys?${params.toString()}`, { cache: 'no-store' }, 8000
        );
        const data = await readResponse(response, '读取本机 Key 状态失败');
        asrKeyMatch = data.match || null;
        asrKeyStorage = data.storage || null;
    } catch (error) {
        asrKeyMatch = null;
        asrKeyStorage = null;
    }
    updateAsrKeyControls();
}

function updateAsrKeyControls() {
    const chip = byId('asrKeyState');
    if (!chip) return;
    const typed = byId('asrApiKey').value.trim();
    let text;
    let state = 'muted';
    if (typed) {
        text = '已填入 Key，未保存则只在本次页面会话内有效';
        state = 'warn';
    } else if (asrKeyMatch && asrKeyMatch.key_state === 'undecryptable') {
        text = '本机已存的 Key 无法解密（可能来自其他机器或其他 Windows 账户），请重填后保存';
        state = 'error';
    } else if (asrKeyMatch && asrKeyMatch.saved && asrKeyMatch.key_state === 'saved') {
        text = `本机已保存 ${asrKeyMatch.api_key_masked || ''}`;
        state = 'ok';
    } else if (asrKeyStorage) {
        text = '该接口未保存 Key';
    } else {
        text = '未连接本机服务，暂不确定是否已保存 Key';
    }
    chip.textContent = text;
    chip.className = `key-chip ${state}`;
    byId('saveAsrKeyBtn').disabled = !typed;
    byId('clearAsrKeyBtn').hidden = !(asrKeyMatch && asrKeyMatch.saved);
}

async function saveAsrKey() {
    const typed = byId('asrApiKey').value.trim();
    const baseUrl = currentAsrBaseUrl();
    if (!typed || !baseUrl) return;
    const button = byId('saveAsrKeyBtn');
    button.disabled = true;
    try {
        const response = await fetchWithTimeout(
            `${API_BASE}/llm-keys`,
            {
                method: 'PUT',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    provider: 'asr',
                    base_url: baseUrl,
                    label: asrSpec(currentAsrProvider())?.label || baseUrl,
                    api_key: typed
                })
            },
            15000
        );
        await readResponse(response, '保存失败');
        byId('asrApiKey').value = '';
        showToast('在线转写的 Key 已加密保存到本机', 'success');
    } catch (error) {
        showToast(`保存失败：${error.message}`, 'error');
    }
    await refreshAsrKeyStatus();
}

async function clearSavedAsrKey() {
    const baseUrl = currentAsrBaseUrl();
    if (!baseUrl) return;
    if (!window.confirm(`将从本机删除接口地址 ${baseUrl} 的 API Key，删除后需重新填写。确定吗？`)) {
        return;
    }
    const params = new URLSearchParams({ base_url: baseUrl });
    try {
        const response = await fetchWithTimeout(
            `${API_BASE}/llm-keys?${params.toString()}`, { method: 'DELETE' }, 10000
        );
        await readResponse(response, '清除失败');
        showToast('已从本机清除该接口的 Key', 'success');
    } catch (error) {
        showToast(`清除失败：${error.message}`, 'error');
    }
    await refreshAsrKeyStatus();
}

function applySidebarCollapsed() {
    const shell = document.querySelector('.app-shell');
    if (!shell) return;
    const collapsed = prefs.ui.sidebar_collapsed === true;
    shell.classList.toggle('sidebar-collapsed', collapsed);
    ['sidebarToggleBtn', 'sidebarExpandBtn'].forEach((id) => {
        const button = byId(id);
        if (!button) return;
        button.setAttribute('aria-expanded', String(!collapsed));
        button.title = collapsed ? '展开配置栏' : '收起配置栏';
    });
}

function applyTheme(theme) {
    document.documentElement.dataset.theme = theme;
    document.querySelectorAll('#themeControl [data-theme-option]').forEach((button) => {
        const isActive = button.dataset.themeOption === theme;
        button.classList.toggle('active', isActive);
        button.setAttribute('aria-pressed', String(isActive));
    });
}

function persistGlobals() {
    normalizeScreenshotInterval();
    const values = prefs.global;
    values.whisper_model = byId('whisperModel').value || values.whisper_model;
    values.screenshot_mode = screenshotMode();
    values.screenshot_quality = byId('screenshotQuality').value || values.screenshot_quality;
    values.screenshot_interval = byId('screenshotInterval').value;
    values.attach_gallery = byId('attachGallery').checked;
    values.include_screenshots = values.screenshot_mode !== 'off';
    values.use_gpu = byId('useGpu').checked;
    values.embedding_model = byId('embeddingModel').value || 'light';
    values.summary_style = byId('summaryStyle').value;
    values.reasoning_effort = byId('reasoningEffort').value;
    values.source_preference = byId('skipSubtitles').checked ? 'asr' : 'auto';
    values.processing_mode = document.querySelector('input[name="processingMode"]:checked')?.value
        || values.processing_mode;
    values.output_mode = document.querySelector('input[name="outputMode"]:checked')?.value
        || values.output_mode;
    persistPrefs();
}

function persistProfileForm() {
    const record = activeRecord();
    if (!record) return;
    record.model_id = byId('llmModel').value || '';
    record.manual_model = byId('customModelName').value.trim();
    if (prefs.provider === 'custom') record.base_url = byId('customBaseUrl').value.trim();
    persistPrefs();
}

function handleModelChange() {
    toggleCustomConfig();
    persistProfileForm();
}

// 改动即记住：曾经只有点「保存偏好」才落盘，正常提交不保存，
// 于是重开页面必然弹回默认档案。
function bindPreferenceAutoSave() {
    ['whisperModel', 'summaryStyle', 'reasoningEffort', 'screenshotMode', 'screenshotQuality',
        'useGpu', 'skipSubtitles', 'embeddingModel']
        .forEach((id) => bindListener(id, 'change', persistGlobals));
    bindListener('embeddingModel', 'change', () => {
        refreshEmbeddingModelHints();
        // 换模型只影响对齐结果：重拉一遍块清单，不用重新生成笔记
        if (currentTaskId) enhanceNoteBlocks();
    });
    bindListener('embeddingDownloadBtn', 'click', downloadAdvancedEmbedding);
    document.querySelectorAll('input[name="processingMode"]').forEach((input) => {
        input.addEventListener('change', persistGlobals);
    });
    bindListener('screenshotInterval', 'change', persistGlobals);
    bindListener('screenshotInterval', 'input', () => schedulePersist(persistGlobals));
    ['customBaseUrl', 'customModelName'].forEach((id) => {
        const element = byId(id);
        if (!element) return;
        element.addEventListener('input', () => {
            toggleCustomConfig();
            schedulePersist(persistProfileFormAndKeyStatus);
        });
    });
    bindListener('customProfileLabel', 'input', handleCustomProfileLabelInput);
    bindListener('apiKey', 'input', updateKeyControls);
    window.addEventListener('pagehide', flushPendingPrefs);
    document.addEventListener('visibilitychange', () => {
        if (document.visibilityState === 'hidden') flushPendingPrefs();
    });
}

function persistProfileFormAndKeyStatus() {
    persistProfileForm();
    refreshKeyStatus();
}

function resetPreferences() {
    const message = '将把模型档案选择、识别参数和主题恢复为默认值。\n\n'
        + '只影响当前浏览器的界面偏好，不会清除本机已保存的 API Key。确定继续吗？';
    if (!window.confirm(message)) return;
    try {
        localStorage.removeItem(PREFS_KEY);
    } catch (error) {
        console.warn('[VideoToNo] 清除偏好失败：', error);
    }
    prefs = defaultPrefs();
    applyPreferencesToForm();
    persistPrefs();
    showToast('已恢复默认偏好', 'info');
}

function handleProfileChange() {
    const select = byId('llmProfile');
    if (!select) return;
    selectProfileByValue(select.value);
    // 换档案时清掉输入框里未保存的 Key：贴错档案比多贴一次危险得多。
    clearTypedApiKey();
    keyMatch = null;
    renderProfileForm();
    persistPrefs();
    refreshKeyStatus();
}

function renderProfileForm() {
    const record = activeRecord();
    byId('customBaseUrl').value = (record && record.base_url) || '';
    byId('customProfileLabel').value = (record && record.label) || '';
    populateModelOptions(record);
    updateKeyControls();
}

// 只读取当前档案自己的记录：preferred 不再可能来自另一个档案，
// 识别不了的模型 ID 只会落回本档案的「手动输入」选项，绝不写入任何输入框。
function populateModelOptions(record) {
    const provider = prefs.provider;
    const providerConfig = PROVIDER_CONFIG[provider] || PROVIDER_CONFIG[defaultProvider()];
    const modelSelect = byId('llmModel');
    modelSelect.replaceChildren();

    providerConfig.models.forEach(([modelId, label]) => {
        const option = new Option(label, modelId);
        option.title = modelId;
        modelSelect.add(option);
    });
    modelSelect.add(new Option('手动输入模型 ID…', CUSTOM_MODEL_ID));

    const preferred = (record && record.model_id) || providerConfig.defaultModel;
    const hasPreset = Boolean(preferred)
        && Array.from(modelSelect.options).some((option) => option.value === preferred);
    modelSelect.value = hasPreset ? preferred : CUSTOM_MODEL_ID;
    byId('customModelName').value = (record && record.manual_model) || '';
    toggleCustomConfig();
}

function toggleCustomConfig() {
    const customProvider = prefs.provider === 'custom';
    const customModel = byId('llmModel').value === CUSTOM_MODEL_ID;
    byId('customBaseUrlField').hidden = !customProvider;
    byId('customModelNameField').hidden = !customModel;
    byId('customApiConfig').hidden = !customProvider;
}

// ---- 自定义接口档案（可命名多份） ----

// 档案下拉旁的「重命名」：只对已保存的自定义档案生效（内置 Provider 不可改名）。
function updateRenameVisibility() {
    const button = byId('renameProfileBtn');
    if (!button) return;
    const select = byId('llmProfile');
    button.hidden = !String((select && select.value) || '').startsWith(CUSTOM_PROFILE_PREFIX);
}

function handleProfileRenameClick() {
    const record = activeCustom();
    if (!record) return;
    const next = window.prompt('新的档案名称', record.label || '自定义接口');
    if (next === null) return;
    const trimmed = next.trim();
    if (!trimmed || trimmed === record.label) return;
    record.label = trimmed;
    byId('customProfileLabel').value = trimmed;
    renderProfileOptions();
    persistPrefs();
    showToast(`已改名为「${trimmed}」`, 'success');
}

function handleCustomProfileLabelInput() {
    const record = activeCustom();
    if (!record) return;
    record.label = byId('customProfileLabel').value.trim();
    schedulePersist(() => {
        persistPrefs();
        renderProfileOptions();
        updateKeyControls();
    });
}

function addCustomProfile() {
    persistProfileForm();
    const current = activeCustom();
    const entry = newCustomEntry('新的自定义接口');
    if (current) entry.base_url = current.base_url;
    prefs.provider = 'custom';
    prefs.customs.push(entry);
    prefs.custom_id = entry.id;
    renderProfileOptions();
    renderProfileForm();
    persistPrefs();
    refreshKeyStatus();
    // 新档案默认叫「新的自定义接口」，聚焦名称框引导第一件事就是改名
    byId('customProfileLabel').focus();
    showToast('已新建自定义接口档案，填好名称和地址即可使用', 'info');
}

function deleteCustomProfile() {
    const entry = activeCustom();
    if (!entry) return;
    if (prefs.customs.length <= 1) {
        showToast('至少保留一个自定义接口档案', 'info');
        return;
    }
    const message = `删除档案「${entry.label}」？\n\n`
        + '只删除本浏览器里的名称、地址和模型选择；本机已保存的 API Key 按接口地址保管，'
        + '不会被清除（别的档案指向同一地址时仍可复用）。';
    if (!window.confirm(message)) return;
    prefs.customs = prefs.customs.filter((item) => item.id !== entry.id);
    prefs.custom_id = prefs.customs[0].id;
    renderProfileOptions();
    renderProfileForm();
    persistPrefs();
    refreshKeyStatus();
    showToast(`已删除档案「${entry.label}」`, 'success');
}

// ---- 本机已保存的 API Key（按接口地址保管，浏览器从不持有） ----

let keyStatus = { storage: null, error: null };
let keyMatch = null;
let keyStatusToken = 0;

function hasReusableKey() {
    return Boolean(keyMatch && keyMatch.key_state === 'saved');
}

// Key 输入框的唯一读取入口：页面元素缺失时退回空串，而不是在启动路径上抛错。
function typedApiKey() {
    const element = byId('apiKey');
    return element ? element.value.trim() : '';
}

function clearTypedApiKey() {
    const element = byId('apiKey');
    if (element) element.value = '';
}

// 让后端按它自己的地址规范化规则回答"这个端点存了 Key 没有"，
// 前端不复制一套规范化逻辑，就不会出现两边判断不一致。
async function refreshKeyStatus() {
    const token = ++keyStatusToken;
    const config = getSelectedModelConfig();
    if (!config || !config.baseUrl) {
        keyMatch = null;
        keyStatus = { storage: null, error: null };
        updateKeyControls();
        return;
    }
    const params = new URLSearchParams({ base_url: config.baseUrl, provider: config.provider });
    try {
        const response = await fetchWithTimeout(
            `${API_BASE}/llm-keys?${params.toString()}`, { cache: 'no-store' }, 8000
        );
        const data = await readResponse(response, '读取本机 Key 状态失败');
        if (token !== keyStatusToken) return;
        keyStatus = { storage: data.storage || null, error: data.error || null };
        keyMatch = data.match || null;
    } catch (error) {
        if (token !== keyStatusToken) return;
        keyStatus = { storage: null, error: null };
        keyMatch = null;
    }
    updateKeyControls();
}

function updateKeyControls() {
    const chip = byId('keyState');
    if (!chip) return;
    const typed = typedApiKey();
    const config = getSelectedModelConfig();
    const insecure = Boolean(keyStatus.storage) && keyStatus.storage.secure === false;
    const suffix = insecure ? '（本机不支持加密，明文存储）' : '';
    let text;
    let state = 'muted';
    if (keyStatus.error === 'corrupt_keys_file') {
        text = '本机密钥档案已损坏，可删除 workspace/llm_keys.json 后重新保存';
        state = 'error';
    } else if (!config || !config.baseUrl) {
        text = '填好接口地址后才能确认本机是否已保存 Key';
    } else if (typed) {
        text = hasReusableKey()
            ? `已填入新 Key（本机现存的仍是 ${keyMatch.api_key_masked || ''}）`
            : '已填入 Key，未保存则只在本次页面会话内有效';
        state = 'warn';
    } else if (keyMatch && keyMatch.key_state === 'undecryptable') {
        text = '本机已存的 Key 无法解密（可能来自其他机器或其他 Windows 账户），请重填后保存';
        state = 'error';
    } else if (hasReusableKey()) {
        text = `本机已保存 ${keyMatch.api_key_masked || ''} · ${keyMatch.label || keyMatch.endpoint || ''}${suffix}`;
        state = 'ok';
    } else if (keyStatus.storage) {
        text = `该接口未保存 Key${suffix}`;
        state = 'muted';
    } else {
        text = '未连接本机服务，暂不确定是否已保存 Key';
        state = 'muted';
    }
    chip.textContent = text;
    chip.className = `key-chip ${state}`;
    const saveButton = byId('saveKeyBtn');
    if (saveButton) saveButton.disabled = !typed;
    const clearButton = byId('clearKeyBtn');
    if (clearButton) clearButton.hidden = !(keyMatch && keyMatch.saved);
}

async function saveApiKey() {
    const config = getSelectedModelConfig();
    const typed = typedApiKey();
    const button = byId('saveKeyBtn');
    if (!config || !typed) return;
    if (!config.baseUrl) {
        showToast('请先填写 API Base URL', 'error');
        return;
    }
    if (button) button.disabled = true;
    try {
        const response = await fetchWithTimeout(
            `${API_BASE}/llm-keys`,
            {
                method: 'PUT',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    provider: config.provider,
                    base_url: config.baseUrl,
                    label: config.profileLabel,
                    model: config.model || null,
                    api_key: typed
                })
            },
            15000
        );
        await readResponse(response, '保存失败');
        clearTypedApiKey();
        showToast(`Key 已加密保存到本机：${config.profileLabel}`, 'success');
    } catch (error) {
        showToast(`保存失败：${error.message}`, 'error');
    }
    await refreshKeyStatus();
}

async function clearSavedKey() {
    const config = getSelectedModelConfig();
    if (!config || !config.baseUrl) return;
    const message = `将从本机删除接口地址 ${config.baseUrl} 的 API Key，删除后需重新填写。确定吗？`;
    if (!window.confirm(message)) return;
    const params = new URLSearchParams({ base_url: config.baseUrl, provider: config.provider });
    try {
        const response = await fetchWithTimeout(
            `${API_BASE}/llm-keys?${params.toString()}`, { method: 'DELETE' }, 10000
        );
        await readResponse(response, '清除失败');
        showToast('已从本机清除该接口的 Key', 'success');
    } catch (error) {
        showToast(`清除失败：${error.message}`, 'error');
    }
    await refreshKeyStatus();
}

async function testLlmConnection() {
    const button = byId('llmTestBtn');
    const status = byId('llmTestStatus');
    const modelConfig = getSelectedModelConfig();
    if (!modelConfig) return;
    if (!modelConfig.baseUrl) {
        status.textContent = '请先填写 API Base URL';
        status.className = 'llm-test-status error';
        return;
    }
    const apiKey = typedApiKey();
    const body = {
        model_type: modelConfig.provider,
        base_url: modelConfig.baseUrl,
        model: modelConfig.model
    };
    if (apiKey) body.api_key = apiKey;
    button.disabled = true;
    status.textContent = '测试中…';
    status.className = 'llm-test-status testing';
    try {
        const response = await fetchWithTimeout(
            `${API_BASE}/llm-test`,
            {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(body)
            },
            30_000
        );
        const data = await readResponse(response, '测试请求失败');
        const detail = data.ok ? data.message : (data.message || data.error || '连接失败');
        const source = data.key_source ? ` · Key：${data.key_source}` : '';
        status.textContent = `${detail}${source}`;
        status.className = data.ok ? 'llm-test-status ok' : 'llm-test-status error';
    } catch (error) {
        status.textContent = `测试失败：${error.message}`;
        status.className = 'llm-test-status error';
    } finally {
        button.disabled = false;
        refreshKeyStatus();
    }
}

function getSelectedModelConfig() {
    const provider = prefs.provider;
    const providerConfig = PROVIDER_CONFIG[provider];
    if (!providerConfig) return null;

    const selectedModel = byId('llmModel').value;
    const model = selectedModel === CUSTOM_MODEL_ID
        ? byId('customModelName').value.trim()
        : selectedModel;
    const baseUrl = provider === 'custom'
        ? byId('customBaseUrl').value.trim()
        : providerConfig.baseUrl;
    const profileLabel = provider === 'custom'
        ? ((activeCustom() || {}).label || '自定义接口')
        : providerConfig.name;
    const modelLabel = selectedModel === CUSTOM_MODEL_ID
        ? model
        : byId('llmModel').selectedOptions[0]?.textContent;
    return {
        provider,
        baseUrl,
        model,
        profileLabel,
        name: modelLabel ? `${providerConfig.name} · ${modelLabel}` : providerConfig.name
    };
}

// 「有文件、没链接」的两种来源：本地媒体与导入字幕。多处 !== 'local' 判的其实是这个
function fileSourceSelected() {
    return byId('sourceType').value === 'local' || byId('sourceType').value === 'subtitle';
}

function subtitleSourceSelected() {
    return byId('sourceType').value === 'subtitle';
}

// 本地媒体没地方取字幕：起点只能是音频 ASR，其余档置灰（选了也只会回退）
function syncSourcePreferenceAvailability() {
    const field = byId('sourcePreferenceField');
    if (!field) return;
    // 本地文件与导入字幕都没有「平台字幕」可跳过：这个开关只在链接来源下有意义，
    // 留着只会让人以为它跟上面选的来源没关系。
    const sourceType = byId('sourceType').value;
    field.hidden = sourceType === 'local' || sourceType === 'subtitle';
}

function toggleSourceType() {
    const isSubtitle = subtitleSourceSelected();
    const hasFile = fileSourceSelected();
    byId('urlField').hidden = hasFile;
    byId('fileField').hidden = !hasFile;
    byId('localFile').accept = isSubtitle ? SUBTITLE_ACCEPT : MEDIA_ACCEPT;
    byId('filePickerLabel').textContent = isSubtitle ? '选择字幕文件' : '选择媒体文件';
    // 字幕导入既没有媒体可抽帧，也没有 Whisper 可用：整块识别设置留着只会让人以为还要选模型
    byId('recognitionSection').hidden = isSubtitle;
    syncSourcePreferenceAvailability();
    updateFileInfo();
    updateBiliHint();
    if (hasFile) {
        hideBiliPagesPanel();
    } else {
        scheduleBiliPagesPreview();
    }
}

// ---- 输出类型：生成笔记 / 仅转录字幕 ----
// 仅转录仍提交到 /api/summarize + output=transcript，而不是 /api/transcribe：
// 后者是 agent 取原料的路线，任务不进网页端「最近任务」。
function selectedOutputMode() {
    return document.querySelector('input[name="outputMode"]:checked')?.value || 'note';
}

function isTranscriptMode() {
    return selectedOutputMode() === 'transcript';
}

function handleOutputModeChange() {
    applyOutputMode();
    persistGlobals();
}

// 程序化切换输出类型（例如从字幕稿转去生成笔记），保持界面与偏好和单选一致
function setOutputMode(mode) {
    const input = document.querySelector(`input[name="outputMode"][value="${mode}"]`);
    if (!input || input.checked) return;
    input.checked = true;
    applyOutputMode();
    persistGlobals();
}

function applyOutputMode() {
    const transcript = isTranscriptMode();
    // 笔记专用设置整组藏掉（不是灰掉）：这条路上没有大模型调用，也没有第 5 步截图
    ['summaryStyleField', 'reasoningEffortField', 'screenshotModeField']
        .forEach((id) => {
            const element = byId(id);
            if (element) element.hidden = transcript;
        });
    // 截图子项（间隔 / 清晰度 / 文末图集）由截图模式与输出类型共同决定，避免切回笔记时全部露出来
    toggleScreenshotSettings();
    const hint = byId('outputModeHint');
    if (hint) {
        hint.hidden = !transcript;
        hint.textContent = transcript
            ? '仅转录字幕：只读平台字幕或用本地 Whisper 转写，全程不调用大模型、不需要 API Key。'
                + '产出带时间轴的字幕稿，可直接复制或下载，之后仍能在它基础上生成笔记。'
            : '';
    }
    resetSubmitLabel();
}

let biliHintDebounce = null;
let biliPromptDismissed = false;
let douyinLoginTimer = null;
let douyinCookies = null;

function isBilibiliUrl(value) {
    return /bilibili\.com|b23\.tv|BV[0-9A-Za-z]{10}/.test(value);
}

function isDouyinUrl(value) {
    return /(^|\.)douyin\.com|iesdouyin\.com/.test(value);
}

function isYouTubeUrl(value) {
    return /(^|[./])youtube\.com|(^|[./])youtu\.be/i.test(value);
}

function hasBiliCredentials() {
    return Boolean(
        byId('sessdata').value.trim()
        || byId('biliJct').value.trim()
        || byId('buvid3').value.trim()
        // 本机存过也算有：后端在请求没带 cookie 时会自己读那份（load_bili_credentials）
        || biliSavedMask
    );
}

// ---- Whisper 未缓存提示的降噪逻辑 ----
// 1) 明显走平台字幕、用不到 Whisper 的提交不弹；
// 2) 弹窗内可以选手动导入，也可以直接自动下载；两种选择都只影响这一次提交。
function taskWillLikelyUseSubtitles(request) {
    if (!request) return false;
    // 导入的字幕本身就是转录，这条路永远不会碰 Whisper：不能弹"要下载模型吗"
    if (request.sourceType === 'subtitle') return true;
    if (request.sourceType === 'local') return false;
    if (isBilibiliUrl(request.videoUrl) && hasBiliCredentials()) return true;
    if (isDouyinUrl(request.videoUrl) && douyinCookies) return true;
    return false;
}

function updateBiliHint(forceShow = false) {
    const value = byId('videoUrl').value.trim();
    // 切到文件类来源时链接框只是藏起来、值还在，不判这一条会给字幕导入弹 B 站凭据提示
    const hasUrl = !fileSourceSelected();
    const isBili = hasUrl && isBilibiliUrl(value);
    const isDouyin = hasUrl && isDouyinUrl(value);
    const isYouTube = hasUrl && isYouTubeUrl(value);
    const hint = byId('biliHint');
    const actions = byId('biliHintActions');
    const biliScanButton = byId('biliHintScanBtn');
    const biliManualButton = byId('biliHintManualBtn');
    // 兼容旧版缓存的 HTML：提示条元素缺失时静默跳过，不影响其他功能
    if (!hint || !actions || !biliScanButton || !biliManualButton) return;
    const douyinButton = byId('douyinLoginBtn');
    const douyinStatus = byId('douyinLoginStatus');
    const ytLoginButton = byId('youtubeHintLoginBtn');
    const ytImportButton = byId('youtubeHintImportBtn');
    if (douyinButton) douyinButton.hidden = true;
    if (ytLoginButton) ytLoginButton.hidden = true;
    if (ytImportButton) ytImportButton.hidden = true;
    if (douyinStatus) douyinStatus.textContent = '';
    if (forceShow || (isBili && !hasBiliCredentials() && !biliPromptDismissed)) {
        byId('biliHintTitle').textContent = '检测到 B 站链接';
        byId('biliHintDesc').textContent = '填写访问凭据可优先使用 AI 字幕，无需等待本地转写。';
        actions.hidden = false;
        biliScanButton.hidden = false;
        biliManualButton.hidden = false;
        hint.hidden = false;
    } else if (isYouTube && !youtubeSavedState.saved && !biliPromptDismissed) {
        byId('biliHintTitle').textContent = '检测到 YouTube 链接';
        byId('biliHintDesc').textContent = '先尝试直接解析；如果触发机器人验证或 403，可点击登录 YouTube 或导入 cookies.txt。';
        actions.hidden = false;
        biliScanButton.hidden = true;
        biliManualButton.hidden = true;
        if (ytLoginButton) ytLoginButton.hidden = false;
        if (ytImportButton) ytImportButton.hidden = false;
        hint.hidden = false;
    } else if (forceShow || (isDouyin && !biliPromptDismissed)) {
        byId('biliHintTitle').textContent = '检测到抖音链接';
        byId('biliHintDesc').textContent = '先尝试直接解析；如果需要验证，可在本机浏览器完成后重试。';
        actions.hidden = false;
        biliScanButton.hidden = true;
        biliManualButton.hidden = true;
        if (douyinButton) douyinButton.hidden = false;
        hint.hidden = false;
    } else {
        hint.hidden = true;
    }
}

function revealBiliCredentials() {
    updateBiliHint(true);
    const section = byId('credentialsSection');
    section.open = true;
    section.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    byId('sessdata').focus();
}

function revealYouTubeCredentials() {
    const section = byId('youtubeCredentialsSection');
    if (!section) return;
    section.open = true;
    section.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    const input = byId('youtubeCookiesInput');
    if (input) input.focus();
}

function dismissBiliHint() {
    biliPromptDismissed = true;
    updateBiliHint();
}

// ---- B 站分 P 勾选面板 ----
// 多分 P 链接在提交前显式决定转写范围：**默认一个都不勾**，要用户主动勾。
// 42 P 的课误点「开始生成」就是几十小时的转写，代价远大于多点几下。
// 只有链接里已经表达过意图时才预勾（?p=N 勾该 P）。勾选结果总是随请求下发
// bilibili_pages（全选也下发），否则「URL 带 ?p=N + 勾了全部」会落回只转该 P。
// 预览是尽力而为：接口失败就藏面板，提交行为退回原来的 URL 规则。
let biliPagesDebounce = null;
let biliPagesToken = 0;
let biliPagesCurrent = null; // { url, payload }
const biliPagesCache = new Map();

function scheduleBiliPagesPreview() {
    window.clearTimeout(biliPagesDebounce);
    biliPagesDebounce = window.setTimeout(loadBiliPagesPanel, 500);
}

async function loadBiliPagesPanel() {
    const normalized = fileSourceSelected()
        ? null
        : normalizeVideoInput(byId('videoUrl').value);
    if (!normalized || !isBilibiliUrl(normalized)) {
        hideBiliPagesPanel();
        return;
    }
    if (biliPagesCurrent && biliPagesCurrent.url === normalized) return;
    if (!biliPagesCache.has(normalized)) {
        const token = ++biliPagesToken;
        const payload = await fetchBiliPages(normalized);
        if (token !== biliPagesToken) return;
        if (!payload) {
            hideBiliPagesPanel();
            return;
        }
        biliPagesCache.set(normalized, payload);
    }
    renderBiliPagesPanel(normalized, biliPagesCache.get(normalized));
}

async function fetchBiliPages(url) {
    const body = { video_url: url };
    const sessdata = byId('sessdata').value.trim();
    if (sessdata) {
        body.bilibili_cookie = {
            sessdata,
            bili_jct: byId('biliJct').value.trim(),
            buvid3: byId('buvid3').value.trim()
        };
    }
    try {
        const response = await fetch(`${API_BASE}/bili-pages`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body)
        });
        if (!response.ok) return null;
        return await response.json();
    } catch {
        return null;
    }
}

function renderBiliPagesPanel(url, payload) {
    const panel = byId('biliPagesPanel');
    const list = byId('biliPagesList');
    if (!panel || !list) return;
    if (!payload || !Array.isArray(payload.pages) || payload.pages.length <= 1) {
        hideBiliPagesPanel();
        return;
    }
    // 默认勾选优先级：上次任务显式勾选的分 P > 链接 ?p=N > 不勾。
    // 重新处理同一视频时沿用上次范围，不用重新勾一遍（后端按链接匹配返回）。
    const previousPages = Array.isArray(payload.previous_pages)
        ? payload.previous_pages.map(Number).filter(Number.isInteger)
        : [];
    const previousSet = new Set(previousPages);
    const pinned = urlPageParam(url);
    list.innerHTML = '';
    payload.pages.forEach((page) => {
        const item = document.createElement('label');
        item.className = 'bili-page-item';
        const checkbox = document.createElement('input');
        checkbox.type = 'checkbox';
        checkbox.value = String(page.page);
        checkbox.checked = previousSet.size
            ? previousSet.has(page.page)
            : page.page === pinned;
        checkbox.addEventListener('change', updateBiliPagesSummary);
        const index = document.createElement('span');
        index.className = 'bili-page-index';
        index.textContent = `P${page.page}`;
        const name = document.createElement('span');
        name.className = 'bili-page-name';
        name.textContent = page.part;
        name.title = page.part;
        item.append(checkbox, index, name);
        const duration = formatPageDuration(page.duration);
        if (duration) {
            const time = document.createElement('span');
            time.className = 'bili-page-duration';
            time.textContent = duration;
            item.append(time);
        }
        list.append(item);
    });
    biliPagesCurrent = { url, payload };
    panel.hidden = false;
    updateBiliPagesSummary();
}

function hideBiliPagesPanel() {
    const panel = byId('biliPagesPanel');
    if (panel) panel.hidden = true;
    biliPagesCurrent = null;
}

function setBiliPagesSelection(mode) {
    const boxes = byId('biliPagesList').querySelectorAll('input[type="checkbox"]');
    boxes.forEach((box) => {
        if (mode === 'invert') {
            box.checked = !box.checked;
        } else {
            box.checked = mode === 'all';
        }
    });
    updateBiliPagesSummary();
}

function updateBiliPagesSummary() {
    const panel = byId('biliPagesPanel');
    if (!panel || panel.hidden || !biliPagesCurrent) return;
    const durations = new Map(
        (biliPagesCurrent.payload.pages || []).map((page) => [
            Number(page.page),
            Number(page.duration) || 0,
        ])
    );
    const rows = Array.from(byId('biliPagesList').querySelectorAll('.bili-page-item'));
    let selected = 0;
    let selectedSeconds = 0;
    let totalSeconds = 0;
    rows.forEach((row) => {
        const box = row.querySelector('input[type="checkbox"]');
        const seconds = durations.get(Number(box.value)) || 0;
        totalSeconds += seconds;
        row.classList.toggle('is-checked', box.checked);
        if (box.checked) {
            selected += 1;
            selectedSeconds += seconds;
        }
    });
    const scope = selected === 0
        ? '未勾选任何分 P'
        : selected === rows.length
            ? `已全选，合计 ${formatPageDuration(totalSeconds) || '未知'}`
            : `已选 ${selected}/${rows.length} 个，合计 ${formatPageDuration(selectedSeconds) || '未知'}`;
    byId('biliPagesSummary').textContent = `共 ${rows.length} 个分 P · ${scope}`;
}

function biliPagesPanelVisible() {
    const panel = byId('biliPagesPanel');
    return Boolean(panel && !panel.hidden);
}

function checkedBiliPages() {
    return Array.from(byId('biliPagesList').querySelectorAll('input[type="checkbox"]:checked'))
        .map((box) => parseInt(box.value, 10))
        .filter((value) => Number.isFinite(value));
}

function urlPageParam(url) {
    try {
        const value = parseInt(new URL(url).searchParams.get('p'), 10);
        return Number.isFinite(value) && value > 0 ? value : 0;
    } catch {
        return 0;
    }
}

function formatPageDuration(seconds) {
    const total = Math.round(Number(seconds) || 0);
    if (total <= 0) return '';
    const h = Math.floor(total / 3600);
    const m = Math.floor((total % 3600) / 60);
    const s = total % 60;
    return h > 0
        ? `${h}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`
        : `${m}:${String(s).padStart(2, '0')}`;
}

let biliLoginTimer = null;
// 本机存过 B 站凭据的掩码（空串 = 没存过）。任务在后端会自己兜住这份，页面不需要一直持有
let biliSavedMask = '';

function initBiliLogin() {
    bindListener('biliLoginBtn', 'click', startBiliLogin);
    bindListener('biliRescanBtn', 'click', () => startBiliLogin({ force: true }));
    bindListener('biliLoginCancelBtn', 'click', cancelBiliLogin);
    bindListener('biliClearSavedBtn', 'click', clearSavedBiliCredentials);
}

async function startBiliLogin(options = {}) {
    if (biliLoginTimer) return;
    // 两个入口共用这个函数：按钮点击会把事件对象传进来，所以只认显式 force。
    const force = Boolean(options.force);
    if (force && !window.confirm(
        '将清除本机浏览器里的 B 站登录态和本机已保存的凭据，然后打开扫码窗口重新登录。继续吗？'
    )) return;
    if (force) {
        try {
            await fetch(`${API_BASE}/bili-credentials`, { method: 'DELETE' });
        } catch {
            // 清除失败也继续：新扫到的 cookie 会在本次页面里优先于本机旧凭据
        }
        await refreshBiliSavedState();
    }
    try {
        const response = await fetch(`${API_BASE}/bili-login/start`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ force })
        });
        const data = await readResponse(response, '启动扫码登录失败');
        if (!data.ok) {
            showToast(data.error || data.message || '启动失败', 'error');
            return;
        }
        if (data.state === 'ready' && data.cookies) {
            // 该浏览器配置已登录过：直接回填，无需等待弹窗
            fillBiliCredentials(
                data.cookies,
                force
                    ? '已重新导入 B 站凭据'
                    : '已恢复上次登录的 B 站账号；要换账号请点「重新扫码（换账号）」'
            );
            cancelBiliLogin();
            return;
        }
        byId('biliLoginStatus').textContent = data.message || '请在弹出的窗口中扫码登录';
        byId('biliLoginCancelBtn').hidden = false;
        byId('biliLoginBtn').disabled = true;
        biliLoginTimer = window.setInterval(pollBiliLogin, 2000);
        pollBiliLogin();
    } catch (error) {
        showToast(`启动失败：${error.message}`, 'error');
    }
}

function fillBiliCredentials(cookies, notice = 'B 站凭据已导入') {
    byId('sessdata').value = cookies.sessdata || '';
    byId('biliJct').value = cookies.bili_jct || '';
    byId('buvid3').value = cookies.buvid3 || '';
    const section = byId('credentialsSection');
    section.open = true;
    section.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    showToast(notice, 'success');
    updateBiliHint();
}

// 后端在扫码成功那一刻就把凭据加密存了本机（见 bili_login._mark_ready）；
// 这里只负责把"存过"显示出来，并让提示条不再劝已经存过的人去扫码
async function refreshBiliSavedState() {
    try {
        const response = await fetch(`${API_BASE}/bili-credentials`, { cache: 'no-store' });
        const data = await readResponse(response, '读取凭据状态失败');
        biliSavedMask = data.saved ? String(data.sessdata_masked || '已保存') : '';
    } catch {
        // 服务短暂不可达：不知道就当没存过，别把扫码这条路堵死
        biliSavedMask = '';
    }
    const line = byId('biliSavedState');
    line.hidden = !biliSavedMask;
    line.textContent = biliSavedMask
        ? `本机已存有凭据（SESSDATA ${biliSavedMask}），任务会自动使用；要换账号请点「重新扫码（换账号）」`
        : '';
    byId('biliClearSavedBtn').hidden = !biliSavedMask;
    updateBiliHint();
}

async function clearSavedBiliCredentials() {
    if (!window.confirm('清除后，本机保存的 B 站凭据会被删除；这次页面里填着的还能继续用。')) return;
    try {
        await fetch(`${API_BASE}/bili-credentials`, { method: 'DELETE' });
        showToast('已清除本机保存的凭据', 'success');
    } catch (error) {
        showToast(`清除失败：${error.message}`, 'error');
    }
    await refreshBiliSavedState();
}

async function pollBiliLogin() {
    try {
        const response = await fetch(`${API_BASE}/bili-login/status`, { cache: 'no-store' });
        const data = await readResponse(response, '读取登录状态失败');
        byId('biliLoginStatus').textContent = data.message || '';
        if (data.state === 'ready' && data.cookies) {
            stopBiliLoginPolling();
            fillBiliCredentials(data.cookies);
            await refreshBiliSavedState();
            if (data.save_error) {
                showToast(`凭据没能存进本机：${data.save_error}。这次页面里照样能用，下次要再扫一次`, 'error');
            }
            cancelBiliLogin();
        } else if (['failed', 'timeout'].includes(data.state)) {
            stopBiliLoginPolling();
            showToast(data.message || '导入失败', 'error');
        }
    } catch {
        // 瞬时失败不停止轮询，避免扫码成功后错过回填
        byId('biliLoginStatus').textContent = '状态读取失败，正在重试…';
    }
}

function stopBiliLoginPolling() {
    if (biliLoginTimer !== null) {
        window.clearInterval(biliLoginTimer);
        biliLoginTimer = null;
    }
    byId('biliLoginBtn').disabled = false;
    byId('biliLoginCancelBtn').hidden = true;
    byId('biliLoginStatus').textContent = '';
}

async function cancelBiliLogin() {
    stopBiliLoginPolling();
    try {
        await fetch(`${API_BASE}/bili-login/cancel`, { method: 'POST' });
    } catch {
        // 后端不可达时忽略，浏览器窗口由用户自行关闭
    }
}

async function startDouyinLogin() {
    if (douyinLoginTimer) return;
    const button = byId('douyinLoginBtn');
    const status = byId('douyinLoginStatus');
    button.disabled = true;
    status.textContent = '正在打开抖音浏览器…';
    try {
        const response = await fetch(`${API_BASE}/douyin-login/start`, { method: 'POST' });
        const data = await readResponse(response, '启动抖音浏览器失败');
        if (!data.ok) {
            status.textContent = data.error || data.message || '启动失败';
            button.disabled = false;
            return;
        }
        status.textContent = data.message || '请在弹出的浏览器中完成登录或验证';
        douyinLoginTimer = window.setInterval(pollDouyinLogin, 2000);
        pollDouyinLogin();
    } catch (error) {
        status.textContent = `启动失败：${error.message}`;
        button.disabled = false;
    }
}

async function pollDouyinLogin() {
    try {
        const response = await fetch(`${API_BASE}/douyin-login/status`, { cache: 'no-store' });
        const data = await readResponse(response, '读取抖音浏览器状态失败');
        byId('douyinLoginStatus').textContent = data.message || '';
        if (data.state === 'ready' && data.cookies) {
            douyinCookies = data.cookies;
            stopDouyinLoginPolling();
            showToast('抖音浏览器验证完成，下一次提交会携带本机登录态', 'success');
        } else if (['failed', 'timeout'].includes(data.state)) {
            stopDouyinLoginPolling();
        }
    } catch {
        byId('douyinLoginStatus').textContent = '状态读取失败，正在重试…';
    }
}

function stopDouyinLoginPolling() {
    if (douyinLoginTimer !== null) {
        window.clearInterval(douyinLoginTimer);
        douyinLoginTimer = null;
    }
    byId('douyinLoginBtn').disabled = false;
}

let youtubeLoginTimer = null;
let youtubeSavedState = { saved: false, cookie_count: 0, has_login_cookies: false, source: '' };

function initYouTubeLogin() {
    bindListener('youtubeLoginBtn', 'click', startYouTubeLogin);
    bindListener('youtubeReloginBtn', 'click', () => startYouTubeLogin({ force: true }));
    bindListener('youtubeLoginCancelBtn', 'click', cancelYouTubeLogin);
    bindListener('youtubeClearSavedBtn', 'click', clearSavedYouTubeCredentials);
    bindListener('youtubeCookieFileBtn', 'click', () => {
        const picker = byId('youtubeCookieFile');
        if (picker) picker.click();
    });
    bindListener('youtubeCookieFile', 'change', handleYouTubeCookieFilePicked);
    bindListener('youtubeSaveCookiesBtn', 'click', saveTypedYouTubeCookies);
}

async function refreshYouTubeSavedState() {
    try {
        const response = await fetch(`${API_BASE}/youtube-credentials`, { cache: 'no-store' });
        const data = await readResponse(response, '读取 YouTube 凭据状态失败');
        youtubeSavedState = {
            saved: Boolean(data.saved),
            cookie_count: Number(data.cookie_count || 0),
            has_login_cookies: Boolean(data.has_login_cookies),
            source: String(data.source || '')
        };
    } catch {
        youtubeSavedState = { saved: false, cookie_count: 0, has_login_cookies: false, source: '' };
    }
    const line = byId('youtubeSavedState');
    if (line) {
        line.hidden = !youtubeSavedState.saved;
        if (youtubeSavedState.saved) {
            const loginTag = youtubeSavedState.has_login_cookies
                ? '含完整登录态'
                : '未检测到完整的 YouTube 登录态（建议点「重新登录（换账号）」或登录后重新导出 cookies.txt）';
            const srcTag = youtubeSavedState.source === 'browser' ? '浏览器登录' : 'cookies.txt';
            line.textContent = `本机已加密保存 YouTube 凭据（${srcTag} · ${youtubeSavedState.cookie_count} 条 Cookie · ${loginTag}），任务会自动携带。`;
        } else {
            line.textContent = '';
        }
    }
    const clearBtn = byId('youtubeClearSavedBtn');
    if (clearBtn) clearBtn.hidden = !youtubeSavedState.saved;
    updateBiliHint();
}

async function startYouTubeLogin(options = {}) {
    if (youtubeLoginTimer) return;
    const force = Boolean(options.force);
    if (force && !window.confirm(
        '将清除独立浏览器里的 YouTube 登录态和本机已保存的 YouTube 凭据，然后打开新窗口重新登录。继续吗？'
    )) return;
    if (force) {
        try {
            await fetch(`${API_BASE}/youtube-credentials`, { method: 'DELETE' });
        } catch {
            // 清除失败也继续
        }
        await refreshYouTubeSavedState();
    }
    const section = byId('youtubeCredentialsSection');
    if (section) section.open = true;
    const statusEl = byId('youtubeLoginStatus');
    const loginBtn = byId('youtubeLoginBtn');
    const cancelBtn = byId('youtubeLoginCancelBtn');
    if (statusEl) statusEl.textContent = '正在打开浏览器窗口…';
    if (loginBtn) loginBtn.disabled = true;
    try {
        const response = await fetch(`${API_BASE}/youtube-login/start`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ force })
        });
        const data = await readResponse(response, '启动 YouTube 登录失败');
        if (!data.ok) {
            if (statusEl) statusEl.textContent = data.error || data.message || '启动失败';
            if (loginBtn) loginBtn.disabled = false;
            showToast(data.error || data.message || '启动失败', 'error');
            return;
        }
        if (data.state === 'ready') {
            stopYouTubeLoginPolling();
            await refreshYouTubeSavedState();
            if (data.save_error) {
                showToast(`YouTube 凭据保存失败：${data.save_error}`, 'error');
            } else {
                showToast(
                    force
                        ? '已重新导入 YouTube 登录态'
                        : '已恢复上次登录的 YouTube 账号；要换账号请点「重新登录（换账号）」',
                    'success'
                );
            }
            return;
        }
        if (statusEl) statusEl.textContent = data.message || '请在打开的窗口中登录 YouTube（Google 账号）';
        if (cancelBtn) cancelBtn.hidden = false;
        youtubeLoginTimer = window.setInterval(pollYouTubeLogin, 2000);
        pollYouTubeLogin();
    } catch (error) {
        if (statusEl) statusEl.textContent = `启动失败：${error.message}`;
        if (loginBtn) loginBtn.disabled = false;
        showToast(`启动失败：${error.message}`, 'error');
    }
}

async function pollYouTubeLogin() {
    const statusEl = byId('youtubeLoginStatus');
    try {
        const response = await fetch(`${API_BASE}/youtube-login/status`, { cache: 'no-store' });
        const data = await readResponse(response, '读取 YouTube 登录状态失败');
        if (statusEl) statusEl.textContent = data.message || '';
        if (data.state === 'ready') {
            stopYouTubeLoginPolling();
            await refreshYouTubeSavedState();
            if (data.save_error) {
                showToast(`YouTube 凭据保存失败：${data.save_error}`, 'error');
            } else {
                showToast('YouTube 登录成功，凭据已加密保存到本机（窗口已自动关闭）', 'success');
            }
        } else if (['failed', 'timeout'].includes(data.state)) {
            stopYouTubeLoginPolling();
            showToast(data.message || 'YouTube 登录未完成', 'error');
        }
    } catch {
        if (statusEl) statusEl.textContent = '状态读取失败，正在重试…';
    }
}

function stopYouTubeLoginPolling() {
    if (youtubeLoginTimer !== null) {
        window.clearInterval(youtubeLoginTimer);
        youtubeLoginTimer = null;
    }
    const loginBtn = byId('youtubeLoginBtn');
    const cancelBtn = byId('youtubeLoginCancelBtn');
    const statusEl = byId('youtubeLoginStatus');
    if (loginBtn) loginBtn.disabled = false;
    if (cancelBtn) cancelBtn.hidden = true;
    if (statusEl) statusEl.textContent = '';
}

async function cancelYouTubeLogin() {
    stopYouTubeLoginPolling();
    try {
        await fetch(`${API_BASE}/youtube-login/cancel`, { method: 'POST' });
    } catch {
        // 后端不可达时忽略
    }
}

async function handleYouTubeCookieFilePicked(event) {
    const input = event.target;
    const file = input && input.files && input.files[0];
    if (!file) return;
    try {
        const text = await file.text();
        await submitYouTubeCookiesTxt(text);
    } catch (error) {
        showToast(`读取文件失败：${error.message}`, 'error');
    } finally {
        input.value = '';
    }
}

async function saveTypedYouTubeCookies() {
    const input = byId('youtubeCookiesInput');
    const text = input ? input.value.trim() : '';
    if (!text) {
        showToast('请先粘贴 Netscape 格式的 cookies.txt 内容，或点击「选择 cookies.txt 文件」', 'error');
        return;
    }
    const ok = await submitYouTubeCookiesTxt(text);
    if (ok && input) input.value = '';
}

async function submitYouTubeCookiesTxt(cookiesTxt) {
    try {
        const response = await fetch(`${API_BASE}/youtube-credentials`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ cookies_txt: cookiesTxt })
        });
        const data = await readResponse(response, '保存 YouTube 凭据失败');
        await refreshYouTubeSavedState();
        showToast(
            data.has_login_cookies
                ? `YouTube cookies.txt 已加密保存到本机（共 ${data.cookie_count} 条 Cookie）`
                : `已保存 ${data.cookie_count} 条 Cookie，但未检测到登录态；如仍触发机器人验证请登录 YouTube 后重新导出`,
            data.has_login_cookies ? 'success' : 'error'
        );
        return true;
    } catch (error) {
        showToast(`保存失败：${error.message}`, 'error');
        return false;
    }
}

async function clearSavedYouTubeCredentials() {
    if (!window.confirm('清除后，本机保存的 YouTube 凭据会被删除。确定清除吗？')) return;
    try {
        await fetch(`${API_BASE}/youtube-credentials`, { method: 'DELETE' });
        showToast('已清除本机保存的 YouTube 凭据', 'success');
    } catch (error) {
        showToast(`清除失败：${error.message}`, 'error');
    }
    await refreshYouTubeSavedState();
}

function updateFileInfo() {
    const fileInfo = byId('fileInfo');
    if (!fileInfo) return;
    const file = byId('localFile').files[0];
    if (subtitleSourceSelected()) {
        fileInfo.textContent = file
            ? `${file.name} · ${formatBytes(file.size)}`
            : `支持 .srt / .vtt，单个文件不超过 ${maxSubtitleLabel}；导入后直接生成笔记，不再下载与转写`;
        return;
    }
    if (!fileSourceSelected()) {
        fileInfo.textContent = `支持 B 站/YouTube/抖音等视频链接与最大 ${maxUploadLabel} 的本地视频`;
        return;
    }
    fileInfo.textContent = file
        ? `${file.name} · ${formatBytes(file.size)}`
        : `支持常见视频格式，单个文件不超过 ${maxUploadLabel}；大文件在未启用截图时自动只保留音频`;
}

function screenshotMode() {
    const select = byId('screenshotMode');
    return select && SCREENSHOT_MODES.includes(select.value) ? select.value : 'off';
}

function toggleScreenshotSettings() {
    const mode = screenshotMode();
    // 仅转录整组已经藏掉了，这里不能再把字段翻出来
    const transcript = isTranscriptMode();
    const intervalField = byId('screenshotIntervalField');
    const qualityField = byId('screenshotQualityField');
    const attachField = byId('attachGalleryField');
    if (intervalField) intervalField.hidden = transcript || mode !== 'interval';
    if (qualityField) qualityField.hidden = transcript || mode !== 'locate';
    if (attachField) attachField.hidden = transcript || mode !== 'interval';
}

const WHISPER_MODEL_SIZES = {
    tiny: '~75MB',
    base: '~142MB',
    small: '~466MB',
    medium: '~1.5GB',
    'large-v3': '~3.1GB',
    turbo: '~1.6GB',
    'belle-turbo-zh': '~0.8GB',
    'paraformer-zh': '~0.5GB'
};

let whisperFallbackNotified = false;

function snapshotWhisperLabels() {
    Array.from(byId('whisperModel').options).forEach((option) => {
        option.dataset.baseLabel = option.textContent;
    });
}

function snapshotEmbeddingLabels() {
    Array.from(byId('embeddingModel').options).forEach((option) => {
        option.dataset.baseLabel = option.textContent;
    });
}

async function refreshWhisperModelHints() {
    try {
        const response = await fetch(`${API_BASE}/whisper-models`, { cache: 'no-store' });
        const data = await readResponse(response, '读取模型状态失败');
        const byIdMap = {};
        (data.models || []).forEach((model) => { byIdMap[model.id] = model; });
        Array.from(byId('whisperModel').options).forEach((option) => {
            const model = byIdMap[option.value];
            const baseLabel = option.dataset.baseLabel || option.textContent;
            if (!model) return;
            option.dataset.status = model.status || 'missing';
            const size = WHISPER_MODEL_SIZES[option.value] || '';
            if (model.status === 'cached') {
                option.textContent = `${baseLabel}（已缓存）`;
            } else if (model.status === 'incomplete') {
                option.textContent = `${baseLabel}（缓存不完整，将自动补全）`;
            } else {
                option.textContent = `${baseLabel}（未缓存，首次使用需下载${size}）`;
            }
        });
    } catch {
        // 后端不可达时保持默认文案
    }
}

function formatBytes(bytes) {
    if (!bytes) return '0 MB';
    return `${(bytes / 1024 / 1024).toFixed(bytes > 10 * 1024 * 1024 ? 0 : 1)} MB`;
}

// ---- 句向量模型（截图对齐用）----
// 轻量档随安装包内置；高级档按需下载，下载完自动切换生效，没装就继续用轻量档。
let embeddingPollTimer = null;

function embeddingModelId() {
    const select = byId('embeddingModel');
    return (select && select.value) || 'light';
}

async function refreshEmbeddingModelHints() {
    const select = byId('embeddingModel');
    const row = byId('embeddingDownloadRow');
    const hint = byId('embeddingDownloadHint');
    if (!select || !row) return;
    const chosen = embeddingModelId();
    try {
        const response = await fetch(
            `${API_BASE}/embedding-models?active=${encodeURIComponent(chosen)}`,
            { cache: 'no-store' }
        );
        const data = await readResponse(response, '读取句向量模型状态失败');
        Array.from(select.options).forEach((option) => {
            const model = (data.models || []).find((item) => item.id === option.value);
            const baseLabel = option.dataset.baseLabel || option.textContent;
            option.dataset.baseLabel = baseLabel;
            const installed = !model || model.installed !== false;
            option.dataset.installed = String(installed);
            const size = model && model.approx_mb ? `~${model.approx_mb}MB` : '';
            option.textContent = installed
                ? `${baseLabel}（已缓存）`
                : `${baseLabel}（未缓存，首次使用需下载${size}）`;
        });
        const quality = (data.models || []).find((model) => model.id === 'quality');
        const needsDownload = chosen === 'quality' && quality && !quality.installed;
        row.hidden = !needsDownload;
        if (needsDownload && hint) {
            hint.textContent = `高级模型约 ${quality.approx_mb}MB，下载完成后自动生效；没装时回退轻量档，不影响出笔记`;
        }
        if (chosen === 'quality' && quality && quality.installed) {
            row.hidden = true;
        }
    } catch {
        // 后端不可达时只按选择显示下载行，不阻塞设置面板
        row.hidden = chosen !== 'quality';
    }
}

async function downloadAdvancedEmbedding() {
    const button = byId('embeddingDownloadBtn');
    const hint = byId('embeddingDownloadHint');
    if (button) button.disabled = true;
    if (hint) hint.textContent = '正在连接下载源…';
    try {
        const response = await fetch(`${API_BASE}/embedding-models/download`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ model: 'quality' })
        });
        const data = await readResponse(response, '启动下载失败');
        if (data.state === 'completed') {
            if (hint) hint.textContent = '高级模型已在本机';
            await refreshEmbeddingModelHints();
            return;
        }
        pollEmbeddingDownload(data.job_id, hint);
    } catch (error) {
        if (hint) hint.textContent = `下载失败：${error.message}`;
        if (button) button.disabled = false;
    }
}

function pollEmbeddingDownload(jobId, hint) {
    if (embeddingPollTimer) window.clearInterval(embeddingPollTimer);
    if (!jobId) return;
    embeddingPollTimer = window.setInterval(async () => {
        try {
            const response = await fetch(
                `${API_BASE}/embedding-models/download/${encodeURIComponent(jobId)}`,
                { cache: 'no-store' }
            );
            const job = await readResponse(response, '读取下载进度失败');
            if (hint) {
                hint.textContent = job.total
                    ? `正在下载 ${formatBytes(job.downloaded)} / ${formatBytes(job.total)}`
                    : (job.message || '下载中…');
            }
            if (job.state === 'completed' || job.state === 'failed') {
                window.clearInterval(embeddingPollTimer);
                embeddingPollTimer = null;
                const button = byId('embeddingDownloadBtn');
                if (button) button.disabled = false;
                if (hint && job.state === 'completed') hint.textContent = '下载完成，已切换到高级模型';
                if (hint && job.state === 'failed') hint.textContent = job.message || '下载失败';
                await refreshEmbeddingModelHints();
                if (currentTaskId) enhanceNoteBlocks();
            }
        } catch {
            // 轮询失败不打断下载，等下一轮
        }
    }, 1500);
}

// ---- Whisper 模型手动导入（大模型下载慢/反复失败时的替代方案）----
// 约定：把该模型的权重文件放入 workspace/_model_cache/manual/{model}/，
// 后端实时扫描该目录，放入后自动识别为「已缓存」。
// 需要哪些文件、去哪个仓库下载由 /api/whisper-models/manual-folder 给出
// （词表文件名各仓库不统一，vocabulary.txt / vocabulary.json 都算数）。
const MANUAL_IMPORT_POLL_MS = 5000;
const MANUAL_IMPORT_POLL_MAX_TICKS = 24; // 约 2 分钟后停止轮询
let manualImportPollTimer = null;
let manualImportPollRemaining = 0;

function stopManualImportPolling() {
    if (manualImportPollTimer) {
        window.clearInterval(manualImportPollTimer);
        manualImportPollTimer = null;
    }
}

function startManualImportPolling(modelId) {
    stopManualImportPolling();
    manualImportPollRemaining = MANUAL_IMPORT_POLL_MAX_TICKS;
    manualImportPollTimer = window.setInterval(async () => {
        manualImportPollRemaining -= 1;
        if (isTaskActive || manualImportPollRemaining <= 0) {
            stopManualImportPolling();
            return;
        }
        await refreshWhisperModelHints();
        const option = byId('whisperModel').selectedOptions[0];
        if (option && option.value === modelId && option.dataset.status === 'cached') {
            stopManualImportPolling();
            showToast(`已识别手动导入的模型文件（${modelId}）`, 'success');
        }
    }, MANUAL_IMPORT_POLL_MS);
}

async function requestManualImportGuide(modelId, openFolder) {
    const response = await fetch(`${API_BASE}/whisper-models/manual-folder`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ model: modelId, open: openFolder })
    });
    return readResponse(response, '读取模型导入信息失败');
}

async function manualImportWhisperModel() {
    const option = byId('whisperModel').selectedOptions[0];
    if (!option) return;
    const modelId = option.value;
    const modelLabel = (option.dataset.baseLabel || option.textContent).split('（')[0];
    let guide;
    try {
        // 文件清单与仓库地址以后端为准：词表文件名各仓库不统一，turbo 系也不在 Systran 仓
        guide = await requestManualImportGuide(modelId, false);
    } catch (error) {
        showToast(error.message || '读取模型导入信息失败', 'error');
        return;
    }
    const guideSteps = guide.folders
        .map(
            (folder, index) =>
                `${index + 1}. ${folder.label}\n`
                + `    下载这些文件（不要改文件名）：${folder.files.join(' / ')}\n`
                + `    下载页：${folder.download_url}\n`
                + `    放入：${folder.path}`
        )
        .join('\n');
    const confirmed = window.confirm(
        `将为模型「${modelLabel}」打开手动导入文件夹。\n\n`
        + (guide.folders.length > 1 ? '这个模型由几个组件组成，逐个放好：\n' : '步骤：\n')
        + `${guideSteps}\n\n`
        + '文件就位后程序几秒内自动识别，下拉框会显示「已缓存」。\n\n'
        + '现在打开文件夹吗？'
    );
    if (!confirmed) return;
    try {
        const data = await requestManualImportGuide(modelId, true);
        if (data.opened) {
            showToast(`已打开导入文件夹：${data.open_path}`, 'success');
        } else {
            window.prompt('未能自动打开文件夹，请手动前往以下路径放入模型文件：', data.open_path);
        }
        startManualImportPolling(modelId);
    } catch (error) {
        showToast(error.message || '打开模型文件夹失败', 'error');
    }
}

// ---- 未缓存模型的提交弹窗：手动导入优先，也可在弹窗里自动下载 ----
// 以前只是 window.confirm 问一句"是否继续下载"，用户确认后任务在后台静默下载
// 几百 MB 到几 GB，进度条停在 38% 不动，分不清是在下载还是卡死；下载失败还会
// 顺着任务一起失败。现在把这一步提到提交之前，进度和失败都只影响这个弹窗。
let modelDialogModel = '';
let modelDialogStatus = 'missing';
let modelDialogResolve = null;
let modelDialogJobId = '';
let modelDialogPollTimer = null;
let modelDialogPollErrors = 0;

function showUncachedModelHint() {
    const option = byId('whisperModel').selectedOptions[0];
    if (!option || option.dataset.status === 'cached') return;
    const label = (option.dataset.baseLabel || option.textContent).split('（')[0];
    const size = WHISPER_MODEL_SIZES[option.value] || '';
    showToast(
        `「${label}」尚未完整下载${size ? `（约 ${size}）` : ''}；开始生成时可选择手动导入或自动下载`,
        'info'
    );
}

function promptModelDownload(modelId, status) {
    const option = byId('whisperModel').selectedOptions[0];
    if (!option) return Promise.resolve('cancel');
    const label = (option.dataset.baseLabel || option.textContent).split('（')[0];
    const size = WHISPER_MODEL_SIZES[modelId] || '';
    modelDialogModel = modelId;
    modelDialogStatus = status || 'missing';
    modelDialogJobId = '';
    byId('modelDownloadTitle').textContent = status === 'incomplete'
        ? '转写模型缓存不完整'
        : '转写模型尚未下载';
    byId('modelDownloadIntro').textContent = status === 'incomplete'
        ? `所选模型「${label}」的缓存不完整${size ? `（完整模型约 ${size}）` : ''}。`
            + '自动下载会补全缺失文件；也可以按「打开导入文件夹」的清单手动放好完整文件。'
        : `所选模型「${label}」还没有下载${size ? `（约 ${size}）` : ''}。`
            + '建议先手动导入：打开文件夹后按清单放入文件，程序几秒内自动识别。'
            + '也可以让程序自动下载，进度会显示在这里。';
    byId('modelDownloadSteps').hidden = true;
    byId('modelDownloadSteps').textContent = '';
    byId('modelDownloadProgressWrap').hidden = true;
    byId('modelDownloadBar').style.width = '0%';
    byId('modelDownloadProgressText').textContent = '';
    byId('modelDownloadError').hidden = true;
    byId('modelDownloadError').textContent = '';
    byId('modelManualBtn').disabled = false;
    byId('modelManualResumeBtn').hidden = true;
    byId('modelManualResumeBtn').disabled = false;
    byId('modelAutoBtn').disabled = false;
    byId('modelAutoBtn').textContent = '自动下载并继续';
    byId('modelCancelBtn').disabled = false;
    byId('modelCancelBtn').textContent = '取消';
    byId('modelDownloadModal').hidden = false;
    return new Promise((resolve) => {
        modelDialogResolve = resolve;
    });
}

function closeModelDownloadDialog(result) {
    stopModelDialogPolling();
    byId('modelDownloadModal').hidden = true;
    const resolve = modelDialogResolve;
    modelDialogResolve = null;
    if (resolve) resolve(result);
}

function modelDialogError(message) {
    const error = byId('modelDownloadError');
    error.textContent = message;
    error.hidden = false;
}

async function openModelImportFromDialog() {
    const modelId = modelDialogModel;
    if (!modelId) return;
    byId('modelDownloadError').hidden = true;
    const button = byId('modelManualBtn');
    button.disabled = true;
    try {
        const guide = await requestManualImportGuide(modelId, false);
        const steps = guide.folders
            .map(
                (folder, index) =>
                    `${index + 1}. ${folder.label}\n`
                    + `   文件：${folder.files.join(' / ')}\n`
                    + `   下载页：${folder.download_url}\n`
                    + `   放入：${folder.path}`
            )
            .join('\n\n');
        const block = byId('modelDownloadSteps');
        block.textContent = steps;
        block.hidden = false;
        const data = await requestManualImportGuide(modelId, true);
        if (!data.opened) {
            modelDialogError(`未能自动打开文件夹，请手动前往：${data.open_path}`);
        }
        byId('modelManualResumeBtn').hidden = false;
        startManualImportPolling(modelId);
    } catch (error) {
        modelDialogError(error.message || '读取模型导入信息失败');
    } finally {
        button.disabled = false;
    }
}

async function resumeAfterManualImport() {
    const button = byId('modelManualResumeBtn');
    button.disabled = true;
    try {
        await refreshWhisperModelHints();
        const option = byId('whisperModel').selectedOptions[0];
        if (
            option
            && option.value === modelDialogModel
            && option.dataset.status === 'cached'
        ) {
            closeModelDownloadDialog('ready');
            showToast('已识别到模型文件，继续生成', 'success');
            return;
        }
        modelDialogError(
            '还没有识别到完整模型文件。请确认文件名没有改、文件已放进上面列出的目录；'
            + '放好后程序会在几秒内自动刷新，也可以再点一次「已放好，继续生成」。'
        );
    } finally {
        button.disabled = false;
    }
}

async function startAutoModelDownload() {
    const modelId = modelDialogModel;
    if (!modelId || modelDialogJobId) return;
    byId('modelDownloadError').hidden = true;
    byId('modelDownloadSteps').hidden = true;
    byId('modelDownloadProgressWrap').hidden = false;
    byId('modelDownloadProgressText').textContent = '正在创建下载任务…';
    byId('modelDownloadBar').style.width = '0%';
    byId('modelAutoBtn').disabled = true;
    byId('modelAutoBtn').textContent = '正在下载…';
    byId('modelManualBtn').disabled = true;
    byId('modelManualResumeBtn').disabled = true;
    try {
        const response = await fetch(`${API_BASE}/whisper-models/download`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ model: modelId })
        });
        const job = await readResponse(response, '启动模型下载失败');
        if (job.state === 'completed') {
            await finishAutoModelDownload(job);
            return;
        }
        modelDialogJobId = job.job_id;
        applyModelDownloadProgress(job);
        modelDialogPollErrors = 0;
        modelDialogPollTimer = window.setInterval(pollModelDownloadJob, 800);
    } catch (error) {
        autoDownloadFailed(error.message || '启动模型下载失败');
    }
}

async function pollModelDownloadJob() {
    if (!modelDialogJobId) return;
    try {
        const response = await fetch(
            `${API_BASE}/whisper-models/download/${encodeURIComponent(modelDialogJobId)}`,
            { cache: 'no-store' }
        );
        const job = await readResponse(response, '读取下载进度失败');
        modelDialogPollErrors = 0;
        applyModelDownloadProgress(job);
        if (job.state === 'completed') {
            await finishAutoModelDownload(job);
        } else if (job.state === 'failed') {
            autoDownloadFailed(job.error || '自动下载失败');
        } else if (job.state === 'cancelled') {
            stopModelDialogPolling();
            closeModelDownloadDialog('cancel');
            showToast('模型下载已取消', 'info');
        }
    } catch (error) {
        modelDialogPollErrors += 1;
        if (modelDialogPollErrors >= 3) {
            autoDownloadFailed(error.message || '读取下载进度失败');
        }
    }
}

function applyModelDownloadProgress(job) {
    const total = Number(job.total) || 0;
    const downloaded = Number(job.downloaded) || 0;
    const bar = byId('modelDownloadBar');
    const label = byId('modelDownloadProgressText');
    if (total > 0) {
        bar.classList.remove('is-indeterminate');
        bar.style.width = `${Math.max(1, Math.min(100, Math.round(downloaded / total * 100)))}%`;
    } else if (job.state === 'downloading' || job.state === 'queued') {
        bar.classList.add('is-indeterminate');
    }
    if (job.state === 'queued') {
        label.textContent = '已加入下载队列，前面的下载完成后开始…';
        return;
    }
    if (!job.file) {
        label.textContent = job.message || '正在准备下载…';
        return;
    }
    const count = Number(job.file_count) || 0;
    const index = Number(job.file_index) || 0;
    const prefix = count > 1 ? `第 ${index}/${count} 个文件 · ` : '';
    label.textContent = total > 0
        ? `${prefix}${job.file} · ${formatBytes(downloaded)} / ${formatBytes(total)}`
        : `${prefix}${job.file} · 已下载 ${formatBytes(downloaded)}`;
}

async function finishAutoModelDownload(job) {
    stopModelDialogPolling();
    modelDialogJobId = '';
    byId('modelDownloadBar').classList.remove('is-indeterminate');
    byId('modelDownloadBar').style.width = '100%';
    byId('modelDownloadProgressText').textContent = job.warning
        ? `下载完成（${job.warning}）`
        : '下载完成，正在重新检查模型…';
    await refreshWhisperModelHints();
    const option = byId('whisperModel').selectedOptions[0];
    const status = option ? option.dataset.status : '';
    // paraformer 的标点模型失败只影响标点，asr+vad 齐了就能转写；后端会在 warning 里说明
    const usable = status === 'cached' || Boolean(job.warning && status === 'incomplete');
    if (option && option.value === modelDialogModel && usable) {
        closeModelDownloadDialog('ready');
        showToast(
            job.warning ? `模型已可用（${job.warning}），继续生成` : '模型已下载完成，继续生成笔记',
            'success'
        );
    } else {
        autoDownloadFailed('下载结束但模型状态还不是「已缓存」，请改用手动导入');
    }
}

function autoDownloadFailed(message) {
    stopModelDialogPolling();
    modelDialogJobId = '';
    byId('modelDownloadBar').classList.remove('is-indeterminate');
    modelDialogError(
        `${message}\n可点「手动导入（推荐）」按清单手动放好文件；网络恢复后也可以重试自动下载。`
    );
    byId('modelAutoBtn').disabled = false;
    byId('modelAutoBtn').textContent = '重试自动下载';
    byId('modelManualBtn').disabled = false;
    byId('modelManualResumeBtn').disabled = false;
    byId('modelCancelBtn').disabled = false;
}

function stopModelDialogPolling() {
    if (modelDialogPollTimer) {
        window.clearInterval(modelDialogPollTimer);
        modelDialogPollTimer = null;
    }
}

async function cancelModelDownloadDialog() {
    if (modelDialogJobId) {
        const jobId = modelDialogJobId;
        stopModelDialogPolling();
        modelDialogJobId = '';
        try {
            await fetch(
                `${API_BASE}/whisper-models/download/${encodeURIComponent(jobId)}/cancel`,
                { method: 'POST' }
            );
        } catch {
            // 服务不可达时下载进程也会在下一块检查到取消事件；这里不阻塞关闭弹窗
        }
        closeModelDownloadDialog('cancel');
        showToast('模型下载已取消', 'info');
        return;
    }
    closeModelDownloadDialog('cancel');
}

function normalizeScreenshotInterval() {
    // 三档互斥：只有「定时截图」需要间隔，其余两档下发 null，
    // 后端对应字段是 int | None——否则缺省会撞 422（见修改方案 第 10 节第 2 条）
    if (screenshotMode() !== 'interval') return null;
    const input = byId('screenshotInterval');
    const value = Math.min(300, Math.max(5, Number.parseInt(input.value, 10) || 30));
    input.value = String(value);
    return value;
}

async function startSummary(options = {}) {
    if (isSubmitting || isTaskActive || modelDialogResolve) {
        showToast('已有任务正在处理中', 'info');
        return;
    }
    flushPendingPrefs();   // 本次提交用的设置必须同步落盘，不能留在防抖里
    if (options.outputMode) setOutputMode(options.outputMode);

    const resumeTaskId = options.resumeCurrent ? currentTaskId : null;
    const retranscribe = Boolean(options.retranscribe);
    const selectedMode = document.querySelector('input[name="processingMode"]:checked')?.value || 'restart';
    const forceRestart = Boolean(options.forceRestart || (!resumeTaskId && selectedMode === 'restart'));
    const request = validateAndBuildRequestBase(resumeTaskId);
    if (!request) return;
    // 所选 Whisper 模型未完整缓存时，先弹窗决定手动导入还是自动下载。
    // 以下情况跳过：有可复用的转录且这次不从头跑（不用 Whisper）、明显走平台字幕的提交
    // （B 站已填凭据、抖音已验证）。没有 resumeTaskId 时哪怕模式选了“复用”也会走转写，
    // 所以不能只按 forceRestart 判断。
    if (
        (!resumeTaskId || forceRestart)
        && !taskWillLikelyUseSubtitles(request)
        && !currentAsrProvider()
    ) {
        let whisperOption = byId('whisperModel').selectedOptions[0];
        if (whisperOption && !whisperOption.dataset.status) {
            // 页面刚打开时状态还没回来：先刷新一次，别让“没查到状态”变成静默下载
            await refreshWhisperModelHints();
            whisperOption = byId('whisperModel').selectedOptions[0];
        }
        const status = whisperOption ? whisperOption.dataset.status : 'missing';
        const modelId = whisperOption ? whisperOption.value : '';
        if (
            whisperOption
            && status
            && status !== 'cached'
            && modelId
        ) {
            const decision = await promptModelDownload(modelId, status);
            if (decision !== 'ready') {
                showToast('已取消，任务未提交', 'info');
                return;
            }
        }
    }

    // B 站链接且未填写凭据时，询问是否先补充（AI 字幕需要登录态）
    if (
        !biliPromptDismissed
        && request.sourceType !== 'local'
        && isBilibiliUrl(request.videoUrl)
        && !hasBiliCredentials()
    ) {
        updateBiliHint(true);
        if (window.confirm('检测到 B 站链接。填写访问凭据可优先使用 AI 字幕（更快、更准确）。是否现在填写？')) {
            revealBiliCredentials();
            return;
        }
        biliPromptDismissed = true;
        updateBiliHint();
    }

    resetTaskView();
    const isFileSource = request.sourceType === 'local' || request.sourceType === 'subtitle';
    setSubmitting(true, isFileSource ? '正在上传' : '正在提交');

    try {
        const videoUrl = request.videoUrl;
        let uploadTaskId = null;

        if (isFileSource && !resumeTaskId) {
            addLog(request.sourceType === 'subtitle' ? '正在上传字幕文件' : '正在上传本地视频');
            // 仅转录不会走截图阶段，上传时就不必让后端保留视频轨；字幕导入没有媒体可截
            const wantScreenshots = request.sourceType !== 'subtitle'
                && !request.transcriptOnly && screenshotMode() !== 'off';
            const uploadResult = await uploadLocalFile(request.file, wantScreenshots);
            // 文件位置由 upload_task_id 的任务记录携带；video_url 只放网络链接
            uploadTaskId = uploadResult.task_id;
            addLog(`上传完成：${uploadResult.filename || request.file.name}`, 'success');
        }

        const config = buildSummarizeConfig(
            videoUrl, uploadTaskId, resumeTaskId, forceRestart, request.transcriptOnly,
            retranscribe
        );
        addLog(request.transcriptOnly
            ? '正在提交转写任务（只到字幕稿为止，不调用大模型）'
            : `正在提交总结任务 · ${request.modelConfig.name}`);
        const response = await fetch(`${API_BASE}/summarize`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(config)
        });
        const data = await readResponse(response, '提交任务失败');

        if (!data.task_id) throw new Error('后端未返回任务 ID');
        currentTaskId = data.task_id;
        setTranscriptTaskView(request.transcriptOnly);
        loadRecentTasks(true);
        if (data.reused_task_id) addLog(`已复用任务 ${data.reused_task_id} 的中间结果`, 'success');
        addLog(`任务已创建：${currentTaskId}`, 'success');
        setTaskActive(true);
        startElapsedTimer(0);
        setTaskState('processing', '处理中');
        setSubmitting(false, '处理中');
        schedulePoll(currentTaskId, 0);
    } catch (error) {
        if (resumeTaskId) currentTaskId = resumeTaskId;
        setSubmitting(false);
        failTask(error.message || '提交失败，请确认本地后端已启动');
    }
}

function validateAndBuildRequestBase(resumeTaskId = null) {
    const sourceType = byId('sourceType').value;
    const transcriptOnly = isTranscriptMode();
    const modelConfig = transcriptOnly ? null : getSelectedModelConfig();
    const apiKey = typedApiKey();

    // 仅转录路线不调用大模型：档案与 Key 都不是这条路的必要条件
    if (!transcriptOnly) {
        if (!modelConfig) return validationError('请选择有效的模型档案');
        if (!modelConfig.model) return validationError('请输入模型 ID');
        if (!modelConfig.baseUrl) return validationError('请输入 API Base URL');
        if (!apiKey && !hasReusableKey()) {
            return validationError(`请输入「${modelConfig.profileLabel}」的 API Key，或点「保存到本机」后复用`);
        }
    }

    if (sourceType === 'local' || sourceType === 'subtitle') {
        const isSubtitle = sourceType === 'subtitle';
        const file = byId('localFile').files[0];
        if (resumeTaskId) return { sourceType, file: null, videoUrl: '', modelConfig, transcriptOnly };
        if (!file) {
            return validationError(isSubtitle ? '请选择字幕文件（.srt / .vtt）' : '请选择本地视频文件');
        }
        if (file.size > (isSubtitle ? maxSubtitleBytes : maxUploadBytes)) {
            return validationError(`文件不能超过 ${isSubtitle ? maxSubtitleLabel : maxUploadLabel}`);
        }
        return { sourceType, file, videoUrl: '', modelConfig, transcriptOnly };
    }

    const videoUrl = normalizeVideoInput(byId('videoUrl').value);
    if (!videoUrl) return validationError('请输入有效链接，或包含 B 站链接 / BV 号的分享文本');
    byId('videoUrl').value = videoUrl;
    if (biliPagesPanelVisible() && !checkedBiliPages().length) {
        return validationError('请至少勾选一个分 P');
    }
    return { sourceType, file: null, videoUrl, modelConfig, transcriptOnly };
}

// 宽松识别：完整 http(s) 链接原样返回；否则从分享文本提取 B 站/抖音链接（可缺省 scheme），
// 或裸 BV/av 号补全为视频页 URL；无法识别返回 null。与后端 normalize_video_input 同语义。
function normalizeVideoInput(raw) {
    const value = (raw || '').trim();
    if (!value) return null;
    try {
        const parsed = new URL(value);
        if (parsed.protocol === 'http:' || parsed.protocol === 'https:') return value;
    } catch { /* 非完整链接，走下方提取 */ }
    const link = value.match(/(?:https?:\/\/)?(?:www\.|m\.|music\.|v\.)?(?:bilibili\.com|b23\.tv|douyin\.com|iesdouyin\.com|youtube\.com|youtu\.be)\/\S+/i);
    if (link) {
        const cleaned = link[0].replace(/[.,;:!?。，；：！？、）】」』”/]+$/, '');
        return cleaned.startsWith('http') ? cleaned : `https://${cleaned}`;
    }
    const bv = value.match(/BV[0-9A-Za-z]{10}/);
    if (bv) return `https://www.bilibili.com/video/${bv[0]}`;
    const av = value.match(/av(\d+)/i);
    if (av) return `https://www.bilibili.com/video/av${av[1]}`;
    return null;
}

function validationError(message) {
    showToast(message, 'error');
    return null;
}

function buildSummarizeConfig(
    videoUrl, uploadTaskId, resumeTaskId = null, forceRestart = false, transcriptOnly = false,
    retranscribe = false
) {
    const config = {
        video_url: videoUrl,
        prefer_subtitles: true,
        source_preference: byId('skipSubtitles').checked ? 'asr' : 'auto',
        whisper_model: byId('whisperModel').value,
        use_gpu: byId('useGpu').checked,
        processing_mode: forceRestart ? 'restart' : 'reuse'
    };
    const asrProvider = currentAsrProvider();
    if (asrProvider) {
        const typedAsrKey = byId('asrApiKey').value.trim();
        config.asr_config = {
            provider: asrProvider,
            base_url: currentAsrBaseUrl(),
            model: byId('asrModel').value.trim()
        };
        // Key 只在这次请求里出现，不进浏览器存储；留空则由后端取本机加密存的那份
        if (typedAsrKey) config.asr_config.api_key = typedAsrKey;
    }
    // 分 P 面板可见时显式下发勾选页码（全选也下发：显式指定优先于 URL ?p=N 规则）
    if (videoUrl && biliPagesPanelVisible()) {
        const pages = checkedBiliPages();
        if (pages.length) config.bilibili_pages = pages;
    }

    if (transcriptOnly) {
        // 这条路上根本没有大模型调用：llm_config 是后端模型的必填字段，给空对象即可，
        // 笔记风格、推理强度和截图字段都不下发
        config.output = 'transcript';
        config.llm_config = {};
    } else {
        const modelConfig = getSelectedModelConfig();
        const typedKey = typedApiKey();
        const llmConfig = {
            model_type: modelConfig.provider,
            base_url: modelConfig.baseUrl,
            model: modelConfig.model
        };
        if (typedKey) llmConfig.api_key = typedKey;
        const mode = screenshotMode();
        config.screenshot_mode = mode;
        config.screenshot_quality = byId('screenshotQuality').value || 'readable';
        config.screenshot_interval = normalizeScreenshotInterval();
        config.attach_gallery = mode === 'interval' && byId('attachGallery').checked;
        // 旧后端只认这个布尔值：三档时代继续下发，让没升级的后端至少还能按「有没有截图」走
        config.include_screenshots = mode !== 'off';
        config.summary_style = byId('summaryStyle').value;
        config.reasoning_effort = byId('reasoningEffort').value;
        config.llm_config = llmConfig;
    }

    // 平台字幕（B 站 AI 字幕 / 抖音）两条路都要靠凭据，与是否调用大模型无关
    const sessdata = byId('sessdata').value.trim();
    if (sessdata) {
        config.bilibili_cookie = {
            sessdata,
            bili_jct: byId('biliJct').value.trim(),
            buvid3: byId('buvid3').value.trim()
        };
    }
    if (douyinCookies) {
        config.douyin_cookie = douyinCookies;
    }
    if (uploadTaskId) config.upload_task_id = uploadTaskId;
    if (resumeTaskId && !forceRestart) config.resume_task_id = resumeTaskId;
    if (retranscribe) config.retranscribe = true;
    return config;
}

async function uploadLocalFile(file, includeScreenshots = false) {
    const formData = new FormData();
    formData.append('file', file);
    formData.append('include_screenshots', includeScreenshots ? '1' : '0');
    const response = await fetch(`${API_BASE}/upload`, { method: 'POST', body: formData });
    return readResponse(response, '上传失败');
}

function schedulePoll(taskId, delay = POLL_DELAY_MS) {
    stopPolling();
    pollTimer = window.setTimeout(() => pollTask(taskId), delay);
}

async function pollTask(taskId) {
    pollTimer = null;
    try {
        const response = await fetchWithTimeout(
            `${API_BASE}/task/${encodeURIComponent(taskId)}`,
            { cache: 'no-store' },
            POLL_TIMEOUT_MS
        );
        const task = await readResponse(response, '读取任务状态失败');
        pollErrorCount = 0;
        syncElapsedTimer(task.elapsed_seconds);
        byId('networkState').textContent = task.step === 6
            ? task.progress_message || '模型正在生成笔记'
            : '连接正常';
        byId('networkState').classList.remove('network-warning');

        updateProgress(task.progress);
        updateStep(task.step);
        renderTaskAdvisory(task.advisory);
        if (Array.isArray(task.logs) && task.logs.length) updateLogs(task.logs);
        maybeShowAsrModelAdvice(task);

        if (task.status === 'completed') {
            await completeTask(task.result, task.elapsed_seconds, task.download_name);
            return;
        }
        if (task.status === 'failed') {
            failTask(task.error || '后端未提供失败原因', task.elapsed_seconds);
            return;
        }
        if (task.status === 'cancelled') {
            markTaskCancelled(
                '任务已取消；已生成的中间文件仍保留在工作目录',
                task.elapsed_seconds
            );
            return;
        }
        schedulePoll(taskId);
    } catch (error) {
        pollErrorCount += 1;
        byId('networkState').textContent = `连接异常，重试 ${pollErrorCount}/${MAX_POLL_ERRORS}`;
        byId('networkState').classList.add('network-warning');
        addLog(`状态连接异常：${error.message}`, 'warning');

        if (pollErrorCount >= MAX_POLL_ERRORS) {
            failTask(`连续 ${MAX_POLL_ERRORS} 次无法读取任务状态。请确认本地后端仍在运行，然后重新提交。`);
            return;
        }
        schedulePoll(taskId, Math.min(POLL_DELAY_MS * pollErrorCount, 8000));
    }
}

function stopPolling() {
    if (pollTimer !== null) window.clearTimeout(pollTimer);
    pollTimer = null;
}

function resetElapsedTimer() {
    stopElapsedTimer(0);
    elapsedBaseSeconds = 0;
    elapsedSyncedAt = Date.now();
    renderElapsedTime(0);
}

function startElapsedTimer(initialSeconds = 0) {
    stopElapsedTimer(initialSeconds);
    elapsedBaseSeconds = Math.max(0, Number(initialSeconds) || 0);
    elapsedSyncedAt = Date.now();
    renderElapsedTime(elapsedBaseSeconds);
    elapsedTimer = window.setInterval(() => {
        const seconds = elapsedBaseSeconds + (Date.now() - elapsedSyncedAt) / 1000;
        renderElapsedTime(seconds);
    }, 500);
}

function syncElapsedTimer(rawSeconds) {
    const seconds = Number(rawSeconds);
    if (!Number.isFinite(seconds) || seconds < 0) return;
    elapsedBaseSeconds = seconds;
    elapsedSyncedAt = Date.now();
    renderElapsedTime(seconds);
}

function stopElapsedTimer(finalSeconds = null) {
    if (elapsedTimer !== null) window.clearInterval(elapsedTimer);
    elapsedTimer = null;
    if (finalSeconds !== null) syncElapsedTimer(finalSeconds);
}

function renderElapsedTime(rawSeconds) {
    const total = Math.max(0, Math.floor(Number(rawSeconds) || 0));
    const hours = Math.floor(total / 3600);
    const minutes = Math.floor((total % 3600) / 60);
    const seconds = total % 60;
    byId('elapsedTime').textContent = hours
        ? `${String(hours).padStart(2, '0')}:${String(minutes).padStart(2, '0')}:${String(seconds).padStart(2, '0')}`
        : `${String(minutes).padStart(2, '0')}:${String(seconds).padStart(2, '0')}`;
}

function resetTaskView() {
    stopPolling();
    resetElapsedTimer();
    setTaskActive(false);
    pollErrorCount = 0;
    whisperFallbackNotified = false;
    currentTaskId = null;
    currentMarkdown = '';
    currentHtml = '';
    currentDownloadName = '';
    setTranscriptTaskView(false);
    byId('progressArea').hidden = false;
    byId('resultArea').hidden = true;
    byId('taskError').hidden = true;
    byId('downloadMdBtn').disabled = true;
    byId('copyNoteBtn').disabled = true;
    byId('regenerateBtn').disabled = true;
    byId('outputNotice').hidden = true;
    byId('outputPath').textContent = '';
    byId('taskDirPath').textContent = '';
    renderTaskAdvisory(null);
    byId('networkState').textContent = '准备提交';
    byId('networkState').classList.remove('network-warning');
    clearLogs();
    updateProgress(0);
    updateStep(0);
    setTaskState('processing', '准备中');
}

// 结果区标题、复制按钮文案与进度步数都跟着"这一条是字幕稿还是笔记"变
function setTranscriptTaskView(on) {
    isTranscriptTask = Boolean(on);
    byId('progressArea').classList.toggle('transcript-mode', isTranscriptTask);
    byId('resultTitle').textContent = isTranscriptTask ? '字幕稿（带时间轴）' : '视频笔记';
    byId('copyNoteBtn').textContent = isTranscriptTask ? '复制字幕稿' : '复制笔记';
    byId('regenerateBtn').textContent = isTranscriptTask ? '基于字幕稿生成笔记' : '基于转录重新生成';
}

async function completeTask(result, elapsedSeconds = null, downloadName = '') {
    dismissAsrModelAdvice();
    stopPolling();
    currentDownloadName = typeof downloadName === 'string' ? downloadName.trim() : '';
    stopElapsedTimer(elapsedSeconds ?? result?.processing_seconds ?? null);
    if (!await showResult(result)) return;
    setTaskActive(false);
    updateProgress(100);
    updateStep(7);
    byId('regenerateBtn').disabled = false;
    setTaskState('completed', isTranscriptTask ? '转录完成' : '已完成');
    byId('networkState').textContent = '任务完成';
    addLog(isTranscriptTask ? '带时间轴字幕稿已生成' : '视频笔记已生成', 'success');
    setSubmitButton(false, isTranscriptTask ? '再次转写' : '再次生成');
    showToast(isTranscriptTask ? '字幕稿已生成' : '视频笔记已生成', 'success');
    loadRecentTasks(true);
    // 任务期间可能下载/补全了 Whisper 模型，自动纠正下拉框缓存状态，避免下次提交误弹确认
    refreshWhisperModelHints();
}

function failTask(message, elapsedSeconds = null) {
    dismissAsrModelAdvice();
    stopPolling();
    stopElapsedTimer(elapsedSeconds);
    setTaskActive(false);
    setTaskState('failed', '失败');
    byId('taskError').hidden = false;
    byId('taskErrorMessage').textContent = message;
    byId('networkState').textContent = '任务已停止';
    addLog(`任务失败：${message}`, 'error');
    setSubmitButton(false, '重新提交');
    showToast(message, 'error');
    loadRecentTasks(true);
    refreshWhisperModelHints();
}

async function cancelCurrentTask() {
    if (!currentTaskId || !isTaskActive || isCancelling) return;
    if (!window.confirm('取消当前任务？已生成的音频和转录文件会保留。')) return;

    isCancelling = true;
    const button = byId('cancelTaskBtn');
    button.disabled = true;
    button.textContent = '正在取消';
    let requestSent = false;
    try {
        const response = await fetch(`${API_BASE}/task/${encodeURIComponent(currentTaskId)}/cancel`, {
            method: 'POST'
        });
        const data = await readResponse(response, '取消任务失败');
        requestSent = true;
        if (data.status === 'cancelled') {
            markTaskCancelled(
                '任务已取消；已生成的中间文件仍保留在工作目录',
                data.elapsed_seconds
            );
        } else {
            setTaskState('processing', '取消中');
            byId('networkState').textContent = '等待当前步骤停止';
            addLog('取消请求已发送；任务已停止，后台的下载 / 转写线程会在当前这一段结束后退出', 'warning');
            showToast('取消请求已发送', 'info');
        }
    } catch (error) {
        showToast(`取消失败：${error.message}`, 'error');
        button.disabled = false;
    } finally {
        isCancelling = false;
        button.textContent = requestSent && isTaskActive ? '取消请求已发送' : '取消任务';
    }
}

function markTaskCancelled(message, elapsedSeconds = null) {
    dismissAsrModelAdvice();
    stopPolling();
    stopElapsedTimer(elapsedSeconds);
    setTaskActive(false);
    setTaskState('cancelled', '已取消');
    byId('taskError').hidden = true;
    byId('networkState').textContent = '任务已取消';
    addLog(message, 'warning');
    setSubmitButton(false, '重新开始');
    showToast('任务已取消', 'info');
    loadRecentTasks(true);
    refreshWhisperModelHints();
}

function setSubmitting(active, label = '开始生成') {
    isSubmitting = active;
    setSubmitButton(active, label);
    byId('retryBtn').disabled = active;
    byId('restartBtn').disabled = active;
    byId('regenerateBtn').disabled = active || !currentMarkdown;
    setSourceControlsDisabled(active || isTaskActive);
}

function setTaskActive(active) {
    isTaskActive = active;
    setSourceControlsDisabled(active || isSubmitting);
    byId('submitBtn').disabled = active || isSubmitting;
    const cancelButton = byId('cancelTaskBtn');
    cancelButton.hidden = !active;
    cancelButton.disabled = !active || isCancelling;
    cancelButton.textContent = '取消任务';
}

function setSourceControlsDisabled(disabled) {
    byId('sourceType').disabled = disabled;
    byId('videoUrl').disabled = disabled;
    byId('localFile').disabled = disabled;
    byId('summaryStyle').disabled = disabled;
    byId('reasoningEffort').disabled = disabled;
    document.querySelectorAll('input[name="processingMode"], input[name="outputMode"]').forEach((input) => {
        input.disabled = disabled;
    });
}

function setSubmitButton(loading, label) {
    const button = byId('submitBtn');
    button.disabled = loading || isTaskActive;
    button.classList.toggle('is-loading', loading);
    button.querySelector('.btn-text').textContent = label;
}

// 换来源就是一次全新任务：留着「再次生成 / 重新提交」会让人以为还在接着上一个跑，
// 而它其实会拿新链接从头开始（只是文案不对，行为没错）。
function resetSubmitLabel() {
    if (isSubmitting || isTaskActive) return;
    setSubmitButton(false, isTranscriptMode() ? '开始转写' : '开始生成');
}

function setTaskState(type, text) {
    const state = byId('taskState');
    state.className = `status-badge ${type}`;
    state.textContent = text;
}

function updateProgress(rawProgress) {
    const progress = Math.min(100, Math.max(0, Number(rawProgress) || 0));
    byId('progressFill').style.width = `${progress}%`;
    byId('progressPercent').textContent = `${Math.round(progress)}%`;
    const progressBar = document.querySelector('[role="progressbar"]');
    progressBar.setAttribute('aria-valuenow', String(Math.round(progress)));
}

function updateStep(rawStep) {
    const activeStep = Number(rawStep) || 0;
    document.querySelectorAll('.progress-steps .step').forEach((step, index) => {
        const number = index + 1;
        step.classList.toggle('completed', number < activeStep || activeStep > 6);
        step.classList.toggle('active', number === activeStep);
    });
    byId('progressArea').classList.toggle('llm-active', activeStep === 6 && isTaskActive);
}

function renderTaskAdvisory(message) {
    const advisory = byId('taskAdvisory');
    advisory.textContent = typeof message === 'string' ? message : '';
    advisory.hidden = !advisory.textContent;
}

let asrAdviceKey = '';

function maybeShowAsrModelAdvice(task) {
    const advice = task && task.model_advice;
    if (!advice || advice.kind !== 'asr_model') return;
    if (!['queued', 'processing', 'cancelling'].includes(task.status)) return;
    const key = `${task.task_id || currentTaskId}:${advice.current_model}:${advice.duration}`;
    if (asrAdviceKey === key) return;
    asrAdviceKey = key;
    byId('asrAdviceBody').textContent = `${advice.message}\n\n`
        + '点下面的按钮会先停止这次 base 转写，并检查目标模型：'
        + '已缓存就直接用它重新转写；未缓存会打开模型弹窗，'
        + '装好后自动继续这次任务。右上角 × 会取消本次任务；'
        + '只想关闭提示请点「继续用 base」。';
    byId('asrAdviceModal').hidden = false;
}

function dismissAsrModelAdvice() {
    byId('asrAdviceModal').hidden = true;
}

function stopTaskForModelSwitch(message, elapsedSeconds = null) {
    stopPolling();
    stopElapsedTimer(elapsedSeconds);
    setTaskActive(false);
    setTaskState('cancelled', '已停止');
    byId('taskError').hidden = true;
    byId('networkState').textContent = message;
    addLog(message, 'warning');
    setSubmitButton(false, '重新开始');
    loadRecentTasks(true);
}

async function cancelActiveTaskAndWait() {
    if (!currentTaskId || !isTaskActive) {
        return { ok: true, status: 'inactive', task: null };
    }
    stopPolling();
    isCancelling = true;
    try {
        await fetch(
            `${API_BASE}/task/${encodeURIComponent(currentTaskId)}/cancel`,
            { method: 'POST' }
        );
        for (let tick = 0; tick < 40; tick += 1) {
            await new Promise((resolve) => window.setTimeout(resolve, 250));
            let task;
            try {
                const response = await fetch(
                    `${API_BASE}/task/${encodeURIComponent(currentTaskId)}`,
                    { cache: 'no-store' }
                );
                task = await readResponse(response, '读取任务状态失败');
            } catch {
                continue;
            }
            if (['cancelled', 'failed', 'completed'].includes(task.status)) {
                return { ok: true, status: task.status, task };
            }
        }
        schedulePoll(currentTaskId, 0);
        return { ok: false, status: 'timeout', task: null };
    } catch (error) {
        schedulePoll(currentTaskId, 0);
        return { ok: false, status: 'error', task: null, error };
    } finally {
        isCancelling = false;
    }
}

function cancelFailureMessage(result) {
    return result.status === 'timeout'
        ? '停止当前任务超时，请稍后再试'
        : `停止当前任务失败：${result.error?.message || '未知错误'}`;
}

async function cancelTaskForModelSwitch(label) {
    const result = await cancelActiveTaskAndWait();
    if (!result.ok) {
        showToast(cancelFailureMessage(result), 'error');
        return false;
    }
    if (result.status === 'inactive') return true;
    stopTaskForModelSwitch(
        result.status === 'cancelled'
            ? `已停止 base 转写，准备改用 ${label}`
            : `原任务已${result.status === 'completed' ? '完成' : '失败'}，准备改用 ${label}`,
        result.task.elapsed_seconds
    );
    return true;
}

async function closeAsrAdviceAndCancel() {
    dismissAsrModelAdvice();
    if (!currentTaskId || !isTaskActive) return;
    const result = await cancelActiveTaskAndWait();
    if (!result.ok) {
        showToast(cancelFailureMessage(result), 'error');
        return;
    }
    if (result.status === 'cancelled') {
        markTaskCancelled('已取消本次任务；可改用 paraformer / Belle 后重新生成');
        return;
    }
    // 取消晚了一步：让正常轮询把已完成/失败的结果渲染出来。
    schedulePoll(currentTaskId, 0);
    showToast(
        result.status === 'completed' ? '任务已在取消前完成' : '任务已失败',
        result.status === 'completed' ? 'info' : 'error'
    );
}

async function chooseAsrAdviceModel(modelId) {
    byId('asrAdviceModal').hidden = true;
    if (modelDialogResolve) {
        showToast('请先完成当前的模型弹窗', 'info');
        return;
    }
    const select = byId('whisperModel');
    select.value = modelId;
    select.dispatchEvent(new Event('change'));
    await refreshWhisperModelHints();
    const option = select.selectedOptions[0];
    const label = (option?.dataset.baseLabel || option?.textContent || modelId).split('（')[0];
    const cached = Boolean(option && option.dataset.status === 'cached');
    // 先停掉这次 base 任务；模型已缓存就直接用新模型重新转写，
    // 未缓存则打开现有模型弹窗，等模型就绪后自动继续。
    if (!await cancelTaskForModelSwitch(label)) return;
    if (!cached) {
        const status = option ? option.dataset.status : 'missing';
        const decision = await promptModelDownload(modelId, status);
        if (decision !== 'ready') {
            showToast(`${label} 未就绪；base 任务已停止，可稍后重新生成`, 'info');
            return;
        }
    }
    showToast(`已改用 ${label}，正在继续任务`, 'success');
    await startSummary({ resumeCurrent: true, retranscribe: true });
}

function clearLogs() {
    byId('logArea').replaceChildren(createLogEntry('等待任务开始'));
}

function addLog(message, type = 'info') {
    const logArea = byId('logArea');
    logArea.appendChild(createLogEntry(message, type, true));
    logArea.scrollTop = logArea.scrollHeight;
}

function updateLogs(logs) {
    const logArea = byId('logArea');
    logArea.replaceChildren(...logs.map((log) => createLogEntry(String(log))));
    logArea.scrollTop = logArea.scrollHeight;
    if (
        !whisperFallbackNotified
        && logs.some((log) => String(log).includes('已自动降级'))
    ) {
        whisperFallbackNotified = true;
        showToast('注意：所选 Whisper 模型未缓存或无法加载，已自动降级为已缓存的模型', 'info');
        // 降级说明本次实际使用了 base，顺手刷新下拉框状态
        refreshWhisperModelHints();
    }
}

function createLogEntry(message, type = 'info', includeTime = false) {
    const entry = document.createElement('div');
    entry.className = `log-entry ${type}`;
    entry.textContent = includeTime ? `[${new Date().toLocaleTimeString()}] ${message}` : message;
    return entry;
}

async function showResult(result) {
    if (!result || typeof result !== 'object') {
        failTask('任务完成，但后端未返回可用的结果');
        return false;
    }
    const transcript = result.output === 'transcript';
    setTranscriptTaskView(transcript);

    let markdown = result.markdown;
    if (transcript && typeof markdown !== 'string') {
        // 转录正文刻意不放进 result：它会被每 2 秒一次的轮询反复搬运并落盘，
        // 所以完成或从历史打开时现读磁盘上的 transcript.md
        try {
            markdown = await fetchTranscriptText();
        } catch (error) {
            failTask(error.message);
            return false;
        }
    }
    if (typeof markdown !== 'string') {
        failTask('任务完成，但后端未返回可用的 Markdown 内容');
        return false;
    }

    currentMarkdown = markdown;
    const content = byId('markdownContent');
    if (transcript) {
        currentHtml = '';
        renderTranscript(content, markdown);
    } else {
        currentHtml = replaceImagePaths(markdown);
        content.innerHTML = renderMarkdown(currentHtml);
    }
    byId('resultArea').hidden = false;
    refreshShotPanel().then(() => enhanceNoteBlocks());
    byId('downloadMdBtn').disabled = false;
    byId('copyNoteBtn').disabled = false;
    const outputDirectory = typeof result.output_directory === 'string'
        ? result.output_directory.trim()
        : '';
    const archivedPath = typeof result.archived_path === 'string'
        ? result.archived_path.trim()
        : '';
    // 主行放"该拿的那一份"。归档文件名带视频标题，任务目录是一串 UUID 加固定名的中间
    // 产物（notes.md / transcript.md）——把后者摆在主行，用户会以为产物就叫 transcript.md
    // （群测原话），而下载和归档早就按标题命名了。
    const primaryPath = archivedPath || outputDirectory;
    byId('outputPathLabel').textContent = archivedPath ? '已保存到' : '输出文件已保存在';
    byId('outputPath').textContent = primaryPath;
    byId('outputNotice').hidden = !primaryPath;
    byId('taskDirPath').textContent = outputDirectory;
    byId('taskDirNotice').hidden = !(archivedPath && outputDirectory);
    return true;
}

async function fetchTranscriptText() {
    if (!currentTaskId) throw new Error('没有可读取的转录任务');
    const response = await fetch(
        `${API_BASE}/task/${encodeURIComponent(currentTaskId)}/transcript?output_format=markdown`,
        { cache: 'no-store' }
    );
    const data = await readResponse(response, '读取字幕稿失败');
    if (typeof data.text !== 'string') throw new Error('后端未返回转录正文');
    return data.text;
}

// 一行一段字幕渲染成一行 DOM：时间轴单独成列，正文用 textContent 注入（不过 marked，
// 也没有 HTML 拼接），所以不需要再过一遍 DOMPurify。
function renderTranscript(content, text) {
    const rows = [];
    text.split(/\r?\n/).forEach((rawLine) => {
        const line = rawLine.trim();
        if (!line) return;
        const heading = line.match(/^#{1,6}\s+(.*)$/);
        if (heading) {
            const node = document.createElement('p');
            node.className = 'transcript-heading';
            node.textContent = heading[1];
            rows.push(node);
            return;
        }
        const timed = line.match(/^\[([^\]]+)\]\s*(.*)$/);
        if (!timed) {
            const node = document.createElement('p');
            node.className = 'transcript-plain';
            node.textContent = line;
            rows.push(node);
            return;
        }
        const row = document.createElement('div');
        row.className = 'transcript-line';
        const time = document.createElement('time');
        time.textContent = `[${timed[1]}]`;
        const body = document.createElement('span');
        body.textContent = timed[2];
        row.append(time, body);
        rows.push(row);
    });
    content.replaceChildren(...rows);
}

// 1.4.1 之前笔记里写的是 ./images/，磁盘上一直是 frames/；两种都要认，
// 否则历史任务重新打开时截图照样显示不出来。
const NOTE_IMAGE_RE = /!\[([^\]]*)\]\(\.?\/?(?:frames|images)\/([^)]+)\)/g;
const SERVED_IMAGE_RE = new RegExp(
    `!\\[([^\\]]*)\\]\\((${API_BASE}/image/[^)]+)\\)`,
    'g'
);

function replaceImagePaths(markdown) {
    if (!currentTaskId) return markdown;
    return markdown.replace(
        NOTE_IMAGE_RE,
        `![$1](${API_BASE}/image/${encodeURIComponent(currentTaskId)}/$2)`
    );
}

// 数学片段（$...$ / $$...$$）先摘成纯字母数字占位符，marked + DOMPurify 之后再
// 回填 KaTeX 本地渲染结果：KaTeX 产物依赖 inline style 与 <math> 标签，过不了
// 下面的 sanitize 白名单，也不该过——它是本机从数学源码生成的可信输出。
// 行内公式的内容不允许以空白开头/结尾且不跨行，避免把两个独立的 $ 符号误认成一对。
const MATH_SEGMENT_RE = /\$\$([\s\S]+?)\$\$|\$([^\s$](?:[^$\n]*[^\s$])?)\$/g;
const MATH_PLACEHOLDER_RE = /MATHSEGZ(\d+)ZEND/g;

function extractMathSegments(markdown) {
    const segments = [];
    // 代码块（``` 围栏）内是字面文本：与后端公式归一化同一套约定，只处理偶数段
    const parts = markdown.split('```').map((part, index) => {
        if (index % 2 === 1) return part;
        return part.replace(MATH_SEGMENT_RE, (match, display, inline) => {
            segments.push({
                source: (display ?? inline ?? '').trim(),
                displayMode: display !== undefined,
            });
            return `MATHSEGZ${segments.length - 1}ZEND`;
        });
    });
    return { markdown: parts.join('```'), segments };
}

function restoreMathSegments(html, segments) {
    if (!segments.length) return html;
    return html.replace(MATH_PLACEHOLDER_RE, (match, indexText) => {
        const segment = segments[Number(indexText)];
        if (!segment) return match;
        const fallback = escapeHtml(
            segment.displayMode ? `$$${segment.source}$$` : `$${segment.source}$`
        );
        if (typeof katex === 'undefined') return fallback;
        try {
            return katex.renderToString(segment.source, {
                displayMode: segment.displayMode,
                throwOnError: false,
            });
        } catch {
            return fallback;
        }
    });
}

function renderMarkdownBase(markdown) {
    if (typeof marked === 'undefined' || typeof DOMPurify === 'undefined') {
        return `<pre>${escapeHtml(markdown)}</pre>`;
    }
    return DOMPurify.sanitize(marked.parse(markdown), {
        USE_PROFILES: { html: true },
        FORBID_TAGS: [
            'button', 'embed', 'form', 'iframe', 'input', 'math', 'object',
            'option', 'select', 'style', 'svg', 'textarea'
        ],
        FORBID_ATTR: ['style']
    });
}

// ---------------- 截图素材源面板（P2） ----------------

function shotStateLabel(state, source) {
    if (!state || state === 'off') return '未启用';
    if (state === 'pending') return '未下载';
    if (state === 'busy') return '下载中';
    if (state === 'paused') return '已暂停';
    if (state === 'error') return '素材源出错';
    if (!source) return '待设置';
    if (source.kind === 'file') return '本地视频';
    if (source.ready) return '已就绪';
    return '未下载';
}

async function refreshShotPanel() {
    const panel = byId('shotPanel');
    if (!panel || !currentTaskId) {
        if (panel) panel.hidden = true;
        return;
    }
    try {
        const response = await fetch(`${API_BASE}/task/${encodeURIComponent(currentTaskId)}/shots`);
        if (!response.ok) throw new Error('读取截图素材源失败');
        const data = await response.json();
        shotPanelTaskId = currentTaskId;
        shotPanelState = data;
        renderShotPanel(data);
    } catch (error) {
        shotPanelTaskId = '';
        panel.hidden = true;
    }
}

function renderShotPanel(payload) {
    const panel = byId('shotPanel');
    if (!panel) return;
    const shot = (payload && payload.shot) || {};
    const source = shot.source || {};
    // 旧后端不返回 shot.state，这里按 mode/source 兜底推导，避免徽标恒「未启用」
    const state = shot.state || (source.error
        ? 'error'
        : source.kind === 'file'
            ? 'ready'
            : source.kind === 'url'
                ? (source.downloaded && source.ready
                    ? 'ready'
                    : (source.paused
                        ? 'paused'
                        : (source.progress > 0 && source.progress < 100 ? 'busy' : 'pending')))
                : (shot.mode && shot.mode !== 'off' ? 'unset' : 'off'));
    panel.hidden = false;
    const badge = byId('shotStateBadge');
    if (badge) {
        badge.textContent = shotStateLabel(state, source);
        badge.dataset.state = state === 'error'
            ? 'error'
            : state === 'ready'
                ? 'ready'
                : state === 'busy' || state === 'paused'
                    ? 'busy'
                    : 'setup';
    }
    const detail = byId('shotSourceDetail');
    if (detail) {
        const pieces = [];
        const durationText = source.duration ? formatPageDuration(Number(source.duration)) : '';
        if (durationText) pieces.push(durationText);
        if (state === 'pending' && source.kind === 'url') {
            pieces.push('尚未下载，选好清晰度后点「重新下载」');
        } else if (state === 'paused' && source.kind === 'url') {
            const percent = Number(source.progress || 0);
            const downloaded = Number(source.downloaded_bytes || 0);
            const total = Number(source.total_bytes || 0);
            pieces.push(total
                ? `已暂停 ${percent}%（${formatBytes(downloaded)} / ${formatBytes(total)}）`
                : `已暂停 ${percent}%`);
            pieces.push('进度已保留，点「重新下载」或切回该档位继续');
        } else if (state === 'busy' && source.kind === 'url') {
            const percent = Number(source.progress || 0);
            const downloaded = Number(source.downloaded_bytes || 0);
            const total = Number(source.total_bytes || 0);
            pieces.push(total
                ? `下载中 ${percent}%（${formatBytes(downloaded)} / ${formatBytes(total)}）`
                : `下载中 ${percent}%`);
            if (source.paused) pieces.push('已暂停，进度已保留，点「重新下载」继续');
        } else if (source.kind === 'file') {
            const sizeText = shot.media_size ? formatBytes(shot.media_size) : '';
            if (sizeText) pieces.push(sizeText);
            pieces.push(source.name ? `本地：${source.name}` : '本地视频');
        } else if (source.kind === 'url') {
            const sizeText = shot.media_size ? formatBytes(shot.media_size) : '';
            if (sizeText) pieces.push(sizeText);
            const targetHeights = { preview: 360, readable: 720, sharp: 1080 };
            const target = targetHeights[shot.quality] || 0;
            if (source.width && source.height) {
                pieces.push(`${source.width}×${source.height}`);
                if (target && Number(source.height) < target) {
                    pieces.push(`源最高仅 ${source.height}P`);
                }
            }
            pieces.push('从原视频地址获取');
        } else if (!source.kind) {
            pieces.push('任务未生成截图，可上传本地视频或改从地址获取');
        }
        if (shot.error || source.error) pieces.push(shot.error || source.error);
        detail.textContent = pieces.join(' · ');
        const warningEl = byId('shotSourceWarning');
        if (warningEl) {
            const warning = source.warning || '';
            warningEl.hidden = !warning;
            warningEl.textContent = warning;
        }
    }
    const select = byId('shotQualitySelect');
    if (select) {
        select.value = shot.quality || 'readable';
        // 下载中可以切档：后端会先暂停当前下载并保留进度，切回来续传
        select.disabled = source.kind === 'file';
    }
    const pauseBtn = byId('shotPauseBtn');
    if (pauseBtn) {
        pauseBtn.hidden = state !== 'busy';
        pauseBtn.disabled = !currentTaskId;
    }
    const downloadBtn = byId('shotDownloadBtn');
    if (downloadBtn) {
        downloadBtn.disabled = state === 'busy' || !currentTaskId;
    }
    const revealBtn = byId('shotRevealBtn');
    if (revealBtn) {
        // 有实际文件才可定位：以 media_path 为准，不只认 ready
        revealBtn.disabled = !(payload && payload.media_path) || !currentTaskId;
    }
    if (state === 'busy' && !shotPanelPolling) {
        // 定位档生成后素材在后台自动下载：面板一进来就是「下载中」，续轮询到就绪
        pollShotPanelUntilSettled(240, 3000);
    }
}

// ---------------- P3 点行截图（块渲染 + 控件注入） ----------------
// 块序号来自后端 GET /blocks（唯一真源）。控件一律 document.createElement 注入，
// 不拼进 Markdown 字符串——DOMPurify 的白名单会丢掉 button/select/input。

let notesBlocksPayload = null;
let notesBlocksTaskId = '';
const blockOffsets = new Map();

function formatBlockTime(seconds) {
    const value = Math.max(0, Math.round(Number(seconds) || 0));
    return `${String(Math.floor(value / 60)).padStart(2, '0')}:${String(value % 60).padStart(2, '0')}`;
}

function notesLocateGatewayOpen() {
    const shot = (shotPanelState && shotPanelState.shot) || null;
    const mediaPath = shotPanelState && shotPanelState.media_path;
    return Boolean(shot && shot.mode === 'locate' && mediaPath);
}

async function fetchNotesBlocks(taskId) {
    const response = await fetch(
        `${API_BASE}/task/${encodeURIComponent(taskId)}/blocks?embedding=${encodeURIComponent(embeddingModelId())}`,
        { cache: 'no-store' }
    );
    return readResponse(response, '读取笔记块失败');
}

function truncateDisplayWidth(text, maxUnits) {
    // 汉字按 2 个单位算，八个汉字的长度约等于 16 个单位
    let units = 0;
    let out = '';
    for (const ch of String(text || '')) {
        const width = /[\u3400-\u9fff\uf900-\ufaff]/.test(ch) ? 2 : 1;
        if (units + width > maxUnits) return `${out}…`;
        units += width;
        out += ch;
    }
    return out;
}

function shotControlButton(text, title, onClick) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'note-shot-btn';
    button.textContent = text;
    button.title = title || text;
    button.addEventListener('click', (event) => {
        event.stopPropagation();
        onClick(button);
    });
    return button;
}

function buildBlockControls(block, fallbackStart) {
    const row = document.createElement('span');
    row.className = 'note-block-controls';
    // 只有图片行才显示「替换/换本地图/删除」；正文行即使挂了图也保持截图控件
    if (block.kind === 'image') {
        const fileMatch = String(block.text || '').match(/frames\/([^)\s]+)/);
        const fileName = fileMatch ? fileMatch[1] : '';
        // 图片行「换本地图」只替换这一张：记下文件名，上传时按文件精准替换
        block._replaceFile = fileName;
        if (fileName) {
            const label = document.createElement('span');
            label.className = 'note-shot-filename';
            label.textContent = truncateDisplayWidth(fileName, 16);
            label.title = fileName;
            row.appendChild(label);
        }
        row.appendChild(shotControlButton('换本地图', '用本地图片替换这张截图', () => pickBlockImage(block)));
        row.appendChild(shotControlButton('删除', '删掉这张截图', () => deleteBlockImage(block)));
        return row;
    }
    const aligned = typeof block.segment_start === 'number';
    // 没对齐的行优先用后端按「本节 [起点-终点]」内插出来的时间（segment_fallback），
    // 再退回到上一处对齐时间：老任务没有 fallback 字段时行为不变。
    const sectionTime = typeof block.segment_fallback === 'number'
        ? Number(block.segment_fallback)
        : null;
    const base = aligned
        ? Number(block.segment_start)
        : (sectionTime !== null ? sectionTime : fallbackStart);
    if (typeof base !== 'number') {
        const hint = document.createElement('span');
        hint.className = 'note-shot-hint';
        hint.textContent = '未对齐';
        row.appendChild(hint);
        return row;
    }
    block._baseSeconds = base;
    // inherited：这一行没有自己的时间戳，借用了上一处（标题带了区间时就是这一节的开头）
    const inherited = block.time_source === 'inherited' || !aligned;
    if (inherited) {
        const hint = document.createElement('span');
        hint.className = 'note-shot-hint';
        if (sectionTime !== null) {
            hint.textContent = `未对齐，按本节 ${formatBlockTime(base)} 截`;
            hint.title = '这一行没对齐到原话，时间按所在小节的时间段推算，可用 −/+ 微调';
        } else {
            hint.textContent = base > 0
                ? `沿用 ${formatBlockTime(base)}`
                : '按首帧 00:00';
            hint.title = '这一行没有自己的时间戳，沿用上一处；可用 −/+ 微调';
        }
        row.appendChild(hint);
    }
    let offset = blockOffsets.get(block.index) || 0;
    const timeLabel = document.createElement('span');
    timeLabel.className = 'note-shot-time';
    const paint = () => {
        const value = base + offset;
        timeLabel.textContent = offset
            ? `${formatBlockTime(value)} ${offset > 0 ? '+' : ''}${offset}s`
            : formatBlockTime(value);
    };
    paint();
    const shift = (delta) => {
        offset = Math.max(-600, Math.min(600, offset + delta));
        blockOffsets.set(block.index, offset);
        paint();
    };
    row.appendChild(shotControlButton('−', '提前 1 秒（Shift 10 秒）', () => shift(-eventShiftTarget())));
    row.appendChild(timeLabel);
    row.appendChild(shotControlButton('+', '延后 1 秒（Shift 10 秒）', () => shift(eventShiftTarget())));
    const camera = shotControlButton('📷', '截取这一行对应画面', () => insertShotAtBlock(block, false));
    row.appendChild(camera);
    const clipboardShot = shotControlButton('📋', '插入剪贴板里的截图（先 Win+Shift+S 截好）', () => insertClipboardShot(block));
    row.appendChild(clipboardShot);
    return row;
}

// Shift 按下时步长 10 秒；键盘状态与点击同帧，用全局记录最省事
let shotStepModifier = 1;
document.addEventListener('keydown', (event) => {
    if (event.key === 'Shift') shotStepModifier = 10;
});
document.addEventListener('keyup', (event) => {
    if (event.key === 'Shift') shotStepModifier = 1;
});
function eventShiftTarget() {
    return shotStepModifier;
}

function renderNotesWithBlocks(content, payload) {
    const blocks = (payload && payload.blocks) || [];
    if (!content || !blocks.length) return false;
    content.innerHTML = '';
    let index = 0;
    // 第一行（标题等）按视频第一帧截；后续未对齐行沿用上一处对齐时间
    let prevStart = 0;
    while (index < blocks.length) {
        if (blocks[index].kind === 'list_item') {
            // 连续的列表项必须一起渲染，否则每个 li 会被包成独立的 <ul>（D2：不劈断列表）
            const group = [];
            while (index < blocks.length && blocks[index].kind === 'list_item') {
                group.push(blocks[index]);
                index += 1;
            }
            const wrapper = document.createElement('div');
            wrapper.className = 'note-block-list';
            wrapper.innerHTML = renderMarkdown(
                replaceImagePaths(group.map((item) => item.text).join('\n'))
            );
            // 嵌套列表的 li 也按深度优先顺序出现在 querySelectorAll('li') 里，
            // 与后端 parse_blocks 的行顺序一致；数量对不上时也尽量挂上前 N 个，
            // 避免出现"完全没有悬停块"的行
            const items = wrapper.querySelectorAll('li');
            const count = Math.min(items.length, group.length);
            for (let position = 0; position < count; position += 1) {
                const block = group[position];
                const item = items[position];
                item.dataset.blockIndex = String(block.index);
                item.classList.add('note-block-item');
                item.appendChild(buildBlockControls(block, prevStart));
                if (typeof block.segment_start === 'number') prevStart = block.segment_start;
            }
            content.appendChild(wrapper);
            continue;
        }
        const block = blocks[index];
        index += 1;
        const shell = document.createElement('div');
        shell.className = 'note-block';
        shell.dataset.blockIndex = String(block.index);
        shell.innerHTML = renderMarkdown(replaceImagePaths(block.text));
        shell.appendChild(buildBlockControls(block, prevStart));
        if (typeof block.segment_start === 'number') prevStart = block.segment_start;
        content.appendChild(shell);
    }
    return true;
}

async function enhanceNoteBlocks() {
    if (!currentTaskId || isTranscriptTask || !notesLocateGatewayOpen()) return;
    try {
        const payload = await fetchNotesBlocks(currentTaskId);
        if (!payload || !payload.aligned) return;
        if (notesBlocksTaskId !== currentTaskId) {
            blockOffsets.clear();
            notesBlocksTaskId = currentTaskId;
        }
        notesBlocksPayload = payload;
        renderNotesWithBlocks(byId('markdownContent'), payload);
    } catch (error) {
        // 控件是增强项：读不到块清单就保持普通渲染
        console.warn('点行截图控件未启用：', error);
    }
}

async function refreshNotesAfterShot() {
    if (!currentTaskId) return;
    const payload = await fetchNotesBlocks(currentTaskId);
    notesBlocksPayload = payload;
    try {
        const response = await fetch(
            `${API_BASE}/task/${encodeURIComponent(currentTaskId)}/note`,
            { cache: 'no-store' }
        );
        const data = await readResponse(response, '读取笔记正文失败');
        if (typeof data.markdown === 'string') {
            currentMarkdown = data.markdown;
            currentHtml = replaceImagePaths(data.markdown);
        }
    } catch (error) {
        console.warn('重新读取笔记正文失败：', error);
    }
    renderNotesWithBlocks(byId('markdownContent'), payload);
    await refreshShotPanel();
}

async function insertShotAtBlock(block, replace) {
    if (!currentTaskId) return;
    const offset = blockOffsets.get(block.index) || 0;
    const base = typeof block._baseSeconds === 'number'
        ? block._baseSeconds
        : (typeof block.segment_start === 'number' ? Number(block.segment_start) : 0);
    try {
        const response = await fetch(
            `${API_BASE}/task/${encodeURIComponent(currentTaskId)}/shot`,
            {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    block_index: block.index,
                    offset_seconds: offset,
                    base_seconds: base,
                    replace_file: replace ? (block._replaceFile || null) : null
                })
            }
        );
        await readResponse(response, replace ? '替换截图失败' : '插入截图失败');
        showToast(replace ? '截图已替换' : '截图已插入', 'success');
        await refreshNotesAfterShot();
    } catch (error) {
        showToast(error.message, 'error');
    }
}

let pendingUploadBlock = null;

function pickBlockImage(block) {
    pendingUploadBlock = block;
    const input = byId('blockImageInput');
    if (!input) return;
    if (!input.dataset.bound) {
        input.dataset.bound = '1';
        input.addEventListener('change', async () => {
            const file = input.files && input.files[0];
            input.value = '';
            if (file) await uploadBlockImage(file);
        });
    }
    input.click();
}

async function uploadBlockImage(file) {
    const block = pendingUploadBlock;
    if (!block || !currentTaskId) return;
    const form = new FormData();
    form.append('file', file);
    form.append('block_index', String(block.index));
    if (block._replaceFile) form.append('target_file', block._replaceFile);
    try {
        const response = await fetch(
            `${API_BASE}/task/${encodeURIComponent(currentTaskId)}/shot/upload`,
            { method: 'POST', body: form }
        );
        await readResponse(response, '上传图片失败');
        showToast('截图已替换为本地图片', 'success');
        await refreshNotesAfterShot();
    } catch (error) {
        showToast(error.message, 'error');
    } finally {
        pendingUploadBlock = null;
    }
}

// 剪贴板截图：用户自己 PrtSc / Win+Shift+S，页面只负责把剪贴板里的图插进块
async function readClipboardImage() {
    try {
        if (!navigator.clipboard || !navigator.clipboard.read) return null;
        const items = await navigator.clipboard.read();
        for (const item of items) {
            const type = (item.types || []).find((value) => value.startsWith('image/'));
            if (!type) continue;
            const blob = await item.getType(type);
            if (blob && blob.size > 0) return blob;
        }
    } catch (error) {
        // 没授权 / 浏览器不支持：退回 Ctrl+V 粘贴事件，不打扰用户
        console.warn('读取剪贴板失败，改用 Ctrl+V：', error);
    }
    return null;
}

function waitForClipboardPaste(timeoutMs = 20000) {
    return new Promise((resolve) => {
        let done = false;
        const finish = (blob) => {
            if (done) return;
            done = true;
            document.removeEventListener('paste', onPaste, true);
            window.clearTimeout(timer);
            resolve(blob);
        };
        const onPaste = (event) => {
            const image = Array.from((event.clipboardData && event.clipboardData.items) || [])
                .filter((item) => item.kind === 'file' && String(item.type || '').startsWith('image/'))[0];
            if (!image) return;
            event.preventDefault();
            finish(image.getAsFile());
        };
        const timer = window.setTimeout(() => finish(null), timeoutMs);
        document.addEventListener('paste', onPaste, true);
    });
}

async function prepareClipboardImage(blob) {
    const maxWidth = 1600;
    try {
        const bitmap = await createImageBitmap(blob);
        const scale = Math.min(1, maxWidth / bitmap.width);
        if (scale >= 1 && blob.type === 'image/png' && blob.size <= 3 * 1024 * 1024) {
            bitmap.close();
            return new File([blob], 'clip.png', { type: 'image/png' });
        }
        const canvas = document.createElement('canvas');
        canvas.width = Math.max(1, Math.round(bitmap.width * scale));
        canvas.height = Math.max(1, Math.round(bitmap.height * scale));
        canvas.getContext('2d').drawImage(bitmap, 0, 0, canvas.width, canvas.height);
        bitmap.close();
        const out = await new Promise((resolve) => canvas.toBlob(resolve, 'image/jpeg', 0.9));
        if (!out) return new File([blob], 'clip.png', { type: 'image/png' });
        return new File([out], 'clip.jpg', { type: 'image/jpeg' });
    } catch (error) {
        const suffix = String(blob.type || '').includes('jpeg') ? '.jpg' : '.png';
        return new File([blob], `clip${suffix}`, { type: blob.type || 'image/png' });
    }
}

async function insertClipboardShot(block) {
    if (!currentTaskId || !block) return;
    let blob = await readClipboardImage();
    if (!blob) {
        showToast('剪贴板里没有图片：先按 Win+Shift+S 截一张，再按 Ctrl+V 粘贴', 'info');
        blob = await waitForClipboardPaste(25000);
    }
    if (!blob) {
        showToast('没有拿到截图，已取消', 'error');
        return;
    }
    try {
        const file = await prepareClipboardImage(blob);
        const form = new FormData();
        form.append('file', file);
        form.append('block_index', String(block.index));
        form.append('replace', 'false');
        const response = await fetch(
            `${API_BASE}/task/${encodeURIComponent(currentTaskId)}/shot/upload`,
            { method: 'POST', body: form }
        );
        await readResponse(response, '插入剪贴板截图失败');
        showToast('剪贴板截图已插入', 'success');
        await refreshNotesAfterShot();
    } catch (error) {
        showToast(error.message, 'error');
    }
}

async function deleteBlockImage(block) {
    if (!currentTaskId) return;
    const match = String(block.text || '').match(/frames\/([^)\s]+)/);
    const name = match ? match[1] : '';
    if (!name) return;
    try {
        const response = await fetch(
            `${API_BASE}/task/${encodeURIComponent(currentTaskId)}/shot/${encodeURIComponent(name)}`,
            { method: 'DELETE' }
        );
        await readResponse(response, '删除截图失败');
        showToast('截图已删除', 'success');
        await refreshNotesAfterShot();
    } catch (error) {
        showToast(error.message, 'error');
    }
}

async function revealShotFolder() {    if (!currentTaskId) return;
    const button = byId('shotRevealBtn');
    if (button) button.disabled = true;
    try {
        const response = await fetch(
            `${API_BASE}/task/${encodeURIComponent(currentTaskId)}/shots/reveal`,
            { method: 'POST' }
        );
        await readResponse(response, '打开文件夹失败');
    } catch (error) {
        showToast(error.message, 'error');
    } finally {
        if (button) button.disabled = false;
    }
}

function askTimelineMismatchConfirm(source) {
    return new Promise((resolve) => {
        const modal = byId('shotMismatchModal');
        if (!modal) {
            resolve(false);
            return;
        }
        const body = byId('shotMismatchBody');
        if (body) {
            body.textContent = `这次选的视频时长和当前笔记对不上（${formatPageDuration(Number(source.duration) || 0)}），可能不是同一条。继续会把截图配到不匹配的段落上。`;
        }
        const finish = (value) => {
            modal.hidden = true;
            resolve(value);
        };
        byId('shotMismatchContinueBtn').onclick = () => finish(true);
        byId('shotMismatchCancelBtn').onclick = () => finish(false);
        modal.hidden = false;
    });
}

async function downloadShotSource() {
    if (!currentTaskId) return;
    const quality = byId('shotQualitySelect').value;
    const button = byId('shotDownloadBtn');
    if (button) button.disabled = true;
    try {
        let response = await fetch(
            `${API_BASE}/task/${encodeURIComponent(currentTaskId)}/shots/source`,
            {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ url: '', quality })
            }
        );
        let data = null;
        if (response.status === 409) {
            const conflict = await response.json().catch(() => ({}));
            if (conflict.code !== 'timeline_mismatch') throw new Error(conflict.detail || '切换素材源失败');
            const confirmed = await askTimelineMismatchConfirm(conflict.source || {});
            if (!confirmed) return;
            response = await fetch(
                `${API_BASE}/task/${encodeURIComponent(currentTaskId)}/shots/source`,
                {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ url: '', quality, confirm: true })
                }
            );
        }
        if (!response.ok) {
            const error = await response.json().catch(() => ({}));
            throw new Error(error.detail || '切换素材源失败');
        }
        data = await response.json();
        shotPanelState = data;
        renderShotPanel(data);
        pollShotPanelUntilSettled(60, 5000);
    } catch (error) {
        showToast(error.message, 'error');
        if (button) button.disabled = false;
    }
}

async function uploadShotSource(file) {
    if (!currentTaskId) return;
    const quality = byId('shotQualitySelect').value || 'readable';
    const button = byId('shotUploadBtn');
    if (button) button.disabled = true;
    try {
        const form = new FormData();
        form.append('file', file);
        let response = await fetch(
            `${API_BASE}/task/${encodeURIComponent(currentTaskId)}/shots/source?quality=${encodeURIComponent(quality)}`,
            { method: 'POST', body: form }
        );
        if (response.status === 409) {
            const conflict = await response.json().catch(() => ({}));
            if (conflict.code !== 'timeline_mismatch') throw new Error(conflict.detail || '上传素材源失败');
            const confirmed = await askTimelineMismatchConfirm(conflict.source || {});
            if (!confirmed) return;
            form.append('confirm', 'true');
            response = await fetch(
                `${API_BASE}/task/${encodeURIComponent(currentTaskId)}/shots/source?quality=${encodeURIComponent(quality)}&confirm=true`,
                { method: 'POST', body: form }
            );
        }
        if (!response.ok) {
            const error = await response.json().catch(() => ({}));
            throw new Error(error.detail || '上传素材源失败');
        }
        const data = await response.json();
        shotPanelState = data;
        renderShotPanel(data);
        showToast(
            data.baseline_created
                ? '已上传本地视频；这是首次设置素材源，已把它记为时间轴基准'
                : '已上传本地视频作为截图素材源',
            'success'
        );
    } catch (error) {
        showToast(error.message, 'error');
    } finally {
        if (button) button.disabled = false;
    }
}

function pollShotPanelUntilSettled(maxTries = 60, delayMs = 5000) {
    if (shotPanelPolling) return;
    shotPanelPolling = true;
    let tries = 0;
    const tick = async () => {
        tries += 1;
        if (shotPanelTaskId !== currentTaskId) {
            shotPanelPolling = false;
            return;
        }
        try {
            const response = await fetch(`${API_BASE}/task/${encodeURIComponent(currentTaskId)}/shots`);
            if (!response.ok) {
                shotPanelPolling = false;
                return;
            }
            const data = await response.json();
            shotPanelState = data;
            renderShotPanel(data);
            const state = (data.shot && data.shot.state) || 'off';
            if (state === 'ready' || state === 'error' || state === 'paused') {
                shotPanelPolling = false;
                if (state === 'ready') enhanceNoteBlocks();
                return;
            }
        } catch (error) {
            // 忽略轮询错误，继续等下一次
        }
        if (tries < maxTries) {
            window.setTimeout(tick, delayMs);
        } else {
            shotPanelPolling = false;
        }
    };
    window.setTimeout(tick, delayMs);
}

async function changeShotQuality() {
    const quality = byId('shotQualitySelect').value;
    if (!currentTaskId || !shotPanelState) return;
    const source = shotPanelState.shot.source || {};
    if (source.kind !== 'url') return;
    const state = (shotPanelState.shot && shotPanelState.shot.state) || '';
    if (state === 'busy') {
        // 暂停是安全的：半截文件保留，切回该档位会从断点续传
        const confirmed = window.confirm(
            '切换清晰度会暂停当前下载（已下载的进度会保留，切回这个清晰度时会继续下载）。确定切换吗？'
        );
        if (!confirmed) {
            byId('shotQualitySelect').value = shotPanelState.shot.quality || 'readable';
            return;
        }
    }
    try {
        const response = await fetch(
            `${API_BASE}/task/${encodeURIComponent(currentTaskId)}/shots/quality`,
            {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ quality })
            }
        );
        await readResponse(response, '切换清晰度失败');
        await refreshShotPanel();
        pollShotPanelUntilSettled(240, 3000);
    } catch (error) {
        showToast(error.message, 'error');
    }
}

async function pauseShotDownload() {
    if (!currentTaskId) return;
    try {
        const response = await fetch(
            `${API_BASE}/task/${encodeURIComponent(currentTaskId)}/shots/pause`,
            { method: 'POST' }
        );
        await readResponse(response, '暂停下载失败');
        await refreshShotPanel();
        showToast('已暂停下载，进度已保留', 'success');
    } catch (error) {
        showToast(error.message, 'error');
    }
}

async function cleanupShotPreviews() {
    if (!currentTaskId) return;
    const shot = (shotPanelState && shotPanelState.shot) || {};
    const oldFiles = Array.isArray(shot.old_files) ? shot.old_files : [];
    if (!oldFiles.length) {
        showToast('没有需要清理的旧预览文件', 'success');
        return;
    }
    const kept = shotPanelState.media_path ? `，保留当前素材源 ${shotPanelState.media_path}` : '';
    if (!window.confirm(`将删除 ${oldFiles.length} 个旧预览文件${kept}（不影响已插入的截图）？`)) {
        return;
    }
    try {
        const response = await fetch(
            `${API_BASE}/task/${encodeURIComponent(currentTaskId)}/shots/old`,
            { method: 'DELETE' }
        );
        const data = await readResponse(response, '清理旧预览失败');
        const removed = Number(data.count ?? (Array.isArray(data.removed) ? data.removed.length : 0));
        showToast(removed ? `已清理 ${removed} 个旧预览文件` : '没有需要清理的旧预览文件', 'success');
        await refreshShotPanel();
    } catch (error) {
        showToast(error.message, 'error');
    }
}

function renderMarkdown(markdown) {
    const { markdown: protectedMarkdown, segments } = extractMathSegments(markdown);
    return restoreMathSegments(renderMarkdownBase(protectedMarkdown), segments);
}

async function downloadSummary() {
    if (isDownloading || !currentMarkdown) return;
    const format = byId('formatSelect').value;
    if (format === 'png') {
        await exportSummaryImage();
        return;
    }
    if (format === 'markdown') {
        await downloadMarkdownFile();
        return;
    }
    if (format === 'docx') {
        await downloadDocxFile('note');
        return;
    }
    if (format === 'docx-gongwen') {
        await downloadDocxFile('gongwen');
        return;
    }
    if (format === 'srt') {
        await downloadSrtFile();
        return;
    }

    let htmlSource = currentHtml || currentMarkdown;
    if (format === 'html' && htmlSource.includes(`${API_BASE}/image/`)) {
        setDownloading(true);
        showToast('正在把截图嵌入 HTML，请稍候', 'info');
        try {
            htmlSource = await inlineServedImages(htmlSource);
        } finally {
            setDownloading(false);
        }
    }

    const formats = {
        html: { content: convertToHtml(htmlSource), extension: '.html', mime: 'text/html' },
        json: { content: convertToJson(currentMarkdown), extension: '.json', mime: 'application/json' },
        txt: { content: stripMarkdown(currentMarkdown), extension: '.txt', mime: 'text/plain' }
    };
    const selected = formats[format] || { content: currentMarkdown, extension: '.md', mime: 'text/markdown' };
    triggerBlobDownload(
        new Blob([selected.content], { type: selected.mime }),
        selected.extension,
        noteFileName(selected.extension)
    );
    showToast('下载已开始', 'success');
}

function toggleImageLayout() {
    const format = byId('formatSelect').value;
    byId('imageLayoutSelect').hidden = format !== 'png';
}

async function copyFullNote() {
    if (!currentMarkdown) return validationError('没有可复制的笔记');
    await copyTextToClipboard(currentMarkdown, '完整笔记已复制');
}

function copyTextFallback(value) {
    const textarea = document.createElement('textarea');
    textarea.value = value;
    textarea.setAttribute('readonly', '');
    textarea.className = 'clipboard-fallback';
    document.body.appendChild(textarea);
    textarea.select();
    const copied = document.execCommand('copy');
    textarea.remove();
    if (!copied) throw new Error('浏览器未授予剪贴板权限');
}

async function exportSummaryImage() {
    if (typeof html2canvas === 'undefined') {
        showToast('图片导出组件未加载，请刷新页面后重试', 'error');
        return;
    }
    setDownloading(true);
    const stage = document.createElement('div');
    stage.className = 'image-export-stage';
    const sheet = document.createElement('article');
    sheet.className = 'image-export-sheet';
    sheet.innerHTML = renderMarkdown(currentHtml || currentMarkdown);
    stage.append(sheet);
    document.body.append(stage);
    try {
        if (document.fonts?.ready) await document.fonts.ready;
        await waitForExportImages(sheet);
        const width = sheet.scrollWidth;
        const height = sheet.scrollHeight;
        const areaScale = Math.sqrt(40_000_000 / Math.max(1, width * height));
        const heightScale = 30_000 / Math.max(1, height);
        const scale = Math.min(2, areaScale, heightScale);
        if (scale < 0.75) {
            throw new Error('笔记内容过长，暂时无法稳定导出图片，请改用 HTML 或 Markdown');
        }
        const canvas = await html2canvas(sheet, {
            backgroundColor: '#ffffff',
            scale,
            useCORS: true,
            logging: false,
            width,
            height,
            windowWidth: width
        });
        const requestedLayout = byId('imageLayoutSelect').value;
        const paginate = requestedLayout === 'portrait' || canvas.height > 16_000;
        if (paginate) {
            if (requestedLayout === 'long') {
                showToast('笔记较长，已自动改为 3:4 分页图片', 'info');
            }
            await downloadCanvasPages(canvas);
        } else {
            triggerBlobDownload(await canvasToBlob(canvas), '.png', noteFileName('.png'));
        }
        showToast('图片导出已完成', 'success');
    } catch (error) {
        showToast(`图片导出失败：${error.message}`, 'error');
    } finally {
        stage.remove();
        setDownloading(false);
    }
}

async function waitForExportImages(root) {
    const images = Array.from(root.querySelectorAll('img'));
    await Promise.all(images.map((img) => {
        if (img.complete) return Promise.resolve();
        return new Promise((resolve) => {
            img.addEventListener('load', resolve, { once: true });
            img.addEventListener('error', resolve, { once: true });
            window.setTimeout(resolve, 5000);
        });
    }));
}

async function downloadCanvasPages(source) {
    const pageHeight = Math.round(source.width * 4 / 3);
    const pagePadding = Math.max(32, Math.round(source.width * 0.055));
    const contentHeight = pageHeight - pagePadding * 2;
    const overlap = Math.max(24, Math.round(source.width * 0.025));
    const pageAdvance = contentHeight - overlap;
    const pages = source.height <= contentHeight
        ? 1
        : 1 + Math.ceil((source.height - contentHeight) / pageAdvance);
    for (let index = 0; index < pages; index += 1) {
        const page = document.createElement('canvas');
        page.width = source.width;
        page.height = pageHeight;
        const context = page.getContext('2d');
        context.fillStyle = '#ffffff';
        context.fillRect(0, 0, page.width, page.height);
        const sourceY = index * pageAdvance;
        const sliceHeight = Math.min(contentHeight, source.height - sourceY);
        context.drawImage(
            source,
            0,
            sourceY,
            source.width,
            sliceHeight,
            0,
            pagePadding,
            source.width,
            sliceHeight
        );
        const suffix = `-page-${String(index + 1).padStart(3, '0')}.png`;
        triggerBlobDownload(await canvasToBlob(page), suffix, noteFileName(suffix));
    }
}

function canvasToBlob(canvas) {
    return new Promise((resolve, reject) => {
        canvas.toBlob(
            (blob) => blob ? resolve(blob) : reject(new Error('无法生成 PNG 文件')),
            'image/png'
        );
    });
}

async function downloadMarkdownFile() {
    if (!currentTaskId) return validationError('没有可下载的任务');
    setDownloading(true);
    try {
        const response = await fetch(`${API_BASE}/download/${encodeURIComponent(currentTaskId)}`);
        if (!response.ok) throw new Error(await extractErrorMessage(response, '下载失败'));
        const filename = serverFilename(response);
        triggerBlobDownload(await response.blob(), '.md', filename || noteFileName('.md'));
        showToast(
            /\.zip$/i.test(filename) ? '笔记与截图已打包下载，解压后 .md 里才显示截图' : '下载已开始',
            'success'
        );
    } catch (error) {
        showToast(`下载失败：${error.message}`, 'error');
    } finally {
        setDownloading(false);
    }
}

// Word 由后端生成：.docx 是 zip 包，截图要嵌进包内；浏览器端没有现成的
// Markdown→docx 组件，前端只负责把后端给的文件落盘。
async function downloadDocxFile(style = 'note') {
    if (!currentTaskId) return validationError('没有可下载的任务');
    setDownloading(true);
    try {
        const response = await fetch(
            `${API_BASE}/download/${encodeURIComponent(currentTaskId)}?format=docx&style=${encodeURIComponent(style)}`,
            { cache: 'no-store' }
        );
        if (!response.ok) throw new Error(await extractErrorMessage(response, '生成 Word 文档失败'));
        const filename = serverFilename(response);
        triggerBlobDownload(await response.blob(), '.docx', filename || noteFileName('.docx'));
        showToast('Word 文档已生成，下载已开始', 'success');
    } catch (error) {
        showToast(`下载失败：${error.message}`, 'error');
    } finally {
        setDownloading(false);
    }
}

// SRT 的时间轴只有后端那份分段里才有毫秒精度（transcript.md 的时间戳是整秒），
// 所以和 Markdown 一样走服务端给正文，前端只落成文件。
async function downloadSrtFile() {    if (!currentTaskId) return validationError('没有可下载的任务');
    setDownloading(true);
    try {
        const response = await fetch(
            `${API_BASE}/task/${encodeURIComponent(currentTaskId)}/transcript?output_format=srt`,
            { cache: 'no-store' }
        );
        const data = await readResponse(response, '导出字幕失败');
        if (typeof data.text !== 'string') throw new Error('后端未返回字幕正文');
        triggerBlobDownload(
            new Blob([data.text], { type: 'application/x-subrip;charset=utf-8' }),
            '.srt',
            noteFileName('.srt')
        );
        showToast('下载已开始', 'success');
    } catch (error) {
        showToast(`下载失败：${error.message}`, 'error');
    } finally {
        setDownloading(false);
    }
}

// 单文件 HTML 里的 /api/image 引用只在服务运行时解析得到，离开本机就是坏图，
// 所以导出前把截图逐张取回成 data URI。取不到的（任务已删）保留原引用，不整单失败。
async function inlineServedImages(markdown) {
    const urls = [...new Set(Array.from(markdown.matchAll(SERVED_IMAGE_RE), (match) => match[2]))];
    if (!urls.length) return markdown;
    const inlined = await Promise.all(urls.map(imageDataUri));
    const byUrl = new Map(urls.map((url, index) => [url, inlined[index]]));
    return markdown.replace(
        SERVED_IMAGE_RE,
        (match, alt, url) => (byUrl.get(url) ? `![${alt}](${byUrl.get(url)})` : match)
    );
}

async function imageDataUri(url) {
    try {
        const response = await fetch(url, { cache: 'no-store' });
        if (!response.ok) return '';
        const blob = await response.blob();
        return await new Promise((resolve) => {
            const reader = new FileReader();
            reader.onload = () => resolve(String(reader.result));
            reader.onerror = () => resolve('');
            reader.readAsDataURL(blob);
        });
    } catch {
        return '';
    }
}

function serverFilename(response) {
    const header = response.headers.get('content-disposition') || '';
    const raw = header.match(/filename\*=UTF-8''([^;]+)/i)?.[1]
        ?? header.match(/filename="?([^";]+)"?/i)?.[1];
    if (!raw) return '';
    try {
        return decodeURIComponent(raw);
    } catch {
        return raw;
    }
}

function setDownloading(active) {
    isDownloading = active;
    const button = byId('downloadMdBtn');
    button.disabled = active;
    button.classList.toggle('is-loading', active);
    button.querySelector('.btn-text').textContent = active ? '准备下载' : '下载';
}

// 网页端自己拼的文件名（txt / html / json / png / docx）。后端清洗过分 P 与非法字符，
// 这里只负责拼上扩展名；没有下载名时返回空串，让 triggerBlobDownload 兜时间戳。
function noteFileName(extension) {
    return currentDownloadName ? `${currentDownloadName}${extension}` : '';
}

function triggerBlobDownload(blob, extension, filename) {
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = filename || `video_summary_${new Date().toISOString().slice(0, 19).replace(/:/g, '-')}${extension}`;
    document.body.appendChild(link);
    link.click();
    link.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 0);
}

function convertToHtml(markdown) {
    // 导出的单文件 html 不带 KaTeX 样式，公式保持 $ 原文（Typora/Obsidian 等可渲染）
    const body = renderMarkdownBase(markdown);
    return `<!DOCTYPE html><html lang="zh-CN"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>视频笔记</title></head><body><main>${body}</main></body></html>`;
}

function convertToJson(markdown) {
    return JSON.stringify({ summary: markdown, generated_at: new Date().toISOString(), format: 'markdown' }, null, 2);
}

function stripMarkdown(markdown) {
    return markdown.replace(/!\[[^\]]*\]\([^)]+\)/g, '').replace(/[#*`>|]/g, '').replace(/\[([^\]]+)\]\([^)]+\)/g, '$1').replace(/\n{3,}/g, '\n\n');
}

function escapeHtml(value) {
    const element = document.createElement('div');
    element.textContent = value;
    return element.innerHTML;
}

async function readResponse(response, fallbackMessage) {
    if (!response.ok) {
        const message = await extractErrorMessage(response, fallbackMessage);
        // 裸 5xx（连 detail 都取不到）是 1.4.2 那批悬案的同款症状：应答的可能根本
        // 不是本程序。自动补一次本机探测，把"端口被占/服务没答话"当场说清。
        if (response.status >= 500 && message.endsWith(`（HTTP ${response.status}）`)) {
            throw new Error(await probeLocalService(message));
        }
        throw new Error(message);
    }
    try {
        return await response.json();
    } catch {
        throw new Error('后端返回了无法解析的数据');
    }
}

async function fetchWithTimeout(url, options, timeoutMs) {
    const controller = new AbortController();
    const timeout = window.setTimeout(() => controller.abort(), timeoutMs);
    try {
        return await fetch(url, { ...options, signal: controller.signal });
    } catch (error) {
        if (error.name === 'AbortError') throw new Error('请求超时');
        throw error;
    } finally {
        window.clearTimeout(timeout);
    }
}

async function extractErrorMessage(response, fallbackMessage) {
    try {
        const data = await response.json();
        return data.detail || data.error || data.message || `${fallbackMessage}（HTTP ${response.status}）`;
    } catch {
        return `${fallbackMessage}（HTTP ${response.status}）`;
    }
}

let lastLocalProbeAt = 0;

async function probeLocalService(baseMessage) {
    const now = Date.now();
    if (now - lastLocalProbeAt < 8000) return baseMessage; // 轮询类调用别反复体检
    lastLocalProbeAt = now;
    const verdict = await probeHealth();
    return `${baseMessage}。自检：${verdict}`;
}

async function probeHealth() {
    try {
        const response = await fetchWithTimeout(`${API_BASE}/health`, {}, 2500);
        const data = await response.json().catch(() => null);
        if (data && data.service === 'VideoToNo') {
            return '本机服务在答话，但刚才那个 5xx 的响应体不是它发的 JSON，多半是后端内部崩了'
                + '（详情在 workspace\\_app.log；可点「本机自检」看完整报告）';
        }
        if (data) {
            return `这个端口的应答不是 VideoToNo（${JSON.stringify(data).slice(0, 80)}）`
                + '——端口被别的程序占着，托盘退出重开试试';
        }
        return '应答不是 JSON——端口八成被别的程序占了，托盘退出重开试试';
    } catch {
        return '本机服务没在答话——托盘可能已退出：右键托盘退出后重开，无效再重启电脑';
    }
}

async function runDiagnostics() {
    const button = byId('diagBtn');
    const report = byId('diagReport');
    button.disabled = true;
    button.textContent = '自检中…';
    report.hidden = false;
    report.textContent = '正在自检（本机端口 / 系统代理 / DNS / 直连对比，约几秒）…';
    try {
        const [healthVerdict, payload] = await Promise.all([
            probeHealth(),
            fetchWithTimeout(`${API_BASE}/diagnostics`, {}, 20000)
                .then((response) => readResponse(response, '自检请求失败'))
                .catch((error) => ({ ok: false, error: error.message })),
        ]);
        renderDiagnostics(report, payload, healthVerdict);
    } finally {
        button.disabled = false;
        button.textContent = '本机自检';
    }
}

function formatDiagnosticsText(payload, healthVerdict) {
    const lines = [];
    if (payload && payload.ok) {
        const checks = payload.checks || {};
        const service = checks.service || {};
        lines.push(`服务：VideoToNo v${service.version}（PID ${service.pid}，端口 ${service.port}，已运行 ${service.uptime_s} 秒）`);
        const loopback = checks.loopback_http || {};
        lines.push(`本机应答：${loopback.ok
            ? `HTTP ${loopback.status}，${loopback.is_ours ? '是本程序' : '不是本程序！'}`
            : `无应答（${loopback.error || '未知'}）`}`);
        const winsock = checks.winsock || {};
        lines.push(`Winsock：${winsock.ok ? `正常（试绑端口 ${winsock.port}）` : `异常（${winsock.error}）`}`);
        const proxy = checks.system_proxy || {};
        const registry = proxy.registry || {};
        lines.push(`系统代理：环境变量 ${proxy.env || '无'}；Windows 注册表 ${registry.available
            ? (registry.enabled
                ? `已启用 ${registry.server}${registry.listening === false ? '（那个端口上没有进程在听！）' : ''}`
                : '未启用')
            : '读不到'}`);
        Object.entries(checks.dns || {}).forEach(([host, entry]) => {
            lines.push(`DNS ${host}：${entry.ok ? entry.addresses.join(' / ') : `失败（${entry.error}）`}`);
        });
        const describe = (probe) => (probe && probe.ok ? `通（HTTP ${probe.status}）` : `不通（${(probe && probe.error) || '未知'}）`);
        const outbound = checks.outbound || {};
        lines.push(`直连 api.deepseek.com：${describe(outbound.direct)}`);
        lines.push(`走系统代理：${describe(outbound.with_system_proxy)}`);
        lines.push(`扫码登录可用调试端口：${checks.cdp_ports_free} 个`);
        (payload.hints || []).forEach((hint) => lines.push(`→ ${hint}`));
    } else {
        lines.push(`自检请求失败：${(payload && payload.error) || '未知原因'}`);
        lines.push(`本机探测：${healthVerdict}`);
    }
    return lines.join('\n');
}

function renderDiagnostics(report, payload, healthVerdict) {
    report.textContent = formatDiagnosticsText(payload, healthVerdict);
    const copy = document.createElement('button');
    copy.type = 'button';
    copy.className = 'button ghost compact-button';
    copy.textContent = '复制报告';
    copy.addEventListener('click', () => {
        copyTextToClipboard(report.textContent, '自检报告已复制');
    });
    report.appendChild(document.createElement('br'));
    report.appendChild(copy);
}

let updateOffer = null;
let updatePollTimer = null;
let updateJobState = 'idle';
let updateRestarting = false;

function stopUpdatePolling() {
    if (updatePollTimer) {
        window.clearTimeout(updatePollTimer);
        updatePollTimer = null;
    }
}

function formatUpdateSpeed(bps) {
    const value = Number(bps) || 0;
    if (value <= 0) return '';
    if (value >= 1024 * 1024) return `${(value / 1024 / 1024).toFixed(1)} MB/s`;
    return `${Math.max(1, Math.round(value / 1024))} KB/s`;
}

function openUpdateReleasePage() {
    const url = (updateOffer && updateOffer.release_url)
        || 'https://github.com/like-attract/video-to-note/releases/latest';
    window.open(url, '_blank', 'noopener');
}

function renderUpdateModal(offer, job = null) {
    const notes = offer.notes ? offer.notes.trim().slice(0, 320) : '';
    const canAuto = Boolean(offer.can_auto_update);
    const assetSize = offer.asset && offer.asset.size ? `（约 ${formatBytes(offer.asset.size)}）` : '';
    const stagedReady = Boolean(
        canAuto && offer.staged_version && offer.staged_version === offer.latest_version
    );
    const state = (job && job.state) || (stagedReady ? 'ready' : 'idle');
    updateJobState = state;

    let footerHint = '';
    if (canAuto) {
        footerHint = state === 'ready'
            ? '\n\n新版本安装包已下载并校验完成，点击「立即重启更新」即可原地替换并自动重启。'
            : `\n\n点击「立即更新」将在应用内下载${assetSize}并校验 SHA-256，完成后重启生效；数据与密钥保存在 workspace/ 中不会丢失。`;
    } else {
        const reason = offer.auto_update_reason || '点击按钮会打开 GitHub 发布页，下载压缩包解压后替换程序即可。';
        footerHint = `\n\n${reason}`;
    }

    byId('updateTitle').textContent = state === 'ready' ? '新版本已就绪' : '发现新版本';
    byId('updateBody').textContent = `发现新版本 ${offer.latest_version}（当前 v${offer.current_version}）。`
        + (notes ? `\n\n更新内容（节选）：\n${notes}` : '')
        + footerHint;

    const progressWrap = byId('updateProgressWrap');
    const bar = byId('updateProgressBar');
    const text = byId('updateProgressText');
    const errorBox = byId('updateError');
    const acceptBtn = byId('updateAcceptBtn');
    const releaseBtn = byId('updateOpenReleaseBtn');
    const ignoreBtn = byId('updateIgnoreBtn');
    const cancelBtn = byId('updateCancelBtn');

    errorBox.hidden = true;
    errorBox.textContent = '';

    const activeDownload = state === 'downloading' || state === 'verifying' || state === 'extracting';
    const busyRestart = state === 'applying' || state === 'restarting' || updateRestarting;

    if (activeDownload || state === 'ready' || busyRestart || (state === 'cancelled' && job && job.message)) {
        progressWrap.hidden = false;
        if (state === 'downloading') {
            const total = Number(job && job.total) || 0;
            const downloaded = Number(job && job.downloaded) || 0;
            if (total > 0) {
                const pct = Math.min(100, Math.round((downloaded / total) * 100));
                bar.classList.remove('is-indeterminate');
                bar.style.width = `${pct}%`;
                const speed = formatUpdateSpeed(job.speed_bps);
                text.textContent = `正在下载 ${job.asset_name || '更新包'}：${formatBytes(downloaded)} / ${formatBytes(total)}（${pct}%）`
                    + (speed ? ` · ${speed}` : '');
            } else {
                bar.classList.add('is-indeterminate');
                text.textContent = (job && job.message) || '正在下载更新包…';
            }
        } else if (state === 'verifying' || state === 'extracting' || busyRestart) {
            bar.classList.add('is-indeterminate');
            text.textContent = (job && job.message) || '正在处理更新…';
        } else if (state === 'ready') {
            bar.classList.remove('is-indeterminate');
            bar.style.width = '100%';
            text.textContent = (job && job.message) || `新版本 ${offer.latest_version} 已就绪，点击「立即重启更新」即可切换。`;
        } else {
            bar.classList.remove('is-indeterminate');
            bar.style.width = `${Math.min(100, Number(job && job.percent) || 0)}%`;
            text.textContent = job.message;
        }
    } else {
        progressWrap.hidden = true;
        bar.classList.remove('is-indeterminate');
        bar.style.width = '0%';
        text.textContent = '';
    }

    if (state === 'error' && job && job.error) {
        errorBox.textContent = job.error;
        errorBox.hidden = false;
    }

    if (!canAuto) {
        acceptBtn.textContent = '打开 Release 页面';
        acceptBtn.disabled = false;
        releaseBtn.hidden = true;
        ignoreBtn.hidden = false;
        ignoreBtn.disabled = false;
        cancelBtn.textContent = '稍后再说';
        cancelBtn.disabled = false;
        return;
    }

    releaseBtn.hidden = false;
    releaseBtn.disabled = busyRestart;
    if (busyRestart) {
        acceptBtn.textContent = '正在重启…';
        acceptBtn.disabled = true;
        ignoreBtn.hidden = true;
        cancelBtn.textContent = '稍后再说';
        cancelBtn.disabled = true;
    } else if (activeDownload) {
        acceptBtn.textContent = state === 'downloading'
            ? '下载中…'
            : (state === 'verifying' ? '校验中…' : '解压中…');
        acceptBtn.disabled = true;
        ignoreBtn.hidden = true;
        cancelBtn.textContent = '取消下载';
        cancelBtn.disabled = false;
    } else if (state === 'ready') {
        acceptBtn.textContent = '立即重启更新';
        acceptBtn.disabled = false;
        ignoreBtn.hidden = true;
        cancelBtn.textContent = '稍后再说';
        cancelBtn.disabled = false;
    } else if (state === 'error') {
        acceptBtn.textContent = '重试下载';
        acceptBtn.disabled = false;
        ignoreBtn.hidden = false;
        ignoreBtn.disabled = false;
        cancelBtn.textContent = '关闭';
        cancelBtn.disabled = false;
    } else if (state === 'cancelled') {
        acceptBtn.textContent = '继续下载';
        acceptBtn.disabled = false;
        ignoreBtn.hidden = false;
        ignoreBtn.disabled = false;
        cancelBtn.textContent = '关闭';
        cancelBtn.disabled = false;
    } else {
        acceptBtn.textContent = '立即更新';
        acceptBtn.disabled = false;
        ignoreBtn.hidden = false;
        ignoreBtn.disabled = false;
        cancelBtn.textContent = '稍后再说';
        cancelBtn.disabled = false;
    }
}

async function fetchUpdateStatus() {
    try {
        const response = await fetchWithTimeout(`${API_BASE}/update/status`, {}, 5000);
        if (!response.ok) return null;
        return await response.json();
    } catch {
        return null;
    }
}

async function runStartupUpdateCheck() {
    await runUpdateCheck({ force: false, manual: false });
}

async function runUpdateCheck({ force = false, manual = false } = {}) {
    try {
        if (manual) {
            showToast('正在检查更新…', 'info');
        }
        const query = force ? '?force=1' : '';
        const response = await fetchWithTimeout(`${API_BASE}/update/check${query}`, {}, 10000);
        const data = await readResponse(response, '检查更新失败');
        if (!data.ok) {
            if (manual) showToast(data.error || '检查更新失败，请稍后重试', 'error');
            return;
        }
        if (!data.update_available) {
            if (manual) showToast(`当前已是最新版本（v${data.current_version}）`, 'info');
            return;
        }
        const job = await fetchUpdateStatus();
        const activeOrReady = job && ['downloading', 'verifying', 'extracting', 'ready'].includes(job.state);
        const ignoredLocal = (prefs.update && prefs.update.ignored_version) || '';
        const ignoredServer = typeof data.ignored_version === 'string' ? data.ignored_version : '';
        const isIgnored = Boolean(
            (ignoredLocal && ignoredLocal === data.latest_version)
            || (ignoredServer && ignoredServer === data.latest_version)
        );
        if (!manual && !activeOrReady && isIgnored) return;

        updateOffer = data;
        renderUpdateModal(data, job);
        byId('updateModal').hidden = false;
        if (job && ['downloading', 'verifying', 'extracting'].includes(job.state)) {
            scheduleUpdateStatusPoll();
        }
    } catch (error) {
        if (manual) {
            showToast(error.message || '检查更新失败，请稍后重试', 'error');
        }
    }
}

function scheduleUpdateStatusPoll() {
    stopUpdatePolling();
    updatePollTimer = window.setTimeout(async () => {
        if (!updateOffer || updateRestarting) return;
        const job = await fetchUpdateStatus();
        if (!job) {
            scheduleUpdateStatusPoll();
            return;
        }
        renderUpdateModal(updateOffer, job);
        if (['downloading', 'verifying', 'extracting'].includes(job.state)) {
            scheduleUpdateStatusPoll();
        } else {
            stopUpdatePolling();
        }
    }, 600);
}

async function startInAppUpdateDownload() {
    if (!updateOffer) return;
    byId('updateError').hidden = true;
    renderUpdateModal(updateOffer, {
        state: 'downloading',
        asset_name: updateOffer.asset ? updateOffer.asset.name : '',
        downloaded: 0,
        total: updateOffer.asset ? updateOffer.asset.size : 0,
        message: '正在启动更新下载…',
    });
    try {
        const response = await fetchWithTimeout(`${API_BASE}/update/download`, { method: 'POST' }, 15000);
        const job = await readResponse(response, '启动更新下载失败');
        renderUpdateModal(updateOffer, job);
        if (['downloading', 'verifying', 'extracting'].includes(job.state)) {
            scheduleUpdateStatusPoll();
        }
    } catch (error) {
        renderUpdateModal(updateOffer, {
            state: 'error',
            error: error.message || '启动更新下载失败，可点击「查看 Release 页」手动下载。',
        });
    }
}

async function waitForRestartedVersion(oldVersion, targetVersion) {
    const deadline = Date.now() + 35000;
    while (Date.now() < deadline) {
        await new Promise((resolve) => window.setTimeout(resolve, 1000));
        try {
            const response = await fetchWithTimeout(`${API_BASE}/health`, { cache: 'no-store' }, 2500);
            if (!response.ok) continue;
            const health = await response.json();
            if (health && health.status === 'ok' && health.version && health.version !== oldVersion) {
                showToast(`已更新到 v${health.version}，正在刷新页面…`, 'info');
                window.setTimeout(() => window.location.reload(), 300);
                return;
            }
        } catch {
            // 重启切换瞬间端口短暂关闭属正常现象，继续等新版本拉起
        }
    }
    updateRestarting = false;
    const errorBox = byId('updateError');
    errorBox.textContent = `已替换到 ${targetVersion}，但页面暂未自动重连。请手动刷新页面，或重新双击 VideoToNo.exe 启动。`;
    errorBox.hidden = false;
    byId('updateCancelBtn').disabled = false;
    byId('updateOpenReleaseBtn').disabled = false;
}

async function applyStagedUpdate() {
    if (!updateOffer || updateRestarting) return;
    const oldVersion = updateOffer.current_version;
    const targetVersion = updateOffer.latest_version;
    byId('updateError').hidden = true;
    renderUpdateModal(updateOffer, {
        state: 'applying',
        message: '正在替换程序文件并准备重启…',
    });
    try {
        const response = await fetchWithTimeout(`${API_BASE}/update/apply`, { method: 'POST' }, 30000);
        const result = await readResponse(response, '应用更新失败');
        if (result.restarting) {
            updateRestarting = true;
            renderUpdateModal(updateOffer, {
                state: 'restarting',
                message: `已完成替换，正在重启 VideoToNo 并切换到 ${targetVersion}，请稍候…`,
            });
            await waitForRestartedVersion(oldVersion, targetVersion);
        } else {
            renderUpdateModal(updateOffer, {
                state: 'ready',
                message: result.message || '新版本已替换完成，请手动重新启动 VideoToNo。',
            });
        }
    } catch (error) {
        // 若因当前有运行中任务被 409 拦截，保持 ready 状态让用户任务完成后直接再点一次
        const job = await fetchUpdateStatus();
        const nextState = job && job.staged_version ? 'ready' : 'error';
        renderUpdateModal(updateOffer, {
            ...(job || {}),
            state: nextState,
            error: error.message || '替换程序文件失败，可点击「查看 Release 页」手动更新。',
        });
        const errorBox = byId('updateError');
        errorBox.textContent = error.message || '替换程序文件失败，可点击「查看 Release 页」手动更新。';
        errorBox.hidden = false;
    }
}

async function acceptUpdateOffer() {
    if (!updateOffer) return;
    if (!updateOffer.can_auto_update) {
        byId('updateModal').hidden = true;
        openUpdateReleasePage();
        return;
    }
    if (updateJobState === 'ready') {
        await applyStagedUpdate();
        return;
    }
    await startInAppUpdateDownload();
}

function ignoreUpdateOffer() {
    stopUpdatePolling();
    if (updateOffer && updateOffer.latest_version) {
        const version = updateOffer.latest_version;
        prefs.update = prefs.update || {};
        prefs.update.ignored_version = version;
        // 立刻同步写 localStorage（不用防抖），避免点完立刻关窗丢记录；
        // 同时写进后端 workspace/_updates/prefs.json，换端口（8000→8001）或换浏览器也不失效。
        persistPrefs();
        fetchWithTimeout(
            `${API_BASE}/update/ignore`,
            {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ version }),
            },
            5000
        ).catch(() => {});
    }
    byId('updateModal').hidden = true;
}

async function dismissUpdateOffer() {
    if (updateRestarting) return;
    if (['downloading', 'verifying', 'extracting'].includes(updateJobState)) {
        stopUpdatePolling();
        try {
            const response = await fetchWithTimeout(`${API_BASE}/update/cancel`, { method: 'POST' }, 5000);
            const job = await readResponse(response, '取消下载失败');
            if (updateOffer) {
                renderUpdateModal(updateOffer, {
                    ...job,
                    state: 'cancelled',
                    message: job.message || '已取消下载（已保留断点，下次可续传）。',
                });
            }
        } catch {
            byId('updateModal').hidden = true;
        }
        return;
    }
    stopUpdatePolling();
    byId('updateModal').hidden = true;
}

function showToast(message, type = 'info') {
    const toast = document.createElement('div');
    toast.className = `toast ${type}`;
    toast.textContent = message;
    byId('toastRegion').appendChild(toast);
    window.setTimeout(() => toast.remove(), 4200);
}
