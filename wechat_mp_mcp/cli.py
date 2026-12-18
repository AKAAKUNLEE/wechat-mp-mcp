"""命令行入口。

python -m wechat_mp_mcp <command> [options]

命令：
  setup            配置引导：逐步自检环境/依赖/MCP 注册/凭证/连通性
  rules            查看老规矩（草稿箱即终点，默认不发表不群发）
  config           配置 AppID / AppSecret
  status           查看凭证状态（脱敏）
  health           连通性 + IP 白名单 + 权限探测
  cover            生成 900x500 封面
  render           Markdown → 公众号 HTML（离线）
  draft            生成文章并写入草稿箱（默认终点）
  drafts           列出草稿（回查验证）
  publish          发布指定草稿（仅用户明确要求时）
  publish-latest   发布草稿箱最新一篇（仅用户明确要求时）
  delete           删除草稿
  schedule         注册每日定时任务（仅用户明确要求时）
  workflow         把文章整理成结构化工作流（纯文本 + Markdown）
  run              按 JSON 流水线文件执行一次（供定时任务调用）
  daily            AI 羊毛日报：抓取 → 核对 → 出稿 → 建草稿（默认到草稿箱为止）
  daily-gen        只出稿（多来源抓取 + 交叉核对 + 长图），不建草稿
  daily-log        查看发布日志汇总（按天统计成功/失败/通道）
  schedule-daily   注册 06:00 出稿 + 07:00 建草稿计划任务（默认草稿箱）
  unschedule-daily 删除上述计划任务
  serve            启动 MCP stdio 服务
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import rules as rules_mod, service, wechat_api, workflow as wf


def _print(obj) -> None:
    print(service.dump(obj))


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="wechat_mp_mcp", description="微信公众号草稿箱工具（MCP + CLI，默认到草稿箱为止）")
    sub = p.add_subparsers(dest="cmd", required=True)

    st = sub.add_parser("setup", help="配置引导：逐步自检环境/依赖/MCP 注册/凭证/连通性")

    rl = sub.add_parser("rules", help="查看老规矩（草稿箱即终点，默认不发表不群发）")
    rl.add_argument("--full", action="store_true", help="输出完整 JSON 结构而不是纯文本")
    rl.add_argument("--json", action="store_true", help="同 --full")

    st.add_argument("--write-mcp", action="store_true", help="把 wechat-mp 段写进 MCP 配置文件")
    st.add_argument("--mcp-path", default="", help="指定写入的 MCP 配置文件路径")
    st.add_argument("--no-verify", action="store_true", help="跳过联网连通性检测")

    c = sub.add_parser("config", help="保存 AppID / AppSecret")
    c.add_argument("--app-id", default="")
    c.add_argument("--app-secret", default="")
    c.add_argument("--author", default="")
    c.add_argument("--source-url", default="")

    lg = sub.add_parser("login", help="扫码登录向导：自动读取 AppSecret、加白名单、检测连通性")
    lg.add_argument("--headless", action="store_true", help="无头模式（需要有历史登录态）")
    lg.add_argument("--no-whitelist", action="store_true", help="不改 IP 白名单，只取凭证")
    lg.add_argument("--skip-health", action="store_true")

    sub.add_parser("status", help="查看凭证状态（脱敏）")

    h = sub.add_parser("health", help="连通性检测（含 IP 白名单诊断）")
    h.add_argument("--no-probe", action="store_true", help="只测 token，不探测接口权限")

    cv = sub.add_parser("cover", help="生成封面")
    cv.add_argument("--title", required=True)
    cv.add_argument("--subtitle", default="")
    cv.add_argument("--palette", default="deep_tech", choices=["deep_tech", "warm", "clean", "ink"])
    cv.add_argument("--tag", default="")
    cv.add_argument("--out", default="")

    rd = sub.add_parser("render", help="Markdown → 公众号 HTML（离线）")
    rd.add_argument("source", help="Markdown 文件路径或 --text 文本")
    rd.add_argument("--text", action="store_true", help="把 source 当作文本而非文件")
    rd.add_argument("--theme", default="default", choices=["default", "deep_tech"])
    rd.add_argument("--out", default="", help="把 HTML 写到文件")

    d = sub.add_parser("draft", help="生成文章并写入草稿箱")
    d.add_argument("--title", required=True)
    d.add_argument("--md", default="", help="Markdown 文件")
    d.add_argument("--text", default="", help="Markdown 文本（与 --md 二选一）")
    d.add_argument("--html", default="", help="直接给 HTML")
    d.add_argument("--digest", default="")
    d.add_argument("--cover", default="", help="封面图路径，缺省按标题自动生成")
    d.add_argument("--lead", default="", help="正文前言（将在 Markdown 前插入）")
    d.add_argument("--palette", default="deep_tech")
    d.add_argument("--theme", default="default")
    d.add_argument("--author", default="")
    d.add_argument("--source-url", default="")
    d.add_argument("--base-dir", default="", help="解析 Markdown 中相对图片路径的基准目录")
    d.add_argument("--open-comment", action="store_true")

    ls = sub.add_parser("drafts", help="列出草稿")
    ls.add_argument("--count", type=int, default=20)
    ls.add_argument("--offset", type=int, default=0)

    pb = sub.add_parser("publish", help="发布草稿（非群发：freepublish / 后台发表）")
    pb.add_argument("media_id")
    pb.add_argument("--mode", default="auto", choices=["auto", "freepublish", "ui", "preview", "status"])
    pb.add_argument("--tag-id", type=int, default=0, help="preview 模式下填 openid")
    pb.add_argument("--confirm", action="store_true", help="ui 模式真正点发表；不加只打开编辑页预览")

    pl = sub.add_parser("publish-latest", help="发布最新草稿（非群发）")
    pl.add_argument("--mode", default="auto", choices=["auto", "freepublish", "ui"])
    pl.add_argument("--tag-id", type=int, default=0)
    pl.add_argument("--confirm", action="store_true")

    pa = sub.add_parser("publish-article", help="一步生成并发布（非群发）")
    pa.add_argument("--title", required=True)
    pa.add_argument("--md", default="")
    pa.add_argument("--text", default="")
    pa.add_argument("--cover", default="")
    pa.add_argument("--palette", default="deep_tech")
    pa.add_argument("--theme", default="default")
    pa.add_argument("--base-dir", default="")
    pa.add_argument("--mode", default="auto", choices=["auto", "freepublish", "ui"])
    pa.add_argument("--require-mass", action="store_true", help="（已废弃：本工具不走群发）")
    pa.add_argument("--confirm", action="store_true", help="不加此参数只建草稿，不发粉丝")

    ms = sub.add_parser("mass-status", help="查询群发送达结果")
    ms.add_argument("msg_id")

    sub.add_parser("account", help="查看账号主体与认证状态")

    dl = sub.add_parser("delete", help="删除草稿")
    dl.add_argument("media_id")

    sc = sub.add_parser("schedule", help="注册每日定时任务")
    sc.add_argument("--action", default="publish", choices=["publish", "run"])
    sc.add_argument("--time", default="09:00")
    sc.add_argument("--name", default="WeChatMP-AutoPublish")
    sc.add_argument("--config", default="", help="run 模式下的流水线 JSON 路径")
    sc.add_argument("--dry-run", action="store_true")

    w = sub.add_parser("workflow", help="文章 → 结构化工作流")
    w.add_argument("source", help="文章文本/HTML 文件，或 --text")
    w.add_argument("--text", action="store_true")
    w.add_argument("--title", default="")
    w.add_argument("--out-dir", default="", help="同时写出 .txt 与 .md")

    r = sub.add_parser("run", help="按 JSON 流水线执行一次")
    r.add_argument("pipeline", help="流水线 JSON 文件路径")

    s = sub.add_parser("serve", help="启动 MCP stdio 服务")
    s.add_argument("--transport", default="stdio", choices=["stdio"])

    dy = sub.add_parser("daily", help="AI 羊毛日报：抓取 → 核对 → 出稿（可选建草稿/非群发发布）")
    dy.add_argument("--date", default="", help="YYYY-MM-DD，缺省今天")
    dy.add_argument("--publish", action="store_true", help="建草稿后按 --channel 发布（默认 ui）")
    dy.add_argument("--channel", default="ui", choices=["draft", "freepublish", "ui", "auto"],
                    help="发布通道：draft 只留草稿箱 / freepublish 官方发布接口 / "
                         "ui 后台点发表 / auto 先 freepublish 没权限再退 ui（无群发通道）")
    dy.add_argument("--only", default="main", choices=["main", "poster", "all"],
                    help="发布哪一篇：main 正刊 / poster 贴图稿 / all 两篇")
    dy.add_argument("--scan-wait", type=int, default=0, help="等待微信验证二维码扫码的秒数")
    dy.add_argument("--retries", type=int, default=0, help="发布失败后的重试次数")
    dy.add_argument("--backoff", type=int, default=60, help="首次重试等待秒数，之后翻倍")
    dy.add_argument("--cards", default="", help="福利库 CSV 路径")
    dy.add_argument("--out", default="", help="产物输出目录")
    dy.add_argument("--limit", type=int, default=6, help="当天上版条数")
    dy.add_argument("--no-live", action="store_true", help="跳过在线核实（离线演练用）")
    dy.add_argument("--no-discover", action="store_true", help="不联网抓多来源线索，只用福利库存量")
    dy.add_argument("--verify-limit", type=int, default=24, help="单次最多抓多少个活动页取证")

    gen = sub.add_parser("daily-gen", help="只出稿（多来源抓取 + 交叉核对 + 长图）")
    gen.add_argument("--date", default="")
    gen.add_argument("--cards", default="")
    gen.add_argument("--out", default="")
    gen.add_argument("--limit", type=int, default=6)
    gen.add_argument("--no-live", action="store_true", help="跳过在线核实（离线演练用）")
    gen.add_argument("--no-discover", action="store_true", help="不联网抓多来源线索")
    gen.add_argument("--verify-limit", type=int, default=24)

    logp = sub.add_parser("daily-log", help="发布日志汇总（按天统计成功/失败/通道）")
    logp.add_argument("--days", type=int, default=7)
    logp.add_argument("--json", action="store_true", help="输出完整明细而不是摘要")
    logp.add_argument("--failures", action="store_true", help="只列失败记录")

    sch2 = sub.add_parser("schedule-daily", help="注册 06:00 出稿 + 07:00 建草稿计划任务（默认草稿箱，不发布）")
    sch2.add_argument("--gen-time", default="06:00")
    sch2.add_argument("--pub-time", default="07:00")
    sch2.add_argument("--prefix", default="WeChatMP-Daily")
    sch2.add_argument("--scan-wait", type=int, default=0)
    sch2.add_argument("--channel", default="draft", choices=["draft", "freepublish", "ui"],
                      help="07:00 任务的通道；默认 draft 只落草稿箱（无群发通道）")
    sch2.add_argument("--dry-run", action="store_true")

    uns = sub.add_parser("unschedule-daily", help="删除上述两个计划任务")
    uns.add_argument("--prefix", default="WeChatMP-Daily")

    mem = sub.add_parser("member", help="会员体系：授权注册 + 每日直链限次")
    mem.add_argument("action", choices=["serve", "init", "config", "check", "stats", "quota", "simulate"],
                     help="serve 启动服务 / init 初始化 / config 写入配置 / check 校验下载库 / "
                          "stats 统计 / quota 查额度 / simulate 本地回放")
    mem.add_argument("--host", default="0.0.0.0")
    mem.add_argument("--port", type=int, default=8890)
    mem.add_argument("--base-url", default="", help="对外访问地址，如 https://api.example.com")
    mem.add_argument("--reply-mode", default="", choices=["", "custom", "passive"],
                     help="custom 客服消息（默认）/ passive 被动回复")
    mem.add_argument("--data-dir", default="", help="数据目录，缺省 ~/.wechat-mp")
    mem.add_argument("--token", default="", help="服务器配置 Token")
    mem.add_argument("--limit", type=int, default=0, help="每日直链上限，0 表示不改")
    mem.add_argument("--admin-openids", default="", help="管理员 openid，逗号分隔")
    mem.add_argument("--inbound-ips", default="", help="仅接受这些来源 IP，逗号分隔")
    mem.add_argument("--aes-key", default="", help="安全模式 EncodingAESKey")
    mem.add_argument("--openid", default="", help="quota / simulate 使用")
    mem.add_argument("--text", default="", help="simulate 回放的消息内容")
    mem.add_argument("--days", type=int, default=7)
    mem.add_argument("--history", type=int, default=0, help="quota 附带最近 N 天记录")
    return p


def cmd_run(pipeline: str) -> dict:
    data = json.loads(Path(pipeline).read_text(encoding="utf-8"))
    drafts = data.get("drafts") or [data]
    results = []
    for item in drafts:
        res = service.create_draft(**item)
        results.append(res)
        if data.get("auto_publish") and res.get("ok"):
            results[-1]["publish"] = service.publish(res["media_id"], mode=data.get("publish_mode", "auto"))
    return {"ok": all(r.get("ok") for r in results), "results": results}


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    if args.cmd == "setup":
        from . import setup as setup_mod

        res = setup_mod.run(write_mcp=args.write_mcp, mcp_path=args.mcp_path,
                            verify=not args.no_verify)
        _print(res)
        return 0 if res.get("ok") else 6
    elif args.cmd == "rules":
        if args.full or args.json:
            _print(rules_mod.as_dict())
        else:
            print(rules_mod.full_text())
        return 0
    elif args.cmd == "config":
        _print(service.save_config(args.app_id, args.app_secret, author=args.author, source_url=args.source_url))
    elif args.cmd == "login":
        from .login import run as login_run

        _print(login_run(headless=args.headless, skip_health=args.skip_health,
                         auto_whitelist=not args.no_whitelist))
    elif args.cmd == "status":
        _print(service.config_status())
    elif args.cmd == "health":
        out = service.health(probe=not args.no_probe)
        _print(out)
        return 0 if out.get("ok") else 3
    elif args.cmd == "cover":
        _print(service.make_cover(args.title, subtitle=args.subtitle, palette=args.palette,
                                  tag=args.tag, out_path=args.out))
    elif args.cmd == "render":
        res = service.render_article(args.source if not args.text else args.source, theme=args.theme)
        if args.out and res.get("ok"):
            Path(args.out).write_text(res["html"], encoding="utf-8")
            res["written_to"] = str(Path(args.out).resolve())
        _print(res)
    elif args.cmd == "draft":
        md = args.text or args.md
        _print(service.create_draft(title=args.title, markdown_text=md, html=args.html, digest=args.digest,
                                    cover_path=args.cover, lead=args.lead, palette=args.palette,
                                    theme=args.theme, author=args.author, content_source_url=args.source_url,
                                    base_dir=args.base_dir, open_comment=args.open_comment))
    elif args.cmd == "drafts":
        _print(service.list_drafts(count=args.count, offset=args.offset))
    elif args.cmd == "publish":
        _print(service.publish(args.media_id, mode=args.mode, tag_id=args.tag_id or None,
                               confirm=args.confirm))
    elif args.cmd == "publish-latest":
        _print(service.publish_latest_draft(mode=args.mode, tag_id=args.tag_id or None,
                                            confirm=args.confirm))
    elif args.cmd == "publish-article":
        _print(service.publish_article(
            title=args.title, markdown_text=args.text or args.md, cover_path=args.cover,
            palette=args.palette, theme=args.theme, base_dir=args.base_dir,
            mode=args.mode, require_mass=args.require_mass, confirm=args.confirm,
        ))
    elif args.cmd == "mass-status":
        _print(service.mass_status(args.msg_id))
    elif args.cmd == "account":
        _print(service.account_info())
    elif args.cmd == "delete":
        _print(service.delete_draft(args.media_id))
    elif args.cmd == "schedule":
        _print(service.schedule(action=args.action, time_str=args.time, task_name=args.name,
                                config_path=args.config, dry_run=args.dry_run))
    elif args.cmd == "workflow":
        src = args.source
        if args.text:
            text = src
        else:
            text = Path(src).read_text(encoding="utf-8", errors="ignore")
        res = service.article_to_workflow(text, title=args.title, out_dir=args.out_dir)
        print(res.pop("plain_text"))
        _print({k: v for k, v in res.items() if k != "plain_text"})
    elif args.cmd == "run":
        _print(cmd_run(args.pipeline))
    elif args.cmd == "serve":
        from .server import run as run_server

        run_server()
    elif args.cmd == "member":
        from .member import cli as member_cli

        data_dir = Path(args.data_dir) if args.data_dir else None
        if args.action == "serve":
            member_cli.cmd_serve(data_dir=data_dir, host=args.host, port=args.port,
                                 base_url=args.base_url, reply_mode=args.reply_mode)
            return 0
        if args.action == "init":
            _print(member_cli.cmd_init(data_dir))
        elif args.action == "config":
            _print(member_cli.cmd_config(
                data_dir=data_dir, token=args.token, base_url=args.base_url,
                daily_direct_limit=args.limit or None, admin_openids=args.admin_openids,
                inbound_ips=args.inbound_ips, encoding_aes_key=args.aes_key,
                reply_mode=args.reply_mode,
            ))
        elif args.action == "check":
            res = member_cli.cmd_check(data_dir)
            _print(res)
            return 0 if res.get("ok") else 5
        elif args.action == "stats":
            _print(member_cli.cmd_stats(data_dir, days=args.days))
        elif args.action == "quota":
            if not args.openid:
                _print({"ok": False, "error": "缺少 --openid"})
                return 2
            _print(member_cli.cmd_quota(args.openid, data_dir, history=args.history))
        elif args.action == "simulate":
            if not args.text:
                _print({"ok": False, "error": "缺少 --text"})
                return 2
            _print(member_cli.cmd_simulate(args.text, openid=args.openid or "demo-openid", data_dir=data_dir))
    elif args.cmd in ("daily", "daily-gen"):
        import os
        from datetime import date as _date

        from . import daily as daily_mod

        d = _date.fromisoformat(args.date) if args.date else None
        if args.cmd == "daily-gen":
            res = daily_mod.generate(d, cards_path=args.cards, out_root=args.out, limit=args.limit,
                                     live=not args.no_live, discover_on=not args.no_discover,
                                     verify_limit=args.verify_limit)
            _print(res)
            return 0 if res.get("ok") else 4
        # 计划任务里工作目录可能不是仓库根，先把结算路径写进日志，出问题能对上号
        if args.cards:
            os.environ["WECHAT_MP_CARDS"] = args.cards
        if args.out:
            os.environ["WECHAT_MP_DAILY_OUT"] = args.out
        res = daily_mod.run_daily(d, publish=args.publish, scan_wait=args.scan_wait,
                                  only=args.only, retries=args.retries, backoff=args.backoff,
                                  live=not args.no_live, discover_on=not args.no_discover,
                                  verify_limit=args.verify_limit, channel=args.channel)
        _print(res)
        return 0 if res.get("ok") else 4
    elif args.cmd == "daily-log":
        from . import daily as daily_mod
        from . import publish_log

        if args.json:
            recs = publish_log.read(daily_mod.state_dir(), days=args.days)
            if args.failures:
                recs = [r for r in recs if not r.get("ok")]
            _print({"ok": True, "days": args.days, "records": recs})
        elif args.failures:
            # 排障视角：只关心哪天哪步炸了，别被一堆成功记录淹掉
            summ = publish_log.summary(daily_mod.state_dir(), days=args.days)
            only = {d: {"fail": s["fail"], "failures": s["failures"]}
                    for d, s in summ["by_day"].items() if s["fail"]}
            _print({"ok": True, "days": args.days,
                    "by_day": only, "total_fail": sum(v["fail"] for v in only.values())})
        else:
            _print({"ok": True, "days": args.days,
                    "summary": publish_log.summary(daily_mod.state_dir(), days=args.days)})
        return 0
    elif args.cmd == "schedule-daily":
        from . import daily as daily_mod

        res = daily_mod.register_tasks(gen_time=args.gen_time, pub_time=args.pub_time, prefix=args.prefix,
                                       scan_wait=args.scan_wait, channel=args.channel,
                                       dry_run=args.dry_run)
        _print(res)
        return 0 if res.get("ok") else 5
    elif args.cmd == "unschedule-daily":
        from . import daily as daily_mod

        res = daily_mod.unregister_tasks(prefix=args.prefix)
        _print(res)
        return 0 if res.get("ok") else 5
    else:  # pragma: no cover
        raise SystemExit(f"未知命令：{args.cmd}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
