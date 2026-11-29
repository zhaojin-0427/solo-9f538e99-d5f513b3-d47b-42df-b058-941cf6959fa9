# 手钟排练台（Handbell Rehearsal Desk）

少一名队员也能继续排练的 Flask + SQLite 手钟排练系统：录入曲谱与队员可奏钟，
自动排出左右手分谱；领队在网页按拍核对敲钟与止音；队员退场后自动重排，
无解时暂停敲新音并保留对已响钟的提前止音能力。

## 规则实现

- 每只钟同一时间只能由一只手使用：同钟音符时段必须互不重叠。
- 响钟必须由敲响它的同一只手（同一队员的左/右手）止音；已敲响的音符在
  任何重排中都固定在原手，不参与改派。
- 一只手换到**不同的钟**前必须空出一整拍（下一只钟的敲响拍 ≥ 上一只钟
  止音拍 + 2）；同一只钟再敲只需时段不重叠，不要求空拍。
- 每名队员有左、右两只手；队员在一拍结束时报退场，退场后不接新音符，
  只负责把自己已敲响的钟止音。
- 重排时未敲音符保留原拍号，按发谱时的响钟/止音记录重新求解；
  能全部奏完才发新谱（版本号 +1），并以**改派音符数最少**为优化目标
  （分支限界回溯，同解时按队员位次和左右手做确定性择优）。
- 无解时曲谱进入 `paused`：停止敲新音；领队仍可走暂停拍，对已响的钟
  登记提前止音（`early_stop`）。释放出人手或调整可奏钟后可重新排谱。
- 旧谱对已改派音符的敲钟确认一律拒收（HTTP 409，按分谱版本号校验）；
  已核对动作原样写入 `confirm_log`，重排不会删除或改写。
- 分谱按“手”只列出音符片段（钟号 + 敲响拍→止音拍），长休止只显示
  “⋯休 N 拍⋯”，不逐拍展开。

## 数据限额

- 每份曲谱最多 **32 个音符**（钟号、敲响拍、止音拍均为正整数，止音拍不早于敲响拍）。
- 每队最多 **6 名队员**，钟号范围 1–32。

## 启动方式

### Docker Compose（推荐）

```bash
docker compose up -d --build
# 打开 http://localhost:5000
```

SQLite 数据保存在命名卷 `handbell-data`（容器内 `/data/handbell.sqlite3`），
容器重建不丢数据。健康检查访问 `/`。

### 本地直接运行

```bash
python -m venv .venv
. .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
HANDBELL_DB=./handbell.sqlite3 flask --app wsgi:app run
# 或 gunicorn --bind 0.0.0.0:5000 wsgi:app
```

## 页面与接口

- `GET /`：曲谱列表，可新建或一键载入示例曲。
- `GET /scores/<id>`：录入（草稿态）/ 排练核对页（发谱后），单页应用，
  全部操作经下方 JSON API 完成。
- 主要 API（均返回 JSON，错误为 `{"ok": false, "error": ...}`）：
  - `POST /api/scores`、`POST /api/scores/demo`、`GET/DELETE /api/scores/<id>`
  - `POST /api/scores/<id>/members`、`PUT /api/members/<id>/bells`、
    `DELETE /api/members/<id>`
  - `POST /api/scores/<id>/notes`、`PUT/DELETE /api/notes/<id>`
  - `POST /api/scores/<id>/issue` 首发谱；无解时保持草稿并返回原因
  - `POST /api/notes/<id>/strike`（body 带 `version`，旧版本 409 拒收）、
    `POST /api/notes/<id>/stop`（早于计划止音拍记为提前止音）
  - `POST /api/scores/<id>/advance` 结束本拍；有到期未核对的敲/止动作时 409
  - `POST /api/scores/<id>/members/<mid>/exit` 退场并立即重排
  - `POST /api/scores/<id>/rebuild` 暂停态下重新求解

## 测试

```bash
python -I tests/test_solver.py   # 求解器约束单测（16 项）
python -I tests/test_app.py      # HTTP 端到端流程（58 项断言）
```

端到端覆盖：限值校验、无解首发、按拍核对与进拍拦截、**长音未止时退场**、
无解暂停 + 暂停拍提前止音、调整人手后重排成功、**旧谱敲钟确认拒收且历史
动作保留**，直到全曲完成。

## 目录结构

```
handbell/
├── app/
│   ├── __init__.py     # Flask 工厂与 HTTP 路由
│   ├── db.py           # SQLite 连接与建表脚本
│   ├── repo.py         # 数据访问（全部 SQL 集中于此）
│   ├── service.py      # 发谱/核对/退场/重排业务编排
│   ├── solver.py       # 约束求解（分支限界，最小改派）
│   └── templates/      # 列表页与排练页
├── tests/              # 无第三方依赖的测试脚本
├── wsgi.py             # gunicorn 入口
├── Dockerfile
├── docker-compose.yml
└── requirements.txt
```
