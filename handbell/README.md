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
- 排练页可不等待回复连续操作：敲钟、止音、进拍先在本地排队并即时预显
  下一拍，未入账的动作在此页标明；网络恢复后整队积压按点击顺序
  **一次请求**补交（`POST /api/scores/<id>/batch`）。服务逐笔按**原拍号**
  入账，止音仍按该动作所在拍区分提前/到期，到期动作核对齐了才允许进拍。
- 补交批次与单笔动作都按动作编号幂等：已入账但丢了回包的动作，重送
  （包括服务重启后的重送）只认回原结果，不会重复写记录或多走一拍。
  未入账的动作若与正式拍号或分谱版本对不上、或排练已暂停，则从该笔起
  停止入账，之前已入账的原样保留；网页随即回到正式进度并列出未入账项。
- 原有单笔接口（`strike` / `stop` / `advance`）照常可用；暂停拍上的提前止音
  与走拍走单笔接口。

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
  - `POST /api/scores/<id>/batch` 一次性补交积压动作。body：
    `{"batch_id": "...", "actions": [{"action_id": "...", "type":
    "strike|stop|advance", "beat": N, "note_id": N?, "version": N?}, ...]}`。
    同一 `batch_id` 重送返回原结果（`replayed: true`）；逐笔按 `action_id`
    去重；遇拍号/版本不符或暂停即 `stopped`，`unprocessed` 列出未入账项。
  - `POST /api/scores/<id>/members/<mid>/exit` 退场并立即重排
  - `POST /api/scores/<id>/rebuild` 暂停态下重新求解

## 测试

```bash
python -I tests/test_solver.py   # 求解器约束单测（16 项）
python -I tests/test_app.py      # HTTP 端到端流程（101 项断言）
```

端到端覆盖：限值校验、无解首发、按拍核对与进拍拦截、**长音未止时退场**、
无解暂停 + 暂停拍提前止音、调整人手后重排成功、**旧谱敲钟确认拒收且历史
动作保留**，直到全曲完成。另覆盖离线补交：单请求入账多拍动作、同一批次
重送（含模拟服务重启）不重复写不多走拍、换批次重打包按动作编号去重、
拍号/分谱版本不符或暂停时自该笔起停止且已入账记录保留、提前/到期止音
按原拍号判定、进拍前到期动作核对齐，以及原单笔接口照常可用。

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
