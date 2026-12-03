"""Pyc/Bindict viewer: renders parsed bindict (marshal) data as Python text."""

from neoxtractor.gui.viewers.base import ViewSource
from neoxtractor.gui.viewers.fallback_code.code_editor import CodeEditor


class PycViewer(CodeEditor):
    """Python Compiled (.pyc) / Binary Dictionary Viewer."""

    name = "Python Compiled / Dictionary"
    accepted_extensions = {"pyc"}

    def _format_value(self, value, indent=0):
        """Format value as Python code"""
        spaces = "  " * indent
        nl = "\n"

        if isinstance(value, set):
            if not value:
                return "set()"
            items = []
            for v in sorted(value, key=lambda x: (type(x).__name__, str(x))):
                items.append(self._format_value(v, indent + 1))
            if len(items) == 1:
                return f"set([{items[0]}])"
            items_str = ("," + nl).join(f"{spaces}  {item}" for item in items)
            return f"set([{nl}{items_str}{nl}{spaces}])"
        elif isinstance(value, tuple):
            if len(value) == 1:
                return f"({self._format_value(value[0], indent)},)"
            else:
                joined = ", ".join(self._format_value(v, indent) for v in value)
                return f"({joined})"
        elif isinstance(value, list):
            if not value:
                return "[]"
            joined = ("," + nl).join(
                f"{spaces}  {self._format_value(v, indent + 1)}" for v in value
            )
            return f"[{nl}{joined}{nl}{spaces}]"
        elif isinstance(value, dict):
            if not value:
                return "{}"
            items = []
            sorted_keys = sorted(value.keys(), key=lambda k: (type(k).__name__, str(k)))
            for k in sorted_keys:
                key_str = self._format_value(k, indent + 1)
                value_str = self._format_value(value[k], indent + 1)
                items.append(f"{spaces}  {key_str}: {value_str}")
            items_str = ("," + nl).join(items)
            return f"{{{nl}{items_str}{nl}{spaces}}}"
        elif isinstance(value, str):
            escaped = (
                value.replace("\\", "\\\\").replace("'", "\\'").replace("\n", "\\n")
            )
            return f"'{escaped}'"
        elif isinstance(value, bool):
            return "True" if value else "False"
        elif isinstance(value, int):
            return str(value)
        elif isinstance(value, float):
            return repr(value)
        elif value is None:
            return "None"
        else:
            return str(value)

    def decode_content(self, source: ViewSource) -> str:
        """Expand a pyc payload's bindict into Python-repr text."""
        try:
            from neoxtractor.core.resources.bindict import BindictParser

            parser = BindictParser()
        except ImportError as e:
            return f"# Bindict module not available: {str(e)}"
        except Exception as e:
            return f"# Parser failure: {str(e)}"

        result = parser.extract_from_pyc(source.content())
        if not result:
            return "# No bindict data found in this pyc file"
        return self._format_value(result)


# Contract members read by the viewers registry.  The class attributes are
# the single source of truth; these module-level names only re-export them.
NAME = PycViewer.name
VIEWER_CLASS = PycViewer
ACCEPTED_EXTENSIONS = PycViewer.accepted_extensions
INPUT = "stream"
FALLBACK: str | None = None
PRIORITY = 100
