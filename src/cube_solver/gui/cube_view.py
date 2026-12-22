"""3D 方塊的繪製與轉層動畫（pyqtgraph 的 OpenGL 元件）。

26 顆小方塊各是一個 mesh，固定在「家」的位置；畫面上的顏色來自 `CubeModel`。
轉動時只對受影響那一層的 mesh 套用旋轉，角度隨時間內插；轉完後把新的狀態寫回，
各 mesh 回到家的位置並重新上色。這樣不必追蹤每顆小方塊跑到哪裡。

座標換算：模型是 y 朝上（x→R、y→U、z→F），pyqtgraph 是 z 朝上，
所以模型的 (x, y, z) 畫在 (x, -z, y)。這是一個旋轉（行列式為 1），轉動方向不會反過來。

鏡子：左、下、後各一面，映出預設視角看不到的三面。鏡像是另外三組小方塊，每組掛在一個群組底下，
群組的變換負責「左右相反並壓扁在鏡面上」；小方塊本身的擺放與真的方塊完全相同，所以動畫自動同步。
壓扁等於從正面看進鏡子，每一格都是完整的正方形，也不需要很大的鏡子才照得到整顆方塊。
"""

import math
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import numpy as np
import pyqtgraph.opengl as gl
from PySide6.QtCore import QEvent, QTimer
from PySide6.QtGui import QColor, QMatrix4x4, QVector3D

from cube_solver.colors.scheme import RGBA, STANDARD, ColorScheme
from cube_solver.gui import theme
from cube_solver.gui.cube_model import CubeModel, Vec, turn_for

Rgba = tuple[float, float, float, float]
INNER = (0.08, 0.08, 0.08, 1.0)
"""小方塊內側（沒有貼紙）的顏色。"""
UNFILLED = (0.55, 0.55, 0.58, 1.0)
"""顏色編輯時還沒填的格子（灰色）。"""
HALF = 0.47
"""小方塊的半邊長；小於 0.5，讓相鄰小方塊之間有一點縫隙。"""
FRAME_MS = 16
"""動畫每一格的間隔（約 60 fps）。"""
DEFAULT_CAMERA = {"distance": 9, "elevation": 28, "azimuth": -60}
"""沒有鏡子時的預設視角：可以同時看到上、前、右三面。「重設視角」回到這裡。"""
DEFAULT_FOV = 60
MIRROR_CAMERA = {"distance": 24, "elevation": 33, "azimuth": -45}
"""有鏡子時的預設視角：三面鏡子都不會被方塊擋住。"""
MIRROR_FOV = 30
MIRROR_DISTANCE = 5.1
"""鏡面到方塊中心的距離；再近一點，鏡中的格子就會被方塊擋住。"""
MIRROR_HALF = 2.3
"""鏡面的半邊長；要放得下轉到一半時凸出來的角（1.5 × √2 ≈ 2.12）。"""
MIRROR_FLATTEN = 0.02
"""鏡像沿著鏡面法線壓扁的比例；保留一點厚度，前後遮擋才會正確。"""
CUBE_HALF = 1.5

_DIRECTIONS: tuple[Vec, ...] = ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1))
_AXES_GL = ((1, 0, 0), (0, 0, 1), (0, -1, 0))
"""模型的 x、y、z 軸在 pyqtgraph 中的方向。"""


def background_rgb(tokens: theme.Tokens) -> tuple[int, int, int]:
    """主題 → 3D 背景色（0～255 的 RGB）。淺色模式用淺灰、深色模式用近黑，讓方塊跟著主題。"""
    color = QColor(tokens.view)
    return (color.red(), color.green(), color.blue())


@dataclass
class _Animation:
    """進行中的一步動畫。"""

    pose: Callable[[float], None]
    """依進度（0～1）擺放受影響的小方塊。"""
    start: float
    duration: float
    after: CubeModel
    done: Callable[[], None]


def face_rgba(scheme: ColorScheme) -> dict[str, Rgba]:
    """面代號 → 繪圖顏色。貼紙記的是「原本屬於哪一面」，換配色只要換這張對照表。"""
    return {face: RGBA[color] for face, color in scheme.faces.items()}


def to_gl(v: tuple[float, float, float]) -> tuple[float, float, float]:
    """模型座標（y 朝上）→ pyqtgraph 座標（z 朝上）。"""
    x, y, z = v
    return (x, -z, y)


def _cube_mesh() -> tuple[np.ndarray, np.ndarray]:
    """一顆小方塊的頂點與三角形；每個方向 2 個三角形，順序與 `_DIRECTIONS` 相同。"""
    vertices: list[tuple[float, float, float]] = []
    faces: list[tuple[int, int, int]] = []
    for nx, ny, nz in _DIRECTIONS:
        # 找出與法向量垂直的兩個方向，組成該面的 4 個角
        normal = np.array([nx, ny, nz], dtype=float)
        u = np.array([ny != 0 or nz != 0, nx != 0, 0], dtype=float)
        u = u / np.linalg.norm(u)
        w = np.cross(normal, u)
        base = len(vertices)
        for a, b in ((-1, -1), (1, -1), (1, 1), (-1, 1)):
            p = HALF * (normal + a * u + b * w)
            vertices.append(to_gl((p[0], p[1], p[2])))
        faces += [(base, base + 1, base + 2), (base, base + 2, base + 3)]
    return np.array(vertices), np.array(faces)


def _mirror_cube_mesh() -> tuple[np.ndarray, np.ndarray]:
    """鏡中的小方塊：一般的小方塊，每面再墊一片大一點的黑底（排在後 12 個三角形）。

    鏡像被壓扁後，小方塊之間的縫隙會直接透到鏡面；有黑底，格線才會和真的方塊一樣是黑的。
    """
    vertices, faces = _cube_mesh()
    backing = vertices.copy()
    for i, direction in enumerate(_DIRECTIONS):
        # 沿法線往內縮、往四周放大到剛好碰到隔壁的小方塊
        normal = np.abs(to_gl(direction)) > 0
        corners = slice(i * 4, i * 4 + 4)
        backing[corners] *= np.where(normal, 0.4 / HALF, 0.5 / HALF)
    return np.vstack([vertices, backing]), np.vstack([faces, faces + len(vertices)])


def _square(axis: int, half: float, depth: float) -> gl.GLMeshItem:
    """垂直於 pyqtgraph 某一軸的正方形。"""
    u, w = (i for i in range(3) if i != axis)
    vertices = np.zeros((4, 3))
    vertices[:, axis] = depth
    vertices[:, u] = [-half, half, half, -half]
    vertices[:, w] = [-half, -half, half, half]
    return gl.GLMeshItem(
        vertexes=vertices, faces=np.array([[0, 1, 2], [0, 2, 3]]), smooth=False, glOptions="opaque"
    )


class _Mirror(gl.GLGraphicsItem.GLGraphicsItem):
    """一面鏡子：鏡面、邊框與鏡中的 26 顆小方塊。

    子項目用的是真實方塊的座標，由這個群組的變換映到鏡面上。
    """

    def __init__(self, axis: int) -> None:
        super().__init__()
        self.axis = axis
        """鏡面垂直於 pyqtgraph 的哪一軸。"""
        self.side = 0
        """鏡子在該軸的正側（1）或負側（-1）；0 為尚未擺放。"""
        self.frame = _square(axis, MIRROR_HALF + 0.12, 0)
        self.glass = _square(axis, MIRROR_HALF, 0)
        self.cubies: dict[Vec, gl.GLMeshItem] = {}
        self.frame.setParentItem(self)
        self.glass.setParentItem(self)

    def place(self, side: int) -> None:
        """把鏡子放到指定的那一側。"""
        self.side = side
        # 座標 c 映到 side×距離 − 壓扁×c：靠近鏡子的那一面在鏡中最靠近觀看者，與真的鏡子相同
        scale, offset = [1.0, 1.0, 1.0], [0.0, 0.0, 0.0]
        scale[self.axis] = -MIRROR_FLATTEN
        offset[self.axis] = side * MIRROR_DISTANCE
        matrix = QMatrix4x4()
        matrix.translate(*offset)
        matrix.scale(*scale)
        self.setTransform(matrix)
        # 鏡面與邊框在鏡像後方（子座標中是遠離鏡子的那一側）
        for item, depth in ((self.glass, 3.0), (self.frame, 4.0)):
            position = [0.0, 0.0, 0.0]
            position[self.axis] = -side * depth
            item.resetTransform()
            item.translate(*position)

    def set_colors(self, tokens: theme.Tokens) -> None:
        """依主題設定鏡面與邊框的顏色。"""
        for item, color in ((self.glass, tokens.mirror), (self.frame, tokens.mirror_frame)):
            item.setColor(QColor(color))


class CubeView(gl.GLViewWidget):
    """可用滑鼠拖曳旋轉視角的 3D 方塊。"""

    def __init__(self) -> None:
        super().__init__()
        self._mirrors: list[_Mirror] = []
        self._mirrors_visible = False
        self.reset_camera()
        self.setBackgroundColor(background_rgb(theme.current()))
        self.setMinimumSize(360, 360)
        self._vertices, self._faces = _cube_mesh()
        self._items: dict[Vec, gl.GLMeshItem] = {}
        for x in (-1, 0, 1):
            for y in (-1, 0, 1):
                for z in (-1, 0, 1):
                    if (x, y, z) == (0, 0, 0):
                        continue  # 正中心看不到，不畫
                    item = gl.GLMeshItem(
                        vertexes=self._vertices,
                        faces=self._faces,
                        faceColors=np.array([INNER] * len(self._faces)),
                        smooth=False,
                        # 不畫三角形的邊（否則每張貼紙會出現對角線）；小方塊之間的縫隙就是黑框
                        glOptions="opaque",
                    )
                    self.addItem(item)
                    self._items[(x, y, z)] = item
        self._mirror_vertices, self._mirror_faces = _mirror_cube_mesh()
        self._add_mirrors()
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._anim: _Animation | None = None
        self._colors = face_rgba(STANDARD)
        self._model = CubeModel()
        self.set_model(self._model)

    # ── 靜態顯示 ──────────────────────────────────────────────────

    def set_model(self, model: CubeModel) -> None:
        """立刻顯示某個狀態（沒有動畫）；進行中的動畫會被取消。"""
        self._timer.stop()
        self._anim = None
        self._model = model.copy()  # 換配色時要用目前的狀態重畫
        for pos, stickers in model.cubies().items():
            colors = []
            for direction in _DIRECTIONS:
                if direction in stickers:
                    # 找不到面代號（顏色編輯中還沒填的 `.`）就畫成灰色
                    color = self._colors.get(stickers[direction], UNFILLED)
                else:
                    color = INNER
                colors += [color, color]  # 每面 2 個三角形
            item = self._items[pos]
            item.setMeshData(
                vertexes=self._vertices, faces=self._faces, faceColors=np.array(colors)
            )
            # 後半是黑底
            mirrored = gl.MeshData(
                vertexes=self._mirror_vertices,
                faces=self._mirror_faces,
                faceColors=np.array(colors + [INNER] * len(colors)),
            )
            for mirror in self._mirrors:
                mirror.cubies[pos].setMeshData(meshdata=mirrored)
            for copy in self._copies(pos):
                copy.resetTransform()
                copy.translate(*to_gl(pos))

    def _copies(self, pos: Vec) -> list[gl.GLMeshItem]:
        """某個位置的小方塊與它在每面鏡子裡的鏡像；擺放方式永遠相同。"""
        return [self._items[pos], *(mirror.cubies[pos] for mirror in self._mirrors)]

    def changeEvent(self, event: QEvent) -> None:  # noqa: N802  # Qt 的命名
        """App 的 palette 換了（主題切換）就跟著換背景色。"""
        if event.type() == QEvent.Type.PaletteChange:
            self.setBackgroundColor(background_rgb(theme.current()))
            for mirror in self._mirrors:
                mirror.set_colors(theme.current())
        super().changeEvent(event)

    def set_colors(self, scheme: ColorScheme) -> None:
        """換顏色配置並用目前的狀態重畫（方塊狀態不變）。"""
        self._colors = face_rgba(scheme)
        self.set_model(self._model)

    def reset_camera(self) -> None:
        """視角回到預設方位：旋轉、縮放與平移都還原，不影響方塊狀態與動畫。"""
        self.opts["center"] = QVector3D(0, 0, 0)
        self.opts["fov"] = MIRROR_FOV if self._mirrors_visible else DEFAULT_FOV
        self.setCameraPosition(**(MIRROR_CAMERA if self._mirrors_visible else DEFAULT_CAMERA))

    # ── 鏡子 ──────────────────────────────────────────────────────

    def _add_mirrors(self) -> None:
        for axis in range(3):
            mirror = _Mirror(axis)
            mirror.set_colors(theme.current())
            mirror.setVisible(False)
            for pos in self._items:
                item = gl.GLMeshItem(
                    vertexes=self._mirror_vertices,
                    faces=self._mirror_faces,
                    smooth=False,
                    glOptions="opaque",
                )
                item.setParentItem(mirror)
                mirror.cubies[pos] = item
            self.addItem(mirror)
            self._mirrors.append(mirror)
        self._place_mirrors()

    def mirrors_visible(self) -> bool:
        """是否顯示鏡子。"""
        return self._mirrors_visible

    def set_mirrors_visible(self, visible: bool) -> None:
        """顯示或隱藏三面鏡子。畫面範圍不同，所以視角會回到對應的預設方位；不影響動畫。"""
        if visible == self._mirrors_visible:
            return
        self._mirrors_visible = visible
        for mirror in self._mirrors:
            mirror.setVisible(visible)
        self.reset_camera()

    def _place_mirrors(self) -> None:
        """讓每面鏡子都在方塊的另一側，映出目前看不到的那一面。

        預設視角下是左、下、後。使用者轉到能直接看見某一面時，對應的鏡子換到對面，
        這樣每一面不是直接看得到，就是在鏡子裡，鏡子也不會擋在方塊前面。
        （角度太斜時，鏡面仍可能被方塊遮住一部分。）
        """
        camera = self.cameraPosition()
        for mirror in self._mirrors:
            along = camera[mirror.axis]
            # 超過方塊表面才看得見那一面；在那之前維持原位，避免在交界處來回跳
            if mirror.side == 0:
                mirror.place(-1 if along >= 0 else 1)
            elif along * mirror.side > CUBE_HALF:
                mirror.place(-mirror.side)

    def setCameraPosition(self, *args: Any, **kwargs: Any) -> None:  # noqa: N802
        """設定視角（pyqtgraph 的方法），並重新安排鏡子。"""
        super().setCameraPosition(*args, **kwargs)
        self._place_mirrors()

    def orbit(self, azim: float, elev: float) -> None:
        """拖曳旋轉視角（pyqtgraph 的方法），並重新安排鏡子。"""
        super().orbit(azim, elev)
        self._place_mirrors()

    def pan(self, dx: float, dy: float, dz: float, relative: str = "global") -> None:
        """平移視角（pyqtgraph 的方法），並重新安排鏡子。"""
        super().pan(dx, dy, dz, relative)
        self._place_mirrors()

    def projectionMatrix(  # noqa: N802
        self, region: tuple[int, int, int, int], viewport: tuple[int, int, int, int]
    ) -> QMatrix4x4:
        """有鏡子時，視野以較短的那一邊為準，任何長寬比都能看到全部的鏡子。"""
        if not self._mirrors_visible:
            return super().projectionMatrix(region, viewport)
        _, _, width, height = viewport
        slope = math.tan(math.radians(self.opts["fov"]) / 2)
        if width < height:
            slope *= height / width
        distance = self.opts["distance"]
        matrix = QMatrix4x4()
        # 鏡像很薄，近平面不能太近，否則深度精度不夠會閃爍
        matrix.perspective(
            math.degrees(2 * math.atan(slope)), width / height, distance * 0.05, distance * 10
        )
        return matrix

    # ── 動畫 ──────────────────────────────────────────────────────

    def is_animating(self) -> bool:
        """是否正在播放一步的動畫。"""
        return self._anim is not None

    def animate(
        self, token: str, duration: float, after: CubeModel, done: Callable[[], None]
    ) -> None:
        """播放一步轉動的動畫；結束時顯示 `after` 並呼叫 `done`。"""
        turn = turn_for(token)
        axis_gl = _AXES_GL[turn.axis]
        moving = [
            (pos, item)
            for pos in self._items
            if pos[turn.axis] in turn.layers
            for item in self._copies(pos)
        ]
        total = 90.0 * turn.quarters

        def pose(progress: float) -> None:
            # 先移到家的位置，再繞「原點」轉：整層一起繞方塊中心旋轉
            eased = 0.5 - 0.5 * np.cos(np.pi * progress)  # 頭尾放慢，看起來比較自然
            for pos, item in moving:
                item.resetTransform()
                item.translate(*to_gl(pos))
                item.rotate(total * eased, *axis_gl, local=False)

        self._anim = _Animation(pose, time.perf_counter(), max(duration, 0.01), after, done)
        self._timer.start(FRAME_MS)

    def _tick(self) -> None:
        anim = self._anim
        if anim is None:
            return
        progress = min(1.0, (time.perf_counter() - anim.start) / anim.duration)
        anim.pose(progress)
        if progress >= 1.0:
            self.set_model(anim.after)  # 也會停止計時器、清掉 _anim
            anim.done()
