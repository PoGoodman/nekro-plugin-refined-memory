"""Transactional memory governance and additive schema changes."""
import time
from .policy import fingerprint


def migrate(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS angel_schema(version INTEGER PRIMARY KEY);
    CREATE TABLE IF NOT EXISTS memory_policy(
        memory_id TEXT PRIMARY KEY, chat_key TEXT, owner TEXT, scope TEXT, locked INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS memory_sources(
        chat_key TEXT, owner TEXT, source_id TEXT, memory_id TEXT,
        PRIMARY KEY(chat_key,owner,source_id));
    CREATE TABLE IF NOT EXISTS forgotten(
        chat_key TEXT, owner TEXT, signature TEXT, memory_id TEXT,
        PRIMARY KEY(chat_key,owner,signature));
    CREATE TABLE IF NOT EXISTS memory_audit(
        chat_key TEXT, memory_id TEXT, action TEXT, created_at REAL);
    CREATE TABLE IF NOT EXISTS favor_daily_stats(
        chat_key TEXT,user_id TEXT,day INTEGER,total INTEGER,pos INTEGER,neg INTEGER,promotions INTEGER,
        PRIMARY KEY(chat_key,user_id,day));
    CREATE TABLE IF NOT EXISTS favor_kinds(
        chat_key TEXT,user_id TEXT,kind TEXT,n INTEGER,PRIMARY KEY(chat_key,user_id,kind));
    CREATE TABLE IF NOT EXISTS consolidation_jobs(
        chat_key TEXT PRIMARY KEY, cursor INTEGER, status TEXT, updated_at REAL);
    """)
    db.execute("BEGIN IMMEDIATE")
    if not db.execute("SELECT 1 FROM angel_schema WHERE version=2").fetchone():
        if "last_decay_at" not in [x[1] for x in db.execute("pragma table_info(favorability)")]:
            db.execute("ALTER TABLE favorability ADD COLUMN last_decay_at REAL DEFAULT 0")
        db.execute("UPDATE favorability SET last_decay_at=?", (time.time(),))
        db.execute("""INSERT OR IGNORE INTO memory_policy
          SELECT id,chat_key,user_id,CASE WHEN user_id='' THEN 'shared' ELSE 'personal' END,0 FROM memories""")
        db.execute("""INSERT OR IGNORE INTO memory_sources
          SELECT chat_key,user_id,substr(source,instr(source,':')+1),id FROM memories
          WHERE source LIKE 'self_report:%' OR source LIKE 'correction:%' ORDER BY short_id""")
        db.execute("""INSERT OR IGNORE INTO favor_daily_stats
          SELECT chat_key,user_id,CAST((created_at+28800)/86400 AS INTEGER),
          SUM(polarity!=0),SUM(polarity>0),SUM(polarity<0),SUM(kind='ai_promote')
          FROM favorability_events WHERE kind!='idle_demote' GROUP BY 1,2,3""")
        db.execute("""INSERT OR IGNORE INTO favor_kinds
          SELECT e.chat_key,e.user_id,e.kind,count(*) FROM favorability_events e
          JOIN favorability f USING(chat_key,user_id) WHERE e.created_at>f.stage_entered_at
          AND e.polarity!=0 AND e.kind!='idle_demote' GROUP BY 1,2,3""")
        db.execute("INSERT INTO angel_schema VALUES(2)")
    db.commit()


class Governance:
    def store_once(self, *, source_id, owner, scope, **values):
        chat = values["chat_key"]
        content = values["content"]
        uid = "" if scope == "shared" else owner
        if not owner or owner in {"0", "-1"} or scope not in {"personal","shared","cross","local_low"}:
            return None
        with self.transaction() as db:
            if db.execute("SELECT 1 FROM forgotten WHERE chat_key=? AND owner=? AND signature=?",
                          (chat, owner, fingerprint(content))).fetchone():
                return None
            if source_id and db.execute("SELECT 1 FROM memory_sources WHERE chat_key=? AND owner=? AND source_id=?",
                                        (chat,owner,str(source_id))).fetchone():
                return None
            if scope=="local_low":
                values.update(importance=0.1, memory_type="semantic", tags=[], summary="")
            # Never raise permissions or overwrite an existing record on a fuzzy match.
            prior = db.execute("""SELECT m.id FROM memories m JOIN memory_policy p ON p.memory_id=m.id
              WHERE m.chat_key=? AND p.owner=? AND m.content=? AND m.status='active' AND p.scope=?
              AND m.min_favor=?""", (chat,owner,content,scope,values.get("min_favor",0))).fetchone()
            if not prior and scope=="personal" and values.get("source","").startswith("self_report:"):
                similar=self.find_similar_memory(chat_key=chat,user_id=owner,content=content)
                if similar and similar.min_favor==values.get("min_favor",0):
                    prior=db.execute("SELECT memory_id FROM memory_policy WHERE memory_id=? AND scope='personal' AND locked=0",
                                     (similar.id,)).fetchone()
            if prior:
                memory = self.get_memory(prior[0])
            else:
                memory = self.add_memory(user_id=uid, **values)
                db.execute("INSERT OR REPLACE INTO memory_policy VALUES(?,?,?,?,0)",(memory.id,chat,owner,scope))
            if source_id:
                db.execute("INSERT INTO memory_sources VALUES(?,?,?,?)",(chat,owner,str(source_id),memory.id))
            db.execute("INSERT INTO memory_audit VALUES(?,?,?,?)",(chat,memory.id,scope,time.time()))
            return None if prior else memory

    def forget(self, chat, owner, ident, *, admin=False, permanent=False):
        with self.transaction() as db:
            row=self._resolve_row(db,"memories",ident)
            if not row or row["chat_key"]!=chat:
                return False
            mid=row["id"]
            if not admin:
                p=db.execute("SELECT * FROM memory_policy WHERE memory_id=?",(mid,)).fetchone()
                if (permanent or not owner or not p or p["locked"] or row["user_id"]!=owner
                        or p["owner"]!=owner or p["scope"] not in ("personal","local_low")):
                    return False
                db.execute("INSERT OR REPLACE INTO forgotten VALUES(?,?,?,?)",
                           (chat,owner,fingerprint(row["content"]),mid))
            if permanent:
                self.delete_memory(mid)
                db.execute("DELETE FROM memory_policy WHERE memory_id=?",(mid,))
            else:
                self.update_memory(mid,status="archived")
            action = "purge" if permanent else ("archive" if admin else "forget")
            db.execute("INSERT INTO memory_audit VALUES(?,?,?,?)",(chat,mid,action,time.time()))
            return True

    def has_source(self,chat,owner,source_id):
        with self.connect() as db:
            return bool(db.execute("SELECT 1 FROM memory_sources WHERE chat_key=? AND owner=? AND source_id=?",
                                   (chat,owner,source_id)).fetchone())
