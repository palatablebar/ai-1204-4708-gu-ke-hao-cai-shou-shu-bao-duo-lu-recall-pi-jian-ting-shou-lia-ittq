> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# 骨科耗材手术包多路召回与批件停售联动引擎

面向医院手术室高值骨科植入物申领场景的纯 Python 3.11 标准库召回与合规履约引擎。系统接收手术室耗材申请单，完成术式解剖部位解析、词法 BM25 与临床向量双路召回、药监器械注册证与应急停售令优先级裁决、中心库房灭菌批号效期与规格偏差过滤、异构分数 RRF/分位数融合及温度缩放校准、主副厂商配额最大余额法精确守恒分配，并输出可追溯的合规核验与停售拦截台账。

## 核心架构

- **M1 `procedure_tagger`**：骨科手术名称、解剖部位、侧别、内植物材质与尺寸规格抽取，构造标准化查询词元与 8 维临床特征向量，同时识别非骨科域外术式风险。
- **M2 `catalog_recall`**：基于手术包目录构建 Okapi BM25 倒排索引与 8 维归一化临床适配向量库，提供词法与向量双路召回。
- **M3 `license_sentinel`**：基于 SQLite WAL 管理药监器械注册证与多级别停售/召回/冻结规则，执行规则顺序无关的显式优先级裁决，并通过版本号乐观锁防止陈旧提交覆盖。
- **M4 `sterile_stock`**：联动注册证裁决与消毒供应中心灭菌批号台账，执行过期、近效期、隔离与零库存硬过滤；以 `(解剖部位, 术式族, 材质)` 桶键维护跨品类物理隔离的规格基线，采用 Welford 在线算法完成大偏移量与零方差安全的规格偏差归一化，并对毫米规格偏差执行软/硬两级裁决（小样本只降级不误杀、超硬公差批号硬放行门拦截、软偏差下调精排序）。
- **M5 `rank_harmonizer`**：通过 RRF 与分位数归一化融合异构 BM25 与余弦相似度分数，采用后处理温度缩放降低期望校准误差（ECE），并对未知或非骨科术式触发显式 OOD 拒识。
- **M6 `quota_selector`**：采用最大余额法（Hamilton Method）在库存容量约束下完成主副厂商整数配额精确守恒分配，并维护按注册证与库存摘要分桶的召回缓存，停售变更时自动作废旧缓存并重算。
- **M7 `compliance_log`**：归档手术耗材资质核验回执与停售拦截归因，对全停售空命中及空相关集场景提供防除零崩溃的安全检索评测指标与台账对账汇总。

## 运行方式

仅依赖 Python 3.11 标准库，无需安装任何第三方依赖包。

### 1. 运行全量单元测试

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py" -v
```

### 2. CLI 子命令

```bash
# 标准术式召回、缓存命中与应急停售联动演示
PYTHONPATH=src python3 -m ortho_kit_recall.cli demo

# 脏数据与降级场景（OOD 未知术式、全停售、灭菌过期、大偏移量与空相关集）
PYTHONPATH=src python3 -m ortho_kit_recall.cli degraded

# 单条手术室申请单召回
PYTHONPATH=src python3 -m ortho_kit_recall.cli recall \
  --procedure "右侧股骨颈骨折初次生物型全髋关节置换术 THA 钛合金柄 52mm" \
  --demand-qty 5 --top-k 3

# 发布应急停售规则（自动推进策略版本并作废旧缓存）
PYTHONPATH=src python3 -m ortho_kit_recall.cli suspend \
  --rule-id RULE-EMERG-01 --scope-type KIT --target-id KIT-HIP-TI-01 \
  --priority 100 --reason "药监局应急抽检停售"

# 查看合规回执与对账汇总
PYTHONPATH=src python3 -m ortho_kit_recall.cli audit --limit 20
```

### 3. 启动 HTTP API 服务

```bash
PYTHONPATH=src python3 -m ortho_kit_recall.server --host 127.0.0.1 --port 8000
```

或使用 Docker Compose 启动（容器内监听 8000，宿主机映射 18208）：

```bash
docker compose up --build
curl http://127.0.0.1:18208/healthz
curl http://127.0.0.1:18208/routes
```

## 文档索引

- 接口契约与 SQLite WAL 状态模型：[docs/SPEC.md](docs/SPEC.md)
- 模块边界、依赖拓扑与工程陷阱登记：[docs/DEPTH.md](docs/DEPTH.md)
