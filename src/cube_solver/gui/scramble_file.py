"""打亂序列檔：把打亂欄位的文字存成 UTF-8 純文字檔，內容原樣保留（含變數定義與註解）。

副檔名只在這裡定義；要換名稱改 `SUFFIX` 就好，檔案內容與記事本等編輯器相容。
"""

from pathlib import Path

from cube_solver.errors import InvalidInputError

SUFFIX = ".cubeseq"
"""副檔名（cube sequence）。不用 `.cube`：那是常見的調色檔（LUT）格式。"""

OPEN_FILTER = f"打亂序列 (*{SUFFIX});;文字檔 (*.txt);;所有檔案 (*)"
SAVE_FILTER = f"打亂序列 (*{SUFFIX});;文字檔 (*.txt)"
MAX_BYTES = 1_000_000
"""檔案大小上限：選錯檔案（例如影片）時直接說明，不會卡住。"""


def save(path: Path, text: str) -> None:
    """存檔，已存在的檔案會被取代。

    Raises:
        InvalidInputError: 無法寫入（例如沒有權限）。
    """
    try:
        path.write_text(text, encoding="utf-8")
    except OSError as e:
        raise InvalidInputError(f"無法儲存 {path.name}：{e.strerror or e}") from e


def load(path: Path) -> str:
    """讀檔；換行統一為 `\\n`，開頭的 BOM（部分 Windows 編輯器會加）會去掉。

    只檢查是不是文字檔；序列寫得對不對，由打亂欄位照平常的方式檢查。

    Raises:
        InvalidInputError: 無法讀取、檔案太大，或不是 UTF-8 文字檔。
    """
    try:
        if path.stat().st_size > MAX_BYTES:
            raise InvalidInputError(f"檔案太大，不像是打亂序列：{path.name}")
        text = path.read_text(encoding="utf-8-sig")
    except OSError as e:
        raise InvalidInputError(f"無法讀取 {path.name}：{e.strerror or e}") from e
    except UnicodeDecodeError as e:
        raise InvalidInputError(f"不是 UTF-8 文字檔：{path.name}") from e
    if "\0" in text:
        raise InvalidInputError(f"不是文字檔：{path.name}")
    return text
