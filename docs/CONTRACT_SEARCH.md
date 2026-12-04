# 关键词付款条款检索与合同版本切换

采购按关键词检索付款条款。本能力在既有 SQLite 动作服务上新增两个领域模块：

| 模块 | 职责 |
| --- | --- |
| `service/domain/contract_editions.py` | 合同版本登记、章节清单（manifest）、分批入库、可续跑索引、整份合同一次性切换、章节撤回/恢复事件台账 |
| `service/domain/keyword_search.py` | 坐席权限解析、关键词归一与匹配、按命中词数排序、结果版本与出处标注、检索诊断 |

所有动作与既有动作一样经 `POST /v1/actions/{action}` 或 CLI 子命令调用，
输入校验、审计、事务与错误码约定不变（400 格式错误、403 权限、404 不存在、
409 状态冲突、422 参数非法、503 数据库忙）。

## 业务不变量

1. **关键词排序**：每个关键词按 NFKD/case-fold/空白归一后，作为子串在章节
   标题与正文的归一化索引文本中匹配。结果只含至少命中一个关键词的章节，
   主键为**不同命中关键词数 `match_count` 降序**；同数时按
   `contract`、`chapter` 稳定排序。响应同时给出 `matched_keywords`、
   `match_total`（出现次数）、`rank` 与 `snippet`。
2. **新版分批入库、收齐前旧版照常可搜**：新版本先 `register-contract-edition`
   登记必须收齐的章节 id 清单；`ingest-contract-chapters` 分批写入。
   合同头 `contract_head.active_edition` 在切换前始终指向旧版本，检索只读
   当前活动版本，因此未收齐期间旧版结果不受影响。
3. **收齐后整份合同一次性切换**：`activate-contract-edition` 校验清单全部
   入库、把该版本索引追平，然后在**同一个写事务**内把旧版本置为
   `superseded`、新版本置为 `active` 并推进 `contract_head.generation`。
   读者要么看到整份旧合同，要么看到整份新合同，不会出现跨版本拼接。
4. **章节撤回对新旧两版立即生效**：`withdraw-contract-chapter` 写入一条
   全局 `withdraw` 事件（键为 `(contract, chapter)`，不区分版本）。
   检索在每次回读时实时连接事件台账，因此撤回无需重建索引即对当前活动
   版本立即生效；之后切换到的新版本同样查不到该章节。
5. **只有撤回后明确恢复的版本才能再现**：`restore-contract-chapter` 必须
   指定 `edition`，且该版本确实包含该章节、且此前存在撤回事件。可见性
   判定为：无撤回事件则可见；否则该版本最新 `restore` 事件序号必须大于
   该章节最新 `withdraw` 事件序号。撤回前存在的旧版本、以及未被显式恢复
   的新版本，即使索引里有记录也永不出现；再次撤回会使既有恢复失效。
6. **索引中断续跑、晚到记录不能复活已撤章节**：索引投影表 `chapter_index`
   由 `run-chapter-index` 按 `ingest_seq` 顺序处理脏行（`indexed_digest`
   标记即持久检查点），每次最多处理 `limit` 行并提交；中断后再次调用即从
   剩余脏行继续，重启进程也不丢进度。晚到/补正记录只更新规范表并把投影
   标记为脏；检索的撤回/恢复谓词在读取时执行，所以索引是否已重建都不会
   让已撤章节回到结果中。
7. **每次回读按坐席可见范围匹配排序并标明版本出处**：检索先调用
   `buyer_access.effective(desk, at)` 解析当前有效授权（含 allow/deny、
   过期与冻结），无有效授权返回 403；章节带 `audience`，只有授权观众组
   命中的章节参与匹配与排序。每条结果平铺 `version/edition` 与
   `source`/`provenance`（合同、合同标题、版本、章节、章节标题、观众组、
   批次、入库序号）。权限或撤回状态变化后下一次检索立即反映，不做快照缓存。

## 动作目录

| 动作（含别名） | 输入要点 | 说明 |
| --- | --- | --- |
| `grant-desk` | 既有 | 先给坐席授予观众组，如 `allow:["procurement"]` |
| `register-contract-edition`（`register-contract-version`） | `contract`,`edition`,`caption`,`chapters:[id…]`,`at?` | 版本号必须等于该合同下一序号；清单 1–64 个唯一 id |
| `ingest-contract-chapters`（`ingest-chapter-batch`） | `contract`,`edition`,`chapters:[{chapter,title,audience,text}]`,`batch_id?`,`at?` | 每批 1–32 章；章节必须在登记清单内；活动/已替代版本拒收 |
| `run-chapter-index`（`resume-chapter-index`） | `limit?`(1–500, 默认 64),`contract?`,`edition?`,`at?` | 处理脏索引行，返回 `processed/remaining/checkpoint_seq` |
| `chapter-index-status` | `contract?` | 各版本 `stored/indexed/pending` 与 `pending_total` |
| `contract-edition-status` | `contract?` | 合同头、各版本状态、清单、缺失章节、索引进度 |
| `activate-contract-edition`（`activate-contract-version`、`switch-contract-edition`） | `contract`,`edition`,`at?` | 收齐+索引追平后事务内原子切换；重复激活返回 `switched:false` |
| `withdraw-contract-chapter`（`withdraw-chapter`） | `contract`,`chapter`,`at?`,`reason?` | 全局章节撤回，返回 `event_seq` |
| `restore-contract-chapter`（`restore-chapter`） | `contract`,`chapter`,`edition`,`at?`,`reason?` | 针对指定版本的撤回后恢复 |
| `search-payment-terms`（`search-payment-clauses`、`keyword-search`、`find-payment-terms`） | `desk`,`at`,`keywords:[…]` 或 `query`，`contracts?`,`limit?`,`offset?` | 按命中词数排序的可见条款结果 |
| `explain-payment-search` | 同检索 | 每合同的索引数、观众隐藏数、撤回隐藏数、命中数诊断 |

## 检索响应示例

```json
{
  "desk": "buyer",
  "policy_revision": 1,
  "audiences": ["procurement"],
  "at": 600000,
  "keywords": ["付款", "账期", "违约金"],
  "total": 1,
  "offset": 0,
  "limit": 20,
  "returned": 1,
  "results": [
    {
      "rank": 1,
      "contract": "orchard-c01",
      "contract_caption": "Orchard 合作社 2026 供应合同",
      "version": 1,
      "edition": 1,
      "chapter": "pay-b",
      "chapter_title": "账期与违约金",
      "audience": "procurement",
      "text": "付款账期为验收合格后30天；逾期付款按日万分之五支付违约金。",
      "match_count": 3,
      "matched_count": 3,
      "match_total": 4,
      "matched_keywords": ["付款", "账期", "违约金"],
      "snippet": "付款账期为验收合格后30天；逾期付款按日万分之五支付违约金。",
      "source": {"contract": "orchard-c01", "version": 1, "edition": 1,
                 "chapter": "pay-b", "chapter_title": "账期与违约金",
                 "audience": "procurement", "batch_id": "demo-v1-batch-1",
                 "ingest_seq": 2},
      "provenance": {"…": "与 source 相同"}
    }
  ]
}
```

## 端到端演示

```sh
python3 -m service --db state/contract-search.sqlite3 demo \
  --scenario fixtures/contract-search-demo.json
```

该场景共 19 步，依次演示：授权 → 登记 v1 清单 → 两批入库 →
索引分批中断/续跑 → 切换 v1 → 关键词排序 → 登记并入库 v2 →
撤回 `pay-b`（旧版立即消失）→ 切换 v2（仍消失）→ 针对 v2 明确恢复
（重新出现并排在首位）→ 索引状态为零待办 → 对从未撤回章节恢复返回 409。

自动化覆盖见 `tests/test_contract_search.py`、
`tests/test_contract_search_http.py`、`tests/test_contract_search_cli.py`。
