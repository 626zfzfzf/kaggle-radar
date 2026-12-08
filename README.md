# Kaggle Radar

[![tests](https://github.com/626zfzfzf/kaggle-radar/actions/workflows/tests.yml/badge.svg)](https://github.com/626zfzfzf/kaggle-radar/actions/workflows/tests.yml)
[![license](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

> 盯着你参加的比赛，**一旦有队伍在排行榜上分数超过你，就提醒你**——并且可以推到微信。
>
> **只用 Kaggle 官方 API**，不抓页面、不模拟浏览器、不做任何绕过风控的事。

---

## 它做什么

| 做什么 | 怎么做 |
|---|---|
| 添加你在打的比赛 | 输 slug 或粘链接，程序用官方接口查比赛信息与指标方向 |
| 自动读你的分数和排名 | 官方 `submissions` 接口取你的最佳公开分数，`competitions` 接口取你的排名 |
| 发现被超越 | 官方 `leaderboard` 接口取排行榜，找出**分数比你高、之前没记录过**的队伍 |
| 提醒你 | 应用内红点 + 浏览器通知 +（可选）微信推送，附带排行榜链接 |
| 排名下滑 | 你的名次变差时也会提醒，即使排行榜接口临时拿不到 |

它会明确告诉你**谁（队名）、多少分、你当前第几名**。

---

## 合规版

Kaggle 服务条款明确禁止：

> "Crawls," "scrapes," or "spiders" any page, data, or portion of or relating to the Services or Content (**through use of manual or automated means**)

 `kaggle` 官方 CLI 用的那批 REST 接口是**明确允许**的。本工具只调用

```
GET /api/v1/competitions/list?search=<slug>                  比赛信息 + 我的排名
GET /api/v1/competitions/submissions/list/<slug>              我的提交与分数
GET /api/v1/competitions/<slug>/leaderboard/view              公开排行榜
```

**全部是 GET，全部带你自己的 token，全部是官方文档里的接口。**
不请求任何网页内部接口（`/api/i/...`）、不解析 HTML、不使用 Playwright/无头浏览器。

**没有封号风险**（不存在这类违规行为）。

代价是不知道具体是哪份 notebook 超过了你，只到队伍与分数层面。

---

## 实践

```bat
run.bat
```

浏览器自动打开 `http://127.0.0.1:8765`。

1. ⚙ → **Kaggle 账号** → 粘贴 token → **验证 token**
2. 左上输入比赛 slug 或链接 → **添加**
3. 完成。之后每小时自动比一次

---

## 配置 Kaggle token

1. 打开 Kaggle → 右上角头像 → **Settings**
2. 页面往下找 **API** → **Create New Token**（按钮也可能叫 Generate New Token）
3. 它会给你一串 `KGAT_` 开头的字符（新版）或一个 `kaggle.json` 文件（旧版）
4. 把字符串粘到 ⚙ → Kaggle 账号 → 保存 → 验证

> **安全**：token 只存在本机 `data/radar.sqlite3`，界面上只回显末 4 位，完整值不会下发到页面。
> `kaggle.json` / token 等同于账号密码，别截图、别发给任何人、别提交进 git（`.gitignore` 已排除）。
>
> token 会过期。过期后界面顶部会亮红条提示，重新生成一个粘进去即可。

---

## 需要代理的话

```json
// config.json
{ "proxy": "http://127.0.0.1:10809" }
```

或临时用命令行（优先级更高）：

```bat
python -m radar --proxy http://127.0.0.1:10809
```

---

## 提醒的判断规则

**指标方向**：RMSE / LogLoss 这类"越低越好"，Accuracy / AUC 这类"越高越好"。
官方接口只给指标**名字**，所以程序按名字推断；推断不出来会在界面标 ⚠，点一下那个标签可以手动切换方向。

**第一次扫描**只建立基线，不产生提醒。

**之后**：

| 情况 | 行为 |
|---|---|
| 排行榜上出现"分数比你高、没记录过"的队伍 | 生成提醒（队伍名 + 分数 + 你的名次） |
| 你的排名数字变大（变差） | 生成一条"排名下滑"提醒 |
| 之前记录过的队伍分数变化 | 静默更新，不重复提醒 |
| 分数没你高 | 不记录、不提醒 |

**频率**：默认每小时一次，带 ±15% 随机抖动；翻页/多请求之间会停顿。设置里最低只能填 15 分钟。

---

## 推送到微信（可选）

| 方案 | 准备 | 内容经过谁 |
|---|---|---|
| **企业微信群机器人** | 企业微信建群 → 群机器人 → 复制 Webhook | 只经过腾讯 |
| **Server酱** | 微信扫码登录 sct.ftqq.com 拿 SendKey | 第三方服务 |
| **PushPlus** | 微信扫码登录 pushplus.plus 拿 token | 第三方服务 |
| 自定义 Webhook | 任意地址，POST `{title, body, url}` | 你自己决定 |

配置：⚙ → 推送到微信 → 选渠道 → 粘密钥 → 保存 → **发送测试消息**。

推送内容只是比赛名、队名、分数和排行榜链接，**不含 token、不含账号信息**。
一轮扫描只发一条消息（多个比赛汇总），首次建基线不推送。

---

## 命令行

```bat
python -m radar --diagnose          :: 环境 + 官方接口连通性自检
python -m radar --scan-once         :: 扫一轮就退出（可配计划任务）
python -m radar --db data/x.sqlite3 :: 用另一个数据库
python -m radar --port 9000
python -m radar --proxy http://127.0.0.1:10809
python -m radar --no-open
```

自检会逐项报告。鉴权是否通过、比赛信息接口、排行榜接口、以及排行榜**解析出的字段示例**。
如果哪天 Kaggle 改了排行榜的字段名，自检里的解析出 0 条是信号。
改 `radar/kaggle.py` 里 `leaderboard()` 的候选键名即可，测试固件在 `tests/fixtures/`。

---

## 目录结构

```
kaggle-radar/
├─ run.bat                 一键启动
├─ config.example.json
├─ radar/
│  ├─ __main__.py          入口 / 命令行 / 自检
│  ├─ config.py            配置与凭据解析
│  ├─ db.py                SQLite（比赛、对手、提醒、设置）
│  ├─ kaggle.py            官方 API 客户端（唯一的数据来源）
│  ├─ notify.py            微信推送
│  ├─ scanner.py           对比逻辑 + 提醒 + 聚合推送
│  └─ web.py               HTTP 服务 + 后台轮询
├─ web/                    前端（原生 HTML/CSS/JS）
├─ tests/                  40 个离线测试 + 官方响应结构固件
└─ data/radar.sqlite3      你的数据（自动生成，已被 .gitignore 排除）
```

**零第三方依赖**：只用 Python 标准库，`pip install` 什么都不用装。

跑测试：

```bat
python -m unittest discover -s tests -v
```

---

## 已知局限

- **只知道"哪支队超过你"，不知道"哪份 notebook"**。- **排行榜接口的字段名可能变化**，程序对候选键名做了容错；实在解析不出来时，仍可靠排名下滑提醒工作。
- 私有比赛 / 团队内部排行榜需要对应权限，token 权限不够时会明确报错。
- 提醒只存本机，多设备不同步。
- **桌面通知需要页面开着**；不想开页面就配微信推送，或 `--scan-once` + 计划任务。

## 想继续加的话

1. 提醒里附上"超过你的最高分队名 + 该分数区间的 code 搜索链接"（官方链接）
2. 每天早上一封汇总：你的名次变化曲线
3. 多比赛横向对比：哪个比赛掉名次最快

---

## 免责声明

- 本项目**与 Kaggle / Google 没有隶属关系**，也未获其背书。"Kaggle" 是其各自权利人的商标，
  这里仅作描述性使用。
- 本项目只调用 Kaggle **公开文档中的 REST API**，使用**你自己**的 API token，只做读取。
  它不抓取网页、不模拟浏览器、不绕过任何风控措施。
- **刻意不实现**「按分数抓取公开 notebook」的功能：那需要读取 Code 页面，属于 Kaggle
  服务条款禁止的 automated scraping。请不要通过 fork 加回这类功能。
- 请遵守 [Kaggle 服务条款](https://www.kaggle.com/terms) 与你所参加比赛各自的规则。
  因使用本工具产生的任何后果由使用者自行承担。
- 以上不构成法律意见。

## 许可证

[MIT](LICENSE)
