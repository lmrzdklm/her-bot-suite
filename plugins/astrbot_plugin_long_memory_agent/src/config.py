from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping


def _int(value: Any, default: int, low: int, high: int) -> int:
    try:
        return min(max(int(value), low), high)
    except (TypeError, ValueError):
        return default


def _float(value: Any, default: float, low: float, high: float) -> float:
    try:
        return min(max(float(value), low), high)
    except (TypeError, ValueError):
        return default


def _mode(value: Any, default: str = "auto") -> str:
    """三态开关：auto / always / off（写错一律回默认）。"""
    text = str(value or "").strip().lower()
    return text if text in ("auto", "always", "off") else default


def _one_of(value: Any, default: str, allowed: tuple[str, ...]) -> str:
    """限定词开关（off/log/block 等）：写错一律回默认，绝不让配置崩主链路。"""
    text = str(value or "").strip().lower()
    return text if text in allowed else default


# ── 任务 B：cue 预检索参数快照（2026-12-09）─────────────────────────────
# main.py 不参与本次改动，ContextBuilder 构建时从这里惰性取；from_mapping 每次
# 保存/热更新都会刷新它，所以 WebUI 改完立刻生效，不用重启。
_ACTIVE_CUE_OPTIONS: tuple[bool, int, float, int, float] = (False, 3, 0.35, 800, 0.55)


def cue_prefetch_options() -> tuple[bool, int, float, int, float]:
    """返回 (enabled, top, min_score, timeout_ms, semantic_floor)；读不到就回落默认关。"""
    return _ACTIVE_CUE_OPTIONS


# ── 海马体两条（2026-12-22）：现实层 + 固定主题坐标 ─────────────────────
# 同样走快照：from_mapping 刷新，memory_ledger/context_builder 惰性取，main.py 不改。
_ACTIVE_HIPPOCAMPUS_OPTIONS: tuple[str, str] = ("log", "log")


def hippocampus_options() -> tuple[str, str]:
    """返回 (reality_layer_mode, topic_coords_mode)，取值 off/log/on，默认 log。"""
    return _ACTIVE_HIPPOCAMPUS_OPTIONS


# ── 前置过滤（2026-12-26 借鲸梦第②招剩余）：关系线 + 时间重排 ─────────────
# 同样走快照：from_mapping 刷新，retrieval 惰性取；off/log/on，默认 log。
_ACTIVE_PREFILTER_OPTIONS: str = "log"


def prefilter_options() -> str:
    """返回 prefilter_mode（off/log/on）；读不到回落 log。"""
    return _ACTIVE_PREFILTER_OPTIONS


# ── 低频对话者不记（2026-12-24）：硬闸开关 + 窗口 + 发言阈值 + 豁免号 ──
# 同样走快照：from_mapping 刷新，low_freq_gate 惰性取；默认开启。
_ACTIVE_LOW_FREQ_OPTIONS: tuple[bool, int, int, frozenset[str]] = (
    True, 30, 10, frozenset())


def low_freq_options() -> tuple[bool, int, int, frozenset[str]]:
    """返回 (enabled, window_days, min_messages, exempt_ids)。"""
    return _ACTIVE_LOW_FREQ_OPTIONS


def _flag(value: Any, default: bool = True) -> bool:
    """bool 配置：兼容 WebUI 的字符串/None；认不出来就回默认。"""
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in ("0", "false", "off", "no"):
        return False
    if text in ("1", "true", "on", "yes"):
        return True
    return default


@dataclass(slots=True)
class PluginConfig:
    enabled: bool
    group_whitelist: frozenset[str]
    owner_ids: frozenset[str]
    # 2026-11-27 私聊白名单（主人要求「私聊只接我和小鱼」）：非空时只有这些
    # QQ 号的私聊会回，其他陌生人的私聊直接忽略；空 = 不限制。
    private_allow_ids: frozenset[str]
    enable_voice_reply: bool
    # 2026-11-30 身体影子（影子模式：推进体感+记日志，暂不注入提示词）
    body_shadow_mode: bool
    # 2026-12-01 影子注入开关：body_shadow_mode 负责推进/日志，这个才决定写不写提示词
    body_shadow_inject: bool
    # 2026-12-01「她自己的家」：事件流/便条/作品/翻回来；关掉就不注册她的家工具
    her_home_enabled: bool
    # 家目录；留空 = ~/her_home（部署时显式写，别依赖默认）
    her_home_dir: str
    # 2026-12-01 三层温度影子（decay_bridge 接线）：只打日志，不参与排序、不改分数
    decay_shadow_enabled: bool
    # 2026-12-01 好感/态度两维影子：只写影子文件 + 打日志，不动 user_affinity
    attitude_shadow_enabled: bool
    # 2026-12-01 姐妹群：在这个群里允许小满/小鱼互相接话（连聊封顶，真人说话重置）
    sister_chat_group: str
    sister_chat_max_turns: int
    voice_character: str
    # 2026-11-26：本地预生成语音库（昔涟 xl / 刻晴 kq / off）。
    # 以前只写在配置里、dataclass 没这个字段 → getattr 永远拿默认值，切 kq/off 是白写。
    voice_local_model: str
    # 2026-11-26 主人要求「别非得说『用语音』才发」：按概率自然发语音。
    voice_auto_prob: float
    voice_auto_cooldown_seconds: int
    tts_provider: str
    tts_api_url: str
    tts_api_key: str
    tts_api_model: str
    tts_api_voice: str
    tts_api_format: str
    tts_api_timeout: float
    judge_provider_id: str
    reply_provider_id: str
    fast_reply_enabled: bool
    fast_reply_provider_id: str
    fast_reply_scope_ids: frozenset[str]
    summary_provider_id: str
    # 2026-12-01 billion-context P0 第一期：三层摘要提示词 + 字段化摘要头（默认关，
    # 关着时压缩行为与旧版完全一致；打开后 L1/L2/L3 各用一套提示词、body 多 header/open_objectives）
    summary_p0_enabled: bool
    # 2026-12-02 主人定：注入摘要优先当前会话（不够再补跨会话）；关掉=旧口径（纯新鲜度）
    summary_prefer_current: bool
    # 2026-12-03 五件借鉴（审计 §2）：时间人类化 / 现行索引 / 易变黑名单 / 检索规则闸 /
    # 晋升护栏 / 写后回读复核 / 压缩增量门槛 + 回执。全部带开关，关掉＝旧行为。
    time_humanize: bool
    current_index_enabled: bool
    current_index_budget: int
    volatile_guard_mode: str
    retrieval_router_mode: str
    promotion_guard_mode: str
    promotion_min_confidence: float
    # 2026-12-22 海马体两条：现实层（事实/发言/假设/虚构）与固定主题坐标
    reality_layer_mode: str
    topic_coords_mode: str
    prefilter_mode: str
    write_verify_enabled: bool
    # 2026-12-20 借 dsh-wanwan 1.2：投递验真（动作后只认非只读工具成功）/ 空醒过滤（群巡查没新材料不叫模型）
    wake_verify_enabled: bool
    empty_wake_filter_enabled: bool
    growth_gate_enabled: bool
    growth_min_messages: int
    compression_receipt_enabled: bool
    # 2026-12-13 借 dsh-stream-agent 第 1、2 条：
    #   上下文水位影子（默认开，只打日志）/ 执行态（默认关）；
    #   压缩无收益跳过（默认开：上次没压小就抬高积压门槛，少付无效压缩的 token）
    context_watermark_enabled: bool
    context_watermark_enforce: bool
    # 2026-12-19 借 whalelife：按上下文占用率切小注入（off/log/on，默认影子）
    context_usage_lean_mode: str
    compression_no_progress_skip: bool
    # 2026-12-03 P0 三件（判决账/疲劳/置信三档；判决账已有 proactive_log.jsonl）
    certainty_tiers_enabled: bool
    # 2026-12-09 任务 A：证据分 C=s/(s+2) 影子（默认关；只打日志，不改排序）
    support_score_shadow_enabled: bool
    # 2026-12-11 钉子（借第 7 期：降权不删只留标题）；影子默认开、注入默认关
    pin_title_shadow_enabled: bool
    pin_title_enabled: bool
    # 2026-12-11 冷启动每板块 Top-N（借第 7 期「各板块前 5 霸榜」）；影子默认开
    cold_start_topn: int
    cold_start_gap_hours: float
    cold_start_topn_shadow: bool
    # 2026-12-13 状态总线影子（默认开，只打日志）
    bus_shadow_enabled: bool
    # 2026-12-13 组合情绪语气提示（默认开，每轮一句话）
    emotion_hint_enabled: bool
    # 2026-12-09 任务 B：cue 预检索（本轮开口前先用这句话检索，注入 1-3 条；默认影子）
    cue_prefetch_enabled: bool
    cue_prefetch_top: int
    cue_prefetch_min_score: float
    cue_prefetch_semantic_floor: float
    cue_prefetch_timeout_ms: int
    interest_fatigue_enabled: bool
    fatigue_window_hours: float
    # 2026-12-03 记忆容量闸（借 SurfCore 记忆卡 80/90/100%）
    memory_capacity_enabled: bool
    memory_catalog_cap: int
    memory_summary_cap: int
    memory_capacity_warn_pct: int
    memory_capacity_compact_pct: int
    # 2026-12-04 冷归档（容量到 compact/critical 才动；archived/cold 不删内容）
    memory_archive_enabled: bool
    memory_archive_summary_keep_days: int
    memory_archive_catalog_keep_days: int
    memory_archive_catalog_importance: float
    memory_archive_batch: int
    # 2026-12-03 每日 token 额度硬闸（借 SurfCore token-budget.js）
    token_budget_enabled: bool
    token_daily_cap: int
    token_warn_pct: int
    token_price_prompt_per_m: float
    token_price_completion_per_m: float
    # 2026-12-03 目的机制 P1：风险维 / 载体互斥 / 回执看门狗（借 SurfCore purpose-engine）
    purpose_risk_enabled: bool
    purpose_risk_max: float
    carrier_mutex_enabled: bool
    carrier_mutex_gap: int
    receipt_watchdog_enabled: bool
    receipt_timeout_min: int
    # 2026-12-04 压缩闲置边界闸（借 qq-dsh-bridge 的 idleCompactV2）
    compaction_idle_gate_enabled: bool
    compaction_idle_min: int
    # 2026-12-04 自我叙述层 selfNote（借 qq-dsh-bridge 第四层记忆）
    self_note_enabled: bool
    self_note_max_items: int
    self_note_session_gap_min: int
    self_note_inject_max_items: int
    # 2026-12-04 token 账本分项（借 qq-dsh-bridge token-ledger）
    token_ledger_enabled: bool
    token_cached_price_ratio: float
    embedding_provider_id: str
    persona_id: str
    vision_provider_id: str
    recent_message_limit: int
    catalog_limit: int
    summary_limit: int
    evidence_limit: int
    context_char_budget: int
    context_lean_mode: bool
    context_lean_budget: int
    compression_batch_size: int
    memory_sync_minutes: int
    context_detail_level: int
    autonomous_sample_rate: float
    batch_window_min_seconds: int
    batch_window_max_seconds: int
    batch_max_messages: int
    wake_merge_seconds: float
    wake_merge_max_seconds: float
    wake_merge_short_chars: int
    wake_merge_short_factor: float
    wake_merge_long_chars: int
    wake_merge_long_factor: float
    group_cooldown_seconds: int
    triage_enabled: bool
    triage_window_seconds: int
    user_cooldown_seconds: int
    max_actions_per_hour: int
    max_random_wait_seconds: int
    quiet_start_hour: int
    quiet_end_hour: int
    sticker_learning: bool
    sticker_max_bytes: int
    sticker_max_count: int
    sticker_rate: str
    # 2026-12-24：QQ 收藏表情迁移/清理（默认关闭，不影响现有行为）
    sticker_qq_favorite_enabled: bool
    reactions_enabled: bool
    pokes_enabled: bool
    allowed_emoji_ids: frozenset[str]
    dashboard_base_url: str
    dashboard_api_key: str
    allow_arbitrary_plugin_urls: bool
    agent_max_steps: int
    tool_timeout_seconds: int
    llm_timeout_seconds: int
    enable_qq_tools: bool
    enable_qzone: bool
    enable_media_archive: bool
    enable_scheduler: bool
    max_sequence_segments: int
    sequence_char_limit: int
    typing_chars_per_second: float
    max_typing_delay_seconds: float
    inter_segment_delay_seconds: float
    max_sequences_per_hour: int
    media_max_file_mb: int
    media_total_mb: int
    web_fetch_max_mb: int
    gateway_max_per_hour: int
    self_reflect_interval_hours: int
    mood_update_minutes: int
    enable_private_memory: bool
    # 2026-12-29 主人：除主人外的消息只在"对话时"才记（群里闲聊不记）
    other_messages_only_in_dialog: bool
    other_dialog_window_seconds: int
    auto_handle_requests: bool
    proactive_interval_minutes: int
    heartbeat_interval_seconds: int
    # 2026-12-22 借 companion：长期项目/爱好进度（按生活活动累计分钟；默认关）
    hobby_projects_enabled: bool
    idle_actions_per_hour: int
    plan_interval_hours: int
    origin_wake_prefixes: str
    style_learn_hours: int
    system_prompt_folding: str
    enable_silence_followup: bool
    import_learn_chars: int
    auto_install_deps: bool
    browser_headful: bool
    browser_auto_install: bool
    browser_persist: bool
    browser_executable_path: str
    subagent_enabled: bool
    subagent_provider_id: str
    subagent_tools_enabled: bool
    decision_subagent_enabled: bool
    decision_subagent_max_steps: int
    text_to_image_threshold: int
    ssh_host: str
    ssh_port: int
    ssh_user: str
    ssh_password: str
    ssh_notes: str
    ssh_command_timeout: int
    ssh_agent_max_steps: int
    evolution_iterations: int
    task_queue_enabled: bool
    task_concurrency: int
    task_tick_seconds: int
    standing_orders: str
    program_port: int
    program_ttl_minutes: int
    self_learning_enabled: bool
    self_learning_min_seconds: int

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any] | None) -> "PluginConfig":
        d = dict(data or {})
        # WebUI set_conf 会把 None 塞进配置（清空输入框时）：None 统一转 ""，
        # 否则 str(None)='None' 把字面 "None" 当配置值（已知问题：persona_id='None'
        # → 人格对象的 system_prompt=None → prompt.strip() 崩掉主动参与与回复）。
        for key, value in list(d.items()):
            if value is None:
                d[key] = ""
        groups = frozenset(str(x).strip() for x in d.get("group_whitelist", []) if str(x).strip())
        fast_scopes = frozenset(str(x).strip()
                                 for x in (d.get("fast_reply_scope_ids") or [])
                                 if str(x).strip())
        owners = frozenset(str(x).strip() for x in (d.get("owner_ids") or [])
                           if str(x).strip())
        private_allow = frozenset(
            str(x).strip() for x in (d.get("private_allow_ids") or [])
            if str(x).strip())
        emojis = frozenset(str(x).strip() for x in d.get("allowed_emoji_ids", ["76", "124", "144"]) if str(x).strip())
        bw_min = _int(d.get("batch_window_min_seconds"), 15, 0, 3600)
        bw_max = max(_int(d.get("batch_window_max_seconds"), 60, 0, 3600), bw_min)
        wake_merge = _float(d.get("wake_merge_seconds"), 4.0, 0, 60)
        # 上限允许小于防抖窗口：连续刷屏时上限会先触发强制开口（语义自洽）
        wake_merge_max = _float(d.get("wake_merge_max_seconds"), 15.0, 0, 120)
        # 动态防抖：首条短句多等、长文尽快回（倍数各自可调；0 字符阈值=不启用该侧）
        wake_short_chars = _int(d.get("wake_merge_short_chars"), 6, 0, 200)
        wake_short_factor = _float(d.get("wake_merge_short_factor"), 1.6, 1.0, 4.0)
        wake_long_chars = _int(d.get("wake_merge_long_chars"), 40, 0, 500)
        wake_long_factor = _float(d.get("wake_merge_long_factor"), 0.4, 0.05, 1.0)
        # TRIAGE-1207 群聊分诊：规则先挡噪音，再进攒批判定
        triage_enabled = bool(d.get("triage_enabled", True))
        triage_window = _int(d.get("triage_window_seconds"), 600, 0, 86400)
        _cfg = cls(
            enabled=bool(d.get("enabled", True)),
            group_whitelist=groups,
            owner_ids=owners,
            private_allow_ids=private_allow,
            enable_voice_reply=bool(d.get("enable_voice_reply", False)),
            body_shadow_mode=bool(d.get("body_shadow_mode", False)),
            body_shadow_inject=bool(d.get("body_shadow_inject", False)),
            her_home_enabled=bool(d.get("her_home_enabled", False)),
            her_home_dir=str(d.get("her_home_dir") or "").strip(),
            decay_shadow_enabled=bool(d.get("decay_shadow_enabled", False)),
            attitude_shadow_enabled=bool(d.get("attitude_shadow_enabled", False)),
            sister_chat_group=str(d.get("sister_chat_group") or "").strip(),
            sister_chat_max_turns=_int(d.get("sister_chat_max_turns"), 8, 2, 40),
            voice_character=str(d.get("voice_character") or "").strip(),
            voice_local_model=(str(d.get("voice_local_model") or "xl").strip().lower()
                               or "xl"),
            voice_auto_prob=_float(d.get("voice_auto_prob"), 0.3, 0.0, 1.0),
            voice_auto_cooldown_seconds=_int(
                d.get("voice_auto_cooldown_seconds"), 300, 0, 86400),
            tts_provider=(str(d.get("tts_provider") or "snowluma").strip().lower()
                          or "snowluma"),
            tts_api_url=str(d.get("tts_api_url") or "").strip(),
            tts_api_key=str(d.get("tts_api_key") or "").strip(),
            tts_api_model=str(d.get("tts_api_model") or "").strip(),
            tts_api_voice=str(d.get("tts_api_voice") or "").strip(),
            tts_api_format=(str(d.get("tts_api_format") or "mp3").strip().lower()
                            or "mp3"),
            tts_api_timeout=_float(d.get("tts_api_timeout"), 20.0, 3.0, 60.0),
            judge_provider_id=str(d.get("judge_provider_id", "")).strip(),
            reply_provider_id=str(d.get("reply_provider_id", "")).strip(),
            fast_reply_enabled=bool(d.get("fast_reply_enabled", False)),
            fast_reply_provider_id=str(d.get("fast_reply_provider_id", "")).strip(),
            fast_reply_scope_ids=fast_scopes,
            summary_provider_id=str(d.get("summary_provider_id", "")).strip(),
            summary_p0_enabled=bool(d.get("summary_p0_enabled", False)),
            summary_prefer_current=bool(d.get("summary_prefer_current", True)),
            embedding_provider_id=str(d.get("embedding_provider_id", "")).strip(),
            persona_id=str(d.get("persona_id", "")).strip(),
            vision_provider_id=str(d.get("vision_provider_id", "")).strip(),
            recent_message_limit=_int(d.get("recent_message_limit"), 30, 5, 200),
            catalog_limit=_int(d.get("catalog_limit"), 24, 5, 100),
            summary_limit=_int(d.get("summary_limit"), 14, 1, 40),
            evidence_limit=_int(d.get("evidence_limit"), 12, 1, 50),
            context_char_budget=_int(d.get("context_char_budget"), 16000, 4000, 120000),
            context_lean_mode=bool(d.get("context_lean_mode", False)),
            context_lean_budget=_int(d.get("context_lean_budget"), 2100, 800, 6000),
            compression_batch_size=_int(d.get("compression_batch_size"), 40, 10, 200),
            memory_sync_minutes=_int(d.get("memory_sync_minutes"), 5, 0, 240),
            context_detail_level=_int(d.get("context_detail_level"), 3, 1, 4),
            autonomous_sample_rate=_float(d.get("autonomous_sample_rate"), 0.35, 0, 1),
            batch_window_min_seconds=bw_min,
            batch_window_max_seconds=bw_max,
            batch_max_messages=_int(d.get("batch_max_messages"), 10, 1, 50),
            wake_merge_seconds=wake_merge,
            wake_merge_max_seconds=wake_merge_max,
            wake_merge_short_chars=wake_short_chars,
            wake_merge_short_factor=wake_short_factor,
            wake_merge_long_chars=wake_long_chars,
            wake_merge_long_factor=wake_long_factor,
            group_cooldown_seconds=_int(d.get("group_cooldown_seconds"), 180, 0, 86400),
            triage_enabled=triage_enabled,
            triage_window_seconds=triage_window,
            user_cooldown_seconds=_int(d.get("user_cooldown_seconds"), 300, 0, 86400),
            max_actions_per_hour=_int(d.get("max_actions_per_hour"), 8, 1, 10000),
            max_random_wait_seconds=_int(d.get("max_random_wait_seconds"), 15, 0, 120),
            quiet_start_hour=_int(d.get("quiet_start_hour"), 1, 0, 23),
            quiet_end_hour=_int(d.get("quiet_end_hour"), 7, 0, 23),
            sticker_learning=bool(d.get("sticker_learning", True)),
            sticker_max_bytes=_int(d.get("sticker_max_bytes"), 8_000_000, 10_000, 30_000_000),
            sticker_max_count=_int(d.get("sticker_max_count"), 2000, 10, 20000),
            sticker_rate=(
                str(d.get("sticker_rate", "normal")).strip().lower()
                if str(d.get("sticker_rate", "normal")).strip().lower()
                in {"off", "rare", "normal", "more", "many"} else "normal"
            ),
            sticker_qq_favorite_enabled=bool(d.get("sticker_qq_favorite_enabled", False)),
            reactions_enabled=bool(d.get("reactions_enabled", True)),
            pokes_enabled=bool(d.get("pokes_enabled", True)),
            allowed_emoji_ids=emojis,
            dashboard_base_url=str(d.get("dashboard_base_url", "http://127.0.0.1:6185")).rstrip("/"),
            dashboard_api_key=str(d.get("dashboard_api_key", "")),
            allow_arbitrary_plugin_urls=bool(d.get("allow_arbitrary_plugin_urls", False)),
            agent_max_steps=_int(d.get("agent_max_steps"), 40, 1, 80),
            tool_timeout_seconds=_int(d.get("tool_timeout_seconds"), 60, 5, 300),
            llm_timeout_seconds=_int(d.get("llm_timeout_seconds"), 180, 10, 600),
            enable_qq_tools=bool(d.get("enable_qq_tools", True)),
            enable_qzone=bool(d.get("enable_qzone", True)),
            enable_media_archive=bool(d.get("enable_media_archive", True)),
            enable_scheduler=bool(d.get("enable_scheduler", True)),
            max_sequence_segments=_int(d.get("max_sequence_segments"), 5, 1, 5),
            sequence_char_limit=_int(d.get("sequence_char_limit"), 2000, 100, 8000),
            typing_chars_per_second=_float(d.get("typing_chars_per_second"), 8.0, 1.0, 60.0),
            max_typing_delay_seconds=_float(d.get("max_typing_delay_seconds"), 8.0, 0.0, 60.0),
            inter_segment_delay_seconds=_float(d.get("inter_segment_delay_seconds"), 0.4, 0.0, 10.0),
            max_sequences_per_hour=_int(d.get("max_sequences_per_hour"), 120, 1, 10000),
            media_max_file_mb=_int(d.get("media_max_file_mb"), 15, 1, 200),
            media_total_mb=_int(d.get("media_total_mb"), 1024, 16, 51200),
            web_fetch_max_mb=_int(d.get("web_fetch_max_mb"), 5, 1, 50),
            gateway_max_per_hour=_int(d.get("gateway_max_per_hour"), 40, 1, 500),
            self_reflect_interval_hours=_int(d.get("self_reflect_interval_hours"), 6, 0, 72),
            mood_update_minutes=_int(d.get("mood_update_minutes"), 60, 0, 1440),
            enable_private_memory=bool(d.get("enable_private_memory", True)),
            other_messages_only_in_dialog=_flag(d.get("other_messages_only_in_dialog"), True),
            other_dialog_window_seconds=_int(d.get("other_dialog_window_seconds"), 600, 0, 86400),
            auto_handle_requests=bool(d.get("auto_handle_requests", True)),
            proactive_interval_minutes=_int(d.get("proactive_interval_minutes"), 15, 0, 720),
            heartbeat_interval_seconds=_int(d.get("heartbeat_interval_seconds"), 120, 0, 3600),
            hobby_projects_enabled=bool(d.get("hobby_projects_enabled", False)),
            idle_actions_per_hour=_int(d.get("idle_actions_per_hour"), 4, 0, 30),
            plan_interval_hours=_int(d.get("plan_interval_hours"), 6, 0, 24),
            origin_wake_prefixes=str(d.get("origin_wake_prefixes", "/") or "/"),
            style_learn_hours=_int(d.get("style_learn_hours"), 3, 0, 168),
            system_prompt_folding=_mode(d.get("system_prompt_folding")),
            enable_silence_followup=bool(d.get("enable_silence_followup", True)),
            # 快速学习单次喂给模型的字符预算（独立于正常回复的 context_char_budget）
            import_learn_chars=_int(d.get("import_learn_chars"), 96000, 4000, 2000000),
            auto_install_deps=bool(d.get("auto_install_deps", True)),
            browser_headful=bool(d.get("browser_headful", False)),
            browser_auto_install=bool(d.get("browser_auto_install", True)),
            browser_persist=bool(d.get("browser_persist", True)),
            browser_executable_path=str(d.get("browser_executable_path", "")).strip(),
            subagent_enabled=bool(d.get("subagent_enabled", True)),
            subagent_provider_id=str(d.get("subagent_provider_id", "")).strip(),
            subagent_tools_enabled=bool(d.get("subagent_tools_enabled", True)),
            decision_subagent_enabled=bool(d.get("decision_subagent_enabled", True)),
            decision_subagent_max_steps=_int(
                d.get("decision_subagent_max_steps"), 6, 2, 20),
            text_to_image_threshold=_int(d.get("text_to_image_threshold"), 500, 0, 200000),
            ssh_host=str(d.get("ssh_host", "")).strip(),
            ssh_port=_int(d.get("ssh_port"), 22, 1, 65535),
            ssh_user=str(d.get("ssh_user", "")).strip(),
            ssh_password=str(d.get("ssh_password", "")),
            ssh_notes=str(d.get("ssh_notes", "")),
            ssh_command_timeout=_int(d.get("ssh_command_timeout"), 60, 5, 1800),
            ssh_agent_max_steps=_int(d.get("ssh_agent_max_steps"), 30, 1, 200),
            evolution_iterations=_int(d.get("evolution_iterations"), 4, 1, 12),
            task_queue_enabled=bool(d.get("task_queue_enabled", True)),
            task_concurrency=_int(d.get("task_concurrency"), 2, 1, 8),
            task_tick_seconds=_int(d.get("task_tick_seconds"), 15, 5, 300),
            standing_orders=str(d.get("standing_orders", "")).strip(),
            program_port=_int(d.get("program_port"), 8765, 1024, 65535),
            program_ttl_minutes=_int(d.get("program_ttl_minutes"), 10, 1, 120),
            self_learning_enabled=bool(d.get("self_learning_enabled", True)),
            self_learning_min_seconds=_int(d.get("self_learning_min_seconds"), 60, 10, 3600),
            time_humanize=bool(d.get("time_humanize", True)),
            current_index_enabled=bool(d.get("current_index_enabled", True)),
            current_index_budget=_int(d.get("current_index_budget"), 1200, 200, 4000),
            volatile_guard_mode=_one_of(d.get("volatile_guard_mode"), "log",
                                        ("off", "log", "block")),
            retrieval_router_mode=_one_of(d.get("retrieval_router_mode"), "on",
                                          ("off", "log", "on")),
            promotion_guard_mode=_one_of(d.get("promotion_guard_mode"), "log",
                                         ("off", "log", "on")),
            promotion_min_confidence=_float(d.get("promotion_min_confidence"), 0.55, 0.0, 1.0),
            reality_layer_mode=_one_of(d.get("reality_layer_mode"), "log",
                                        ("off", "log", "on")),
            topic_coords_mode=_one_of(d.get("topic_coords_mode"), "log",
                                      ("off", "log", "on")),
            prefilter_mode=_one_of(d.get("prefilter_mode"), "log",
                                   ("off", "log", "on")),
            write_verify_enabled=bool(d.get("write_verify_enabled", True)),
            wake_verify_enabled=bool(d.get("wake_verify_enabled", False)),
            empty_wake_filter_enabled=bool(d.get("empty_wake_filter_enabled", False)),
            growth_gate_enabled=bool(d.get("growth_gate_enabled", True)),
            growth_min_messages=_int(d.get("growth_min_messages"), 6, 1, 100),
            compression_receipt_enabled=bool(d.get("compression_receipt_enabled", True)),
            # 2026-12-13 借 dsh-stream-agent：影子默认开，执行默认关；无收益跳过默认开
            context_watermark_enabled=bool(
                d.get("context_watermark_enabled", True)),
            context_watermark_enforce=bool(
                d.get("context_watermark_enforce", False)),
            context_usage_lean_mode=str(
                d.get("context_usage_lean_mode", "log") or "log").strip().lower(),
            compression_no_progress_skip=bool(
                d.get("compression_no_progress_skip", True)),
            certainty_tiers_enabled=bool(d.get("certainty_tiers_enabled", True)),
            # 2026-12-09 任务 A：默认关，影子期只打日志
            support_score_shadow_enabled=bool(
                d.get("support_score_shadow_enabled", False)),
            # 2026-12-11 钉子：影子默认开（只打日志），注入默认关
            pin_title_shadow_enabled=bool(
                d.get("pin_title_shadow_enabled", True)),
            pin_title_enabled=bool(d.get("pin_title_enabled", False)),
            cold_start_topn=_int(d.get("cold_start_topn"), 0, 0, 20),
            cold_start_gap_hours=_float(d.get("cold_start_gap_hours"), 6.0, 0.5, 168.0),
            cold_start_topn_shadow=bool(
                d.get("cold_start_topn_shadow", True)),
            bus_shadow_enabled=bool(d.get("bus_shadow_enabled", True)),
            emotion_hint_enabled=bool(d.get("emotion_hint_enabled", True)),
            cue_prefetch_enabled=bool(d.get("cue_prefetch_enabled", False)),
            cue_prefetch_top=_int(d.get("cue_prefetch_top"), 3, 1, 10),
            cue_prefetch_min_score=_float(d.get("cue_prefetch_min_score"), 0.35, 0.0, 1.0),
            cue_prefetch_semantic_floor=_float(d.get("cue_prefetch_semantic_floor"), 0.55, 0.0, 1.0),
            cue_prefetch_timeout_ms=_int(d.get("cue_prefetch_timeout_ms"), 800, 50, 5000),
            interest_fatigue_enabled=bool(d.get("interest_fatigue_enabled", True)),
            fatigue_window_hours=_float(d.get("fatigue_window_hours"), 24.0, 1.0, 240.0),
            memory_capacity_enabled=bool(d.get("memory_capacity_enabled", True)),
            memory_catalog_cap=_int(d.get("memory_catalog_cap"), 1200, 100, 100000),
            memory_summary_cap=_int(d.get("memory_summary_cap"), 2000, 100, 200000),
            memory_capacity_warn_pct=_int(d.get("memory_capacity_warn_pct"), 80, 50, 99),
            memory_capacity_compact_pct=_int(d.get("memory_capacity_compact_pct"), 90, 60, 100),
            memory_archive_enabled=bool(d.get("memory_archive_enabled", True)),
            memory_archive_summary_keep_days=_int(
                d.get("memory_archive_summary_keep_days"), 14, 1, 3650),
            memory_archive_catalog_keep_days=_int(
                d.get("memory_archive_catalog_keep_days"), 30, 1, 3650),
            memory_archive_catalog_importance=_float(
                d.get("memory_archive_catalog_importance"), 0.6, 0.0, 1.0),
            memory_archive_batch=_int(d.get("memory_archive_batch"), 500, 20, 2000),
            token_budget_enabled=bool(d.get("token_budget_enabled", True)),
            token_daily_cap=_int(d.get("token_daily_cap"), 0, 0, 1000000000),
            token_warn_pct=_int(d.get("token_warn_pct"), 80, 50, 99),
            token_price_prompt_per_m=_float(
                d.get("token_price_prompt_per_m"), 0.0, 0.0, 10000.0),
            token_price_completion_per_m=_float(
                d.get("token_price_completion_per_m"), 0.0, 0.0, 10000.0),
            purpose_risk_enabled=bool(d.get("purpose_risk_enabled", True)),
            purpose_risk_max=_float(d.get("purpose_risk_max"), 0.85, 0.3, 1.0),
            carrier_mutex_enabled=bool(d.get("carrier_mutex_enabled", True)),
            carrier_mutex_gap=_int(d.get("carrier_mutex_gap"), 1800, 60, 86400),
            receipt_watchdog_enabled=bool(d.get("receipt_watchdog_enabled", True)),
            receipt_timeout_min=_int(d.get("receipt_timeout_min"), 20, 3, 180),
            compaction_idle_gate_enabled=bool(
                d.get("compaction_idle_gate_enabled", True)),
            compaction_idle_min=_int(d.get("compaction_idle_min"), 30, 0, 720),
            self_note_enabled=bool(d.get("self_note_enabled", True)),
            self_note_max_items=_int(d.get("self_note_max_items"), 40, 5, 200),
            self_note_session_gap_min=_int(
                d.get("self_note_session_gap_min"), 180, 10, 10080),
            self_note_inject_max_items=_int(
                d.get("self_note_inject_max_items"), 8, 1, 40),
            token_ledger_enabled=bool(d.get("token_ledger_enabled", True)),
            token_cached_price_ratio=_float(
                d.get("token_cached_price_ratio"), 1.0, 0.0, 1.0),
        )
        # 2026-12-09 任务 B：刷新 cue 预检索参数快照（main.py 不改，靠这里接线）
        global _ACTIVE_CUE_OPTIONS
        _ACTIVE_CUE_OPTIONS = (_cfg.cue_prefetch_enabled, _cfg.cue_prefetch_top,
                               _cfg.cue_prefetch_min_score, _cfg.cue_prefetch_timeout_ms,
                               _cfg.cue_prefetch_semantic_floor)
        global _ACTIVE_HIPPOCAMPUS_OPTIONS
        _ACTIVE_HIPPOCAMPUS_OPTIONS = (_cfg.reality_layer_mode,
                                       _cfg.topic_coords_mode)
        global _ACTIVE_PREFILTER_OPTIONS
        _ACTIVE_PREFILTER_OPTIONS = _cfg.prefilter_mode
        global _ACTIVE_LOW_FREQ_OPTIONS
        _ACTIVE_LOW_FREQ_OPTIONS = (
            _flag(d.get("low_freq_memory_guard"), True),
            _int(d.get("low_freq_window_days"), 30, 1, 365),
            _int(d.get("low_freq_min_messages"), 10, 1, 100000),
            frozenset(owners | private_allow),
        )
        return _cfg

    def allows_group(self, group_id: str | int | None) -> bool:
        return self.enabled and bool(group_id) and str(group_id) in self.group_whitelist
