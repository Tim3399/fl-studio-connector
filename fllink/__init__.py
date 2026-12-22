from .sdk import FL

# The single source of the version: pyproject.toml (hatch), the FLLink Tap plug-in (plugin/CMakeLists.txt),
# the integration branch int-<version> and the release tag v<version> are all checked against this line by CI.
__version__ = "0.7.0"

__all__ = ["FL", "__version__"]
