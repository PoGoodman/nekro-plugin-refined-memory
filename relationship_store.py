from __future__ import annotations

import json
import sqlite3
import time
from typing import Any, Iterable
from .models import FavorProfile
from .text_index import normalize_tags, channel_base
from .favorability import (
    DEFAULT_STAGE, EVENT_KINDS, STAGE_NAMES, EventLimits, EventOutcome,
    StageDecision, TransitionRules, clamp_stage, decide_stage, evaluate_event,
    evidence_decay, kind_label, project_score, stage_index, score_to_stage,
)


class RelationshipStore:
    # ------------------------------------------------------------ 好感度

    def get_favor(self, *, chat_key: str, user_id: str) -> FavorProfile | None:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT * FROM favorability WHERE chat_key=? AND user_id=?",
                (chat_key, user_id),
            ).fetchone()
        return self.favor_from_row(row) if row else None

    def touch_favor(
        self,
        *,
        chat_key: str,
        user_id: str,
        display_name: str = "",
        now: float | None = None,
    ) -> None:
        """Refresh existing profiles only. Speech alone never creates one."""
        with self.connect() as connection:
            connection.execute(
                """UPDATE favorability SET last_interaction_at=?,
                   display_name=COALESCE(NULLIF(display_name,''),?)
                   WHERE chat_key=? AND user_id=?""",
                (float(now or time.time()), str(display_name or "").strip(), chat_key, user_id),
            )

    def _ensure_favor_row(self, connection: sqlite3.Connection, chat_key: str, user_id: str, now: float) -> sqlite3.Row:
        row = connection.execute(
            "SELECT * FROM favorability WHERE chat_key=? AND user_id=?",
            (chat_key, user_id),
        ).fetchone()
        if row is None:
            connection.execute(
                """
                INSERT INTO favorability(
                    chat_key,user_id,display_name,stage,stage_entered_at,score,summary,interaction_hint,
                    tags_json,last_reason,last_kind,last_adjust_at,last_event_at,event_count,
                    created_at,updated_at,last_interaction_at
                ) VALUES(?,?,'',?,?,?,'','','[]','','',0,0,0,?,?,?)
                """,
                (chat_key, user_id, self.default_stage, now, project_score(stage=self.default_stage,pos_weight=0,neg_weight=0), now, now, now),
            )
            row = connection.execute(
                "SELECT * FROM favorability WHERE chat_key=? AND user_id=?",
                (chat_key, user_id),
            ).fetchone()
        return row

    @staticmethod
    def _write_favor_state(
        connection: sqlite3.Connection,
        *,
        chat_key: str,
        user_id: str,
        stage: str,
        stage_entered_at: float,
        pos_weight: float,
        neg_weight: float,
        pos_kinds: list[str],
        neg_kinds: list[str],
        score: int,
        last_kind: str,
        last_event_at: float,
        event_count: int,
        now: float,
    ) -> None:
        connection.execute(
            """
            UPDATE favorability SET stage=?,stage_entered_at=?,pos_weight=?,neg_weight=?,
                pos_kinds_json=?,neg_kinds_json=?,score=?,last_kind=?,last_event_at=?,event_count=?,
                updated_at=?,last_decay_at=?
            WHERE chat_key=? AND user_id=?
            """,
            (
                clamp_stage(stage), float(stage_entered_at), float(pos_weight), float(neg_weight),
                json.dumps(list(pos_kinds), ensure_ascii=False), json.dumps(list(neg_kinds), ensure_ascii=False),
                int(score), str(last_kind or ""), float(last_event_at), int(event_count),
                float(now), float(now), chat_key, user_id,
            ),
        )

    def record_favor_event(
        self,
        *,
        chat_key: str,
        user_id: str,
        kind: str,
        evidence: str,
        severity: int = 2,
        display_name: str = "",
        summary: str = "",
        interaction_hint: str = "",
        tags: Iterable[str] | None = None,
        limits: EventLimits | None = None,
        rules: TransitionRules | None = None,
        max_events: int = 12,
        now: float | None = None,
    ) -> tuple[FavorProfile, EventOutcome, StageDecision]:
        """记录一次关系事件，并按状态机规则决定是否跃迁阶段。

        这是好感度唯一的写入口：事件是权威来源，`favorability` 行只是投影结果。
        """
        timestamp = float(now or time.time())
        active_limits = limits or EventLimits()
        active_rules = rules or TransitionRules()
        with self.connect() as connection:
            if not connection.in_transaction:
                connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM favorability WHERE chat_key=? AND user_id=?", (chat_key, user_id)
            ).fetchone()
            stage_before = clamp_stage(row["stage"] if row else self.default_stage)
            last_event_at = float(row["last_event_at"] or 0) if row else 0

            day_start = int((timestamp+28800)//86400)
            counts=connection.execute("SELECT * FROM favor_daily_stats WHERE chat_key=? AND user_id=? AND day=?",
                                      (chat_key,user_id,day_start)).fetchone()
            events_today, positive_today, negative_today = (
                (counts["total"], counts["pos"], counts["neg"]) if counts else (0, 0, 0)
            )
            normalized_kind = str(kind or "").strip().lower()
            same_kind_count=connection.execute("SELECT COALESCE(MAX(n),0) FROM favor_kinds WHERE chat_key=? AND user_id=? AND kind=?",
                                               (chat_key,user_id,normalized_kind)).fetchone()[0]

            outcome = evaluate_event(
                kind=normalized_kind,
                severity=severity,
                evidence=evidence,
                stage=stage_before,
                same_kind_count=same_kind_count,
                events_today=events_today,
                positive_today=positive_today,
                negative_today=negative_today,
                last_event_at=last_event_at,
                now=timestamp,
                limits=active_limits,
            )
            if not outcome.applied:
                current = self.favor_from_row(row) if row else FavorProfile(
                    chat_key=chat_key, user_id=user_id, stage=stage_before)
                return current, outcome, StageDecision(stage=stage_before)

            if row is None:
                row = self._ensure_favor_row(connection, chat_key, user_id, timestamp)
            entered_at = float(row["stage_entered_at"] or row["created_at"] or timestamp)

            if not counts:
                connection.execute("INSERT INTO favor_daily_stats VALUES(?,?,?,0,0,0,0)", (chat_key,user_id,day_start))
            connection.execute("UPDATE favor_daily_stats SET total=total+1,pos=pos+?,neg=neg+? WHERE chat_key=? AND user_id=? AND day=?",
                               (int(outcome.polarity>0),int(outcome.polarity<0),chat_key,user_id,day_start))
            connection.execute("INSERT INTO favor_kinds VALUES(?,?,?,1) ON CONFLICT(chat_key,user_id,kind) DO UPDATE SET n=n+1",(chat_key,user_id,normalized_kind))
            hours=max(0,timestamp-(row["last_decay_at"] or timestamp))/3600
            pos_weight=evidence_decay(row["pos_weight"],hours,self.half_life)
            neg_weight=evidence_decay(row["neg_weight"],hours,self.half_life)
            pos_kinds = list(json.loads(row["pos_kinds_json"] or "[]"))
            neg_kinds = list(json.loads(row["neg_kinds_json"] or "[]"))
            if outcome.polarity > 0:
                pos_weight += outcome.weight
                if normalized_kind not in pos_kinds:
                    pos_kinds.append(normalized_kind)
            else:
                neg_weight += outcome.weight
                if normalized_kind not in neg_kinds:
                    neg_kinds.append(normalized_kind)

            decision = decide_stage(
                stage=stage_before,
                pos_weight=pos_weight,
                neg_weight=neg_weight,
                pos_kinds=len(pos_kinds),
                entered_at=entered_at,
                now=timestamp,
                rules=active_rules,
            )
            stage_after = stage_before
            if decision.reset_evidence:
                connection.execute("DELETE FROM favor_kinds WHERE chat_key=? AND user_id=?",(chat_key,user_id))
                stage_after = decision.stage
                entered_at = timestamp
                carried = float(decision.carried)
                if decision.direction > 0:
                    pos_weight, neg_weight = max(0.0, carried), 0.0
                    pos_kinds, neg_kinds = [], []
                else:
                    pos_weight, neg_weight = 0.0, max(0.0, -carried)
                    pos_kinds, neg_kinds = [], []

            if decision.reset_evidence and not interaction_hint:
                connection.execute("UPDATE favorability SET interaction_hint='' WHERE chat_key=? AND user_id=?",(chat_key,user_id))
            score = project_score(stage=stage_after, pos_weight=pos_weight, neg_weight=neg_weight)
            merged_tags = list(json.loads(row["tags_json"] or "[]"))
            if tags:
                merged_tags = normalize_tags([*merged_tags, *tags])
            connection.execute(
                "UPDATE favorability SET display_name=?,summary=?,interaction_hint=?,tags_json=?,last_reason=?,"
                "last_adjust_at=? WHERE chat_key=? AND user_id=?",
                (
                    str(display_name or "").strip() or row["display_name"],
                    str(summary or "").strip() or row["summary"],
                    str(interaction_hint or "").strip() or ("" if decision.reset_evidence else row["interaction_hint"]),
                    json.dumps(merged_tags, ensure_ascii=False),
                    " ".join(str(evidence or "").split())[:active_limits.max_evidence_chars],
                    timestamp, chat_key, user_id,
                ),
            )
            self._write_favor_state(
                connection,
                chat_key=chat_key,
                user_id=user_id,
                stage=stage_after,
                stage_entered_at=entered_at,
                pos_weight=pos_weight,
                neg_weight=neg_weight,
                pos_kinds=pos_kinds,
                neg_kinds=neg_kinds,
                score=score,
                last_kind=normalized_kind,
                last_event_at=timestamp,
                event_count=int(row["event_count"] or 0) + 1,
                now=timestamp,
            )
            connection.execute(
                "INSERT INTO favorability_events(chat_key,user_id,kind,label,polarity,severity,weight,"
                "evidence,stage_before,stage_after,delta,reason,score_after,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    chat_key, user_id, normalized_kind, kind_label(normalized_kind), outcome.polarity,
                    int(max(1, min(active_limits.max_severity, int(severity)))),
                    float(outcome.weight), " ".join(str(evidence or "").split())[:active_limits.max_evidence_chars],
                    stage_before, stage_after, 1 if outcome.polarity > 0 else -1,
                    " ".join(str(evidence or "").split())[:200], score, timestamp,
                ),
            )
            connection.execute(
                "DELETE FROM favorability_events WHERE chat_key=? AND user_id=? AND id NOT IN "
                "(SELECT id FROM favorability_events WHERE chat_key=? AND user_id=? ORDER BY id DESC LIMIT ?)",
                (chat_key, user_id, chat_key, user_id, max(1, int(max_events))),
            )
            updated = connection.execute(
                "SELECT * FROM favorability WHERE chat_key=? AND user_id=?",
                (chat_key, user_id),
            ).fetchone()
        return self.favor_from_row(updated), outcome, decision

    def set_favor_stage(
        self,
        *,
        chat_key: str,
        user_id: str,
        stage: str,
        reason: str = "",
        display_name: str = "",
        summary: str = "",
        interaction_hint: str = "",
        interaction_hint_override: bool = False,
        tags: Iterable[str] | None = None,
        max_events: int = 12,
        last_kind: str = "manual_set",
        label: str = "人工设定",
        now: float | None = None,
    ) -> FavorProfile:
        """直接设定阶段（覆盖状态机），会清空当前阶段内的证据。

        `last_kind` / `label` 用于区分调用来源：人工设定走 `manual_set`，
        AI 自主提升走 `ai_promote`（后者会被每日次数上限单独统计）。

        `interaction_hint_override=True` 表示调用方**显式**给了互动基调：
        此时按原样写入，空串即「清空、恢复按阶段自动」。默认 False 时，
        空串是「不修改」；但阶段发生变化时空串仍会清空旧基调 —— 旧基调属于
        旧阶段，留着会在注入时盖掉 `stage_guide(新阶段)`，表现成「改了阶段
        但说话还是旧态度」。
        """
        timestamp = float(now or time.time())
        kind_key = str(last_kind or "manual_set").strip().lower() or "manual_set"
        kind_label_text = str(label or "").strip() or "人工设定"
        target_stage = clamp_stage(stage)
        with self.connect() as connection:
            if not connection.in_transaction:
                connection.execute("BEGIN IMMEDIATE")
            row = self._ensure_favor_row(connection, chat_key, user_id, timestamp)
            stage_before = clamp_stage(row["stage"])
            if kind_key=="ai_promote":
                day=int((timestamp+28800)//86400)
                connection.execute("INSERT OR IGNORE INTO favor_daily_stats VALUES(?,?,?,0,0,0,0)",(chat_key,user_id,day))
                if stage_index(target_stage)!=stage_index(stage_before)+1 or not connection.execute(
                    "UPDATE favor_daily_stats SET promotions=promotions+1 WHERE chat_key=? AND user_id=? AND day=? AND promotions<?",
                    (chat_key,user_id,day,self.promote_limit)).rowcount:
                    raise ValueError("阶段已变更或当日晋升额度已用完")
            connection.execute("DELETE FROM favor_kinds WHERE chat_key=? AND user_id=?",(chat_key,user_id))
            merged_tags = list(json.loads(row["tags_json"] or "[]"))
            if tags:
                merged_tags = normalize_tags([*merged_tags, *tags])
            # 互动基调是「阶段之上的补充说明」。阶段一变，旧基调就属于旧阶段了：
            # 继续留着会在注入时盖掉 stage_guide(新阶段)，表现成「面板改了阶段，
            # 但 AI 说话还是旧态度」。所以阶段发生变化且没给新基调时，必须清空。
            hint_text = str(interaction_hint or "").strip()
            if not interaction_hint_override and not hint_text and target_stage == stage_before:
                hint_text = str(row["interaction_hint"] or "")
            score = project_score(stage=target_stage, pos_weight=0.0, neg_weight=0.0)
            connection.execute(
                "UPDATE favorability SET display_name=?,summary=?,interaction_hint=?,tags_json=?,last_reason=?,"
                "last_adjust_at=? WHERE chat_key=? AND user_id=?",
                (
                    str(display_name or "").strip() or row["display_name"],
                    str(summary or "").strip() or row["summary"],
                    hint_text,
                    json.dumps(merged_tags, ensure_ascii=False),
                    str(reason or "人工设定关系阶段")[:200], timestamp, chat_key, user_id,
                ),
            )
            self._write_favor_state(
                connection,
                chat_key=chat_key,
                user_id=user_id,
                stage=target_stage,
                stage_entered_at=timestamp,
                pos_weight=0.0,
                neg_weight=0.0,
                pos_kinds=[],
                neg_kinds=[],
                score=score,
                last_kind=kind_key,
                last_event_at=timestamp,
                event_count=int(row["event_count"] or 0) + 1,
                now=timestamp,
            )
            connection.execute(
                "INSERT INTO favorability_events(chat_key,user_id,kind,label,polarity,severity,weight,"
                "evidence,stage_before,stage_after,delta,reason,score_after,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    chat_key, user_id, kind_key, kind_label_text, 0, 2, 0.0,
                    str(reason or "人工设定关系阶段")[:200], stage_before, target_stage, 0,
                    str(reason or "人工设定关系阶段")[:200], score, timestamp,
                ),
            )
            connection.execute(
                "DELETE FROM favorability_events WHERE chat_key=? AND user_id=? AND id NOT IN "
                "(SELECT id FROM favorability_events WHERE chat_key=? AND user_id=? ORDER BY id DESC LIMIT ?)",
                (chat_key, user_id, chat_key, user_id, max(1, int(max_events))),
            )
            updated = connection.execute(
                "SELECT * FROM favorability WHERE chat_key=? AND user_id=?",
                (chat_key, user_id),
            ).fetchone()
        return self.favor_from_row(updated)

    def list_favor_scopes(self, *, chat_key: str, user_id: str) -> dict[str, Any]:
        """列出某个用户在各频道下的关系档案，按「同频道其它实例 / 其它频道」分组。

        多账号部署下，同一个群会被多个账号同时接收消息，每个实例各持一份档案。
        面板里只改当前选中的频道时，其它实例回话仍按旧阶段 —— 前端用这份数据
        把「可一并同步的范围」列出来，让管理员一眼看到各实例当前阶段是否一致。
        """
        current = str(chat_key or "").strip()
        base = channel_base(current)
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT chat_key,stage,event_count,updated_at FROM favorability WHERE user_id=?",
                (str(user_id or "").strip(),),
            ).fetchall()
            known = [str(row["chat_key"] or "") for row in connection.execute("SELECT DISTINCT chat_key FROM favorability")]
        profiles = {str(row["chat_key"]): row for row in rows}

        def build(key: str) -> dict[str, Any]:
            row = profiles.get(key)
            return {
                "chat_key": key,
                "stage": str(row["stage"]) if row is not None else "",
                "event_count": int(row["event_count"] or 0) if row is not None else 0,
                "has_profile": row is not None,
                "is_current": key == current,
                "updated_at": float(row["updated_at"] or 0) if row is not None else 0.0,
            }

        candidates = sorted({*known, current} - {""})
        instances = [build(key) for key in candidates if channel_base(key) == base]
        others = [build(key) for key in candidates if channel_base(key) != base and key in profiles]
        # 当前频道排最前，其余按档案新旧排，方便前端直接展示
        instances.sort(key=lambda item: (not item["is_current"], -item["updated_at"], item["chat_key"]))
        others.sort(key=lambda item: (-item["updated_at"], item["chat_key"]))
        return {
            "channel_base": base,
            "current": current,
            "user_id": str(user_id or "").strip(),
            "instances": instances,
            "others": others,
        }

    def align_favor_scopes(
        self,
        *,
        dry_run: bool = True,
        selected_chat: str = "",
        max_events: int = 12,
        now: float | None = None,
    ) -> dict[str, Any]:
        """把「同频道其它实例」上的空壳档案对齐到该频道里最有信息量的那份。

        多账号部署下，同一个群会被多个账号同时接收：每个实例都会给发言人自动
        建档（默认阶段、零事件）。管理员在面板里改了其中一个实例的阶段，其它
        实例回话时仍按默认阶段，看起来就是「改了没生效」。本方法用来一次性
        抹平这类历史漂移。

        只覆盖「阶段为默认值**且**没有任何关系事件」的档案，也就是纯自动建档、
        从未被人工设定或事件驱动过的空壳。人工设过或有事件的档案一律不动，
        避免把有意为之的差异抹平。`dry_run=True` 时只返回计划，不写库。

        计划里每条都带 `mode`：`stage` 表示阶段确实要变（会写一条「实例对齐」
        事件）；`profile` 表示阶段本来就一致、只是稳定印象/互动基调/标签没跟上，
        只补文字、不写事件，免得污染事件流水。
        """
        timestamp = float(now or time.time())
        with self.connect() as connection:
            rows = [
                dict(row)
                for row in connection.execute(
                    "SELECT chat_key,user_id,stage,summary,interaction_hint,tags_json,event_count,updated_at "
                    "FROM favorability"
                )
            ]

        groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for row in rows:
            if selected_chat and channel_base(row["chat_key"])!=channel_base(selected_chat):
                continue
            groups.setdefault((channel_base(str(row["chat_key"])), str(row["user_id"])), []).append(row)

        plan: list[dict[str, Any]] = []
        sources: dict[tuple[str, str], dict[str, Any]] = {}
        for group_key, members in groups.items():
            if len(members) < 2:
                continue
            settled = [
                item
                for item in members
                if str(item["stage"]) != self.default_stage or int(item["event_count"] or 0) > 0
            ]
            if not settled:
                continue
            source = max(settled, key=lambda item: (int(item["event_count"] or 0), float(item["updated_at"] or 0)))
            sources[group_key] = source
            source_summary = str(source["summary"] or "").strip()
            source_hint = str(source["interaction_hint"] or "").strip()
            source_tags = list(json.loads(source["tags_json"] or "[]"))
            for member in members:
                if str(member["chat_key"]) == str(source["chat_key"]):
                    continue
                if str(member["stage"]) != self.default_stage or int(member["event_count"] or 0) > 0:
                    continue
                same_stage = str(member["stage"]) == str(source["stage"])
                # 阶段本来就一致、来源也没有可搬的文字时，这一条无事可做
                if same_stage and not (source_summary or source_hint or source_tags):
                    continue
                plan.append(
                    {
                        "channel_base": group_key[0],
                        "user_id": group_key[1],
                        "chat_key": str(member["chat_key"]),
                        "from_stage": str(member["stage"]),
                        "to_stage": str(source["stage"]),
                        "source_chat_key": str(source["chat_key"]),
                        # stage  = 阶段真的要变，写一条「实例对齐」事件
                        # profile = 阶段本来就一样，只补文字，不写事件
                        "mode": "profile" if same_stage else "stage",
                    }
                )

        if dry_run or not plan:
            return {"dry_run": True, "planned": len(plan), "applied": 0, "items": plan}

        applied = 0
        for item in plan:
            source = sources[(item["channel_base"], item["user_id"])]
            summary = str(source["summary"] or "")
            hint = str(source["interaction_hint"] or "")
            tags = list(json.loads(source["tags_json"] or "[]"))
            if item["mode"] == "profile":
                self.update_favor_profile(
                    chat_key=item["chat_key"],
                    user_id=item["user_id"],
                    summary=summary or None,
                    interaction_hint=hint or None,
                    tags=tags or None,
                    now=timestamp,
                )
            else:
                self.set_favor_stage(
                    chat_key=item["chat_key"],
                    user_id=item["user_id"],
                    stage=str(source["stage"]),
                    reason=f"对齐同频道其它实例档案（来源 {item['source_chat_key']}）",
                    summary=summary,
                    interaction_hint=hint,
                    interaction_hint_override=True,
                    tags=tags,
                    max_events=max_events,
                    last_kind="scope_align",
                    label="实例对齐",
                    now=timestamp,
                )
            applied += 1
        return {"dry_run": False, "planned": len(plan), "applied": applied, "items": plan}

    def update_favor_profile(
        self,
        *,
        chat_key: str,
        user_id: str,
        display_name: str | None = None,
        summary: str | None = None,
        interaction_hint: str | None = None,
        tags: Iterable[str] | None = None,
        now: float | None = None,
    ) -> FavorProfile | None:
        """只改档案的文字描述，不动关系状态。"""
        timestamp = float(now or time.time())
        with self.connect() as connection:
            row = self._ensure_favor_row(connection, chat_key, user_id, timestamp)
            merged_tags = list(json.loads(row["tags_json"] or "[]"))
            if tags is not None:
                merged_tags = normalize_tags([*merged_tags, *tags])
            connection.execute(
                "UPDATE favorability SET display_name=?,summary=?,interaction_hint=?,tags_json=?,updated_at=? "
                "WHERE chat_key=? AND user_id=?",
                (
                    str(display_name).strip() if display_name is not None else row["display_name"],
                    str(summary).strip() if summary is not None else row["summary"],
                    str(interaction_hint).strip() if interaction_hint is not None else row["interaction_hint"],
                    json.dumps(merged_tags, ensure_ascii=False), timestamp, chat_key, user_id,
                ),
            )
            updated = connection.execute(
                "SELECT * FROM favorability WHERE chat_key=? AND user_id=?",
                (chat_key, user_id),
            ).fetchone()
        return self.favor_from_row(updated)

    def delete_favor(self, *, chat_key: str, user_id: str) -> bool:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT user_id FROM favorability WHERE chat_key=? AND user_id=?",
                (chat_key, user_id),
            ).fetchone()
            if row is None:
                return False
            connection.execute("DELETE FROM favor_kinds WHERE chat_key=? AND user_id=?",(chat_key,user_id))
            connection.execute("DELETE FROM favorability WHERE chat_key=? AND user_id=?", (chat_key, user_id))
            connection.execute("DELETE FROM favorability_events WHERE chat_key=? AND user_id=?", (chat_key, user_id))
        return True

    def list_favors(
        self,
        *,
        chat_key: str,
        limit: int = 20,
        offset: int = 0,
        hide_empty: bool = True,
    ) -> list[FavorProfile]:
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM favorability WHERE chat_key=?", (chat_key,)
            ).fetchall()
        profiles = [self.favor_from_row(row) for row in rows]
        if hide_empty:
            profiles = [profile for profile in profiles if not profile.is_empty()]
        # 阶段优先，其次投影分，最后最近更新
        profiles.sort(
            key=lambda item: (stage_index(item.stage), int(item.score), float(item.last_event_at), item.user_id),
            reverse=True,
        )
        start = max(0, int(offset))
        size = max(1, min(int(limit), 200))
        return profiles[start : start + size]

    def count_favors(self, *, chat_key: str, hide_empty: bool = True) -> int:
        with self.connect() as db:
            rows=db.execute("SELECT * FROM favorability WHERE chat_key=?",(chat_key,))
            return sum(not hide_empty or not self.favor_from_row(row).is_empty() for row in rows)

    def list_favor_events(self, *, chat_key: str, user_id: str, limit: int = 5) -> list[dict[str, Any]]:
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT kind,label,polarity,severity,weight,evidence,stage_before,stage_after,"
                "delta,reason,score_after,created_at FROM favorability_events "
                "WHERE chat_key=? AND user_id=? ORDER BY id DESC LIMIT ?",
                (chat_key, user_id, max(1, min(int(limit), 100))),
            ).fetchall()
        return [
            {
                "kind": row["kind"],
                "label": row["label"] or row["kind"],
                "polarity": int(row["polarity"] or 0),
                "severity": int(row["severity"] or 0),
                "weight": float(row["weight"] or 0),
                "evidence": row["evidence"] or row["reason"],
                "stage_before": row["stage_before"],
                "stage_after": row["stage_after"],
                "delta": int(row["delta"] or 0),
                "reason": row["reason"],
                "score_after": int(row["score_after"]),
                "created_at": float(row["created_at"]),
            }
            for row in rows
        ]

    def favor_event_totals(self, *, chat_key: str, user_id: str, since_ts: float) -> tuple[int, int, int]:
        """返回 (事件总数, 正向数, 负向数)。"""
        with self.connect() as connection:
            row = connection.execute(
                "SELECT COUNT(*) AS total,"
                " SUM(CASE WHEN polarity>0 THEN 1 ELSE 0 END) AS pos,"
                " SUM(CASE WHEN polarity<0 THEN 1 ELSE 0 END) AS neg "
                "FROM favorability_events WHERE chat_key=? AND user_id=? AND created_at>=?",
                (chat_key, user_id, float(since_ts)),
            ).fetchone()
        return int(row["total"] or 0), int(row["pos"] or 0), int(row["neg"] or 0)


    def erode_favor_evidence(
        self,
        *,
        chat_key: str = "",
        half_life_hours: float,
        rules: TransitionRules | None = None,
        now: float | None = None,
    ) -> dict[str, int]:
        """随时间衰减阶段内证据，并让长期无互动的关系自然回落一级。

        注意：这里衰减的是**证据权重**，不是分数；分数只是投影，会跟着变。
        """
        timestamp = float(now or time.time())
        active_rules = rules or TransitionRules()
        promoted = 0
        eroded = 0
        demoted = 0
        with self.connect() as connection:
            if not connection.in_transaction:
                connection.execute("BEGIN IMMEDIATE")
            rows = connection.execute(
                "SELECT * FROM favorability WHERE (pos_weight>0.01 OR neg_weight>0.01 OR event_count>0) AND (?='' OR chat_key=?)",(chat_key,chat_key)
            ).fetchall()
            for row in rows:
                chat_key = row["chat_key"]
                user_id = row["user_id"]
                hours=(timestamp - (row["last_decay_at"] or timestamp))/3600
                if hours <= 0:
                    continue
                factor=evidence_decay(1.0,hours,half_life_hours)
                pos_weight = float(row["pos_weight"] or 0) * factor
                neg_weight = float(row["neg_weight"] or 0) * factor
                if pos_weight < 0.01:
                    pos_weight = 0.0
                if neg_weight < 0.01:
                    neg_weight = 0.0
                pos_kinds = list(json.loads(row["pos_kinds_json"] or "[]"))
                neg_kinds = list(json.loads(row["neg_kinds_json"] or "[]"))
                stage = clamp_stage(row["stage"])
                entered_at = float(row["stage_entered_at"] or timestamp)
                idle_hours = max(0.0, (timestamp - max(entered_at, float(row["last_interaction_at"] or timestamp))) / 3600.0)
                decision = decide_stage(
                    stage=stage,
                    pos_weight=pos_weight,
                    neg_weight=neg_weight,
                    pos_kinds=len(pos_kinds),
                    entered_at=entered_at,
                    now=timestamp,
                    rules=active_rules,
                    allow_idle_demote=True,
                    idle_hours=idle_hours,
                )
                stage_after = stage
                if decision.reset_evidence:
                    stage_after = decision.stage
                    entered_at = timestamp
                    connection.execute("DELETE FROM favor_kinds WHERE chat_key=? AND user_id=?",(chat_key,user_id))
                    pos_weight,neg_weight=max(0,decision.carried),max(0,-decision.carried)
                    pos_kinds,neg_kinds=[],[]
                    connection.execute("UPDATE favorability SET interaction_hint='',last_reason=? WHERE chat_key=? AND user_id=?",(decision.reason,chat_key,user_id))
                    promoted+=int(decision.direction>0)
                    movement="auto_promote" if decision.direction>0 else ("idle_demote" if "无有效互动" in decision.reason else "auto_demote")
                    if decision.direction < 0:
                        demoted += 1
                    connection.execute(
                        "INSERT INTO favorability_events(chat_key,user_id,kind,label,polarity,severity,weight,"
                        "evidence,stage_before,stage_after,delta,reason,score_after,created_at) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            chat_key, user_id, movement, "关系升温" if decision.direction>0 else "关系回落", decision.direction, 1, 0.0,
                            decision.reason, stage, stage_after, decision.direction, decision.reason,
                            project_score(stage=stage_after, pos_weight=pos_weight, neg_weight=neg_weight), timestamp,
                        ),
                    )
                else:
                    eroded += 1
                score = project_score(stage=stage_after, pos_weight=pos_weight, neg_weight=neg_weight)
                self._write_favor_state(
                    connection,
                    chat_key=chat_key,
                    user_id=user_id,
                    stage=stage_after,
                    stage_entered_at=entered_at,
                    pos_weight=pos_weight,
                    neg_weight=neg_weight,
                    pos_kinds=pos_kinds,
                    neg_kinds=neg_kinds,
                    score=score,
                    last_kind=movement if decision.reset_evidence else row["last_kind"],
                    last_event_at=timestamp if decision.reset_evidence else float(row["last_event_at"] or 0),
                    event_count=int(row["event_count"] or 0)+int(decision.reset_evidence),
                    now=timestamp,
                )
        return {"eroded": eroded, "demoted": demoted,"promoted":promoted}

    @staticmethod
    def favor_from_row(row: sqlite3.Row) -> FavorProfile:
        keys = row.keys()
        return FavorProfile(
            chat_key=row["chat_key"], user_id=row["user_id"], display_name=row["display_name"],
            stage=clamp_stage(row["stage"]) if "stage" in keys else score_to_stage(int(row["score"])),
            stage_entered_at=float(row["stage_entered_at"]) if "stage_entered_at" in keys else float(row["created_at"]),
            pos_weight=float(row["pos_weight"]) if "pos_weight" in keys else 0.0,
            neg_weight=float(row["neg_weight"]) if "neg_weight" in keys else 0.0,
            pos_kinds=json.loads(row["pos_kinds_json"] or "[]") if "pos_kinds_json" in keys else [],
            neg_kinds=json.loads(row["neg_kinds_json"] or "[]") if "neg_kinds_json" in keys else [],
            score=int(row["score"]), summary=row["summary"], interaction_hint=row["interaction_hint"],
            tags=json.loads(row["tags_json"] or "[]"), last_reason=row["last_reason"],
            last_kind=row["last_kind"] if "last_kind" in keys else "",
            last_adjust_at=float(row["last_adjust_at"]),
            last_event_at=float(row["last_event_at"]) if "last_event_at" in keys else 0.0,
            event_count=int(row["event_count"]) if "event_count" in keys else 0,
            created_at=float(row["created_at"]),
            updated_at=float(row["updated_at"]), last_interaction_at=float(row["last_interaction_at"]),
        )

