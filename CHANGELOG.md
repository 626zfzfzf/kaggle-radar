# 更新日志

本项目遵循 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，
版本号遵循 [语义化版本](https://semver.org/lang/zh-CN/)。

## [Unreleased]

## [1.0.0] - 2026-12-04

首个可发布版本。

### Added

- 比赛管理：用 slug 或链接添加比赛，自动读取指标名与指标方向（越高/越低越好）
- 自动读取本人的最佳公开分数与当前排名（`competitions` / `submissions` 官方接口）
- 被超越提醒：从公开排行榜找出**分数比你高且此前未记录**的队伍，记录队名、分数与名次
- 排名下滑提醒：名次变差时单独提醒，即使排行榜接口临时不可用也能工作
- 本地 Web 界面（原生 HTML/CSS/JS，无框架、无构建步骤）
- 微信推送：企业微信群机器人 / Server酱 / PushPlus / 自定义 Webhook，一轮扫描聚合成一条
- 扫描节奏控制：可配置间隔（下限 15 分钟）、±15% 随机抖动、请求之间停顿、一键暂停自动扫描
- 凭据校验：区分"已配置"与"已失效"，启动时自动验证一次，过期时界面提示重新生成
- `--diagnose` 自检：逐项报告鉴权、比赛接口、排行榜接口及其解析结果
- 40 个离线测试，含官方接口响应结构固件

### 设计取舍

- **只调用 Kaggle 官方 v1 REST API**，不抓取网页、不模拟浏览器、不绕过风控。
  代价是无法得知"具体哪份 notebook 超过你"，只能到"队伍 + 分数 + 名次"这一层。
- 零第三方依赖：仅使用 Python 标准库。
- 数据全部保存在本机 SQLite，token 在界面上只回显末 4 位。

[Unreleased]: https://github.com/626zfzfzf/kaggle-radar/compare/v1.0.0...HEAD
[1.0.0]: https://github.com/626zfzfzf/kaggle-radar/releases/tag/v1.0.0
