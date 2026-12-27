"""Whether a function's frames outlive its calls: a failure saved in a frame it passed forms a cycle with its traceback,
and all the frame names stays in memory until a full garbage collection (HOT-63, `test_httpshare.py`)."""

from __future__ import annotations

import contextlib
import gc
from collections.abc import Iterator
from types import FrameType, FunctionType
from typing import Any, cast


def frames_of(function: Any) -> int:
    """How many frames of `function` the process holds."""
    code = cast(FunctionType, function).__code__
    return sum(isinstance(item, FrameType) and item.f_code is code for item in gc.get_objects())


@contextlib.contextmanager
def no_frame_kept(function: Any) -> Iterator[None]:
    """Without a garbage collection the calls of the block leave no frame of `function`. The block itself must keep no
    failure either: `contextlib.suppress` in place of `pytest.raises`, whose result holds the traceback."""
    gc.collect()
    gc.disable()
    try:
        before = frames_of(function)
        yield
        assert frames_of(function) == before
    finally:
        gc.enable()
