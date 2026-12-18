"""Store 实体解析、合并与人物卡特征。"""

from __future__ import annotations

import json
from typing import Any, Sequence

from .models import CardTrait, Entity
from .store_base import NoEvidenceError, StoreError, _now

class StoreEntitiesMixin:
    # ------------------------------------------------------------------ entities
    def upsert_entity(
        self,
        *,
        session: str,
        canonical: str,
        type: str = "person",
        aliases: Sequence[str] | None = None,
        confidence: float = 0.5,
    ) -> int:
        now = _now()
        row = self.conn.execute(
            "SELECT id, aliases FROM entities WHERE session = ? AND canonical = ? AND type = ?",
            (session, canonical, type),
        ).fetchone()
        if row:
            merged = sorted(set(json.loads(row["aliases"] or "[]")) | set(aliases or []))
            self.conn.execute(
                "UPDATE entities SET aliases = ?, last_seen = ?, "
                "confidence = max(confidence, ?) WHERE id = ?",
                (json.dumps(merged, ensure_ascii=False), now, confidence, row["id"]),
            )
            return int(row["id"])
        with self.tx():
            cur = self.conn.execute(
                "INSERT INTO entities(session, canonical, aliases, type, confidence,"
                " first_seen, last_seen) VALUES (?,?,?,?,?,?,?)",
                (
                    session, canonical,
                    # INSERT 分支也必须去重：UPDATE 分支用了 set，这里没有，
                    # 于是"同一个别名进来两次"只在第一次写库时留下重复项。
                    json.dumps(sorted(set(aliases or [])), ensure_ascii=False),
                    type, confidence, now, now,
                ),
            )
        return int(cur.lastrowid)

    def get_entity(self, entity_id: int) -> Entity | None:
        row = self.conn.execute("SELECT * FROM entities WHERE id = ?", (entity_id,)).fetchone()
        return Entity.from_row(row) if row else None

    def entity_id_of(self, session: str, canonical: str, type: str | None = None) -> int | None:
        """按正名查 id。写之前用它判断"是新建还是命中已有"。

        type 为 None 时只返回未合并的那一条：同一个名字在不同 type 下
        是不同实体（"朝阳"是地名也是人名），调用方不确定类型时不该瞎猜。
        """
        sql = ("SELECT id FROM entities WHERE session = ? AND canonical = ? "
               "AND merged_into IS NULL")
        params: list[Any] = [session, canonical]
        if type is not None:
            sql += " AND type = ?"
            params.append(type)
        row = self.conn.execute(sql + " ORDER BY id LIMIT 1", params).fetchone()
        return int(row["id"]) if row else None

    def list_entities(self, session: str) -> list[Entity]:
        rows = self.conn.execute(
            "SELECT * FROM entities WHERE session = ? AND merged_into IS NULL ORDER BY id",
            (session,),
        ).fetchall()
        return [Entity.from_row(r) for r in rows]

    def find_entity(self, session: str, name: str) -> Entity | None:
        """按名字或别名找人。`hippo traits --entity 王哥` 要能找到"老王"。"""
        from .entities import normalize_name

        n = normalize_name(name)
        if not n:
            return None
        ents = self.list_entities(session)
        for e in ents:                       # 先正名
            if normalize_name(e.canonical) == n:
                return e
        for e in ents:                       # 再别名
            if any(normalize_name(a) == n for a in e.aliases):
                return e
        return None

    def resolve_entity(
        self,
        *,
        session: str,
        name: str,
        type: str = "person",
        aliases: Sequence[str] | None = None,
        confidence: float = 0.7,
        doubt_ttl_days: int = 30,
    ) -> Any:
        """写入前解析实体（M7.1）。返回 merge / doubt / new。

        **命中就返回已有 id，不新建。** 新建永远是兜底，不是默认动作。
        """
        from .entities import AUTO_MERGE, SUSPECT, Match, decide, normalize_name

        canonical = normalize_name(name)
        if not canonical:
            raise StoreError("实体名为空")

        rows = self.conn.execute(
            "SELECT id, canonical, type, aliases FROM entities "
            "WHERE session = ? AND merged_into IS NULL",
            (session,),
        ).fetchall()
        existing = [(int(r["id"]), r["canonical"], r["type"],
                     json.loads(r["aliases"] or "[]")) for r in rows]

        mt = decide(canonical, type, existing, aliases=list(aliases or []))

        if mt.action == AUTO_MERGE and mt.target_id is not None:
            eid = self.upsert_entity(
                session=session, canonical=self.get_entity(mt.target_id).canonical,
                type=type, aliases=[canonical, *(aliases or [])], confidence=confidence,
            )
            return Match(AUTO_MERGE, eid, mt.score, mt.reason)

        eid = self.upsert_entity(
            session=session, canonical=canonical, type=type,
            aliases=list(aliases or []), confidence=confidence,
        )

        if mt.action == SUSPECT and mt.target_id is not None:
            other = self.get_entity(mt.target_id)
            if other is not None:
                q = f"「{canonical}」和「{other.canonical}」是同一个人吗？"
                # 同一个疑问只问一次。会话聊三小时，"张三/张珊"会被反复提到，
                # 每次都插一条 doubt 会让待澄清列表变成刷屏。
                dup = self.conn.execute(
                    "SELECT id FROM doubts WHERE session = ? AND question = ? AND resolved = 0",
                    (session, q),
                ).fetchone()
                if not dup:
                    self.add_doubt(
                        session=session, question=q,
                        context=f"实体归一：相似度 {mt.score:.2f}（{mt.reason}）",
                        confidence=0.3, cost=0.2, impact=0.5,
                        expire_days=doubt_ttl_days,
                    )
            return Match(SUSPECT, eid, mt.score, mt.reason)

        return Match("new", eid, mt.score, mt.reason)

    def merge_entities(self, src_id: int, dst_id: int) -> dict[str, int]:
        """把 src 并进 dst。**不可逆**，只给 `hippo merge` 与人工确认后调用。

        自动归一（resolve_entity）永远不会走到这里：它只做"命中已有"，
        不做"把两条已存在的记录缝起来"。缝错了没法拆。
        """
        if src_id == dst_id:
            raise StoreError("不能和自己合并")
        src, dst = self.get_entity(src_id), self.get_entity(dst_id)
        if src is None or dst is None:
            raise StoreError("实体不存在")
        if src.session != dst.session:
            raise StoreError("跨 session 合并会让记忆串号，拒绝")
        if src.type != dst.type:
            raise StoreError(f"类型不同不能合并：{src.type} vs {dst.type}")
        if src.merged_into:
            raise StoreError(f"#{src_id} 已并入 #{src.merged_into}")

        stats = {"traits": 0, "traits_merged": 0, "facts": 0, "events": 0}
        with self.tx():
            # 1) 事件缓存的 JSON 列先改，触发器会据此重建 event_entities
            ev_rows = self.conn.execute(
                "SELECT e.id, e.entities FROM events e JOIN event_entities ee "
                "ON ee.event_id = e.id WHERE ee.entity_id = ?", (src_id,)
            ).fetchall()
            for r in ev_rows:
                try:
                    ids = json.loads(r["entities"] or "[]")
                except ValueError:
                    continue
                new = sorted({int(x) for x in ids if int(x) != src_id} | {dst_id})
                self.conn.execute(
                    "UPDATE events SET entities = ? WHERE id = ?",
                    (json.dumps(new), r["id"]),
                )
                stats["events"] += 1
            # 2) 兜底：触发器已按新 JSON 重建，这里清掉可能残留的 src 关联
            self.conn.execute("DELETE FROM event_entities WHERE entity_id = ?", (src_id,))

            # 3) traits：同槽位（或同文案）的并证据，其余直接迁
            #
            # 判重要按 **slot** 而不是 trait 文案：007 的唯一索引是
            # `(entity_id, slot) WHERE valid_to IS NULL AND slot <> ''`。
            # 两个"老王"的槽位都是 `job`，但一个写"在字节做后端"、
            # 一个写"后端工程师（字节）"——按文案判重会漏，然后在 UPDATE
            # entity_id 时撞索引，整个合并失败。
            for t in self.list_traits(src_id, active_only=False):
                if t.valid_to is None and t.slot:
                    dup = self.conn.execute(
                        "SELECT id, trait, evidence, confidence FROM card_traits "
                        "WHERE entity_id = ? AND slot = ? AND valid_to IS NULL",
                        (dst_id, t.slot),
                    ).fetchone()
                elif t.valid_to is None:
                    dup = self.conn.execute(
                        "SELECT id, trait, evidence, confidence FROM card_traits "
                        "WHERE entity_id = ? AND trait = ? AND valid_to IS NULL",
                        (dst_id, t.trait),
                    ).fetchone()
                else:
                    dup = None

                if dup:
                    merged = sorted(set(json.loads(dup["evidence"] or "[]")) | set(t.evidence))
                    # 文案留置信度高的那条。两个实体的说法都对，
                    # 但用户只看得见一条——留证据更多、置信更高的那个更安全。
                    trait_text = (t.trait if t.confidence > float(dup["confidence"])
                                  else dup["trait"])
                    self.conn.execute(
                        "UPDATE card_traits SET trait = ?, evidence = ?, "
                        "confidence = min(0.95, ?), updated_at = ? WHERE id = ?",
                        (trait_text, json.dumps(merged),
                         max(float(dup["confidence"]), t.confidence) + 0.1,
                         _now(), dup["id"]),
                    )
                    self.conn.execute("DELETE FROM card_traits WHERE id = ?", (t.id,))
                    stats["traits_merged"] += 1
                else:
                    self.conn.execute(
                        "UPDATE card_traits SET entity_id = ? WHERE id = ?", (dst_id, t.id)
                    )
                    stats["traits"] += 1

            # 4) facts
            # 008 加的 idx_facts_single_active 约束 (session, entity_id, key)
            # WHERE valid_to IS NULL AND card='single'。直接把 src 的 facts
            # 改 entity_id 会撞它：两个"老王"各自有一条 employer active，
            # 合并后就成了同一实体的两条 active——**建索引时没想到合并这条路**。
            #
            # 处理方式与 M8 的"改口"一致：谁更新谁留下，旧的按 valid_to 收尾，
            # 不删。删了的话"我以前在腾讯"就永久消失了，而那正是历史查询要的。
            # multi 类（爱好、宠物这种清单）本来就允许多条，不参与。
            src_active = self.conn.execute(
                "SELECT id, key, card, valid_from FROM facts "
                "WHERE entity_id = ? AND valid_to IS NULL", (src_id,)).fetchall()
            for f in src_active:
                if f["card"] != "single":
                    continue
                dup = self.conn.execute(
                    "SELECT id, valid_from FROM facts WHERE entity_id = ? AND key = ? "
                    "AND card = 'single' AND valid_to IS NULL", (dst_id, f["key"])
                ).fetchone()
                if dup is None:
                    continue
                src_from = f["valid_from"] or 0
                dst_from = dup["valid_from"] or 0
                keep, drop = ((f["id"], dup["id"]) if src_from > dst_from
                              else (dup["id"], f["id"]))
                keep_from = self.conn.execute(
                    "SELECT valid_from FROM facts WHERE id = ?", (keep,)
                ).fetchone()["valid_from"]
                self.conn.execute(
                    "UPDATE facts SET valid_to = ? WHERE id = ? AND valid_to IS NULL",
                    (keep_from or _now(), drop),
                )

            cur = self.conn.execute(
                "UPDATE facts SET entity_id = ? WHERE entity_id = ?", (dst_id, src_id)
            )
            stats["facts"] = cur.rowcount

            # 5) 源实体留痕：canonical 加不可见后缀腾出唯一键，
            #    否则以后出现同一个名字时 INSERT 会撞 UNIQUE(session, canonical, type)。
            aliases = sorted(set(dst.aliases) | set(src.aliases) | {src.canonical})
            self.conn.execute(
                "UPDATE entities SET merged_into = ?, canonical = ?, aliases = ?, "
                "last_seen = ? WHERE id = ?",
                (dst_id, f"{src.canonical}\x1f{src_id}",
                 json.dumps(aliases, ensure_ascii=False), _now(), src_id),
            )
            self.conn.execute(
                "UPDATE entities SET aliases = ? WHERE id = ?",
                (json.dumps(aliases, ensure_ascii=False), dst_id),
            )
        return stats

    # ------------------------------------------------------------------ card_traits
    def add_trait(
        self,
        *,
        entity_id: int,
        trait: str,
        evidence: Sequence[int],
        status: str = "observed",
        confidence: float = 0.5,
        valid_from: int | None = None,
        slot: str = "",
    ) -> int:
        """写一条角色卡特征。**没有证据的一律拒绝**（M7.2）。

        slot 是"这条特征在回答哪个问题"。同一实体同一槽位只保留一条 active：
        用户换工作后，"在字节" 和 "在创业公司" 不能同时成立。
        slot 为空表示不占槽——那些说不清槽位的特征（"话少但心细"）
        不该互相覆盖。
        """
        if not evidence:
            raise NoEvidenceError(f"trait「{trait}」没有证据事件，拒绝落库")
        slot = (slot or "").strip().lower()
        now = _now()
        with self.tx():
            dup = self.conn.execute(
                "SELECT id, confidence, evidence FROM card_traits "
                "WHERE entity_id = ? AND trait = ? AND valid_to IS NULL",
                (entity_id, trait),
            ).fetchone()
            if dup:
                merged = sorted(set(json.loads(dup["evidence"] or "[]")) | set(evidence))
                self.conn.execute(
                    "UPDATE card_traits SET evidence = ?, confidence = min(0.95, ?), "
                    "updated_at = ? WHERE id = ?",
                    (json.dumps(merged), dup["confidence"] + 0.1, now, dup["id"]),
                )
                return int(dup["id"])
            if slot:
                # 旧条不删，只关窗。三个月后问"他以前在哪工作"还要查得到。
                self.conn.execute(
                    "UPDATE card_traits SET valid_to = ?, updated_at = ? "
                    "WHERE entity_id = ? AND slot = ? AND valid_to IS NULL",
                    (valid_from or now, now, entity_id, slot),
                )
            cur = self.conn.execute(
                "INSERT INTO card_traits(entity_id, trait, status, evidence, confidence,"
                " valid_from, updated_at, slot) VALUES (?,?,?,?,?,?,?,?)",
                (
                    entity_id, trait, status,
                    json.dumps(list(evidence)), confidence, valid_from or now, now, slot,
                ),
            )
        return int(cur.lastrowid)

    def list_traits(self, entity_id: int, *, active_only: bool = True) -> list[CardTrait]:
        sql = "SELECT * FROM card_traits WHERE entity_id = ?"
        if active_only:
            sql += " AND valid_to IS NULL"
        rows = self.conn.execute(sql + " ORDER BY id", (entity_id,)).fetchall()
        return [CardTrait.from_row(r) for r in rows]

    def close_trait(self, trait_id: int, when: int | None = None) -> bool:
        with self.tx():
            cur = self.conn.execute(
                "UPDATE card_traits SET valid_to = ?, updated_at = ? "
                "WHERE id = ? AND valid_to IS NULL",
                (when or _now(), _now(), trait_id),
            )
        return cur.rowcount > 0

