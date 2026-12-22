"""desktop-ui：3D view 的配色與重設視角（offscreen；不實際繪圖，只檢查設定值）。"""

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QVector3D
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from cube_solver.colors import scheme
from cube_solver.core.facelet import SOLVED_FACELETS
from cube_solver.gui import theme
from cube_solver.gui.cube_model import CubeModel
from cube_solver.gui.cube_view import (
    _DIRECTIONS,
    DEFAULT_CAMERA,
    MIRROR_CAMERA,
    MIRROR_DISTANCE,
    UNFILLED,
    CubeView,
    background_rgb,
    to_gl,
)


@pytest.fixture
def view(qtbot: QtBot) -> CubeView:
    v = CubeView()
    qtbot.addWidget(v)
    return v


def _sticker(view: CubeView, pos: tuple[int, int, int], normal: tuple[int, int, int]) -> tuple:
    """某顆小方塊某一面目前畫的顏色。"""
    colors = view._items[pos].opts["meshdata"].faceColors()
    return tuple(round(float(c), 3) for c in colors[_DIRECTIONS.index(normal) * 2])


def _rgba(color: str) -> tuple:
    return tuple(round(float(c), 3) for c in scheme.RGBA[color])


def test_standard_colors(view: CubeView) -> None:
    """預設為標準配置：上白、前綠、右紅。"""
    assert _sticker(view, (0, 1, 0), (0, 1, 0)) == _rgba("white")
    assert _sticker(view, (0, 0, 1), (0, 0, 1)) == _rgba("green")
    assert _sticker(view, (1, 0, 0), (1, 0, 0)) == _rgba("red")


def test_set_colors_white_bottom(view: CubeView) -> None:
    """白底綠前：上黃、下白、前綠、右橘；方塊狀態不變。"""
    model = CubeModel()
    model.apply("R")
    view.set_model(model)
    view.set_colors(scheme.load("white-bottom"))
    # 中心塊不受 R 影響，可直接比對配置
    assert _sticker(view, (0, 1, 0), (0, 1, 0)) == _rgba("yellow")
    assert _sticker(view, (0, -1, 0), (0, -1, 0)) == _rgba("white")
    assert _sticker(view, (0, 0, 1), (0, 0, 1)) == _rgba("green")
    assert _sticker(view, (1, 0, 0), (1, 0, 0)) == _rgba("orange")
    # R 轉過之後，前面右上角的貼紙是原本 D 面的顏色（白）
    assert _sticker(view, (1, 1, 1), (0, 0, 1)) == _rgba("white")


def test_reset_camera(view: CubeView) -> None:
    """旋轉、縮放後重設：相機回到預設值；方塊狀態不變。"""
    model = CubeModel()
    model.apply("U")
    view.set_model(model)
    before = _sticker(view, (1, 1, 1), (0, 0, 1))
    view.setCameraPosition(distance=20, elevation=-10, azimuth=100)
    view.pan(1, 2, 3)
    view.reset_camera()
    assert view.opts["distance"] == DEFAULT_CAMERA["distance"]
    assert view.opts["elevation"] == DEFAULT_CAMERA["elevation"]
    assert view.opts["azimuth"] == DEFAULT_CAMERA["azimuth"]
    center = view.opts["center"]
    assert (center.x(), center.y(), center.z()) == (0, 0, 0)
    assert _sticker(view, (1, 1, 1), (0, 0, 1)) == before


# ── 背景跟著主題（ui-redesign） ────────────────────────────────────


def test_background_rgb() -> None:
    """淺色主題用淺灰背景、深色主題用近黑背景。"""
    light = background_rgb(theme.LIGHT)
    dark = background_rgb(theme.DARK)
    assert min(light) > 200
    assert max(dark) < 40


def test_background_follows_theme(view: CubeView, qapp: QApplication) -> None:
    """套用深色主題後，3D 背景換成深色主題的背景色。"""
    palette, sheet = qapp.palette(), qapp.styleSheet()
    try:
        theme.apply(qapp, Qt.ColorScheme.Dark)
        expected = tuple(c / 255 for c in background_rgb(theme.DARK))
        assert view.opts["bgcolor"][:3] == pytest.approx(expected)
    finally:
        qapp.setStyleSheet(sheet)
        qapp.setPalette(palette)
        theme.reset_current()


def test_unfilled_sticker_is_gray(view: CubeView) -> None:
    """未填的格子（`.`）畫成灰色。"""
    text = "." + SOLVED_FACELETS[1:]
    view.set_model(CubeModel.partial(text))
    color = _sticker(view, (-1, 1, -1), (0, 1, 0))  # U 面左上角
    assert color == tuple(round(float(c), 3) for c in UNFILLED)


# ── 鏡子 ──────────────────────────────────────────────────────────


def _sides(view: CubeView) -> tuple[int, int, int]:
    """三面鏡子各在模型 x、y、z 軸的哪一側。"""
    x, minus_z, y = (mirror.side for mirror in view._mirrors)
    return (x, y, -minus_z)


def test_mirrors_left_down_back(view: CubeView) -> None:
    """預設視角：鏡子在左、下、後；開關時視角跟著換，方塊狀態不變。"""
    model = CubeModel()
    model.apply("R")
    view.set_model(model)
    assert not view._mirrors[0].visible()
    view.set_mirrors_visible(True)
    assert all(mirror.visible() for mirror in view._mirrors)
    assert _sides(view) == (-1, -1, -1)
    assert view.opts["azimuth"] == MIRROR_CAMERA["azimuth"]
    assert view._model.facelets() == model.facelets()
    view.set_mirrors_visible(False)
    assert view.opts["azimuth"] == DEFAULT_CAMERA["azimuth"]


@pytest.mark.parametrize("azimuth", range(0, 360, 45))
@pytest.mark.parametrize("elevation", [-50, 50])
def test_mirrors_always_opposite_camera(view: CubeView, azimuth: int, elevation: int) -> None:
    """不管轉到哪裡，鏡子都不在觀看者與方塊之間。"""
    view.set_mirrors_visible(True)
    view.orbit(azimuth - view.opts["azimuth"], elevation - view.opts["elevation"])
    camera = view.cameraPosition()
    for mirror in view._mirrors:
        assert camera[mirror.axis] * mirror.side <= 1.5


def test_mirror_shows_reflection(view: CubeView) -> None:
    """鏡中的貼紙顏色與真的方塊相同，位置正對著原本的貼紙，而且貼在鏡面上。"""
    model = CubeModel()
    model.apply_all(["R", "U", "F'"])
    view.set_model(model)
    view.set_mirrors_visible(True)
    for mirror in view._mirrors:
        for pos, item in view._items.items():
            copy = mirror.cubies[pos]
            real = item.opts["meshdata"].faceColors()
            assert (copy.opts["meshdata"].faceColors()[: len(real)] == real).all()
            image = mirror.transform().map(copy.transform().map(QVector3D(0, 0, 0))).toTuple()
            for axis in range(3):
                if axis == mirror.axis:
                    assert image[axis] == pytest.approx(mirror.side * MIRROR_DISTANCE, abs=0.05)
                else:
                    assert image[axis] == pytest.approx(to_gl(pos)[axis])


def test_mirrors_follow_animation(view: CubeView, qtbot: QtBot) -> None:
    """轉到一半時，鏡中的每顆小方塊與真的方塊擺放相同；播放中開關鏡子不會中斷動畫。"""
    view.set_mirrors_visible(True)
    after = CubeModel()
    after.apply("L")
    done: list[bool] = []
    view.animate("L", 0.2, after, lambda: done.append(True))
    assert view._anim is not None
    view._anim.pose(0.5)
    corner = view._items[(-1, 1, 1)].transform()
    assert corner.map(QVector3D(0, 0, 0)) != QVector3D(*to_gl((-1, 1, 1)))
    for mirror in view._mirrors:
        for pos, item in view._items.items():
            assert mirror.cubies[pos].transform() == item.transform()
    view.set_mirrors_visible(False)
    qtbot.waitUntil(lambda: done == [True])
    assert view._model.facelets() == after.facelets()
