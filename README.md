# 盐田晒卤结晶台（27-saltbrine）

**所属领域**：其它垂类 · 盐业晒卤结晶与堆坨发运

## 主链路

纳潮池账登记 → 蒸发池卤度采集 → 卤度快照封存 → 结晶出盐分级 → 堆坨入库 → 发运扣坨余盐

## 技术栈

- FastAPI + SQLite（`SALTBRINE_DB`）
- Vue 3 CDN 多页前台（全中文）
- 单服务 Docker，端口 **13140**

## 一键起栈

```bash
cd projects/27-saltbrine
docker compose up -d --build
```

浏览器访问 `http://127.0.0.1:13125/login`

## 本地开发

```bash
pip install -r requirements.txt
set SALTBRINE_DB=data/saltbrine.db
uvicorn app:app --host 127.0.0.1 --port 13140
pytest
```

## 账号

| 账号 | 口令 | 权限 |
|------|------|------|
| salter | brine-demo | 写 |
| viewer | brine-demo | 只读 |

## 空桩

- `backend/refract_stub.py` 外置折光盐度计
- `backend/humidity_stub.py` 滩面湿度仪

未接通时禁止用缓存顶替 live 读数。

## 后端模块

`store` `identity` `mutex` `policy` `tide_flow` `evaporate_flow` `brine_seal_flow` `crystal_flow` `mound_flow` `ship_flow` `refract_stub` `humidity_stub` `chronicle` `f15_interlock`

## saltbrine-15 · 封存撤回与发运联锁（口径甲）

事故编号 `saltbrine-15`：联锁检修后铜牌未重新落款却发生半撤、发运仍扣余盐，闩回落迟未真复位。
本仓统一采用**甲写法**（不与乙的影子升正混用）：

- 封存撤回与发运扣余解析到同一张卡位 `f15-card:seal:{seal_id}`，卡位内由
  `InterlockService.evaluate` 产出唯一同源事实包（灯色/写口态/撤回许可），
  盐务规则 `BrinePolicy.assert_revoke_strategy` 拒绝无落款半撤策略。
- 撤回的正式态改口（`sb_brine_seal.status='revoked'`）、正式撤回记录与清账事务内复核
  在**同一 SQLite 事务**；任一要素缺失（铜牌姓名+工号、交接复位时刻、红章号↔发运单号同窗清账）
  即失败并整体回滚，封存正式行零改，同时落双席半撤拒条（发运席/封存席各一份，双签才 closed）。
- 争用痕 `sb_f15_card_trace.side ∈ {revoke, ship}` 区分半撤方与半扣方；
  影子撤运匣 `sb_f15_revoke_box` 仅作只读旁证，永不抬成正式扣余；
  发运页写口在红章/落款未齐时灰态失败闭合，灯色与落款状态同源、串色即红。

红测与并发复现（pytest 须先红，见红后才改）：

```bash
pytest tests/sb_f15_revoke_chain_jia.py tests/sb_f15_ship_ui_yi.py tests/sb_f15_revoke_race.py
# 起服务后：
python3 race_sb_f15_revoke_ship.py                 # incident 态：双方皆拦，退出码 0 为安全
python3 race_sb_f15_revoke_ship.py --green --rounds 3   # 合规窗口：每轮恰一方提交
```

页面：`/seal`（联锁控制台/落款/红章/拒条打印签收）、`/ship`（同源灯+灰写口+影子匣区）、
`/index`（仅联锁灯色）；`/mounds` 与 `/crystal` 本枪不改动，只作占用与旁证核销。
