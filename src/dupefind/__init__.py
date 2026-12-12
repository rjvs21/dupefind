"""dupefind: find duplicate files by content."""

from .core import DuplicateGroup, find_duplicates

__version__ = "1.2.0"
__all__ = ["DuplicateGroup", "find_duplicates", "__version__"]
