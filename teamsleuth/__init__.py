"""TeamSleuth: reads and reports the data that Microsoft Teams leaves on a computer."""

from pathlib import Path

__version__ = "1.0.0"
__assets__ = Path(__file__).parent / "assets"
__appname__ = f"TeamSleuth v{__version__}"
__dtfmt__ = "%Y-%m-%d %H:%M:%S"
