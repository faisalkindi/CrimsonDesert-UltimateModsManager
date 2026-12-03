"""Holds the open ``.gui_lock`` file handle in one shared place.

The built exe runs ``cdumm/main.py`` as ``__main__``, so
``from cdumm import main`` elsewhere loads a second copy of that module
with its own ``_lock_fh = None``. Keeping the handle here lets
``release_gui_lock()`` reach the real one from either copy.
"""

fh = None
