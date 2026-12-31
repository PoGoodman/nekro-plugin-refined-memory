"""Internal API for an explicitly bound private settlement worker. No HTTP or sandbox route."""
import asyncio
from dataclasses import dataclass
import re
import time

from .engine import storage
from .favorability import recall_ceiling
from .plugin import config, plugin
from .policy import contains_sensitive_secret, fingerprint

READY = False


@dataclass(frozen=True)
class Record:
    id: str
    content: str
    scope: str
    updated_at: float
    locked: bool
    min_favor: int


@dataclass(frozen=True)
class Outcome:
    status: str
    memory_id: str | None = None


def bind(chat):
    if not READY:
        raise RuntimeError("Memory service unavailable")
    if not re.fullmatch(r"onebot_v11-private_[1-9][0-9]*", chat):
        raise ValueError("Private chat required")
    return Service(chat)


class Service:
    def __init__(self, chat):
        self.chat = chat
        self.owner = chat.rsplit("_",1)[1]

    def _guard(self):
        enabled = plugin.is_enabled
        if not READY or not (enabled() if callable(enabled) else enabled):
            raise RuntimeError("Memory service unavailable")

    def _ceiling(self):
        self._guard()
        favor = storage.get_favor(chat_key=self.chat, user_id=self.owner)
        return recall_ceiling(channel_type="private", verified=True,
            stage=favor.stage if favor else config.FAVOR_DEFAULT_STAGE,
            strict=config.STRICT_MEMORY_GATING, public_groups=config.GROUP_PUBLIC_MEMORY_ONLY,
            stage_gate=bool(config.ENABLE_FAVORABILITY and config.ENABLE_FAVOR_GATING))

    def _visible(self, db, ids, ceiling, *, window=None):
        if window is not None:
            condition = "m.created_at>? AND m.created_at<=?"
            params = window
        else:
            if not ids:
                return {}
            condition = "m.id IN (" + ",".join("?" for _ in ids) + ")"
            params = ids
        rows = db.execute(f"""SELECT m.id,m.content,m.updated_at,m.min_favor,p.scope,p.locked
            FROM memories m
            JOIN memory_policy p ON p.memory_id=m.id AND p.chat_key=m.chat_key
            WHERE m.chat_key=? AND p.owner=? AND {condition} AND m.status='active'
            AND ((p.scope='personal' AND m.user_id=?) OR (p.scope='shared' AND m.user_id=''))
            ORDER BY m.created_at,m.id""",
            (self.chat,self.owner,*params,self.owner))
        return {r["id"]: Record(r["id"],r["content"],"L1" if r["scope"]=="personal" else "L2",
                                r["updated_at"],bool(r["locked"]),r["min_favor"])
                for r in rows if (ceiling is None or r["min_favor"]<=ceiling)
                and not contains_sensitive_secret(r["content"])}

    def _read(self, db, mid, ceiling):
        return self._visible(db,(mid,),ceiling).get(mid)

    def _search(self, query, limit, exact=None):
        with storage.transaction() as db:
            ceiling = self._ceiling()
            if exact is not None:
                return self._read(db,exact,ceiling)
            rows = storage.search_memories(chat_key=self.chat,query=query,user_id=self.owner,
                        limit=50,track=False,cross=False,min_favor_ceiling=ceiling)
            visible = self._visible(db,[m.id for m in rows],ceiling)
            return tuple(visible[m.id] for m in rows if m.id in visible)[:max(1,min(limit,30))]

    async def search_for_settlement(self,query,limit):
        return await asyncio.to_thread(self._search,query,limit)

    async def additions_for_settlement(self, after, through):
        def read():
            with storage.transaction() as db:
                return tuple(self._visible(db,(),self._ceiling(),window=(after,through)).values())
        return await asyncio.to_thread(read)

    async def get_memory_metadata(self,memory_id):
        return await asyncio.to_thread(self._search,"",1,memory_id)

    def _receipt(self, db, sid, ceiling, item):
        row = db.execute("""SELECT memory_id FROM memory_sources
            WHERE chat_key=? AND owner=? AND source_id=?""",
            (self.chat,self.owner,sid)).fetchone()
        if not row:
            return None
        if item is not None:
            current = self._read(db,row[0],ceiling)
            if (not current or current.content != item.content.strip()
                    or current.scope != item.scope or current.min_favor != item.min_favor):
                # The commit survived but the target was later removed, changed or hidden.
                return Outcome("applied_unlinked")
        return Outcome("already_applied",row[0])

    def _lookup(self, item):
        if not re.fullmatch("[0-9a-f]{64}",item.item_key):
            return Outcome("rejected")
        with storage.transaction() as db:
            return self._receipt(db,"settlement:"+item.item_key,self._ceiling(),item)

    async def get_settlement_receipt(self, item):
        return await asyncio.to_thread(self._lookup,item)

    def _apply(self, key, refs, item, previous):
        if not re.fullmatch("[0-9a-f]{64}",key) or not refs:
            return Outcome("rejected")
        sid = "settlement:"+key
        with storage.transaction() as db:
            ceiling = self._ceiling()
            # Use existing transactional source ledger, including for archive-only operations.
            receipt = self._receipt(db,sid,ceiling,item)
            if receipt:
                return receipt
            old = None
            if previous is not None:
                old = self._read(db,previous.id,ceiling)
                if (not old or old.locked or old.updated_at!=previous.updated_at
                        or old.scope!=previous.scope or old.min_favor!=previous.min_favor
                        or old.content!=previous.content):
                    return Outcome("conflict")
            if item is not None:
                content = item.content.strip()
                scope = {"L1":"personal","L2":"shared"}.get(item.scope)
                if (not scope or not content or len(content)>600 or contains_sensitive_secret(content)
                        or type(item.min_favor) is not int or item.min_favor<0
                        or (ceiling is not None and item.min_favor>ceiling)
                        or (old and (item.scope!=old.scope or item.min_favor!=old.min_favor))):
                    return Outcome("rejected")
                if db.execute("SELECT 1 FROM forgotten WHERE chat_key=? AND owner=? AND signature=?",
                              (self.chat,self.owner,fingerprint(content))).fetchone():
                    return Outcome("rejected")
                duplicate = db.execute("""SELECT m.id,p.scope,m.min_favor FROM memories m
                    JOIN memory_policy p ON p.memory_id=m.id WHERE m.chat_key=? AND p.owner=?
                    AND m.content=? AND m.status='active'""",(self.chat,self.owner,content)).fetchall()
                if duplicate:
                    if len(duplicate)!=1 or duplicate[0]["scope"]!=scope or duplicate[0]["min_favor"]!=item.min_favor:
                        return Outcome("conflict")
                    mid = duplicate[0]["id"]
                    if old and old.id==mid:
                        return Outcome("conflict")
                    db.execute("INSERT INTO memory_sources VALUES(?,?,?,?)",(self.chat,self.owner,sid,mid))
                else:
                    record = storage.store_once(source_id=sid,owner=self.owner,scope=scope,
                        chat_key=self.chat,content=content,source="settlement",
                        memory_type="episodic" if content.startswith("【") else "semantic",
                        min_favor=item.min_favor)
                    if not record:
                        raise RuntimeError("Memory not committed")
                    mid = record.id
            else:
                mid = old.id
                db.execute("INSERT INTO memory_sources VALUES(?,?,?,?)",(self.chat,self.owner,sid,mid))
            now = time.time()
            if old:
                # State changes must not create or remove user-forget fingerprints.
                db.execute("UPDATE memories SET status='archived',updated_at=? WHERE id=?",(now,old.id))
                db.execute("INSERT INTO memory_audit VALUES(?,?,?,?)",
                           (self.chat,old.id,"superseded:"+sid,now))
            db.execute("INSERT INTO memory_audit VALUES(?,?,?,?)",(self.chat,mid,sid,now))
            return Outcome("applied",mid)

    async def store_settlement_memory(self,item):
        return await asyncio.to_thread(self._apply,item.item_key,item.evidence_refs,item,None)

    async def replace_memory(self,previous,item):
        return await asyncio.to_thread(self._apply,item.item_key,item.evidence_refs,item,previous)

    async def archive_superseded(self,previous,*,item_key,evidence_refs):
        return await asyncio.to_thread(self._apply,item_key,evidence_refs,None,previous)
