from __future__ import annotations

import json
import math
import threading
from .governance import Governance, migrate
from .policy import LEVELS
import re
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable, Iterator, Sequence

from .favorability import (
    DEFAULT_STAGE,
    EVENT_KINDS,
    STAGE_NAMES,
    EventLimits,
    EventOutcome,
    StageDecision,
    TransitionRules,
    clamp_stage,
    decide_stage,
    evaluate_event,
    evidence_decay,
    kind_label,
    min_favor_ceiling_for_stage,
    project_score,
    score_to_stage,
    stage_index,
)
from .models import FactRecord, FavorProfile, MemoryRecord, NoteRecord

from .text_index import clamp, normalize_tags, search_tokens, search_text, match_query, channel_base
from .relationship_store import RelationshipStore


class AngelMemoryStorage(Governance, RelationshipStore):
    def __init__(self, database_path: Path):
        self.database_path = database_path
        self._local = threading.local()
        self.default_stage = DEFAULT_STAGE
        self.half_life = 72
        self.promote_limit = 3
        self.database_path.parent.mkdir(parents=True, exist_ok=True)

    @contextmanager
    def transaction(self):
        with self.connect() as db:
            if db.in_transaction:
                yield db
                return
            db.execute("BEGIN IMMEDIATE")
            self._local.db = db
            try:
                yield db
            finally:
                del self._local.db

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        if getattr(self._local, "db", None) is not None:
            yield self._local.db
            return
        connection = sqlite3.connect(self.database_path, timeout=30.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA synchronous=NORMAL")
        connection.execute("PRAGMA busy_timeout=30000")
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def initialize(self) -> None:
        with self.connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS memories (
                    id TEXT PRIMARY KEY, short_id INTEGER NOT NULL UNIQUE,
                    chat_key TEXT NOT NULL, user_id TEXT NOT NULL DEFAULT '',
                    memory_type TEXT NOT NULL DEFAULT 'episodic', content TEXT NOT NULL,
                    summary TEXT NOT NULL DEFAULT '', tags_json TEXT NOT NULL DEFAULT '[]',
                    importance REAL NOT NULL DEFAULT 0.5, confidence REAL NOT NULL DEFAULT 0.8,
                    access_count INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'active',
                    source TEXT NOT NULL DEFAULT 'manual', created_at REAL NOT NULL,
                    updated_at REAL NOT NULL, last_accessed_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_memories_scope
                    ON memories(chat_key, user_id, status, updated_at DESC);
                CREATE TABLE IF NOT EXISTS notes (
                    id TEXT PRIMARY KEY, short_id INTEGER NOT NULL UNIQUE,
                    chat_key TEXT NOT NULL, title TEXT NOT NULL, content TEXT NOT NULL,
                    tags_json TEXT NOT NULL DEFAULT '[]', source TEXT NOT NULL DEFAULT 'agent',
                    created_at REAL NOT NULL, updated_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_notes_scope ON notes(chat_key, updated_at DESC);
                CREATE TABLE IF NOT EXISTS user_profiles (
                    chat_key TEXT NOT NULL, user_id TEXT NOT NULL, display_name TEXT NOT NULL DEFAULT '',
                    summary TEXT NOT NULL DEFAULT '', attributes_json TEXT NOT NULL DEFAULT '{}',
                    updated_at REAL NOT NULL, PRIMARY KEY(chat_key, user_id)
                );
                CREATE TABLE IF NOT EXISTS soul_states (
                    chat_key TEXT PRIMARY KEY, recall_depth REAL NOT NULL DEFAULT 0.5,
                    impression_depth REAL NOT NULL DEFAULT 0.5, expression_desire REAL NOT NULL DEFAULT 0.5,
                    creativity REAL NOT NULL DEFAULT 0.5, updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS state (
                    state_key TEXT PRIMARY KEY, state_value TEXT NOT NULL, updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS favorability (
                    chat_key TEXT NOT NULL, user_id TEXT NOT NULL, display_name TEXT NOT NULL DEFAULT '',
                    stage TEXT NOT NULL DEFAULT '中立', stage_entered_at REAL NOT NULL DEFAULT 0,
                    pos_weight REAL NOT NULL DEFAULT 0, neg_weight REAL NOT NULL DEFAULT 0,
                    pos_kinds_json TEXT NOT NULL DEFAULT '[]', neg_kinds_json TEXT NOT NULL DEFAULT '[]',
                    score INTEGER NOT NULL DEFAULT 0, summary TEXT NOT NULL DEFAULT '',
                    interaction_hint TEXT NOT NULL DEFAULT '', tags_json TEXT NOT NULL DEFAULT '[]',
                    last_reason TEXT NOT NULL DEFAULT '', last_kind TEXT NOT NULL DEFAULT '',
                    last_adjust_at REAL NOT NULL DEFAULT 0, last_event_at REAL NOT NULL DEFAULT 0,
                    event_count INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL, updated_at REAL NOT NULL, last_interaction_at REAL NOT NULL,
                    PRIMARY KEY(chat_key, user_id)
                );
                CREATE INDEX IF NOT EXISTS idx_favor_scope ON favorability(chat_key, score DESC);
                CREATE TABLE IF NOT EXISTS favorability_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, chat_key TEXT NOT NULL, user_id TEXT NOT NULL,
                    kind TEXT NOT NULL DEFAULT '', label TEXT NOT NULL DEFAULT '',
                    polarity INTEGER NOT NULL DEFAULT 0, severity INTEGER NOT NULL DEFAULT 0,
                    weight REAL NOT NULL DEFAULT 0, evidence TEXT NOT NULL DEFAULT '',
                    stage_before TEXT NOT NULL DEFAULT '', stage_after TEXT NOT NULL DEFAULT '',
                    delta INTEGER NOT NULL DEFAULT 0, reason TEXT NOT NULL DEFAULT '',
                    score_after INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_favor_events
                    ON favorability_events(chat_key, user_id, created_at DESC);
                CREATE TABLE IF NOT EXISTS facts (
                    id TEXT PRIMARY KEY, short_id INTEGER NOT NULL UNIQUE,
                    chat_key TEXT NOT NULL, user_id TEXT NOT NULL DEFAULT '',
                    subject TEXT NOT NULL DEFAULT '', attribute TEXT NOT NULL DEFAULT '',
                    value TEXT NOT NULL, confidence REAL NOT NULL DEFAULT 0.8,
                    source TEXT NOT NULL DEFAULT 'auto', status TEXT NOT NULL DEFAULT 'active',
                    created_at REAL NOT NULL, updated_at REAL NOT NULL,
                    UNIQUE(chat_key, user_id, subject, attribute)
                );
                CREATE INDEX IF NOT EXISTS idx_facts_scope
                    ON facts(chat_key, user_id, status, updated_at DESC);
                CREATE TABLE IF NOT EXISTS digests (
                    id TEXT PRIMARY KEY, chat_key TEXT NOT NULL,
                    window_start INTEGER NOT NULL DEFAULT 0, window_end INTEGER NOT NULL DEFAULT 0,
                    summary TEXT NOT NULL DEFAULT '', tags_json TEXT NOT NULL DEFAULT '[]',
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_digests_scope ON digests(chat_key, window_end DESC);
                """
            )
            self._migrate_schema(connection)
            migrate(connection)
            # Explicit IDs from channel restores must advance the same counters as
            # ordinary inserts. Deleting a row or resetting a channel never rewinds them.
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("""CREATE TABLE IF NOT EXISTS short_id_counters(
                name TEXT PRIMARY KEY, last_id INTEGER NOT NULL)""")
            for table in ("memories", "notes", "facts"):
                connection.execute(f"""INSERT INTO short_id_counters(name,last_id)
                    VALUES(?,(SELECT COALESCE(MAX(short_id),0) FROM {table}))
                    ON CONFLICT(name) DO UPDATE SET last_id=MAX(last_id,excluded.last_id)""",(table,))
                connection.execute(f"""CREATE TRIGGER IF NOT EXISTS track_{table}_short_id
                    AFTER INSERT ON {table} BEGIN
                        UPDATE short_id_counters SET last_id=NEW.short_id
                        WHERE name='{table}' AND last_id<NEW.short_id;
                    END""")
            connection.commit()
            try:
                connection.executescript(
                    """
                    CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(
                        memory_id UNINDEXED, chat_key UNINDEXED, search_text, tokenize='unicode61');
                    CREATE VIRTUAL TABLE IF NOT EXISTS note_fts USING fts5(
                        note_id UNINDEXED, chat_key UNINDEXED, search_text, tokenize='unicode61');
                    """
                )
            except sqlite3.OperationalError:
                self._set_state(connection, "fts_available", "0")
            else:
                self._set_state(connection, "fts_available", "1")

    @staticmethod
    def _migrate_schema(connection: sqlite3.Connection) -> None:
        """老库平滑升级：补上后加的列，不动既有数据。"""
        columns = {row["name"] for row in connection.execute("PRAGMA table_info(memories)")}
        if "min_favor" not in columns:
            connection.execute(
                "ALTER TABLE memories ADD COLUMN min_favor INTEGER NOT NULL DEFAULT 0"
            )

        favor_columns = {row["name"] for row in connection.execute("PRAGMA table_info(favorability)")}
        favor_additions = (
            ("stage", "TEXT NOT NULL DEFAULT '中立'"),
            ("stage_entered_at", "REAL NOT NULL DEFAULT 0"),
            ("pos_weight", "REAL NOT NULL DEFAULT 0"),
            ("neg_weight", "REAL NOT NULL DEFAULT 0"),
            ("pos_kinds_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("neg_kinds_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("last_kind", "TEXT NOT NULL DEFAULT ''"),
            ("last_event_at", "REAL NOT NULL DEFAULT 0"),
            ("event_count", "INTEGER NOT NULL DEFAULT 0"),
        )
        for name, ddl in favor_additions:
            if name not in favor_columns:
                connection.execute(f"ALTER TABLE favorability ADD COLUMN {name} {ddl}")

        event_columns = {row["name"] for row in connection.execute("PRAGMA table_info(favorability_events)")}
        event_additions = (
            ("kind", "TEXT NOT NULL DEFAULT ''"),
            ("label", "TEXT NOT NULL DEFAULT ''"),
            ("polarity", "INTEGER NOT NULL DEFAULT 0"),
            ("severity", "INTEGER NOT NULL DEFAULT 0"),
            ("weight", "REAL NOT NULL DEFAULT 0"),
            ("evidence", "TEXT NOT NULL DEFAULT ''"),
            ("stage_before", "TEXT NOT NULL DEFAULT ''"),
            ("stage_after", "TEXT NOT NULL DEFAULT ''"),
        )
        for name, ddl in event_additions:
            if name not in event_columns:
                connection.execute(f"ALTER TABLE favorability_events ADD COLUMN {name} {ddl}")

        # 老库只有裸分数：按分数回填阶段，并把分数差额折算成阶段内证据
        if "stage" not in favor_columns:
            for row in connection.execute("SELECT chat_key,user_id,score FROM favorability").fetchall():
                score = int(row["score"] or 0)
                if score == 0:
                    continue
                connection.execute(
                    "UPDATE favorability SET stage=?,stage_entered_at=?,pos_weight=?,neg_weight=?,"
                    "last_kind='',event_count=CASE WHEN event_count>0 THEN event_count ELSE 1 END,"
                    "updated_at=updated_at WHERE chat_key=? AND user_id=?",
                    (
                        score_to_stage(score),
                        float(row["created_at"] if "created_at" in row.keys() else 0) or 0.0,
                        float(max(0, score)) / 20.0,
                        float(max(0, -score)) / 20.0,
                        row["chat_key"],
                        row["user_id"],
                    ),
                )

    @staticmethod
    def _set_state(connection: sqlite3.Connection, key: str, value: str) -> None:
        connection.execute(
            "INSERT INTO state(state_key,state_value,updated_at) VALUES(?,?,?) "
            "ON CONFLICT(state_key) DO UPDATE SET state_value=excluded.state_value,updated_at=excluded.updated_at",
            (key, value, time.time()),
        )

    @staticmethod
    def _fts_enabled(connection: sqlite3.Connection) -> bool:
        row = connection.execute("SELECT state_value FROM state WHERE state_key='fts_available'").fetchone()
        return row is None or row["state_value"] == "1"

    @staticmethod
    def _next_short_id(connection: sqlite3.Connection, table: str) -> int:
        row = connection.execute("SELECT last_id+1 AS next_id FROM short_id_counters WHERE name=?",
                                 (table,)).fetchone()
        return int(row["next_id"])

    @staticmethod
    def _resolve_row(connection: sqlite3.Connection, table: str, identifier: str | int) -> sqlite3.Row | None:
        value = str(identifier).strip()
        if value.isdigit():
            return connection.execute(f"SELECT * FROM {table} WHERE short_id=?", (int(value),)).fetchone()
        return connection.execute(f"SELECT * FROM {table} WHERE id=?", (value,)).fetchone()

    def add_memory(
        self,
        *,
        chat_key: str,
        content: str,
        summary: str = "",
        tags: Iterable[str] | None = None,
        importance: float = 0.5,
        confidence: float = 0.8,
        memory_type: str = "episodic",
        user_id: str = "",
        source: str = "manual",
        created_at: float | None = None,
        min_favor: int = 0,
    ) -> MemoryRecord:
        content = str(content).strip()
        if not content:
            raise ValueError("Memory content cannot be empty")
        timestamp = float(created_at or time.time())
        tag_list = normalize_tags(tags)
        memory_id = uuid.uuid4().hex
        with self.connect() as connection:
            if not connection.in_transaction:
                connection.execute("BEGIN IMMEDIATE")
            short_id = self._next_short_id(connection, "memories")
            connection.execute(
                """
                INSERT INTO memories(
                    id,short_id,chat_key,user_id,memory_type,content,summary,tags_json,
                    importance,confidence,source,created_at,updated_at,last_accessed_at,min_favor
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    memory_id, short_id, chat_key, user_id, memory_type, content, str(summary).strip(),
                    json.dumps(tag_list, ensure_ascii=False), clamp(importance), clamp(confidence), source,
                    timestamp, timestamp, timestamp, max(0, int(min_favor)),
                ),
            )
            if self._fts_enabled(connection):
                connection.execute(
                    "INSERT INTO memory_fts(memory_id,chat_key,search_text) VALUES(?,?,?)",
                    (memory_id, chat_key, search_text(content, summary, " ".join(tag_list))),
                )
            connection.execute("INSERT OR IGNORE INTO memory_policy VALUES(?,?,?,?,0)",
                               (memory_id,chat_key,user_id,"personal" if user_id else "shared"))
            row = connection.execute("SELECT * FROM memories WHERE id=?", (memory_id,)).fetchone()
        return self.memory_from_row(row)

    def update_memory(self, identifier: str | int, **changes: Any) -> MemoryRecord | None:
        if changes.get("content") is not None and not str(changes["content"]).strip():
            raise ValueError("Memory content cannot be empty")
        with self.connect() as connection:
            row = self._resolve_row(connection, "memories", identifier)
            if row is None:
                return None
            values = dict(row)
            if changes.get("status") == "active":
                connection.execute("DELETE FROM forgotten WHERE memory_id=?", (row["id"],))
            for key in ("content", "summary", "status", "memory_type"):
                if changes.get(key) is not None:
                    values[key] = str(changes[key]).strip()
            if values["status"] not in {"active", "archived"}:
                raise ValueError("Memory status must be active or archived")
            tags = normalize_tags(changes["tags"]) if changes.get("tags") is not None else json.loads(values["tags_json"])
            if changes.get("importance") is not None:
                values["importance"] = clamp(changes["importance"])
            if changes.get("confidence") is not None:
                values["confidence"] = clamp(changes["confidence"])
            if changes.get("min_favor") is not None:
                values["min_favor"] = max(0, int(changes["min_favor"]))
            # Keep the edit token unique when successive scope changes share a clock tick.
            values["updated_at"] = max(time.time(), math.nextafter(row["updated_at"], math.inf))
            connection.execute(
                """
                UPDATE memories SET content=?,summary=?,tags_json=?,importance=?,confidence=?,status=?,memory_type=?,
                    min_favor=?,updated_at=? WHERE id=?
                """,
                (
                    values["content"], values["summary"], json.dumps(tags, ensure_ascii=False),
                    values["importance"], values["confidence"], values["status"], values["memory_type"],
                    int(values.get("min_favor", 0) or 0), values["updated_at"], values["id"],
                ),
            )
            if self._fts_enabled(connection):
                connection.execute("DELETE FROM memory_fts WHERE memory_id=?", (values["id"],))
                connection.execute(
                    "INSERT INTO memory_fts(memory_id,chat_key,search_text) VALUES(?,?,?)",
                    (values["id"], values["chat_key"], search_text(values["content"], values["summary"], " ".join(tags))),
                )
            updated = connection.execute("SELECT * FROM memories WHERE id=?", (values["id"],)).fetchone()
        return self.memory_from_row(updated)

    def get_memory(self, identifier: str | int) -> MemoryRecord | None:
        with self.connect() as connection:
            row = self._resolve_row(connection, "memories", identifier)
        return self.memory_from_row(row) if row else None

    def delete_memory(self, identifier: str | int) -> bool:
        with self.connect() as connection:
            row = self._resolve_row(connection, "memories", identifier)
            if row is None:
                return False
            connection.execute("DELETE FROM memories WHERE id=?", (row["id"],))
            if self._fts_enabled(connection):
                connection.execute("DELETE FROM memory_fts WHERE memory_id=?", (row["id"],))
        return True

    @staticmethod
    def _identity_domain(chat_key: str, owner: str) -> str:
        # OneBot uses adapter-group_id or adapter-instance:group_id.
        match = re.fullmatch(
            r"([A-Za-z0-9_]+)(?:-[A-Za-z0-9_.-]+:|[-:])(group|private)_([^\s:]+)",
            chat_key,
        )
        if not match or owner in ("", "0", "-1"):
            return ""
        adapter, kind, peer = match.groups()
        if kind == "private" and peer != owner:
            return ""
        return adapter

    @classmethod
    def _cross_matches(cls, db, chat_key, owner, query, source_gate):
        domain = cls._identity_domain(chat_key, owner)
        if not domain:
            return
        # A single common Chinese character is insufficient for cross-channel disclosure.
        terms = {t for t in search_tokens(query) if len(t) >= 2}
        if not terms:
            return
        candidates = db.execute("""
            SELECT m.*, p.scope AS recall_scope, f.stage AS source_stage
              FROM memory_policy p
              JOIN memories m ON m.id=p.memory_id AND m.chat_key=p.chat_key AND m.user_id=p.owner
              LEFT JOIN favorability f ON f.chat_key=m.chat_key AND f.user_id=p.owner
             WHERE p.scope='cross' AND p.owner=? AND m.status='active'
        """, (owner,))
        for record in candidates:
            if cls._identity_domain(record["chat_key"], owner) != domain:
                continue
            stage = record["source_stage"]
            ceiling = min_favor_ceiling_for_stage(stage) if source_gate and stage in STAGE_NAMES else 0
            if record["min_favor"] > ceiling:
                continue
            if any(terms.intersection(search_tokens(record[field] or ""))
                   for field in ("content", "summary", "tags_json")):
                yield record

    def search_memories(
        self,
        *,
        chat_key: str,
        query: str,
        user_id: str = "",
        limit: int = 6,
        include_shared: bool = True,
        min_favor_ceiling: int | None = None,
        track: bool = False,
        cross: bool = False,
        source_gate: bool = True,
    ) -> list[MemoryRecord]:
        """检索记忆。

        min_favor_ceiling 仅用于本频道普通记录。L3 始终独立校验触发者和来源关系。
        """
        limit = max(1, min(int(limit), 50))
        query_match = match_query(query)
        favor_clause = ""
        favor_params: list[Any] = []
        if min_favor_ceiling is not None:
            favor_clause = " AND m.min_favor<=?"
            favor_params = [max(-1000000, int(min_favor_ceiling))]
        with self.connect() as connection:
            rows: Sequence[sqlite3.Row] = []
            if query_match and self._fts_enabled(connection):
                scope = "(m.user_id='' OR m.user_id=?)" if user_id and include_shared else "m.user_id=?"
                try:
                    rows = connection.execute(
                        f"""
                        SELECT m.*, CASE WHEN m.user_id='' THEN 'shared' ELSE 'personal' END AS recall_scope
                        FROM memory_fts JOIN memories m ON m.id=memory_fts.memory_id
                        WHERE memory_fts MATCH ? AND m.chat_key=? AND m.status='active' AND {scope}{favor_clause}
                        AND NOT EXISTS (SELECT 1 FROM memory_policy p WHERE p.memory_id=m.id AND p.scope='cross')
                        ORDER BY bm25(memory_fts) ASC,m.importance DESC LIMIT ?
                        """,
                        (query_match, chat_key, user_id, *favor_params, limit * 3),
                    ).fetchall()
                except sqlite3.OperationalError:
                    rows = []
            if not rows:
                rows = self._fallback_search(
                    connection,
                    chat_key,
                    query,
                    user_id,
                    limit * 3,
                    include_shared,
                    min_favor_ceiling=min_favor_ceiling,
                )
            if cross and user_id and query_match:
                rows = list(rows)
                rows.extend(self._cross_matches(connection, chat_key, user_id, query, source_gate))
            now = time.time()
            query_set = set(search_tokens(query))
            scored: list[tuple[float, sqlite3.Row]] = []
            for row in rows:
                candidate = set(search_tokens(f"{row['content']} {row['summary']} {row['tags_json']}"))
                overlap = len(query_set & candidate) / max(1, len(query_set))
                age_days = max(0.0, (now - float(row["updated_at"])) / 86400.0)
                score = (
                    overlap * 0.58
                    + float(row["importance"]) * 0.28
                    + math.exp(-age_days / 120.0) * 0.08
                    + float(row["confidence"]) * 0.06
                )
                scored.append((score, row))
            scored.sort(key=lambda item: item[0], reverse=True)
            selected = [row for _, row in scored[:limit]]
            for row in selected if track else ():
                connection.execute(
                    "UPDATE memories SET access_count=access_count+1,last_accessed_at=? WHERE id=?",
                    (now, row["id"]),
                )
        return [self.memory_from_row(row) for row in selected]

    def list_memories(self, *, chat_key: str, status: str = "active", limit: int = 100, offset: int = 0) -> list[MemoryRecord]:
        with self.connect() as connection:
            rows = connection.execute(
                """
                SELECT * FROM memories WHERE chat_key=? AND status=?
                ORDER BY importance DESC,updated_at DESC LIMIT ? OFFSET ?
                """,
                (chat_key, status, max(1, min(limit, 500)), max(0, offset)),
            ).fetchall()
        return [self.memory_from_row(row) for row in rows]

    def find_similar_memory(self, *, chat_key: str, content: str, user_id: str = "") -> MemoryRecord | None:
        source = set(search_tokens(content))
        for memory in self.search_memories(
            chat_key=chat_key,
            query=content,
            user_id=user_id,
            limit=3,
            include_shared=False,
        ):
            candidate = set(search_tokens(memory.content))
            if len(source & candidate) / max(1, len(source | candidate)) >= 0.72:
                return memory
        return None

    @staticmethod
    def _fallback_search(
        connection: sqlite3.Connection,
        chat_key: str,
        query: str,
        user_id: str,
        limit: int,
        include_shared: bool,
        min_favor_ceiling: int | None = None,
    ) -> Sequence[sqlite3.Row]:
        tokens = search_tokens(query)[:12]
        if not tokens:
            return []
        scope = "(user_id='' OR user_id=?)" if user_id and include_shared else "user_id=?"
        clauses = " OR ".join("(content LIKE ? OR summary LIKE ? OR tags_json LIKE ?)" for _ in tokens)
        params: list[Any] = [chat_key, user_id]
        favor_clause = ""
        if min_favor_ceiling is not None:
            favor_clause = " AND min_favor<=?"
            params.append(max(-1000000, int(min_favor_ceiling)))
        for token in tokens:
            value = f"%{token}%"
            params.extend([value, value, value])
        params.append(limit)
        return connection.execute(
            "SELECT *, CASE WHEN user_id='' THEN 'shared' ELSE 'personal' END AS recall_scope "
            f"FROM memories WHERE chat_key=? AND status='active' AND {scope}"
            " AND NOT EXISTS (SELECT 1 FROM memory_policy p WHERE p.memory_id=memories.id AND p.scope='cross')"
            f"{favor_clause} AND ({clauses}) LIMIT ?",
            params,
        ).fetchall()

    def add_note(
        self,
        *,
        chat_key: str,
        title: str,
        content: str,
        tags: Iterable[str] | None = None,
        source: str = "agent",
    ) -> NoteRecord:
        title = str(title).strip()
        content = str(content).strip()
        if not title or not content:
            raise ValueError("Note title and content cannot be empty")
        timestamp = time.time()
        note_id = uuid.uuid4().hex
        tag_list = normalize_tags(tags)
        with self.connect() as connection:
            if not connection.in_transaction:
                connection.execute("BEGIN IMMEDIATE")
            short_id = self._next_short_id(connection, "notes")
            connection.execute(
                "INSERT INTO notes(id,short_id,chat_key,title,content,tags_json,source,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    note_id, short_id, chat_key, title, content,
                    json.dumps(tag_list, ensure_ascii=False), source, timestamp, timestamp,
                ),
            )
            if self._fts_enabled(connection):
                connection.execute(
                    "INSERT INTO note_fts(note_id,chat_key,search_text) VALUES(?,?,?)",
                    (note_id, chat_key, search_text(title, content, " ".join(tag_list))),
                )
            row = connection.execute("SELECT * FROM notes WHERE id=?", (note_id,)).fetchone()
        return self.note_from_row(row)

    def get_note(self, identifier: str | int) -> NoteRecord | None:
        with self.connect() as connection:
            row = self._resolve_row(connection, "notes", identifier)
        return self.note_from_row(row) if row else None

    def search_notes(self, *, chat_key: str, query: str, limit: int = 5) -> list[NoteRecord]:
        limit = max(1, min(limit, 30))
        query_match = match_query(query)
        with self.connect() as connection:
            rows: Sequence[sqlite3.Row] = []
            if query_match and self._fts_enabled(connection):
                try:
                    rows = connection.execute(
                        """
                        SELECT n.* FROM note_fts JOIN notes n ON n.id=note_fts.note_id
                        WHERE note_fts MATCH ? AND n.chat_key=?
                        ORDER BY bm25(note_fts) ASC,n.updated_at DESC LIMIT ?
                        """,
                        (query_match, chat_key, limit),
                    ).fetchall()
                except sqlite3.OperationalError:
                    rows = []
            if not rows:
                like = f"%{query.strip()}%"
                rows = connection.execute(
                    """
                    SELECT * FROM notes WHERE chat_key=? AND (title LIKE ? OR content LIKE ? OR tags_json LIKE ?)
                    ORDER BY updated_at DESC LIMIT ?
                    """,
                    (chat_key, like, like, like, limit),
                ).fetchall()
        return [self.note_from_row(row) for row in rows]

    def list_notes(self, *, chat_key: str, limit: int = 100, offset: int = 0) -> list[NoteRecord]:
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM notes WHERE chat_key=? ORDER BY updated_at DESC LIMIT ? OFFSET ?",
                (chat_key, max(1, min(limit, 500)), max(0, offset)),
            ).fetchall()
        return [self.note_from_row(row) for row in rows]

    def delete_note(self, identifier: str | int) -> bool:
        with self.connect() as connection:
            row = self._resolve_row(connection, "notes", identifier)
            if row is None:
                return False
            connection.execute("DELETE FROM notes WHERE id=?", (row["id"],))
            if self._fts_enabled(connection):
                connection.execute("DELETE FROM note_fts WHERE note_id=?", (row["id"],))
        return True

    def reset_channel(self, chat_key: str) -> dict[str, int]:
        chat_key = str(chat_key).strip()
        if not chat_key:
            raise ValueError("chat_key cannot be empty")
        counts = {"memories": 0, "notes": 0, "profiles": 0, "soul_states": 0, "favorability": 0, "facts": 0, "digests": 0}
        with self.connect() as connection:
            if self._fts_enabled(connection):
                connection.execute(
                    "DELETE FROM memory_fts WHERE memory_id IN (SELECT id FROM memories WHERE chat_key=?)",
                    (chat_key,),
                )
                connection.execute(
                    "DELETE FROM note_fts WHERE note_id IN (SELECT id FROM notes WHERE chat_key=?)",
                    (chat_key,),
                )
            for table in ("memory_sources","memory_policy","forgotten","memory_audit","consolidation_jobs","favor_daily_stats","favor_kinds"):
                connection.execute(f"DELETE FROM {table} WHERE chat_key=?", (chat_key,))
            connection.execute("DELETE FROM state WHERE state_key=?", ("last_consolidated:"+chat_key,))
            counts["memories"] = connection.execute("DELETE FROM memories WHERE chat_key=?", (chat_key,)).rowcount
            counts["notes"] = connection.execute("DELETE FROM notes WHERE chat_key=?", (chat_key,)).rowcount
            counts["profiles"] = connection.execute("DELETE FROM user_profiles WHERE chat_key=?", (chat_key,)).rowcount
            counts["soul_states"] = connection.execute("DELETE FROM soul_states WHERE chat_key=?", (chat_key,)).rowcount
            counts["favorability"] = connection.execute(
                "DELETE FROM favorability WHERE chat_key=?", (chat_key,)
            ).rowcount
            connection.execute("DELETE FROM favorability_events WHERE chat_key=?", (chat_key,))
            counts["facts"] = connection.execute("DELETE FROM facts WHERE chat_key=?", (chat_key,)).rowcount
            counts["digests"] = connection.execute("DELETE FROM digests WHERE chat_key=?", (chat_key,)).rowcount
        return counts


    @staticmethod
    def note_from_row(row: sqlite3.Row) -> NoteRecord:
        return NoteRecord(
            id=row["id"], short_id=int(row["short_id"]), chat_key=row["chat_key"], title=row["title"],
            content=row["content"], tags=json.loads(row["tags_json"] or "[]"), source=row["source"],
            created_at=float(row["created_at"]), updated_at=float(row["updated_at"]),
        )

    def get_state(self, key: str, default: str = "") -> str:
        with self.connect() as connection:
            row = connection.execute("SELECT state_value FROM state WHERE state_key=?", (key,)).fetchone()
        return str(row["state_value"]) if row else default

    def set_state(self, key: str, value: str) -> None:
        with self.connect() as connection:
            self._set_state(connection, key, str(value))

    #: 参与「频道枚举」的数据表
    _CHANNEL_TABLES: tuple[str, ...] = (
        "memories",
        "notes",
        "user_profiles",
        "soul_states",
        "favorability",
        "facts",
        "digests",
    )

    def list_channel_summary(self) -> list[dict[str, Any]]:
        """列出所有频道及其数据量，供 WebUI「填密钥后选频道」用。

        只挑两个用户最关心的维度做展示：好感度档案数、长期记忆条数；
        其余表（笔记 / 画像 / 灵魂状态 / 事实 / 梗概）只用来判断「这个频道有没有数据」。
        """
        counters: dict[str, dict[str, int]] = {}
        with self.connect() as connection:
            for table in self._CHANNEL_TABLES:
                rows = connection.execute(f"SELECT chat_key, COUNT(*) AS n FROM {table} GROUP BY chat_key")
                for row in rows:
                    key = str(row["chat_key"] or "").strip()
                    if not key:
                        continue
                    bucket = counters.setdefault(key, {})
                    bucket[table] = bucket.get(table, 0) + int(row["n"])
        summary = [
            {
                "chat_key": key,
                "favor_count": bucket.get("favorability", 0),
                "memory_count": bucket.get("memories", 0),
                "total_count": sum(bucket.values()),
                **{k+"_total":bucket.get(k,0) for k in ("memories","facts","notes")},
            }
            for key, bucket in counters.items()
        ]
        summary.sort(key=lambda item: (-item["total_count"], item["chat_key"]))
        return summary

    def maintenance(self, *, chat_key: str = "", archive_after_days: int, archive_threshold: float, max_memories_per_scope: int) -> dict[str, int]:
        now = time.time()
        archived = 0
        pruned = 0
        cutoff = now - max(1, archive_after_days) * 86400
        with self.transaction() as connection:
            candidates = connection.execute(
                "SELECT id,importance,confidence,access_count,updated_at FROM memories "
                "WHERE status='active' AND updated_at<? AND (?='' OR chat_key=?) "
                "AND id NOT IN (SELECT memory_id FROM memory_policy WHERE locked=1 OR scope='cross')",
                (cutoff,chat_key,chat_key),
            ).fetchall()
            for row in candidates:
                age_days = max(1.0, (now - float(row["updated_at"])) / 86400.0)
                strength = (
                    float(row["importance"]) * 0.55
                    + float(row["confidence"]) * 0.20
                    + min(1.0, math.log1p(int(row["access_count"])) / 4.0) * 0.15
                    + math.exp(-age_days / 365.0) * 0.10
                )
                if strength < archive_threshold:
                    connection.execute("UPDATE memories SET status='archived',updated_at=? WHERE id=?", (now, row["id"]))
                    archived += 1
            scopes = connection.execute(
                "SELECT DISTINCT chat_key,user_id FROM memories WHERE status='active' AND (?='' OR chat_key=?)",(chat_key,chat_key)
            ).fetchall()
            for scope in scopes:
                overflow = connection.execute(
                    """
                    SELECT id FROM memories WHERE chat_key=? AND user_id=? AND status='active'
                    AND id NOT IN (SELECT memory_id FROM memory_policy WHERE locked=1 OR scope='cross')
                    ORDER BY importance DESC,access_count DESC,updated_at DESC LIMIT -1 OFFSET ?
                    """,
                    (scope["chat_key"], scope["user_id"], max(20, max_memories_per_scope)),
                ).fetchall()
                for row in overflow:
                    connection.execute("UPDATE memories SET status='archived',updated_at=? WHERE id=?", (now, row["id"]))
                    pruned += 1
        return {"archived": archived, "pruned": pruned}

    def export_all(self) -> dict[str, Any]:
        with self.connect() as connection:
            memories = [dict(row) for row in connection.execute("SELECT * FROM memories ORDER BY created_at")]
            notes = [dict(row) for row in connection.execute("SELECT * FROM notes ORDER BY created_at")]
            profiles = [dict(row) for row in connection.execute("SELECT * FROM user_profiles ORDER BY updated_at")]
            soul_states = [dict(row) for row in connection.execute("SELECT * FROM soul_states ORDER BY updated_at")]
            favors = [dict(row) for row in connection.execute("SELECT * FROM favorability ORDER BY score DESC")]
            favor_events = [
                dict(row)
                for row in connection.execute("SELECT * FROM favorability_events ORDER BY id")
            ]
            facts = [dict(row) for row in connection.execute("SELECT * FROM facts ORDER BY created_at")]
            digests = [dict(row) for row in connection.execute("SELECT * FROM digests ORDER BY window_end")]
        for row in memories:
            row["tags"] = json.loads(row.pop("tags_json") or "[]")
        for row in notes:
            row["tags"] = json.loads(row.pop("tags_json") or "[]")
        for row in profiles:
            row["attributes"] = json.loads(row.pop("attributes_json") or "{}")
        for row in favors:
            row["tags"] = json.loads(row.pop("tags_json") or "[]")
            row["pos_kinds"] = json.loads(row.pop("pos_kinds_json") or "[]")
            row["neg_kinds"] = json.loads(row.pop("neg_kinds_json") or "[]")
        for row in digests:
            row["tags"] = json.loads(row.pop("tags_json") or "[]")
        return {
            "version": 3,
            "memories": memories,
            "notes": notes,
            "profiles": profiles,
            "soul_states": soul_states,
            "favorability": favors,
            "favorability_events": favor_events,
            "facts": facts,
            "digests": digests,
        }

    def import_memories(self, memories: Iterable[dict[str, Any]], *, default_chat_key: str = "") -> dict[str, int]:
        imported = 0
        skipped = 0
        for item in memories:
            content = str(item.get("content") or item.get("judgment") or item.get("memory") or "").strip()
            chat_key = str(item.get("chat_key") or item.get("scope") or default_chat_key).strip()
            if not content or not chat_key:
                skipped += 1
                continue
            tags = item.get("tags") or []
            if isinstance(tags, str):
                tags = [tag.strip() for tag in re.split(r"[,;\uFF0C\uFF1B]", tags) if tag.strip()]
            memory_scope = str(item.get("memory_scope") or "").strip()
            if memory_scope and memory_scope != "public":
                tags = [*tags, f"astrbot-scope:{memory_scope}"]
            raw_importance = item.get("importance", item.get("weight", item.get("strength", 0.5)))
            importance = 0.5 if raw_importance in (None, "") else float(raw_importance)
            if importance > 1.0:
                importance /= 100.0
            self.add_memory(
                chat_key=chat_key,
                user_id=str(item.get("user_id") or ""),
                content=content,
                summary=str(item.get("summary") or item.get("reasoning") or ""),
                tags=tags,
                importance=importance,
                confidence=float(item.get("confidence", 0.8) or 0.8),
                memory_type=str(item.get("memory_type") or item.get("type") or "episodic"),
                source="astrbot_import",
                min_favor=max(0,int(item.get("min_favor",0))),
                created_at=float(item.get("created_at") or item.get("timestamp") or time.time()),
            )
            imported += 1
        return {"imported": imported, "skipped": skipped}

    # ------------------------------------------------------------ 结构化事实

    def upsert_fact(
        self,
        *,
        chat_key: str,
        user_id: str = "",
        subject: str = "",
        attribute: str,
        value: str,
        confidence: float = 0.8,
        source: str = "auto",
        now: float | None = None,
    ) -> FactRecord:
        """按 (chat_key,user_id,subject,attribute) 幂等写入结构化事实。"""
        attribute = str(attribute or "").strip()
        value = " ".join(str(value or "").split())
        if not attribute:
            raise ValueError("Fact attribute cannot be empty")
        if not value:
            raise ValueError("Fact value cannot be empty")
        timestamp = float(now or time.time())
        with self.connect() as connection:
            if not connection.in_transaction:
                connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute(
                "SELECT * FROM facts WHERE chat_key=? AND user_id=? AND subject=? AND attribute=?",
                (chat_key, user_id, str(subject or "").strip(), attribute),
            ).fetchone()
            if existing is None:
                fact_id = uuid.uuid4().hex
                short_id = self._next_short_id(connection, "facts")
                connection.execute(
                    "INSERT INTO facts(id,short_id,chat_key,user_id,subject,attribute,value,confidence,"
                    "source,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,'active',?,?)",
                    (
                        fact_id, short_id, chat_key, user_id, str(subject or "").strip(), attribute,
                        value, clamp(confidence), source, timestamp, timestamp,
                    ),
                )
            else:
                fact_id = existing["id"]
                connection.execute(
                    "UPDATE facts SET value=?,confidence=?,source=?,status='active',updated_at=? WHERE id=?",
                    (value, clamp(max(confidence, float(existing["confidence"]))), source, timestamp, fact_id),
                )
            row = connection.execute("SELECT * FROM facts WHERE id=?", (fact_id,)).fetchone()
        return self.fact_from_row(row)


    def list_facts(
        self,
        *,
        chat_key: str,
        user_id: str = "",
        limit: int = 20,
        offset: int = 0,
        status: str = "active",
    ) -> list[FactRecord]:
        query = "SELECT * FROM facts WHERE chat_key=?"
        params: list[Any] = [chat_key]
        if user_id:
            query += " AND (user_id=? OR user_id='')"
            params.append(user_id)
        if status:
            query += " AND status=?"
            params.append(status)
        query += " ORDER BY confidence DESC, updated_at DESC LIMIT ? OFFSET ?"
        params.extend([max(1, min(int(limit), 200)), max(0, int(offset))])
        with self.connect() as connection:
            rows = connection.execute(query, tuple(params)).fetchall()
        return [self.fact_from_row(row) for row in rows]

    def search_facts(self, *, chat_key: str, query: str, limit: int = 8, user_id: str = "") -> list[FactRecord]:
        tokens = search_tokens(query)
        if not tokens:
            return []
        clauses = " OR ".join("(attribute LIKE ? OR value LIKE ? OR subject LIKE ?)" for _ in tokens[:8])
        scope = "AND (user_id=? OR user_id='')" if user_id else ""
        params: list[Any] = [chat_key,user_id] if user_id else [chat_key]
        for token in tokens[:8]:
            like = f"%{token}%"
            params.extend([like, like, like])
        with self.connect() as connection:
            rows = connection.execute(
                f"SELECT * FROM facts WHERE chat_key=? AND status='active' {scope} AND ({clauses}) "
                "ORDER BY confidence DESC, updated_at DESC LIMIT ?",
                (*params, max(1, min(int(limit), 50))),
            ).fetchall()
        return [self.fact_from_row(row) for row in rows]


    def delete_fact(self, *, chat_key: str, identifier: str | int) -> bool:
        with self.connect() as connection:
            row = self._resolve_row(connection, "facts", identifier)
            if row is None or row["chat_key"] != chat_key:
                return False
            connection.execute("DELETE FROM facts WHERE id=?", (row["id"],))
        return True

    @staticmethod
    def fact_from_row(row: sqlite3.Row) -> FactRecord:
        return FactRecord(
            id=row["id"], short_id=int(row["short_id"]), chat_key=row["chat_key"], user_id=row["user_id"],
            subject=row["subject"], attribute=row["attribute"], value=row["value"],
            confidence=float(row["confidence"]), source=row["source"], status=row["status"],
            created_at=float(row["created_at"]), updated_at=float(row["updated_at"]),
        )

    @staticmethod
    def memory_from_row(row: sqlite3.Row) -> MemoryRecord:
        keys = row.keys()
        return MemoryRecord(
            id=row["id"], short_id=int(row["short_id"]), chat_key=row["chat_key"], user_id=row["user_id"],
            memory_type=row["memory_type"], content=row["content"], summary=row["summary"],
            tags=json.loads(row["tags_json"] or "[]"), importance=float(row["importance"]),
            confidence=float(row["confidence"]), access_count=int(row["access_count"]), status=row["status"],
            source=row["source"], created_at=float(row["created_at"]), updated_at=float(row["updated_at"]),
            last_accessed_at=float(row["last_accessed_at"]),
            min_favor=int(row["min_favor"]) if "min_favor" in keys else 0,
            level=LEVELS[row["recall_scope"]] if "recall_scope" in keys else "",
        )
