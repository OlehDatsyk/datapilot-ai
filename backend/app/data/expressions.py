"""A small, safe formula language for calculated columns.

    [Unit price] * quantity * (1 - discount)
    if(region = "North", amount * 1.2, amount)
    round(amount / quantity, 2)

The text is tokenised and parsed by this module into Polars expressions. There is no ``eval``: only the
operators and functions below exist, columns must exist, types are checked, and length/nesting are capped.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

import polars as pl

from app.data.frames import NUMERIC_KINDS, TEMPORAL_KINDS, DataError

MAX_LENGTH = 1_000
MAX_DEPTH = 30
MAX_OPERATORS = 100

_TOKEN = re.compile(
    r"""\s*(?:
        (?P<number>\d+(?:\.\d+)?(?:[eE][+-]?\d{1,3})?|\.\d+)
      | (?P<string>"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')
      | \[(?P<column>[^\]]+)\]
      | (?P<name>[^\W\d]\w*)
      | (?P<op><=|>=|!=|<>|==|[-+*/%^()<>=,&])
    )""",
    re.VERBOSE,
)


@dataclass
class Node:
    expr: pl.Expr
    kind: str  # text, integer, decimal, boolean, date, datetime


@dataclass
class Token:
    type: str
    value: str
    pos: int


def tokenize(source: str) -> list[Token]:
    if len(source) > MAX_LENGTH:
        raise DataError(f"The formula is longer than {MAX_LENGTH} characters.")
    tokens: list[Token] = []
    pos = 0
    while pos < len(source):
        if not source[pos:].strip():
            break
        match = _TOKEN.match(source, pos)
        if not match or match.end() == pos:
            raise DataError(f"The formula has an unexpected character at position {pos + 1}: “{source[pos:].strip()[:1]}”.")  # fmt: skip
        kind = match.lastgroup or ""
        tokens.append(Token(kind, match.group(kind), match.start(kind)))
        pos = match.end()
    if not tokens:
        raise DataError("The formula is empty.")
    if sum(t.type == "op" and t.value not in "()," for t in tokens) > MAX_OPERATORS:
        raise DataError(f"The formula has more than {MAX_OPERATORS} operators.")
    return tokens


def _defined(expr: pl.Expr) -> pl.Expr:
    """NaN and infinity become missing. (``fill_nan`` would reference the operand twice.)"""
    return expr.replace([float("nan"), float("inf"), float("-inf")], [None, None, None])


FUNCTIONS_HELP = [
    ("round(x, digits)", "Round a number"),
    ("abs(x)", "Absolute value"),
    ("floor(x), ceil(x)", "Round down / up"),
    ("sqrt(x), ln(x), log10(x)", "Math functions (missing outside their domain)"),
    ("min(a, b, …), max(a, b, …)", "Smallest / largest of several values in a row"),
    ("if(condition, a, b)", "Choose a value by condition"),
    ("coalesce(a, b, …)", "First value that is not missing"),
    ("is_missing(x)", "True when the value is missing"),
    ("year(d), quarter(d), month(d), day(d), weekday(d)", "Parts of a date (Monday = 1)"),
    ("days_between(start, end)", "Whole days from start to end"),
    ("upper(t), lower(t), trim(t), length(t)", "Text functions"),
    ("concat(a, b, …)", "Join values as text"),
]


class Parser:
    """Precedence-climbing parser. Grammar: or < and < not < comparison < & < + - < * / % < unary < ^."""

    def __init__(self, source: str, schema: dict[str, str]) -> None:
        self.tokens = tokenize(source)
        self.schema = schema
        self.i = 0
        self.depth = 0
        self.columns: set[str] = set()

    # -- token helpers
    def peek(self) -> Token | None:
        return self.tokens[self.i] if self.i < len(self.tokens) else None

    def next(self) -> Token:
        token = self.peek()
        if token is None:
            raise DataError("The formula ends unexpectedly.")
        self.i += 1
        return token

    def accept(self, *ops: str) -> str | None:
        token = self.peek()
        if token and token.type == "op" and token.value in ops:
            self.i += 1
            return token.value
        return None

    def accept_word(self, word: str) -> bool:
        token = self.peek()
        if token and token.type == "name" and token.value.lower() == word and token.value not in self.schema:
            self.i += 1
            return True
        return False

    def expect(self, op: str) -> None:
        if not self.accept(op):
            token = self.peek()
            where = f"at position {token.pos + 1}" if token else "at the end"
            raise DataError(f"The formula needs “{op}” {where}.")

    # -- grammar
    def parse(self) -> Node:
        node = self.expression()
        token = self.peek()
        if token is not None:
            raise DataError(
                f"The formula has unexpected text at position {token.pos + 1}: “{token.value[:30]}”."
            )
        return node

    def enter(self) -> None:
        self.depth += 1
        if self.depth > MAX_DEPTH:
            raise DataError("The formula is nested too deeply.")

    def expression(self) -> Node:
        self.enter()
        left = self.conjunction()
        while self.accept_word("or"):
            right = self.conjunction()
            left = Node(self._bool(left, "or") | self._bool(right, "or"), "boolean")
        self.depth -= 1
        return left

    def conjunction(self) -> Node:
        left = self.negation()
        while self.accept_word("and"):
            right = self.negation()
            left = Node(self._bool(left, "and") & self._bool(right, "and"), "boolean")
        return left

    def negation(self) -> Node:
        count = 0
        while self.accept_word("not"):
            count += 1
        node = self.comparison()
        if count:
            expr = self._bool(node, "not")
            node = Node(~expr if count % 2 else expr, "boolean")
        return node

    def comparison(self) -> Node:
        left = self.joined()
        op = self.accept("=", "==", "!=", "<>", "<", "<=", ">", ">=")
        if not op:
            return left
        right = self.joined()
        left, right = self._comparable(left, right)
        if left.kind in ("text", "boolean") and op in ("<", "<=", ">", ">="):
            raise DataError(f"“{op}” needs numbers or dates on both sides.")
        a, b = left.expr, right.expr
        expr = {
            "=": a == b, "==": a == b, "!=": a != b, "<>": a != b, "<": a < b, "<=": a <= b, ">": a > b, ">=": a >= b,
        }[op]  # fmt: skip
        return Node(expr, "boolean")

    def joined(self) -> Node:
        left = self.additive()
        while self.accept("&"):
            right = self.additive()
            left = Node(pl.concat_str([self._text(left), self._text(right)]), "text")
        return left

    def additive(self) -> Node:
        left = self.term()
        while op := self.accept("+", "-"):
            right = self.term()
            if op == "-" and left.kind in TEMPORAL_KINDS and right.kind in TEMPORAL_KINDS:
                left = self._days_between(right, left)
                continue
            if left.kind in TEMPORAL_KINDS and right.kind == "integer":
                days = pl.duration(days=right.expr)
                left = Node(left.expr + days if op == "+" else left.expr - days, left.kind)
                continue
            if "text" in (left.kind, right.kind) and op == "+":
                raise DataError("“+” adds numbers. To join text use “&” or concat(…).")
            left = self._arith(op, left, right)
        return left

    def term(self) -> Node:
        left = self.unary()
        while op := self.accept("*", "/", "%"):
            left = self._arith(op, left, self.unary())
        return left

    def unary(self) -> Node:
        sign = 1
        while op := self.accept("-", "+"):
            if op == "-":
                sign = -sign
        node = self.power()
        if sign == -1:
            self._number(node, "-")
            return Node(-node.expr, node.kind)
        return node

    def power(self) -> Node:
        base = self.primary()
        if self.accept("^"):
            self.enter()
            exponent = self.unary()
            self.depth -= 1
            self._number(base, "^")
            self._number(exponent, "^")
            return Node(base.expr.cast(pl.Float64).pow(exponent.expr.cast(pl.Float64)), "decimal")
        return base

    def primary(self) -> Node:
        if self.accept("("):
            node = self.expression()
            self.expect(")")
            return node
        token = self.next()
        if token.type == "number":
            if re.fullmatch(r"\d{1,18}", token.value):
                return Node(pl.lit(int(token.value), dtype=pl.Int64), "integer")
            return Node(pl.lit(float(token.value), dtype=pl.Float64), "decimal")
        if token.type == "string":
            return Node(pl.lit(re.sub(r"\\(.)", r"\1", token.value[1:-1])), "text")
        if token.type == "column":
            return self._column(token.value.strip())
        if token.type == "name":
            following = self.peek()
            if (
                following
                and following.type == "op"
                and following.value == "("
                and token.value not in self.schema
            ):
                return self._call(token.value.lower())
            if token.value not in self.schema and token.value.lower() in ("true", "false"):
                return Node(pl.lit(token.value.lower() == "true"), "boolean")
            return self._column(token.value)
        raise DataError(f"The formula has an unexpected “{token.value}” at position {token.pos + 1}.")

    # -- semantics
    def _column(self, name: str) -> Node:
        if name not in self.schema:
            matches = [c for c in self.schema if c.lower() == name.lower()]
            if len(matches) != 1:
                raise DataError(f"There is no column named “{name}”. Put names with spaces in [brackets].")
            name = matches[0]
        self.columns.add(name)
        return Node(pl.col(name), self.schema[name])

    def _number(self, node: Node, op: str) -> None:
        if node.kind not in NUMERIC_KINDS:
            raise DataError(f"“{op}” needs numbers, but one side is of type {node.kind}.")

    def _bool(self, node: Node, op: str) -> pl.Expr:
        if node.kind != "boolean":
            raise DataError(f"“{op}” needs true/false values.")
        return node.expr

    def _text(self, node: Node) -> pl.Expr:
        return node.expr if node.kind == "text" else node.expr.cast(pl.String)

    def _arith(self, op: str, left: Node, right: Node) -> Node:
        self._number(left, op)
        self._number(right, op)
        a, b = left.expr, right.expr
        both_int = left.kind == right.kind == "integer"
        if op in ("/", "%"):
            # Dividing by zero has no result. Every operand is referenced once, so nesting cannot make the
            # expression grow exponentially.
            if both_int and op == "%":
                return Node(a % b.replace(0, None), "integer")
            fa, fb = a.cast(pl.Float64), b.cast(pl.Float64).replace(0.0, None)
            return Node(fa / fb if op == "/" else fa % fb, "decimal")
        if both_int:
            # 64-bit integers wrap on overflow: compute with 128 bits; a result that does not fit is missing.
            a, b = a.cast(pl.Int128), b.cast(pl.Int128)
        else:
            a, b = a.cast(pl.Float64), b.cast(pl.Float64)
        result = {"+": a + b, "-": a - b, "*": a * b}[op]
        return Node(result.cast(pl.Int64, strict=False), "integer") if both_int else Node(result, "decimal")

    def _comparable(self, left: Node, right: Node) -> tuple[Node, Node]:
        if left.kind in NUMERIC_KINDS and right.kind in NUMERIC_KINDS:
            return left, right
        if left.kind in TEMPORAL_KINDS and right.kind in TEMPORAL_KINDS:
            if left.kind != right.kind:
                return (
                    Node(left.expr.cast(pl.Datetime("us")), "datetime"),
                    Node(right.expr.cast(pl.Datetime("us")), "datetime"),
                )
            return left, right
        for a, b, flip in ((left, right, False), (right, left, True)):
            if a.kind in TEMPORAL_KINDS and b.kind == "text":
                converted = Node(
                    b.expr.str.to_date("%Y-%m-%d", strict=False).cast(pl.Datetime("us")), "datetime"
                )
                other = Node(a.expr.cast(pl.Datetime("us")), "datetime")
                return (converted, other) if flip else (other, converted)
        if left.kind != right.kind:
            raise DataError(f"Cannot compare a {left.kind} value with a {right.kind} value.")
        return left, right

    def _days_between(self, start: Node, end: Node) -> Node:
        def moment(n: Node) -> pl.Expr:
            if n.kind == "text":  # a date written as "2024-12-31"
                return n.expr.str.to_date("%Y-%m-%d", strict=False).cast(pl.Datetime("us"))
            if n.kind not in TEMPORAL_KINDS:
                raise DataError("days_between needs two dates.")
            return n.expr.cast(pl.Datetime("us"))

        delta = moment(end) - moment(start)
        return Node(delta.dt.total_days(), "integer")

    def _common(self, nodes: list[Node], what: str) -> tuple[list[pl.Expr], str]:
        kinds = {n.kind for n in nodes}
        if len(kinds) == 1:
            return [n.expr for n in nodes], kinds.pop()
        if kinds <= set(NUMERIC_KINDS):
            return [n.expr.cast(pl.Float64) for n in nodes], "decimal"
        if kinds <= set(TEMPORAL_KINDS):
            return [n.expr.cast(pl.Datetime("us")) for n in nodes], "datetime"
        raise DataError(f"{what} needs values of one type, not {' and '.join(sorted(kinds))}.")

    def _call(self, name: str) -> Node:
        self.expect("(")
        args: list[Node] = []
        if not self.accept(")"):
            while True:
                args.append(self.expression())
                if self.accept(")"):
                    break
                self.expect(",")
                if len(args) > 20:
                    raise DataError("Too many arguments.")

        def arity(low: int, high: int | None = None) -> None:
            if not low <= len(args) <= (high if high is not None else low):
                raise DataError(f"{name}(…) has the wrong number of arguments.")

        if name in ("abs", "floor", "ceil", "sqrt", "ln", "log10"):
            arity(1)
            self._number(args[0], name)
            x = args[0].expr
            if name == "abs":
                return Node(x.abs(), args[0].kind)
            f = x.cast(pl.Float64)
            if name == "floor":
                return Node(f.floor(), "decimal")
            if name == "ceil":
                return Node(f.ceil(), "decimal")
            if name == "sqrt":
                return Node(_defined(f.sqrt()), "decimal")
            return Node(_defined(f.log() if name == "ln" else f.log10()), "decimal")
        if name == "round":
            arity(1, 2)
            self._number(args[0], name)
            digits = self._int_literal(args[1], "round") if len(args) == 2 else 0
            # Half away from zero, the rounding people expect from spreadsheets.
            return Node(args[0].expr.cast(pl.Float64).round(digits, mode="half_away_from_zero"), "decimal")
        if name in ("min", "max"):
            arity(2, 20)
            exprs, kind = self._common(args, name)
            if kind in ("text", "boolean"):
                raise DataError(f"{name}(…) needs numbers or dates.")
            return Node(pl.min_horizontal(exprs) if name == "min" else pl.max_horizontal(exprs), kind)
        if name == "if":
            arity(3)
            condition = self._bool(args[0], "if")
            exprs, kind = self._common(args[1:], "if(…)")
            return Node(pl.when(condition.fill_null(False)).then(exprs[0]).otherwise(exprs[1]), kind)
        if name == "coalesce":
            arity(1, 20)
            exprs, kind = self._common(args, "coalesce(…)")
            return Node(pl.coalesce(exprs), kind)
        if name == "is_missing":
            arity(1)
            return Node(args[0].expr.is_null(), "boolean")
        if name in ("year", "quarter", "month", "day", "weekday"):
            arity(1)
            if args[0].kind not in TEMPORAL_KINDS:
                raise DataError(f"{name}(…) needs a date. Convert the column first with Change type.")
            return Node(getattr(args[0].expr.dt, name)().cast(pl.Int64), "integer")
        if name == "days_between":
            arity(2)
            return self._days_between(args[0], args[1])
        if name in ("upper", "lower", "trim", "length"):
            arity(1)
            if args[0].kind != "text":
                raise DataError(f"{name}(…) needs text.")
            s = args[0].expr.str
            if name == "length":
                return Node(s.len_chars().cast(pl.Int64), "integer")
            return Node(
                {"upper": s.to_uppercase, "lower": s.to_lowercase, "trim": s.strip_chars}[name](), "text"
            )
        if name == "concat":
            arity(1, 20)
            return Node(pl.concat_str([self._text(a) for a in args], ignore_nulls=True), "text")
        raise DataError(f"Unknown function “{name}”.")

    def _int_literal(self, node: Node, name: str) -> int:
        value: Any = pl.select(node.expr).item() if not node.expr.meta.root_names() else None
        if not isinstance(value, int) or not 0 <= value <= 15:
            raise DataError(f"The second argument of {name}(…) must be a whole number from 0 to 15.")
        return value


def compile_formula(source: str, schema: dict[str, str]) -> tuple[pl.Expr, str, set[str]]:
    """Return (expression, result kind, columns used). NaN and infinity become missing values."""
    parser = Parser(source, schema)
    node = parser.parse()
    expr = node.expr
    if node.kind == "decimal":
        expr = expr.cast(pl.Float64)
        expr = pl.when(expr.is_finite()).then(expr).otherwise(None)
    return expr, node.kind, parser.columns
