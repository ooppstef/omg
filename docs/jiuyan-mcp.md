# 可选接入韭研公社 MCP

在 Codex 或 OpenCode 中打开项目后，直接说「今日复盘」即可。也可以指定问题，例如「今日复盘，重点查一下机器人板块走强有没有新消息，附原文和发布时间」。

未配置韭研也能正常复盘。仅在需要时按下面的步骤接入一次，日常复盘不自动安装。只使用公开信息，不提供登录凭据，不上传自选清单或行情文件。补查时机和工具用法见[日复盘规则](../stocks/ai/bundled_skills/omg-daily-review/SKILL.md)。

## 首次接入

两个客户端共用一份社区维护的 [jiuyan-mcp](https://github.com/Zessi-C/jiuyan-mcp)，各自注册一次。服务会在本机运行网站脚本，仅在信任来源时安装。以下命令适用于 macOS / Linux 的 Bash 或 Zsh，需要 Git、npm 和支持 `--permission` 的 Node.js（实测 v22.22.2）。

**安装到项目外**　已有安装可跳过。以下版本与本项目联调时一致。

```bash
dir="$HOME/.local/share/mcp/jiuyan-mcp"
git clone https://github.com/Zessi-C/jiuyan-mcp.git "$dir" &&
  git -C "$dir" checkout --detach 2ddf1c3be32cded68fb9852dfd97a74b88b5db6a &&
  npm --prefix "$dir" ci --omit=dev --ignore-scripts --registry=https://registry.npmjs.org --replace-registry-host=always
```

**准备启动命令**　安装路径不同时修改 `dir`。下列命令清空服务继承的环境变量，限制文件读写范围，仍允许联网。

```bash
dir="$HOME/.local/share/mcp/jiuyan-mcp"
cache="${XDG_CACHE_HOME:-$HOME/.cache}/omg-jiuyan-mcp"
mkdir -p -m 700 "$cache"
jiuyan_cmd=(/usr/bin/env -i "TMPDIR=$cache" "$(command -v node)" --permission
  "--allow-fs-read=$dir" "--allow-fs-read=$cache" "--allow-fs-write=$cache" "$dir/src/index.js")
```

**注册与验证**　在同一终端按所用客户端执行。先在项目根目录检查，已有 `jiuyan` 时跳过注册。下表的注册命令对当前用户的所有项目生效。

| 客户端 | 检查命令与预期结果 | 首次注册 |
| --- | --- | --- |
| Codex | `codex mcp get jiuyan` 显示已启用 | `codex mcp add jiuyan -- "${jiuyan_cmd[@]}"` |
| [OpenCode](https://opencode.ai/docs/mcp-servers/) | `opencode mcp list` 显示 `jiuyan connected` | `opencode mcp add --global jiuyan -- "${jiuyan_cmd[@]}"` |

macOS 只装了 OpenCode 桌面版时，可用 `/Applications/OpenCode.app/Contents/Resources/opencode-cli` 替代 `opencode`。切换 Node.js 版本后，若原路径已失效，需更新客户端里的 Node.js 路径。

新开会话说「用韭研 MCP 搜索机器人，只返回一篇公开文章的标题和原文链接」，确认能取到原文链接即可。
