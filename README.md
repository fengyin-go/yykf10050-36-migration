# 合同审查台

本地NLP模型根据合同条款段落判断风险级别与缺失条款，展示判断依据并将模糊条款交给人工复核。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/data/modules.ts              18个业务模块配置
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/base.py     共享服务骨架
│   └── app/store.py          内存数据仓库与示例数据
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 合同登记 | `contract` | 合同 | 合同编号、合同名称、签约主体 |
| 条款抽取 | `clause` | 条款 | 条款编号、条款内容、条款分类 |
| 风险模型 | `risk_model` | 风险模型 | 模型版本、训练样本、准确率值 |
| 风险评估 | `risk_result` | 风险评估 | 评估编号、条款编号、风险等级、置信度值/置信度分值 |
| 人工复核 | `review` | 人工复核 | 复核编号、原评估编号、原评估结果、复核意见 |
| 条款模板 | `template` | 条款模板 | 模板名称、条款分类、标准表述 |
| 缺失条款 | `gap` | 缺失条款 | 合同编号、缺失类型、影响程度 |
| 签约主体 | `party` | 签约主体 | 主体名称、信用等级、历史纠纷 |
| 期限管理 | `deadline` | 期限 | 期限编号、起算日期、截止日期 |
| 修订记录 | `amendment` | 修订记录 | 修订编号、修订内容、修订原因 |
| 关键词库 | `keyword` | 关键词 | 关键词、风险权重、匹配模式 |
| 训练样本 | `train_data` | 训练样本 | 样本编号、条款原文、标注结果 |
| 版本比对 | `compare` | 版本比对 | 比对编号、源版本号、目标版本 |
| 法规库 | `statute` | 法规 | 法规编号、法规名称、发布单位 |
| 纠错反馈 | `feedback` | 纠错 | 纠错编号、原预测项、正确结果 |
| 义务矩阵 | `obligation` | 义务矩阵 | 义务编号、责任主体、义务内容 |
| 违约金条款 | `penalty` | 违约金 | 条款编号、触发条件、计算方式 |
| 历史合同 | `history` | 历史合同 | 合同编号、合同摘要、履行状态 |
| 批量审核 | `batch` | 批量审核 | 批次编号、合同数量、审核进度 |
| 审核报告 | `report` | 审核报告 | 报告编号、合同编号、风险汇总 |

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。

## 置信度迁移（文本 → 可计算分值）

风险评估的置信度原来以文本保存（如 `"0.5"`），新版模型写数值。两种格式会同时被
读取，因此存储上采用“原文不动、另存分值”的表达：

| 字段 | 含义 | 兼容性 |
| --- | --- | --- |
| `置信度值` | 原始文本，**迁移永不改写** | 老列表/导出/旧版复核继续读它 |
| `置信度分值` | 可计算分值（float）；解析成功才有 | 新版阈值计算用 |
| `置信度来源` | `未知` / `原文不可解析`；仅不可用时出现 | 区分“未知”与真正的 `0` 分 |
| `分值可用性回执` | 按 `评估编号` 关联的独立记录 | 复核接口据此判断能否按阈值办理 |

- 合法旧数字文本（`"0.5"`、`"0"`）迁移前后数值可比较，`0` 是合法分值；
- 无法解析的文字（如“样例文本”）与显式未知（“未知”）保留原文，不写分值，
  也不按 0 分办理；
- 人工复核登记时记录 `原评估编号`、`原置信度文本`、`原分值`、`原分值可用`
  与 `复核依据`；确认时若回执说分值不可用则拒绝并提示，记录保持原文；
- 回执按评估编号唯一，重复回填不会产生第二条。

### 部署顺序

1. 先起数据库/服务给所有评估补回执（`ensure_bootstrapped`），此时旧复核已可继续；
2. 再分批回填分值（启动时自动执行）。
   - `CONFIDENCE_BACKFILL_ON_STARTUP=0` 可改为手工控制；
   - `CONFIDENCE_BOOTSTRAP=0` 可跳过启动补回执（不建议，影响回填期间复核）；
3. 可随时查看/续跑：

```bash
cd backend
python -m app.migrate_confidence --status      # 迁移状态、失败数、最后错误
python -m app.migrate_confidence --batch 10    # 分批回填（幂等）
python -m app.migrate_confidence --origin OLD-05  # 回查原文本/原分值/签字依据
```

接口：`GET /api/migrations/confidence`、`POST /api/migrations/confidence/backfill`、
`GET /api/migrations/confidence/origin/{评估编号}`、`GET /api/confidence_receipts/{评估编号}`。

中断/失败后重跑是安全的：每批单独提交，已迁移记录保留首次原值与签字依据，
回填期间新登记的评估由登记流程直接写好分值并生成回执。
