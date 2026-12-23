"""move-variables：打亂序列裡的變數、註解與多行輸入。"""

import pytest

from cube_solver import api
from cube_solver.errors import (
    GroupSyntaxError,
    MacroError,
    NotationError,
    UnknownTokenError,
)
from cube_solver.notation import mapping

EXAMPLE = """A= " R U R' "
B= " A U2 (A)-1"
B  # 執行這行"""
EXAMPLE_MOVES = "R U R' U2 R U' R'"

ALIASES = mapping.Notation(name="test", aliases={"右": ("R",), "上": ("U",), "右上": ("R", "U")})


def _expand(text: str, notation: mapping.Notation | None = None) -> str:
    return " ".join(mapping.expand_text(text, notation))


def test_user_example() -> None:
    """引號、多行、註解、用 B 當名稱：結果等於原本的長序列。"""
    assert _expand(EXAMPLE) == EXAMPLE_MOVES
    assert _expand(f"'''\n{EXAMPLE}\n'''") == EXAMPLE_MOVES
    assert _expand(EXAMPLE.replace("\n", "\r\n")) == EXAMPLE_MOVES
    assert api.sequence_order(EXAMPLE) == api.sequence_order(EXAMPLE_MOVES)
    assert api.parse_state(EXAMPLE).cube == api.parse_state(EXAMPLE_MOVES).cube


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("A = R U R'\nA", "R U R'"),  # 引號可省略
        ("A = 'R U R''\nA", "R U R'"),  # 單引號：最後的 ' 是引號，前一個是撇號
        ("A = “R U”\nA", "R U"),  # 輸入法的彎引號
        ("R U # 註解 (A = B", "R U"),
        ("# 只有註解", ""),
        ("A = R", ""),  # 只有定義
        ("A = R U\n(A)3", "R U R U R U"),
        ("A = R U\n(A)-1 (A)'", "U' R' R' U'"),
        ("A = R U\n(A)-", "U' R'"),
        ("A = R U\nA-", "U' R'"),  # 變數取逆可以省略括號
        ("A = R U\nA-1 A-2", "U' R' U' R' U' R'"),
        ("A = R U\n(A- F)-", "F' R U"),
        ("A = R U\nB = A F A-\nB- B", "R U F' U' R' R U F U' R'"),
        ("B = R U\nB-", "U' R'"),
        ("軛= R U\n軛2= R U2\n執行1= (軛2) U (軛)-\n#---\n(執行1)-", "R U U' U2 R'"),
        ("A = R U\n(A F)-2", "F' U' R' F' U' R'"),
        ("B = B U\nB", "B U"),  # 定義自己的右邊仍是面轉
        ("B\nB = R\nB", "B R"),  # 定義之前是面轉
        ("A = R\nA\nA = A U\nA", "R R U"),  # 重複定義以後面的為準
        ("(R\nU)2", "R U R U"),  # 括號可以跨行
        ("R'\nF2", "R' F2"),
        ("公式1 = R U\n公式1", "R U"),
        ("Sexy = R U R' U'\nSexy Sexy", "R U R' U' R U R' U'"),
    ],
)
def test_variables(text: str, expected: str) -> None:
    assert _expand(text) == expected


@pytest.mark.parametrize("token", ["A'", "A2", "A2'", "A-'", "A-1'", "(A' U)2"])
def test_suffix_on_variable_is_rejected(token: str) -> None:
    """變數不能直接加撇號或正次方，錯誤說明正確寫法。"""
    with pytest.raises(MacroError, match=r"A 是變數.*請寫 (\(A\)|A-)"):
        _expand(f"A = R U\n{token}")


@pytest.mark.parametrize("token", ["B'", "B2"])
def test_variable_named_like_face(token: str) -> None:
    """名稱與面轉相同時，B'、B2 不可以悄悄當成面轉；沒定義時照常是面轉。"""
    with pytest.raises(MacroError):
        _expand(f"B = R U\n{token}")
    assert _expand(token) == token


@pytest.mark.parametrize(
    "text",
    ["A =", 'A = " "', 'A = "R U', "A B = R", "1A = R", "= R", "R2 = U", "x2 = U", "A = R = U"],
)
def test_bad_definition(text: str) -> None:
    with pytest.raises(NotationError):
        _expand(text)


@pytest.mark.parametrize("token", ["A-0", "A-1000", "A--", "A-U"])
def test_bad_inverse(token: str) -> None:
    """次方的範圍與括號相同；沒有空白隔開的寫法報錯。"""
    with pytest.raises(NotationError):
        _expand(f"A = R U\n{token}")


def test_inverse_without_brackets_only_for_variables() -> None:
    """面轉的反向仍寫 R'，沒定義的名稱加 - 也報錯。"""
    for token in ("R-", "A-", "B-"):
        with pytest.raises(UnknownTokenError):
            _expand(token)


def test_undefined_and_broken_definitions() -> None:
    """沒定義的變數、沒用到但寫錯的定義都會報錯。"""
    with pytest.raises(UnknownTokenError):
        _expand("C = A U\nA = R")
    with pytest.raises(GroupSyntaxError):
        _expand("A = (R U\nR")


def test_nested_variables_are_bounded() -> None:
    """變數一層包一層會指數成長：超過上限就報錯，不會吃光記憶體。"""
    lines = ["V0 = R U"] + [f"V{i} = V{i - 1} V{i - 1}" for i in range(1, 60)]
    with pytest.raises(GroupSyntaxError, match="10,000"):
        _expand("\n".join(lines))
    with pytest.raises(GroupSyntaxError, match="10,000"):
        _expand("A = (R U)999\n" + "A " * 6)


def test_variables_with_aliases() -> None:
    """定義裡可以用自訂代號；變數與代號同名時以變數為準。"""
    assert _expand("A = 右上 F\n(A)-1", ALIASES) == "F' U' R'"
    assert _expand("右 = 上 上\n右", ALIASES) == "U U"


def test_translate_keeps_variables_and_comments() -> None:
    """切換轉動記號：只轉換轉法，變數、引號、註解與換行原樣保留。"""
    text = 'A= " R U F "  # 定義\nB = A U2 (A)-1\n\nB R U  # 執行'
    converted = mapping.translate(text, None, ALIASES)
    assert converted == 'A= " 右上 F "  # 定義\nB = A U2 (A)-1\n\nB 右上  # 執行'
    assert mapping.translate(converted, ALIASES, None) == text


def test_translate_keeps_inverse_without_brackets() -> None:
    converted = mapping.translate("A = R U\nA- R U A-2", None, ALIASES)
    assert converted == "A = 右上\nA- 右上 A-2"


def test_translate_group_across_lines() -> None:
    """括號跨行時合成一行，註解移到最後。"""
    converted = mapping.translate("A = R\n(R U # 一\nA)2 # 二", None, ALIASES)
    assert converted == "A = 右\n(右上 A)2  # 一 # 二"


def test_translate_name_conflict() -> None:
    """轉換後的代號與變數同名會改變意思：報錯，不改變轉法。"""
    with pytest.raises(mapping.NotationConflictError):
        mapping.translate("右 = F\n右 R", None, ALIASES)
