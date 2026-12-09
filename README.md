# tool-output-compactor · 工具输出确定性压缩器

## 一、项目介绍

Agent 调用工具后常把整段日志、JSON 或堆栈塞进上下文，动辄上万字符。
本项目实现一个**确定性压缩层**：把超长工具输出压进字符预算，保留错误行与头尾行，
对被删内容生成可回查锚点（expand(id) 取回原文），全程不调用 LLM、规则可审计。

- 参考项目：**mksglu/context-mode** — https://github.com/mksglu/context-mode
- 出处：AI Agent GitHub Digest 2026-10-23（曾登 Hacker News 第一，官方宣称压缩工具输出 98%）http://quidproquo.cc/posts/daily/2026-10-23-ai-agent-github-digest
- 差异：context-mode 面向通用上下文压缩；本项目只做「工具输出」这一单一入口，规则透明、锚点可回查。

## 二、核心架构

```
工具输出文本
  -> split_lines         按行切分
  -> dedupe              归一化后去重（折叠时间戳/前缀）
  -> classify            正则识别 error/traceback 等关键行
  -> select              头 N 行 + 关键行 + 尾 N 行
  -> enforce_budget      硬约束 max_chars，必要时二次裁剪
  -> build_anchors       被删行生成 A01/A02... 锚点
  -> CompactionResult    text + anchors + 统计 + 审计事件
```
关键设计：① 关键行即使超预算也优先保留，绝不因压缩丢失错误；② 锚点是「压缩不丢信息」的
保证；③ Budget 是硬上限，任何输入都不会突破；④ 所有步骤纯函数化，clock 可注入便于测试。

## 三、目录结构

```
tool-output-compactor/
├── src/tool_output_compactor.py      # 核心实现（374 行）
├── tests/
│   ├── test_tool_output_compactor.py # 17 项 unittest
│   └── make_screenshots.py           # 微软雅黑截图生成
├── screenshots/01-tests.png, 02-demo.png
├── README.md
└── .gitignore
```

## 四、运行过程（真实实测输出）

```bash
python src/tool_output_compactor.py --demo       # 内置演示
python -m unittest discover -s tests             # 17 项测试
C:/Users/mayuzhou/.workbuddy/binaries/python/envs/default/Scripts/python.exe tests/make_screenshots.py  # 截图
```
真实实测输出节选：
```
原始 1931 字符 / 42 行
压缩后 503 字符 / 保留 17 行, 压缩比 3.84x
去重 0 行, 关键行保留 13, 锚点 25 个
[compacted 42 lines -> 17 kept, 25 anchors; expand(id) 可回查]
--- 回查 A01 ---
2026-12-09 10:00:05 INFO step 5 ok, cache hit
{"ratio": 3.84, "saved_chars": 1428, "critical_kept": 13, "dropped_lines": 25}
Ran 17 tests ... OK
```

## 五、截图说明

- `screenshots/01-tests.png`：微软雅黑渲染的 unittest -v 真实输出（17 项全过）。
- `screenshots/02-demo.png`：微软雅黑渲染的 demo 输出，展示压缩比、锚点回查与统计。

## 六、与参考项目的差距 + 许可

| 维度 | context-mode（参考） | 本项目 |
|---|---|---|
| 覆盖范围 | 通用上下文/工具输出 | 仅工具输出 |
| 压缩手段 | 未公开细节 | 正则规则 + 头尾 + 去重 |
| 可回查 | 未强调 | A01 锚点 expand 回查原文 |
| 依赖 | 独立工具 | 纯 Python 标准库 |

差距：不做语义级摘要、不跨多次工具调用全局去重；定位是「上下文进模型前的最后一道确定性压缩」。

**许可证**：MIT License © 2026 myzhgjb
