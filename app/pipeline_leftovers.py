"""PDFApps – PipelineLeftovers: the temp folders a cleanup could not delete.

A tool page keeps its unsaved results in a temp folder of its own, deleted
when no tab has one left to save. Not when something still uses it: a
program, or this app's own page renders, with a file in it open (Windows
then refuses the delete), the editor with edits not applied yet, a task
writing there. The page forgets the folder all the same, so that its next
results go into a new one, and nothing would look at the old one again:
its files, which can be decrypted copies of an encrypted PDF, stayed on the
disk for good. The window keeps such folders here instead.

What is deleted here is only what a page made: the files at the paths its
``_make_pipeline_temp`` gave, in folders it made itself. A file the user
saved next to one stays, and so does any folder this was never told about,
whatever its name.

A task still running puts all of that off, except at the end of the app
(``sweep_last``): nobody will see its result, and no later try would come
for this one or for those before it.
"""

import logging
import os
from collections.abc import Callable, Iterable

from PySide6.QtCore import QObject, QTimer, Slot

from app import constants
from app.pdf_io import delete_pipeline_results, resolves_to_any

_log = logging.getLogger("pdfapps")


class PipelineLeftovers(QObject):
    """``in_use`` gives the files not to delete now, asked at every try;
    ``busy`` whether a task is running, asked at every one but the last."""

    def __init__(self, in_use: Callable[[], Iterable[str]],
                 busy: Callable[[], bool], parent: QObject | None = None):
        super().__init__(parent)
        self._in_use = in_use
        self._busy = busy
        # Folder -> the results made in it.
        self._folders: dict[str, list[str]] = {}
        self._tries = 0
        # A child, so it goes with the window that owns this.
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._on_timeout)

    def folders(self) -> list[str]:
        return list(self._folders)

    def results(self) -> list[str]:
        return [r for made in self._folders.values() for r in made]

    def add(self, folder: str, results: Iterable[str]) -> None:
        self._folders[folder] = list(results)

    @Slot()
    def sweep(self) -> None:
        """Delete what is free now. What would not go is tried again by the
        timer, up to len(PIPELINE_RETRY_MS) times; what is in use waits
        for the next call, which its user causes by letting go of it."""
        self._tries = 0
        self._try()

    def sweep_last(self) -> None:
        """``sweep`` for the end of the app: a task still running does not
        put it off, and loses the folder it was to write in. No timer after
        it, and a line in the log for each folder that stays."""
        self._timer.stop()
        if self._folders:
            self._delete_free()
        for folder in self._folders:
            _log.warning("Pipeline temp folder left behind: %s", folder)

    @Slot()
    def _on_timeout(self) -> None:
        # Waiting for a task to end is not a try.
        if not self._busy():
            self._tries += 1
        self._try()

    def _try(self) -> None:
        self._timer.stop()
        if not self._folders:
            return
        busy = self._busy()
        stuck = [] if busy else self._delete_free()
        for folder in stuck:
            _log.warning("Pipeline temp folder not deleted yet: %s", folder)
        delays = constants.PIPELINE_RETRY_MS
        if (busy or stuck) and self._tries < len(delays):
            self._timer.start(delays[self._tries])

    def _delete_free(self) -> list[str]:
        """Delete the results not in ``in_use``, and drop the folders done
        with. Returns the ones that would not go."""
        in_use = list(self._in_use())
        stuck = []
        for folder, results in list(self._folders.items()):
            held = [r for r in results if resolves_to_any(r, in_use)]
            free = [r for r in results if r not in held]
            if not delete_pipeline_results(folder, free):
                stuck.append(folder)
            elif not held:
                del self._folders[folder]
                if os.path.lexists(folder):
                    _log.info("Pipeline temp folder kept, with other files "
                              "in it: %s", folder)
        return stuck
