"""Bilingual message catalog (English default + Vietnamese) for True MoA."""

from __future__ import annotations

from typing import Any

from . import state

SUPPORTED_LANGUAGES = state.SUPPORTED_LANGUAGES
DEFAULT_LANGUAGE = state.DEFAULT_LANGUAGE
is_supported_language = state.is_supported_language
normalize_language = state.normalize_language

MESSAGES: dict[str, dict[str, str]] = {
    "en": {
        "doctor_alias": "{models} resolve to the same endpoint and model. Choose independent advisors.",
        "doctor_shared_role": "{models} share a model. Self-answer protection is off, so this advisor is not independent.",
        "legacy_files": "Extra files remain in {path}. Review them before moving them out of the plugin.",
        "context_limit": "The current task exceeds the advisor context window. Shorten it or choose a larger model window.",
        "cooldown": "The advisor is temporarily paused. Try again after the cooldown.",
        "doctor_aux_conflict": "Hermes fallback {models} overlaps the aggregator or an advisor. Edit auxiliary.moa_reference.fallback_chain.",
        "doctor_budget": "Scheduled waits of {wait:g}s meet or exceed the Hermes inactivity timeout of {timeout:g}s. Reduce the schedule or set a shorter advisor budget. The plugin sends heartbeats while waiting.",
        "doctor_cache_disabled": "Hermes prompt caching is off. Disable advisor keepalive or enable caching in Hermes.",
        "doctor_cache_gap": "The {gap}s refresh interval reaches the configured {ttl}s cache lifetime. Shorten keepalive.",
        "doctor_changed": "Hermes integration changed at {names}. Re-verify the gate and check the installed Hermes version.",
        "doctor_unknown_preset": "This preset is unavailable. Refresh the preset list.",
        "provider_unavailable": "Check the provider name and address in Hermes for {providers}.",
        "doctor_fix_backup": "Choose different backup models or disable failover.",
        "doctor_unreachable": "The backup requires {threshold} failures, but the schedule allows only {attempts} calls. Increase attempts or lower the threshold.",
        "doctor_health_ready": "No routing conflicts detected.",
        "doctor_routes": "Model routing",
        "doctor_catalog_aggregator": "Aggregator {models} is absent from the provider's saved catalog. Check the model ID or refresh the catalog in Hermes.",
        "doctor_catalog_advisor": "Advisor IDs missing from the saved catalog include {models}. Check the IDs or refresh the catalog in Hermes.",
        "doctor_catalog_backup": "Backup IDs missing from the saved catalog include {models}. Check the IDs or refresh the catalog in Hermes.",
        "insufficient_advisors": "Too few enabled advisors for the requested quorum",
        "duplicate_advisors": "The same advisor appears more than once",
        "aggregator_collision": "An advisor matches the aggregator",
        "invalid_route": "Set a provider and model for the aggregator and each advisor in Hermes.",
        "policy_changed": "The preset, route or protection policy changed. Select the preset and retry.",
        "review_capacity": "All review slots are occupied. Finish pending checks and retry.",
        "review_budget": "Advisor budget exhausted. Check the preset limit.",
        "review_invalid": "The advisor returned an invalid verdict. Retry the consultation.",
        "review_unavailable": "The advisor is unavailable. Check the preset and retry.",
        "missing_guidance": "No usable advice reached the main request",
        "inactive_gate": "Integration incomplete. Re-verify True MoA.",
        "advisor_batch": "The advisor batch could not complete",
        "elapsed_budget": "Advisor time budget exhausted",
        "quorum_impossible": "{required} required, {available} active. Enable more advisors or lower the minimum.",
        "fb_conflict": "Choose a backup different from the aggregator and the active advisors.",
        "fb_required": "Choose a backup before enabling failover.",
        "strategic_mode_label": "Strategic Advisor",
        "strategic_native": "Strategic Advisor requires the in-process Hermes integration.",
        "strategic_native_presets": "Strategic Advisor is configured on preset(s) {presets}, which require in-process Hermes integration.",
        "shell_release_approve": "True MoA verified pre-release checks for {command}. Confirm to run this release command.",
        "review_hold": "True MoA stopped this operation ({reason}). Check the exact target, review evidence and advisor budget.",
        "advisor_status": "Advisor mode · {mode} · {budget} calls per turn · simulation {simulation}",
        "fb_inherited_empty": "This change would leave failover on with no backup in preset “{preset}”. Choose a backup or turn off failover in that preset first.",
        "settings_invalid": "Check the value of {field} and try again.",
        "save_failed": "Settings could not be saved. Check write permissions and try again.",
        "usage": (
            "usage: /true-moa on | off | status | smart | cache | retry | report | doctor | "
            "lang [en | vi] | ladder [sync | custom <N> | <s1,s2,...>] | "
            "fallback [off | [<attempts>] <provider:model[,...]>] | quorum [all | <1..8>]"
        ),
        "lang_current": "true-moa language: English (en). Switch with `/true-moa lang vi`.",
        "lang_set": "True MoA language set to English (en).",
        "lang_invalid": "usage: /true-moa lang [en | vi]",
        "status_armed": "ARMED",
        "cap_ready": "Strategic Advisor",
        "cap_simulation": "MoA simulation",
        "cap_worker": "Worker only",
        "cap_limited": "Limited release checks",
        "capabilities": "Worker {worker} · Consultation {consult} · Pre-release {before} · Post-release {after} · Budget {budget} · Release minimum {minimum}",
        "capabilities_core": "Worker {worker} · Consultation {consult} · Release checkpoints {release} · Budget {budget}",
        "preview_calls": "The consultation budget allows {attempts} attempt(s) per advisor with {wait:g}s of waits.",
        "classic_preview": "Configured attempts per advisor · {configured}. Forecast for immediate failures · {attempts} with {wait:g}s of waiting.",
        "preview_consult": "Consultation · {attempts} per advisor · {wait:g}s wait.",
        "preview_release": "Pre-release · {attempts} per advisor · {wait:g}s wait.",
        "status_not_ready": "NOT READY",
        "status_standby": "STANDBY (stock fail-open)",
        "status_uninstalled": "NOT INSTALLED",
        "status_mode_native": "native hooks",
        "status_mode_seams": "{count}/{total} seam(s)",
        "status_quorum_all": "all enabled advisors required",
        "status_quorum_min": "at least {count} healthy advisor(s)",
        "status_blocked": "blocked (main model never impersonates advisors)",
        "status_allowed": "allowed",
        "status_fb_enabled": "switches to {models} after {attempts} failure(s) (warm pin {sticky}s)",
        "status_fb_disabled": "disabled (primary advisors only)",
        "status_cache_unconditional": "active (failed/empty advisor responses are never cached)",
        "status_smart_summary": "adaptive {adaptive} · chunk-trim {trim} · concise {concise} · empty-guard {empty}",
        "status_budget_cap": " (cap {budget:g}s)",
        "status_budget_unbounded": " (full schedule)",
        "status_block": (
            "True MoA: {headline}\n"
            "  language        English (en)\n"
            "  preset          {preset} · {available} active advisors · {required} required\n"
            "  core            {core_version} (requires {target_core})\n"
            "  gate            v{plugin_version} · {mode_tag}: {wrapped}\n"
            "  retry schedule  {ladder} → halt{budget_label} [{source}: {attempts} attempts]\n"
            "  wait budget     {budget:g}s sleep cap (active in-flight requests are never cut off)\n"
            "  quorum          {quorum_desc}\n"
            "  self-answering  {impersonation}\n"
            "  backup advisor  {fallback_desc}\n"
            "  smart cache     {smart_desc}\n"
            "  cache guard     {cache_desc}\n"
            "  activity ({days}d)   retries {retries} · backup switches {switches} (sticky {sticky_hits}) · adaptive skips {adaptive_skips} · quorum {quorum_hits} · halted outages {outages} · blocked {blocked}"
        ),
        "status_compat_failed": "  compatibility   FAILED: {error}",
        "armed_ok": "True MoA armed. Failed advisors retry ({ladder}) and the turn stops safely if they cannot recover.",
        "armed_fail": "True MoA could not arm: {error}\n{missing}\nMoA continues with Hermes' default fail-open behavior.",
        "disarmed_ok": "True MoA paused. Hermes reverts to default fail-open behavior; run `/true-moa on` to re-arm anytime.",
        "disarmed_cli": "True MoA paused. Default fail-open restored. Run `/true-moa on` to re-arm anytime.",
        "reverified_seams": "Gate re-verified on Hermes {core_version}: {count} seam(s) active.",
        "reverified_native": "Gate verified on Hermes {core_version}: native hooks active ({wrapped}).",
        "reverify_fail": "Re-verification failed: {error}\n{missing}",
        "report_header": "True MoA activity ({days} day(s)), counters {counters}\n{body}",
        "report_empty": "  (no recovery events recorded yet)",
        "ladder_show": "true-moa retry schedule: {ladder} → halt [{source}: {attempts} attempts]",
        "ladder_synced": "true-moa retry schedule synced to Hermes API Retries ({attempts} attempts): {ladder} → halt",
        "ladder_custom_usage": "usage: /true-moa ladder custom <0..25>",
        "ladder_custom_invalid": "invalid attempt count {raw!r} (enter a whole number from 0 to 25)",
        "ladder_custom_range": "attempt count must be between 0 and 25",
        "ladder_custom_set": "true-moa retry schedule updated [{source}: {attempts} attempts]: {ladder} → halt",
        "ladder_step_invalid": "Enter 1 to 24 non-negative waits in seconds with a finite total, for example 15,30,60.",
        "ladder_manual_set": "true-moa custom retry schedule set ({attempts} attempts): {ladder} → halt",
        "fb_show_enabled": "true-moa backup advisor fallback: enabled → {models} after {attempts} failure(s)",
        "fb_show_disabled": "true-moa backup advisor fallback: disabled",
        "fb_off": "true-moa backup advisor fallback disabled.",
        "fb_trigger_range": "switch threshold must be between 1 and 10 failed attempts",
        "fb_spec_invalid": "invalid backup model (expected `provider:model` or `p1:m1, p2:m2`)",
        "fb_entry_invalid": "invalid backup model entry {raw!r} (expected `provider:model`)",
        "fb_moa_forbidden": "backup advisor cannot use the recursive `moa` provider",
        "fb_armed": "true-moa backup advisor fallback armed → {models} after {attempts} failure(s).",
        "quorum_show": "true-moa quorum: {label}",
        "quorum_all_set": "true-moa quorum set to strict `all` (every enabled advisor must succeed).",
        "quorum_usage": "usage: /true-moa quorum [all | <1..8>]",
        "quorum_range": "quorum count must be between 1 and 8 (or `all`)",
        "quorum_set": "true-moa quorum set: requires at least {count} healthy advisor(s) after retries.",
        "progress_retry": "Waiting {delay:g}s to retry {models} (attempt {attempt}/{total})",
        "progress_retry_after": "Provider requested a wait of {delay:g}s for {models} (retry {attempt}/{total}). Use Stop to cancel.",
        "progress_switched": "Switched failed advisor to backup {secondary}",
        "outage_ladder_exhausted": " (True MoA ladder={ladder} exhausted)",
        "outage_forbidden": " (repeated HTTP 403 from an advisor. Check model access and provider settings)",
        "outage_budget_reached": " (True MoA sleep budget reached)",
        "outage_message": (
            "MoA reference outage: {names} · Attempts {attempts} · Elapsed {waited:.2f}s{ladder_desc}. Stopped before synthesis."
        ),
        "doctor_title": "True MoA Doctor: Offline Health Check",
        "doctor_verdict_healthy": "Verdict: HEALTHY",
        "doctor_verdict_warnings": "Verdict: HEALTHY (with warnings)",
        "doctor_verdict_issues": "Verdict: ISSUES FOUND ({count})",
        "doctor_gate_ok": "v{plugin_version} on Hermes {core_version} ({seam_desc})",
        "doctor_pm_ok": "tooling-only (installs_packages=False, plugin dir clean)",
        "doctor_pm_fail": "workspace stamp hazard detected ({detail})",
        "doctor_data_ok": "{path}",
        "doctor_data_fail": "invalid storage state at {path}",
        "doctor_preset_zero": "'{preset}' has 0 enabled advisors",
        "doctor_preset_warn": "'{preset}' ({count} advisor(s)): {problems}",
        "doctor_preset_ok": "'{preset}' ({count} enabled advisor(s), credentials resolved)",
        "doctor_fb_empty": "enabled with empty or malformed secondary_reference_model",
        "doctor_fb_warn": "{count} backup(s): {problems}",
        "doctor_fb_ok": "{labels} (after {attempts} failure(s))",
        "doctor_fb_off": "disabled (primary advisors only)",
        "preview_elapsed": "Advisor time limit allows up to {attempts} attempt(s) with {wait:g}s of waits for immediate failures.",
        "preview_wait": "Retry wait limit allows up to {attempts} attempt(s) with {wait:g}s of waits for immediate failures.",
        "doctor_ladder_ok": "{attempts} attempt(s), max sleep {total_sleep:g}s{hb_note}",
        "doctor_quorum_all": "all enabled advisors required",
        "doctor_quorum_min": "minimum {count} healthy advisor(s)",
        "doctor_cache_ok": "{smart_state} · {telemetry_note}",
        "doctor_cache_warn": "{detail}",
        "doctor_cache_no_data": "no advisor telemetry recorded yet",
        "doctor_cache_measured": "{calls} advisor call(s), {hit_pct:.1f}% cache hit, avg {avg_out} output tokens",
        "legacy_usage": "Unverified token zeros in {count} older call(s)",
        "doctor_warn_per_iter": "MoA preset uses `fanout: per_iteration` while Smart Adaptive Fan-out is off (calls advisors on every mechanical step)",
        "doctor_warn_relay": "{count} advisor call(s) had >=80% prefix match within 5m yet 0% cache hit (check provider/relay prefix cache or session_affinity_header)",
        "doctor_warn_verbose": "advisors average {avg_out} output tokens/call with Concise Advisory Mode off",
        "smart_show": (
            "True MoA Smart Optimization:\n"
            "  adaptive_fanout        {adaptive} (max interval {interval} steps, TTL keepalive {keepalive}s)\n"
            "  chunked_context_trim   {trim}\n"
            "  concise_advisory       {concise}\n"
            "  guard_empty_responses  {empty}\n"
            "  fallback_sticky_s      {sticky}s\n"
            "Update: `/true-moa smart on|off | concise on|off | trim on|off | empty on|off | interval <2..20> | keepalive <0..3600> | sticky <0..3600>`"
        ),
        "smart_usage": "usage: /true-moa smart [on|off | concise on|off | trim on|off | empty on|off | interval <2..20> | keepalive <0..3600> | sticky <0..3600>]",
        "smart_adaptive_set": "Smart Adaptive Fan-out {state} (max interval {interval} steps, keepalive {keepalive}s).",
        "smart_concise_set": "Concise Structured Advisory Mode {state}.",
        "smart_trim_set": "Prefix-Safe Chunked Context Trim {state}.",
        "smart_empty_set": "Empty/Refusal Advisor Guard {state}.",
        "smart_interval_set": "Adaptive max refresh interval set to {interval} tool steps.",
        "smart_interval_invalid": "adaptive interval must be a whole number from 2 to 20",
        "smart_keepalive_set": "Adaptive prefix-cache keepalive set to {keepalive}s (0 = disabled).",
        "smart_keepalive_invalid": "keepalive must be a whole number of seconds from 0 to 3600",
        "smart_sticky_set": "Warm backup failover pin TTL set to {sticky}s (0 = disabled).",
        "smart_sticky_invalid": "sticky TTL must be a whole number of seconds from 0 to 3600",
        "state_on": "ON",
        "state_off": "OFF",
        "diag_first_call": "first call (cold cache)",
        "diag_too_short": "prompt < 1024 tokens",
        "diag_hit": "cache hit",
        "diag_partial_hit": "partial cache hit",
        "diag_miss_model_switched": "advisor model switched",
        "diag_miss_prefix_shifted": "prefix shifted (history trimmed/compacted)",
        "diag_miss_ttl_expired": "provider TTL expired (>=5m gap)",
        "diag_miss_provider_relay": "relay/provider returned 0% despite matching prefix",
        "diag_miss_other": "cache miss",
        "doctor_warn_opt_degraded": "Native optimization seams unavailable ({error}): adaptive fan-out, chunked trim, and concise mode are inactive",
        "cache_none": "none",
        "cache_model_row": "    · {label}  {calls} call(s) · hit {hit_pct:.1f}% · avg out {avg_out} · {latency_ms} · {diag}",
        "cost_included": "included",
        "cost_estimated": "estimated {price}",
        "cache_empty": "True MoA Advisor Cache Telemetry ({days} day(s)): no per-advisor calls recorded yet. Run any MoA turn to collect live prefix-cache metrics.",
        "cache_report": (
            "True MoA Advisor Cache Telemetry ({days} day(s))\n"
            "  calls           {calls} logged · {adaptive_skips} skipped by adaptive fan-out · {sticky_reused} warm backup reuses\n"
            "  advisors        success {success} · P50 / P95 {latency} · backup attempts {backups} · recovered after retry {recovery}\n"
            "  advisor cost    {price} · {priced}/{calls} priced\n"
            "  cache hit rate  {hit_pct:.1f}% ({cache_read:,} read / {prompt_total:,} prompt tokens · uncached {input_tokens:,} · write {cache_write:,})\n"
            "  prefix match    {prefix_pct:.1f}% avg prefix similarity across consecutive calls · avg latency {latency_ms}\n"
            "  output tokens   {output_tokens} total · avg {avg_out} per measured call (reasoning {reasoning_pct}){legacy_usage}\n"
            "  guards          {trims} chunked trim(s) · {empty_rej} empty/refusal rejection(s)\n"
            "  diagnoses       {diag_summary}\n"
            "  by model:\n"
            "{models_body}"
        ),
    },
    "vi": {
        "doctor_alias": "{models} cùng trỏ tới một máy chủ và mô hình. Hãy chọn các cố vấn độc lập.",
        "doctor_shared_role": "{models} dùng chung một mô hình. Tùy chọn chặn mô hình chính đóng vai cố vấn đang tắt nên cố vấn này không độc lập.",
        "legacy_files": "Còn tệp riêng tại {path}. Hãy kiểm tra trước khi chuyển chúng ra ngoài thư mục plugin.",
        "context_limit": "Yêu cầu hiện tại vượt giới hạn ngữ cảnh của cố vấn. Hãy rút ngắn yêu cầu hoặc chọn mô hình có cửa sổ lớn hơn.",
        "cooldown": "Cố vấn đang tạm nghỉ. Hãy thử lại sau khi hết thời gian nghỉ.",
        "doctor_aux_conflict": "Dự phòng {models} của Hermes trùng mô hình tổng hợp hoặc cố vấn. Kiểm tra auxiliary.moa_reference.fallback_chain.",
        "doctor_budget": "Lịch nghỉ {wait:g} giây bằng hoặc vượt ngưỡng chờ {timeout:g} giây của Hermes. Hãy rút ngắn lịch hoặc giới hạn thời gian tham vấn. Plugin gửi tín hiệu duy trì trong lúc chờ.",
        "doctor_cache_disabled": "Hermes đang tắt bộ nhớ đệm prompt. Hãy tắt nhịp giữ ấm cố vấn hoặc bật bộ nhớ đệm trong Hermes.",
        "doctor_cache_gap": "Nhịp giữ ấm {gap} giây bằng hoặc dài hơn thời hạn cache {ttl} giây. Hãy giảm khoảng chờ.",
        "doctor_changed": "Tích hợp Hermes đã thay đổi tại {names}. Hãy xác minh lại cổng và kiểm tra phiên bản Hermes.",
        "doctor_unknown_preset": "Không tìm thấy preset này. Hãy tải lại danh sách preset.",
        "provider_unavailable": "Hãy kiểm tra tên và địa chỉ của {providers} trong Hermes.",
        "doctor_fix_backup": "Hãy đổi mô hình dự phòng hoặc tắt chuyển đổi.",
        "doctor_unreachable": "Cần {threshold} lần lỗi để chuyển dự phòng nhưng lịch chỉ có {attempts} lần gọi. Hãy tăng số lần gọi hoặc hạ ngưỡng chuyển.",
        "doctor_health_ready": "Các mô hình có đường gọi riêng.",
        "doctor_routes": "Đường gọi mô hình",
        "doctor_catalog_aggregator": "Mô hình tổng hợp {models} chưa có trong danh mục đã lưu của nhà cung cấp. Hãy kiểm tra mã mô hình hoặc làm mới danh mục trong Hermes.",
        "doctor_catalog_advisor": "Các cố vấn sau chưa có trong danh mục đã lưu của nhà cung cấp. Hãy kiểm tra {models} hoặc làm mới danh mục trong Hermes.",
        "doctor_catalog_backup": "Các mô hình dự phòng sau chưa có trong danh mục đã lưu của nhà cung cấp. Hãy kiểm tra {models} hoặc làm mới danh mục trong Hermes.",
        "insufficient_advisors": "Số cố vấn đang bật thấp hơn ngưỡng yêu cầu",
        "duplicate_advisors": "Có cố vấn bị trùng trong cấu hình",
        "aggregator_collision": "Cố vấn trùng với mô hình tổng hợp",
        "invalid_route": "Hãy chọn nhà cung cấp và mô hình cho từng cố vấn và mô hình tổng hợp trong Hermes.",
        "policy_changed": "Preset, đường gọi hoặc thiết lập bảo vệ đã đổi. Hãy chọn lại preset và thử lại.",
        "review_capacity": "Các vị trí duyệt đều đang bận. Hoàn tất các lượt đang chờ rồi thử lại.",
        "review_budget": "Đã hết ngân sách cố vấn. Hãy kiểm tra giới hạn của preset.",
        "review_invalid": "Kết luận của cố vấn sai định dạng. Hãy thử tham vấn lại.",
        "review_unavailable": "Chưa thể tham vấn. Hãy kiểm tra preset và thử lại.",
        "missing_guidance": "Yêu cầu gửi mô hình chính thiếu ý kiến cố vấn hợp lệ",
        "inactive_gate": "Thiếu điểm chặn. Hãy xác minh lại True MoA.",
        "advisor_batch": "Lỗi khi gọi nhóm cố vấn",
        "elapsed_budget": "Đã hết thời gian dành cho cố vấn",
        "quorum_impossible": "Cần {required} cố vấn, đang bật {available}. Hãy bật thêm cố vấn hoặc giảm ngưỡng.",
        "fb_conflict": "Chọn mô hình dự phòng khác mô hình tổng hợp và các cố vấn đang bật.",
        "fb_required": "Hãy chọn mô hình dự phòng trước khi bật chuyển đổi.",
        "strategic_mode_label": "Cố vấn chiến lược",
        "strategic_native": "Cố vấn chiến lược cần tích hợp trực tiếp trong tiến trình Hermes.",
        "strategic_native_presets": "Cố vấn chiến lược đang bật ở preset {presets}, cần tích hợp trực tiếp trong tiến trình Hermes.",
        "shell_release_approve": "True MoA đã kiểm tra điều kiện trước phát hành cho {command}. Xác nhận để chạy lệnh phát hành này.",
        "review_hold": "True MoA đã dừng thao tác ({reason}). Hãy kiểm tra đích phát hành, bằng chứng và ngân sách cố vấn.",
        "advisor_status": "Chế độ cố vấn · {mode} · {budget} lần gọi mỗi lượt · mô phỏng {simulation}",
        "fb_inherited_empty": "Thay đổi này sẽ khiến preset “{preset}” bật dự phòng nhưng thiếu mô hình. Hãy chọn mô hình dự phòng hoặc tắt dự phòng trong preset đó trước.",
        "settings_invalid": "Kiểm tra lại giá trị {field} rồi lưu lại.",
        "save_failed": "Lưu cài đặt thất bại. Hãy kiểm tra quyền ghi rồi thử lại.",
        "usage": (
            "cú pháp: /true-moa on | off | status | smart | cache | retry | report | doctor | "
            "lang [en | vi] | ladder [sync | custom <N> | <s1,s2,...>] | "
            "fallback [off | [<số_lần>] <provider:model[,...]>] | quorum [all | <1..8>]"
        ),
        "lang_current": "Ngôn ngữ True MoA: Tiếng Việt (vi). Đổi sang tiếng Anh bằng `/true-moa lang en`.",
        "lang_set": "Đã chuyển ngôn ngữ True MoA sang Tiếng Việt (vi).",
        "lang_invalid": "cú pháp: /true-moa lang [en | vi]",
        "status_armed": "ĐANG BẬT (Bảo vệ nghiêm ngặt)",
        "cap_ready": "Cố vấn chiến lược",
        "cap_simulation": "Mô phỏng MoA",
        "cap_worker": "Chỉ mô hình làm việc",
        "cap_limited": "Thiếu lượt duyệt phát hành",
        "capabilities": "Mô hình làm việc {worker} · Tham vấn {consult} · Duyệt trước {before} · Hậu kiểm {after} · Ngân sách {budget} · Phát hành cần ít nhất {minimum}",
        "capabilities_core": "Mô hình làm việc {worker} · Tham vấn {consult} · Cổng phát hành {release} · Ngân sách {budget}",
        "preview_calls": "Ngân sách tham vấn cho phép mỗi cố vấn thử {attempts} lần với {wait:g} giây chờ.",
        "classic_preview": "Số lần thử đã đặt cho mỗi cố vấn · {configured}. Dự báo nếu lỗi ngay · {attempts} lần, chờ {wait:g} giây.",
        "preview_consult": "Tham vấn · mỗi cố vấn {attempts} lần · chờ {wait:g} giây.",
        "preview_release": "Duyệt trước · mỗi cố vấn {attempts} lần · chờ {wait:g} giây.",
        "status_not_ready": "CHƯA SẴN SÀNG",
        "status_standby": "TẠM TẮT (Mặc định fail-open)",
        "status_uninstalled": "CHƯA KÍCH HOẠT",
        "status_mode_native": "hook chính thức",
        "status_mode_seams": "{count}/{total} điểm chặn",
        "status_quorum_all": "bắt buộc tất cả cố vấn đang bật đều thành công",
        "status_quorum_min": "tối thiểu {count} cố vấn phản hồi khỏe",
        "status_blocked": "đã chặn (mô hình chính không bao giờ tự đóng giả cố vấn)",
        "status_allowed": "cho phép",
        "status_fb_enabled": "chuyển sang {models} sau {attempts} lần lỗi (giữ ấm {sticky}s)",
        "status_fb_disabled": "tắt (chỉ dùng các cố vấn chính)",
        "status_cache_unconditional": "đang bật (không bao giờ lưu kết quả lỗi hoặc rỗng vào bộ nhớ đệm)",
        "status_smart_summary": "tự thích ứng {adaptive} · cắt theo lô {trim} · cô đọng {concise} · chặn rỗng {empty}",
        "status_budget_cap": " (trần chờ {budget:g}s)",
        "status_budget_unbounded": " (dùng trọn lịch thử lại)",
        "status_block": (
            "True MoA: {headline}\n"
            "  ngôn ngữ        Tiếng Việt (vi)\n"
            "  preset          {preset} · đang bật {available} cố vấn · cần {required}\n"
            "  lõi hermes      {core_version} (yêu cầu {target_core})\n"
            "  cổng bảo vệ     v{plugin_version} · {mode_tag}: {wrapped}\n"
            "  lịch thử lại    {ladder} → dừng{budget_label} [{source}: {attempts} lần gọi]\n"
            "  trần thời gian  tối đa {budget:g}s nghỉ giữa các lần thử (không cắt ngang yêu cầu đang chạy)\n"
            "  ngưỡng cố vấn   {quorum_desc}\n"
            "  chống tự trả lời {impersonation}\n"
            "  cố vấn dự phòng {fallback_desc}\n"
            "  tối ưu cache    {smart_desc}\n"
            "  bảo vệ bộ đệm   {cache_desc}\n"
            "  nhật ký ({days} ngày)  thử lại {retries} · chuyển dự phòng {switches} (giữ ấm {sticky_hits}) · bỏ qua thừa {adaptive_skips} · quorum {quorum_hits} · dừng an toàn {outages} · chặn {blocked}"
        ),
        "status_compat_failed": "  tương thích     LỖI: {error}",
        "armed_ok": "Đã bật True MoA. Cố vấn gặp lỗi sẽ được thử lại ({ladder}) và dừng lượt an toàn nếu không thể hồi phục.",
        "armed_fail": "Không thể bật True MoA: {error}\n{missing}\nMoA tạm giữ hành vi mặc định của Hermes.",
        "disarmed_ok": "Đã tạm tắt True MoA. Hermes quay về chế độ mặc định; gõ `/true-moa on` để bật lại bất cứ lúc nào.",
        "disarmed_cli": "Đã tạm tắt True MoA. Đã khôi phục chế độ mặc định. Gõ `/true-moa on` để bật lại bất cứ lúc nào.",
        "reverified_seams": "Đã xác minh lại cổng trên Hermes {core_version}: {count} điểm chặn đang hoạt động.",
        "reverified_native": "Đã xác minh cổng trên Hermes {core_version}: hook chính thức đang hoạt động ({wrapped}).",
        "reverify_fail": "Xác minh lại thất bại: {error}\n{missing}",
        "report_header": "Nhật ký True MoA ({days} ngày), bộ đếm {counters}\n{body}",
        "report_empty": "  (chưa ghi nhận sự kiện khôi phục nào)",
        "ladder_show": "lịch thử lại true-moa: {ladder} → dừng [{source}: {attempts} lần gọi]",
        "ladder_synced": "đã đồng bộ lịch thử lại theo API Retries của Hermes ({attempts} lần gọi): {ladder} → dừng",
        "ladder_custom_usage": "cú pháp: /true-moa ladder custom <0..25>",
        "ladder_custom_invalid": "số lần thử không hợp lệ {raw!r} (nhập số nguyên từ 0 đến 25)",
        "ladder_custom_range": "số lần thử phải nằm trong khoảng từ 0 đến 25",
        "ladder_custom_set": "đã cập nhật lịch thử lại [{source}: {attempts} lần gọi]: {ladder} → dừng",
        "ladder_step_invalid": "Nhập từ 1 đến 24 khoảng chờ không âm, tính bằng giây, với tổng hữu hạn. Ví dụ 15,30,60.",
        "ladder_manual_set": "đã đặt lịch thử lại thủ công ({attempts} lần gọi): {ladder} → dừng",
        "fb_show_enabled": "cố vấn dự phòng true-moa: đang bật → {models} sau {attempts} lần lỗi",
        "fb_show_disabled": "cố vấn dự phòng true-moa: đang tắt",
        "fb_off": "Đã tắt chế độ chuyển mạch sang cố vấn dự phòng.",
        "fb_trigger_range": "ngưỡng chuyển mạch phải từ 1 đến 10 lần thử lỗi",
        "fb_spec_invalid": "định danh model dự phòng không hợp lệ (cần dạng `provider:model` hoặc `p1:m1, p2:m2`)",
        "fb_entry_invalid": "mục model dự phòng {raw!r} không hợp lệ (cần dạng `provider:model`)",
        "fb_moa_forbidden": "cố vấn dự phòng không được phép dùng lại provider `moa`",
        "fb_armed": "Đã bật cố vấn dự phòng → {models} sau {attempts} lần lỗi.",
        "quorum_show": "ngưỡng cố vấn (quorum) true-moa: {label}",
        "quorum_all_set": "Đã đặt ngưỡng cố vấn về `all` (bắt buộc mọi cố vấn đang bật đều phải thành công).",
        "quorum_usage": "cú pháp: /true-moa quorum [all | <1..8>]",
        "quorum_range": "số cố vấn tối thiểu phải từ 1 đến 8 (hoặc `all`)",
        "quorum_set": "Đã đặt ngưỡng cố vấn: yêu cầu tối thiểu {count} cố vấn phản hồi khỏe sau khi thử lại.",
        "progress_retry": "Đang chờ {delay:g}s để thử lại {models} (lần {attempt}/{total})",
        "progress_retry_after": "Nhà cung cấp yêu cầu chờ thêm {delay:g} giây cho {models} (thử lại {attempt}/{total}). Chọn Dừng để hủy.",
        "progress_switched": "Đã chuyển cố vấn lỗi sang mô hình dự phòng {secondary}",
        "outage_ladder_exhausted": " (đã hết thang thử True MoA={ladder})",
        "outage_forbidden": " (cố vấn trả HTTP 403 liên tiếp. Hãy kiểm tra quyền dùng mô hình và cấu hình nhà cung cấp)",
        "outage_budget_reached": " (đã chạm trần thời gian chờ True MoA)",
        "outage_message": (
            "Gián đoạn cố vấn MoA: {names} · Số lần thử {attempts} · Thời gian {waited:.2f} giây{ladder_desc}. Đã dừng trước khi tổng hợp."
        ),
        "doctor_title": "True MoA Doctor: Chẩn đoán sức khỏe cấu hình (Offline)",
        "doctor_verdict_healthy": "Kết luận: KHỎE MẠNH (HEALTHY)",
        "doctor_verdict_warnings": "Kết luận: KHỎE MẠNH (có cảnh báo)",
        "doctor_verdict_issues": "Kết luận: PHÁT HIỆN VẤN ĐỀ ({count})",
        "doctor_gate_ok": "v{plugin_version} trên Hermes {core_version} ({seam_desc})",
        "doctor_pm_ok": "thuần công cụ pyproject (installs_packages=False, thư mục plugin sạch)",
        "doctor_pm_fail": "phát hiện nguy cơ xung đột môi trường PM ({detail})",
        "doctor_data_ok": "{path}",
        "doctor_data_fail": "dữ liệu lưu trữ không hợp lệ tại {path}",
        "doctor_preset_zero": "preset '{preset}' chưa bật cố vấn nào",
        "doctor_preset_warn": "preset '{preset}' ({count} cố vấn): {problems}",
        "doctor_preset_ok": "preset '{preset}' ({count} cố vấn đang bật, khóa API hợp lệ)",
        "doctor_fb_empty": "đang bật nhưng chưa nhập hoặc sai cú pháp model dự phòng",
        "doctor_fb_warn": "{count} model dự phòng: {problems}",
        "doctor_fb_ok": "{labels} (chuyển sau {attempts} lần lỗi)",
        "doctor_fb_off": "đang tắt (chỉ dùng các cố vấn chính)",
        "preview_elapsed": "Nếu cố vấn lỗi ngay, giới hạn tổng thời gian cho phép tối đa {attempts} lần gọi và {wait:g} giây chờ.",
        "preview_wait": "Nếu cố vấn lỗi ngay, giới hạn thời gian chờ cho phép tối đa {attempts} lần gọi và {wait:g} giây chờ.",
        "doctor_ladder_ok": "{attempts} lần gọi, tổng thời gian nghỉ tối đa {total_sleep:g}s{hb_note}",
        "doctor_quorum_all": "bắt buộc tất cả cố vấn đang bật đều thành công",
        "doctor_quorum_min": "yêu cầu tối thiểu {count} cố vấn phản hồi khỏe",
        "doctor_cache_ok": "{smart_state} · {telemetry_note}",
        "doctor_cache_warn": "{detail}",
        "doctor_cache_no_data": "chưa có dữ liệu đo từng cố vấn",
        "doctor_cache_measured": "{calls} lần gọi cố vấn, trúng cache {hit_pct:.1f}%, TB {avg_out} token trả lời",
        "legacy_usage": "Có {count} lượt cũ ghi 0 token chưa xác minh",
        "doctor_warn_per_iter": "Preset MoA đang đặt `fanout: per_iteration` trong khi Điều phối thích ứng đang tắt (gọi cố vấn ở cả các bước tool cơ học)",
        "doctor_warn_relay": "{count} lần gọi cố vấn khớp prefix >=80% trong 5 phút nhưng trúng cache 0% (kiểm tra cache phía relay hoặc session_affinity_header)",
        "doctor_warn_verbose": "Cố vấn trả lời trung bình {avg_out} token/lượt trong khi Chế độ cô đọng đang tắt",
        "smart_show": (
            "Cấu hình tối ưu hóa True MoA:\n"
            "  adaptive_fanout        {adaptive} (tối đa {interval} bước/lượt gọi lại, giữ ấm TTL {keepalive}s)\n"
            "  chunked_context_trim   {trim}\n"
            "  concise_advisory       {concise}\n"
            "  guard_empty_responses  {empty}\n"
            "  fallback_sticky_s      {sticky}s\n"
            "Cập nhật: `/true-moa smart on|off | concise on|off | trim on|off | empty on|off | interval <2..20> | keepalive <0..3600> | sticky <0..3600>`"
        ),
        "smart_usage": "cú pháp: /true-moa smart [on|off | concise on|off | trim on|off | empty on|off | interval <2..20> | keepalive <0..3600> | sticky <0..3600>]",
        "smart_adaptive_set": "Đã {state} Điều phối cố vấn thông minh (tối đa {interval} bước, giữ ấm TTL {keepalive}s).",
        "smart_concise_set": "Đã {state} Chế độ lời khuyên cô đọng có cấu trúc.",
        "smart_trim_set": "Đã {state} Cắt ngữ cảnh theo lô giữ nguyên prefix cache.",
        "smart_empty_set": "Đã {state} Chặn câu trả lời rỗng hoặc từ chối vô ích từ cố vấn.",
        "smart_interval_set": "Đã đặt khoảng bước tool tối đa giữa hai lần gọi cố vấn là {interval} bước.",
        "smart_interval_invalid": "khoảng bước phải là số nguyên từ 2 đến 20",
        "smart_keepalive_set": "Đã đặt ngưỡng giữ ấm prefix cache là {keepalive}s (0 = tắt).",
        "smart_keepalive_invalid": "thời gian giữ ấm phải là số giây nguyên từ 0 đến 3600",
        "smart_sticky_set": "Đã đặt thời gian giữ ấm model dự phòng là {sticky}s (0 = tắt).",
        "smart_sticky_invalid": "thời gian giữ ấm dự phòng phải là số giây nguyên từ 0 đến 3600",
        "state_on": "BẬT",
        "state_off": "TẮT",
        "diag_first_call": "lần đầu (cache lạnh)",
        "diag_too_short": "prompt < 1024 token",
        "diag_hit": "trúng cache",
        "diag_partial_hit": "trúng một phần cache",
        "diag_miss_model_switched": "đã đổi sang model khác",
        "diag_miss_prefix_shifted": "lệch prefix (cắt bớt/nén lịch sử)",
        "diag_miss_ttl_expired": "hết hạn TTL (>=5 phút)",
        "diag_miss_provider_relay": "relay/provider trả 0% dù prefix giống nhau",
        "diag_miss_other": "trượt cache",
        "doctor_warn_opt_degraded": "Không thể gắn 2 điểm chặn tối ưu dưới hook chính thức ({error}): điều phối thích ứng, cắt theo lô và chế độ cô đọng chưa hoạt động",
        "cache_none": "chưa có",
        "cache_model_row": "    · {label}  {calls} lượt · trúng cache {hit_pct:.1f}% · TB {avg_out} token · {latency_ms} · {diag}",
        "cost_included": "đã bao gồm",
        "cost_estimated": "ước tính {price}",
        "cache_empty": "Thống kê cache cố vấn True MoA ({days} ngày): chưa ghi nhận cuộc gọi cố vấn nào. Hãy chạy một lượt MoA để thu thập số liệu cache thực tế.",
        "cache_report": (
            "Thống kê cache & chi phí cố vấn True MoA ({days} ngày)\n"
            "  lượt gọi        {calls} đã gọi · bỏ qua {adaptive_skips} lượt thừa · dùng lại dự phòng ấm {sticky_reused} lần\n"
            "  cố vấn          thành công {success} · P50 / P95 {latency} · gọi dự phòng {backups} · phục hồi sau thử lại {recovery}\n"
            "  chi phí cố vấn  {price} · {priced}/{calls} lượt có giá\n"
            "  tỷ lệ cache     {hit_pct:.1f}% ({cache_read:,} cache read / {prompt_total:,} tổng prompt · uncached {input_tokens:,} · ghi {cache_write:,})\n"
            "  khớp prefix     TB {prefix_pct:.1f}% giữa các lượt liên tiếp · độ trễ TB {latency_ms}\n"
            "  output token    tổng {output_tokens} · TB {avg_out} mỗi lượt có số liệu (suy luận {reasoning_pct}){legacy_usage}\n"
            "  bộ bảo vệ       cắt theo lô {trims} lần · chặn rỗng/từ chối {empty_rej} lần\n"
            "  chẩn đoán       {diag_summary}\n"
            "  theo từng model:\n"
            "{models_body}"
        ),
    },
}


def active_language(config: dict[str, Any] | None = None) -> str:
    cfg = config if isinstance(config, dict) else state.load()
    return normalize_language(cfg.get("language"))


def msg(key: str, *, lang: str | None = None, **kwargs: Any) -> str:
    target = normalize_language(lang) if lang is not None else active_language()
    template = MESSAGES.get(target, {}).get(key) or MESSAGES[DEFAULT_LANGUAGE].get(key) or key
    if not kwargs:
        return template
    try:
        return template.format(**kwargs)
    except (KeyError, IndexError, ValueError):
        return template
