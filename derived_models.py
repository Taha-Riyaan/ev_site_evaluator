"""Where generated model files go: a `_derived` folder next to each feeder's master file.

Used by the load levels (agent1/load_levels.py) and Agent 3's station model (agent3/connection.py). Every
generated file sits in <feeder folder>/_derived/ and reaches the feeder with a RELATIVE Redirect (e.g.
`Redirect "../Master.dss"`), so the files hold no machine-specific path and each feeder keeps its own
generated files: two feeders both called Master.dss never share one.

A model that is itself a generated file (a load level's master, already in a `_derived` folder) gets its
generated files in that same folder.
"""

from __future__ import annotations

import os
import uuid
from pathlib import Path
from typing import Union

DERIVED_FOLDER = "_derived"


class DerivedFolderError(ValueError):
    """The `_derived` folder can't be used: outside FLOW_ALLOWED_ROOTS, or not writable."""


def _under(path: Path, roots: list[str]) -> bool:
    for r in roots:
        try:
            path.resolve().relative_to(Path(r).resolve())
            return True
        except ValueError:
            continue
    return False


def derived_folder(model_file: Union[str, Path], allowed_roots: list[str]) -> Path:
    """<the model's folder>/_derived/ (or the model's own folder, if that is already a `_derived` folder), created
    if missing. Checked: FLOW_ALLOWED_ROOTS is set and holds the folder (the PowerMCP server gets the roots as
    POWERIO_MCP_ALLOWED_ROOTS, so it can read the generated files), and the folder is writable."""
    model = Path(model_file).resolve()
    folder = model.parent if model.parent.name == DERIVED_FOLDER else model.parent / DERIVED_FOLDER
    if not allowed_roots:
        raise DerivedFolderError("FLOW_ALLOWED_ROOTS isn't set, so the generated model files can't be checked to be "
                                 f"readable by the grid tool (they go in {folder.as_posix()})")
    if not _under(folder, allowed_roots):
        raise DerivedFolderError(f"the folder for generated model files, {folder.as_posix()}, is outside "
                                 f"FLOW_ALLOWED_ROOTS ({allowed_roots}): the grid tool couldn't read them")
    probe = folder / f".write_check_{uuid.uuid4().hex[:8]}"
    try:
        folder.mkdir(exist_ok=True)
        probe.write_text("", encoding="utf-8")
        probe.unlink()
    except OSError as e:
        raise DerivedFolderError(f"the folder for generated model files, {folder.as_posix()}, can't be written: "
                                 f"{e}") from e
    return folder


def relative_ref(target: Union[str, Path], folder: Union[str, Path]) -> str:
    """`target` relative to `folder`, with forward slashes (OpenDSS accepts them on Windows), e.g.
    '../IEEE123Master.dss'."""
    return Path(os.path.relpath(Path(target).resolve(), Path(folder).resolve())).as_posix()
