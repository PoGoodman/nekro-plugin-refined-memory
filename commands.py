"""Private operator access to the current QQ conversation only."""
import asyncio
import logging
import re
import secrets
import time
from typing import Annotated

from nekro_agent.services.command.base import CommandPermission
from nekro_agent.services.command.ctl import CmdCtl
from nekro_agent.services.command.schemas import Arg, CommandExecutionContext, CommandResponse

from . import admin
from .engine import contains_sensitive_secret, storage
from .plugin import config, plugin
from .policy import LEVELS

LOG = logging.getLogger(__name__)
HELP = """长期记忆 · 当前私聊
/rm status  各等级数量
/rm search keyword  搜索有效记忆
/rm archived  查看归档，可追加关键词
/rm show M101  查看正文
/rm archive M101  归档
/rm restore M101  恢复
/rm level M101 L3  调整为 L1/L2/L3
/rm delete M101  获取删除确认码
/rm config  查看可管理配置
/rm set recall 6  设置自动召回条数"""
FIELDS = {"recall":"AUTO_RECALL_LIMIT","auto":"ENABLE_AUTO_RECALL","budget":"PROMPT_MAX_CHARS",
          "window":"SLIDING_WINDOW_MESSAGES","chars":"SLIDING_WINDOW_MSG_CHARS",
          "facts":"FACT_PROMPT_LIMIT","archive_days":"ARCHIVE_AFTER_DAYS"}
pending = {}
lock = asyncio.Lock()


def preview(content,size):
    if contains_sensitive_secret(content):
        return "内容敏感，请在管理页查看"
    return content[:size]+("…" if len(content)>size else "")


def configure(ctx,parts):
    if parts==["config"]:
        return "\n".join(f"{n:02} {key} {getattr(config,k)} · {type(config).model_fields[k].title}"
                         for n,(key,k) in enumerate(FIELDS.items(),1))
    if len(parts)!=3 or parts[0]!="set":
        raise ValueError
    _,name,raw=parts
    if name.isdecimal() and 1<=int(name)<=len(FIELDS):
        name=list(FIELDS)[int(name)-1]
    k=FIELDS[name]
    old=getattr(config,k)
    value={"on":True,"off":False}[raw] if type(old) is bool else int(raw)
    checked=type(config).model_validate({**config.model_dump(),k:value})
    try:
        setattr(config,k,getattr(checked,k))
        plugin.save_config(config)
    except Exception:
        setattr(config,k,old)
        raise
    LOG.info("rm operator=%s setting=%s %s -> %s",ctx.user_id,k,old,value)
    return f"已保存 {name}  {old} → {value}"


def memory(chat,args):
    parts=args.split()
    op=parts[0].lower()
    if op=="status" and len(parts)==1:
        with storage.connect() as db:
            rows=db.execute("""SELECT m.status,coalesce(p.scope,case when m.user_id=''
                then 'shared' else 'personal' end) AS level,count(*) AS n
                FROM memories m LEFT JOIN memory_policy p ON p.memory_id=m.id
                WHERE m.chat_key=? GROUP BY m.status,level""",(chat,))
            counts={"L1":0,"L2":0,"L3":0,"archived":0}
            for status,scope,n in rows:
                counts["archived" if status=="archived" else LEVELS[scope]]+=n
        return " · ".join(f"{k} {v}" for k,v in counts.items())
    if op in ("search","archived"):
        query=" ".join(parts[1:])
        if op=="search" and not query:
            raise ValueError
        page=admin.page(storage,"memories",chat,query,"active" if op=="search" else "archived",0,10)
        return "\n".join([f"共 {page['total']} 条，最多显示 10 条"]+
                         [f"M{r['short_id']} {LEVELS[r['scope']]} {preview(r['content'],75)}" for r in page["items"]])
    if op not in ("show","level","archive","restore","delete","confirm"):
        raise ValueError
    if len(parts)!=(3 if op in ("level","confirm") else 2) or not re.fullmatch(r"[mM][1-9][0-9]{0,17}",parts[1]):
        raise ValueError
    ident=int(parts[1][1:])
    with storage.transaction() as db:
        row=storage.get_memory(ident)
        if not row or row.chat_key!=chat:
            raise ValueError
        if op=="show":
            p=db.execute("SELECT scope FROM memory_policy WHERE memory_id=?",(row.id,)).fetchone()
            scope=p[0] if p else ("personal" if row.user_id else "shared")
            return f"M{ident} {LEVELS[scope]} · {row.status}\n{preview(row.content,1200)}"
        if op=="delete":
            code=secrets.token_hex(4)
            pending[chat]=(row.id,row.updated_at,code,time.monotonic()+90)
            return f"永久删除 M{ident}？90 秒内发送\n/rm confirm M{ident} {code}"
        if op=="confirm":
            ticket=pending.pop(chat,None)
            if (not ticket or ticket[:3]!=(row.id,row.updated_at,parts[2]) or time.monotonic()>=ticket[3]):
                return "确认无效、过期或记录已变更，请重新申请删除"
            if not storage.forget(chat,"",row.id,admin=True,permanent=True):
                raise ValueError
            return f"已永久删除 M{ident}"
        if op=="level":
            scope={"L1":"personal","L2":"shared","L3":"cross"}[parts[2].upper()]
            changes={"scope":scope}
        else:
            changes={"status":"archived" if op=="archive" else "active"}
        admin.edit(storage,chat,row.id,changes)
        return f"M{ident} 已更新 · {parts[2].upper() if op=='level' else changes['status']}"


@plugin.mount_command(name="rm",description="Refined Memory administration",
                      permission=CommandPermission.SUPER_USER,internal=True)
async def rm(context: CommandExecutionContext,
             args: Annotated[str,Arg("Action",positional=True,greedy=True)]="") -> CommandResponse:
    if not (context.is_super_user and context.adapter_key=="onebot_v11" and
            context.chat_key=="onebot_v11-private_"+context.user_id):
        return CmdCtl.failed("仅限 QQ 超级用户私聊")
    parts=args.lower().split()
    if not parts or parts==["help"]:
        return CmdCtl.success(HELP)
    try:
        async with lock:
            if parts[0] in ("config","set"):
                result=configure(context,parts)
            else:
                result=await asyncio.to_thread(memory,context.chat_key,args)
        return CmdCtl.success(result.replace("[","［"))
    except (KeyError,ValueError):
        return CmdCtl.failed("参数、编号或归属无效，请查看 /rm help")
    except Exception as exc:
        LOG.error("rm failure %s",type(exc).__name__)
        return CmdCtl.failed("操作未完成，请检查插件状态")
