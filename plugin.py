import inspect

from pydantic import Field

from nekro_agent.api.plugin import ConfigBase, NekroPlugin


def _framework_supports_webui_path() -> bool:
    """探测当前 NekroAgent 框架是否支持 NekroPlugin(webui_path=...)。

    该参数由 NekroAgent 2.4.0 引入。旧版框架（< 2.4.0）的 NekroPlugin.__init__
    没有这个形参，直接传会在构造时抛 TypeError，导致整个插件加载失败。
    这里做运行时探测：新版才传，旧版优雅降级（仅少了面板「页面」Tab）。
    """
    try:
        return "webui_path" in inspect.signature(NekroPlugin.__init__).parameters
    except (TypeError, ValueError):
        return False


# 面板插件详情页的「页面」Tab：框架会把 web/ 目录作为静态根，
# 用同源 iframe 内嵌 /plugins/<key>/__webui__/favor.html（无需额外鉴权）。
# 仅在框架支持时传入，兼容 NekroAgent < 2.4.0。
_plugin_kwargs: dict = {
    "name": "Refined Memory",
    "module_name": "nekro_memory_angel",
    "description": "主动记忆、分级召回、短期对话窗口、结构化事实、笔记与好感度管理",
    "version": "2.0.0",
    "author": "SallGoodman",
    "url": "https://github.com/PoGoodman/nekro-plugin-refined-memory",
    "allow_sleep": False,
}
if _framework_supports_webui_path():
    _plugin_kwargs["webui_path"] = "web/favor.html"

plugin = NekroPlugin(**_plugin_kwargs)


@plugin.mount_config()
class AngelMemoryConfig(ConfigBase):
    def dump_config(self, file_path=None):
        super().dump_config(file_path)
        if self is globals().get("config") and plugin.is_enabled:
            from .main import apply_storage_settings
            apply_storage_settings()

    # ------------------------------------------------------------ 记忆总控

    FILTER_INTERNAL_MESSAGES: bool = Field(default=True, title="Exclude internal memory inputs")
    STRICT_TRIGGER_IDENTITY: bool = Field(default=True, title="Bind memory to event sender")
    STRICT_FACT_EXTRACTION: bool = Field(default=True, title="Require user evidence for facts")
    ENABLE_AUTO_RECALL: bool = Field(default=True, title="启用自动回忆")
    AUTO_RECALL_LIMIT: int = Field(default=6, ge=1, le=20, title="自动回忆结果上限")
    PROMPT_MAX_CHARS: int = Field(
        default=6000,
        ge=1000,
        le=20000,
        title="提示词总字符预算",
        description="所有记忆分层的字符总和上限，按下面的预算比例切分；不会把全部记忆一股脑塞进去。",
    )
    MAX_MEMORIES_PER_SCOPE: int = Field(default=1000, ge=50, le=10000, title="每个作用域最大活跃记忆数")
    MAINTENANCE_INTERVAL_HOURS: int = Field(default=24, ge=1, le=720, title="维护间隔小时数")
    ARCHIVE_AFTER_DAYS: int = Field(default=180, ge=7, le=3650, title="弱记忆归档天数")
    ARCHIVE_STRENGTH_THRESHOLD: float = Field(default=0.28, ge=0.0, le=1.0, title="归档强度阈值")

    # ---------------------------------------------------------- 记忆分层

    ENABLE_SLIDING_WINDOW: bool = Field(
        default=True,
        title="启用短期滑动窗口",
        description="把最近若干条原始对话作为短期层注入；不落库、每轮重建，窗口之外的内容不会自动补记。",
    )
    SLIDING_WINDOW_MESSAGES: int = Field(default=16, ge=2, le=100, title="滑动窗口消息条数")
    SLIDING_WINDOW_MSG_CHARS: int = Field(default=160, ge=20, le=1000, title="窗口内单条消息截断字符数")

    ENABLE_FACTS: bool = Field(
        default=True,
        title="启用结构化事实",
        description="把「谁·什么属性·什么值」抽成结构化记录持久化，检索时按需取用，而不是把原始对话反复塞进提示词。",
    )
    FACT_PROMPT_LIMIT: int = Field(default=8, ge=1, le=50, title="提示词中注入的事实条数")

    PROMPT_BUDGET_WINDOW: int = Field(default=25, ge=0, le=80, title="预算占比：短期窗口")
    PROMPT_BUDGET_FACTS: int = Field(default=15, ge=0, le=80, title="预算占比：结构化事实")
    PROMPT_BUDGET_MEMORIES: int = Field(default=30, ge=0, le=80, title="预算占比：长期记忆")
    PROMPT_BUDGET_RELATION: int = Field(default=12, ge=0, le=80, title="预算占比：关系状态")
    RESPECT_UPSTREAM_MEMORY: bool = Field(
        default=True,
        title="谦让上游记忆系统",
        description="检测到 NekroAgent 自带记忆系统开启时，自动压缩本插件的注入预算，避免两套记忆互相挤占上下文。",
    )

    # ---------------------------------------------------- 好感度（状态机）

    ENABLE_FAVORABILITY: bool = Field(
        default=True,
        title="启用关系状态机",
        description="按「频道 + 用户」维护关系阶段；变化由关系事件驱动，而不是纯数值加减。",
    )
    ENABLE_FAVOR_GATING: bool = Field(
        default=True, title="启用关系门槛",
        description="检索前过滤未解锁的记忆，不提供摘要。",
    )
    STRICT_MEMORY_GATING: bool = Field(
        default=True, title="严格记忆门槛",
        description="身份或场合不明、关系门槛停用时只读 min_favor=0。",
    )
    GROUP_PUBLIC_MEMORY_ONLY: bool = Field(
        default=True, title="群聊仅召回公开的普通记忆",
        description="普通记忆只读当前群 min_favor=0 的记录。L3 仅限本人触发，按来源会话的关系阶段判定。",
    )
    FAVOR_DEFAULT_STAGE: str = Field(
        default="中立",
        title="新档案默认关系阶段",
        description="可选：排斥 / 保留 / 中立 / 亲近 / 偏爱 / 特别亲密。",
    )
    FAVOR_MAX_ABS_SCORE: int = Field(
        default=100, ge=10, le=10000, title="展示分绝对值上限",
        description="展示分只是从关系阶段投影出来的排序值，不是权威状态。",
    )
    FAVOR_EXPOSE_NUMBERS: bool = Field(
        default=False,
        title="提示词中暴露内部数值",
        description="默认关闭：只告诉模型当前阶段与互动指导语，不把分数/权重塞进提示词。",
    )
    FAVOR_MIN_INTERVAL_MINUTES: int = Field(
        default=3, ge=0, le=10080, title="同一用户两次关系事件的最小间隔（分钟）", description="0 表示不限制。",
    )
    FAVOR_MAX_EVENTS_PER_DAY: int = Field(default=30, ge=1, le=500, title="同一用户每日最多关系事件数")
    FAVOR_MAX_POSITIVE_PER_DAY: int = Field(default=20, ge=1, le=500, title="同一用户每日最多正向事件数")
    FAVOR_MAX_NEGATIVE_PER_DAY: int = Field(default=12, ge=1, le=500, title="同一用户每日最多负向事件数")
    FAVOR_REPEAT_DECAY: float = Field(
        default=0.25, ge=0.0, le=5.0, title="同类型事件边际递减系数",
        description="同一阶段内同类型事件重复出现时权重按 1/(1+k·n) 衰减。",
    )
    FAVOR_STAGE_MIN_KINDS: int = Field(
        default=1, ge=1, le=8, title="升级所需的最少事件种类数",
        description="防止单一种类事件反复刷分推动阶段跃迁。默认 1 = 不强制种类多样性。",
    )
    FAVOR_EVIDENCE_HALF_LIFE_HOURS: int = Field(
        default=72, ge=1, le=8760, title="阶段内证据半衰期（小时）",
        description="证据随时间按半衰期衰减；衰减的是证据权重，不是分数。",
    )
    FAVOR_ERODE_INTERVAL_HOURS: int = Field(default=12, ge=1, le=8760, title="证据衰减结算间隔（小时）")
    FAVOR_REQUIRE_CONCRETE_EVIDENCE: bool = Field(
        default=False, title="要求具体证据",
        description="开启后，证据只有「聊得不错」这类氛围描述、没有具体行为时不予记录。默认关闭。",
    )
    FAVOR_AI_PROMOTE_ENABLED: bool = Field(
        default=True,
        title="允许 AI 自主提升关系阶段",
        description=(
            "开启后，AI 可以在对话中判断「这个人值得更进一步」并直接把关系阶段提升一级，"
            "不再需要攒够事件种类与停留时长。"
            "这是把「要不要提升」的判断权交给 AI 的开关；关闭后 AI 只能通过记录关系事件间接影响阶段。"
        ),
    )
    FAVOR_AI_PROMOTE_PER_DAY: int = Field(
        default=3, ge=1, le=50, title="同一用户每日可被 AI 自主提升的次数上限",
        description="防止通过话术诱导 AI 反复给自己刷阶段；超限后本次提升被拒绝。",
    )
    FAVOR_MAX_EVIDENCE_CHARS: int = Field(default=200, ge=20, le=2000, title="单条事件证据字符上限")
    FAVOR_MAX_EVENT_HISTORY: int = Field(default=12, ge=1, le=200, title="单用户事件记录保留条数")
    FAVOR_PROMPT_EVENT_LIMIT: int = Field(default=3, ge=1, le=10, title="提示词中展示的最近事件条数")
    FAVOR_MAX_TAGS: int = Field(default=6, ge=1, le=32, title="单用户关系标签上限")

    WEBUI_ACCESS_KEY: str = Field(
        default="",
        title="WebUI 访问密钥",
        description="留空表示只能用 NekroAgent 管理员身份访问好感度管理页；填写后可在独立页面临时查看频道信息，不能执行管理操作。",
    )


config: AngelMemoryConfig = plugin.get_config(AngelMemoryConfig)
