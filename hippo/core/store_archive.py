"""Store 归档、恢复与 SQLite 维护备份。"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Sequence

from .db import connect
from .models import Event
from .store_base import StoreError, _now, _split_tokens, log

class StoreArchiveMixin:
    # ------------------------------------------------------------ M15.3 归档
    def archive_candidates(self, *, max_weight: float = 0.05,
                           idle_days: int = 365, now: int | None = None,
                           limit: int = 0) -> list[int]:
        """够格归档的事件：cold + 权重极低 + 很久没被想起。

        三个条件缺一不可：
          - `tier = 3`（cold）：还在 warm 里的东西随时可能被问起
          - `weight < 0.05`：衰减到几乎没有召回价值
          - `last_access` 超过一年：**没被召回过的才算**。注意 `last_access`
            为 NULL 时用 `ingest_time` 兜底——从没人碰过不等于"很久没碰"，
            它得从写入那天开始算。

        只归档 `kind='event'`：fact / plan 是结构化记忆，删了没法重建。
        """
        ts = now if now is not None else _now()
        cutoff = int(ts) - int(idle_days) * 86400
        sql = ("SELECT id FROM events WHERE tier = 3 AND weight < ?"
               " AND kind = 'event' AND archived = 0"
               " AND coalesce(last_access, ingest_time) < ?"
               " ORDER BY coalesce(last_access, ingest_time), id")
        args: list[Any] = [float(max_weight), cutoff]
        if limit:
            sql += " LIMIT ?"
            args.append(int(limit))
        return [int(r["id"]) for r in self.conn.execute(sql, tuple(args)).fetchall()]

    def archive_to(self, ids: Sequence[int], archive_path: str | Path, *,
                   now: int | None = None, vacuum: bool = True) -> dict[str, Any]:
        """把事件搬到归档库，再从主库删掉。

        ## 为什么是"搬家"而不是"再存一份"

        手册要求"归档后主库变小 ≥20%"。复制一份再标 `archived=1` 的话，
        主库一个字节都不会少——`raw` 还在那儿，而 raw 恰恰是体积的大头。

        ## 为什么敢物理删除

        因为**先写后删，且写完要验数**。整个动作的顺序是：

            ATTACH → INSERT INTO arch.events → 核对 count → DELETE → DETACH

        任何一步失败都抛异常，事务回滚，主库一行不少。唯一的风险窗口是
        "INSERT 成功但 DETACH 前崩溃"，那也只是归档库多一份副本，
        主库还完整（下一次归档会 INSERT OR IGNORE 跳过已存在的 id）。

        ## 和"append-only"的关系

        `delete_event` 的注释说正常业务不走物理删除。归档是例外，但它是
        **有记录、可还原的删除**：`archive_meta` 里记了每批的 id 和源库，
        `restore_from` 能把任何一条原样搬回来（含原 id）。
        区别在于"删了还在别处"，不是"删了就没了"。
        """
        ids = [int(x) for x in ids]
        if not ids:
            return {"moved": 0, "bytes_before": 0, "bytes_after": 0}
        p = Path(archive_path)
        p.parent.mkdir(parents=True, exist_ok=True)

        before = self.db_bytes()
        alias = "arch_m15"
        self.conn.execute(f"ATTACH DATABASE ? AS {alias}", (str(p),))
        try:
            # 归档库的表结构跟着主库走：`AS SELECT ... WHERE 0` 保留列名和
            # 顺序，丢掉约束和索引。归档库只按 id 查、只读，不需要约束；
            # 而**约束里的 `length(raw) > 0` 和不可变触发器如果不丢**，
            # restore 回去时会被自己的旧规则拦住。
            self.conn.execute(
                f"CREATE TABLE IF NOT EXISTS {alias}.events AS"
                f" SELECT * FROM main.events WHERE 0")
            self.conn.execute(
                f"CREATE TABLE IF NOT EXISTS {alias}.archive_meta ("
                f" id INTEGER PRIMARY KEY, ts INTEGER NOT NULL,"
                f" source TEXT NOT NULL, n INTEGER NOT NULL, ids TEXT NOT NULL)")

            marks = ",".join("?" * len(ids))
            with self.tx():
                self.conn.execute(
                    f"INSERT OR IGNORE INTO {alias}.events"
                    f" SELECT * FROM main.events WHERE id IN ({marks})", tuple(ids))
                got = [int(r[0]) for r in self.conn.execute(
                    f"SELECT id FROM {alias}.events WHERE id IN ({marks})",
                    tuple(ids)).fetchall()]
                missing = sorted(set(ids) - set(got))
                if missing:
                    # 不静默跳过：少一行就说明归档库写失败了，
                    # 这时候继续 DELETE 等于删掉唯一一份。
                    raise StoreError(f"归档校验失败，缺 {len(missing)} 条：{missing[:5]}")
                self.conn.execute(
                    f"INSERT INTO {alias}.archive_meta(ts, source, n, ids)"
                    f" VALUES (?,?,?,?)",
                    (now if now is not None else _now(), self.db_file(),
                     len(ids), json.dumps(ids)))
                self.conn.execute(
                    "INSERT OR REPLACE INTO maint_flags(key, value)"
                    " VALUES ('allow_event_delete','1')")
                self.conn.execute(
                    f"DELETE FROM events WHERE id IN ({marks})", tuple(ids))
                self.conn.execute(
                    "DELETE FROM maint_flags WHERE key = 'allow_event_delete'")
        finally:
            self.conn.execute(f"DETACH DATABASE {alias}")

        after = self.db_bytes()
        if vacuum:
            # 归档是夜间批量操作，锁几秒没人看得见；不 VACUUM 的话
            # 用户看文件属性会发现"归档了一点没变小"，然后怀疑没生效。
            try:
                self.vacuum()
            except sqlite3.Error as exc:
                log.warning("store.vacuum_failed",
                            extra={"fields": {"err": str(exc)}})
        log.info("store.archived", extra={"fields": {
            "n": len(ids), "before": before, "after": after}})
        return {"moved": len(ids), "bytes_before": before, "bytes_after": after,
                "file": str(p), "file_size": self.db_bytes(live=False)}

    def restore_from(self, ids: Sequence[int], archive_dir: str | Path) -> list[int]:
        """从归档库把事件原样搬回主库（含原 id）。返回真正恢复的 id。

        跨所有 `mem-*.db` 找，因为一条事件可能属于任何一批。
        用 `INSERT OR IGNORE`：主库已经有同 id 时跳过——那种情况只可能是
        "上次恢复过一半"，重试不该报错。
        """
        want = {int(x) for x in ids}
        if not want:
            return []
        d = Path(archive_dir)
        if not d.exists():
            return []
        got: list[int] = []
        for f in sorted(d.glob("mem-*.db")):
            alias = "arch_r"
            self.conn.execute(f"ATTACH DATABASE ? AS {alias}", (str(f),))
            try:
                exists = self.conn.execute(
                    f"SELECT name FROM {alias}.sqlite_master"
                    f" WHERE type='table' AND name='events'").fetchone()
                if not exists:
                    continue
                marks = ",".join("?" * len(want))
                rows = self.conn.execute(
                    f"SELECT * FROM {alias}.events WHERE id IN ({marks})",
                    tuple(sorted(want))).fetchall()
                if not rows:
                    continue
                cols = list(rows[0].keys())
                collist = ",".join(cols)
                marks2 = ",".join("?" * len(cols))
                with self.tx():
                    for r in rows:
                        self.conn.execute(
                            f"INSERT OR IGNORE INTO events({collist})"
                            f" VALUES ({marks2})", tuple(r[c] for c in cols))
                        eid = int(r["id"])
                        got.append(eid)
                        # 倒排必须一起补回来，否则"恢复了但搜不到"。
                        toks = [t.lower() for t in (r["keywords"] or "").split() if t]
                        if toks:
                            self.conn.executemany(
                                "INSERT OR IGNORE INTO kw_index(token, event_id)"
                                " VALUES (?,?)", [(t, eid) for t in toks])
                    self.conn.execute(
                        f"DELETE FROM {alias}.events WHERE id IN ({marks})",
                        tuple(sorted(want)))
            finally:
                self.conn.execute(f"DETACH DATABASE {alias}")
        return got

    def search_archive(self, query: str, *, limit: int = 5,
                       archive_dir: str | Path | None = None) -> list[dict[str, Any]]:
        """在归档库里按字面找（手册 M15.3 验收 #2「归档事件仍可检索」）。

        ## 为什么不在主检索路径上

        归档库是**冷**的：一年没被碰过、权重 <0.05。每轮对话都 ATTACH 一批
        归档库去查，等于让 99% 的查询为 1% 的可能性付磁盘 IO。所以这里
        做成显式询问（`hippo recall --deep`），默认路径一个字节都不读。

        ## 为什么用 LIKE 而不是倒排

        归档库没有 kw_index（`CREATE TABLE ... AS SELECT` 会丢索引，见
        `archive_to`），而且它是"死档案"：几万行以内全表扫一遍是毫秒级，
        为此维护一套倒排不划算。真相是——**归档库的价值在于"还能找回来"，
        不在于"每次都参与排序"**。

        返回按时间倒序，每条带上 `archived_id` 和所在文件，方便接着
        `hippo restore --id`。
        """
        q = (query or "").strip()
        if not q:
            return []
        d = Path(archive_dir) if archive_dir else Path(self.db_file()).parent / "archive"
        if not d.exists():
            return []
        # 关键词占位符：用最朴素的"任一空格分词命中即算"，和归档库的无索引
        # 现实匹配。整句子串匹配在这里不可用——用户问"我搬家的事"，
        # 归档里写的是"从朝阳搬到海淀"，一个字都不重合。
        toks = [t for t in q.replace("，", " ").replace("。", " ").split() if t]
        if not toks:
            return []
        out: list[dict[str, Any]] = []
        for f in sorted(d.glob("mem-*.db")):
            alias = "arch_q"
            try:
                self.conn.execute(f"ATTACH DATABASE ? AS {alias}", (str(f),))
            except sqlite3.Error:
                continue
            try:
                exists = self.conn.execute(
                    f"SELECT name FROM {alias}.sqlite_master"
                    f" WHERE type='table' AND name='events'").fetchone()
                if not exists:
                    continue
                cond = " OR ".join(
                    ["raw LIKE ? OR summary LIKE ? OR keywords LIKE ?"] * len(toks))
                params: list[Any] = []
                for t in toks:
                    params += [f"%{t}%"] * 3
                rows = self.conn.execute(
                    f"SELECT id, event_time, raw, summary, keywords"
                    f" FROM {alias}.events WHERE {cond}"
                    f" ORDER BY event_time DESC LIMIT ?",
                    (*params, limit)).fetchall()
                for r in rows:
                    out.append({
                        "archived_id": int(r["id"]),
                        "event_time": int(r["event_time"] or 0),
                        "raw": r["raw"] or "",
                        "summary": r["summary"] or "",
                        "keywords": r["keywords"] or "",
                        "file": str(f),
                    })
            finally:
                self.conn.execute(f"DETACH DATABASE {alias}")
            if len(out) >= limit:
                break
        out.sort(key=lambda x: x["event_time"], reverse=True)
        return out[:limit]

    def db_file(self) -> str:
        """主库的磁盘路径。

        不存成实例属性：`Store(conn)` 的构造路径有很多条（测试、归档还原、
        迁移），任何一条忘了传路径都会变成 `str(None)`，而它只在写归档日志时
        才被用到——**错得很晚才暴露**。现查 `database_list` 不会有这个问题。
        """
        for r in self.conn.execute("PRAGMA database_list").fetchall():
            if r[1] == "main":
                return str(r[2] or "")
        return ""

    def page_stats(self) -> dict[str, int]:
        """页统计。`db_bytes` 两种口径的原始数据，也是 `stats --disk` 的唯一来源。

        为什么单独开一个方法而不是让 cli 自己查 PRAGMA：本项目的规矩是
        **SQL 只有 store.py 一个出口**（`test_no_direct_db_access_outside_dao`）。
        这条规矩在 CLI 上破过一次（`_print_disk` 直接查 PRAGMA），被门禁测试
        当场抓住。改代码不改测试——门禁存在的意义就是它会挡你。
        """
        pc = int(self.conn.execute("PRAGMA page_count").fetchone()[0])
        ps = int(self.conn.execute("PRAGMA page_size").fetchone()[0])
        fl = int(self.conn.execute("PRAGMA freelist_count").fetchone()[0])
        return {"pages": pc, "page_size": ps, "freelist": fl,
                "live": max(0, pc - fl) * ps, "total": pc * ps}

    def db_bytes(self, *, live: bool = True) -> int:
        """主库占用的字节数。

        `live=True` 返回**活数据**大小：(page_count - freelist_count) × page_size。
        `live=False` 返回文件大小。

        为什么默认用活数据：SQLite 删行不会缩文件，被删的页进 freelist 等着
        复用。删掉一半数据后 `os.path.getsize` 一个字节都不会少，
        "归档后主库变小 ≥20%" 这条验收会永远显示 0%——而**那不代表没删**。
        两个数都要能拿到：活数据量回答"删掉了多少"，文件大小回答
        "什么时候该 VACUUM"。
        """
        st = self.page_stats()
        # 不用 `os.path.getsize`：VACUUM 之后紧接着调它，拿到的是旧的
        # st_size（实测 432KB vs 真实 220KB），于是"归档后变小了多少"
        # 这个数会一直是 0。页数 × 页大小就是文件大小的定义
        # （SQLite 文件除 100 字节头之外全是页）。
        return st["live"] if live else st["total"]

    def vacuum(self) -> None:
        """真正把文件缩小。**不能在事务里跑**，而且会锁库几秒。

        只在归档后调用：日常每轮对话都 VACUUM 会把代理卡住，
        而归档是夜间批量操作，锁几秒没人看得见。
        """
        if self.conn.in_transaction:
            self.conn.commit()
        self.conn.execute("VACUUM")

    def backup_to(self, target: str | Path) -> Path:
        """把整个库一致快照到 target（M28.3）。

        为什么不用 `shutil.copy`：WAL 模式下直接拷文件会拷到"半个事务"，
        备份看着能用、恢复后却缺最后几轮。`VACUUM INTO` 在一个读事务里
        生成一致快照，是 SQLite 官方的在线备份方式。

        `VACUUM INTO` 不支持参数绑定，只能拼字符串；这里转义单引号，
        防止路径里的 `'` 把语句截断（Windows 用户名里带单引号很少见，
        但备份路径最终由用户给，不赌）。
        """
        target = Path(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        if self.conn.in_transaction:
            self.conn.commit()
        quoted = str(target).replace("'", "''")
        self.conn.execute(f"VACUUM INTO '{quoted}'")
        log.info("store.backup_to", extra={"fields": {"target": str(target)}})
        return target

