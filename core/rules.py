"""勾稽规则的小型表达式语言，不使用 eval。

语法：  rule  := expr ("=" | "<=" | ">=") expr
        expr  := term (("+" | "-") term)*
        term  := unary (("*" | "/") unary)*
        unary := "-" unary | atom
        atom  := NUMBER | FIELD_KEY | "(" expr ")"
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_TOKEN = re.compile(r"\s*(?:(\d+(?:\.\d+)?)|([a-z][a-z0-9_]*)|(<=|>=|[-+*/()=]))")


class RuleError(ValueError):
    pass


@dataclass
class Rule:
    left: object
    op: str
    right: object
    fields: set[str]

    def check(self, values: dict[str, float], tolerance: float) -> tuple[bool, float, float] | None:
        """返回 (是否满足, 左值, 右值)。缺少任何字段或除零时返回 None（跳过）。"""
        try:
            lhs = _eval(self.left, values)
            rhs = _eval(self.right, values)
        except (KeyError, ZeroDivisionError):
            return None
        slack = tolerance * max(abs(lhs), abs(rhs), 1e-9)
        if self.op == "=":
            ok = abs(lhs - rhs) <= slack
        elif self.op == "<=":
            ok = lhs <= rhs + slack
        else:
            ok = lhs >= rhs - slack
        return ok, lhs, rhs


def parse_rule(text: str, known_fields: set[str] | None = None) -> Rule:
    tokens = _tokenize(text)
    p = _Parser(tokens)
    left = p.expr()
    op = p.next()
    if op not in ("=", "<=", ">="):
        raise RuleError(f"规则缺少 =、<= 或 >=：{text}")
    right = p.expr()
    if p.peek() is not None:
        raise RuleError(f"规则末尾有多余内容：{text}")
    fields = _fields(left) | _fields(right)
    if not fields:
        raise RuleError(f"规则中没有字段：{text}")
    if known_fields is not None and fields - known_fields:
        raise RuleError(f"规则引用了不存在的字段：{', '.join(sorted(fields - known_fields))}")
    return Rule(left, op, right, fields)


def _tokenize(text: str) -> list[str]:
    tokens, pos = [], 0
    text = text.strip()
    while pos < len(text):
        m = _TOKEN.match(text, pos)
        if not m or m.end() == pos:
            raise RuleError(f"规则中有无法识别的字符：{text[pos:pos + 10]}")
        tokens.append(m.group(1) or m.group(2) or m.group(3))
        pos = m.end()
    return tokens


class _Parser:
    def __init__(self, tokens: list[str]):
        self.tokens = tokens
        self.i = 0

    def peek(self) -> str | None:
        return self.tokens[self.i] if self.i < len(self.tokens) else None

    def next(self) -> str:
        tok = self.peek()
        if tok is None:
            raise RuleError("规则不完整")
        self.i += 1
        return tok

    def expr(self):
        node = self.term()
        while self.peek() in ("+", "-"):
            node = (self.next(), node, self.term())
        return node

    def term(self):
        node = self.unary()
        while self.peek() in ("*", "/"):
            node = (self.next(), node, self.unary())
        return node

    def unary(self):
        if self.peek() == "-":
            self.next()
            return ("neg", self.unary())
        return self.atom()

    def atom(self):
        tok = self.next()
        if tok == "(":
            node = self.expr()
            if self.next() != ")":
                raise RuleError("括号不匹配")
            return node
        if re.fullmatch(r"\d+(?:\.\d+)?", tok):
            return float(tok)
        if re.fullmatch(r"[a-z][a-z0-9_]*", tok):
            return ("field", tok)
        raise RuleError(f"意外的符号：{tok}")


def _eval(node, values: dict[str, float]) -> float:
    if isinstance(node, float):
        return node
    op = node[0]
    if op == "field":
        return values[node[1]]
    if op == "neg":
        return -_eval(node[1], values)
    a, b = _eval(node[1], values), _eval(node[2], values)
    if op == "+":
        return a + b
    if op == "-":
        return a - b
    if op == "*":
        return a * b
    return a / b


def _fields(node) -> set[str]:
    if isinstance(node, float):
        return set()
    if node[0] == "field":
        return {node[1]}
    return set().union(*(_fields(n) for n in node[1:]))
