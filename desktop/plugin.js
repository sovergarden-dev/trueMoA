import { createElement as h, Fragment, useEffect, useMemo, useState } from 'react'
import {
  Badge,
  Button,
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuTrigger,
  ErrorState,
  Input,
  ListRow,
  Loader,
  ModelCatalogMenu,
  ModelMenuCloseContext,
  PALETTE_AREA,
  STATUSBAR_AREAS,
  SegmentedControl,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
  Separator,
  StatusDot,
  Tip,
  ToggleRow,
  atom,
  cn,
  host,
  icons,
  isSubmitEnter,
  pluginSettingsHref,
  queryClient,
  useMutation,
  useQuery,
  useQueryClient,
  useValue
} from '@hermes/plugin-sdk'

const PLUGIN_ID = 'true-moa'
const SETTINGS_PAGE_ID = 'settings'
const QUERY_ROOT = ['plugin', PLUGIN_ID, 'state']
const STORAGE_STATUSBAR_KEY = 'showStatusbarChip'
const $showStatusbarChip = atom(true)
let updatePaletteLanguage = () => {}

const BACKUP_FIELDS = ['enable_secondary_fallback', 'secondary_reference_model']
const statusKey = profile => [...QUERY_ROOT, profile || 'default', 'status', 'compact']

function profileStatus(snapshot) {
  return {
    enabled: snapshot.settings.enabled,
    language: snapshot.settings.language,
    installed: snapshot.status.installed,
    ready: snapshot.doctor.ready,
    capabilities: snapshot.doctor.capabilities,
    has_warnings: snapshot.doctor.has_warnings
  }
}

const COPY = {
  en: {
    advisorMode: 'Advisor mode',
    advisorModeHelp: 'Classic MoA follows the preset cadence. Strategic Advisor lets the worker consult on demand and reviews decisions, contradictions, and repeated failures.',
    strategic: 'Strategic Advisor',
    strategicNative: 'Strategic Advisor requires the in-process Hermes integration.',
    strategicNativePresets: presets => `Strategic Advisor is configured on preset(s) ${presets}, which require in-process Hermes integration.`,
    worker: 'Worker',
    reviewers: 'Advisors',
    roleHelp: 'Edit these models in the Hermes MoA preset.',
    advisorBudget: 'Advisor calls per turn',
    callHelp: 'Each advisor, retry, and backup counts. Leave enough calls for enabled checkpoints.',
    callRange: 'Enter a whole number from 0 to 32.',
    simulate: 'Simulate advisor calls',
    simulateHelp: 'Estimate advisor input without calling advisors. The worker still runs. Simulation cannot approve enabled release checkpoints.',
    decisions: 'Review decisions and repeated failures',
    decisionsHelp: 'Consult advisors on design choices, contradictions, irreversible database migrations, and repeated tool failures.',
    beforeRelease: 'Require pre-release review',
    afterRelease: 'Independent post-release review',
    beforeHelp: 'Opt-in. Structured releases require verified tests, CI, and APPROVE. Recognized shell release commands run pre-release checks and request per-command confirmation.',
    afterHelp: 'Opt-in. Review confirmed structured release receipts in a fresh context. Plain-text or compound shell outputs stay UNCONFIRMED.',
    reviewSummary: data => `Strategic Advisor · ${data.calls || 0} calls · ${data.findings || 0} objections · ${data.resolved || 0} objections resolved`,
    reviewEstimate: n => `≈ ${n} input tokens`,
    taskUsage: row => `${row.task_calls ?? '—'} ${row.task_calls === 1 ? 'call' : 'calls'} this turn · ${row.task_input_tokens ?? '—'} in / ${row.task_output_tokens ?? '—'} out · ${row.task_reasoning_tokens ?? '—'} reasoning`,
    usageCoverage: (known, calls) => 'Token data for ' + known + '/' + calls + ' calls',
    unknownCost: 'Price unavailable',
    reviewStages: { decision: 'Decision', risk: 'Risk', consult: 'Consultation', contradiction: 'Contradiction', repeated_failure: 'Repeated failure', before_release: 'Before release', after_release: 'After release' },
    verdictLabels: { APPROVE: 'APPROVE', REVISE: 'REVISE', NEED_EVIDENCE: 'NEED_EVIDENCE', BLOCK: 'BLOCK', ESCALATE: 'ESCALATE', SIMULATED: 'SIMULATED', UNCONFIRMED: 'UNCONFIRMED', BUDGET: 'BUDGET', UNAVAILABLE: 'UNAVAILABLE' },
    scope: 'Settings for',
    global: 'Profile defaults',
    inherit: 'This preset inherits every setting you leave at its profile default.',
    custom: 'Custom settings',
    reset: 'Restore defaults',
    inheritField: 'Use profile default',
    inheritLabel: title => 'Use profile default for ' + title,
    pairHint: 'This would leave failover enabled without a backup. Restore both profile defaults?',
    restorePair: 'Restore both backup settings',
    previewTitle: 'Retry preview',
    consultPreview: 'Consultation per advisor',
    releasePreview: 'Pre-release per advisor',
    previewCount: (count, wait) => count + (count === 1 ? ' attempt' : ' attempts') + ' · ' + wait + ' s of waiting',
    previewElapsed: 'The next wait would reach the advisor time limit.',
    previewWait: 'The retry wait limit shortens this schedule.',
    previewCalls: 'The preview uses a fresh turn budget and reserves enabled post-release calls for pre-release checks.',
    previewHelp: 'Assumes immediate temporary failures, no backup switch and no provider delay.',
    cancel: 'Cancel',
    confirmReset: 'Reset this preset',
    globalGate: 'The main protection switch and language apply to the whole profile.',
    success: 'Success',
    recovery: 'Recovered after retry',
    backupAttempts: 'Backup attempts',
    tokenTotals: 'Tokens in / out',
    legacyUsage: n => 'Unverified token zeros in ' + n + (n === 1 ? ' older call' : ' older calls'),
    spend: 'Advisor cost',
    included: 'Included',
    est: 'Estimate',
    priced: 'priced',
    speed: 'P50 / P95 latency',
    measureHint: 'Profile totals count advisor attempts. Hermes may send several HTTP requests per attempt. Percentiles use individually timed calls.',
    back: 'Back to profile defaults',
    usageTitle: 'Advisor performance',
    allModels: 'All models',
    badgeFault: "Protection unavailable",
    chipFault: "MoA Check",
    chipFaultTip: "Open True MoA to check the integration and preset.",
    profile: "Profile",
    latest: "Last advisor run",
    never: "No advisor decision recorded for this profile yet.",
    elapsed: "Advisor time budget (seconds)",
    elapsedHelp: "Includes requests and retry waits. Late results are discarded. Set 0 to disable.",
    cooldown: "Pause a repeatedly failing model (seconds)",
    cooldownHelp: "After the failure threshold, pause for 1-3600 seconds before probing again. Set 0 to disable.",
    addModel: "Add from Hermes",
    moveUp: "Move up",
    moveDown: "Move down",
    remove: "Remove",
    duplicate: "That model is already listed.",
    offline: "Test protection offline",
    checking: "Testing…",
    checkHint: "Simulates outages in a temporary profile. Uses no model credits.",
    passed: "passed",
    skipped: "skipped",
    nativeMissing: "Native fan-out API unavailable",
    history: "Recent advisor runs",
    today: "Today",
    days: "days",
    attempt: "Attempt",
    historyError: 'Could not load this period.',
    timing: (planned, actual) => 'Planned wait ' + planned + ' s' + (actual == null ? '' : ' · actual ' + actual / 1000 + ' s'),
    nextRetry: 'Provider retry time',
    effective: (name, count, forecast) => name + ' · Configured ' + count + ' · Forecast ' + forecast,
    advanced: 'Backup and cache settings',
    defaultSchedule: 'Profile default schedule',
    timeEstimate: "batch time",
    checkError: "Check failed. Run selftest.py for details.",
    attemptsFailed: "Failed attempts",
    chooseFirst: "Choose or enter the backup models, then save before enabling failover.",
    readyCount: "Required / active advisors",
    resultLabels: {"late":"Late response","context_limit":"Task exceeds advisor window","cooldown":"Advisor paused","elapsed_budget":"Advisor time limit reached","ok":"OK","accepted":"Accepted","empty":"Empty or refusal","halt":"Stopped","interrupted":"Cancelled","failed":"Failed","pending":"In progress","quorum":"Quorum met","reused":"Reused advice"},
    pageSubtitle:
      'Keeps Mixture of Agents answers reliable. Failed advisors retry automatically, broken responses never pollute cache, turns stop safely on outage, and opt-in Strategic Advisor lets the worker consult on demand.',
    badgeArmed: 'Armed',
    badgePaused: 'Paused',
    badgeNative: 'native hooks',
    badgeSeams: (count, total) => `${count}/${total || '?'} seams`,
    runDoctorBtn: 'Run Health Check',
    reverifyBtn: 'Re-verify Gate',
    saveBtn: 'Save',
    savedToast: 'True MoA settings saved.',
    doctorToast: 'Health check refreshed.',
    reverifyToast: 'True MoA gate re-verified.',
    errorTitle: 'Could not load True MoA settings',
    retryLoadBtn: 'Try Again',
    sectionCore: 'Core Protection',
    sectionCoreDesc: 'Control how strictly advisor models must respond before the main model writes the final answer.',
    enabledLabel: 'Strict MoA Protection',
    enabledDesc:
      'Require advisor models to respond before answering. When off, Hermes returns to its default behavior where the aggregator answers alone if advisors fail.',
    enabledStrategicDesc:
      'Require working advisors in Classic MoA and enforce Strategic Advisor consultations and enabled release checkpoints.',
    blockSelfLabel: 'Block Main-Model Self-Answering',
    blockSelfDesc:
      'Stop the main aggregator model from quietly answering in place of a failed or rate-limited advisor.',
    quorumTitle: 'Minimum Healthy Advisors (Quorum)',
    quorumDesc:
      'Choose whether every enabled advisor must succeed (recommended), or allow multi-advisor presets to continue once at least N advisors respond after all retries finish.',
    quorumAll: 'All enabled advisors',
    quorumMin: n => (n === 1 ? 'At least 1 healthy advisor' : `At least ${n} healthy advisors`),
    sectionRetry: 'Retry Schedule',
    sectionRetryDesc: 'Choose how many times True MoA retries a failed advisor and how long it waits between attempts.',
    retryModeTitle: 'Retry Mode',
    retryModeDesc: 'Pick one clear retry strategy. Only the settings for your selected mode are used.',
    modeManual: 'Manual Schedule',
    modeSync: 'Match Hermes Retries',
    modeCustom: 'Fixed Count',
    manualTitle: 'Wait Seconds Between Retries',
    manualDesc:
      'Comma-separated wait times in seconds before each retry (for example: 15, 30, 60, 60, 60 gives 6 total attempts).',
    manualPlaceholder: '15, 30, 60, 60, 60',
    manualInvalid: 'Enter 1 to 24 non-negative wait times in seconds, separated by commas.',
    syncInfoTitle: 'Synced with Hermes API Retries',
    syncInfoDesc:
      'Automatically matches the retry count in Settings > Advanced > Agent limits > API Retries and builds a progressive wait schedule.',
    customTitle: 'Total Attempts per Advisor',
    customDesc: 'Enter a fixed total attempt count from 1 to 25. True MoA generates a smooth progressive wait schedule automatically.',
    customInvalid: 'Enter a whole number between 1 and 25.',
    activeScheduleLabel: 'Preset schedule',
    activeScheduleSummary: (attempts, waits, totalSleep) =>
      waits.length > 0
        ? `${attempts} total attempts · waits ${waits.map(s => `${s}s`).join(' → ')} (${totalSleep}s scheduled) → safe stop`
        : '1 attempt · no retry wait → safe stop',
    budgetTitle: 'Max Retry Wait Cap (seconds)',
    budgetDesc:
      'Cap total time spent waiting between retries. Set 0 to run the full schedule above. Active advisor requests already running are never cut off.',
    budgetInvalid: 'Enter 0 or a positive number of seconds.',
    sectionBackup: 'Backup Advisor Failover',
    sectionBackupDesc: 'Optionally switch failed slots to a backup model before giving up, while keeping strict protection.',
    backupToggleLabel: 'Backup Advisor Failover',
    backupToggleDesc:
      'Switch failed advisors to a backup model after repeated errors (or immediately on invalid API key or missing model errors).',
    backupModelsTitle: 'Backup Advisor Model(s)',
    backupModelsDesc:
      'Enter one backup model as provider:model, or a comma-separated failover list (for example: openrouter:qwen-plus, gemini:gemini-2.5-flash). Must differ from your main aggregator model.',
    backupModelsPlaceholder: 'provider:model, provider2:model2',
    backupTriggerTitle: 'Switch After Failed Attempts',
    backupTriggerDesc: 'Consecutive primary advisor failures before switching that slot to your backup model.',
    backupTriggerOption: n => (n === 1 ? 'After 1 failed attempt' : `After ${n} failed attempts`),
    stickyTitle: 'Keep Backup Warm (Cache Pin)',
    stickyDesc:
      'After switching to a backup advisor, route subsequent turns directly to that backup during this window so its prompt cache stays hot.',
    stickyOff: 'Disabled (always try primary first)',
    stickyOption: secs => {
      const mins = Math.round(secs / 60)
      return secs % 60 === 0 ? `${mins} min (${secs}s)` : `${secs}s`
    },
    sectionSmart: 'Smart Caching & Cost Optimization',
    sectionSmartDesc:
      'Cut redundant advisor token spend and preserve provider prompt-cache prefixes without compressing away useful history.',
    adaptiveLabel: 'Smart Adaptive Advisor Fan-Out',
    adaptiveDesc:
      'Always consult advisors on every new user message, then skip redundant mechanical tool-loop reads and refresh immediately on tool errors, context compression, or TTL keepalive.',
    adaptiveIntervalTitle: 'Max Steps Between Refreshes',
    adaptiveIntervalDesc: 'Maximum consecutive tool steps before forcing a fresh advisor check-in.',
    adaptiveIntervalOption: n => `Every ${n} tool steps`,
    keepaliveTitle: 'Prefix-Cache Keepalive (seconds)',
    keepaliveDesc:
      'Refresh advisors automatically if a long tool loop reaches this idle gap (set 240s to stay inside a 5-minute TTL, or 0 to disable).',
    keepaliveInvalid: 'Enter a whole number of seconds between 0 and 3600.',
    chunkTrimLabel: 'Prefix-Safe Chunked Context Trim',
    chunkTrimDesc:
      'Trim oversized advisor histories in 25% chunks and pin the split boundary so the prompt prefix stays cached across turns instead of shifting every turn.',
    conciseLabel: 'Concise Structured Advisor Output',
    conciseDesc:
      'Append a static instruction asking advisors for brief diagnosis, next steps, and risks so output and reasoning token spend drops without breaking prefix cache.',
    emptyGuardLabel: 'Reject Empty or Refusal Advisor Answers',
    emptyGuardDesc:
      'Treat blank HTTP 200 answers or tool-access refusals as retryable failures instead of passing empty advice to the main model.',
    sectionHealth: 'Health Check & Recovery Activity',
    sectionHealthDesc: 'Check your preset, integration and recent calls for this profile.',
    verdictHealthy: 'Healthy',
    verdictWarnings: 'Healthy (Warnings)',
    verdictIssues: 'Issues Found',
    checkLabels: {
      advisor_mode: 'Advisor Mode',
      gate: 'Runtime Gate',
      legacy_reports: 'Legacy Reports',
      pyproject_pm: 'Workspace Hygiene',
      plugin_data: 'Isolated Data Storage',
      moa_preset: 'MoA Preset & Keys',
      routing: 'Model Routing',
      fallback: 'Backup Advisor',
      ladder: 'Retry Schedule',
      quorum: 'Advisor Quorum',
      capabilities: 'Advisor Readiness',
      cache_efficiency: 'Cache & Cost Efficiency'
    },
    telemetryHeading: 'Advisor cache',
    telemetryEmpty: 'No per-advisor telemetry recorded yet. Run any MoA turn to measure live advisor cache hit rates.',
    kpiCacheHit: 'Advisor Cache Hit',
    kpiCallsSaved: 'Steps reused',
    kpiAvgOutput: 'Avg Out / Measured Call',
    kpiPrefixMatch: 'Avg Prefix Match',
    modelRowMeta: (calls, hitPct, avgOut, latMs) =>
      `${calls} ${calls === 1 ? 'call' : 'calls'} · ${hitPct}% hit · ${avgOut ?? '—'} out tok · ${latMs == null ? '—' : latMs + ' ms'}`,
    diagLabels: {
      first_call: 'Cold start',
      too_short: '<1024 tok',
      hit: 'Cache hit',
      partial_hit: 'Partial hit',
      miss_model_switched: 'Switched',
      miss_prefix_shifted: 'Prefix shifted',
      miss_ttl_expired: 'TTL expired',
      miss_provider_relay: 'Relay 0% hit',
      miss_other: 'Cache miss'
    },
    statRetries: 'Advisor Retries',
    statSwitches: 'Backup Switches',
    statQuorum: 'Quorum Saves',
    statOutages: 'Safe Stops',
    statBlocked: 'Blocked Self-Answers',
    statusbarToggleLabel: 'Show Status-Bar Indicator',
    statusbarToggleDesc: 'Display a compact MoA status chip in the bottom-right status bar for quick access.',
    chipArmed: 'MoA ready',
    chipPaused: 'MoA Off',
    chipTipArmed: 'Ready to protect MoA requests. Open the settings to inspect recent advisor runs.',
    chipTipPaused: 'True MoA is paused (stock fail-open mode). Click to configure.',
    paletteOpen: 'True MoA: Open Settings & Health Check',
    paletteToggle: 'True MoA: Toggle Strict Protection On / Off'
  },
  vi: {
    advisorMode: 'Chế độ cố vấn',
    advisorModeHelp: 'Classic MoA theo lịch của preset. Cố vấn chiến lược cho phép mô hình làm việc tham vấn khi cần và phản biện quyết định, mâu thuẫn, lỗi lặp lại.',
    strategic: 'Cố vấn chiến lược',
    strategicNative: 'Cố vấn chiến lược cần tích hợp trực tiếp trong tiến trình Hermes.',
    strategicNativePresets: presets => `Cố vấn chiến lược đang bật ở preset ${presets}, cần tích hợp trực tiếp trong tiến trình Hermes.`,
    worker: 'Mô hình làm việc',
    reviewers: 'Cố vấn',
    roleHelp: 'Chỉnh các mô hình này trong preset MoA của Hermes.',
    advisorBudget: 'Số lần gọi cố vấn mỗi lượt',
    callHelp: 'Tính cả từng cố vấn, lần thử lại và dự phòng. Dành đủ lượt cho các mốc kiểm tra đã bật.',
    callRange: 'Nhập số nguyên từ 0 đến 32.',
    simulate: 'Mô phỏng tham vấn',
    simulateHelp: 'Ước tính đầu vào mà không gọi cố vấn. Mô hình làm việc vẫn chạy. Mô phỏng không thể duyệt các mốc phát hành đang bật.',
    decisions: 'Phản biện quyết định và lỗi lặp lại',
    decisionsHelp: 'Tham vấn cố vấn khi có lựa chọn thiết kế, mâu thuẫn, di trú cơ sở dữ liệu khó đảo ngược hoặc lỗi công cụ lặp lại.',
    beforeRelease: 'Bắt buộc duyệt trước phát hành',
    afterRelease: 'Rà soát độc lập sau phát hành',
    beforeHelp: 'Tùy chọn. Công cụ phát hành có cấu trúc cần kiểm thử, CI đạt và kết luận APPROVE. Lệnh phát hành shell được nhận diện sẽ kiểm tra trước và yêu cầu xác nhận từng lệnh.',
    afterHelp: 'Tùy chọn. Rà soát biên nhận phát hành có cấu trúc trong ngữ cảnh mới. Đầu ra shell văn bản thuần hoặc lệnh ghép giữ trạng thái chưa xác nhận.',
    reviewSummary: data => `Cố vấn chiến lược · ${data.calls || 0} lần gọi · ${data.findings || 0} lần yêu cầu sửa hoặc dừng · ${data.resolved || 0} vấn đề đã giải quyết`,
    reviewEstimate: n => `≈ ${n} token đầu vào`,
    taskUsage: row => `${row.task_calls ?? '—'} lần gọi trong lượt · ${row.task_input_tokens ?? '—'} token vào / ${row.task_output_tokens ?? '—'} token ra · ${row.task_reasoning_tokens ?? '—'} token suy luận`,
    usageCoverage: (known, calls) => 'Có số liệu token cho ' + known + '/' + calls + ' lần gọi',
    unknownCost: 'Chưa có giá',
    reviewStages: { decision: 'Quyết định', risk: 'Rủi ro', consult: 'Tham vấn', contradiction: 'Mâu thuẫn', repeated_failure: 'Lỗi lặp lại', before_release: 'Trước phát hành', after_release: 'Sau phát hành' },
    verdictLabels: { APPROVE: 'Chấp thuận (APPROVE)', REVISE: 'Cần sửa (REVISE)', NEED_EVIDENCE: 'Cần bằng chứng (NEED_EVIDENCE)', BLOCK: 'Chặn (BLOCK)', ESCALATE: 'Cần quyết định (ESCALATE)', SIMULATED: 'Mô phỏng (SIMULATED)', UNCONFIRMED: 'Chưa xác nhận (UNCONFIRMED)', BUDGET: 'Hết ngân sách (BUDGET)', UNAVAILABLE: 'Chưa sẵn sàng (UNAVAILABLE)' },
    scope: 'Áp dụng cho',
    global: 'Thiết lập chung',
    inherit: 'Preset này dùng thiết lập chung cho các mục chưa chỉnh riêng.',
    custom: 'Thiết lập riêng',
    reset: 'Dùng lại thiết lập chung',
    inheritField: 'Dùng thiết lập chung',
    inheritLabel: title => 'Dùng thiết lập chung cho ' + title,
    pairHint: 'Thao tác này sẽ bật dự phòng khi chưa có mô hình. Dùng thiết lập chung cho cả hai mục?',
    restorePair: 'Khôi phục cả hai mục dự phòng',
    previewTitle: 'Xem trước lịch thử lại',
    consultPreview: 'Tham vấn mỗi cố vấn',
    releasePreview: 'Duyệt trước mỗi cố vấn',
    previewCount: (count, wait) => count + ' lần gọi · chờ ' + wait + ' giây',
    previewElapsed: 'Khoảng chờ kế tiếp sẽ chạm giới hạn tổng thời gian.',
    previewWait: 'Giới hạn thời gian chờ rút ngắn lịch này.',
    previewCalls: 'Dự báo tính từ đầu lượt và dành riêng số lần gọi hậu kiểm khi mốc đó đang bật.',
    previewHelp: 'Giả định lỗi tạm thời xảy ra ngay, không chuyển dự phòng và nhà cung cấp không yêu cầu chờ thêm.',
    cancel: 'Hủy',
    confirmReset: 'Xác nhận đặt lại',
    globalGate: 'Công tắc bảo vệ và ngôn ngữ áp dụng cho cả hồ sơ.',
    success: 'Thành công',
    recovery: 'Phục hồi sau thử lại',
    backupAttempts: 'Lần dùng dự phòng',
    tokenTotals: 'Token vào / ra',
    legacyUsage: n => 'Có ' + n + ' lượt cũ ghi 0 token chưa xác minh',
    spend: 'Chi phí cố vấn',
    included: 'Đã bao gồm',
    est: 'Ước tính',
    priced: 'có giá',
    speed: 'Độ trễ P50 / P95',
    measureHint: 'Số liệu toàn hồ sơ tính theo lần gọi cố vấn. Hermes có thể gửi nhiều yêu cầu HTTP cho mỗi lần gọi. P50 và P95 chỉ dùng các lần đo riêng từng cố vấn.',
    back: 'Quay về thiết lập chung',
    usageTitle: 'Hiệu quả cố vấn',
    allModels: 'Tất cả mô hình',
    badgeFault: "Bảo vệ chưa sẵn sàng",
    chipFault: "Kiểm tra MoA",
    chipFaultTip: "Mở True MoA để kiểm tra tích hợp và cấu hình cố vấn.",
    profile: "Hồ sơ",
    latest: "Lượt cố vấn gần nhất",
    never: "Hồ sơ này chưa ghi nhận kết quả tham vấn.",
    elapsed: "Thời gian tối đa cho mỗi đợt gọi cố vấn (giây)",
    elapsedHelp: "Tính cả thời gian gọi và chờ thử lại. Kết quả đến muộn sẽ bị loại. Đặt 0 để tắt.",
    cooldown: "Tạm nghỉ mô hình lỗi liên tiếp (giây)",
    cooldownHelp: "Khi đạt ngưỡng lỗi, tạm nghỉ từ 1 đến 3600 giây rồi thử lại ở lượt kế tiếp. Đặt 0 để tắt.",
    addModel: "Chọn từ Hermes",
    moveUp: "Đưa lên",
    moveDown: "Đưa xuống",
    remove: "Xóa",
    duplicate: "Mô hình này đã có trong danh sách.",
    offline: "Kiểm thử bảo vệ ngoại tuyến",
    checking: "Đang kiểm thử…",
    checkHint: "Mô phỏng sự cố trong hồ sơ tạm. Không tốn lượt gọi mô hình.",
    passed: "đạt",
    skipped: "bỏ qua",
    nativeMissing: "Hermes thiếu API điều phối native",
    history: "Các lượt tham vấn gần đây",
    today: "Hôm nay",
    days: "ngày",
    attempt: "Lần gọi",
    historyError: 'Không tải được lịch sử trong khoảng này.',
    timing: (planned, actual) => 'Dự kiến chờ ' + planned + ' giây' + (actual == null ? '' : ' · thực tế ' + actual / 1000 + ' giây'),
    nextRetry: 'Mốc thử lại do nhà cung cấp yêu cầu',
    effective: (name, count, forecast) => name + ' · Đã đặt ' + count + ' lần · Dự báo ' + forecast + ' lần',
    advanced: 'Thiết lập dự phòng và bộ nhớ đệm',
    defaultSchedule: 'Lịch mặc định của hồ sơ',
    timeEstimate: "thời gian cả nhóm",
    checkError: "Kiểm thử gặp lỗi. Chạy selftest.py để xem chi tiết.",
    attemptsFailed: "Lần gọi lỗi",
    chooseFirst: "Chọn hoặc nhập mô hình dự phòng rồi lưu trước khi bật.",
    readyCount: "Cố vấn cần có / đang bật",
    resultLabels: {"late":"Phản hồi đến muộn","context_limit":"Yêu cầu vượt giới hạn ngữ cảnh","cooldown":"Cố vấn đang tạm nghỉ","elapsed_budget":"Hết thời gian dành cho cố vấn","ok":"Đạt","accepted":"Đủ cố vấn","empty":"Rỗng hoặc từ chối","halt":"Đã chặn","interrupted":"Đã hủy","failed":"Lỗi","pending":"Đang xử lý","quorum":"Đạt ngưỡng","reused":"Dùng lại ý kiến"},
    pageSubtitle:
      'Giữ câu trả lời Mixture of Agents luôn đáng tin cậy. Cố vấn lỗi được thử lại tự động, phản hồi lỗi không vào bộ nhớ đệm, lượt chat dừng an toàn khi gián đoạn, và chế độ Cố vấn chiến lược cho phép tham vấn khi cần.',
    badgeArmed: 'Đang bật',
    badgePaused: 'Tạm tắt',
    badgeNative: 'hook chính thức',
    badgeSeams: (count, total) => `${count}/${total || '?'} điểm chặn`,
    runDoctorBtn: 'Kiểm tra sức khỏe',
    reverifyBtn: 'Xác minh lại cổng',
    saveBtn: 'Lưu',
    savedToast: 'Đã lưu cài đặt True MoA.',
    doctorToast: 'Đã cập nhật chẩn đoán sức khỏe.',
    reverifyToast: 'Đã xác minh lại cổng bảo vệ True MoA.',
    errorTitle: 'Không tải được cài đặt True MoA',
    retryLoadBtn: 'Thử lại',
    sectionCore: 'Bảo vệ cốt lõi',
    sectionCoreDesc: 'Kiểm soát mức độ bắt buộc các mô hình cố vấn phải phản hồi trước khi mô hình chính tổng hợp câu trả lời.',
    enabledLabel: 'Bảo vệ MoA nghiêm ngặt',
    enabledDesc:
      'Bắt buộc các mô hình cố vấn phản hồi thành công trước khi trả lời. Khi tắt, Hermes quay về mặc định (mô hình tổng hợp tự trả lời một mình nếu cố vấn lỗi).',
    enabledStrategicDesc:
      'Bắt buộc cố vấn phản hồi trong Classic MoA và thực thi tham vấn cùng các mốc phát hành đang bật trong Cố vấn chiến lược.',
    blockSelfLabel: 'Chặn mô hình chính tự đóng giả cố vấn',
    blockSelfDesc:
      'Ngăn mô hình tổng hợp chính âm thầm tự trả lời thay thế khi một mô hình cố vấn gặp lỗi hoặc bị giới hạn tốc độ.',
    quorumTitle: 'Số cố vấn phản hồi tối thiểu (Quorum)',
    quorumDesc:
      'Chọn bắt buộc tất cả cố vấn đều thành công (khuyên dùng), hoặc cho phép tiếp tục khi có ít nhất N cố vấn phản hồi khỏe sau khi đã thử lại hết lượt.',
    quorumAll: 'Tất cả cố vấn đang bật',
    quorumMin: n => `Tối thiểu ${n} cố vấn`,
    sectionRetry: 'Lịch thử lại khi cố vấn lỗi',
    sectionRetryDesc: 'Chọn số lần True MoA tự động thử lại cố vấn gặp lỗi và thời gian nghỉ giữa mỗi lần gọi.',
    retryModeTitle: 'Chế độ thử lại',
    retryModeDesc: 'Chọn một chế độ rõ ràng. Hệ thống chỉ hiển thị và áp dụng đúng thông số của chế độ bạn chọn.',
    modeManual: 'Thủ công',
    modeSync: 'Đồng bộ Hermes',
    modeCustom: 'Số lần cố định',
    manualTitle: 'Số giây chờ giữa mỗi lần thử lại',
    manualDesc:
      'Nhập danh sách số giây nghỉ cách nhau bằng dấu phẩy (ví dụ: 15, 30, 60, 60, 60 tương ứng tổng cộng 6 lần gọi).',
    manualPlaceholder: '15, 30, 60, 60, 60',
    manualInvalid: 'Nhập từ 1 đến 24 khoảng chờ tính bằng giây, cách nhau bằng dấu phẩy. Mỗi giá trị phải từ 0 trở lên.',
    syncInfoTitle: 'Đang đồng bộ theo API Retries của Hermes',
    syncInfoDesc:
      'Tự động lấy số lần thử trong Settings > Advanced > Agent limits > API Retries và sinh lịch chờ tăng dần.',
    customTitle: 'Tổng số lần gọi tối đa mỗi cố vấn',
    customDesc: 'Nhập tổng số lần thử từ 1 đến 25. True MoA sẽ tự động tạo lịch nghỉ tăng dần hợp lý.',
    customInvalid: 'Vui lòng nhập số nguyên từ 1 đến 25.',
    activeScheduleLabel: 'Lịch của preset',
    activeScheduleSummary: (attempts, waits, totalSleep) =>
      waits.length > 0
        ? `Tổng ${attempts} lần gọi · nghỉ ${waits.map(s => `${s}s`).join(' → ')} (dự kiến ${totalSleep}s) → dừng an toàn`
        : '1 lần gọi · không chờ thử lại → dừng an toàn',
    budgetTitle: 'Giới hạn tổng thời gian chờ nghỉ (giây)',
    budgetDesc:
      'Trần tổng số giây chờ giữa các lần thử lại. Đặt 0 để dùng trọn lịch ở trên. Yêu cầu đang xử lý dở không bao giờ bị cắt ngang.',
    budgetInvalid: 'Vui lòng nhập 0 hoặc số giây dương.',
    sectionBackup: 'Cố vấn dự phòng khi lỗi liên tiếp',
    sectionBackupDesc: 'Tùy chọn chuyển vị trí cố vấn đang lỗi sang mô hình dự phòng trước khi dừng lượt, vẫn giữ nguyên bảo vệ nghiêm ngặt.',
    backupToggleLabel: 'Tự động chuyển sang cố vấn dự phòng',
    backupToggleDesc:
      'Chuyển cố vấn gặp lỗi liên tiếp sang mô hình dự phòng (hoặc chuyển ngay lập tức nếu sai API key / không tìm thấy model).',
    backupModelsTitle: 'Mô hình cố vấn dự phòng',
    backupModelsDesc:
      'Nhập một mô hình dạng provider:model, hoặc chuỗi dự phòng nối tiếp cách nhau bằng dấu phẩy (ví dụ: openrouter:qwen-plus, gemini:gemini-2.5-flash). Không được trùng mô hình tổng hợp chính.',
    backupModelsPlaceholder: 'provider:model, provider2:model2',
    backupTriggerTitle: 'Chuyển mạch sau số lần lỗi',
    backupTriggerDesc: 'Số lần cố vấn chính gặp lỗi liên tiếp trước khi chuyển vị trí đó sang mô hình dự phòng.',
    backupTriggerOption: n => `Sau ${n} lần thử lỗi`,
    stickyTitle: 'Giữ ấm mô hình dự phòng (Cache Pin)',
    stickyDesc:
      'Sau khi đã chuyển sang mô hình dự phòng, giữ các lượt kế tiếp đi thẳng vào mô hình này trong khoảng thời gian chọn để giữ nguyên prompt cache đang ấm.',
    stickyOff: 'Tắt (luôn thử cố vấn chính trước)',
    stickyOption: secs => {
      const mins = Math.round(secs / 60)
      return secs % 60 === 0 ? `${mins} phút (${secs}s)` : `${secs}s`
    },
    sectionSmart: 'Tối ưu bộ nhớ đệm & chi phí thông minh',
    sectionSmartDesc:
      'Giảm lượt gọi thừa và giữ nguyên prefix cache của nhà cung cấp mà không nén mất chi tiết ngữ cảnh quan trọng.',
    adaptiveLabel: 'Điều phối cố vấn thông minh (Adaptive Fan-Out)',
    adaptiveDesc:
      'Luôn hỏi cố vấn ở mọi câu chat mới của bạn, sau đó bỏ qua các bước đọc tool cơ học lặp lại và gọi lại ngay khi gặp lỗi tool, nén ngữ cảnh hoặc gần hết hạn TTL.',
    adaptiveIntervalTitle: 'Số bước tối đa giữa hai lần cập nhật',
    adaptiveIntervalDesc: 'Giới hạn số bước tool liên tiếp trước khi tự động hỏi lại cố vấn.',
    adaptiveIntervalOption: n => `Mỗi ${n} bước tool`,
    keepaliveTitle: 'Nhịp giữ ấm Prefix Cache (giây)',
    keepaliveDesc:
      'Tự động gọi lại cố vấn nếu vòng lặp tool kéo dài quá ngưỡng nghỉ này (khuyên dùng 240s cho TTL 5 phút, đặt 0 để tắt).',
    keepaliveInvalid: 'Vui lòng nhập số giây nguyên từ 0 đến 3600.',
    chunkTrimLabel: 'Cắt ngữ cảnh theo lô giữ nguyên Prefix Cache',
    chunkTrimDesc:
      'Khi hội thoại vượt cửa sổ của cố vấn, cắt bớt lịch sử cũ theo lô 25% và ghim điểm cắt để giữ nguyên prefix cache qua nhiều lượt thay vì trượt lệch mỗi lượt.',
    conciseLabel: 'Lời khuyên cố vấn cô đọng có cấu trúc',
    conciseDesc:
      'Thêm chỉ dẫn tĩnh yêu cầu cố vấn trả lời gọn 3 phần (Chẩn đoán / Bước tiếp theo / Rủi ro), giảm token trả lời đắt tiền mà không phá prefix cache.',
    emptyGuardLabel: 'Chặn câu trả lời rỗng hoặc từ chối vô ích',
    emptyGuardDesc:
      'Coi phản hồi HTTP 200 rỗng hoặc câu từ chối thiếu dữ liệu là lỗi có thể thử lại thay vì đưa chỉ dẫn rỗng cho mô hình chính.',
    sectionHealth: 'Chẩn đoán sức khỏe & Hoạt động khôi phục',
    sectionHealthDesc: 'Kiểm tra cấu hình, kết nối với Hermes và lịch sử gọi cố vấn của hồ sơ này.',
    verdictHealthy: 'Khỏe mạnh',
    verdictWarnings: 'Khỏe mạnh (Có lưu ý)',
    verdictIssues: 'Phát hiện vấn đề',
    checkLabels: {
      advisor_mode: 'Chế độ cố vấn',
      gate: 'Cổng bảo vệ Runtime',
      legacy_reports: 'Nhật ký cũ',
      pyproject_pm: 'Vệ sinh môi trường PM',
      plugin_data: 'Lưu trữ dữ liệu tách biệt',
      moa_preset: 'Preset MoA & Khóa API',
      routing: 'Đường gọi mô hình',
      fallback: 'Cố vấn dự phòng',
      ladder: 'Lịch thử lại',
      quorum: 'Ngưỡng cố vấn (Quorum)',
      capabilities: 'Khả năng cố vấn',
      cache_efficiency: 'Hiệu quả Cache & Chi phí'
    },
    telemetryHeading: 'Bộ nhớ đệm của cố vấn',
    telemetryEmpty: 'Chưa ghi nhận cuộc gọi cố vấn nào. Hãy chạy một lượt MoA để đo tỷ lệ trúng cache thực tế.',
    kpiCacheHit: 'Trúng cache',
    kpiCallsSaved: 'Bước dùng lại',
    kpiAvgOutput: 'TB token ra / lượt có số liệu',
    kpiPrefixMatch: 'Khớp prefix TB',
    modelRowMeta: (calls, hitPct, avgOut, latMs) =>
      `${calls} lượt · ${hitPct}% cache · ${avgOut ?? '—'} token ra · ${latMs == null ? '—' : latMs + ' ms'}`,
    diagLabels: {
      first_call: 'Khởi đầu lạnh',
      too_short: '<1024 token',
      hit: 'Trúng cache',
      partial_hit: 'Trúng một phần',
      miss_model_switched: 'Đã đổi model',
      miss_prefix_shifted: 'Lệch prefix',
      miss_ttl_expired: 'Hết TTL',
      miss_provider_relay: 'Relay trả 0%',
      miss_other: 'Trượt cache'
    },
    statRetries: 'Lần thử lại',
    statSwitches: 'Chuyển dự phòng',
    statQuorum: 'Lượt Quorum',
    statOutages: 'Dừng an toàn',
    statBlocked: 'Chặn tự trả lời',
    statusbarToggleLabel: 'Hiển thị nhãn trạng thái ở thanh dưới cùng',
    statusbarToggleDesc: 'Hiện nút trạng thái MoA nhỏ gọn ở góc phải thanh trạng thái để mở nhanh cài đặt.',
    chipArmed: 'MoA sẵn sàng',
    chipPaused: 'MoA Tắt',
    chipTipArmed: 'Sẵn sàng bảo vệ các lượt MoA. Mở cài đặt để xem lịch sử gọi cố vấn.',
    chipTipPaused: 'True MoA đang tạm tắt (chế độ mặc định). Nhấn để cấu hình.',
    paletteOpen: 'True MoA: Mở cài đặt & Kiểm tra sức khỏe',
    paletteToggle: 'True MoA: Bật / Tắt bảo vệ nghiêm ngặt'
  }
}

function normalizeLang(raw) {
  return String(raw || '').toLowerCase().startsWith('vi') ? 'vi' : 'en'
}

function SectionCard({ title, description, badge, children }) {
  return h(
    'section',
    { className: 'rounded-xl border border-(--ui-stroke-secondary) bg-(--ui-bg-secondary)/30 p-4' },
    h(
      'div',
      { className: 'mb-3 flex flex-wrap items-start justify-between gap-2' },
      h(
        'div',
        { className: 'grid gap-0.5' },
        h('h3', { className: 'text-sm font-semibold text-foreground' }, title),
        description && h('p', { className: 'text-xs leading-relaxed text-muted-foreground' }, description)
      ),
      badge
    ),
    h('div', { className: 'grid divide-y divide-(--ui-stroke-secondary)' }, children)
  )
}

function NumericSetting({ title, description, value, onSave, t, busy, min = 0, max, error }) {
  const [draft, setDraft] = useState(String(value))
  useEffect(() => setDraft(String(value)), [value])
  const dirty = draft !== String(value)
  const submit = () => {
    if (busy || !dirty) return
    const parsed = Number(draft)
    if (!draft.trim() || !Number.isFinite(parsed) || parsed < min || (max != null && (!Number.isInteger(parsed) || parsed > max))) {
      host.notifyError(error || t.budgetInvalid)
      return
    }
    setDraft(String(parsed))
    if (parsed !== Number(value)) onSave(parsed)
  }
  return h(ListRow, {
    title, description,
    action: h('div', { className: 'flex items-center gap-2' },
      h(Input, {
        value: draft, 'aria-label': title, className: 'w-24 tabular-nums text-xs', disabled: busy,
        onChange: e => setDraft(e.target.value),
        onKeyDown: e => {
          if (isSubmitEnter(e)) {
            e.preventDefault()
            submit()
          }
        }
      }),
      h(Button, { size: 'sm', variant: 'outline', disabled: busy || !dirty, onClick: submit }, t.saveBtn)
    )
  })
}

function BackupList({ draft, update, save, busy, t, profile, dirty }) {
  const [open, setOpen] = useState(false)
  const entries = draft.split(',').map(item => item.trim()).filter(Boolean)
  const select = (model, provider) => {
    const entry = provider + ':' + model
    if (entries.some(item => item.toLowerCase() === entry.toLowerCase())) {
      host.notifyError(t.duplicate)
      return
    }
    update([...entries, entry].join(', '))
    setOpen(false)
  }
  const move = (index, step) => {
    const next = entries.slice()
    next.splice(index + step, 0, next.splice(index, 1)[0])
    update(next.join(', '))
  }
  const controller = {
    allowSpeed: false,
    current: { model: '', provider: '', fast: false, effort: '' },
    presetFor: () => ({}),
    select,
    applyPreset: () => {},
    setOptions: (_patch, row) => select(row.model, row.provider)
  }
  return h('div', { className: 'grid gap-2 py-3' },
    h('div', { className: 'flex flex-wrap items-center justify-between gap-2' },
      h('span', { className: 'text-sm font-medium' }, t.backupModelsTitle),
      h(DropdownMenu, { open, onOpenChange: setOpen, modal: false },
        h(DropdownMenuTrigger, { asChild: true },
          h(Button, { size: 'sm', disabled: busy, variant: 'outline' }, t.addModel)),
        h(DropdownMenuContent, { align: 'end', className: 'w-72 p-0' },
          h(ModelMenuCloseContext.Provider, { value: () => setOpen(false) },
            h(ModelCatalogMenu, { controller, profile, includeMoa: false }))))
    ),
    ...entries.map((entry, index) => h('div', { key: entry + index, className: 'flex items-center gap-2' },
      h('span', { className: 'min-w-0 flex-1 break-all font-mono text-xs' }, (index + 1) + '. ' + entry),
      h(Button, { size: 'sm', variant: 'ghost', disabled: busy || index === 0, 'aria-label': t.moveUp + ' ' + entry, onClick: () => move(index, -1) }, '↑'),
      h(Button, { size: 'sm', variant: 'ghost', disabled: busy || index === entries.length - 1, 'aria-label': t.moveDown + ' ' + entry, onClick: () => move(index, 1) }, '↓'),
      h(Button, { size: 'sm', variant: 'ghost', disabled: busy, onClick: () => update(entries.filter((_, i) => i !== index).join(', ')) }, t.remove)
    )),
    h('div', { className: 'flex items-center gap-2' },
      h(Input, {
        className: 'min-w-0 flex-1 font-mono text-xs', value: draft, 'aria-label': t.backupModelsTitle,
        placeholder: t.backupModelsPlaceholder, disabled: busy, onChange: e => update(e.target.value),
        onKeyDown: e => {
          if (isSubmitEnter(e)) {
            e.preventDefault()
            save()
          }
        }
      }),
      h(Button, { size: 'sm', disabled: busy || !dirty, onClick: save }, t.saveBtn)
    ),
    h('p', { className: 'text-xs text-muted-foreground' }, entries.length ? t.backupModelsDesc : t.chooseFirst)
  )
}

function OfflineCheck({ ctx, t }) {
  const probe = useMutation({ mutationFn: () => ctx.rest('/offline-check', { method: 'POST', timeoutMs: 100000 }) })
  const result = probe.data
  const skipCount = result?.skipped?.length || 0
  return h('div', { className: 'grid gap-2 py-3' },
    h(ListRow, {
      title: t.checkHint,
      action: h(Button, { size: 'sm', disabled: probe.isPending, onClick: () => probe.mutate() }, probe.isPending ? t.checking : t.offline)
    }),
    h('div', { role: 'status', className: 'text-xs' },
      (probe.isError || (result && !result.ok)) && h('span', { role: 'alert' }, t.checkError + ' ' + (result?.failed || []).map(name => name.split('  ')[1]?.split(' ')[0]).join(', ')),
      result?.ok && h('span', null, result.passed + ' ' + t.passed + ' · ' + skipCount + ' ' + t.skipped + (skipCount ? ' · ' + t.nativeMissing : ''))
    )
  )
}

function formatUtc(utc, lang) {
  if (!utc) return ''
  const date = new Date(utc)
  return Number.isFinite(date.getTime()) ? date.toLocaleString(lang === 'vi' ? 'vi-VN' : 'en-US') : String(utc)
}

function formatUsd(raw) {
  const value = Number(raw)
  if (!Number.isFinite(value)) return ''
  return value > 0 && value < 0.000001 ? '<$0.000001' : '$' + value.toFixed(6)
}

function runSummary(run, t, lang) {
  const when = formatUtc(run.utc, lang)
  const count = run.total != null ? run.healthy + '/' + run.total : ''
  return [when, run.preset, t.resultLabels[run.outcome] || run.outcome, count].filter(Boolean).join(' · ')
}

function waitSummary(wait, t, lang) {
  const parts = [t.attempt + ' ' + wait.attempt, t.timing(wait.delay_s, wait.actual_ms)]
  if (wait.retry_after_s > 0) {
    const next = new Date((wait.ts + wait.retry_after_s) * 1000)
    const when = wait.ts && Number.isFinite(next.getTime()) ? next.toLocaleString(lang === 'vi' ? 'vi-VN' : 'en-US') : wait.retry_after_s + ' s'
    parts.push(t.nextRetry + ' ' + when)
  }
  return parts.join(' · ')
}

function RunHistory({ runs, t, lang }) {
  return h('div', { className: 'grid gap-2 py-3' },
    h('h4', { className: 'text-sm font-medium' }, t.history),
    runs.length === 0 && h('p', { className: 'text-xs text-muted-foreground' }, t.never),
    ...runs.map(run => h('details', { key: run.turn, className: 'text-xs' },
      h('summary', { className: 'cursor-pointer py-1.5' }, runSummary(run, t, lang)),
      ...run.calls.map((call, i) => h('div', { className: 'flex flex-wrap items-center gap-2 py-1 pl-3', key: i },
        h(StatusDot, { tone: call.outcome === 'ok' ? 'good' : 'bad' }),
        h('span', { className: 'break-all font-mono' }, call.label),
        h('span', { className: 'text-muted-foreground' },
          [t.attempt + ' ' + call.attempt, t.resultLabels[call.outcome] || call.outcome, call.status_code,
            Number.isFinite(call.latency_ms) ? call.latency_ms + ' ms' : '—',
            call.latency_source === 'batch' && t.timeEstimate].filter(Boolean).join(' · '))
      )),
      ...(run.waits || []).map(wait => h('div', { key: 'wait-' + wait.attempt, className: 'pl-3 py-1 text-muted-foreground tabular-nums' },
        waitSummary(wait, t, lang)
      )),
      Array.isArray(run.failed) && h('p', { className: 'pl-3 text-muted-foreground' },
        run.failed.map(reason => t.resultLabels[reason] || reason).join(' · '))
    ))
  )
}

function performanceRows(metrics, t) {
  const priced = metrics.priced_calls || 0
  let cost = '—'
  if (priced) {
    const amount = formatUsd(metrics.cost_usd) || '$0.000000'
    cost = metrics.included_calls === priced ? t.included : (metrics.estimated_calls ? t.est + ' ' : '') + amount
    if (priced < metrics.calls) cost += ' (' + priced + '/' + metrics.calls + ' ' + t.priced + ')'
  }
  const input = metrics.input_calls ? metrics.total_input_tokens : '—'
  const output = metrics.output_calls ? metrics.total_output_tokens : '—'
  const tokenTotals = metrics.input_calls || metrics.output_calls ? `${input} / ${output} (${metrics.usage_calls}/${metrics.calls})` : '—'
  const legacy = metrics.uncertain_usage_calls
  return [
    [t.success, metrics.success_pct == null ? '—' : metrics.success_pct + '% · ' + metrics.classified_calls],
    [t.speed, metrics.timed_calls ? metrics.p50_ms + ' / ' + metrics.p95_ms + ' ms' : '—'],
    [t.backupAttempts, String(metrics.backup_calls || 0)],
    [t.tokenTotals, legacy ? tokenTotals + ' · ' + t.legacyUsage(legacy) : tokenTotals],
    [t.spend, cost]
  ]
}

function Performance({ metrics, t }) {
  const rows = performanceRows(metrics, t)
  rows.splice(1, 0, [
    t.recovery,
    metrics.retried_runs ? metrics.recovery_pct + '% · ' + metrics.recovered_runs + '/' + metrics.retried_runs : '—'
  ])
  return h('div', { className: 'grid gap-2 py-3 text-xs' },
    h('h4', { className: 'font-medium' }, t.usageTitle),
    h('dl', { className: 'grid grid-cols-2 gap-3 sm:grid-cols-3' },
      ...rows.map(([label, value]) => h('div', { key: label, className: 'grid gap-1' },
        h('dt', { className: 'text-muted-foreground' }, label),
        h('dd', { className: 'font-medium tabular-nums' }, value)
      ))
    ),
    h('p', { className: 'text-muted-foreground' }, t.measureHint)
  )
}

function MetricGrid({ items, className }) {
  return h('div', { className }, ...items.map(item =>
    h('div', {
      key: item.key,
      className: 'rounded-lg border border-(--ui-stroke-secondary) bg-background/60 px-2.5 py-2 text-center'
    },
    h('div', { className: 'tabular-nums text-sm font-semibold text-foreground' }, String(item.val)),
    h('div', { className: 'text-xs text-muted-foreground' }, item.label))
  ))
}

function HistoryPanel({ ctx, profile, summary, t, lang }) {
  const [model, setModel] = useState('')
  const [days, setDays] = useState('90')
  const historyQuery = useQuery({
    queryKey: [...QUERY_ROOT, profile || 'default', 'history', days],
    queryFn: () => ctx.rest('/history?days=' + days),
    enabled: days !== '90',
    refetchInterval: 30000
  })
  const telemetry = days === '90' ? summary : historyQuery.isError ? null : historyQuery.data
  const counters = telemetry?.counters || {}
  const refTel = telemetry?.reference_telemetry || {}
  const statItems = [
    { key: 'retries', label: t.statRetries, val: counters.reference_retry ?? 0 },
    { key: 'switches', label: t.statSwitches, val: counters.reference_fallback_switched ?? 0 },
    { key: 'quorum', label: t.statQuorum, val: counters.quorum_accepted ?? 0 },
    { key: 'outages', label: t.statOutages, val: counters.reference_outage ?? 0 },
    { key: 'blocked', label: t.statBlocked, val: counters.aggregator_fallback_blocked ?? 0 }
  ]
  const telCalls = Number(refTel.calls || 0)
  const telKpis = [
    { key: 'hit', label: t.kpiCacheHit, val: telCalls > 0 ? `${Number(refTel.cache_hit_pct || 0).toFixed(1)}%` : '—' },
    { key: 'saved', label: t.kpiCallsSaved, val: String(counters.adaptive_fanout_skipped ?? 0) },
    { key: 'out', label: t.kpiAvgOutput, val: String(refTel.avg_measured_output_tokens ?? '—') },
    { key: 'prefix', label: t.kpiPrefixMatch, val: telCalls > 0 ? `${Number(refTel.avg_prefix_match_pct || 0).toFixed(1)}%` : '—' }
  ]
  const telModels = Array.isArray(refTel.by_model) ? refTel.by_model : []
  const filter = telModels.some(item => item.label === model) ? model : ''

  return h(
    Fragment,
    null,
    h('div', { className: 'flex flex-wrap items-center justify-between gap-2 py-3' },
      h(SegmentedControl, {
        value: days, sizing: 'content', onChange: value => { setModel(''); setDays(value) },
        options: ['1', '7', '30', '90'].map(id => ({ id, label: id === '1' ? t.today : id + ' ' + t.days }))
      }),
      days !== '90' && historyQuery.isFetching && h(Loader, null),
      days !== '90' && historyQuery.isError && h('div', { role: 'alert', className: 'flex items-center gap-2 text-xs' },
        t.historyError,
        h(Button, { variant: 'outline', size: 'sm', onClick: () => historyQuery.refetch() }, t.retryLoadBtn)
      )
    ),
    telemetry && h(Performance, { metrics: refTel, t }),
    telemetry?.strategic?.reviews > 0 && h('details', { className: 'py-3 text-xs' },
      h('summary', { className: 'cursor-pointer font-medium' }, t.reviewSummary(telemetry.strategic)),
      ...telemetry.strategic.recent.map((row, index) => {
        const priced = Number(row.task_priced || 0)
        let rowCost = ''
        if (priced > 0) {
          const amount = formatUsd(row.task_cost_usd)
          const label = row.task_included === priced ? t.included : (row.task_estimated ? t.est + ' ' : '') + (amount || '$' + row.task_cost_usd)
          rowCost = `${label} (${priced}/${row.task_calls})`
        } else if (row.task_calls) {
          rowCost = t.unknownCost
        }
        return h('div', { key: row.turn || `${row.task}-${row.utc}-${index}`, className: 'py-1 text-muted-foreground' },
          [row.preset, t.reviewStages[row.stage] || row.stage, t.verdictLabels[row.outcome] || row.outcome,
            row.outcome === 'SIMULATED' ? t.reviewEstimate(row.estimated_input_tokens) : t.taskUsage(row),
            row.task_calls > 0 && row.task_usage_calls != null && row.outcome !== 'SIMULATED' && t.usageCoverage(row.task_usage_calls, row.task_calls),
            rowCost, formatUtc(row.utc, lang)
          ].filter(Boolean).join(' · '))
      })
    ),
    telemetry && h(RunHistory, { runs: telemetry.turns || [], t, lang }),
    telemetry && h(MetricGrid, { items: statItems, className: 'grid grid-cols-2 gap-2 py-3 sm:grid-cols-5' }),
    h(Separator, null),
    telemetry && h(
      'div',
      { className: 'grid gap-2 py-3' },
      h('div', { className: 'text-xs font-medium text-foreground' }, t.telemetryHeading + ' · ' + t.attemptsFailed + ' ' + (refTel.failed || 0) + '/' + telCalls),
      h(MetricGrid, { items: telKpis, className: 'grid grid-cols-2 gap-2 sm:grid-cols-4' }),
      telModels.length > 0
        ? h(
            'div',
            { className: 'grid gap-1.5 pt-1' },
            telModels.length > 1 && h(Select, {
              value: filter || 'all', onValueChange: value => setModel(value === 'all' ? '' : value)
            },
            h(SelectTrigger, { className: 'w-full', 'aria-label': t.allModels }, h(SelectValue, null)),
            h(SelectContent, null,
              h(SelectItem, { value: 'all' }, t.allModels),
              ...telModels.map(item => h(SelectItem, { key: item.label, value: item.label }, item.label))
            )),
            ...telModels.filter(item => !filter || item.label === filter).map(m => {
              const diag = String(m.top_diagnosis || 'first_call')
              const diagText = t.diagLabels[diag] || diag
              const badgeVar = diag === 'hit' ? 'success' : diag.startsWith('miss_') ? 'warn' : 'outline'
              return h(
                'div',
                {
                  key: String(m.label),
                  className: 'flex flex-wrap items-center justify-between gap-2 rounded-lg bg-background/60 px-3 py-1.5 text-xs'
                },
                h('div', { className: 'grid min-w-0 gap-1' },
                  h('span', { className: 'break-all font-mono text-foreground' }, String(m.label)),
                  h('span', { className: 'text-muted-foreground tabular-nums' }, performanceRows(m, t).map(row => row.join(' ')).join(' · '))
                ),
                h(
                  'div',
                  { className: 'flex items-center gap-2' },
                  h('span', { className: 'text-muted-foreground' }, t.modelRowMeta(m.calls, m.cache_hit_pct, m.avg_measured_output_tokens, m.avg_latency_ms)),
                  h(Badge, { variant: badgeVar }, diagText)
                )
              )
            })
          )
        : h('p', { className: 'text-xs text-muted-foreground' }, t.telemetryEmpty)
    )
  )
}

function TrueMoASettingsPage({ ctx }) {
  const profile = useValue(host.state.profile)
  return h(ProfileSettings, { ctx, key: profile || 'default', profile })
}

function overrideGroups(fields, t) {
  const titles = {
    advisor_mode: t.advisorMode,
    advisor_budget: t.advisorBudget,
    simulate_advisor: t.simulate,
    review_decisions: t.decisions,
    review_before_release: t.beforeRelease,
    review_after_release: t.afterRelease,
    block_aggregator_fallback: t.blockSelfLabel,
    min_healthy_references: t.quorumTitle,
    sync_hermes_retries: t.retryModeTitle,
    custom_retries: t.retryModeTitle,
    ladder: t.retryModeTitle,
    max_wait_budget_s: t.budgetTitle,
    max_elapsed_s: t.elapsed,
    cooldown_s: t.cooldown,
    enable_secondary_fallback: t.backupToggleLabel,
    secondary_reference_model: t.backupModelsTitle,
    fallback_trigger_attempts: t.backupTriggerTitle,
    fallback_sticky_s: t.stickyTitle,
    adaptive_fanout: t.adaptiveLabel,
    adaptive_max_interval: t.adaptiveIntervalTitle,
    adaptive_cache_keepalive_s: t.keepaliveTitle,
    chunked_context_trim: t.chunkTrimLabel,
    concise_advisory: t.conciseLabel,
    guard_empty_responses: t.emptyGuardLabel
  }
  const groups = new Map()
  for (const field of fields) {
    const key = ['custom_retries', 'ladder'].includes(field) ? 'sync_hermes_retries' : field
    groups.set(key, titles[key] || key)
  }
  return [...groups]
}

function ProfileSettings({ ctx, profile }) {
  const [preset, setPreset] = useState('')
  return h(SettingsEditor, { ctx, activeProfile: profile, preset, setPreset, key: preset })
}

function SettingsEditor({ ctx, activeProfile, preset, setPreset }) {
  const qc = useQueryClient()
  const showChip = useValue($showStatusbarChip)
  const queryKey = useMemo(() => [...QUERY_ROOT, activeProfile || 'default', preset], [activeProfile, preset])
  const suffix = preset ? '?preset=' + encodeURIComponent(preset) : ''
  const [confirmReset, setConfirmReset] = useState(false)
  const [confirmPair, setConfirmPair] = useState(false)
  const stateQuery = useQuery({
    queryKey,
    queryFn: () => ctx.rest('/state' + suffix),
    refetchInterval: 30000
  })

  const snapshot = stateQuery.data
  const settings = snapshot?.settings || {}
  const serverLang = normalizeLang(settings.language)
  const [optimisticLang, setOptimisticLang] = useState(null)
  const lang = optimisticLang || serverLang
  const t = COPY[lang] || COPY.en

  const [ladderDraft, setLadderDraft] = useState('')
  const [backupModelDraft, setBackupModelDraft] = useState('')

  useEffect(() => {
    if (!preset && snapshot && !stateQuery.isError) {
      qc.setQueryData(statusKey(activeProfile), profileStatus(snapshot))
    }
  }, [qc, activeProfile, preset, snapshot, stateQuery.isError])

  useEffect(() => {
    setOptimisticLang(null)
    updatePaletteLanguage(serverLang)
  }, [serverLang])

  useEffect(() => {
    updatePaletteLanguage(lang)
  }, [lang])

  const serializedLadder = Array.isArray(settings.ladder) ? settings.ladder.join(', ') : '15, 30, 60, 60, 60'
  useEffect(() => {
    setLadderDraft(serializedLadder)
  }, [serializedLadder])

  useEffect(() => {
    setBackupModelDraft(String(settings.secondary_reference_model || ''))
  }, [settings.secondary_reference_model])

  const patchMutation = useMutation({
    mutationFn: ({ path = '/settings', body = {}, toastText = '', reset = false }) => {
      const globalEdit = 'language' in body || 'enabled' in body
      const scope = globalEdit ? '' : suffix
      const url = path + scope + (reset ? '&reset=true' : '')
      return ctx.rest(url, { method: 'POST', body }).then(data => ({ data, toastText }))
    },
    onSuccess: ({ data, toastText }) => {
      if ((data.selected_preset || '') === preset) qc.setQueryData(queryKey, data)
      setConfirmReset(false)
      setConfirmPair(false)
      if (!data.selected_preset) qc.setQueryData(statusKey(activeProfile), profileStatus(data))
      if (data.selected_preset || preset) qc.invalidateQueries({ queryKey: [...QUERY_ROOT, activeProfile || 'default'] })
      if (data.reverify && !data.status.installed) host.notifyError(t.badgeFault)
      else if (toastText) host.notify(toastText)
    },
    onError: err => {
      setOptimisticLang(null)
      host.notifyError(err instanceof Error ? err.message : String(err))
    }
  })

  const busy = patchMutation.isPending

  if (stateQuery.isLoading && !snapshot) {
    return h(
      'div',
      { className: 'flex min-h-56 items-center justify-center p-8' },
      h(Loader, null)
    )
  }

  if (stateQuery.isError && (!snapshot || preset)) {
    const errMsg = stateQuery.error instanceof Error ? stateQuery.error.message : String(stateQuery.error)
    return h(
      'div',
      { className: 'p-6' },
      h(
        ErrorState,
        { title: t.errorTitle, description: errMsg },
        h(
          'div',
          { className: 'flex justify-center gap-2' },
          h(Button, { size: 'sm', onClick: () => void stateQuery.refetch() }, t.retryLoadBtn),
          preset && h(Button, { size: 'sm', onClick: () => setPreset('') }, t.back)
        )
      )
    )
  }

  const gateStatus = snapshot?.status || {}
  const nativeCompat = snapshot?.native_compatibility || {}
  const nativeActive = Boolean(nativeCompat.native_active ?? (gateStatus.mode === 'native_hooks'))
  const nativeStrategicList = [
    ...(nativeCompat.strategic_default ? [t.global] : []),
    ...(Array.isArray(nativeCompat.strategic_overrides) ? nativeCompat.strategic_overrides : [])
  ]
  const schedule = snapshot?.schedule || { source: 'manual', attempts: 6, effective_ladder: [15, 30, 60, 60, 60], total_sleep_s: 225 }
  const doctor = snapshot?.doctor || { ok: true, has_warnings: false, checks: [] }
  const recent = snapshot?.telemetry?.turns?.[0]
  const enabled = Boolean(settings.enabled)
  const strategic = settings.advisor_mode === 'strategic'
  const isArmed = enabled && gateStatus.installed && (doctor.capabilities?.worker ?? doctor.ready ?? doctor.ok) && !stateQuery.isError
  const backupDirty = backupModelDraft.trim() !== String(settings.secondary_reference_model || '').trim()
  const modeKey =
    Number(settings.custom_retries) > 0 ? 'custom' : settings.sync_hermes_retries ? 'sync' : 'manual'

  const commitPatch = (body, toastText = t.savedToast) => {
    patchMutation.mutate({ path: '/settings', body, toastText })
  }

  const handleLanguageSwitch = nextLang => {
    const normalized = normalizeLang(nextLang)
    if (normalized === lang) return
    setOptimisticLang(normalized)
    const nextCopy = COPY[normalized] || COPY.en
    patchMutation.mutate({
      path: '/settings',
      body: { language: normalized },
      toastText: nextCopy.savedToast
    })
  }

  const handleRetryModeChange = nextMode => {
    if (nextMode === modeKey) return
    if (nextMode === 'manual') {
      commitPatch({ sync_hermes_retries: false, custom_retries: 0 })
    } else if (nextMode === 'sync') {
      commitPatch({ sync_hermes_retries: true, custom_retries: 0 })
    } else {
      commitPatch({ sync_hermes_retries: false, custom_retries: 5 })
    }
  }

  const saveManualLadder = () => {
    const parts = ladderDraft
      .split(',')
      .map(s => s.trim())
      .filter(Boolean)
    if (parts.length === 0 || parts.length > 24) {
      host.notifyError(t.manualInvalid)
      return
    }
    const nums = parts.map(item => Number(item))
    if (nums.some(n => !Number.isFinite(n) || n < 0)) {
      host.notifyError(t.manualInvalid)
      return
    }
    commitPatch({ ladder: nums, sync_hermes_retries: false, custom_retries: 0 })
  }

  const saveBackupModels = () => {
    const models = backupModelDraft.trim()
    commitPatch(models ? { secondary_reference_model: models } : { secondary_reference_model: '', enable_secondary_fallback: false })
  }

  const seamBadgeText =
    gateStatus.mode === 'native_hooks'
      ? `v${gateStatus.plugin_version} · ${t.badgeNative}`
      : `v${gateStatus.plugin_version} · ${t.badgeSeams((gateStatus.wrapped || []).length, Number(gateStatus.total_seams) || 0)}`

  const doctorBadge = !doctor.ok
    ? h(Badge, { variant: 'destructive' }, t.verdictIssues)
    : doctor.has_warnings
      ? h(Badge, { variant: 'warn' }, t.verdictWarnings)
      : h(Badge, { variant: 'success' }, t.verdictHealthy)

  const currentInterval = Number(settings.adaptive_max_interval ?? 5)
  const intervalChoices = Array.from(new Set([2, 3, 4, 5, 8, 10, 15, 20, currentInterval])).sort((a, b) => a - b)
  const currentSticky = Number(settings.fallback_sticky_s ?? 300)
  const stickyChoices = Array.from(new Set([0, 120, 300, 600, 900, currentSticky])).sort((a, b) => a - b)

  return h(
    'div',
    { className: 'grid max-w-3xl gap-5 pb-8' },
    h(
      'div',
      { className: 'grid gap-3 rounded-xl border border-(--ui-stroke-secondary) bg-(--ui-bg-secondary)/40 p-4' },
      h(
        'div',
        { className: 'flex flex-wrap items-center justify-between gap-3' },
        h(
          'div',
          { className: 'flex flex-wrap items-center gap-2' },
          h('h2', { className: 'text-base font-semibold text-foreground' }, 'True MoA'),
          h(Badge, { variant: !enabled || (isArmed && doctor.capabilities?.limited) ? 'muted' : isArmed ? 'success' : 'destructive' },
            !enabled ? t.badgePaused : isArmed ? doctor.capabilities?.label || t.badgeArmed : t.badgeFault),
          h(Badge, { variant: 'outline' }, seamBadgeText)
        ),
        h(
          'div',
          { className: 'flex flex-wrap items-center gap-2' },
          h(SegmentedControl, {
            sizing: 'content',
            value: lang,
            disabled: busy,
            onChange: handleLanguageSwitch,
            options: [
              { id: 'en', label: 'English' },
              { id: 'vi', label: 'Tiếng Việt' }
            ]
          }),
          h(
            Button,
            {
              size: 'sm',
              variant: 'outline',
              disabled: busy,
              onClick: () => patchMutation.mutate({ path: '/doctor', body: {}, toastText: t.doctorToast })
            },
            t.runDoctorBtn
          )
        )
      ),
      h('p', { className: 'text-xs leading-relaxed text-muted-foreground' }, t.pageSubtitle),
      h('div', { className: 'grid gap-1 text-xs' },
        h('span', null, [t.profile + ' ' + (activeProfile || gateStatus.profile),
          doctor.preset && (doctor.capabilities ? doctor.preset : t.effective(doctor.preset,
            doctor.configured_attempts ?? schedule.attempts, doctor.preview?.attempts ?? doctor.attempts)),
          t.readyCount + ' ' + doctor.required + '/' + doctor.advisors].filter(Boolean).join(' · ')),
        doctor.capabilities && h('span', null, doctor.capabilities.detail),
        h('span', { className: 'text-muted-foreground' }, recent ? t.latest + ' · ' + runSummary(recent, t, lang) : t.never),
        enabled && !isArmed && h('p', { role: 'alert' }, stateQuery.isError ? t.errorTitle : doctor.checks.find(check => check.level === 'fail')?.detail || t.badgeFault)
      )
    ),

    h(
      SectionCard,
      { title: t.sectionCore, description: t.sectionCoreDesc },
      snapshot.presets?.length > 0 && h('div', { className: 'grid gap-2 py-3' },
        h(ListRow, {
          title: t.scope,
          description: preset ? t.inherit : t.globalGate,
          action: h(Select, {
            disabled: busy, value: preset ? 'preset:' + preset : 'profile',
            onValueChange: value => setPreset(value === 'profile' ? '' : value.slice(7))
          },
          h(SelectTrigger, { className: 'w-52', 'aria-label': t.scope }, h(SelectValue, null)),
          h(SelectContent, null,
            h(SelectItem, { value: 'profile' }, t.global),
            ...snapshot.presets.map(name => h(SelectItem, { value: 'preset:' + name, key: name }, name))
          ))
        }),
        preset && (snapshot.overrides || []).length > 0 && h('div', { className: 'grid gap-2 text-xs text-muted-foreground' },
          h('div', { className: 'flex flex-wrap items-center justify-between gap-2' },
            h('span', { className: 'font-medium' }, t.custom),
            h('div', { className: 'flex items-center gap-2' },
              h(Button, {
                size: 'sm', variant: 'outline', disabled: busy || confirmPair,
                onClick: () => confirmReset ? patchMutation.mutate({ reset: true, toastText: t.savedToast }) : setConfirmReset(true)
              }, confirmReset ? t.confirmReset : t.reset),
              confirmReset && h(Button, { size: 'sm', variant: 'ghost', onClick: () => setConfirmReset(false) }, t.cancel)
            )
          ),
          ...overrideGroups(snapshot.overrides, t).map(([field, title]) =>
            h('div', { key: field, className: 'flex flex-wrap items-center justify-between gap-2' },
              h('span', null, title),
              h(Button, {
                size: 'sm', variant: 'ghost', disabled: busy || confirmReset || confirmPair,
                'aria-label': t.inheritLabel(title),
                onClick: () => {
                  if (snapshot.paired_restores?.includes(field)) setConfirmPair(true)
                  else commitPatch({ inherit_fields: [field] })
                }
              }, t.inheritField)
            )
          ),
          confirmPair && h('div', { role: 'group', 'aria-label': t.restorePair, className: 'grid gap-2' },
            h('p', null, t.pairHint),
            h('div', { className: 'flex flex-wrap gap-2' },
              h(Button, { size: 'sm', variant: 'outline', disabled: busy, onClick: () => setConfirmPair(false) }, t.cancel),
              h(Button, { size: 'sm', disabled: busy, onClick: () => commitPatch({ inherit_fields: BACKUP_FIELDS }) }, t.restorePair)
            )
          )
        )
      ),
      h(ListRow, {
        title: t.advisorMode,
        description: nativeActive ? t.advisorModeHelp + ' ' + t.strategicNative : t.advisorModeHelp,
        action: h(Select, {
          disabled: busy, value: settings.advisor_mode || 'classic',
          onValueChange: value => commitPatch({ advisor_mode: value })
        },
        h(SelectTrigger, { className: 'w-52', 'aria-label': t.advisorMode }, h(SelectValue, null)),
        h(SelectContent, null,
          h(SelectItem, { value: 'classic' }, 'Classic MoA'),
          h(SelectItem, { value: 'strategic', disabled: nativeActive }, t.strategic)
        ))
      }),
      nativeActive && (strategic || nativeCompat.any_strategic) && h('p', { role: 'alert', className: 'py-2 text-xs' },
        nativeStrategicList.length ? t.strategicNativePresets(nativeStrategicList.join(', ')) : t.strategicNative),
      strategic && h(Fragment, null,
        h('div', { className: 'grid gap-1 py-3 text-xs' },
          h('div', null, t.worker + ' · ' + (snapshot.worker || '—')),
          h('div', null, t.reviewers + ' · ' + ((snapshot.reviewers || []).join(', ') || '—')),
          h('span', { className: 'text-muted-foreground' }, t.roleHelp)
        ),
        h(NumericSetting, {
          title: t.advisorBudget, description: t.callHelp, value: settings.advisor_budget, max: 32,
          onSave: value => commitPatch({ advisor_budget: value }), t, busy, error: t.callRange
        }),
        ...[
          ['simulate_advisor', t.simulate, t.simulateHelp],
          ['review_decisions', t.decisions, t.decisionsHelp],
          ['review_before_release', t.beforeRelease, t.beforeHelp],
          ['review_after_release', t.afterRelease, t.afterHelp]
        ].map(([field, label, description]) => h(ToggleRow, {
          key: field, label, description, checked: Boolean(settings[field]), disabled: busy,
          onChange: on => commitPatch({ [field]: on })
        }))
      ),
      h(ToggleRow, {
        label: t.enabledLabel,
        description: preset ? t.globalGate : strategic ? t.enabledStrategicDesc : t.enabledDesc,
        checked: enabled,
        disabled: busy,
        onChange: on => commitPatch({ enabled: on })
      }),
      !strategic && h(ToggleRow, {
        label: t.blockSelfLabel,
        description: t.blockSelfDesc,
        checked: Boolean(settings.block_aggregator_fallback),
        disabled: busy,
        onChange: on => commitPatch({ block_aggregator_fallback: on })
      }),
      h(ListRow, {
        title: t.quorumTitle,
        description: t.quorumDesc,
        action: h(
          Select,
          {
            disabled: busy, value: String(settings.min_healthy_references ?? 0),
            onValueChange: val => commitPatch({ min_healthy_references: Number(val) })
          },
          h(SelectTrigger, { className: 'w-60', 'aria-label': t.quorumTitle }, h(SelectValue, null)),
          h(
            SelectContent,
            null,
            h(SelectItem, { value: '0' }, t.quorumAll),
            ...[1, 2, 3, 4, 5, 6, 7, 8].map(n =>
              h(SelectItem, { key: String(n), value: String(n), disabled: Boolean(preset) && n > doctor.advisors }, t.quorumMin(n))
            )
          )
        )
      })
    ),

    h(
      SectionCard,
      { title: t.sectionRetry, description: t.sectionRetryDesc },
      h(ListRow, {
        title: t.retryModeTitle,
        description: t.retryModeDesc,
        action: h(SegmentedControl, {
          sizing: 'content',
          value: modeKey,
          disabled: busy,
          onChange: handleRetryModeChange,
          options: [
            { id: 'manual', label: t.modeManual },
            { id: 'sync', label: t.modeSync },
            { id: 'custom', label: t.modeCustom }
          ]
        })
      }),
      modeKey === 'manual' &&
        h(ListRow, {
          title: t.manualTitle,
          description: t.manualDesc,
          action: h(
            'div',
            { className: 'flex items-center gap-2' },
            h(Input, {
              className: 'w-48 font-mono text-xs',
              value: ladderDraft,
              placeholder: t.manualPlaceholder,
              disabled: busy,
              onChange: e => setLadderDraft(e.target.value),
              onKeyDown: e => {
                if (isSubmitEnter(e)) {
                  e.preventDefault()
                  saveManualLadder()
                }
              }
            }),
            h(
              Button,
              {
                size: 'sm',
                variant: ladderDraft.trim() !== serializedLadder.trim() ? 'default' : 'secondary',
                disabled: busy,
                onClick: saveManualLadder
              },
              t.saveBtn
            )
          )
        }),
      modeKey === 'sync' &&
        h(ListRow, {
          title: t.syncInfoTitle,
          description: t.syncInfoDesc
        }),
      modeKey === 'custom' &&
        h(NumericSetting, {
          title: t.customTitle, description: t.customDesc, value: settings.custom_retries, min: 1, max: 25, error: t.customInvalid,
          onSave: value => commitPatch({ custom_retries: value, sync_hermes_retries: false }), t, busy
        }),
      h(
        'div',
        { className: 'py-2.5 text-xs text-muted-foreground' },
        h('span', { className: 'font-medium text-foreground' }, (preset ? t.activeScheduleLabel : t.defaultSchedule) + ' · '),
        t.activeScheduleSummary(
          schedule.attempts ?? 1,
          Array.isArray(schedule.effective_ladder) ? schedule.effective_ladder : [],
          schedule.total_sleep_s ?? 0
        ),
        schedule.preview && h('div', { className: 'grid gap-1 pt-2' },
          h('span', { className: 'font-medium text-foreground' },
            (strategic ? t.consultPreview : t.previewTitle) + ' · ' + t.previewCount(schedule.preview.attempts, Number(schedule.preview.total_sleep_s.toFixed(3)))),
          schedule.release_preview && h('span', { className: 'font-medium text-foreground' },
            t.releasePreview + ' · ' + t.previewCount(schedule.release_preview.attempts, Number(schedule.release_preview.total_sleep_s.toFixed(3)))),
          (schedule.preview.limited_by === 'elapsed' || schedule.release_preview?.limited_by === 'elapsed') && h('span', null, t.previewElapsed),
          (schedule.preview.limited_by === 'calls' || schedule.release_preview?.limited_by === 'calls') && h('span', null, t.previewCalls),
          ((schedule.preview.total_sleep_s < schedule.total_sleep_s && !['elapsed', 'calls'].includes(schedule.preview.limited_by)) ||
            (schedule.release_preview && schedule.release_preview.total_sleep_s < schedule.total_sleep_s && !['elapsed', 'calls'].includes(schedule.release_preview.limited_by))) && h('span', null, t.previewWait),
          h('span', null, t.previewHelp)
        )
      ),
      h(NumericSetting, {
        title: t.budgetTitle, description: t.budgetDesc, value: settings.max_wait_budget_s ?? 0,
        onSave: value => commitPatch({ max_wait_budget_s: value }), t, busy
      }),
      h(NumericSetting, {
        title: t.elapsed, description: t.elapsedHelp, value: settings.max_elapsed_s ?? 0,
        onSave: value => commitPatch({ max_elapsed_s: value }), t, busy
      }),
      h(NumericSetting, {
        title: t.cooldown, description: t.cooldownHelp, value: settings.cooldown_s ?? 0, max: 3600, error: t.keepaliveInvalid,
        onSave: value => commitPatch({ cooldown_s: value }), t, busy
      })
    ),

    h('details', null,
      h('summary', { className: 'cursor-pointer py-2 text-sm font-semibold' }, t.advanced),
      h('div', { className: 'grid gap-5 pt-2' },
        h(
          SectionCard,
          { title: t.sectionBackup, description: t.sectionBackupDesc },
          h(ToggleRow, {
            label: t.backupToggleLabel,
            description: t.backupToggleDesc,
            checked: Boolean(settings.enable_secondary_fallback),
            disabled: busy || (!settings.enable_secondary_fallback && (backupDirty || !settings.secondary_reference_model)),
            onChange: on => commitPatch({ enable_secondary_fallback: on })
          }),
          h(BackupList, {
            draft: backupModelDraft, update: setBackupModelDraft, save: saveBackupModels, busy, t, profile: activeProfile, dirty: backupDirty
          }),
          Boolean(settings.enable_secondary_fallback) &&
            h(
              Fragment,
              null,
              h(ListRow, {
                title: t.backupTriggerTitle,
                description: t.backupTriggerDesc,
                action: h(
                  Select,
                  {
                    disabled: busy, value: String(settings.fallback_trigger_attempts ?? 2),
                    onValueChange: val => commitPatch({ fallback_trigger_attempts: Number(val) })
                  },
                  h(SelectTrigger, { className: 'w-52', 'aria-label': t.backupTriggerTitle }, h(SelectValue, null)),
                  h(
                    SelectContent,
                    null,
                    ...[1, 2, 3, 4, 5, 6, 7, 8, 9, 10].map(n =>
                      h(SelectItem, { key: String(n), value: String(n) }, t.backupTriggerOption(n))
                    )
                  )
                )
              }),
              h(ListRow, {
                title: t.stickyTitle,
                description: t.stickyDesc,
                action: h(
                  Select,
                  {
                    disabled: busy, value: String(currentSticky),
                    onValueChange: val => commitPatch({ fallback_sticky_s: Number(val) })
                  },
                  h(SelectTrigger, { className: 'w-52', 'aria-label': t.stickyTitle }, h(SelectValue, null)),
                  h(
                    SelectContent,
                    null,
                    ...stickyChoices.map(secs =>
                      h(SelectItem, { key: String(secs), value: String(secs) }, secs === 0 ? t.stickyOff : t.stickyOption(secs))
                    )
                  )
                )
              })
            )
        ),

        h(
          SectionCard,
          { title: t.sectionSmart, description: t.sectionSmartDesc },
          !strategic && h(ToggleRow, {
            label: t.adaptiveLabel,
            description: t.adaptiveDesc,
            checked: Boolean(settings.adaptive_fanout),
            disabled: busy,
            onChange: on => commitPatch({ adaptive_fanout: on })
          }),
          !strategic && Boolean(settings.adaptive_fanout) &&
            h(
              Fragment,
              null,
              h(ListRow, {
                title: t.adaptiveIntervalTitle,
                description: t.adaptiveIntervalDesc,
                action: h(
                  Select,
                  {
                    disabled: busy, value: String(currentInterval),
                    onValueChange: val => commitPatch({ adaptive_max_interval: Number(val) })
                  },
                  h(SelectTrigger, { className: 'w-48', 'aria-label': t.adaptiveIntervalTitle }, h(SelectValue, null)),
                  h(
                    SelectContent,
                    null,
                    ...intervalChoices.map(n =>
                      h(SelectItem, { key: String(n), value: String(n) }, t.adaptiveIntervalOption(n))
                    )
                  )
                )
              }),
              h(NumericSetting, {
                title: t.keepaliveTitle, description: t.keepaliveDesc, value: settings.adaptive_cache_keepalive_s ?? 240,
                max: 3600, error: t.keepaliveInvalid, onSave: value => commitPatch({ adaptive_cache_keepalive_s: value }), t, busy
              })
            ),
          h(ToggleRow, {
            label: t.chunkTrimLabel,
            description: t.chunkTrimDesc,
            checked: settings.chunked_context_trim !== false,
            disabled: busy,
            onChange: on => commitPatch({ chunked_context_trim: on })
          }),
          !strategic && h(ToggleRow, {
            label: t.conciseLabel,
            description: t.conciseDesc,
            checked: Boolean(settings.concise_advisory),
            disabled: busy,
            onChange: on => commitPatch({ concise_advisory: on })
          }),
          !strategic && h(ToggleRow, {
            label: t.emptyGuardLabel,
            description: t.emptyGuardDesc,
            checked: settings.guard_empty_responses !== false,
            disabled: busy,
            onChange: on => commitPatch({ guard_empty_responses: on })
          })
        )
      )
    ),

    h(
      SectionCard,
      {
        title: t.sectionHealth,
        description: t.sectionHealthDesc,
        badge: h(
          'div',
          { className: 'flex items-center gap-2' },
          doctorBadge,
          h(
            Button,
            {
              size: 'sm',
              variant: 'ghost',
              disabled: busy,
              onClick: () => patchMutation.mutate({ path: '/reverify', body: {}, toastText: t.reverifyToast })
            },
            t.reverifyBtn
          )
        )
      },
      h(
        'div',
        { className: 'grid gap-2 py-2.5' },
        ...(Array.isArray(doctor.checks) ? doctor.checks : []).map(chk => {
          const tone = chk.level === 'ok' ? 'good' : chk.level === 'warn' ? 'warn' : 'bad'
          const label = t.checkLabels[chk.id] || chk.name
          return h(
            'div',
            {
              key: chk.id,
              className: 'flex items-start justify-between gap-3 rounded-lg bg-background/60 px-3 py-2 text-xs'
            },
            h(
              'div',
              { className: 'flex items-center gap-2 font-medium text-foreground' },
              h(StatusDot, { tone }),
              h('span', null, label)
            ),
            h('span', { className: 'min-w-0 break-words text-right text-muted-foreground' }, chk.detail)
          )
        })
      ),
      h(OfflineCheck, { key: activeProfile, ctx, t }),
      h(HistoryPanel, { ctx, profile: activeProfile, summary: snapshot.telemetry, t, lang }),
      h(Separator, null),
      h(ToggleRow, {
        label: t.statusbarToggleLabel,
        description: t.statusbarToggleDesc,
        checked: Boolean(showChip),
        onChange: next => {
          ctx.storage.set(STORAGE_STATUSBAR_KEY, Boolean(next))
          $showStatusbarChip.set(Boolean(next))
        }
      })
    )
  )
}

function TrueMoAStatusbarChip({ ctx }) {
  const showChip = useValue($showStatusbarChip)
  const activeProfile = useValue(host.state.profile)
  const stateQuery = useQuery({
    queryKey: statusKey(activeProfile),
    queryFn: () => ctx.rest('/status'),
    staleTime: 30000,
    refetchInterval: showChip ? 60000 : false
  })

  const status = stateQuery.data
  useEffect(() => {
    if (status?.language) updatePaletteLanguage(status.language)
  }, [activeProfile, status?.language])

  if (!showChip || (!status && !stateQuery.isError)) return null
  const t = COPY[normalizeLang(status?.language)] || COPY.en
  const enabled = Boolean(status?.enabled)
  const capabilities = status?.capabilities
  const fault = stateQuery.isError || (enabled && (!(capabilities?.worker ?? status.ready) || !status.installed))
  const tone = fault ? 'bad' : !enabled ? 'muted' : status.has_warnings ? 'warn' : 'good'
  const tooltip = fault ? t.chipFaultTip : enabled ? capabilities?.detail || t.chipTipArmed : t.chipTipPaused
  return h(
    Tip,
    { label: tooltip },
    h(
      'button',
      {
        type: 'button',
        onClick: () => host.navigate(pluginSettingsHref(`${PLUGIN_ID}:${SETTINGS_PAGE_ID}`)),
        className: cn(
          'inline-flex items-center gap-1.5 rounded px-1.5 py-0.5 text-xs text-muted-foreground transition-colors hover:bg-(--chrome-action-hover) hover:text-foreground'
        )
      },
      h(StatusDot, { tone }),
      h('span', { className: 'tabular-nums' }, fault ? t.chipFault : enabled ? capabilities?.label || t.chipArmed : t.chipPaused)
    )
  )
}

export default {
  id: PLUGIN_ID,
  name: 'True MoA',
  description: 'Bilingual settings and offline health check for Mixture of Agents strict protection.',
  register(ctx) {
    $showStatusbarChip.set(Boolean(ctx.storage.get(STORAGE_STATUSBAR_KEY, true)))

    let disposePalette = null
    let activePaletteLang = null

    const syncPalette = rawLang => {
      const norm = normalizeLang(rawLang)
      if (disposePalette && activePaletteLang === norm) return
      if (disposePalette) disposePalette()
      activePaletteLang = norm
      const copy = COPY[norm] || COPY.en
      disposePalette = ctx.registerMany([
        {
          id: 'open-settings',
          area: PALETTE_AREA,
          data: {
            id: 'open-settings',
            label: copy.paletteOpen,
            icon: icons.Shield || icons.Activity,
            keywords: ['moa', 'true-moa', 'advisor', 'doctor', 'language', 'vietnamese', 'tieng viet'],
            run: () => host.navigate(pluginSettingsHref(`${PLUGIN_ID}:${SETTINGS_PAGE_ID}`))
          }
        },
        {
          id: 'toggle-protection',
          area: PALETTE_AREA,
          data: {
            id: 'toggle-protection',
            label: copy.paletteToggle,
            icon: icons.Shield || icons.RefreshCw,
            keywords: ['moa', 'true-moa', 'strict', 'toggle', 'arm', 'pause'],
            run: () => {
              ctx
                .rest('/status')
                .then(cur => {
                  const nextEnabled = !cur.enabled
                  const lang = normalizeLang(cur.language)
                  syncPalette(lang)
                  return ctx.rest('/settings', { method: 'POST', body: { enabled: nextEnabled } }).then(() => {
                    syncCaches()
                    host.notify((COPY[lang] || COPY.en).savedToast)
                  })
                })
                .catch(err => host.notifyError(err instanceof Error ? err.message : String(err)))
            }
          }
        }
      ])
    }

    const syncCaches = () => {
      queryClient.invalidateQueries({ queryKey: QUERY_ROOT })
    }

    updatePaletteLanguage = syncPalette
    syncPalette('en')

    ctx.onEvent(`plugin.${PLUGIN_ID}.updated`, syncCaches)
    ctx.onEvent(`plugin.${PLUGIN_ID}.settings.changed`, syncCaches)

    ctx.registerSettingsPage?.({
      id: SETTINGS_PAGE_ID,
      title: 'True MoA',
      icon: 'shield',
      order: 12,
      render: () => h(TrueMoASettingsPage, { ctx })
    })

    ctx.register({
      id: 'statusbar-chip',
      area: STATUSBAR_AREAS.right,
      order: 46,
      render: () => h(TrueMoAStatusbarChip, { ctx })
    })
  }
}
