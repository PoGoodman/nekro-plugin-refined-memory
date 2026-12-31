"""Check source, attribution and literal value; semantic accuracy still needs review."""
import re

_UNCERTAIN = re.compile(r"[?\uff1f]|\u542c\u8bf4|\u4f20\u95fb|\u636e\u8bf4|\u53ef\u80fd|\u731c\u6d4b|\u662f\u5426|\u5417\s*$|\b(?:maybe|rumou?r|apparently|suppose|guess|heard)\b", re.I)


def direct(row, uid, value=""):
    text = row.content_text.strip()
    return bool(row.message_kind == "user" and not row.is_recalled and uid
                and str(row.platform_userid) == uid and text and value in text
                and not _UNCERTAIN.search(text))
