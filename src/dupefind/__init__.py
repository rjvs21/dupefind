"""dupefind: find duplicate files by content."""

from .core import DuplicateGroup, find_duplicates
from .folders import FolderGroup, find_duplicate_folders

__version__ = "1.3.0"
__all__ = ["DuplicateGroup", "FolderGroup", "find_duplicate_folders", "find_duplicates", "__version__"]
