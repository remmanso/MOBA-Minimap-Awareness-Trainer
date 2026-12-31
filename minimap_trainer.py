# Copyright (c) 2022 Eyeware Tech SA. All rights reserved.
#
# Licensed under the MIT License. See LICENSE file for license information.


# User interface
from PySide6 import QtWidgets, QtCore, QtGui, QtMultimedia
from overlay import MinimapSetupOverlay, MinimapHighlightOverlay
from audio_output_selector import AudioOutputSelector
from screen_coordinates import native_to_logical
from toast import Toast
from game_watcher import GameWatcher
from report_window import ReportWindow, PERSONAL_BEST_MARK, comparison_color
from sessions import METRICS, MISSED, VALID, Session, SessionRecorder, SessionStore, compare, open_session_store
from settings import (
    ALARM_TIMEOUT_SECONDS_RANGE,
    GAME_START_DELAY_SECONDS_RANGE,
    GAZE_TOLERANCE_PERCENT_RANGE,
    MIN_GLANCE_SECONDS_RANGE,
    VALID_SOUND_COOLDOWN_SECONDS_RANGE,
    VOLUME_PERCENT_RANGE,
    Settings,
    load_settings,
    save_settings,
)

# Import Eyeware Beam's SDK
from eyeware import beam_eye_tracker

# Built-in libs
import math
import sys
import os
import sqlite3
from enum import Enum
from typing import Any, Callable, List, NoReturn, Optional

MAIN_PATH = os.path.abspath(os.path.dirname(__file__))
SETTINGS_PATH = os.path.join(MAIN_PATH, "settings.json")
SESSIONS_PATH = os.path.join(MAIN_PATH, "sessions.db")

# The trainer runs only while one of these games runs. A game selector is on the roadmap
TRACKED_GAMES = ("League of Legends.exe",)

# Beam takes about 30 seconds to start tracking after a launch request
TRACKER_START_TIMEOUT_MS = 120_000
# Beam sends data even when it cannot see the user, so a silence this long means it stopped responding
TRACKER_SILENCE_TIMEOUT_MS = 3_000


class TrainerState(Enum):
    IDLE = "idle"
    # Start was pressed while the eye tracker was not running: the trainer starts once it connects
    WAITING_FOR_TRACKER = "waiting for tracker"
    # Started, but paused while no tracked game runs
    WAITING_FOR_GAME = "waiting for game"
    # Started and in a game, but paused until the delay for the loading screen is over
    WAITING_FOR_GAME_START = "waiting for game start"
    RUNNING = "running"


class MainWindow(QtWidgets.QMainWindow):
    # UI
    _capture_minimap_button: QtWidgets.QPushButton
    _start_stop_button: QtWidgets.QPushButton
    _alarm_time_input: QtWidgets.QDoubleSpinBox
    _min_glance_input: QtWidgets.QDoubleSpinBox
    _minimap_tolerance_spinbox: QtWidgets.QDoubleSpinBox
    _minimap_setup_overlay: MinimapSetupOverlay
    _minimap_highlight_overlay: MinimapHighlightOverlay
    _volume_slider: QtWidgets.QSlider
    _audio_output_selector: AudioOutputSelector
    _connected_label: QtWidgets.QLabel
    _session_label: QtWidgets.QLabel
    _report_button: QtWidgets.QPushButton
    _report_window: ReportWindow
    _report_window_placed: bool = False
    _toast: Toast
    _tracker_alert: QtWidgets.QMessageBox
    _show_alarm_overlay_check: QtWidgets.QCheckBox
    _valid_sound_check: QtWidgets.QCheckBox
    _valid_sound_cooldown_input: QtWidgets.QDoubleSpinBox
    _game_start_delay_input: QtWidgets.QSpinBox
    # Alarm and audio feedback
    _alarm_timer: QtCore.QTimer
    # The alarm came due during a glance still too short to count: it goes off if the glance ends too early
    _alarm_pending: bool = False
    _media_player: QtMultimedia.QMediaPlayer
    _audio_output: QtMultimedia.QAudioOutput
    # A short WAV sound effect starts with less delay than a media player
    _valid_sound: QtMultimedia.QSoundEffect
    _valid_sound_clock: QtCore.QElapsedTimer
    # Eye tracking
    _tracker: beam_eye_tracker.API
    _create_tracker: Callable[[], beam_eye_tracker.API]
    _tracker_polling: QtCore.QTimer
    _last_tracking_update: beam_eye_tracker.Timestamp
    _gaze_on_minimap: bool = False
    # Time since the gaze reached the minimap, and whether that was long enough to count as a glance
    _glance_clock: QtCore.QElapsedTimer
    _glance_counted: bool = False
    # None until the first poll, so that the first status is always shown
    _reception_status: Optional[beam_eye_tracker.TrackingDataReceptionStatus] = None
    # Time since the tracker last sent data, to notice when it stops responding
    _last_data_clock: QtCore.QElapsedTimer
    # A second launch request while Beam starts makes it slower, so they are spaced by the start timeout
    _launch_request_clock: QtCore.QElapsedTimer
    _tracker_start_timeout: QtCore.QTimer
    _tracker_wait_ticker: QtCore.QTimer
    # Games and their sessions
    _game_watcher: GameWatcher
    # Time since the current game was detected
    _game_clock: QtCore.QElapsedTimer
    _game_start_delay_ticker: QtCore.QTimer
    _session_store: SessionStore
    _session_recorder: SessionRecorder
    # Every recorded session, oldest first, reloaded when a game ends
    _sessions: List[Session]
    _session_label_timer: QtCore.QTimer
    # Settings, saved shortly after each change
    _settings: Settings
    _settings_path: str
    _save_settings_timer: QtCore.QTimer

    # Main state
    _state: TrainerState = TrainerState.IDLE

    def __init__(
        self,
        settings: Settings,
        settings_path: str,
        tracker: beam_eye_tracker.API,
        create_tracker: Callable[[], beam_eye_tracker.API],
        session_store: SessionStore,
    ) -> None:
        """
        create_tracker makes a new connection to replace the tracker before asking Beam to start
        """
        super().__init__()
        self.setWindowTitle("Minimap trainer")

        self._init_user_interface(settings)
        self._init_minimap_alarm()
        self._init_eye_tracking(tracker, create_tracker)
        self._init_settings_saving(settings, settings_path)
        self._init_sessions(session_store)

    def _init_user_interface(self, settings: Settings) -> None:
        """
        Creates the related widget and user interface
        """
        main_frame: QtWidgets.QFrame() = QtWidgets.QFrame(self)
        self._capture_minimap_button: QtWidgets.QPushButton = QtWidgets.QPushButton("Set minimap location", self)
        self._capture_minimap_button.clicked.connect(self._onMinimapSetupOverlayClicked)

        self._start_stop_button = QtWidgets.QPushButton("Start", self)
        self._start_stop_button.clicked.connect(self._onStartStopClicked)

        self._minimap_setup_overlay = MinimapSetupOverlay(
            settings.minimap_size_as_screen_width_ratio, settings.minimap_region, self
        )
        self._minimap_highlight_overlay = MinimapHighlightOverlay(self)

        self._connected_label = QtWidgets.QLabel()
        self._session_label = QtWidgets.QLabel()
        self._session_label.setTextFormat(QtCore.Qt.RichText)
        self._report_button = QtWidgets.QPushButton("Report", self)
        self._report_button.clicked.connect(self._showReport)

        minimap_settings_box: QtWidgets.QGroupBox = QtWidgets.QGroupBox("Minimap settings", self)
        self._minimap_tolerance_spinbox = QtWidgets.QDoubleSpinBox(minimap_settings_box)
        self._minimap_tolerance_spinbox.setRange(*GAZE_TOLERANCE_PERCENT_RANGE)
        self._minimap_tolerance_spinbox.setValue(settings.gaze_tolerance_percent)
        self._minimap_tolerance_spinbox.valueChanged.connect(self._onGazeToleranceChanged)
        self._minimap_setup_overlay.setGazeTolerance(self._minimap_tolerance_spinbox.value())
        minimap_settings_layout: QtWidgets.QGridLayout = QtWidgets.QGridLayout()
        minimap_settings_layout.addWidget(QtWidgets.QLabel("Gaze tolerance (%)", minimap_settings_box), 0, 0)
        minimap_settings_layout.addWidget(self._minimap_tolerance_spinbox, 0, 1)
        minimap_settings_layout.addWidget(self._capture_minimap_button, 1, 0, 1, 2)
        minimap_settings_box.setLayout(minimap_settings_layout)

        time_box: QtWidgets.QGroupBox = QtWidgets.QGroupBox("Trainer settings", self)
        self._volume_slider = QtWidgets.QSlider(QtCore.Qt.Horizontal, time_box)
        self._volume_slider.setRange(*VOLUME_PERCENT_RANGE)
        self._volume_slider.setValue(settings.volume_percent)
        self._volume_slider.valueChanged.connect(self._onVolumeChanged)

        self._audio_output_selector = AudioOutputSelector(settings.audio_output, time_box)
        self._audio_output_selector.deviceSelected.connect(self._onAudioOutputSelected)

        self._alarm_time_input = QtWidgets.QDoubleSpinBox(time_box)
        self._alarm_time_input.setRange(*ALARM_TIMEOUT_SECONDS_RANGE)
        self._alarm_time_input.setSingleStep(0.1)
        self._alarm_time_input.setValue(settings.alarm_timeout_seconds)
        self._alarm_time_input.valueChanged.connect(self._onAlarmTimeoutChanged)

        self._min_glance_input = QtWidgets.QDoubleSpinBox(time_box)
        self._min_glance_input.setRange(*MIN_GLANCE_SECONDS_RANGE)
        self._min_glance_input.setSingleStep(0.05)
        self._min_glance_input.setValue(settings.min_glance_seconds)
        self._min_glance_input.setToolTip(
            "Shorter glances do not count: they neither stop the alarm nor restart its countdown"
        )

        self._show_alarm_overlay_check = QtWidgets.QCheckBox("Visual alarm", time_box)
        self._show_alarm_overlay_check.setChecked(settings.visual_alarm_enabled)
        self._show_alarm_overlay_check.toggled.connect(self._onVisualAlarmToggled)

        self._valid_sound_check = QtWidgets.QCheckBox("Play valid sound on glance", time_box)
        self._valid_sound_check.setChecked(settings.valid_sound_enabled)
        self._valid_sound_cooldown_input = QtWidgets.QDoubleSpinBox(time_box)
        self._valid_sound_cooldown_input.setRange(*VALID_SOUND_COOLDOWN_SECONDS_RANGE)
        self._valid_sound_cooldown_input.setSingleStep(0.1)
        self._valid_sound_cooldown_input.setValue(settings.valid_sound_cooldown_seconds)
        self._valid_sound_cooldown_input.setToolTip("Shortest time between two valid sounds")
        self._valid_sound_cooldown_input.setEnabled(settings.valid_sound_enabled)
        self._valid_sound_check.toggled.connect(self._valid_sound_cooldown_input.setEnabled)

        self._game_start_delay_input = QtWidgets.QSpinBox(time_box)
        self._game_start_delay_input.setRange(*GAME_START_DELAY_SECONDS_RANGE)
        # Typing "90" must not apply a delay of 9 seconds on the way
        self._game_start_delay_input.setKeyboardTracking(False)
        self._game_start_delay_input.setValue(settings.game_start_delay_seconds)
        self._game_start_delay_input.setToolTip(
            "Time between the launch of the game and the start of the tracking, to skip the loading screen"
        )
        self._game_start_delay_input.valueChanged.connect(self._updateGameStartDelay)

        time_layout: QtWidgets.QGridLayout = QtWidgets.QGridLayout()
        time_layout.addWidget(QtWidgets.QLabel("Alarm timeout (seconds) ", time_box), 0, 0)
        time_layout.addWidget(self._alarm_time_input, 0, 1)
        time_layout.addWidget(QtWidgets.QLabel("Minimum glance duration (seconds)", time_box), 1, 0)
        time_layout.addWidget(self._min_glance_input, 1, 1)
        time_layout.addWidget(QtWidgets.QLabel("Volume", time_box), 2, 0)
        time_layout.addWidget(self._volume_slider, 2, 1)
        time_layout.addWidget(QtWidgets.QLabel("Audio output", time_box), 3, 0)
        time_layout.addWidget(self._audio_output_selector, 3, 1)
        time_layout.addWidget(self._show_alarm_overlay_check, 4, 0)
        time_layout.addWidget(self._valid_sound_check, 4, 1)
        time_layout.addWidget(QtWidgets.QLabel("Valid sound cooldown (seconds)", time_box), 5, 0)
        time_layout.addWidget(self._valid_sound_cooldown_input, 5, 1)
        time_layout.addWidget(QtWidgets.QLabel("Game start delay (seconds)", time_box), 6, 0)
        time_layout.addWidget(self._game_start_delay_input, 6, 1)
        time_box.setLayout(time_layout)

        main_layout: QtWidgets.QVBoxLayout = QtWidgets.QVBoxLayout()
        main_layout.addWidget(minimap_settings_box)
        main_layout.addWidget(time_box)
        buttons_layout: QtWidgets.QHBoxLayout = QtWidgets.QHBoxLayout()
        buttons_layout.addWidget(self._start_stop_button, 1)
        buttons_layout.addWidget(self._report_button)
        main_layout.addLayout(buttons_layout)
        main_layout.addWidget(self._connected_label)
        main_layout.addWidget(self._session_label)

        # The settings keep their natural size and stay centred when the window grows
        content: QtWidgets.QWidget = QtWidgets.QWidget(main_frame)
        content.setMinimumWidth(400)
        content.setLayout(main_layout)
        centering_layout: QtWidgets.QGridLayout = QtWidgets.QGridLayout()
        centering_layout.setContentsMargins(0, 0, 0, 0)
        centering_layout.addWidget(content, 0, 0, QtCore.Qt.AlignCenter)
        main_frame.setLayout(centering_layout)
        self._toast = Toast(main_frame)

        self._tracker_alert = QtWidgets.QMessageBox(
            QtWidgets.QMessageBox.Warning, "Minimap trainer", "", QtWidgets.QMessageBox.Ok, self
        )
        self._tracker_alert.setWindowModality(QtCore.Qt.NonModal)
        # Above the game, but without taking its focus: a fullscreen game would be minimized
        self._tracker_alert.setWindowFlag(QtCore.Qt.WindowStaysOnTopHint, True)
        self._tracker_alert.setAttribute(QtCore.Qt.WA_ShowWithoutActivating, True)

        self.setCentralWidget(main_frame)

    def _init_minimap_alarm(self) -> None:
        """
        Initializes the alarm logic
        """
        self._audio_output = QtMultimedia.QAudioOutput(self)
        self._media_player = QtMultimedia.QMediaPlayer(self)
        self._media_player.setAudioOutput(self._audio_output)
        self._media_player.setLoops(-1)
        self._media_player.setSource(QtCore.QUrl.fromLocalFile(os.path.join(MAIN_PATH, "alarm.mp3")))
        self._valid_sound = QtMultimedia.QSoundEffect(self)
        self._valid_sound.setSource(QtCore.QUrl.fromLocalFile(os.path.join(MAIN_PATH, "valid.wav")))
        self._valid_sound_clock = QtCore.QElapsedTimer()
        self._onVolumeChanged(self._volume_slider.value())
        selected_device = self._audio_output_selector.currentDevice()
        if selected_device is not None:
            self._onAudioOutputSelected(selected_device)

        self._alarm_timer = QtCore.QTimer(self)
        self._alarm_timer.setSingleShot(True)
        self._alarm_timer.timeout.connect(self._onAlarmTriggered)

    def _init_eye_tracking(
        self, tracker: beam_eye_tracker.API, create_tracker: Callable[[], beam_eye_tracker.API]
    ) -> None:
        """
        Starts polling Eyeware Beam's tracking API
        """
        self._tracker = tracker
        self._create_tracker = create_tracker
        self._last_tracking_update = beam_eye_tracker.NULL_DATA_TIMESTAMP()
        self._tracker_polling = QtCore.QTimer(self)
        self._tracker_polling.timeout.connect(self._updateTrackingData)
        self._tracker_polling.start(33)
        self._glance_clock = QtCore.QElapsedTimer()
        self._last_data_clock = QtCore.QElapsedTimer()
        self._launch_request_clock = QtCore.QElapsedTimer()
        self._tracker_start_timeout = QtCore.QTimer(self)
        self._tracker_start_timeout.setSingleShot(True)
        self._tracker_start_timeout.setTimerType(QtCore.Qt.PreciseTimer)
        self._tracker_start_timeout.timeout.connect(self._onTrackerStartTimeout)
        # Updates the countdown on the button
        self._tracker_wait_ticker = QtCore.QTimer(self)
        self._tracker_wait_ticker.setInterval(1000)
        self._tracker_wait_ticker.timeout.connect(self._showWaitProgress)

    def _init_settings_saving(self, settings: Settings, settings_path: str) -> None:
        """
        Saves the settings shortly after the user changes any of them
        """
        self._settings = settings
        self._settings_path = settings_path
        # Waiting for the user to pause avoids writing the file for every step of a slider drag
        self._save_settings_timer = QtCore.QTimer(self)
        self._save_settings_timer.setSingleShot(True)
        self._save_settings_timer.setInterval(500)
        self._save_settings_timer.timeout.connect(self.saveSettings)

        self._minimap_setup_overlay.regionChanged.connect(
            lambda region: self._updateSettings(minimap_region=region.getRect())
        )
        self._minimap_tolerance_spinbox.valueChanged.connect(
            lambda value: self._updateSettings(gaze_tolerance_percent=value)
        )
        self._alarm_time_input.valueChanged.connect(lambda value: self._updateSettings(alarm_timeout_seconds=value))
        self._min_glance_input.valueChanged.connect(lambda value: self._updateSettings(min_glance_seconds=value))
        self._volume_slider.valueChanged.connect(lambda value: self._updateSettings(volume_percent=value))
        self._audio_output_selector.deviceSelected.connect(
            lambda device: self._updateSettings(audio_output=device.description())
        )
        self._show_alarm_overlay_check.toggled.connect(
            lambda checked: self._updateSettings(visual_alarm_enabled=checked)
        )
        self._valid_sound_check.toggled.connect(lambda checked: self._updateSettings(valid_sound_enabled=checked))
        self._valid_sound_cooldown_input.valueChanged.connect(
            lambda value: self._updateSettings(valid_sound_cooldown_seconds=value)
        )
        self._game_start_delay_input.valueChanged.connect(
            lambda value: self._updateSettings(game_start_delay_seconds=value)
        )

    def _init_sessions(self, session_store: SessionStore) -> None:
        """
        Records each game played while the trainer runs, and pauses the trainer between games
        """
        self._session_store = session_store
        self._session_recorder = SessionRecorder(session_store)
        self._sessions = session_store.load_sessions()
        self._report_window = ReportWindow(self)
        self._report_window.geometryChanged.connect(
            lambda geometry: self._updateSettings(report_window_geometry=geometry)
        )
        # The live line changes with time, not only with events
        self._session_label_timer = QtCore.QTimer(self)
        self._session_label_timer.setInterval(1000)
        self._session_label_timer.timeout.connect(self._updateSessionLabel)
        self._session_label_timer.start()
        self._game_clock = QtCore.QElapsedTimer()
        # Updates the countdown on the button, and starts the trainer when it is over
        self._game_start_delay_ticker = QtCore.QTimer(self)
        self._game_start_delay_ticker.setInterval(1000)
        self._game_start_delay_ticker.timeout.connect(self._updateGameStartDelay)
        self._game_watcher = GameWatcher(TRACKED_GAMES, self)
        self._game_watcher.gameStarted.connect(self._onGameStarted)
        self._game_watcher.gameEnded.connect(self._onGameEnded)
        # A game that already runs is found now rather than at the first poll
        self._game_watcher.poll()
        self._updateSessionLabel()

    def _updateSettings(self, **changes: Any) -> None:
        self._settings = self._settings._replace(**changes)
        self._save_settings_timer.start()

    def saveSettings(self) -> None:
        try:
            save_settings(self._settings_path, self._settings)
        except OSError as error:
            self.statusBar().showMessage("Could not save the settings: {}".format(error.strerror), 10000)

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:
        # The game may go on, but its session ends with the app
        self._session_recorder.game_ended()
        self._session_store.close()
        if self._save_settings_timer.isActive():
            self._save_settings_timer.stop()
            self.saveSettings()
        super().closeEvent(event)

    def _updateTrackingData(self) -> None:
        """
        Fetch (periodically) tracking data, including gaze on the screen
        """
        lost = beam_eye_tracker.TrackingConfidence.LOST_TRACKING
        self._setReceptionStatus(self._tracker.get_tracking_data_reception_status())
        if self._isTrackerAvailable():
            if self._state is TrainerState.WAITING_FOR_TRACKER:
                self._setState(self._activeState())
            # A 0 ms timeout polls without blocking. The timestamp is updated in place when new data arrives
            if not self._tracker.wait_for_new_tracking_state_set(self._last_tracking_update, 0):
                if (
                    self._state is TrainerState.RUNNING
                    and self._last_data_clock.elapsed() > TRACKER_SILENCE_TIMEOUT_MS
                ):
                    self._onTrackerUnresponsive(
                        "The Beam Eye Tracker app sent no data for {} seconds.".format(
                            TRACKER_SILENCE_TIMEOUT_MS // 1000
                        )
                    )
                return
            self._last_data_clock.start()
            user_state = self._tracker.get_latest_tracking_state_set().user_state()
            user_tracked = (
                user_state.timestamp_in_seconds != beam_eye_tracker.NULL_DATA_TIMESTAMP()
                and user_state.head_pose.confidence != lost
            )
            if user_tracked:
                # Unified screen coordinates: the Windows virtual screen, in pixels
                screen_gaze = user_state.unified_screen_gaze
                if screen_gaze.confidence != lost:
                    # Converted to Qt's coordinates, which differ when the display scaling is not 100%
                    gaze_point = native_to_logical(screen_gaze.point_of_regard.x, screen_gaze.point_of_regard.y)
                    minimap_region = self._minimap_setup_overlay.getMinimapRegionWithGazeTolerance()
                    self._updateGlance(
                        gaze_point is not None
                        and minimap_region.contains(self._minimap_setup_overlay.mapFromGlobal(gaze_point))
                    )
                return
        elif self._state is TrainerState.RUNNING:
            self._onTrackerUnresponsive("The Beam Eye Tracker app is no longer connected.")
        # We restart the timer if the app is disconnected or the user is not being tracked. Otherwise, it
        # can be a bit annoying
        self._restart_timer()
        # The next glance at the minimap after tracking resumes counts as a new one
        self._gaze_on_minimap = False

    def _updateGlance(self, gaze_on_minimap: bool) -> None:
        """
        Follows a glance at the minimap, which counts once it has lasted the minimum duration
        """
        if gaze_on_minimap:
            if not self._gaze_on_minimap:
                self._glance_clock.start()
                self._glance_counted = False
            if not self._glance_counted and self._glance_clock.elapsed() >= self._min_glance_input.value() * 1000:
                self._glance_counted = True
                self._onGlance()
            if self._glance_counted:
                self._restart_timer()
        elif self._alarm_pending:
            self._triggerAlarm()
        self._gaze_on_minimap = gaze_on_minimap

    def _onMinimapSetupOverlayClicked(self) -> None:
        """
        Whether to open the overlay which allows the user to configure the minimap location
        """
        if not self._minimap_setup_overlay.isVisible():
            self._minimap_setup_overlay.showMaximized()
            self._minimap_setup_overlay.raise_()
        else:
            self._minimap_setup_overlay.hide()

    def _onStartStopClicked(self) -> None:
        """
        Starts the trainer, or launches the eye tracker first if it is not running; stops or cancels otherwise
        """
        if self._state is TrainerState.IDLE:
            self._setState(self._startedState())
        else:
            self._setState(TrainerState.IDLE)

    def _activeState(self) -> TrainerState:
        """
        The state of a started trainer with a connected eye tracker
        """
        if not self._game_watcher.runningGame():
            return TrainerState.WAITING_FOR_GAME
        return TrainerState.WAITING_FOR_GAME_START if self._gameStartDelayLeft() > 0 else TrainerState.RUNNING

    def _gameStartDelayLeft(self) -> float:
        """
        Seconds before the tracking may start in the current game, negative once the delay is over
        """
        return self._game_start_delay_input.value() - self._game_clock.elapsed() / 1000

    def _setState(self, state: TrainerState) -> None:
        previous = self._state
        self._state = state
        running = state is TrainerState.RUNNING
        self._session_recorder.set_running(running)
        # Drawing the minimap box covers the screen, so it waits until the trainer stops
        self._capture_minimap_button.setEnabled(not running)
        if state is not TrainerState.WAITING_FOR_TRACKER:
            self._tracker_start_timeout.stop()
            self._tracker_wait_ticker.stop()
            # The waiting message is no longer true
            self._toast.dismiss()
        if state is not TrainerState.WAITING_FOR_GAME_START:
            self._game_start_delay_ticker.stop()
        if running:
            self._last_data_clock.start()
            self._restart_timer()
            self._start_stop_button.setText("Stop")
            return
        self._alarm_timer.stop()
        self._alarm_pending = False
        self._media_player.stop()
        self._minimap_highlight_overlay.hide()
        if state is TrainerState.IDLE:
            self._start_stop_button.setText("Start")
        elif state is TrainerState.WAITING_FOR_GAME:
            self._start_stop_button.setText("Stop (paused until {} runs)".format(self._gameName(TRACKED_GAMES[0])))
        elif state is TrainerState.WAITING_FOR_GAME_START:
            self._game_start_delay_ticker.start()
            self._showGameStartDelay()
        elif previous is not TrainerState.WAITING_FOR_TRACKER:
            self._waitForTracker()

    def _updateGameStartDelay(self) -> None:
        """
        Starts the trainer once the delay after the launch of the game is over
        """
        if self._state is not TrainerState.WAITING_FOR_GAME_START:
            return
        if self._gameStartDelayLeft() > 0:
            self._showGameStartDelay()
        else:
            self._setState(self._startedState())

    def _showGameStartDelay(self) -> None:
        self._start_stop_button.setText("Stop (starts in {} s)".format(math.ceil(self._gameStartDelayLeft())))

    def _startedState(self) -> TrainerState:
        """
        The state of a started trainer: Beam is launched first if it is not running
        """
        return self._activeState() if self._isTrackerAvailable() else TrainerState.WAITING_FOR_TRACKER

    def _waitForTracker(self) -> None:
        if not self._launch_request_clock.isValid() or self._launch_request_clock.hasExpired(
            TRACKER_START_TIMEOUT_MS
        ):
            self._reconnectTracker()
            self._tracker.attempt_starting_the_beam_eye_tracker()
            self._launch_request_clock.start()
        self._tracker_start_timeout.start(TRACKER_START_TIMEOUT_MS)
        self._tracker_wait_ticker.start()
        self._showWaitProgress()
        self._toast.showMessage(
            "Eye tracker not available: starting the Beam app. The trainer starts once it connects.",
            self._start_stop_button,
        )

    def _reconnectTracker(self) -> None:
        """
        Replaces the connection to Beam. A connection made while Beam ran keeps Beam looking alive after it
        quits, and then the SDK never starts it again, not even from another connection of this process
        """
        # The old connection must be destroyed first: a connection made while it exists sees Beam alive too
        del self._tracker
        try:
            self._tracker = self._create_tracker()
        except RuntimeError as error:
            exit_with_error("Could not reconnect to the Beam eye tracker client:\n{}".format(error))
        self._last_tracking_update = beam_eye_tracker.NULL_DATA_TIMESTAMP()

    def _onTrackerStartTimeout(self) -> None:
        self._setState(TrainerState.IDLE)
        self._showTrackerAlert(
            "The eye tracker did not start within {} seconds, so the trainer did not start.\n\n"
            "Check that the Beam Eye Tracker app is tracking, then press Start again.".format(
                TRACKER_START_TIMEOUT_MS // 1000
            )
        )

    def _showWaitProgress(self) -> None:
        # Rounded to the nearest second, since the ticks of a coarse timer can come slightly early or late
        seconds_left = round(self._tracker_start_timeout.remainingTime() / 1000)
        self._start_stop_button.setText("Cancel (waiting for the eye tracker, {} s)".format(seconds_left))

    def _onTrackerUnresponsive(self, reason: str) -> None:
        self._setState(TrainerState.IDLE)
        self._showTrackerAlert(
            "The eye tracker stopped responding, so the trainer stopped.\n\n{}\n\n"
            "Check the Beam Eye Tracker app, then press Start again.".format(reason)
        )

    def _showTrackerAlert(self, text: str) -> None:
        """
        Shows the alert, with the system warning sound that Qt plays each time a warning box is shown
        """
        self._tracker_alert.setText(text)
        # Hidden first, so that showing it again plays the sound again
        self._tracker_alert.hide()
        self._tracker_alert.show()

    def _isTrackerAvailable(self) -> bool:
        return self._reception_status == beam_eye_tracker.TrackingDataReceptionStatus.RECEIVING_TRACKING_DATA

    def _setReceptionStatus(self, status: beam_eye_tracker.TrackingDataReceptionStatus) -> None:
        if status == self._reception_status:
            return
        self._reception_status = status
        if self._isTrackerAvailable():
            self._connected_label.setText("Connected to eye tracker...")
        elif status == beam_eye_tracker.TrackingDataReceptionStatus.ATTEMPTING_TRACKING_AUTO_START:
            self._connected_label.setText("Starting the eye tracker...")
        else:
            self._connected_label.setText("Disconnected from eye tracker...")

    def _onGazeToleranceChanged(self, value: float) -> None:
        self._minimap_setup_overlay.setGazeTolerance(value)

    def _onVolumeChanged(self, value: int) -> None:
        self._audio_output.setVolume(value/100)
        self._valid_sound.setVolume(value/100)

    def _onAudioOutputSelected(self, device: QtMultimedia.QAudioDevice) -> None:
        self._audio_output.setDevice(device)
        self._valid_sound.setAudioDevice(device)

    def _onAlarmTimeoutChanged(self, seconds: float) -> None:
        # The countdown in progress restarts with the new timeout, rather than keeping the old one
        if self._alarm_timer.isActive():
            self._alarm_timer.start(seconds * 1000)

    def _onVisualAlarmToggled(self, checked: bool) -> None:
        if not checked:
            self._minimap_highlight_overlay.hide()

    def _restart_timer(self) -> None:
        """
        Restarts the time the user has left to look at the minimap
        """
        if self._state is TrainerState.RUNNING:
            self._alarm_timer.start(self._alarm_time_input.value() * 1000)
            self._alarm_pending = False
            self._media_player.stop()
            self._minimap_highlight_overlay.hide()

    def _playValidSound(self) -> None:
        """
        Rewards a glance at the minimap, unless the last reward is more recent than the cooldown
        """
        if not (self._state is TrainerState.RUNNING and self._valid_sound_check.isChecked()):
            return
        cooldown_ms = self._valid_sound_cooldown_input.value() * 1000
        if self._valid_sound_clock.isValid() and self._valid_sound_clock.elapsed() < cooldown_ms:
            return
        self._valid_sound_clock.start()
        self._valid_sound.stop()
        self._valid_sound.play()

    def _onGlance(self) -> None:
        """
        Called when a glance at the minimap has lasted long enough to count
        """
        if self._state is TrainerState.RUNNING:
            self._session_recorder.record(VALID)
            self._updateSessionLabel()
        self._playValidSound()

    def _onGameStarted(self, game: str) -> None:
        self._game_clock.start()
        self._session_recorder.game_started(game)
        if self._state is TrainerState.WAITING_FOR_GAME:
            self._setState(self._startedState())
        self._updateSessionLabel()

    def _onGameEnded(self, game: str) -> None:
        session_id = self._session_recorder.game_ended()
        if session_id is not None:
            self._sessions = self._session_store.load_sessions()
        if self._state in (TrainerState.RUNNING, TrainerState.WAITING_FOR_GAME_START):
            self._setState(TrainerState.WAITING_FOR_GAME)
        self._updateSessionLabel()
        if session_id is not None:
            self._showReport()

    def _showReport(self) -> None:
        if not self._report_window_placed:
            self._report_window.restorePosition(self._settings.report_window_geometry, self)
            self._report_window_placed = True
        self._report_window.setSessions(self._sessions)
        self._report_window.showAndRaise()

    @staticmethod
    def _gameName(executable: str) -> str:
        return os.path.splitext(executable)[0]

    def _updateSessionLabel(self) -> None:
        """
        One line about the current game, or about the last game between games
        """
        metric = METRICS[0]
        if self._session_recorder.in_game and self._state is not TrainerState.IDLE:
            valids, missed, active_seconds = self._session_recorder.live_counts()
            text = "This game: {} glances, {} missed".format(valids, missed)
            if valids:
                text += ", {} between glances".format(metric.format(active_seconds / valids))
            self._session_label.setText(text)
            return
        if not self._sessions:
            self._session_label.setText("No game recorded yet")
            return
        comparison = compare(self._sessions, metric)[-1]
        if comparison.value is None:
            self._session_label.setText("Last game: no glance recorded")
            return
        text = "Last game: {} between glances".format(metric.format(comparison.value))
        if comparison.vs_previous is not None:
            color = comparison_color(metric, comparison.vs_previous)
            difference = "{} vs previous".format(metric.format_difference(comparison.vs_previous))
            text += ", " + (
                '<span style="color:{}">{}</span>'.format(color.name(), difference) if color else difference
            )
        if comparison.personal_best:
            text += PERSONAL_BEST_MARK
        self._session_label.setText(text)

    def _onAlarmTriggered(self) -> None:
        """
        Called when the player hasn't seen the minimap for longer than the timer
        """
        if self._gaze_on_minimap:
            # The glance in progress may still become valid, so the alarm waits for its outcome
            self._alarm_pending = True
        else:
            self._triggerAlarm()

    def _triggerAlarm(self) -> None:
        self._alarm_pending = False
        self._session_recorder.record(MISSED)
        self._updateSessionLabel()
        if self._show_alarm_overlay_check.isChecked():
            self._minimap_highlight_overlay.setGeometry(self._minimap_setup_overlay.getMinimapRegion())
            self._minimap_highlight_overlay.showAndRestart()
        self._media_player.play()


def create_tracker() -> beam_eye_tracker.API:
    """
    Connects to the Beam Eye Tracker app
    """
    # The viewport is the area where a game renders. The trainer only reads gaze in screen coordinates,
    # so it leaves the viewport empty
    viewport = beam_eye_tracker.ViewportGeometry()
    viewport.point_00 = beam_eye_tracker.Point(0, 0)
    viewport.point_11 = beam_eye_tracker.Point(0, 0)
    return beam_eye_tracker.API("Minimap trainer", viewport)


def exit_with_error(message: str) -> NoReturn:
    # The executable runs without a console, so the error must be shown in a dialog
    QtWidgets.QMessageBox.critical(None, "Minimap trainer", message)
    sys.exit(1)


if __name__ == "__main__":
    app = QtWidgets.QApplication(sys.argv)
    try:
        tracker = create_tracker()
    except RuntimeError as error:
        exit_with_error("Could not start the Beam eye tracker client:\n{}".format(error))
    settings, problems = load_settings(SETTINGS_PATH)
    try:
        session_store, sessions_problem = open_session_store(SESSIONS_PATH)
    except (OSError, sqlite3.Error) as error:
        exit_with_error("Could not open the sessions file {}:\n{}".format(SESSIONS_PATH, error))
    window = MainWindow(settings, SETTINGS_PATH, tracker, create_tracker, session_store)
    window.show()
    if problems:
        # Rewriting the file now keeps the same problems from being reported at every launch
        window.saveSettings()
        QtWidgets.QMessageBox.warning(
            window,
            "Minimap trainer",
            "Some settings in {} could not be read and were repaired:\n\n{}".format(
                SETTINGS_PATH, "\n".join(problems)
            ),
        )
    if sessions_problem:
        QtWidgets.QMessageBox.warning(window, "Minimap trainer", sessions_problem)
    sys.exit(app.exec())
