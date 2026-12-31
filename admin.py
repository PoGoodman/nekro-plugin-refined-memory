"""Bounded channel queries and administrator-only maintenance."""
import json
import time
from .storage import search_text

TABLES=("memories","notes","facts","digests","user_profiles","soul_states","favorability",
        "favorability_events","memory_policy","memory_sources","forgotten","memory_audit",
        "consolidation_jobs","favor_daily_stats","favor_kinds","state")
SEARCH={
    "memories":("content","summary","tags_json","user_id","memory_type","source","short_id"),
    "notes":("title","content","tags_json","source","short_id"),
    "facts":("subject","attribute","value","user_id","source","short_id"),
    "memory_audit":("memory_id","action"),
}


def page(store,table,chat,query,status,offset,limit):
    if not chat.strip() or table not in SEARCH or status not in ("active","archived"):
        raise ValueError("无效范围")
    fields=SEARCH[table]
    where=["chat_key=?"]
    params=[chat]
    if table in ("memories","facts"):
        where.append("status=?")
        params.append(status)
    if query.strip():
        where.append("("+" OR ".join(f"instr(lower({k}),lower(?))>0" for k in fields)+")")
        params.extend([query.strip()]*len(fields))
    sql=f" FROM {table} WHERE "+" AND ".join(where)
    order="created_at" if table=="memory_audit" else "updated_at"
    with store.connect() as db:
        db.execute("BEGIN")
        total=db.execute("SELECT count(*)"+sql,params).fetchone()[0]
        rows=db.execute("SELECT *"+sql+f" ORDER BY {order} DESC,rowid DESC LIMIT ? OFFSET ?",(*params,limit,offset))
        items=[]
        for row in rows:
            item=dict(row)
            if "tags_json" in item:
                item["tags"]=json.loads(item.pop("tags_json"))
            if table=="memories":
                policy=db.execute("SELECT scope,locked,owner FROM memory_policy WHERE memory_id=?",(row["id"],)).fetchone()
                item.update(dict(policy) if policy else {"scope":"personal" if row["user_id"] else "shared","locked":0,"owner":row["user_id"]})
                item["sources"]=[r[0] for r in db.execute("SELECT source_id FROM memory_sources WHERE memory_id=?",(row["id"],))]
            items.append(item)
    return dict(items=items,total=total)


def snapshot(store,chat):
    if not chat.strip():
        raise ValueError("需要明确频道")
    with store.connect() as db:
        db.execute("BEGIN")
        data={}
        for table in TABLES:
            field,value=("state_key","last_consolidated:"+chat) if table=="state" else ("chat_key",chat)
            data[table]=[dict(row) for row in db.execute(f"SELECT * FROM {table} WHERE {field}=?",(value,))]
    return dict(version=4,chat_key=chat,tables=data)


def restore(store,chat,payload,preview=True):
    """Fail on any conflict. Never replace another channel or silently renumber IDs."""
    if not chat or payload.get("version")!=4 or payload.get("chat_key")!=chat or set(payload.get("tables",{}))!=set(TABLES):
        raise ValueError("备份版本或频道不匹配")
    data=payload["tables"]
    with store.transaction() as db:
        for table in TABLES:
            field,value=("state_key","last_consolidated:"+chat) if table=="state" else ("chat_key",chat)
            if db.execute(f"SELECT 1 FROM {table} WHERE {field}=? LIMIT 1",(value,)).fetchone():
                raise ValueError("只允许恢复至空频道")
            fields=[x[1] for x in db.execute(f"pragma table_info({table})")]
            for row in data[table]:
                if set(row)!=set(fields) or row.get(field)!=value:
                    raise ValueError("备份字段或记录范围不匹配")
                if not preview:
                    db.execute(f"INSERT INTO {table} VALUES ("+",".join("?" for _ in fields)+")",
                               [row[k] for k in fields])
        ids={r["id"]:r for r in data["memories"]}
        for p in data["memory_policy"]:
            if p["memory_id"] not in ids or (p["scope"]=="cross" and p["owner"]!=ids[p["memory_id"]]["user_id"]):
                raise ValueError("无效的权限记录")
        if not preview and store._fts_enabled(db):
            for row in data["memories"]:
                db.execute("INSERT INTO memory_fts VALUES(?,?,?)",(row["id"],chat,search_text(row["content"],row["summary"],row["tags_json"])))
            for row in data["notes"]:
                db.execute("INSERT INTO note_fts VALUES(?,?,?)",(row["id"],chat,search_text(row["title"],row["content"],row["tags_json"])))
    return {"preview":preview,"counts":{k:len(v) for k,v in data.items()}}


def edit(store, chat, mid, changes):
    changes = dict(changes)
    with store.transaction() as db:
        row = store.get_memory(mid)
        if not row or row.chat_key != chat:
            raise ValueError("当前频道无此记忆")
        expected = changes.pop("expected_updated_at", None)
        if expected is not None and expected != row.updated_at:
            raise ValueError("记录已被修改，请重新加载后编辑")
        if not changes:
            raise ValueError("没有要保存的更改")
        fields = sorted(changes)
        db.execute("""INSERT OR IGNORE INTO memory_policy(memory_id,chat_key,owner,scope,locked)
                      VALUES(?,?,?,?,0)""",
                   (row.id, chat, row.user_id, "personal" if row.user_id else "shared"))
        policy = db.execute("SELECT * FROM memory_policy WHERE memory_id=? AND chat_key=?",
                            (row.id, chat)).fetchone()
        if not policy:
            raise ValueError("记忆归属不一致")
        old = policy["scope"]
        scope = changes.pop("scope", None)
        if scope is not None and scope not in ("personal", "shared", "cross"):
            raise ValueError("无效的记忆等级")
        if scope and scope != old:
            owner = policy["owner"]
            if scope != "shared" and (not owner or owner in ("0", "-1")):
                raise ValueError("缺少原始归属用户，无法改为个人记忆")
            if scope == "cross" and not store._identity_domain(chat, owner):
                raise ValueError("无法核实来源会话与记忆归属")
            db.execute("UPDATE memories SET user_id=? WHERE id=?",
                       ("" if scope == "shared" else owner, row.id))
            db.execute("UPDATE memory_policy SET scope=? WHERE memory_id=?", (scope, row.id))
            db.execute("INSERT INTO memory_audit VALUES(?,?,?,?)",
                       (chat, row.id, f"scope:{old}->{scope}", time.time()))
        if "locked" in changes:
            db.execute("UPDATE memory_policy SET locked=? WHERE memory_id=?",
                       (int(changes.pop("locked")), row.id))
        updated = store.update_memory(row.id, **changes)
        db.execute("INSERT INTO memory_audit VALUES(?,?,?,?)",
                   (chat, row.id, "edit:" + ",".join(fields), time.time()))
        return updated


def merge(store,chat,keep,other):
    with store.transaction() as db:
        a,b=store.get_memory(keep),store.get_memory(other)
        if not a or not b or a.id==b.id or a.chat_key!=chat or b.chat_key!=chat or a.user_id!=b.user_id:
            raise ValueError("需要同频道同用户的两条记忆")
        policies=db.execute("SELECT owner,scope,locked FROM memory_policy WHERE memory_id IN (?,?)",(a.id,b.id)).fetchall()
        if len(policies)!=2 or tuple(policies[0])!=tuple(policies[1]) or policies[0]["locked"] or a.min_favor!=b.min_favor or a.status!=b.status or a.status!="active":
            raise ValueError("权限不同或已锁定")
        db.execute("UPDATE memory_sources SET memory_id=? WHERE memory_id=?",(a.id,b.id))
        store.update_memory(a.id,tags=list(dict.fromkeys(a.tags+b.tags)))
        store.update_memory(b.id,status="archived")
        db.execute("INSERT INTO memory_audit VALUES(?,?,?,?)",(chat,b.id,"merged_into:"+a.id,time.time()))
        db.execute("INSERT INTO memory_audit VALUES(?,?,?,?)",(chat,a.id,"merge",time.time()))
        return {"ok":True}
