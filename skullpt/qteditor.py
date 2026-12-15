"""Settings and Brush: one native window for the swarm settings.

Cameras, lighting, animation, bones, wiring, UVs, modifiers, shape
keys, particles, physics, compositing, color, and clay brush strokes
used to live in the Description File only. This window edits the
same real settings in plain words, one compartment at a time, and
saves them back through the job's own gate: validated first, the old
copy snapshotted, the write atomic, and an approved job sent back
through approval so stage work goes stale the honest way.

Nothing is selected when the window opens. A blank field means the
setting is not written. The brush clicks the real drawn surface and
bends the clay live: the same subdivided clay Blender builds
(clay_mesh.py, measured to about a micron) and the same sculpt.py
brush maths the Blender workers run, so the bend you see is the
bend the build makes.
"""
from __future__ import annotations

import copy
import json
import math
import re
from pathlib import Path

from . import clay_mesh as clay_mod
from . import description as desc_mod
from . import scene_editor as editor_mod
from .expand import expand_part
from .statue_geometry import custom_mesh
from .viewer import scene_data
from .jobs import Job
from .qtwindows import _GeometryWindow, _scroll_tab, restore_geometry
from .scene_editor import Field

try:
    from PySide6 import QtCore, QtGui, QtWidgets

    QT_AVAILABLE = True
except Exception:  # PySide6 missing - the CLI reports it plainly
    QT_AVAILABLE = False


def _number(text: str, whole: bool = False):
    text = str(text).strip()
    if whole:
        return int(text)
    if re.fullmatch(r"[+-]?\d+", text):
        return int(text)
    return float(text)


def _text_of(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value == int(value) \
            and abs(value) < 1e15:
        return str(int(value))
    return str(value)


def _note(text: str) -> "QtWidgets.QLabel":
    label = QtWidgets.QLabel(text)
    label.setObjectName("muted")
    label.setWordWrap(True)
    return label


def _heading(text: str) -> "QtWidgets.QLabel":
    label = QtWidgets.QLabel(text)
    label.setObjectName("heading")
    return label


class _Form(QtWidgets.QWidget):
    """Plain controls for one dict of real settings.

    The form never invents a block to look at it: target() may be
    None, and ensure() runs only when the user writes a value.
    Unknown fields in the dict are never touched.
    """

    def __init__(self, window, name: str, fields, target, ensure=None):
        super().__init__()
        self._window = window
        self._name = name
        self._fields = tuple(fields)
        self._target = target
        self._ensure = ensure or target
        self._loading = False
        self.errors: dict[str, str] = {}
        self.controls: dict[str, object] = {}
        layout = QtWidgets.QFormLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(6)
        layout.setLabelAlignment(QtCore.Qt.AlignRight)
        layout.setFieldGrowthPolicy(
            QtWidgets.QFormLayout.AllNonFixedFieldsGrow)
        layout.setFormAlignment(QtCore.Qt.AlignTop)
        self.setSizePolicy(QtWidgets.QSizePolicy.Expanding,
                           QtWidgets.QSizePolicy.Maximum)
        for field in self._fields:
            control = self._make(field)
            self.controls[field.key] = control
            if field.hint:
                box = QtWidgets.QVBoxLayout()
                box.setContentsMargins(0, 0, 0, 0)
                box.setSpacing(1)
                box.addWidget(control)
                hint = QtWidgets.QLabel(field.hint)
                hint.setObjectName("small")
                hint.setWordWrap(True)
                box.addWidget(hint)
                holder = QtWidgets.QWidget()
                holder.setLayout(box)
                layout.addRow(field.label, holder)
            else:
                layout.addRow(field.label, control)
        window._forms.append(self)

    def control(self, key: str):
        return self.controls[key]

    # -- making controls ----------------------------------------------
    def _edit(self, field, suffix="") -> "QtWidgets.QLineEdit":
        edit = QtWidgets.QLineEdit()
        edit.setObjectName(f"{self._name}-{field.key}{suffix}")
        edit.setMinimumWidth(34)
        if not field.needed:
            edit.setPlaceholderText("Not set")
        return edit

    def _make(self, field: Field):
        if field.kind in ("text", "number", "whole"):
            edit = self._edit(field)
            edit.editingFinished.connect(
                lambda f=field, e=edit: self._write_text(f, e))
            return edit
        if field.kind == "color":
            holder = QtWidgets.QWidget()
            row = QtWidgets.QHBoxLayout(holder)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(6)
            edit = self._edit(field)
            edit.setPlaceholderText("Not set, like #ffe2c0")
            edit.editingFinished.connect(
                lambda f=field, e=edit: self._write_text(f, e))
            pick = QtWidgets.QPushButton("Pick")
            pick.clicked.connect(
                lambda _c=False, f=field, e=edit: self._pick_color(f, e))
            row.addWidget(edit, 1)
            row.addWidget(pick)
            holder.edit = edit
            return holder
        if field.kind in ("place", "pair"):
            holder = QtWidgets.QWidget()
            row = QtWidgets.QHBoxLayout(holder)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(4)
            words = ("X", "Y", "Z") if field.kind == "place" else ("Low", "High")
            edits = []
            for index, word in enumerate(words):
                row.addWidget(QtWidgets.QLabel(word))
                edit = self._edit(field, f"-{index}")
                edit.setPlaceholderText("")
                edits.append(edit)
                row.addWidget(edit, 1)
            for edit in edits:
                edit.editingFinished.connect(
                    lambda f=field, rows=edits: self._write_place(f, rows))
            holder.edits = edits
            return holder
        if field.kind in ("choice", "part", "object", "bone", "yesno",
                          "combo_text"):
            combo = QtWidgets.QComboBox()
            combo.setObjectName(f"{self._name}-{field.key}")
            combo.setMinimumWidth(70)
            combo.setSizeAdjustPolicy(
                QtWidgets.QComboBox.AdjustToMinimumContentsLengthWithIcon)
            combo.setMinimumContentsLength(6)
            if field.kind == "combo_text":
                combo.setEditable(True)
                combo.lineEdit().editingFinished.connect(
                    lambda f=field, c=combo: self._write_combo_text(f, c))
            else:
                combo.currentIndexChanged.connect(
                    lambda _i, f=field, c=combo: self._write_combo(f, c))
            return combo
        if field.kind == "parts":
            rows = QtWidgets.QListWidget()
            rows.setObjectName(f"{self._name}-{field.key}")
            rows.setMaximumHeight(104)
            rows.itemChanged.connect(
                lambda _item, f=field, r=rows: self._write_parts(f, r))
            return rows
        if field.kind == "keys":
            return self._make_keys(field)
        raise KeyError(field.kind)

    def _make_keys(self, field):
        holder = QtWidgets.QWidget()
        box = QtWidgets.QVBoxLayout(holder)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(4)
        table = QtWidgets.QTableWidget(0, 4)
        table.setObjectName(f"{self._name}-{field.key}")
        table.setHorizontalHeaderLabels(["Frame", "X", "Y", "Z"])
        table.verticalHeader().setVisible(False)
        table.setMinimumHeight(108)
        table.setMaximumHeight(168)
        table.horizontalHeader().setSectionResizeMode(
            QtWidgets.QHeaderView.Stretch)
        table.cellChanged.connect(
            lambda _r, _c, f=field, t=table: self._write_keys(f, t))
        box.addWidget(table)
        row = QtWidgets.QHBoxLayout()
        add = QtWidgets.QPushButton("Add moment")
        add.clicked.connect(
            lambda _c=False, f=field, t=table: self._add_key(f, t))
        remove = QtWidgets.QPushButton("Remove moment")
        remove.clicked.connect(
            lambda _c=False, f=field, t=table: self._remove_key(f, t))
        row.addWidget(add)
        row.addWidget(remove)
        row.addStretch(1)
        box.addLayout(row)
        holder.table = table
        holder.add_btn = add
        holder.remove_btn = remove
        return holder

    # -- writing --------------------------------------------------------
    def _write(self, field, value) -> None:
        if self._loading:
            return
        self.errors.pop(field.key, None)
        target = self._target()
        if value is None:
            if isinstance(target, dict):
                target.pop(field.key, None)
        else:
            target = self._ensure()
            if not isinstance(target, dict):
                return
            target[field.key] = value
        self._window._changed()

    def _fail(self, field, text: str) -> None:
        self.errors[field.key] = text
        self._window._show_status(text)

    def _write_text(self, field, edit) -> None:
        if self._loading:
            return
        text = edit.text().strip()
        if not text:
            self._write(field, None)
            return
        if field.kind in ("number", "whole"):
            try:
                value = _number(text, field.kind == "whole")
            except ValueError:
                self._fail(field, f"{field.label} needs a number, "
                                  f"not {text!r}. Nothing was saved.")
                return
            self._write(field, value)
            return
        self._write(field, text)

    def _pick_color(self, field, edit) -> None:
        start = QtGui.QColor(edit.text().strip() or "#ffffff")
        color = QtWidgets.QColorDialog.getColor(
            start, self, field.label)
        if color.isValid():
            edit.setText(color.name())
            self._write(field, color.name())

    def _write_place(self, field, edits) -> None:
        if self._loading:
            return
        texts = [e.text().strip() for e in edits]
        if not any(texts):
            self._write(field, None)
            return
        try:
            value = [_number(text) for text in texts]
        except ValueError:
            self._fail(field, f"{field.label} needs every number "
                              "filled in. Nothing was saved.")
            return
        self._write(field, value)

    def _write_combo(self, field, combo) -> None:
        if self._loading or combo.currentIndex() < 0:
            return
        self._write(field, combo.currentData())

    def _write_combo_text(self, field, combo) -> None:
        if self._loading:
            return
        self._write(field, combo.currentText().strip() or None)

    def _write_parts(self, field, rows) -> None:
        if self._loading:
            return
        chosen = [rows.item(i).text() for i in range(rows.count())
                  if rows.item(i).checkState() == QtCore.Qt.Checked]
        self._write(field, chosen)

    def _write_keys(self, field, table) -> None:
        if self._loading:
            return
        old = (self._target() or {}).get(field.key) or []
        rows = []
        for index in range(table.rowCount()):
            cells = [(table.item(index, c).text().strip()
                      if table.item(index, c) else "")
                     for c in range(4)]
            try:
                frame = int(cells[0])
                value = [_number(c) for c in cells[1:]]
            except ValueError:
                self._fail(field, "Every moment needs a whole frame "
                                  "and three numbers. Nothing was saved.")
                return
            row = dict(old[index]) if index < len(old) \
                and isinstance(old[index], dict) else {}
            row.update({"frame": frame, "value": value})
            rows.append(row)
        self._write(field, rows)

    def _add_key(self, field, table) -> None:
        target = self._ensure()
        if not isinstance(target, dict):
            return
        rows = target.setdefault(field.key, [])
        frame = max([r.get("frame", 1) for r in rows
                     if isinstance(r, dict)] or [1]) + 24
        value = list(rows[-1]["value"]) if rows else [0, 0, 0]
        rows.append({"frame": frame, "value": value})
        self._window._changed()
        self.reload()

    def _remove_key(self, field, table) -> None:
        target = self._target() or {}
        rows = target.get(field.key) or []
        index = table.currentRow()
        if 0 <= index < len(rows):
            rows.pop(index)
            self._window._changed()
            self.reload()

    # -- loading --------------------------------------------------------
    def _options(self, field, current):
        desc = self._window._desc or {}
        if field.kind == "part":
            rows = [(x, x) for x in editor_mod.part_ids(desc)]
        elif field.kind == "object":
            rows = [(x, x) for x in editor_mod.object_names(desc)]
        elif field.kind == "bone":
            rows = [(x, x) for x in editor_mod.bone_names(desc)]
        elif field.kind == "yesno":
            rows = [(True, "Yes"), (False, "No")]
        else:
            rows = list(field.choices)
        if current is not None and current not in [x[0] for x in rows]:
            rows.append((current, str(current)))
        if not field.needed:
            rows = [(None, "Not set")] + rows
        return rows

    def reload(self) -> None:
        target = self._target()
        self.setEnabled(self._window._desc is not None
                        and target is not False)
        data = target if isinstance(target, dict) else {}
        self._loading = True
        try:
            for field in self._fields:
                control = self.controls[field.key]
                value = data.get(field.key)
                if field.kind in ("text", "number", "whole"):
                    control.setText(_text_of(value))
                elif field.kind == "color":
                    control.edit.setText(_text_of(value))
                elif field.kind in ("place", "pair"):
                    rows = value if isinstance(value, list) else []
                    for index, edit in enumerate(control.edits):
                        edit.setText(_text_of(rows[index])
                                     if index < len(rows) else "")
                elif field.kind == "combo_text":
                    control.clear()
                    for _value, label in field.choices:
                        control.addItem(label)
                    control.setCurrentIndex(-1)
                    control.setEditText(_text_of(value))
                elif field.kind in ("choice", "part", "object", "bone",
                                    "yesno"):
                    control.clear()
                    for option, label in self._options(field, value):
                        control.addItem(str(label), option)
                    index = control.findData(value)
                    control.setCurrentIndex(index)
                elif field.kind == "parts":
                    control.clear()
                    chosen = set(value or [])
                    for part in editor_mod.part_ids(
                            self._window._desc or {}):
                        item = QtWidgets.QListWidgetItem(part)
                        item.setFlags(item.flags()
                                      | QtCore.Qt.ItemIsUserCheckable)
                        item.setCheckState(QtCore.Qt.Checked
                                           if part in chosen
                                           else QtCore.Qt.Unchecked)
                        control.addItem(item)
                elif field.kind == "keys":
                    table = control.table
                    rows = value if isinstance(value, list) else []
                    table.setRowCount(len(rows))
                    for index, row in enumerate(rows):
                        cells = [row.get("frame")] + list(
                            row.get("value") or [None] * 3)
                        for column, cell in enumerate(cells[:4]):
                            table.setItem(index, column,
                                          QtWidgets.QTableWidgetItem(
                                              _text_of(cell)))
        finally:
            self._loading = False


class _ListEditor(QtWidgets.QWidget):
    """One list of real items: pick one, edit it, add, remove."""

    def __init__(self, window, key: str, top=None):
        super().__init__()
        self._window = window
        self.key = key
        self.info = editor_mod.COLLECTIONS[key]
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)
        layout.addWidget(_note(self.info["intro"]))
        if top is not None:
            layout.addWidget(top)
        body = QtWidgets.QHBoxLayout()
        body.setSpacing(10)
        left = QtWidgets.QVBoxLayout()
        left.setSpacing(6)
        self.rows = QtWidgets.QListWidget()
        self.rows.setObjectName(f"editor-{key}-rows")
        self.rows.setFixedWidth(230)
        self.rows.currentRowChanged.connect(self._picked)
        left.addWidget(self.rows, 1)
        buttons = QtWidgets.QHBoxLayout()
        self.add_btn = QtWidgets.QPushButton(f"Add {self.info['one']}")
        self.add_btn.setObjectName(f"editor-{key}-add")
        self.add_btn.clicked.connect(self.add)
        self.remove_btn = QtWidgets.QPushButton("Remove")
        self.remove_btn.clicked.connect(self.remove)
        buttons.addWidget(self.add_btn)
        buttons.addWidget(self.remove_btn)
        left.addLayout(buttons)
        body.addLayout(left)
        self.form = _Form(window, key, self.info["fields"],
                          self._item, self._item)
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        scroll.setWidget(self.form)
        body.addWidget(scroll, 1)
        layout.addLayout(body, 1)

    def _items(self, create=False) -> list:
        if self._window._desc is None:
            return []
        return editor_mod.collection(self._window._desc, self.key,
                                     create=create)

    def _item(self):
        index = self.rows.currentRow()
        items = self._items()
        if 0 <= index < len(items) and isinstance(items[index], dict):
            return items[index]
        return False  # no item picked: the form stays off

    def _picked(self, _index) -> None:
        self.form.reload()
        self.remove_btn.setEnabled(self._item() is not False)
        self._window._sync_status()

    def add(self) -> None:
        desc = self._window._desc
        if desc is None:
            return
        if not editor_mod.part_ids(desc) and self.key != "cameras":
            self._window._show_status(
                "This job has no parts yet, so there is nothing for "
                f"a {self.info['one']} to hold.")
            return
        items = self._items(create=True)
        items.append(editor_mod.new_item(desc, self.key))
        self._window._changed()
        self.reload(choose=len(items) - 1)

    def remove(self) -> None:
        index = self.rows.currentRow()
        items = self._items()
        if not 0 <= index < len(items):
            return
        label = editor_mod.item_label(self.key, items[index], index)
        answer = QtWidgets.QMessageBox.question(
            self, "Remove it",
            f"Remove {label}? Undo can bring it back before you save.",
            QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
            QtWidgets.QMessageBox.No)
        if answer != QtWidgets.QMessageBox.Yes:
            return
        items.pop(index)
        self._window._changed()
        self.reload()

    def reload(self, choose=None) -> None:
        wanted = self.rows.currentRow() if choose is None else choose
        items = self._items()
        self.rows.blockSignals(True)
        self.rows.clear()
        for index, item in enumerate(items):
            self.rows.addItem(editor_mod.item_label(self.key, item, index))
        self.rows.setCurrentRow(
            wanted if 0 <= wanted < len(items) else -1)
        self.rows.blockSignals(False)
        self.add_btn.setEnabled(self._window._desc is not None)
        self._picked(self.rows.currentRow())


class SceneEditorWindow(_GeometryWindow):
    """Settings and Brush for one job."""

    GEOMETRY_KEY = "SceneEditorWindow"

    def __init__(self, bench, workspace: Path, parent=None):
        super().__init__(parent)
        self._bench = bench
        self._workspace = Path(workspace)
        self._job_name: str | None = None
        self._desc: dict | None = None
        self._saved: dict | None = None
        self._last: dict | None = None
        self._undo: list[dict] = []
        self._forms: list[_Form] = []
        self._editors: dict[str, _ListEditor] = {}
        self._brush_part_id: str | None = None
        self._load_error: str | None = None
        self._crease_start = None
        self._last_stroke_at = None
        # Live clay: subdivided bases cached per concrete part
        # (a level-3 sphere base costs about a second), deformed
        # meshes kept by version, and one temporary crease stroke
        # while a crease drag is in the air.
        self._clay_bases: dict[str, tuple] = {}
        self._clay_meshes: dict[str, dict] = {}
        self._clay_temp = None
        self.setWindowTitle("SKULLPT - Settings and Brush")
        self.setMinimumSize(900, 560)
        self._build_ui()
        restore_geometry(self, self.GEOMETRY_KEY)
        if self.width() < 900 or self.height() < 560:
            self.resize(1280, 720)
        undo = QtGui.QShortcut(QtGui.QKeySequence.Undo, self)
        undo.activated.connect(self.undo)
        self.refresh()

    # -- layout ---------------------------------------------------------
    def _build_ui(self) -> None:
        central = QtWidgets.QWidget()
        self.setCentralWidget(central)
        outer = QtWidgets.QHBoxLayout(central)
        outer.setContentsMargins(12, 12, 12, 12)
        outer.setSpacing(12)
        left = QtWidgets.QVBoxLayout()
        left.setSpacing(8)
        left.addWidget(_heading("Settings and Brush"))
        left.addWidget(_note(
            "Pick a job, then one tab at a time. Nothing saves until "
            "you press Save settings."))
        self._jobs = QtWidgets.QListWidget()
        self._jobs.setObjectName("editorJobs")
        self._jobs.setFixedWidth(205)
        self._jobs.currentItemChanged.connect(self._job_changed)
        left.addWidget(self._jobs, 1)
        outer.addLayout(left)

        right = QtWidgets.QVBoxLayout()
        right.setSpacing(8)
        self._tabs = QtWidgets.QTabWidget()
        self._tabs.setObjectName("editorTabs")
        self._tabs.addTab(self._brush_tab(), "Brush")
        self._tabs.addTab(self._editor("cameras"), "Cameras")
        lighting = QtWidgets.QTabWidget()
        lighting.addTab(self._editor("lights"), "Lights")
        lighting.addTab(self._room_tab(), "Room and lamps")
        self._tabs.addTab(lighting, "Lighting")
        self._tabs.addTab(self._animation_tab(), "Animation")
        self._tabs.addTab(self._bones_tab(), "Bones")
        wiring = QtWidgets.QTabWidget()
        for key in ("shader", "geometry", "constraints", "drivers"):
            wiring.addTab(self._editor(key),
                          editor_mod.COLLECTIONS[key]["title"])
        self._tabs.addTab(wiring, "Wiring")
        parts = QtWidgets.QTabWidget()
        for key in ("uvs", "modifiers", "shape_keys", "particles",
                    "rigid_bodies"):
            parts.addTab(self._editor(key),
                         editor_mod.COLLECTIONS[key]["title"])
        self._tabs.addTab(parts, "Parts")
        self._tabs.addTab(self._finish_tab(), "Finish")
        self._tabs.currentChanged.connect(
            lambda _index: self._reload_all())
        for tabs in (lighting, wiring, parts):
            tabs.currentChanged.connect(
                lambda _index: self._reload_all())
        right.addWidget(self._tabs, 1)

        row = QtWidgets.QHBoxLayout()
        self._status = QtWidgets.QLabel("Choose a job to begin.")
        self._status.setObjectName("editorStatus")
        self._status.setWordWrap(True)
        row.addWidget(self._status, 1)
        self._undo_btn = QtWidgets.QPushButton("Undo")
        self._undo_btn.clicked.connect(self.undo)
        row.addWidget(self._undo_btn)
        self._reload_btn = QtWidgets.QPushButton("Throw away changes")
        self._reload_btn.clicked.connect(self._throw_away)
        row.addWidget(self._reload_btn)
        self._save_btn = QtWidgets.QPushButton("Save settings")
        self._save_btn.setObjectName("primary")
        self._save_btn.clicked.connect(self.save)
        row.addWidget(self._save_btn)
        right.addLayout(row)
        outer.addLayout(right, 1)

    def _editor(self, key: str, top=None) -> _ListEditor:
        editor = _ListEditor(self, key, top=top)
        self._editors[key] = editor
        return editor

    def _section(self, title: str, note: str, form: _Form):
        holder = QtWidgets.QWidget()
        box = QtWidgets.QVBoxLayout(holder)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(2)
        box.addWidget(_heading(title))
        if note:
            box.addWidget(_note(note))
        box.addWidget(form)
        return holder

    def _block_form(self, name, fields, path) -> _Form:
        return _Form(
            self, name, fields,
            lambda p=path: (editor_mod.block(self._desc, p)
                            if self._desc is not None else None),
            lambda p=path: editor_mod.block(self._desc, p, create=True))

    def _animation_tab(self):
        self._timeline_form = self._block_form(
            "timeline", editor_mod.TIMELINE_FIELDS,
            ("blender", "animation"))
        top = self._section(
            "Timeline", "Blank keeps the build's own timeline.",
            self._timeline_form)
        return self._editor("tracks", top=top)

    def _bones_tab(self):
        self._rig_form = self._block_form(
            "rig", (Field("name", "Rig name", "text"),),
            ("blender", "rigging"))
        return self._editor("bones", top=self._rig_form)

    def _room_tab(self):
        page, layout = _scroll_tab("editorRoom")
        self._room_form = self._block_form(
            "room", editor_mod.ROOM_FIELDS, ("lighting",))
        layout.addWidget(self._section(
            "Room", "Exposure and the plain sun. Blank changes nothing.",
            self._room_form))
        self._world_form = self._block_form(
            "world", editor_mod.WORLD_FIELDS, ("lighting", "world"))
        layout.addWidget(self._world_form)
        self._fog_form = self._block_form(
            "fog", editor_mod.FOG_FIELDS, ("lighting", "fog"))
        layout.addWidget(self._section(
            "Fog", "Fill in a thickness to turn fog on. Clear both "
            "fields to turn it off.",
            self._fog_form))

        layout.addWidget(_heading("Lamp parts together"))
        layout.addWidget(_note(
            "Lamp, light, and lantern parts get a bulb each. Leave "
            "this alone, turn every bulb off, or set them yourself."))
        self._glow_mode = QtWidgets.QComboBox()
        self._glow_mode.setObjectName("editorGlowMode")
        for value, label in ((None, "Not set, plain bulbs"),
                             (False, "No bulbs"),
                             (True, "My settings")):
            self._glow_mode.addItem(label, value)
        self._glow_mode.currentIndexChanged.connect(self._glow_changed)
        layout.addWidget(self._glow_mode)
        self._glow_form = _Form(
            self, "glow", editor_mod.LAMP_FIELDS,
            lambda: ((self._desc or {}).get("lighting") or {}).get("glow")
            if isinstance(((self._desc or {}).get("lighting") or {})
                          .get("glow"), dict) else False)
        layout.addWidget(self._glow_form)

        layout.addWidget(_heading("One lamp on its own"))
        layout.addWidget(_note(
            "Pick a lamp part to give it its own bulb, or no bulb."))
        self._lamp_rows = QtWidgets.QListWidget()
        self._lamp_rows.setObjectName("editorLampRows")
        self._lamp_rows.setMaximumHeight(86)
        self._lamp_rows.currentRowChanged.connect(
            lambda _i: self._reload_lamp())
        layout.addWidget(self._lamp_rows)
        self._lamp_mode = QtWidgets.QComboBox()
        self._lamp_mode.setObjectName("editorLampMode")
        for value, label in ((None, "Use the lamp settings above"),
                             (False, "No bulb on this part"),
                             (True, "Its own settings")):
            self._lamp_mode.addItem(label, value)
        self._lamp_mode.currentIndexChanged.connect(self._lamp_changed)
        layout.addWidget(self._lamp_mode)
        self._lamp_form = _Form(
            self, "lamp", editor_mod.LAMP_FIELDS,
            lambda: (self._lamp_part() or {}).get("light")
            if isinstance((self._lamp_part() or {}).get("light"), dict)
            else False)
        layout.addWidget(self._lamp_form)
        layout.addStretch(1)
        return page

    def _finish_tab(self):
        page, layout = _scroll_tab("editorFinish")
        self._compositing_form = self._block_form(
            "compositing", editor_mod.COMPOSITING_FIELDS,
            ("blender", "compositing"))
        layout.addWidget(self._section(
            "After the render",
            "Glare and denoise are the two effects built. Blank "
            "means neither is written.", self._compositing_form))
        self._color_form = self._block_form(
            "color", editor_mod.COLOR_FIELDS,
            ("blender", "color_management"))
        layout.addWidget(self._section(
            "Color", "How the render's color is shown. Blank keeps "
            "the build's own.", self._color_form))
        layout.addStretch(1)
        return page

    # -- brush ------------------------------------------------------------
    def _brush_tab(self):
        from .qtbench import LiveRenderWidget

        page = QtWidgets.QWidget()
        layout = QtWidgets.QHBoxLayout(page)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(10)
        view_box = QtWidgets.QVBoxLayout()
        view_box.setSpacing(5)
        self._viewport = LiveRenderWidget()
        self._viewport.setObjectName("editorBrushViewport")
        self._viewport.setMinimumSize(430, 320)
        self._viewport.brushPressed.connect(self._brush_pressed)
        self._viewport.brushDragged.connect(self._brush_dragged)
        self._viewport.brushReleased.connect(self._brush_released)
        view_box.addWidget(self._viewport, 1)
        view_box.addWidget(_note(
            "The clay bends here as you paint, with the same brush "
            "maths the build uses. Turn painting off to drag the "
            "view around. Scroll zooms either way."))
        layout.addLayout(view_box, 3)

        panel = QtWidgets.QWidget()
        box = QtWidgets.QVBoxLayout(panel)
        box.setContentsMargins(2, 2, 2, 2)
        box.setSpacing(7)
        box.addWidget(_heading("Clay brush"))
        box.addWidget(_note(
            "Pick a part and a brush, turn painting on, then click "
            "or drag on the clay. A crease goes from where you press "
            "to where you let go."))
        self._brush_part = QtWidgets.QComboBox()
        self._brush_part.setObjectName("editorBrushPart")
        self._brush_part.currentIndexChanged.connect(self._brush_picked)
        box.addWidget(QtWidgets.QLabel("Part"))
        box.addWidget(self._brush_part)
        self._fineness = QtWidgets.QComboBox()
        self._fineness.setObjectName("editorClayFineness")
        self._fineness.addItem("Not set, build uses 3", None)
        for level in range(5):
            self._fineness.addItem(f"Clay fineness {level}", level)
        self._fineness.currentIndexChanged.connect(self._fineness_changed)
        box.addWidget(self._fineness)

        tools = QtWidgets.QGridLayout()
        tools.setSpacing(5)
        self._tool_buttons: dict[str, QtWidgets.QPushButton] = {}
        self._tool_group = QtWidgets.QButtonGroup(self)
        self._tool_group.setExclusive(True)
        for index, (tool, label) in enumerate((
                ("pull", "Pull out"), ("push", "Push in"),
                ("carve", "Carve"), ("crease", "Crease"),
                ("smooth", "Smooth"), ("detail", "Detail"))):
            button = QtWidgets.QPushButton(label)
            button.setCheckable(True)
            button.setObjectName(f"editorBrush-{tool}")
            button.clicked.connect(lambda _c=False: self._brush_ready())
            self._tool_group.addButton(button)
            self._tool_buttons[tool] = button
            tools.addWidget(button, index // 3, index % 3)
        box.addLayout(tools)

        self._brush_numbers: dict[str, QtWidgets.QLineEdit] = {}
        form = QtWidgets.QFormLayout()
        form.setSpacing(5)
        for key, label, start in (
                ("radius_cm", "Reach, cm", "6"),
                ("strength_cm", "Clay moves, cm", "2"),
                ("amount", "Smooth amount", "0.5"),
                ("scale_cm", "Detail grain, cm", "")):
            edit = QtWidgets.QLineEdit(start)
            edit.setObjectName(f"editorBrushNumber-{key}")
            if not start:
                edit.setPlaceholderText("Not set")
            self._brush_numbers[key] = edit
            form.addRow(label, edit)
        box.addLayout(form)
        self._brush_numbers["radius_cm"].textChanged.connect(
            lambda _t: self._push_brush_radius())
        self._paint_btn = QtWidgets.QPushButton("Paint on the clay")
        self._paint_btn.setObjectName("editorPaint")
        self._paint_btn.setCheckable(True)
        self._paint_btn.toggled.connect(self._paint_toggled)
        box.addWidget(self._paint_btn)

        box.addWidget(_heading("Strokes on this part"))
        self._stroke_rows = QtWidgets.QListWidget()
        self._stroke_rows.setObjectName("editorStrokeRows")
        self._stroke_rows.setMinimumHeight(82)
        self._stroke_rows.setMaximumHeight(132)
        self._stroke_rows.currentRowChanged.connect(
            lambda _i: self._stroke_picked())
        box.addWidget(self._stroke_rows)
        self._remove_stroke_btn = QtWidgets.QPushButton("Remove stroke")
        self._remove_stroke_btn.clicked.connect(self._remove_stroke)
        box.addWidget(self._remove_stroke_btn)
        self._stroke_form = _Form(self, "stroke",
                                  editor_mod.STROKE_FIELDS,
                                  self._stroke, self._stroke)
        box.addWidget(self._stroke_form)
        box.addStretch(1)
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        scroll.setFixedWidth(385)
        scroll.setWidget(panel)
        layout.addWidget(scroll)
        return page

    def _written_part(self, part_id=None):
        wanted = part_id or self._brush_part_id
        return next((p for p in editor_mod.written_parts(self._desc or {})
                     if p.get("id") == wanted), None)

    def _tool(self) -> str | None:
        return next((tool for tool, button in self._tool_buttons.items()
                     if button.isChecked()), None)

    def _brush_ready(self) -> None:
        ready = bool(self._brush_part_id and self._tool())
        self._paint_btn.setEnabled(ready)
        if not ready:
            self._paint_btn.setChecked(False)
        self._sync_status()

    def _paint_toggled(self, on: bool) -> None:
        self._viewport.set_brush_mode(on, self._brush_part_id)
        self._push_brush_radius()
        self._sync_status(
            "Painting is on. Click or drag on the clay."
            if on else "Painting is off. Drag to look around.")

    def _brush_picked(self, _index) -> None:
        self._brush_part_id = self._brush_part.currentData()
        self._viewport.set_selected_part(self._brush_part_id)
        # A brush sized to the part, not a fixed 20 cm ring over a
        # whole body: reach about a seventh of its middle size,
        # clay moving about a third of the reach. Yours to change.
        if self._brush_part_id and self._desc is not None:
            box = next((b for b in scene_data(self._desc)["boxes"]
                        if b["id"] == self._brush_part_id), None)
            if box is not None:
                middle = sorted(float(v) for v in box["size"])[1]
                radius = max(0.5, round(middle * 0.15, 1))
                self._brush_numbers["radius_cm"].setText(
                    _text_of(radius))
                self._brush_numbers["strength_cm"].setText(
                    _text_of(max(0.2, round(radius * 0.3, 1))))
        self._push_brush_radius()
        if self._paint_btn.isChecked():
            self._viewport.set_brush_mode(True, self._brush_part_id)
        self._reload_brush()

    def _fineness_changed(self, _index) -> None:
        part = self._written_part()
        if part is None or getattr(self, "_loading_brush", False):
            return
        value = self._fineness.currentData()
        if value is None:
            part.pop("sculpt_resolution", None)
        else:
            part["sculpt_resolution"] = value
        self._changed()

    def _strokes(self) -> list:
        part = self._written_part()
        rows = part.get("sculpt") if part else None
        return rows if isinstance(rows, list) else []

    def _stroke(self):
        index = self._stroke_rows.currentRow()
        rows = self._strokes()
        if 0 <= index < len(rows) and isinstance(rows[index], dict):
            return rows[index]
        return False

    def _stroke_picked(self) -> None:
        self._stroke_form.reload()
        self._remove_stroke_btn.setEnabled(self._stroke() is not False)
        self._sync_clay()
        self._sync_status()

    # -- live clay ----------------------------------------------------------
    def _push_brush_radius(self) -> None:
        try:
            value = self._brush_value("radius_cm")
        except ValueError:
            value = None
        self._viewport.set_brush_radius(value)

    def _clay_payload_part(self, box, src) -> dict:
        """One concrete part in the fields the Blender payload uses,
        so clay_mesh builds the mesh Blender builds."""
        part = {
            "id": box["id"], "type": box["type"],
            "min": box["min"], "size": box["size"],
            "shape": src.get("shape", "box"),
            "profile": src.get("profile_cm"),
            "path": src.get("path_cm"),
            "radius": src.get("radius_cm", 2),
            "taper": src.get("taper"),
            "flip_x": bool(src.get("flip_x")),
            "custom_mesh": custom_mesh(box["min"], box["size"], src),
        }
        # "Not set" stays not set: no field at all, so the clay
        # takes the build's default fineness.  Sending None here
        # is what left the default state with no live clay.
        if src.get("sculpt_resolution") is not None:
            part["sculpt_resolution"] = src["sculpt_resolution"]
        return part

    def _sync_clay(self) -> None:
        """Bend the clay to what the strokes say right now.

        Every sculpted part and the chosen part, every repeat and
        mirror copy with its strokes moved the way the build moves
        them, on the subdivided clay Blender makes, with the shared
        sculpt maths. Bases and stroke deltas are cached, and a
        part whose version did not change is not recomputed, so a
        camera edit or a tab change costs nothing. The dict is
        pushed every time, because undo reloads the scene and that
        clears the viewport clay. Only the chosen stroke keeps a
        thin marker; the clay itself shows the rest.
        """
        meshes: dict[str, dict] = {}
        if self._desc is not None:
            boxes = {b["id"]: b
                     for b in scene_data(self._desc)["boxes"]}
            for written in editor_mod.written_parts(self._desc):
                strokes = written.get("sculpt")
                sculpted = isinstance(strokes, list) and bool(strokes)
                if not sculpted and written.get("id") != self._brush_part_id:
                    continue
                for src in expand_part(written):
                    box = boxes.get(src.get("id"))
                    if box is None:
                        continue
                    rows = list(src.get("sculpt") or [])
                    if (self._clay_temp is not None
                            and src.get("id") == self._brush_part_id):
                        rows = rows + [self._clay_temp]
                    part = self._clay_payload_part(box, src)
                    key = json.dumps(part, sort_keys=True, default=str)
                    cached = self._clay_bases.get(part["id"])
                    if cached is None or cached[0] != key:
                        base = clay_mod.clay_base(part)
                        cached = (key, base, {})
                        self._clay_bases[part["id"]] = cached
                    _key, base, deltas = cached
                    if base is None:
                        continue  # imported mesh: no clay anyone built
                    version = clay_mod.mesh_version(base, rows)
                    mesh = self._clay_meshes.get(part["id"])
                    if mesh is None or mesh.get("version") != version:
                        mesh = clay_mod.viewport_mesh(
                            base, rows, delta_cache=deltas,
                            version=version)
                        self._clay_meshes[part["id"]] = mesh
                    meshes[part["id"]] = mesh
        self._clay_meshes = {k: v for k, v in self._clay_meshes.items()
                             if k in meshes}
        self._viewport.set_live_sculpt_meshes(meshes)
        # One thin marker for the chosen stroke, nothing else.
        chosen = self._stroke_rows.currentRow()
        rows = self._strokes()
        markers = []
        if 0 <= chosen < len(rows) and isinstance(rows[chosen], dict):
            stroke = rows[chosen]
            row = {k: stroke[k] for k in
                   ("at_cm", "from_cm", "to_cm", "radius_cm", "tool")
                   if k in stroke}
            row["chosen"] = True
            markers.append(row)
        self._viewport.set_stroke_markers(markers)

    def _reload_brush(self, choose=None) -> None:
        self._loading_brush = True
        try:
            part = self._written_part()
            value = part.get("sculpt_resolution") if part else None
            self._fineness.setCurrentIndex(
                self._fineness.findData(value))
            self._fineness.setEnabled(part is not None)
            wanted = (self._stroke_rows.currentRow()
                      if choose is None else choose)
            rows = self._strokes()
            self._stroke_rows.blockSignals(True)
            self._stroke_rows.clear()
            for index, stroke in enumerate(rows):
                self._stroke_rows.addItem(
                    editor_mod.stroke_label(stroke, index))
            self._stroke_rows.setCurrentRow(
                wanted if 0 <= wanted < len(rows) else -1)
            self._stroke_rows.blockSignals(False)
        finally:
            self._loading_brush = False
        self._brush_ready()
        self._stroke_picked()

    def _brush_value(self, key: str):
        text = self._brush_numbers[key].text().strip()
        return _number(text) if text else None

    def _make_stroke(self, at=None, start=None, end=None) -> dict | None:
        tool = self._tool()
        try:
            radius = self._brush_value("radius_cm")
            strength = self._brush_value("strength_cm")
            amount = self._brush_value("amount")
            grain = self._brush_value("scale_cm")
        except ValueError:
            self._show_status("The brush numbers need to be numbers. "
                              "No stroke was placed.")
            return None
        if not tool or not radius or radius <= 0:
            self._show_status("Give the brush a reach above zero first.")
            return None
        stroke = {"tool": tool, "radius_cm": radius}
        if tool == "crease":
            stroke["from_cm"] = [round(float(v), 3) for v in start]
            stroke["to_cm"] = [round(float(v), 3) for v in end]
        else:
            stroke["at_cm"] = [round(float(v), 3) for v in at]
        if tool == "smooth":
            stroke["amount"] = amount if amount else 0.5
        else:
            if not strength or strength <= 0:
                self._show_status(
                    "Say how far the clay moves, above zero, first.")
                return None
            stroke["strength_cm"] = strength
        if tool == "detail" and grain:
            stroke["scale_cm"] = grain
        return stroke

    def _place_stroke(self, stroke) -> None:
        part = self._written_part()
        if part is None or stroke is None:
            return
        rows = part.setdefault("sculpt", [])
        rows.append(stroke)
        self._changed()
        self._reload_brush(choose=len(rows) - 1)
        self._sync_status(
            f"{stroke['tool'].capitalize()} stroke placed. "
            "Press Save settings to keep it.")

    def _brush_pressed(self, hit) -> None:
        self._crease_start = None
        self._last_stroke_at = None
        if not hit:
            self._show_status(
                f"That click missed {self._brush_part_id}. "
                "No stroke was placed.")
            return
        if self._tool() == "crease":
            self._crease_start = list(hit["at_cm"])
            return
        self._last_stroke_at = list(hit["at_cm"])
        self._place_stroke(self._make_stroke(at=hit["at_cm"]))

    def _brush_dragged(self, hit) -> None:
        if self._tool() == "crease":
            # The crease presses into the clay while you drag it,
            # as one temporary stroke; letting go keeps it for real.
            if not hit or self._crease_start is None:
                return
            moved = math.sqrt(sum((hit["at_cm"][i]
                                   - self._crease_start[i]) ** 2
                                  for i in range(3)))
            if moved < 0.5:
                return
            last = (self._clay_temp or {}).get("to_cm")
            if last and math.sqrt(sum((hit["at_cm"][i] - last[i]) ** 2
                                      for i in range(3))) < 1.0:
                return
            self._clay_temp = self._make_stroke(
                start=self._crease_start, end=hit["at_cm"])
            self._sync_clay()
            return
        if not hit or self._last_stroke_at is None:
            return
        try:
            radius = float(self._brush_value("radius_cm") or 0)
        except ValueError:
            return
        moved = math.sqrt(sum((hit["at_cm"][i]
                               - self._last_stroke_at[i]) ** 2
                              for i in range(3)))
        # One real stroke each half reach, so a drag is a row of
        # strokes the workers can split, not hundreds of copies.
        if radius > 0 and moved >= radius / 2.0:
            self._last_stroke_at = list(hit["at_cm"])
            self._place_stroke(self._make_stroke(at=hit["at_cm"]))

    def _brush_released(self, hit) -> None:
        if self._tool() != "crease" or self._crease_start is None:
            return
        start, self._crease_start = self._crease_start, None
        self._clay_temp = None
        if not hit:
            self._sync_clay()
            self._show_status("The crease ended off the part. "
                              "No stroke was placed.")
            return
        if math.sqrt(sum((hit["at_cm"][i] - start[i]) ** 2
                         for i in range(3))) < 0.5:
            self._sync_clay()
            self._show_status("Drag a little way to press a crease line.")
            return
        self._place_stroke(self._make_stroke(start=start,
                                             end=hit["at_cm"]))

    def _remove_stroke(self) -> None:
        index = self._stroke_rows.currentRow()
        rows = self._strokes()
        if not 0 <= index < len(rows):
            return
        answer = QtWidgets.QMessageBox.question(
            self, "Remove it",
            f"Remove {editor_mod.stroke_label(rows[index], index)}? "
            "Undo can bring it back before you save.",
            QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
            QtWidgets.QMessageBox.No)
        if answer != QtWidgets.QMessageBox.Yes:
            return
        rows.pop(index)
        self._changed()
        self._reload_brush()

    # -- lamps --------------------------------------------------------------
    def _lamp_part(self):
        rows = editor_mod.lamp_parts(self._desc or {})
        index = self._lamp_rows.currentRow()
        return rows[index] if 0 <= index < len(rows) else None

    def _glow_changed(self, _index) -> None:
        if self._desc is None or getattr(self, "_loading_room", False):
            return
        mode = self._glow_mode.currentData()
        lighting = editor_mod.block(self._desc, ("lighting",), create=True)
        if mode is None:
            lighting.pop("glow", None)
        elif mode is False:
            lighting["glow"] = False
        elif not isinstance(lighting.get("glow"), dict):
            lighting["glow"] = {}
        self._changed()
        self._glow_form.reload()

    def _lamp_changed(self, _index) -> None:
        part = self._lamp_part()
        if part is None or getattr(self, "_loading_room", False):
            return
        mode = self._lamp_mode.currentData()
        if mode is None:
            part.pop("light", None)
        elif mode is False:
            part["light"] = False
        elif not isinstance(part.get("light"), dict):
            part["light"] = {}
        self._changed()
        self._lamp_form.reload()

    def _reload_lamp(self) -> None:
        self._loading_room = True
        try:
            part = self._lamp_part()
            value = part.get("light") if part else None
            mode = True if isinstance(value, dict) else value
            self._lamp_mode.setCurrentIndex(self._lamp_mode.findData(mode))
            self._lamp_mode.setEnabled(part is not None)
        finally:
            self._loading_room = False
        self._lamp_form.reload()
        self._sync_status()

    def _reload_room(self) -> None:
        self._loading_room = True
        try:
            glow = ((self._desc or {}).get("lighting") or {}).get("glow")
            mode = True if isinstance(glow, dict) else glow
            self._glow_mode.setCurrentIndex(self._glow_mode.findData(mode))
            wanted = self._lamp_rows.currentRow()
            rows = editor_mod.lamp_parts(self._desc or {})
            self._lamp_rows.blockSignals(True)
            self._lamp_rows.clear()
            for part in rows:
                self._lamp_rows.addItem(str(part["id"]))
            self._lamp_rows.setCurrentRow(
                wanted if 0 <= wanted < len(rows) else -1)
            self._lamp_rows.blockSignals(False)
        finally:
            self._loading_room = False
        self._reload_lamp()

    # -- job, changes, saving ----------------------------------------------
    def _job_rows(self) -> list[tuple[str, str]]:
        root = self._workspace / "jobs"
        rows = []
        if not root.exists():
            return rows
        for path in sorted(p for p in root.iterdir() if p.is_dir()):
            try:
                desc = Job(path).load_description()
            except Exception:
                continue
            rows.append((path.name, str(desc.get("name") or path.name)))
        return rows

    def refresh(self) -> None:
        wanted = self._job_name
        self._jobs.blockSignals(True)
        self._jobs.clear()
        chosen = None
        for name, title in self._job_rows():
            item = QtWidgets.QListWidgetItem(title)
            item.setData(QtCore.Qt.UserRole, name)
            item.setToolTip(name)
            self._jobs.addItem(item)
            if name == wanted:
                chosen = item
        if chosen is not None:
            self._jobs.setCurrentItem(chosen)
        else:
            self._jobs.setCurrentRow(-1)
            self._job_name = None
        self._jobs.blockSignals(False)
        self._load_job()

    def set_job(self, name: str | None) -> None:
        self._job_name = name
        self.refresh()

    def _job(self) -> Job | None:
        if not self._job_name:
            return None
        path = self._workspace / "jobs" / self._job_name
        return Job(path) if path.is_dir() else None

    @property
    def dirty(self) -> bool:
        return self._desc is not None and self._desc != self._saved

    def _job_changed(self, current, previous) -> None:
        name = (current.data(QtCore.Qt.UserRole)
                if current is not None else None)
        if name == self._job_name:
            return
        if self.dirty:
            answer = QtWidgets.QMessageBox.question(
                self, "Unsaved settings",
                "This job has changes you have not saved. "
                "Throw them away and open the other job?",
                QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
                QtWidgets.QMessageBox.No)
            if answer != QtWidgets.QMessageBox.Yes:
                self._jobs.blockSignals(True)
                self._jobs.setCurrentItem(previous)
                self._jobs.blockSignals(False)
                return
        self._job_name = name
        self._load_job()

    def _load_job(self) -> None:
        job = self._job()
        self._load_error = None
        self._undo = []
        self._clay_bases = {}
        self._clay_meshes = {}
        self._clay_temp = None
        self._brush_part_id = None
        self._paint_btn.setChecked(False)
        for button in self._tool_buttons.values():
            self._tool_group.setExclusive(False)
            button.setChecked(False)
            self._tool_group.setExclusive(True)
        if job is None:
            self._desc = self._saved = self._last = None
            self._viewport.set_scene(None)
        else:
            try:
                self._desc = job.load_description()
            except Exception as exc:
                self._desc = self._saved = self._last = None
                self._viewport.set_scene(None)
                self._load_error = f"This job could not be read. {exc}"
                self._reload_all()
                return
            self._saved = copy.deepcopy(self._desc)
            self._last = copy.deepcopy(self._desc)
            self._viewport.set_scene(self._desc,
                                     [job.dir, self._workspace])
            # The status is written by _reload_all below, once the
            # selections this load cleared are really cleared.
        self._brush_part.blockSignals(True)
        self._brush_part.clear()
        for part in editor_mod.written_parts(self._desc or {}):
            self._brush_part.addItem(str(part["id"]), str(part["id"]))
        self._brush_part.setCurrentIndex(-1)
        self._brush_part.blockSignals(False)
        for editor in self._editors.values():
            editor.rows.setCurrentRow(-1)
        self._stroke_rows.setCurrentRow(-1)
        self._lamp_rows.setCurrentRow(-1)
        self._reload_all()

    def _reload_all(self) -> None:
        if not hasattr(self, "_editors"):
            return
        for editor in self._editors.values():
            editor.reload()
        self._reload_room()
        for form in self._forms:
            form.reload()
        self._reload_brush()
        self._sync_buttons()
        self._sync_status()

    def _sync_buttons(self) -> None:
        job = self._job()
        self._save_btn.setEnabled(
            self._desc is not None and job is not None
            and job.state != "filed")
        self._undo_btn.setEnabled(bool(self._undo))
        self._reload_btn.setEnabled(self.dirty)

    def _show_status(self, text: str) -> None:
        self._status.setText(text)

    def _selection_words(self, tab: str, inside: str | None) -> str:
        """What is picked on the tab being looked at, in plain words."""
        if tab == "Brush":
            if not self._brush_part_id:
                return "No part picked yet"
            words = [f"{self._brush_part_id} picked"]
            tool = self._tool()
            if tool:
                words.append(f"{tool.capitalize()} brush")
            index = self._stroke_rows.currentRow()
            rows = self._strokes()
            if 0 <= index < len(rows):
                words.append("stroke "
                             + editor_mod.stroke_label(rows[index], index)
                             + " picked")
            else:
                words.append("no stroke picked")
            return ", ".join(words)
        if tab == "Finish":
            return "Render finish settings"
        if tab == "Lighting" and inside == "Room and lamps":
            part = self._lamp_part()
            return (f"{part['id']} picked" if part
                    else "No lamp part picked yet")
        keys = {"Cameras": "cameras", "Animation": "tracks",
                "Bones": "bones"}
        key = keys.get(tab)
        if key is None:
            wanted = inside or tab
            key = next((k for k, info in editor_mod.COLLECTIONS.items()
                        if info["title"] == wanted), None)
        editor = self._editors.get(key or "")
        if editor is None:
            return "Nothing picked on this tab"
        index = editor.rows.currentRow()
        items = editor._items()
        if 0 <= index < len(items):
            return (editor_mod.item_label(key, items[index], index)
                    + " picked")
        return f"No {editor.info['one']} picked yet"

    def _sync_status(self, note: str | None = None) -> None:
        """Write the status from what is true right now.

        Job, tab, the selection on that tab, and whether the work
        is saved. Every load, tab change, pick, edit, and save
        comes through here, so the line cannot keep saying nothing
        is selected after something is. A note (a stroke placed,
        painting on, the save's own words) rides after the facts,
        and the next pick or edit writes the line fresh.
        """
        if not hasattr(self, "_status") or not hasattr(self, "_tabs"):
            return
        if self._load_error:
            self._show_status(self._load_error)
            return
        if self._desc is None:
            self._show_status("Choose a job to begin.")
            return
        tab = self._tabs.tabText(self._tabs.currentIndex())
        page = self._tabs.currentWidget()
        inside = (page.tabText(page.currentIndex())
                  if isinstance(page, QtWidgets.QTabWidget) else None)
        where = f"{tab}, {inside}" if inside else tab
        job = self._job()
        if job is not None and job.state == "filed":
            state = ("Filed in the Library. Duplicate it to change "
                     "its settings.")
        elif self.dirty:
            state = "Changed, not saved yet."
        else:
            state = "Saved."
        text = (f"{self._desc.get('name')}: {where}. "
                f"{self._selection_words(tab, inside)}. {state}")
        self._show_status(f"{text} {note}" if note else text)

    def _changed(self) -> None:
        if self._desc is not None and self._desc != self._last:
            self._undo.append(copy.deepcopy(self._last))
            self._last = copy.deepcopy(self._desc)
        self._sync_buttons()
        for key, editor in self._editors.items():
            for index, item in enumerate(editor._items()):
                row = editor.rows.item(index)
                if row is not None:
                    row.setText(editor_mod.item_label(key, item, index))
        if hasattr(self, "_viewport"):
            self._sync_clay()
        self._sync_status("Press Save settings to keep it."
                          if self.dirty else None)

    def undo(self) -> None:
        if not self._undo:
            return
        camera = (self._viewport.target, self._viewport.distance,
                  self._viewport.azimuth, self._viewport.elevation)
        self._desc = self._undo.pop()
        self._last = copy.deepcopy(self._desc)
        job = self._job()
        self._viewport.set_scene(
            self._desc, [job.dir, self._workspace] if job else None)
        (self._viewport.target, self._viewport.distance,
         self._viewport.azimuth, self._viewport.elevation) = camera
        self._viewport.set_selected_part(self._brush_part_id)
        self._reload_all()
        self._sync_status("Undone.")

    def _throw_away(self) -> None:
        self._load_job()

    def save(self) -> bool:
        job = self._job()
        if job is None or self._desc is None:
            return False
        errors = [text for form in self._forms
                  for text in form.errors.values()]
        problems = errors + [editor_mod.plain_problem(x)
                             for x in desc_mod.validate(self._desc)]
        if problems:
            self._show_status("Not saved yet. Fix this first: "
                              + " ".join(problems[:3])
                              + (f" And {len(problems) - 3} more."
                                 if len(problems) > 3 else ""))
            return False
        try:
            state = job.edit_scene_settings(copy.deepcopy(self._desc))
        except Exception as exc:
            self._show_status(f"Not saved. {exc}")
            return False
        self._saved = copy.deepcopy(self._desc)
        self._last = copy.deepcopy(self._desc)
        self._sync_buttons()
        self._sync_status(
            "The old copy is kept beside the job. Approve "
            "the job again before building, and stage work that no "
            "longer matches will say it needs a rebuild."
            if state == "awaiting_approval" else
            "The old copy is kept beside the job.")
        refresh = getattr(self._bench, "refresh", None)
        if callable(refresh):
            refresh()
        return True
