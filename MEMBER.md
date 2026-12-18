# 会员服务体系

用户关注/授权即成为会员；会员每天可获取下载链接，其中**直链下载每天 5 次**，用完后回复里**不再出现任何直链**，只保留网盘、回复关键词等非直链方式。

代码位置：`wechat_mp_mcp/member/`，与现有发文工作流共用凭证（`~/.wechat-mp/config.json`）。

---

## 1. 注册流程

```
用户关注公众号 ──subscribe 事件──┐
用户点菜单（点击事件）─────────┼─► 首次出现 openid → 写入 members（reg_channel 记录来源）
用户发任意文字消息─────────────┘         │
                                          ▼
                              额度未注册？ 不区分，直接可用
用户点「会员中心」 ──► /oauth ──snsapi_userinfo 授权──► 回写昵称/头像/unionid ──► 会员中心页
```

- **默认路径（零操作）**：用户关注公众号或发送任意消息即自动注册，不需要填资料。`members.reg_channel` 区分 `subscribe` / `keyword` / `oauth`。
- **可选路径（补资料）**：把「会员中心」菜单配置为网页类型，URL 填 `https://<域名>/oauth`，点击后先跳微信授权（`snsapi_userinfo`）拿昵称/头像，再进 `/member/<openid>`；同时种下 `m_openid` Cookie，供直链 `/f/<token>` 校验本人身份。直接访问 `/member/<openid>` 时若无 Cookie 会自动补一次授权。
- **取关**：`unsubscribe` 事件只把 `subscribe` 置 0，**不删除会员与当日计数**；重新关注后恢复，不会刷额度。
- **幂等**：同一 `msg_id` 重放（微信重推）不会重复注册、不会重复计数。

数据表（`~/.wechat-mp/member/member.db`）：

| 表 | 用途 |
| --- | --- |
| `members` | openid、昵称头像、关注状态、注册时间与渠道、`level`/`expires_at`（预留等级与有效期） |
| `quota_events` | 直链发放流水，只增不改，`UNIQUE(openid, msg_id)` 保证幂等 |
| `command_log` | 每条命令的处理结果（排障 + 运营统计） |

---

## 2. 每日次数统计与重置规则

| 规则 | 说明 |
| --- | --- |
| 计数对象 | **每成功发放一次直链 = 1 次**（每条命中资源的命令计 1 次，与资源数量无关） |
| 上限 | 默认 5，`WECHAT_MP_MEMBER_DAILY_DIRECT_LIMIT` 可调；0 表示全部走非直链 |
| 统计口径 | 查询 `quota_events` 中该 openid 当日行数，无需定时任务清零 |
| 日界 | 自然日 00:00（Asia/Shanghai，UTC+8），跨日自动重置，**不累积、不补发、不跨天结转** |
| 原子性 | `BEGIN IMMEDIATE` 写事务内「查次数 + 写流水」，30 个并发请求也只会成功 5 次 |
| 重放 | 同一 `msg_id` 只计 1 次 |
| 管理员 | `WECHAT_MP_MEMBER_ADMIN_OPENIDS` 中的 openid 不计次、不限次、不写流水 |
| 计数不消耗 | 超限后的请求**不再计数**，保持 5/5 直到次日 0 点 |
| 直链访问 | 访问 `/f/<token>` 本身不再扣次；但当日额度用完后再访问旧链接返回 429 |

用户可随时发送「我的」查看：`今日已用 / 上限 / 剩余 / 重置时间`。

---

## 3. 超限后的回复处理

判定发生在「发放」这一步，超限分支**在代码结构上就拿不到直链方法**（`render_over_limit` / `render_direct_denied` 只接收非直链方式）：

| 情况 | 回复内容 |
| --- | --- |
| 1～5 次 | 直链 + 网盘/关键词备份 + `（今日直链 n/5，剩余 m 次）`；剩 1 次时追加提醒 |
| 第 6 次起，资源有非直链方式 | `📦 资源名` + `今日直链下载次数已用完（5/5），次日 00:00 自动重置` + **仅**网盘链接与提取码、回复关键词、说明页；**不出现任何直链** |
| 第 6 次起，资源只有直链 | 同上提示 + 「发送『我的』查看剩余次数，或稍后再发送『下载 xxx』」 |
| 直链链接过期（24h） | 410：请重新在公众号发送「下载 资源名」 |
| 直链被转发给别人 | 403：该链接仅限本人使用（token 绑定 openid） |
| 未登录访问直链 | 302 跳网页授权，授权后回到该链接 |
| 已关注但 48h 未互动 | 客服消息发送失败，回复里提示「先发一条消息再获取」 |

写资源清单时务必给每个直链资源配一个 `pan`（带 `code`）或 `keyword` 兜底，否则超限后用户会卡住。`member check` 会对缺提取码的网盘方式给出警告。

---

## 4. 部署（5 步）

```bash
# 1) 初始化数据目录与下载库模板
python -m wechat_mp_mcp member init

# 2) 编辑 ~/.wechat-mp/member/library.json，填入真实资源，然后校验
python -m wechat_mp_mcp member check

# 3) 写入服务器配置（Token 在 微信后台 → 设置与开发 → 开发接口管理 → 基本配置）
python -m wechat_mp_mcp member config --token <TOKEN> --base-url https://你的域名 \
    --limit 5 --admin-openids <你的openid>

# 4) 公网 HTTPS 反代到本机 8890 端口（Nginx/Caddy/Cloudflare Tunnel 均可）

# 5) 启动服务
python -m wechat_mp_mcp member serve --port 8890
```

微信后台「服务器配置」：URL 填 `https://你的域名/wechat`，Token 与第 3 步一致，消息加解密方式选**明文模式**（或配置 `WECHAT_MP_ENCODING_AES_KEY` 走安全模式）。

验证：`python -m wechat_mp_mcp member simulate --text "下载 示例报告"` 连发 6 次，第 6 次回复应不含直链。

### 下载库格式

```json
{
  "libraries": {
    "default": {
      "title": "会员下载中心",
      "aliases": ["资源", "下载"],
      "help_text": "发送「下载 <资源名>」获取下载方式。",
      "items": [
        {
          "id": "report-2026",
          "title": "2026 年度报告.pdf",
          "aliases": ["年度报告", "报告"],
          "tags": ["报告"],
          "intro": "一句话简介",
          "methods": [
            { "type": "url",    "label": "直接下载", "url": "https://cdn.example.com/a.pdf" },
            { "type": "local",  "label": "直接下载", "path": "D:/share/a.pdf" },
            { "type": "signed", "label": "限时直链", "url": "https://bucket.example.com/a.pdf?sign=..." },
            { "type": "pan",    "label": "网盘下载", "url": "https://pan.example.com/s/xxx", "code": "abcd" },
            { "type": "keyword","label": "回复关键词", "keyword": "报告" },
            { "type": "page",   "label": "获取说明", "url": "https://example.com/how-to" }
          ]
        }
      ]
    }
  }
}
```

- `url` / `local` / `signed` 属于**直链**，受每日次数限制；`pan` / `keyword` / `page` 属于**非直链**，任何时候都可下发。
- `local` 由本服务 `/f/<token>` 输出，token 24h 有效、绑定 openid 与资源，并再次校验当日额度。
- 可配置多个库（如 `"vip": {...}`），发送「下载 vip 资源名」切换；不写库名默认走 `default`。

---

## 5. 用户侧命令

| 发送 | 效果 |
| --- | --- |
| `资源` / `下载` | 列出可下载资源 |
| `下载 <资源名>` 或直接发资源名/别名 | 额度内：直链+备份；超限：仅非直链 |
| `我的` | 今日已用 / 剩余 / 重置时间 |
| `规则` / `会员` | 会员权益与限制说明 |
| `帮助` | 命令列表 |

菜单事件：`CLICK` 的 `EventKey` 当作资源 id/别名处理；`VIP`/`RULE`/`LIMIT` 直接回规则。

---

## 6. 运营工具

```bash
python -m wechat_mp_mcp member stats --days 7            # 会员数/新增/活跃/直链发放量
python -m wechat_mp_mcp member quota --openid <OPENID> --history 7
python -m wechat_mp_mcp member simulate --text "我的" --openid <OPENID>
```

MCP 对应工具：`mp_member_init` / `mp_member_check` / `mp_member_stats` / `mp_member_quota` / `mp_member_simulate`。

---

## 7. 配置项

| 环境变量 | 说明 |
| --- | --- |
| `WECHAT_MP_TOKEN` | 服务器配置 Token（必填） |
| `WECHAT_MP_MEMBER_BASE_URL` | 对外 HTTPS 地址（网页授权与直链拼接用） |
| `WECHAT_MP_MEMBER_DAILY_DIRECT_LIMIT` | 每日直链上限，默认 5 |
| `WECHAT_MP_MEMBER_ADMIN_OPENIDS` | 管理员 openid，逗号分隔 |
| `WECHAT_MP_MEMBER_REPLY_MODE` | `custom`（默认，客服消息异步回复）/ `passive`（被动回复 XML） |
| `WECHAT_MP_INBOUND_IPS` | 仅接受这些来源 IP（建议填微信服务器 IP 段） |
| `WECHAT_MP_ENCODING_AES_KEY` | 安全模式密钥（需 `cryptography`） |
| `WECHAT_MP_MEMBER_LINK_ENGINE` | `sqlite`（本地文件）/ `static`（固定链接透传） |
| `WECHAT_MP_DIR` | 数据目录，默认 `~/.wechat-mp` |

`member config` 会把这些写入 `~/.wechat-mp/member/config.json`，启动时自动加载；环境变量优先。

---

## 8. 扩展点

- **分级会员**：`members.level` / `expires_at` 已预留。在 `Router._serve` 里按 `level` 取不同上限（如 `{"free":5,"vip":50}`）即可，计数逻辑无需改动。
- **对象存储直链**：实现 `LinkEngine.direct_url()` 返回 S3/OSS 私有桶预签名 URL（`signed` 类型配合 `harden_url` 绑定 openid），无需本机 `/f` 下载通道。
- **加次数**：`quota_events` 加一行负数或 `bonus` 字段，查询时 `COUNT(*) - SUM(bonus)`；也可以直接放宽 `limit`。
- **话术**：全部文案集中在 `replies.py`，运营改话术不动业务逻辑。
- **多公众号**：每个公众号一份 `WECHAT_MP_DIR`，数据与 Token 天然隔离。

---

## 9. 已知限制

- 网页授权回调必须是 `https`；纯 IP + 内网调试时授权页不可用，但公众号内文字命令不受影响。
- 客服消息仅能在用户发消息后 48 小时内回复；被动回复模式受微信 5 秒超时限制。
- 超过 600 字节的回复自动分段（最多 5 段），过长的资源列表建议放到「资源」列表页。
- 个人订阅号若未认证，网页授权与客服消息接口可能受限，以后台接口权限为准（可用 `mp_health` 探测）。
