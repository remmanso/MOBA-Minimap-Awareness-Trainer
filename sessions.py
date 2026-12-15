# Copyright (c) 2022 Eyeware Tech SA. All rights reserved.
#
# Licensed under the MIT License. See LICENSE file for license information.

# Built-in libraries
import datetime
import os
import sqlite3
import statistics
import time
from typing import Callable, List, NamedTuple, Optional, Sequence, Tuple

VALID = "valid"
MISSED = "missed"
# A game where the trainer ran for less than this gives rates too noisy to compare with other games
MIN_COMPARABLE_SECONDS = 60.0


class Session(NamedTuple):
    """
    One game played while the trainer ran
    """
    id: int
    game: str
    started_at: datetime.datetime
    # Time the trainer ran during the game: the rates are computed over it
    active_seconds: float
    # Times of the events, in seconds since the game started
    valid_times: Tuple[float, ...]
    missed_times: Tuple[float, ...]
    # The app closed without ending the game's session, for example after a crash
    interrupted: bool

    @property
    def valids(self) -> int:
        return len(self.valid_times)

    @property
    def missed(self) -> int:
        return len(self.missed_times)

    @property
    def comparable(self) -> bool:
        return self.active_seconds >= MIN_COMPARABLE_SECONDS


class Metric(NamedTuple):
    title: str
    higher_is_better: bool
    # None when the session has no events to compute it from
    value: Callable[[Session], Optional[float]]
    format: Callable[[float], str]
    format_difference: Callable[[float], str]


METRICS: Tuple[Metric, ...] = (
    Metric(
        "Between glances",
        False,
        lambda session: session.active_seconds / session.valids if session.valids else None,
        lambda value: "{:.1f} s".format(value),
        lambda difference: "{:+.1f} s".format(difference),
    ),
    Metric(
        "Missed / 10 min",
        False,
        lambda session: session.missed / session.active_seconds * 600 if session.active_seconds else None,
        lambda value: "{:.1f}".format(value),
        lambda difference: "{:+.1f}".format(difference),
    ),
    Metric(
        "Valid share",
        True,
        lambda session: (
            session.valids / (session.valids + session.missed) if session.valids + session.missed else None
        ),
        lambda value: "{:.0%}".format(value),
        lambda difference: "{:+.0f} pts".format(difference * 100),
    ),
)


class Comparison(NamedTuple):
    value: Optional[float]
    # Differences with the previous comparable game and with the mean of the earlier ones: value minus theirs
    vs_previous: Optional[float]
    vs_mean: Optional[float]
    # Better than every earlier comparable game
    personal_best: bool


def improvement(metric: Metric, difference: float) -> float:
    """
    Positive when the difference is an improvement, whichever direction the metric improves in
    """
    return difference if metric.higher_is_better else -difference


def compare(sessions: Sequence[Session], metric: Metric) -> List[Comparison]:
    """
    Compares each session with the comparable sessions before it. The sessions must be oldest first
    """
    comparisons = []
    earlier: List[float] = []
    for session in sessions:
        value = metric.value(session)
        if value is None or not session.comparable:
            comparisons.append(Comparison(value, None, None, False))
            continue
        if earlier:
            best = max(earlier, key=lambda other: improvement(metric, other))
            comparisons.append(
                Comparison(
                    value,
                    value - earlier[-1],
                    value - statistics.fmean(earlier),
                    improvement(metric, value - best) > 0,
                )
            )
        else:
            comparisons.append(Comparison(value, None, None, False))
        earlier.append(value)
    return comparisons


class SessionStore:
    """
    Every recorded session, in one SQLite file: binary, so that it is not edited by mistake, and written
    as each event happens, so that a crash loses almost nothing
    """

    def __init__(self, path: str) -> None:
        """
        Raises sqlite3.DatabaseError if the file is damaged
        """
        self._connection = sqlite3.connect(path)
        try:
            self._connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS sessions (
                    id INTEGER PRIMARY KEY,
                    game TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    active_seconds REAL NOT NULL DEFAULT 0,
                    ended INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS events (
                    session_id INTEGER NOT NULL REFERENCES sessions(id),
                    kind TEXT NOT NULL CHECK (kind IN ('valid', 'missed')),
                    game_seconds REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS events_by_session ON events(session_id);
                """
            )
            # Reading every table finds damage now rather than in the middle of a game
            self._connection.execute("SELECT count(*) FROM sessions").fetchone()
            self._connection.execute("SELECT count(*) FROM events").fetchone()
        except sqlite3.DatabaseError:
            # An open connection keeps Windows from moving the damaged file aside
            self._connection.close()
            raise
        self._current_id: Optional[int] = None

    def backup(self, path: str) -> None:
        """
        Copies the sessions to another file, which is replaced
        """
        with sqlite3.connect(path) as destination:
            self._connection.backup(destination)
        destination.close()

    def start_session(self, game: str, started_at: datetime.datetime) -> int:
        with self._connection:
            cursor = self._connection.execute(
                "INSERT INTO sessions (game, started_at) VALUES (?, ?)", (game, started_at.isoformat())
            )
        self._current_id = cursor.lastrowid
        return self._current_id

    def add_event(self, session_id: int, kind: str, game_seconds: float, active_seconds: float) -> None:
        with self._connection:
            self._connection.execute(
                "INSERT INTO events (session_id, kind, game_seconds) VALUES (?, ?, ?)",
                (session_id, kind, game_seconds),
            )
            self._connection.execute(
                "UPDATE sessions SET active_seconds = ? WHERE id = ?", (active_seconds, session_id)
            )

    def update_active_seconds(self, session_id: int, active_seconds: float) -> None:
        with self._connection:
            self._connection.execute(
                "UPDATE sessions SET active_seconds = ? WHERE id = ?", (active_seconds, session_id)
            )

    def end_session(self, session_id: int, active_seconds: float) -> None:
        with self._connection:
            self._connection.execute(
                "UPDATE sessions SET active_seconds = ?, ended = 1 WHERE id = ?", (active_seconds, session_id)
            )
        if session_id == self._current_id:
            self._current_id = None

    def load_sessions(self) -> List[Session]:
        """
        Every session, oldest first
        """
        times = {}
        for session_id, kind, game_seconds in self._connection.execute(
            "SELECT session_id, kind, game_seconds FROM events ORDER BY game_seconds"
        ):
            times.setdefault((session_id, kind), []).append(game_seconds)
        return [
            Session(
                session_id,
                game,
                datetime.datetime.fromisoformat(started_at),
                active_seconds,
                tuple(times.get((session_id, VALID), ())),
                tuple(times.get((session_id, MISSED), ())),
                not ended and session_id != self._current_id,
            )
            for session_id, game, started_at, active_seconds, ended in self._connection.execute(
                "SELECT id, game, started_at, active_seconds, ended FROM sessions ORDER BY started_at, id"
            )
        ]

    def close(self) -> None:
        self._connection.close()


def open_session_store(path: str) -> Tuple[SessionStore, Optional[str]]:
    """
    Opens the sessions file and backs it up. A damaged file is set aside and replaced by an empty one.

    Returns the store and a description of the problem found, if any.
    """
    try:
        store = SessionStore(path)
    except sqlite3.DatabaseError as error:
        damaged_path = "{}.damaged-{}".format(path, time.strftime("%Y%m%d-%H%M%S"))
        os.replace(path, damaged_path)
        return SessionStore(path), "The sessions file was damaged ({}). It was moved to {}.".format(
            error, damaged_path
        )
    store.backup(path + ".bak")
    return store, None


class SessionRecorder:
    """
    Records the current game. Its session is created with its first event, so that games played without
    the trainer are not recorded. Only the time the trainer runs during a game counts
    """

    def __init__(self, store: SessionStore, clock: Callable[[], float] = time.monotonic) -> None:
        self._store = store
        self._clock = clock
        self._game: Optional[str] = None
        self._game_started: float = 0.0
        self._game_started_at: Optional[datetime.datetime] = None
        self._session_id: Optional[int] = None
        self._active_seconds: float = 0.0
        # When the trainer started running, while it runs
        self._running_since: Optional[float] = None
        self._valids: int = 0
        self._missed: int = 0

    @property
    def in_game(self) -> bool:
        return self._game is not None

    def game_started(self, game: str) -> None:
        self._game = game
        self._game_started = self._clock()
        self._game_started_at = datetime.datetime.now()
        self._session_id = None
        self._active_seconds = 0.0
        self._valids = self._missed = 0
        if self._running_since is not None:
            # Running time before the game does not count
            self._running_since = self._game_started

    def game_ended(self) -> Optional[int]:
        """
        Ends the game, and returns the id of its session if the trainer ran during it
        """
        self._pause()
        session_id = self._session_id
        if session_id is not None:
            self._store.end_session(session_id, self._active_seconds)
        self._game = None
        self._session_id = None
        return session_id

    def set_running(self, running: bool) -> None:
        if running and self._running_since is None:
            self._running_since = self._clock()
        elif not running:
            self._pause()
            self._running_since = None

    def record(self, kind: str) -> None:
        if self._game is None or self._running_since is None:
            return
        if self._session_id is None:
            self._session_id = self._store.start_session(self._game, self._game_started_at)
        if kind == VALID:
            self._valids += 1
        else:
            self._missed += 1
        self._store.add_event(self._session_id, kind, self._clock() - self._game_started, self.active_seconds())

    def active_seconds(self) -> float:
        running = (
            self._clock() - self._running_since
            if self._running_since is not None and self._game is not None
            else 0.0
        )
        return self._active_seconds + running

    def live_counts(self) -> Tuple[int, int, float]:
        """
        Valids, missed and active seconds of the current game
        """
        return self._valids, self._missed, self.active_seconds()

    def _pause(self) -> None:
        """
        Adds the running time so far to the game's active time
        """
        if self._running_since is not None and self._game is not None:
            now = self._clock()
            self._active_seconds += now - self._running_since
            self._running_since = now
            if self._session_id is not None:
                self._store.update_active_seconds(self._session_id, self._active_seconds)
