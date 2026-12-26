# custom-notation

## Purpose

自訂轉法代號（FR-4，核心）與整顆轉動：使用者用 YAML 定義自己的代號，對應到標準記號；整個 notation 層只做序列轉換，不碰 `CubieCube`。

## Requirements

### Requirement: 代號 preset 格式
代號 preset SHALL 放在 `notation/presets/*.yaml`，格式為 `name` + `aliases: {代號: "標準序列"}`，支援一對一（`A → R`）與一對多（`Sx → R U R' U'`），序列可含整顆轉動 x/y/z、寬層轉、中間層與括號群組（如 `"(R U R' U')2"`，規則同打亂輸入）。記號清單以檔名列出，`standard` 為內建標準記號。

#### Scenario: 代號來回轉換一致
- **WHEN** 以 `expand(tokens)` 把自訂代號展開成標準記號，再以 `collapse(moves)` 轉回
- **THEN** 展開後的標準序列相同

#### Scenario: 代號定義使用群組
- **WHEN** 對照表含 `Sx2: "(R U R' U')2"`，展開 `Sx2`
- **THEN** 得到 `R U R' U' R U R' U'`

### Requirement: 對照表即時生效
系統 SHALL 每次求解都重新讀取代號 preset，修改 YAML 不需重啟。

#### Scenario: 修改 YAML 後立即生效
- **WHEN** 修改代號 YAML 後再次求解或讀取代號對照
- **THEN** 使用新的對照表

### Requirement: 輸入與輸出的代號轉換
輸入的打亂 SHALL 可用自訂代號；輸出的解法 MUST 同時提供自訂代號版（`moves`）與標準記號版（`moves_standard`）。輸出反向對應用最長匹配（先比序列長度，相同長度再比代號），收不掉的保留標準記號。

#### Scenario: 最長匹配
- **WHEN** 對照表有 `右: "R"`、`上: "U"`、`右上: "R U"`，輸出序列為 `R U F2`
- **THEN** 顯示為 `右上 F2`

### Requirement: 不支援的轉法與未定義代號
對應到不支援的轉法（用數字指定層數，例如 `3Rw`）的代號 MUST NOT 用於輸出，該位置一律顯示標準記號；若出現在輸入的打亂中，系統 SHALL 回報錯誤並指出該 token。未定義的代號也 SHALL 回報錯誤並指出是哪一個 token（介面顯示該 token）。

#### Scenario: 未定義代號
- **WHEN** 打亂含未定義的代號
- **THEN** 回報錯誤，並指出該 token

#### Scenario: 不支援的轉法不出現在輸出
- **WHEN** 對照表含 `W: "3Rw"`
- **THEN** 該代號不出現在輸出，也不出現在提供給介面的代號對照中

### Requirement: 代號對照供介面使用
`api.notation_aliases()` SHALL 回傳各記號 preset 的可用代號 → 標準 token 陣列，排除本版不支援的轉法；`standard` 對應空表。每次呼叫都重新讀取 YAML。

#### Scenario: 取得代號對照
- **WHEN** 呼叫 `notation_aliases()`
- **THEN** `standard` 為 `{}`，`mine` 含 `Sx: ["R", "U", "R'", "U'"]` ，也含 `Mx: ["M"]`

### Requirement: 整顆轉動與視角
`frame.py` SHALL 提供 24 種視角與 x/y/z 的換算表。輸入的打亂可以含 x/y/z；`strip_rotations(moves)` 把它換算成後續面轉的重新對應，核心不需要知道視角。解法以打亂結束時的視角表示。

#### Scenario: 含整顆轉動的打亂
- **WHEN** 打亂含 x/y/z
- **THEN** 核心收到的只有面轉，且求出的解在打亂結束時的視角下能復原

### Requirement: 寬層轉與中間層
打亂輸入、變數與代號定義 SHALL 支援寬層轉（`u r f d l b`，也可寫 `Uw Rw Fw Dw Lw Bw`，展開後統一成小寫）與中間層（`M E S`），後綴與面轉相同。M 與 L、E 與 D、S 與 F 同方向。展開後 MUST 保留為一步，取逆與逐步反向的規則同面轉。

交給核心時 `strip_rotations` SHALL 換算成面轉加整顆轉動：`M = L' R x'`、`E = U D' y'`、`S = F' B z`；寬層轉等於外層加中間層（`r = R M'`、`l = L M`、`u = U E'`、`d = D E`、`f = F S`、`b = B S'`），化簡後為 `r = L x`、`l = R x'`、`u = D y`、`d = U y'`、`f = B z`、`b = F z'`。求解的輸出不使用寬層轉與中間層；只接受面轉的地方（限定轉法、`target_moves`）MUST 回報錯誤。

#### Scenario: 換算等式
- **WHEN** 在不同拿法下分別執行上列等式的兩邊
- **THEN** 方塊狀態與結束時的視角相同（pytest）

#### Scenario: 顯示模型與換算一致
- **WHEN** 在顯示模型上直接轉寬層或中間層，並與換算後的面轉加整顆轉動比較
- **THEN** 54 格貼紙相同（pytest）

#### Scenario: 展開後仍是一步
- **WHEN** 展開 `(r U M2)-` 與 `(Rw U M)2'`
- **THEN** 分別得到 `M2 U' r'` 與 `r' U' M' r' U' M'`（pytest）

#### Scenario: 求解含寬層轉的打亂
- **WHEN** 求解 `r U R' U' r' F R F'`，並在顯示模型上依序執行打亂與解法
- **THEN** 方塊復原（pytest）

### Requirement: 記號互轉
notation 層 SHALL 提供把一段打亂從一種記號轉成另一種記號的函式：先展開成標準記號，再以目標對照表做最長匹配。括號群組與次方 MUST 保留，只轉換群組內的代號（最長匹配不跨越括號）。若結果無法完整還原原本的標準序列（例如自訂代號與標準記號同名），MUST 回報錯誤而不是改變方塊狀態。

#### Scenario: 標準記號轉自訂代號
- **WHEN** 對照表為 `右: "R"`、`上: "U"`、`右上: "R U"`，把 `R U F2` 從標準記號轉成該記號
- **THEN** 得到 `右上 F2`，再轉回標準記號為 `R U F2`

#### Scenario: 代號與標準記號衝突
- **WHEN** 對照表把 `R` 定義為 `U`，把 `R U` 轉成該記號
- **THEN** 回報衝突錯誤

#### Scenario: 未定義代號
- **WHEN** 轉換含未定義代號的打亂
- **THEN** 回報錯誤並指出該 token

#### Scenario: 保留群組結構
- **WHEN** 對照表為 `右: "R"`、`上: "U"`、`右上: "R U"`，把 `(R U)2 F2 (R)'` 從標準記號轉成該記號
- **THEN** 得到 `(右上)2 F2 (右)'`，再轉回標準記號為 `(R U)2 F2 (R)'`

### Requirement: 括號群組與正次方
打亂輸入 SHALL 支援括號群組：`(A)n` 代表序列 A 重複 n 次（n 為正整數，緊接在 `)` 之後、不可有空白）；沒寫次方時等於次方 1。群組內可以放面轉、x/y/z 與自訂代號，群組可以巢狀。括號本身也是 token 的分界，`R(U)` 與 `R (U)` 相同。展開只改寫符號，MUST NOT 依方塊狀態化簡。

#### Scenario: 正次方重複
- **WHEN** 展開 `(R U)2`
- **THEN** 得到 `R U R U`

#### Scenario: 沒寫次方
- **WHEN** 展開 `(R U) F`
- **THEN** 得到 `R U F`，與目前的行為相同

#### Scenario: 巢狀群組
- **WHEN** 展開 `((R U)2 F)2`
- **THEN** 得到 `R U R U F R U R U F`

#### Scenario: 群組內的自訂代號與整顆轉動
- **WHEN** 以 `mine` 記號展開 `(Sx y)2`
- **THEN** 得到 `R U R' U' y R U R' U' y`

#### Scenario: 括號是 token 分界
- **WHEN** 展開 `R(U)2`
- **THEN** 得到 `R U U`

#### Scenario: 不依狀態化簡
- **WHEN** 展開 `(R)4`
- **THEN** 得到 `R R R R`（4 步），不會消成空序列

### Requirement: 負次方取逆
`(A)-n` SHALL 代表 A 的逆序列重複 n 次。逆序列為 A 展開成標準記號後，把順序倒過來，每一步取反向：`X`↔`X'`、`X2` 不變，x/y/z 同理。自訂代號先展開再取逆。

#### Scenario: 逆一次
- **WHEN** 展開 `(R U)-1`
- **THEN** 得到 `U' R'`

#### Scenario: 逆兩次
- **WHEN** 展開 `(R U)-2`
- **THEN** 得到 `U' R' U' R'`

#### Scenario: 半圈與整顆轉動的逆
- **WHEN** 展開 `(R2 U x)-1`
- **THEN** 得到 `x' U' R2`

#### Scenario: 自訂代號的逆
- **WHEN** 以 `mine` 記號展開 `(Sx)-1`
- **THEN** 得到 `U R U' R'`

#### Scenario: 序列與其逆序列抵消
- **WHEN** 對隨機產生的序列 A（含面轉與 x/y/z），把 `A (A)-1` 套用到復原狀態
- **THEN** 方塊仍為復原狀態

#### Scenario: 乘積的逆
- **WHEN** 對隨機產生的序列 A、B，分別套用 `(A B)-1` 與 `(B)-1 (A)-1`
- **THEN** 兩者得到相同的方塊狀態

#### Scenario: 次方的逆
- **WHEN** 對隨機產生的序列 A 與 n（1 到 5），分別套用 `((A)n)-1`、`((A)-1)n` 與 `(A)-n`
- **THEN** 三者展開後的標準序列相同

#### Scenario: 連續兩次取逆
- **WHEN** 展開 `((R U)-1)-1`
- **THEN** 得到 `R U`

#### Scenario: 撇號寫法
- **WHEN** 舊公式 `(R U R' U')'` 和 `(R U)2'` 需要保留整體取逆效果，分別改寫成 `(R U R' U')-1` 和 `(R U)-2` 後展開
- **THEN** 分別得到 `U R U' R'` 和 `U' R' U' R'`

### Requirement: 省略數字的取逆
群組後綴只寫 `-` 時 SHALL 等同 `-1`；`-1` 維持合法。這個寫法同樣適用於變數與自訂代號的定義。負號不得與撇號混用。

#### Scenario: 只寫負號
- **WHEN** 展開 `(R U)-` 與 `((R U)- F)-`
- **THEN** 結果分別為 `U' R'` 與 `F' R U`（pytest）

### Requirement: 群組語法錯誤
群組寫法不合法時，系統 SHALL 回報錯誤並指出是哪一個 token：括號沒配對（指出 `(` 或 `)`）、空括號（指出 `()`）、次方格式錯誤、次方為 0、次方絕對值超過 999（皆指出次方文字），以及整段展開後超過 10,000 步（指出造成超出的次方文字）。這類錯誤 MUST 和代號錯誤一樣能在介面上顯示該 token。

#### Scenario: 括號沒配對
- **WHEN** 分別展開 `(R U` 與 `R U)`
- **THEN** 分別回報錯誤並指出 `(` 與 `)`

#### Scenario: 空括號
- **WHEN** 展開 `()2`
- **THEN** 回報錯誤並指出 `()`

#### Scenario: 次方為 0 或過大
- **WHEN** 分別展開 `(R U)0` 與 `(R U)1000`
- **THEN** 分別回報錯誤並指出 `0` 與 `1000`

#### Scenario: 次方格式錯誤
- **WHEN** 展開 `(R U)2F`
- **THEN** 回報錯誤並指出 `2F`

#### Scenario: 展開過長
- **WHEN** 展開 `((R U)99)99`
- **THEN** 回報錯誤並指出 `99`，不產生展開結果

#### Scenario: 介面指出群組錯誤
- **WHEN** 在打亂欄位輸入 `(R U`
- **THEN** 輸入欄位下方說明錯誤並指出 token `(`（pytest-qt）

### Requirement: 群組逐步反向
系統 SHALL 將 `(A)'` 解讀為先展開 A 的內層群組與自訂代號，再依原順序將每個標準轉動反向。面轉和 x/y/z 的四分之一圈互換方向，半圈不變。`(A)n'` SHALL 重複此結果 n 次，n 沿用正次方限制。打亂輸入與 YAML 代號定義都適用。單步後綴維持原義。

#### Scenario: 逐步反向與重複
- **WHEN** 分別展開 `(R U)'`、`(R U)2'`、`(R U R' U')'`
- **THEN** 依序得到 `R' U'`、`R' U' R' U'`、`R' U' R U`

#### Scenario: 面轉與整顆轉動
- **WHEN** 展開 `(R2' U' x y2 z')'`
- **THEN** 得到 `R2 U x' y2 z`

#### Scenario: 巢狀反向與取逆
- **WHEN** 分別展開 `((R U)')'`、`((R U)')-1` 和 `((R U)-1)'`
- **THEN** 依序得到 `R U`、`U R` 和 `U R`

#### Scenario: 代號與記號互轉
- **WHEN** 目標記號定義 `右上` 為 `R U`，將標準記號 `(R U)2'` 轉成目標記號
- **THEN** 得到 `(右上)2'`，展開為 `R' U' R' U'`

#### Scenario: YAML 使用逐步反向
- **WHEN** YAML 將代號 A 定義為 `(R U)'`，將 B 定義為 `(R U)-1`
- **THEN** 輸入 `A B` 展開為 `R' U' U' R'`

### Requirement: 變數與註解
打亂文字 SHALL 支援多行輸入：`#` 到行尾為註解；`名稱 = 序列` 定義變數（外面的引號可有可無）；其他行依序接起來就是要執行的序列。定義從下一行開始生效，MUST 能引用前面的變數，重複定義時以後面的為準。變數優先於標準記號與自訂代號；定義之前（包含它自己的右邊）維持原本的意思。變數只在該段文字內有效。

變數的重複 SHALL 使用括號次方；取逆除了括號次方，也 SHALL 可以直接寫 `A-` 或 `A-n`，等同 `(A)-` 與 `(A)-n`。這個寫法只適用於變數。變數後面直接加 `'` 或正數 MUST 報錯並說明正確寫法，不得解讀成面轉。名稱不合法、引號沒關、定義沒有內容、展開後超過 10,000 步時 MUST 報錯。規則全文見 `docs/move-variables.md`。

#### Scenario: 定義後執行
- **WHEN** 展開三行 `A= " R U R' "`、`B= " A U2 (A)-1"`、`B  # 執行這行`
- **THEN** 結果為 `R U R' U2 R U' R'`（pytest）

#### Scenario: 省略括號的取逆
- **WHEN** 定義 `A = R U` 後分別展開 `A-`、`A-2`、`(A- F)-`
- **THEN** 結果為 `U' R'`、`U' R' U' R'`、`F' R U`；沒有定義 `A` 時 `A-` 報錯，`R-` 也報錯（pytest）

#### Scenario: 變數加撇號
- **WHEN** 定義 `B = R U` 後寫 `B'` 或 `B2`
- **THEN** 報錯；沒有定義 `B` 時仍為面轉（pytest）

#### Scenario: 切換轉動記號
- **WHEN** 含變數與註解的文字從標準記號換成自訂記號再換回來
- **THEN** 只有轉法被轉換，變數、引號、註解與換行保留（pytest）

#### Scenario: 變數層層相疊
- **WHEN** 每個變數都由前一個變數重複兩次組成，共 60 層
- **THEN** 回報展開後超過 10,000 步（pytest）
