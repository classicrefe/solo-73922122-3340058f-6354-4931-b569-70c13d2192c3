# 双面编号卡放行系统

印房裁切双面编号卡之前的逐格校验、整单放行、追回与补印服务。FastAPI 接口，
状态落 SQLite，Docker Compose 启动。交互文档在 `/docs`。

## 启动

```bash
docker compose up --build
# 打开 http://localhost:8000/docs
```

数据卷 `card-data` 挂在容器 `/data/cards.db`。本地不用 Docker 时：

```bash
python3 -m pip install -r requirements.txt
CARD_DB_PATH=./data/cards.db python3 -m uvicorn app.main:app --reload
```

## 业务约定

### 格号

矩阵按裁切后的纸面行列编号 `R<行>C<列>`（1 基，如 `R1C2`）。格号指纸张上的
位置，不指号码；因此更正号码矩阵后格号不变，在外卡的格号也始终可追溯。

### 两面与翻向

- `front_matrix`：正面朝上时录得的号码矩阵。
- `back_matrix`：背面朝上时录得的号码矩阵。
- 把背面按核定翻向对齐到正面：
  - `left_right`（左右翻）：背面每一行左右镜像，`back[r][c]` 对齐 `front[r][cols-1-c]`；
  - `top_bottom`（上下翻）：背面上下镜像，`back[r][c]` 对齐 `front[rows-1-r][c]`。
- `undecided`（翻向未定）：只有**两种翻法都**把同一个号码对到该格时，该格才可放行。

`back` 字段在翻向未定时返回两种翻法下的两个背面号码，已核定时返回单个号码。

### 整单放行

`POST /papers/{paper_no}/orders`，传入纸号与格号列表，返回单号 `SO-…`。满足
下列任一条件即整单退回（HTTP 409，单号 `RJ-…`），一张卡也不放：

1. 单内有格号两面不同号（翻向未定时两种翻法未同时证实同号）；
2. 单内不同格出现重号；
3. 同号卡仍在外（在外卡的放行号码仍等于该格号码）；
4. 格号越界/格式错误，或单内格号重复，或指定序号冲突。

退单同样落库，可通过 `GET /orders/{order_no}` 追踪全部 blocker。

### 更正与追回

`PUT /papers/{paper_no}/matrices` 或 `PUT /papers/{paper_no}/flip` 之后，逐张
检查仍在外的卡：若按新矩阵+新翻向已**无法证实**该实体卡两面仍是原放行号码
（正面号码或对齐后的背面号码变了），该卡进入追回清单，记录**原单号 + 格号 +
原放行两面号码 + 原因**。

- 追回项不会因之后的更正（哪怕改回原样）自动关闭，只能凭原单号+格号确认销毁。
- 若该卡此前已被销毁，更正不会让它重新变成追回项。

### 确认销毁

`POST /papers/{paper_no}/destructions`，body 为
`{"original_order_no": "...", "original_cell": "R1C1"}`。

- 原单必须存在且属于该纸号，格号必须在原单内，且该单该格确实有放行的实体卡；
- 已销毁的卡不能重复确认（409 `already_destroyed`）；
- 成功返回实体卡序号、事件序号，并说明是否同时关闭了追回项。

### 同号补印

`POST /papers/{paper_no}/reprints`，同样凭原单号+格号。前置条件：

1. 该格的原卡已确认销毁；
2. 当前矩阵/翻向下该格两面同号；
3. 纸号下没有其他仍在外且号码相同的卡；
4. 该原单该格未补印过。

成功返回新单号 `RP-…`、补印卡序号，并登记原卡到补印卡的对应关系。

### 并发顺序

所有变更接口（更正、确认销毁、放行/补印）在同一 `BEGIN IMMEDIATE` 事务内完成
读写；SQLite 写锁使它们严格串行，`events.seq` 自增即落库顺序。因此并发的更正
与放行结果总可解释为某个串行顺序：要么放行先落库（随后被更正追回），要么更正
先落库（放行看到新矩阵而被退回或按新号码放行）。

## 主要接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/papers` | 录入纸号 + 正/背矩阵 + 翻向（默认 `undecided`） |
| GET | `/papers` / `/papers/{paper_no}` | 纸号现状 |
| GET | `/papers/{paper_no}/status` | 可放行格、逐格判定、须追回列表（原单+格号） |
| GET | `/papers/{paper_no}/cells/{cell}` | 单格判定 |
| PUT | `/papers/{paper_no}/matrices` | 更正矩阵，触发追回评估 |
| PUT | `/papers/{paper_no}/flip` | 更正翻向，触发追回评估 |
| POST | `/papers/{paper_no}/orders` | 整单放行 |
| GET | `/papers/{paper_no}/orders` / `/orders/{order_no}` | 单号查询 |
| POST | `/papers/{paper_no}/destructions` | 凭原单号+格号确认销毁 |
| POST | `/papers/{paper_no}/reprints` | 销毁后放行同号补印件 |
| GET | `/papers/{paper_no}/retractions?status=outstanding\|destroyed` | 追回清单 |
| GET | `/papers/{paper_no}/events` | 落库顺序事件流 |
| GET | `/health` | 健康检查 |

错误统一为 `{"detail": {"error": "<code>", "message": "...", ...}}`。

## 在 /docs 走一遍追回与补印

1. `POST /papers`
   ```json
   {"paper_no": "DEMO",
    "front_matrix": [["101","102"],["103","104"]],
    "back_matrix":  [["102","101"],["104","103"]],
    "flip": "left_right"}
   ```
   `GET /papers/DEMO/status` 显示四格全部可放行。
2. `POST /papers/DEMO/orders` 传 `{"cells": ["R1C1","R1C2"]}`，记下返回的 `SO-…`。
3. `PUT /papers/DEMO/matrices` 把 `R1C1` 改为 `900`（背面按左右翻同步改）：
   ```json
   {"front_matrix": [["900","102"],["103","104"]],
    "back_matrix":  [["102","900"],["104","103"]]}
   ```
   `GET /papers/DEMO/status` 的 `retractions` 出现
   `original_order_no=SO-…, cell=R1C1`，且 `R1C1` 重新出现在可放行格中。
4. 直接 `POST /papers/DEMO/reprints`（原单号 + `R1C1`）→ 409
   `destruction_not_confirmed`。
5. `POST /papers/DEMO/destructions` 传同样的原单号 + 格号 → 200，`retraction_closed=true`。
6. 再 `POST /papers/DEMO/reprints` → 201，得到 `RP-…` 单号与补印卡序号。

## 测试

```bash
python3 -m pytest tests/ -q
```

- `tests/test_release.py`：翻向几何、翻向未定的双翻法规则、逐格判定、整单退回条件。
- `tests/test_retraction.py`：更正触发追回、改回不自动关闭、销毁凭原单+格号、
  补印前置条件。
- `tests/test_concurrency.py`：并发放行/销毁/更正的可串行化结果。
