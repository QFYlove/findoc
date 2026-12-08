# 把 findoc 交给 agent 使用

本文说明 findoc 作为 skill 交给 agent（Ducc、Claude Code 或其他支持工具调用的 agent）时，怎么接入、agent 怎么调用，以及哪些决策由人来做。

> MVP 阶段先实现 Web 页面和 CLI。本文描述的接入方式都基于 CLI，不需要额外开发；MCP Server 是后续扩展。

## 1. 原理

agent 不操作网页，而是调用 `findoc` 命令行，靠三样东西完成整个流程：

| 组成 | 作用 |
|---|---|
| `skills/findoc/SKILL.md` | 告诉 agent 什么时候用、步骤是什么、哪些事必须问用户 |
| `findoc ... --json` | 每一步都是一条命令，输出结构化 JSON |
| 返回中的 `state` / `error.code` / `next_actions` | agent 据此决定下一步，不用解析自然语言 |

Web 页面和 CLI 调用的是同一套 `core` 代码，所以 agent 跑出来的结果与人在页面上操作的结果一致。agent 跑完的运行目录 `runs/{run_id}/`，也可以在 Web 页面上打开继续操作，反过来同样可以。

## 2. 接入步骤

### 2.1 安装 findoc

```bash
cd /path/to/end
uv sync
cp env.example .env         # 填入 DEEPSEEK_API_KEY
uv run findoc --help        # 确认可用
```

如果希望在任意目录都能调用：

```bash
uv tool install --editable .
```

### 2.2 放置 skill

Ducc 和 Claude Code 都按目录发现 skill，二选一：

| 范围 | 路径 |
|---|---|
| 只在本项目中可用 | `end/.claude/skills/findoc/SKILL.md` |
| 所有项目都可用 | `~/.claude/skills/findoc/SKILL.md` |

```bash
# 项目级（建议用软链接，SKILL.md 更新后自动同步）
mkdir -p .claude/skills
ln -s ../../skills/findoc .claude/skills/findoc
```

放好后重启会话。用户说“帮我整理这几家银行年报的数据”这类话时，agent 会根据 `description` 自动加载这个 skill；也可以直接输入 `/findoc` 调用。

### 2.3 授权命令

为避免每条命令都弹出确认，可以在 `.claude/settings.json` 中只放行 findoc：

```json
{
  "permissions": {
    "allow": ["Bash(findoc:*)", "Bash(uv run findoc:*)"]
  }
}
```

只放行 `findoc`，不要放行任意 Bash 命令。

### 2.4 其他 agent 框架

不使用 skill 机制的框架（如自建的 function calling agent）有两种接法：

1. **包装成工具**：每条 CLI 命令定义为一个工具，执行时调用 `findoc <cmd> --json` 并返回 stdout。工具说明直接取自 SKILL.md 对应段落。
2. **直接调用 Python**：`from core import run, discover, ...`，函数签名与 CLI 一一对应，返回同样的 JSON 结构。

## 3. 决策点与自主程度

流程中有三个决策点，每个都可以选择由谁来做：

| 决策点 | 默认（推荐） | 用户说“你自己处理”时 |
|---|---|---|
| 选文档 | agent 展示推荐结果，用户确认 | `select --auto` |
| 定字段 | agent 用表格展示字段，用户确认或增删 | `schema confirm` 直接采用 |
| 复核 | 错误级问题问用户；有原文支持的警告由 agent 处理 | 同左，**错误级问题仍然要问用户** |

错误级问题始终保留给人决定，因为这类问题通常意味着数据可能是 AI 编造的，或格式根本不对。agent 的每次处理都会记录为 `by: agent` 并附带理由，出现在报告的“校验与复核”页里，事后可以审计。

## 4. 示例对话

```
用户：帮我对比一下这三家的理财产品费率
      https://bank-a.example.com/wealth  https://bank-b.example.com/...  https://...

agent：[findoc new --goal "对比三家银行理财产品费率" --json]
       [findoc discover r_1117_a1b2 URL1 URL2 URL3 --json]
       找到 14 份候选文档，推荐以下 3 份：
       1. A 银行 稳享 90 天产品说明书（理由：含完整费率表）
       2. ...
       是否用这 3 份？

用户：可以

agent：[select → parse → schema propose]
       识别为“理财产品说明书”，建议提取以下字段：
       | 字段 | 类型 | 单位 |
       | 销售服务费率 | 百分比 | %/年 |
       | 固定管理费率 | 百分比 | %/年 |
       | 托管费率 | 百分比 | %/年 |
       | 业绩比较基准 | 文本 | — |
       | 产品期限 | 数值 | 天 |
       需要增删吗？

用户：加上起购金额

agent：[修改 schema.json → schema confirm --file → extract]
       提取完成，有 1 个错误、2 个警告。
       错误：B 银行的托管费率提取值为 2.5%，但原文中找不到这段引用。
       原文第 4 页相关内容为“托管费率 0.025%/年”。应该改为 0.025% 吗？

用户：改

agent：[resolve i1 --action edit --value 0.025 ...]
       [两个警告有原文支持，accept 并记录理由]
       [report]
       报告已生成：runs/r_1117_a1b2/report.xlsx
       - A 银行综合费率最低，为 0.45%/年
       - ...
       另有 2 个警告由我确认，理由已记录在“校验与复核”页。
```

## 5. 接入后的验收

接入后用 `tests/fixtures/` 里的 3 份样例文档跑一遍，检查以下几点：

- [ ] agent 能根据用户的自然语言请求自动触发 skill
- [ ] 每条命令都带了 `--json`
- [ ] 选文档、定字段两处停下来询问了用户（用户没有授权自动时）
- [ ] 错误级问题没有被 agent 自行 accept
- [ ] 汇报中的数字都能在 Excel 报告中找到
- [ ] 遇到 `BLOCKED_BY_SITE` 时，引导用户上传文件，而不是尝试绕过

## 6. 后续：MCP Server

如果要让不支持 skill 目录、但支持 MCP 的客户端使用，可以在 `interfaces/mcp_server.py` 中把每条 CLI 命令注册为一个 MCP 工具。工具名、参数、返回结构与 CLI 保持一致，SKILL.md 无需改动，只需把“执行命令”改为“调用工具”。
