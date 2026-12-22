# omg

A 股行情与 AI 复盘助手：本地行情取证，大模型问答与今日复盘。

核心资产是项目内置的一组 AI skills（`stocks/ai/bundled_skills/`）：在支持读取 SKILL.md 的 agent 中，直接说一句自然语言，agent 按 skill 里的取证流程调用本地行情工具，输出结构化结论。

## 核心用法

### 1. 看行情

```sh
omg list
```

指数 + 自选实时快照。

### 2. 直接提问

```sh
omg chat                    # 交互式对话
omg chat "半导体今天强不强"  # 带首问，问完继续对话
omg chat --research         # research 模式：提高 tool 预算，多步取证
```

直接问行情相关问题，结论来自本地 tools 取证。

### 3. 题材库与问财

```sh
omg theme                 # 东财题材库：今日机会 / 近期热点 / 热门主题 / 个股风向标
omg wencai "今日涨停"      # 问财自然语言查询（同花顺），如 概念成分 / 连板梯队
```

问财默认匿名访问；若触发限流或登录墙，可在 `.env` 配置 `OMG_WENCAI_COOKIE`（浏览器登录后复制 Cookie）兜底。

### 4. 内置 skills：自动加载 / 手动加载

内置 skills 随项目分发在 `stocks/ai/bundled_skills/`（`omg-daily-review` 日复盘、`omg-theme-research` 主题研究）。若存在 `.cursor/skills/*/SKILL.md`，会优先加载用于本地覆盖；它不是项目运行的必要依赖。加载方式有两种：

**自动加载**：首问命中关键词即自动注入对应 skill，无需指定。

```sh
omg chat "帮我复盘一下今天"        # 命中「帮我复盘」→ omg-daily-review
omg chat "深挖一下板块 半导体"     # 命中「深挖板块」→ omg-theme-research
```

触发词见各 skill 的 frontmatter description（如「复盘一下 / 今日复盘 / 做个复盘 / 今天怎么看」；裸词「复盘」不触发）。

**手动加载**：显式指定，优先级高于自动匹配；不再做关键词判断。

```sh
omg chat --list-skills                 # 查看可用 skills
omg chat --skill omg-daily-review      # 强制挂载日复盘
omg chat --skill omg-theme-research    # 强制挂载主题研究
```

两种方式挂载后，skill 会把取证流程注入 system（按需调本地行情 tools：mood / style / rot / crowd / etf / hot / strength / leaders / list / rank / theme / wencai / watch_advice），并同时打开 research（更多 tool 预算）。日复盘的内容模板为：结论 / 依据 / 涨跌榜 / 近期强势 / 自选操作建议 / 风险 / 操作建议 / 关注建议 / 底部启动 / 推荐关注。其中 `leaders` 专门做 S 点：取近 10 日涨幅前 N 的题材龙头，用当日开/高/低/收算最大涨幅、收盘涨幅、回落 pp、触板开板，输出「未触发 / S点预警 / S点确认（分时）」，补收盘宽度看不到的龙头负反馈。

日复盘首次提问会一次取齐 10 项行情，再由模型按主线和候选补查龙头、问财、新闻。普通追问沿用上下文。批量行情独立于 research 的 16 次补充工具额度。轮动首批每组给前 10 名与总数，`rot` 可取完整明细。单轮共享同源行情，已完成交易日的情绪四池保存在用户数据目录的 `mood_history.json`，当天不落盘。现有行情工具仍有进程内短缓存，默认 300 秒。

**日复盘自选**　配置同花顺后，日复盘直接读取云端星标组「我的自选」，无需启动工作台。行情摘要和逐股分析共用本轮名单与腾讯报价，补查时复用成功项。仅在未配置账号或分组不存在时使用 `stocks/my_list.txt` 的 `# 自选`。分组为空时保持为空，登录或网络异常时报告取数失败。工作台当前选中的分组不影响复盘，`omg list` 和 `omg notice` 仍读原文件。股票可写成六位代码或带 `.SH`、`.SZ`、`.BJ` 后缀的代码，北交所 920 段按北京市场查询。

```sh
python -m stocks.ai.daily_review  # 只取行情，标准输出含自选数据，耗时输出到 stderr
OMG_REVIEW_TIMING=1 python main_controller.py chat "今日复盘"  # 用项目 Python 查看行情与模型耗时
```

### 5. 日复盘 HTML（默认交付）

日复盘默认交付固定版式 HTML，不再把 Markdown 全文当最终结果。HTML 外壳与样式在 `stocks/templates/daily_review.html`，渲染器：

```sh
market_json="$(mktemp)"
python -m stocks.ai.daily_review > "$market_json"
# 根据本次行情编写 output/review_body.html 后执行
python scripts/render_daily_review.py output/review_body.html \
  --evidence "$market_json" --archive --open
rm -f "$market_json"
```

`review_body.html` 是 HTML 片段，需包含 8 个 section：结论 / 盘面仪表 / 主线与轮动 / 涨跌榜 / 近期强势 / 自选操作建议 / 底部启动与推荐关注 / 风险与动作。渲染器会自动补全 CSS/JS 外壳，并按 `<运行日>_复盘/<数据日>_复盘.html` 归档到桌面。`omg chat` 启用日复盘 skill 时也会在回答完成后自动落成 HTML；设置 `OMG_CHAT_HTML=0` 可关闭。

上例的 `market_json` 指向本轮 `python -m stocks.ai.daily_review` 的标准输出文件。文件包含自选数据，仅在本地临时使用。渲染器从证据读取交易日，核对可定位到具体股票的简称、行情、三日偏离、空间和规则动作，冲突项标记为数据缺口。没有行情 JSON 时可使用 `--date 2026-10-27` 或正文中的「数据日」标记，此时只能核对本地简称和可从正文直接判断的规则矛盾。

普通追问不会重新生成复盘。需要更新时明确说「今日复盘」或「帮我复盘」。风格按四指数共同日期计算，个股超额单独对齐沪深 300。龙头信号保留原名次，以计划人数计算扩散比例，日线推断的开板只作近似。强势榜和启动榜的下跌股若缺少关键量能或均线、无法判断回落性质，原本的「低吸」「追高」改为「待核实」。已有独立风险依据的「不参与」优先。

## 其他命令

除上面的主路径外，还保留这些传统 CLI 命令：

| 命令 | 说明 |
| --- | --- |
| `omg init` | 初始化自选文件与股票基础数据（安装后执行一次） |
| `omg hot` | 概念强度 Top10（近 10 日超额收益与成交额加权） |
| `omg rot` | 近 5 日板块轮动：回流优先 / 升温接力 / 放弃观察 |
| `omg crowd` | 行业交易拥挤度（近 5 日成交额占比在实际历史区间中的分位） |
| `omg etf` | 主题 ETF 短线 / 中线状态与量价点评 |
| `omg mood` | 涨停四池的市场情绪阶段 |
| `omg style` | 大小盘 / 科技 / 红利风格结构 |
| `omg notice` | `# 查看` 列表的实时行情 |
| `omg -k 半导体 人工智能` | 概念板块强度曲线，支持多个板块对比 |
| `omg filter` | 全市场日线筛选（交互式，当前策略：趋势回调企稳） |
| `omg copy` | 把 `# 自选` 同步到 shell 环境变量 `OMG_COPY_TARGET_PATH` 指定的文件 |

`omg filter` 首次运行会拉取全市场约 200 个交易日的日线并落库，耗时较长；之后按交易日增量更新，日线缓存在 `stocks.db`（见「数据与缓存」），体积可能达到数百 MB。运行后按菜单提示选择策略（当前仅 1 个），按 ESC 退出。

筛选使用当期名单，排除 ST、退市、身份不明、缺目标日行情及历史不足 60 根的股票。盘中只读上一已收盘交易日。历史名单和 ST 状态需按当时的数据另行核对。触发路径（完整触发、修复入选）与候选分级（标准企稳、高风险修复）分别显示，弱项不改变原分级。趋势门槛通过后固定为 50 分，总分反映规则匹配程度，不能解释为胜率或预期收益。

### 6. 同花顺自选工作台（可选 Web UI）

同花顺没有面向个人开发者公开的正式自选股 API。本功能通过可选三方库 `ths-favorite` 访问其客户端接口，不保证实时性，也可能因同花顺接口变更而失效。

安装可选依赖：

```sh
python -m pip install -e '.[ths]'
```

请使用运行工作台的同一个 Python 环境，推荐虚拟环境。凭据子进程使用 Python 隔离模式，不加载 `PYTHONPATH` 或 `pip --user` 的用户级依赖。

在 `.env` 中配置同花顺凭据：

```sh
OMG_THS_USERNAME=你的账号
OMG_THS_PASSWORD=你的密码
```

也可以直接配置 Cookie，配置后优先于账号密码：

```sh
OMG_THS_COOKIES=userid=...; sessionid=...
```

修改 `.env` 后需要重启 `omg web` 才会重新读取。

启动本机工作台：

请在已安装本项目及 `.[ths]` 可选依赖的 Python 3.10–3.13 环境中启动。使用虚拟环境时，先在终端激活它，再运行以下命令。

```sh
omg web
```

也可以在同一个终端运行 `python scripts/ths_web.py`。双击启动器时，图形界面可能使用另一套 Python。只有下列命令能找到已安装项目依赖的环境时才适合双击。

- macOS 的 `scripts/start_ths_web.command` 使用 `python3`。
- Windows 的 `scripts/start_ths_web.bat` 优先使用 `py -3`，找不到时使用 `python`。

浏览器会打开 `http://127.0.0.1:8765`。工作台仅监听本机回环地址。使用同一同花顺账号时，分组和自选股可在不同设备上查看。打开工作台会自动拉取一次云端数据。页面已打开时，点「同步自选」获取其他设备上的修改。

**市场概况**　顶部指数下方显示沪深京 A 股的上涨、平盘、下跌家数和累计成交额。数据来自东方财富，时间取三地行情中最早的时点。缺少任一市场或交易日不一致时显示横线。分组名旁的涨跌统计只计算本组有报价的标的。

**看行情**　点分组看腾讯行情快照，点表头切换排序。点股票名称或小图打开详情，可切换「分时」和「日 K」。分时图按新浪分钟行情绘制，虚线表示昨收，午休时段折叠。行情可能延迟，缺少分时或与报价日期不一致时显示横线。右下角刷新市场概况、行情和分时，右上角「同步自选」重新读取同花顺分组。

**日 K**　最多显示最近 60 个交易日。鼠标悬停、触屏滑动或聚焦图表后按左右方向键，查看当日开高低收和 MA5、MA10、MA20。均线按收盘价计算，历史不足时留空。沪深股票和 ETF 优先用腾讯前复权日线，北交所用新浪不复权日线，实际口径见图表右上方。

**找股票**　按 `/` 在当前分组里搜索。点「添加股票」可按名称、代码、拼音首字母搜索，也可一次粘贴多个代码。搜索使用本机股票基础库和 ETF 目录，候选不完整时可输入完整市场后缀。

**管理分组**　左侧「＋」新建云端分组，右上角「管理」可复制到新云端分组或删除自定义分组。复制时先在同花顺建组，再把来源组的股票加入新组。两组之后各自独立。同花顺接口暂不支持云端分组改名。

**调整自选**　点「添加股票」向当前分组加股，点行尾减号从本组移除。点行尾文件夹或详情中的「修改分组」，可将同一只股票加入多个云端组，取消勾选可移出对应分组。保存只提交本次改动，同一组内不重复。同一次调整既有加入又有移除时，先确认所有新增，再执行移除。勾选多行仍可批量复制、移动或移除。

**同步规则**

- 分组和股票编辑会立即提交给同花顺，页面显示云端回读结果。多只股票逐只处理，中途失败可能已有部分生效。
- 自动同步失败时，已有的同账号缓存仅可查看。写入结果不确定、升级旧缓存或切换账号后，须先同步成功才能继续编辑。
- 旧版本创建的本地复盘副本仍保留在原文件中，不在工作台展示，也不会上传到同花顺。工作台不再设置日复盘的自选来源。

缓存用账号标识的摘要区分来源。密码登录使用用户名，Cookie 登录优先使用 `userid`，缺少 `userid` 时更换 Cookie 也需要刷新。切换登录方式后同样需要刷新。分组按同一账号下的云端 ID 识别，分组改名不影响绑定。

批量添加股票时，页面只统计本次提交前没有、保存后已回读确认的股票。ETF 的市场标签显示为 SH、SZ。同步时使用同花顺原始后缀，例如 `510300.SHETF`、`159949.SZETF`。

安全边界：

- 账号、密码、Cookie 从环境变量读取，`.env` 补充未设置的值；`.env` 已由 `.gitignore` 排除，macOS/Linux 建议执行 `chmod 600 .env`。
- 登录所得 Cookie 保存在 Web 进程内存中，调用三方库时通过 stdin 传给子进程，不写回 `.env` 或三方库的 Cookie 缓存。
- 子进程忽略 Python 环境路径注入，加载三方模块时校验安装路径；关闭三方库日志，仅通过 JSON 返回结果和脱敏后的错误。
- 子进程对 `requests.Session.request` 的调用校验六个同花顺 HTTPS 主机，并禁用自动重定向；这是请求层限制，不是操作系统沙箱，子进程仍拥有当前用户的文件与网络权限。
- `requests` 版本约束为 `>=2.32.4,<2.33`，覆盖 CVE-2024-47081 的修复版本；这不是完整依赖锁定或全部漏洞审计。
- 云端缓存位于用户数据目录，POSIX 系统按 `0600` 写入。Windows 的访问隔离依赖用户目录 ACL。
- 分组删除会立即应用到同花顺；“我的自选”本身不可删除。
- 动态分组按只读处理。
- 云端缓存保存在独立的 `ths_watchlist.json`，不会改写现有 `stocks/my_list.txt`。
- 查询报价、分时和日 K 时，向腾讯行情或新浪财经发送公开证券代码。市场概况仅向东方财富查询三个固定指数。首次打开添加窗口时向东方财富读取 ETF 目录。以上请求均不携带同花顺凭据和分组名称，搜索词只在浏览器内匹配。
- HTML、CSS、JavaScript 分离，页面通过本机 JSON API 读取数据，不把个人数据内嵌进 HTML。
- 三方库作为可选依赖安装，不复制其源码进本仓库。

## 安装

Python 3.10–3.13。

```sh
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
pip install -e .
omg init
```

`omg init` 会在 `stocks/my_list.txt` 不存在时从示例生成，并下载股票名称 / 代码索引。

`TA-Lib` 若编译失败，需先装系统依赖。

## 配置

复制 `.env.example` 为 `.env`，填入：

```sh
OMG_LLM_BASE_URL=https://your-endpoint/v1
# 必填
OMG_LLM_API_KEY=sk-...
OMG_LLM_MODEL=your-model
# 可选，秒，1..600；不填默认 60
OMG_LLM_TIMEOUT=120
```

其他可选配置（shell 环境变量；`omg chat` 也会读取 `.env` 中的同名项）：`OMG_SEARCH_MAX_RESULTS`（web_search 条数，默认 5，1..20）、`OMG_MOOD_DAYS` / `OMG_STYLE_DAYS`（趋势天数，默认 8）、`OMG_ETF_MAX`（只扫前 N 只 ETF，便于快速试跑）、`OMG_CHAT_HTML=0`（关闭 `omg chat` 日复盘自动落 HTML）。`OMG_DISABLE_DOTENV=1` 只能通过 shell 环境变量设置，用于跳过 `.env`。

除 `omg chat` 外，其他命令不需要配置大模型。

自选文件 `stocks/my_list.txt`（已 gitignore）：`# 自选` 下每行一支股票，名称 / 代码 / 拼音缩写均可；`# 查看` 为 `omg notice` 读取的次要观察列表。

## 数据与缓存

- 行情依赖：`adata`、`akshare`、`pandas`、`TA-Lib`；问财 token 生成依赖 `py-mini-racer`
- 股票基础数据、全市场日线（`omg filter` 使用）与更新标记等缓存位于用户数据目录（shell 环境变量 `OMG_DATA_DIR` 可覆盖，必须是绝对路径）；其中 `stocks.db` 为 SQLite
  - macOS: `~/Library/Application Support/omg/`
  - Linux: `${XDG_DATA_HOME:-~/.local/share}/omg/`
  - Windows: `%LOCALAPPDATA%\omg\`

## 免责声明

仅供学习、研究与个人工作流自动化，**不是**投资建议或交易指令。

## License

MIT
