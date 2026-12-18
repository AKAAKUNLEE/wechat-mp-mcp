# AI 羊毛日报 · 每日自动出稿工作流

> **老规矩（0.2.0 固化）**：所有微信任务默认以草稿箱为终点——建草稿 + `mp_list_drafts` 回查确认即止，
> 不发表、不群发、不扫码；`mp_publish` / `mp_schedule` / `--publish` 仅在用户明确要求时使用。
> 同日改稿先建新稿并回查，再删旧稿；不确定的活动进「待核实」。
> 完整规则见 MCP 工具 `mp_rules` 或 `python -m wechat_mp_mcp rules`（源码 `wechat_mp_mcp/rules.py`）。
>
> 目标：每天早上自动生成一篇「今天还能领的 AI 福利」正刊 + 一篇纯贴图稿，
> 排版带投票 / 答题 / 打卡 / 评论区引导，双稿一起进公众号草稿箱（默认不发表）。
>
> 本账号是**未认证个人订阅号**（`freepublish` 返回 48001、API 群发撞 48021），
> 非群发通道里唯一能真正发表的是「后台 UI 点发表」——这一步必须有人守着浏览器，见第 5 节。
> 本工具**不做群发**：通道白名单只有 `draft / freepublish / ui`，`mass` 在入口处即被拒。

---

## 1. 时间线与两个计划任务

| 时间 | 任务名 | 做什么 | 是否联网 |
|---|---|---|---|
| 06:00 | `WeChatMP-Daily-Generate` | 多来源抓线索 → 交叉核对写回福利库 → 读库选题去重 → 逐条在线核实 → 生成正刊 HTML + 贴图长图 PNG + meta.json | 是（抓 feed + 活动页） |
| 07:00 | `WeChatMP-Daily-Publish` | 复用 06:00 的产物 → 建两条草稿 → 按 `--channel` 走非群发发布（默认 `draft`） | 是 |

> 06:00 的联网分两段：先从 7 个媒体源抓线索（只产候选），再逐条打开候选/库条目的官方活动页取证。
> 抓取失败或页面无证据的条目一律降级为「待核实」，不会因为断网而误判成失效。
>
> 07:00 任务默认 `--channel draft`，即**只落草稿箱、不点发表**；要真的发出去得显式改成
> `--channel ui`（或 `freepublish` / `auto`）。本工具不提供群发通道。

- 06:00 没跑成（关机/睡眠/失败）时，07:00 这一趟会顺着把出稿和建草稿一起补上，不会空跑。
  这是靠状态文件实现的：每一步成功就落盘，重跑只补没成功的那几步（幂等）。
- 两个任务都由 `Service._task_xml` 生成 XML 再 `schtasks /Create /TN ... /XML`，避免 `/TR` 引号被吞。
- `<Command>` 直接写 `python.exe` 全路径、`<Arguments>` 放 `-c "..."` 脚本串，**不套 `cmd.exe`**：
  本机 python 在 `D:\Program Files\...`，经 `cmd.exe` 时空格会把命令撕成 `'D:\Program' 不是内部或外部命令`（实测复现）。
  这段逻辑在 `daily._task_exe_args()`，`tests/test_schedule.py` 盯着不许改回去。
- 任务设置：`StartWhenAvailable`（错过可补跑）、`MultipleInstancesPolicy=IgnoreNew`、`ExecutionTimeLimit=PT30M`。

### 注册 / 查看 / 删除

```bash
cd "<项目路径>/wechat-mp-mcp"

# 注册（06:00 出稿、07:00 发布），--scan-wait 留给扫码的秒数
python -m wechat_mp_mcp schedule-daily --scan-wait 300

# 预演，不真的建任务
python -m wechat_mp_mcp schedule-daily --dry-run

# 确认下次运行时间
schtasks /Query /TN "WeChatMP-Daily-Generate" /V /FO LIST
schtasks /Query /TN "WeChatMP-Daily-Publish"  /V /FO LIST

# 立即手动触发一次（调试用）
schtasks /Run /TN "WeChatMP-Daily-Generate"

# 删除
python -m wechat_mp_mcp unschedule-daily
```

> ⚠️ `schtasks.exe` 被本机 Security Center 的「命令安全 → 程序黑名单」拦截时，
> 注册会报 `PermissionError: [WinError 5] 拒绝访问`。处理：安全中心里把 `schtasks.exe` 移出黑名单，
> 或者管理员身份在终端里执行上面 `schedule-daily` 那条命令。
>
> 拦的是 `schtasks.exe` 本身，不是权限问题——所以在**你自己开的普通终端**里跑同样会被拦，
> 必须先在安全中心放行（放行前 `schedule-daily --dry-run` 仍可用来检查任务命令与工作目录）。

---

## 2. 内容生成（06:00）

**唯一数据源**：`知识库/行业/2026-12/自动化/福利库.csv`

| 列 | 说明 |
|---|---|
| 序号 | 去重主键，必须唯一 |
| 标题 / 优惠内容 / 参与平台 / 领取步骤 / 有效期 | 正文素材；`领取步骤` 用 `→` 或 `；` 分隔，自动编号 |
| 截止日期 | `YYYY-MM-DD`；**长期活动写 `2099-12-31`** 作哨兵值 |
| 入口 / 核实时间 / 来源 | 每条末尾都会印「核实 X｜来源 Y」，核实时间是可信度凭证 |
| 核实方式 | `live`（当天在线核实）/ `ui`（后台活动页人工看过）/ `wiki`（仅知识库整理，未打开活动页） |
| 在线状态 / 在线证据 | 06:00 在线核实回写的结果（`有效/失效/待核实` + 判定依据摘要），不用手填 |

### 在线核实（`livecheck.py`，每天 06:00 自动跑）

**只认页面证据**——福利库里的「优惠内容」是承诺，页面才是事实。

抓取：`requests` 直连 → 正文过短（<300 字，多为 JS 渲染页）退 Playwright 无头渲染；
渲染用全局锁串行，失败重试一次（`crash`）。并发 4 路，单条异常只影响自己，不整篇崩。
当日抓过的页面存 `~/.wechat-mp/daily/live.json`，同一天重跑不重复抓。

判定链（`judge()`，命中即停）：

| 顺序 | 条件 | 结论 |
|---|---|---|
| 1 | 承诺截止日期已过（`截止日期` < 今天，且不是 2099） | 失效 |
| 2 | 页面出现「活动已结束 / 已下线 / 售罄」等结束词 | 失效 |
| 3 | 结束词 + 过去日期句（排除「XX 开始」「日期-官方通知结束时间」这类误判） | 失效 |
| 4 | 页面写明活动区间，且区间已过 | 失效 |
| 5 | 页面写明活动区间，且覆盖今天 | 有效 |
| 6 | 承诺的数字（元/折/积分/额度/Credits/时长）在页面命中 ≥ 半数 | 有效 |
| 7 | 命中不足半数（弱命中） | 待核实 |
| 8 | 正文 <300 字 / 页面没有任何可比数字 / 无入口链接 / 抓取失败 | 待核实 |

回写规则（`merge()`）：

- **有效** → `核实方式=live`、`核实时间=今天`、`来源=官方活动页在线核实`；
- **失效** → `截止日期=2000-01-01`，选题自动剔除（不静默删素材，留痕可复查）；
- **待核实** → 只写在线状态与证据，**不动 `核实时间`**，正文照实说「未逐条打开活动页」。

**已知局限**（写死在模块 docstring 里，别指望它万能）：登录墙页面恒为待核实；
价格命中不保证是同一档位；结束词若出现在历史公告里会误判失效——宁可漏发，不发错。

选题规则（`ai_deal_daily.pick`）：

1. **硬截止已过期** → 剔除；
2. **有硬截止且核实超 7 天** → 不进正选，只作补位候选（需要重新核实）；
   无硬截止（2099）的长期活动不按核实时间淘汰，避免长期活动永远排不上；
3. **昨天刚上过版**（`picks.json` 跨天去重，默认 2 天窗口）→ 降为补位候选；
4. 剩余天数越少越靠前，`≤2 天` 标红「剩 N 天」，当天截止标「今天最后一天」。

产物（落在 `知识库/行业/YYYY-MM/自动化/`）：

```
2026-12-14-正刊.html     正刊正文（纯内联样式）
2026-12-14-长图.png      贴图稿长图（1080 宽，PIL 绘制，高度精确算出）
2026-12-14-贴图稿.html   贴图稿正文（把 <!--POSTER--> 换成 <img src=长图绝对路径>）
2026-12-14-meta.json     标题/摘要/路径/当选序号/被跳过原因
```

> 贴图稿里的 `<img src>` 是**本地绝对路径**，建草稿时由 `create_draft` 自动上传换 mmbiz 链接；
> 正刊正文不允许出现任何本地图片（会变破图）。

### 正文结构（互动四件套）

1. **开头投票**：`poll_html()`，A/B/C/D 对应前 4 条福利，留言区回复序号计票；
2. `一、今天能领的 N 条`：每条一张卡片（编号、剩余天数标签、优惠内容、编号步骤、有效期、核实/来源）；
3. `二、两道避坑题`：`quiz_html()`，答案钉在文末；
4. **七日打卡**：`checkin_html()`，题目按日期 9 模循环，7 天不重复；
5. **评论区引导**：`comment_html()`，要求带关键词；
6. 结尾：星标引导 + 「以平台结算页为准」免责。

### 排版硬约束（都踩过坑）

- 公众号编辑器会丢 `<style>` 和 class → 全部内联样式，别写 CSS 块；
- 长 HTML 走 MCP 参数会被截断 → 一律落盘，建草稿用 `html_path`；
- 正文长度按**可见字符**计（`render.visible_len`），上限 20000；当前量级约 1800 字，安全；
- 标题 ≤64 字、摘要 ≤120 字（`build_article` 会校验）；
- 长图高度**必须算出来**而不是估计：先排版得到每张卡片的行数和高度，再按同一套间距画。
  卡片高度 = `上留白 + 标题行 + 正文行 + 步骤行 + 有效期行 + 下留白`，改任何间距都要两处一起改。

---

## 3. 建草稿（07:00 第一步）

`daily.make_drafts(meta)` 建两条草稿：

| 稿件 | 标题 | 封面 | 正文 |
|---|---|---|---|
| 正刊 | `AI羊毛日报 M月D日｜今天能领的 N 条，K 条今天就截止` | 按标题自动生成 900x500 | `正刊.html` |
| 贴图稿 | `AI羊毛日报 M月D日｜一张图看懂今天能领的 N 条` | 长图顶部裁 900x500 | `贴图稿.html`（单张长图 + 投票 + 评论区引导） |

返回的 `media_id` 写进当日状态文件 `~/.wechat-mp/daily/state-YYYY-MM-DD.json`，后续重跑直接复用。

---

## 4. 发布（07:00 第二步）

**本工具不走群发**。`PUBLISH_CHANNELS = ("draft", "freepublish", "ui")` 是硬白名单，
`run_daily`、`publish_pair`、`service.publish(mode="mass")`、`publish_article(require_mass=True)`
四处都会拒（`error=channel_not_allowed`），CLI 与 MCP 都绕不过去。

| 通道 | 行为 | 适用 |
|---|---|---|
| `draft` | 只确认草稿在，不调用任何发布接口 | 计划任务默认值；后台预览后人工确认 |
| `freepublish` | `service.publish(mode="freepublish")`，走官方发布接口 | 有发布权限的账号 |
| `ui` | Playwright 打开草稿页点「发表」（`ui_publish`） | 未认证订阅号的唯一真实发表路径 |
| `auto` | 先打 `freepublish`，遇 `45028/48001/48021/89501/53404`（或 `no_permission/forbidden/unauthorized`）才降级到 `ui`，其余错误不降级 | 交互式跑一次，全自动挑通道 |

`daily.publish_pair()`：

1. 按 `media_id` 查 `lock.json`，**已发过的直接跳过**（防止重试造成重复发表）；
2. 按 `only` 取 `main` / `poster`；正刊失败不阻塞贴图稿；
3. 成功后把 `media_id` 记进 `lock.json`，失败的进返回值的 `pending`；
4. `channel="draft"` 时完全不碰 `service.publish`。

`run_daily` 的降级与重试顺序：`auto` 先降级，降不了才指数退避重试
（`--retries 3 --backoff 60` 即 60/120/240 秒），每次重试都重新调用发布接口，不读 `_step` 缓存。

UI 发表内部流程（`ui_publish.publish_via_ui`）：
打开草稿编辑页 → 点「发表」→ 若弹「微信验证」二维码则等扫码关闭（轮询）→ 等「正在发表...」遮罩消失
（最长 150s）→ 仍未提交才再看「继续发表/发表」按钮是否存在。

---

## 4.5 多来源抓取 + 交叉核对（`discover.py` / `evidence.py`）

06:00 除了核对福利库里已有的条目，还会去外面捞新线索。两条原则：
**抓取只产候选、不自我认证**；**媒体文章页永远不算证据**。

### 数据源（`discover.DEFAULT_SOURCES`）

| 平台 | 地址类型 | 权重 |
|---|---|---|
| 量子位 | `qbitai` feed | 66 |
| IT之家 | `ithome` RSS | 60 |
| 少数派 | `sspai` feed | 58 |
| 爱范儿 | `ifanr` feed | 58 |
| InfoQ 中文 | RSS | 60 |
| 开源中国 | `oschina` news RSS | 52 |
| V2EX | `create.json`（发帖流） | 45 |

- **机器之心 / 36氪已下线**：两者的 `/rss`、`/feed` 现在实返回 HTML 首页，解析不出条目，留着只会每天刷一条抓取失败。
- 想加/删源，写 `~/.wechat-mp/daily/sources.json`（`load_sources()` 会覆盖内置表）：

```json
[{"name": "某某", "url": "https://example.com/feed", "kind": "rss", "weight": 50},
 {"name": "另一个", "url": "https://example.com/x", "kind": "html", "enabled": false}]
```

`enabled: false` 的源直接跳过；单源抓失败只影响自己（返回 `ok:false`），不中断整轮。

### 什么算「羊毛」

`is_deal()` 要求同时满足：标题含福利词 + AI 词，且 **（有领取动作词）或（不是新闻体 + 有强赠送信号）**。
实测收紧前的 5 条噪音，收紧后为 0——媒体「XX 发布新模型，本月免费试用」这类通稿不算福利。

### 入口必须是活动落地页

`extract_entry()` 从正文里捞链接，**跳过媒体/社交域**（`_SKIP_HOST`），只收 `https://`，
优先命中 `activity/campaign/register/invite/promo/coupon/trial/free/credit/console/billing/pricing/offer` 这类路径；
没有任何命中的链接就返回空。**`entry` 为空的候选在 `to_cards()` 里直接丢弃**——
否则它会永远卡在「待核实」，白白占掉每天的核实配额。

### 打分口径（`evidence.score`）

| 项 | 分值 |
|---|---|
| 官方活动页在线核实通过 | +90（`TRUST_OFFICIAL`） |
| 仅多来源报道共识（无官方页证据） | +60（`TRUST_REVIEW`） |
| 每多一个来源交叉提及 | +15（`CONSENSUS_BONUS`，封顶一次） |
| 通过线 | 75（`PASS_SCORE`） |

结论写在福利库的三个新列：`置信度`、`交叉核对`、`核实证据`。
`freshness()` 返回三态：过期 → `失效`；入口不是 http / 是媒体页 / 取不到证 → `待核实`（不联网、不判失效）。

`merge_and_verify()` 的取舍：

- 当天新候选优先（序号撞车时用新行覆盖）；
- `截止日期=2099-12-31` 的长期行**不放进联网核对队列**，原样 `reused`；
- 联网核对照 `verify_limit` 先新后旧，超额的记进 `deferred`，不静默丢弃。

---

## 4.6 发布日志（`publish_log.py`）

两份日志，各管一件事：

| 文件 | 形态 | 用途 |
|---|---|---|
| `~/.wechat-mp/daily/publish-log.jsonl` | 一行一条 JSON | 统计/排障，字段固定 |
| `~/.wechat-mp/daily/daily.log` | 过程流水 | `type` 直接看每一步 |

字段：`date / stage / ok / channel / title / media_id / publish_id / errcode / error / detail / took_seconds`，外加 `logged_at`。
**不记任何凭证/token**；写日志失败不影响发布（`OSError` 吞掉，返回 `ok:false`）。

```bash
python -m wechat_mp_mcp daily-log --days 7              # 按天汇总：条数/成功/失败/通道分布
python -m wechat_mp_mcp daily-log --days 7 --failures   # 只看失败：哪天哪步、什么错，带 total_fail
python -m wechat_mp_mcp daily-log --days 7 --json       # 完整明细
```

---


## 5. 异常与重试

| 故障点 | 表现 | 处理 |
|---|---|---|
| 福利库全部过期/刚发过 | `error=no_candidate`，`skipped` 列出每条原因 | 补素材到福利库；06:00 任务失败不影响系统 |
| 在线核实大面积失败（断网/站点改版） | `live` 统计里「待核实」占满，`daily.log` 有抓取异常 | 当日照发，正文统一标「未逐条打开活动页」；次日自动重抓，必要时手删 `live.json` 后 `schtasks /Run` 重跑 |
| 页面判定失效但实际还在 | `截止日期` 被写成 `2000-01-01`，条目消失 | 查 `live.json` 的 `在线证据`；确认误判就把 `截止日期` 改回去、`核实方式` 改 `ui` |
| 长图渲染异常 | `step generate: FAIL`，日志带 traceback 尾 1500 字 | 修 `render_poster` 后手动 `schtasks /Run` 重跑，已成功步骤自动复用 |
| 建草稿失败（封面上传/校验） | `drafts.main.ok=false`，不进入发布 | `daily.log` 看 `warnings`；改稿后重跑 |
| 发布失败 | `publish.main.error` | `--channel auto` 先降级 UI；仍失败才指数退避重试：`60s → 120s → 240s`（`--retries 3 --backoff 60`，即 1/2/4 分钟） |
| 扫码超时 / 未登录 | UI 停在验证弹窗 | 保留草稿，后台手动「发表」；下次运行重新走一遍 |
| 今日已发过一次 | `lock.json` 命中 | 返回 `skipped: already_published`，不会重复发表 |
| 通道写错（如 `mass`） | `error=channel_not_allowed`，不发任何东西 | 改成 `draft / freepublish / ui`；本工具不支持群发 |

**必须知道的外部依赖**：后台 UI 发表要求 `~/.wechat-mp/.pw-profile` 里有有效的登录态；
登录态过期或触发「微信验证」时需要**有人扫二维码**（`--scan-wait` 只决定等多久）。
所以 07:00 的无人值守发布只在「登录态仍有效」时能全自动跑完，否则会在草稿箱留下待发稿，
等人工补一次「发表」。这也是未认证订阅号的平台限制，不是脚本能绕过去的。

---

## 6. 自查清单

```bash
# 1. 出稿（默认先抓多来源线索 + 交叉核对 + 在线核实，再出稿）
python -m wechat_mp_mcp daily-gen --date 2026-12-14

# 1b. 跳过在线核实，纯本地出稿（断网/调试用，正文会标「未逐条打开活动页」）
python -m wechat_mp_mcp daily-gen --date 2026-12-14 --no-live

# 1c. 不用抓外部线索，只吃福利库存量
python -m wechat_mp_mcp daily-gen --date 2026-12-14 --no-discover

# 1d. 限制一次取证配额（省时间、少打对方站点）
python -m wechat_mp_mcp daily-gen --date 2026-12-14 --verify-limit 8

# 2. 出稿 + 建两条草稿（走 API，会真的进草稿箱）
python -m wechat_mp_mcp daily --date 2026-12-14

# 3. 建草稿并发表（正刊和贴图稿都发；auto = 先官方接口，没权限自动退 UI）
python -m wechat_mp_mcp daily --publish --only all --channel auto --scan-wait 300

# 4. 只发正刊 / 只发贴图稿 / 只确认草稿
python -m wechat_mp_mcp daily --publish --only main --channel ui
python -m wechat_mp_mcp daily --publish --only poster --channel ui
python -m wechat_mp_mcp daily --publish --channel draft

# 5. 看当日状态与日志
type "%USERPROFILE%\.wechat-mp\daily\daily.log"
type "%USERPROFILE%\.wechat-mp\daily\state-2026-12-14.json"
python -m wechat_mp_mcp daily-log --days 7 --failures
```

---

## 7. 状态文件

| 路径 | 内容 |
|---|---|
| `~/.wechat-mp/daily/picks.json` | 最近 7 天每天上版的序号，用于跨天去重 |
| `~/.wechat-mp/daily/live.json` | 当天在线核实结果（按日期分桶，次日自动重抓，可手删强制重抓） |
| `~/.wechat-mp/daily/sources.json` | 可选。覆盖/增删抓取源，见 4.5 节 |
| `~/.wechat-mp/daily/state-YYYY-MM-DD.json` | 当日 `generate / drafts / publish` 三步结果（含 media_id、错误、耗时） |
| `~/.wechat-mp/daily/publish-log.jsonl` | 结构化发布日志，一行一条记录（`daily-log` 读它） |
| `~/.wechat-mp/daily/lock.json` | `media_id → 发表时间`，保证同一稿只发一次 |
| `~/.wechat-mp/daily/daily.log` | 追加日志，每次被计划任务拉起都有一行 `=== daily start ===` |
| `~/.wechat-mp/daily/WeChatMP-Daily-*.xml` | 注册用的任务 XML（排查任务定义时看这个） |

删掉 `state-YYYY-MM-DD.json` 相当于「今天重新走一遍」；**别删 `lock.json`**，否则可能重复发表。

> `publish-log.jsonl` 里没写 `date` 的记录会被自动补成当天，否则 `--days` 过滤会把它漏掉。
