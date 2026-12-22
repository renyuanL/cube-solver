"""主視窗：選單列、兩個頁面（準備方塊／求解）、固定在右側的 3D 方塊，以及所有的狀態與邏輯。

版面（頂部只有導覽；左欄由上到下就是操作順序；3D 永遠在同一個位置）：

    ┌ 頂部列：① 準備方塊 › ② 求解（只有導覽）                       ┐
    ├ 左欄：輸入方式→輸入→下一步   │ 3D 方塊（固定）              [⟲] ┤
    │ 或：設定→開始求解→結果        │ （求解頁）時間軸＋播放控制        │
    └──────────────────────────────┴──────────────────────────────────┘

各頁的 widget 只負責顯示；求解、播放、記號、配色與預覽的邏輯都在這裡，
測試因此可以只透過 `window.*` 驗證（舊的屬性名稱保留在 `_expose_widgets()`）。

演算法一律透過 `cube_solver.api`；記號轉換用 `cube_solver.notation.mapping`（與求解同一套規則）。
3D view 由外部注入：正式執行時是 `CubeView`（OpenGL），測試時換成不需要 OpenGL 的假 view。
"""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from PySide6.QtCore import (
    QElapsedTimer,
    QEvent,
    QObject,
    QRect,
    QStandardPaths,
    Qt,
    QTimer,
)
from PySide6.QtGui import (
    QAction,
    QActionGroup,
    QCloseEvent,
    QGuiApplication,
    QKeySequence,
    QShowEvent,
    QTextCursor,
)
from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from cube_solver import api
from cube_solver.colors import scheme
from cube_solver.core.facelet import from_cubie
from cube_solver.errors import CubeSolverError
from cube_solver.gui import icons, scramble_file, stage_text, theme
from cube_solver.gui.cube_model import CubeModel
from cube_solver.gui.playback_bar import SPEED_STEP, PlaybackBar, icon_button
from cube_solver.gui.player import Player
from cube_solver.gui.preferences import DISPLAY_LABELS, PreferencesDialog
from cube_solver.gui.prepare_page import PreparePage
from cube_solver.gui.settings import DISPLAY_MODES, UiSettings
from cube_solver.gui.solution_panel import SolutionPanel
from cube_solver.gui.solve_bar import SolveBar
from cube_solver.gui.solve_worker import FunctionThread
from cube_solver.gui.widgets import PaneSplitter, StepTabs
from cube_solver.notation import macros, mapping, standard

PAGE_PREPARE = 0
PAGE_SOLVE = 1
PAGE_LABELS = ["準備方塊", "求解"]
DEFAULT_WINDOW_SIZE = (1280, 760)
"""第一次開啟（或保存的大小無效）時的視窗大小。"""
DEFAULT_LEFT_WIDTH = 440
"""左欄的預設寬度（雙擊分隔線回到這裡）。"""
LEFT_MIN_WIDTH = 300
"""左欄的最小寬度；拖到小於它的一半就整個收起（Qt 的內建行為）。"""
RIGHT_MIN_WIDTH = 360
FACELET_COUNT = 54
DEFAULT_OPTIMAL_STRATEGY = "kociemba"
"""「最佳解」開啟時預設的策略。"""
EXPANSION_LIMIT = 200
"""展開預覽最多顯示幾個 token；次方上限讓展開最長可達 10,000 步，全部列出會塞滿左欄。"""
RUN_MOVE_SECONDS = 0.25
"""執行打亂時每一步動畫最多幾秒。"""
RUN_TOTAL_SECONDS = 8.0
"""執行一次打亂的動畫大約最多幾秒：步數多時每一步按比例加快。"""
RUN_ANIMATION_LIMIT = 100
"""等待播放的步數超過這個數就不做動畫，直接顯示結果（最長可達 10,000 步，逐步播要好幾分鐘）。"""


@dataclass(frozen=True)
class SolveRequest:
    """一次求解的輸入（送到背景執行緒）。"""

    state: str
    method: str
    notation: str
    allowed_moves: str | None
    allow_rotations: bool
    strategy: str
    facelets: str | None
    """facelet 輸入時為該字串（已換成 URFDLB 面名），播放起點直接用它。"""
    use_hold: bool = True
    """是否套用解法的 hold；選自訂顏色配置時為 False（以使用者的拿法求解）。"""

    def run(self) -> api.Solution:
        """呼叫核心求解（在背景執行緒執行）。"""
        return api.solve(
            self.state,
            self.method,
            notation=self.notation,
            allowed_moves=self.allowed_moves,
            allow_rotations=self.allow_rotations,
            strategy=self.strategy,
            use_hold=self.use_hold,
        )


class CubeViewLike(Protocol):
    """主視窗需要的 3D view 介面（`CubeView` 與測試用的假 view 都符合）。"""

    def set_model(self, model: CubeModel) -> None: ...

    def animate(
        self, token: str, duration: float, after: CubeModel, done: Callable[[], None]
    ) -> None: ...

    def is_animating(self) -> bool: ...

    def set_colors(self, color_scheme: scheme.ColorScheme) -> None: ...

    def reset_camera(self) -> None: ...

    def set_mirrors_visible(self, visible: bool) -> None: ...


class MainWindow(QMainWindow):
    """魔術方塊求解器的主視窗。"""

    def __init__(self, view: QWidget, settings: UiSettings, tables_ready: bool = True) -> None:
        """
        Args:
            view: 3D view（需符合 `CubeViewLike`）。
            settings: 使用者設定（記號、顯示方式、顏色配置、視窗大小）。
            tables_ready: 表是否已就緒；未就緒時不能求解。
        """
        super().__init__()
        self.setWindowTitle("魔術方塊求解器")
        self.view = view
        self._view: CubeViewLike = view  # type: ignore[assignment]
        self._settings = settings
        self._tables_ready = tables_ready
        self._thread: FunctionThread | None = None
        self.solution: api.Solution | None = None
        self.player: Player | None = None
        self._undoing = False
        """最近一次的播放動畫是不是「上一步」（把已執行的轉動退回去）。"""
        self._step_target = 0
        """點選解法的某一步後，要自動執行到第幾個轉動為止；0 代表沒有。"""
        self._request: SolveRequest | None = None
        self.message_is_error = False
        self._executed: list[str] = []
        """「恢復原狀」之後執行過的所有轉動（標準記號，含 x/y/z）；求解時就是打亂。"""
        self._scramble_name = ""
        """上次儲存或載入的檔名，儲存時當作預設名稱。"""
        self._cube = CubeModel()
        """依序做完 `_executed` 的狀態。"""
        self._run_queue: list[str] = []
        """執行打亂時還沒播放的轉動。"""
        self._run_model = CubeModel()
        """執行打亂的動畫目前播到的狀態。"""
        self._run_seconds = RUN_MOVE_SECONDS
        self._runnable = False
        """打亂欄位目前的內容是否可以執行（合法而且不是空的）。"""
        self._preview = CubeModel()
        """輸入目前代表的狀態（執行過的打亂，或編輯中的顏色）；沒有解法時 3D 顯示它。"""
        self._elapsed = QElapsedTimer()
        self.elapsed_timer = QTimer(self)
        """求解中更新「已經過幾秒」。"""
        # 每 250 ms 檢查一次：Qt 的一般計時器可能提早約 5% 觸發，若每 1000 ms 一次，
        # 第一次會在 950 ms 左右、算出 0 秒，秒數就會整整落後一拍
        self.elapsed_timer.setInterval(250)

        self.preferences = PreferencesDialog(self)
        self.prepare = PreparePage()
        self.solve_bar = SolveBar()
        self.panel = SolutionPanel()
        self.playback = PlaybackBar()
        self._build_layout()
        self._expose_widgets()
        self._build_menus()
        self._load_choices()
        self._connect()
        self._restore_geometry()
        self.set_page(PAGE_PREPARE, reveal=False)
        self._update_edit_actions()
        self._update_solve_enabled()
        self._update_playback_enabled()

    # ── 版面 ──────────────────────────────────────────────────────

    def _build_layout(self) -> None:
        # 頂部列只放導覽（共同區域：這一列裡的東西會被看成全域的），頁面的操作一律在左欄
        self.page_switch = StepTabs(PAGE_LABELS)
        self.top_bar = QWidget()
        top = self.top_bar
        top.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        top.setProperty("role", "topbar")
        row = QHBoxLayout(top)
        row.setContentsMargins(theme.SPACE_LG, 0, theme.SPACE_LG, 0)
        row.addWidget(self.page_switch, 0, Qt.AlignmentFlag.AlignBottom)
        row.addStretch(1)

        # 左欄：準備頁的輸入／求解頁的「設定 → 開始求解 → 結果」
        solve_side = QWidget()
        sc = QVBoxLayout(solve_side)
        sc.setContentsMargins(0, 0, 0, 0)
        sc.setSpacing(0)
        sc.addWidget(self.solve_bar)
        sc.addSpacing(theme.SPACE_XL)
        sc.addWidget(self.panel, 1)
        self.side_stack = QStackedWidget()
        self.side_stack.addWidget(self.prepare)
        self.side_stack.addWidget(solve_side)
        left = QWidget()
        left.setMinimumWidth(LEFT_MIN_WIDTH)
        col = QVBoxLayout(left)
        col.setContentsMargins(theme.SPACE_LG, theme.SPACE_LG, theme.SPACE_SM, theme.SPACE_LG)
        col.addWidget(self.side_stack)

        # 右欄：3D 固定不動；只作用於 3D 的播放控制放在它下方
        # （準備頁放同高度的空白，3D 在兩頁的大小才會一樣）
        self.bottom_stack = QStackedWidget()
        self.bottom_stack.addWidget(QWidget())
        self.bottom_stack.addWidget(self.playback)
        # 「重設視角」放在 3D 區的右上角：與方塊狀態無關，所以不跟播放鍵放一起
        self.reset_view_button = icon_button("reset-view", "重設視角")
        self.reset_view_button.setParent(self.view)
        self.view.installEventFilter(self)
        right = QWidget()
        # 右欄至少要放得下整條播放列（含左右邊距），否則步數會被截斷、和速度擠在一起
        playback_width = self.playback.minimumSizeHint().width() + theme.SPACE_MD + theme.SPACE_LG
        right.setMinimumWidth(max(RIGHT_MIN_WIDTH, playback_width))
        col = QVBoxLayout(right)
        col.setContentsMargins(theme.SPACE_MD, theme.SPACE_LG, theme.SPACE_LG, theme.SPACE_LG)
        col.setSpacing(theme.SPACE_MD)
        col.addWidget(self.view, 1)
        col.addWidget(self.bottom_stack)

        # 分隔線平常看不到、滑過才出現；左欄可以收起（拖到最左邊或 ⌘\），3D 不行
        self.splitter = PaneSplitter(Qt.Orientation.Horizontal)
        self.splitter.addWidget(left)
        self.splitter.addWidget(right)
        self.splitter.setCollapsible(0, True)
        self.splitter.setCollapsible(1, False)
        # 視窗變大小時只有 3D 跟著變，左欄維持使用者調好的寬度
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 1)

        central = QWidget()
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(top)
        root.addWidget(self.splitter, 1)
        self.setCentralWidget(central)

    def _expose_widgets(self) -> None:
        """對外（測試）用的屬性：控制項搬到子元件後仍可用原本的名稱存取。"""
        prefs, prep, bar, panel, play = (
            self.preferences,
            self.prepare,
            self.solve_bar,
            self.panel,
            self.playback,
        )
        self.color_combo = prefs.color_combo
        self.color_message = prefs.color_message
        self.notation_combo = prefs.notation_combo
        self.notation_message = prefs.notation_message
        self.display_buttons = prefs.display_buttons
        self.scramble_edit = prep.scramble_edit
        self.scramble_grip = prep.scramble_grip
        self.load_button = prep.load_button
        self.save_button = prep.save_button
        self.file_message = prep.file_message
        self.scramble_message = prep.scramble_message
        self.scramble_note = prep.scramble_note
        self.scramble_expansion = prep.scramble_expansion
        self.scramble_order = prep.scramble_order
        self.run_count_label = prep.run_count_label
        self._set_run_count(0)
        self.scramble_expansion_title = prep.scramble_expansion_title
        self.scramble_expansion_moves = prep.scramble_expansion_moves
        self.facelet_editor = prep.facelet_editor
        self.input_tabs = prep.input_tabs
        self.input_switch = prep.input_switch
        self.random_button = prep.random_button
        self.run_button = prep.run_button
        self.restore_button = prep.restore_button
        self.next_page_button = prep.next_page_button
        self.method_combo = bar.method_combo
        self.strategy_label = bar.strategy_label
        self.strategy_combo = bar.strategy_combo
        self.face_checks = bar.face_checks
        self.allowed_edit = bar.allowed_edit
        self.rotations_check = bar.rotations_check
        self.restrict_button = bar.restrict_button
        self.settings_toggle = bar.settings_toggle
        self.summary_button = bar.summary_button
        self.solve_button = bar.solve_button
        self.message_label = panel.message_label
        self.total_label = panel.total_label
        self.summary_label = panel.summary_label
        self.optimality_label = panel.optimality_label
        self.copy_button = panel.copy_button
        self.start_button = play.start_button
        self.prev_button = play.prev_button
        self.play_button = play.play_button
        self.next_button = play.next_button
        self.end_button = play.end_button
        self.step_label = play.step_label
        self.speed_slider = play.speed_slider
        self.speed_label = play.speed_label

    @property
    def timeline_buttons(self) -> list[QPushButton]:
        """時間軸的分段按鈕（每次求解後重建）。"""
        return self.playback.timeline_buttons

    def step_buttons(self) -> list[QToolButton]:
        """解法面板的步驟小方塊。"""
        return self.panel.step_buttons()

    def page_widgets(self, page: int) -> list[QWidget]:
        """某一頁的內容（左欄、3D 下方）。"""
        stacks = (self.side_stack, self.bottom_stack)
        return [w for s in stacks if (w := s.widget(page)) is not None]

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802  # Qt 的命名
        """3D view 改變大小時，把「重設視角」固定在右上角。"""
        if watched is self.view and event.type() == QEvent.Type.Resize:
            button = self.reset_view_button
            button.adjustSize()
            button.move(self.view.width() - button.width() - theme.SPACE_SM, theme.SPACE_SM)
        return super().eventFilter(watched, event)

    # ── 選單 ──────────────────────────────────────────────────────

    def _action(
        self,
        text: str,
        slot: Callable[[], object],
        shortcut: str | QKeySequence | QKeySequence.StandardKey | None = None,
        role: QAction.MenuRole | None = None,
    ) -> QAction:
        action = QAction(text, self)
        action.triggered.connect(lambda _checked=False: slot())
        if shortcut is not None:
            action.setShortcut(QKeySequence(shortcut))
        if role is not None:
            action.setMenuRole(role)
        # 加到視窗本身：選單收起來（或 macOS 的系統選單列）時快捷鍵照樣有效
        self.addAction(action)
        return action

    def _build_menus(self) -> None:
        bar = self.menuBar()
        role = QAction.MenuRole

        file_menu = bar.addMenu("檔案")
        self.preferences_action = self._action(
            "偏好設定…", self.show_preferences, "Ctrl+,", role.PreferencesRole
        )
        self.quit_action = self._action(
            "結束", self.close, QKeySequence.StandardKey.Quit, role.QuitRole
        )
        self.load_action = self._action(
            "載入打亂序列…", self.load_scramble, QKeySequence.StandardKey.Open
        )
        self.save_action = self._action(
            "儲存打亂序列…", self.save_scramble, QKeySequence.StandardKey.Save
        )
        file_menu.addAction(self.load_action)
        file_menu.addAction(self.save_action)
        file_menu.addSeparator()
        file_menu.addAction(self.preferences_action)
        file_menu.addSeparator()
        file_menu.addAction(self.quit_action)

        # 編輯：作用在顏色編輯上。焦點在文字欄位時，⌘Z 會被文字欄位留給自己（文字的復原）
        edit_menu = bar.addMenu("編輯")
        self.undo_action = self._action(
            "復原", self.facelet_editor.undo, QKeySequence.StandardKey.Undo
        )
        self.redo_action = self._action(
            "重做", self.facelet_editor.redo, QKeySequence.StandardKey.Redo
        )
        # 複製／貼上不設快捷鍵，避免和文字的 ⌘C／⌘V 衝突
        self.copy_facelet_action = self._action("複製 facelet", self.copy_facelets)
        self.paste_facelet_action = self._action(
            "貼上 facelet", lambda: self.paste_facelets(QGuiApplication.clipboard().text())
        )
        edit_menu.addAction(self.undo_action)
        edit_menu.addAction(self.redo_action)
        edit_menu.addSeparator()
        edit_menu.addAction(self.copy_facelet_action)
        edit_menu.addAction(self.paste_facelet_action)

        cube_menu = bar.addMenu("方塊")
        self.random_action = self._action("隨機打亂", self.random_scramble, "Ctrl+R")
        self.reset_cube_action = self._action("重設為復原", self.reset_cube)
        self.solve_action = self._action("開始求解", self.solve, "Ctrl+Return")
        cube_menu.addAction(self.random_action)
        cube_menu.addAction(self.reset_cube_action)
        cube_menu.addSeparator()
        cube_menu.addAction(self.solve_action)

        self.play_menu = bar.addMenu("播放")
        self.play_action = self._action("播放／暫停", self.toggle_play, "Space")
        self.prev_action = self._action("上一步", self.step_back, "Left")
        self.next_action = self._action("下一步", self.step_forward, "Right")
        self.start_action = self._action("回到開頭", self.to_start, "Home")
        self.end_action = self._action("跳到結尾", self.to_end, "End")
        for action in (self.play_action, self.prev_action, self.next_action):
            self.play_menu.addAction(action)
        self.play_menu.addSeparator()
        self.play_menu.addAction(self.start_action)
        self.play_menu.addAction(self.end_action)

        view_menu = bar.addMenu("檢視")
        self.prepare_page_action = self._action(
            "準備方塊", lambda: self.set_page(PAGE_PREPARE), "Ctrl+1"
        )
        self.solve_page_action = self._action("求解", lambda: self.set_page(PAGE_SOLVE), "Ctrl+2")
        pages = QActionGroup(self)
        for action in (self.prepare_page_action, self.solve_page_action):
            action.setCheckable(True)
            pages.addAction(action)
            view_menu.addAction(action)
        view_menu.addSeparator()
        self.toggle_left_action = QAction("顯示左欄", self)
        self.toggle_left_action.setCheckable(True)
        self.toggle_left_action.setChecked(True)
        self.toggle_left_action.setShortcut(QKeySequence("Ctrl+\\"))
        self.toggle_left_action.triggered.connect(self.set_left_panel_visible)
        self.addAction(self.toggle_left_action)
        view_menu.addAction(self.toggle_left_action)
        display_menu = QMenu("解法顯示方式", self)
        modes = QActionGroup(self)
        self.display_actions: dict[str, QAction] = {}
        for mode in DISPLAY_MODES:
            action = self._action(DISPLAY_LABELS[mode], lambda m=mode: self._select_display(m))
            action.setCheckable(True)
            modes.addAction(action)
            display_menu.addAction(action)
            self.display_actions[mode] = action
        view_menu.addMenu(display_menu)
        view_menu.addSeparator()
        self.mirrors_action = QAction("顯示鏡子", self)
        self.mirrors_action.setCheckable(True)
        self.mirrors_action.toggled.connect(self.set_mirrors_visible)
        view_menu.addAction(self.mirrors_action)
        self.reset_view_action = self._action("重設視角", self.reset_view)
        view_menu.addAction(self.reset_view_action)

        help_menu = bar.addMenu("說明")
        self.about_action = self._action(
            "關於魔術方塊求解器", self.show_about, None, role.AboutRole
        )
        help_menu.addAction(self.about_action)

    def show_preferences(self) -> None:
        """打開偏好設定視窗（非模態）。"""
        self.preferences.show()
        self.preferences.raise_()
        self.preferences.activateWindow()

    def show_about(self) -> None:
        """關於視窗。"""
        QMessageBox.about(
            self,
            "關於魔術方塊求解器",
            "魔術方塊求解器\n\n3x3 魔術方塊的最佳解、近似最佳解與分階段解法（LBL、CFOP、Roux）。",
        )

    # ── 載入選項與連接 ────────────────────────────────────────────

    def _load_choices(self) -> None:
        for info in api.method_infos():
            self.method_combo.addItem(str(info["name"]), info["id"])
        self._method_names = {info["id"]: str(info["name"]) for info in api.method_infos()}
        self._optimal_methods = set(api.optimal_method_ids())
        names = api.notation_names()
        for name in names:
            label = "標準記號" if name == mapping.STANDARD else name
            self.notation_combo.addItem(label, name)
        saved = self._settings.notation
        self._notation = saved if saved in names else mapping.STANDARD
        self.notation_combo.setCurrentIndex(names.index(self._notation))
        display = self._settings.display
        for button in self.display_buttons.buttons():
            button.setChecked(button.property("mode") == display)
        self.display_actions[display].setChecked(True)
        self.mirrors_action.setChecked(self._settings.show_mirrors)
        self._load_color_schemes()

    def _load_color_schemes(self) -> None:
        """顏色配置選單：標準 ＋ 各 preset；還原上次的選擇（不存在或不合法時用標準）。"""
        self.color_combo.addItem(scheme.STANDARD.name, scheme.STANDARD_ID)
        for scheme_id in scheme.list_schemes():
            try:
                label = scheme.load(scheme_id).name
            except CubeSolverError:
                label = scheme_id  # 內容有誤仍列出，選取時再說明原因
            self.color_combo.addItem(label, scheme_id)
        saved = self._settings.color_scheme
        try:
            current = scheme.get(saved)
        except CubeSolverError:
            current = scheme.STANDARD
        self._color_scheme = current.id
        self.color_combo.setCurrentIndex(self.color_combo.findData(current.id))
        self._view.set_colors(current)
        self.facelet_editor.set_scheme(current)

    def _connect(self) -> None:
        # 最佳解預設用 Kociemba：數秒內就有 ≤ 20 步的解；IDA* 保證最短，但隨機狀態常要跑滿時限。
        # 使用者改選後會記在這裡，切到多段解法再切回來時還原
        self._kept_strategy = DEFAULT_OPTIMAL_STRATEGY
        self.method_combo.currentIndexChanged.connect(self._update_strategy_choices)
        self._update_strategy_choices()
        self.notation_combo.currentIndexChanged.connect(self._on_notation_changed)
        self.display_buttons.buttonClicked.connect(self._on_display_changed)
        self.load_button.clicked.connect(self.load_scramble)
        self.save_button.clicked.connect(self.save_scramble)
        self.random_button.clicked.connect(self.random_scramble)
        self.run_button.clicked.connect(self.run_scramble)
        self.restore_button.clicked.connect(self.restore_cube)
        self.solve_button.clicked.connect(self.solve)
        self.next_page_button.clicked.connect(lambda: self.set_page(PAGE_SOLVE))
        # 用「點了哪一頁」而不是「頁面改變」：左欄收起時點目前這一頁，也要把左欄打開
        self.page_switch.group.idClicked.connect(self.set_page)
        self.splitter.splitterMoved.connect(self._on_splitter_moved)
        self.splitter.handleDoubleClicked.connect(self.reset_left_width)
        self.scramble_grip.started.connect(self._start_scramble_resize)
        self.scramble_grip.dragged.connect(self._resize_scramble)
        self.solve_bar.set_collapsed(self._settings.solve_settings_collapsed)
        self.solve_bar.collapsedChanged.connect(self._save_settings_collapsed)
        self.start_button.clicked.connect(self.to_start)
        self.prev_button.clicked.connect(self.step_back)
        self.play_button.clicked.connect(self.toggle_play)
        self.next_button.clicked.connect(self.step_forward)
        self.end_button.clicked.connect(self.to_end)
        self.speed_slider.valueChanged.connect(self._on_speed_changed)
        self.color_combo.currentIndexChanged.connect(self._on_color_scheme_changed)
        self.reset_view_button.clicked.connect(self.reset_view)
        self.copy_button.clicked.connect(self.copy_solution)
        self.panel.stepClicked.connect(self.jump_to_step)
        # 打字只檢查寫法、更新展開預覽；按「執行打亂序列」方塊才會轉
        self.scramble_edit.textChanged.connect(self._parse_scramble)
        self.scramble_edit.textChanged.connect(self._on_scramble_edited)
        self._on_scramble_edited()
        self.facelet_editor.changed.connect(self._refresh_preview)
        self.facelet_editor.changed.connect(self._update_edit_actions)
        self.input_tabs.currentChanged.connect(self._update_edit_actions)
        self.facelet_editor.loadFromScrambleRequested.connect(self.load_editor_from_scramble)
        self.input_tabs.currentChanged.connect(self._refresh_preview)
        self.elapsed_timer.timeout.connect(self._update_elapsed)

    def _save_settings_collapsed(self, collapsed: bool) -> None:
        self._settings.solve_settings_collapsed = collapsed

    # ── 頁面與視窗 ────────────────────────────────────────────────

    def current_page(self) -> int:
        """目前的頁面（`PAGE_PREPARE` 或 `PAGE_SOLVE`）。"""
        return self.side_stack.currentIndex()

    def set_page(self, page: int, reveal: bool = True) -> None:
        """切換頁面：左欄與 3D 下方一起換；3D 本身不動。

        `reveal` 為 True 時，左欄收起就先打開：選頁面就是要看那一頁的操作。
        """
        if reveal and self.left_panel_collapsed():
            self.set_left_panel_visible(True)
        for stack in (self.side_stack, self.bottom_stack):
            stack.setCurrentIndex(page)
        self.page_switch.setCurrentIndex(page)
        (self.prepare_page_action if page == PAGE_PREPARE else self.solve_page_action).setChecked(
            True
        )

    def _restore_geometry(self) -> None:
        rect = self._settings.window_rect
        if rect is None:
            self.resize(*DEFAULT_WINDOW_SIZE)
        else:
            self.resize(rect.size())
            # 只在位置仍落在某個螢幕上時才移過去（外接螢幕拔掉後不會跑到看不到的地方）
            if any(
                s.availableGeometry().contains(rect.topLeft()) for s in QGuiApplication.screens()
            ):
                self.move(rect.topLeft())
        self._left_width = self._settings.left_width or DEFAULT_LEFT_WIDTH
        self._left_collapsed = self._settings.left_collapsed
        if self._settings.scramble_height is not None:
            self.scramble_edit.set_wanted_height(self._settings.scramble_height)
        self._layout_applied = False

    def showEvent(self, event: QShowEvent) -> None:  # noqa: N802  # Qt 的命名
        """第一次顯示時才套用左欄寬度：這時 splitter 已有實際寬度，`setSizes` 才會精確。"""
        super().showEvent(event)
        if not self._layout_applied:
            self._layout_applied = True
            self._apply_left_width(0 if self._left_collapsed else self._left_width)

    # ── 左欄寬度 ──────────────────────────────────────────────────

    def _apply_left_width(self, width: int) -> None:
        total = sum(self.splitter.sizes()) or self.splitter.width()
        self.splitter.setSizes([width, max(0, total - width)])
        self._sync_left_action()

    def left_panel_collapsed(self) -> bool:
        """左欄是否收起（寬度為 0）。"""
        if not self._layout_applied:
            return self._left_collapsed
        return self.splitter.sizes()[0] == 0

    def set_left_panel_visible(self, visible: bool) -> None:
        """顯示或收起左欄；顯示時回到收起前的寬度。"""
        if not self._layout_applied:
            self._left_collapsed = not visible
            self._sync_left_action()
            return
        if not visible and not self.left_panel_collapsed():
            self._left_width = self.splitter.sizes()[0]
        self._apply_left_width(self._left_width if visible else 0)

    def toggle_left_panel(self) -> None:
        """切換左欄的顯示與收起。"""
        self.set_left_panel_visible(self.left_panel_collapsed())

    def reset_left_width(self) -> None:
        """左欄回到預設寬度（雙擊分隔線）。"""
        self._left_width = DEFAULT_LEFT_WIDTH
        self._apply_left_width(DEFAULT_LEFT_WIDTH)

    def _start_scramble_resize(self) -> None:
        self._resize_from = (self.splitter.sizes()[0], self.scramble_edit.height())

    def _resize_scramble(self, dx: int, dy: int) -> None:
        """拖曳打亂欄位的把手。欄位永遠和左欄一樣寬，所以調寬度就是調左欄（不會收起）。"""
        width, height = self._resize_from
        self.prepare.set_scramble_height(height + dy)
        if dx or self.splitter.sizes()[0] != width:
            self._apply_left_width(max(LEFT_MIN_WIDTH, width + dx))
            self._left_width = self.splitter.sizes()[0]

    def _on_splitter_moved(self, _pos: int, _index: int) -> None:
        width = self.splitter.sizes()[0]
        if width > 0:
            self._left_width = width
        self._sync_left_action()

    def _sync_left_action(self) -> None:
        self.toggle_left_action.blockSignals(True)
        self.toggle_left_action.setChecked(not self.left_panel_collapsed())
        self.toggle_left_action.blockSignals(False)

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802  # Qt 的命名
        """關閉時記住視窗大小、左欄寬度與是否收起。"""
        self._settings.window_rect = QRect(self.pos(), self.size())
        if self._layout_applied:  # 從沒顯示過的視窗沒有實際的寬度，保留原本的設定
            self._settings.left_width = self._left_width
            self._settings.scramble_height = self.scramble_edit.wanted_height
            self._settings.left_collapsed = self.left_panel_collapsed()
        self.preferences.close()
        super().closeEvent(event)

    def changeEvent(self, event: QEvent) -> None:  # noqa: N802
        """主題切換（palette 改變）時重新為圖示著色。"""
        if event.type() == QEvent.Type.PaletteChange:
            self._recolor_icons()
        super().changeEvent(event)

    def _recolor_icons(self) -> None:
        tokens = theme.current()
        for button in self.findChildren(QToolButton):
            name = button.property("icon_name")
            if name:
                color = tokens.text_secondary if button is self.copy_button else tokens.text
                button.setIcon(icons.icon(str(name), color))

    # ── 狀態 ──────────────────────────────────────────────────────

    def set_tables_ready(self, ready: bool) -> None:
        """表就緒後才允許求解與隨機打亂（隨機打亂需要 Kociemba 的表）。"""
        self._tables_ready = ready
        self._update_solve_enabled()

    def _update_solve_enabled(self) -> None:
        busy = self._thread is not None
        can_solve = self._tables_ready and not busy
        self.solve_button.setEnabled(can_solve)
        self.solve_action.setEnabled(can_solve)
        # 求解中不能換配置：結果的拿法要與畫面一致
        self.color_combo.setEnabled(not busy)
        self.random_button.setEnabled(self._tables_ready)
        self.random_action.setEnabled(self._tables_ready)
        # 求解中不能改變方塊狀態：否則算出來的解法會對不上畫面上的方塊
        self._update_run_enabled()
        self.restore_button.setEnabled(not busy)
        self.reset_cube_action.setEnabled(not busy)
        if not self._tables_ready:
            self._show_message("表尚未就緒，完成前無法求解。")

    def _show_message(self, text: str, error: bool = False) -> None:
        self.message_label.setText(text)
        self.message_label.setVisible(bool(text))
        self.message_is_error = error
        theme.set_role(self.message_label, "error" if error else "caption")

    def _notes(self, name: str | None = None) -> mapping.Notation | None:
        """記號名稱 → 對照表；標準記號為 None。每次重新讀檔，修改 YAML 後即時生效。"""
        name = self._notation if name is None else name
        return None if name == mapping.STANDARD else mapping.load(name)

    @property
    def notation(self) -> str:
        """目前選的轉動記號。"""
        return self._notation

    def display_mode(self) -> str:
        """目前的解法顯示方式。"""
        button = self.display_buttons.checkedButton()
        return str(button.property("mode")) if button else "both"

    def _update_strategy_choices(self) -> None:
        """依解法調整策略選單：單一段、整顆復原的解法可選 Kociemba，其他只能選 IDA*。

        切到只能選 IDA* 的解法時記住原本的選擇，切回來時還原。
        """
        allowed = self.method_combo.currentData() in self._optimal_methods
        item = self.strategy_combo.model().item(self.strategy_combo.findData("kociemba"))
        if allowed:
            item.setEnabled(True)
            self.strategy_combo.setCurrentIndex(self.strategy_combo.findData(self._kept_strategy))
            return
        if item.isEnabled():
            self._kept_strategy = str(self.strategy_combo.currentData())
        item.setEnabled(False)
        self.strategy_combo.setCurrentIndex(self.strategy_combo.findData("ida"))

    def strategy(self) -> str:
        """求解用的策略：多段解法只能選 IDA*，完整指定的段固定用 IDA*（保證最短）。"""
        if self.method_combo.currentData() in self._optimal_methods:
            return str(self.strategy_combo.currentData())
        return "ida"

    def input_mode(self) -> str:
        """`scramble` 或 `facelets`（目前的輸入方式）。"""
        return "scramble" if self.input_tabs.currentIndex() == 0 else "facelets"

    def allowed_moves(self) -> str | None:
        """限定轉法：文字優先；沒填文字時用勾選的面；全部勾選代表不限定。"""
        return self.solve_bar.allowed_moves()

    # ── 3D 預覽 ───────────────────────────────────────────────────

    def _show_model(self, model: CubeModel) -> None:
        """立刻顯示某個狀態；還沒播完的打亂動畫一併取消。"""
        self._run_queue.clear()
        self._view.set_model(model)

    def _refresh_preview(self) -> None:
        """換輸入方式或編輯顏色時，更新 3D 顯示的狀態。"""
        if self.input_mode() == "scramble":
            model = self._cube.copy()
        else:
            # 顏色編輯：編輯中的狀態原樣預覽，沒填的格子在 3D 上是灰色
            model = CubeModel.partial(self.facelet_editor.state.text())
        if model.facelets() == self._preview.facelets():
            return
        self._preview = model
        # 起始狀態變了：已求出的解法對不上新的起點，清掉
        if self.player is not None and self.player.start.facelets() != model.facelets():
            self._clear_solution("輸入改變了，請重新求解。")
        elif self.player is None:
            self._show_model(model)

    def _parse_scramble(self) -> list[str] | None:
        """解析打亂欄位，回傳標準記號的轉動；不合法時回傳 None。不會轉動方塊。

        不合法時顯示錯誤，含括號群組或變數時顯示展開預覽（兩者不同時出現）。
        """
        message = self.scramble_message
        text = self.scramble_edit.toPlainText()
        try:
            notes = self._notes()
            program = mapping.expand_program(text, notes)
        except CubeSolverError as e:
            message.setText(self._format_error(e))
            message.show()
            self.scramble_note.hide()
            self.scramble_expansion.hide()
            self.scramble_order.hide()
            self._update_run_enabled(False)
            return None
        message.hide()
        tokens = program.tokens
        self._show_variable_note(program, notes)
        self._show_expansion(tokens if program.has_groups or program.uses_variables else None)
        self._show_order(tokens)
        self._update_run_enabled(bool(tokens))
        return tokens

    def _show_variable_note(self, program: macros.Program, notes: mapping.Notation | None) -> None:
        """提醒哪些變數蓋過了同名的轉法或自訂代號；只有定義時說明還缺要執行的序列。"""
        aliases = notes.aliases if notes is not None else {}
        same = [n for n in program.variables if macros.is_move(n) or n in aliases]
        lines = []
        if same:
            names = "、".join(same)
            lines.append(f"注意：{names} 已定義為變數，定義之後的 {names} 不再是原本的轉法")
        if program.variables and not program.tokens:
            lines.append("目前只有變數定義，請再加一行要執行的序列")
        self.scramble_note.setText("\n".join(lines))
        self.scramble_note.setVisible(bool(lines))

    def _show_expansion(self, tokens: list[str] | None) -> None:
        """展開預覽：用目前的記號收回代號，步數只算面轉；太長時截斷。`None` 代表不顯示。"""
        if tokens is None:
            self.scramble_expansion.hide()
            return
        labels = mapping.collapse(tokens, self._notes())
        length = sum(1 for t in tokens if not standard.is_rotation(t))
        shown = " ".join(labels[:EXPANSION_LIMIT])
        if len(labels) > EXPANSION_LIMIT:
            shown += " …"
        self.scramble_expansion_title.setText(f"展開（{length} 步）")
        self.scramble_expansion_moves.setText(shown)
        self.scramble_expansion.show()

    def _show_order(self, tokens: list[str]) -> None:
        """說明這段打亂重複執行幾次會回到開始前的狀態；沒有轉動時不顯示。"""
        if not tokens:
            self.scramble_order.hide()
            return
        order = api.sequence_order(tokens)
        if order == 1:
            text = "此序列執行後，方塊狀態不變"
        else:
            text = f"此序列執行 {order} 次會回到初始狀態"
        self.scramble_order.setText(text)
        self.scramble_order.show()

    # ── 執行打亂 ──────────────────────────────────────────────────

    def _update_run_enabled(self, runnable: bool | None = None) -> None:
        """打亂欄位有合法的轉動、而且不在求解中，才能按「執行打亂序列」。

        `runnable` 省略時沿用上一次解析的結果。
        """
        if runnable is not None:
            self._runnable = runnable
        self.run_button.setEnabled(self._runnable and self._thread is None)

    def run_scramble(self) -> None:
        """從畫面上目前的狀態開始，執行打亂欄位的轉動；重複按會接著做。"""
        tokens = self._parse_scramble()
        if not tokens or self._thread is not None:
            return
        if self.player is not None:
            # 解法播到一半時，畫面上的狀態是「打亂＋已播的步驟」，要從那裡接著做
            if self.player.start.facelets() == self._cube.facelets():
                self._executed += self.player.tokens[: self.player.index]
                self._cube = self.player.model.copy()
            self._preview = self._cube.copy()
            self._clear_solution("方塊狀態改變了，請重新求解。")
        if not self._run_queue:
            self._run_model = self._cube.copy()
        self._set_run_count(self._run_count + 1)
        self._executed += tokens
        self._cube.apply_all(tokens)
        self._preview = self._cube.copy()
        was_running = self._view.is_animating()
        self._run_queue += tokens
        if len(self._run_queue) > RUN_ANIMATION_LIMIT:
            self._show_model(self._preview)
            return
        self._run_seconds = min(RUN_MOVE_SECONDS, RUN_TOTAL_SECONDS / len(self._run_queue))
        # 前一次還在播就只排進佇列，目前這一步播完會自己接下去
        if not was_running:
            self._run_next_move()

    def _set_run_count(self, count: int) -> None:
        """更新「執行打亂序列」按過的次數；從上次恢復原狀開始算，改了文字也繼續累計。"""
        self._run_count = count
        self.run_count_label.setText(f"已執行打亂序列 {count} 次")

    def _run_next_move(self) -> None:
        """播放佇列中的下一個轉動；播完再呼叫自己，直到佇列清空。"""
        if not self._run_queue:
            return
        token = self._run_queue.pop(0)
        self._run_model.apply(token)
        self._view.animate(token, self._run_seconds, self._run_model.copy(), self._run_next_move)

    def restore_cube(self) -> None:
        """恢復原狀：方塊回到六面完成的狀態，解法清除；打亂欄位的文字保留，可以再執行一次。"""
        self._executed = []
        self._cube = CubeModel()
        self._preview = CubeModel()
        self._set_run_count(0)
        self._clear_solution("")

    def _not_executed_reason(self) -> str | None:
        """打亂欄位有文字、但還沒執行過任何打亂時，說明為什麼不能繼續；可以繼續時為 None。

        方塊還是原狀，這時求解只會得到 0 步，容易誤會成打亂沒有作用。
        """
        if self._executed or not self.scramble_edit.toPlainText().strip():
            return None
        tokens = self._parse_scramble()
        if tokens is None:
            return self.scramble_message.text()
        if not tokens:
            return None  # 只有註解或變數定義，沒有東西可執行
        return "打亂序列還沒執行，請先在「準備方塊」按「執行打亂序列」。"

    def load_editor_from_scramble(self) -> None:
        """把執行打亂後的方塊狀態填進顏色編輯；還沒執行或不合法時說明原因、編輯器不變。

        用核心的狀態（不含整顆轉動造成的視角）轉回 facelet，中心格才會是 URFDLB 的順序。
        """
        reason = self._not_executed_reason()
        if reason is not None:
            self.facelet_editor.show_error(reason)
            return
        self.facelet_editor.load(from_cubie(api.parse_state(" ".join(self._executed)).cube))

    def copy_facelets(self) -> None:
        """顏色編輯填好且合法時，把 54 字元的 URFDLB 字串放到剪貼簿。"""
        if self.facelet_editor.check().kind == "ok":
            QGuiApplication.clipboard().setText(self.facelet_editor.state.text())

    def _update_edit_actions(self) -> None:
        """復原／重做只在顏色編輯有步驟時可用；複製只在填好且合法時可用。"""
        editing = self.input_mode() == "facelets"
        state = self.facelet_editor.state
        self.undo_action.setEnabled(editing and state.can_undo())
        self.redo_action.setEnabled(editing and state.can_redo())
        self.copy_facelet_action.setEnabled(self.facelet_editor.check().kind == "ok")

    def paste_facelets(self, text: str) -> None:
        """貼上 facelet 字串（任意 6 種符號，依中心格對應）：合法就切到顏色編輯並填入。"""
        try:
            facelets = from_cubie(api.parse_state("".join(text.split())).cube)
        except CubeSolverError as e:
            self.facelet_editor.show_error(self._format_error(e))
            return
        self.set_page(PAGE_PREPARE)
        self.input_tabs.setCurrentIndex(1)
        self.facelet_editor.load(facelets)

    # ── 記號 ──────────────────────────────────────────────────────

    def _on_notation_changed(self, index: int) -> None:
        new = str(self.notation_combo.itemData(index))
        if new == self._notation:
            return
        text = self.scramble_edit.toPlainText().strip()
        try:
            converted = mapping.translate(text, self._notes(), self._notes(new)) if text else ""
        except CubeSolverError as e:
            # 轉不過去：保留原文字與原設定，並說明原因
            self.notation_message.setText(self._format_error(e))
            self.notation_message.show()
            self.notation_combo.blockSignals(True)
            self.notation_combo.setCurrentIndex(self.notation_combo.findData(self._notation))
            self.notation_combo.blockSignals(False)
            return
        self.notation_message.hide()
        # 先換記號再換文字：文字要用新記號解析
        self._notation = new
        self._settings.notation = new
        if text:
            self.scramble_edit.setPlainText(converted)
        # 展開預覽用目前的記號收回代號：文字沒變時也要重新整理
        self._parse_scramble()
        self._render_stages()

    def _select_display(self, mode: str) -> None:
        """從「檢視」選單切換顯示方式：同步偏好設定裡的按鈕。"""
        for button in self.display_buttons.buttons():
            if button.property("mode") == mode:
                button.setChecked(True)
        self._on_display_changed()

    def _on_display_changed(self) -> None:
        mode = self.display_mode()
        self.display_actions[mode].setChecked(True)
        self._settings.display = mode
        self._render_stages()

    # ── 顏色配置與視角 ────────────────────────────────────────────

    @property
    def color_scheme(self) -> str:
        """目前的顏色配置 id（`standard` 為標準配置）。"""
        return self._color_scheme

    def _on_color_scheme_changed(self, index: int) -> None:
        new_id = str(self.color_combo.itemData(index))
        if new_id == self._color_scheme:
            return
        try:
            new = scheme.get(new_id)  # 每次重新讀檔，修改 YAML 後即時生效
        except CubeSolverError as e:
            # 不合法：說明原因，保留原本的選擇
            self.color_message.setText(self._format_error(e))
            self.color_message.show()
            self.color_combo.blockSignals(True)
            self.color_combo.setCurrentIndex(self.color_combo.findData(self._color_scheme))
            self.color_combo.blockSignals(False)
            return
        self.color_message.hide()
        # 「標準」照常套用解法的 hold、自訂配置不套用；兩者互換代表拿法改變
        hold_changed = (self._color_scheme == scheme.STANDARD_ID) != (new_id == scheme.STANDARD_ID)
        self._color_scheme = new_id
        self._settings.color_scheme = new_id
        if hold_changed and self.solution is not None and api.method_has_hold(self.solution.method):
            self._clear_solution("顏色配置改變了拿法，請重新求解。")
        self._view.set_colors(new)
        if self.player is None:
            # 換配色會中斷進行中的打亂動畫，直接顯示做完的狀態
            self._show_model(self._preview)
        self.facelet_editor.set_scheme(new)

    def _clear_solution(self, message: str) -> None:
        """清除解法、播放器與時間軸，3D 回到目前輸入的預覽。"""
        self.solution = None
        self.player = None
        self._render_stages()
        self._build_timeline()
        self._show_model(self._preview)
        self._update_playback_enabled()
        self._show_message(message)

    def reset_view(self) -> None:
        """視角回到預設方位；方塊狀態與播放位置不變。"""
        self._view.reset_camera()

    def set_mirrors_visible(self, visible: bool) -> None:
        """顯示或隱藏 3D 的三面鏡子並記住選擇；方塊狀態與播放位置不變。"""
        self._view.set_mirrors_visible(visible)
        self._settings.show_mirrors = visible

    def reset_cube(self) -> None:
        """重設為復原：清空輸入與解法，3D 為復原狀態。"""
        self.scramble_edit.clear()
        self.facelet_editor.reset_solved()
        self.restore_cube()

    def random_scramble(self) -> None:
        """產生隨機狀態打亂，以目前的轉動記號填入準備頁的打亂欄位；按執行才會轉動。"""
        try:
            scramble = api.random_scramble()
            text = mapping.translate(scramble, None, self._notes())
        except CubeSolverError as e:
            self._show_message(f"無法產生打亂：{self._format_error(e)}", error=True)
            return
        self.set_page(PAGE_PREPARE)
        self.input_tabs.setCurrentIndex(0)
        self.scramble_edit.setPlainText(text)
        self.notation_message.hide()

    # ── 打亂序列檔 ────────────────────────────────────────────────

    def _on_scramble_edited(self) -> None:
        """文字改了：上一次儲存或載入的訊息不再成立；沒有文字時不能儲存。"""
        self.file_message.hide()
        has_text = bool(self.scramble_edit.toPlainText().strip())
        self.save_button.setEnabled(has_text)
        self.save_action.setEnabled(has_text)

    def _show_file_message(self, text: str, error: bool = False) -> None:
        self.set_page(PAGE_PREPARE)
        self.input_tabs.setCurrentIndex(0)
        self.file_message.setText(text)
        theme.set_role(self.file_message, "error" if error else "caption")
        self.file_message.show()

    def _ask_scramble_path(self, saving: bool) -> Path | None:
        """開啟系統的檔案對話框；取消時為 None。要取代已存在的檔案時，對話框會先詢問。"""
        documents = QStandardPaths.StandardLocation.DocumentsLocation
        folder = self._settings.scramble_dir
        if not folder or not Path(folder).is_dir():
            folder = QStandardPaths.writableLocation(documents)
        dialog = QFileDialog(self, "儲存打亂序列" if saving else "載入打亂序列", folder)
        if saving:
            dialog.setAcceptMode(QFileDialog.AcceptMode.AcceptSave)
            dialog.setNameFilter(scramble_file.SAVE_FILTER)
            # 由對話框補上副檔名，才會用完整的檔名檢查是否已存在
            suffix = scramble_file.SUFFIX.removeprefix(".")
            dialog.setDefaultSuffix(suffix)
            dialog.filterSelected.connect(
                lambda name: dialog.setDefaultSuffix("txt" if "*.txt" in name else suffix)
            )
            dialog.selectFile(self._scramble_name)
        else:
            dialog.setFileMode(QFileDialog.FileMode.ExistingFile)
            dialog.setNameFilter(scramble_file.OPEN_FILTER)
        if not dialog.exec():
            return None
        return Path(dialog.selectedFiles()[0])

    def _remember_scramble_file(self, path: Path) -> None:
        self._scramble_name = path.name
        self._settings.scramble_dir = str(path.parent)

    def save_scramble(self) -> None:
        """把打亂欄位的文字原樣存成檔案；寫法有誤也可以存，之後再改。"""
        path = self._ask_scramble_path(saving=True)
        if path is None:
            return
        try:
            scramble_file.save(path, self.scramble_edit.toPlainText())
        except CubeSolverError as e:
            self._show_file_message(self._format_error(e), error=True)
            return
        self._remember_scramble_file(path)
        self._show_file_message(f"已儲存：{path.name}")

    def load_scramble(self) -> None:
        """從檔案載入打亂欄位；和打字一樣，要按「執行打亂序列」方塊才會轉。"""
        path = self._ask_scramble_path(saving=False)
        if path is None:
            return
        try:
            text = scramble_file.load(path)
        except CubeSolverError as e:
            self._show_file_message(self._format_error(e), error=True)
            return
        # 用游標取代全文而不是 setPlainText：這樣才能用 ⌘Z／Ctrl+Z 找回原本的文字
        cursor = self.scramble_edit.textCursor()
        cursor.select(QTextCursor.SelectionType.Document)
        cursor.insertText(text)
        self._remember_scramble_file(path)
        self._show_file_message(f"已載入：{path.name}")
        self.scramble_edit.setFocus()

    # ── 求解 ──────────────────────────────────────────────────────

    def solve(self) -> None:
        """切到求解頁，在背景執行緒求解；完成後顯示解法並載入播放器。

        左欄收起時不自動打開：使用者可能正專心看 3D，結果在打開左欄後就看得到。
        """
        self.set_page(PAGE_SOLVE, reveal=False)
        if self._thread is not None or not self._tables_ready:
            return
        facelets = None
        if self.input_mode() == "facelets":
            # 顏色編輯沒填滿或不合法就不求解，直接說明原因（與編輯器下方的訊息相同）
            check = self.facelet_editor.check()
            if check.kind != "ok":
                self._show_message(check.message, error=True)
                return
            facelets = self.facelet_editor.state.facelets()
            state = facelets
        else:
            reason = self._not_executed_reason()
            if reason is not None:
                self._show_message(reason, error=True)
                return
            # 求解的是畫面上的方塊，也就是執行過的所有轉動，不是欄位裡的文字
            try:
                state = mapping.translate(" ".join(self._executed), None, self._notes())
            except CubeSolverError as e:
                self._show_message(f"錯誤：{self._format_error(e)}", error=True)
                return
        request = SolveRequest(
            state=state,
            method=str(self.method_combo.currentData()),
            notation=self._notation,
            allowed_moves=self.allowed_moves(),
            allow_rotations=self.rotations_check.isChecked(),
            strategy=self.strategy(),
            facelets=facelets,
            use_hold=self._color_scheme == scheme.STANDARD_ID,
        )
        self._request = request
        thread = FunctionThread(lambda _t: request.run())
        thread.succeeded.connect(self._on_solved)
        thread.failed.connect(self._on_solve_failed)
        thread.finished.connect(self._on_thread_finished)
        self._thread = thread
        self._update_solve_enabled()
        self._show_message("求解中…")
        self._elapsed.start()
        self.elapsed_timer.start()
        thread.start()

    def _update_elapsed(self) -> None:
        if self._thread is None:
            return
        seconds = self._elapsed.elapsed() // 1000
        self._show_message(f"求解中… {seconds} 秒" if seconds else "求解中…")

    def is_solving(self) -> bool:
        """是否有求解正在進行。"""
        return self._thread is not None

    def _on_thread_finished(self) -> None:
        self.elapsed_timer.stop()
        if self._thread is not None:
            self._thread.deleteLater()
        self._thread = None
        self._update_solve_enabled()

    def _on_solved(self, solution: api.Solution) -> None:
        self.elapsed_timer.stop()
        self.show_solution(solution, facelets=self._request.facelets if self._request else None)

    def _on_solve_failed(self, error: Exception) -> None:
        self.elapsed_timer.stop()
        self._show_message(f"錯誤：{self._format_error(error)}", error=True)

    @staticmethod
    def _format_error(error: Exception) -> str:
        token = getattr(error, "token", None)
        text = str(error)
        if token and token not in text:
            text += f"（代號：{token}）"
        return text

    def show_solution(self, solution: api.Solution, facelets: str | None = None) -> None:
        """顯示解法並載入播放器（求解完成時呼叫；測試也可直接呼叫）。"""
        self.solution = solution
        # 完成時總步數已用大字顯示，不再重複；只有超時才需要訊息提醒
        if solution.complete:
            self._show_message("")
        else:
            self._show_message(f"超時，只完成部分階段：{solution.total_length} 步", error=True)
        self.player = Player.from_solution(solution, facelets=facelets)
        self.player.speed = self.speed_slider.value() * SPEED_STEP
        self._step_target = 0
        self._render_stages()
        self._show_model(self.player.model)
        self._build_timeline()
        self._update_playback_enabled()

    # ── 解法面板 ──────────────────────────────────────────────────

    def _stage_views(self) -> list[stage_text.StageView]:
        if self.solution is None:
            return []
        try:
            notes = self._notes()
        except CubeSolverError:
            notes = None
        return stage_text.build(self.solution, notes, self.display_mode())

    def stage_texts(self) -> list[list[str]]:
        """解法列表的內容：每段一個清單，第一行是段名與步數，其後是轉法。"""
        return [stage_text.text_lines(v) for v in self._stage_views()]

    def _render_stages(self) -> None:
        sol = self.solution
        if sol is None:
            self.panel.show_stages([], "", "", "")
            return
        rot = f"，整顆轉動 {sol.rotations} 次" if sol.rotations else ""
        name = self._method_names.get(sol.method, sol.method)
        seconds = sol.elapsed_ms / 1000
        digits = 2 if sol.elapsed_ms < 10000 else 1
        summary = f"{name}：共 {sol.total_length} 步（HTM{rot}），耗時 {seconds:.{digits}f} 秒"
        self.panel.show_stages(
            self._stage_views(), str(sol.total_length), summary, self._optimality_note(sol)
        )
        self._update_step_highlight()

    def _optimality_note(self, sol: api.Solution) -> str:
        """說明這個解是否保證最短；只對可證明最短的解法顯示。"""
        if sol.method not in self._optimal_methods:
            return ""
        if sol.optimal:
            return "已證明是最短解。"
        if self._request is not None and self._request.strategy == "kociemba":
            return "Kociemba 求的是快速的短解，不保證最短。"
        return "時限內沒能證明這是最短解：回傳的是 Kociemba 找到的解（≤ 20 步），最短解可能更短。"

    def copy_solution(self) -> None:
        """把解法以文字放到剪貼簿：每段一行「段名：轉法」。"""
        views = self._stage_views()
        if views:
            QGuiApplication.clipboard().setText(stage_text.copy_text(views))

    def _current_step(self) -> int | None:
        """畫面上正在轉（停下時為剛轉完）的是第幾個轉動；還沒開始時為 None。

        播放器在動畫開始時就先更新位置，所以往前播時是 `index - 1`；
        「上一步」的動畫轉的是正要退掉的那一步，也就是 `index`。
        """
        if self.player is None:
            return None
        if self._undoing and self._view.is_animating():
            return self.player.index
        return self.player.index - 1 if self.player.index > 0 else None

    def _update_step_highlight(self) -> None:
        self.panel.set_current(self._current_step())

    # ── 播放 ──────────────────────────────────────────────────────

    def _build_timeline(self) -> None:
        stages = [] if self.player is None else [(n, len(t)) for n, t in self.player.stages]
        self.playback.build_timeline(stages, self.jump_to_stage)

    def _update_playback_enabled(self) -> None:
        has = self.player is not None and bool(self.player.tokens)
        for button in (
            self.start_button,
            self.prev_button,
            self.play_button,
            self.next_button,
            self.end_button,
        ):
            button.setEnabled(has)
        for action in self.play_menu.actions():
            action.setEnabled(has)
        playing = self.player is not None and self.player.playing
        self.playback.set_playing(playing)
        self._update_step_highlight()
        if self.player is None:
            self.step_label.clear()
            return
        self.step_label.setText(f"{self.player.index} / {len(self.player.tokens)}")
        # 轉動中標示正在轉的那一段；停下時標示下一步所在的段（點某段跳到它的開頭時就是那一段）
        moving = self._current_step() if self._view.is_animating() else None
        current = self.player.current_stage(moving)
        for i, button in enumerate(self.timeline_buttons):
            button.setChecked(i == current)

    def _animate(self, token: str, undoing: bool = False) -> None:
        assert self.player is not None
        self._undoing = undoing
        self._view.animate(
            token, self.player.move_duration(), self.player.model.copy(), self._on_animation_done
        )
        self._update_playback_enabled()

    def _on_animation_done(self) -> None:
        if self.player is not None and (
            self.player.playing or self.player.index < self._step_target
        ):
            token = self.player.step_forward()
            if token is not None:
                self._animate(token)
                return
        self._update_playback_enabled()

    def step_forward(self) -> None:
        """下一步（有動畫）。"""
        if self.player is None or self._view.is_animating():
            return
        self.player.pause()
        self._step_target = 0
        token = self.player.step_forward()
        if token is not None:
            self._animate(token)
        self._update_playback_enabled()

    def step_back(self) -> None:
        """上一步（有動畫）。"""
        if self.player is None or self._view.is_animating():
            return
        self.player.pause()
        self._step_target = 0
        token = self.player.step_back()
        if token is not None:
            self._animate(token, undoing=True)
        self._update_playback_enabled()

    def toggle_play(self) -> None:
        """播放／暫停。暫停時目前這一步的動畫會播完。"""
        if self.player is None:
            return
        if self.player.playing:
            self.player.pause()
            self._update_playback_enabled()
            return
        restarting = self.player.at_end
        self.player.play()
        if restarting:
            self._show_model(self.player.model)
        if not self._view.is_animating():
            self._on_animation_done()

    def _seek(self, action: Callable[[Player], None]) -> None:
        if self.player is None:
            return
        self._step_target = 0
        action(self.player)
        self._show_model(self.player.model)
        self._update_playback_enabled()

    def to_start(self) -> None:
        """回到開頭（打亂後的狀態）。"""
        self._seek(Player.to_start)

    def to_end(self) -> None:
        """跳到結尾。"""
        self._seek(Player.to_end)

    def jump_to_stage(self, stage: int) -> None:
        """跳到某段的開頭並暫停。"""
        self._seek(lambda p: p.jump_to_stage(stage))

    def jump_to_step(self, start: int, count: int = 1) -> None:
        """點選解法面板的步驟：直接跳到它之前的狀態，再用動畫執行這一步，做完後停下。

        `start` 是這一步的第一個轉動（0 起算）；自訂代號可能一次涵蓋 `count` 個轉動。
        """
        if self.player is None:
            return
        self._seek(lambda p: p.seek(start))
        self._step_target = start + count
        self._on_animation_done()

    def _on_speed_changed(self, value: int) -> None:
        speed = value * SPEED_STEP
        self.speed_label.setText(f"{speed:g}×")
        if self.player is not None:
            self.player.speed = speed
