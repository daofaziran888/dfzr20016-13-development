# 客服意图自动分拣台

客服人员将用户咨询文本输入分拣台，系统基于本地规则匹配和文本相似度计算自动预测意图分类，低置信度转人工复核，复核结果回流参与下一次匹配优化。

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
| 咨询登记 | `inquiry` | 咨询记录 | 用户编号、咨询内容、咨询渠道 |
| 意图预测 | `intent_predict` | 预测结果 | 原始咨询、预测分类、置信度分数 |
| 人工复核 | `human_review` | 复核记录 | 原预测分类、人工判定、修正原因 |
| 意图分类 | `category` | 意图类别 | 类别名称、关键词集、优先级 |
| 关键词库 | `keyword_lib` | 关键词 | 关键词、所属类别、匹配权重 |
| 相似案例 | `similar_case` | 历史案例 | 参考咨询、参考分类、相似度分值 |
| 用户反馈 | `feedback` | 反馈记录 | 关联咨询、反馈类型、反馈日期 |
| 转接路由 | `routing` | 路由规则 | 意图类别、目标坐席、转接条件 |
| 模型统计 | `model_stats` | 统计指标 | 统计日期、总预测量、准确率 |
| 批量导入 | `batch_load` | 导入批次 | 数据来源、导入数量、导入日期 |
| 坐席管理 | `agent` | 坐席信息 | 坐席姓名、技能组、在线状态 |
| 升级报送 | `escalation` | 升级记录 | 咨询编号、升级原因、当前处理 |
| 应答模板 | `template_reply` | 话术模板 | 模板名称、适用类别、话术内容 |
| 响应时效 | `sla` | 时效记录 | 咨询编号、首次响应、解决时长 |
| 质检抽样 | `quality` | 质检记录 | 被检咨询、质检标准、抽检评分 |
| 知识条目 | `knowledge` | 知识库 | 条目标题、所属分类、内容摘要 |
| 标注工具 | `label_tool` | 标注数据 | 原始文本、标注类别、标注人员 |
| 阈值配置 | `threshold` | 配置参数 | 参数名称、当前阈值、生效时间 |

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。

## 工作台使用

分类器在本机用带标签的反馈样本构建 TF-IDF 向量，按余弦相似度寻找邻近样本。样本不足或类别分数接近时转人工复核，复核记录会进入后续预测。无需模型密钥。

## 漏审抽检凭据（跨模块特性）

模型统计提供「漏审样本抽查视图」，把 `intent_predict` 中状态为**已确认**、具备可复算依据（稳定编号 + 原始咨询/预测分类）且**尚无有办理依据的人工结论覆盖**的预测列为候选；草稿/待确认/已撤回预测不进入候选且状态不被改写。同一预测按业务编号（如 `P12`）或主键归并，候选中最多一项；同一咨询的多条复核旧记录只按实际已确认、有人工判定的复核覆盖计算。

- 领域服务：`backend/app/services/missed_audit.py`（`MissedAuditService`），凭据持久化在统一仓库的 `missed_audit_credential` 模块键下，状态流转为 `待领取 → 已领取/办理中 → 已完成/已终止`。
- 主管按登记日期挑选候选并发起凭据时，会冻结「选中时漏审条件快照」；同一预测存在进行中凭据时重复发起只复用原凭据，统计重算/候选刷新均为只读，不会反复创建。
- 质检凭凭据办理：`核对晚到复核` 按预测编号/关联字段/同一咨询编号/咨询原文/备注中的 INQU 编号多策略核对晚到复核是否属于同一预测；确认已被同预测复核覆盖时建议并可**终止**（必须填写原因并留存覆盖依据），否则登记质检记录后**完成**抽查；快照可随时还原选中那一刻的漏审条件。
- 接口同时挂在 `/api/missed-audit/*` 与 `/api/feature/missed-audit/*`（候选：`GET .../candidates?date=YYYY-MM-DD`；凭据：`GET/POST .../credentials`；动作：`.../credentials/{id}/claim|verify|reconstruct|complete|terminate`），并在统一资源路由下以 `missed_audit` / `missed_audit_credential` / `missed_sampling` 为模块 key 暴露列表、登记与中文动作。
- 前端入口：侧边导航「漏审抽检」（`/missed-audit`，`frontend/src/views/MissedAuditView.vue`）。
- 场景化回归测试：`backend/tests/test_missed_audit_feature.py`（P12 选中、晚到同意复核、多次复核旧记录归并、幂等、快照还原、完成/终止与 HTTP 全链路）。
