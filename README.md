# wechat-mp-mcp

微信公众号草稿箱自动化工作流（MCP 服务 + CLI）。把「取材 → 写作 → 排版 → 封面 → 草稿箱 → 回查」串成一条可复用链路，配套技能 `wechat-mp-publish`。

**老规矩（默认约定，从 0.2.0 起固化）**：草稿箱即终点——建草稿并用 `mp_list_drafts` 回查确认后即止，**不发表、不群发、不扫码**；`mp_publish` / `mp_publish_article` / `mp_schedule` 仅在用户明确要求时调用。MCP 侧用 `mp_rules` 查看完整规则，CLI 侧用 `python -m wechat_mp_mcp rules`，源码见 `wechat_mp_mcp/rules.py`。

## 一键配置引导（推荐，尤其是把压缩包发给 Agent 之后）

解压后跑一条命令，它会逐步自检并告诉你「现在卡在哪、下一步做什么」：

```bash
python -m wechat_mp_mcp setup              # 自检：Python/依赖/安装/MCP注册/凭证/连通性
python -m wechat_mp_mcp setup --write-mcp  # 顺便把 wechat-mp 写进 MCP 配置（自动选 CodeBuddy/Claude/Cursor 配置）
```

输出是结构化的：`progress`（如 `4/6 步已就绪`）、`current_stage`（当前卡点）、`steps[]`（每步 ok 与 next）、`next`（可直接复制的命令）。任意时刻重复运行都安全，只补没完成的步骤。

### 把压缩包发给 Agent 时怎么说

> 这是我下载的 wechat-mp-mcp 压缩包，已解压到 `D:\tools\wechat-mp-mcp`。
> 请帮我一步步把它配置好并连上我的公众号：先调用 `mp_setup` 查看还缺什么，
> 需要写 MCP 配置就用 `mp_setup(write_mcp=True)`，缺凭证再找我要 AppID/AppSecret。
> 每一步告诉我需要我自己动手的地方（比如去后台加 IP 白名单）。

Agent 侧对应的工具是 **`mp_setup`**，它返回的 `agents` 字段直接就是给模型看的行动指引，所以模型不需要读源码也能推进。

> 注意：如果 MCP 还没注册，`mp_setup` 这个工具本身还不可见。此时先让 Agent 执行
> `python -m wechat_mp_mcp setup --write-mcp`，重启 IDE 后再调用工具。这就是引导的「第 0 步」。

### 六个检测阶段

| 阶段 | 检查内容 | 未通过时给的下一步 |
|---|---|---|
| `python` | Python ≥ 3.9 | 安装 Python 并重开终端 |
| `deps` | mcp / requests / markdown-it-py / Pillow 可导入 | `pip install <缺失包>` |
| `package` | 本项目可被 `-m wechat_mp_mcp` 启动 | `pip install -e .` |
| `mcp_config` | 用户级 mcp.json 里有 wechat-mp 段 | 给出完整配置片段 / 自动写入 |
| `credentials` | AppID + AppSecret 已保存 | 取凭证路径 + `mp_config` 调用 |
| `connectivity` | token 取到、IP 白名单通过 | 给出 current_ip 与后台操作路径 |

## 四步

| 步骤 | 动作 | 工具 |
|---|---|---|
| 1 | 获取 AppSecret（管理员扫码，只显示一次） | `mp_config` |
| 2 | 连接 + IP 白名单（40164 自动给 current_ip） | `mp_health` |
| 3 | 生成文章 / 封面 / 排版 → 草稿箱（默认终点） | `mp_create_draft`（另有 `mp_generate_cover`、`mp_render`、`mp_upload_image`） |
| 4 | 草稿箱回查即止；发表/定时仅在明确要求时 | `mp_list_drafts`（`mp_publish`、`mp_schedule` 按需） |

### 老规矩（0.2.0 固化）

1. **草稿箱即终点**：所有微信任务默认新建草稿 + `mp_list_drafts` 回查确认即止，不发表、不群发、不扫码。
2. **发布类工具仅在用户明确要求时调用**：`mp_publish` / `mp_publish_article` / `mp_schedule`、`daily --publish` 默认都不用；本工具本身不走群发。
3. **同日改稿先建后删**：先建新稿并回查确认，再 `mp_delete_draft` 删旧稿。
4. **AI 羊毛日报**：联网核实 → 只收今天仍可领的 → 不确定的进「待核实」→ 新建今日草稿回查后删旧稿 → 只存草稿不发布。
5. **后台 UI 才能改的字段**：原创标记、广告开关等只能通过公众号后台操作（有头浏览器 + `~/.wechat-mp/.pw-profile`），MCP 无对应 API。

规则变化随版本固化在 `wechat_mp_mcp/rules.py`；工具说明、`next_step`、`mp_setup` 的 `agents` 引导与 `WORKFLOW_DOC` 均与之一致。

## 安装

```bash
cd "<项目路径>/wechat-mp-mcp"
pip install -e .          # 或 pip install mcp requests markdown-it-py Pillow
```

## 配置凭证

```bash
python -m wechat_mp_mcp config --app-id wx... --app-secret ...
python -m wechat_mp_mcp status      # 脱敏查看
python -m wechat_mp_mcp health      # 连通性 + 白名单诊断
```

凭证落在 `%USERPROFILE%\.wechat-mp\config.json`；也可用环境变量 `WECHAT_APP_ID` / `WECHAT_APP_SECRET` 覆盖。

## 接入 MCP

把 `mcp.config.example.json` 里的 `wechat-mp` 段合并进 `~/.codebuddy/mcp.json`，重启 IDE 生效。
其中 `PYTHONPATH` 与 `WECHAT_MP_DIR` 要改成你自己的路径（`command`/`args` 一般不用动）。

更省事的方式：`python -m wechat_mp_mcp setup --write-mcp`，它会按本机真实路径自动生成并写入。

## CLI 要点

```bash
# 查看老规矩（默认纯文本；加 --json / --full 输出结构化 JSON）
python -m wechat_mp_mcp rules

# 生成封面
python -m wechat_mp_mcp cover --title "标题" --subtitle "副标题" --palette deep_tech

# 离线预览排版
python -m wechat_mp_mcp render article.md --out out.html

# 写入草稿箱（自动生成封面、自动上传本地图）
python -m wechat_mp_mcp draft --title "标题" --md article.md --base-dir .

# 草稿回查（默认终点）与按需发布
python -m wechat_mp_mcp drafts --count 5
python -m wechat_mp_mcp publish-latest   # 仅用户明确要求发表时

# 定时（先 dry-run；仅用户明确要求时）
python -m wechat_mp_mcp schedule --time 09:00 --dry-run
python -m wechat_mp_mcp schedule --time 09:00

# 文章 → 结构化工作流
python -m wechat_mp_mcp workflow article.md --out-dir ./flows
```

## AI 羊毛日报（每日自动出稿 → 建草稿，默认到草稿箱为止）

```bash
# 出稿：多来源抓线索 → 交叉核对 → 逐条在线核实官方活动页 → 正刊 HTML + 贴图长图
python -m wechat_mp_mcp daily-gen --date 2026-12-14

# 只吃福利库存量（不抓外部线索） / 跳过在线核实（断网调试）
python -m wechat_mp_mcp daily-gen --date 2026-12-14 --no-discover
python -m wechat_mp_mcp daily-gen --date 2026-12-14 --no-live

# 出稿 + 建两条草稿（默认只到草稿箱）
python -m wechat_mp_mcp daily

# 出稿 + 建稿 + 发表（仅明确要求时）：auto = 先打官方发布接口，没权限自动退后台 UI
python -m wechat_mp_mcp daily --publish --only all --channel auto --retries 3 --backoff 60 --scan-wait 300

# 注册 06:00 出稿 / 07:00 建草稿两个计划任务（默认 --channel draft）
python -m wechat_mp_mcp schedule-daily --scan-wait 300
python -m wechat_mp_mcp unschedule-daily

# 发布日志
python -m wechat_mp_mcp daily-log --days 7 --failures
```

### 发布通道（无群发）

`PUBLISH_CHANNELS = ("draft", "freepublish", "ui")`。这条限制在**核心层**也执行了一遍：`service.publish(mode="mass")` 直接返回 `channel_not_allowed`、`publish_article(require_mass=True)` 同样被拒，所以 CLI 和 MCP 都绕不过去。

| 通道 | 行为 |
|---|---|
| `draft` | 只建草稿，不调用发布接口（计划任务默认） |
| `freepublish` | 官方发布接口（需账号有权限；个人订阅号返回 48001） |
| `ui` | Playwright 后台点「发表」 |
| `auto` | 先 `freepublish`，仅在无权限（48001/45028/48021/89501/53404）时降级 `ui` |

### 抓取与核实

- 源：量子位、IT之家、少数派、爱范儿、InfoQ 中文、开源中国、V2EX（机器之心/36氪已下线，其 `/rss` 实返回 HTML 首页）。
  可在 `~/.wechat-mp/daily/sources.json` 覆盖，`enabled:false` 跳过。
- 抓取只产候选、不自我认证；**入口必须是活动落地页**，媒体文章页一律不当证据，无 `entry` 的候选直接丢弃。
- 打分：官方页取证 90 / 仅多源共识 60 / 每多一源 +15，通过线 75；结论写进福利库 `置信度 / 交叉核对 / 核实证据`。
- 过期双重过滤：先看 `截止日期`，再看活动页；抓不到证只记「待核实」，不误判失效。

选题、排版、发布、重试与状态文件的完整说明见 [WORKFLOW.md](WORKFLOW.md)。

## 目录

```
wechat_mp_mcp/
  config.py       凭证加载/脱敏/保存
  rules.py        老规矩（草稿箱即终点）单一来源，MCP/CLI/引导文案同口径
  setup.py        配置引导：六阶段自检 + MCP 配置自动写入
  wechat_api.py   微信接口客户端、token 缓存、错误码映射
  render.py       Markdown → 内联样式 HTML、article 组装与长度校验
  cover.py        900×500 封面生成、图片校验
  workflow.py     文章 → 编号工作流（纯文本 + Markdown）
  service.py      四步编排
  ai_deal_daily.py  福利库选题、互动排版、贴图长图渲染
  discover.py     多来源抓取：feed / V2EX / HTML 列表 → 候选（含落地页抽取）
  evidence.py     交叉核对：官方页取证 + 多源共识打分、过期判定
  livecheck.py    在线核实：抓官方活动页 → 有效/失效/待核实判定 → 回写福利库
  publish_log.py  结构化发布日志（jsonl 追加 + 按天汇总）
  daily.py        每日日报流水线（抓取+核实+状态机+去重+一次性发布锁+通道白名单+计划任务注册）
  member/         会员体系：授权注册 + 每日直链限次（Web 服务/数据库/客服消息）
  cli.py / server.py
tests/            离线测试（网络全 mock）
scripts/          build_dist.py（脱敏分发包打包）等
WORKFLOW.md       AI 羊毛日报每日自动工作流说明
MEMBER.md         会员体系说明
脱敏说明.md        分发包脱敏范围说明
```

## 测试

```bash
python -m pytest -q
```

## 注意

- `mp_create_draft` 只写草稿箱，不会发布线上内容；**老规矩下建草稿 + `mp_list_drafts` 回查就是终点**，不发表、不群发。
- `mp_publish` / `mp_publish_article` / `mp_schedule` 仅在用户明确要求时调用；完整规则见 `mp_rules`。
- 正文本地图片必须先上传换 `mmbiz` 链接，否则公众号内不显示。
- 无发布/群发权限的账号（48001/45028/89501）只能走 `draft` 或 `ui`，后台手动确认；**本工具不提供群发**。
