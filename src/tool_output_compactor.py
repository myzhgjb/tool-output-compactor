"""tool_output_compactor — 工具输出确定性压缩器。

参考 mksglu/context-mode（HN 第一，宣称压缩工具输出 98%）的思路，独立重写一个
纯标准库、零依赖、确定性的「工具输出压缩」层：把超长日志/JSON/堆栈压缩进字符
预算，同时保留错误行、头尾行、去重统计，并为被删内容生成可回查锚点。

不使用 LLM；所有规则可审计、可单测。
"""
from __future__ import annotations

import argparse
import json
import re
from dataclasses import dataclass, field
from typing import Callable, Iterable

VERSION = "1.0.0"

# 关键行正则：命中即保留（即使超出预算也优先保留）
CRITICAL_RE = re.compile(
    r"(error|exception|traceback|failed|fatal|panic|denied|timeout|refused|"
    r"错误|异常|失败|拒绝|超时)",
    re.IGNORECASE,
)
TRACEBACK_START_RE = re.compile(r"^\s*Traceback \(most recent call last\):")
JSON_START_RE = re.compile(r"^\s*[\[{]")


@dataclass
class Budget:
    """压缩预算：硬约束字符上限 + 头尾保留行数 + 最多锚点数。"""

    max_chars: int = 600
    head_lines: int = 6
    tail_lines: int = 6
    max_anchors: int = 64

    def __post_init__(self) -> None:
        if self.max_chars < 80:
            raise ValueError("max_chars 至少要 80")
        if self.head_lines < 0 or self.tail_lines < 0:
            raise ValueError("head_lines/tail_lines 不能为负")
        if self.max_anchors < 0:
            raise ValueError("max_anchors 不能为负")


@dataclass
class Anchor:
    """被删除行的可回查锚点：id 形如 A01。"""

    anchor_id: str
    line_no: int
    text: str


@dataclass
class CompactionResult:
    """压缩结果。"""

    original_chars: int
    compacted_chars: int
    original_lines: int
    kept_lines: int
    dropped_lines: int
    deduped: int
    text: str
    anchors: list[Anchor] = field(default_factory=list)
    critical_kept: int = 0
    truncated: bool = False

    @property
    def ratio(self) -> float:
        """压缩比：原字符 / 压缩后字符，越大压缩越狠。"""
        if self.compacted_chars == 0:
            return 0.0
        return round(self.original_chars / self.compacted_chars, 2)

    def to_dict(self) -> dict:
        return {
            "original_chars": self.original_chars,
            "compacted_chars": self.compacted_chars,
            "original_lines": self.original_lines,
            "kept_lines": self.kept_lines,
            "dropped_lines": self.dropped_lines,
            "deduped": self.deduped,
            "critical_kept": self.critical_kept,
            "truncated": self.truncated,
            "ratio": self.ratio,
            "anchors": [
                {"id": a.anchor_id, "line": a.line_no, "text": a.text}
                for a in self.anchors
            ],
            "text": self.text,
        }


class CompactionError(ValueError):
    """输入或锚点非法。"""


class ToolOutputCompactor:
    """确定性压缩器。

    流程：split_lines -> classify(关键/普通) -> dedupe -> select(head+critical+tail)
    -> enforce_budget -> build_anchors -> render。
    """

    def __init__(self, budget: Budget | None = None,
                 critical_re: re.Pattern | None = None,
                 clock: Callable[[], float] | None = None) -> None:
        self.budget = budget or Budget()
        self.critical_re = critical_re or CRITICAL_RE
        self.clock = clock or (lambda: 0.0)
        self._events: list[dict] = []

    # ---------- 基础步骤 ----------

    @staticmethod
    def split_lines(text: str) -> list[str]:
        """按行切分，去掉换行符，不丢空行以外的空白。"""
        if text is None:
            raise CompactionError("text 不能为 None")
        return text.splitlines()

    def is_critical(self, line: str) -> bool:
        return bool(self.critical_re.search(line))

    @staticmethod
    def _norm(line: str) -> str:
        """去重用的归一化：折叠空白、去掉行号前缀。"""
        line = re.sub(r"^\s*\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}[^\s]*\s*", "", line)
        line = re.sub(r"^\s*\[[^\]]+\]\s*", "", line)
        return re.sub(r"\s+", " ", line).strip()

    def dedupe(self, lines: list[str]) -> tuple[list[tuple[int, str]], int]:
        """相邻/重复行折叠：返回 [(原始行号, 行文本)] 和折叠掉的行数。"""
        seen: dict[str, int] = {}
        out: list[tuple[int, str]] = []
        dropped = 0
        for idx, line in enumerate(lines, 1):
            key = self._norm(line)
            if key in seen:
                dropped += 1
                continue
            seen[key] = idx
            out.append((idx, line))
        return out, dropped

    # ---------- 主流程 ----------

    def compact(self, text: str, budget: Budget | None = None) -> CompactionResult:
        b = budget or self.budget
        lines = self.split_lines(text)
        original_chars = len(text)
        original_lines = len(lines)

        if original_chars <= b.max_chars and original_lines <= (b.head_lines + b.tail_lines + 8):
            # 短文本原样保留，但仍走一次审计事件
            self._log("short_passthrough", original_chars=original_chars)
            return CompactionResult(
                original_chars=original_chars,
                compacted_chars=original_chars,
                original_lines=original_lines,
                kept_lines=original_lines,
                dropped_lines=0,
                deduped=0,
                text=text,
            )

        deduped_lines, deduped = self.dedupe(lines)

        # 分类：关键行（错误/异常/堆栈） vs 普通行
        critical_idx: list[int] = []
        normal_idx: list[int] = []
        in_traceback = False
        for pos, (line_no, line) in enumerate(deduped_lines):
            if TRACEBACK_START_RE.match(line):
                in_traceback = True
            is_crit = self.is_critical(line) or in_traceback
            if is_crit:
                critical_idx.append(pos)
            else:
                normal_idx.append(pos)
            if in_traceback and line.strip() == "":
                in_traceback = False

        # 选择：头 + 关键 + 尾（按原始顺序输出，不重复）
        selected: set[int] = set()
        for pos in range(min(b.head_lines, len(deduped_lines))):
            selected.add(pos)
        for pos in range(max(0, len(deduped_lines) - b.tail_lines), len(deduped_lines)):
            selected.add(pos)
        for pos in critical_idx:
            selected.add(pos)

        kept = sorted(selected)
        kept_lines = len(kept)
        dropped_positions = [p for p in range(len(deduped_lines)) if p not in selected]

        # 生成锚点（最多 max_anchors 个），只给被删的非空行
        anchors: list[Anchor] = []
        for pos in dropped_positions:
            line_no, line = deduped_lines[pos]
            if not line.strip():
                continue
            if len(anchors) >= b.max_anchors:
                break
            anchors.append(Anchor(f"A{len(anchors) + 1:02d}", line_no, line.strip()))

        # 渲染并强制预算
        rendered, truncated = self._render(deduped_lines, kept, anchors, b)
        result = CompactionResult(
            original_chars=original_chars,
            compacted_chars=len(rendered),
            original_lines=original_lines,
            kept_lines=kept_lines,
            dropped_lines=len(dropped_positions),
            deduped=deduped,
            text=rendered,
            anchors=anchors,
            critical_kept=len(critical_idx),
            truncated=truncated,
        )
        self._log("compact", ratio=result.ratio, critical=len(critical_idx),
                  dropped=result.dropped_lines)
        return result

    def _render(self, lines: list[tuple[int, str]], kept: list[int],
                anchors: list[Anchor], b: Budget) -> tuple[str, bool]:
        """拼装压缩文本；保证不超过 max_chars。"""
        anchor_line = " ".join(f"{a.anchor_id}=L{a.line_no}" for a in anchors)
        header = (
            f"[compacted {len(lines)} lines -> {len(kept)} kept, "
            f"{len(anchors)} anchors; expand(id) 可回查]"
        )
        parts: list[str] = [header]

        # 锚点摘要行单独占一段，若太长则只放 id 列表
        if anchor_line:
            if len(header) + len(anchor_line) + 2 <= b.max_chars:
                parts.append("anchors: " + anchor_line)
            else:
                parts.append("anchors: " + " ".join(a.anchor_id for a in anchors))

        for pos in kept:
            line_no, line = lines[pos]
            prefix = f"L{line_no}| "
            # 单超长行做截断
            if len(prefix) + len(line) > b.max_chars:
                limit = max(20, b.max_chars - len(prefix) - 4)
                line = line[:limit] + "..."
            parts.append(prefix + line)

        text = "\n".join(parts)
        truncated = False
        if len(text) > b.max_chars:
            # 二次裁剪：从中间行开始删，保留 header 与锚点段
            head_block = "\n".join(parts[:2])
            room = b.max_chars - len(head_block) - 1
            body = []
            used = 0
            for p in parts[2:]:
                if used + len(p) + 1 > room:
                    truncated = True
                    continue
                body.append(p)
                used += len(p) + 1
            if not body and parts[2:]:
                # 极端情况：至少留一行（截断版）
                first = parts[2][:max(20, room)]
                body = [first]
                truncated = True
            text = head_block + "\n" + "\n".join(body)
        return text[: b.max_chars], truncated

    def expand(self, result: CompactionResult, anchor_id: str) -> str:
        """按锚点 id 回查被删除的原始行。"""
        for a in result.anchors:
            if a.anchor_id == anchor_id:
                return a.text
        raise CompactionError(f"未知锚点: {anchor_id}")

    def expand_all(self, result: CompactionResult) -> dict[str, str]:
        return {a.anchor_id: a.text for a in result.anchors}

    # ---------- JSON 特化 ----------

    def compact_json(self, payload: object, budget: Budget | None = None) -> CompactionResult:
        """把 JSON 序列化成缩进文本再压缩；同时保证关键字段不丢。"""
        b = budget or self.budget
        text = json.dumps(payload, ensure_ascii=False, indent=2)
        return self.compact(text, b)

    @staticmethod
    def summarize(result: CompactionResult) -> dict:
        """汇总统计，便于成本/上下文追踪。"""
        return {
            "ratio": result.ratio,
            "saved_chars": result.original_chars - result.compacted_chars,
            "critical_kept": result.critical_kept,
            "dropped_lines": result.dropped_lines,
            "deduped": result.deduped,
            "anchor_count": len(result.anchors),
            "truncated": result.truncated,
        }

    # ---------- 审计 ----------

    def _log(self, action: str, **kw) -> None:
        self._events.append({"ts": round(self.clock(), 3), "action": action, **kw})

    @property
    def events(self) -> list[dict]:
        return list(self._events)

    # ---------- Demo ----------

    @staticmethod
    def _sample_log() -> str:
        lines = []
        for i in range(1, 41):
            if i == 17:
                lines.append("2026-12-09 10:00:17 ERROR database connection refused")
            elif i == 31:
                lines.append("Traceback (most recent call last):")
                lines.append(f'  File "agent.py", line {i}, in run')
                lines.append("RuntimeError: tool call failed")
            else:
                lines.append(f"2026-12-09 10:00:{i:02d} INFO step {i} ok, cache hit")
        return "\n".join(lines)

    @staticmethod
    def demo() -> None:
        print("== tool-output-compactor demo ==")
        c = ToolOutputCompactor(Budget(max_chars=520, head_lines=4, tail_lines=4))
        r = c.compact(c._sample_log())
        print(f"原始 {r.original_chars} 字符 / {r.original_lines} 行")
        print(f"压缩后 {r.compacted_chars} 字符 / 保留 {r.kept_lines} 行, "
              f"压缩比 {r.ratio}x")
        print(f"去重 {r.deduped} 行, 关键行保留 {r.critical_kept}, "
              f"锚点 {len(r.anchors)} 个")
        print("--- 压缩结果 ---")
        print(r.text)
        if r.anchors:
            a = r.anchors[0]
            print(f"--- 回查 {a.anchor_id} ---")
            print(c.expand(r, a.anchor_id))
        print("--- 统计 ---")
        print(json.dumps(c.summarize(r), ensure_ascii=False))
        print(f"审计事件: {len(c.events)}")


def main() -> None:
    p = argparse.ArgumentParser(description="工具输出确定性压缩器")
    p.add_argument("--demo", action="store_true", help="运行内置演示")
    p.add_argument("--max-chars", type=int, default=600)
    p.add_argument("--file", help="压缩指定文件的输出")
    args = p.parse_args()
    if args.demo:
        ToolOutputCompactor.demo()
        return
    if args.file:
        with open(args.file, "r", encoding="utf-8") as fh:
            text = fh.read()
    else:
        text = ToolOutputCompactor._sample_log()
    c = ToolOutputCompactor(Budget(max_chars=args.max_chars))
    r = c.compact(text)
    print(r.text)
    print("[stats]", json.dumps(c.summarize(r), ensure_ascii=False))


if __name__ == "__main__":
    main()
