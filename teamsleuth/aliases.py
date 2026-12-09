"""Names for the types that many modules share."""

from collections.abc import Callable
from typing import Any

Row = dict[str, Any]
Rows = list[Row]
Progress = Callable[..., None]
Cancel = Callable[[], bool]
