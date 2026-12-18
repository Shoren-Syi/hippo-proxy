"""Store 关键词倒排、L1 过滤与 FTS5 检索。"""

from __future__ import annotations

import sqlite3
from typing import Any, Sequence

from .keywords import STOPWORDS
from .models import Event
from .store_base import KW_OVERFETCH, _one_edit, _split_tokens

class StoreSearchMixin:
    def search_by_tokens(
        self,
        session: str,
        tokens: Sequence[str],
        *,
        limit: int = 40,
        candidates: Sequence[int] | None = None,
        include_historical: bool = False,
    ) -> list[tuple[Event, int]]:
        """关键词倒排检索（M10.1）。返回 (事件, 命中数)，按命中数排序。

        保留这个名字是因为 M1/M6 的测试在用它；真正的实现在 `kw_search`，
        这里只是不带前缀兜底的薄包装。
        """
        return [(ev, hit) for ev, hit, _m in self.kw_search(
            session, tokens, limit=limit, candidates=candidates,
            include_historical=include_historical, prefix_fallback=False)]

    def kw_search(
        self,
        session: str,
        tokens: Sequence[str],
        *,
        limit: int = 40,
        candidates: Sequence[int] | None = None,
        include_historical: bool = False,
        prefix_fallback: bool = True,
        prefix_min_hits: int = 3,
    ) -> list[tuple[Event, int, list[str]]]:
        """倒排检索（M10.1）。返回 (事件, 命中数, 命中的 token)，按命中数排序。

        ## 为什么是两段，而不是一条 join

        一条 SQL 的写法（`kw_index JOIN events ... GROUP BY e.id`）看起来更自然，
        实测却慢 4 倍：SQLite 的查询计划会**先按 session 扫 events**，
        再对每一条回查倒排索引（`idx_kw_event`）。8000 条事件 = 8000 次索引查找，
        16.75ms，而倒排聚合本身只要 2ms。

        所以拆成：
          1. 只在 kw_index 上聚合，拿到 (event_id, hit, tokens)（2ms）
          2. 用主键把这几百行取回来，再过 session / 状态

        第 1 段的 `ORDER BY hit DESC LIMIT` 是在**不完整的语境**下做的：
        还不知道哪个 session、是否被取代、weight 多少。所以先超量取
        `limit × KW_OVERFETCH` 条，过滤完再截。多 session 的库上这个放大
        就是补偿（真机单 session 时它只是白取一点）。

        ## 前缀兜底

        `token >= '老王' AND token < '老王\uffff'` = "库里的词以老王开头"
        （老王头 ⊃ 老王）。只在精确命中不足 `prefix_min_hits` 条时才跑（D64）。
        手册写的是 `token LIKE :p || '%'`，等价，但 LIKE 在 SQLite 里默认
        大小写不敏感，用不上 BINARY 索引；范围比较能用。
        """
        tokens = [t for t in tokens if t]
        if not tokens:
            return []

        # 自适应超量：先按 limit 取，过滤（session/取代/归档）后不够才放大。
        # 固定放大 4 倍在单 session 库上是纯浪费——多构造 120 个 Event，
        # 每个 ~7µs，就是 0.8ms，而 M10.1 的总预算只有 8ms。
        cap = limit
        while True:
            rows, n_agg = self._kw_run(
                session, tokens, limit, cap, candidates,
                include_historical, prefix_fallback, prefix_min_hits)
            # n_agg < cap：倒排里就这么多条，再放大也还是这些
            if len(rows) >= limit or n_agg < cap or cap >= limit * KW_OVERFETCH:
                return rows
            cap = min(cap * 2, limit * KW_OVERFETCH)

    def _kw_run(
        self,
        session: str,
        tokens: Sequence[str],
        limit: int,
        cap: int,
        candidates: Sequence[int] | None,
        include_historical: bool,
        prefix_fallback: bool,
        prefix_min_hits: int,
    ) -> tuple[list[tuple[Event, int, list[str]]], int]:
        merged: dict[int, tuple[int, list[str]]] = {}
        for eid, hit, toks in self._kw_aggregate(tokens, "exact", candidates, cap):
            merged[eid] = (hit, toks)
        n_exact = len(merged)

        if prefix_fallback and len(merged) < prefix_min_hits:
            for eid, hit, toks in self._kw_aggregate(tokens, "prefix", candidates, cap):
                if eid in merged:
                    # 同一个词既精确命中又被前缀命中，不该算两分：token 取并集
                    # 后重算命中数。SQL 层面几乎不会走到（IN 和范围有交集），
                    # 留着是因为"两条路都命中"在语义上合法，结果不能因此翻倍。
                    both = set(merged[eid][1]) | set(toks)
                    merged[eid] = (len(both), sorted(both))
                else:
                    merged[eid] = (hit, toks)

        # M27.1 第四档：**后缀**。前缀管"老王头 ⊃ 老王"，后缀管
        # "陈医生 ⊃ 医生"——中文里"姓+职业""地名+中心词"全是这个结构，
        # 而前缀一个都捞不到。M26 的 P23（"看哪个医生"）就漏在这里。
        #
        # 只在**前面全空**时跑，理由和错别字兜底一样：`LIKE '%x'` 用不上
        # BINARY 索引，是 31k 行的一次全扫，实测 1.6ms。常态不付这个钱。
        cfg = getattr(self, "retrieve_cfg", None)
        if (getattr(cfg, "suffix_fallback", True) and prefix_fallback
                and not merged):
            for eid, hit, toks in self._kw_aggregate(tokens, "suffix", candidates, cap):
                merged.setdefault(eid, (hit, toks))

        if prefix_fallback and not merged:
            # 第三档：错别字。**必须排在 prefix 之后**，且只在前面全落空时跑。
            # 顺序错了会互相顶掉：实测"年终"先被纠成"年龄/年糕"（5 条），
            # merged 一非空，prefix 阶段就被跳过，"年终奖"再也进不来（事故 61）。
            for eid, hit, toks in self._kw_fuzzy(tokens, candidates, cap):
                merged.setdefault(eid, (hit, toks))

        if not merged:
            return [], 0
        return self._kw_fetch(session, merged, limit, include_historical), max(n_exact, len(merged))

    def kw_lookup(self, tokens: Sequence[str]) -> set[str]:
        """这些片段里，哪些是库里真的出现过的词。

        用途：M12 的话题判断。把一句话切成 n-gram 后，只有库内词才有
        跨句比较的价值——跨词边界的碎片（"租涨"）在任何两句话之间都不会重合，
        留着只会稀释覆盖率。
        """
        if not tokens:
            return set()
        marks = ",".join("?" * len(tokens))
        rows = self.conn.execute(
            f"SELECT DISTINCT token FROM kw_index WHERE token IN ({marks})",
            list(tokens),
        ).fetchall()
        return {r["token"] for r in rows}

    def co_occur(self, a: Sequence[str], b: Sequence[str]) -> bool:
        """这两组词有没有在**同一条事件**里出现过。

        用途：判断"这一句是不是还在说刚才那件事"。词面重合判不了这个
        ——"我搬家了"→"房租涨了多少"，两句一个共同的词都没有，但
        它们是同一条记忆里的两句话（事件 1 的关键词是"搬家 朝阳 海淀 房租"）。

        代价一次 JOIN，走 idx_kw_event。比引入 embedding 便宜三个数量级，
        也比"话题聚类"早一个里程碑就能用。
        """
        if not a or not b:
            return False
        ma = ",".join("?" * len(a))
        mb = ",".join("?" * len(b))
        row = self.conn.execute(
            f"SELECT 1 FROM kw_index x JOIN kw_index y ON x.event_id = y.event_id "
            f"WHERE x.token IN ({ma}) AND y.token IN ({mb}) LIMIT 1",
            [*a, *b],
        ).fetchone()
        return row is not None

    def kw_vocab(self) -> dict[str, tuple[str, ...]]:
        """kw_index 里出现过的词，按**首字**分桶。

        只用于错别字兜底（M10.3）。按首字分桶是因为中文错字大多错在
        第二个字以后（"老汪/老王"、"甲壮腺/甲状腺"），首字对得上；
        这样比较次数从"查询片段 × 全词表"降到"× 同首字的几十个"。

        不缓存：`DISTINCT` 走 PK 索引，2 万行 2~4ms，而它只在
        "精确和前缀都没命中"时才跑。缓存一旦失效（增量写入没清）
        会让检索静默退化成"永远查不到新词"，比慢一点糟得多。
        """
        rows = self.conn.execute(
            "SELECT DISTINCT token FROM kw_index "
            "WHERE length(token) BETWEEN 2 AND 6").fetchall()
        buckets: dict[str, list[str]] = {}
        for r in rows:
            t = r["token"]
            buckets.setdefault(t[0], []).append(t)
        return {k: tuple(v) for k, v in buckets.items()}

    def _kw_fuzzy(
        self, tokens: Sequence[str], candidates: Sequence[int] | None, cap: int,
    ) -> list[tuple[int, int, list[str]]]:
        """错别字兜底：找与查询片段**编辑距离 ≤1** 的库内词，再用它们查一遍。

        "老汪" 和 "老王" 字面上一个字符都不共享，n-gram 和前序遍历都救不了。
        这是最后一道，只在前面全部落空时跑（一次查询最多跑一次）。
        """
        vocab = self.kw_vocab()
        fixed: list[str] = []
        for t in tokens:
            if len(t) < 2:
                continue
            # 首字是虚词的片段不纠。中文里"被骂/被挠""给他的/给他的"这种
            # "虚词 + 实词"结构，纠错改的是虚词那一半，而虚词没有区分度：
            # 实测"组里多少人看到我被骂"被纠成"被挠"，把正确答案挤出了 top-8。
            if t[0] in STOPWORDS:
                continue
            for cand in vocab.get(t[0], ()):
                # **只允许等长替换**，不允许插入/删除。
                # 中文错字绝大多数是同音替换（老汪/老王、甲壮腺/甲状腺），
                # 而"少人→商人""里多→里巷"这类插入删除型的误纠，
                # 会把本来靠 weight 兜底能命中的事件挤掉——
                # 实测放宽到"编辑距离≤1"时，留出集从 0.95 掉到 0.90。
                if len(cand) == len(t) and cand != t and _one_edit(t, cand):
                    fixed.append(cand)
        if not fixed:
            return []
        # 纠出来的词可能又互相重复，去重后走正常聚合
        return self._kw_aggregate(tuple(dict.fromkeys(fixed)), "exact", candidates, cap)

    def _kw_aggregate(
        self,
        tokens: Sequence[str],
        mode: str,
        candidates: Sequence[int] | None,
        cap: int,
    ) -> list[tuple[int, int, list[str]]]:
        """只在 kw_index 上做聚合。不碰 events 表，也不看 session。"""
        cond: list[str] = []
        params: list[Any] = []
        if mode == "exact":
            cond.append(f"token IN ({','.join('?' * len(tokens))})")
            params.extend(tokens)
        elif mode == "suffix":
            # 后缀：库里的词以查询片段结尾（陈医生 / 医生）。
            # 单字不参与——"医"会捞回"兽医/牙医/医院"，噪声比收益大。
            able = [t for t in tokens if len(t) >= 2]
            if not able:
                return []
            cond.append("(" + " OR ".join("token LIKE '%' || ?" for _ in able) + ")")
            params.extend(able)
        else:
            # 前缀范围：\uffff 当上界。UTF-8 的 memcmp 序与码点序一致，
            # 所以"以 p 开头"等价于 p <= token < p+U+10FFFF。
            # 单字片段不参与：它会捞回半库（跟 D60 同一个理由）。
            able = [t for t in tokens if len(t) >= 2]
            if not able:
                return []
            cond.append("(" + " OR ".join(
                "(token >= ? AND token < ?)" for _ in able) + ")")
            for t in able:
                params.extend([t, t + "\U0010ffff"])
        if candidates:
            cond.append(f"event_id IN ({','.join('?' * len(candidates))})")
            params.extend(candidates)

        sql = f"""
            SELECT event_id, COUNT(*) AS hit, group_concat(token, char(31)) AS toks
            FROM kw_index
            WHERE {' AND '.join(cond)}
            GROUP BY event_id
            ORDER BY hit DESC, event_id DESC
            LIMIT ?
        """
        params.append(cap)
        rows = self.conn.execute(sql, tuple(params)).fetchall()
        return [(int(r["event_id"]), int(r["hit"]),
                 [t for t in (r["toks"] or "").split("\x1f") if t]) for r in rows]

    def _kw_fetch(
        self,
        session: str,
        hits: dict[int, tuple[int, list[str]]],
        limit: int,
        include_historical: bool,
    ) -> list[tuple[Event, int, list[str]]]:
        """按 id 取回事件行，过滤 session / 归档 / 取代，再排序截断。

        **session 条件放在 Python 里过滤，不写进 SQL。** 写进 SQL 的话，
        查询计划器会选 `idx_events_session_tier` 按 session 扫全表
        （8000 行），而不是按主键查这 160 行——实测 6.34ms vs 0.4ms。
        它选错是因为 `id IN (...) AND session = ?` 两个条件它估计前者更贵。
        用 `INDEXED BY sqlite_autoindex_events_1` 也能逼它，但那依赖内部索引名，
        升级 SQLite 就可能失效；Python 过滤是行为确定的。
        """
        ids = list(hits)
        cond = [f"id IN ({','.join('?' * len(ids))})", "archived = 0"]
        params: list[Any] = [*ids]
        if not include_historical:
            cond.append("superseded_by IS NULL")
        rows = self.conn.execute(
            f"SELECT * FROM events WHERE {' AND '.join(cond)}", tuple(params)).fetchall()

        out = []
        for r in rows:
            ev = Event.from_row(r)
            if ev.session != session:
                continue
            hit, toks = hits[ev.id]
            out.append((ev, hit, toks))
        out.sort(key=lambda x: (-x[1], -x[0].weight, -x[0].event_time, -x[0].id))
        return out[:limit]

    def l1_filter(
        self,
        session: str,
        *,
        entity_ids: Sequence[int] | None = None,
        include_historical: bool = False,
        time_start: int | None = None,
        time_end: int | None = None,
        exclude_kinds: Sequence[str] = (),
        cap: int = 800,
    ) -> tuple[list[int], bool]:
        """检索 L1 分类层（M9）。返回 (event_id 列表, 是否被截断)。

        三条条件，缺一不可：
          1. `superseded_by IS NULL` —— 只给"还没被取代"的。历史值靠
             `include_historical` 放开，由查询里的"以前/原来"触发，不是常开。
          2. 实体 —— 走 event_entities。`entity_ids=None` 表示"没提到任何人"，
             此时**不加实体条件**（返回全库会话），而不是返回空集：
             用户问"我最近怎么样"时没有实体，不代表没有记忆。
          3. 时间 —— 区间事件用**重叠**判断，不是包含：
             `[event_time, event_time_end)` 与 `[t_start, t_end)` 有交集即命中。
             用 `event_time >= t_start` 会让"去年冬天搬走"（区间事件）在
             查"去年"时漏掉——它的起点在 12 月，而查询起点也是 12 月，边界相等
             但语义上是同一段时间。

        `MAX(...)` 那层是为了零长区间：`event_time_end == event_time` 时
        直接比较会得到空区间，任何查询都匹配不上。
        """
        cond = ["e.session = ?", "e.archived = 0"]
        params: list[Any] = [session]

        if not include_historical:
            cond.append("e.superseded_by IS NULL")

        if exclude_kinds:
            marks = ",".join("?" * len(exclude_kinds))
            cond.append(f"e.kind NOT IN ({marks})")
            params.extend(exclude_kinds)

        if entity_ids:
            marks = ",".join("?" * len(entity_ids))
            cond.append(
                f"e.id IN (SELECT event_id FROM event_entities "
                f"WHERE entity_id IN ({marks}))")
            params.extend(int(e) for e in entity_ids)

        if time_start is not None:
            cond.append("MAX(COALESCE(e.event_time_end, e.event_time + 1), "
                        "e.event_time + 1) > ?")
            params.append(int(time_start))
        if time_end is not None:
            cond.append("e.event_time < ?")
            params.append(int(time_end))

        sql = f"""
            SELECT e.id FROM events e
            WHERE {' AND '.join(cond)}
            ORDER BY e.weight DESC, e.event_time DESC, e.id DESC
            LIMIT ?
        """
        params.append(int(cap) + 1)
        rows = self.conn.execute(sql, tuple(params)).fetchall()
        ids = [int(r["id"]) for r in rows]
        if len(ids) > cap:
            return ids[:cap], True
        return ids, False

    def fts_search(self, query: str, limit: int = 20) -> list[tuple[int, float]]:
        """摘要模糊检索（trigram，仅 ≥3 字符有效）。"""
        rows = self.conn.execute(
            "SELECT rowid, bm25(events_fts) AS score FROM events_fts "
            "WHERE events_fts MATCH ? ORDER BY score LIMIT ?",
            (query, limit),
        ).fetchall()
        return [(int(r["rowid"]), float(r["score"])) for r in rows]

    def fts_search_tokens(
        self,
        tokens: Sequence[str],
        *,
        candidates: Sequence[int] | None = None,
        limit: int = 40,
    ) -> list[tuple[int, float]]:
        """Multi-token FTS5 trigram BM25 search over (summary, keywords).

        SQLite's built-in bm25() automatically applies IDF weighting across the
        indexed corpus so rare content words outrank ubiquitous names/terms.
        Returns [(event_id, normalized_rank_0_to_1), ...] ordered best-first.
        """
        terms = []
        seen: set[str] = set()
        for raw in tokens:
            t = str(raw or "").strip().replace('"', "")
            # FTS5 trigram tokenizer requires >= 3 characters per term
            if len(t) < 3:
                continue
            low = t.lower()
            if low in seen:
                continue
            seen.add(low)
            terms.append(f'"{t}"')
            if len(terms) >= 12:
                break
        if not terms:
            return []
        match_expr = " OR ".join(terms)
        cand_set = {int(i) for i in candidates} if candidates is not None else None
        if cand_set is not None and not cand_set:
            return []
        # Note: Do NOT put `AND rowid IN (...)` in SQLite FTS5 MATCH queries —
        # SQLite evaluates MATCH per rowid in the IN list (~200x slower).
        # Instead fetch top BM25 rows via FTS5 index directly (~1-2ms) and filter in Python.
        fetch_lim = int(limit) if cand_set is None else max(int(limit) * 6, 300)
        try:
            rows = self.conn.execute(
                "SELECT rowid, bm25(events_fts) AS score FROM events_fts "
                "WHERE events_fts MATCH ? ORDER BY score LIMIT ?",
                (match_expr, fetch_lim),
            ).fetchall()
        except Exception:  # noqa: BLE001 - FTS5 unavailable or malformed query
            return []
        if cand_set is not None:
            rows = [r for r in rows if int(r["rowid"]) in cand_set][: int(limit)]
        if not rows:
            return []
        # SQLite bm25() is negative (more negative = better match). Normalize to (0, 1].
        best = min(float(r["score"]) for r in rows)
        denom = abs(best) if best < 0 else 1.0
        out: list[tuple[int, float]] = []
        for r in rows:
            sc = float(r["score"])
            norm = min(1.0, max(0.05, abs(sc) / denom)) if sc < 0 else 0.05
            out.append((int(r["rowid"]), norm))
        return out

