# yangyang-cooperative-contract-evidence

供应合同权限检索与条款对比。服务接收合作社供应合同条款相关操作，输出可按合同权限回收的条款对比引用。业务规则、数据对象及变化见 [业务说明](DOMAIN.md)。

## 本地运行

```sh
python3 --version
python3 -m unittest
python3 -m service actions
python3 -m service --db state/demo.sqlite3 demo
python3 -m service --db state/demo.sqlite3 audit
python3 -m service --db state/demo.sqlite3 serve
```

使用 Python 3.11.2。CLI、HTTP 服务和测试仅依赖标准库。已有 pytest 的环境可直接执行 `pytest -q`。

## 关键词付款条款检索

采购按关键词检索付款条款，命中不同关键词越多排序越靠前。合同新版本按章节清单分批入库，收齐前旧版照常可搜，收齐后整份合同在一个事务内切换；发布方撤回章节对新旧版本立即生效，只有撤回后针对某版本的明确恢复才能再现；索引可中断续跑，晚到记录不会复活已撤章节；每次回读都按坐席当前可见范围匹配排序并标注版本与出处。动作、数据模型与不变量见 [合同关键词检索说明](docs/CONTRACT_SEARCH.md)，可运行完整叙事场景：

```sh
python3 -m service --db state/contract-search.sqlite3 demo \
  --scenario fixtures/contract-search-demo.json
```

核心动作：`grant-desk`、`register-contract-edition`、`ingest-contract-chapters`、`run-chapter-index`、`activate-contract-edition`、`withdraw-contract-chapter`、`restore-contract-chapter`、`search-payment-terms`、`explain-payment-search`（另有 `keyword-search`、`withdraw-chapter`、`resume-chapter-index` 等别名，`python3 -m service actions` 查看全部）。

## 容器

```sh
docker compose up -d --build --wait
docker compose exec api python3 -m service demo
docker compose exec api python3 -m service audit
docker compose down
```

Compose 默认绑定本机端口 19512，命名卷保留数据库。查看 [HTTP 接口](docs/API.md)、[运维说明](docs/OPERATIONS.md)与[业务演示](docs/SCENARIO.md)。
