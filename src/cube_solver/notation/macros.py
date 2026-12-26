"""打亂序列裡的變數與註解：先定義、再使用，像一段小程式。

```
A = " R U R' "      # 引號可有可無
B = " A U2 A- "     # 定義可以引用前面的變數
B                   # 不是定義的行就是要執行的序列
```

語法（規則全文見 docs/move-variables.md）：

- `#` 之後到行尾是註解
- `名稱 = 序列` 定義變數；從下一行開始生效，重複定義時以後面的為準
- 變數優先於轉法：定義了 `B` 之後，`B` 就不再是面轉。定義之前（包含它自己的定義）仍是面轉
- 取逆寫 `A-`，等同 `(A)-`；負次方 `A-2` 等同 `(A)-2`。面轉沒有這種寫法，不會看錯
- 重複要用括號：`(A)2`。`A'`、`A2` 會報錯，
  因為 `'` 只用於單一步的反向；變數名稱是 `B` 時若放行，`B'` 看起來又和面轉一模一樣

這個模組只負責「行」與變數；括號由 grouping.py 處理，自訂代號由呼叫端傳入 `expand_leaf` 展開。
"""

import re
from collections.abc import Callable, Collection
from dataclasses import dataclass, field

from cube_solver.errors import GroupSyntaxError, MacroError
from cube_solver.notation import grouping, standard

FENCES = ("'''", '"""')
"""整行只有三個引號時略過：從 Python 或筆記整段貼上時常會帶到。"""

_DOUBLE_QUOTES = '"“”'
_SUFFIX_RE = re.compile(r"'|\d+'?|-\d*'?")
_INVERSE_RE = re.compile(r"-\d*")


@dataclass(frozen=True)
class Line:
    """一行文字，切成 `before + code + after`（前後是空白、`名稱 =`、引號與註解）。

    切換轉動記號時只改寫 `code`，其他部分原樣寫回。
    """

    before: str
    code: str
    after: str
    name: str | None = None
    """定義的變數名稱；`None` 代表這一行是要執行的序列。"""


@dataclass
class Program:
    """整段文字的解讀結果。"""

    tokens: list[str] = field(default_factory=list)
    """要執行的轉動（標準記號）。"""
    variables: dict[str, tuple[str, ...]] = field(default_factory=dict)
    """變數名稱 → 展開後的標準記號（最後一次定義）。"""
    has_groups: bool = False
    """要執行的序列是否含括號群組。"""
    uses_variables: bool = False
    """要執行的序列是否用到變數。"""


def _split_line(raw: str) -> Line:
    text, mark, comment = raw.partition("#")
    after = mark + comment
    if text.strip() in FENCES:
        return Line(raw, "", "")
    left, equals, value = text.partition("=")
    name = None
    before = ""
    if equals:
        name = left.strip()
        _check_name(name)
        before, text = left + equals, value
    core = text.strip()
    start = text.index(core)
    before += text[:start]
    after = text[start + len(core) :] + after
    if name is not None:
        opening, core, closing = _unquote(core)
        before, after = before + opening, closing + after
        if not core.strip():
            raise MacroError(f"變數 {name} 沒有內容", name)
    return Line(before, core, after, name)


def _unquote(text: str) -> tuple[str, str, str]:
    """拿掉定義外面的一對引號，回傳（左引號, 內容, 右引號）；含引號內側的空白。"""
    quotes = _DOUBLE_QUOTES if text[:1] in _DOUBLE_QUOTES else "'"
    if text and text[0] in quotes:
        if len(text) < 2 or text[-1] not in quotes:
            raise MacroError(f"引號沒有關上：{text}", text[0])
        inner = text[1:-1]
        core = inner.strip()
        start = inner.index(core)
        return text[0] + inner[:start], core, inner[start + len(core) :] + text[-1]
    return "", text, ""


def _check_name(name: str) -> None:
    if not name.isidentifier():
        raise MacroError(
            f"變數名稱不能用：{name or '（空白）'}"
            "（以文字或底線開頭，只能有文字、數字與底線，不能有空白）",
            name,
        )
    # `R2` 這種名稱會讓人分不清是變數還是轉兩次
    if name.endswith("2") and is_move(name):
        raise MacroError(f"變數名稱不能用轉法：{name}", name)


def is_move(token: str) -> bool:
    """是否為標準記號的轉法（面轉、整顆轉動、寬層轉與中間層，以及不支援的 `3Rw` 等）。"""
    return (
        standard.is_face(token)
        or standard.is_rotation(token)
        or standard.is_layer(token)
        or standard.is_unsupported(token)
    )


def split(text: str) -> list[Line]:
    """把文字切成行。

    Raises:
        MacroError: 變數名稱、引號有誤，或定義沒有內容。
    """
    return [_split_line(raw) for raw in text.split("\n")]


def is_plain(text: str) -> bool:
    """沒有定義、註解與三引號，就是一般的打亂序列。"""
    return not (
        "=" in text or "#" in text or any(line.strip() in FENCES for line in text.split("\n"))
    )


def split_variable(token: str, names: Collection[str]) -> tuple[str, str] | None:
    """`A` → (`A`, 空字串)、`A-2` → (`A`, `-2`)；不是變數時為 None。"""
    # 變數名稱不含 `-`，所以從第一個 `-` 切開就好
    name, minus, digits = token.partition("-")
    if name in names and (not minus or _INVERSE_RE.fullmatch(minus + digits)):
        return name, minus + digits
    return None


def check_leaf(token: str, names: Collection[str]) -> None:
    """變數後面直接加正次方或撇號時報錯，並說明正確寫法。"""
    for name in sorted(names, key=len, reverse=True):
        suffix = token[len(name) :]
        if token.startswith(name) and _SUFFIX_RE.fullmatch(suffix):
            if suffix[0].isdigit():
                hint = f"重複請寫 ({name}){suffix.removesuffix(chr(39))}"
            else:
                hint = f"取逆請寫 {name}-"
            raise MacroError(f"{name} 是變數，不能寫成 {token}；{hint}", token)


def evaluate(text: str, expand_leaf: Callable[[str], list[str]]) -> Program:
    """由上往下解讀每一行，展開成標準記號。

    Args:
        text: 整段文字；沒有定義與註解時，結果與只用括號群組相同。
        expand_leaf: 把變數以外的 token 展開成標準 token（自訂代號在這裡展開）。

    Raises:
        MacroError: 定義或變數的寫法有誤。
        GroupSyntaxError: 括號群組寫法錯誤，或展開後太長。
        以及 `expand_leaf` 丟出的例外。
    """
    program = Program()
    variables = program.variables

    def leaf(token: str) -> list[str]:
        found = split_variable(token, variables)
        if found is None:
            check_leaf(token, variables)
            return expand_leaf(token)
        name, suffix = found
        if not suffix:
            return list(variables[name])
        # 當成 `(A)-n` 展開，次方與長度的上限才會相同
        group = grouping.Group((grouping.Leaf(name),), grouping.parse_power(suffix), suffix)
        return grouping.expand((group,), leaf)

    def run(codes: list[str]) -> None:
        # 連續幾行合起來解析：括號可以跨行
        tree = grouping.parse("\n".join(codes))
        program.has_groups |= grouping.has_groups(tree)
        program.uses_variables |= any(
            split_variable(token, variables) for token in grouping.leaves(tree)
        )
        program.tokens += grouping.expand(tree, leaf)
        if len(program.tokens) > grouping.MAX_LENGTH:
            raise GroupSyntaxError(f"展開後超過 {grouping.MAX_LENGTH:,} 步，請縮短序列", "")

    pending: list[str] = []
    for line in split(text):
        if line.name is None:
            pending.append(line.code)
            continue
        run(pending)
        pending = []
        # 先展開再存：右邊用到的是「到目前為止」的定義，所以不會有無窮遞迴
        variables[line.name] = tuple(grouping.expand(grouping.parse(line.code), leaf))
    run(pending)
    return program
