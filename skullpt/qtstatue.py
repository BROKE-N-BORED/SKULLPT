"""Native Statue Stages window.

One job, one visible stage, one render to judge. The rail shows what
is locked, open, waiting, stale, or kept. Blender runs through the
Bench heavy queue, so this window stays responsive and carries the
same progress and cancel control as the Jobs window.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from . import bench as bench_mod
from . import live_sculpt
from . import live_work
from . import statue_stages as statue_mod
from .jobs import Job
from .qtwindows import _GeometryWindow, restore_geometry

try:
    from PySide6 import QtCore, QtGui, QtWidgets

    QT_AVAILABLE = True
except Exception:  # PySide6 missing - the CLI reports it plainly
    QT_AVAILABLE = False


_STATUS_TEXT = {
    "locked": "Locked",
    "ready": "Open",
    "building": "Building",
    "awaiting_verdict": "Judge this",
    "kept": "Kept",
    "stale": "Needs rebuild",
    "stale_locked": "Stale, locked",
    "error": "Needs attention",
}


class StatueStagesWindow(_GeometryWindow):
    GEOMETRY_KEY = "StatueStagesWindow"

    def __init__(self, bench, workspace: Path, parent=None):
        super().__init__(parent)
        self._bench = bench
        self._workspace = Path(workspace)
        self._job_name: str | None = None
        self._view_stage: str | None = None
        self._run_id: str | None = None
        self._image_path: Path | None = None
        self._live_scene_key = None
        self._live_event_stamp = None
        self._live_events: list[dict] = []
        self._live_state: dict | None = None
        self._live_attempt_key = None
        self._live_auto_key = None
        self._live_poll_signature = None
        self._live_active_ids: tuple[str, ...] = ()
        self._live_sculpt_cache = live_sculpt.LiveSculptCache()
        self._stage_buttons: dict[str, QtWidgets.QPushButton] = {}
        self._assignment_combos: dict[str, QtWidgets.QComboBox] = {}
        self.setWindowTitle("SKULLPT - Statue Stages")
        self.setMinimumSize(900, 560)
        self._build_ui()
        restore_geometry(self, self.GEOMETRY_KEY)
        if self.width() < 900 or self.height() < 560:
            self.resize(1280, 720)
        self._timer = QtCore.QTimer(self)
        self._timer.timeout.connect(self._poll_run)
        self._timer.start(500)
        # Event reads are coalesced to twenty checks a second and only
        # repaint when the record changes. Blender itself stays off
        # the UI thread.
        self._live_timer = QtCore.QTimer(self)
        self._live_timer.timeout.connect(self._poll_live_work)
        self._live_timer.start(50)
        self.refresh()

    def _build_ui(self) -> None:
        central = QtWidgets.QWidget()
        self.setCentralWidget(central)
        outer = QtWidgets.QHBoxLayout(central)
        outer.setContentsMargins(12, 12, 12, 12)
        outer.setSpacing(12)

        left = QtWidgets.QVBoxLayout()
        left.setSpacing(8)
        title = QtWidgets.QLabel("Statue Stages")
        title.setObjectName("heading")
        left.addWidget(title)
        intro = QtWidgets.QLabel(
            "Build one stage, judge its render, then keep or redo it. "
            "The next stage stays locked until you keep this one.")
        intro.setObjectName("muted")
        intro.setWordWrap(True)
        left.addWidget(intro)
        jobs_label = QtWidgets.QLabel("Scene jobs")
        jobs_label.setObjectName("heading")
        left.addWidget(jobs_label)
        self._jobs = QtWidgets.QListWidget()
        self._jobs.setObjectName("statueJobs")
        self._jobs.setFixedWidth(220)
        self._jobs.currentItemChanged.connect(self._job_changed)
        left.addWidget(self._jobs, 1)
        outer.addLayout(left)

        right = QtWidgets.QVBoxLayout()
        right.setSpacing(8)
        self._tabs = QtWidgets.QTabWidget()
        self._tabs.setObjectName("statueTabs")
        self._tabs.addTab(self._stages_tab(), "Stages")
        self._tabs.addTab(self._parts_tab(), "Part stages")
        right.addWidget(self._tabs, 1)

        progress_row = QtWidgets.QHBoxLayout()
        self._progress_label = QtWidgets.QLabel("")
        self._progress_label.setObjectName("muted")
        progress_row.addWidget(self._progress_label, 1)
        self._progress = QtWidgets.QProgressBar()
        self._progress.setFixedWidth(180)
        self._progress.setVisible(False)
        progress_row.addWidget(self._progress)
        self._cancel_btn = QtWidgets.QPushButton("Cancel stage")
        self._cancel_btn.setVisible(False)
        self._cancel_btn.clicked.connect(self._cancel_run)
        progress_row.addWidget(self._cancel_btn)
        right.addLayout(progress_row)
        self._status = QtWidgets.QLabel("Choose a scene job to begin.")
        self._status.setWordWrap(True)
        right.addWidget(self._status)
        outer.addLayout(right, 1)

    def _stages_tab(self):
        page = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(page)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(10)
        rail = QtWidgets.QHBoxLayout()
        rail.setSpacing(6)
        for index, info in enumerate(statue_mod.STAGES, start=1):
            button = QtWidgets.QPushButton(f"{index}  {info['name']}\nLocked")
            button.setObjectName(f"statueStage-{info['id']}")
            button.setCheckable(True)
            button.setMinimumHeight(56)
            button.clicked.connect(
                lambda _checked=False, stage=info["id"]:
                self._show_stage(stage))
            self._stage_buttons[info["id"]] = button
            rail.addWidget(button, 1)
        layout.addLayout(rail)

        body = QtWidgets.QHBoxLayout()
        body.setSpacing(12)
        from .qtbench import LiveRenderWidget

        self._view_tabs = QtWidgets.QTabWidget()
        self._view_tabs.setObjectName("statueViewTabs")
        live_page = QtWidgets.QWidget()
        live_layout = QtWidgets.QVBoxLayout(live_page)
        live_layout.setContentsMargins(0, 6, 0, 0)
        live_layout.setSpacing(5)
        self._viewport = LiveRenderWidget()
        self._viewport.setObjectName("statueLiveViewport")
        self._viewport.setMinimumSize(480, 310)
        live_layout.addWidget(self._viewport, 1)
        self._labels_btn = QtWidgets.QPushButton("Hide worker labels")
        self._labels_btn.setObjectName("statueWorkerLabels")
        self._labels_btn.clicked.connect(self._toggle_worker_labels)
        live_layout.addWidget(self._labels_btn)
        self._live_note = QtWidgets.QLabel(
            "Live preview from real backend events. Finished sculpt "
            "strokes bend the clay here as their worker files land. "
            "Drag to orbit, right drag to pan, scroll to zoom. The "
            "final render is the judgement snapshot.")
        self._live_note.setObjectName("small")
        self._live_note.setWordWrap(True)
        live_layout.addWidget(self._live_note)
        self._view_tabs.addTab(live_page, "Live work")

        self._image = QtWidgets.QLabel(
            "Choose a scene job.\nIts stage render will appear here.")
        self._image.setObjectName("statueStageImage")
        self._image.setAlignment(QtCore.Qt.AlignCenter)
        self._image.setWordWrap(True)
        self._image.setMinimumSize(480, 320)
        self._image.setFrameShape(QtWidgets.QFrame.StyledPanel)
        self._view_tabs.addTab(self._image, "Final render")
        body.addWidget(self._view_tabs, 3)

        info_box = QtWidgets.QVBoxLayout()
        info_box.setSpacing(8)
        self._stage_title = QtWidgets.QLabel("No job chosen")
        self._stage_title.setObjectName("heading")
        self._stage_title.setWordWrap(True)
        info_box.addWidget(self._stage_title)
        self._judge = QtWidgets.QLabel(
            "Nothing is selected yet. Choose a scene job on the left.")
        self._judge.setWordWrap(True)
        info_box.addWidget(self._judge)
        self._stage_status = QtWidgets.QLabel("")
        self._stage_status.setObjectName("muted")
        self._stage_status.setWordWrap(True)
        info_box.addWidget(self._stage_status)
        self._checks = QtWidgets.QLabel("")
        self._checks.setObjectName("small")
        self._checks.setWordWrap(True)
        info_box.addWidget(self._checks)
        activity_title = QtWidgets.QLabel("Activity")
        activity_title.setObjectName("heading")
        info_box.addWidget(activity_title)
        self._activity_summary = QtWidgets.QLabel(
            "No live work yet.")
        self._activity_summary.setObjectName("small")
        self._activity_summary.setWordWrap(True)
        info_box.addWidget(self._activity_summary)
        self._activity = QtWidgets.QListWidget()
        self._activity.setObjectName("statueLiveActivity")
        self._activity.setMinimumHeight(132)
        self._activity.setMaximumHeight(205)
        self._activity.setSelectionMode(
            QtWidgets.QAbstractItemView.NoSelection)
        self._activity.setFocusPolicy(QtCore.Qt.NoFocus)
        self._activity.setWordWrap(True)
        info_box.addWidget(self._activity)
        info_box.addStretch(1)
        self._primary_btn = QtWidgets.QPushButton("Choose a job")
        self._primary_btn.setObjectName("primary")
        self._primary_btn.clicked.connect(self._primary_action)
        info_box.addWidget(self._primary_btn)
        self._redo_btn = QtWidgets.QPushButton("Redo this stage")
        self._redo_btn.clicked.connect(self._redo_action)
        info_box.addWidget(self._redo_btn)
        body.addLayout(info_box, 2)
        layout.addLayout(body, 1)
        self._primary_kind = "none"
        return page

    def _toggle_worker_labels(self) -> None:
        visible = not self._viewport.live_labels_visible
        self._viewport.set_live_labels_visible(visible)
        self._labels_btn.setText(
            "Hide worker labels" if visible else "Show worker labels")

    def _parts_tab(self):
        page = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(page)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(10)
        heading = QtWidgets.QLabel("Which parts appear when?")
        heading.setObjectName("heading")
        layout.addWidget(heading)
        note = QtWidgets.QLabel(
            "Anatomy is the main form. Detail adds subject geometry. "
            "Effects are the surround pieces. Color and Presentation "
            "use every part.")
        note.setObjectName("muted")
        note.setWordWrap(True)
        layout.addWidget(note)
        self._parts = QtWidgets.QTableWidget(0, 2)
        self._parts.setObjectName("statuePartStages")
        self._parts.setHorizontalHeaderLabels(["Part", "First appears in"])
        self._parts.horizontalHeader().setStretchLastSection(False)
        self._parts.horizontalHeader().setSectionResizeMode(
            0, QtWidgets.QHeaderView.Stretch)
        self._parts.setColumnWidth(1, 190)
        self._parts.verticalHeader().setVisible(False)
        self._parts.setSelectionMode(QtWidgets.QAbstractItemView.NoSelection)
        self._parts.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        layout.addWidget(self._parts, 1)
        buttons = QtWidgets.QHBoxLayout()
        self._save_parts_btn = QtWidgets.QPushButton("Save statue stages")
        self._save_parts_btn.setObjectName("primary")
        self._save_parts_btn.clicked.connect(self._save_parts)
        buttons.addWidget(self._save_parts_btn)
        self._off_btn = QtWidgets.QPushButton("Turn statue stages off")
        self._off_btn.clicked.connect(self._turn_off)
        buttons.addWidget(self._off_btn)
        buttons.addStretch(1)
        layout.addLayout(buttons)
        return page

    # -- job loading -------------------------------------------------

    def _scene_jobs(self) -> list[tuple[str, str]]:
        root = self._workspace / "jobs"
        rows = []
        if not root.exists():
            return rows
        for path in sorted(p for p in root.iterdir() if p.is_dir()):
            try:
                job = Job(path)
                desc = job.load_description()
            except Exception:
                continue
            if desc.get("kind") == "scene":
                rows.append((path.name, str(desc.get("name") or path.name)))
        return rows

    def refresh(self) -> None:
        wanted = self._job_name
        self._jobs.blockSignals(True)
        self._jobs.clear()
        selected = None
        for name, title in self._scene_jobs():
            item = QtWidgets.QListWidgetItem(title)
            item.setData(QtCore.Qt.UserRole, name)
            item.setToolTip(name)
            self._jobs.addItem(item)
            if name == wanted:
                selected = item
        if selected is not None:
            self._jobs.setCurrentItem(selected)
        else:
            self._jobs.setCurrentRow(-1)
            self._job_name = None
            self._view_stage = None
        self._jobs.blockSignals(False)
        self._render_job()

    def set_job(self, name: str | None) -> None:
        self._job_name = name
        self._view_stage = None
        self.refresh()

    def _job_changed(self, current, _previous) -> None:
        self._job_name = (current.data(QtCore.Qt.UserRole)
                          if current is not None else None)
        self._view_stage = None
        self._render_job()

    def _job(self) -> Job | None:
        if not self._job_name:
            return None
        path = self._workspace / "jobs" / self._job_name
        return Job(path) if path.is_dir() else None

    # -- rendering ---------------------------------------------------

    def _render_job(self) -> None:
        job = self._job()
        self._render_parts(job)
        if job is None:
            self._set_empty(
                "No job chosen",
                "Nothing is selected yet. Choose a scene job on the left.",
                "Choose a scene job to begin.")
            return
        desc = job.load_description()
        if not statue_mod.is_statue_description(desc):
            for index, info in enumerate(statue_mod.STAGES, start=1):
                button = self._stage_buttons[info["id"]]
                button.setText(f"{index}  {info['name']}\nLocked")
                button.setEnabled(False)
                button.setChecked(False)
            self._image_path = None
            self._image.setPixmap(QtGui.QPixmap())
            self._image.setText(
                "Statue stages are not on for this job yet.\n"
                "Assign its parts in Part stages.")
            self._stage_title.setText(str(desc.get("name") or job.dir.name))
            self._judge.setText(
                "Choose which parts are anatomy, detail, and effects. "
                "Saving sends the description through approval again.")
            self._stage_status.setText(f"Job state: {job.state.replace('_', ' ')}")
            self._checks.setText("")
            self._clear_live_work(
                "Save statue stages before live work can run.")
            self._primary_kind = "parts"
            self._primary_btn.setText("Open Part stages")
            self._primary_btn.setEnabled(job.state != "filed")
            self._redo_btn.setVisible(False)
            self._status.setText("Assign the parts, then save statue stages.")
            return
        try:
            state = statue_mod.load_state(job)
        except Exception as exc:
            self._set_empty("Stage record needs attention", str(exc), str(exc))
            return
        current = statue_mod.current_stage(state)
        if self._view_stage not in statue_mod.STAGE_IDS:
            self._view_stage = current or "presentation"
        # A locked stage is never the open page. Kept stages can be
        # viewed and redone; the current stage is the only buildable one.
        if (statue_mod.display_status(state, self._view_stage)
                in ("locked", "stale_locked")):
            self._view_stage = current or "presentation"
        for index, info in enumerate(statue_mod.STAGES, start=1):
            stage = info["id"]
            status = statue_mod.display_status(state, stage)
            button = self._stage_buttons[stage]
            button.setText(
                f"{index}  {info['name']}\n{_STATUS_TEXT.get(status, status)}")
            button.setEnabled(status not in ("locked", "stale_locked"))
            button.setChecked(stage == self._view_stage)
        self._render_stage(job, desc, state, self._view_stage)

    def _set_empty(self, title: str, judge: str, status: str) -> None:
        for index, info in enumerate(statue_mod.STAGES, start=1):
            button = self._stage_buttons[info["id"]]
            button.setText(f"{index}  {info['name']}\nLocked")
            button.setEnabled(False)
            button.setChecked(False)
        self._image_path = None
        self._image.setPixmap(QtGui.QPixmap())
        self._image.setText("Its stage render will appear here.")
        self._stage_title.setText(title)
        self._judge.setText(judge)
        self._stage_status.setText("")
        self._checks.setText("")
        self._clear_live_work("No live work yet.")
        self._primary_kind = "none"
        self._primary_btn.setText("Choose a job")
        self._primary_btn.setEnabled(False)
        self._redo_btn.setVisible(False)
        self._status.setText(status)
        self._save_parts_btn.setEnabled(False)
        self._off_btn.setEnabled(False)

    def _render_stage(self, job, desc, state, stage: str) -> None:
        info = statue_mod.stage_info(stage)
        row = state["stages"][stage]
        status = statue_mod.display_status(state, stage)
        attempt = (statue_mod.kept_attempt(state, stage)
                   if status == "kept"
                   else statue_mod.latest_attempt(state, stage))
        self._stage_title.setText(
            f"{info['name']}  -  {_STATUS_TEXT.get(status, status)}")
        self._judge.setText(info["judge"])
        bits = [f"Job: {desc.get('name') or job.dir.name}",
                f"Job state: {job.state.replace('_', ' ')}"]
        if attempt:
            bits.append(f"Attempt {attempt.get('number')}")
            if attempt.get("parts") is not None:
                bits.append(f"{len(attempt['parts'])} stage parts")
        if row.get("error"):
            bits.append(str(row["error"]))
        self._stage_status.setText("\n".join(bits))

        checks_text = ""
        if attempt:
            checks = attempt.get("machine_checks") or {}
            if checks:
                checks_text = ("Machine checks passed."
                               if checks.get("ok")
                               else "Machine checks need attention.")
            critique = attempt.get("critique") or {}
            if critique.get("note"):
                checks_text += f"\nCritic: {critique['note']}"
        self._checks.setText(checks_text)

        snapshot = attempt.get("snapshot") if attempt else None
        path = job.dir / snapshot if snapshot else None
        self._image_path = path if path is not None and path.exists() else None
        if self._image_path is not None:
            if not self._fit_image():
                self._image.setText(
                    f"The saved render cannot be read: {self._image_path}")
        else:
            self._image.setPixmap(QtGui.QPixmap())
            self._image.setText(
                f"No {info['name']} render yet.\n"
                "Build this stage and the snapshot will appear here.")

        self._sync_live_work(job, desc, stage, attempt, force=True)
        self._redo_btn.setVisible(False)
        self._primary_btn.setEnabled(True)
        if job.state == "filed":
            self._primary_kind = "library"
            self._primary_btn.setText("Open Library")
            self._status.setText(
                "Filed in the Library with every kept stage snapshot.")
        elif job.state == "awaiting_approval":
            self._primary_kind = "approve"
            self._primary_btn.setText("Approve description")
            self._status.setText(
                "The description changed. Approve it before building a stage.")
        elif job.state in ("building", "checking") or self._run_id:
            self._primary_kind = "none"
            self._primary_btn.setText("Stage building")
            self._primary_btn.setEnabled(False)
            self._status.setText(
                "Live work is in the viewport. Parts appear only after "
                "the backend confirms them.")
        elif status == "awaiting_verdict":
            self._primary_kind = "keep"
            self._primary_btn.setText(
                "Keep and file in Library" if stage == "presentation"
                else f"Keep {info['name']}")
            self._redo_btn.setText(f"Redo {info['name']}")
            self._redo_btn.setVisible(True)
            self._status.setText(
                "Judge this render. Keep unlocks what comes next; "
                "Redo saves this attempt and opens a new one.")
        elif status == "kept":
            current = statue_mod.current_stage(state)
            self._primary_kind = "current"
            self._primary_btn.setText(
                f"Go to {statue_mod.stage_info(current)['name']}"
                if current else "Open Library")
            self._redo_btn.setText(f"Redo {info['name']}")
            self._redo_btn.setVisible(True)
            self._status.setText(
                "This stage is kept. Redoing it keeps every old render "
                "and marks later stages stale.")
        else:
            self._primary_kind = "build"
            self._primary_btn.setText(
                f"Build {info['name']} again"
                if status in ("stale", "error") else f"Build {info['name']}")
            self._status.setText(
                row.get("error") or
                f"{info['name']} is the one open stage.")

    # -- live work ---------------------------------------------------

    def _clear_live_work(self, message: str) -> None:
        self._live_scene_key = None
        self._live_event_stamp = None
        self._live_events = []
        self._live_state = None
        self._live_attempt_key = None
        self._live_auto_key = None
        self._live_active_ids = ()
        self._live_sculpt_cache.clear()
        self._viewport.set_scene(None)
        self._viewport.set_live_work(set(), [])
        self._activity.clear()
        self._activity_summary.setText(message)

    def _live_scene(self, job, desc, stage: str, attempt) -> None:
        if attempt:
            folder = job.dir / str(attempt.get("folder") or "")
            path = folder / "stage-description.json"
            key = ("attempt", job.dir.name, stage,
                   attempt.get("number"), str(path))
            stage_desc = None
            if path.exists():
                try:
                    stage_desc = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    stage_desc = None
        else:
            key = ("planned", job.dir.name, stage,
                   statue_mod.description_hash(desc))
            stage_desc = None
        if key == self._live_scene_key:
            return
        if stage_desc is None:
            try:
                stage_desc = statue_mod.stage_description(desc, stage)
            except Exception:
                stage_desc = None
        self._live_scene_key = key
        self._viewport.set_scene(stage_desc)
        self._viewport.set_live_work(set(), [])

    def _sync_live_work(self, job, desc, stage: str, attempt,
                        force: bool = False) -> None:
        self._live_scene(job, desc, stage, attempt)
        attempt_key = (job.dir.name, stage,
                       attempt.get("number") if attempt else None)
        if attempt_key != self._live_attempt_key:
            self._live_attempt_key = attempt_key
            self._live_event_stamp = None
            self._live_events = []
            self._live_state = None
            self._live_active_ids = ()
            self._live_sculpt_cache.clear()
            self._viewport.set_live_sculpt_meshes({})
        if not attempt:
            self._live_state = None
            self._viewport.set_live_sculpt_meshes({})
            self._viewport.set_live_work(set(), [])
            self._activity.clear()
            self._activity_summary.setText(
                "No live work yet. Build this stage and each real task "
                "will appear here as it runs.")
            auto_key = (attempt_key, "planned")
            if auto_key != self._live_auto_key:
                self._live_auto_key = auto_key
                self._view_tabs.setCurrentIndex(0)
            return

        event_rel = attempt.get("events") or str(
            Path(str(attempt.get("folder") or "")) / live_work.EVENT_FILE)
        event_path = job.dir / event_rel
        try:
            stat = event_path.stat()
            stamp = (str(event_path), stat.st_mtime_ns, stat.st_size)
        except OSError:
            stamp = (str(event_path), None, None)
        changed = force or stamp != self._live_event_stamp
        if changed:
            self._live_event_stamp = stamp
            self._live_events = live_work.read_events(event_path)
            self._live_state = (live_work.reconstruct(self._live_events)
                                if self._live_events else None)
            if self._live_state is None:
                self._viewport.set_live_sculpt_meshes({})
                self._viewport.set_live_work(set(), [])
                self._activity.clear()
                self._activity_summary.setText(
                    "This older attempt has no live event record. Its "
                    "saved final render is still in Final render.")
            else:
                self._viewport.set_live_work(
                    set(self._live_state["built_parts"]),
                    self._live_state["markers"])
                self._render_activity()
        if self._live_state is not None and (
                changed or self._live_sculpt_cache.problems):
            # Workers land a stroke before reporting it done, so an
            # event change is the normal signal.  Missing or damaged
            # clay is retried on later polls; unchanged work does
            # not stat every artifact twenty times a second.
            attempt_dir = job.dir / str(attempt.get("folder") or "")
            self._viewport.set_live_sculpt_meshes(
                self._live_sculpt_cache.meshes(
                    attempt_dir, self._live_state))
        self._update_activity_summary()

        snapshot = attempt.get("snapshot")
        finished = bool(snapshot and (job.dir / snapshot).exists()
                        and attempt.get("status") in
                        ("awaiting_verdict", "kept"))
        auto_key = (attempt_key, "finished" if finished else "live")
        if auto_key != self._live_auto_key:
            self._live_auto_key = auto_key
            self._view_tabs.setCurrentIndex(1 if finished else 0)

    def _render_activity(self) -> None:
        state = self._live_state or {}
        self._activity.clear()
        labels = {"queued": "Queued", "active": "Working",
                  "done": "Done", "failed": "Failed",
                  "cancelled": "Cancelled", "skipped": "Skipped"}
        terminal = state.get("stage_status") in (
            "completed", "failed", "cancelled")
        active_item = None
        # One main coordinator, then each setting that has work,
        # then its workers. Nothing else to learn or control.
        settings = state.get("settings") or []
        if settings:
            counts = state.get("counts", {})
            main = QtWidgets.QListWidgetItem(
                f"Main coordinator  {counts.get('done', 0)} done, "
                f"{counts.get('active', 0)} working, "
                f"{counts.get('queued', 0)} queued")
            font = main.font(); font.setBold(True); main.setFont(font)
            self._activity.addItem(main)
        for setting in settings:
            counts = setting.get("counts", {})
            header = QtWidgets.QListWidgetItem(
                f"  {setting['label']} coordinator  "
                f"{len(setting['workers'])} worker"
                f"{'s' if len(setting['workers']) != 1 else ''}, "
                f"{counts.get('done', 0)} done, "
                f"{counts.get('active', 0)} working")
            header.setForeground(QtGui.QBrush(
                QtGui.QColor(setting["color"])))
            font = header.font(); font.setBold(True); header.setFont(font)
            self._activity.addItem(header)
            for worker in setting["workers"]:
                lane = worker["lane"]
                item = QtWidgets.QListWidgetItem(f"    {worker['label']}")
                item.setForeground(QtGui.QBrush(
                    QtGui.QColor(worker["color"])))
                font = item.font(); font.setBold(True); item.setFont(font)
                self._activity.addItem(item)
                for task in worker["tasks"]:
                    status = task["status"]
                    word = ("Stopped" if terminal and status == "active"
                            else labels.get(status, status))
                    text = f"      ● {word}  {task['label']}"
                    if status == "active" and task.get("phase"):
                        text += f" ({task['phase']})"
                    item = QtWidgets.QListWidgetItem(text)
                    item.setToolTip(task.get("detail") or text)
                    if status == "active" and not terminal:
                        item.setForeground(QtGui.QBrush(
                            QtGui.QColor(live_work.lane_color(lane))))
                        font = item.font(); font.setBold(True)
                        item.setFont(font)
                        active_item = active_item or item
                    elif status in ("failed", "cancelled"):
                        item.setForeground(QtGui.QBrush(
                            QtGui.QColor("#ff8a7a")))
                    self._activity.addItem(item)
        if settings:
            # Every Blender domain has a lead. Only the ones with
            # work are loud above; the rest are one quiet line, so
            # nothing here claims a worker that does not exist.
            from . import blender_domains
            working = {row["coordinator"] for row in settings}
            idle = [row["label"] for row in
                    blender_domains.COORDINATORS
                    if row["key"] not in working]
            if idle:
                item = QtWidgets.QListWidgetItem(
                    "  Leads with no work in this job: "
                    + ", ".join(idle))
                item.setForeground(QtGui.QBrush(
                    QtGui.QColor("#8a8f98")))
                self._activity.addItem(item)
        active_ids = tuple(row["id"] for row in state.get("active", []))
        if active_item is not None and active_ids != self._live_active_ids:
            self._activity.scrollToItem(
                active_item, QtWidgets.QAbstractItemView.PositionAtCenter)
        self._live_active_ids = active_ids

    def _update_activity_summary(self) -> None:
        state = self._live_state
        if not state:
            return
        counts = state["counts"]
        text = (f"{counts['done']} done, {counts['active']} working, "
                f"{counts['queued']} queued, {counts['failed']} failed.")
        active = state.get("active") or []
        if len(active) > 2:
            # The important number stays up front and the window
            # still fits: every worker is named in Activity below,
            # so the summary does not repeat nine long lines.
            text += (f"\n{len(active)} tasks at work now. "
                     "Every worker is named below.")
        elif active:
            lines = []
            for task in active:
                started = task.get("started_time")
                elapsed = (max(0.0, time.time() - float(started))
                           if started else 0.0)
                lines.append(
                    f"{live_work.lane_label(task['lane'])}: "
                    f"{task['label']} ({elapsed:.1f} s)")
            text += "\n" + "; ".join(lines) + "."
        elif state.get("stage_status") == "running":
            text += "\nWaiting for the next backend task."
        elif state.get("stage_detail"):
            text += f"\n{state['stage_detail']}"
        if self._live_sculpt_cache.problems:
            text += ("\nSome finished sculpting could not be shown "
                     "live because its worker file is missing or "
                     "damaged.")
        if self._activity_summary.text() != text:
            self._activity_summary.setText(text)

    def _poll_live_work(self) -> None:
        job = self._job()
        if job is None or not self._view_stage:
            return
        running_record = bool(
            self._live_state
            and self._live_state.get("stage_status") == "running")
        if (not self._run_id and not running_record
                and job.state not in ("building", "checking")):
            return
        try:
            desc = job.load_description()
            if not statue_mod.is_statue_description(desc):
                return
            state = statue_mod.load_state(job)
        except Exception:
            return
        stage = self._view_stage
        if statue_mod.display_status(state, stage) in (
                "locked", "stale_locked"):
            return
        status = statue_mod.display_status(state, stage)
        attempt = (statue_mod.kept_attempt(state, stage)
                   if status == "kept"
                   else statue_mod.latest_attempt(state, stage))
        signature = (job.state, stage, status,
                     attempt.get("number") if attempt else None,
                     attempt.get("status") if attempt else None)
        if signature != self._live_poll_signature:
            self._live_poll_signature = signature
            self._render_job()
            return
        self._sync_live_work(job, desc, stage, attempt)


    def _render_parts(self, job) -> None:
        self._assignment_combos.clear()
        self._parts.setRowCount(0)
        if job is None:
            self._save_parts_btn.setEnabled(False)
            self._off_btn.setEnabled(False)
            return
        desc = job.load_description()
        parts = desc.get("parts", []) or []
        self._parts.setRowCount(len(parts))
        for row, part in enumerate(parts):
            label = QtWidgets.QTableWidgetItem(
                f"{part.get('id')}  ({part.get('type')}, "
                f"{part.get('shape', 'box')})")
            self._parts.setItem(row, 0, label)
            combo = QtWidgets.QComboBox()
            combo.addItem("Anatomy", "anatomy")
            combo.addItem("Detail", "detail")
            combo.addItem("Effects", "effects")
            combo.setCurrentIndex(
                combo.findData(statue_mod.part_stage(part)))
            combo.setEnabled(job.state not in ("filed", "building", "checking"))
            self._parts.setCellWidget(row, 1, combo)
            self._assignment_combos[str(part.get("id"))] = combo
            self._parts.setRowHeight(row, 34)
        editable = job.state not in ("filed", "building", "checking")
        self._save_parts_btn.setEnabled(editable)
        self._off_btn.setEnabled(
            editable and statue_mod.is_statue_description(desc))

    def _show_stage(self, stage: str) -> None:
        self._view_stage = stage
        self._render_job()

    # -- actions -----------------------------------------------------

    def _action(self, action: str, payload: dict):
        result = self._bench.do_action(action, payload)
        if result is None:
            self._status.setText(
                "That did not finish. The Jobs window log has the plain reason.")
        return result

    def _primary_action(self) -> None:
        job = self._job()
        if self._primary_kind == "parts":
            self._tabs.setCurrentIndex(1)
            return
        if self._primary_kind == "library":
            self._bench._open_window("library")
            return
        if job is None or not self._view_stage:
            return
        if self._primary_kind == "approve":
            if self._action("approve", {"job": job.dir.name}) is not None:
                self.refresh()
            return
        if self._primary_kind == "current":
            state = statue_mod.load_state(job)
            current = statue_mod.current_stage(state)
            if current:
                self._view_stage = current
                self._render_job()
            else:
                self._bench._open_window("library")
            return
        if self._primary_kind == "keep":
            stage = self._view_stage
            result = self._action(
                "statue-keep", {"job": job.dir.name, "stage": stage})
            if result is not None:
                self._view_stage = None
                self.refresh()
                if result.get("detail"):
                    self._status.setText(str(result["detail"]))
            return
        if self._primary_kind == "build":
            result = self._action(
                "statue-build",
                {"job": job.dir.name, "stage": self._view_stage})
            if result is not None and result.get("run"):
                self._run_id = str(result["run"])
                self._progress_label.setText(
                    result.get("detail") or "Stage building in Blender...")
                self._progress.setVisible(True)
                self._progress.setRange(0, 0)
                self._cancel_btn.setVisible(True)
                self._render_job()

    def _redo_action(self) -> None:
        job = self._job()
        if job is None or not self._view_stage:
            return
        result = self._action(
            "statue-redo", {"job": job.dir.name, "stage": self._view_stage})
        if result is not None:
            self._render_job()
            if result.get("detail"):
                self._status.setText(str(result["detail"]))

    def _save_parts(self) -> None:
        job = self._job()
        if job is None:
            return
        assignments = {
            part_id: combo.currentData()
            for part_id, combo in self._assignment_combos.items()
        }
        result = self._action("statue-setup", {
            "job": job.dir.name, "enabled": True,
            "assignments": assignments})
        if result is not None:
            self._view_stage = None
            self._tabs.setCurrentIndex(0)
            self.refresh()
            if result.get("detail"):
                self._status.setText(str(result["detail"]))

    def _turn_off(self) -> None:
        job = self._job()
        if job is None:
            return
        result = self._action("statue-setup", {
            "job": job.dir.name, "enabled": False, "assignments": {}})
        if result is not None:
            self._view_stage = None
            self.refresh()

    def _cancel_run(self) -> None:
        if self._run_id:
            bench_mod.cancel_run(self._run_id)
            self._progress_label.setText("Cancelling this stage...")

    def _poll_run(self) -> None:
        if not self._run_id:
            return
        run = next((r for r in bench_mod._runs()
                    if r.get("id") == self._run_id), None)
        if run is None:
            return
        if run.get("status") in ("running", "queued", "cancelling"):
            self._progress_label.setText(
                run.get("progress_text") or run.get("detail")
                or "Stage building in Blender...")
            if run.get("progress") is not None:
                self._progress.setRange(0, 100)
                self._progress.setValue(int(run["progress"] * 100))
            else:
                self._progress.setRange(0, 0)
            return
        self._run_id = None
        self._progress.setVisible(False)
        self._cancel_btn.setVisible(False)
        self._progress_label.setText("")
        self.refresh()
        if run.get("status") == "error":
            self._status.setText(str(run.get("detail") or "The stage did not build."))
        elif run.get("status") == "cancelled":
            self._status.setText("Stage cancelled. The open stage can be built again.")
        elif run.get("detail"):
            self._status.setText(str(run["detail"]))

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt naming
        super().resizeEvent(event)
        # Refit the judged render after the window settles. The state
        # itself is not changed by a resize.
        QtCore.QTimer.singleShot(0, self._fit_image)

    def _fit_image(self) -> bool:
        if self._image_path is None or not self._image_path.exists():
            return False
        pixmap = QtGui.QPixmap(str(self._image_path))
        if pixmap.isNull():
            self._image.setPixmap(QtGui.QPixmap())
            return False
        self._image.setText("")
        self._image.setPixmap(pixmap.scaled(
            self._image.size(), QtCore.Qt.KeepAspectRatio,
            QtCore.Qt.SmoothTransformation))
        return True
