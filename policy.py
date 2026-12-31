"""Server-only policy. Never put these rules in tool schemas or model feedback."""
import re
import hashlib

DENY = re.compile(r"别记|不要记|不许记|不要保存|不要存|忘掉|忘了这|请忘记|禁止记录|do not (?:store|remember)|forget this",re.I)
UNCERTAIN = re.compile(r"[?？「」『』“”\"《》]|\[(?:回复|引用|reply|quote)|假如|如果|举例|例如|比如|他说|她说|引用|规则|关键词|怎么|是否|能否|听说|据说|转述|测试|假设|开玩笑|无需|不必|不用|不要(?!忘记)|取消|撤销")
PERSONAL = re.compile(r"我(?:的|是|叫|想|喜欢|讨厌|偏好|不吃|希望|住|爱|不喜欢|生日)|请记住|记得|以后|答应|承诺|约定|我们|咱们|我俩|叫我|\b(?:my|i|we|our|remember)\b",re.I)
THIRD = re.compile(r"明确(?:要求|拒绝)|拒绝了.+(?:请求|关系)|表现出.{0,12}(?:倾向|依赖感)|向.{1,12}寻求亲密")
ADDRESS = re.compile(r"\[@id:([^;@\]]+)[^]]*\]")
GRANT = "将其设定为L3"


def fingerprint(text):
    return hashlib.sha256("".join(text.casefold().split()).encode()).hexdigest()


def audience(chat):
    return 'private' if '-private_' in chat or ':private_' in chat else 'group'


_LOOKUP = re.compile(
    r"(?:能不能|能否|有没有|帮我|能|可以|请|你|试着|再|去|^)(?:搜|查|找)(?:一下|一[查找搜]|[得不]?到|看|索|询|这|记忆)|"
    r"记忆库里|还记得|有没有记|记住了[吗没]|记上了[吗没]|(?:记得|记住|记下|记过|知道).{0,80}吗[？?。！!]*$"
)


LEVELS = {"personal": "L1", "local_low": "L1", "shared": "L2", "cross": "L3"}
REQUESTS = {"l1": "personal", "l2": "shared", "l3": "cross",
            "personal": "personal", "shared": "shared", "cross": "cross", "": "personal"}


def classify(row, chat, owner, turn_id, content, scope):
    """Only the framework-bound event can authorize a request."""
    if (not row or row.message_kind != "user" or row.is_recalled or row.chat_key != chat
            or str(row.platform_userid) != owner or owner in ("", "0", "-1")
            or str(turn_id or "") in ("", "0", "-1") or str(row.message_id) != str(turn_id)
            or str(row.sender_id) == "-1" or not isinstance(content, str) or not content.strip()
            or not isinstance(scope, str)):
        return "skip"
    requested = REQUESTS.get(scope.strip().lower(), "skip")
    if requested == "cross" and GRANT not in (row.content_text or ""):
        return "local_low"
    return requested


# Group notes are distinct from long-term memory. Keep their existing consent checks.
_SHARE = re.compile(r"(?:^|[，,。！!：:\s])(?:请|麻烦|帮我|请你|你可以|请帮我)*(?:告诉大家|告诉全群|向全群公开|群内共享|群里共享|分享给全群)")
_RESTRICT = re.compile(r"别告诉|不告诉|不记得|别共享|不用记|不可|不要跨|禁止跨|不许跨|不要共享|不想|不希望|只在|仅限|仅在|只限|别在|不准|并非|不代表|不需要|不要求|别分享|不是让|不想让|不可以")
_QUOTE = re.compile(r"""['‘’“”"「」『』]|转发|复述|翻译|示例|模仿|提到|原文|可能|也许|假装|别人说|传闻|猜测|吗[。！]?$""", re.I)


def allow_group_note(row, chat, owner, content):
    if not row or not isinstance(content, str):
        return False
    raw = (row.content_text or "").strip()
    body = content.strip()
    if (row.message_kind != "user" or row.is_recalled or row.chat_key != chat
            or str(row.platform_userid) != owner or owner in ("", "0", "-1")
            or str(row.message_id or "") in ("", "0", "-1") or len(body) < 2
            or contains_sensitive_secret(raw) or DENY.search(raw) or THIRD.search(raw)
            or THIRD.search(body) or ADDRESS.search(raw) or ADDRESS.search(body)
            or not PERSONAL.search(raw) or UNCERTAIN.search(raw)
            or _QUOTE.search(raw) or _RESTRICT.search(raw)):
        return False
    if _LOOKUP.search(raw) and not re.search(r"(?:请|帮我|希望你|重新|务必|务必要|给我)记住", raw):
        return False
    return any((m := _SHARE.search(c)) and body in c[m.end():]
               for c in re.split(r"[。！；;!\n]", raw))


SENSITIVE_MEMORY_PATTERNS = (
    re.compile(r"-----BEGIN (?:OPENSSH|RSA|EC|DSA|PRIVATE) PRIVATE KEY-----", re.IGNORECASE),
    re.compile(
        r"\b(?:password|passwd|pwd|api[_ -]?key|access[_ -]?token|secret(?:[_ -]?key)?)\b"
        r"\s*(?:is|[:=])\s*\S+",
        re.IGNORECASE,
    ),
    re.compile(r"(?:\u5bc6\u7801|\u53e3\u4ee4|\u5bc6\u94a5|\u4ee4\u724c)\s*(?:\u662f|\u4e3a|[:\uff1a=])\s*\S+"),
    re.compile(r"\bsk-[a-zA-Z0-9_-]{16,}\b"),
)

def contains_sensitive_secret(content: str) -> bool:
    return any(pattern.search(content) for pattern in SENSITIVE_MEMORY_PATTERNS)


