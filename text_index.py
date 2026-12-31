from __future__ import annotations
import re
from typing import Iterable

ASCII_PATTERN = re.compile(r'[a-zA-Z0-9_-]{2,}')
CJK_PATTERN = re.compile(r'[\u3400-\u4dbf\u4e00-\u9fff]+')

def clamp(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


def normalize_tags(tags: Iterable[str] | str | None) -> list[str]:
    if isinstance(tags, str):
        tags = re.split(r"[,;\uFF0C\uFF1B]", tags)
    values: list[str] = []
    for tag in tags or []:
        value = str(tag).strip().lower()
        if value and value not in values:
            values.append(value)
    return values[:32]


def search_tokens(text: str) -> list[str]:
    text = " ".join(str(text or "").lower().split())
    tokens = ASCII_PATTERN.findall(text)
    for fragment in CJK_PATTERN.findall(text):
        chars = list(fragment)
        tokens.extend(chars)
        tokens.extend("".join(chars[index : index + 2]) for index in range(len(chars) - 1))
    return list(dict.fromkeys(token for token in tokens if token))[:160]


def search_text(*parts: str) -> str:
    return " ".join(search_tokens("\n".join(parts)))


def match_query(query: str) -> str:
    tokens = [token.replace(chr(34), "") for token in search_tokens(query)[:32]]
    return " OR ".join(chr(34) + token + chr(34) for token in tokens)


def channel_base(chat_key: str) -> str:
    """从 chat_key 推导「频道本体」（把实例标识换成适配器前缀）。

    部分部署会把同一个群交给多个账号同时接收消息，各自得到一份 chat_key：
    ``<适配器>-<实例>:group_<群号>``。这些 chat_key 指向的是**同一个群**，
    只是回答的人（bot 账号）不同::

        onebot_v11-101:group_303
        onebot_v11-202:group_303
            ↓
        onebot_v11:group_303

    刻意**保留适配器前缀**（``onebot_v11``），这样不同适配器下的同号频道
    不会被误并成同一个「群」。单账号部署（chat_key 形如
    ``onebot_v11-group_303``，没有实例段）原样返回 —— 此时不存在
    可同步的兄弟频道，跨实例同步会自然退化成「只改当前频道」。
    """
    text = str(chat_key or "").strip()
    head, separator, tail = text.partition(":")
    if separator and tail.startswith(("group_", "private_")):
        adapter = head.split("-", 1)[0] if "-" in head else head
        return f"{adapter}{separator}{tail}"
    return text


